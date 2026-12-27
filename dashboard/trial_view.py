"""Tab thử chiến lược: không đặt lệnh hoặc cập nhật sổ từ trình duyệt."""
from datetime import datetime

import altair as alt
import pandas as pd
import streamlit as st

from src.simulation import attribution, performance
from src.simulation.model import VN
from . import evaluation_view, trial_data as data
from .trial_data import label

PERIODS = ['Từ đầu', 'D+7', 'D+14', '1 tháng', '3 tháng', '6 tháng', '12 tháng']
RESULT = {'won': 'Đạt', 'lost': 'Không đạt', 'waiting': 'Chưa chốt', 'control': 'Đối chứng'}
STATE = {'ok': 'Đã chốt', 'pending': 'Đang chờ', 'unconfirmed': 'Chưa xác nhận'}
REGIME = {'bull': 'Tích cực', 'neutral': 'Trung tính', 'bear': 'Tiêu cực'}


def _money(n):
    return '—' if n is None else f'{n:,.0f}'.replace(',', '.') + ' đ'


def _pct(n):
    return '—' if n is None else f'{n:.2f}%'.replace('.', ',')


def _date(day):
    return day.strftime('%d/%m/%Y') if day else '—'


def _name(run):
    group = {'long': 'Liên tục', 'week': 'Nhóm tuần'}.get(run['cohort'], 'Đối chứng riêng')
    return f"{group} · {_date(run['opened'])} · {run['config_version']}"


@st.cache_data(show_spinner=False, max_entries=64)
def _load(_con, run, day):
    return data.report(_con, run, day)


@st.cache_data(show_spinner=False, max_entries=100)
def _detail(_con, run_id, day, book, cutoff):
    return attribution.drilldown(_con, run_id, book, day)


@st.cache_data(show_spinner=False, max_entries=100)
def _series(_con, run_id, day, book, comparison, cutoff):
    return data.history(_con, run_id, day, book, comparison)


def _table(records, columns):
    if not records:
        st.caption('Không có phát sinh tại mốc này.')
        return
    df = pd.DataFrame.from_records(records, columns=list(columns)).rename(columns=columns)
    st.dataframe(df, hide_index=True, width='stretch', height=min(420, 38 + 35 * len(df)), placeholder='—')


def _market(market):
    if not market:
        return
    m = market['metrics']
    with st.container(border=True):
        st.markdown('**Tín hiệu thị trường** · ' + REGIME.get(market['regime'], 'Chưa xác nhận'))
        if m.get('vnindex_close') and m.get('vnindex_ma200') and m.get('breadth_count'):
            index, breadth, coverage = st.columns(3)
            index.metric('VN-Index / MA200', f"{m['vnindex_close']:,.1f} / {m['vnindex_ma200']:,.1f}")
            breadth.metric('Trên MA50', _pct(m['breadth_pct']))
            coverage.metric('Độ phủ', _pct(m['coverage_pct']))
            st.caption(f"{m['above_ma50']}/{m['breadth_count']} mã trên MA50. Hai tín hiệu phải cùng chiều để đổi tỷ trọng ETF tại kỳ xem xét.")
        for error in dict.fromkeys([market['error'], market['breadth_error']]):
            if error:
                st.caption(error)
        if market['missing']:
            st.warning('Thiếu nguồn: ' + ', '.join(market['missing']))
        with st.expander('Ngày dữ liệu và các bước lọc'):
            st.caption(f"Ảnh phiên: {m.get('first_seen_at') or '—'} · Phễu: {m.get('config_version') or '—'}")
            for lens, screen in market['screens'].items():
                st.markdown(f"**{label(lens)}** · {', '.join(screen['selected']) or 'Không có mã được chọn'}")
                _table(screen['steps'], {'label': 'Tiêu chí', 'remaining': 'Còn lại'})
                st.caption('Chờ BCTC: ' + (', '.join(screen['waiting']) or '—'))
                st.json({k: screen[k] for k in ('as_of', 'flags', 'excluded', 'unverifiable')}, expanded=False)
            st.json(market['sources'], expanded=False)


