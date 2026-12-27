"""Quỹ mở: ngày chốt, ngày NAV, ngày giao dịch và ngày thấy NAV là bốn mốc riêng."""
from datetime import date, datetime, timedelta
import json

import duckdb
import pytest

from src.simulation import funds
from src.simulation.model import Calendar, Context, Lot, Mark, VN
from src.strategy_assets import init_assets


@pytest.fixture
def con():
    with duckdb.connect() as db:
        init_assets(db)
        yield db


def at(day, clock='18:00'):
    return datetime.fromisoformat(f'{day}T{clock}').replace(tzinfo=VN)


def terms(con, symbol, day, *, minimum=100_000, buy=0, clock='09:00', first=2):
    frequency = ('2 lần/tuần vào ngày thứ Ba và thứ Năm hằng tuần' if symbol == 'VFF'
                 else 'Hằng ngày (từ thứ 2 đến thứ 6)')
    tiers = [dict(from_day=1, to_day=364, fee_pct=first),
             dict(from_day=365, to_day=729, fee_pct=0.5 if symbol == 'VFF' else 1),
             dict(from_day=730, to_day=None, fee_pct=0)]
    con.execute('''INSERT INTO raw_fund_terms VALUES (?, ?, ?, ?, 1.75, ?, 0, ?, 'terms', ?)''',
                [day, symbol, frequency, minimum, buy, json.dumps(tiers), at(day, clock)])


def nav(con, symbol, day, price, seen):
    con.execute("INSERT INTO raw_fund_nav VALUES (?, ?, ?, 'nav', ?)", [symbol, day, price, seen])


def close(con, lot, day, *holidays):
    calendar = Calendar(frozenset(date.fromisoformat(h) for h in holidays))
    return funds.advance(Context(con, at(day), calendar, {'funds': funds.DEFAULTS}), lot)


def test_vff_cutoff_then_wait_for_exact_nav_and_spend_only_once(con):
    lot = Lot('bond', 'VFF')
    terms(con, 'VFF', '2026-12-21', buy=0.75)
    terms(con, 'VFF', '2026-12-26')
    nav(con, 'VFF', '2026-12-21', 11_000, at('2026-12-22'))
    nav(con, 'VFF', '2026-12-23', 12_000, at('2026-12-25', '18:01'))
    nav(con, 'VFF', '2026-12-23', 19_000, at('2026-12-27'))
    lot.request('BUY', at('2026-12-21', '14:40'), 10_000_000)
    # Đúng 14:40 đã lỡ kỳ thứ Ba. NAV thứ Hai không được dùng thay thứ Tư.
    assert close(con, lot, '2026-12-21') == Mark(0, 0, None)
    assert lot.order['deal_date'] == '2026-12-24'
    assert lot.order['cutoff_at'] == '2026-12-23T14:40:00+07:00'
    assert lot.order['nav_date'] == '2026-12-23'
    lot.events.clear()
    assert not close(con, lot, '2026-12-22').warning
    assert not close(con, lot, '2026-12-23').warning
    assert '2026-12-23' in close(con, lot, '2026-12-24').warning
    assert close(con, lot, '2026-12-25').warning
    assert not lot.events and not lot.units and lot.reserved == 10_000_000
    # Ví dụ bản cáo bạch tr. 34: phí 75.000, làm tròn xuống 827,08 CCQ.
    assert close(con, lot, '2026-12-26') == Mark(9_924_960, 9_716_536, date(2026, 12, 23))
    assert lot.units == 82_708 and not lot.side and not lot.reserved
    assert lot.meta['acquired'] == '2026-12-24'
    fill, closed = lot.events
    assert fill['cash'] == -10_000_000 and fill['fee'] == 75_000
    assert closed['details']['status'] == 'filled'
    lot.events.clear()
    assert close(con, lot, '2026-12-27').value == 15_714_520
    assert lot.units == 82_708 and not lot.events


def test_veof_monday_uses_sunday_nav_and_friday_cutoff(con):
    lot = Lot('stock', 'VEOF')
    terms(con, 'VEOF', '2026-12-18')
    nav(con, 'VEOF', '2026-12-18', 19_000, at('2026-12-19'))
    nav(con, 'VEOF', '2026-12-20', 20_000, at('2026-12-21'))
    lot.request('BUY', at('2026-12-18', '14:39:59'), 100_000)
    assert close(con, lot, '2026-12-20') == Mark(0, 0, None)
    assert lot.order['deal_date'] == '2026-12-21'
    assert close(con, lot, '2026-12-21') == Mark(100_000, 97_900, date(2026, 12, 20))
    assert lot.units == 500
    # Giữ ngày giá cũ để hiển thị nhưng cảnh báo khi đã thiếu một kỳ.
    mark = close(con, lot, '2026-12-22')
    assert mark.warning and mark.as_of == date(2026, 12, 20)


