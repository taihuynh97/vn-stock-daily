"""Lệnh sinh sau chốt sổ: chỉ tiêu tiền đã về, không khớp lại lô cũ."""
from datetime import datetime, timedelta
import json

import duckdb
import pytest

from src.simulation import store
from src.simulation.book import Book
from src.simulation.engine import calendar, load_rules
from src.simulation.model import Context, Lot, Mark, VN
from src.simulation.rebalance import allocate, weights
from src.strategy_assets import init_assets
from src.strategy_snapshot import init_snapshots
from src.warehouse import init_warehouse

ETF, RING, ACB = 'E1VFVN30', 'PNJ_RING', 'ACB:1M'
MON = datetime(2026, 12, 14, 18, tzinfo=VN)


@pytest.fixture
def session():
    rules = load_rules()
    rules['trial'] = {'stock_pct': 10, 'max_stocks': 10}
    rules['savings']['auto_renew'] = False
    rules['gold']['sale_tax_bps'] = 12
    with duckdb.connect() as con:
        init_warehouse(con)
        init_assets(con)
        init_snapshots(con)
        con.execute('''CREATE TABLE strategy_inputs (
            trade_date DATE, symbol VARCHAR, exchange VARCHAR, open DOUBLE, high DOUBLE,
            low DOUBLE, close DOUBLE, volume BIGINT, ref_price DOUBLE)''')

        def at(offset, *, bid=4_000_000):
            now = MON + timedelta(days=offset)
            day = now.date()
            con.execute("INSERT INTO strategy_sessions VALUES (?, ?, 'v', '{}', 1, NULL, 2)", [day, now])
            con.executemany("""INSERT INTO strategy_inputs VALUES
                (?, ?, 'HOSE', 20000, 20000, 20000, 20000, 500000, 20000)""",
                [(day, stock) for stock in ('AAA', 'BBB')])
            con.execute("""INSERT INTO raw_etf_prices VALUES
                (?, ?, 'board', 20000, 20000, 20000, 20000, 500000, 'etf', ?)""", [ETF, day, now])
            con.execute("INSERT INTO raw_gold_quotes VALUES (?, ?, ?, ?, ?, 'pnj', ?)", [
                rules['gold']['products'][RING], rules['gold']['region'], now, bid, bid + 100_000, now])
            con.execute("""INSERT INTO raw_deposit_rates VALUES
                (?, 'online_lck', '1M', 3.65, NULL, 200000000, NULL, 'acb', ?)""", [day, now])
            return Context(con, now, calendar(rules), rules)
        yield at


def test_rotation_waits_for_sale_cash_and_accounts_for_fees(session):
    book = Book(0, [Lot('old', 'AAA', 500), Lot('core', ETF, 4500)])
    target = {'BBB': 10, ETF: 90}
    for day in range(5):
        ctx = session(day)
        marks, journal = book.advance(ctx)
        if day < 4:
            marks, extra, detail = allocate(ctx, book, marks, target, set(), purchases_only=day > 0)
            journal.extend(extra)
            json.dumps(detail)
        if day == 0:
            store.init(ctx.con)
            assert detail['sell_units'] == {'AAA': 500}
            assert detail['shortfall_vnd'] == {'BBB': 10_000_000}
            assert book.cash == book.available == book.receivable == 0
        elif day in (1, 2):
            assert not extra and not book.reserved
            assert book.receivable == 9_950_062 and book.available == 0
            assert weights(book, marks) == {ETF: 9004, 'CASH': 996}
        elif day == 3:
            assert [e['kind'] for _, e in journal] == ['cash_settled', 'order_opened']
            assert detail['buy_vnd'] == {'BBB': 9_950_062}
            assert detail['shortfall_vnd'] == {'BBB': 44_944}
            assert not book.available and not book.receivable
            assert [lot.asset for lot in book.lots] == [ETF, 'BBB']
        else:
            assert book.lots[-1].units == 400
            assert (book.available, book.fees, book.taxes) == (1_918_032, 26_993, 9_975)
        store.save(ctx.con, 'run', 'rotation', ctx, 100_000_000, book.snapshot(marks), journal)
        _, book = store.restore(ctx.con, 'run', 'rotation')
    orders = ctx.con.execute('SELECT asset, side, budget, status FROM sim_orders ORDER BY placed_at').fetchall()
    assert orders == [('AAA', 'SELL', 0, 'filled'), ('BBB', 'BUY', 9_950_062, 'filled')]


