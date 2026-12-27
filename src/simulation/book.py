"""Số dư sổ = tiền đã về (gồm tiền giữ chỗ) + phải thu + vị thế."""
from dataclasses import asdict, dataclass, field
from datetime import date, datetime

from . import equity, funds, gold, savings
from .model import Context, Lot, Mark


def adapter(asset: str):
    if asset in ('SJC', 'PNJ_RING'):
        return gold
    if asset in ('VFF', 'VEOF'):
        return funds
    if asset in ('ACB:1W', 'ACB:2W', 'ACB:1M', 'ACB:3M'):
        return savings
    if asset == 'E1VFVN30' or (len(asset) == 3 and asset.isascii() and asset.isupper() and asset.isalnum()):
        return equity
    raise ValueError(f'Mã tài sản không hợp lệ: {asset}')


@dataclass
class Book:
    cash: int
    lots: list[Lot] = field(default_factory=list)
    fees: int = 0
    taxes: int = 0

    @property
    def reserved(self):
        return sum(lot.reserved for lot in self.lots)

    @property
    def available(self):
        return self.cash - self.reserved

    @property
    def receivable(self):
        return sum(r['amount'] for lot in self.lots for r in lot.receivables)

    def buy(self, asset: str, amount: int, when: datetime) -> Lot:
        adapter(asset)
        if amount > self.available:
            raise ValueError('Không đủ tiền khả dụng')
        # Số thứ tự có thể lặp sau khi bỏ lô đã tất toán ở lần chốt trước.
        lot = Lot(f'{when.date()}:{len(self.lots) + 1}', asset)
        lot.request('BUY', when, amount)
        lot.post('order_opened', side='BUY', placed=lot.placed, budget=amount)
        self.lots.append(lot)
        return lot

    @staticmethod
    def sell(lot: Lot, when: datetime, units: int | None = None):
        lot.request('SELL', when)
        if units is not None:
            lot.order['units'] = units
        lot.post('order_opened', side='SELL', placed=lot.placed, budget=0,
                 requested_units=lot.units if units is None else units)

    def request_exit(self, when: datetime):
        for lot in self.lots:
            if lot.units and not lot.side:
                self.sell(lot, when)

    @staticmethod
    def _settle(lot: Lot, day: date):
        waiting = []
        for item in lot.receivables:
            if date.fromisoformat(item['due']) <= day:
                lot.post('cash_settled', cash=item['amount'], due=item['due'], reason=item['reason'])
            else:
                waiting.append(item)
        lot.receivables = waiting

    def record(self, lot: Lot, budget: int, journal: list):
        """Chỉ ghi các sự kiện mới, kể cả lệnh sinh sau khi chốt giá."""
        for event in lot.events:
            if event['cash'] < -budget:
                raise ValueError(f'{lot.asset}: chi quá tiền giữ chỗ')
            budget += min(0, event['cash'])
            self.cash += event['cash']
            self.fees += event['fee']
            self.taxes += event['tax']
            journal.append((lot, event))
        lot.events.clear()

    def advance(self, ctx: Context) -> tuple[list[Mark], list]:
        marks, journal = [], []
        for lot in self.lots:
            self._settle(lot, ctx.day)
            prior_claims = len(lot.receivables)
            budget = lot.reserved
            mark = adapter(lot.asset).advance(ctx, lot)
            for claim in lot.receivables[prior_claims:]:
                lot.post('cash_due', **claim)
            self._settle(lot, ctx.day)
            self.record(lot, budget, journal)
            marks.append(mark)
        if self.available < 0:
            raise ValueError('Số dư khả dụng âm')
        return marks, journal

    def snapshot(self, marks: list[Mark]) -> dict:
        positions, warnings = [], []
        for lot, mark in zip(self.lots, marks, strict=True):
            # events đã thuộc sổ cái, không chép lại vào từng ảnh vị thế.
            state = {k: v for k, v in vars(lot).items() if k != 'events'}
            positions.append({'lot': state, 'mark': asdict(mark)})
            if lot.meta.get('retry_entry'):
                warnings.append(f'{lot.asset}: chưa mua được, chờ thử lại')
            if mark.warning:
                warnings.append(f'{lot.asset}: {mark.warning}')
        base = self.cash + self.receivable
        total = None if any(m.value is None for m in marks) else base + sum(m.value for m in marks)
        exiting = None if any(m.exit_value is None for m in marks) else base + sum(m.exit_value for m in marks)
        if any(lot.side == 'BUY' for lot in self.lots):
            exiting = None  # tiền gửi mua quỹ chưa xác định NAV không phải tiền rút được
        pending = any(lot.side or lot.receivables or lot.meta.get('stock_rights') for lot in self.lots)
        status = 'unconfirmed' if warnings or total is None else 'pending' if pending else 'ok'
        return dict(cash=self.cash, reserved=self.reserved, available=self.available,
                    receivable=self.receivable, fees=self.fees, taxes=self.taxes,
                    total=total, exit_value=exiting, status=status, positions=positions,
                    warnings=warnings)
