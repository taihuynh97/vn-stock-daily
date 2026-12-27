"""Dashboard chứng khoán Việt Nam: thị trường → bộ lọc → hồ sơ mã.

Đọc thẳng warehouse MotherDuck (md:vn_market), cache 12 giờ để xem trên máy
tính và điện thoại mà không tạo truy vấn lặp lại không cần thiết.

Chạy local:
    pip install -r dashboard/requirements.txt
    MOTHERDUCK_TOKEN=... streamlit run dashboard/app.py
"""
import json
import os
import sys
from datetime import datetime
from pathlib import Path
from zoneinfo import ZoneInfo

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

import altair as alt  # noqa: E402
import duckdb  # noqa: E402
import numpy as np  # noqa: E402
import pandas as pd  # noqa: E402
import streamlit as st  # noqa: E402
import yaml  # noqa: E402

from dashboard import data as D  # noqa: E402
from dashboard import trial_view  # noqa: E402

CACHE_TTL_SECONDS = 12 * 3600
UP_COLOR, DOWN_COLOR = "#2e9d5b", "#d1453b"
GATE_LABEL = {
    "qua": "Không có cờ",
    "doc_tin_truoc": "Đọc tin trước",
    "cho_bctc_ke_tiep": "Chờ BCTC kế tiếp",
}

st.set_page_config(page_title="VN Stock Dashboard", page_icon="📈", layout="wide")


# ---------------------------------------------------------------- dữ liệu

def _secret(name: str) -> str | None:
    try:
        return st.secrets[name]
    except Exception:  # không có secrets.toml khi chạy local
        return os.getenv(name)


@st.cache_resource
def get_conn():
    token = _secret("MOTHERDUCK_TOKEN") or os.getenv("motherduck_token")
    if token:
        os.environ["motherduck_token"] = token
    os.environ.setdefault("WAREHOUSE_DB", "md:vn_market")
    from mcp_server import db
    con, _ = db.get_readonly_conn()
    return con


def _table_or_model(cur, name: str) -> pd.DataFrame:
    try:
        return cur.execute(f"select * from {name}").df()
    except duckdb.CatalogException:
        # Cho phép xem app ngay sau khi merge, trước lần dbt build kế tiếp.
        return cur.execute(D.render_model_sql(name)).df()


def _with_columns(df: pd.DataFrame, columns: list[str]) -> pd.DataFrame:
    out = df.copy()
    for column in columns:
        if column not in out:
            out[column] = pd.NA
    return out


@st.cache_data(
    ttl=CACHE_TTL_SECONDS,
    show_spinner="Đang tải dữ liệu từ warehouse… lần đầu sau khi app khởi động có thể mất 30–60 giây.",
)
def load_all():
    cur = get_conn().cursor()
    stocks = _table_or_model(cur, "mart_market_movement")
    try:
        scorecard = _table_or_model(cur, "mart_stock_scorecard")
    except duckdb.Error:
        scorecard = pd.DataFrame()
    score_columns = [
        "symbol", "com_class", "peer_basis", "peer_count",
        "value_score", "quality_score", "growth_score", "dividend_score", "safety_score",
        "valuation_band_current", "pe_pct_own_5y_current", "pb_pct_own_5y_current",
        "profit_quarter_as_of", "net_profit_latest_quarter",
        "net_profit_latest_quarter_yoy", "loss_quarters_4q_actual",
        "data_quality_score", "quarters_available", "quality_flags",
        "dividend_years_consecutive", "roe_avg_8q", "roe_stability",
        "risk_flags", "facts",
    ]
    if not scorecard.empty:
        scorecard = scorecard[
            [column for column in score_columns if column in scorecard.columns]
        ].drop_duplicates("symbol")
        stocks = stocks.merge(scorecard, on="symbol", how="left")
    stocks = _with_columns(stocks, score_columns[1:])

    idx = _table_or_model(cur, "mart_index_movement")
    series = cur.execute("""
        select index_code, trade_date, close
        from fct_index_daily
        where trade_date >= (select max(trade_date) from fct_index_daily) - interval 100 day
        order by index_code, trade_date
    """).df()
    from mcp_server import tools
    screen = tools.screen_graham(cur, lens="gia_tri", limit=100)
    fetched = datetime.now(ZoneInfo("Asia/Ho_Chi_Minh"))
    return stocks, idx, series, screen, fetched


