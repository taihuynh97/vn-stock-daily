"""Một năm sổ giả lập: kỳ không chồng lấn, không nhìn trước, và chỉ kết luận khi đủ bằng chứng."""
from datetime import date, datetime, timedelta
import json
from math import prod

import duckdb
import pandas as pd
import pytest

from src.simulation import evaluation, store, windows
from src.simulation.model import VN

OPEN = datetime(2026, 1, 5, 18, tzinfo=VN)
YEAR = date(2027, 1, 5)
DAYS = 380
CAPITAL = 100_000_000
PLAN = dict(train_months=3, validation_months=6, holdout_months=3, min_regimes=2, min_starts=3, min_coverage_pct=90)
RULES = dict(window='long', benchmarks=['gia_tri', 'E1VFVN30'], holidays={},
             trial=dict(benchmarks={'gia_tri': 'E1VFVN30'}, max_drawdown_pct=10, max_cash_days=7, evaluation=PLAN))


def _run(db, run, mode, opened, rules, parent=None):
    db.execute('INSERT INTO sim_runs VALUES (?,?,?,?,?,?,?)', [run, mode, parent, opened, 'v1', CAPITAL, json.dumps(rules)])


def _rows(run, opened, ages, own, peer=lambda n: 0):
    for n in ages:
        at = opened + timedelta(days=n)
        for book, curve in (('gia_tri', own), ('E1VFVN30', peer)):
            total = CAPITAL + curve(n)
            yield (run, book, at.date(), at, total, 0, total, 0, 0, 0, total, total,
                   total - CAPITAL, total - CAPITAL, 'ok', '[]', '[]')


def _save(db, rows):
    frame = pd.DataFrame(list(rows))  # noqa: F841 - DuckDB đọc biến cục bộ
    db.execute('INSERT INTO sim_daily SELECT * FROM frame')


def _steady(n):
    return n * 20_000


@pytest.fixture
def db():
    with duckdb.connect() as con:
        con.execute("SET TimeZone='Asia/Ho_Chi_Minh'")
        store.init(con)
        rows = []
        _run(con, 'L', 'trial', OPEN, RULES)
        rows += _rows('L', OPEN, range(DAYS), _steady)
        for name in evaluation.SCENARIOS:
            _run(con, f'L:{name}', 'stress', OPEN, dict(RULES, stress=name), 'L')
            rows += _rows(f'L:{name}', OPEN, range(DAYS), lambda n: n * 15_000)
        for week in range(52):
            opened, run = OPEN + timedelta(days=7 * week), f'W{week}'
            _run(con, run, 'trial', opened, dict(RULES, window='week'))
            rows += _rows(run, opened, (7, 14), _steady)
            for age in (7, 14):
                at = opened + timedelta(days=age)
                _run(con, f'{run}:D+{age}', 'exit', at, RULES, run)
                rows += _rows(f'{run}:D+{age}', at, (3,), lambda n: 0)
        _save(con, rows)
        con.execute('''INSERT INTO sim_trial_days
            SELECT run_id, day, cutoff, json_object('regime', CASE WHEN month(day)%2=0 THEN 'bull' ELSE 'bear' END)
            FROM sim_daily JOIN sim_runs USING (run_id) WHERE mode<>'exit' AND book='gia_tri' ''')
        yield con


def outcome(db, through=YEAR):
    return evaluation.evaluate(db, 'L', through)['books']['gia_tri']


def test_consistent_edge_passes_only_after_full_plan(db):
    early = outcome(db, YEAR - timedelta(days=1))
    assert early['status'] == 'pending' and 'Mới có 11/12 tháng trọn kỳ' in early['reasons']
    row = outcome(db)
    assert (row['status'], row['reasons'], row['failed']) == ('passed', [], [])
    assert [f['stage'] for f in row['folds']] == ['validation'] * 6 + ['holdout'] * 3
    # Cả đoạn cuối dùng một quyết định đã khóa trước khi đoạn đó bắt đầu.
    assert {f['locked_at'] for f in row['folds'][-3:]} == {row['folds'][6]['start']}
    assert all(f['locked_at'] <= f['start'] for f in row['folds'])
    assert row['stress']['cost2']['delta_pct'] < 0
    assert row['worst_wait'] == 3


