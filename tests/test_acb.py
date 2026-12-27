"""ACB: tách USD/VND, lãi cuối kỳ/trả trước và đọc điều kiện rút tiền."""
import pytest

from src.sources import acb, http


# Rút gọn biểu ACB, đặt lãi khác nhau để bắt lỗi lệch cột/kỳ hạn.
HTML = """
<table>
<tr><td>Số dư cuối ngày (triệu VND)</td><td>USD</td><td>VND</td></tr>
<tr><td>Tài khoản thanh toán/tiết kiệm KKH</td></tr>
<tr><td>Tất cả mức tiền</td><td>0,00</td><td>0,01</td></tr>
</table>
<h2>II. TIỀN GỬI/TIẾT KIỆM CÓ KỲ HẠN, TIỀN GỬI TÍCH LUỸ (%/NĂM)</h2>
<table>
<tr><td>Kỳ hạn</td><td>USD</td><td>VND</td></tr>
<tr><td>TK Truyền Thống/ Tiền Gửi Có Kỳ Hạn</td><td>TK Phúc An Lộc</td></tr>
<tr><td>Lãi<br>cuối kỳ</td><td>Lãi quý</td><td>Lãi tháng</td><td>Lãi trả trước</td></tr>
<tr></tr>
<tr><td>1 - 3 tuần</td><td>&nbsp;</td><td>0,50</td><td></td><td></td><td></td><td></td><td></td><td></td><td></td></tr>
<tr><td>1T</td><td rowspan="3">0,00</td><td>4,00</td><td></td><td></td><td>3,95</td><td>4,20</td><td></td><td></td><td></td></tr>
<tr><td>2T</td><td>4,05</td></tr>
<tr><td>3T</td><td>4,10</td><td></td><td>3,95</td><td>3,90</td><td>4,20</td><td></td><td>4,15</td><td></td></tr>
</table>
<table>
<tr><td>Mức gửi/ TK</td><td>Tiền gửi Online (LCK)</td></tr>
<tr><td>(triệu VND)</td><td>1 &ndash; 3 tuần</td><td>1 tháng</td><td>2 tháng</td><td>3 tháng</td></tr>
<tr><td>&lt; 200</td><td>0,45</td><td>4,40</td><td>4,45</td><td>4,50</td></tr>
</table>
<p>- Mức gửi tối thiểu áp dụng cho: kỳ hạn tuần/ tiết kiệm có kỳ hạn lãnh lãi trước là 12 triệu VND.</p>
<p>- Theo quy định của NHNN, KH rút trước hạn phải thông báo trước tối thiểu 01 ngày.</p>
<p>- Khách hàng rút tiền trong vòng 2 ngày làm việc kể từ ngày mở TTK sẽ bị thu phí kiểm đếm theo quy định.</p>
<p>- Khách hàng rút tiền trong vòng 7 ngày kể từ ngày mở TTK, KH không được hưởng lãi.</p>
"""


def test_vnd_lai_cuoi_ky():
    rows = acb.parse_rates(HTML.encode())
    assert {(r["product"], r["tenor"]): r["annual_pct"] for r in rows} == {
        ("demand", "demand"): 0.01,
        ("traditional_lck", "1W"): 0.5, ("traditional_lck", "2W"): 0.5,
        ("traditional_lck", "1M"): 4, ("traditional_lck", "3M"): 4.1,
        ("online_lck", "1W"): 0.45, ("online_lck", "2W"): 0.45,
        ("online_lck", "1M"): 4.4, ("online_lck", "3M"): 4.5,
    }
    for row in rows:
        assert row["min_vnd"] == (12_000_000 if row["tenor"].endswith("W") else None)
        if row["product"] == "online_lck":
            assert row["tier_max_exclusive_vnd"] == 200_000_000
        if row["tenor"] != "demand":
            for term in ("01 ngày", "2 ngày làm việc", "7 ngày"):
                assert term in row["early_withdrawal_terms"]


@pytest.mark.parametrize("old, new", [
    (HTML, ""), ("%/NĂM", "%/THÁNG"), ("USD", "EUR"), ("4,10", ""),
    ('rowspan="3"', ''), ("Lãi<br>cuối kỳ", "Lãi tháng"), ("12 triệu", "12 tỷ"),
    ("Tiền gửi Online (LCK)", "Tiền gửi Online Lãi trả trước"),
    ("không được hưởng lãi", "được hưởng lãi"), ("4,40", "440"),
])
def test_bang_thay_doi_khong_tra_so_sai(old, new):
    with pytest.raises(http.SourceError):
        acb.parse_rates(HTML.replace(old, new).encode())


@pytest.mark.network
def test_acb_live():
    rows = acb.fetch_rates()
    assert {row["tenor"] for row in rows} == {"demand", "1W", "2W", "1M", "3M"}
    for row in rows:
        assert 0 <= row["annual_pct"] < 100
        if row["tenor"].endswith("W"):
            assert row["min_vnd"] > 0
