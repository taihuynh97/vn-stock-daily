# Playbook 2: Điều chỉnh chiến lược và tham số

Cách đọc kết quả nằm ở [Playbook 1](playbook-su-dung.md).

## 1. Ba điều cần biết trước

**Tất cả nằm trong ba file.** Không cần sửa code.

| File | Điều chỉnh |
|---|---|
| [`config/trials.yml`](../config/trials.yml) | Tỷ trọng, số mã, giới hạn rủi ro, chuẩn so sánh, tiêu chí đánh giá |
| [`config/graham_screen.yml`](../config/graham_screen.yml) | Điều kiện lọc cổ phiếu của hai phễu |
| [`config/simulation.yml`](../config/simulation.yml) | Vốn, phí, thuế, trượt giá, lịch nghỉ |

**Đổi luật là bắt đầu lại.** Đợt mới mở với luật mới, đồng hồ 12 tháng đếm lại từ đầu. Đợt cũ vẫn chạy tiếp với luật cũ, nên bạn so được hai bản.

**Đổi càng nhiều, kết quả càng kém tin cậy.** Thử 20 bộ tham số thì gần như chắc chắn có một bộ thắng nhờ may.
Nên đổi tối đa một lần mỗi quý, mỗi lần một ý tưởng, và ghi lý do *trước khi* xem kết quả.

## 2. Quy trình đổi tham số

1. Viết một câu giả thuyết. Ví dụ: "Giảm vàng còn 10% sẽ bớt lỗ do chênh giá mua bán."
2. Sửa **một** nhóm tham số trong file tương ứng.
3. **Tăng `version` ở đầu chính file đó**, ví dụ `'2026-12-27.3'` → `'2027-04-01.1'`.
4. Kiểm tra file:

   ```bash
   cd ~/thcoding/vn-stock-daily-dashboard
   .venv/bin/python -c "from src.simulation import trials; print('OK', trials.load_trial_rules()['version'])"
   ```

   Thấy `OK` kèm ba phiên bản là dùng được. Tỷ trọng lẻ hoặc ngoài khoảng cho phép sẽ báo lỗi ngay tại đây.
5. Chạy test: `.venv/bin/python -m pytest -q tests/test_trials.py tests/test_trial_signals.py tests/test_graham_screen.py`.
   Một số test ghi sẵn tỷ trọng mặc định (50/30/20 và 70/10/20). Nếu bạn cố ý đổi các số này thì chúng báo đỏ; sửa số kỳ vọng trong test theo.
6. Commit, ghi giả thuyết vào nội dung commit, đưa lên `main`.
7. Ở phiên đủ dữ liệu kế tiếp, dashboard có thêm một đợt **Liên tục** và một **Nhóm tuần** mang phiên bản mới.

> **Quên tăng version?** Hệ thống từ chối chạy và báo `Cấu hình đã đổi nhưng chưa tăng version`.
> Khi đó *không đợt nào* được chốt, kể cả đợt cũ, cho đến khi bạn sửa. Ngày lỡ được hạch toán bù nhưng không đặt lệnh bù.

Muốn quay lại luật cũ: trả tham số **và** `version` về đúng giá trị cũ. Đợt cũ chạy tiếp như chưa có gì xảy ra.
Hiện chưa có lệnh dừng một đợt. Mỗi phiên bản thêm sẽ thêm việc cho job hằng ngày.

## 3. Tỷ trọng và rủi ro: `config/trials.yml`

| Tham số | Hiện tại | Ý nghĩa | Khoảng cho phép |
|---|---:|---|---|
| `max_stocks` | 10 | Số mã tối đa của mỗi rổ cổ phiếu | 1 đến 10 |
| `stock_pct` | 10 | % vốn tối đa cho mỗi mã lúc phân bổ | 1 đến 10 |
| `neutral_pct` | 50 | % ETF khi trung tính. **Cũng là tỷ trọng của Phân bổ cố định.** | `bear` ≤ `neutral` ≤ `bull` |
| `bull_pct` | 70 | % ETF khi thị trường tích cực | `bull` + `gold` ≤ 100 |
| `bear_pct` | 30 | % ETF khi thị trường tiêu cực | từ 0 |
| `gold_pct` | 20 | % vàng nhẫn ở mọi trạng thái | từ 0 |
| `max_drawdown_pct` | 10 | Sụt giảm quá mức này là Không đạt | 0 đến 100 |
| `max_cash_days` | 7 | Số ngày tối đa để nhận đủ tiền | từ 0 |
| `min_turnover_vnd` | 1 tỷ | Giao dịch bình quân 20 phiên tối thiểu. Áp cho cả việc đo độ rộng và chọn mã. | trên 0 |
| `min_sessions` | 50 | Mã phải có đủ số phiên lịch sử | nên từ 50 |
| `min_breadth_count` | 100 | Số mã tối thiểu để đo độ rộng thị trường | trên 0 |
| `min_coverage_pct` | 90 | Độ phủ dữ liệu tối thiểu để đọc tín hiệu | 1 đến 100 |
| `weekly_days` | 14 | Số ngày chạy của mỗi nhóm tuần | từ 14 |

