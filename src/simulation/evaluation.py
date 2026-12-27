"""Kiểm định sổ chạy tiến. Không dựng lại quyết định từ dữ liệu thị trường hôm nay."""
from collections import defaultdict
from datetime import timedelta
import json
from statistics import mean, median

from . import performance
from .milestones import settled
from .model import VN

SCENARIOS = ('cost2', 'delay1')
HORIZONS = (1, 3, 6, 12, 0)


def validate(plan):
    fields = ('train_months', 'validation_months', 'holdout_months', 'min_regimes', 'min_starts',
              'min_coverage_pct')
    if not isinstance(plan, dict) or any(type(plan.get(k)) is not int or plan[k] < 1 for k in fields):
        raise ValueError('Cần số nguyên dương cho các ngưỡng kiểm định')
    if plan['min_coverage_pct'] > 100:
        raise ValueError('Độ phủ tối thiểu không quá 100%')
    if plan['min_regimes'] > min(3, plan['validation_months'] + plan['holdout_months']):
        raise ValueError('Số trạng thái thị trường yêu cầu không khả thi')


def summarize(rows):
    valid = [r for r in rows if r['valid']]
    out = dict(count=len(valid), total=len(rows),
               coverage_pct=mean(r['coverage_pct'] for r in rows) if rows else None)
    if valid:
        gaps = [r['excess_pct'] for r in valid]
        out.update(median_pct=median(gaps), beat_pct=100 * sum(x > 0 for x in gaps) / len(gaps),
                   worst_pct=min(gaps), worst_return_pct=min(r['return_pct'] for r in valid),
                   drawdown_pct=max(r['drawdown_pct'] for r in valid),
                   cost_vnd=sum(r['cost_vnd'] for r in valid),
                   turnover_pct=mean(r['turnover_pct'] for r in valid),
                   exposure_pct=mean(r['exposure_pct'] for r in valid))
    return out


def _passes(rows, limit):
    """None = chưa đủ dữ liệu, khác với False = không đạt."""
    if not rows or not all(r['valid'] for r in rows):
        return None
    return (sum(r['excess_pct'] > 0 for r in rows) * 2 > len(rows)
            and max(r['drawdown_pct'] for r in rows) <= limit)


def walk_forward(months, plan, limit):
    """Mỗi tháng kiểm chứng chỉ dùng các tháng trước nó. Đoạn cuối dùng một quyết định duy nhất."""
    train = plan['train_months']
    split = train + plan['validation_months']
    folds = []
    for index, row in enumerate(months[train:split + plan['holdout_months']], train):
        end = min(index, split)
        past = months[end - train:end]
        folds.append(dict(start=row['start'], end=row['end'], stage='validation' if index < split else 'holdout',
                          train_start=past[0]['start'], locked_at=past[-1]['end'], selected=_passes(past, limit),
                          excess_pct=row['excess_pct'], regime=row['regime']))
    return folds