def test_vff_holiday_moves_cutoff_but_not_nav_to_prior_workday(con):
    lot = Lot('bond', 'VFF')
    terms(con, 'VFF', '2026-12-21')
    holidays = ('2026-12-22', '2026-12-23')
    lot.request('BUY', at('2026-12-21', '13:00'), 1_000_000)
    close(con, lot, '2026-12-21', *holidays)
    assert lot.order['cutoff_at'] == '2026-12-21T14:40:00+07:00'
    assert lot.order['nav_date'] == '2026-12-23' and lot.order['deal_date'] == '2026-12-24'


def test_veof_saturday_misses_monday_and_tuesday_holiday(con):
    lot = Lot('stock', 'VEOF')
    terms(con, 'VEOF', '2026-12-18')
    lot.request('BUY', at('2026-12-19', '08:00'), 1_000_000)
    close(con, lot, '2026-12-19', '2026-12-22')
    assert lot.order['cutoff_at'] == '2026-12-21T14:40:00+07:00'
    assert lot.order['deal_date'] == '2026-12-23'


@pytest.mark.parametrize('day,reason', [('2026-12-21', 'tối thiểu'), ('2026-12-16', 'biểu phí')])
def test_not_eligible_at_placement_even_if_later_terms_allow_purchase(con, day, reason):
    terms(con, 'VFF', day, minimum=200_000)
    terms(con, 'VFF', '2026-12-21', clock='15:00')
    lot = Lot('small', 'VFF')
    lot.request('BUY', at('2026-12-21', '11:00'), 150_000)
    close(con, lot, '2026-12-21')
    assert not lot.side and not lot.units and not lot.reserved
    assert lot.events[0]['details']['status'] == 'rejected'
    assert reason in lot.events[0]['details']['reason']


def test_preannounced_nav_cannot_fill_even_after_correction(con):
    terms(con, 'VFF', '2026-12-21')
    nav(con, 'VFF', '2026-12-21', 22_000, at('2026-12-21', '09:00'))
    nav(con, 'VFF', '2026-12-21', 23_000, at('2026-12-22'))
    lot = Lot('invalid', 'VFF')
    lot.request('BUY', at('2026-12-21', '13:00'), 500_000)
    assert close(con, lot, '2026-12-22').warning
    assert not lot.units and lot.reserved == 500_000


@pytest.mark.parametrize('seen,expected_due', [('2026-12-23', '2026-12-31'), ('2027-01-04', '2027-01-04')])
def test_sale_waits_for_nav_taxes_gross_pays_net_no_backdating(con, seen, expected_due):
    lot = Lot('stock', 'VEOF', units=50_012, meta={'acquired': '2025-12-22'})
    terms(con, 'VEOF', '2026-12-21')
    nav(con, 'VEOF', '2026-12-20', 11_500, at('2026-12-21'))
    nav(con, 'VEOF', '2026-12-21', 12_000, at(seen))
    holidays = ('2026-12-25', '2026-12-28')
    lot.request('SELL', at('2026-12-21', '12:00'))
    close(con, lot, '2026-12-21', *holidays)
    assert lot.order['due'] == '2026-12-31'
    assert close(con, lot, '2026-12-22', *holidays).warning
    assert lot.units == 50_012 and not lot.receivables
    assert close(con, lot, seen, *holidays) == Mark(0, 0, None)
    assert not lot.units and not lot.side
    sale = lot.events[-2]
    assert sale['details']['holding_days'] == 365
    assert sale['cash'] == 0 and sale['fee'] == 60_014 and sale['tax'] == 6_001
    assert lot.receivables == [dict(amount=5_935_425, due=expected_due, reason='Bán VEOF')]


@pytest.mark.parametrize('symbol,middle', [('VFF', 994_000), ('VEOF', 989_000)])
def test_exit_value_fee_boundaries_and_two_calendar_years(con, symbol, middle):
    bought = date(2026, 12, 22)
    lot = Lot('lot', symbol, units=5_000, meta={'acquired': bought.isoformat()})
    # Đi qua năm nhuận 2028: ngày thứ 730 vẫn chưa đủ hai năm.
    for age, net in [(364, 979_000), (365, middle), (729, middle), (730, 999_000), (731, 1_000_000)]:
        day = bought + timedelta(days=age)
        terms(con, symbol, day)
        nav(con, symbol, day - timedelta(days=1), 20_000, at(day))
        mark = close(con, lot, day)
        assert (mark.value, mark.exit_value) == (1_000_000, net)
    assert not lot.events


def test_vff_redemption_uses_observed_fee_not_management_or_fixed_rate(con):
    lot = Lot('bond', 'VFF', units=5_000, meta={'acquired': '2026-12-17'})
    terms(con, 'VFF', '2026-12-21', first=1.25)
    terms(con, 'VFF', '2026-12-22')
    nav(con, 'VFF', '2026-12-21', 20_000, at('2026-12-22'))
    lot.request('SELL', at('2026-12-21', '14:39'))
    close(con, lot, '2026-12-22')
    assert lot.receivables[0]['amount'] == 986_500
    assert lot.events[-2]['fee'] == 12_500
