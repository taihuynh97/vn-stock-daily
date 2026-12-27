"""Ràng buộc dữ liệu đầu vào của các danh mục ảo."""
from datetime import datetime, timedelta
import json

import duckdb
import pandas as pd
import pytest

from src import strategy_assets as assets, strategy_data as job, warehouse
from src.dq import SchemaError
from src.sources import etf, http
from tests.conftest_mart import build_fake_mart

NOW = datetime(2026, 8, 7, 17, 37, tzinfo=job.VN)
DAY = NOW.date()


@pytest.fixture
def market(tmp_path):
    db = str(tmp_path / "market.duckdb")
    build_fake_mart(db)
    with duckdb.connect(db) as con:
        warehouse.init_warehouse(con)
        con.execute("""
            INSERT INTO etl_load_log (job_name,target_table,status,watermark,run_at)
            VALUES ('warehouse_daily','raw_price_daily','ok','2026-08-07','2026-08-07 08:50:00');
            ALTER TABLE dim_stock ADD COLUMN sessions_1y BIGINT DEFAULT 200;
            CREATE OR REPLACE TABLE fct_price_daily AS
            SELECT symbol, price_as_of trade_date, last_close AS close, last_close AS adj_close,
                   last_close AS open, last_close AS high, last_close AS low, last_close AS ref_price,
                   100000 AS volume, 18000 AS ma50 FROM mart_stock_scorecard
        """)
        yield con


def test_market_immutable_and_complete(market):
    job.close_market(market, NOW)
    market.execute("UPDATE mart_stock_scorecard SET risk_gate='cho_bctc_ke_tiep', pe_current=100")
    job.close_market(market, NOW + timedelta(hours=1))
    assert market.execute("SELECT count(*), min(first_seen_at), max(vnindex_ma200) "
                          "FROM strategy_sessions").fetchone() == (1, NOW, None)
    assert market.execute("SELECT risk_gate, current_ratio, close, ma50 FROM strategy_inputs "
                          "WHERE symbol='AAA'").fetchall() == [("qua", 2.1, 20000, 18000)]
    screens = market.execute("SELECT lens, passed, steps FROM strategy_screens ORDER BY lens").fetchall()
    assert [row[0] for row in screens] == ["gia_tri", "tang_truong"]
    for _, passed, steps in screens:
        assert 'AAA' in json.loads(passed)
        assert json.loads(steps)[-1]["remaining"] >= 1


def test_snapshot_rollback_and_recovery(market):
    market.execute("DELETE FROM fct_price_daily WHERE symbol='AAA'")
    with pytest.raises(SchemaError, match="đồng bộ"):
        job.close_market(market, NOW)
    assert market.execute("SELECT count(*) FROM strategy_sessions").fetchone()[0] == 0
    market.execute("INSERT INTO fct_price_daily VALUES ('AAA',?,20000,20000,20000,20000,20000,20000,5,18000)", [DAY])
    job.close_market(market, NOW)
    assert market.execute("SELECT count(*) FROM strategy_inputs").fetchone()[0] == 4


def test_late_or_weekend_run_closes_last_session_once(market):
    """Cron trễ qua nửa đêm hoặc sang cuối tuần vẫn chốt đúng phiên thứ Sáu."""
    late = NOW + timedelta(hours=9)
    job.close_market(market, late)
    job.close_market(market, NOW + timedelta(days=1))
    assert market.execute("SELECT trade_date, first_seen_at FROM strategy_sessions").fetchall() == [(DAY, late)]


def test_no_phantom_or_partial_market(market, monkeypatch):
    # Giữa phiên thứ Hai: phiên đóng gần nhất vẫn là thứ Sáu, không chốt giá đang chạy.
    market.execute("UPDATE etl_load_log SET status='partial'")
    monkeypatch.setattr(job.session_sync, 'is_broken', lambda con, day: day == '2026-08-07')
    with pytest.raises(SchemaError, match="nạp đủ giá phiên 2026-08-07"):
        job.close_market(market, NOW + timedelta(days=2, hours=17))
    monkeypatch.undo()
    market.execute("UPDATE etl_load_log SET status='skipped'")
    with pytest.raises(SchemaError, match="nạp đủ"):
        job.close_market(market, NOW)
    market.execute("UPDATE etl_load_log SET status='ok'")
    with pytest.raises(SchemaError, match="2026-08-06"):
        job.close_market(market, NOW.replace(hour=9))
    market.execute("DELETE FROM fct_index_daily WHERE trade_date=?", [DAY])
    with pytest.raises(SchemaError, match="VNINDEX"):
        job.close_market(market, NOW)
    assert market.execute("SELECT count(*) FROM strategy_sessions").fetchone()[0] == 0