def _weekly(con, version, capital, opened, through, peers):
    """Độ nhạy ngày mở và thời gian rút, gồm cả kỳ thiếu ảnh hoặc thiếu bản sao tất toán."""
    result = {book: [] for book in peers}
    rows = con.execute('''
        WITH weeks AS (
            SELECT run_id, (started_at AT TIME ZONE 'Asia/Ho_Chi_Minh')::DATE AS opened
            FROM sim_runs WHERE mode='trial' AND (rules ->> 'window')='week'
              AND config_version=? AND capital=?
        ), requests AS (
            SELECT w.*, n, opened+n AS day, w.run_id || ':D+' || n AS child
            FROM weeks w CROSS JOIN (VALUES (7),(14)) AS t(n)
            WHERE opened>=? AND opened+n<=?
        ), cash AS (
            SELECT d.* FROM requests q JOIN sim_runs r
              ON r.run_id=q.child AND r.parent_id=q.run_id AND r.mode='exit'
            JOIN sim_daily d ON d.run_id=r.run_id AND d.day BETWEEN q.day AND ?
            QUALIFY row_number() OVER (PARTITION BY d.run_id,d.book ORDER BY d.day DESC)=1
        )
        SELECT q.opened, q.n, b.book, a.pnl, p.pnl,
               coalesce(a.status='ok' AND p.status='ok' AND a.cutoff=p.cutoff, false) AS paired,
               c.day, c.status, c.total, c.cash, c.reserved, c.receivable, c.available, c.positions
        FROM requests q CROSS JOIN (SELECT unnest(?) AS book, unnest(?) AS peer) b
        LEFT JOIN sim_daily a ON a.run_id=q.run_id AND a.book=b.book AND a.day=q.day
        LEFT JOIN sim_daily p ON p.run_id=q.run_id AND p.book=b.peer AND p.day=q.day
        LEFT JOIN cash c ON c.run_id=q.child AND c.book=b.book
        ORDER BY q.opened, q.n, b.book
    ''', [version, capital, opened, through, through, list(peers), list(peers.values())]).fetchall()
    free_from = {}
    for start, age, book, pnl, peer_pnl, paired, day, *values in rows:
        end = start + timedelta(days=age)
        # Các đợt tuần chồng lấn: chỉ đếm đợt mở sau khi đợt được đếm trước đã kết thúc.
        independent = start >= free_from.get((book, age), start)
        if independent:
            free_from[book, age] = end
        cash = dict(zip(('status', 'total', 'cash', 'reserved', 'receivable', 'available', 'positions'), values))
        known = paired and pnl is not None and peer_pnl is not None
        result[book].append(dict(
            opened=start, age=age, end=end, independent=independent,
            excess_pct=100 * (pnl - peer_pnl) / capital if known else None,
            paid=day is not None and settled(cash), waited=(day - end).days if day else None))
    return result


def _waits(starts, through, limit):
    """(số ngày chờ đã biết, có thiếu bằng chứng). Bản sao còn trong hạn không bị coi là thiếu."""
    waits, missing = [], False
    for w in starts:
        if w['waited'] is not None and (w['paid'] or w['waited'] > limit):
            waits.append(w['waited'])
        elif (through - w['end']).days > limit:
            missing = True
    return waits, missing or not waits


def _stress(months, rows):
    pairs = [(a, b) for a, b in zip(months, rows)
             if (a['start'], a['end']) == (b['start'], b['end']) and a['valid'] and b['valid']]
    stats = summarize([b for _, b in pairs])
    stats['total'] = len(months)
    stats['delta_pct'] = median(b['excess_pct'] - a['excess_pct'] for a, b in pairs) if pairs else None
    return stats, [b for _, b in pairs]


def _assess(months, since, scenarios, starts, through, plan, spec):
    limit = spec['max_drawdown_pct']
    train = plan['train_months']
    split = train + plan['validation_months']
    stop = split + plan['holdout_months']
    folds = walk_forward(months, plan, limit)
    reasons, failed = [], []
    complete = len(months) >= stop
    if not complete:
        reasons.append(f'Mới có {len(months)}/{stop} tháng trọn kỳ')
    if any(not m['valid'] for m in months[:stop]) or not since.get('count'):
        reasons.append('Có tháng thiếu định giá hoặc lịch sử đồng bộ')
    elif since['drawdown_pct'] > limit:
        failed.append(f'Sụt giảm từ đầu vượt {limit}%')

    testing = months[train:stop]
    regimes = {m['regime'] for m in testing if m['valid'] and m['regime']}
    if len(regimes) < plan['min_regimes']:
        reasons.append(f"Mới gặp {len(regimes)}/{plan['min_regimes']} trạng thái thị trường ngoài mẫu")
    chosen = [m for m, f in zip(testing, folds) if f['stage'] == 'validation' and f['selected']]
    holdout = months[split:stop]
    if complete:
        if len(chosen) * 2 <= plan['validation_months'] or _passes(chosen, limit) is False:
            failed.append('Không qua kiểm định cuốn chiếu')
        if folds[-1]['selected'] is False or _passes(holdout, limit) is False:
            failed.append('Không qua đoạn cuối độc lập')
        if _passes([m for m in months[stop:] if m['valid']], limit) is False:
            failed.append('Lợi thế không duy trì sau kiểm định')

    stress = {}
    for name in SCENARIOS:
        stress[name], measured = _stress(testing, scenarios.get(name, [])[train:stop])
        if not measured or len(measured) < len(testing):
            reasons.append('Chưa đủ tháng để thử ' + ('phí gấp đôi' if name == 'cost2' else 'khớp trễ'))
        elif complete and not _passes(measured, limit):
            failed.append('Không bền khi phí gấp đôi' if name == 'cost2' else 'Không bền khi khớp trễ một phiên')

    opening = {}
    for age in performance.MILESTONES:
        sample = [w['excess_pct'] for w in starts if w['independent'] and w['age'] == age]
        known = [x for x in sample if x is not None]
        opening[age] = dict(count=len(known), total=len(sample), median_pct=median(known) if known else None,
                            worst_pct=min(known) if known else None)
        if len(known) < plan['min_starts'] or len(known) * 100 < len(sample) * plan['min_coverage_pct']:
            reasons.append(f"D+{age}: {len(known)}/{len(sample)} đợt mở không chồng lấn đủ dữ liệu, cần ít nhất {plan['min_starts']}")
        elif opening[age]['median_pct'] < 0:
            # Bằng 0 là bình thường: phân bổ cố định trùng chuẩn đến kỳ cân lại đầu tiên.
            failed.append(f'Mở ngày khác: trung vị D+{age} thua chuẩn')

    waits, missing = _waits(starts, through, spec['max_cash_days'])
    if missing:
        reasons.append('Chưa đủ bằng chứng về ngày nhận tiền')
    elif median(waits) > spec['max_cash_days']:
        failed.append(f"Thường nhận tiền chậm hơn {spec['max_cash_days']} ngày")
    return dict(status='pending' if reasons else 'failed' if failed else 'passed', reasons=reasons, failed=failed,
                folds=folds, validation=summarize(chosen), holdout=summarize(holdout), stress=stress,
                opening=opening, worst_wait=max(waits, default=None))