def _comparison(books, view, limit):
    records = []
    for r in books.values():
        row = {'Sổ': label(r['book'])}
        if view == 'Tiếp tục giữ':
            row.update({'Lãi/lỗ': r['pnl'], 'Lợi suất %': r['return_pct'], 'Hơn chuẩn': r['excess'],
                        'Sụt giảm %': r['drawdown_pct'], 'Kết quả': RESULT[r['decision']],
                        'So với': label(r['peer']), 'Tài sản': r['total'], 'Khả dụng': r['available'],
                        'Chờ về': r['receivable'], 'Giữ chỗ': r['reserved'], 'Phí và thuế': r['fees'] + r['taxes'],
                        'Ước thoát': r['exit_value'], 'Trạng thái': STATE[r['status']], 'Giá cũ nhất': r['oldest_price']})
        else:
            row.update({'Ước thoát': r['exit_value'], 'Đã rút được': r['exit_available'], 'Chờ về': r['exit_receivable'],
                        'Thực nhận đủ': r['final_cash'], 'Đủ tiền ngày': r['cash_day'], 'Số ngày chờ': r['cash_days'],
                        'So chuẩn sau rút': r['exit_excess'], 'Cập nhật': r['exit_day']})
            if limit is not None:
                late = r['cash_days'] if r['cash_days'] is not None else (r['exit_day'] - r['day']).days if r['exit_day'] else 0
                row['Hạn rút'] = 'Quá hạn' if late > limit else 'Chờ' if r['exit_pending'] else 'Đạt'
        records.append(row)
    df = pd.DataFrame(records)
    numeric = {col: st.column_config.NumberColumn(format='%.2f' if col.endswith('%') else 'localized')
               for col in df.select_dtypes('number')}
    numeric['Sổ'] = st.column_config.TextColumn(pinned=True)
    st.dataframe(df, hide_index=True, width='stretch', column_config=numeric,
                 height=min(610, len(df) * 35 + 38), placeholder='—')
    st.caption('Đơn vị: đồng. Dấu — là chưa xác nhận hoặc không áp dụng. Vuốt ngang để xem thêm cột.')


def _decision(review):
    st.markdown('**Vì sao danh mục thay đổi?**')
    st.write(review['reason'])
    if review['next_review']:
        st.caption('Kỳ xem xét tiếp: ' + _date(review['next_review']) + (' · Đang đợi hoàn tất giao dịch' if review['settling'] else ''))
    names = dict.fromkeys([*review['previous'], *review['target'], *review['actual'], 'CASH'])
    records = []
    for key in names:
        row = {'Tài sản': label(key)}
        for field, title, scale in [('previous', 'Mục tiêu cũ', 1), ('before', 'Trước lệnh', 100),
                                    ('target', 'Mục tiêu mới', 1), ('actual', 'Đã thực hiện', 100)]:
            weights = review[field]
            pct = weights.get(key, 100 - sum(weights.values()) if key == 'CASH' else 0)
            row[title] = _pct(pct / scale) if weights or field == 'target' else '—'
        records.append(row)
    st.dataframe(records, hide_index=True, width='stretch')
    st.caption('Tỷ trọng tiền mặt gồm cả tiền giữ chỗ và tiền chờ về. Không phải toàn bộ số này có thể chi.')
    if review['flags'] or review['allocation']:
        with st.expander('Cờ rủi ro, lệnh và phần chưa phân bổ'):
            st.json({'Cờ': review['flags'], 'Phân bổ': review['allocation']})


