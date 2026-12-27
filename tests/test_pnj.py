"""Bảng PNJ khu vực 00 ngày 26/12/2026 (rút gọn) và kiểm tra nguồn thật."""
import json
from datetime import datetime, timedelta, timezone

import pytest

from src.sources import http, pnj

_BOARD = """
<table><thead><tr><th>Loại vàng | ĐVT: 1.000đ/Chỉ</th><th>Giá mua</th><th>Giá bán</th></tr></thead>
<tbody id="content-price"></tbody></table>
<script>var ajaxurl = `https://edge-api.pnj.io/ecom-frontend/v1/get-gold-price?zone=${zone}`;</script>
"""


@pytest.fixture
def doc():
    return {
        "chinhanh": "hochiminh", "updateDate": "26/12/2026 09:07:15",
        "data": [
            {"masp": "SJC", "tensp": "Vàng miếng SJC 999.9", "giaban": 13550, "giamua": 13150},
            {"masp": "N24K", "tensp": "Nhẫn Trơn PNJ 999.9", "giaban": 13050, "giamua": 12600},
            {"masp": "PNJ", "tensp": "Vàng PNJ - Phượng Hoàng", "giaban": 13050, "giamua": 12600},
            {"masp": "RAW_9999", "tensp": "Vàng nguyên liệu mua ngoài 99.99", "giaban": "", "giamua": 11800},
        ],
    }


def test_gia_mua_ban_dong_moi_chi(doc):
    pnj._check_board(_BOARD.encode())
    common = {
        "region": "Hồ Chí Minh",
        "quoted_at": datetime(2026, 12, 26, 9, 7, 15, tzinfo=timezone(timedelta(hours=7))),
        "source_url": "https://edge-api.pnj.io/ecom-frontend/v1/get-gold-price?zone=00",
    }
    assert pnj._parse_gold(json.dumps(doc).encode()) == [
        {**common, "product": "Vàng miếng SJC 999.9", "bid_vnd_chi": 13_150_000, "ask_vnd_chi": 13_550_000},
        {**common, "product": "Nhẫn Trơn PNJ 999.9", "bid_vnd_chi": 12_600_000, "ask_vnd_chi": 13_050_000},
    ]


@pytest.mark.parametrize("old,new", [("1.000đ/Chỉ", "đ/Lượng"), ("Giá mua", "Giá bán"),
                                      ("get-gold-price", "other-feed")])
def test_bang_doi_don_vi_hoac_nguon(old, new):
    with pytest.raises(http.SourceError):
        pnj._check_board(_BOARD.replace(old, new).encode())


@pytest.mark.parametrize("change", [{"chinhanh": "hanoi"}, {"updateDate": ""}, {"data": []}])
def test_sai_khu_vuc_thoi_gian_hoac_thieu_bang(doc, change):
    with pytest.raises(http.SourceError):
        pnj._parse_gold(json.dumps(doc | change).encode())


@pytest.mark.parametrize("change", [{"masp": "24K"}, {"tensp": "Vàng nữ trang 999.9"},
                                     {"giamua": True}, {"giamua": 0}, {"giaban": ""}, {"giaban": 12500},
                                     {"giamua": 12_600_000, "giaban": 13_050_000}])
def test_sai_san_pham_hoac_gia(doc, change):
    doc["data"][1].update(change)
    with pytest.raises(http.SourceError):
        pnj._parse_gold(json.dumps(doc).encode())


def test_khong_chon_tuy_y_khi_trung_ma(doc):
    doc["data"].append({**doc["data"][0], "giaban": 13560})
    with pytest.raises(http.SourceError, match="SJC"):
        pnj._parse_gold(json.dumps(doc).encode())


@pytest.mark.network
def test_bang_pnj_that():
    rows = pnj.fetch_gold()
    assert [row["product"] for row in rows] == ["Vàng miếng SJC 999.9", "Nhẫn Trơn PNJ 999.9"]
    for row in rows:
        assert row["region"] == "Hồ Chí Minh"
        assert row["quoted_at"].utcoffset() == timedelta(hours=7)
        assert 1_000_000 < row["bid_vnd_chi"] <= row["ask_vnd_chi"] < 100_000_000
