"""Phần tính toán thuần của dashboard: không gọi Streamlit, không gọi
MotherDuck — để test được bằng pytest (tests/test_dashboard_data.py)."""
import re
from pathlib import Path

import pandas as pd

ROOT = Path(__file__).resolve().parent.parent

# Thứ tự = thứ tự nút chọn khung trên trang.
PERIODS = {
    "r_1d": "Phiên gần nhất",
    "r_1w": "1 tuần",
    "r_1m": "1 tháng",
    "r_1q": "3 tháng",
}

# Ngưỡng "đủ thanh khoản" cho độ rộng thị trường và bảng công ty: GTGD bình
# quân 20 phiên, tỷ đồng/phiên.
LIQUID_MIN_BN = 1.0


def weighted_agg(stocks: pd.DataFrame, keys: list[str]) -> pd.DataFrame:
    """Gộp theo `keys`: số mã, tổng vốn hoá, lợi suất bình quân theo vốn hoá
    hiện tại và tỷ lệ mã tăng cho từng khung.

    Mã thiếu lợi suất của một khung, hoặc thiếu vốn hoá, bị bỏ khỏi bình quân
    của khung đó nhưng vẫn được đếm vào `n`. Khung không có mã nào đo được ra
    NaN (không đo được), không phải 0 (đứng giá)."""
    rows = []
    for key, g in stocks.groupby(keys, sort=False, dropna=False):
        key = key if isinstance(key, tuple) else (key,)
        row = dict(zip(keys, key))
        row["n"] = len(g)
        row["mcap_bn"] = g["market_cap_bn"].sum(min_count=1)
        for p in PERIODS:
            ok = g[g[p].notna() & g["market_cap_bn"].notna()]
            w = ok["market_cap_bn"].sum()
            row[p] = (ok["market_cap_bn"] * ok[p]).sum() / w if w > 0 else float("nan")
            row["up_" + p] = (ok[p] > 0).mean() if len(ok) else float("nan")
        rows.append(row)
    return pd.DataFrame(rows)


def overview(sectors: pd.DataFrame, stocks: pd.DataFrame, period: str) -> dict:
    """Số ngành tăng, ngành mạnh/yếu nhất, và độ rộng trên các mã đủ thanh
    khoản, cho một khung."""
    sec = sectors[sectors[period].notna()].sort_values(period, ascending=False)
    liq = stocks[(stocks["turnover_20d_bn"] >= LIQUID_MIN_BN) & stocks[period].notna()]
    return {
        "n_sectors": len(sec),
        "n_sectors_up": int((sec[period] > 0).sum()),
        "best_sector": sec["industry_lv2"].iloc[0] if len(sec) else None,
        "best_ret": sec[period].iloc[0] if len(sec) else None,
        "worst_sector": sec["industry_lv2"].iloc[-1] if len(sec) else None,
        "worst_ret": sec[period].iloc[-1] if len(sec) else None,
        "liquid_n": len(liq),
        "liquid_up": int((liq[period] > 0).sum()),
    }




def parse_symbols(value) -> list[str]:
    """Chuẩn hoá chuỗi mã nhập từ watchlist, loại trùng nhưng giữ thứ tự."""
    if value is None:
        return []
    if isinstance(value, str):
        tokens = re.split(r"[\s,;]+", value)
    else:
        tokens = value
    return list(dict.fromkeys(
        token.strip().upper() for token in tokens if token and token.strip()
    ))


def watchlist_frame(stocks: pd.DataFrame, symbols: list[str]) -> pd.DataFrame:
    """Lấy các mã trong watchlist theo đúng thứ tự người dùng nhập."""
    if not symbols:
        return stocks.iloc[0:0].copy()
    order = {symbol: i for i, symbol in enumerate(symbols)}
    out = stocks[stocks["symbol"].isin(order)].copy()
    if len(out):
        out["_watchlist_order"] = out["symbol"].map(order)
        out = out.sort_values("_watchlist_order").drop(columns="_watchlist_order")
    return out


def filter_stocks(
    stocks: pd.DataFrame,
    sector: str | None = None,
    group: str | None = None,
    liquid_only: bool = True,
    search: str | None = None,
    exchange: str | None = None,
    risk_gate: str | None = None,
    valuation_band: str | None = None,
    score_min: float | None = None,
) -> pd.DataFrame:
    out = stocks
    if liquid_only:
        out = out[out["turnover_20d_bn"] >= LIQUID_MIN_BN]
    if sector:
        out = out[out["industry_lv2"] == sector]
    if group:
        out = out[out["industry_lv4"] == group]
    if exchange:
        out = out[out["exchange"] == exchange]
    if risk_gate:
        out = out[out["risk_gate"] == risk_gate]
    if valuation_band:
        out = out[out["valuation_band_current"] == valuation_band]
    if search:
        needle = search.strip().upper()
        if needle:
            symbol = out["symbol"].astype(str).str.upper().str.contains(needle, regex=False)
            name = out["company_name"].fillna("").astype(str).str.upper().str.contains(
                needle, regex=False
            )
            out = out[symbol | name]
    if score_min is not None:
        score_cols = [
            col for col in ("value_score", "quality_score", "growth_score",
                            "dividend_score", "safety_score")
            if col in out
        ]
        if score_cols:
            scores = out[score_cols]
            out = out[scores.notna().all(axis=1) & scores.ge(score_min).all(axis=1)]
    return out


def period_start(dates, period: str) -> pd.Timestamp:
    """Ngày mốc của khung trên một chuỗi ngày phiên đã sắp tăng dần — cùng
    định nghĩa với mart_market_movement (theo lịch, phiên cuối cùng <= mốc)."""
    dates = pd.DatetimeIndex(dates).sort_values()
    last = dates[-1]
    if period == "r_1d":
        return dates[-2] if len(dates) > 1 else last
    back = {
        "r_1w": last - pd.Timedelta(days=7),
        "r_1m": last - pd.DateOffset(months=1),
        "r_1q": last - pd.DateOffset(months=3),
    }[period]
    before = dates[dates <= back]
    return before[-1] if len(before) else dates[0]


def render_model_sql(model: str) -> str:
    """SQL của một model dbt trong transforms/models/marts, bỏ `config()` và
    thay `{{ ref('x') }}` bằng `x` — dùng tạm khi bảng mart chưa được pipeline
    dựng trên warehouse (vd. ngay sau khi merge, trước lần dbt build kế tiếp)."""
    sql = (ROOT / "transforms" / "models" / "marts" / f"{model}.sql").read_text(encoding="utf-8")
    sql = re.sub(r"\{\{\s*config\(.*?\)\s*\}\}", "", sql, flags=re.S)
    sql = re.sub(r"\{\{\s*ref\(\s*'([a-z0-9_]+)'\s*\)\s*\}\}", r"\1", sql)
    return sql