def _audit(detail):
    for error in detail['errors']:
        st.error(error)
    st.markdown('**Đóng góp vào lãi/lỗ** · đồng')
    _table(detail['contributions'], {'asset': 'Tài sản', 'net': 'Ròng', 'price_pnl': 'Giá & quyền',
           'dividends': 'Cổ tức', 'interest': 'Lãi đã ghi', 'accrued': 'Lãi dự chi', 'spread': 'Chênh mua bán',
           'fees': 'Phí', 'taxes': 'Thuế', 'receivable': 'Trong đó chờ về'})
    with st.expander('Vị thế, hạn bán và tiền chờ về'):
        _table(detail['positions'], {'asset': 'Tài sản', 'quantity': 'Số lượng', 'unit': 'ĐVT', 'value': 'Giá trị',
               'exit_value': 'Ước thoát', 'price': 'Đơn giá', 'as_of': 'Ngày giá', 'age_days': 'Tuổi giá (ngày)',
               'available_on': 'Bán từ', 'pending_rights': 'Quyền chờ', 'receivable': 'Chờ về', 'due': 'Ngày về',
               'annual_pct': 'Lãi %/năm', 'rate_as_of': 'Ngày lãi', 'maturity': 'Đáo hạn', 'restrictions': 'Hạn chế', 'lot_key': 'Lô'})
    with st.expander('Lịch sử lệnh và sổ tiền'):
        _table(detail['orders'], {'placed_at': 'Đặt lúc', 'asset': 'Mã', 'side': 'Chiều', 'budget': 'Vốn',
               'requested_quantity': 'Số lượng', 'status': 'Kết quả', 'closed_day': 'Ngày kết thúc', 'reason': 'Lý do', 'lot_key': 'Lô'})
        _table(detail['events'], {'day': 'Ngày', 'asset': 'Mã', 'kind': 'Nghiệp vụ', 'cash_delta': 'Tiền ±',
               'units_delta': 'Đơn vị sổ ±', 'fee': 'Phí', 'tax': 'Thuế', 'lot_key': 'Lô', 'details': 'Bằng chứng'})


def _inspect(con, run, day, report, exiting):
    books = report['books']
    book = st.selectbox('Xem chi tiết sổ', list(books), format_func=label)
    r = books[book]
    for warning in r['warnings']:
        st.warning(warning)
    if book in performance.ACTIVE:
        st.caption('Chuẩn: ' + label(r['peer']) + ' · ' + r['reason'])
    matched = books.get('etf_' + book)
    if (not exiting and matched and r['excess'] is not None
            and matched['status'] == 'ok' and matched['pnl'] is not None):
        gap = r['pnl'] - matched['pnl']
        relative = 'cao hơn' if gap > 0 else 'thấp hơn' if gap < 0 else 'bằng'
        difference = ' ' + _money(abs(gap)) if gap else ''
        st.write(f'So với ETF cùng tỷ lệ vốn mục tiêu, kết quả {relative}{difference}. '
                 'So sánh này giúp tách ảnh hưởng của tiền mặt; tỷ lệ khớp thực tế có thể khác.')
    first, second, third = st.columns(3)
    first.metric('Tiền có thể dùng', _money(r['exit_available'] if exiting else r['available']))
    second.metric('Tiền chờ về', _money(r['exit_receivable'] if exiting else r['receivable']))
    third.metric('Đã nhận đủ' if exiting else 'Ước tính nếu thoát', _money(r['final_cash'] if exiting else r['exit_value']))
    if exiting:
        if not r['exit_day']:
            st.info('Chưa có bản sao tất toán tại mốc này.')
            return
        child = f"{run['run_id']}:D+{(day - run['opened']).days}"
        st.caption('Bản sao tất toán · cập nhật ' + _date(r['exit_day']))
        _audit(_detail(con, child, r['exit_day'], book, run['last_exit']))
        return
    choices = [b for b in books if b != book]
    if choices and day > run['opened']:
        default = r['peer'] if r['peer'] in choices else 'CASH' if 'CASH' in choices else choices[0]
        peer = st.selectbox('Đối chiếu đường lợi suất', choices, index=choices.index(default), format_func=label)
        frame = _series(con, run['run_id'], day, book, peer, run['cutoff'])
        frame['book'] = frame['book'].map(label)
        chart = alt.Chart(frame).mark_line(point=True).encode(
            x=alt.X('day:T', title=None, axis=alt.Axis(format='%d/%m', tickCount=6, tickMinStep=86_400_000)),
            y=alt.Y('pct:Q', title='Lợi suất (%)'),
            color=alt.Color('book:N', title=None, legend=alt.Legend(orient='bottom', columns=1)),
            tooltip=[alt.Tooltip('day:T', title='Ngày', format='%d/%m/%Y'), alt.Tooltip('book:N', title='Sổ'),
                     alt.Tooltip('pct:Q', title='Lợi suất (%)', format='.2f')])
        st.altair_chart(chart.properties(height=200), width='stretch')
        st.caption('Đổi đường đối chiếu không đổi chuẩn chấm điểm đã khóa khi mở sổ.')
    if book in report['reviews']:
        _decision(report['reviews'][book])
    _audit(_detail(con, run['run_id'], day, book, run['cutoff']))


