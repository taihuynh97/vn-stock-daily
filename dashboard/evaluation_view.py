"""Đánh giá dài hạn: chỉ đọc sổ đã chốt, nêu rõ phần chưa đủ bằng chứng."""
import pandas as pd
import streamlit as st

from src.simulation import evaluation
from .trial_data import label

STATUS = {'pending': 'Chưa đủ bằng chứng', 'failed': 'Không đạt', 'passed': 'Đạt tiêu chí thử'}
REGIME = {'bull': 'Tích cực', 'neutral': 'Trung tính', 'bear': 'Tiêu cực'}
STAGE = {'validation': 'Kiểm chứng', 'holdout': 'Đoạn cuối'}
CHOICE = {True: 'Chọn', False: 'Bỏ qua', None: 'Thiếu dữ liệu'}
SCENARIO = {'cost2': 'Chi phí gấp đôi', 'delay1': 'Khớp trễ một phiên'}
HORIZON = {1: '1 tháng', 3: '3 tháng', 6: '6 tháng', 12: '12 tháng', 0: 'Từ đầu'}


@st.cache_data(show_spinner=False, max_entries=20)
def load(_con, run_id, stamp):
    """stamp đổi khi bất kỳ đợt cùng phiên bản nào có lần chốt hoặc tiền về mới."""
    return evaluation.evaluate(_con, run_id)


def _table(records, *, digits=2):
    df = pd.DataFrame(records)
    config = {c: st.column_config.NumberColumn(format='localized' if c.startswith('Chi phí') else f'%.{digits}f')
              for c in df.select_dtypes('float')}
    config[df.columns[0]] = st.column_config.TextColumn(pinned=True)
    st.dataframe(df, hide_index=True, width='stretch', column_config=config,
                 height=min(460, 38 + 35 * len(df)), placeholder='—')


def _stats(s):
    return {'Kỳ đủ dữ liệu': f"{s['count']}/{s['total']}", 'Trung vị hơn chuẩn (điểm %)': s.get('median_pct'),
            'Kỳ vượt chuẩn %': s.get('beat_pct'), 'Kỳ tệ nhất so chuẩn': s.get('worst_pct'),
            'Lợi suất kỳ tệ nhất %': s.get('worst_return_pct'), 'Sụt giảm lớn nhất %': s.get('drawdown_pct'),
            'Vòng quay TB %': s.get('turnover_pct'), 'Chi phí (đồng)': s.get('cost_vnd'),
            'Vốn giải ngân TB %': s.get('exposure_pct'), 'Độ phủ %': s.get('coverage_pct')}


def _headline(books):
    passed = [label(k) for k, r in books.items() if r['status'] == 'passed']
    waiting = sum(r['status'] == 'pending' for r in books.values())
    text = 'Đạt tiêu chí thử: ' + ', '.join(passed) + '.' if passed else ''
    if waiting:
        return f'{text} {waiting}/{len(books)} chiến lược chưa đủ bằng chứng để kết luận.'.strip()
    return text or 'Đã đủ dữ liệu. Không chiến lược nào vượt qua toàn bộ kiểm định.'


def _detail(row):
    for reason in row['reasons']:
        st.markdown('- Còn thiếu: ' + reason)
    for reason in row['failed']:
        st.markdown('- Không đạt: ' + reason)
    st.markdown('**Kiểm định ngoài mẫu**')
    if row['folds']:
        _table([{'Kỳ đo': f"{f['start']:%d/%m/%y} → {f['end']:%d/%m/%y}", 'Đoạn': STAGE[f['stage']],
                 'Quyết định trước kỳ': CHOICE[f['selected']], 'Chốt quyết định': f"{f['locked_at']:%d/%m/%y}",
                 'Hơn chuẩn (điểm %)': f['excess_pct'], 'Thị trường đầu kỳ': REGIME.get(f['regime'], '—')}
                for f in row['folds']])
        st.caption('Quyết định chỉ dùng các tháng đứng trước kỳ đo. Đoạn cuối dùng một quyết định khóa trước cả đoạn.')
    else:
        st.caption('Chưa qua giai đoạn quan sát ban đầu nên chưa có kỳ ngoài mẫu.')
    st.markdown('**Thử độ nhạy**')
    records = [{'Phép thử': SCENARIO[k], 'Đủ dữ liệu': f"{s['count']}/{s['total']}",
                'Trung vị hơn chuẩn (điểm %)': s.get('median_pct'), 'Tệ nhất': s.get('worst_pct'),
                'Thay đổi so với sổ chính': s['delta_pct']} for k, s in row['stress'].items()]
    records += [{'Phép thử': f'Mở ngày khác, D+{age}', 'Đủ dữ liệu': f"{s['count']}/{s['total']}",
                 'Trung vị hơn chuẩn (điểm %)': s['median_pct'], 'Tệ nhất': s['worst_pct'],
                 'Thay đổi so với sổ chính': None} for age, s in row['opening'].items()]
    _table(records)
    if row['worst_wait'] is not None:
        st.caption(f"Từ lúc yêu cầu rút đến khi nhận đủ tiền, lâu nhất đã thấy: {row['worst_wait']} ngày lịch.")


