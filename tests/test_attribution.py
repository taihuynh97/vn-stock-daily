"""Sổ DuckDB giả lập: chỉ dùng bằng chứng đã chốt, kể cả sau khi tách sổ."""
from datetime import timedelta

from src.simulation import engine, trials
from src.simulation.attribution import drilldown
from tests.test_trials import FRI, MON, db, inputs, rules, start

DAY = timedelta(days=1)
ETF = 'E1VFVN30'


def _summary(db, run, book, at):
    info = drilldown(db, run, book, at.date())
    assert not info['errors']
    expected, = db.execute('''SELECT total-capital FROM sim_daily JOIN sim_runs USING (run_id)
                              WHERE run_id=? AND book=? AND day=?''', [run, book, at.date()]).fetchone()
    assert sum(r['net'] for r in info['contributions']) == expected
    return info, {r['asset']: r for r in info['contributions']}


def test_trial_mixed_lots_historical_orders_and_uncharged_cash(db, rules):
    inputs(db, FRI)
    inputs(db, MON)
    run = start(db, rules)
    trials.schedule(db, MON, rules)
    friday, _ = _summary(db, run, 'co_dinh', FRI)
    buy, = [o for o in friday['orders'] if o['asset'] == ETF]
    assert (buy['status'], buy['closed_day'], buy['reason']) == ('pending', None, '')
    assert all(e['day'] <= FRI.date() for e in friday['events'])
    monday, rows = _summary(db, run, 'co_dinh', MON)
    pos = {p['asset']: p for p in monday['positions']}
    assert pos[ETF]['available_on'] == (MON + 3 * DAY).date()
    assert rows[ETF]['price_pnl'] == -24_000 and rows[ETF]['fees'] == 72_036
    assert rows['PNJ_RING']['spread'] == 300_000 and rows['PNJ_RING']['net'] == -300_000
    assert rows['ACB:1M']['accrued'] == 9_000
    assert rows['CASH']['net'] == 0
    assert pos['ACB:1M']['rate_as_of'] == FRI.date() and pos['ACB:1M']['as_of'] == MON.date()
    assert pos['ACB:1M']['rate_age_days'] == 3
    assert pos['ACB:1M']['quantity'] == 30_000_000 and pos['ACB:1M']['annual_pct'] == 3.65
    assert pos['PNJ_RING']['quantity'] == 1 and pos['PNJ_RING']['price'] == 14_000_000
    assert not _summary(db, run, 'CASH', MON)[0]['positions']


def test_child_inherits_buy_once_and_ignores_later_parent_fills(db):
    inputs(db, MON)
    engine.run(db, 'gold', FRI, dict(engine.load_rules(), benchmarks=['SJC']))
    engine.liquidate(db, 'gold', 'exit')
    db.execute('''INSERT INTO raw_gold_quotes VALUES
        ('Vàng miếng SJC 999.9', 'Hồ Chí Minh', ?, 14500000, 14800000, 'p', ?)''', [MON + DAY, MON + DAY])
    engine.run(db, 'gold', MON + DAY)
    engine.run(db, 'exit', MON + DAY)
    info, rows = _summary(db, 'exit', 'SJC', MON + DAY)
    assert [(o['side'], o['status']) for o in info['orders']] == [('BUY', 'filled'), ('SELL', 'filled')]
    assert [e['run_id'] for e in info['events'] if e['kind'] == 'gold_buy'] == ['exit']
    assert rows['SJC']['price_pnl'] == 3_000_000 and rows['SJC']['net'] == 1_200_000
    missing = drilldown(db, 'exit', 'SJC', FRI.date())
    assert missing['errors'] and missing['contributions'][-1]['net'] is None
    assert missing['orders'][0]['status'] == 'pending'
    assert drilldown(db, 'exit', 'SJC', (FRI - DAY).date())['errors']


