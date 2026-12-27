"""Từ ảnh Phase 1 tới sổ thật trong DuckDB, không lấy dữ liệu ngoài."""
from copy import deepcopy
from datetime import datetime, timedelta
import json

import duckdb
import pytest

from src import strategy_assets, strategy_snapshot, warehouse
from src.simulation import engine, trials
from src.simulation.model import VN
from tests.conftest_mart import build_fake_mart

FRI = datetime(2026, 8, 7, 18, tzinfo=VN)
MON = FRI + timedelta(days=3)


@pytest.fixture
def db(tmp_path):
    path = str(tmp_path / 'trial.duckdb')
    build_fake_mart(path)
    with duckdb.connect(path) as con:
        warehouse.init_warehouse(con)
        strategy_assets.init_assets(con)
        strategy_snapshot.init_snapshots(con)
        con.execute('''
            ALTER TABLE dim_stock ADD COLUMN sessions_1y BIGINT DEFAULT 200;
            CREATE OR REPLACE TABLE fct_index_daily AS
                SELECT 'VNINDEX' index_code, DATE '2026-08-07'-i::INT trade_date, 1000 AS close
                FROM range(1,201) t(i);
            CREATE OR REPLACE TABLE fct_price_daily AS
                SELECT symbol, price_as_of trade_date, last_close AS close, last_close AS adj_close,
                       last_close AS open, last_close AS high, last_close AS low, last_close AS ref_price,
                       1000000 AS volume, 18000 AS ma50 FROM mart_stock_scorecard;
        ''')
        yield con


@pytest.fixture
def rules():
    cfg = trials.load_trial_rules()
    cfg['trial']['min_breadth_count'] = 2
    return cfg


def inputs(db, at, *, weak=False, gold=True):
    day = at.date()
    db.execute('UPDATE mart_stock_scorecard SET price_as_of=?', [day])
    db.execute('UPDATE fct_price_daily SET trade_date=?, ma50=?', [day, 100000 if weak else 18000])
    db.execute("INSERT INTO fct_index_daily VALUES ('VNINDEX',?,?)", [day, 900 if weak else 1100])
    strategy_snapshot.snapshot(db, at)
    db.execute("INSERT INTO raw_etf_prices VALUES ('E1VFVN30',?,'board',20000,20100,19900,20000,1000000,'e',?)", [day, at])
    if gold:
        for p in ('Vàng miếng SJC 999.9', 'Nhẫn Trơn PNJ 999.9'):
            db.execute("INSERT INTO raw_gold_quotes VALUES (?, 'Hồ Chí Minh', ?, 14000000, 14300000,'p',?)",
                       [p, at.replace(hour=9), at])
    for term in ['1W', '2W', '1M', '3M']:
        db.execute("INSERT INTO raw_deposit_rates VALUES (?, 'online_lck', ?, 3.65, 10000000, 200000000, 'r', 'a', ?)", [day, term, at])
    db.execute("INSERT INTO raw_deposit_rates VALUES (?, 'demand', 'demand', 0.1, NULL, NULL, NULL, 'a', ?)", [day, at])
    for symbol, frequency in [('VEOF', 'Hằng ngày (từ thứ 2 đến thứ 6)'),
                              ('VFF', '2 lần/tuần vào ngày thứ Ba và thứ Năm hằng tuần')]:
        db.execute('''INSERT INTO raw_fund_terms VALUES (?, ?, ?, 100000, 1, 0, 0, ?, 'f', ?)''',
                   [day, symbol, frequency, '[{"from_day":1,"to_day":null,"fee_pct":2}]', at])
        db.execute("INSERT INTO raw_fund_nav VALUES (?, ?, 10000,'f',?)", [symbol, day - timedelta(days=1), at])


def target(db, run, book):
    return json.loads(db.execute('''SELECT target FROM sim_reviews WHERE run_id=? AND book=?
                                    ORDER BY day DESC LIMIT 1''', [run, book]).fetchone()[0])


