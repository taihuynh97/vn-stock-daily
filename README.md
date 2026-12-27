# vn-stock-daily

Pipeline dữ liệu chứng khoán Việt Nam: mỗi ngày sau giờ đóng cửa kéo dữ liệu **toàn thị trường** (giá, chỉ số, tỷ số, sự kiện DN, BCTC, hồ sơ DN) vào warehouse trên **MotherDuck**, biến đổi bằng **dbt**, phục vụ phân tích qua SQL và MCP server.

> Luồng bản tin AI (`main.py` gọi Claude API tóm tắt, gửi Telegram) đã gỡ ngày 21/10/2026 — xem lịch sử git nếu cần khôi phục.

> ⚠️ **Miễn trừ trách nhiệm:** đây là công cụ tổng hợp thông tin và phát tín hiệu để tham khảo, **không phải lời khuyên đầu tư**. Mọi quyết định mua/bán là của bạn. Dữ liệu là cuối phiên/có độ trễ, không dùng cho giao dịch trong ngày.

## Kiến trúc

Ingestion ghi vào một warehouse trên MotherDuck, các consumer đọc từ đó:

```
INGESTION (Python)                WAREHOUSE            CONSUMERS
build_warehouse.py --mode         raw_* (immutable)    ├─ MCP server (hội thoại)
  daily   → giá EOD + chỉ số        ↓ dbt              ├─ alert_events.py (cảnh báo sự kiện DN, Telegram)
  weekly  → tỷ số                 stg_* → int_*        ├─ dashboard/ (Streamlit, xem trên điện thoại)
                                                       └─ SQL ad-hoc
  trickle → sự kiện DN + BCTC quý    ↓
            + hồ sơ mã mới
  monthly → hồ sơ DN + sở hữu
                                  mart_* ← nơi mọi phân tích query vào
```

- `transforms/` — dbt project (staging → intermediate → marts)
- `src/scoring.py` + `config/scoring_profiles.yml` — bộ chấm điểm, đổi "gu" đầu tư ở đây
- `mcp_server/` — 13 tool read-only cho luồng hội thoại
- `dashboard/` — dashboard Streamlit chuyển động thị trường (ngành → nhóm → mã), đọc `mart_market_movement`; deploy: `docs/dashboard-streamlit.md`

### Bật/tắt luồng hội thoại

Xoá khai báo trong `.mcp.json` là tắt hoàn toàn MCP server. Warehouse, dbt và
cảnh báo sự kiện không bị ảnh hưởng.

### Chạy screener bằng dòng lệnh

```bash
export WAREHOUSE_DB=md:vn_market
python -c "
from src import warehouse, scoring
con = warehouse.get_conn()
print(scoring.screen(con, 'bluechip_dividend', limit=20).to_string())
"
```

## Cấu hình

- `config/portfolio.yml` — các mã theo dõi (dùng cho tin tức và cảnh báo sự kiện DN).
- `config/warehouse.yml` — sàn, chỉ số, kích thước lô bảng giá.
- `config/scoring_profiles.yml`, `config/graham_screen.yml` — bộ chấm điểm và ngưỡng sàng lọc.

## Chạy thử ở máy (WSL)

```bash
pip install -r requirements.txt
export WAREHOUSE_DB=data/warehouse.duckdb   # hoặc md:vn_market + motherduck_token
python build_warehouse.py --mode daily
cd transforms && dbt build --profiles-dir .
```

## Phòng thử chiến lược — thu dữ liệu và đầu tư ảo

**Bắt đầu tại đây:** [Playbook sử dụng](docs/playbook-su-dung.md) · [Playbook điều chỉnh chiến lược](docs/playbook-chien-luoc.md). Phần dưới là chi tiết kỹ thuật.

```bash
export WAREHOUSE_DB=data/warehouse.duckdb
python -m src.strategy_data assets  # Không cần dbt, chạy được cả cuối tuần
python -m src.strategy_data market  # Sau job daily + dbt thành công trong phiên
python -m src.strategy_data report  # Độ phủ, lần nạp gần nhất và dung lượng
```