def test_child_with_dividend_rights_sale_before_settlement_and_odd_lot(db):
    for offset in (-3, 0, 1, 2, 3, 4, 7):
        at = MON + offset * DAY
        px = 20_000 if offset <= 0 else 18_000
        db.execute("INSERT INTO raw_etf_prices VALUES (?, ?, 'board', ?, ?, ?, ?, 500000, 'e', ?)",
                   [ETF, at.date(), px, px, px, px, at])
    db.execute('''INSERT INTO raw_corporate_event
        (id, symbol, event_code, event_title_vi, value_per_share, exercise_ratio,
         exright_date, payout_date, listing_date, ingested_at) VALUES
        ('cash', 'E1VFVN30', 'DIV', NULL, 200, NULL, '2026-08-11','2026-08-14',NULL, ?),
        ('shares', 'E1VFVN30', 'ISS', 'Cổ phiếu thưởng', NULL, 0.1,
         '2026-08-11', NULL, '2026-08-14', ?)''', [FRI, FRI])
    engine.run(db, 'main', FRI, dict(engine.load_rules(), benchmarks=[ETF], capital_vnd=2_100_000))
    engine.run(db, 'main', MON + DAY)
    engine.liquidate(db, 'main', 'exit')
    engine.run(db, 'main', MON + 7 * DAY)
    engine.run(db, 'exit', MON + 7 * DAY)
    info, rows = _summary(db, 'exit', ETF, MON + 3 * DAY)
    p, = info['positions']
    assert p['quantity'] == 0 and p['pending_rights'] == 10 and p['value'] == 180_000
    assert '2026-08-14' in p['due'] and '2026-08-17' in p['due']
    assert rows[ETF]['dividends'] == 20_000 and rows[ETF]['taxes'] == 2_799
    assert rows[ETF]['receivable'] == 1_794_502 + 19_000
    after, settled = _summary(db, 'exit', ETF, MON + 7 * DAY)
    assert settled[ETF]['net'] == rows[ETF]['net'] and not settled[ETF]['receivable']
    assert after['positions'][0]['quantity'] == 10 and not after['positions'][0]['pending_rights']
    assert any(o['status'] == 'rejected' and 'lô lẻ' in o['reason'] for o in after['orders'])
    db.execute("DELETE FROM sim_ledger WHERE run_id='main' AND kind='cash_due'")
    damaged = drilldown(db, 'exit', ETF, (MON + 3 * DAY).date())
    assert any('phải thu' in issue for issue in damaged['errors'])
    db.execute("UPDATE sim_ledger SET units_delta=0 WHERE run_id='exit' AND kind='carry_position'")
    damaged = drilldown(db, 'exit', ETF, (MON + DAY).date())
    assert any('chuyển sang' in issue for issue in damaged['errors'])


def test_fund_hundredths_age_and_sale_capital_not_income(db):
    for offset in (0, 2, 4):
        inputs(db, MON + offset * DAY)
    engine.run(db, 'fund', MON, dict(engine.load_rules(), benchmarks=['VEOF'], capital_vnd=2_100_123))
    engine.run(db, 'fund', MON + 2 * DAY)
    engine.liquidate(db, 'fund', 'out')
    engine.run(db, 'out', MON + 11 * DAY)
    info, rows = _summary(db, 'out', 'VEOF', MON + 2 * DAY)
    p, = info['positions']
    assert (p['unit'], p['quantity'], p['price'], p['age_days']) == ('CCQ', 210.01, 10_000, 1)
    assert info['orders'][-1]['requested_quantity'] == 210.01
    assert rows['VEOF']['net'] == -23
    _, sold = _summary(db, 'out', 'VEOF', MON + 4 * DAY)
    _, settled = _summary(db, 'out', 'VEOF', MON + 11 * DAY)
    assert sold['VEOF']['receivable'] == 2_055_998
    assert not settled['VEOF']['receivable']
    assert settled['VEOF']['net'] == sold['VEOF']['net'] == -44_125


def test_renewed_principal_and_early_exit_do_not_double_count(db):
    for offset in (0, 7):
        inputs(db, MON + offset * DAY)
    engine.run(db, 'deposit', MON, dict(engine.load_rules(), benchmarks=['ACB:1W']))
    engine.run(db, 'deposit', MON + 8 * DAY)
    engine.liquidate(db, 'deposit', 'out')
    engine.run(db, 'out', MON + 9 * DAY)
    info, rows = _summary(db, 'out', 'ACB:1W', MON + 8 * DAY)
    assert info['positions'][0]['quantity'] == 100_070_000
    assert rows['ACB:1W']['interest'] == 70_000 and rows['ACB:1W']['accrued'] == 10_007
    _, rows = _summary(db, 'out', 'ACB:1W', MON + 9 * DAY)
    assert rows['ACB:1W']['net'] == 70_000 and rows['ACB:1W']['accrued'] == 0


def test_tampered_book_does_not_produce_balancing_residual(db):
    inputs(db, MON)
    engine.run(db, 'gold', FRI, dict(engine.load_rules(), benchmarks=['SJC']))
    engine.run(db, 'gold', MON)
    db.execute('''UPDATE sim_daily SET cash=cash+1, available=available+1, total=total+1,
                  taxes=taxes+2, fees=fees+3 WHERE day=?''', [MON.date()])
    db.execute("UPDATE sim_ledger SET units_delta=units_delta+1 WHERE kind='gold_buy'")
    info = drilldown(db, 'gold', 'SJC', MON.date())
    for label in ('số lượng', 'tiền mặt', 'phí', 'thuế', 'đóng góp'):
        assert any(label in msg for msg in info['errors'])
    assert sum(r['net'] for r in info['contributions']) != -1_799_999