def start(db, rules, at=FRI):
    counts, issues = trials.schedule(db, at, rules)
    assert not issues
    assert sorted(counts.values()) == [16, 16]
    return next(k for k in counts if k.endswith(':long'))


def test_opening_weights_frozen_eligibility_weekly_and_retry(db, rules, capsys):
    inputs(db, FRI)
    inputs(db, MON, weak=True)  # Kho đã có phiên sau, không dùng để quyết định thứ Sáu.
    run = start(db, rules)
    assert target(db, run, 'gia_tri') == {'AAA': 10}
    assert target(db, run, 'etf_gia_tri') == {'E1VFVN30': 10}
    assert target(db, run, 'thich_ung') == {'E1VFVN30': 70, 'ACB:1M': 10, 'PNJ_RING': 20}
    assert target(db, run, 'co_dinh') == target(db, run, 'giu_ty_trong_goc') == {
        'E1VFVN30': 50, 'ACB:1M': 30, 'PNJ_RING': 20}
    assert db.execute('''SELECT count(*), count(DISTINCT cutoff), min(total), max(total)
                         FROM sim_daily JOIN sim_runs USING (run_id)
                         WHERE mode='trial' ''').fetchone() == (32, 1, 100_000_000, 100_000_000)
    assert db.execute("SELECT count(*) FROM sim_orders WHERE asset='VCB'").fetchone()[0] == 0
    trials.describe(db, run)
    assert 'thich_ung | ALLOCATE' in capsys.readouterr().out
    counts, _ = trials.schedule(db, FRI.replace(hour=21), rules)
    assert not any(counts.values())
    assert db.execute("""SELECT count(*) FROM sim_reviews JOIN sim_runs USING (run_id)
                         WHERE mode='trial'""").fetchone()[0] == 14
    counts, issues = trials.schedule(db, MON, rules)
    assert not issues and len(counts) == 3
    weekly = next(k for k in counts if k.endswith('W33'))
    assert target(db, weekly, 'thich_ung')['E1VFVN30'] == 30
    assert target(db, run, 'thich_ung')['E1VFVN30'] == 70  # không giao dịch vì tín hiệu hàng ngày
    assert db.execute("SELECT sum(units_delta) FROM sim_ledger WHERE run_id=? AND book='gia_tri' AND asset='AAA'", [run]).fetchone()[0] == 400
    assert db.execute("SELECT count(*) FROM sim_daily WHERE available<0 OR available+reserved<>cash").fetchone()[0] == 0
    assert engine.liquidate(db, run, 'copy') == 16
    assert db.execute("SELECT count(*) FROM sim_orders WHERE run_id=? AND side='SELL'", [run]).fetchone()[0] == 0


def test_empty_screen_and_changed_config_do_not_rewrite(db, rules):
    db.execute('UPDATE mart_stock_scorecard SET pe_current=200')
    inputs(db, FRI)
    run = start(db, rules)
    assert db.execute("SELECT count(*) FROM sim_orders WHERE book IN ('gia_tri','tang_truong','etf_gia_tri','etf_tang_truong')").fetchone()[0] == 0
    assert db.execute("SELECT action FROM sim_decisions WHERE book='gia_tri' AND run_id=?", [run]).fetchone() == ('EMPTY',)
    changed = deepcopy(rules)
    changed['trial']['bull_pct'] = 60
    with pytest.raises(ValueError, match='version'):
        trials.schedule(db, FRI, changed)
    changed['version'] = 'next'
    counts, _ = trials.schedule(db, FRI, changed)
    assert counts[run] == 0 and counts['trial:next:long'] == 16
    assert target(db, 'trial:next:long', 'thich_ung')['E1VFVN30'] == 60
    assert target(db, run, 'thich_ung')['E1VFVN30'] == 70


