"""Quyết định từ ảnh phiên: không đọc lại mart, không nhầm thiếu dữ liệu với rổ rỗng."""
from dataclasses import replace
from datetime import datetime, timedelta
import json

import duckdb
import pytest

from src import graham_screen, strategy_snapshot
from src.simulation.model import Calendar, Context, VN
from src.simulation.signals import read_market

NOW = datetime(2026, 8, 7, 17, 30, tzinfo=VN)
DAY = NOW.date()


@pytest.fixture
def ctx():
    screen = graham_screen.load_config()
    trial = dict(version='v1', min_turnover_vnd=10**9, min_sessions=50,
                 min_breadth_count=3, min_coverage_pct=75, max_stocks=2)
    with duckdb.connect() as con:
        strategy_snapshot.init_snapshots(con)
        con.execute('INSERT INTO strategy_sessions VALUES (?, ?, ?, ?, 110, 100, 4)',
                    [DAY, NOW, screen['version'], json.dumps(screen)])
        con.execute('''
            CREATE TABLE strategy_inputs AS
            SELECT ?::DATE trade_date, symbol, 'HOSE' exchange, 'NONFIN' com_class,
                   5e12 market_cap, 5e12 market_cap_current, 5e9 avg_turnover_20d,
                   90 data_quality_score, FALSE is_loss_making, 0 loss_quarters_12q_actual,
                   pe pe_current, 1.0 pb_current, 6 dividend_years_consecutive, 2 current_ratio,
                   0.2 roe_avg_8q, 0.7 roe_stability, 0.15 earnings_cagr_3y, 0.09 revenue_cagr_3y,
                   0.7 growth_consistency, quality quality_score, 75 growth_score,
                   'qua' risk_gate, '[]' risk_flags, ?::DATE price_as_of, DATE '2026-06-30' ratio_as_of,
                   20 AS close, adj adj_close, 10 ma50, 50 sessions_1y
            FROM (VALUES ('AAA', 8, 65, 12), ('BBB', 9, 70, 13),
                         ('CCC', 7, 90, 11), ('DDD', 6, 80, 9)) AS s(symbol, pe, quality, adj)
        ''', [DAY, DAY])
        for lens, passed in [('gia_tri', ['BBB', 'AAA', 'CCC', 'DDD']),
                             ('tang_truong', ['DDD', 'CCC', 'BBB', 'AAA'])]:
            con.execute('INSERT INTO strategy_screens VALUES (?, ?, ?, ?, ?, ?)',
                        [DAY, lens, '[{"id":"vu_tru","remaining":4}]', json.dumps(passed), '[]', '[]'])
        yield Context(con, NOW, Calendar(frozenset()), dict(screen=screen, trial=trial))


def test_frozen_order_no_live_mart_or_lookahead(ctx):
    market = read_market(ctx)
    assert not market['error'] and not market['breadth_error']
    assert market['screens']['gia_tri']['selected'] == ['BBB', 'AAA']
    assert market['screens']['tang_truong']['selected'] == ['DDD', 'CCC']
    assert market['metrics']['first_seen_at'] == NOW.isoformat()
    assert market['metrics']['trade_date'] == DAY.isoformat()
    assert market['metrics']['screen_source'] == 'strategy_screens'
    json.dumps(market, allow_nan=False)
    for when in [NOW - timedelta(microseconds=1), NOW + timedelta(days=3)]:
        unavailable = read_market(replace(ctx, now=when, known=when))
        assert unavailable['error'] and unavailable['breadth_error']
        assert unavailable['regime'] is None and not unavailable['gates']
        assert not unavailable['screens']['gia_tri']['selected']
    ctx.con.execute('''
        INSERT INTO strategy_sessions SELECT trade_date + 3, first_seen_at + INTERVAL 3 DAY,
            config_version, screen_config, 80, 90, priced_symbols FROM strategy_sessions;
        INSERT INTO strategy_inputs SELECT * REPLACE (trade_date + 3 AS trade_date,
            'cho_bctc_ke_tiep' AS risk_gate) FROM strategy_inputs;
        INSERT INTO strategy_screens SELECT * REPLACE (trade_date + 3 AS trade_date,
            '[]' AS passed) FROM strategy_screens
    ''')
    assert read_market(ctx) == market


