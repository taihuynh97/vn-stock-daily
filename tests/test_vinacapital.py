"""Trích phản hồi công khai của biểu đồ và bảng thông tin VinaCapital."""
from datetime import date

import pytest

from src.sources import http, vinacapital as vc


_HISTORY = b"""Date,VFF,Benchmark
20261221,27539.08;27539.08;27539.08,17403.00;17403.00;17403.00

20261223,27552.08;27552.08;27552.08,17405.00;17405.00;17405.00
"""
_NAV = b"""
<div class="pfundnav-r"><div class="rpfundnavtitle">The Highest NAV/Unit 2026</div>
<div class="rpfundnavcontent">39,034.08</div></div>
<div class="pfundnav-r"><div class="rpfundnavtitle">NAV/Unit as of    24/12/2026</div>
<div class="rpfundnavcontent">28,490.76</div></div>
"""
_TERMS = """
<p>Giao dịch mua/bán Chứng chỉ Quỹ 1 lần/ tuần.</p>
<div>Thông tin quỹ VINACAPITAL-VFF</div>
<div class="list02 marT40">
<div class="list02-tit">Số tiền đầu tư tối thiểu</div><div class="list02-val">100.000 VND</div>
<div class="list02-tit">Tần suất giao dịch CCQ</div>
<div class="list02-val"><p>2 lần/tuần vào ngày thứ Ba và thứ Năm hằng tuần</p></div>
<div class="list02-tit">Phí quản lý</div><div class="list02-val">0,95% / năm</div>
<div class="list02-tit">Phí mua (tính trên giá trị mua)</div><div class="list02-val">0%</div>
<div class="list02-tit">Phí bán (tính trên giá trị bán theo thời gian nắm giữ)</div>
<div class="list02-val"><ul><li>Từ ngày 1 đến ngày 364: 2%</li>
<li>Từ ngày 365 đến ngày 729: 0,5%</li><li>Từ ngày 730 trở đi: 0%</li></ul></div>
<div class="list02-tit">Phí chuyển đổi</div><div class="list02-val">0%</div>
</div>
"""


def test_nav_theo_ngay_dinh_gia_khong_lay_chi_so_tham_chieu():
    history = vc._parse_history("VFF", _HISTORY)
    assert [(r["nav_date"], r["nav_vnd"]) for r in history] == [
        (date(2026, 12, 21), 27539.08), (date(2026, 12, 23), 27552.08),
    ]


def test_nav_hien_tai_khong_lay_dinh_nam():
    assert vc._parse_nav("VEOF", _NAV) == {
        "symbol": "VEOF", "nav_date": date(2026, 12, 24), "nav_vnd": 28490.76,
        "source_url": "https://vinacapital.com/vi/investment-solutions/onshore-funds/veof/",
    }
    with pytest.raises(http.SourceError):
        vc._parse_nav("VEOF", _NAV.replace(b"NAV/Unit as of", b"Total assets as of"))
    with pytest.raises(http.SourceError, match="NAV/CCQ"):
        vc._parse_nav("VEOF", _NAV.replace(b"28,490.76", b"28.49"))


@pytest.mark.parametrize("raw", [
    b"Date,VFF,Benchmark\n", _HISTORY.replace(b"VFF", b"VEOF"),
    _HISTORY.replace(b"20261223", b"20261221"), _HISTORY.replace(b"20261223", b"20261323"),
    _HISTORY.replace(b"27552.08", b"0.00"), _HISTORY.replace(b"27552.08", b"10000.00", 1),
])
def test_khong_tra_lich_su_thieu_hoac_sai(raw):
    with pytest.raises(http.SourceError):
        vc._parse_history("VFF", raw)


def test_khong_nhan_bieu_do_khac_don_vi_nav(monkeypatch):
    latest = _NAV.replace(b"24/12/2026", b"23/12/2026").replace(b"28,490.76", b"27,552.09")
    responses = {"getchartfundnav": latest, "getloadchartstock": _HISTORY}
    monkeypatch.setattr(http, "post_form_bytes", lambda url, data: responses[data["action"]])
    with pytest.raises(http.SourceError, match="không khớp"):
        vc.fetch_nav_history("VFF")


def test_bang_dieu_kien_va_moc_phi_ban():
    terms = vc._parse_terms("VFF", _TERMS.encode())
    assert terms["trading_frequency"] == "2 lần/tuần vào ngày thứ Ba và thứ Năm hằng tuần"
    assert terms["minimum_investment_vnd"] == 100_000
    assert terms["management_fee_pct"] == 0.95
    assert terms["purchase_fee_pct"] == terms["switching_fee_pct"] == 0
    assert terms["redemption_fees"] == [
        {"from_day": 1, "to_day": 364, "fee_pct": 2},
        {"from_day": 365, "to_day": 729, "fee_pct": 0.5},
        {"from_day": 730, "to_day": None, "fee_pct": 0},
    ]


@pytest.mark.parametrize("old,new", [
    ("VND", "USD"), ("/ năm", "/ tháng"), ("0,5%", "0,5"), ("365", "366"),
    ("<li>Từ ngày 730 trở đi: 0%</li>", ""), ("VFF", "VEOF"),
])
def test_tu_choi_sai_don_vi_hoac_thieu_bac_phi(old, new):
    with pytest.raises(http.SourceError):
        vc._parse_terms("VFF", _TERMS.replace(old, new).encode())


@pytest.mark.network
@pytest.mark.parametrize("symbol", ["VFF", "VEOF"])
def test_nav_va_dieu_kien_cong_bo(symbol):
    history = vc.fetch_nav_history(symbol)
    terms = vc.fetch_terms(symbol)
    assert history[0]["nav_date"] < history[-1]["nav_date"]
    assert history[-1]["nav_vnd"] > 1000  # đồng/CCQ, không phải nghìn đồng
    assert terms["source_url"] == history[-1]["source_url"]
    assert terms["minimum_investment_vnd"] > 0 and terms["trading_frequency"]