@st.cache_data(ttl=CACHE_TTL_SECONDS, show_spinner="Đang tải hồ sơ mã…")
def load_stock_detail(symbol: str):
    cur = get_conn().cursor()
    prices = cur.execute("""
        select trade_date, close, adj_close, volume, turnover_vnd,
               avg_turnover_20d, ma20, ma50, ma200, return_1m, return_3m,
               return_12m, volatility_60d, high_52w, low_52w, pct_from_high_52w
        from fct_price_daily
        where symbol = ?
        order by trade_date desc
        limit 260
    """, [symbol]).df()
    financials = cur.execute("""
        select *
        from fct_financial_quarterly
        where symbol = ? and quarter between 1 and 4
        order by period_end_date desc
        limit 12
    """, [symbol]).df()
    return prices.sort_values("trade_date"), financials.sort_values("period_end_date")


def load_default_watchlist() -> list[str]:
    try:
        config = yaml.safe_load((ROOT / "config" / "portfolio.yml").read_text(encoding="utf-8"))
        return D.parse_symbols([item["symbol"] for item in config.get("holdings", [])])
    except (OSError, KeyError, TypeError, yaml.YAMLError):
        return []


# ---------------------------------------------------------------- định dạng

def _vn(s: str) -> str:
    return s.replace(",", "§").replace(".", ",").replace("§", ".")


def pct(v, signed=True) -> str:
    if v is None or pd.isna(v):
        return "—"
    return _vn(f"{v * 100:+.1f}%" if signed else f"{v * 100:.0f}%")


def num(v, d=0) -> str:
    return "—" if v is None or pd.isna(v) else _vn(f"{v:,.{d}f}")


def date_text(value, fallback="—") -> str:
    if value is None or pd.isna(value):
        return fallback
    return pd.to_datetime(value).strftime("%d/%m/%Y")


def _json_items(value) -> list[dict]:
    if value is None or (isinstance(value, float) and pd.isna(value)):
        return []
    if isinstance(value, str):
        try:
            value = json.loads(value)
        except json.JSONDecodeError:
            return []
    return value if isinstance(value, list) else []


def bar_chart(df: pd.DataFrame, label_col: str, period: str) -> alt.Chart:
    d = df[df[period].notna()].copy()
    d["label"] = d[label_col] + " (" + d["n"].astype(str) + ")"
    d["ret"] = d[period] * 100
    d["up_share"] = d["up_" + period] * 100
    d["sign"] = np.where(d[period] >= 0, "tăng", "giảm")
    order = d.sort_values(period, ascending=False)["label"].tolist()
    base = alt.Chart(d).encode(
        y=alt.Y("label:N", sort=order, title=None, axis=alt.Axis(labelLimit=200))
    )
    tooltip = [
        alt.Tooltip(label_col + ":N", title="Tên"),
        alt.Tooltip("ret:Q", title="Lợi suất (%)", format="+.2f"),
        alt.Tooltip("up_share:Q", title="Tỷ lệ mã tăng (%)", format=".0f"),
        alt.Tooltip("n:Q", title="Số mã"),
        alt.Tooltip("mcap_bn:Q", title="Vốn hoá (tỷ)", format=",.0f"),
    ]
    bars = base.mark_bar().encode(
        x=alt.X(
            "ret:Q",
            title=f"Lợi suất {D.PERIODS[period].lower()} (%), bình quân vốn hoá",
        ),
        color=alt.Color(
            "sign:N",
            scale=alt.Scale(domain=["tăng", "giảm"], range=[UP_COLOR, DOWN_COLOR]),
            legend=None,
        ),
        tooltip=tooltip,
    )
    lab_up = (
        base.transform_filter("datum.ret >= 0")
        .mark_text(align="left", dx=3, fontSize=11)
        .encode(x="ret:Q", text=alt.Text("ret:Q", format="+.1f"))
    )
    lab_dn = (
        base.transform_filter("datum.ret < 0")
        .mark_text(align="right", dx=-3, fontSize=11)
        .encode(x="ret:Q", text=alt.Text("ret:Q", format="+.1f"))
    )
    return (bars + lab_up + lab_dn).properties(height=max(120, 24 * len(d)))


