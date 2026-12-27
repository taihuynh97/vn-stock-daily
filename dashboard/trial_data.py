"""Phép đọc theo mốc chốt, dùng được cả với DuckDB chỉ đọc."""
import json

from src.simulation import performance


NAMES = {
    'gia_tri': 'Cổ phiếu giá trị', 'tang_truong': 'Tăng trưởng chất lượng',
    'co_dinh': 'Phân bổ cố định', 'thich_ung': 'Phân bổ thích ứng',
    'giu_ty_trong_goc': 'Mua và giữ 50/30/20', 'etf_gia_tri': 'ETF theo vốn giá trị',
    'etf_tang_truong': 'ETF theo vốn tăng trưởng', 'E1VFVN30': 'ETF VN30',
    'CASH': 'Tiền mặt', 'ACB:1W': 'ACB 1 tuần', 'ACB:2W': 'ACB 2 tuần',
    'ACB:1M': 'ACB 1 tháng', 'ACB:3M': 'ACB 3 tháng', 'PNJ_RING': 'Nhẫn PNJ',
    'SJC': 'Vàng miếng SJC', 'VEOF': 'Quỹ cổ phiếu VEOF', 'VFF': 'Quỹ trái phiếu VFF',
}


def label(key):
    return NAMES.get(key, key or '—')


def report(con, run, day):
    run_id = run['run_id']
    rows = performance.summary(con, run_id, day)
    raw = con.execute('SELECT rules FROM sim_runs WHERE run_id=?', [run_id]).fetchone()[0]
    rules = json.loads(raw)
    if {r['book'] for r in rows} != set(rules['benchmarks']) or len({r['cutoff'] for r in rows}) != 1:
        return None
    lookup = {r['book']: r for r in rows}
    books = {k: lookup[k] for k in NAMES if k in lookup}
    books.update(lookup)
    info = dict(books=books, spec=rules.get('trial', {}), sessions=None, market={}, reviews={})
    if run['mode'] != 'trial':
        return info
    seen = con.execute('''
        SELECT count(*) FILTER (WHERE (inputs -> 'metrics' ->> 'first_seen_at') IS NOT NULL),
               arg_max(inputs, day) FILTER (WHERE day=?)
        FROM sim_trial_days WHERE run_id=? AND day<=?
    ''', [day, run_id, day]).fetchone()
    if not seen[1]:
        return None
    info.update(sessions=seen[0], market=json.loads(seen[1]))
    rows = con.execute('''
        SELECT r.book, d.reason, r.previous_target, r.target, r.actual_bps, r.next_review,
               r.flags, r.allocation, r.settling, r.before_bps
        FROM sim_reviews r JOIN sim_decisions d USING (run_id, book)
        WHERE r.run_id=? AND r.day=? AND (d.decided_at AT TIME ZONE 'Asia/Ho_Chi_Minh')::DATE=r.day
    ''', [run_id, day]).fetchall()
    for book, why, old, target, actual, due, flags, allocation, settling, before in rows:
        info['reviews'][book] = dict(reason=why, previous=json.loads(old), target=json.loads(target),
                                     actual=json.loads(actual), next_review=due, flags=json.loads(flags),
                                     allocation=json.loads(allocation), settling=settling, before=json.loads(before))
    return info


def history(con, run_id, day, book, comparison):
    return con.execute('''
        SELECT d.day, d.book, d.pnl * 100.0 / r.capital AS pct
        FROM sim_daily d JOIN sim_runs r USING(run_id)
        WHERE d.run_id=? AND d.day<=? AND d.book IN (?,?)
        ORDER BY d.day, d.book
    ''', [run_id, day, book, comparison]).df()


def _outcome(pnl):
    if pnl == 0:
        return 'hòa vốn'
    amount = f'{abs(pnl):,}'.replace(',', '.')
    return ('vẫn lỗ ' if pnl < 0 else 'lãi ') + amount + ' đ'


def verdict(rows):
    candidates = [r for r in rows if r['book'] in performance.ACTIVE]
    won = [f"{label(r['book'])} ({_outcome(r['pnl'])})" for r in candidates if r['decision'] == 'won']
    waiting = sum(r['decision'] == 'waiting' for r in candidates)
    if not candidates:
        return 'Chỉ có sổ đối chứng. Chưa mở đợt chiến lược cùng ngày.'
    if won:
        return 'Đạt tiêu chí kỳ này: ' + ', '.join(won) + (f'. Còn {waiting} sổ đang chờ.' if waiting else '.')
    if waiting:
        return f'Chưa thể kết luận. Còn {waiting} chiến lược chưa đủ dữ liệu.'
    return 'Không có chiến lược nào đạt đủ tiêu chí kỳ này.'