def test_published_holidays_reach_open_runs_without_new_version(db, rules):
    """Không có việc này, đợt mở năm 2027 dừng ngày 1/1/2028, trước khi đủ 12 tháng."""
    inputs(db, FRI)
    run = start(db, rules)
    later = deepcopy(rules)
    later['holidays']['2026'] = ['08-07', '08-11', *later['holidays']['2026'][-4:]]
    later['holidays']['2028'] = ['01-01']
    inputs(db, MON)
    counts, issues = trials.schedule(db, MON, later)
    assert not issues and counts[run] == 48  # nối tiếp đợt cũ, không mở lại
    stored = db.execute('SELECT run_id, rules FROM sim_runs').fetchall()
    assert len(stored) == 5  # dài hạn, hai bản độ nhạy, hai nhóm tuần
    for name, raw in stored:
        saved = json.loads(raw)['holidays']
        assert saved['2028'] == ['01-01'] and '08-11' in saved['2026']
        if 'W33' not in name:
            assert '08-07' not in saved['2026']  # phiên đã chốt không bị viết lại
    tuesday = MON + timedelta(days=1)
    assert trials.schedule(db, tuesday, later)[1] == ['Ngoài phiên giao dịch']
    assert engine.run(db, run, datetime(2026, 8, 12, 18, tzinfo=VN), None) == 16


def _seen_later(db, at, delay):
    for table in ('strategy_sessions', 'raw_etf_prices', 'raw_gold_quotes', 'raw_deposit_rates',
                  'raw_fund_terms', 'raw_fund_nav'):
        db.execute(f'UPDATE {table} SET first_seen_at=? WHERE first_seen_at=?', [at + delay, at])


def _books(db):
    return (db.execute('''SELECT run_id, book, day, cash, reserved, receivable, total, exit_value, pnl, status
                          FROM sim_daily ORDER BY ALL''').fetchall(),
            db.execute('''SELECT run_id, book, day, seq, asset, kind, cash_delta, units_delta, fee, tax
                          FROM sim_ledger ORDER BY ALL''').fetchall())


def test_late_cron_gives_same_books_as_on_time(db, rules, tmp_path):
    """Lịch GitHub trễ qua nửa đêm: cùng quyết định, cùng khớp, cùng số dư."""
    days = [FRI, MON, MON + timedelta(days=1), MON + timedelta(days=2)]
    for at in days:
        inputs(db, at)
        assert not trials.schedule(db, at, rules)[1]
    expected = _books(db)
    for table in ('sim_runs', 'sim_decisions', 'sim_ledger', 'sim_daily', 'sim_trial_days', 'sim_reviews'):
        db.execute(f'DELETE FROM {table}')
    delay = timedelta(hours=8)  # 02:00 hôm sau
    for at in days:
        _seen_later(db, at, delay)
        assert not trials.schedule(db, at + delay, rules)[1]
        assert not any(trials.schedule(db, at + delay + timedelta(hours=1), rules)[0].values())
    assert _books(db) == expected
    assert db.execute('SELECT count(*) FROM sim_daily WHERE cutoff::DATE<>day').fetchone()[0] == 0


def test_no_decision_once_next_session_opened(db, rules):
    inputs(db, FRI)
    run = start(db, rules)
    inputs(db, MON)
    morning = MON.replace(hour=10) + timedelta(days=1)
    # Thứ Hai mất ảnh cả đêm: đợi đến khi hết hạn quyết định mới chốt, không khóa sớm.
    db.execute('DELETE FROM strategy_sessions WHERE trade_date=?', [MON.date()])
    counts, issues = trials.schedule(db, MON.replace(hour=23), rules)
    last = lambda: db.execute('SELECT max(day) FROM sim_daily WHERE run_id=?', [run]).fetchone()[0]  # noqa: E731
    assert issues and last() == (MON - timedelta(days=1)).date()  # cuối tuần còn sót vẫn hạch toán
    counts, issues = trials.schedule(db, morning, dict(rules, version='next'))
    assert last() == MON.date() and issues
    assert not any(name.startswith('trial:next') for name in counts)
    with pytest.raises(ValueError, match='sau 15:15'):
        engine.run(db, 'new', morning, dict(engine.load_rules(), benchmarks=['CASH']))