def test_replay_uses_frozen_run_config_even_if_version_not_bumped(ctx):
    # Chụp với phễu rộng, chạy lại theo ngưỡng cũ chặt hơn, xếp theo chính Graham.
    cfg = ctx.rules['screen']
    next(s for s in cfg['lenses']['gia_tri']['steps'] if s['id'] == 'pe_toi_da')['max'] = 7
    ctx.con.execute("UPDATE strategy_inputs SET risk_gate='cho_bctc_ke_tiep' WHERE symbol='CCC'")
    ctx.con.execute("UPDATE strategy_inputs SET loss_quarters_12q_actual=NULL WHERE symbol='BBB'")
    market = read_market(ctx)
    assert not market['error'] and market['metrics']['screen_source'] == 'strategy_inputs'
    value = market['screens']['gia_tri']
    assert value['passed'] == value['selected'] == ['DDD']
    assert value['waiting'] == ['CCC'] and value['unverifiable'] == ['BBB']
    assert value['steps'][-1]['remaining'] == 2
    assert market['screens']['tang_truong']['selected'] == ['DDD', 'AAA']
    assert json.loads(ctx.con.execute("SELECT passed FROM strategy_screens WHERE lens='gia_tri'").fetchone()[0]) == [
        'BBB', 'AAA', 'CCC', 'DDD']


def test_gates_and_evidence_before_position_limit(ctx):
    ctx.con.execute('''
        UPDATE strategy_inputs SET risk_gate='doc_tin_truoc', risk_flags='[{"code":"ty_so_cu"}]'
        WHERE symbol='BBB';
        UPDATE strategy_inputs SET risk_gate=NULL, risk_flags=NULL WHERE symbol='AAA';
        UPDATE strategy_inputs SET risk_gate='cho_bctc_ke_tiep' WHERE symbol='CCC';
        UPDATE strategy_screens SET passed='["BBB","AAA","DDD"]', waiting='["CCC"]'
    ''')
    market = read_market(ctx)
    assert not market['error'] and market['gates']['AAA'] is None
    value = market['screens']['gia_tri']
    assert value['steps'] == [{'id': 'vu_tru', 'remaining': 4}]
    assert value['passed'] == ['BBB', 'AAA', 'DDD'] and value['waiting'] == ['CCC']
    assert value['selected'] == ['DDD']
    assert value['flags']['BBB'] == [{'code': 'ty_so_cu'}] and value['flags']['AAA'] is None
    assert value['gates']['CCC'] == 'cho_bctc_ke_tiep'
    assert value['as_of']['DDD'] == {'price_as_of': DAY.isoformat(), 'ratio_as_of': '2026-06-30'}
    assert set(value['excluded']) == {'AAA', 'BBB'}


def test_liquidity_and_unavailable_quotes_do_not_buy(ctx):
    ctx.con.execute('''
        UPDATE strategy_inputs SET sessions_1y=49 WHERE symbol='AAA';
        UPDATE strategy_inputs SET avg_turnover_20d=999999999 WHERE symbol='BBB';
        UPDATE strategy_inputs SET price_as_of=trade_date-1, close=NULL WHERE symbol='CCC';
        UPDATE strategy_inputs SET exchange='HNX', avg_turnover_20d=1000000000 WHERE symbol='DDD';
        UPDATE strategy_sessions SET priced_symbols=3
    ''')
    market = read_market(ctx)
    assert not market['error'] and market['screens']['gia_tri']['selected'] == ['DDD']
    assert market['metrics']['universe_count'] == 2 and market['metrics']['coverage_pct'] == 50
    assert market['breadth_error'] and market['regime'] is None
    ctx.con.execute("UPDATE strategy_inputs SET exchange='UPCOM' WHERE symbol='DDD'")
    market = read_market(ctx)
    assert not market['error'] and not market['screens']['gia_tri']['selected']


