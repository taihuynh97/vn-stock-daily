"""Biểu lãi suất VND cá nhân ACB: KKH và lãi cuối kỳ, bậc tiền gửi thấp nhất."""
from __future__ import annotations

import re

from bs4 import BeautifulSoup, Tag

from src.sources import http

URL = "https://acb.com.vn/lai-suat-tien-gui"


def _text(tag: Tag) -> str:
    return " ".join(tag.get_text(" ", strip=True).split()).replace("–", "-")


def _pct(value: str) -> float:
    if not re.fullmatch(r"\d{1,2},\d{2}", value):
        raise http.SourceError(f"ACB: lãi suất %/năm không hợp lệ: {value!r}")
    return float(value.replace(",", "."))


def _rules(page: BeautifulSoup) -> tuple[int, str]:
    # ACB có thể in dòng mức gửi tối thiểu hai lần.
    notes = list(dict.fromkeys(_text(p).lstrip("- ") for p in page.find_all("p")))
    amounts = [m[1] for note in notes if (m := re.fullmatch(
        r"Mức gửi tối thiểu áp dụng cho: kỳ hạn tuần/ tiết kiệm có kỳ hạn lãnh lãi trước là ([1-9]\d*) triệu VND\.?",
        note,
    ))]
    rules = [note for note in notes if "rút trước hạn phải thông báo" in note
             or note.startswith("Khách hàng rút tiền trong vòng")]
    if len(amounts) != 1 or not all(any(term in note for note in rules) for term in (
        "thông báo trước tối thiểu", "phí kiểm đếm", "không được hưởng lãi",
    )):
        raise http.SourceError("ACB: thiếu hoặc thay đổi quy định gửi tuần/rút trước hạn")
    return int(amounts[0]) * 1_000_000, " ".join(rules)


def _traditional(rows: list[list[Tag]]) -> tuple[str, str, str]:
    # USD gộp từ 1T trở đi, vì thế 3T có ít hơn một ô. Không bỏ ô trống.
    data = [r for r in rows if r and _text(r[0]) in ("1 - 3 tuần", "1T", "3T")]
    if ([(_text(r[0]), len(r)) for r in data] != [("1 - 3 tuần", 10), ("1T", 10), ("3T", 9)]
            or not rows[2] or _text(rows[2][0]) != "Lãi cuối kỳ"
            or not re.fullmatch(r"[1-9]\d*", data[1][1].get("rowspan", ""))
            or int(data[1][1]["rowspan"]) < 3):
        raise http.SourceError("ACB: thay đổi cột lãi cuối kỳ truyền thống")
    return _text(data[0][2]), _text(data[1][2]), _text(data[2][1])


def parse_rates(content: bytes) -> list[dict]:
    page = BeautifulSoup(content, "html.parser", from_encoding="utf-8")
    if not any("TIỀN GỬI/TIẾT KIỆM CÓ KỲ HẠN" in _text(h) and "(%/NĂM)" in _text(h)
               for h in page.find_all("h2")):
        raise http.SourceError("ACB: thiếu tiêu đề lãi suất %/năm")
    minimum, rules = _rules(page)
    products = {}
    for table in page.find_all("table"):
        rows = [tr.find_all(["th", "td"]) for tr in table.find_all("tr")]
        if len(rows) < 3 or not rows[1]:
            continue
        header = [_text(cell) for cell in rows[0]]
        labels = [_text(cell) for cell in rows[1]]
        if (header == ["Số dư cuối ngày (triệu VND)", "USD", "VND"]
                and labels == ["Tài khoản thanh toán/tiết kiệm KKH"]
                and len(rows[2]) == 3 and _text(rows[2][0]) == "Tất cả mức tiền"):
            product, rates = "demand", {"demand": _text(rows[2][2])}
        elif (header == ["Kỳ hạn", "USD", "VND"]
              and labels[0] == "TK Truyền Thống/ Tiền Gửi Có Kỳ Hạn"):
            weekly, month, quarter = _traditional(rows)
            product = "traditional_lck"
            rates = {"1W": weekly, "2W": weekly, "1M": month, "3M": quarter}
        elif (header == ["Mức gửi/ TK", "Tiền gửi Online (LCK)"]
              and labels[:5] == ["(triệu VND)", "1 - 3 tuần", "1 tháng", "2 tháng", "3 tháng"]
              and len(rows[2]) == len(labels) and _text(rows[2][0]) == "< 200"):
            product = "online_lck"
            weekly = _text(rows[2][1])
            rates = {"1W": weekly, "2W": weekly, "1M": _text(rows[2][2]), "3M": _text(rows[2][4])}
        else:
            continue
        if product in products:
            raise http.SourceError(f"ACB: trùng bảng {product}")
        products[product] = rates
    if products.keys() != {"demand", "traditional_lck", "online_lck"}:
        raise http.SourceError("ACB: thiếu bảng KKH, truyền thống hoặc online lãi cuối kỳ")
    return [
        {"product": product, "tenor": tenor, "annual_pct": _pct(value),
         "min_vnd": minimum if tenor.endswith("W") else None,
         "tier_max_exclusive_vnd": 200_000_000 if product == "online_lck" else None,
         "early_withdrawal_terms": rules if tenor != "demand" else None, "source_url": URL}
        for product, rates in products.items() for tenor, value in rates.items()
    ]


def fetch_rates() -> list[dict]:
    return parse_rates(http.get_bytes(URL))
