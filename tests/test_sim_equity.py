"""Bảng giá VND giả lập tại thời điểm biết dữ liệu; không gọi nguồn ngoài."""
from datetime import date, datetime, timedelta
import json

import duckdb
import pytest

from src.simulation import equity
from src.simulation.model import Calendar, Context, Lot, Mark, VN
from src.strategy_assets import init_assets
from src.strategy_snapshot import init_snapshots
from src.warehouse import init_warehouse


# Thứ Năm 31/12, nghỉ 1/1 và cuối tuần; T+2 chiều 5/1, bán sáng 6/1.
T = date(2026, 12, 31)
CAL = Calendar(frozenset({date(2027, 1, 1)}))
ETF = 'E1VFVN30'


def at(offset):
    return datetime.combine(T + timedelta(days=offset), datetime.min.time(), VN).replace(hour=17)


@pytest.fixture
def db():
    with duckdb.connect() as db:
        db.execute("SET TimeZone='UTC'")
        init_warehouse(db)
        init_assets(db)
        yield db


@pytest.fixture
def market(db):
    init_snapshots(db)
    db.execute('''CREATE TABLE strategy_inputs (
        trade_date DATE, symbol VARCHAR, exchange VARCHAR, open DOUBLE, high DOUBLE,
        low DOUBLE, close DOUBLE, volume BIGINT, ref_price DOUBLE, adj_close DOUBLE)''')
    return db


def stock(db, offset, price=20_000, *, ref=20_000, close=None, volume=100_000,
          exchange='HOSE', seen=None):
    day = at(offset).date()
    db.execute("INSERT INTO strategy_sessions VALUES (?, ?, 'v', '{}', 1, NULL, 1)",
               [day, seen or at(offset)])
    close = price if close is None else close
    db.execute("INSERT INTO strategy_inputs VALUES (?, 'AAA', ?, ?, ?, ?, ?, ?, ?, 42)",
               [day, exchange, price, max(price, close), min(price, close), close, volume, ref])


def etf(db, offset, price, basis='board', seen=None):
    db.execute("INSERT INTO raw_etf_prices VALUES (?, ?, ?, ?, ?, ?, ?, 500000, 'source', ?)",
               [ETF, at(offset).date(), basis, price, price, price, price, seen or at(offset)])


def action(db, code='DIV', *, key='cash', title=None, amount=500, ratio=None,
           ex=4, payout=6, listing=None, seen=0, start=None, end=None):
    def day(n):
        return at(n).date() if n is not None else None
    db.execute('''INSERT INTO raw_corporate_event
        (id, symbol, event_code, event_title_vi, value_per_share, exercise_ratio,
         exright_date, payout_date, listing_date, ingested_at, start_date, end_date)
        VALUES (?, 'AAA', ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)''',
        [key, code, title, amount, ratio, day(ex), day(payout), day(listing),
         at(seen), day(start), day(end)])


def advance(db, lot, offset, **settings):
    ctx = Context(db, at(offset), CAL, {'equity': equity.DEFAULTS | settings})
    return equity.advance(ctx, lot)


def buy(asset='AAA', budget=2_100_000):
    lot = Lot('id', asset)
    lot.request('BUY', at(-1), budget)
    return lot


def test_next_open_t2_holiday_and_sale_receivable(market):
    lot = buy()
    assert advance(market, lot, -1) == Mark(0, 0, None)
    assert lot.side == 'BUY' and not lot.events
    stock(market, 0, close=20_100)
    mark = advance(market, lot, 0)
    assert mark == Mark(2_010_000, 2_004_975, T)
    # Trượt 5 bp thành 20.010, làm tròn lên bước 50. Phí 3.007,5 → 3.008.
    assert lot.events[0]['cash'] == -2_008_008
    assert lot.events[0]['fee'] == 3008
    assert lot.units == 100 and lot.reserved == 0
    assert lot.meta['available_on'] == '2027-01-06'
    lot.request('SELL', at(0))
    lot.events.clear()
    for n in (1, 2, 3):
        assert advance(market, lot, n) == mark
    for n in (4, 5):
        stock(market, n, 20_100, ref=20_100)
        assert not advance(market, lot, n).warning
    assert lot.side == 'SELL' and not lot.events and not lot.receivables
    stock(market, 6, ref=20_100)
    assert advance(market, lot, 6) == Mark(0, 0, None)
    assert lot.units == 0 and not lot.side
    sell = lot.events[0]
    assert sell['details']['price'] == 19_950
    assert (sell['cash'], sell['fee'], sell['tax']) == (0, 2993, 1995)
    assert lot.receivables == [dict(amount=1_990_012, due='2027-01-08', reason='equity_sell')]
    json.dumps(vars(lot))


@pytest.mark.parametrize('budget,units', [(2_008_007, 0), (2_008_008, 100)])
def test_reserve_includes_fee(market, budget, units):
    stock(market, 0)
    lot = buy(budget=budget)
    advance(market, lot, 0)
    assert lot.units == units and not lot.side and not lot.reserved
    assert sum(e['cash'] for e in lot.events) == (-budget if units else 0)


