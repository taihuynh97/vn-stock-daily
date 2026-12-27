"""Lịch chạy tiến: một sổ liên tục và một nhóm mới mỗi tuần đủ dữ liệu."""
from datetime import datetime, timedelta
import json

import yaml

from .. import graham_screen, strategy_assets
from . import admission, engine, portfolio, store
from .evaluation import validate
from .model import Context, VN, closing_day, known_until, stamp

CONFIG = engine.CONFIG.with_name('trials.yml')


def load_trial_rules():
    rules = engine.load_rules()
    spec = yaml.safe_load(CONFIG.read_text(encoding='utf-8'))
    if 'evaluation' in spec:
        validate(spec['evaluation'])
    books = [*rules['benchmarks'], *portfolio.PORTFOLIOS]
    peers = spec['benchmarks']
    whole = ('max_stocks', 'stock_pct', 'neutral_pct', 'bull_pct', 'bear_pct', 'gold_pct')
    if any(type(spec[k]) is not int for k in whole):
        raise ValueError('Số mã và tỷ trọng phải là số nguyên')
    if not (0 < spec['stock_pct'] <= 10 and 0 < spec['max_stocks'] <= 10
            and 0 <= spec['bear_pct'] <= spec['neutral_pct'] <= spec['bull_pct']
            and 0 <= spec['gold_pct'] <= 100 - spec['bull_pct']
            and 0 < spec['min_coverage_pct'] <= 100 and spec['min_breadth_count'] > 0
            and spec['weekly_days'] >= 14
            and 0 <= spec['max_drawdown_pct'] <= 100 and spec['max_cash_days'] >= 0
            and peers.keys() == {*portfolio.LENSES, portfolio.FIXED, portfolio.ADAPTIVE}
            and all(peer in books and peer != name for name, peer in peers.items())):
        raise ValueError('Ngưỡng hoặc tỷ trọng thử không hợp lệ')
    screen = graham_screen.load_config()
    version = '/'.join((spec['version'], screen['version'], rules['version']))
    rules.update(version=version, screen=screen, trial=spec, benchmarks=books)
    return rules


def schedule(con, now: datetime, rules=None):
    if now.tzinfo is None:
        raise ValueError('Cần giờ có múi giờ')
    now = now.astimezone(VN)
    rules = rules if rules is not None else load_trial_rules()
    day = closing_day(now)
    at = stamp(now, day)
    if str(day.year) not in rules['holidays']:
        raise ValueError(f'Chưa có lịch nghỉ {day.year}')
    store.init(con)
    store.atomic(con, engine.refresh_holidays, rules['holidays'])
    strategy_assets.init_assets(con)
    version = rules['version']
    prefix = f'trial:{version}:'
    continuous = prefix + 'long'
    weekly = prefix + at.strftime('%G-W%V')
    existing = con.execute('''
        SELECT r.run_id, r.rules, (r.started_at AT TIME ZONE 'Asia/Ho_Chi_Minh')::DATE AS opened
        FROM sim_runs r JOIN sim_trial_days d USING (run_id) WHERE mode='trial'
        GROUP BY r.run_id, r.rules, r.started_at
        HAVING (r.rules ->> 'window') = 'long' OR max(d.day) < opened +
            CAST(r.rules -> 'trial' ->> 'weekly_days' AS INTEGER)
        ORDER BY opened, r.run_id
    ''').fetchall()
    active = {}
    for name, raw, _ in existing:
        frozen = json.loads(raw)
        # Lịch nghỉ đã được cập nhật riêng ở trên, không tính là đổi luật.
        expected = dict(rules, window=frozen['window'], holidays=frozen['holidays'])
        if frozen['version'] == version and frozen != expected:
            raise ValueError('Cấu hình đã đổi nhưng chưa tăng version; giữ nguyên các sổ cũ')
        active[name] = frozen
    calendar = engine.calendar(rules)
    ctx = Context(con, at, calendar, rules, known_until(now, day))
    late = calendar.missed(day, now)
    market = admission.observe(ctx)
    issues = admission.problems(market)
    cache = {(version, at): market}
    # Chưa có ảnh phiên thì đợi job giá đến sát giờ mở cửa kế tiếp, vì chốt sớm là mất
    # quyết định của ngày đó. Thiếu nguồn khác thì chỉ đợi đến 21:00 rồi chốt phần đã có.
    if issues and calendar.working(day) and not late and (
            market['error'] or now < at.replace(hour=21, minute=0, second=0, microsecond=0)):
        # Chỉ hoãn ngày này; các ngày trước còn sót vẫn hạch toán, không đặt lệnh bù.
        now = known_until(now, day - timedelta(days=1)) - timedelta(microseconds=1)
    elif late and not {continuous, weekly} <= active.keys():
        issues = issues or [f'Phiên sau {day} đã mở cửa, không mở đợt mới']
    elif not issues:
        active.setdefault(continuous, dict(rules, window='long'))
        active.setdefault(weekly, dict(rules, window='week'))
    counts = {}
    for name, frozen in active.items():
        counts[name] = store.atomic(con, engine._advance, name, now, frozen, cache)
    engine.advance_milestones(con, now)
    return counts, issues


def describe(con, run_id):
    row = con.execute('''SELECT day, inputs FROM sim_trial_days
                        WHERE run_id=? ORDER BY day DESC LIMIT 1''', [run_id]).fetchone()
    if not row:
        return
    day, raw = row
    data = json.loads(raw)
    print(f'{run_id} · {day} · tín hiệu: {data["regime"] or "chưa xác nhận"}')
    print('Dữ liệu:', store.encode(data['metrics']))
    rows = con.execute('''
        SELECT r.book, d.action, d.reason, r.target, r.next_review FROM sim_reviews r
        JOIN sim_decisions d USING (run_id, book)
        WHERE r.run_id=? AND r.day=? AND (d.decided_at AT TIME ZONE 'Asia/Ho_Chi_Minh')::DATE=r.day
        ORDER BY r.book
    ''', [run_id, day]).fetchall()
    for book, action, reason, raw_target, due in rows:
        target = json.loads(raw_target)
        allocation = ', '.join(f'{k} {v}%' for k, v in target.items())
        print(f'{book} | {action}: {reason} | {allocation or "Tiền mặt"} | xét lại {due or "—"}')
