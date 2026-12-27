"""Tất toán trên DuckDB riêng, không thay đổi các sổ gốc."""
from datetime import timedelta
import json

import pytest
import yaml

from src.simulation import engine, milestones, store, trials
from src.simulation.book import Book
from src.simulation.model import Context, Lot, Mark, VN
from tests.test_trials import FRI, db, inputs, rules


def at(n):
    return FRI + timedelta(days=n)


def open_week(db, rules, *books):
    rules['benchmarks'] = list(books)
    inputs(db, FRI)
    counts, issues = trials.schedule(db, FRI, rules)
    assert not issues
    return next(name for name in counts if not name.endswith(':long'))


def snapshot(db, run, book, day=None):
    cur = db.execute('''SELECT * FROM sim_daily WHERE run_id=? AND book=? AND (? IS NULL OR day=?)
                        ORDER BY day DESC LIMIT 1''', [run, book, day, day])
    return dict(zip([col[0] for col in cur.description], cur.fetchone(), strict=True))


def gold(db, n, seen=None):
    db.execute('''INSERT INTO raw_gold_quotes VALUES
        ('Vàng miếng SJC 999.9','Hồ Chí Minh',?,14000000,14300000,'p',?)''',
        [at(n).replace(hour=9), seen or at(n)])


def test_exact_cutoff_pending_buy_and_parallel_cash_dates(db, rules):
    parent = open_week(db, rules, 'CASH', 'SJC')
    first, second = parent + ':D+7', parent + ':D+14'
    gold(db, 8)
    gold(db, 9, seen=at(10))  # công bố muộn, không bán theo giá cũ
    gold(db, 11)
    gold(db, 17)
    assert engine.run(db, parent, at(6)) == 12
    assert not db.execute("SELECT 1 FROM sim_runs WHERE mode='exit'").fetchall()
    assert engine.run(db, parent, at(16)) == 16  # riêng sổ gốc, chỉ tới ngày 14
    forks = db.execute('''SELECT run_id, started_at FROM sim_runs
                          WHERE parent_id=? AND mode='exit' ORDER BY started_at''', [parent]).fetchall()
    assert forks == [(child, snapshot(db, parent, 'SJC', at(n).date())['cutoff'])
                     for child, n in [(first, 7), (second, 14)]]
    opening = snapshot(db, first, 'SJC', at(7).date())
    assert opening['reserved'] == 100_000_000 and opening['available'] == 0
    assert not milestones.settled(opening)
    assert db.execute('''SELECT kind, day FROM sim_ledger WHERE run_id=? AND book='SJC'
                         AND kind IN ('gold_buy','gold_sell') ORDER BY day''', [first]).fetchall() == [
        ('gold_buy', at(8).date()), ('gold_sell', at(11).date())]
    assert snapshot(db, first, 'CASH')['day'] == at(7).date()
    cash = snapshot(db, first, 'SJC')
    assert cash['day'] == at(11).date() and cash['available'] == 98_200_000 and milestones.settled(cash)
    assert not milestones.settled(snapshot(db, second, 'SJC'))
    held = snapshot(db, parent, 'SJC')
    assert held['day'] == at(14).date() and held['available'] == 14_200_000
    assert engine.run(db, parent, at(17)) == 0
    assert engine.run(db, parent, at(18)) == 0
    assert snapshot(db, second, 'SJC')['day'] == at(17).date()
    assert snapshot(db, parent, 'SJC') == held
    assert db.execute('''SELECT kind, sum(cash_delta) FROM sim_ledger WHERE run_id=? AND book='SJC'
                         AND kind IN ('carry_cash','gold_buy','gold_sell') GROUP BY kind ORDER BY kind''',
                      [second]).fetchall() == [('carry_cash', 14_200_000), ('gold_sell', 84_000_000)]
    assert not milestones.due(db, at(19), parent)


def test_schedule_recovers_old_week_and_keeps_original_daily_clocks(db, rules):
    parent = open_week(db, rules, 'SJC')
    # Sổ đã chạy trước khi có tính năng tất toán. D+8 chốt trước báo giá buổi tối.
    gold(db, 8, seen=at(8).replace(hour=20))
    gold(db, 11)
    gold(db, 15)
    for day in (7, 8, 14):
        store.atomic(db, engine._advance, parent, at(day), None)
    original = snapshot(db, parent, 'SJC')
    now = at(15).replace(hour=22)
    counts, issues = trials.schedule(db, now, rules)
    assert issues and parent not in counts and all(name.endswith(':long') for name in counts)
    assert snapshot(db, parent, 'SJC') == original
    child = parent + ':D+7'
    assert snapshot(db, child, 'SJC', at(8).date())['reserved'] == 100_000_000
    assert snapshot(db, child, 'SJC')['day'] == at(15).date()
    assert db.execute("SELECT placed_at,closed_day FROM sim_orders WHERE run_id=? AND side='BUY'",
                      [child]).fetchall() == [(FRI, at(11).date())]
    assert not any(trials.schedule(db, now, rules)[0].values())