@pytest.mark.parametrize('exchange,price,execution', [
    ('HOSE', 9_990, 10_000), ('HOSE', 49_950, 50_000), ('HOSE', 50_000, 50_100),
    ('HNX', 20_000, 20_100), ('UPCOM', 20_000, 20_100),
])
def test_ticks_and_volume_ceiling(market, exchange, price, execution):
    stock(market, 0, price, ref=price, exchange=exchange, volume=19_999)
    lot = buy(budget=15_000_000)
    advance(market, lot, 0)
    assert lot.units == 100 and lot.events[0]['details']['price'] == execution
    assert lot.events[-1]['details']['status'] == 'partial'


@pytest.mark.parametrize('side,price,exchange', [
    ('BUY', 21_400, 'HOSE'), ('SELL', 18_600, 'HOSE'),
    ('BUY', 22_000, 'HNX'), ('SELL', 17_000, 'UPCOM'),
])
def test_adverse_locked_limit(market, side, price, exchange):
    stock(market, 0, price, exchange=exchange)
    lot = buy(budget=10_000_000)
    if side == 'SELL':
        lot = Lot('owned', 'AAA', units=100)
        lot.request('SELL', at(-1))
    before = lot.units
    advance(market, lot, 0)
    assert lot.units == before and not lot.receivables and not lot.side
    assert 'Khóa' in lot.events[-1]['details']['reason']


@pytest.mark.parametrize('kwargs', [dict(volume=0), dict(seen=at(1)), dict(ref=None)])
def test_no_fill_without_confirmed_data(market, kwargs):
    stock(market, 0, **kwargs)
    lot = buy()
    assert advance(market, lot, 0).warning
    assert not lot.units and not lot.reserved
    stock(market, 4)
    assert advance(market, lot, 4) == Mark(0, 0, None)  # không khớp bù


def test_stale_mark_never_executes(market):
    stock(market, 0)
    lot = buy()
    advance(market, lot, 0)
    lot.request('SELL', at(5))
    mark = advance(market, lot, 6)
    assert mark.warning and mark.as_of == T and mark.value == 2_000_000
    assert lot.units == 100 and not lot.receivables


def test_etf_board_only_and_reference_known_before_open(db):
    etf(db, -1, 20_000, 'chart_adjusted')
    etf(db, -1, 18_000, seen=at(0))  # đính chính sau giờ mở cửa, không dùng
    etf(db, 0, 10_000, 'chart_adjusted')
    etf(db, 0, 20_000)
    etf(db, 0, 19_000, seen=at(1))
    lot = buy(ETF)
    assert advance(db, lot, 0) == Mark(2_000_000, 1_995_000, T)
    assert lot.events[0]['details']['price'] == 20_010
    etf(db, 4, 20_000, 'chart_adjusted')
    mark = advance(db, lot, 4)
    assert mark.as_of == T and mark.warning


@pytest.mark.parametrize('previous', ['stale', 'future', 'locked', 'no_board'])
def test_etf_rejects_bad_reference_or_current_quote(db, previous):
    etf(db, -2 if previous == 'stale' else -1, 20_000,
        seen=at(0) if previous == 'future' else at(-1))
    etf(db, 0, 21_400 if previous == 'locked' else 20_000,
        'chart_adjusted' if previous == 'no_board' else 'board')
    lot = buy(ETF, 10_000_000)
    advance(db, lot, 0)
    assert not lot.units and lot.events[-1]['details']['status'] == 'rejected'


def test_rights_before_ex_sale_and_not_on_ex_purchase(market):
    action(market, ex=6, payout=8)
    action(market, 'ISS', key='bonus', title='Phát hành CỔ PHIẾU THƯỞNG',
           amount=None, ratio=0.5, ex=6, payout=None, listing=7)
    stock(market, 0)
    stock(market, 5)
    stock(market, 6, 13_000, ref=13_000)
    stock(market, 7, 13_000, ref=13_000)
    seller = buy()
    advance(market, seller, 0)
    advance(market, seller, 5)
    seller.request('SELL', at(5))
    mark = advance(market, seller, 6)
    assert seller.units == 0 and mark.value == 650_000 and not mark.warning
    assert seller.receivables[0] == dict(amount=47_500, due='2027-01-08', reason='cash_dividend')
    assert seller.meta['stock_rights'] == [dict(id='bonus', units=50, due='2027-01-07')]
    advance(market, seller, 7)
    advance(market, seller, 7)
    assert seller.units == 50 and not seller.meta['stock_rights']
    assert seller.meta['available_on'] == '2027-01-08'
    assert len(seller.receivables) == 2
    json.dumps(vars(seller))
    buyer = Lot('new', 'AAA')
    buyer.request('BUY', at(5), 1_500_000)
    advance(market, buyer, 6)
    advance(market, buyer, 7)
    assert buyer.units == 100 and not buyer.receivables


