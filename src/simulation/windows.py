"""Kỳ giữ liên tiếp từ sổ đã chốt, không đọc lại thị trường hoặc luật hiện hành."""
from datetime import date, timedelta
import json
from typing import NamedTuple

from .model import VN
from .performance import ACTIVE, period_day

_MONTHS = (0, 1, 3, 6, 12)
_DAY = timedelta(days=1)
_GRACE = 3  # số ngày lịch được lùi khi đúng mốc thiếu định giá xác nhận


class _Point(NamedTuple):
    total: int
    invested: int


def _periods(opened, through, months):
    if not months:
        yield opened, through
        return
    start = opened
    elapsed = months
    while True:
        # Luôn tính từ ngày cấp vốn: 31/1 -> 28/2 -> 31/3, không trôi sang 28/3.
        end = period_day(opened, through, f'{elapsed} tháng')
        if end > through:
            return
        yield start, end
        start = end
        elapsed += months


def _snapshots(con, run_id, started, end, books):
    """Chỉ chuyển ngày giá phân biệt và tín hiệu; không tải cả phễu hay lịch sử lô."""
    opened = started.astimezone(VN).date()
    rows = con.execute('''
        WITH market AS (
            SELECT day, observed_at AS cutoff,
                   CASE WHEN coalesce(inputs->>'error','')=''
                         AND coalesce(inputs->>'breadth_error','')=''
                         AND (NOT json_exists(inputs,'$.metrics.trade_date')
                              OR (inputs->>'$.metrics.trade_date')=day::VARCHAR)
                         AND (NOT json_exists(inputs,'$.metrics.first_seen_at')
                              OR try_cast(inputs->>'$.metrics.first_seen_at' AS TIMESTAMPTZ)<=coalesce(
                                  try_cast(inputs->>'known_at' AS TIMESTAMPTZ), observed_at))
                        THEN inputs->>'regime' END AS regime
            FROM sim_trial_days WHERE run_id=? AND day BETWEEN ? AND ?
        ), points AS (
            SELECT book, day, cutoff, status, total, total-cash-receivable AS invested,
                   json_transform(positions, '[{"mark":{"value":"BIGINT","as_of":"DATE"}}]') AS marks
            FROM sim_daily WHERE run_id=? AND day BETWEEN ? AND ? AND book IN (SELECT unnest(?))
               AND (cutoff AT TIME ZONE 'Asia/Ho_Chi_Minh')::DATE=day AND cutoff>=?
        )
        SELECT book, day, total, invested,
               status, regime
        FROM points JOIN market USING(day, cutoff)
        WHERE total>0 AND invested>=0 AND status IN ('ok','pending')
          AND len(list_filter(marks, p -> p.mark.value IS NULL OR p.mark.value<0
                    OR (p.mark.value>0 AND p.mark.as_of IS NULL) OR p.mark.as_of>day))=0
    ''', [run_id, opened, end, run_id, opened, end, books, started]).fetchall()
    daily = {name: {} for name in books}
    regimes = {}
    for book, day, total, invested, status, regime in rows:
        daily[book][day] = _Point(total, invested)
        if regime in ('bull', 'bear', 'neutral'):
            regimes[day] = regime
    return daily, regimes


def _trading(con, run_id, opened, end, active):
    # Doanh số hai chiều trước phí; bán ghi tại lúc khớp, không ghi lần nữa
    # khi tiền về. Không coi tái tục tự động hay cổ tức là lệnh giao dịch.
    rows = con.execute('''
        WITH trades AS (
            SELECT book, day, kind, cash_delta, abs(units_delta) AS qty, fee, tax,
                   json_transform(details, '{"price":"BIGINT","opening":"BIGINT",
                                             "spread":"BIGINT","gross":"BIGINT"}') AS info
            FROM sim_ledger WHERE run_id=? AND day BETWEEN ? AND ? AND book IN (SELECT unnest(?))
        )
        SELECT book, day, sum(CASE
                   WHEN kind IN ('equity_buy','fund_buy') THEN -cash_delta-fee
                   WHEN kind='equity_sell' THEN qty*info.price
                   WHEN kind='fund_sell' THEN info.gross
                   WHEN kind='gold_buy' THEN -cash_delta
                   WHEN kind='gold_sell' THEN cash_delta+tax
                   WHEN kind IN ('deposit_opened','deposit_matured','deposit_early_exit') THEN qty
                   ELSE 0 END),
               sum(fee+tax+CASE WHEN kind='gold_buy' THEN info.spread
                   WHEN kind IN ('equity_buy','equity_sell') THEN qty*abs(info.price-info.opening)
                   ELSE 0 END)
        FROM trades GROUP BY book, day
    ''', [run_id, opened, end, active]).fetchall()
    return {(book, day): (amount, cost) for book, day, amount, cost in rows}


def _regime(start, holidays, regimes):
    # Chỉ được lùi qua ngày nghỉ, không nhảy qua phiên thiếu tín hiệu.
    while start.weekday() >= 5 or start in holidays:
        start -= _DAY
    return regimes.get(start)


def _paired(daily, book, peer, day):
    """Hai định giá đã xác nhận cùng giờ chốt. Lệnh chờ vẫn tính được tài sản.

    Trạng thái sổ đã kiểm tuổi giá theo lịch từng kênh; không so ngày giá với nhau,
    vì cuối tuần tiền gửi có số ngày mới còn cổ phiếu giữ giá thứ Sáu.
    """
    own, other = daily[book].get(day), daily[peer].get(day)
    if own and other:
        return own, other


