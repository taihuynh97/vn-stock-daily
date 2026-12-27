# Playbook 1: Sử dụng phòng thử chiến lược

Trả lời câu hỏi: *cùng một số tiền, cách đầu tư nào cho kết quả tốt hơn sau chi phí, và kết quả đó có đáng tin không?*
Muốn đổi tham số, xem [Playbook 2](playbook-chien-luoc.md).

> Toàn bộ là vốn ảo. Công cụ không đặt lệnh thật, không dự báo giá và không khuyến nghị mua bán.

## 1. Công cụ đang so sánh những gì

Mỗi đợt có 16 tài khoản, mỗi tài khoản 100 triệu đồng, mở cùng lúc.

| Chiến lược | Ý tưởng | Được chấm so với |
|---|---|---|
| Cổ phiếu giá trị | Tối đa 10 mã rẻ, có lãi, trả cổ tức đều (phễu Graham) | ETF VN30 |
| Tăng trưởng chất lượng | Tối đa 10 mã ROE cao, lợi nhuận tăng, giá không quá đắt | ETF VN30 |
| Phân bổ cố định | 50% ETF, 20% vàng nhẫn, 30% tiết kiệm; cân lại mỗi tháng | Mua rồi để nguyên cùng tỷ trọng |
| Phân bổ thích ứng | Như trên, nhưng ETF tăng lên 70% hoặc giảm còn 30% theo thị trường | Phân bổ cố định |

12 tài khoản còn lại là đối chứng: tiền mặt, tiết kiệm ACB (1 tuần, 2 tuần, 3 tháng), vàng SJC, nhẫn PNJ, ETF VN30, quỹ VEOF, quỹ VFF
và ba sổ kỹ thuật để tách ảnh hưởng của tiền nhàn rỗi và việc cân lại.

Có hai loại đợt:

- **Liên tục**: chạy mãi, dùng để kết luận dài hạn.
- **Nhóm tuần**: mỗi tuần mở một nhóm mới, dừng sau 14 ngày. Dùng để xem kết quả có phụ thuộc ngày bắt đầu không.

## 2. Đưa vào chạy

**Trạng thái ngày 27/12/2026: chưa bật tự động được.** Còn hai việc:

1. Code chưa lên nhánh `main`. `main` vừa nhận PR #34, gộp vào sẽ xung đột ở `README.md` và `src/sources/http.py`.
   PR đó cũng đổi cách job giá ghi nhật ký ngày lễ, nên bước chốt phễu (`strategy_data market`) phải sửa theo.
2. Lịch GitHub đang trễ nhiều giờ. Trong 25 lượt `warehouse.yml` gần nhất, chỉ 7 lượt chạy trong đúng ngày của phiên.
   Phần mô phỏng chỉ chốt trong ngày, sau 15:00. Chạy trễ qua nửa đêm thì ngày đó không mở được đợt và không đặt lệnh.

Sau khi code đã lên `main`, trong lúc chưa xử lý xong lịch trễ, có thể kích hoạt tay. Lượt chạy tay không phải chờ lịch cron:

```bash
gh workflow run warehouse.yml          # sau 15:30 ngày giao dịch, chờ chạy xong
gh workflow run strategy-assets.yml    # sau 17:30 cùng ngày
gh run list --limit 5                  # xem kết quả
```

Hoặc vào GitHub → **Actions** → chọn workflow → **Run workflow**. Phải chạy đúng thứ tự trên.

Ba secret cần thiết (`MOTHERDUCK_TOKEN`, `TELEGRAM_BOT_TOKEN`, `TELEGRAM_CHAT_ID`) đã có sẵn trong repo.
Vì vậy ngay khi workflow chạy, Telegram sẽ nhận tin thật.

## 3. Mở dashboard

Trang đầy đủ, đọc MotherDuck (lần đầu tải khoảng 50 giây):

```bash
cd ~/thcoding/vn-stock-daily-dashboard
export MOTHERDUCK_TOKEN="$(grep '^MOTHERDUCK_TOKEN=' .env | cut -d= -f2- | tr -d "\"'")"
WAREHOUSE_DB=md:vn_market .venv-dash/bin/streamlit run dashboard/app.py --server.port 8501
```

Trang sổ thử trên máy, chỉ có 9 đối chứng:

```bash
cd ~/thcoding/vn-stock-daily-dashboard
WAREHOUSE_DB=data/strategy.duckdb .venv-dash/bin/streamlit run dashboard/app.py --server.port 8502
```