def _safe_value(row: pd.Series, name: str):
    return row[name] if name in row else None


def text_or_dash(value) -> str:
    if value is None or pd.isna(value):
        return "—"
    return str(value)


# ---------------------------------------------------------------- các khối giao diện

def render_overview(stocks, idx, series, period, watchlist):
    sectors = D.weighted_agg(stocks, ["industry_lv2"])
    groups = D.weighted_agg(stocks, ["industry_lv2", "industry_lv4"])
    overview = D.overview(sectors, stocks, period)
    idx_by = idx.set_index("index_code")
    vni = idx_by[period].get("VNINDEX")
    plabel = D.PERIODS[period].lower()

    st.markdown(
        f"Trong **{plabel}**, VN-Index **{pct(vni)}**; "
        f"**{overview['n_sectors_up']}/{overview['n_sectors']}** ngành tăng. "
        f"Mạnh nhất: **{overview['best_sector'] or '—'}** ({pct(overview['best_ret'])}); "
        f"yếu nhất: **{overview['worst_sector'] or '—'}** ({pct(overview['worst_ret'])})."
    )
    cols = st.columns(4)
    for col, (code, name) in zip(
        cols, [("VNINDEX", "VN-Index"), ("VN30", "VN30"), ("HNXINDEX", "HNX-Index")]
    ):
        if code in idx_by.index:
            col.metric(
                name,
                num(idx_by.loc[code, "close"], 2),
                pct(idx_by.loc[code, period]),
                border=True,
            )
    share = overview["liquid_up"] / overview["liquid_n"] if overview["liquid_n"] else None
    cols[3].metric(
        f"Mã tăng (GTGD ≥ {num(D.LIQUID_MIN_BN)} tỷ)",
        pct(share, signed=False),
        f"{overview['liquid_up']}/{overview['liquid_n']} mã",
        delta_color="off",
        border=True,
    )

    left, right = st.columns([1.4, 1])
    with left:
        s = series[series["index_code"] == "VNINDEX"].copy()
        if len(s):
            s["trade_date"] = pd.to_datetime(s["trade_date"])
            start = D.period_start(s["trade_date"], period)
            band = (
                alt.Chart(pd.DataFrame({"a": [start], "b": [s["trade_date"].max()]}))
                .mark_rect(opacity=0.15, color="gray")
                .encode(x="a:T", x2="b:T")
            )
            line = alt.Chart(s).mark_line(strokeWidth=2).encode(
                x=alt.X("trade_date:T", title=None, axis=alt.Axis(format="%d/%m")),
                y=alt.Y("close:Q", title=None, scale=alt.Scale(zero=False)),
                tooltip=[
                    alt.Tooltip("trade_date:T", title="Ngày", format="%d/%m/%Y"),
                    alt.Tooltip("close:Q", title="Đóng cửa", format=",.2f"),
                ],
            )
            st.subheader("VN-Index trong 3 tháng")
            st.caption("Vùng xám là khung thời gian đang chọn.")
            st.altair_chart((band + line).properties(height=260), width="stretch")
    with right:
        st.subheader("Watchlist")
        watch = D.watchlist_frame(stocks, watchlist)
        if watch.empty:
            st.info("Nhập mã theo dõi ở thanh bên.")
        else:
            view = watch[
                [
                    "symbol", "last_close", "r_1d", "r_1m", "r_1q",
                    "pe_current", "pb_current", "risk_gate",
                ]
            ].copy()
            view["risk_gate"] = view["risk_gate"].map(GATE_LABEL).fillna("Chưa có dữ liệu")
            view[["r_1d", "r_1m", "r_1q"]] *= 100
            st.dataframe(
                view,
                hide_index=True,
                width="stretch",
                column_config={
                    "symbol": st.column_config.TextColumn("Mã", pinned=True),
                    "last_close": st.column_config.NumberColumn("Giá", format="localized"),
                    "r_1d": st.column_config.NumberColumn("Phiên", format="%+.1f%%"),
                    "r_1m": st.column_config.NumberColumn("1 tháng", format="%+.1f%%"),
                    "r_1q": st.column_config.NumberColumn("3 tháng", format="%+.1f%%"),
                    "pe_current": st.column_config.NumberColumn("P/E", format="%.1f"),
                    "pb_current": st.column_config.NumberColumn("P/B", format="%.2f"),
                    "risk_gate": "Cổng rủi ro",
                },
            )

    st.subheader("Bản đồ ngành")
    left, right = st.columns(2)
    with left:
        st.markdown("**Ngành (ICB cấp 2)** — số trong ngoặc là số mã")
        st.altair_chart(bar_chart(sectors, "industry_lv2", period), width="stretch")
    with right:
        st.markdown("**Nhóm ngành dẫn đầu**")
        top_groups = groups.sort_values(period, ascending=False).head(12)
        if len(top_groups):
            st.altair_chart(bar_chart(top_groups, "industry_lv4", period), width="stretch")


