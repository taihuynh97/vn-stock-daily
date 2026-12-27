"""Tiền gửi ACB: đồng gốc không phải lãi phải thu, không khớp bằng biểu tương lai."""
from datetime import date, datetime, timedelta
import json

import duckdb
import pytest

from src.simulation.model import Calendar, Context, Lot, Mark, VN
from src.simulation.savings import DEFAULTS, advance
from src.strategy_assets import init_assets


MON = date(2026, 12, 21)
WEEK = timedelta(days=7)
PRINCIPAL = 36_500_000  # 0,5%/năm = 500 đ/ngày, KKH 0,01% = 10 đ/ngày


@pytest.fixture
def con():
    with duckdb.connect() as db:
        init_assets(db)
        yield db


def at(day, hour=18):
    return datetime(day.year, day.month, day.day, hour, tzinfo=VN)


def context(con, day, holidays=(), **rules):
    return Context(con, at(day), Calendar(frozenset(holidays)), {'savings': DEFAULTS | rules})


def quote(con, day, pct, tenor='1W', product='traditional_lck', *, seen=None, minimum=None):
    if tenor.endswith('W') and minimum is None:
        minimum = 10_000_000
    con.execute('INSERT INTO raw_deposit_rates VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)', [
        day, product, tenor, pct, minimum, 200_000_000 if product == 'online_lck' else None,
        None, 'https://acb.com.vn/lai-suat-tien-gui', seen or at(day, 9),
    ])


def buy(day=MON, tenor='1W', amount=PRINCIPAL):
    lot = Lot('s1', 'ACB:' + tenor)
    lot.request('BUY', at(day, 10), amount)
    return lot


def test_rate_locked_when_placed_and_renewed_at_new_rate(con):
    quote(con, MON, 0.5, seen=at(MON, 10))
    quote(con, MON, 0.4, seen=at(MON, 11))  # Đính chính sau quyết định.
    quote(con, MON + WEEK, 0.3)
    lot = buy()
    advance(context(con, MON), lot)
    assert (lot.units, lot.reserved, lot.side) == (PRINCIPAL, 0, '')
    assert sum(e['cash'] for e in lot.events) == -PRINCIPAL
    lot.events.clear()
    for n in range(1, 7):
        mark = advance(context(con, MON + timedelta(days=n)), lot)
        assert mark.value == PRINCIPAL + 500 * n
        assert lot.meta['accrued_interest_vnd'] == 500 * n
        assert not lot.events
    assert mark.exit_value == PRINCIPAL
    ctx = context(con, MON + WEEK)
    mark = advance(ctx, lot)
    assert lot.units == mark.value == PRINCIPAL + 3_500
    assert lot.meta['accrued_interest_vnd'] == 0
    event, = lot.events
    assert event['cash'] == 0 and event['units'] == event['details']['interest_vnd'] == 3_500
    assert advance(ctx, lot) == mark and len(lot.events) == 1
    assert advance(context(con, MON + timedelta(days=8)), lot).value == PRINCIPAL + 3_500 + 300
    json.dumps(vars(lot))


def test_missing_open_rate_keeps_reservation_until_fresh_quote(con):
    quote(con, MON - timedelta(days=1), 1.0)
    quote(con, MON, 0.5, seen=at(MON, 11))
    lot = buy()
    assert advance(context(con, MON), lot).warning
    assert lot.reserved == PRINCIPAL and not lot.events
    tomorrow = MON + timedelta(days=1)
    assert advance(context(con, tomorrow), lot).warning
    quote(con, tomorrow, 0.4)
    assert advance(context(con, tomorrow), lot).value == PRINCIPAL
    assert lot.meta['opened'] == tomorrow.isoformat() and lot.meta['annual_pct'] == 0.4


@pytest.mark.parametrize('tenor,product,amount,minimum', [
    ('2W', 'traditional_lck', 11_999_999, 12_000_000),
    ('1M', 'online_lck', 999_999, None),
    ('3M', 'online_lck', 200_000_000, None),
])
def test_reject_uncovered_amount(con, tenor, product, amount, minimum):
    quote(con, MON, 0.5, tenor, product, minimum=minimum)
    lot = buy(tenor=tenor, amount=amount)
    advance(context(con, MON, product=product), lot)
    assert not lot.reserved and not lot.units
    event, = lot.events
    assert event['details']['status'] == 'rejected' and event['cash'] == 0


def test_weekly_holiday_defers_counter_cash_without_inventing_interest(con):
    quote(con, MON, 0.5, '2W')
    lot = buy(tenor='2W')
    maturity = MON + 2 * WEEK
    holidays = [maturity]
    advance(context(con, MON, holidays), lot)
    lot.request('SELL', at(maturity - timedelta(days=1)))
    due = PRINCIPAL + 7_000
    assert advance(context(con, maturity, holidays), lot) == Mark(due, due, maturity)
    assert lot.units == PRINCIPAL and lot.side == 'SELL'
    ctx = context(con, maturity + timedelta(days=1), holidays)
    assert advance(ctx, lot) == advance(ctx, lot) == Mark(0, 0, None)
    assert not lot.units and not lot.side
    assert sum(e['cash'] for e in lot.events) == 7_000


