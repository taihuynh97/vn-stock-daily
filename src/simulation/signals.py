"""Tín hiệu sau đóng cửa, chỉ từ ảnh đã biết khi chốt sổ trong ngày."""
from datetime import datetime, time
import json
from itertools import chain
from math import isfinite

import duckdb

from .. import graham_screen
from . import equity
from .book import adapter
from .model import Context, VN

_LENSES = ('gia_tri', 'tang_truong')


def _empty_screen():
    return dict(steps=[], passed=[], waiting=[], unverifiable=[], selected=[],
                gates={}, flags={}, as_of={}, excluded={})


def _screens(ctx, replay):
    if replay:
        # Cấu hình lúc chụp có thể mới hơn luật đã khóa cho đợt này.
        rows = ctx.con.execute('SELECT * FROM strategy_inputs WHERE trade_date=?', [ctx.day]).df()
        screens = {}
        for lens in _LENSES:
            run = graham_screen.run(rows, lens, ctx.rules['screen'])
            screens[lens] = dict(steps=run['steps'], passed=run['passed'].symbol.tolist(),
                                 waiting=run['waiting'].symbol.tolist(), unverifiable=run['unverifiable'])
        return screens

    rows = ctx.con.execute('''
        SELECT lens, steps, passed, waiting, unverifiable
        FROM strategy_screens WHERE trade_date=?
    ''', [ctx.day]).fetchall()
    return {lens: dict(steps=json.loads(steps), passed=json.loads(passed),
                       waiting=json.loads(waiting), unverifiable=json.loads(unknown))
            for lens, steps, passed, waiting, unknown in rows if lens in _LENSES}


def _inputs(ctx, result):
    rules = ctx.rules['trial']
    rows = ctx.con.execute('''
        SELECT symbol, risk_gate, risk_flags, price_as_of, ratio_as_of,
               exchange IN ('HOSE', 'HNX') AND sessions_1y >= ?
                 AND isfinite(avg_turnover_20d) AND avg_turnover_20d >= ? AS liquid,
               price_as_of = trade_date AND isfinite(close) AND close > 0 AS fresh,
               CASE WHEN isfinite(adj_close) AND adj_close > 0 AND isfinite(ma50) AND ma50 > 0
                    THEN adj_close > ma50 END AS above
        FROM strategy_inputs WHERE trade_date=?
    ''', [rules['min_sessions'], rules['min_turnover_vnd'], ctx.day]).fetchall()
    quotes = {}
    universe = covered = positive = priced = 0
    for symbol, gate, flags, price, ratio, liquid, fresh, above in rows:
        if not symbol or symbol in quotes or (price and price > ctx.day) or (ratio and ratio > ctx.day):
            return None
        quotes[symbol] = (gate, flags, price, ratio, liquid, fresh)
        priced += bool(fresh)
        # Không loại mã mất giá/MA khỏi mẫu số kiểm soát độ phủ.
        if liquid:
            universe += 1
            if fresh and above is not None:
                covered += 1
                positive += above
    metrics = result['metrics']
    metrics.update(universe_count=universe, breadth_count=covered, above_ma50=positive,
                   coverage_pct=100 * covered / universe if universe else None,
                   breadth_pct=100 * positive / covered if covered else None)
    if not priced or priced != metrics['priced_symbols']:
        return None
    result['gates'] = {symbol: quote[0] for symbol, quote in quotes.items()}
    return quotes


def _regime(metrics, rules):
    close, ma = metrics['vnindex_close'], metrics['vnindex_ma200']
    count, above = metrics['breadth_count'], metrics['above_ma50']
    if not ma or ma <= 0:
        return None, 'Thiếu trung bình 200 phiên của VN-Index'
    if not count or count < rules['min_breadth_count']:
        return None, 'Không đủ mã đo độ rộng thị trường'
    if metrics['coverage_pct'] < rules['min_coverage_pct']:
        return None, 'Độ phủ giá và MA50 dưới ngưỡng'
    if close > ma and 2 * above > count:
        return 'bull', ''
    if close < ma and 2 * above < count:
        return 'bear', ''
    return 'neutral', ''