Muốn xem trên điện thoại, làm theo [hướng dẫn deploy](dashboard-streamlit.md).

## 4. Nhịp sử dụng

| Khi nào | Mất bao lâu | Làm gì |
|---|---|---|
| Hằng ngày | 1 phút | Đọc tin Telegram. Chỉ cần xử lý khi có dòng `Nguồn:` hoặc `chưa xác nhận`. |
| Cuối tuần | 10 phút | Mở nhóm tuần vừa qua D+7 hoặc D+14, đi theo mục 5. |
| Hằng tháng | 15 phút | Mở đợt Liên tục → **Đánh giá dài hạn**, xem còn thiếu bằng chứng gì. |
| Sau 3 tháng | 30 phút | Xem chiến lược nào thua đều hoặc sụt giảm quá sức chịu của bạn. Chưa kết luận chiến lược thắng. |
| Từ 12 tháng | 1 giờ | Lần đầu có thể có kết luận Đạt hoặc Không đạt. |
| Tháng 12 hằng năm | 10 phút | Bổ sung lịch nghỉ năm sau, xem [Playbook 2](playbook-chien-luoc.md#6-lịch-nghỉ-việc-bắt-buộc-mỗi-năm). |

## 5. Đọc kết quả D+7 và D+14

Vào **Thử chiến lược**, chọn đợt, chọn D+7 hoặc D+14, rồi đi theo thứ tự:

1. **Tín hiệu thị trường**: tích cực, trung tính hay tiêu cực. Kết quả tốt lúc thị trường tăng chưa nói lên điều gì khi thị trường giảm.
2. **Tiếp tục giữ**: xem cột *Lãi/lỗ*, rồi *Hơn chuẩn*, rồi *Sụt giảm*.
3. **Yêu cầu rút**: nếu rút đúng ngày đó thì thực nhận bao nhiêu và bao lâu tiền mới về đủ.
4. **Chi tiết sổ**: mua gì, vì sao, lãi lỗ đến từ tài sản nào.

| Bạn thấy | Nghĩa là |
|---|---|
| **Đạt** | Hơn chuẩn, sụt giảm không quá 10%, tiền về đủ trong 7 ngày. **Vẫn có thể đang lỗ**, chỉ là lỗ ít hơn chuẩn. |
| **Không đạt** | Vi phạm ít nhất một điều kiện. Lý do ghi ở chi tiết sổ. |
| **Chưa chốt** | Còn chờ giá, NAV hoặc tiền về. |
| Dấu — | Chưa biết. Không phải bằng 0. |
| `Đang chờ` | Có lệnh hoặc tiền đang trên đường về, là bình thường. |
| `Chưa xác nhận` | Thiếu nguồn giá. Bấm vào sổ để xem cảnh báo. |

Ba điểm dễ hiểu nhầm:

- **Phân bổ cố định luôn hòa chuẩn trong tháng đầu**, vì hai bên giống hệt nhau đến kỳ cân lại đầu tiên. Bảng ghi "Không đạt" kèm "Bằng chuẩn".
- **Cổ phiếu giá trị có thể gần như toàn tiền mặt** nếu ít mã qua phễu. So thêm với *ETF theo vốn giá trị* để biết phần hơn đến từ chọn mã hay từ việc ít đầu tư.
- **Vàng và quỹ mở lỗ ngay khi mua**: vàng vì chênh giá mua bán, quỹ vì phí bán 2% trong năm đầu.

## 6. Đọc Đánh giá dài hạn

| Kết luận | Bạn nên làm gì |
|---|---|
| **Chưa đủ bằng chứng** | Đọc các dòng "Còn thiếu". Tiếp tục chờ, không chọn chiến lược dựa trên phần này. |
| **Không đạt** | Đọc lý do. "Không bền khi phí gấp đôi" nghĩa là lợi thế quá mỏng, phí thật cao hơn chút là mất. |
| **Đạt tiêu chí thử** | Đáng xem xét nghiêm túc. Bốn chiến lược cùng được thử nên một bản đạt vẫn có thể do may. |

Nhập **mức sụt giảm bạn chịu được** và **hạn cần tiền** của chính bạn. Bộ lọc dùng ca xấu nhất đã thấy và không làm đổi kết luận.

## 7. Từ kết quả đến quyết định

Chỉ tính đến tiền thật khi trả lời "có" cho cả sáu câu:

- [ ] Đã có ít nhất 12 tháng và kết luận là *Đạt tiêu chí thử*?
- [ ] Đã trải qua cả giai đoạn thị trường tăng và giảm?
- [ ] Mức sụt giảm lớn nhất đã thấy, nhân đôi lên, bạn vẫn ngủ được?
- [ ] Hơn cả tiết kiệm 3 tháng, chứ không chỉ hơn ETF?
- [ ] Bạn hiểu lãi đến từ đâu khi mở phần đóng góp lãi/lỗ?
- [ ] Tiền này không cần dùng trong thời gian chiến lược cần để phục hồi?

Nếu vẫn chưa chắc, hãy bắt đầu bằng một phần nhỏ. Tự đọc tin và báo cáo của từng mã trước khi mua: phễu chỉ đọc số liệu, không đọc tin.

## 8. Lệnh hữu ích

Đặt trước nơi đọc dữ liệu: `export WAREHOUSE_DB=md:vn_market` (kho chung) hoặc `export WAREHOUSE_DB=data/strategy.duckdb` (máy).

| Việc | Lệnh |
|---|---|
| Kết luận dài hạn dạng chữ | `.venv/bin/python -m src.simulation evaluate` |
| Số dư 9 đối chứng | `.venv/bin/python -m src.simulation report` |
| Số dư một đợt | `.venv/bin/python -m src.simulation report --run-id "MÃ_ĐỢT"` |
| Độ mới của các nguồn | `.venv/bin/python -m src.strategy_data report` |

Mã đợt nằm ở dòng chữ xám dưới phần chọn mốc trên dashboard.

Bốn lệnh trên không tạo giao dịch. Với `md:vn_market`, không tự chạy `run`, `trials` hoặc `strategy_data market` trên máy:
chúng ghi vào sổ thật và mỗi ngày chỉ chốt được một lần.

## 9. Khi có sự cố

| Dấu hiệu | Nguyên nhân và cách xử lý |
|---|---|
| `Could not set lock on file` | Dashboard đang mở file đó. Tắt trang rồi chạy lại: `lsof -ti tcp:8502 -sTCP:LISTEN \| xargs kill` |
| `Port 8502 is not available` | Trang vẫn đang chạy. Mở link luôn, hoặc tắt bằng lệnh trên. |
| `Kho chưa có đủ bảng thị trường` | Đang đọc nhầm file trên máy. Đặt `WAREHOUSE_DB=md:vn_market`. |
| `Chưa mở đợt mới: Ngoài phiên giao dịch` | Cuối tuần hoặc ngày lễ, bình thường. |
| `Thiếu ảnh thị trường phiên ...` | `warehouse.yml` chưa chạy xong trong ngày. Chạy nó trước, rồi chạy `strategy-assets.yml`. |
| `Thiếu nguồn đúng hạn: ...` | Trang nguồn lỗi hoặc đổi cấu trúc. Các đợt đã mở vẫn được hạch toán ở lượt tối. |
| `Chốt thêm 0 sổ-ngày` | Hôm nay đã chốt, bình thường. |
| `Cấu hình đã đổi nhưng chưa tăng version` | Tăng `version`, xem [Playbook 2](playbook-chien-luoc.md#2-quy-trình-đổi-tham-số). |
| `Chưa có lịch nghỉ ...` | Bổ sung lịch nghỉ năm đó, xem [Playbook 2](playbook-chien-luoc.md#6-lịch-nghỉ-việc-bắt-buộc-mỗi-năm). |
| Sổ không cập nhật hơn một ngày | Xem tab Actions. Ngày bị lỡ được hạch toán bù, nhưng không đặt lệnh bù. |

## 10. Giới hạn cần nhớ

- Lệnh khớp ở giá mở cửa phiên sau cộng trượt giá. Thực tế có thể tệ hơn, nhất là với mã ít giao dịch.
- Tin tức chỉ có cho 5 mã trong danh mục theo dõi. Báo cáo tài chính có độ trễ. Chi tiết: [hạn chế nền tảng](han-che-nen-tang.md).
- Không có kết quả quá khứ. Kho không lưu giá vàng hai chiều, biểu lãi và rổ cổ phiếu của từng ngày trước khi chạy.
- 14 ngày là quá ngắn để kết luận. Hãy coi D+7 và D+14 là kiểm tra vận hành và chi phí.