def test_delayed_nav_and_payout_after_week_end(db, rules):
    parent = open_week(db, rules, 'VEOF')
    child = parent + ':D+7'
    # Mua kỳ thứ Ba D+4, NAV thứ Hai công bố tận D+8. Bán kỳ D+11, tiền về D+18.
    db.execute('''INSERT INTO raw_fund_nav VALUES ('VEOF',?,10000,'f',?), ('VEOF',?,10000,'f',?)''',
               [at(3).date(), at(8), at(10).date(), at(11)])
    for n in (7, 11, 14):
        db.execute('''INSERT INTO raw_fund_terms VALUES (?, 'VEOF', ?, 100000, 1, 0, 0, ?, 'f', ?)''',
                   [at(n).date(), 'Hằng ngày (từ thứ 2 đến thứ 6)',
                    '[{"from_day":1,"to_day":null,"fee_pct":2}]', at(n)])
    engine.run(db, parent, at(17))
    assert snapshot(db, child, 'VEOF', at(7).date())['reserved'] == 100_000_000
    assert db.execute('''SELECT kind,day FROM sim_ledger WHERE run_id=? AND kind LIKE 'fund_%'
                         ORDER BY day,seq''', [child]).fetchall() == [
        ('fund_buy', at(8).date()), ('fund_queued', at(9).date()), ('fund_sell', at(11).date())]
    waiting = snapshot(db, child, 'VEOF')
    assert waiting['available'] == 0 and waiting['receivable'] == 97_900_000
    assert not milestones.settled(waiting)
    now = at(19).replace(hour=22)
    counts, issues = trials.schedule(db, now, rules)
    assert issues and parent not in counts
    payout = snapshot(db, child, 'VEOF')
    assert payout['day'] == at(18).date() and payout['available'] == 97_900_000
    assert milestones.settled(payout)
    assert db.execute("SELECT count(*) FROM sim_ledger WHERE run_id=? AND kind='cash_settled'",
                      [child]).fetchone() == (1,)


def test_stock_rights_future_cash_and_odd_shares_do_not_free_cash(db, rules):
    # 100 cổ phiếu đã bán, còn tiền cổ tức, quyền cổ phiếu sẽ về lô lẻ.
    store.init(db)
    rules.update(benchmarks=['gia_tri'], window='week')
    db.execute("INSERT INTO sim_runs VALUES ('old','trial',NULL,?,?,?,?)",
               [FRI, rules['version'], rules['capital_vnd'], store.encode(rules)])
    db.execute("INSERT INTO sim_trial_days VALUES ('old',?,?,'{}')", [at(7).date(), at(7)])
    lot = Lot('1', 'AAA', meta={'stock_rights': [{'id': 'x', 'units': 10, 'due': at(10).date().isoformat()}]})
    lot.credit(50_000, at(8).date(), 'cash_dividend')
    book = Book(99_950_000, [lot])
    ctx = Context(db, at(7), engine.calendar(rules), rules)
    store.save(db, 'old', 'gia_tri', ctx, 100_000_000, book.snapshot([Mark(None, None, None)]), [])
    inputs(db, at(10))
    inputs(db, at(11))
    engine.advance_milestones(db, at(11))
    child = 'old:D+7'
    credited = snapshot(db, child, 'gia_tri', at(8).date())
    assert credited['cash'] == 100_000_000 and not milestones.settled(credited)
    odd = snapshot(db, child, 'gia_tri')
    assert not milestones.settled(odd)
    assert json.loads(odd['positions'])[0]['lot']['units'] == 10
    assert db.execute('''SELECT kind,count(*) FROM sim_ledger WHERE run_id=?
                         AND kind IN ('cash_settled','stock_dividend','equity_sell') GROUP BY kind ORDER BY kind''',
                      [child]).fetchall() == [('cash_settled', 1), ('stock_dividend', 1)]
    assert milestones.due(db, at(12), 'old') == [('old', child, at(7))]


@pytest.mark.parametrize('field,value', [('max_drawdown_pct', -1), ('max_drawdown_pct', 101),
                                         ('max_cash_days', -1), ('benchmarks', {}), ('neutral_pct', 52.5)])
def test_reject_invalid_limits_and_missing_benchmarks(tmp_path, monkeypatch, field, value):
    spec = yaml.safe_load(trials.CONFIG.read_text(encoding='utf-8'))
    spec[field] = value
    config = tmp_path / 'trials.yml'
    config.write_text(yaml.safe_dump(spec), encoding='utf-8')
    monkeypatch.setattr(trials, 'CONFIG', config)
    with pytest.raises(ValueError):
        trials.load_trial_rules()
