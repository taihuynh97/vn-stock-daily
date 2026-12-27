"""Giá mua/bán vàng tại TP.HCM. API của PNJ không ghi đơn vị trong JSON,
nên đối chiếu với tiêu đề bảng niêm yết trước khi đổi ra đồng/chỉ.
"""
from __future__ import annotations

import json
from datetime import datetime
from zoneinfo import ZoneInfo

from bs4 import BeautifulSoup

from . import http

_BOARD = "https://www.pnj.com.vn/bgv/index.html?zone=00"
_API = "https://edge-api.pnj.io/ecom-frontend/v1/get-gold-price"
URL = f"{_API}?zone=00"
_PRODUCTS = {"SJC": "Vàng miếng SJC 999.9", "N24K": "Nhẫn Trơn PNJ 999.9"}


def _check_board(html: bytes) -> None:
    page = BeautifulSoup(html, "html.parser", from_encoding="utf-8")
    body = page.select_one("tbody#content-price")
    table = body.find_parent("table") if body else None
    headers = [th.get_text(strip=True) for th in table.select("thead th")] if table else []
    if headers != ["Loại vàng | ĐVT: 1.000đ/Chỉ", "Giá mua", "Giá bán"] or _API.encode() not in html:
        raise http.SourceError("PNJ: không xác nhận được nguồn và đơn vị 1.000đ/chỉ")


def _parse_gold(raw: bytes) -> list[dict]:
    try:
        doc = json.loads(raw)
    except ValueError as exc:
        raise http.SourceError("PNJ: phản hồi không phải JSON") from exc
    if not isinstance(doc, dict) or doc.get("chinhanh") != "hochiminh":
        raise http.SourceError("PNJ: không phải bảng giá TP.HCM")
    try:
        updated = datetime.strptime(doc.get("updateDate"), "%d/%m/%Y %H:%M:%S")
    except (TypeError, ValueError) as exc:
        raise http.SourceError("PNJ: thời điểm cập nhật không hợp lệ") from exc
    quoted_at = updated.replace(tzinfo=ZoneInfo("Asia/Ho_Chi_Minh"))
    data = doc.get("data")
    if not isinstance(data, list) or not data:
        raise http.SourceError("PNJ: thiếu bảng giá")

    quotes = {}
    for item in data:
        if not isinstance(item, dict) or not isinstance(item.get("masp"), str):
            raise http.SourceError("PNJ: dòng giá thiếu mã sản phẩm")
        code = item["masp"]
        if code not in _PRODUCTS:
            continue
        if code in quotes or item.get("tensp") != _PRODUCTS[code]:
            raise http.SourceError(f"PNJ: mã {code} bị trùng hoặc sai tên sản phẩm")
        bid, ask = item.get("giamua"), item.get("giaban")
        if type(bid) is not int or type(ask) is not int or not 1000 < bid <= ask < 100_000:
            raise http.SourceError(f"PNJ: giá mua/bán không hợp lệ cho {code}")
        quotes[code] = {
            "product": _PRODUCTS[code], "region": "Hồ Chí Minh", "quoted_at": quoted_at,
            "bid_vnd_chi": bid * 1000, "ask_vnd_chi": ask * 1000, "source_url": URL,
        }
    if missing := _PRODUCTS.keys() - quotes.keys():
        raise http.SourceError(f"PNJ: thiếu sản phẩm {', '.join(sorted(missing))}")
    return [quotes[code] for code in _PRODUCTS]


def fetch_gold() -> list[dict]:
    """Vàng miếng SJC và nhẫn trơn PNJ; mua/bán theo góc nhìn cửa hàng."""
    _check_board(http.get_bytes(_BOARD))
    return _parse_gold(http.get_bytes(URL))