def fit(row, through, max_loss, cash_days):
    """Bộ lọc cá nhân theo ca xấu nhất đã thấy. Không đổi kết quả kiểm định đã khóa."""
    since = row['horizons'][0]
    if since.get('drawdown_pct', 0) > max_loss:
        return 'Vượt mức chịu lỗ'
    waits, missing = _waits(row['starts'], through, cash_days)
    if any(w > cash_days for w in waits):
        return 'Từng quá hạn cần tiền'
    if not since['count'] or missing:
        return 'Thiếu bằng chứng'
    return 'Trong giới hạn đã thấy'


def evaluate(con, run_id, through=None):
    from .windows import measure, measure_all

    run = con.execute('''SELECT r.config_version, r.capital, r.started_at, r.rules, max(d.day)
        FROM sim_runs r JOIN sim_daily d USING(run_id)
        WHERE r.run_id=? AND r.mode='trial' AND (r.rules ->> 'window')='long'
        GROUP BY ALL''', [run_id]).fetchone()
    if not run:
        raise ValueError('Cần một sổ chiến lược liên tục đã chốt')
    version, capital, started, raw, latest = run
    opened = started.astimezone(VN).date()
    through = through or latest
    if not opened <= through <= latest:
        raise ValueError(f'Ngày đánh giá phải từ {opened} đến {latest}')
    spec = json.loads(raw)['trial']
    plan = spec.get('evaluation')
    report = dict(run_id=run_id, version=version, capital=capital, opened=opened, through=through,
                  plan=plan, books={})
    if not plan:
        report['reason'] = 'Đợt cũ chưa khóa quy tắc kiểm định, không ghép với phiên bản mới.'
        return report
    peers = spec['benchmarks']
    needed = plan['train_months'] + plan['validation_months'] + plan['holdout_months']
    report.update(max_drawdown_pct=spec['max_drawdown_pct'], max_cash_days=spec['max_cash_days'], months=needed,
                  ready_on=performance.period_day(opened, through, f'{needed} tháng'))
    series = {book: {m: [] for m in HORIZONS} for book in peers}
    for horizon, rows in measure_all(con, run_id, through).items():
        for r in rows:
            series[r['book']][horizon].append(r)
    scenarios = {book: defaultdict(list) for book in peers}
    for name in SCENARIOS:
        for r in measure(con, f'{run_id}:{name}', through, 1):
            scenarios[r['book']][name].append(r)
    starts = _weekly(con, version, capital, opened, through, peers)
    for book, peer in peers.items():
        horizons = {m: summarize(series[book][m]) for m in HORIZONS}
        report['books'][book] = dict(
            peer=peer, horizons=horizons, periods=series[book], starts=starts[book],
            **_assess(series[book][1], horizons[0], scenarios[book], starts[book], through, plan, spec))
    return report