def test_empty_is_not_blocked_or_missing(ctx):
    ctx.con.execute("UPDATE strategy_inputs SET risk_gate='doc_tin_truoc'")
    blocked = read_market(ctx)
    assert not blocked['error']
    assert blocked['screens']['gia_tri']['passed'] and not blocked['screens']['gia_tri']['selected']
    ctx.con.execute("UPDATE strategy_screens SET passed='[]'")
    empty = read_market(ctx)
    assert not empty['error'] and not empty['screens']['gia_tri']['passed']
    ctx.con.execute("DELETE FROM strategy_screens WHERE lens='gia_tri'")
    missing = read_market(ctx)
    assert missing['error'] and not missing['screens']['gia_tri']['selected']
    assert not missing['breadth_error'] and missing['regime'] == 'bull'


@pytest.mark.parametrize('loss', [
    'DROP TABLE strategy_sessions', 'DROP TABLE strategy_inputs', 'DELETE FROM strategy_inputs',
    'DELETE FROM strategy_sessions', "DELETE FROM strategy_inputs WHERE symbol='AAA'",
    "UPDATE strategy_inputs SET ratio_as_of=trade_date+1 WHERE symbol='AAA'",
])
def test_missing_or_corrupt_market_cannot_create_targets(ctx, loss):
    ctx.con.execute(loss)
    market = read_market(ctx)
    assert market['error'] and market['breadth_error'] and market['regime'] is None
    assert not market['gates']
    assert all(not s['selected'] for s in market['screens'].values())
    json.dumps(market, allow_nan=False)


@pytest.mark.parametrize('loss', [
    'DROP TABLE strategy_screens', "UPDATE strategy_screens SET passed=NULL WHERE lens='gia_tri'",
    "UPDATE strategy_screens SET waiting='null'", "UPDATE strategy_screens SET passed='[\"MIA\"]'",
])
def test_incomplete_screen_is_not_cash_signal(ctx, loss):
    ctx.con.execute(loss)
    market = read_market(ctx)
    assert market['error'] and all(not s['selected'] for s in market['screens'].values())
    assert market['gates']['AAA'] == 'qua'


@pytest.mark.parametrize('index,above,regime', [
    (110, 3, 'bull'), (90, 1, 'bear'), (110, 2, 'neutral'), (100, 3, 'neutral'),
    (110, 1, 'neutral'), (90, 3, 'neutral'), (90, 2, 'neutral'), (100, 2, 'neutral'),
])
def test_both_signals_must_agree_and_use_adjusted_price(ctx, index, above, regime):
    ctx.con.execute('UPDATE strategy_sessions SET vnindex_close=?', [index])
    ctx.con.execute('UPDATE strategy_inputs SET adj_close=ma50 WHERE symbol>?', ['ABCD'[above-1] * 3])
    market = read_market(ctx)
    assert not market['breadth_error'] and market['regime'] == regime
    assert market['metrics']['above_ma50'] == above and market['metrics']['breadth_pct'] == 25 * above


def test_adaptive_thresholds_and_missing_history_do_not_block_stocks(ctx):
    ctx.con.execute("UPDATE strategy_inputs SET ma50=NULL WHERE symbol='DDD'")
    market = read_market(ctx)
    assert market['regime'] == 'bull' and market['metrics']['coverage_pct'] == 75
    assert market['metrics']['breadth_count'] == 3 and market['metrics']['breadth_pct'] == 100
    for key, threshold in [('min_coverage_pct', 76), ('min_breadth_count', 4)]:
        rules = ctx.rules | {'trial': ctx.rules['trial'] | {key: threshold}}
        below = read_market(replace(ctx, rules=rules))
        assert below['breadth_error'] and below['regime'] is None and not below['error']
    ctx.con.execute('UPDATE strategy_sessions SET vnindex_ma200=NULL')
    missing = read_market(ctx)
    assert missing['breadth_error'] and missing['regime'] is None
    assert missing['screens']['gia_tri']['selected'] == ['BBB', 'AAA']