def render(con):
    runs = performance.catalog(con)
    st.subheader('Thử chiến lược')
    st.caption('Vốn ảo độc lập · Không đặt lệnh thật · Không dự báo giá ngắn hạn')
    if not runs:
        st.info('Chưa có lần chốt hoàn chỉnh. Hệ thống sẽ mở đợt khi có đủ giá, phễu, NAV và lãi suất.')
        return
    select, refresh = st.columns([4, 1], vertical_alignment='bottom')
    options = {r['run_id']: r for r in runs}
    key = select.selectbox('Đợt thử', list(options), format_func=lambda k: _name(options[k]))
    run = options[key]
    if refresh.button('Cập nhật', width='stretch'):
        _load.clear()
        evaluation_view.load.clear()
        _detail.clear()
        _series.clear()
        st.rerun()
    if run['cohort'] == 'long':
        mode = st.segmented_control('Nội dung', ['Kết quả từng mốc', 'Đánh giá dài hạn'],
                                    default='Kết quả từng mốc', required=True, label_visibility='collapsed')
        if mode == 'Đánh giá dài hạn':
            related = [(r['cutoff'], r['last_exit']) for r in runs if r['config_version'] == run['config_version']]
            evaluation_view.render(con, run, related)
            return
    periods = PERIODS[:3] if run['cohort'] == 'week' else PERIODS
    period = st.segmented_control('Mốc kể từ ngày mở', periods, default=periods[0], required=True)
    day = performance.period_day(run['opened'], run['latest'], period)
    cutoff = run['cutoff'].astimezone(VN)
    st.caption(f"Chốt gần nhất {cutoff:%H:%M, %d/%m/%Y} giờ VN · {_money(run['capital'])}/sổ · {run['run_id']}")
    if run['cohort'] != 'week' and (datetime.now(VN).date() - run['latest']).days > 1:
        st.warning('Sổ chưa cập nhật trong hơn một ngày. Các số dưới đây chỉ đúng tại lần chốt ghi trên.')
    if day > run['latest']:
        st.info(f"Chưa có kết quả {period}. Mốc {_date(day)} còn cách lần chốt gần nhất {(day-run['latest']).days} ngày.")
        return
    info = _load(con, run, day)
    if not info:
        st.warning('Thiếu ảnh đồng bộ của các sổ tại mốc này. Chưa so sánh.')
        return
    age = (day - run['opened']).days
    milestone = run['mode'] == 'trial' and age in performance.MILESTONES
    if info['sessions'] is not None:
        st.caption(f"Đến {_date(day)} · D+{age} · {info['sessions']} phiên có ảnh, gồm phiên cấp vốn. Các nhóm tuần có thể chồng lấn.")
    _market(info['market'])
    st.markdown('#### Cùng vốn, kết quả ra sao?')
    if milestone:
        st.info(data.verdict(info['books'].values()))
    elif run['mode'] != 'trial':
        st.info('Đây là các đối chứng mở riêng, không xếp hạng với đợt chiến lược khác ngày.')
    else:
        st.caption('Chọn D+7 hoặc D+14 để đối chiếu kết quả giữ và rút tiền tại cùng mốc.')
    view = 'Tiếp tục giữ'
    if milestone:
        view = st.radio('Cách xem', [view, 'Yêu cầu rút'], horizontal=True, label_visibility='collapsed')
    if view == 'Yêu cầu rút':
        st.caption('Tiền về sớm để yên không lãi. Chỉ so tiền thực nhận khi cả hai sổ đã tất toán đủ.')
    spec = info['spec']
    _comparison(info['books'], view, spec.get('max_cash_days'))
    if 'max_drawdown_pct' in spec:
        st.caption(f"Đạt kỳ = vượt chuẩn khi giữ, sụt giảm không quá {spec['max_drawdown_pct']}% và nhận đủ trong {spec['max_cash_days']} ngày. Vượt chuẩn vẫn có thể lỗ. Ước thoát không phải tiền dùng ngay.")
    st.divider()
    _inspect(con, run, day, info, view == 'Yêu cầu rút')
