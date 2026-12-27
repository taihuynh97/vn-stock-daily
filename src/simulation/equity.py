"""Lô chẵn, phiên thường; không suy diễn khớp lô lẻ từ giá lô chẵn.

Quy chế: https://vsd.vn/vi/ad/152750 (T+2 trước phiên chiều),
https://staticfile.hsx.vn/Uploads/UploadDocuments/2453338/HTGD_Quy%20dinh%20can%20biet%20khi%20GDCK%20tren%20HOSE_T2.2026.pdf
https://www.ssi.com.vn/khach-hang-ca-nhan/quy-dinh-giao-dich/quy-dinh-giao-dich-co-phieu
Thuế cá nhân cư trú, NĐ 253/2026/NĐ-CP:
https://xaydungchinhsach.chinhphu.vn/thue-thu-nhap-ca-nhan-doi-voi-thu-nhap-tu-chuyen-nhuong-chung-khoan-119260703164200344.htm
https://xaydungchinhsach.chinhphu.vn/thue-thu-nhap-ca-nhan-doi-voi-thu-nhap-tu-dau-tu-von-119260703163452843.htm

Giả định: phí, trượt giá, trần tham gia theo lô và mệnh giá dưới đây;
thuế tính riêng mỗi lô, không bù giữa các lô cùng mã. OHLCV cuối phiên
chỉ làm bằng chứng khớp, không dùng để ra quyết định. Không có sổ lệnh:
coi mở cửa ở biên bất lợi là khóa, dù sau đó giá rời biên.
"""
from datetime import date, datetime, time, timedelta
from decimal import Decimal
from math import isfinite

from .model import Context, Lot, Mark, VN, money
from .stress import defer

DEFAULTS = {
    'version': '2026-12-27.1', 'lot_size': 100, 'hose_max_units': 500_000,
    'hose_band_bps': 700, 'hnx_band_bps': 1000, 'upcom_band_bps': 1500,
    'settlement_days': 2, 'fee_bps': 15, 'slippage_bps': 5, 'volume_bps': 100,
    'sale_tax_bps': 10, 'dividend_tax_bps': 500, 'par_vnd': 10_000,
}
_ETF = 'E1VFVN30'


def _previous(ctx):
    day = ctx.day - timedelta(days=1)
    while not ctx.calendar.working(day):
        day -= timedelta(days=1)
    return day


def _quote(ctx, lot, placed):
    if lot.asset != _ETF:
        return ctx.con.execute('''
            SELECT exchange, open, high, low, close, volume, ref_price, first_seen_at
            FROM strategy_inputs JOIN strategy_sessions USING (trade_date)
            WHERE symbol=? AND trade_date=? AND first_seen_at<=?
        ''', [lot.asset, ctx.day, ctx.known]).fetchone()

    # Lịch sử điều chỉnh chỉ được làm tham chiếu phiên liền trước nếu đã biết
    # trước giờ mở cửa. Không dùng làm giá khớp/định giá hoặc lấp lỗ hổng bảng giá.
    ref = None
    if placed:
        prior = _previous(ctx)
        if lot.side == 'SELL' and placed.date() < prior:
            # Lệnh chờ chứng khoán về: chỉ chuyển ra sàn sau chốt sổ T+2.
            if lot.meta.get('as_of') == prior.isoformat():
                ref = lot.meta['close']
        else:
            row = ctx.con.execute('''
                SELECT close FROM raw_etf_prices WHERE symbol=? AND trade_date=?
                  AND price_basis IN ('board','chart_adjusted') AND first_seen_at<=?
                ORDER BY price_basis='board' DESC, first_seen_at DESC LIMIT 1
            ''', [lot.asset, prior, datetime.combine(ctx.day, time(9), VN)]).fetchone()
            if row:
                ref = row[0]
    return ctx.con.execute('''
        SELECT 'HOSE', open, high, low, close, volume, ?, first_seen_at
        FROM raw_etf_prices WHERE symbol=? AND trade_date=? AND price_basis='board'
          AND first_seen_at<=? ORDER BY first_seen_at DESC LIMIT 1
    ''', [ref, lot.asset, ctx.day, ctx.known]).fetchone()


