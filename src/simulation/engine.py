"""Đối chứng mua và giữ. Mỗi lần chạy chốt tối đa một ảnh mỗi ngày giờ VN."""
from datetime import date, datetime, timedelta
import json
from pathlib import Path

import yaml

from . import admission, equity, funds, milestones, portfolio, savings, store, stress
from .book import Book
from .model import Calendar, Context, Lot, Mark, VN, closing_day, known_until, stamp

CONFIG = Path(__file__).resolve().parents[2] / 'config' / 'simulation.yml'


def load_rules(path=CONFIG):
    rules = yaml.safe_load(path.read_text(encoding='utf-8'))
    for section, module in [('equity', equity), ('funds', funds), ('savings', savings)]:
        rules[section] = {**module.DEFAULTS, **rules.get(section, {})}
    rules['holidays'] = {str(y): days for y, days in rules['holidays'].items()}
    return rules


def calendar(rules):
    return Calendar(frozenset(date.fromisoformat(f'{y}-{d}')
                              for y, days in rules['holidays'].items() for d in days))


def refresh_holidays(con, current):
    """Lịch nghỉ do sở công bố, không phải luật thử: đợt đang chạy nhận các ngày chưa chốt.

    Ngày đã chốt giữ nguyên. Hạn tiền về đã ghi trong lệnh cũ không tính lại.
    """
    rows = con.execute('''SELECT run_id, any_value(rules), max(day)
                          FROM sim_runs JOIN sim_daily USING (run_id) GROUP BY run_id''').fetchall()
    for run_id, raw, last in rows:
        rules = json.loads(raw)
        old, last = rules['holidays'], last.isoformat()
        merged = {y: [d for d in old.get(y, []) if f'{y}-{d}' <= last]
                     + [d for d in current.get(y, []) if f'{y}-{d}' > last]
                  for y in sorted(old.keys() | current.keys())}
        if merged != old:
            con.execute('UPDATE sim_runs SET rules=? WHERE run_id=?',
                        [store.encode(dict(rules, holidays=merged)), run_id])


def _decision(con, run_id, asset, at, action, budget, reason):
    con.execute('INSERT INTO sim_decisions VALUES (?,?,?,?,?,?)',
                [run_id, asset, at, action, budget, reason])


def _entry(cash, kind):
    account = Lot('0', 'CASH')
    account.post(kind, cash=cash)
    return account, account.events[0]


def _sell_orders(book, when):
    book.request_exit(when)
    journal = [(lot, event) for lot in book.lots for event in lot.events]
    for lot in book.lots:
        lot.events.clear()
    return journal


def _stress_books(con, run_id, rules, now, cutoff):
    if cutoff is None:
        for variant in stress.variants(rules):
            child = f"{run_id}:{variant['stress']}"
            capital = variant['capital_vnd']
            con.execute('INSERT INTO sim_runs VALUES (?,?,?,?,?,?,?)',
                        [child, 'stress', run_id, now, variant['version'], capital, store.encode(variant)])
            yield child, variant, {asset: Book(capital) for asset in variant['benchmarks']}, {}
        return
    # Chỉ nối tiếp sổ đã mở cùng đợt, không dựng lịch sử cho biến thể bị thiếu.
    rows = con.execute('''
        SELECT run_id, rules FROM sim_runs
        WHERE mode='stress' AND parent_id=? AND config_version=?
    ''', [run_id, rules['version']]).fetchall()
    for child, raw in rows:
        variant = json.loads(raw)
        states = store.at_cutoff(con, child, cutoff)
        if states.keys() == set(variant['benchmarks']):
            yield child, variant, {a: book for a, (_, book) in states.items()}, portfolio.restore(con, child)