def render(con, run, stamp):
    report = load(con, run['run_id'], stamp)
    st.markdown('#### Lợi thế có lặp lại không?')
    if not report['plan']:
        st.info(report['reason'])
        return
    books, plan = report['books'], report['plan']
    st.info(_headline(books))
    if report['through'] < report['ready_on']:
        st.caption(f"Sớm nhất có thể kết luận: {report['ready_on']:%d/%m/%Y}, gồm {plan['train_months']} tháng quan sát, "
                   f"{plan['validation_months']} tháng kiểm chứng và {plan['holdout_months']} tháng cuối giữ riêng.")
    loss, cash = st.columns(2)
    max_loss = loss.number_input('Bạn chịu được sụt giảm tối đa (%)', 1, 100, int(report['max_drawdown_pct']))
    cash_days = cash.number_input('Cần nhận đủ tiền trong (ngày)', 0, 90, int(report['max_cash_days']))
    _table([{'Chiến lược': label(k), 'Kết luận': STATUS[r['status']], 'So với': label(r['peer']),
             'Với giới hạn của bạn': evaluation.fit(r, report['through'], max_loss, cash_days)}
            for k, r in books.items()])
    st.caption('Giới hạn của bạn chỉ để lọc theo ca xấu nhất đã thấy, không đổi kết luận đã khóa quy tắc khi mở đợt.')

    horizon = st.segmented_control('Độ dài mỗi kỳ', list(HORIZON), format_func=HORIZON.get, default=1, required=True)
    _table([{'Chiến lược': label(k), **_stats(r['horizons'][horizon])} for k, r in books.items()])
    st.caption('Các kỳ nối tiếp, không chồng lấn. Vốn giải ngân gồm cả tiền gửi. Dấu — là chưa đủ dữ liệu, không phải bằng 0.')

    book = st.selectbox('Xem bằng chứng của', list(books), format_func=label)
    _detail(books[book])
    with st.expander('Giả định và vì sao không có kết quả quá khứ'):
        st.markdown(f"""
- Chỉ dùng sổ chạy tiến từ {report['opened']:%d/%m/%Y}. Kho không lưu báo giá vàng hai chiều, biểu lãi và rổ cổ phiếu
  đủ điều kiện tại từng ngày trong quá khứ. Lịch sử ETF là giá đã điều chỉnh. Dựng lại sẽ dùng thông tin chưa biết lúc đó.
- Chi phí gấp đôi: phí, thuế, trượt giá và chênh mua bán vàng. Khớp trễ: bỏ phiên hợp lệ đầu tiên sau quyết định. Lãi tiền gửi giữ nguyên.
- Mốc thiếu giá được lùi tối đa 3 ngày. Kỳ cần ít nhất {plan['min_coverage_pct']}% ngày có giá đồng bộ; ngày thiếu có thể che bớt sụt giảm.
- Bốn chiến lược cùng được thử nên một bản đạt vẫn có thể do may mắn. Đạt tiêu chí thử không bảo đảm lợi nhuận sau này.
- Luật: {report['version']}. Đổi luật sẽ mở đợt mới và đếm lại từ đầu.
""")
