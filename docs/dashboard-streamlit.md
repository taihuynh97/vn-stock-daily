# Dashboard Streamlit — chuyển động thị trường

Dashboard đi từ tổng quan → ngành (ICB c2) → nhóm (ICB c4) → mã, theo 4 khung:
phiên gần nhất, 1 tuần, 1 tháng, 3 tháng; kèm danh sách mã qua phễu
Graham-VN giá trị (`screen_graham(lens='gia_tri')`).

- Code: `dashboard/app.py` (giao diện), `dashboard/data.py` (tính toán, có test
  ở `tests/test_dashboard_data.py`).
- Dữ liệu: đọc thẳng MotherDuck `md:vn_market` — bảng `mart_market_movement`,
  `mart_index_movement` (dbt dựng mỗi ngày trong job `warehouse.yml`),
  `fct_index_daily`, và các bảng phễu.

## Các màn hình

- **Tổng quan:** chỉ số, độ rộng thị trường, biểu đồ VN-Index, bản đồ ngành và watchlist.
- **Khám phá & lọc:** tìm theo mã/tên, sàn, ngành, thanh khoản, cổng rủi ro, vùng P/E hiện tại và điểm thành phần.
- **Hồ sơ mã:** giá điều chỉnh cùng MA20/50/200, 12 quý tài chính gần nhất, scorecard, facts và cờ rủi ro.
- **Phễu Graham:** danh sách `screen_graham(lens='gia_tri')` với `config_version`.

Watchlist mặc định đọc từ `config/portfolio.yml`; có thể nhập tạm danh sách khác ở thanh bên.

## Tốn bao nhiêu compute MotherDuck

Quota free của MotherDuck tính theo **giờ compute/tháng**, dùng chung với
pipeline. Dashboard giữ phần mình nhỏ bằng hai cách:

1. Lợi suất 4 khung được **tính sẵn** trong `mart_market_movement` (~1.400
   dòng); app chỉ `SELECT *`.
2. **Cache 12 giờ** (`CACHE_TTL_SECONDS`): mở trang bao nhiêu lần trong 12 giờ
   cũng chỉ truy vấn warehouse một lần. Nút "Tải lại dữ liệu ngay" cuối trang
   bỏ cache — chỉ bấm khi cần.

Nếu mart chưa có trên warehouse (vd. vừa merge, chưa tới lần `dbt build` kế
tiếp), app tự chạy SQL của model thay thế — chậm và tốn hơn một chút, tự hết
khi pipeline dựng xong bảng.

Kết nối MotherDuck mất ~35 giây (đo 05/12/2026 từ máy local, cả read-only lẫn
thường, mạng tới MotherDuck chỉ 0,1 giây — thời gian nằm ở bước bắt tay phía
MotherDuck). App giữ kết nối dùng chung nên chỉ lần tải đầu sau khi app khởi
động phải chờ.

## Chạy ở máy

```bash
python3.12 -m venv .venv-dash
.venv-dash/bin/pip install -r dashboard/requirements.txt
MOTHERDUCK_TOKEN=... .venv-dash/bin/streamlit run dashboard/app.py
```

`dashboard/requirements.txt` tách khỏi `requirements.txt` gốc (dbt, mcp…) để
app cài nhẹ.

## Deploy lên Streamlit Community Cloud (miễn phí)

Tên menu có thể đổi theo giao diện của MotherDuck/Streamlit.

1. **Token chỉ đọc.** MotherDuck → Settings → Access Tokens → tạo token loại
   *Read Scaling*. Không dùng token của pipeline (có quyền ghi/xoá): lộ token
   chỉ đọc thì người khác chỉ xem được dữ liệu thị trường vốn công khai.
2. **Tạo app.** Đăng nhập share.streamlit.io bằng GitHub → Create app →
   repo `taihuynh97/vn-stock-daily`, branch `main`, file `dashboard/app.py`.
3. **Advanced settings:** Python 3.12; Secrets:
   ```toml
   MOTHERDUCK_TOKEN = "<token read scaling>"
   ```
4. **Chỉ mình xem được.** Repo đang public, nên mặc định ai có link cũng mở
   được app. Vào Settings → Sharing của app, chọn chỉ những người được mời và
   thêm email của mình.
5. Mở link app trên điện thoại (có thể "Thêm vào màn hình chính" như một app).

App Community Cloud ngủ sau một thời gian không ai mở; lần mở kế tiếp app
khởi động lại (thêm vài chục giây) rồi kết nối warehouse.

## Lưu ý khi đọc

- Lợi suất ngắn hạn mô tả thị trường đã đi đâu, không dự báo giá 1–4 tuần tới.
- Qua phễu chưa phải là đáng mua: mã "Đọc tin trước" phải đọc tin, mã "Chờ BCTC
  kế tiếp" chưa định giá được.
- Đây là thông tin tham khảo, không phải khuyến nghị mua hay bán.
