"""Job daily chỉ ghi giá của phiên ĐÃ ĐÓNG CỬA và tự lấp phiên bị lỡ.

Sự cố 12/2026: cron GitHub trễ 10–26 giờ. Job coi "ngày chạy" là phiên đã đóng
nên ghi bảng giá trước giờ mở cửa (11/12, volume 0) và giữa phiên (02, 15,
16/12) làm giá đóng cửa, đồng thời mất hẳn phiên 10, 14, 21/12 — mà job vẫn
báo success."""
from datetime import date, datetime

import pandas as pd
import pytest

import build_warehouse as bw
from src import ingest_market, session_sync, warehouse

SYMS = [f"A{i:02d}" for i in range(40)]
PAST = ["2026-12-01", "2026-12-02", "2026-12-03", "2026-12-04", "2026-12-07",
        "2026-12-08", "2026-12-09"]


def _vn(s):
    return datetime.fromisoformat(s).replace(tzinfo=ingest_market.VN_TZ)


# ---------- phiên đã đóng gần nhất ----------

@pytest.mark.parametrize("now, expected", [
    ("2026-12-10 15:30", "2026-12-10"),   # đúng giờ
    ("2026-12-10 14:50", "2026-12-09"),   # chưa xong phiên
    ("2026-12-11 08:46", "2026-12-10"),   # cron trễ sang sáng hôm sau
    ("2026-12-15 12:27", "2026-12-14"),   # giữa phiên
    ("2026-12-12 08:44", "2026-12-11"),   # thứ Bảy → thứ Sáu
    ("2026-12-14 09:00", "2026-12-11"),   # sáng thứ Hai → thứ Sáu
])
def test_phien_da_dong_gan_nhat(now, expected):
    assert ingest_market.latest_closed_session(_vn(now)) == date.fromisoformat(expected)


# ---------- main() với đồng hồ và nguồn giả ----------

def _rows(trade_date, syms=SYMS, close=10_000.0, volume=1000, ref=9_900.0):
    return pd.DataFrame({"symbol": syms, "trade_date": trade_date, "open": close, "high": close,
                         "low": close, "close": close, "volume": volume, "value": 1.0,
                         "ref_price": ref, "foreign_buy_volume": 5, "foreign_sell_volume": 5,
                         "foreign_buy_value": 5.0, "foreign_sell_value": 5.0})


class Source:
    """Nguồn giả: lịch phiên, bảng giá hiện thời, lịch sử giá, tỷ giá."""

    def __init__(self):
        self.calendar = list(PAST)
        self.board = pd.DataFrame()
        self.down = False
        self.history_calls = []

    def fetch_index_history(self, code, start, end, source="VCI"):
        if self.down:
            return pd.DataFrame()
        return pd.DataFrame({"index_code": code, "trade_date": self.calendar, "open": 1.0,
                             "high": 1.0, "low": 1.0, "close": 1700.0, "volume": 1})

    def fetch_eod_prices(self, symbols, *a, **k):
        out = pd.DataFrame() if self.down else self.board.copy()
        if not out.empty:
            out.attrs["market_trading_date"] = out["trade_date"].iloc[0]
        out.attrs["failed_symbols"] = list(symbols) if self.down else []
        return out

    def fetch_history_one(self, symbol, start, end, source="VCI"):
        self.history_calls.append(symbol)
        if self.down:
            return pd.DataFrame()
        # Như nguồn thật: trả thêm phiên trước `start` và không có ref/khối ngoại.
        days = [d for d in self.calendar if d <= end]
        return pd.DataFrame({"symbol": symbol, "trade_date": days, "open": 1.0, "high": 1.0,
                             "low": 1.0, "close": 11_111.0, "volume": 77, "value": None})

    def fetch_exchange_rate(self, d):
        return pd.DataFrame({"currency_code": ["USD"], "rate_date": [d], "sell": [1.0]}
                            ).reindex(columns=warehouse.EXCHANGE_RATE_COLS)


@pytest.fixture
def src(monkeypatch, tmp_path):
    monkeypatch.setenv("WAREHOUSE_DB", str(tmp_path / "w.duckdb"))
    con = warehouse.get_conn()
    warehouse.init_warehouse(con)
    uni = pd.DataFrame({"symbol": SYMS, "exchange": None, "company_name": SYMS})
    warehouse.upsert_symbols(con, uni, "2026-12-09")
    for d in PAST:
        warehouse.upsert_prices(con, _rows(d))
    con.close()
    s = Source()
    monkeypatch.setattr(ingest_market, "refresh_universe", lambda *a, **k: uni)
    for name in ("fetch_index_history", "fetch_eod_prices", "fetch_history_one",
                 "fetch_exchange_rate"):
        monkeypatch.setattr(ingest_market, name, getattr(s, name))
    return s


def _run(monkeypatch, now):
    monkeypatch.setattr(ingest_market, "vn_now", lambda: _vn(now))
    monkeypatch.setattr("sys.argv", ["build_warehouse.py", "--only", "prices,index,fx"])
    bw.main()


def _q(sql, *params):
    con = warehouse.get_conn()
    try:
        return con.execute(sql, list(params)).fetchall()
    finally:
        con.close()


def _session(d):
    """(số mã, close, volume, số mã có khối ngoại) của một phiên."""
    return _q("SELECT count(*), max(close), max(volume), count(foreign_buy_volume) "
              "FROM raw_price_daily WHERE trade_date = CAST(? AS DATE)", d)[0]


def test_dung_gio_thi_ghi_bang_gia(src, monkeypatch):
    src.calendar.append("2026-12-10")
    src.board = _rows("2026-12-10")
    _run(monkeypatch, "2026-12-10 15:30")
    assert _session("2026-12-10") == (40, 10_000.0, 1000, 40)
    assert src.history_calls == []