def _boundary(daily, book, peer, day, opened):
    # Cùng một hàm cho đầu và cuối kỳ nên hai kỳ liền nhau luôn chung một mốc.
    for back in range(_GRACE + 1):
        at = day - back * _DAY
        if at < opened:
            break
        if pair := _paired(daily, book, peer, at):
            return at, pair
    return None, None


def _window(book, peer, start, end, opened, capital, regime, daily, trades, min_coverage):
    result = dict(book=book, peer=peer, start=start, end=end, regime=regime,
                  valid=False, reason='', return_pct=None, peer_pct=None, excess_pct=None,
                  drawdown_pct=None, turnover_pct=None, cost_vnd=None, exposure_pct=None, coverage_pct=0.0)
    last, closing = _boundary(daily, book, peer, end, opened)
    if start == opened:
        day, base, peer_base = opened, capital, capital
    else:
        first, pair = _boundary(daily, book, peer, start, opened)
        if not pair:
            result['reason'] = f'{start}: thiếu định giá đồng bộ đầu kỳ'
            return result
        day, base, peer_base = first + _DAY, pair[0].total, pair[1].total
    if not closing or last < day:
        result['reason'] = f'{end}: thiếu định giá đồng bộ cuối kỳ'
        return result
    days = (last - day).days + 1
    covered = turnover = costs = balances = 0
    drawdown = exposure = 0.0
    peak = base
    while day <= last:
        amount, cost = trades.get((book, day), (0, 0))
        if amount is None or cost is None:
            result['reason'] = f'{day}: thiếu giá trị giao dịch hoặc chi phí'
            return result
        turnover += amount
        costs += cost
        if pair := _paired(daily, book, peer, day):
            point = pair[0]
            covered += 1
            peak = max(peak, point.total)
            drawdown = max(drawdown, (peak - point.total) / peak)
            balances += point.total
            exposure += point.invested / point.total
        day += _DAY
    result['coverage_pct'] = 100 * covered / days
    if result['coverage_pct'] < min_coverage:
        result['reason'] = f'Chỉ {covered}/{days} ngày có định giá đồng bộ'
        return result
    own = 100 * (closing[0].total - base) / base
    benchmark = 100 * (closing[1].total - peer_base) / peer_base
    result.update(valid=True, return_pct=own, peer_pct=benchmark, excess_pct=own - benchmark,
                  drawdown_pct=100 * drawdown, turnover_pct=100 * turnover * covered / balances,
                  cost_vnd=costs, exposure_pct=100 * exposure / covered)
    return result


def _measure(con, run_id, through, horizons):
    result = {m: [] for m in horizons}
    run = con.execute('''
        SELECT started_at, capital, rules->'$.trial.benchmarks', rules->'holidays',
               coalesce((rules->>'$.trial.evaluation.min_coverage_pct')::DOUBLE, 100)
        FROM sim_runs WHERE run_id=? AND (mode='stress' OR (mode='trial' AND (rules->>'window')='long'))
    ''', [run_id]).fetchone()
    if not run:
        return result
    started, capital, raw_peers, raw_holidays, min_coverage = run
    opened = started.astimezone(VN).date()
    peers = json.loads(raw_peers or '{}')
    active = [name for name in ACTIVE if peers.get(name)]
    if through < opened or not active:
        return result
    periods = {m: list(_periods(opened, through, m)) for m in horizons}
    last = max((spans[-1][1] for spans in periods.values() if spans), default=None)
    if not last:
        return result
    holidays = {date.fromisoformat(f'{year}-{day}')
                for year, days in json.loads(raw_holidays or '{}').items() for day in days}
    books = list(dict.fromkeys(active + [peers[name] for name in active]))
    daily, regimes = _snapshots(con, run_id, started, last, books)
    trades = _trading(con, run_id, opened, last, active)
    for months, spans in periods.items():
        for start, end in spans:
            regime = _regime(start, holidays, regimes)
            for book in active:
                result[months].append(_window(book, peers[book], start, end, opened, capital,
                                              regime, daily, trades, min_coverage))
    return result


def measure(con, run_id: str, through: date, months: int) -> list[dict]:
    """Kỳ đầu [mở, chốt], sau đó (chốt trước, chốt sau]; 0 = từ đầu đến through.

    Mốc thiếu định giá lùi tối đa 3 ngày, không bao giờ lấy ngày sau. Độ phủ là
    phần ngày lịch có định giá đồng bộ; sụt giảm chỉ thấy trên các ngày đó. Vòng
    quay chia doanh số hai chiều cho tài sản cuối ngày bình quân; vốn giải ngân
    gồm cả tiền gửi, không gồm tiền giữ chỗ và phải thu. Chi phí đã nằm trong tổng.
    """
    if months not in _MONTHS:
        raise ValueError('Kỳ đo phải là 0, 1, 3, 6 hoặc 12 tháng')
    return _measure(con, run_id, through, (months,))[months]


def measure_all(con, run_id: str, through: date) -> dict[int, list[dict]]:
    """Đọc một lần cho cả năm kỳ trên dashboard."""
    return _measure(con, run_id, through, _MONTHS)
