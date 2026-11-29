"""Chia ngân sách job tháng cho các nguồn trong khối hồ sơ DN (29/11/2026).

Bối cảnh: khối 4 của job tháng chạy company_info → shareholders → officers
dùng CHUNG một hạn chót. 01/11 company_info gặp timeout liên tục, ăn ~3,8
giờ; shareholders hết ngân sách sau 821/1.736 mã; officers chạy 0 mã.
raw_officer không được nạp từ 01/09 → quá ngưỡng freshness 70 ngày → job
tuần fail từ 14/11.

`_phase_deadline(deadline, phases_left)` chia đều thời gian CÒN LẠI cho các
nguồn chưa chạy, tính lại lúc mỗi nguồn bắt đầu: nguồn xong sớm thì phần
thừa chuyển cho nguồn sau, nguồn cuối luôn có phần của mình.
"""
from unittest.mock import patch

import build_warehouse as bw


def test_khong_co_ngan_sach_thi_khong_co_han():
    assert bw._phase_deadline(None, 3) is None


def test_chia_deu_thoi_gian_con_lai():
    with patch.object(bw.time, "monotonic", return_value=100.0):
        # còn 300 giây, 3 nguồn → nguồn đầu được 100 giây
        assert bw._phase_deadline(400.0, 3) == 200.0


def test_nguon_cuoi_duoc_toan_bo_phan_con_lai():
    with patch.object(bw.time, "monotonic", return_value=100.0):
        assert bw._phase_deadline(400.0, 1) == 400.0


def test_nguon_truoc_xong_som_thi_nguon_sau_duoc_phan_thua():
    # company_info lẽ ra hết hạn ở 200 nhưng xong lúc 120 → shareholders
    # chia (400-120)/2 = 140 giây, nhiều hơn 100 của phần chia ban đầu.
    with patch.object(bw.time, "monotonic", return_value=120.0):
        assert bw._phase_deadline(400.0, 2) == 260.0


def test_da_qua_han_tong_thi_tra_han_tong():
    # Không trả hạn nằm SAU hạn tổng, cũng không lùi về trước nó.
    with patch.object(bw.time, "monotonic", return_value=500.0):
        assert bw._phase_deadline(400.0, 2) == 400.0