@pytest.mark.parametrize('tenor,start,maturity,interest', [
    ('1M', date(2024, 1, 31), date(2024, 2, 29), 116_000),
    ('3M', date(2026, 11, 30), date(2027, 2, 28), 360_000),
])
def test_calendar_months_act_365_and_round_only_at_end(con, tenor, start, maturity, interest):
    quote(con, start, 4.0, tenor, 'online_lck')
    lot = buy(start, tenor, PRINCIPAL + 100)
    rules = dict(product='online_lck', auto_renew=False)
    advance(context(con, start, **rules), lot)
    assert lot.meta['maturity'] == maturity.isoformat()
    assert advance(context(con, maturity, **rules), lot) == Mark(0, 0, None)
    # 100 đồng lẻ × 4% × 90/365 = 0,986 → 1 đồng; với 29 ngày là 0,318 → 0 đồng.
    assert sum(e['cash'] for e in lot.events) == interest + (tenor == '3M')


def test_missing_renewal_preserves_due_without_backdating(con):
    quote(con, MON, 0.5)
    lot = buy()
    advance(context(con, MON), lot)
    lot.events.clear()
    due = MON + WEEK
    quote(con, due, 0.4, seen=at(due, 19))
    mark = advance(context(con, due), lot)
    assert mark.warning and mark.value == mark.exit_value == PRINCIPAL + 3_500
    assert lot.units == PRINCIPAL and not lot.events
    later = due + timedelta(days=1)
    assert advance(context(con, later), lot).warning
    quote(con, later, 0.3)
    assert advance(context(con, later), lot).value == PRINCIPAL + 3_500
    assert lot.meta['opened'] == later.isoformat() and lot.meta['annual_pct'] == 0.3


def test_online_weekend_compounding_over_tier_releases_entire_balance(con):
    sunday = MON - timedelta(days=1)
    for day in [sunday, sunday + WEEK]:
        quote(con, day, 0.5, product='online_lck')
    lot = buy(sunday, amount=199_999_999)
    advance(context(con, sunday, product='online_lck'), lot)
    assert lot.units == 199_999_999
    mark = advance(context(con, sunday + WEEK, product='online_lck'), lot)
    assert mark.warning and not lot.units
    assert sum(e['cash'] for e in lot.events) == 19_178


def test_early_withdrawal_waits_for_notice_and_charges_counting_fee(con):
    quote(con, MON, 0.5)
    lot = buy()
    advance(context(con, MON), lot)
    lot.request('SELL', at(MON, 11))
    mark = advance(context(con, MON), lot)
    assert lot.side == 'SELL' and mark.exit_value == PRINCIPAL - 20_000
    assert advance(context(con, MON + timedelta(days=1)), lot) == Mark(0, 0, None)
    assert sum(e['cash'] for e in lot.events) == -20_000
    assert sum(e['fee'] for e in lot.events) == 20_000
    assert not lot.side and not lot.units


def test_missing_demand_does_not_forfeit_principal_or_assume_zero(con):
    quote(con, MON, 4, '1M')
    lot = buy(tenor='1M')
    advance(context(con, MON), lot)
    day = MON + WEEK
    lot.request('SELL', at(day - timedelta(days=1)))
    quote(con, MON, 0.05, 'demand', 'demand')
    quote(con, day, 0.03, 'demand', 'demand', seen=at(day, 19))
    mark = advance(context(con, day), lot)
    assert mark.warning and mark.value == PRINCIPAL + 28_000 and mark.exit_value is None
    assert lot.units == PRINCIPAL and lot.side == 'SELL'
    tomorrow = day + timedelta(days=1)
    quote(con, tomorrow, 0.01, 'demand', 'demand')
    advance(context(con, tomorrow), lot)
    assert sum(e['cash'] for e in lot.events) == 80
    assert not lot.units and not lot.side


def test_overdue_renewal_cannot_pay_at_closed_counter(con):
    friday = MON + timedelta(days=4)
    lot = buy(friday)
    quote(con, friday, 0.5)
    advance(context(con, friday), lot)
    due = friday + WEEK
    assert advance(context(con, due), lot).warning
    saturday = due + timedelta(days=1)
    lot.request('SELL', at(saturday))
    mark = advance(context(con, saturday), lot)
    assert mark.warning and mark.value == PRINCIPAL + 3_500 and lot.side == 'SELL'
    assert advance(context(con, due + timedelta(days=3)), lot) == Mark(0, 0, None)
    assert sum(e['cash'] for e in lot.events) == 3_500
