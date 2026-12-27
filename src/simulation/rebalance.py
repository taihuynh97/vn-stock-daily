"""Đặt lệnh sau khi chốt sổ, không ứng trước tiền bán hay khớp lại lệnh cũ."""
from . import equity, gold, savings
from .book import Book, adapter
from .model import Context, Mark


def _holdings(book, marks):
    held = {}
    for lot, mark in zip(book.lots, marks, strict=True):
        if mark.value is None:
            return None
        if mark.value:
            held[lot.asset] = held.get(lot.asset, 0) + mark.value
    return held


def weights(book: Book, marks: list[Mark]) -> dict[str, int]:
    """Điểm cơ bản; CASH gồm tiền giữ chỗ, tiền chờ về và phần lẻ do làm tròn."""
    held = _holdings(book, marks)
    if held is None:
        return {}
    nav = book.cash + book.receivable + sum(held.values())
    if not nav:
        return {}
    result = {asset: value * 10_000 // nav for asset, value in held.items()}
    result['CASH'] = 10_000 - sum(result.values())
    return result


def _prune(book, marks):
    # Sự kiện vừa tất toán vẫn tham chiếu đúng lô trong nhật ký của ngày.
    for i in reversed(range(len(book.lots))):
        lot = book.lots[i]
        if not (lot.units or lot.side or lot.receivables or lot.meta.get('stock_rights')
                or lot.meta.get('retry_entry') or marks[i].warning):
            del book.lots[i]
            del marks[i]


def _stock(asset):
    return adapter(asset) is equity and asset != 'E1VFVN30'


def _trim(ctx, book, lots, size, price, excess, over_cap, journal):
    # Không bán quá phần dư vì làm tròn, trừ trần cứng cho cổ phiếu đơn lẻ.
    step = size * price
    blocks = max(excess // step, (over_cap + step - 1) // step)
    sold = 0
    for lot in lots:
        if not blocks:
            break
        units = min(lot.units // size, blocks) * size
        if units:
            book.sell(lot, ctx.now, units)
            book.record(lot, 0, journal)
            blocks -= units // size
            sold += units
    return sold


def allocate(ctx: Context, book: Book, marks: list[Mark], target: dict[str, int],
             blocked: set[str], *, purchases_only: bool = False) -> tuple[list[Mark], list, dict]:
    """Tỷ trọng nguyên phần trăm. Gọi sau Book.advance; nối nhật ký trả về vào sổ ngày.

    Mua bù theo thứ tự mục tiêu, chỉ dùng tiền đã về. Bỏ ACB khỏi mục tiêu
    khi không muốn mở sổ mới; không rút sớm hoặc mở thêm khi sổ còn sống.
    """
    if any(type(p) is not int or p < 0 for p in target.values()) or sum(target.values()) > 100:
        raise ValueError('Tỷ trọng phải là phần trăm nguyên không âm, tổng không vượt 100%')
    stocks = {asset for asset, pct in target.items() if _stock(asset) and pct}
    trial = ctx.rules['trial']
    if len(stocks) > trial['max_stocks']:
        raise ValueError('Quá số mã cổ phiếu cho phép')
    journal = []
    detail = dict(nav_vnd=None, buy_vnd={}, sell_units={}, shortfall_vnd={}, skipped={})
    held = _holdings(book, marks)
    if held is None:
        detail['warning'] = 'Chưa đủ giá trị vị thế để phân bổ'
        return marks, journal, detail
    _prune(book, marks)
    nav = book.cash + book.receivable + sum(held.values())
    detail['nav_vnd'] = nav
    cap = nav * trial['stock_pct'] // 100
    goals = {a: min(cap if a in stocks else nav, nav * pct // 100) for a, pct in target.items()}

    lots = {}
    prices = {}
    pending = {}
    skipped = detail['skipped']
    for lot, mark in zip(book.lots, marks, strict=True):
        asset = lot.asset
        if lot.side:
            pending[asset] = lot.reserved
            skipped[asset] = 'Đã có lệnh chờ'
        if not mark.value:
            continue
        lots.setdefault(asset, []).append(lot)
        if mark.warning:
            skipped[asset] = mark.warning
        if adapter(asset) in (equity, gold):
            # Giá trị quyền chưa về đã nằm trong Mark, nhưng chưa thể bán.
            units = lot.units + sum(r['units'] for r in lot.meta.get('stock_rights', ()))
            prices[asset] = mark.value // units

    size = ctx.rules['equity']['lot_size']
    if not purchases_only:
        for asset, value in held.items():
            excess = value - goals.get(asset, 0)
            if excess <= 0 or asset in skipped:
                continue
            if asset not in prices:
                skipped[asset] = 'Không bán trước hạn khi phân bổ'
                continue
            sold = _trim(ctx, book, lots[asset], size if adapter(asset) is equity else 1,
                         prices[asset], excess, value - cap if _stock(asset) else 0, journal)
            if sold:
                detail['sell_units'][asset] = sold
            else:
                skipped[asset] = 'Phần dư hoặc số lượng bán được chưa đủ một lô'

    for asset, goal in goals.items():
        gap = goal - held.get(asset, 0) - pending.get(asset, 0)
        if gap <= 0:
            continue
        product = adapter(asset)
        budget = min(gap, book.available)
        minimum = prices.get(asset, 0) * (size if product is equity else 1)
        if asset in blocked:
            skipped[asset] = 'Chặn mua mới và mua thêm'
        elif product is savings and any(
                adapter(lot.asset) is savings and (lot.units or lot.side) for lot in book.lots):
            skipped[asset] = 'Tiền gửi chưa đáo hạn'
        elif not budget:
            skipped.setdefault(asset, 'Chưa có tiền khả dụng')
        elif budget < minimum:
            skipped.setdefault(asset, 'Chưa đủ một lô theo giá đã biết')
        if asset not in skipped:
            lot = book.buy(asset, budget, ctx.now)
            # Lệnh chứng khoán/vàng chỉ có thể khớp từ ngày sau. Không lấy
            # báo giá tương lai để tính số lượng hoặc phí tại ngày đặt lệnh.
            mark = Mark(0, 0, None) if product in (equity, gold) else product.advance(ctx, lot)
            marks.append(mark)
            if lot.side or lot.units:
                detail['buy_vnd'][asset] = budget
                gap -= budget
            else:
                skipped[asset] = lot.events[-1]['details']['reason']
            book.record(lot, budget, journal)
        if gap:
            detail['shortfall_vnd'][asset] = gap
    return marks, journal, detail
