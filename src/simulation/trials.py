"""Lịch chạy tiến: một sổ liên tục và một nhóm mới mỗi tuần đủ dữ liệu."""
from datetime import datetime
import json

import yaml

from .. import graham_screen, strategy_assets
from . import admission, engine, portfolio, store
from .evaluation import validate
from .model import Context, VN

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
    if now.hour < 15:
        return {}, ['Chưa đóng cửa phiên, không chốt sớm']
    rules = rules if rules is not None else load_trial_rules()
    if str(now.year) not in rules['holidays']:
        raise ValueError(f'Chưa có lịch nghỉ {now.year}')
    store.init(con)
    store.atomic(con, engine.refresh_holidays, rules['holidays'])
    strategy_assets.init_assets(con)
    version = rules['version']
    prefix = f'trial:{version}:'
    continuous = prefix + 'long'
    weekly = prefix + now.strftime('%G-W%V')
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
    ctx = Context(con, now, engine.calendar(rules), rules)
    market = admission.observe(ctx)
    issues = admission.problems(market)
    cache = {(version, now): market}
    # Cho phép chạy lại sau khi job giá/dbt hoặc một nguồn đến trễ. Chốt phần
    # có bằng chứng ở lần dự phòng tối; không khóa ngày từ lần gọi sớm bị lỗi.
    if issues and ctx.calendar.working(ctx.day) and now.hour < 21:
        return {}, issues
    if not issues:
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