def _stock(symbol):
    try:
        return len(symbol) == 3 and adapter(symbol) is equity
    except ValueError:
        return False


def _select(screen, quotes, limit):
    out = _empty_screen()
    out.update(screen)
    for symbol in chain(screen['passed'], screen['waiting'], screen['unverifiable']):
        gate, raw, price, ratio, _, _ = quotes[symbol]
        flags = json.loads(raw) if raw else None
        out['gates'][symbol] = gate
        out['flags'][symbol] = flags
        out['as_of'][symbol] = dict(price_as_of=price.isoformat() if price else None,
                                     ratio_as_of=ratio.isoformat() if ratio else None)
    for symbol in screen['passed']:
        gate, _, _, ratio, liquid, fresh = quotes[symbol]
        if gate != 'qua':
            reason = gate or 'Thiếu cổng rủi ro'
        elif out['flags'][symbol] != [] or not ratio or not fresh:
            reason = 'Thiếu giá phiên, kỳ tỷ số hoặc cờ rủi ro không nhất quán'
        elif not liquid or not _stock(symbol):
            reason = 'Không đủ điều kiện về mã, sàn, lịch sử hoặc thanh khoản'
        elif len(out['selected']) >= limit:
            reason = 'Đủ số vị trí'
        else:
            out['selected'].append(symbol)
            continue
        out['excluded'][symbol] = reason
    return out


def read_market(ctx: Context) -> dict:
    """Phễu rỗng khác với mất ảnh. Thiếu độ rộng chỉ chặn phân bổ thích ứng."""
    rules, cfg = ctx.rules['trial'], ctx.rules['screen']
    metrics = dict(trade_date=ctx.day.isoformat(), first_seen_at=None, version=rules['version'],
                   config_version=cfg['version'], snapshot_config_version=None,
                   vnindex_close=None, vnindex_ma200=None, priced_symbols=None,
                   universe_count=None, breadth_count=None, above_ma50=None,
                   coverage_pct=None, breadth_pct=None)
    missing = f'Thiếu ảnh thị trường phiên {ctx.day} tại giờ chốt'
    result = dict(error=missing, breadth_error=missing, regime=None, gates={}, metrics=metrics,
                  screens={lens: _empty_screen() for lens in _LENSES})
    try:
        session = ctx.con.execute('''
            SELECT first_seen_at, config_version, screen_config, vnindex_close, vnindex_ma200, priced_symbols
            FROM strategy_sessions WHERE trade_date=? AND first_seen_at<=?
        ''', [ctx.day, ctx.known]).fetchone()
        if not session:
            return result
        seen, version, config, close, ma, priced = session
        seen = seen.astimezone(VN)
        if seen < datetime.combine(ctx.day, time(15), VN) or not close or close <= 0 or not isfinite(close):
            return result
        metrics.update(first_seen_at=seen.isoformat(), snapshot_config_version=version,
                       vnindex_close=close, vnindex_ma200=ma if ma and isfinite(ma) else None,
                       priced_symbols=priced)
        quotes = _inputs(ctx, result)
    except (duckdb.CatalogException, duckdb.BinderException):
        return result
    if not quotes:
        result['error'] = result['breadth_error'] = 'Thiếu hoặc sai dữ liệu cổ phiếu của phiên'
        return result

    result['regime'], result['breadth_error'] = _regime(metrics, rules)
    result['error'] = 'Thiếu hoặc sai dữ liệu hai phễu của phiên'
    try:
        replay = version != cfg['version'] or json.loads(config) != cfg
        metrics['screen_source'] = 'strategy_inputs' if replay else 'strategy_screens'
        screens = _screens(ctx, replay)
        if any(not isinstance(field, list) for screen in screens.values() for field in screen.values()):
            return result
        result['screens'] = {lens: _select(screens[lens], quotes, rules['max_stocks'])
                             for lens in _LENSES}
    except (duckdb.CatalogException, duckdb.BinderException, KeyError, TypeError, json.JSONDecodeError):
        return result
    result['error'] = ''
    return result
