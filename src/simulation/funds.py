"""VinaCapital, cá nhân cư trú, mua thông thường; 1 đơn vị sổ = 0,01 CCQ.

Bản cáo bạch 12/2026, chương X.B.2–8 (VFF tr. 33–36, VEOF tr. 37–40):
https://vinacapital.com/wp-content/uploads/2026/12/20261214_VFF-BCB-sua-doi-bo-sung-12.2026.pdf
https://vinacapital.com/wp-content/uploads/2026/12/20261214_VEOF-BCB-sua-doi-bo-sung-12.2026.pdf
Ngày ghi trên báo cáo NAV là ngày lịch liền trước T, kể cả Chủ nhật:
https://wm.vinacapital.com/vi/information-disclosure/?fund=veof
https://wm.vinacapital.com/vi/information-disclosure/?fund=vff
Thuế: VFF tr. 28, VEOF tr. 31, NĐ 253/2026/NĐ-CP Điều 43 (bán FIFO).

Giả định: yêu cầu là ý định, chỉ gửi vào kỳ còn mở (không chuyển tiếp lệnh
bán đã gửi trễ); tiền đến cùng lệnh, biểu phí chốt lúc yêu cầu. Phân bổ đủ,
không phí chuyển khoản, nhận tiền vào hạn cuối thông thường. Bán hết lô.
"""
from datetime import date, datetime, time, timedelta
from decimal import Decimal
import json

from .model import Context, Lot, Mark, VN, money

DEFAULTS = {
    'cutoff': '14:40',
    'payout_workdays': 5,
    'tax_pct': 0.1,
    'tax_exemption_from': '2026-07-01',
    'tax_exempt_years': 2,
}

_FREQUENCY = {
    'VFF': '2 lần/tuần vào ngày thứ Ba và thứ Năm hằng tuần',
    'VEOF': 'Hằng ngày (từ thứ 2 đến thứ 6)',
}
_DAY = timedelta(days=1)


def _previous_workday(ctx: Context, day: date) -> date:
    day -= _DAY
    while not ctx.calendar.working(day):
        day -= _DAY
    return day


def _dealing(ctx: Context, symbol: str, day: date) -> bool:
    return ctx.calendar.working(day) and (symbol == 'VEOF' or day.weekday() in (1, 3))


def _session(ctx: Context, symbol: str, placed: datetime) -> tuple[date, datetime]:
    closing = time.fromisoformat(ctx.rules['funds']['cutoff'])
    # Hạn là ngày làm việc trước T, không nhất thiết là ngày ghi trên NAV.
    day = ctx.calendar.after(placed.date())
    if placed.time() >= closing or not ctx.calendar.working(placed.date()):
        day = ctx.calendar.after(day)
    while not _dealing(ctx, symbol, day):
        day = ctx.calendar.after(day)
    if ctx.rules.get('stress') == 'delay1':
        day = ctx.calendar.after(day)
        while not _dealing(ctx, symbol, day):
            day = ctx.calendar.after(day)
    return day, datetime.combine(_previous_workday(ctx, day), closing, VN)


def _terms(ctx: Context, symbol: str, when: datetime):
    # Dữ liệu chụp mỗi ngày, không có ngày hiệu lực. Trước lần chụp hôm nay
    # chỉ chấp nhận biểu quan sát từ ngày làm việc ngay trước đó.
    row = ctx.con.execute('''
        SELECT trading_frequency, minimum_investment_vnd, purchase_fee_pct,
               redemption_fees, first_seen_at
        FROM raw_fund_terms WHERE symbol = ? AND observed_date BETWEEN ? AND ?
          AND first_seen_at <= ?
        ORDER BY observed_date DESC, first_seen_at DESC LIMIT 1
    ''', [symbol, _previous_workday(ctx, when.date()), when.date(),
          ctx.known if when == ctx.now else when]).fetchone()
    if not row or row[0] != _FREQUENCY[symbol]:
        return None
    purchase, tiers = row[2], json.loads(row[3])
    if ctx.rules.get('stress') == 'cost2':
        purchase *= 2
        for tier in tiers:
            tier['fee_pct'] *= 2
    return dict(minimum=row[1], purchase_pct=purchase, tiers=tiers,
                seen=row[4].astimezone(VN).isoformat())


def _sale_rates(ctx: Context, lot: Lot, tiers: list, day: date) -> dict:
    rules = ctx.rules['funds']
    bought = date.fromisoformat(lot.meta['acquired'])
    # Tuổi phí theo số ngày lịch giữa hai kỳ T; ước tính ngay ngày mua dùng bậc đầu.
    age = max(1, (day - bought).days)
    rate = next(t['fee_pct'] for t in tiers if t['from_day'] <= age and
                (t['to_day'] is None or age <= t['to_day']))
    # Đủ hai năm lịch khác với đủ 730 ngày khi đi qua 29/2.
    years = day.year - bought.year - ((day.month, day.day) < (bought.month, bought.day))
    exempt = day >= date.fromisoformat(rules['tax_exemption_from']) and years >= rules['tax_exempt_years']
    return dict(holding_days=age, fee_pct=rate, tax_pct=0 if exempt else rules['tax_pct'])