def test_no_opening_on_incomplete_data_or_future_revision(db, rules):
    inputs(db, FRI, gold=False)
    db.execute("INSERT INTO raw_gold_quotes VALUES ('Nhẫn Trơn PNJ 999.9','Hồ Chí Minh',?,14000000,14300000,'p',?)", [FRI, MON])
    assert not trials.schedule(db, FRI, rules)[0]
    assert not trials.schedule(db, FRI.replace(hour=22), rules)[0]
    assert db.execute('SELECT count(*) FROM sim_orders').fetchone()[0] == 0
    inputs(db, MON)
    start(db, rules, MON)
    assert db.execute('SELECT min(day) FROM sim_daily').fetchone()[0] == MON.date()


def test_missing_source_after_open_and_daily_gate(db, rules):
    inputs(db, FRI)
    run = start(db, rules)
    db.execute("UPDATE mart_stock_scorecard SET risk_gate='doc_tin_truoc' WHERE symbol='AAA'")
    inputs(db, MON, gold=False)
    counts, issues = trials.schedule(db, MON.replace(hour=22), rules)
    assert issues and len(counts) == 2
    assert db.execute("SELECT count(*) FROM sim_ledger WHERE kind='gold_buy'").fetchone()[0] == 0
    row = db.execute("SELECT flags FROM sim_reviews WHERE run_id=? AND day=? AND book='gia_tri'", [run, MON.date()]).fetchone()
    assert json.loads(row[0]) == {'AAA': 'doc_tin_truoc'}
    assert db.execute("SELECT count(*) FROM sim_orders WHERE book='gia_tri' AND run_id=?", [run]).fetchone()[0] == 1


def test_missing_breadth_on_maturity_preserves_target_and_waits(db, rules):
    inputs(db, FRI)
    run = start(db, rules)
    inputs(db, MON)
    engine.run(db, run, MON)
    due = FRI + timedelta(days=31)
    inputs(db, due, weak=True)
    db.execute('UPDATE strategy_sessions SET vnindex_ma200=NULL WHERE trade_date=?', [due.date()])
    engine.run(db, run, due)
    assert target(db, run, 'thich_ung')['E1VFVN30'] == 70
    assert db.execute("SELECT action FROM sim_decisions WHERE run_id=? AND book='thich_ung' ORDER BY decided_at DESC LIMIT 1", [run]).fetchone() == ('WAIT',)
    assert db.execute("SELECT count(*) FROM sim_ledger WHERE run_id=? AND kind='deposit_early_exit'", [run]).fetchone()[0] == 0
    assert db.execute("SELECT count(*) FROM sim_ledger WHERE run_id=? AND book='giu_ty_trong_goc' AND kind='deposit_renewed'", [run]).fetchone()[0] == 1
    recovery = due + timedelta(days=1)
    inputs(db, recovery, weak=True)
    engine.run(db, run, recovery)
    assert target(db, run, 'thich_ung')['E1VFVN30'] == 30
    assert db.execute("SELECT side,asset FROM sim_orders WHERE run_id=? AND book='thich_ung' AND status='pending'", [run]).fetchall() == [('SELL', 'E1VFVN30')]
    for delta in (1, 2, 3):
        later = recovery + timedelta(days=delta)
        inputs(db, later, weak=True)
        engine.run(db, run, later)
        row = db.execute("""SELECT count(*) FROM sim_ledger WHERE run_id=? AND book='thich_ung'
                            AND kind='deposit_opened' AND day>=?""", [run, recovery.date()]).fetchone()
        assert row[0] == int(delta == 3)  # chỉ khóa sổ sau khi tiền bán ETF về T+2


def test_week_stops_after_fourteen_calendar_days(db, rules):
    inputs(db, FRI)
    start(db, rules)
    week = db.execute("SELECT run_id FROM sim_runs WHERE run_id LIKE '%W32'").fetchone()[0]
    engine.run(db, week, FRI + timedelta(days=17))
    assert db.execute('SELECT max(day),count(*) FROM sim_trial_days WHERE run_id=?', [week]).fetchone() == (
        FRI.date() + timedelta(days=14), 15)
    assert engine.run(db, week, FRI + timedelta(days=18)) == 0
