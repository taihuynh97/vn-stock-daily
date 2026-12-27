"""Đồng bộ giá / tỷ giá theo PHIÊN ĐÃ ĐÓNG CỬA, không theo ngày job chạy.

Sự cố 12/2026: cron GitHub trễ 10–26 giờ. Job cũ coi ngày chạy là phiên đã
đóng nên ghi bảng giá trước giờ mở cửa và giữa phiên làm giá đóng cửa, và mất
hẳn phiên bị lỡ. Ở đây mỗi lần chạy nhìn lại vài phiên gần nhất (lịch phiên =
ngày có VNINDEX) và lấp chỗ thiếu bằng lịch sử giá — như chỉ số vốn tự lành.

Giới hạn: lịch sử giá không có khối ngoại/giá tham chiếu (ghi NULL), và là giá
nguồn ĐÃ ĐIỀU CHỈNH — phiên lấp sau ngày GDKHQ của mã đó làm
int_price_adjustment không thấy sự kiện (ref = close phiên trước).
"""
from __future__ import annotations

from datetime import date, timedelta

import pandas as pd

from . import ingest_market, warehouse

LOOKBACK_SESSIONS = 5        # số phiên đã đóng gần nhất được kiểm mỗi lần chạy
REFERENCE_SESSIONS = 10      # số phiên trước đó dùng để biết mã nào hay khớp lệnh
LIQUID_SHARE = 0.8           # khớp lệnh ≥80% phiên tham chiếu → thiếu là bất thường
MAX_MISSING_SHARE = 0.15     # ngày thường 2–7% mã thanh khoản không khớp lệnh; 01/12/2026 hỏng: 41%
MAX_CONSECUTIVE_EMPTY = 10   # nguồn chết: dừng thay vì gọi hết ~1.600 mã
_CHUNK = 50


def writable_board(prices, closed: date) -> bool:
    """Bảng giá có phải ảnh chụp của một phiên đã đóng không.

    Sang phiên mới, bảng giá đổi ngày giao dịch từ TRƯỚC giờ mở cửa (11/12/2026
    lúc 08:47: volume 0 toàn thị trường), nên phải so với phiên đã đóng chứ
    không so với ngày chạy. Không mã nào khớp lệnh → bảng đã bị đặt lại."""
    if prices.empty:
        return False
    return (prices.attrs["market_trading_date"] <= closed.isoformat()
            and bool((prices["volume"] > 0).any()))


def recent_sessions(con, closed: date) -> list[str]:
    """Các phiên đã đóng gần nhất (cũ → mới) theo lịch VNINDEX trong kho."""
    rows = con.execute(
        "SELECT DISTINCT trade_date FROM raw_index_daily "
        "WHERE index_code = 'VNINDEX' AND trade_date <= CAST(? AS DATE) "
        "ORDER BY trade_date DESC LIMIT ?", [closed.isoformat(), LOOKBACK_SESSIONS]).fetchall()
    return sorted(str(r[0]) for r in rows)


def _missing(con, session: str) -> tuple[list[str], list[str], int]:
    """(mã thanh khoản thiếu giá, mã ít giao dịch thiếu giá, tổng số mã thanh khoản).

    Mã ít giao dịch có thể không có nến ngày đó — thiếu chưa chắc là lỗi."""
    rows = con.execute("""
        WITH ref AS (
            SELECT DISTINCT trade_date FROM raw_price_daily
            WHERE trade_date < CAST(? AS DATE) AND volume > 0
            ORDER BY trade_date DESC LIMIT ?),
        traded AS (
            SELECT p.symbol, count(*) AS n
            FROM raw_price_daily p JOIN ref USING (trade_date)
            JOIN dim_symbols s ON s.symbol = p.symbol AND s.is_active
            WHERE p.volume > 0 GROUP BY 1)
        SELECT t.symbol, t.n >= ? * (SELECT count(*) FROM ref) AS liquid,
               EXISTS (SELECT 1 FROM raw_price_daily q
                       WHERE q.symbol = t.symbol AND q.trade_date = CAST(? AS DATE)) AS have
        FROM traded t ORDER BY 1""",
        [session, REFERENCE_SESSIONS, LIQUID_SHARE, session]).fetchall()
    liquid = [s for s, liq, have in rows if liq and not have]
    thin = [s for s, liq, have in rows if not liq and not have]
    return liquid, thin, sum(1 for _, liq, _ in rows if liq)


def _is_broken(n_missing: int, n_liquid: int) -> bool:
    return n_missing > MAX_MISSING_SHARE * n_liquid


def is_broken(con, session: str) -> bool:
    """Phiên thiếu giá quá ngưỡng, không đủ để đọc thị trường."""
    liquid, _, n_liquid = _missing(con, session)
    return _is_broken(len(liquid), n_liquid)


def heal_prices(con, closed: date) -> tuple[int, list[str]]:
    """Lấp giá còn thiếu của vài phiên gần nhất. Trả (số dòng ghi, các phiên
    vẫn hỏng). Chỉ thêm dòng (mã, phiên) CHƯA CÓ — không ghi đè dòng bảng giá."""
    sessions = recent_sessions(con, closed)
    gaps: dict[str, set[str]] = {}
    order: list[str] = []
    for want_thin in (False, True):          # mã thanh khoản đi trước
        for d in sessions:
            liquid, thin, n_liquid = _missing(con, d)
            if want_thin and not _is_broken(len(liquid), n_liquid):
                continue
            for s in (thin if want_thin else liquid):
                if s not in gaps:
                    order.append(s)
                gaps.setdefault(s, set()).add(d)

    n_rows = empties = 0
    pending: list[pd.DataFrame] = []

    def flush():
        nonlocal n_rows
        if pending:
            n_rows += warehouse.upsert_prices(con, pd.concat(pending, ignore_index=True))
            pending.clear()

    for s in order:
        df = ingest_market.fetch_history_one(s, min(gaps[s]), max(gaps[s]))
        if df.empty:
            empties += 1
            if empties >= MAX_CONSECUTIVE_EMPTY:
                print(f"[lap_phien] dừng: {empties} mã liên tiếp không lấy được lịch sử giá")
                break
            continue
        empties = 0
        df = df[df["trade_date"].isin(gaps[s])]
        if not df.empty:
            pending.append(df)
        if len(pending) >= _CHUNK:
            flush()
    flush()

    broken = []
    for d in sessions:
        liquid, _, n_liquid = _missing(con, d)
        if _is_broken(len(liquid), n_liquid):
            broken.append(f"{d} (thiếu {len(liquid)}/{n_liquid} mã thanh khoản)")
    return n_rows, broken


def missing_fx_days(con, closed: date) -> list[str]:
    """Phiên gần đây chưa có tỷ giá (10/12 và 14/12/2026 bị lỡ cùng giá)."""
    have = {str(r[0]) for r in con.execute(
        "SELECT DISTINCT rate_date FROM raw_exchange_rate WHERE rate_date >= CAST(? AS DATE)",
        [(closed - timedelta(days=30)).isoformat()]).fetchall()}
    return [d for d in recent_sessions(con, closed) if d not in have]
