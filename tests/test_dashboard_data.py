"""Phần tính toán thuần của dashboard (dashboard/data.py) — không cần
Streamlit hay MotherDuck."""
import math

import pandas as pd
import pytest

from dashboard import data


def _stocks():
    return pd.DataFrame([
        # ngành A: một mã lớn tăng, một mã nhỏ giảm → bình quân vốn hoá nghiêng về mã lớn
        dict(symbol="AAA", industry_lv2="A", industry_lv4="A1", market_cap_bn=900.0,
             turnover_20d_bn=5.0, r_1d=0.10, r_1w=0.0, r_1m=None, r_1q=0.2),
        dict(symbol="AAB", industry_lv2="A", industry_lv4="A2", market_cap_bn=100.0,
             turnover_20d_bn=0.5, r_1d=-0.10, r_1w=0.0, r_1m=-0.1, r_1q=0.2),
        # ngành B: thiếu vốn hoá → không được tính vào bình quân
        dict(symbol="BBB", industry_lv2="B", industry_lv4="B1", market_cap_bn=None,
             turnover_20d_bn=2.0, r_1d=-0.05, r_1w=0.01, r_1m=0.05, r_1q=-0.3),
        dict(symbol="BBC", industry_lv2="B", industry_lv4="B1", market_cap_bn=50.0,
             turnover_20d_bn=3.0, r_1d=-0.02, r_1w=0.03, r_1m=0.02, r_1q=-0.1),
    ])


def test_weighted_agg_dung_von_hoa_lam_trong_so():
    out = data.weighted_agg(_stocks(), ["industry_lv2"]).set_index("industry_lv2")
    # (900*0.10 + 100*-0.10) / 1000 = 0.08
    assert out.loc["A", "r_1d"] == pytest.approx(0.08)
    assert out.loc["A", "n"] == 2
    assert out.loc["A", "mcap_bn"] == pytest.approx(1000.0)


def test_weighted_agg_bo_ma_thieu_loi_suat_hoac_von_hoa():
    out = data.weighted_agg(_stocks(), ["industry_lv2"]).set_index("industry_lv2")
    # r_1m của AAA là NULL → chỉ còn AAB
    assert out.loc["A", "r_1m"] == pytest.approx(-0.1)
    # BBB thiếu vốn hoá → chỉ còn BBC
    assert out.loc["B", "r_1d"] == pytest.approx(-0.02)
    # nhưng BBB vẫn được đếm vào số mã
    assert out.loc["B", "n"] == 2


def test_weighted_agg_ty_le_ma_tang():
    out = data.weighted_agg(_stocks(), ["industry_lv2"]).set_index("industry_lv2")
    assert out.loc["A", "up_r_1d"] == pytest.approx(0.5)
    assert out.loc["B", "up_r_1w"] == pytest.approx(1.0)


def test_weighted_agg_khung_khong_co_du_lieu_ra_nan_khong_phai_0():
    df = _stocks()
    df["r_1m"] = None
    out = data.weighted_agg(df, ["industry_lv2"]).set_index("industry_lv2")
    assert math.isnan(out.loc["A", "r_1m"])


def test_overview():
    st = _stocks()
    sectors = data.weighted_agg(st, ["industry_lv2"])
    o = data.overview(sectors, st, "r_1q")
    assert o["n_sectors"] == 2
    assert o["n_sectors_up"] == 1
    assert o["best_sector"] == "A" and o["best_ret"] == pytest.approx(0.2)
    assert o["worst_sector"] == "B" and o["worst_ret"] == pytest.approx(-0.1)
    # độ rộng chỉ tính mã GTGD >= 1 tỷ: AAA, BBB, BBC → 1/3 tăng
    assert o["liquid_n"] == 3
    assert o["liquid_up"] == 1


def test_filter_stocks():
    st = _stocks()
    assert set(data.filter_stocks(st, liquid_only=True).symbol) == {"AAA", "BBB", "BBC"}
    assert set(data.filter_stocks(st, sector="A", liquid_only=False).symbol) == {"AAA", "AAB"}
    assert set(data.filter_stocks(st, sector="A", group="A2", liquid_only=False).symbol) == {"AAB"}



def test_parse_symbols_giu_thu_tu_va_loai_trung():
    assert data.parse_symbols("hpg, VCB; hpg\nree") == ["HPG", "VCB", "REE"]


def test_watchlist_frame_giu_thu_tu_nguoi_dung():
    stocks = pd.DataFrame({"symbol": ["AAA", "BBB", "CCC"], "value": [1, 2, 3]})
    assert data.watchlist_frame(stocks, ["CCC", "AAA"]).symbol.tolist() == ["CCC", "AAA"]


def test_filter_stocks_loc_ten_va_cong_ty():
    stocks = _stocks()
    stocks["company_name"] = ["Alpha", "Beta", "Beta Holdings", "Gamma"]
    stocks["exchange"] = ["HOSE", "HOSE", "HNX", "HOSE"]
    stocks["risk_gate"] = ["qua", "doc_tin_truoc", "qua", "cho_bctc_ke_tiep"]
    stocks["valuation_band_current"] = ["rẻ", "đắt", "rẻ", "hợp lý"]
    assert data.filter_stocks(
        stocks, liquid_only=False, search="hold", exchange="HNX"
    ).symbol.tolist() == ["BBB"]
    assert data.filter_stocks(
        stocks, liquid_only=False, risk_gate="qua", valuation_band="rẻ"
    ).symbol.tolist() == ["AAA", "BBB"]

def test_period_start():
    dates = pd.to_datetime(["2026-09-03", "2026-11-03", "2026-11-26", "2026-12-02", "2026-12-03"])
    asof = dates[-1]
    assert data.period_start(dates, "r_1d") == pd.Timestamp("2026-12-02")
    assert data.period_start(dates, "r_1w") == pd.Timestamp("2026-11-26")
    assert data.period_start(dates, "r_1m") == pd.Timestamp("2026-11-03")
    assert data.period_start(dates, "r_1q") == pd.Timestamp("2026-09-03")
    assert asof == pd.Timestamp("2026-12-03")


def test_render_model_sql_thay_ref_va_bo_config():
    sql = data.render_model_sql("mart_market_movement")
    assert "{{" not in sql and "}}" not in sql
    assert "from fct_price_daily" in sql
    assert "config(" not in sql
