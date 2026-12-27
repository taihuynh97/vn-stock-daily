"""Thông báo từ sổ mô phỏng đã chốt. Chỉ gọi trong job một tiến trình ghi."""
from datetime import datetime, timedelta
import json

import requests

from .. import notify
from . import performance
from .model import VN

_HOLIDAY = 'Ngoài phiên giao dịch'


def _changes(con, day):
    # Cùng phiên bản có nhiều đợt dùng chung phễu. So hai phiên có ảnh hợp lệ,
    # không coi rổ trống ngày nghỉ/mất dữ liệu là thay đổi lựa chọn.
    rows = con.execute('''
        SELECT config_version, day, inputs -> '$.screens.gia_tri.selected',
               inputs -> '$.screens.tang_truong.selected'
        FROM sim_trial_days JOIN sim_runs USING (run_id)
        WHERE mode='trial' AND day<=? AND coalesce(inputs ->> 'error','')=''
        QUALIFY dense_rank() OVER (PARTITION BY config_version ORDER BY day DESC)<=2
        ORDER BY day
    ''', [day]).fetchall()
    prior = {}
    for version, observed, *screens in rows:
        for lens, raw in zip(('gia_tri', 'tang_truong'), screens):
            if raw is None:
                continue
            selected = sorted(json.loads(raw))
            if observed == day and selected != prior.get((version, lens), []):
                yield f'{lens} · phễu mới: {", ".join(selected) or "rỗng"}'
            prior[version, lens] = selected

    rows = con.execute('''
        WITH reviews AS (
            SELECT run_id, book, day, previous_target, target, flags,
                   lag(flags) OVER (PARTITION BY run_id, book ORDER BY day) AS prior,
                   rules ->> 'window' AS cohort,
                   (started_at AT TIME ZONE 'Asia/Ho_Chi_Minh')::DATE AS opened
            FROM sim_reviews JOIN sim_runs USING (run_id)
            LEFT JOIN sim_trial_days USING (run_id, day)
            WHERE mode='trial' AND day<=? AND book IN ?
              AND coalesce(inputs ->> 'error','')<>?
        )
        SELECT book, previous_target, target, flags, prior, cohort, opened
        FROM reviews WHERE day=?
    ''', [day, list(performance.ACTIVE), _HOLIDAY, day]).fetchall()
    for book, before, after, flags, prior, cohort, opened in rows:
        label = 'dài hạn' if cohort == 'long' else f'tuần {opened}'
        target = json.loads(after)
        if json.loads(before) != target:
            weights = ', '.join(f'{k} {v}%' for k, v in sorted(target.items()))
            yield f'{book} ({label}) · mục tiêu mới: {weights or "tiền mặt"}'
        old = json.loads(prior) if prior else {}
        for symbol, flag in json.loads(flags).items():
            if symbol not in old or old[symbol] != flag:
                yield f'{book} ({label}) · cờ rủi ro {symbol}: {flag or "thiếu xác nhận"}'


def _daily(con, day, issues):
    for issue in issues:
        if issue and issue != _HOLIDAY:
            yield f'Nguồn: {issue}'
    # Chờ khớp/T+ hay chờ NAV đúng lịch là pending, không phải lỗi nguồn.
    rows = con.execute('''
        SELECT d.book, d.warnings, r.mode,
               (r.started_at AT TIME ZONE 'Asia/Ho_Chi_Minh')::DATE AS opened
        FROM sim_daily d JOIN sim_runs r USING (run_id)
        LEFT JOIN sim_runs p ON r.parent_id=p.run_id
        WHERE d.day=? AND d.status='unconfirmed' AND (r.mode='trial' OR
              (r.mode='exit' AND p.mode='trial' AND r.run_id IN
               (p.run_id || ':D+7', p.run_id || ':D+14')))
    ''', [day]).fetchall()
    for book, raw, mode, opened in rows:
        for reason in json.loads(raw) or ['Thiếu định giá']:
            # Vàng đặt lúc mở sổ chỉ được khớp từ ngày kế tiếp.
            if opened == day and reason.endswith(': Chờ báo giá mới sau lệnh'):
                continue
            label = 'thoát' if mode == 'exit' else 'giữ'
            yield f'{book} ({label}) · chưa xác nhận: {reason}'
    yield from _changes(con, day)


