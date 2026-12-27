"""python -m src.strategy_data {assets,market,report} — dữ liệu, không đặt lệnh."""
import argparse
from datetime import datetime
from zoneinfo import ZoneInfo

import duckdb
from dotenv import load_dotenv

from . import strategy_assets as assets, strategy_snapshot, warehouse
from .dq import SchemaError
from .sources import etf
from .sources.http import SourceError

VN = ZoneInfo("Asia/Ho_Chi_Minh")
JOB = "strategy_data"


def _now():
    return datetime.now(VN)


def _log(con, table, count, status, watermark, detail):
    warehouse.log_load(con, JOB, table, count, status, watermark, detail[:500])
    print(f"[{status}] {table} +{count} {watermark} {detail}", flush=True)


def collect(con) -> int:
    """Mỗi nguồn một lần ghi nguyên tử, lỗi một nguồn vẫn lấy các nguồn khác."""
    assets.init_assets(con)
    failures = 0
    for feed, (table, _, _) in assets.FEEDS.items():
        try:
            frame = assets.fetch_assets(feed)
            result = assets.save_feed(con, feed, frame, _now())
        except (SourceError, SchemaError, duckdb.Error) as exc:
            failures += 1
            _log(con, table, 0, "error", "", f"{feed}: {exc}")
            continue
        count, as_of, detail = result
        _log(con, table, count, "ok", as_of, detail)
        if feed == "etf":
            # Tách giá khớp khỏi lịch sử đã điều chỉnh; lưu được bảng giá kể cả
            # khi API lịch sử hỏng. Chỉ tải lại khi có phiên mới.
            day = frame.trade_date.max()
            if con.execute("SELECT 1 FROM raw_etf_prices WHERE price_basis='chart_adjusted' "
                           "AND trade_date=? LIMIT 1", [day]).fetchone():
                continue
            try:
                history = etf.fetch_history(day).rename(columns={"time": "trade_date"})
                n = assets.append_changes(con, table, history, _now())
            except (SourceError, SchemaError, duckdb.Error) as exc:
                failures += 1
                _log(con, table, 0, "error", as_of, f"chart_adjusted: {exc}")
            else:
                _log(con, table, n, "ok", as_of, f"chart_adjusted: {len(history)} phiên")
    return failures


def close_market(con, observed: datetime) -> None:
    day = observed.date().isoformat()
    strategy_snapshot.init_snapshots(con)
    if observed.weekday() >= 5:
        _log(con, "strategy_sessions", 0, "skipped", day, "cuối tuần")
        return
    # Ngày nghỉ: chính job giá đã so ngày bảng giá với ngày chạy.
    prices = con.execute("""
        SELECT status, watermark, notes FROM etl_load_log
        WHERE job_name='warehouse_daily' AND target_table='raw_price_daily'
          AND cast(run_at AS DATE)=?::DATE
        ORDER BY run_at DESC LIMIT 1
    """, [day]).fetchone()
    if prices and prices[0] == "skipped" and (prices[2] or "").startswith("holiday ("):
        _log(con, "strategy_sessions", 0, "skipped", day, prices[2])
        return
    if not prices or prices[:2] != ("ok", day):
        raise SchemaError(f"Chưa nạp đủ giá phiên {day}: {prices}")
    con.begin()
    try:
        n = strategy_snapshot.snapshot(con, observed)
        con.commit()
    except (SchemaError, duckdb.Error, ValueError, KeyError):
        con.rollback()
        raise
    _log(con, "strategy_sessions", int(n > 0), "ok", day,
         f"{n} mã, hai phễu" if n else "đã chốt trước đó")


def report(con) -> None:
    tables = {row[0] for row in con.execute("SHOW TABLES").fetchall()}
    database = con.execute("SELECT current_database()").fetchone()[0]
    for row in con.execute("PRAGMA database_size").fetchall():
        if row[0] == database:
            print(f"Dung lượng {row[0]}: {row[1]}")
    for table, series, stamp in (
        ("raw_gold_quotes", "product", "quoted_at"),
        ("raw_deposit_rates", "product || ':' || tenor", "observed_date"),
        ("raw_fund_nav", "symbol", "nav_date"),
        ("raw_fund_terms", "symbol", "observed_date"),
        ("raw_etf_prices", "symbol || ':' || price_basis", "trade_date"),
        ("strategy_sessions", "config_version", "trade_date"),
    ):
        if table not in tables:
            print(f"{table}: chưa khởi tạo")
            continue
        rows = con.execute(f"""
            SELECT {series}, count(distinct {stamp}), min({stamp}), max({stamp}), max(first_seen_at)
            FROM {table} GROUP BY 1 ORDER BY 1
        """).fetchall()
        if not rows:
            print(f"{table}: chưa có dữ liệu")
        for name, n, start, end, seen in rows:
            print(f"{table} {name}: {n} mốc {start} → {end}, bản mới nhất ghi {seen}")
    if {"raw_etf_prices", "fct_index_daily"} <= tables:
        expected, covered = con.execute("""
            WITH sessions AS (SELECT trade_date FROM fct_index_daily WHERE index_code='VNINDEX'
                              ORDER BY trade_date DESC LIMIT 250)
            SELECT count(*), count(e.trade_date) FROM sessions
            LEFT JOIN (SELECT DISTINCT trade_date FROM raw_etf_prices
                       WHERE price_basis='chart_adjusted') e USING(trade_date)
        """).fetchone()
        print(f"Lịch sử {etf.SYMBOL} so với phiên VNINDEX: {covered}/{expected}")
    if "etl_load_log" in tables:
        for target, status, notes in con.execute("""
            SELECT target_table, status, notes FROM etl_load_log WHERE job_name=?
            QUALIFY row_number() OVER (PARTITION BY target_table,
                CASE WHEN target_table IN ('raw_fund_nav','raw_fund_terms')
                     THEN split_part(notes, ':', 2)
                     WHEN target_table='raw_etf_prices' THEN split_part(notes, ':', 1) END
                ORDER BY run_at DESC)=1
            ORDER BY run_at DESC
        """, [JOB]).fetchall():
            print(f"Lần nạp {target}: {status} — {notes}")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("mode", choices=["market", "assets", "report"])
    args = parser.parse_args()
    load_dotenv()
    with warehouse.get_conn() as con:
        if args.mode == "report":
            report(con)
            return 0
        if not con.execute("SELECT 1 FROM information_schema.tables WHERE table_catalog=current_database() "
                           "AND table_name='etl_load_log'").fetchone():
            warehouse.init_warehouse(con)
        if args.mode == "assets":
            failures = collect(con)
            report(con)
            return int(failures > 0)
        try:
            close_market(con, _now())
        except (SchemaError, duckdb.Error, ValueError, KeyError) as exc:
            _log(con, "strategy_sessions", 0, "error", "", str(exc))
            return 1
        return 0


if __name__ == "__main__":
    raise SystemExit(main())
