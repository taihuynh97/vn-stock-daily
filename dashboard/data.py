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

