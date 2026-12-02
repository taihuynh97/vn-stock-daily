"""Test cho upsert_symbols — bao phủ C1 (final whole-branch review):

Job daily (build_warehouse.py --mode daily, T2-T6) gọi refresh_universe() +
upsert_symbols() mỗi ngày. Listing(source='VCI').all_symbols() thật (xác
minh 2026-08-10) chỉ trả 2 cột [symbol, organ_name] — KHÔNG có cột sàn — nên
refresh_universe() gán exchange=None cho TOÀN BỘ universe mỗi lần chạy daily.
Trước bản sửa này, upsert_symbols ghi đè exchange vô điều kiện
(`exchange = excluded.exchange`), nên job daily kế tiếp sau job monthly
(update_symbol_exchanges, qua raw_company_info) sẽ xoá trắng
dim_symbols.exchange mà job monthly vừa điền cho ~1.587 mã, và giữ NULL suốt
~29 ngày còn lại trong tháng.
"""
import duckdb
import pandas as pd
import pytest

from src.warehouse import init_warehouse, upsert_symbols


@pytest.fixture
def con():
    c = duckdb.connect(":memory:")
    init_warehouse(c)
    yield c
    c.close()


def test_upsert_symbols_first_insert_sets_exchange(con):
    df = pd.DataFrame([{"symbol": "AAA", "exchange": "HOSE", "company_name": "A"}])
    n = upsert_symbols(con, df, "2026-08-01")
    got = con.execute(
        "SELECT exchange, company_name FROM dim_symbols WHERE symbol = 'AAA'"
    ).fetchone()
    assert n == 1
    assert got == ("HOSE", "A")


def test_upsert_symbols_keeps_old_exchange_when_source_reports_none(con):
    """Kịch bản Critical đã xác minh bằng thực nghiệm: monthly điền 'HOSE',
    daily kế tiếp gửi exchange=None (nguồn không trả cột sàn) -> 'HOSE' phải
    CÒN NGUYÊN sau upsert lần hai, không bị đặt lại thành NULL."""
    first = pd.DataFrame([{"symbol": "AAA", "exchange": "HOSE", "company_name": "A"}])
    upsert_symbols(con, first, "2026-07-01")   # mô phỏng monthly đã điền

    second = pd.DataFrame([{"symbol": "AAA", "exchange": None, "company_name": "A"}])
    upsert_symbols(con, second, "2026-08-01")  # mô phỏng daily kế tiếp

    exchange = con.execute(
        "SELECT exchange FROM dim_symbols WHERE symbol = 'AAA'"
    ).fetchone()[0]
    assert exchange == "HOSE"   # KHÔNG bị xoá về NULL


def test_upsert_symbols_keeps_old_company_name_when_source_reports_none(con):
    first = pd.DataFrame([{"symbol": "AAA", "exchange": "HOSE", "company_name": "Cty A"}])
    upsert_symbols(con, first, "2026-07-01")

    second = pd.DataFrame([{"symbol": "AAA", "exchange": None, "company_name": None}])
    upsert_symbols(con, second, "2026-08-01")

    name = con.execute(
        "SELECT company_name FROM dim_symbols WHERE symbol = 'AAA'"
    ).fetchone()[0]
    assert name == "Cty A"


def test_upsert_symbols_updates_last_seen_even_when_exchange_unknown(con):
    """COALESCE chỉ áp cho exchange/company_name — last_seen vẫn phải cập
    nhật theo run_date mới nhất, is_active vẫn phải là TRUE, để không vô tình
    tái tạo lỗi 'is_active không bao giờ cập nhật' (finding khác, đã ghi nợ)."""
    first = pd.DataFrame([{"symbol": "AAA", "exchange": "HOSE", "company_name": "A"}])
    upsert_symbols(con, first, "2026-07-01")

    second = pd.DataFrame([{"symbol": "AAA", "exchange": None, "company_name": None}])
    upsert_symbols(con, second, "2026-08-01")

    last_seen, is_active = con.execute(
        "SELECT last_seen, is_active FROM dim_symbols WHERE symbol = 'AAA'"
    ).fetchone()
    assert str(last_seen) == "2026-08-01"
    assert is_active is True


