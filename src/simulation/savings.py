"""Sổ ACB VND, lãi cuối kỳ. Một đơn vị là một đồng **gốc**.

Nguồn: https://acb.com.vn/lai-suat-tien-gui (mục IV: báo trước, kiểm đếm,
không hưởng lãi), https://acb.com.vn/gui-tiet-kiem/tien-gui-online-ca-nhan.
Tham chiếu ACT/365 và hoãn chi khi nghỉ (tr. 2–3):
https://acb.com.vn/acbwebsite/files/8LLFlC5KeOKf0PEkNCEQzYd1d4jDNMNavTdQmFML.pdf

Giả định mô phỏng: online giao dịch cả ngày nghỉ, tại quầy theo lịch chung,
không cộng lãi trong ngày chờ chi/tái tục. Sàn 1 triệu cho kỳ tháng cả hai
kênh; chỉ lấy lãi cơ bản (không thưởng). Rút sớm báo trước một ngày lịch,
không tính lãi khi chưa đủ 7 ngày, sau đó dùng lãi KKH tại ngày rút cho cả
kỳ. Tính lại các mốc từ ngày tái tục. Phí kiểm đếm tại quầy ước tính theo
biểu TKTT, **không phải** báo phí riêng cho sổ; giả định online miễn phí:
https://acb.com.vn/acbwebsite/files/BIEU%20PHI%20KHCN_TKTT_10.26%2019%2010.pdf
https://acb.com.vn/acbwebsite/files/Bieu%20phi%20ACB%20ONE%20KHCN%20012026.pdf
"""
from calendar import monthrange
from datetime import date, datetime, timedelta
from decimal import Decimal

from .model import Context, Lot, Mark, VN, money

DEFAULTS = {
    'product': 'traditional_lck',
    'auto_renew': True,
    'monthly_min_vnd': 1_000_000,
    'notice_days': 1,
    'no_interest_days': 7,
    'counting_workdays': 2,
    'counting_fee_bps': 3,
    'counting_min_vnd': 20_000,
}


def _maturity(opened: date, tenor: str) -> date:
    if tenor in ('1W', '2W'):
        return opened + timedelta(weeks=int(tenor[0]))
    year, month = divmod(opened.month - 1 + int(tenor[0]), 12)
    year += opened.year
    month += 1
    return date(year, month, min(opened.day, monthrange(year, month)[1]))


def _rate(ctx: Context, product: str, tenor: str, cutoff: datetime) -> dict | None:
    row = ctx.con.execute('''
        SELECT annual_pct, min_vnd, tier_max_exclusive_vnd, first_seen_at, source_url,
               early_withdrawal_terms
        FROM raw_deposit_rates
        WHERE observed_date = ? AND product = ? AND tenor = ? AND first_seen_at <= ?
        ORDER BY first_seen_at DESC LIMIT 1
    ''', [ctx.day, product, tenor, cutoff]).fetchone()
    if not row or not 0 <= row[0] < 100:
        return None
    return dict(annual_pct=row[0], min_vnd=row[1], tier_max_exclusive_vnd=row[2],
                rate_seen_at=row[3].astimezone(VN).isoformat(), source_url=row[4],
                early_withdrawal_terms=row[5])


def _interest(principal: int, pct: float, days: int) -> int:
    # Làm tròn một lần trên tổng, không cộng các số đã làm tròn từng ngày.
    return money(principal * Decimal(str(pct)) * days / 36_500)


def _payout(lot: Lot, interest: int, warning: str = '') -> Mark:
    lot.post('deposit_matured', cash=lot.units + interest, units=-lot.units,
             interest_vnd=interest, renewal_skipped=warning)
    lot.meta['accrued_interest_vnd'] = 0
    if lot.side == 'SELL':
        lot.finish()
    return Mark(0, 0, None, warning)