def _result(row, *, milestone=True):
    pnl = 'chưa xác nhận' if row['pnl'] is None else f"{row['pnl']:+,} ({row['return_pct']:+.2f}%)"
    excess = 'chưa rõ' if row['excess'] is None else f"{row['excess']:+,}"
    decision = {'won': 'thắng', 'lost': 'không thắng', 'waiting': 'chưa xếp'}[row['decision']]
    if row['exit_pending']:
        cash = 'chờ tiền' if milestone else 'chưa yêu cầu'
        if row['exit_value'] is not None:
            cash += f" (ước {row['exit_value']:,})"
    else:
        cash = f"đã về {row['final_cash']:,} ngày {row['cash_day']}"
    return (f"{row['book']}: {pnl}, so {row['peer'] or 'chuẩn'} {excess} · {decision}"
            f" · khả dụng {row['available']:,} · thoát: {cash}")


def _weekly(con, saturday):
    # Tối thứ Bảy hoặc lần chạy bù đầu tiên. Chỉ lấy đúng ngày mốc, không
    # thay bằng ngày định giá gần nhất. Tiền về cập nhật đến lúc gửi.
    rows = con.execute('''
        SELECT DISTINCT run_id, day,
               (started_at AT TIME ZONE 'Asia/Ho_Chi_Minh')::DATE AS opened,
               rules ->> 'window' AS cohort
        FROM sim_runs JOIN sim_daily USING (run_id)
        WHERE mode='trial' AND day BETWEEN ? AND ?
        ORDER BY day DESC, cohort DESC, run_id DESC
    ''', [saturday - timedelta(days=6), saturday]).fetchall()
    if not rows:
        return
    lines = [f'Mô phỏng · tuần đến {saturday} · lãi/lỗ giữ và chênh chuẩn (VND)']
    reported = False
    for age in performance.MILESTONES:
        match = next((r for r in rows if (r[1] - r[2]).days == age), None)
        if not match:
            lines.append(f'D+{age}: chưa có mốc chốt trong tuần')
            continue
        run_id, day, opened, _ = match
        lines.append(f'D+{age} · mở {opened}, chốt {day}')
        lines.extend(_result(r) for r in performance.summary(con, run_id, day)
                     if r['decision'] != 'control')
        reported = True
    if not reported:
        # Tuần đầu chưa có bản sao tất toán; vẫn báo số dư thực của sổ mới.
        run_id, day, opened, _ = rows[0]
        lines.append(f'Tạm tính · mở {opened}, chốt {day}')
        lines.extend(_result(r, milestone=False) for r in performance.summary(con, run_id, day)
                     if r['decision'] != 'control')
    return '\n'.join(lines)


def publish(con, now: datetime, issues: list[str], *, send=notify.send) -> int:
    """Gửi sự kiện mới, trả số bản tin; lỗi gửi không đánh dấu thành công."""
    if now.tzinfo is None:
        raise ValueError('Cần giờ có múi giờ')
    now = now.astimezone(VN)
    if now.hour < 15:
        return 0
    day = now.date()
    saturday = day - timedelta(days=(day.weekday() - 5) % 7)
    weekly = f'week:{saturday}'
    con.execute('''CREATE TABLE IF NOT EXISTS sim_alerts (
        event_id VARCHAR PRIMARY KEY, sent_at TIMESTAMPTZ NOT NULL)''')
    sent = {key for key, in con.execute('''
        SELECT event_id FROM sim_alerts WHERE event_id=? OR starts_with(event_id, ?)
    ''', [weekly, f'{day}:']).fetchall()}

    def deliver(keys, text):
        try:
            send(text)
        except (KeyError, RuntimeError, requests.RequestException):
            # Không đưa URL Telegram chứa token vào log workflow.
            raise RuntimeError('Không gửi được thông báo mô phỏng qua Telegram') from None
        con.execute('INSERT INTO sim_alerts SELECT unnest(?), ?', [keys, now])

    count = 0
    title = f'Mô phỏng · {day} VN'
    keys, text = [], title
    for line in sorted(set(_daily(con, day, issues))):
        key = f'{day}:{line}'
        if key in sent:
            continue
        # Chia ở ranh giới sự kiện để lần chạy bù không lặp phần đã gửi.
        if keys and len(text) + len(line) + 1 > notify.LIMIT:
            deliver(keys, text)
            count += 1
            keys, text = [], title
        keys.append(key)
        text += '\n' + line
    if keys:
        deliver(keys, text)
        count += 1
    if weekly not in sent:
        message = _weekly(con, saturday)
        if message:
            deliver([weekly], message)
            count += 1
    return count