| Nguồn | Dữ liệu lưu | Phạm vi sử dụng |
|---|---|---|
| [PNJ](https://www.pnj.com.vn/site/gia-vang) | `raw_gold_quotes`: vàng miếng SJC, nhẫn trơn PNJ 999.9 tại TP.HCM, đồng/chỉ. `bid` là cửa hàng mua, `ask` là cửa hàng bán. | Từ khi thu thập, không xác nhận còn hàng. |
| [ACB](https://acb.com.vn/lai-suat-tien-gui) | `raw_deposit_rates`: VND không kỳ hạn, 1–2 tuần, 1 và 3 tháng lãi cuối kỳ; online lấy bậc dưới 200 triệu đồng. Lãi và phí lưu theo điểm phần trăm, 4 nghĩa là 4%. | Biểu quan sát từng ngày, không suy ngược lãi quá khứ; chưa tính ưu đãi riêng. |
| [VFF](https://vinacapital.com/vi/investment-solutions/onshore-funds/vff/) và [VEOF](https://vinacapital.com/vi/investment-solutions/onshore-funds/veof/) | `raw_fund_nav`: lịch sử đồng/CCQ đối chiếu NAV mới nhất; `raw_fund_terms`: mức tối thiểu, tần suất, phí và bậc phí bán. | Ngày NAV khác ngày biết giá. Hạn chốt và lịch trả tiền mô phỏng theo bản cáo bạch, không theo từng đại lý. |
| Vietcap | `raw_etf_prices`: E1VFVN30, `board` là OHLCV phiên, `chart_adjusted` là lịch sử một năm gần nhất. | Không dùng giá đã điều chỉnh để giả lập khớp lệnh. |

Mỗi bản có `first_seen_at` (thời điểm kho quan sát, không phải ngày công bố).
Nguồn đính chính tạo bản mới. Dùng bản mới nhất **đã biết tại thời điểm xét**.
Giá vàng cũ hơn 1 ngày lịch, ETF hơn 3 ngày, NAV VEOF hơn 5 ngày hoặc VFF hơn
7 ngày làm job báo lỗi; kỳ nghỉ dài có thể cần kiểm tra. Các nguồn độc lập vẫn nạp.
Xem `etl_load_log` với `job_name='strategy_data'` trước khi dùng kết quả.

Cuối phiên, `strategy_sessions` giữ cấu hình, chỉ số và giờ chốt;
`strategy_inputs` giữ dữ liệu theo mã, `strategy_screens` giữ các bước và thứ tự
mã của cả hai phễu. Không thay ảnh đã chốt khi chạy lại. Không có ảnh giả lập
cho ngày trước khi vận hành. Các nguồn công khai không bảo đảm API ổn định
hay quyền phân phối lại dữ liệu.

### Sổ đối chứng cuối ngày (Phase 2)

Chạy sau khi nạp dữ liệu, **cùng `WAREHOUSE_DB`**. Không dùng AI, không gửi lệnh thật.
Mỗi đối chứng có **100 triệu đồng riêng**: tiền mặt không lãi, ACB online
1 tuần / 2 tuần / 3 tháng, ETF E1VFVN30, vàng miếng SJC, nhẫn PNJ, VEOF và VFF.
Đây là 9 phương án độc lập, không cộng thành danh mục 900 triệu.

```bash
python -m src.simulation run                         # chốt benchmarks-v1, chạy mỗi ngày
python -m src.simulation report                      # chỉ đọc lần chốt mới nhất
python -m src.simulation exit --target thu-rut-01    # tạo bản sao ở mốc vừa chốt
python -m src.simulation run --run-id thu-rut-01     # các ngày sau, đến khi tiền về
```

- `run` chốt **một lần/ngày giờ Việt Nam**, cho ngày vừa đóng: từ 15:15 hôm nay đến trước 15:15 hôm sau đều là chốt cho hôm nay. Chạy lại không sửa ngày cũ. Bỏ lỡ ngày thì xử lý tuần tự theo thông tin đã biết đến cuối từng ngày; không tạo lịch sử trước ngày mở sổ. Đổi [cấu hình](config/simulation.yml) cần tăng `version` và chọn `--run-id` mới. Riêng lịch nghỉ thì không: đợt đang chạy tự nhận các ngày chưa chốt. Nguồn lịch: [VSDC 2026](https://vsdc.vn/vi/ad/189388) (bổ sung [2/1](https://vsdc.vn/vi/ad/190545), [24/11](https://vsdc.vn/en/ad/202680)) và [HNX 2027](https://hnx.vn/vi-vn/chi-tiet-lich-nghi-gd-60024060.html?_page=1); cần thêm năm mới trước ngày 1/1.
- Xem `sim_runs` (luật đã chốt), `sim_decisions`, `sim_orders`, `sim_ledger` và `sim_daily`. `cash` gồm cả tiền giữ chỗ; chỉ `available` được chi. `total` gồm cả tiền chờ về, vị thế và lãi tích lũy. `exit_value` là ước tính sau chi phí ở giá đã biết, **không phải số tiền rút ngay**. Bản sao giữ các cam kết đã đặt, bán khi đủ điều kiện và theo dõi đến khi nhận tiền, không đụng vào sổ gốc.
- `pending`: còn lệnh, quyền hoặc tiền chờ. `unconfirmed`: xem `warnings` và ngày giá trong `positions`; không lấy giá cũ để khớp. Lãi/lỗ bỏ trống khi thiếu xác nhận hoặc chưa khớp mua. Lệnh mua bị từ chối được thử lại ở lần chốt tiếp theo, không ghi đè lịch sử. Chưa xếp hạng chiến lược.

**Giả định mô phỏng**, không phải báo giá giao dịch:

| Kênh | Cách ghi sổ |
|---|---|
| Cổ phiếu và ETF | Mở cửa phiên sau, trượt bất lợi 0,05% rồi làm tròn bước giá, lô 100, tối đa 1% khối lượng phiên mỗi lô đầu tư, không khớp lô lẻ hay khóa biên bất lợi. Phí 0,15% mỗi chiều; [thuế bán](https://xaydungchinhsach.chinhphu.vn/thue-thu-nhap-ca-nhan-doi-voi-thu-nhap-tu-chuyen-nhuong-chung-khoan-119260703164200344.htm) 0,1%, [thuế cổ tức](https://xaydungchinhsach.chinhphu.vn/thue-thu-nhap-ca-nhan-doi-voi-thu-nhap-tu-dau-tu-von-119260703163452843.htm) 5%. [T+2 buổi chiều](https://vsd.vn/vi/ad/152750) nên bán ở phiên sáng kế tiếp. Cổ phiếu riêng cần ảnh `market`; ETF dùng `board`. Quyền chưa đối soát làm dừng giao dịch. |
| Tiết kiệm | [ACB online](https://acb.com.vn/gui-tiet-kiem/tien-gui-online-ca-nhan), ngày thực/365, tái tục cả gốc lãi theo biểu mới. Giả định giao dịch cả cuối tuần, rút sớm báo trước một ngày, dưới 7 ngày không lãi, sau đó theo lãi không kỳ hạn. Thiếu biểu tái tục thì bảo lưu gốc lãi, không cộng lãi trong lúc chờ. |
| Vàng | Bội số một chỉ [SJC](https://sjc.com.vn/san-pham-dich-vu/vang-mieng-sjc/vang-mieng-1-chi) hoặc [nhẫn PNJ](https://www.pnj.com.vn/site/san-pham/nhan-tron-1-chi-vang-24k-pnj-0000y000297.html). Mua theo giá cửa hàng bán, định giá và bán theo giá cửa hàng mua. Chỉ khớp báo giá mới trong ngày sau quyết định; giả định có hàng, không phí gia công, [chưa tính thuế chuyển nhượng vàng miếng](https://media.chinhphu.vn/chua-thu-thue-chuyen-nhuong-vang-mieng-tu-ngay-1-7-2026-102260630112726952.htm). |
| Quỹ mở | [VEOF](https://vinacapital.com/wp-content/uploads/2026/12/20261214_VEOF-BCB-sua-doi-bo-sung-12.2026.pdf) ngày làm việc, [VFF](https://vinacapital.com/wp-content/uploads/2026/12/20261214_VFF-BCB-sua-doi-bo-sung-12.2026.pdf) thứ Ba/Năm. Chọn kỳ kịp hạn trước 14:40 ngày làm việc liền trước; đợi đúng NAV ngày lịch trước kỳ. Trừ phí theo tuổi lô, [thuế cá nhân cư trú](https://congbaocdn.chinhphu.vn/180507251028987904/2026/7/16/469959-1784171413_v1_1784174315_signed.pdf), không trừ lại phí quản lý trong NAV. Giả định phân bổ đủ, tiền bán về T+5 ngày làm việc. |

### Thử chiến lược theo nhóm (Phase 3)

```bash
python -m src.simulation trials                    # sau market + assets
python -m src.simulation report --run-id "$ID"     # dùng mã đợt in ra bởi trials
```

Mỗi đợt có **16 sổ cùng giờ, cùng vốn**: 9 đối chứng ở trên, 4 chiến lược và
3 sổ để so riêng tác động của tiền nhàn rỗi và tái cân bằng. Đợt `:long` chạy
liên tục. Mỗi tuần ISO mở thêm một đợt ở phiên đủ dữ liệu đầu tiên, chốt đến
D+14 ngày lịch. Các đợt tuần có thể chồng lấn, không phải mẫu độc lập.

| Chiến lược | Luật tại kỳ xem xét | So sánh |
|---|---|---|
| `gia_tri`, `tang_truong` | Mỗi tháng lấy tối đa 10 mã theo thứ tự [phễu Graham](config/graham_screen.yml), mỗi mã tối đa 10% khi phân bổ. Chỉ mua khi `risk_gate=qua` và có đủ dữ liệu; không chia lại phần tiền dư. | ETF toàn vốn và `etf_gia_tri` / `etf_tang_truong` có cùng tỷ lệ vốn **mục tiêu**; tỷ lệ khớp thực tế có thể khác do lô và thanh khoản. |
| `co_dinh` | 50% ETF, 30% ACB một tháng, 20% nhẫn PNJ; xem xét lúc đáo hạn. | `giu_ty_trong_goc` chỉ tái tục tiền gửi, không cân lại. |
| `thich_ung` | Cùng lịch và vàng 20%. ETF 70% nếu VN-Index trên MA200 và hơn nửa số mã trên MA50; 30% nếu cả hai thấp hơn ngưỡng, còn lại 50%. Phần còn lại gửi ACB. | `co_dinh`, để tách tác động đổi tỷ trọng. |

Độ rộng lấy HOSE/HNX có từ 50 phiên và giao dịch bình quân 20 phiên từ 1 tỷ đồng/phiên.
Cần ít nhất 100 mã đo được và độ phủ từ 90%. Thiếu tín hiệu thì giữ mục tiêu
cũ, hoãn xét lại; không diễn giải thành thị trường giảm. Phễu hợp lệ nhưng
rỗng thì không giao dịch kỳ đó. Cờ mới ở cổ phiếu đã nắm giữ được ghi hằng
ngày, không tự bán ngoài kỳ. Không rút tiền gửi sớm hoặc ứng tiền bán.

`trials` chỉ mở đợt khi có đủ hai phễu, tín hiệu và nguồn đối chứng. Chạy trễ qua
đêm vẫn ra quyết định như đúng giờ, miễn là **trước 09:00 của phiên kế tiếp**. Sau
mốc đó chỉ hạch toán, không đặt lệnh bù vì giá mở cửa đã biết. Chưa có ảnh phiên
thì đợi, không khóa ngày. Xem `sim_trial_days` (ảnh tín hiệu, kết quả lọc
và nguồn), `sim_decisions` (lý do), `sim_reviews` (mục tiêu %, tỷ trọng thực tế
theo điểm cơ bản, cờ và ngày xét lại). Thay [luật thử](config/trials.yml),
phễu hoặc chi phí phải tăng phiên bản tương ứng. Sổ cũ giữ nguyên luật đã lưu.

### Đọc kết quả (Phase 4)

Mở **Thử chiến lược** trong [dashboard](docs/dashboard-streamlit.md). Chọn đợt
và mốc D+7 hoặc D+14 để xem **Tiếp tục giữ** và **Yêu cầu rút**. Lần chốt tự
tạo bản sao đúng mốc và theo dõi từng sổ đến khi về đủ tiền, kể cả sau khi
nhóm tuần đã dừng. Không dùng giá ước tính để thay số tiền thực nhận.

Luật thử hiện tại so hai rổ cổ phiếu với ETF, cố định với mua và giữ cùng
tỷ trọng ban đầu, thích ứng với cố định. Đạt kỳ nếu lãi/lỗ khi giữ cao hơn
chuẩn, sụt giảm tối đa không quá 10% và nhận đủ tiền trong 7 ngày lịch sau yêu
cầu rút. Đây là giới hạn thử nghiệm, không phải khuyến nghị. Sổ chưa xác nhận
hoặc chưa đủ bằng chứng không được coi là thắng.

`python -m src.simulation trials --notify` bật Telegram. Workflow tự bật nếu
đã có cả hai secret Telegram; chạy không có cờ này chỉ ghi sổ. Gửi cảnh báo
nguồn, thay đổi và tổng kết tuần, không gửi lại tin đã ghi thành công.

### Đánh giá dài hạn (Phase 5)

```bash
python -m src.simulation evaluate                   # đợt dài hạn mới nhất, chỉ đọc
```

Trong dashboard, chọn một đợt **Liên tục** rồi mở **Đánh giá dài hạn**. Mỗi kỳ
1/3/6/12 tháng nối tiếp nhau, không chồng lấn. Khi mở đợt `:long`, `trials`
tự chạy thêm hai bản song song: `:cost2` (gấp đôi phí, thuế, trượt giá và chênh
vàng) và `:delay1` (bỏ phiên hợp lệ đầu tiên). Không mở bù cho đợt cũ.

Các ngưỡng nằm ở `evaluation` trong [luật thử](config/trials.yml) và bị khóa khi mở đợt:

| Bước | Điều kiện đạt |
|---|---|
| Quan sát 3 tháng, kiểm chứng 6 tháng | Quyết định mỗi tháng chỉ dùng 3 tháng trước đó. Phải được chọn ở hơn nửa số tháng, và vượt chuẩn ở hơn nửa các tháng được chọn. |
| Đoạn cuối 3 tháng | Một quyết định khóa trước cả đoạn; vượt chuẩn ở hơn nửa số tháng. |
| Độ nhạy | Vẫn vượt chuẩn ở hơn nửa số tháng khi phí gấp đôi và khi khớp trễ. Trung vị các đợt tuần không chồng lấn không được thua chuẩn tại D+7 và D+14. |
| Rủi ro và tiền về | Sụt giảm không quá 10%; trung vị thời gian nhận đủ tiền không quá 7 ngày. |
| Bằng chứng | Gặp ít nhất 2 trạng thái thị trường, 3 ngày mở độc lập, 90% ngày có giá đồng bộ. |

Thiếu bằng chứng thì ghi `chưa đủ`, kèm lý do. Sớm nhất sau 12 tháng mới có thể kết luận.
Không có kết quả quá khứ giả lập: kho không lưu giá vàng hai chiều, biểu lãi và rổ
đủ điều kiện tại từng ngày trước khi vận hành. Đạt tiêu chí thử không bảo đảm lợi nhuận.

## Lập lịch bằng GitHub Actions

| Workflow | Lịch (giờ VN) | Việc |
|---|---|---|
| `warehouse.yml` | 15:30 và 20:30 T2–T6 | giá EOD + chỉ số + tỷ giá, tự lấp phiên lỡ trong 5 phiên gần nhất, dbt build; báo fail khi còn phiên thiếu giá; sau dbt chốt hai phễu |
| `strategy-assets.yml` | ngay sau `warehouse.yml`, và 17:37 hằng ngày | thu vàng, tiết kiệm, quỹ, ETF; chốt đối chứng và chạy `trials`. Lượt 17:37 dành cho cuối tuần và dự phòng, không ghi lại ngày đã chốt. |
| `warehouse-trickle.yml` | 06:07, 11:07, 19:07 | sự kiện DN, BCTC quý, hồ sơ mã mới (nạp rải) |
| `warehouse-weekly.yml` | 15:30 T7 | tỷ số tài chính, dbt build |
| `warehouse-monthly.yml` | 16:00 ngày 1 | hồ sơ DN, sở hữu, BCTC năm |
| `event-alerts.yml` | 16:00 T2–T6 | cảnh báo sự kiện DN cho danh mục |
| `keepalive.yml` | 09:17 ngày 1 và 15 | bật lại các workflow theo lịch — repo public bị GitHub tự tắt lịch sau 60 ngày không commit |

Cần khai báo secrets trong repo (Settings → Secrets and variables → Actions):

| Secret | Lấy ở đâu |
|---|---|
| `MOTHERDUCK_TOKEN` | app.motherduck.com → Settings → Access tokens |
| `TELEGRAM_BOT_TOKEN` | nhắn **@BotFather** → `/newbot` |
| `TELEGRAM_CHAT_ID` | nhắn cho bot 1 tin, rồi mở `https://api.telegram.org/bot<token>/getUpdates` lấy `chat.id` |

Bấm **Run workflow** ở tab Actions để chạy tay kiểm tra trước khi để chạy tự động.

## Những điểm cần biết

- **Nguồn dữ liệu:** giá, chỉ số, BCTC, sự kiện, tin, hồ sơ doanh nghiệp lấy thẳng từ API công khai của web Vietcap (`trading.vietcap.com.vn`, `iq.vietcap.com.vn`), tỷ giá từ API xuất Excel của Vietcombank; không cần API key. Mọi lời gọi nằm trong `src/sources/` (một HTTP client dùng chung, có timeout và thử lại). Job **không** scrape báo cáo phân tích có bản quyền của các CTCK.
- **Bỏ vnstock (11/2026):** vnstocks.com ngừng phát hành vnstock 4.x từ 10/11/2026 (HTTP 410), làm mọi workflow hỏng ở bước cài đặt. Nguồn đổi schema thì sửa ở `src/sources/`; `pytest -m network` gọi nguồn thật để phát hiện sớm.
- **Chi phí:** không gọi API trả phí nào. GitHub Actions: repo private có 2.000 phút/tháng (gói Free) — các job trên cần ~2.000–2.200 phút/tháng; repo public thì không giới hạn.
- **Cron GHA** chạy theo UTC và đôi khi trễ vài phút lúc cao điểm — không sao với job cuối phiên.
- **Hạn chế nền tảng của phân tích** (tin tức chỉ 5 mã, BCTC gốc 8 quý/8 năm, tỷ số trễ, không có vĩ mô ngoài tỷ giá, một nguồn VCI...): xem `docs/han-che-nen-tang.md`.
- **Giá:** `fct_price_daily.close` là giá khớp thật, `adj_close` là giá đã điều chỉnh chia/thưởng/cổ tức. Từ 07/06 đến khi merge mảng Q, giá đóng cửa hằng ngày bị lấy nhầm giá tham chiếu — sau merge chạy một lần `python scripts/repair_price_history.py --db md:vn_market --apply` (~80 phút). Chi tiết: `docs/Q-ket-qua-va-no-ky-thuat.md`.
- **Sàng lọc:** tool MCP `screen_graham` với ngưỡng trong `config/graham_screen.yml` (có `version`); `get_risk_flags` là cổng biến cố bắt buộc trước khi định giá.