def test_rates_after_midnight_belong_to_closed_day():
    with duckdb.connect() as con:
        assets.init_assets(con)
        late = NOW + timedelta(hours=9)
        rates = pd.DataFrame([dict(product='online_lck', tenor='1M', annual_pct=4.0, min_vnd=None,
                                   tier_max_exclusive_vnd=200_000_000, early_withdrawal_terms='r', source_url='a')])
        assets.save_feed(con, 'rates', rates, late)
        assert con.execute("SELECT observed_date, first_seen_at FROM raw_deposit_rates").fetchone() == (DAY, late)


def test_board_during_session_is_skipped_not_failed(market, monkeypatch):
    monkeypatch.setattr(assets, 'fetch_assets', lambda feed: (_ for _ in ()).throw(http.SourceError(feed)))
    monkeypatch.setattr(job, '_now', lambda: NOW.replace(hour=10))
    assert job.collect(market) == len(assets.FEEDS) - 1
    assert market.execute("SELECT status FROM etl_load_log WHERE target_table='raw_etf_prices'").fetchall() == [('skipped',)]


def _nav(value, day=DAY):
    return pd.DataFrame([dict(symbol='VFF', nav_date=day, nav_vnd=value, source_url='fund')])


def test_first_seen_no_backdating_and_revisions():
    with duckdb.connect() as con:
        assets.init_assets(con)
        original = pd.concat([_nav(22000., DAY - timedelta(days=200)), _nav(26000.)])
        for i, (frame, n) in enumerate([(original, 2), (original, 0), (_nav(26001.), 1), (_nav(26000.), 1)]):
            assert assets.save_feed(con, 'nav:VFF', frame, NOW + timedelta(minutes=i))[0] == n
        assert con.execute("SELECT nav_vnd FROM raw_fund_nav WHERE nav_date=? ORDER BY first_seen_at",
                           [DAY]).fetchall() == [(26000.,), (26001.,), (26000.,)]
        assert con.execute("SELECT min(first_seen_at) FROM raw_fund_nav").fetchone()[0] == NOW


@pytest.mark.parametrize('feed,frame', [
    ('nav:VFF', _nav(10000., DAY - timedelta(days=8))),
    ('nav:VFF', _nav(10000., DAY + timedelta(days=1))),
    ('gold', pd.DataFrame([{'quoted_at': NOW - timedelta(days=2)}])),
    ('gold', pd.DataFrame([{'quoted_at': NOW + timedelta(minutes=3)}])),
    ('rates', pd.DataFrame()),
    ('etf', pd.DataFrame([{'trade_date': DAY - timedelta(days=4)}])),
])
def test_reject_empty_stale_or_future(feed, frame):
    with pytest.raises(SchemaError):
        assets.save_feed(None, feed, frame, NOW)


def test_independent_sources_and_report(market, monkeypatch, capsys):
    def fetch(feed):
        if feed == 'nav:VFF':
            return _nav(24000.)
        raise http.SourceError('offline')

    monkeypatch.setattr(assets, 'fetch_assets', fetch)
    monkeypatch.setattr(job, '_now', lambda: NOW)
    assert job.collect(market) == len(assets.FEEDS) - 1
    assert market.execute("SELECT nav_vnd FROM raw_fund_nav").fetchall() == [(24000.,)]
    assert market.execute("SELECT status FROM etl_load_log WHERE target_table='raw_gold_quotes'").fetchall() == [('error',)]
    job.report(market)
    output = capsys.readouterr().out
    assert 'VFF: 1 mốc' in output and 'offline' in output and '0/2' in output


@pytest.mark.parametrize('change', [{'match.highest': 10000}, {'match.accumulated_volume': 0},
                                    {'listing.stock_type': 'STOCK'}, {'listing.trading_date': None},
                                    {'match.lowest': 29.0}])
def test_etf_bad_board(monkeypatch, change):
    row = {'listing.symbol': 'E1VFVN30', 'listing.stock_type': 'ETF', 'listing.trading_date': '2026-08-07',
           'match.match_price': 30000, 'match.open_price': 30000, 'match.highest': 31000,
           'match.lowest': 29000, 'match.accumulated_volume': 3500}
    monkeypatch.setattr(etf.vci, 'price_board', lambda _: pd.DataFrame([row | change]))
    with pytest.raises(http.SourceError):
        etf.fetch_board()


@pytest.mark.network
def test_live_etf_coverage():
    board = etf.fetch_board()
    history = etf.fetch_history(board.time.iloc[0])
    assert history.time.nunique() > 200
    assert history.iloc[-1].close == board.iloc[0].close
    assert history.iloc[-1].volume == board.iloc[0].volume