def render_explorer(stocks, screen, period):
    st.subheader("Khám phá và lọc cổ phiếu")
    st.caption(
        "Bộ lọc dùng dữ liệu giá cuối phiên và tỷ số gần nhất; không phải tín hiệu dự báo "
        "giá ngắn hạn."
    )
    with st.container(border=True):
        row1 = st.columns([1.4, 1, 1, 1])
        search = row1[0].text_input("Tìm mã hoặc tên công ty", placeholder="VD: HPG")
        exchanges = ["Tất cả"] + sorted(stocks["exchange"].dropna().unique().tolist())
        exchange = row1[1].selectbox("Sàn", exchanges)
        sectors = ["Tất cả"] + sorted(stocks["industry_lv2"].dropna().unique().tolist())
        sector = row1[2].selectbox("Ngành", sectors)
        liquid_only = row1[3].toggle("Chỉ mã thanh khoản", value=True)
        row2 = st.columns([1, 1, 1, 1])
        gates = ["Tất cả"] + list(GATE_LABEL)
        gate = row2[0].selectbox("Cổng rủi ro", gates, format_func=lambda x: "Tất cả" if x == "Tất cả" else GATE_LABEL[x])
        bands = ["Tất cả", "rất rẻ", "rẻ", "hợp lý", "đắt", "rất đắt"]
        band = row2[1].selectbox("Vùng định giá hiện tại", bands)
        score_min = row2[2].slider("Điểm thành phần tối thiểu", 0, 100, 0, 5)
        sort_by = row2[3].selectbox(
            "Sắp xếp theo",
            list(D.PERIODS) + ["pe_current", "pb_current", "value_score", "quality_score"],
            format_func=lambda x: D.PERIODS.get(x, x.replace("_", " ").title()),
        )
    tbl = D.filter_stocks(
        stocks,
        sector=None if sector == "Tất cả" else sector,
        liquid_only=liquid_only,
        search=search,
        exchange=None if exchange == "Tất cả" else exchange,
        risk_gate=None if gate == "Tất cả" else gate,
        valuation_band=None if band == "Tất cả" else band,
        score_min=None if score_min == 0 else score_min,
    ).sort_values(sort_by, ascending=sort_by in {"pe_current", "pb_current"}, na_position="last").copy()
    pt = {r["symbol"] for r in screen["phan_tich_tiep"]}
    cho = {r["symbol"] for r in screen["cho"]}
    tbl["phễu"] = tbl["symbol"].map(
        lambda x: "Phân tích tiếp" if x in pt else ("Chờ BCTC" if x in cho else "")
    )
    tbl["cổng rủi ro"] = tbl["risk_gate"].map(GATE_LABEL).fillna("—")
    for column in D.PERIODS:
        tbl[column] *= 100
    st.caption(f"{len(tbl)} mã · đổi mã xem bằng bộ chọn Hồ sơ mã ở thanh bên.")
    columns = [
        "symbol", "company_name", "exchange", "industry_lv4", "last_close",
        "market_cap_bn", "turnover_20d_bn", "r_1d", "r_1m", "r_1q",
        "pe_current", "pb_current", "valuation_band_current",
        "value_score", "quality_score", "growth_score", "safety_score",
        "cổng rủi ro", "phễu",
    ]
    tbl = _with_columns(tbl, columns)
    st.dataframe(
        tbl[columns],
        hide_index=True,
        height=560,
        width="stretch",
        column_config={
            "symbol": st.column_config.TextColumn("Mã", pinned=True),
            "company_name": st.column_config.TextColumn("Tên", width="medium"),
            "last_close": st.column_config.NumberColumn("Giá (đ)", format="localized"),
            "market_cap_bn": st.column_config.NumberColumn("Vốn hoá (tỷ)", format="%.0f"),
            "turnover_20d_bn": st.column_config.NumberColumn("GTGD 20p (tỷ)", format="%.1f"),
            "r_1d": st.column_config.NumberColumn("Phiên", format="%+.1f%%"),
            "r_1m": st.column_config.NumberColumn("1 tháng", format="%+.1f%%"),
            "r_1q": st.column_config.NumberColumn("3 tháng", format="%+.1f%%"),
            "pe_current": st.column_config.NumberColumn("P/E hiện tại", format="%.1f"),
            "pb_current": st.column_config.NumberColumn("P/B hiện tại", format="%.2f"),
            "value_score": st.column_config.NumberColumn("Điểm giá trị", format="%.1f"),
            "quality_score": st.column_config.NumberColumn("Điểm chất lượng", format="%.1f"),
            "growth_score": st.column_config.NumberColumn("Điểm tăng trưởng", format="%.1f"),
            "safety_score": st.column_config.NumberColumn("Điểm an toàn", format="%.1f"),
        },
    )


