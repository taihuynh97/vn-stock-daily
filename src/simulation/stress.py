"""Biến thể chạy tiến cùng đồng hồ với sổ dài hạn, không sửa luật sổ gốc."""


def variants(rules):
    spec = rules['trial']
    if rules['window'] != 'long' or not isinstance(spec.get('evaluation'), dict):
        return
    peers = spec['benchmarks']
    active = peers.keys() & set(rules['benchmarks'])
    if not active:
        return
    selected = active | {peers[name] for name in active}
    books = [name for name in rules['benchmarks'] if name in selected]
    for scenario in ('cost2', 'delay1'):
        child = dict(rules, benchmarks=books, stress=scenario)
        if scenario == 'cost2':
            # Nhân hệ số trước khi áp bước giá, giới hạn vốn và làm tròn.
            # Chênh vàng và biểu phí quỹ động xử lý tại nguồn báo giá.
            for section, fields in (
                ('equity', ('fee_bps', 'slippage_bps', 'sale_tax_bps', 'dividend_tax_bps')),
                ('gold', ('sale_tax_bps',)), ('funds', ('tax_pct',)),
            ):
                child[section] = rules[section].copy()
                for field in fields:
                    child[section][field] *= 2
        yield child


def defer(ctx, lot):
    """Chỉ gọi khi đủ điều kiện gửi lệnh; không đổi khóa placed của lệnh gốc."""
    if ctx.rules.get('stress') != 'delay1' or 'delayed_at' in lot.order:
        return False
    lot.order['delayed_at'] = ctx.now.isoformat()
    lot.post('order_delayed', side=lot.side, placed=lot.placed, delayed_at=lot.order['delayed_at'])
    return True
