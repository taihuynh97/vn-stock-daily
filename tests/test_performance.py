"""Dữ liệu giả lập, chốt từng sổ độc lập. Không dùng giá ngoài sổ."""
from datetime import date, datetime, timedelta
import json

import duckdb
import pytest

from dashboard import trial_data
from src.simulation import performance, store
from src.simulation.model import VN

START = datetime(2026, 12, 14, 18, tzinfo=VN)
D7 = date(2026, 12, 21)
NAMES = ['gia_tri', 'E1VFVN30']


def _point(db, run, book, day, total, status='ok'):
    at = START + timedelta(days=day)
    db.execute('''INSERT INTO sim_daily VALUES (?,?,?,?,?,0,?,0,0,0,?,?,?,?,?,'[]','[]')''',
               [run, book, at.date(), at, total, total, total, total, total - 1000, total - 1000, status])


@pytest.fixture
def db():
    with duckdb.connect() as con:
        store.init(con)
        rules = dict(benchmarks=NAMES, window='week', trial=dict(max_cash_days=7, max_drawdown_pct=10,
                                                               benchmarks={'gia_tri': 'E1VFVN30'}))
        con.execute("INSERT INTO sim_runs VALUES ('r','trial',NULL,?,'v',1000,?)", [START, json.dumps(rules)])
        con.execute("INSERT INTO sim_runs VALUES ('r:D+7','exit','r',?,'v',1000,?)", [START + timedelta(days=7), json.dumps(rules)])
        for i, value in enumerate([1000, 1100, 990, 1040, 1040, 1050, 1060, 1070]):
            _point(con, 'r', 'gia_tri', i, value)
            _point(con, 'r', 'E1VFVN30', i, 1000)
            con.execute('''INSERT INTO sim_trial_days VALUES ('r', ?, ?, ?)''',
                        [(START + timedelta(days=i)).date(), START + timedelta(days=i),
                         json.dumps({'metrics': {'first_seen_at': '2026-12-14T18:00:00+07:00' if i not in (5, 6) else None}})])
        _point(con, 'r:D+7', 'gia_tri', 7, 1030, 'pending')
        _point(con, 'r:D+7', 'E1VFVN30', 8, 995)
        yield con


def active(db, day=D7):
    return next(r for r in performance.summary(db, 'r', day) if r['book'] == 'gia_tri')


def test_cash_date_invalidates_cache_without_mutating_held_return(db):
    first, = performance.catalog(db)
    info = trial_data.report(db, first, D7)
    assert info['sessions'] == 6
    r = info['books']['gia_tri']
    assert r['return_pct'] == 7 and r['excess'] == 70 and r['drawdown_pct'] == 10
    assert r['final_cash'] is None and r['exit_pending'] and r['decision'] == 'waiting'
    _point(db, 'r:D+7', 'gia_tri', 14, 1030)
    new, = performance.catalog(db)
    assert first['cutoff'] == new['cutoff'] and first['last_exit'] < new['last_exit']
    row = active(db)
    assert row['decision'] == 'won' and row['cash_days'] == 7 and row['exit_excess'] == 35
    assert row['pnl'] == 70 and row['exit_available'] == 1030
    assert active(db, D7 - timedelta(days=1))['decision'] == 'waiting'
    assert not performance.summary(db, 'r', D7 + timedelta(days=7))


def test_beating_a_losing_peer_is_not_a_profit(db):
    _point(db, 'r:D+7', 'gia_tri', 10, 960)
    db.execute("UPDATE sim_daily SET total=995, pnl=-5 WHERE run_id='r' AND book='gia_tri' AND day=?", [D7])
    db.execute("UPDATE sim_daily SET total=950, pnl=-50 WHERE run_id='r' AND book='E1VFVN30' AND day=?", [D7])
    assert 'vẫn lỗ 5 đ' in trial_data.verdict([active(db)])


@pytest.mark.parametrize('failure', ['late', 'drawdown', 'tie', 'missing_peer', 'stale', 'gap'])
def test_no_false_winners(db, failure):
    _point(db, 'r:D+7', 'gia_tri', 15 if failure == 'late' else 10, 1060)
    if failure == 'drawdown':
        db.execute("UPDATE sim_daily SET total=980 WHERE book='gia_tri' AND day='2026-12-16'")
    if failure == 'tie':
        db.execute("UPDATE sim_daily SET total=1070, pnl=70 WHERE book='E1VFVN30' AND day=?", [D7])
    if failure == 'missing_peer':
        db.execute("DELETE FROM sim_daily WHERE book='E1VFVN30' AND day=?", [D7])
        assert performance.catalog(db)[0]['latest'] == D7 - timedelta(days=1)
    if failure == 'stale':
        db.execute("UPDATE sim_daily SET status='unconfirmed' WHERE book='E1VFVN30' AND day=?", [D7])
    if failure == 'gap':
        db.execute("DELETE FROM sim_daily WHERE day='2026-12-16'")
    row = active(db)
    if failure in ('late', 'drawdown', 'tie'):
        assert row['decision'] == 'lost'
        assert 'Không có chiến lược' in trial_data.verdict([row])
    else:
        assert row['decision'] == 'waiting'
        assert 'Chưa thể kết luận' in trial_data.verdict([row])


def test_no_tables_and_too_early():
    with duckdb.connect() as con:
        assert performance.catalog(con) == []
    opened = date(2026, 12, 31)
    assert performance.period_day(opened, opened, 'D+7') == date(2027, 1, 7)
    assert performance.period_day(opened, opened, 'D+14') == date(2027, 1, 14)
    assert performance.period_day(date(2027, 1, 31), opened, '1 tháng') == date(2027, 2, 28)
    assert performance.period_day(opened, opened, '12 tháng') == date(2027, 12, 31)
