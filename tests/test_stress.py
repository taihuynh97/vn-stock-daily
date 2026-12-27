"""Hai bản độ nhạy chạy cùng đồng hồ với sổ dài hạn, trên engine và schema thật."""
from datetime import timedelta
import json

import pytest

from src.simulation import engine, evaluation, performance, trials, windows
from src.simulation.attribution import drilldown
from src.simulation.stress import variants
from tests.test_trials import FRI, MON, db, inputs, rules, start, target  # noqa: F401

DAY = timedelta(days=1)


def _event(db, run, kind, book='co_dinh'):
    return [(day, json.loads(raw)) for day, raw in db.execute(
        'SELECT day, details FROM sim_ledger WHERE run_id=? AND book=? AND kind=? ORDER BY day, seq',
        [run, book, kind]).fetchall()]


def test_costs_delay_isolation_and_retry(db, rules):  # noqa: F811
    inputs(db, FRI)
    run = start(db, rules)
    cost, delay = run + ':cost2', run + ':delay1'
    assert db.execute("SELECT run_id, parent_id FROM sim_runs WHERE mode='stress' ORDER BY run_id").fetchall() == [
        (cost, run), (delay, run)]
    for at in (MON, MON + DAY):
        inputs(db, at)
        trials.schedule(db, at, rules)
        # Lần chạy lại không ghi thêm và không tính bản độ nhạy vào số sổ chính.
        assert not any(trials.schedule(db, at + timedelta(hours=2), rules)[0].values())

    assert target(db, run, 'co_dinh') == target(db, cost, 'co_dinh') == target(db, delay, 'co_dinh')
    (day, base), = _event(db, run, 'equity_buy')
    (same, dear), = _event(db, cost, 'equity_buy')
    (later, _), = _event(db, delay, 'equity_buy')
    assert day == same == MON.date() and later == (MON + DAY).date()
    assert base['price'] == 20010 and dear['price'] == 20020  # trượt 0,05% và 0,10%
    (gold_day, gold), = _event(db, run, 'gold_buy')
    (_, wide), = _event(db, cost, 'gold_buy')
    (gold_later, _), = _event(db, delay, 'gold_buy')
    assert (wide['ask'] - wide['bid']) == 2 * (gold['ask'] - gold['bid'])
    assert gold_later == gold_day + DAY
    # Tiền gửi không bị lùi hay tăng phí.
    assert [len(_event(db, r, 'deposit_opened')) for r in (run, cost, delay)] == [1, 1, 1]
    for name in (run, cost, delay):
        for book in ('gia_tri', 'co_dinh', 'E1VFVN30'):
            for at in (FRI, MON, MON + DAY):
                assert drilldown(db, name, book, at.date())['errors'] == []
    with pytest.raises(ValueError, match='độ nhạy'):
        engine.run(db, cost, MON + 2 * DAY)


def test_only_long_runs_with_locked_plan_get_variants(rules):  # noqa: F811
    assert [v['stress'] for v in variants(dict(rules, window='long'))] == ['cost2', 'delay1']
    assert not list(variants(dict(rules, window='week')))
    assert not list(variants(dict(rules, window='long', benchmarks=['CASH'])))
    old = {k: v for k, v in rules['trial'].items() if k != 'evaluation'}
    assert not list(variants(dict(rules, window='long', trial=old)))


def test_gold_books_can_be_scored_across_sunday(db, rules):  # noqa: F811
    """PNJ không cập nhật ngày nghỉ. Trước đây một Chủ nhật làm mất kết quả cả tuần."""
    inputs(db, FRI)
    run = start(db, rules)
    for n in (3, 4, 5, 6, 7):
        inputs(db, FRI + n * DAY)
        engine.run(db, run, FRI + n * DAY)
    for n in (8, 9):  # job tài sản vẫn thu biểu lãi cuối tuần, PNJ thì không có giá mới
        at = FRI + n * DAY
        db.execute("INSERT INTO raw_deposit_rates VALUES (?, 'demand', 'demand', 0.1, NULL, NULL, NULL, 'a', ?)",
                   [at.date(), at])
        engine.run(db, run, at)
    states = db.execute("SELECT status FROM sim_daily WHERE run_id=? AND book='co_dinh' ORDER BY day", [run]).fetchall()
    assert len(states) == 10 and 'unconfirmed' not in {s for s, in states}
    rows = {r['book']: r for r in performance.summary(db, run, (FRI + 7 * DAY).date())}
    for book in ('co_dinh', 'thich_ung'):
        assert rows[book]['drawdown_pct'] is not None and rows[book]['excess'] is not None
    # Mất nguồn đúng ngày làm việc vẫn phải bị chặn.
    inputs(db, FRI + 10 * DAY, gold=False)
    engine.run(db, run, FRI + 10 * DAY)
    assert db.execute("SELECT status FROM sim_daily WHERE run_id=? AND book='co_dinh' ORDER BY day DESC LIMIT 1",
                      [run]).fetchone() == ('unconfirmed',)


def test_every_strategy_is_measurable_over_a_real_month(db, rules):  # noqa: F811
    """Kỳ tháng gồm ngày xét lại, cuối tuần và nghỉ lễ 31/8–2/9 vẫn phải đo được."""
    calendar = engine.calendar(rules)
    inputs(db, FRI)
    run = start(db, rules)
    for n in range(1, 32):
        at = FRI + n * DAY
        if calendar.working(at.date()):
            inputs(db, at)
        else:
            db.execute("INSERT INTO raw_deposit_rates VALUES (?, 'demand', 'demand', 0.1, NULL, NULL, NULL, 'a', ?)",
                       [at.date(), at])
        engine.run(db, run, at)
    for name in (run, run + ':cost2', run + ':delay1'):
        months = windows.measure(db, name, (FRI + 31 * DAY).date(), 1)
        assert {m['book'] for m in months} == set(performance.ACTIVE)
        assert all(m['valid'] and m['coverage_pct'] == 100 for m in months), [m['reason'] for m in months]
    assert {r['status'] for r in evaluation.evaluate(db, run)['books'].values()} == {'pending'}