def test_windows_chain_without_overlap_or_drift(db):
    months = windows.measure(db, 'L', YEAR, 1)
    assert len(months) == 12 and all(a['end'] == b['start'] for a, b in zip(months, months[1:]))
    whole, = windows.measure(db, 'L', YEAR, 0)
    assert prod(1 + m['return_pct'] / 100 for m in months) == pytest.approx(1 + whole['return_pct'] / 100)
    assert [(s, e) for s, e in windows._periods(date(2027, 1, 31), date(2027, 3, 31), 1)] == [
        (date(2027, 1, 31), date(2027, 2, 28)), (date(2027, 2, 28), date(2027, 3, 31))]
    assert {m: len(rows) for m, rows in windows.measure_all(db, 'L', YEAR).items()} == {0: 1, 1: 12, 3: 4, 6: 2, 12: 1}


def test_later_data_never_changes_earlier_verdict(db):
    at = date(2026, 8, 20)
    before = evaluation.evaluate(db, 'L', at)
    db.execute("UPDATE sim_daily SET total=total//2, cash=cash//2, available=available//2, pnl=-1 WHERE day>?", [at])
    db.execute("UPDATE sim_trial_days SET inputs='{}' WHERE day>?", [at])
    assert evaluation.evaluate(db, 'L', at) == before


def test_pending_orders_and_missed_boundary_do_not_void_month(db):
    """Ngày xét lại hằng tháng trùng mốc đo: có lệnh chờ là bình thường."""
    db.execute("UPDATE sim_daily SET status='pending' WHERE run_id='L' AND day=DATE '2026-04-05'")
    db.execute("UPDATE sim_daily SET status='unconfirmed' WHERE run_id='L' AND day=DATE '2026-06-05'")
    assert outcome(db)['status'] == 'passed'
    months = windows.measure(db, 'L', YEAR, 1)
    whole, = windows.measure(db, 'L', YEAR, 0)
    assert prod(1 + m['return_pct'] / 100 for m in months) == pytest.approx(1 + whole['return_pct'] / 100)


def test_long_outage_blocks_conclusion(db):
    db.execute("DELETE FROM sim_daily WHERE run_id='L' AND book='E1VFVN30' AND day BETWEEN '2026-07-10' AND '2026-07-20'")
    row = outcome(db)
    assert row['status'] == 'pending' and row['horizons'][1]['count'] == 11
    bad, = [m for m in row['periods'][1] if not m['valid']]
    assert bad['excess_pct'] is None and bad['coverage_pct'] < 90 and 'ngày có định giá' in bad['reason']


def _bend(db, run, since, slope):
    """Đảo chiều từ một ngày, giữ nguyên quá khứ."""
    pivot = (since - OPEN.date()).days
    db.execute("DELETE FROM sim_daily WHERE run_id=? AND day>?", [run, since])
    _save(db, _rows(run, OPEN, range(pivot + 1, DAYS), lambda n: _steady(pivot) + (n - pivot) * slope))


def test_reversal_in_holdout_and_after(db):
    _bend(db, 'L', date(2026, 10, 5), -20_000)
    row = outcome(db)
    assert row['status'] == 'failed' and row['failed'] == ['Không qua đoạn cuối độc lập']


def test_drawdown_costs_regimes_and_slow_cash(db):
    _bend(db, 'L:cost2', OPEN.date(), -5_000)
    assert outcome(db)['failed'] == ['Không bền khi phí gấp đôi']
    db.execute("DELETE FROM sim_runs WHERE run_id='L:delay1'")
    assert 'Chưa đủ tháng để thử khớp trễ' in outcome(db)['reasons']
    db.execute("UPDATE sim_trial_days SET inputs='{\"regime\":\"bull\"}'")
    assert 'Mới gặp 1/2 trạng thái thị trường ngoài mẫu' in outcome(db)['reasons']
    db.execute('''UPDATE sim_daily SET day=day+5 FROM sim_runs r
                  WHERE sim_daily.run_id=r.run_id AND r.mode='exit' ''')
    assert 'Thường nhận tiền chậm hơn 7 ngày' in outcome(db)['failed']
    db.execute("UPDATE sim_daily SET total=total-15000000, cash=cash-15000000, available=available-15000000 WHERE run_id='L' AND book='gia_tri' AND day=DATE '2026-05-20'")
    assert 'Sụt giảm từ đầu vượt 10%' in outcome(db)['failed']


