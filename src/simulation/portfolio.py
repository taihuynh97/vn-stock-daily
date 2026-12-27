"""Quyết định sau định giá. Không xếp hạng lại phễu, không khớp ở giá tín hiệu."""
from calendar import monthrange
from dataclasses import replace
from datetime import date
import json

from . import rebalance, store
from .admission import DEPOSIT, ETF, RING

LENSES = ('gia_tri', 'tang_truong')
PAIRS = {'etf_' + lens: lens for lens in LENSES}
FIXED, ADAPTIVE, HOLD = 'co_dinh', 'thich_ung', 'giu_ty_trong_goc'
PORTFOLIOS = (*LENSES, *PAIRS, FIXED, ADAPTIVE, HOLD)


def _next_month(day):
    year, month = day.year + day.month // 12, day.month % 12 + 1
    return date(year, month, min(day.day, monthrange(year, month)[1]))


def context(ctx, name):
    # Hai sổ tái cân bằng nhận cả gốc lãi. Sổ đối chứng giữ nguyên thì tái tục.
    if name in (FIXED, ADAPTIVE):
        savings = dict(ctx.rules['savings'], auto_renew=False)
        return replace(ctx, rules=dict(ctx.rules, savings=savings))
    return ctx


def restore(con, run_id):
    rows = con.execute('''
        SELECT book, target, next_review, settling FROM sim_reviews WHERE run_id=?
        QUALIFY row_number() OVER (PARTITION BY book ORDER BY day DESC)=1
    ''', [run_id]).fetchall()
    return {book: (json.loads(target), due, settling) for book, target, due, settling in rows}


def _mix(spec, regime):
    weight, gold = spec[regime + '_pct'], spec['gold_pct']
    return {ETF: weight, RING: gold, DEPOSIT: 100 - weight - gold}


def _target(name, market, spec):
    if name in LENSES or name in PAIRS:
        lens = PAIRS.get(name, name)
        selected = market['screens'][lens]['selected']
        if not selected:
            return {}, f'{lens}: không có mã đủ điều kiện, không giao dịch'
        if name in PAIRS:
            target = {ETF: len(selected) * spec['stock_pct']}
            return target, f'ETF cùng ngân sách mục tiêu với {lens}, còn lại tiền mặt'
        return dict.fromkeys(selected, spec['stock_pct']), f'{lens}: {len(selected)} mã qua cổng rủi ro theo thứ tự phễu'
    regime = market['regime'] if name == ADAPTIVE else 'neutral'
    reason = {ADAPTIVE: f'Tín hiệu chỉ số và độ rộng: {regime}', FIXED: 'Tái cân bằng cố định',
              HOLD: 'Mua và giữ, chỉ tái tục tiền gửi'}[name]
    return _mix(spec, regime), reason


def _delay(ctx, name, market, book, marks, missed):
    if missed:
        return 'Lỡ lần chốt, không đặt lệnh hồi tố'
    if market['error']:
        return market['error']
    if name == ADAPTIVE and market['breadth_error']:
        return market['breadth_error']
    required = set()
    if name in PAIRS:
        required = {ETF}
    elif name not in LENSES:
        required = {ETF, RING, DEPOSIT}
    missing = sorted(required - market['sources'].keys())
    if missing:
        return 'Chờ dữ liệu: ' + ', '.join(missing)
    if any(m.warning or m.value is None for m in marks):
        return 'Định giá chưa xác nhận'
    if any(l.side or l.receivables or l.meta.get('stock_rights') for l in book.lots):
        return 'Chờ khớp lệnh, quyền hoặc tiền về'
    return ''


def review(ctx, run_id, name, book, marks, market, prior, missed):
    day = ctx.day
    old, due, settling = prior or ({}, day, False)
    before = rebalance.weights(book, marks)
    target, events, detail = old, [], {}
    flags = {}
    if name in LENSES and ctx.calendar.working(day):
        flags = {lot.asset: market['gates'].get(lot.asset) for lot in book.lots
                 if lot.units and market['gates'].get(lot.asset) != 'qua'}
    action, reason = 'HOLD', 'Chưa tới kỳ xem xét' if due else 'Giữ đến hết đợt'
    if settling or (due and day >= due):
        delay = _delay(ctx, name, market, book, marks, missed)
        if delay:
            action, reason = 'WAIT', delay
        else:
            if settling:
                proposed, reason = old, 'Giải ngân phần còn thiếu sau khi tiền bán về'
            else:
                proposed, reason = _target(name, market, ctx.rules['trial'])
            if proposed:
                target = proposed
                action = 'COMPLETE' if settling else 'ALLOCATE'
                budget = dict(target)
                if not settling and DEPOSIT in target:
                    # Giảm tỷ trọng ETF/vàng: đợi tiền bán trước khi khóa một sổ mới.
                    if any(before.get(a, 0) > target[a] * 100 for a in (ETF, RING)):
                        budget.pop(DEPOSIT)
                blocked = set(flags)
                if name in LENSES:
                    blocked.update(a for a in target if market['gates'].get(a) != 'qua')
                marks, events, detail = rebalance.allocate(
                    ctx, book, marks, budget, blocked, purchases_only=settling)
                settling = any(l.side == 'SELL' for l in book.lots)
                if DEPOSIT in target and DEPOSIT not in budget and not settling:
                    # Lệch chưa đủ một lô để bán, vẫn mở tiền gửi hôm nay.
                    marks, extra, deposit = rebalance.allocate(
                        ctx, book, marks, {DEPOSIT: target[DEPOSIT]}, set(), purchases_only=True)
                    events.extend(extra)
                    detail['deposit'] = deposit
            else:
                action = 'EMPTY'
            if action != 'COMPLETE' or DEPOSIT in target:
                due = None if name == HOLD else _next_month(day)
            for lot in book.lots:
                if name in (FIXED, ADAPTIVE) and lot.asset == DEPOSIT and lot.units:
                    due = date.fromisoformat(lot.meta['payable'])
    elif ctx.calendar.working(day) and (market['error'] or (name == ADAPTIVE and market['breadth_error'])):
        reason += '; ' + (market['error'] or market['breadth_error'])
    if flags:
        reason += '; cảnh báo, không mua thêm: ' + ', '.join(sorted(flags))
    after = rebalance.weights(book, marks) if events else before
    ctx.con.execute('INSERT INTO sim_reviews VALUES (?,?,?,?,?,?,?,?,?,?,?,?)', [
        run_id, name, day, store.encode(old), store.encode(target), store.encode(before),
        store.encode(after), due, settling, store.encode(flags), store.encode(detail),
        ctx.calendar.after(day) if events else None,
    ])
    budget = sum(e['details']['budget'] for _, e in events if e['kind'] == 'order_opened')
    return marks, events, (target, due, settling), (action, budget, reason)