def _open(ctx: Context, lot: Lot, interest: int = 0) -> Mark:
    rules = ctx.rules['savings']
    product = rules['product']
    tenor = lot.asset.removeprefix('ACB:')
    if lot.asset not in ('ACB:1W', 'ACB:2W', 'ACB:1M', 'ACB:3M') or product not in (
            'traditional_lck', 'online_lck'):
        raise ValueError('Sản phẩm hoặc kỳ hạn tiền gửi ACB không hỗ trợ')
    renewing = lot.units > 0
    amount = lot.units + interest if renewing else lot.reserved
    cutoff = ctx.known
    if not renewing:
        placed = datetime.fromisoformat(lot.placed).astimezone(VN)
        if placed > ctx.now:
            return Mark(0, 0, None)
        if placed.date() == ctx.day and placed < ctx.now:
            cutoff = placed
        if product == 'traditional_lck' and not ctx.calendar.working(ctx.day):
            return Mark(0, 0, None)

    rate = _rate(ctx, product, tenor, cutoff)
    if (not rate or (tenor.endswith('W') and not rate['min_vnd'])
            or (product == 'online_lck' and not rate['tier_max_exclusive_vnd'])):
        # Chờ biểu của ngày giao dịch mới, không áp ngược cho ngày đã lỡ.
        held = lot.units + interest
        return Mark(held, held, ctx.day if renewing else None,
                    f'Thiếu biểu lãi/bậc vốn {lot.asset} {product} tại thời điểm mở hoặc tái tục')
    minimum = rate['min_vnd'] or rules['monthly_min_vnd']
    ceiling = rate['tier_max_exclusive_vnd']
    if amount < minimum or (ceiling is not None and amount >= ceiling):
        reason = (f'Dưới mức gửi tối thiểu {minimum} VND' if amount < minimum
                  else f'Chưa có biểu cho bậc từ {ceiling} VND')
        if renewing:
            return _payout(lot, interest, 'Không tái tục: ' + reason)
        lot.finish('rejected', reason)
        return Mark(0, 0, None, reason if amount >= minimum else '')

    maturity = _maturity(ctx.day, tenor)
    payable = maturity
    if product == 'traditional_lck' and not ctx.calendar.working(maturity):
        payable = ctx.calendar.after(maturity)
    lot.meta.update(rate, product=product, tenor=tenor, min_vnd=minimum,
                    opened=ctx.day.isoformat(), maturity=maturity.isoformat(),
                    payable=payable.isoformat(), basis_days=365, accrued_interest_vnd=0)
    if renewing:
        lot.post('deposit_renewed', units=interest, interest_vnd=interest, **lot.meta)
    else:
        lot.post('deposit_opened', cash=-amount, units=amount, **lot.meta)
        lot.finish()
    return _early(ctx, lot, 0)


def _early(ctx: Context, lot: Lot, days: int) -> Mark:
    rules = ctx.rules['savings']
    value = lot.units + lot.meta['accrued_interest_vnd']
    interest = fee = 0
    rate = None
    if days >= rules['no_interest_days']:
        rate = _rate(ctx, 'demand', 'demand', ctx.known)
        if rate is None:
            return Mark(value, None, ctx.day, 'Thiếu lãi suất không kỳ hạn ACB để tính rút trước hạn')
        interest = _interest(lot.units, rate['annual_pct'], days)
    counter = lot.meta['product'] == 'traditional_lck'
    if counter:
        opened = date.fromisoformat(lot.meta['opened'])
        if ctx.day <= ctx.calendar.after(opened, rules['counting_workdays']):
            fee = max(rules['counting_min_vnd'], money(Decimal(lot.units * rules['counting_fee_bps']) / 10_000))
    net = lot.units + interest - fee
    if lot.side == 'SELL':
        placed = datetime.fromisoformat(lot.placed).astimezone(VN).date()
        if ((ctx.day - placed).days >= rules['notice_days']
                and (not counter or ctx.calendar.working(ctx.day))):
            lot.post('deposit_early_exit', units=-lot.units, cash=net, fee=fee,
                     interest_vnd=interest, demand_rate=rate)
            lot.meta['accrued_interest_vnd'] = 0
            lot.finish()
            return Mark(0, 0, None)
    return Mark(value, net, ctx.day)


def advance(ctx: Context, lot: Lot) -> Mark:
    """Dự chi theo lãi khóa; số tất toán là ước tính theo biểu hôm nay, không phải tiền tự do."""
    if not lot.units:
        return _open(ctx, lot) if lot.side == 'BUY' else Mark(0, 0, None)
    opened = date.fromisoformat(lot.meta['opened'])
    maturity = date.fromisoformat(lot.meta['maturity'])
    days = (min(ctx.day, maturity) - opened).days
    interest = _interest(lot.units, lot.meta['annual_pct'], days)
    lot.meta['accrued_interest_vnd'] = interest
    if ctx.day < maturity:
        return _early(ctx, lot, days)
    if ctx.day < date.fromisoformat(lot.meta['payable']):
        return Mark(lot.units + interest, lot.units + interest, ctx.day)
    # Đã lỡ ngày tái tục vì thiếu biểu; ngày nghỉ không được tự xóa cảnh báo
    # hoặc tất toán tại quầy, kể cả khi vừa nhận lệnh rút.
    if lot.meta['product'] == 'traditional_lck' and not ctx.calendar.working(ctx.day):
        return Mark(lot.units + interest, lot.units + interest, ctx.day,
                    'Đã lỡ tái tục, chờ ngày làm việc để xử lý gốc và lãi')
    if lot.side == 'SELL' or not ctx.rules['savings']['auto_renew']:
        return _payout(lot, interest)
    return _open(ctx, lot, interest)