def test_truoc_gio_mo_cua_khong_ghi_phien_moi_va_lap_phien_lo(src, monkeypatch):
    src.calendar.append("2026-12-10")
    src.board = _rows("2026-12-11", volume=0)
    _run(monkeypatch, "2026-12-11 08:46")
    assert _session("2026-12-11")[0] == 0
    assert _session("2026-12-10") == (40, 11_111.0, 77, 0)


def test_giua_phien_khong_ghi_gia_va_chi_so_do_dang(src, monkeypatch):
    src.calendar += ["2026-12-10", "2026-12-11"]
    src.board = _rows("2026-12-11", volume=300)
    _run(monkeypatch, "2026-12-11 10:51")
    assert _session("2026-12-11")[0] == 0
    assert _q("SELECT count(*) FROM raw_index_daily WHERE trade_date = DATE '2026-12-11'") == [(0,)]


def test_chay_tre_sang_thu_bay_van_lay_du_phien_thu_sau(src, monkeypatch):
    src.calendar += ["2026-12-10", "2026-12-11"]
    con = warehouse.get_conn()
    warehouse.upsert_prices(con, _rows("2026-12-10"))
    con.close()
    src.board = _rows("2026-12-11")
    _run(monkeypatch, "2026-12-12 08:44")
    assert _session("2026-12-11") == (40, 10_000.0, 1000, 40)   # có cả khối ngoại


def test_lap_phien_lo_khong_dung_phien_dang_tot(src, monkeypatch):
    """Dòng lịch sử có khối ngoại NULL — ghi đè phiên tốt là mất dữ liệu."""
    src.calendar += ["2026-12-10", "2026-12-11"]
    src.board = _rows("2026-12-11")
    _run(monkeypatch, "2026-12-11 15:30")
    assert _session("2026-12-10") == (40, 11_111.0, 77, 0)
    assert _session("2026-12-09") == (40, 10_000.0, 1000, 40)
    assert _session("2026-12-11") == (40, 10_000.0, 1000, 40)


def test_ngay_le_khong_sinh_phien_ma_va_khong_bao_loi(src, monkeypatch):
    src.board = _rows("2026-12-09")
    _run(monkeypatch, "2026-12-10 15:30")
    assert _session("2026-12-10")[0] == 0


def test_bang_gia_khong_co_khop_lenh_nao_thi_khong_ghi(src, monkeypatch):
    src.board = _rows("2026-12-09", volume=0)
    _run(monkeypatch, "2026-12-10 07:30")
    assert _session("2026-12-09") == (40, 10_000.0, 1000, 40)


def test_nguon_chet_thi_job_fail(src, monkeypatch):
    src.down = True
    with pytest.raises(SystemExit) as e:
        _run(monkeypatch, "2026-12-10 15:30")
    assert e.value.code not in (0, None)


def test_khong_lap_duoc_phien_thieu_thi_job_fail(src, monkeypatch):
    src.calendar.append("2026-12-10")
    monkeypatch.setattr(ingest_market, "fetch_history_one", lambda *a, **k: pd.DataFrame())
    with pytest.raises(SystemExit, match="2026-12-10"):
        _run(monkeypatch, "2026-12-11 08:46")


def test_ty_gia_phien_lo_duoc_lap(src, monkeypatch):
    src.calendar.append("2026-12-10")
    src.board = _rows("2026-12-10")
    _run(monkeypatch, "2026-12-10 15:30")
    days = {str(r[0]) for r in _q("SELECT DISTINCT rate_date FROM raw_exchange_rate")}
    assert {"2026-12-08", "2026-12-09", "2026-12-10"} <= days


# ---------- lấp phiên: giới hạn số lời gọi ----------

def test_nguon_chet_thi_dung_lap_som(src, monkeypatch):
    src.calendar.append("2026-12-10")
    src.down = True
    con = warehouse.get_conn()
    warehouse.upsert_index_prices(con, pd.DataFrame({
        "index_code": "VNINDEX", "trade_date": src.calendar, "open": 1.0, "high": 1.0,
        "low": 1.0, "close": 1700.0, "volume": 1}))
    session_sync.heal_prices(con, date(2026, 12, 10))
    con.close()
    assert len(src.history_calls) == session_sync.MAX_CONSECUTIVE_EMPTY


def test_ma_it_giao_dich_khong_bi_goi_lai_mai(src, monkeypatch):
    """Mã hiếm khớp lệnh không có nến ngày đó: không phải thiếu dữ liệu."""
    src.calendar.append("2026-12-10")
    con = warehouse.get_conn()
    warehouse.upsert_prices(con, _rows("2026-12-08", syms=["ZZZ"]))
    con.execute("INSERT INTO dim_symbols (symbol, is_active) VALUES ('ZZZ', TRUE)")
    con.close()
    src.board = _rows("2026-12-10")
    _run(monkeypatch, "2026-12-10 15:30")
    assert src.history_calls == []


def test_vai_ma_thanh_khoan_khong_khop_lenh_khong_bao_dong_gia(src, monkeypatch):
    """Đo 19/10–25/12/2026: ngày bình thường 2–7% mã thanh khoản không khớp lệnh,
    nên phiên lấp bằng lịch sử giá thiếu cỡ đó là đủ; phiên 01/12 hỏng thật: 41%."""
    src.calendar.append("2026-12-10")
    quiet = set(SYMS[:3])                                  # 3/40 = 7,5%
    real = src.fetch_history_one
    monkeypatch.setattr(ingest_market, "fetch_history_one", lambda s, a, b, *k: (
        real(s, a, b).query("trade_date < '2026-12-10'") if s in quiet else real(s, a, b)))
    _run(monkeypatch, "2026-12-11 08:46")
    assert _session("2026-12-10")[0] == 37