def render_profile(stocks, selected_symbol):
    row = stocks[stocks["symbol"] == selected_symbol]
    if row.empty:
        st.warning("Mã chưa có trong dữ liệu giá hiện tại.")
        return
    profile = row.iloc[0]
    st.subheader(f"{text_or_dash(profile['symbol'])} · {text_or_dash(profile['company_name'])}")
    st.caption(
        f"{text_or_dash(profile['exchange'])} · {text_or_dash(profile['industry_lv2'])} / "
        f"{text_or_dash(profile['industry_lv4'])} · "
        f"Giá phiên {date_text(profile['price_as_of'])} · tỷ số quý {date_text(profile['ratio_as_of'])}"
    )
    metrics = st.columns(6)
    metrics[0].metric("Giá hiện tại", f"{num(profile['last_close'], 2)} đ", pct(profile["r_1d"]))
    metrics[1].metric("1 tháng", pct(profile["r_1m"]))
    metrics[2].metric("3 tháng", pct(profile["r_1q"]))
    metrics[3].metric("P/E hiện tại", num(profile["pe_current"], 1))
    metrics[4].metric("P/B hiện tại", num(profile["pb_current"], 2))
    metrics[5].metric("Vùng định giá", text_or_dash(profile["valuation_band_current"]))

    gate = profile["risk_gate"]
    if gate == "cho_bctc_ke_tiep":
        st.error("Cổng rủi ro: chưa định giá được — chờ BCTC kế tiếp.")
    elif gate == "doc_tin_truoc":
        st.warning("Cổng rủi ro: đọc tin và kiểm tra biến cố trước khi kết luận.")
    else:
        st.success("Cổng rủi ro: không có cờ đang hoạt động trong warehouse.")

    flags = _json_items(profile["risk_flags"])
    if flags:
        st.markdown("**Cờ đang hoạt động**")
        for flag in flags:
            st.markdown(f"- {flag.get('text', 'Không có mô tả')}")
    quality_flags = profile["quality_flags"]
    if quality_flags is not None and not pd.isna(quality_flags) and str(quality_flags):
        st.info(
            f"Chất lượng dữ liệu: {num(profile['data_quality_score'], 1)}/100 · "
            f"{quality_flags}"
        )
    elif not pd.isna(profile["data_quality_score"]):
        st.caption(f"Chất lượng dữ liệu: {num(profile['data_quality_score'], 1)}/100")

    prices, financials = load_stock_detail(selected_symbol)
    price_tab, financial_tab, score_tab = st.tabs(["Giá & xu hướng", "Tài chính", "Scorecard"])
    with price_tab:
        if prices.empty:
            st.info("Chưa có lịch sử giá cho mã này.")
        else:
            chart_columns = [column for column in ("adj_close", "ma20", "ma50", "ma200") if column in prices]
            price_chart = (
                alt.Chart(prices)
                .transform_fold(chart_columns, as_=["metric", "value"])
                .mark_line()
                .encode(
                    x=alt.X("trade_date:T", title=None, axis=alt.Axis(format="%d/%m")),
                    y=alt.Y("value:Q", title="Giá điều chỉnh", scale=alt.Scale(zero=False)),
                    color=alt.Color("metric:N", title=None),
                    tooltip=[
                        alt.Tooltip("trade_date:T", title="Ngày", format="%d/%m/%Y"),
                        alt.Tooltip("metric:N", title="Chỉ báo"),
                        alt.Tooltip("value:Q", title="Giá", format=",.2f"),
                    ],
                )
            )
            st.altair_chart(price_chart.properties(height=360), width="stretch")
            latest_price = prices.iloc[-1]
            st.caption(
                f"Giá điều chỉnh dùng để vẽ xu hướng; giá hiển thị và giao dịch là giá khớp. "
                f"Đỉnh 52 tuần: {num(latest_price.get('high_52w'), 2)} · "
                f"đáy: {num(latest_price.get('low_52w'), 2)}"
            )
    with financial_tab:
        if financials.empty:
            st.info("Chưa có dữ liệu tài chính quý.")
        else:
            left, right = st.columns(2)
            if "eps" in financials:
                eps = financials[["period_end_date", "eps"]].dropna().copy()
                if len(eps):
                    left.altair_chart(
                        alt.Chart(eps).mark_bar().encode(
                            x=alt.X("period_end_date:T", title=None),
                            y=alt.Y("eps:Q", title="EPS"),
                            tooltip=["period_end_date:T", "eps:Q"],
                        ).properties(height=240),
                        width="stretch",
                    )
            if "roe" in financials:
                roe = financials[["period_end_date", "roe"]].dropna().copy()
                if len(roe):
                    roe["roe_pct"] = roe["roe"] * 100
                    right.altair_chart(
                        alt.Chart(roe).mark_line(point=True).encode(
                            x=alt.X("period_end_date:T", title=None),
                            y=alt.Y("roe_pct:Q", title="ROE (%)"),
                            tooltip=[
                                alt.Tooltip("period_end_date:T", title="Kỳ"),
                                alt.Tooltip("roe_pct:Q", title="ROE (%)", format=".1f"),
                            ],
                        ).properties(height=240),
                        width="stretch",
                    )
            display_columns = [
                column for column in (
                    "period_end_date", "revenue_ttm", "earnings_ttm", "revenue_yoy",
                    "earnings_yoy", "eps", "bvps", "roe", "roa", "debt_to_equity",
                    "current_ratio", "net_interest_margin", "npl", "cir",
                ) if column in financials
            ]
            table = financials[display_columns].sort_values("period_end_date", ascending=False).head(8).copy()
            for column in ("revenue_yoy", "earnings_yoy", "roe", "roa", "net_interest_margin", "npl", "cir"):
                if column in table:
                    table[column] *= 100
            st.dataframe(table, hide_index=True, width="stretch")
            st.caption(
                "Doanh thu/LNST trong bảng tài chính quý là số TTM hoặc suy ra theo mart; "
                "đọc cùng BCTC gốc khi cần độ chính xác tuyệt đối."
            )
    with score_tab:
        score_columns = {
            "value_score": "Giá trị",
            "quality_score": "Chất lượng",
            "growth_score": "Tăng trưởng",
            "dividend_score": "Cổ tức",
            "safety_score": "An toàn",
        }
        score_rows = [
            {"Thành phần": label, "Điểm": profile[column]}
            for column, label in score_columns.items()
            if column in profile and not pd.isna(profile[column])
        ]
        if score_rows:
            st.dataframe(
                pd.DataFrame(score_rows),
                hide_index=True,
                width="stretch",
                column_config={"Điểm": st.column_config.NumberColumn(format="%.1f/100")},
            )
        else:
            st.info("Mã chưa đủ dữ liệu để tính scorecard.")
        facts = _json_items(profile["facts"])
        if facts:
            st.markdown("**Facts từ scorecard**")
            for fact in facts:
                st.markdown(f"- {fact.get('text', '')}")
        st.caption(
            f"So sánh peer: {text_or_dash(profile['peer_basis'])}, n = "
            f"{num(profile['peer_count'])}; số quý có dữ liệu: {num(profile['quarters_available'])}."
        )


