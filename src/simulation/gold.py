"""Vàng vật chất: mỗi đơn vị là một chỉ cùng loại, cùng khu vực."""
from datetime import datetime

from .model import Context, Lot, Mark, VN
from .stress import defer


def advance(ctx: Context, lot: Lot) -> Mark:
    rules = ctx.rules['gold']
    if not lot.units and not lot.side:
        return Mark(0, 0, None)
    product = rules['products'][lot.asset]
    quote = ctx.con.execute('''
        SELECT quoted_at, bid_vnd_chi, ask_vnd_chi, first_seen_at
        FROM raw_gold_quotes
        WHERE product=? AND region=? AND quoted_at<=? AND first_seen_at<=?
        ORDER BY quoted_at DESC, first_seen_at DESC LIMIT 1
    ''', [product, rules['region'], ctx.now, ctx.known]).fetchone()
    if not quote:
        return Mark(None, None, None, 'Chưa có báo giá vàng')
    quoted, bid, ask, seen = quote
    day = quoted.astimezone(VN).date()
    fresh = day == ctx.day
    if not 0 < bid <= ask:
        return Mark(None, None, day, 'Giá vàng hai chiều không hợp lệ')
    raw_bid, raw_ask = bid, ask
    if ctx.rules.get('stress') == 'cost2':
        # Nới đều hai phía quanh trung điểm, phần lẻ một đồng cộng vào giá mua.
        spread = ask - bid
        bid -= spread // 2
        ask += (spread + 1) // 2
        if bid <= 0:
            return Mark(None, None, day, 'Giá mua lại sau khi tăng chênh lệch không hợp lệ')
    eligible = lot.side and fresh and day > datetime.fromisoformat(lot.placed).astimezone(VN).date()
    if eligible and not defer(ctx, lot):
        evidence = dict(quoted_at=quoted.isoformat(), first_seen_at=seen.isoformat(),
                        product=product, region=rules['region'], bid=bid, ask=ask)
        if ctx.rules.get('stress') == 'cost2':
            evidence.update(raw_bid=raw_bid, raw_ask=raw_ask)
        if lot.side == 'BUY':
            units = lot.reserved // ask
            if not units:
                lot.finish('rejected', 'Không đủ vốn mua một chỉ')
            else:
                lot.post('gold_buy', cash=-units * ask, units=units, spread=units * (ask - bid),
                         **evidence)
                lot.finish()
        else:
            units = lot.order.get('units', lot.units)
            gross = units * bid
            tax = gross * rules['sale_tax_bps'] // 10_000
            lot.post('gold_sell', cash=gross - tax, units=-units, tax=tax, **evidence)
            lot.finish()
    # PNJ không cập nhật bảng ngày nghỉ. Giữ giá phiên gần nhất, không coi là mất nguồn;
    # lệnh vẫn chỉ khớp ở báo giá mới.
    quoting = ctx.calendar.working(ctx.day)
    if not lot.units:
        return Mark(0, 0, day, 'Chờ báo giá mới sau lệnh' if lot.side and quoting and not eligible else '')
    value = lot.units * bid
    current = fresh or (not quoting and ctx.calendar.after(day) > ctx.day)
    return Mark(value, value - value * rules['sale_tax_bps'] // 10_000, day,
                '' if current else 'Giá vàng cũ, chỉ tham khảo')