def test_stock_tax_deferred_and_odd_lot_retained(market):
    action(market, 'ISS', title='Trả cổ tức bằng cổ phiếu', amount=None,
           ratio=0.1, payout=None, listing=5)
    stock(market, 0, 11_000, ref=11_000)
    lot = buy(budget=1_200_000)
    advance(market, lot, 0)
    for n in (4, 5, 6):
        stock(market, n, 10_000, ref=10_000)
    mark = advance(market, lot, 4)
    assert mark.value == 1_100_000 and lot.units == 100 and not mark.warning
    assert advance(market, lot, 4) == mark
    assert advance(market, lot, 5).value == 1_100_000
    assert lot.units == 110 and not any(e['tax'] for e in lot.events)
    lot.request('SELL', at(5))
    advance(market, lot, 6)
    assert lot.units == 10 and lot.events[-1]['details']['status'] == 'partial'
    # 100 x 9.990 x 0,1% + 10 x 9.990 x 5% ; không tính hai lần khi bán phần còn lại.
    assert lot.events[-2]['tax'] == 5994 and lot.meta['taxable_shares'] == 0


@pytest.mark.parametrize('kwargs', [dict(amount=None), dict(payout=None), dict(ex=None),
                                    dict(code='ISS', title='Quyền mua chưa rõ'),
                                    dict(code='ISS', title='Cổ phiếu thưởng', ratio=0.5)])
def test_unverified_rights_suspend_without_deleting_holding(market, kwargs):
    action(market, **kwargs)
    stock(market, 0)
    lot = buy()
    advance(market, lot, 0)
    stock(market, 4)
    assert advance(market, lot, 4).warning
    stock(market, 6)
    lot.request('SELL', at(5))
    assert advance(market, lot, 6).warning
    assert lot.units == 100 and not lot.receivables and not lot.side


def test_missing_or_late_event_never_backdated(market):
    stock(market, 0)
    stock(market, 4, 19_500, ref=19_500)
    action(market, seen=5)
    lot = buy()
    advance(market, lot, 0)
    assert 'tham chiếu' in advance(market, lot, 4).warning
    stock(market, 5, 19_500, ref=19_500)
    assert advance(market, lot, 5).warning and not lot.receivables


def test_exchange_transfer_trades_but_no_volume_blocks_and_esop_never_pays(market):
    action(market, 'ISS', title='Phát hành cho CBCNV', amount=None, ratio=1)
    # PVP, KLB, PAN 29/12/2026: nguồn ghi 'Tạm dừng Niêm yết' khi mã chuyển sàn.
    action(market, 'SUSP', key='move', title='AAA - Hủy đăng ký giao dịch cổ phiếu trên sàn UPCOM', ex=None)
    lot = buy()
    stock(market, 0)
    stock(market, 4, volume=0)
    stock(market, 5)
    assert not advance(market, lot, 0).warning and lot.units == 100
    assert 'khối lượng' in advance(market, lot, 4).warning
    assert not advance(market, lot, 5).warning
    assert lot.units == 100 and not lot.receivables and not lot.meta.get('stock_rights')


def test_no_double_count_when_ex_price_missing(market):
    action(market)
    lot = buy()
    stock(market, 0)
    advance(market, lot, 0)
    mark = advance(market, lot, 4)
    assert mark.warning and mark.value is None and mark.as_of == T
    stock(market, 5, 19_500, ref=19_500)
    assert advance(market, lot, 5).value == 1_950_000
    assert [r['amount'] for r in lot.receivables] == [47_500]


def test_duplicate_disclosures_do_not_double_pay(market):
    action(market)
    action(market, key='copy')
    stock(market, 4, 19_500, ref=19_500)
    lot = Lot('held', 'AAA', units=100)
    assert advance(market, lot, 4).warning
    assert not lot.receivables


def test_etf_waiting_for_inventory_uses_board_before_eligible_open(db):
    lot = buy(ETF)
    for n, price in [(-1, 20_000), (0, 20_000), (4, 19_500), (5, 19_000), (6, 18_000)]:
        etf(db, n, price)
    advance(db, lot, 0)
    lot.request('SELL', at(0))
    for n in (4, 5):
        advance(db, lot, n)
        assert lot.units == 100 and lot.side == 'SELL'
    advance(db, lot, 6)
    assert lot.units == 0 and lot.events[-2]['details']['ref_price'] == 19_000


def test_listing_before_delivery_does_not_release_shares(market):
    action(market, 'ISS', title='Cổ phiếu thưởng', ratio=1, listing=5, payout=6)
    stock(market, 0)
    lot = buy()
    advance(market, lot, 0)
    for n in (4, 5, 6):
        stock(market, n, 10_000, ref=10_000)
        assert advance(market, lot, n).value == 2_000_000
        assert lot.units == (200 if n == 6 else 100)
