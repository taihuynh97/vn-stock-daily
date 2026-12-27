"""Đọc sổ đã chốt; không định giá lại bằng dữ liệu của ngày xem báo cáo."""
from datetime import date, timedelta
import json

import duckdb

from .milestones import settled
from .model import VN

ACTIVE = ('gia_tri', 'tang_truong', 'co_dinh', 'thich_ung')
MILESTONES = (7, 14)


def _records(cursor):
    fields = [d[0] for d in cursor.description]
    return [dict(zip(fields, row)) for row in cursor.fetchall()]


def catalog(con):
    """Khóa cache gồm cả lần cập nhật tiền về, không chỉ lần chốt sổ gốc."""
    try:
        return _records(con.execute('''
            WITH days AS (
                SELECT run_id, day, min(cutoff) cutoff, count(*) books
                FROM sim_daily GROUP BY run_id, day HAVING min(cutoff)=max(cutoff)
            ), exits AS (
                SELECT r.parent_id, max(d.cutoff) last_exit, count(*) exit_rows
                FROM sim_runs r JOIN sim_daily d USING(run_id) WHERE r.mode='exit'
                GROUP BY r.parent_id
            )
            SELECT r.run_id, r.mode, r.config_version, r.capital,
                   (r.started_at AT TIME ZONE 'Asia/Ho_Chi_Minh')::DATE AS opened,
                   r.rules ->> 'window' AS cohort, max(d.day) AS latest, max(d.cutoff) AS cutoff,
                   e.last_exit, e.exit_rows
            FROM sim_runs r JOIN days d USING(run_id)
            LEFT JOIN exits e ON e.parent_id=r.run_id
            WHERE r.mode IN ('hold','trial') AND d.books=json_array_length(r.rules,'$.benchmarks')
            GROUP BY ALL ORDER BY r.mode DESC, cohort, opened DESC, r.run_id DESC
        '''))
    except duckdb.CatalogException:
        return []  # kho chưa chạy bước ghi sổ


def _exits(con, parent, day, age):
    if age not in MILESTONES:
        return {}
    rows = _records(con.execute('''
        SELECT d.* FROM sim_daily d JOIN sim_runs r USING(run_id)
        WHERE r.run_id=? AND r.parent_id=? AND r.mode='exit'
          AND (r.started_at AT TIME ZONE 'Asia/Ho_Chi_Minh')::DATE=?
        QUALIFY row_number() OVER (PARTITION BY d.book ORDER BY d.day DESC)=1
    ''', [f'{parent}:D+{age}', parent, day]))
    return {r['book']: r for r in rows}


def _score(row, peer, spec, age):
    if row['book'] not in ACTIVE:
        return 'control', 'Đối chứng'
    if age not in MILESTONES:
        return 'waiting', 'Chỉ xét thắng tại D+7 và D+14'
    if not peer or 'max_drawdown_pct' not in spec or 'max_cash_days' not in spec:
        return 'waiting', 'Chưa chốt chuẩn hoặc giới hạn trước khi mở sổ'
    if row['excess'] is None or row['drawdown_pct'] is None or peer['drawdown_pct'] is None:
        return 'waiting', 'Giá, lịch sử hoặc chuẩn chưa đồng bộ'
    if row['exit_pending'] or peer['exit_pending']:
        return 'waiting', 'Chưa nhận đủ tiền của cả hai sổ'
    if row['drawdown_pct'] > spec['max_drawdown_pct']:
        return 'lost', 'Vượt giới hạn sụt giảm'
    if row['cash_days'] > spec['max_cash_days']:
        return 'lost', 'Nhận đủ tiền quá hạn'
    if row['excess'] == 0:
        return 'lost', 'Bằng chuẩn, chưa tách được lợi thế'
    if row['excess'] < 0:
        return 'lost', 'Không vượt chuẩn khi giữ'
    return 'won', 'Vượt chuẩn khi giữ, đạt giới hạn rủi ro và thời gian rút'


def summary(con, run_id: str, day: date) -> list[dict]:
    run = con.execute('SELECT started_at, capital, rules FROM sim_runs WHERE run_id=?', [run_id]).fetchone()
    if not run:
        return []
    start, capital, raw = run
    rules = json.loads(raw)
    spec = rules.get('trial', {})
    opened = start.astimezone(VN).date()
    age = (day - opened).days
    exits = _exits(con, run_id, day, age)
    points = _records(con.execute('''
        WITH curve AS (
            SELECT book, day, status, total, greatest(?, max(total) FILTER (WHERE status!='unconfirmed')
                OVER (PARTITION BY book ORDER BY day)) AS peak
            FROM sim_daily WHERE run_id=? AND day BETWEEN ? AND ?
        ), risk AS (
            SELECT book, count(*) n, max((peak-total)*100.0/peak)
                FILTER (WHERE status!='unconfirmed') AS drawdown_pct,
                count(*) FILTER (WHERE total IS NULL OR status='unconfirmed') AS gaps
            FROM curve GROUP BY book
        )
        SELECT d.*, a.drawdown_pct, a.n, a.gaps FROM sim_daily d JOIN risk a USING(book)
        WHERE d.run_id=? AND d.day=? ORDER BY d.book
    ''', [capital, run_id, opened, day, run_id, day]))
    by_book = {}
    for row in points:
        name = row['book']
        pos = json.loads(row.pop('positions'))
        row['warnings'] = json.loads(row['warnings'])
        as_of = [p['mark']['as_of'] for p in pos if p['mark']['value'] and p['mark']['as_of']]
        row['oldest_price'] = date.fromisoformat(min(as_of)) if as_of else None
        if row['n'] != age + 1 or row['gaps']:
            row['drawdown_pct'] = None
        out = exits.get(name)
        paid = bool(out and settled(out))
        row.update(peer=spec.get('benchmarks', {}).get(name),
                   return_pct=100 * row['pnl'] / capital if row['pnl'] is not None else None,
                   capital=capital, exit_pending=not paid,
                   exit_day=out['day'] if out else None,
                   exit_available=out['available'] if out else None,
                   exit_receivable=out['receivable'] if out else None,
                   final_cash=out['cash'] if paid else None,
                   cash_day=out['day'] if paid else None,
                   cash_days=(out['day'] - day).days if paid else None)
        by_book[name] = row
    for r in points:
        peer = by_book.get(r['peer'])
        r['excess'] = r['exit_excess'] = None
        if peer and r['cutoff'] == peer['cutoff']:
            synchronized = (not r['oldest_price'] or not peer['oldest_price']
                            or r['oldest_price'] == peer['oldest_price'])
            if synchronized and all(p['status'] == 'ok' and p['pnl'] is not None for p in (r, peer)):
                r['excess'] = r['pnl'] - peer['pnl']
            if not r['exit_pending'] and not peer['exit_pending']:
                r['exit_excess'] = r['final_cash'] - peer['final_cash']
        r['decision'], r['reason'] = _score(r, peer, spec, age)
    return points


def period_day(opened, latest, period):
    """Mốc lịch tính từ lúc cấp vốn; không lùi sang phiên khác nếu chưa đến hạn."""
    if period == 'Từ đầu':
        return latest
    if period in ('D+7', 'D+14'):
        return opened + timedelta(days=int(period[2:]))
    from calendar import monthrange
    y, m = divmod(opened.month - 1 + int(period.split()[0]), 12)
    return date(opened.year + y, m + 1, min(opened.day, monthrange(opened.year + y, m + 1)[1]))