def test_stock_deficit_counts_all_lots_unlisted_rights_and_pending_buys(session):
    ctx = session(0)
    rights = Lot('future', 'AAA', meta={'stock_rights': [dict(id='bonus', units=100, due='2026-12-18')]})
    book = Book(94_000_000, [Lot('x', 'AAA', 100), Lot('y', 'AAA', 100), rights])
    marks, _ = book.advance(ctx)
    assert weights(book, marks) == {'AAA': 600, 'CASH': 9400}
    target = {'AAA': 15, 'BBB': 10}
    marks, events, detail = allocate(ctx, book, marks, target, {'BBB'})
    assert detail['buy_vnd'] == {'AAA': 4_000_000}
    assert detail['shortfall_vnd'] == {'BBB': 10_000_000}
    assert len(events) == 1 and book.available == 90_000_000
    marks, events, _ = allocate(ctx, book, marks, {'AAA': 0, 'BBB': 10}, {'BBB'})
    assert not events and book.reserved == 4_000_000
    assert rights in book.lots and book.snapshot(marks)['total'] == 100_000_000


def test_partial_stock_sale_leaves_odd_lot_and_respects_cap(session):
    ctx = session(0)
    lot = Lot('held', 'AAA', 550, meta={'taxable_shares': 50})
    book = Book(89_000_000, [lot])
    marks, _ = book.advance(ctx)
    marks, events, detail = allocate(ctx, book, marks, {'AAA': 10}, set())
    assert detail['sell_units'] == {'AAA': 100}
    assert events[0][1]['details']['requested_units'] == 100
    assert not allocate(ctx, book, marks, {'AAA': 10}, set())[1]
    tomorrow = session(1)
    marks, journal = book.advance(tomorrow)
    assert [e['kind'] for _, e in journal] == ['equity_sell', 'order_closed', 'cash_due']
    assert lot.units == 450 and lot.meta['taxable_shares'] == 0 and book.taxes == 26_995
    assert not allocate(tomorrow, book, marks, {'AAA': 10}, set())[1]
    assert allocate(tomorrow, book, marks, {}, set())[2]['sell_units'] == {'AAA': 400}
    book.advance(session(2))
    assert lot.units == 50 and not lot.side


def test_mix_opens_deposit_immediately_then_trims_etf_and_gold_without_round_trip(session):
    ctx = session(0)
    book = Book(100_000_000)
    marks, _ = book.advance(ctx)
    marks, events, _ = allocate(ctx, book, marks, {ETF: 50, ACB: 30, RING: 20}, set())
    assert (book.cash, book.reserved, book.available) == (70_000_000, 70_000_000, 0)
    assert weights(book, marks) == {ACB: 3000, 'CASH': 7000}
    assert [e['kind'] for _, e in events].count('deposit_opened') == 1
    etf, deposit, ring = book.lots
    assert etf.units == ring.units == 0 and deposit.units == 30_000_000
    ctx = session(1)
    marks, journal = book.advance(ctx)
    assert not any(lot is deposit for lot, _ in journal)
    assert etf.units == 2400 and ring.units == 4
    # Chờ đến sáng T+3 mới có thể bán chứng chỉ quỹ.
    marks, events, detail = allocate(ctx, book, marks, {ETF: 30, RING: 5}, set())
    assert detail['sell_units'] == {ETF: 900, RING: 2}
    assert book.available > 0
    assert not allocate(ctx, book, marks, {'ACB:3M': 10}, set(), purchases_only=True)[1]
    assert not deposit.side and not book.receivable
    assert [e['kind'] for _, e in events] == ['order_opened', 'order_opened']
    cash = book.cash
    ctx = session(2, bid=5_000_000)
    marks, _ = book.advance(ctx)
    assert ring.units == 2 and book.cash == cash + 9_988_000 and book.taxes == 12_000
    assert etf.units == 2400 and etf.side == 'SELL'
    assert not allocate(ctx, book, marks, {ACB: 60}, set(), purchases_only=True)[1]
    book.advance(session(3))
    marks, _ = book.advance(session(4))
    assert etf.units == 1500 and book.receivable == 17_946_022
    assert deposit.units == 30_000_000 and not deposit.side
    assert book.snapshot(marks)['available'] == book.cash