**Tiết kiệm không có tham số riêng.** Nó là phần còn lại: 100 − ETF − vàng.

**Tỷ trọng phải là số nguyên.** `52.5` sẽ bị từ chối.

**Tín hiệu thị trường** cần hai điều kiện cùng chiều: VN-Index so với trung bình 200 phiên, và quá nửa số mã nằm trên trung bình 50 phiên.
Ngược chiều nhau là trung tính. Các mốc 200, 50 và "quá nửa" nằm trong code.

`benchmarks` là chuẩn chấm điểm của từng chiến lược. Phải khai đủ cả bốn, mỗi chuẩn là một sổ khác có trong đợt.
Không nên chọn `VEOF` hoặc `VFF`: NAV luôn về chậm hơn giá cổ phiếu nên mốc D+7 và D+14 sẽ không chấm được.
Ví dụ muốn rổ giá trị phải thắng tiết kiệm thay vì ETF:

```yaml
benchmarks:
  gia_tri: ACB:3M
  tang_truong: E1VFVN30
  co_dinh: giu_ty_trong_goc
  thich_ung: co_dinh
```

## 4. Điều kiện lọc cổ phiếu: `config/graham_screen.yml`

File này dùng chung cho chiến lược, tab **Phễu Graham** và công cụ MCP. Sửa ở đây là đổi cả ba.
Các đợt thử đã mở vẫn lọc theo ngưỡng cũ của chúng.

| Phễu giá trị (`gia_tri`) | Hiện tại | Nới ra thì |
|---|---:|---|
| `min_market_cap_vnd` | 1.000 tỷ | Thêm công ty nhỏ, rủi ro cao hơn |
| `min_avg_turnover_20d_vnd` | 2 tỷ | Thêm mã khó mua bán |
| `pe_toi_da.max` | 15 | Chấp nhận giá đắt hơn so với lợi nhuận |
| `so_graham.max` | 22,5 | Chấp nhận P/E × P/B cao hơn |
| `co_tuc.min_years` | 5 | Thêm công ty trả cổ tức chưa đều |
| `thanh_toan.min` | 1,5 | Thêm công ty yếu hơn về khả năng trả nợ ngắn hạn |
| `bien_an_toan.max` | 10 | **Bước chặt nhất.** Nới lên là giảm biên an toàn |

| Phễu tăng trưởng (`tang_truong`) | Hiện tại |
|---|---:|
| `min_market_cap_vnd` / `min_avg_turnover_20d_vnd` | 2.000 tỷ / 3 tỷ |
| `roe_ben.min_roe` / `min_stability` | 15% / 0,6 |
| `tang_truong.min_earnings_cagr` / `min_revenue_cagr` | 10% / 5% |
| `deu_dan.min` | 0,6 (60% số quý tăng so với cùng kỳ) |
| `pe_tran.max` | 25 |

Lưu ý:

- Phần trăm ở file này viết dạng thập phân: 15% là `0.15`.
- `label` chỉ là chữ hiển thị. Đổi số thì sửa luôn chữ để khỏi đọc nhầm.
- Xóa nguyên một dòng trong `steps` là bỏ điều kiện đó. Nên giữ `vu_tru` và `co_lai`.
- Không tắt được cổng rủi ro. Mã cần đọc tin hoặc chờ báo cáo tài chính luôn bị loại khỏi mua mới.
- Phễu rỗng là kết quả hợp lệ: chiến lược giữ tiền mặt. Đừng nới ngưỡng chỉ để có mã mua.

## 5. Vốn và chi phí: `config/simulation.yml`

**Vốn** (`capital_vnd`) nên trong khoảng **80 đến 190 triệu**:

- Thấp hơn khoảng 70 triệu: 20% vốn không đủ mua một chỉ vàng (giá ngày 26/12/2026 là 13,05 triệu/chỉ), lệnh vàng bị từ chối.
- Từ 200 triệu: các sổ gửi toàn bộ vốn vào ACB online bị từ chối, vì kho chỉ thu biểu lãi bậc dưới 200 triệu. Có thể đổi `savings.product` thành `traditional_lck` (gửi tại quầy).
- Với 100 triệu, mỗi mã được 10 triệu. Lô tối thiểu 100 cổ phiếu nên **mã giá trên khoảng 99.000 đồng không mua được**.

**Phí và thuế** có giá trị mặc định trong code. Thêm mục tương ứng để ghi đè, chỉ cần khai dòng muốn đổi.
Đơn vị `bps`: 1 bps = 0,01%, nên 15 bps là 0,15%.

```yaml
equity:
  fee_bps: 10        # phí môi giới mỗi chiều, mặc định 15 = 0,15%
  slippage_bps: 10   # trượt giá bất lợi, mặc định 5 = 0,05%
```

