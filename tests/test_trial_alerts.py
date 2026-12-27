"""Sổ DuckDB nhỏ, gửi vào danh sách cục bộ thay vì Telegram."""
from datetime import datetime, timedelta, timezone

import duckdb
import pytest
import requests

from src.simulation import alerts, store
from src.simulation.model import VN

FRI = datetime(2026, 8, 7, 17, 37, tzinfo=VN)
SAT = FRI + timedelta(days=1)
BOOKS = ['gia_tri', 'E1VFVN30']


@pytest.fixture
def db():
    with duckdb.connect() as con:
        store.init(con)
        yield con


def _run(db, name, at, *, parent=None, mode='trial'):
    rules = {'window': 'week', 'benchmarks': BOOKS,
             'trial': {'benchmarks': {'gia_tri': 'E1VFVN30'},
                       'max_drawdown_pct': 10, 'max_cash_days': 7}}
    db.execute('INSERT INTO sim_runs VALUES (?,?,?,?,?,?,?)',
               [name, mode, parent, at, 'v1', 100_000, store.encode(rules)])


def _day(db, name, at, book, pnl, status='ok', warnings=()):
    cash = 100_000 + (pnl or 0)
    db.execute('INSERT INTO sim_daily VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)',
               [name, book, at.date(), at, cash, 0, cash, 0, 0, 0, cash, cash,
                pnl, pnl, status, '[]', store.encode(warnings)])


def _review(db, at, selected, flags, *, error='', target=None):
    inputs = {'error': error, 'screens': {'gia_tri': {'selected': selected}}}
    db.execute('INSERT INTO sim_trial_days VALUES (?,?,?,?)',
               ['fund', at.date(), at, store.encode(inputs)])
    db.execute('INSERT INTO sim_reviews VALUES (?,?,?,?,?,?,?,?,?,?,?,?)',
               ['fund', 'gia_tri', at.date(), '{"ABC":10}', store.encode(target or {'ABC': 10}),
                '{}', '{}', None, False, store.encode(flags), '{}', None])


def test_missing_source_retry_and_no_token_or_duplicate(db):
    issue = 'Thiếu nguồn đúng hạn: VFF:NAV'
    messages = []

    def fail(text):
        raise requests.ConnectionError('https://api.telegram.org/botMySecret')

    with pytest.raises(RuntimeError) as exc:
        alerts.publish(db, FRI, [issue], send=fail)
    assert 'MySecret' not in str(exc.value) and exc.value.__suppress_context__
    alerts.publish(db, FRI.astimezone(timezone.utc), [issue, issue], send=messages.append)
    alerts.publish(db, FRI.replace(hour=21), [issue, 'Thiếu ảnh'], send=messages.append)
    alerts.publish(db, FRI.replace(hour=22), ['Thiếu ảnh', issue], send=messages.append)
    assert len(messages) == 2
    assert messages[0].count(issue) == 1
    assert issue not in messages[1] and 'Thiếu ảnh' in messages[1]


def test_normal_pending_and_holiday_silent_but_overdue_alerts(db):
    _run(db, 'fund', FRI)
    _run(db, 'other', FRI, mode='hold')
    _day(db, 'other', FRI, 'SJC', None, 'unconfirmed', ['không thuộc thử nghiệm'])
    _day(db, 'fund', FRI, 'VFF', None, 'pending')
    _day(db, 'fund', FRI, 'SJC', None, 'unconfirmed', ['SJC: Chờ báo giá mới sau lệnh'])
    messages = []
    alerts.publish(db, FRI, ['Ngoài phiên giao dịch'], send=messages.append)
    assert not messages
    _day(db, 'fund', FRI, 'VEOF', None, 'unconfirmed', ['VEOF: NAV chậm'])
    alerts.publish(db, FRI.replace(hour=21), [], send=messages.append)
    assert len(messages) == 1 and 'NAV chậm' in messages[0]
    assert 'SJC' not in messages[0] and 'VFF' not in messages[0]