def render_graham(screen, stocks):
    st.subheader("Phễu Graham-VN giá trị")
    st.caption(
        f"screen_graham(lens = gia_tri) · config_version {screen['config_version']} · "
        "qua phễu chưa phải là đáng mua."
    )
    by_sym = stocks.set_index("symbol")
    rows = []
    for status, items in (
        ("Phân tích tiếp", screen["phan_tich_tiep"]),
        ("Chờ BCTC kế tiếp", screen["cho"]),
    ):
        for item in items:
            market = by_sym.loc[item["symbol"]] if item["symbol"] in by_sym.index else None
            rows.append({
                "Mã": item["symbol"],
                "Tên": None if market is None else market["company_name"],
                "Trạng thái": status,
                "Cổng rủi ro": GATE_LABEL.get(item["risk_gate"], item["risk_gate"]),
                "P/E": item["pe_current"],
                "P/B": item["pb_current"],
                "Giá / số Graham": item["price_to_graham"],
                "Năm cổ tức liên tiếp": item["dividend_years_consecutive"],
                "Cờ rủi ro": "; ".join(flag["text"] for flag in item["risk_flags"]) or "—",
            })
    if rows:
        st.dataframe(
            pd.DataFrame(rows),
            hide_index=True,
            width="stretch",
            column_config={
                "Mã": st.column_config.TextColumn(pinned=True),
                "P/E": st.column_config.NumberColumn(format="%.1f"),
                "P/B": st.column_config.NumberColumn(format="%.2f"),
                "Giá / số Graham": st.column_config.NumberColumn(format="%.2f"),
                "Cờ rủi ro": st.column_config.TextColumn(width="large"),
            },
        )
    else:
        st.info("Hôm nay không có mã nào qua phễu.")
    with st.expander("Các bước phễu và số mã còn lại"):
        for step in screen["steps"]:
            st.markdown(f"- {step['label']}: **{step['remaining']}** mã")


