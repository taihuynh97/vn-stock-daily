"""Lịch sử quan sát đa tài sản: sửa số cũ bằng phiên bản mới, không ghi đè."""
from datetime import datetime
import json

import pandas as pd

from .dq import SchemaError
from .simulation.model import closing_day
from .sources import acb, etf, pnj, vinacapital


def init_assets(con) -> None:
    con.execute("""
        CREATE TABLE IF NOT EXISTS raw_gold_quotes (
            product VARCHAR, region VARCHAR, quoted_at TIMESTAMPTZ,
            bid_vnd_chi BIGINT NOT NULL, ask_vnd_chi BIGINT NOT NULL,
            source_url VARCHAR NOT NULL, first_seen_at TIMESTAMPTZ,
            PRIMARY KEY (product, region, quoted_at, first_seen_at)
        );
        CREATE TABLE IF NOT EXISTS raw_deposit_rates (
            observed_date DATE, product VARCHAR, tenor VARCHAR, annual_pct DOUBLE NOT NULL,
            min_vnd BIGINT, tier_max_exclusive_vnd BIGINT, early_withdrawal_terms VARCHAR,
            source_url VARCHAR NOT NULL, first_seen_at TIMESTAMPTZ,
            PRIMARY KEY (observed_date, product, tenor, first_seen_at)
        );
        CREATE TABLE IF NOT EXISTS raw_fund_nav (
            symbol VARCHAR, nav_date DATE, nav_vnd DOUBLE NOT NULL,
            source_url VARCHAR NOT NULL, first_seen_at TIMESTAMPTZ,
            PRIMARY KEY (symbol, nav_date, first_seen_at)
        );
        CREATE TABLE IF NOT EXISTS raw_fund_terms (
            observed_date DATE, symbol VARCHAR, trading_frequency VARCHAR NOT NULL,
            minimum_investment_vnd BIGINT NOT NULL, management_fee_pct DOUBLE NOT NULL,
            purchase_fee_pct DOUBLE NOT NULL, switching_fee_pct DOUBLE NOT NULL,
            redemption_fees JSON NOT NULL, source_url VARCHAR NOT NULL, first_seen_at TIMESTAMPTZ,
            PRIMARY KEY (observed_date, symbol, first_seen_at)
        );
        CREATE TABLE IF NOT EXISTS raw_etf_prices (
            symbol VARCHAR, trade_date DATE, price_basis VARCHAR,
            open DOUBLE NOT NULL, high DOUBLE NOT NULL, low DOUBLE NOT NULL,
            close DOUBLE NOT NULL, volume BIGINT NOT NULL,
            source_url VARCHAR NOT NULL, first_seen_at TIMESTAMPTZ,
            PRIMARY KEY (symbol, trade_date, price_basis, first_seen_at)
        )
    """)


_KEYS = {
    "raw_gold_quotes": "product, region, quoted_at",
    "raw_deposit_rates": "observed_date, product, tenor",
    "raw_fund_nav": "symbol, nav_date",
    "raw_fund_terms": "observed_date, symbol",
    "raw_etf_prices": "symbol, trade_date, price_basis",
}


def append_changes(con, table: str, frame: pd.DataFrame, observed: datetime) -> int:
    """So với bản gần nhất theo khóa nghiệp vụ, kể cả khi A → B → A."""
    keys = _KEYS[table]
    if frame.empty or frame.duplicated(keys.split(", ")).any():
        raise SchemaError(f"{table}: trống hoặc trùng khóa nguồn")
    con.register("incoming_assets", frame)
    try:
        # EXCEPT so sánh được cả hai giá trị NULL; liệt kê cùng thứ tự cột.
        cols = ", ".join('"' + col.replace('"', '""') + '"' for col in frame.columns)
        return con.execute(f"""
            INSERT INTO {table} BY NAME
            SELECT *, ?::TIMESTAMPTZ AS first_seen_at FROM (
                SELECT * FROM incoming_assets
                EXCEPT
                SELECT {cols} FROM {table}
                QUALIFY row_number() OVER (PARTITION BY {keys} ORDER BY first_seen_at DESC) = 1
            ) changes
        """, [observed]).fetchone()[0]
    finally:
        con.unregister("incoming_assets")


def fetch_assets(feed: str) -> pd.DataFrame:
    if feed == "gold":
        return pd.DataFrame(pnj.fetch_gold())
    if feed == "rates":
        return pd.DataFrame(acb.fetch_rates())
    if feed == "etf":
        return etf.fetch_board().rename(columns={"time": "trade_date"})
    kind, symbol = feed.split(":")
    if kind == "nav":
        return pd.DataFrame(vinacapital.fetch_nav_history(symbol))
    terms = vinacapital.fetch_terms(symbol)
    terms["redemption_fees"] = json.dumps(terms["redemption_fees"], sort_keys=True)
    return pd.DataFrame([terms])


# Số ngày lịch tối đa, tính cả cuối tuần và độ trễ công bố NAV.
FEEDS = {
    "gold": ("raw_gold_quotes", "quoted_at", 1),
    "rates": ("raw_deposit_rates", "observed_date", 0),
    "nav:VEOF": ("raw_fund_nav", "nav_date", 5),
    "nav:VFF": ("raw_fund_nav", "nav_date", 7),
    "terms:VEOF": ("raw_fund_terms", "observed_date", 0),
    "terms:VFF": ("raw_fund_terms", "observed_date", 0),
    "etf": ("raw_etf_prices", "trade_date", 3),
}


def save_feed(con, feed: str, frame: pd.DataFrame, observed: datetime) -> tuple[int, str, str]:
    table, date_field, max_age = FEEDS[feed]
    if frame.empty:
        raise SchemaError(f"{feed}: bảng trống")
    if date_field == "observed_date":
        # Trang không cho ngày hiệu lực. Ghi cho ngày đang chốt: lượt trễ qua nửa đêm
        # vẫn thuộc ngày trước, first_seen_at giữ giờ đọc thật.
        frame[date_field] = closing_day(observed)
    latest = frame[date_field].max()
    if date_field == "quoted_at":
        if latest > observed:
            raise SchemaError(f"{feed}: báo giá tương lai {latest}")
        latest = latest.date()
    age = max(0, (closing_day(observed) - latest).days)
    if latest > observed.date() or age > max_age:
        raise SchemaError(f"{feed}: ngày {latest}, độ trễ {age} ngày ngoài [0,{max_age}]")
    if feed == "etf" and latest > closing_day(observed):
        raise SchemaError("ETF: chưa đóng cửa phiên")
    count = append_changes(con, table, frame, observed)
    return count, latest.isoformat(), f"{feed}: {len(frame)} dòng, trễ {age} ngày"