| Tham số | Mặc định | Ý nghĩa |
|---|---:|---|
| `equity.fee_bps` | 15 | Phí mua và phí bán cổ phiếu, ETF. **Nên sửa theo công ty chứng khoán của bạn.** |
| `equity.slippage_bps` | 5 | Trượt giá so với giá mở cửa |
| `equity.volume_bps` | 100 | Mỗi lệnh chiếm tối đa 1% khối lượng phiên |
| `equity.sale_tax_bps` | 10 | Thuế bán 0,1% |
| `equity.dividend_tax_bps` | 500 | Thuế cổ tức 5% |
| `funds.tax_pct` | 0.1 | Thuế bán chứng chỉ quỹ, đơn vị **%** |
| `gold.sale_tax_bps` | 0 | Thuế bán vàng, hiện chưa thu |
| `savings.product` | `online_lck` | Gửi online hoặc tại quầy (`traditional_lck`) |

Phí quỹ mở, lãi tiết kiệm và chênh giá vàng lấy từ nguồn mỗi ngày, không khai ở đây.

Đổi file này không ảnh hưởng đợt `benchmarks-v1`: nó giữ luật lúc mở. Mỗi đợt chiến lược đã có sẵn 9 đối chứng theo luật mới.

## 6. Lịch nghỉ: việc bắt buộc mỗi năm

Khoảng tháng 12, khi HNX và VSDC công bố lịch năm sau, thêm một dòng vào `holidays` trong `config/simulation.yml`:

```yaml
holidays:
  2027: [...]
  2028: [01-01, ...]   # tháng-ngày, chỉ ngày thường; cuối tuần tự loại
```

**Không tăng version.** Đây là dữ kiện, không phải luật thử: các đợt đang chạy tự nhận lịch mới và không phải đếm lại.
Nếu lịch thay đổi giữa năm cũng sửa tại đây. Ngày đã chốt giữ nguyên.

Thiếu lịch năm mới thì toàn bộ mô phỏng dừng từ ngày 1/1. Nên thêm trước Tết Dương lịch vài ngày để ngày tiền về T+2 tính đúng.

## 7. Tiêu chí đánh giá dài hạn: mục `evaluation` trong `trials.yml`

| Tham số | Hiện tại | Ý nghĩa |
|---|---:|---|
| `train_months` | 3 | Số tháng quan sát trước mỗi quyết định |
| `validation_months` | 6 | Số tháng kiểm chứng cuốn chiếu |
| `holdout_months` | 3 | Đoạn cuối giữ riêng |
| `min_regimes` | 2 | Số trạng thái thị trường phải gặp, tối đa 3 |
| `min_starts` | 3 | Số nhóm tuần không chồng lấn tối thiểu |
| `min_coverage_pct` | 90 | % ngày có giá đồng bộ |

Tổng ba mốc tháng là thời gian sớm nhất có kết luận. Rút ngắn để có kết quả nhanh hơn chỉ làm kết luận yếu đi. **Khuyến nghị giữ nguyên.**

## 8. Công thức mẫu

Mỗi mẫu là giả thuyết để thử, không phải khuyến nghị phân bổ. Sửa trong `config/trials.yml` và nhớ tăng `version`.

| Mục tiêu | `bear` / `neutral` / `bull` | `gold` | `max_drawdown_pct` | Tiết kiệm khi trung tính |
|---|---|---:|---:|---:|
| Mặc định | 30 / 50 / 70 | 20 | 10 | 30% |
| Thận trọng | 10 / 30 / 50 | 10 | 5 | 60% |
| Tăng trưởng | 50 / 70 / 90 | 10 | 20 | 20% |
| Không vàng | 30 / 50 / 70 | 0 | 10 | 50% |

- **Cổ phiếu phân tán hơn, ít vốn hơn:** `max_stocks: 10`, `stock_pct: 5`. Rổ dùng tối đa 50% vốn và mã giá trên khoảng 49.000 đồng không mua được lô nào.
- **Phễu giá trị ra quá ít mã:** thử một thay đổi duy nhất, `bien_an_toan.max` từ 10 lên 12. Không nới nhiều bước cùng lúc.

## 9. Phải sửa code mới đổi được

- Thêm hoặc bỏ hẳn một chiến lược.
- Thêm ngân hàng, quỹ, ETF hoặc loại vàng khác.
- Kỳ xem xét khác một tháng, kỳ hạn tiền gửi khác một tháng trong hai chiến lược phân bổ.
- Đổi công thức tín hiệu thị trường hoặc thêm cắt lỗ.
- Mốc chấm khác D+7 và D+14; mức nhân trong phép thử phí gấp đôi.

## 10. Kiểm tra trước khi đưa lên `main`

- [ ] Chỉ đổi một ý tưởng, đã viết giả thuyết.
- [ ] Đã tăng `version` ở đúng file vừa sửa (trừ khi chỉ sửa lịch nghỉ).
- [ ] Tỷ trọng là số nguyên; `bull_pct + gold_pct` không quá 100.
- [ ] Lệnh kiểm tra in ra `OK`, test đã chạy.
- [ ] Chấp nhận 12 tháng đếm lại từ đầu cho phiên bản này.
