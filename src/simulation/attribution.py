"""Đối soát một ảnh sổ đã chốt, không đọc lại bảng giá hay trạng thái lệnh hiện tại."""
from collections import Counter, defaultdict
from datetime import date
import json

from .model import VN


def _unit(asset):
    if asset in ('VFF', 'VEOF'):
        return 'CCQ', 100
    if asset == 'E1VFVN30':
        return 'CCQ', 1
    if asset in ('SJC', 'PNJ_RING'):
        return 'chỉ', 1
    if asset.startswith('ACB:'):
        return 'VND gốc', 1
    return 'CP', 1


def _date(value):
    return date.fromisoformat(value) if value else None


def _position(lot, mark, day, errors):
    asset, meta = lot['asset'], lot['meta']
    unit, scale = _unit(asset)
    units = lot['units']
    rights = meta.get('stock_rights', [])
    pending = sum(r['units'] for r in rights)
    as_of, value = _date(mark['as_of']), mark['value']
    available = _date(meta.get('available_on')) if units else None
    rate_day = _date(meta.get('opened')) if units else None
    restrictions = []
    if lot['side']:
        restrictions.append('Chờ mua' if lot['side'] == 'BUY' else 'Chờ bán')
    if lot['order'].get('deal_date'):
        restrictions.append(f"Kỳ {lot['order']['deal_date']}, NAV {lot['order']['nav_date']}")
    if available and available > day:
        restrictions.append(f'Chỉ bán từ {available}')
    if rate_day:
        restrictions.append(f"Chi trả {meta['payable']}; rút sớm tính lại lãi")
    for right in rights:
        restrictions.append(f"Chờ {right['units']} {unit} ngày {right['due']}")
    if meta.get('retry_entry'):
        restrictions.append('Chờ thử mua lại')
    if mark['warning']:
        restrictions.append(mark['warning'])

    price = None
    if value is None or ((units or pending) and not as_of):
        errors.append(f"{asset} · {lot['key']}: thiếu định giá vị thế")
    elif units or pending:
        if rate_day:
            if value != units + meta['accrued_interest_vnd']:
                errors.append(f"{asset} · {lot['key']}: gốc và lãi dự chi không khớp định giá")
        elif scale == 100:
            # Ảnh sổ chỉ có tổng giá trị đã làm tròn VND, không lưu NAV gốc.
            price = value * scale / units
            restrictions.append('NAV suy ra từ giá trị đã làm tròn')
        else:
            price = meta.get('close', value // (units + pending))
            if price * (units + pending) != value:
                errors.append(f"{asset} · {lot['key']}: giá và số lượng không khớp định giá")
    claims = lot['receivables']
    return dict(lot_key=lot['key'], asset=asset, quantity=units / scale if scale != 1 else units,
                unit=unit, price=price, as_of=as_of, age_days=(day - as_of).days if as_of else None,
                value=value, exit_value=mark['exit_value'], pending_rights=pending,
                receivable=sum(r['amount'] for r in claims),
                due='; '.join(f"{r['due']}: {r['amount']:,} VND ({r['reason']})" for r in claims),
                reserved=lot['reserved'], available_on=available,
                annual_pct=meta.get('annual_pct') if rate_day else None, rate_as_of=rate_day,
                rate_age_days=(day - rate_day).days if rate_day else None,
                maturity=_date(meta.get('maturity')) if rate_day else None,
                restrictions='; '.join(restrictions))


def _order(event, details, pending, result):
    asset, key = event['asset'], event['lot_key']
    identity = (asset, key, details['side'], details['placed'])
    if event['kind'] == 'order_opened':
        unit, scale = _unit(asset)
        quantity = details.get('requested_units')
        if quantity is not None and scale != 1:
            quantity /= scale
        order = dict(lot_key=key, asset=asset, side=details['side'], placed_at=details['placed'],
                     budget=details['budget'], requested_quantity=quantity, unit=unit,
                     closed_day=None, status='pending', reason='')
        result['orders'].append(order)
        pending[identity] = order
    else:
        order = pending.pop(identity, None)
        if order is None:
            result['errors'].append(f'{asset} · {key}: thiếu lệnh mở')
        else:
            order.update(closed_day=event['day'], status=details['status'], reason=details['reason'])


def _income(row, event, details):
    # Tính từ giao dịch gộp, không lấy phần chênh chưa giải thích được từ tổng sổ.
    # Bán và cổ tức ghi nhận khi phát sinh quyền đòi tiền, không phải khi nhận tiền.
    kind, units = event['kind'], event['units_delta']
    row['fees'] += event['fee']
    row['taxes'] += event['tax']
    if kind in ('equity_buy', 'equity_sell'):
        row['price_pnl'] -= units * details['price']
    elif kind in ('gold_buy', 'gold_sell'):
        row['price_pnl'] -= units * details['bid']
        if kind == 'gold_buy':
            row['spread'] += details['spread']
    elif kind == 'fund_buy':
        # Phần lẻ không đủ mua 0,01 CCQ cũng đã rời tài khoản.
        row['price_pnl'] += event['cash_delta'] + event['fee']
    elif kind == 'fund_sell':
        row['price_pnl'] += details['gross']
    elif kind == 'cash_dividend':
        row['dividends'] += details['gross']
    elif kind in ('deposit_renewed', 'deposit_matured', 'deposit_early_exit'):
        row['interest'] += details['interest_vnd']


def _contribution():
    return dict(price_pnl=0, dividends=0, interest=0, accrued=0, spread=0, fees=0, taxes=0,
                receivable=0)


def _check_fork(carried, cash, units, claims, rights, errors):
    if cash != carried.get('cash'):
        errors.append('Tiền mặt chuyển sang sổ tất toán không khớp sổ gốc')
    if units != carried['units']:
        errors.append('Số lượng chuyển sang sổ tất toán không khớp sổ gốc')
    if claims != carried['claims']:
        errors.append('Khoản phải thu chuyển sang sổ tất toán không khớp sổ gốc')
    if rights != carried['rights']:
        errors.append('Quyền chờ về chuyển sang sổ tất toán không khớp sổ gốc')


def _events(con, run_id, book, day, parent, fork):
    # Cắt sổ gốc tại ngày rẽ nhánh; sim_orders biết cả ngày đóng trong tương lai.
    cursor = con.execute('''
        SELECT run_id, day, seq, lot_key, asset, kind, cash_delta, units_delta, fee, tax, details
        FROM sim_ledger WHERE book=? AND ((run_id=? AND day<=?) OR (run_id=? AND day<=?))
        ORDER BY day, run_id=?, seq
    ''', [book, parent, fork, run_id, day, run_id])
    names = [c[0] for c in cursor.description]
    for row in cursor.fetchall():
        yield dict(zip(names, row))


def drilldown(con, run_id: str, book: str, day: date) -> dict:
    """Trả vị thế và đóng góp VND lũy kế, cùng lệnh và bút toán kinh tế đến hết ngày.

    Đơn vị lệnh và vị thế đã quy đổi; units_delta của nhật ký giữ nguyên đơn vị sổ.
    Cổ tức tiền hiển thị trước thuế, quyền cổ phiếu nằm trong giá trị vị thế. Phải
    thu chỉ để đối chiếu. Khi thiếu định giá, không thay đóng góp chưa biết bằng 0.
    """
    errors = []
    result = dict(positions=[], orders=[], events=[], contributions=[], errors=errors)
    snapshot = con.execute('''
        SELECT r.capital, CASE WHEN r.mode='exit' THEN r.parent_id END, r.started_at,
               d.cash, d.reserved, d.receivable,
               d.fees, d.taxes, d.total, d.pnl, d.positions
        FROM sim_daily d JOIN sim_runs r USING (run_id)
        WHERE d.run_id=? AND d.book=? AND d.day=?
    ''', [run_id, book, day]).fetchone()
    if not snapshot:
        errors.append(f'Chưa có ảnh sổ {book} ngày {day}')
        return result
    capital, parent, started, cash, reserved, due, fees, taxes, total, pnl, raw = snapshot
    fork = started.astimezone(VN).date()
    amounts = defaultdict(_contribution)
    pending = {}
    units, claims, rights = Counter(), Counter(), Counter()
    cash_delta = funding = 0
    # So sánh bản sao lúc tách với số dư gốc, không coi số dư mang sang là thu nhập.
    carried = dict(units=Counter(), claims=Counter(), rights=Counter()) if parent else None
    for event in _events(con, run_id, book, day, parent, fork):
        kind, asset, key = event['kind'], event['asset'], event['lot_key']
        details = json.loads(event['details'])
        if kind == 'carry_cash':
            carried['cash'] = event['cash_delta']
            continue
        if kind == 'carry_position':
            carried['units'][asset, key] += event['units_delta']
            for r in details['claims']:
                carried['claims'][asset, key, r['due'], r['reason'], r['amount']] += 1
            for r in details['meta'].get('stock_rights', ()):
                carried['rights'][asset, key, r['id']] += r['units']
            continue
        if details.get('inherited'):
            continue
        if carried is not None and event['run_id'] == run_id:
            _check_fork(carried, cash_delta, units, claims, rights, errors)
            carried = None
        result['events'].append(event)
        _income(amounts[asset], event, details)
        cash_delta += event['cash_delta']
        units[asset, key] += event['units_delta']
        if kind == 'capital':
            funding += event['cash_delta']
        elif kind in ('order_opened', 'order_closed'):
            _order(event, details, pending, result)
        elif kind == 'cash_due':
            claims[asset, key, details['due'], details['reason'], details['amount']] += 1
        elif kind == 'cash_settled':
            claims[asset, key, details['due'], details['reason'], event['cash_delta']] -= 1
        elif kind == 'stock_right':
            rights[asset, key, details['event_id']] += details['pending']
        elif kind == 'stock_dividend':
            rights[asset, key, details['event_id']] -= event['units_delta']

    if carried is not None:
        _check_fork(carried, cash_delta, units, claims, rights, errors)

    unpriced = set()
    for position in json.loads(raw):
        lot, mark = position['lot'], position['mark']
        asset, key, meta = lot['asset'], lot['key'], lot['meta']
        view = _position(lot, mark, day, errors)
        result['positions'].append(view)
        units[asset, key] -= lot['units']
        for r in lot['receivables']:
            claims[asset, key, r['due'], r['reason'], r['amount']] -= 1
        for r in meta.get('stock_rights', ()):
            rights[asset, key, r['id']] -= r['units']
        if lot['side']:
            order = pending.pop((asset, key, lot['side'], lot['placed']), None)
            if not order or order['budget'] != lot['reserved']:
                errors.append(f'{asset} · {key}: lệnh chờ không khớp vị thế')
        row = amounts[asset]
        row['receivable'] += view['receivable']
        if mark['value'] is None:
            unpriced.add(asset)
        elif asset.startswith('ACB:'):
            row['accrued'] += meta.get('accrued_interest_vnd', 0)
        else:
            row['price_pnl'] += mark['value']

    if pending:
        errors.append('Có lệnh chưa đóng nhưng không có vị thế chờ tương ứng')
    for label, diff in [('số lượng', units), ('khoản phải thu', claims), ('quyền chờ về', rights)]:
        for identity, delta in diff.items():
            if delta:
                errors.append(f'{identity[0]} · {identity[1]}: lệch {label} giữa nhật ký và vị thế')
    for label, observed, expected in [
        ('vốn ban đầu', funding, capital), ('tiền mặt', cash_delta, cash),
        ('tiền giữ chỗ', sum(p['reserved'] for p in result['positions']), reserved),
        ('phải thu', sum(r['receivable'] for r in amounts.values()), due),
        ('phí', sum(r['fees'] for r in amounts.values()), fees),
        ('thuế', sum(r['taxes'] for r in amounts.values()), taxes),
    ]:
        if observed != expected:
            errors.append(f'Lệch {label}: đối soát {observed:,}, sổ {expected:,} VND')

    for asset, row in amounts.items():
        if asset in unpriced:
            row['price_pnl'] = row['net'] = None
        else:
            row['net'] = (row['price_pnl'] + row['dividends'] + row['interest'] + row['accrued']
                          - row['spread'] - row['fees'] - row['taxes'])
        row['asset'] = asset
        result['contributions'].append(row)
    if total is None:
        errors.append('Thiếu định giá tổng tài sản')
    elif not unpriced:
        net = sum(r['net'] for r in amounts.values())
        if net != total - capital or (pnl is not None and pnl != net):
            errors.append(f'Tổng đóng góp {net:,} VND không khớp lãi/lỗ của sổ')
    return result
