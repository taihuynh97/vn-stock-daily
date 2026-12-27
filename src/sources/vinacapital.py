"""NAV/CCQ và điều kiện giao dịch quỹ mở VinaCapital.

Trang tĩnh còn giá mẫu 13/6/2022. Dùng hai POST công khai của chính biểu đồ:
getloadchartstock (lịch sử) và getchartfundnav (NAV/CCQ mới nhất để đối chiếu).
Ngày NAV không phải ngày công bố hay ngày giao dịch.
"""
from __future__ import annotations

import re
from datetime import datetime

from bs4 import BeautifulSoup

from . import http

_AJAX = "https://vinacapital.com/wp-admin/admin-ajax.php"


def _url(symbol: str) -> str:
    if symbol not in ("VFF", "VEOF"):
        raise http.SourceError(f"VinaCapital: không hỗ trợ quỹ {symbol}")
    return f"https://vinacapital.com/vi/investment-solutions/onshore-funds/{symbol.lower()}/"


def _parse_nav(symbol: str, raw: bytes) -> dict:
    soup = BeautifulSoup(raw, "html.parser", from_encoding="utf-8")
    for row in soup.select(".pfundnav-r"):
        title = row.select_one(".rpfundnavtitle")
        value = row.select_one(".rpfundnavcontent")
        if not title or not value:
            continue
        match = re.fullmatch(r"(?:NAV/Unit as of|Giá đơn vị quỹ tại ngày)\s+(\d{1,2}/\d{1,2}/\d{4})",
                             title.get_text(strip=True))
        if not match:  # Không lấy cao nhất/thấp nhất năm.
            continue
        amount = value.get_text(strip=True)
        if not re.fullmatch(r"(?:\d{1,3}(?:,\d{3})+|\d+)\.\d{2}", amount):
            break
        try:
            day = datetime.strptime(match[1], "%d/%m/%Y").date()
        except ValueError as e:
            raise http.SourceError(f"{symbol}: ngày NAV sai ({match[1]})") from e
        nav = float(amount.replace(",", ""))
        if nav > 1000:
            return dict(symbol=symbol, nav_date=day, nav_vnd=nav, source_url=_url(symbol))
    raise http.SourceError(f"{symbol}: thiếu hoặc sai NAV/CCQ hiện tại")


def fetch_nav(symbol: str) -> dict:
    _url(symbol)
    return _parse_nav(symbol, http.post_form_bytes(_AJAX, {"action": "getchartfundnav", "fundname": symbol}))


def _parse_history(symbol: str, raw: bytes) -> list[dict]:
    url = _url(symbol)
    lines = iter(raw.splitlines())
    if not next(lines, b"").startswith(f"Date,{symbol},".encode()):
        raise http.SourceError(f"{symbol}: sai tiêu đề biểu đồ NAV")
    result = []
    for line in lines:
        if not line.strip():  # VFF có dòng trống giữa các kỳ.
            continue
        # Dygraphs customBars: 3 giá trị trùng nhau, cột cuối là chỉ số tham chiếu.
        match = re.fullmatch(rb"(\d{8}),(\d+\.\d{2});\2;\2,[^,]*", line)
        if not match or not (0 < (nav := float(match[2])) < float("inf")):
            raise http.SourceError(f"{symbol}: sai dữ liệu biểu đồ NAV ({line[:80]!r})")
        try:
            day = datetime.strptime(match[1].decode(), "%Y%m%d").date()
        except ValueError as e:
            raise http.SourceError(f"{symbol}: ngày NAV sai ({match[1]!r})") from e
        if result and day <= result[-1]["nav_date"]:
            raise http.SourceError(f"{symbol}: ngày NAV trùng hoặc đảo thứ tự ({day})")
        result.append(dict(symbol=symbol, nav_date=day, nav_vnd=nav, source_url=url))
    if not result:
        raise http.SourceError(f"{symbol}: biểu đồ NAV rỗng")
    return result


def fetch_nav_history(symbol: str) -> list[dict]:
    """NAV đồng/CCQ theo ngày định giá tăng dần, không nội suy ngày nghỉ."""
    latest = fetch_nav(symbol)
    raw = http.post_form_bytes(_AJAX, {"action": "getloadchartstock", "fundname": symbol})
    history = _parse_history(symbol, raw)
    if history[-1] != latest:
        raise http.SourceError(f"{symbol}: cuối biểu đồ không khớp NAV/CCQ mới nhất")
    return history


def _pct(text: str) -> float:
    if not re.fullmatch(r"\d+(?:,\d+)?%", text):
        raise http.SourceError(f"VinaCapital: sai đơn vị phí ({text!r})")
    pct = float(text[:-1].replace(",", "."))
    if pct > 100:
        raise http.SourceError(f"VinaCapital: phí vượt 100% ({text!r})")
    return pct


def _parse_terms(symbol: str, raw: bytes) -> dict:
    soup = BeautifulSoup(raw, "html.parser", from_encoding="utf-8")
    heading = soup.find(string=f"Thông tin quỹ VINACAPITAL-{symbol}")
    table = heading.parent.find_next_sibling(class_="list02") if heading else None
    if not table:
        raise http.SourceError(f"{symbol}: thiếu bảng thông tin quỹ")
    fields = {}
    for label in table.select(".list02-tit"):
        value = label.find_next_sibling(class_="list02-val")
        if value:
            fields[label.get_text(strip=True).partition(" (")[0]] = value

    def field(name: str) -> str:
        if name not in fields or not (text := fields[name].get_text(" ", strip=True)):
            raise http.SourceError(f"{symbol}: thiếu {name}")
        return text

    minimum = re.fullmatch(r"([1-9]\d{0,2}(?:\.\d{3})+|[1-9]\d*) VND", field("Số tiền đầu tư tối thiểu"))
    management = re.fullmatch(r"(.+%)\s*/\s*năm", field("Phí quản lý"))
    if not minimum or not management:
        raise http.SourceError(f"{symbol}: sai đơn vị số tiền tối thiểu hoặc phí quản lý")
    tiers = []
    next_day = 1
    for li in fields["Phí bán"].select("li") if "Phí bán" in fields else ():
        match = re.fullmatch(r"Từ ngày (\d+) (?:đến ngày (\d+)|trở đi): (.+)", li.get_text(strip=True))
        if not match or int(match[1]) != next_day or (match[2] and int(match[2]) < next_day):
            raise http.SourceError(f"{symbol}: sai bậc phí bán ({li.get_text(strip=True)})")
        end = int(match[2]) if match[2] else None
        tiers.append(dict(from_day=next_day, to_day=end, fee_pct=_pct(match[3])))
        next_day = end + 1 if end else None
    if next_day is not None:
        raise http.SourceError(f"{symbol}: thiếu bậc phí bán")
    return dict(symbol=symbol, source_url=_url(symbol), trading_frequency=field("Tần suất giao dịch CCQ"),
                minimum_investment_vnd=int(minimum[1].replace(".", "")), management_fee_pct=_pct(management[1]),
                purchase_fee_pct=_pct(field("Phí mua")), switching_fee_pct=_pct(field("Phí chuyển đổi")),
                redemption_fees=tiers)


def fetch_terms(symbol: str) -> dict:
    """Phí theo điểm phần trăm; khoảng số ngày nắm giữ gồm cả hai đầu, None = không giới hạn."""
    return _parse_terms(symbol, http.get_bytes(_url(symbol)))