def _advance(con, run_id, now, new_rules, observations=None):
    final = closing_day(now)
    prev = con.execute('SELECT mode, started_at, rules, parent_id FROM sim_runs WHERE run_id=?',
                       [run_id]).fetchone()
    if prev:
        mode, started, raw, parent = prev
        if mode == 'stress':
            raise ValueError('Sổ kiểm tra độ nhạy chỉ chạy cùng sổ dài hạn')
        rules = json.loads(raw)
        if new_rules is not None and rules != new_rules:
            raise ValueError('Luật đã chốt; dùng run_id mới')
        start = started.astimezone(VN).date()
        cutoff = con.execute('SELECT max(cutoff) FROM sim_daily WHERE run_id=?', [run_id]).fetchone()[0]
        last = cutoff.astimezone(VN).date()
        if last >= final:
            return 0
        day = last + timedelta(days=1)
    else:
        rules = new_rules if new_rules is not None else load_rules()
        if 'trial' in rules and observations is None:
            raise ValueError('Mở đợt bằng lệnh trials để kiểm tra đủ dữ liệu')
        mode, start = ('trial' if 'trial' in rules else 'hold'), final
        day = start
        cutoff = None
        if calendar(rules).missed(day, now):
            raise ValueError('Phiên kế tiếp đã mở cửa; mở sổ mới sau 15:15')
        con.execute('INSERT INTO sim_runs VALUES (?,?,NULL,?,?,?,?)',
                    [run_id, mode, stamp(now, day), rules['version'], rules['capital_vnd'], store.encode(rules)])
    cal = calendar(rules)
    if mode == 'trial' and rules['window'] == 'week':
        final = min(final, start + timedelta(days=rules['trial']['weekly_days']))
        if day > final:
            return 0
    reviews = portfolio.restore(con, run_id) if mode == 'trial' else {}
    capital = rules['capital_vnd']
    if prev:
        # Sổ thoát luôn yêu cầu bán mọi đơn vị còn lại. Do đó chỉ sổ đã
        # tất toán mới có trạng thái ok; không chép tiếp các ngày giữ tiền mặt.
        books = {asset: book for asset, (_, book) in store.at_cutoff(
            con, run_id, cutoff, pending_only=mode == 'exit').items()}
        if mode == 'exit' and not books:
            return 0
    else:
        books = {asset: Book(capital) for asset in rules['benchmarks']}
        if len(books) != len(rules['benchmarks']):
            raise ValueError('Đối chứng trùng mã')
    if not books:
        raise ValueError('Chưa cấu hình đối chứng')
    groups = [(run_id, rules, books, reviews)]
    if mode == 'trial' and rules['window'] == 'long' and 'evaluation' in rules['trial']:
        groups.extend(_stress_books(con, run_id, rules, stamp(now, day), cutoff))
    # Khi nâng cấp một đợt cũ, không dùng tin công bố sau giờ đã chốt của sổ gốc.
    cutoffs = {}
    if mode == 'exit' and 'trial' in rules:
        cutoffs = {d: (at.astimezone(VN), seen.astimezone(VN)) for d, at, seen in con.execute('''
            SELECT day, observed_at, coalesce(try_cast(inputs ->> 'known_at' AS TIMESTAMPTZ), observed_at)
            FROM sim_trial_days
            WHERE run_id=? AND day BETWEEN ? AND ? AND observed_at<=?
        ''', [parent, day, final, now]).fetchall()}
    count = 0
    while books and day <= final:
        if str(day.year) not in rules['holidays']:
            raise ValueError(f'Chưa có lịch nghỉ {day.year}')
        at, known = cutoffs.get(day) or (stamp(now, day), known_until(now, day))
        ctx = Context(con, at, cal, rules, known)
        market = evidence = None
        if mode == 'trial':
            key = (rules['version'], at)
            if observations is not None and key in observations:
                market = observations[key]
            else:
                market = admission.observe(ctx)
                if observations is not None:
                    observations[key] = market
            if day == start and admission.problems(market):
                raise ValueError('Không đủ nguồn để mở đợt chung')
            # Các cổng của toàn thị trường đã lưu tại strategy_inputs; giữ riêng
            # phễu, cờ ứng viên và dữ liệu ra quyết định theo đúng phiên bản.
            evidence = store.encode({k: v for k, v in market.items() if k != 'gates'} | {'known_at': known})
        count += len(books)  # Không cộng các bản kiểm tra độ nhạy vào số sổ chính.
        for name, frozen, accounts, prior in groups:
            if evidence is not None:
                con.execute('INSERT INTO sim_trial_days VALUES (?,?,?,?)', [name, day, at, evidence])
            account_ctx = ctx if name == run_id else Context(con, at, cal, frozen, known)
            _advance_books(account_ctx, name, mode, accounts, prior, market, day == start,
                           cal.missed(day, now))
        day += timedelta(days=1)
    return count