def _tick(exchange, asset, price):
    if exchange != 'HOSE':
        return 100
    if asset == _ETF or price < 10_000:
        return 10
    return 50 if price < 50_000 else 100


def _round_price(exchange, asset, scaled, up):
    tick = _tick(exchange, asset, scaled // 10_000)
    step = tick * 10_000
    return (scaled + (step - 1 if up else 0)) // step * tick


def _charge(gross, bps):
    return (gross * bps + 5000) // 10_000


def _sale(rules, units, price, taxable):
    gross = units * price
    fee = _charge(gross, rules['fee_bps'])
    tax = _charge(gross, rules['sale_tax_bps']) + _charge(
        min(units, taxable) * min(price, rules['par_vnd']), rules['dividend_tax_bps'])
    return gross - fee - tax, fee, tax


def _fill(ctx, lot, exchange, opening, volume, ref, seen):
    rules = ctx.rules['equity']
    band = rules[exchange.lower() + '_band_bps']
    ceiling = _round_price(exchange, lot.asset, ref * (10_000 + band), False)
    floor = _round_price(exchange, lot.asset, ref * (10_000 - band), True)
    buying = lot.side == 'BUY'
    if not floor <= opening <= ceiling:
        return 'Giá mở cửa ngoài biên độ phiên thường'
    if (buying and opening == ceiling) or (not buying and opening == floor):
        lot.finish('rejected', 'Khóa trần mua' if buying else 'Khóa sàn bán')
        return ''
    slip = rules['slippage_bps'] if buying else -rules['slippage_bps']
    price = _round_price(exchange, lot.asset, opening * (10_000 + slip), buying)
    price = min(ceiling, max(floor, price))
    size = rules['lot_size']
    cap = volume * rules['volume_bps'] // 10_000
    if exchange == 'HOSE':
        cap = min(cap, rules['hose_max_units'])
    # Phí làm tròn nửa lên một lần trên tổng lệnh, không phải mỗi cổ phiếu.
    wanted = ((lot.reserved * 10_000 + 4999) // (price * (10_000 + rules['fee_bps']))
              // size * size if buying else lot.order.get('units', lot.units))
    qty = min(wanted, cap) // size * size
    if not qty:
        reason = 'Không đủ thanh khoản một lô'
        if wanted < size:
            reason = 'Không đủ tiền mua một lô kể cả phí' if buying else 'Chỉ còn lô lẻ'
        lot.finish('rejected', reason)
        return ''
    due = ctx.calendar.after(ctx.day, rules['settlement_days'])
    details = dict(price=price, opening=opening, ref_price=ref, volume=volume,
                   exchange=exchange, first_seen_at=seen.isoformat(), due=due.isoformat())
    if buying:
        gross = qty * price
        fee = _charge(gross, rules['fee_bps'])
        lot.meta.update(acquired_on=ctx.day.isoformat(),
                        available_on=ctx.calendar.after(due).isoformat())
        lot.post('equity_buy', cash=-gross - fee, units=qty, fee=fee, **details)
    else:
        taxable = lot.meta.get('taxable_shares', 0)
        net, fee, tax = _sale(rules, qty, price, taxable)
        lot.meta['taxable_shares'] = max(0, taxable - qty)
        lot.credit(net, due, 'equity_sell')
        lot.post('equity_sell', units=-qty, fee=fee, tax=tax, net=net, **details)
    if qty < wanted:
        lot.finish('partial', 'Giới hạn khối lượng hoặc còn lô lẻ')
    else:
        lot.finish()
    return ''


def _rights(ctx, lot, quote):
    """Chốt trên lượng nắm giữ trước mở cửa, kể cả cổ phiếu mua chờ về."""
    meta = lot.meta
    acquired = meta.get('acquired_on', date.min.isoformat())
    # ingested_at là TIMESTAMP do now() ép kiểu theo múi giờ phiên warehouse.
    rows = ctx.con.execute('''
        SELECT id, event_code, lower(coalesce(event_title_vi,'')), exright_date,
               payout_date, listing_date, exercise_ratio, value_per_share
        FROM raw_corporate_event
        WHERE symbol=? AND ingested_at<=?::TIMESTAMP AND (public_date IS NULL OR public_date<=?)
          AND ((event_code='SUSP' AND coalesce(start_date,public_date,?)<=?
                AND (end_date IS NULL OR end_date>=?))
            OR (exright_date>? AND exright_date<=? AND coalesce(event_code,'') NOT IN
                ('AGME','AGMR','EGME','DDIND','DDINS','DDRP','SUSP'))
            OR (exright_date IS NULL AND event_code IN ('DIV','ISS')
                AND coalesce(record_date, payout_date, listing_date, issue_date, public_date, ?)>?))
        ORDER BY id
    ''', [lot.asset, ctx.known, ctx.day, ctx.day, ctx.day, ctx.day, acquired,
          ctx.day, ctx.day, acquired]).fetchall()
    actions = {}
    cash, ratio = Decimal(0), Decimal(0)
    for key, code, title, ex, payout, listing, shares, amount in rows:
        if code == 'SUSP':
            return 'Đình chỉ giao dịch: ' + key
        if not lot.units or key in meta.get('rights_ids', ()):
            continue
        # Cùng phân loại stg_corporate_event: category=DIVIDEND còn gồm ESOP.
        stock = code == 'ISS' and ('cổ tức bằng cổ phiếu' in title or 'cổ phiếu thưởng' in title)
        if code == 'ISS' and not stock and any(t in title for t in ('cbcnv', 'cbnv', 'esop', 'riêng lẻ')):
            continue
        due, value = (listing, shares) if stock else (payout, amount)
        if stock and listing and payout:
            due = max(listing, payout)
        if (ex != ctx.day or not ctx.calendar.working(ex) or not (stock or code == 'DIV')
                or not due or due <= ex or not value or not isfinite(value) or value <= 0):
            return meta.setdefault('unverified', 'Chưa đối soát quyền: ' + key)
        term = Decimal(str(value))
        terms = (stock, due, term)
        if terms in actions:
            return meta.setdefault('unverified', 'Chưa đối soát quyền trùng: ' + key)
        if stock:
            ratio += term
        else:
            cash += term
        actions[terms] = key

    # Đối chiếu cả trường hợp nguồn sự kiện thiếu GDKHQ. UPCoM tham chiếu
    # theo bình quân chứ không phải đóng cửa; ETF không có ref_price độc lập.
    if (lot.units and quote and lot.asset != _ETF and quote[0] in ('HOSE', 'HNX')
            and quote[6] and isfinite(quote[6]) and meta.get('as_of') == _previous(ctx).isoformat()):
        expected = (meta['close'] - cash) / (1 + ratio)
        tolerance = _tick(quote[0], lot.asset, expected) // 2 if actions else 0
        if abs(expected - Decimal(str(quote[6]))) > tolerance:
            return meta.setdefault('unverified', 'Giá tham chiếu thay đổi chưa đối soát quyền')

    for (stock, due, term), key in actions.items():
        meta['last_ex'] = ctx.day.isoformat()
        details = dict(event_id=key, due=due.isoformat(), entitled=lot.units)
        if stock:
            qty = int(lot.units * term)  # giả định bỏ phần lẻ dưới một cổ phiếu
            if qty:
                meta.setdefault('stock_rights', []).append(dict(id=key, units=qty, due=due.isoformat()))
            lot.post('stock_right', pending=qty, ratio=str(term), **details)
        else:
            gross = money(lot.units * term)
            tax = _charge(gross, ctx.rules['equity']['dividend_tax_bps'])
            lot.credit(gross - tax, due, 'cash_dividend')
            lot.post('cash_dividend', gross=gross, tax=tax, net=gross - tax, **details)
        meta.setdefault('rights_ids', []).append(key)
    return ''


def _deliver(ctx, lot):
    # Chờ cả niêm yết và thanh toán; ghi tăng cuối ngày, không bán hồi tố sáng đó.
    rights = lot.meta.get('stock_rights', ())
    for item in reversed(rights):
        if item['due'] <= ctx.day.isoformat():
            if not lot.units:
                lot.meta['acquired_on'] = ctx.day.isoformat()
                lot.meta['available_on'] = ctx.calendar.after(ctx.day).isoformat()
            lot.meta['taxable_shares'] = lot.meta.get('taxable_shares', 0) + item['units']
            lot.post('stock_dividend', units=item['units'], event_id=item['id'])
            rights.remove(item)


def _mark(ctx, lot, warning=''):
    meta = lot.meta
    pending = sum(r['units'] for r in meta.get('stock_rights', ()))
    qty = lot.units + pending
    if not qty:
        return Mark(0, 0, None, warning)
    if 'as_of' not in meta:
        return Mark(None, None, None, warning or 'Chưa có giá đóng cửa')
    day = date.fromisoformat(meta['as_of'])
    if meta.get('last_ex', '') > meta['as_of']:
        # Giá cũ đã bao gồm quyền; không cộng thêm quyền mới vào giá đó.
        return Mark(None, None, day, warning or 'Chưa có giá sau ngày giao dịch không hưởng quyền')
    if ctx.calendar.after(day) <= ctx.day and not warning:
        warning = 'Giá đóng cửa cũ, chỉ tham khảo'
    value = qty * meta['close']
    net, _, _ = _sale(ctx.rules['equity'], qty, meta['close'], meta.get('taxable_shares', 0) + pending)
    return Mark(value, net, day, warning)


def advance(ctx: Context, lot: Lot) -> Mark:
    meta = lot.meta
    trading = ctx.calendar.working(ctx.day)
    placed = datetime.fromisoformat(lot.placed).astimezone(VN) if lot.side else None
    eligible = (trading and placed and placed.date() < ctx.day
                and meta.get('available_on', '') <= ctx.day.isoformat())
    if eligible and defer(ctx, lot):
        eligible = False
    elif eligible and 'delayed_at' in lot.order:
        # Tham chiếu ETF phải được biết lúc gửi ra sàn, không phải lúc ra tín hiệu.
        placed = datetime.fromisoformat(lot.order['delayed_at'])
    if not lot.units and not meta.get('stock_rights') and not eligible:
        return Mark(0, 0, None)
    quote = _quote(ctx, lot, placed if eligible else None) if trading else None
    warning = meta.get('unverified', '') or _rights(ctx, lot, quote)
    if trading and not warning:
        if not quote or any(x is None or not isfinite(x) or x <= 0 or int(x) != x for x in quote[1:6]):
            warning = 'Thiếu giá khớp hoặc không có khối lượng trong phiên'
        else:
            exchange, opening, high, low, close, volume, ref, seen = quote
            if (exchange not in ('HOSE', 'HNX', 'UPCOM') or not low <= opening <= high
                    or not low <= close <= high or opening % _tick(exchange, lot.asset, opening)
                    or close % _tick(exchange, lot.asset, close)):
                warning = 'Giá hoặc sàn giao dịch không hợp lệ'
            elif (eligible or lot.asset != _ETF) and (not ref or not isfinite(ref) or ref <= 0 or int(ref) != ref):
                warning = 'Thiếu giá tham chiếu đã xác nhận'
            else:
                if eligible:
                    warning = _fill(ctx, lot, exchange, int(opening), int(volume), int(ref), seen)
                if not warning and (lot.units or meta.get('stock_rights')):
                    meta.update(close=int(close), as_of=ctx.day.isoformat())
    if warning and eligible:
        lot.finish('rejected', warning)
    _deliver(ctx, lot)
    return _mark(ctx, lot, warning)