def test_material_changes_skip_reordering_and_closed_sessions(db):
    _run(db, 'fund', FRI)
    _review(db, FRI, ['AAA', 'BBB'], {'ABC': 'doc_tin_truoc'})
    _review(db, SAT, [], {}, error='Ngoài phiên giao dịch')
    monday = FRI + timedelta(days=3)
    _review(db, monday, ['BBB', 'AAA'], {'ABC': 'doc_tin_truoc'})
    messages = []
    alerts.publish(db, monday, [], send=messages.append)
    assert not messages
    tue = monday + timedelta(days=1)
    _review(db, tue, ['AAA', 'CCC'], {'ABC': 'cho_bctc_ke_tiep', 'XYZ': None}, target={'CCC': 10})
    alerts.publish(db, tue, [], send=messages.append)
    alerts.publish(db, tue.replace(hour=21), [], send=messages.append)
    assert len(messages) == 1
    text = messages[0]
    assert 'AAA, CCC' in text and 'CCC 10%' in text
    assert 'ABC: cho_bctc_ke_tiep' in text and 'XYZ: thiếu xác nhận' in text


@pytest.mark.parametrize('delivery', [SAT, SAT + timedelta(days=2)])
def test_weekend_and_catchup_use_exact_parent_milestones_and_settlement(db, delivery):
    for age in (7, 14):
        name = f'w{age}'
        start = FRI - timedelta(days=age)
        _run(db, name, start)
        for offset in range(age + 1):
            at = start + timedelta(days=offset)
            _day(db, name, at, 'gia_tri', 2_000)
            _day(db, name, at, 'E1VFVN30', 500)
        child = f'{name}:D+{age}'
        _run(db, child, FRI, parent=name, mode='exit')
        for book in BOOKS:
            _day(db, child, SAT, book, 1_900, 'ok' if age == 14 else 'pending')
    # Sổ tuần 7 ngày tiếp tục biến động: không lấy ngày sau thay mốc.
    _day(db, 'w7', SAT, 'gia_tri', 30_000)
    messages = []
    alerts.publish(db, delivery, ['Ngoài phiên giao dịch'], send=messages.append)
    alerts.publish(db, delivery + timedelta(days=1), [], send=messages.append)
    assert len(messages) == 1
    week = messages[0]
    assert 'D+7' in week and 'D+14' in week and '30,000' not in week
    assert week.count('+2,000 (+2.00%), so E1VFVN30 +1,500') == 2
    assert 'chờ tiền' in week and 'chưa xếp' in week
    assert 'đã về 101,900 ngày 2026-08-08' in week and '· thắng' in week


def test_early_week_does_not_claim_zero_or_a_winner(db):
    _run(db, 'first', FRI)
    _day(db, 'first', FRI, 'gia_tri', None, 'pending')
    messages = []
    alerts.publish(db, SAT, ['Ngoài phiên giao dịch'], send=messages.append)
    assert len(messages) == 1
    assert 'D+7: chưa' in messages[0] and 'D+14: chưa' in messages[0]
    assert 'thắng' not in messages[0] and '0%' not in messages[0]
    assert 'khả dụng 100,000' in messages[0] and 'chưa yêu cầu' in messages[0]


def test_failed_second_batch_retries_only_unsent_events(db, monkeypatch):
    monkeypatch.setattr(alerts.notify, 'LIMIT', 60)
    messages = []

    def send(text):
        if 'VFF' in text:
            raise RuntimeError('Không gửi được')
        messages.append(text)

    issues = ['Thiếu báo giá vàng', 'VFF: NAV quá hạn']
    with pytest.raises(RuntimeError):
        alerts.publish(db, FRI, issues, send=send)
    alerts.publish(db, FRI.replace(hour=21), issues, send=messages.append)
    assert len(messages) == 2
    assert 'vàng' in messages[0] and 'VFF' in messages[1] and 'vàng' not in messages[1]
