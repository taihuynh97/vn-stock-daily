"""Đối chiếu sổ-ngày, chống nhìn trước và chạy lặp trên schema thật Phase 1."""
from datetime import date, datetime, timedelta
import json

import duckdb
import pytest

from src import strategy_assets, warehouse
from src.simulation.__main__ import report
from src.simulation.book import Book
from src.simulation.engine import calendar, liquidate, load_rules, run
from src.simulation.model import Context, VN

AT = datetime(2026, 12, 27, 18, tzinfo=VN)
DAY = timedelta(days=1)


@pytest.fixture
def db():
    with duckdb.connect() as con:
        warehouse.init_warehouse(con)
        strategy_assets.init_assets(con)
        yield con


def quote(con, at, product='Vàng miếng SJC 999.9', bid=14_000_000, ask=14_300_000, seen=None):
    con.execute('''INSERT INTO raw_gold_quotes
        (product, region, quoted_at, bid_vnd_chi, ask_vnd_chi, source_url, first_seen_at)
        VALUES (?, 'Hồ Chí Minh', ?, ?, ?, 'pnj', ?)''',
        [product, at.replace(hour=9), bid, ask, seen or at])


def latest(con, run_id, asset='SJC'):
    return con.execute('''SELECT cash, available, reserved, total, pnl, exit_value, status
        FROM sim_daily WHERE run_id=? AND book=? ORDER BY day DESC LIMIT 1''', [run_id, asset]).fetchone()


def test_two_sides_once_and_separate_exit(db, capsys):
    rules = dict(load_rules(), benchmarks=['CASH', 'SJC', 'PNJ_RING'])
    for offset in (0, 1, 2):
        quote(db, AT + DAY * offset)
    quote(db, AT + DAY, 'Nhẫn Trơn PNJ 999.9', 12_000_000, 12_100_000)
    assert run(db, 'main', AT, rules) == 3
    assert latest(db, 'main')[:3] == (100_000_000, 0, 100_000_000)
    assert latest(db, 'main', 'CASH')[:3] == (100_000_000, 100_000_000, 0)
    assert run(db, 'main', AT + DAY) == 3
    # 6 chỉ x 14.3 triệu, dư 14.2 triệu; bán lại 84 triệu. Không trừ spread lần hai.
    assert latest(db, 'main') == (14_200_000, 14_200_000, 0, 98_200_000, -1_800_000, 98_200_000, 'ok')
    assert latest(db, 'main', 'PNJ_RING')[4] == -800_000
    assert liquidate(db, 'main', 'exit') == 3
    assert liquidate(db, 'main', 'exit') == 0
    assert latest(db, 'exit')[-1] == 'pending'
    run(db, 'exit', AT + 2 * DAY)
    assert latest(db, 'exit')[:5] == (98_200_000, 98_200_000, 0, 98_200_000, -1_800_000)
    assert latest(db, 'main')[0] == 14_200_000
    assert latest(db, 'exit', 'PNJ_RING')[-1] == 'unconfirmed'
    assert db.execute("SELECT side,status FROM sim_orders WHERE book='SJC' ORDER BY placed_at").fetchall() == [
        ('BUY', 'filled'), ('SELL', 'filled')]
    assert db.execute("SELECT sum(cash_delta), sum(units_delta) FROM sim_ledger WHERE run_id='exit' AND book='SJC'").fetchone() == (98_200_000, 0)
    report(db, 'exit')
    text = capsys.readouterr().out
    assert '98,200,000' in text and 'Giá vàng cũ' in text


def test_immutable_point_in_time_catchup_and_pending_exit(db):
    rules = dict(load_rules(), benchmarks=['SJC'])
    quote(db, AT + DAY, seen=AT + 2 * DAY)
    quote(db, AT + 3 * DAY)
    quote(db, AT + 4 * DAY)
    run(db, 'a', AT, rules)
    liquidate(db, 'a', 'b')
    assert run(db, 'b', AT + 4 * DAY) == 4
    assert db.execute("SELECT day FROM sim_ledger WHERE kind='gold_buy'").fetchall() == [(date(2026, 12, 30),)]
    assert db.execute("SELECT day FROM sim_ledger WHERE kind='gold_sell'").fetchall() == [(date(2026, 12, 31),)]
    before = db.execute('SELECT * FROM sim_ledger ORDER BY run_id,day,seq').fetchall()
    assert run(db, 'b', AT + 4 * DAY + timedelta(hours=2)) == 0
    assert db.execute('SELECT * FROM sim_ledger ORDER BY run_id,day,seq').fetchall() == before
    with pytest.raises(ValueError, match='run_id mới'):
        run(db, 'a', AT + 4 * DAY, dict(rules, capital_vnd=1))
    assert db.execute("SELECT count(*) FROM sim_daily WHERE run_id='a'").fetchone()[0] == 1


def test_bad_book_rolls_back_all_then_retries(db):
    with pytest.raises(ValueError, match='tài sản'):
        run(db, 'bad', AT, dict(load_rules(), benchmarks=['CASH', 'INVALID']))
    for table in ['sim_daily', 'sim_ledger', 'sim_runs', 'sim_decisions']:
        assert db.execute(f'SELECT count(*) FROM {table}').fetchone()[0] == 0
    assert run(db, 'bad', AT, dict(load_rules(), benchmarks=['CASH'])) == 1