def _advance_books(ctx, run_id, mode, books, reviews, market, opening, missed):
    con, at, capital = ctx.con, ctx.now, ctx.rules['capital_vnd']
    closed = []
    for asset, book in books.items():
        managed = mode == 'trial' and asset in portfolio.PORTFOLIOS
        if opening and not managed:
            action = 'CASH' if asset == 'CASH' else 'BUY'
            _decision(con, run_id, asset, at, action, capital, 'Đối chứng độc lập, giữ đến khi tất toán')
            if action == 'BUY':
                book.buy(asset, capital, at)
        elif (not managed and mode != 'exit' and book.lots
              and (mode == 'hold' or not missed)
              and book.lots[0].meta.pop('retry_entry', False)):
            # Lệnh cũ bị từ chối: dùng hạn lệnh và báo giá mới, không khớp bù.
            _decision(con, run_id, asset, at, 'BUY', book.available, 'Thử lại lệnh mua chưa khớp')
            book.lots.clear()  # sổ đối chứng một lô chưa từng khớp
            book.buy(asset, book.available, at)
        account_ctx = portfolio.context(ctx, asset) if managed else ctx
        marks, events = book.advance(account_ctx)
        if managed:
            marks, more, reviews[asset], decision = portfolio.review(
                account_ctx, run_id, asset, book, marks, market, reviews.get(asset), missed)
            events.extend(more)
            _decision(con, run_id, asset, at, *decision)
        for lot, event in events:
            if event['kind'] != 'order_closed':
                continue
            detail = event['details']
            if (detail['status'] == 'rejected' and detail['side'] == 'BUY'
                    and not managed and mode != 'exit'):
                lot.meta['retry_entry'] = True
        if opening:
            events.insert(0, _entry(capital, 'capital'))
        if mode == 'exit':
            # Lệnh mua chưa hủy được, quyền về sau hoặc lệnh bán khớp một phần.
            events.extend(_sell_orders(book, at))
        result = book.snapshot(marks)
        if mode == 'exit' and milestones.settled(result):
            closed.append(asset)
        store.save(con, run_id, asset, ctx, capital, result, events)
    for asset in closed:
        del books[asset]


def run(con, run_id: str, now: datetime, rules=None) -> int:
    if now.tzinfo is None:
        raise ValueError('Cần giờ có múi giờ')
    store.init(con)
    now = now.astimezone(VN)
    store.atomic(con, refresh_holidays, (rules or load_rules())['holidays'])
    count = store.atomic(con, _advance, run_id, now, rules)
    advance_milestones(con, now, run_id)
    return count


def _fork(con, parent, child, cutoff=None):
    existing = con.execute('SELECT parent_id, started_at, mode FROM sim_runs WHERE run_id=?', [child]).fetchone()
    if existing:
        if existing[2] != 'exit' or existing[0] != parent or (cutoff is not None and existing[1] != cutoff):
            raise ValueError('Tên sổ đã được sử dụng')
        return 0
    source = con.execute("SELECT rules FROM sim_runs WHERE run_id=? AND mode IN ('hold','trial')", [parent]).fetchone()
    if not source:
        raise ValueError('Không tìm thấy sổ đối chứng')
    rules = json.loads(source[0])
    assets = rules['benchmarks']
    capital = rules['capital_vnd']
    if cutoff is None:
        cutoff = con.execute('SELECT max(cutoff) FROM sim_daily WHERE run_id=?', [parent]).fetchone()[0]
    states = store.at_cutoff(con, parent, cutoff)
    at = cutoff.astimezone(VN)
    ctx = Context(con, at, calendar(rules), rules)
    con.execute('INSERT INTO sim_runs VALUES (?,?,?,?,?,?,?)',
                [child, 'exit', parent, at, rules['version'], capital, source[0]])
    for asset in assets:
        positions, book = states[asset]
        _decision(con, child, asset, at, 'EXIT', 0, f'Tất toán thử từ {parent}')
        events = [_entry(book.cash, 'carry_cash')]
        for lot in book.lots:
            lot.meta.pop('retry_entry', None)
            # Mang số dư sang sổ con, không khớp lại giao dịch đã xảy ra ở sổ gốc.
            opening = Lot(lot.key, lot.asset)
            opening.post('carry_position', units=lot.units, claims=lot.receivables, meta=lot.meta)
            if lot.side:
                opening.post('order_opened', side=lot.side, placed=lot.placed,
                             budget=lot.reserved, inherited=True)
            events.extend((opening, e) for e in opening.events)
        events.extend(_sell_orders(book, at))
        marks = [Mark(**p['mark']) for p in positions]
        store.save(con, child, asset, ctx, capital, book.snapshot(marks), events)
    return len(assets)


def _advance_milestone(con, parent, child, cutoff, now):
    _fork(con, parent, child, cutoff)
    _advance(con, child, now, None)


def advance_milestones(con, now, parent=None):
    """Tất toán theo chỉ thị định trước; không ghi ngược vào sổ thử."""
    for source, child, cutoff in milestones.due(con, stamp(now, closing_day(now)), parent):
        store.atomic(con, _advance_milestone, source, child, cutoff, now)


def liquidate(con, parent: str, child: str) -> int:
    """Chụp sổ tại lần chốt mới nhất. Chạy run(child) các ngày sau đến khi tiền về."""
    return store.atomic(con, _fork, parent, child)