def _queue(ctx: Context, lot: Lot, placed: datetime) -> str:
    terms = _terms(ctx, lot.asset, placed)
    if not terms:
        message = f'{lot.asset}: thiếu biểu phí hoặc chưa xác nhận lịch giao dịch khi đặt lệnh'
        lot.finish('rejected', message)
        return message
    if lot.side == 'BUY' and lot.reserved < terms['minimum']:
        lot.finish('rejected', f"Dưới mức mua tối thiểu {terms['minimum']} đồng")
        return ''
    deal, cutoff = _session(ctx, lot.asset, placed)
    lot.order.update(deal_date=deal.isoformat(), cutoff_at=cutoff.isoformat(),
                     nav_date=(deal - _DAY).isoformat(), terms_seen_at=terms['seen'])
    if lot.side == 'BUY':
        lot.order.update(fee_pct=terms['purchase_pct'])
    else:
        due = ctx.calendar.after(deal, ctx.rules['funds']['payout_workdays'])
        lot.order.update(due=due.isoformat(), **_sale_rates(ctx, lot, terms['tiers'], deal))
    lot.post('fund_queued', side=lot.side, **lot.order)
    return ''


def _charge(gross: int, pct) -> int:
    return money(gross * Decimal(str(pct)) / 100)


def _fill(ctx: Context, lot: Lot) -> str:
    order = lot.order
    deal = date.fromisoformat(order['deal_date'])
    if ctx.day < deal:
        return ''
    # Không dùng bản đính chính để hợp thức hóa NAV đã biết trước giờ chốt.
    row = ctx.con.execute('''
        SELECT nav_vnd, first_seen_at, min(first_seen_at) OVER ()
        FROM raw_fund_nav WHERE symbol = ? AND nav_date = ? AND first_seen_at <= ?
        ORDER BY first_seen_at DESC LIMIT 1
    ''', [lot.asset, order['nav_date'], ctx.known]).fetchone()
    if not row or row[0] <= 0:
        return f"{lot.asset}: chưa có NAV {order['nav_date']} cho kỳ {deal}"
    if row[2] <= datetime.fromisoformat(order['cutoff_at']):
        return f"{lot.asset}: NAV {order['nav_date']} có trước hạn chốt, cần đối soát"
    price = Decimal(str(row[0]))
    details = dict(order, nav_vnd=str(price), nav_seen_at=row[1].astimezone(VN).isoformat())
    if lot.side == 'BUY':
        fee = _charge(lot.reserved, order['fee_pct'])
        units = int((lot.reserved - fee) * 100 // price)
        if not units:
            lot.finish('rejected', 'Không đủ mua 0,01 CCQ')
            return ''
        lot.meta['acquired'] = order['deal_date']
        lot.post('fund_buy', cash=-lot.reserved, units=units, fee=fee, **details)
    else:
        gross = money(lot.units * price / 100)
        fee = _charge(gross, order['fee_pct'])
        tax = _charge(gross, order['tax_pct'])
        net = gross - fee - tax
        lot.post('fund_sell', units=-lot.units, fee=fee, tax=tax, gross=gross, net=net, **details)
        lot.credit(net, max(ctx.day, date.fromisoformat(order['due'])), f'Bán {lot.asset}')
    lot.finish()
    return ''


def advance(ctx: Context, lot: Lot) -> Mark:
    warning = ''
    if lot.side and not lot.order:
        placed = datetime.fromisoformat(lot.placed).astimezone(VN)
        if placed <= ctx.now:
            warning = _queue(ctx, lot, placed)
    if lot.order:
        warning = _fill(ctx, lot)
    if not lot.units:
        return Mark(0, 0, None, warning)

    row = ctx.con.execute('''
        SELECT nav_date, nav_vnd FROM raw_fund_nav
        WHERE symbol = ? AND nav_date <= ? AND first_seen_at <= ?
        ORDER BY nav_date DESC, first_seen_at DESC LIMIT 1
    ''', [lot.asset, ctx.day, ctx.known]).fetchone()
    if not row or row[1] <= 0:
        return Mark(None, None, None, warning or f'{lot.asset}: chưa có NAV hợp lệ')
    as_of, nav = row
    last = ctx.day
    while not _dealing(ctx, lot.asset, last):
        last -= _DAY
    if as_of < last - _DAY:
        warning = warning or f'{lot.asset}: NAV chậm, chưa có kỳ {last}'
    value = money(lot.units * Decimal(str(nav)) / 100)
    terms = _terms(ctx, lot.asset, ctx.now)
    if not terms:
        return Mark(value, None, as_of, warning or f'{lot.asset}: chưa xác nhận biểu phí và lịch giao dịch')
    rates = _sale_rates(ctx, lot, terms['tiers'], ctx.day)
    net = value - _charge(value, rates['fee_pct']) - _charge(value, rates['tax_pct'])
    return Mark(value, net, as_of, warning)