def test_unavailable_cash_and_no_double_settlement(db):
    rules = load_rules()
    b = Book(20_000_000)
    lot = b.buy('SJC', 10_000_000, AT)
    lot.credit(5_000_000, AT.date() + 2 * DAY, 'tiền bán chờ về')
    with pytest.raises(ValueError, match='khả dụng'):
        b.buy('VFF', 10_000_001, AT)
    quote(db, AT + DAY)
    for offset, expected in [(1, 20_000_000), (2, 25_000_000), (3, 25_000_000)]:
        _, journal = b.advance(Context(db, AT + offset * DAY, calendar(rules), rules))
        assert b.available == expected
        if offset == 1:
            assert lot.units == 0 and not lot.side
            assert journal[-1][1]['details']['status'] == 'rejected'
    assert b.receivable == 0


def test_empty_feeds_do_not_fabricate_positions(db):
    assert run(db, 'empty', AT) == 9
    assert db.execute("SELECT count(*) FROM sim_orders WHERE status='filled'").fetchone()[0] == 0
    rows = db.execute("SELECT positions FROM sim_daily WHERE book!='CASH'").fetchall()
    assert all(json.loads(p)[0]['lot']['units'] == 0 for p, in rows)


def test_vsdc_cross_year_and_culture_day():
    cal = calendar(load_rules())
    assert cal.after(date(2026, 11, 20), 2) == date(2026, 11, 25)
    assert cal.after(date(2026, 12, 30), 2) == date(2027, 1, 4)
    assert cal.after(date(2027, 2, 2), 2) == date(2027, 2, 11)


def test_fund_missing_terms_then_resume_and_cash_arrival(db):
    rules = dict(load_rules(), benchmarks=['VFF'])
    run(db, 'fund', AT, rules)
    assert latest(db, 'fund', 'VFF')[4] is None
    for offset in (1, 4, 5):
        at = AT + DAY * offset
        db.execute('''INSERT INTO raw_fund_terms VALUES (?, 'VFF', ?, 100000, 1, 0, 0, ?, 'terms', ?)''',
                   [at.date(), '2 lần/tuần vào ngày thứ Ba và thứ Năm hằng tuần',
                    '[{"from_day":1,"to_day":null,"fee_pct":2}]', at])
    # Thứ Hai sau hạn: lệnh mua thứ Năm 31/12, NAV 30/12, công bố 1/1.
    db.execute("INSERT INTO raw_fund_nav VALUES ('VFF', '2026-12-30', 10000, 'nav', ?)", [AT + DAY * 5])
    run(db, 'fund', AT + 4 * DAY)
    assert latest(db, 'fund', 'VFF')[2] == 100_000_000
    run(db, 'fund', AT + 5 * DAY)
    assert latest(db, 'fund', 'VFF')[:6] == (0, 0, 0, 100_000_000, 0, 97_900_000)
    assert db.execute('SELECT status FROM sim_orders ORDER BY placed_at').fetchall() == [('rejected',), ('filled',)]
    liquidate(db, 'fund', 'out')
    # Đặt 1/1 ngày nghỉ, T=5/1. Không chi được tiền khi NAV đã biết nhưng chưa về.
    db.execute("INSERT INTO raw_fund_nav VALUES ('VFF', '2027-01-04', 10000, 'nav', ?)", [AT + DAY * 9])
    run(db, 'out', AT + 9 * DAY)
    assert db.execute("SELECT available, receivable, fees, taxes FROM sim_daily WHERE run_id='out' AND day='2027-01-05'").fetchone() == (0, 97_900_000, 2_000_000, 100_000)
    run(db, 'out', AT + 16 * DAY)
    assert latest(db, 'out', 'VFF')[:5] == (97_900_000, 97_900_000, 0, 97_900_000, -2_100_000)


def test_etf_board_exit_restarts_across_holiday(db):
    for offset in (-2, 1, 2, 3, 4):
        at = AT + offset * DAY
        db.execute("""INSERT INTO raw_etf_prices VALUES
            ('E1VFVN30', ?, 'board', 20000, 20100, 19900, 20000, 500000, 'etf', ?)""", [at.date(), at])
    run(db, 'etf', AT, dict(load_rules(), benchmarks=['E1VFVN30'], capital_vnd=2_100_000))
    run(db, 'etf', AT + DAY)
    liquidate(db, 'etf', 'sell')
    run(db, 'sell', AT + DAY * 3)
    assert db.execute("SELECT count(*) FROM sim_ledger WHERE kind='equity_sell'").fetchone()[0] == 0
    run(db, 'sell', AT + DAY * 8)
    # 31/12 bán, 4/1 mới là T+1, 5/1 có tiền. Lãi/lỗ = -2.000 trượt, -6.001 phí, -1.999 thuế.
    assert latest(db, 'sell', 'E1VFVN30')[1] == 95_998
    run(db, 'sell', AT + DAY * 9)
    assert latest(db, 'sell', 'E1VFVN30')[1:5] == (2_090_000, 0, 2_090_000, -10_000)