def test_maturity_reopens_once_only_when_explicit_and_preserves_lot_identity(session):
    book = Book(100_000_000)
    ctx = session(0)
    marks, _, _ = allocate(ctx, book, [], {ACB: 30}, set())
    old, = book.lots
    assert not allocate(ctx, book, marks, {ACB: 50}, set(), purchases_only=True)[1]
    ctx = session(31)
    marks, settled = book.advance(ctx)
    assert book.available == 100_093_000 and settled[0][0] is old
    marks, extra, _ = allocate(ctx, book, marks, {ACB: 50}, set(), purchases_only=True)
    assert [e['kind'] for _, e in extra] == ['order_opened', 'deposit_opened', 'order_closed']
    new, = book.lots
    assert new.key != old.key and new.units == book.available == 50_046_500
    assert book.snapshot(marks)['total'] == 100_093_000
    ctx = session(62)
    marks, _ = book.advance(ctx)
    marks, events, _ = allocate(ctx, book, marks, {}, set(), purchases_only=True)
    assert not events and not book.lots and weights(book, marks) == {'CASH': 10_000}


def test_missing_valuation_and_invalid_target_cannot_create_orders(session):
    ctx = session(0)
    book = Book(90_000_000, [Lot('missing', 'AAA', 100)])
    marks = [Mark(None, None, None, 'Chưa có giá')]
    assert weights(book, marks) == {}
    _, events, detail = allocate(ctx, book, marks, {ETF: 50}, set())
    assert not events and detail['warning'] and not book.reserved
    for invalid in ({ETF: 90, ACB: 15}, {ETF: -1}, {RING: 0.5}):
        with pytest.raises(ValueError, match='Tỷ trọng'):
            allocate(ctx, book, marks, invalid, set())
    assert not book.lots[0].side


def test_topup_can_invest_settled_etf_proceeds_without_selling_the_rest(session):
    book = Book(0, [Lot('etf', ETF, 5000)])
    ctx = session(0)
    marks, _ = book.advance(ctx)
    _, _, detail = allocate(ctx, book, marks, {ETF: 50}, set())
    assert detail['sell_units'] == {ETF: 2500}
    for day in (1, 2, 3):
        ctx = session(day)
        marks, _ = book.advance(ctx)
    assert book.available == 49_850_062
    marks, _, detail = allocate(ctx, book, marks, {ACB: 50}, set(), purchases_only=True)
    assert detail['buy_vnd'] == {ACB: 49_850_062} and not detail['sell_units']
    assert not book.lots[0].side and book.lots[0].units == 2500
    assert book.snapshot(marks)['available'] == 0


def test_rejected_deposits_release_cash_and_do_not_accumulate_empty_lots(session):
    book = Book(2_000_000)
    keys = set()
    for day in range(3):
        ctx = session(day)
        marks, _ = book.advance(ctx)
        marks, events, detail = allocate(ctx, book, marks, {ACB: 30}, set())
        assert events[-1][1]['details']['status'] == 'rejected'
        assert not detail['buy_vnd'] and detail['shortfall_vnd'] == {ACB: 600_000}
        assert book.snapshot(marks)['available'] == 2_000_000
        lot, = book.lots
        assert lot.key not in keys
        keys.add(lot.key)
