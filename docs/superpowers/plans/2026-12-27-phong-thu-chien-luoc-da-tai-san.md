# Phòng thử chiến lược đa tài sản Việt Nam — nghiên cứu và kế hoạch triển khai

**Trạng thái:** đề xuất, chưa chạy mô phỏng. Phạm vi: nhà đầu tư cá nhân, VND, cuối ngày, vốn ảo, không vay, không ứng trước, không đặt lệnh thật. Không cần LLM, MCP hay mở Streamlit để hệ thống chạy.

**Câu hỏi sản phẩm:** Nếu cùng có một khoản tiền vào cùng ngày, tự chọn cổ phiếu, theo thị trường, mua quỹ, mua vàng, gửi ngân hàng hay phối hợp các kênh mang lại kết quả nào sau chi phí? Phần chênh lệch đến từ chọn tài sản, thời điểm, hay đơn giản là chịu rủi ro cao hơn? Khi cần tiền, bao giờ tiền về?

## 1. Đã có gì, nên tự xây gì?

Khảo sát tài liệu công khai, chưa kiểm định mã nguồn hay hiệu quả đầu tư của bên thứ ba.

| Công cụ | Điều đáng dùng | Quyết định |
|---|---|---|
| [FireAnt Quant AI Studio](https://help.fireant.vn/fireant-web/quant/khai-niem/) | Tín hiệu cuối phiên, mô phỏng phiên sau, T+2, giới hạn giá, kiểm tra nhìn trước, rổ theo thời điểm cho một số tập mã | Đối chiếu phần cổ phiếu. Lãi suất dùng để tính chỉ số rủi ro không thay thế một sổ tiền gửi. |
| [DNSE – Kiểm thử chiến thuật](https://hdsd.dnse.com.vn/san-pham-dich-vu/kiem-thu-chien-thuat) | Tạo quy tắc, chạy lịch sử, lưu, triển khai, theo dõi tín hiệu | Học cách phân biệt bản đang thử và bản đang chạy. |
| [VNSignal](https://vnsignal.vn/dau-tu) | So vàng, cổ phiếu, quỹ, ngoại tệ và tiết kiệm cùng kỳ | Học cách trình bày. Trang nêu rõ tiết kiệm quy đổi từ lãi suất 12 tháng hiện tại, chưa tính rút trước hạn. Không dùng cách đó để chấm tiền thật có thể rút. |
| [QuantConnect LEAN](https://www.quantconnect.com/docs/v2/cloud-platform/live-trading/brokerages/quantconnect-paper-trading) | Dữ liệu mới, tiền giả, mô phỏng khớp lệnh | Học cách tách chiến lược khỏi khớp lệnh. Danh mục hỗ trợ mặc định không giải quyết các sản phẩm VN cần ở đây. |
| [vnstratlab 0.1.0](https://pypi.org/project/vnstratlab/0.1.0/) và [vn-backtest](https://pypi.org/project/vn-backtest/) | Thư viện Python cho chiến lược và mô phỏng cổ phiếu VN | Bản 0.1.0 của vnstratlab vẫn để sổ ảo và lịch chạy trên lộ trình. Thử đối chiếu vn-backtest trên một tập giao dịch tính tay trước khi quyết định dùng cho cổ phiếu. Không giao sổ cái đa tài sản cho thư viện chỉ xử lý cổ phiếu. |

**Quyết định:** giữ Python + MotherDuck + dbt + GitHub Actions + Streamlit. Tự quản lý sổ tiền, quy tắc từng sản phẩm và đánh giá. Không xây lại công cụ vẽ biểu đồ kỹ thuật, nền tảng giao dịch trong ngày hay trình sinh chiến lược bằng AI.

## 2. Lần đầu mở dashboard sẽ thấy gì?

Thêm tab **Thử chiến lược** vào `dashboard/app.py`, đặt ba câu hỏi theo thứ tự:

1. **Hôm nay có gì thay đổi?** Xu hướng VN-Index, tỷ lệ cổ phiếu trên MA50, số mã đủ dữ liệu, ngày giá, kỳ BCTC, ngày NAV và ngày lãi suất. Hiện cả điều kiện đã khớp và chưa khớp, tỷ trọng cũ → mục tiêu → thực tế, lần xem xét kế tiếp. Không đổi cũng có lý do.
2. **Cùng vốn, tôi hơn gì so với không làm gì?** Chọn ngày bắt đầu, 7/14 ngày, 1/3/6/12 tháng hoặc từ đầu. Mỗi hàng: vốn, lãi/lỗ ròng VND và %, chênh so với chuẩn, mức giảm sâu nhất từ đỉnh, chi phí, tiền khả dụng, ước tính nếu thoát, ngày tiền về, trạng thái dữ liệu. Tách chạy thật bằng vốn ảo khỏi chạy lại lịch sử.
3. **Vì sao hơn/kém?** Bấm một hàng xem phần đóng góp của từng khoản, tiền nhàn rỗi, lãi tiền gửi, cổ tức, chi phí, giao dịch không khớp và điều kiện kích hoạt. So cặp chỉ khác một quy tắc. Cho phép kết luận “chưa phân biệt được”.

Ví dụ diễn giải từ mẫu cố định, không phải dữ liệu hôm nay: “Chỉ số trên MA200 nhưng chưa tới một nửa số mã đủ thanh khoản nằm trên MA50. Danh mục thích ứng vẫn giữ tỷ trọng trung tính. Chưa phát lệnh vì chưa tới ngày xem xét.” Không suy diễn nguyên nhân kinh tế từ biến động giá.

## 3. Thí nghiệm đầu tiên

Các số dưới đây là **tham số thử nghiệm**, không phải tỷ trọng khuyến nghị hay kết quả tối ưu. Chốt trước ngày chạy, lưu phiên bản cùng dữ liệu. Mặc định thử với 100 triệu VND mỗi sổ độc lập, không nạp thêm. Cho phép cấu hình lại vốn bằng một đợt mới. Tiền dư để tiền mặt, không tự giả định hưởng lãi.

### Đối chứng có thể thực hiện

- Tiền mặt; tiền gửi VND 1 tuần tự tái tục; sổ riêng 2 tuần; sổ riêng 3 tháng. Lãi khóa lúc mở, chỉ cập nhật khi tái tục. Chọn chuẩn tiền gửi phù hợp với thời hạn trước khi chạy.
- Mua và giữ một ETF VN30, ví dụ [E1VFVN30](https://dautu.dragoncapital.com.vn/product/etf/e1vfvn30), sau khi kiểm tra dữ liệu giá khớp. VN-Index chỉ là tham chiếu thị trường, không phải danh mục mua được.
- Mua và giữ riêng từng quỹ mở cổ phiếu và trái phiếu, từng loại vàng nhẫn và vàng miếng. Phần không đủ mua một đơn vị vẫn nằm trong sổ.

### Chiến lược chủ động

| Giả thuyết | Luật phiên bản đầu | Đối chứng và rủi ro |
|---|---|---|
| Cổ phiếu giá trị | Chạy `gia_tri` ở kỳ xem xét tháng; tối đa 10 vị trí theo thứ tự phễu, mỗi vị trí tối đa 10% lúc phân bổ. | ETF; báo tỷ lệ tiền mặt vì rổ có thể rất ít mã. Rủi ro doanh nghiệp rẻ vì suy yếu. |
| Tăng trưởng có chất lượng | Cùng quy trình, thay bằng `tang_truong`. | ETF và rổ giá trị; có thể tập trung ngành, tỷ số cập nhật chậm. |
| Phân bổ cố định | 50% ETF, 30% tiền gửi một tháng, 20% vàng nhẫn. Xem xét mỗi tháng khi sổ đáo hạn. | Đối chiếu cùng tỷ trọng mua rồi giữ, chỉ tái tục tiền gửi; đo chi phí tái cân bằng. |
| Thích ứng với thị trường | Cùng sản phẩm và lịch với phân bổ cố định. ETF 70% khi cả hai tín hiệu tích cực, 30% khi cả hai tiêu cực, còn lại 50%. Vàng giữ mục tiêu 20%, phần còn lại là tiền gửi. | So với phân bổ cố định để tách tác dụng đổi tỷ trọng. Có thể giảm rủi ro quá trễ hoặc bỏ lỡ nhịp hồi. |

Hai tín hiệu độc lập về cách đo, không mặc định độc lập thống kê: (1) VN-Index so với trung bình 200 phiên; (2) tỷ lệ mã có `adj_close > ma50` so với 50% trong tập HOSE/HNX có đủ lịch sử và thanh khoản theo ngưỡng dashboard được chốt phiên bản. Bằng ngưỡng là trung tính. Thiếu phiên, thiếu lịch sử hoặc độ phủ dưới ngưỡng kiểm soát thì **không đổi mục tiêu**, báo lỗi dữ liệu, không gán nhãn thị trường yếu. Đánh giá tình trạng mỗi ngày, chỉ giao dịch khi mở sổ hoặc tới kỳ. Không tất toán tiền gửi trước hạn để ép đúng tỷ trọng.

Dùng `src/graham_screen.py` và `config/graham_screen.yml` (hiện `2026-10-03.1`), không tạo SQL xếp hạng mới. Lưu toàn bộ bước lọc và cờ. Chỉ mở vị trí tự động khi `risk_gate = qua`; loại khỏi mua mới khi cần đọc tin, chờ BCTC hoặc thiếu dữ liệu. Không tự động coi tin chưa có là tin tốt. Khi có cờ trên vị trí đang giữ: cảnh báo, không mua thêm; xét lại rổ ở kỳ kế tiếp. Không nới phễu nếu thiếu mã. Đối chiếu thêm với ETF có cùng tỷ lệ vốn cổ phiếu lúc tái cân bằng để kiểm tra lợi thế do giữ tiền mặt.

## 4. Dữ liệu và hạch toán tại Việt Nam

| Kênh | Nguồn cần kết nối hoặc kiểm tra | Quy tắc mô phỏng |
|---|---|---|
| Cổ phiếu và ETF | `fct_price_daily`, `fct_index_daily`, sự kiện doanh nghiệp, lịch sàn, [VSDC](https://vsd.vn/vi/ad/152750). Xác minh ETF có đủ OHLC và khối lượng, không mặc định đã có trong danh sách cổ phiếu. | Tín hiệu sau đóng cửa, mô phỏng ở giá mở cửa phiên hợp lệ tiếp theo cộng trượt giá bất lợi. Giới hạn theo lô, bước giá, tiền đã về và thanh khoản; không giả định khớp khi đình chỉ, khóa trần mua hay khóa sàn bán. T+2 theo ngày giao dịch và thời điểm trong phiên. Chỉ khớp buổi sáng thì không bán ở mở cửa T+2 khi cổ phiếu chưa về. |
| Tiết kiệm | [ACB](https://acb.com.vn/lai-suat-tien-gui) công bố kỳ hạn 1–3 tuần, mức gửi tối thiểu kỳ hạn tuần 10 triệu đồng và quy định rút sớm. [Vietcombank](https://www.vietcombank.com.vn/vi-VN/KHCN/Cong-cu-Tien-ich/KHCN---Lai-suat) là ứng viên bổ sung, bảng tải động. [Thông tư 04/2022](https://congbao.chinhphu.vn/van-ban/thong-tu-so-04-2022-tt-nhnn-37379.htm) và [sửa đổi 47/2024](https://congbao.chinhphu.vn/van-ban/thong-tu-so-47-2024-tt-nhnn-42833.htm). | Lưu ngân hàng, kênh, sản phẩm, bậc vốn, kỳ hạn, ngày hiệu lực, cơ sở tính lãi, ngày đáo hạn, quy tắc ngày nghỉ và rút sớm. Tách lãi dự chi nếu giữ đến hạn khỏi tiền tất toán. Không lấy lãi suất hôm nay gán cho quá khứ. |
| Quỹ mở | [VEOF](https://vinacapital.com/vi/investment-solutions/onshore-funds/veof), [VFF](https://vinacapital.com/vi/investment-solutions/onshore-funds/vff), [báo cáo NAV dạng XLSX](https://wm.vinacapital.com/wp-content/uploads/2026/12/20261222_VFF_BC_Ky_Ky-so_20261221-1.xlsx). Dùng bản cáo bạch có hiệu lực và điều kiện kênh phân phối. | Theo từng lô mua: hạn đặt lệnh/chuyển tiền, ngày giao dịch, NAV/CCQ áp dụng, lúc công bố, phí bán theo tuổi lô, thuế, ngày nhận tiền. VFF công bố giao dịch thứ Ba và thứ Năm; VFF và VEOF niêm yết phí bán 2% ngày 1–364 tại lúc khảo sát. Không trừ lặp phí quản lý đã phản ánh trong NAV. Không khớp bằng NAV vừa biết. |
| Vàng vật chất | [Bảng PNJ](https://www.pnj.com.vn/site/gia-vang), khóa khu vực, thương hiệu, sản phẩm, quy cách, giờ quan sát và đơn vị. | Mua theo giá cửa hàng bán ra, bán lại theo giá cửa hàng mua vào, không trừ chênh lệch hai lần. Chuẩn hóa nghìn đồng/chỉ sang VND; chỉ mua quy cách có thật. Dùng báo giá hợp lệ sau quyết định. Ghi rõ giả định có hàng và khả năng mua lại, vì niêm yết không xác nhận khớp. |

Phí môi giới, thuế, lịch nghỉ, luật thanh toán và điều khoản sản phẩm có phiên bản theo ngày hiệu lực. Dùng giá điều chỉnh cho tín hiệu, giá khớp chưa điều chỉnh cho sổ thực hiện; ghi nhận quyền và cổ tức một lần, phân biệt ngày hưởng quyền với ngày tiền/chứng khoán về. Chưa đối soát được quyền hoặc giá thì tạm dừng chấm sổ bị ảnh hưởng, không xóa vị thế.

**Giới hạn đã biết:** [hạn chế nền tảng](../../han-che-nen-tang.md) ghi nhận nguồn cổ phiếu chính là Vietcap, tin chỉ cho 5 mã, BCTC gốc khoảng 8 quý/8 năm, một số doanh thu và lợi nhuận suy ra từ bội số, sở hữu chụp theo tháng, thiếu thời điểm biết lần đầu, lãi suất/CPI/lợi suất trái phiếu, dự phóng và đồng thuận. Rà lại độ phủ thực trước khi chạy. Trang công khai không bảo đảm API ổn định, quyền thu thập tự động hay lịch sử đầy đủ. Kiểm tra điều khoản; nếu cần dùng nguồn được cấp phép. Không ghi nhận thành công khi chỉ tải được khung trang.

## 5. Chạy tự động và tái lập kết quả

- **Thu thập:** bổ sung nguồn trong `src/sources/` theo HTTP client sẵn có. Thu báo giá vàng, lãi và NAV mỗi ngày kể cả cuối tuần; lưu thời điểm áp dụng, công bố nếu biết, lần đầu hệ thống thấy, nguồn, đơn vị và phiên bản. Không sửa bản đã dùng khi nguồn đính chính. Giới hạn lưu bản trùng, theo dõi dung lượng MotherDuck.
- **Ra quyết định:** `.github/workflows/warehouse.yml` hiện chạy 15:30 giờ VN ngày thường rồi `dbt build`. Kích hoạt bước mô phỏng sau khi dữ liệu cần thiết thành công, không dựa vào giờ cron làm bằng chứng đã có dữ liệu. Lịch riêng xử lý đáo hạn, ngày nghỉ, NAV về trễ. Cùng một tiến trình ghi sổ tại một thời điểm. Nếu trễ hạn chốt lệnh thì ghi nhận cơ hội bị lỡ, không khớp hồi tố.
- **Đóng băng đầu vào:** dùng `mart_market_movement` để hiển thị phiên mới, không dùng làm kho lịch sử. `mart_scorecard_daily` thay thế ảnh cùng ngày khi build lại, thiếu nhiều trường của phễu. Lưu riêng bản quyết định bất biến gồm phiên bản chiến lược, bản phễu, dấu thời gian, tham chiếu dữ liệu đã biết, rổ đủ điều kiện, lý do, tỷ trọng mục tiêu và hạn lệnh. Không lấy ngày kết thúc quý làm ngày biết BCTC.
- **Sổ cái:** `src/simulation/` dùng chung cho chạy lịch sử và chạy tiến theo ngày. Xử lý tuần tự sự kiện đến hạn, lệnh cũ, định giá rồi mới sinh lệnh mới. Lưu `sim_decisions`, `sim_orders`, `sim_ledger`, `sim_daily` theo đợt, phiên bản và sổ. Mỗi sự kiện có khóa duy nhất; ghi trong giao dịch, chạy lại không nhân đôi lệnh, lãi hay cổ tức. Ghi tiền tự do, tiền giữ chỗ, khoản phải thu, tài sản chờ về và vị thế khả dụng riêng. Không cho hai lệnh cùng tiêu một khoản tiền.
- **Công bố:** dbt tổng hợp sau khi ghi sổ thành bảng kết quả và đóng góp. Streamlit chỉ đọc lần chạy hoàn chỉnh, cache theo mã lần chạy; hiển thị độ trễ thay vì coi cache 12 giờ là dữ liệu mới. Telegram qua `src/notify.py` gửi lỗi nguồn, thay đổi và báo cáo tuần từ mẫu có số liệu. Không cần dịch vụ AI, khóa môi giới hay máy cá nhân mở liên tục.
- **Khi lỗi:** không lấy giá cũ khớp lệnh; NAV chưa đến lịch khác với quá hạn công bố. Hiển thị giá gần nhất kèm tuổi dữ liệu, loại kết quả chưa xác nhận khỏi bảng thắng. Không biến dữ liệu thiếu thành lợi nhuận 0%. Những sổ độc lập vẫn chạy. Khi phục hồi chỉ xử lý sự kiện có bằng chứng, tách lần tính lại khỏi báo cáo gốc.

## 6. Định nghĩa thắng trước khi nhìn kết quả

**Hai phép thử song song:** (a) sổ dài hạn chạy liên tục, không bán sạch mỗi tuần; (b) mở một nhóm sổ mới cùng thời điểm mỗi tuần để kiểm tra ảnh hưởng của ngày bắt đầu. Sổ mới dùng cùng vốn, cùng quy tắc và cùng đồng hồ. Mốc D+7/D+14 tính theo ngày lịch từ lúc cấp vốn, gồm cả thời gian chờ. Hiển thị số phiên thực tế. Không coi các cửa sổ 14 ngày mở cách nhau 7 ngày là mẫu độc lập.

| Câu hỏi | Thước đo và quy tắc |
|---|---|
| Nếu tiếp tục giữ? | Giá trị danh mục theo thông tin đã công bố trừ vốn, sau chi phí đã phát sinh. Phân tách giá trị ước tính, khoản phải thu và tiền sẵn có. Không cộng toàn bộ lãi tương lai. |
| Nếu yêu cầu thoát ở ngày 7 hoặc 14? | Tạo bản sao chỉ để tất toán theo lịch hợp lệ, không ảnh hưởng sổ chính. Báo ước tính, tiền đã về, tiền chờ và ngày khả dụng. Khi chưa biết NAV/giá tiếp theo thì để “chờ”. So giá trị tiền cuối cùng trên cùng mốc sau khi các sổ đã thanh toán, tiền về sớm giữ tiền mặt; đồng thời hiển thị sổ nào không đáp ứng hạn cần tiền. |
| Ai thắng kỳ này? | Báo riêng lãi tuyệt đối, vượt chuẩn cùng kỳ sau chi phí và đạt giới hạn rủi ro/thanh khoản đặt trước. “Thắng kỳ” khi vượt chuẩn và không vi phạm giới hạn. Thiếu chuẩn, dữ liệu không đồng bộ hoặc chưa chốt thì chưa xếp. Không chọn người thắng bằng tỷ lệ lệnh có lãi. |
| Lợi thế có lặp lại? | 1/3/6/12 tháng và từ đầu: trung vị chênh lệch, tỷ lệ kỳ vượt chuẩn, số kỳ không chồng lấn, kỳ tệ nhất, sụt giảm lớn nhất, vòng quay, chi phí và mức vốn thực sự chịu rủi ro. So trên ngày định giá chung; NAV thưa có thể làm rủi ro trông thấp giả. |

**Chống chọn nhầm:** chốt tập chiến lược, chuẩn và mức chịu lỗ trước mỗi đợt. Chạy kiểm định cuốn chiếu: chỉ chọn tham số ở giai đoạn trước, đánh giá trên đoạn tiếp theo chưa dùng; giữ đoạn cuối độc lập. Thử tăng gấp đôi chi phí, trễ một phiên, ngày bắt đầu khác và nhiều trạng thái thị trường. Lưu cả bản thua; đổi luật tạo phiên bản mới. Nếu không có lịch sử thành phần rổ, mã hủy niêm yết, thời điểm công bố hoặc giá hai chiều thì chỉ chạy tiến cho phần đó. Không ghép kết quả quá khứ giả định với tiền ảo đã ghi nhận. Không ngoại suy hai tuần thành lợi nhuận năm, không tự chuyển vốn sang bản vừa đứng đầu.

## 7. Thứ tự triển khai và nghiệm thu

| Đợt | Đầu ra | Điều kiện qua |
|---|---|---|
| 1. Thu dữ liệu ngay | Kiểm tra quyền truy cập, dung lượng, lịch, độ trễ, lịch sử ETF, hai chiều vàng, kỳ hạn tuần, NAV và biểu phí. Lưu ảnh đầu vào của cả hai phễu từ ngày đầu. | Đối chiếu thủ công từng nguồn với bảng gốc, kiểm đơn vị và ngày. Bảng trống, sai đơn vị, nguồn cũ hay đổi cột phải báo. Có danh sách rõ kênh chạy được, chỉ chạy tiến hoặc đang thiếu. |
| 2. Sổ và đối chứng | Sổ sự kiện, tiền mặt, tiền gửi, ETF, vàng, quỹ mở cổ phiếu và trái phiếu; bắt đầu ghi sổ đối chứng khi đủ điều kiện. | Tính tay khớp các ca: ngày lễ T+2, khóa trần/sàn, cổ tức, thiếu tiền mua lô, sổ chưa đáo hạn, tái tục đổi lãi, mua rồi bán vàng giá đứng yên vẫn lỗ chênh lệch, lệnh quỹ trễ hạn và NAV về muộn. Chạy lại không đổi số dư. |
| 3. Chạy chiến lược | Hai phễu, phân bổ cố định và thích ứng, lịch tự động, ghi lý do và mở nhóm thử chính thức với đối chứng cùng ngày. | Cắt hết dữ liệu tương lai không đổi quyết định đã ghi. Phễu rỗng không phát sinh giao dịch. Thay đổi cấu hình không viết đè kết quả cũ. Mất một nguồn không tạo lệnh giả. |
| 4. Bảng chọn và báo cáo | Tab Streamlit, báo cáo D+7/D+14, bản sao tất toán, thông báo lỗi và tổng kết tuần. | Đối chiếu từ lệnh đến tiền, vị thế và tổng lãi/lỗ; tổng đóng góp khớp biến động tài sản. Kiểm tra giao diện điện thoại, cache cũ, chưa đủ 7 ngày và trường hợp không có chiến lược thắng. |
| 5. Đánh giá dài hạn | Lịch sử đủ chuẩn, kiểm định ngoài mẫu và độ nhạy. | Kết quả có phiên bản, số kỳ, giả định, độ phủ và lý do chưa thể kết luận. Người dùng chọn theo hạn cần tiền và mức chịu lỗ, không có kết nối đặt lệnh. |

Mốc 7/14 ngày bắt đầu từ đợt thử chung ở bước 3, không phải từ lúc viết kế hoạch. Tiêu chí thành công đầu tiên là giải thích được từng đồng chênh lệch và từng giao dịch bị bỏ qua, không phải tìm cho được chiến lược thắng.