# ---------------------------------------------------------------- trang

st.title("VN Stock Dashboard")
overview_tab, trial_tab, explorer_tab, profile_tab, funnel_tab = st.tabs(
    ["Tổng quan", "Thử chiến lược", "Khám phá & lọc", "Hồ sơ mã", "Phễu Graham"],
    key="dashboard_tab", on_change="rerun",
)
if trial_tab.open:
    with trial_tab, get_conn().cursor() as cursor:
        trial_view.render(cursor)
    st.stop()

try:
    stocks, idx, series, screen, fetched = load_all()
except duckdb.CatalogException as exc:
    if "mart_market_movement" not in str(exc) and "does not exist" not in str(exc):
        raise
    st.info("Kho chưa có đủ bảng thị trường. Chạy dbt build hoặc mở tab Thử chiến lược để xem sổ ảo.")
    st.stop()
as_of = pd.to_datetime(stocks["price_as_of"]).max()
ratio_as_of = pd.to_datetime(stocks["ratio_as_of"]).max()
default_watchlist = load_default_watchlist()

with st.sidebar:
    st.header("Bộ điều khiển")
    period = st.segmented_control(
        "Khung thời gian", list(D.PERIODS), default="r_1m",
        format_func=D.PERIODS.get, required=True,
    )
    watchlist_text = st.text_input(
        "Watchlist cá nhân",
        value=", ".join(default_watchlist),
        help="Nhập mã cách nhau bằng dấu phẩy, khoảng trắng hoặc xuống dòng.",
    )
    watchlist = D.parse_symbols(watchlist_text)
    symbols = stocks[["symbol", "company_name"]].drop_duplicates().sort_values("symbol")
    symbol_options = symbols["symbol"].tolist()
    preferred = next((symbol for symbol in watchlist if symbol in symbol_options), None)
    selected_symbol = st.selectbox(
        "Hồ sơ mã",
        symbol_options,
        index=symbol_options.index(preferred) if preferred else 0,
        format_func=lambda symbol: (
            f"{symbol} · {symbols.loc[symbols['symbol'].eq(symbol), 'company_name'].iloc[0]}"
            if len(symbols.loc[symbols["symbol"].eq(symbol)])
            else symbol
        ),
    )
    st.divider()
    st.caption(
        f"Giá phiên {date_text(as_of)} · tỷ số tới quý {date_text(ratio_as_of)} · "
        f"tải lúc {fetched:%H:%M %d/%m}."
    )
    if st.button("Tải lại dữ liệu ngay", width="stretch"):
        load_all.clear()
        load_stock_detail.clear()
        st.rerun()

