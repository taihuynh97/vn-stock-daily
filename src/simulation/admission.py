"""Điều kiện mở *cùng lúc* các sổ có thể so sánh. Không kiếm giá thay thế."""
from datetime import datetime, timedelta

from ..strategy_assets import FEEDS
from . import funds
from .model import Context, VN, closing_day
from .signals import read_market

ETF = 'E1VFVN30'
RING = 'PNJ_RING'
DEPOSIT = 'ACB:1M'


def _sources(ctx):
    con, known, day = ctx.con, ctx.known, ctx.day
    seen = {}
    # Không lấy lịch sử ETF đã điều chỉnh để chứng minh có phiên giao dịch.
    board = con.execute('''
        SELECT first_seen_at, close, volume FROM raw_etf_prices
        WHERE symbol=? AND price_basis='board' AND trade_date=? AND first_seen_at<=?
        ORDER BY first_seen_at DESC LIMIT 1
    ''', [ETF, day, known]).fetchone()
    if board and board[1] > 0 and board[2] > 0:
        seen[ETF] = board[0].astimezone(VN).isoformat()
    gold = ctx.rules['gold']
    quotes = con.execute('''
        SELECT product, quoted_at, first_seen_at, bid_vnd_chi, ask_vnd_chi
        FROM raw_gold_quotes WHERE quoted_at<=? AND first_seen_at<=? AND region=?
        QUALIFY row_number() OVER (PARTITION BY product ORDER BY quoted_at DESC, first_seen_at DESC)=1
    ''', [ctx.now, known, gold['region']]).fetchall()
    for name, product in gold['products'].items():
        for label, quoted, observed, bid, ask in quotes:
            if label == product and quoted.astimezone(VN).date() == day and 0 < bid <= ask:
                seen[name] = observed.astimezone(VN).isoformat()
    rates = con.execute('''
        SELECT tenor, first_seen_at, annual_pct, min_vnd, tier_max_exclusive_vnd
        FROM raw_deposit_rates WHERE observed_date=? AND first_seen_at<=?
          AND (product=? OR (product='demand' AND tenor='demand'))
        QUALIFY row_number() OVER (PARTITION BY tenor ORDER BY first_seen_at DESC)=1
    ''', [day, known, ctx.rules['savings']['product']]).fetchall()
    for term, observed, pct, minimum, ceiling in rates:
        if not 0 <= pct < 100:
            continue
        if term != 'demand':
            if term.endswith('W') and not minimum:
                continue
            if ctx.rules['savings']['product'] == 'online_lck' and not ceiling:
                continue
        seen['ACB:' + term] = observed.astimezone(VN).isoformat()
    for symbol in ('VFF', 'VEOF'):
        nav = con.execute('''
            SELECT nav_date, first_seen_at, nav_vnd FROM raw_fund_nav
            WHERE symbol=? AND nav_date<=? AND first_seen_at<=?
            ORDER BY nav_date DESC, first_seen_at DESC LIMIT 1
        ''', [symbol, day, known]).fetchone()
        if nav and nav[2] > 0 and day - nav[0] <= timedelta(days=FEEDS['nav:' + symbol][2]):
            seen[symbol + ':NAV'] = nav[1].astimezone(VN).isoformat()
        terms = funds._terms(ctx, symbol, ctx.now)
        if terms and closing_day(datetime.fromisoformat(terms['seen'])) == day:
            seen[symbol + ':terms'] = terms['seen']
    return seen


def observe(ctx: Context) -> dict:
    if not ctx.calendar.working(ctx.day):
        return {'error': 'Ngoài phiên giao dịch', 'sources': {}, 'missing': [],
                'metrics': {}, 'regime': None, 'gates': {}, 'screens': {}, 'breadth_error': ''}
    market = read_market(ctx)
    market['sources'] = _sources(ctx)
    required = {ETF, RING, 'SJC', DEPOSIT, 'ACB:1W', 'ACB:2W', 'ACB:3M', 'ACB:demand',
                'VFF:NAV', 'VFF:terms', 'VEOF:NAV', 'VEOF:terms'}
    market['missing'] = sorted(required - market['sources'].keys())
    return market


def problems(market):
    reasons = [market['error'], market['breadth_error']]
    if market['missing']:
        reasons.append('Thiếu nguồn đúng hạn: ' + ', '.join(market['missing']))
    return [reason for reason in reasons if reason]