def test_personal_limits_use_worst_case_and_recent_exit_is_not_missing(db):
    # Bản sao vừa yêu cầu rút, còn trong hạn: chưa phải thiếu bằng chứng.
    db.execute("UPDATE sim_daily SET status='pending' WHERE run_id='W50:D+7'")
    through = (OPEN + timedelta(days=360)).date()
    row = outcome(db, through)
    assert 'Chưa đủ bằng chứng về ngày nhận tiền' not in row['reasons']
    assert evaluation.fit(row, through, 10, 7) == 'Trong giới hạn đã thấy'
    assert evaluation.fit(row, through, 10, 2) == 'Từng quá hạn cần tiền'
    db.execute("DELETE FROM sim_daily WHERE run_id='W10:D+7'")
    row = outcome(db)
    assert 'Chưa đủ bằng chứng về ngày nhận tiền' in row['reasons']
    assert evaluation.fit(row, YEAR, 10, 7) == 'Thiếu bằng chứng'
    db.execute("UPDATE sim_daily SET total=total-5000000, cash=cash-5000000, available=available-5000000 WHERE run_id='L' AND book='gia_tri' AND day=DATE '2026-05-20'")
    assert evaluation.fit(outcome(db), YEAR, 3, 7) == 'Vượt mức chịu lỗ'


def test_weekly_tie_is_allowed_but_loss_is_not(db):
    db.execute("UPDATE sim_daily SET pnl=0 WHERE run_id LIKE 'W%' AND book='gia_tri'")
    assert outcome(db)['status'] == 'passed'
    db.execute("UPDATE sim_daily SET pnl=-1000 WHERE run_id LIKE 'W%' AND book='gia_tri'")
    assert outcome(db)['failed'] == ['Mở ngày khác: trung vị D+7 thua chuẩn', 'Mở ngày khác: trung vị D+14 thua chuẩn']


def test_overlapping_weekly_starts_counted_once(db):
    opening = outcome(db)['opening']
    assert opening[7]['total'] == 52 and opening[14]['total'] == 26


def test_trading_cost_and_turnover(db):
    details = json.dumps(dict(price=20_010, opening=20_000))
    db.execute("INSERT INTO sim_ledger VALUES ('L','gia_tri','2026-01-06',0,'a','AAA','equity_buy',-20040015,1000,30015,0,?)", [details])
    first = windows.measure(db, 'L', YEAR, 1)[0]
    assert first['cost_vnd'] == 30_015 + 1000 * 10
    assert first['turnover_pct'] == pytest.approx(100 * 20_010_000 / (CAPITAL + 15.5 * 20_000))


def test_old_version_and_wrong_run_are_not_mixed(db):
    spec = {k: v for k, v in RULES['trial'].items() if k != 'evaluation'}
    _run(db, 'old', 'trial', OPEN, dict(RULES, trial=spec))
    _save(db, _rows('old', OPEN, range(3), _steady))
    report = evaluation.evaluate(db, 'old')
    assert not report['books'] and 'chưa khóa' in report['reason']
    for run in ('W1', 'L:cost2', 'none'):
        with pytest.raises(ValueError):
            evaluation.evaluate(db, run)


@pytest.mark.parametrize('change', [dict(train_months=0), dict(min_coverage_pct=101), dict(min_regimes=4),
                                    dict(holdout_months=1.5), dict(min_starts=None)])
def test_reject_impossible_plan(change):
    with pytest.raises(ValueError):
        evaluation.validate({**PLAN, **change})