for tab, render, inputs in (
    (overview_tab, render_overview, (stocks, idx, series, period, watchlist)),
    (explorer_tab, render_explorer, (stocks, screen, period)),
    (profile_tab, render_profile, (stocks, selected_symbol)),
    (funnel_tab, render_graham, (screen, stocks)),
):
    if tab.open:
        with tab:
            render(*inputs)

with st.expander("Cách đọc và giới hạn dữ liệu"):
    st.markdown(f"""
- Lợi suất cổ phiếu dùng `adj_close`, đã điều chỉnh chia/thưởng/cổ tức; giá hiển thị là giá khớp.
- Lợi suất ngành là bình quân theo vốn hoá hiện tại, không phải lợi suất của một danh mục đầu tư.
- `rẻ/đắt` là vùng P/E hiện tại so với lịch sử của **chính mã**, không phải kết luận chắc chắn về giá trị nội tại.
- Cổng **Đọc tin trước** và **Chờ BCTC kế tiếp** là tín hiệu cần kiểm tra, không phải lệnh mua/bán.
- Tin tức trong warehouse chỉ có cho 5 mã danh mục; BCTC gốc và tỷ số có độ trễ; doanh thu/LNST ở mart có thể là số suy ra.
- Đây là thông tin tham khảo, không phải khuyến nghị mua hay bán.
""")