def test_upsert_symbols_overwrites_exchange_when_source_has_new_value(con):
    """COALESCE chỉ giữ giá trị cũ khi nguồn KHÔNG biết (None) — khi nguồn có
    giá trị mới thật (vd. mã chuyển sàn), giá trị mới vẫn phải thắng, không
    bị kẹt vĩnh viễn ở giá trị cũ."""
    first = pd.DataFrame([{"symbol": "BSR", "exchange": "UPCOM", "company_name": "BSR"}])
    upsert_symbols(con, first, "2026-01-01")

    second = pd.DataFrame([{"symbol": "BSR", "exchange": "HOSE", "company_name": "BSR"}])
    upsert_symbols(con, second, "2026-08-01")

    exchange = con.execute(
        "SELECT exchange FROM dim_symbols WHERE symbol = 'BSR'"
    ).fetchone()[0]
    assert exchange == "HOSE"


def test_upsert_symbols_first_seen_unchanged_across_upserts(con):
    first = pd.DataFrame([{"symbol": "AAA", "exchange": "HOSE", "company_name": "A"}])
    upsert_symbols(con, first, "2020-01-01")
    second = pd.DataFrame([{"symbol": "AAA", "exchange": None, "company_name": None}])
    upsert_symbols(con, second, "2026-08-01")
    first_seen = con.execute(
        "SELECT first_seen FROM dim_symbols WHERE symbol = 'AAA'"
    ).fetchone()[0]
    assert str(first_seen) == "2020-01-01"


# --- Mã vắng mặt khỏi danh sách + chặn danh sách bất thường (02/12/2026) ---
# 17/10/2026 một lần gọi all_symbols() trả 1.724 mã (thường ~1.603): 133 mã
# lọt vào dim_symbols, 131 mã không bao giờ xuất hiện lại nhưng is_active
# TRUE mãi (không chỗ nào đặt FALSE) → reconcile job tháng fail 01/11, 02/12.

from src.warehouse import deactivate_stale_symbols


def _uni(symbols):
    return pd.DataFrame([{"symbol": s, "exchange": None, "company_name": None}
                         for s in symbols])


def _active(con):
    return {r[0] for r in con.execute(
        "SELECT symbol FROM dim_symbols WHERE is_active").fetchall()}


def test_tat_ma_vang_mat_qua_7_ngay(con):
    upsert_symbols(con, _uni(["AAA", "MAA"]), "2026-10-17")
    upsert_symbols(con, _uni(["AAA"]), "2026-10-25")
    n = deactivate_stale_symbols(con, "2026-10-25")
    assert n == 1
    assert _active(con) == {"AAA"}


def test_giu_ma_vang_mat_chua_du_7_ngay(con):
    upsert_symbols(con, _uni(["AAA", "BBB"]), "2026-10-20")
    upsert_symbols(con, _uni(["AAA"]), "2026-10-27")
    assert deactivate_stale_symbols(con, "2026-10-27") == 0
    assert _active(con) == {"AAA", "BBB"}


def test_ma_xuat_hien_lai_thi_bat_lai(con):
    upsert_symbols(con, _uni(["AAA", "BBB"]), "2026-10-01")
    upsert_symbols(con, _uni(["AAA"]), "2026-10-20")
    deactivate_stale_symbols(con, "2026-10-20")
    upsert_symbols(con, _uni(["AAA", "BBB"]), "2026-10-21")
    assert _active(con) == {"AAA", "BBB"}


def test_chan_danh_sach_co_qua_nhieu_ma_moi(con):
    """Kịch bản 17/10: số mã mới vượt 5% số mã đang hoạt động → không thêm mã
    mới lần đó, nhưng mã đã có vẫn được cập nhật last_seen."""
    base = [f"A{i:02d}" for i in range(40)]
    upsert_symbols(con, _uni(base), "2026-10-16")
    n = upsert_symbols(con, _uni(base + ["MAA", "MAB", "MAC"]), "2026-10-17")  # 3/40 = 7,5%
    assert n == 40
    assert "MAA" not in {r[0] for r in con.execute("SELECT symbol FROM dim_symbols").fetchall()}
    assert con.execute("SELECT min(last_seen) FROM dim_symbols").fetchone()[0].isoformat() == "2026-10-17"


def test_cho_them_vai_ma_moi_len_san(con):
    base = [f"A{i:02d}" for i in range(40)]
    upsert_symbols(con, _uni(base), "2026-10-16")
    upsert_symbols(con, _uni(base + ["NEW"]), "2026-10-17")   # 1/40 = 2,5%
    assert "NEW" in _active(con)


def test_kho_rong_thi_them_toan_bo(con):
    """Lần nạp đầu (chưa có mã nào) không bị chặn."""
    n = upsert_symbols(con, _uni(["AAA", "BBB", "CCC"]), "2026-06-01")
    assert n == 3 and _active(con) == {"AAA", "BBB", "CCC"}
