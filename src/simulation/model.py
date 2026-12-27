"""Một lô có tối đa một lệnh đang chờ. Số tiền luôn là số nguyên VND."""
from dataclasses import dataclass, field
from datetime import date, datetime, time, timedelta
from decimal import Decimal, ROUND_HALF_UP
from zoneinfo import ZoneInfo

VN = ZoneInfo('Asia/Ho_Chi_Minh')
_OPEN = time(9)
_CLOSED = timedelta(hours=15, minutes=15)  # chừa 15 phút cho nguồn chốt số


# Lịch GitHub trễ nhiều giờ (12/2026). Sổ bám ngày ĐÃ ĐÓNG chứ không theo ngày chạy:
# từ 15:15 hôm nay đến trước 15:15 hôm sau đều là chốt cho hôm nay.
def closing_day(now: datetime) -> date:
    return (now.astimezone(VN) - _CLOSED).date()


def stamp(now: datetime, day: date) -> datetime:
    """Giờ ghi sổ của `day`; chạy qua nửa đêm thì ghi cuối ngày đó."""
    return now.astimezone(VN) if now.astimezone(VN).date() == day else datetime.combine(day, time.max, VN)


def known_until(now: datetime, day: date) -> datetime:
    """Hạn dữ liệu được dùng để định giá `day`. Quyết định còn phải qua Calendar.missed."""
    return min(now.astimezone(VN), datetime.combine(day + timedelta(days=1), time(), VN) + _CLOSED)


def money(value) -> int:
    return int(Decimal(str(value)).quantize(Decimal(1), rounding=ROUND_HALF_UP))


@dataclass(frozen=True)
class Calendar:
    holidays: frozenset[date]

    def working(self, day: date) -> bool:
        return day.weekday() < 5 and day not in self.holidays

    def after(self, day: date, n: int = 1) -> date:
        """n ngày làm việc tiếp theo, không tính ngày gốc."""
        while n > 0:
            day += timedelta(days=1)
            if self.working(day):
                n -= 1
        return day

    def missed(self, day: date, now: datetime) -> bool:
        """Phiên kế tiếp đã mở: đặt lệnh cho `day` lúc này là biết trước giá."""
        return now >= datetime.combine(self.after(day), _OPEN, VN)


@dataclass(frozen=True)
class Context:
    con: object
    now: datetime  # giờ ghi sổ, giờ VN; luôn thuộc ngày đang chốt
    calendar: Calendar
    rules: dict
    known: datetime = None  # dữ liệu kho thấy đến lúc này; mặc định bằng now

    def __post_init__(self):
        if self.known is None:
            object.__setattr__(self, 'known', self.now)

    @property
    def day(self) -> date:
        return self.now.date()


@dataclass(frozen=True)
class Mark:
    # Giá trị đang giữ (không gồm tiền chờ về), ước tính thoát sau phí, ngày giá.
    value: int | None
    exit_value: int | None
    as_of: date | None
    warning: str = ''


@dataclass
class Lot:
    key: str
    asset: str
    units: int = 0
    meta: dict = field(default_factory=dict)
    side: str = ''
    placed: str = ''
    reserved: int = 0
    order: dict = field(default_factory=dict)
    receivables: list = field(default_factory=list)
    events: list = field(default_factory=list, repr=False)

    def request(self, side: str, when: datetime, amount: int = 0):
        if self.side or side not in ('BUY', 'SELL'):
            raise ValueError('Lệnh không hợp lệ hoặc đã có lệnh chờ')
        if side == 'BUY' and (self.units or amount <= 0):
            raise ValueError('Lệnh mua phải có vốn và lô mới')
        if side == 'SELL' and (not self.units or amount):
            raise ValueError('Không có vị thế để bán')
        self.side, self.placed, self.reserved = side, when.isoformat(), amount
        self.order = {}

    def post(self, kind: str, *, cash: int = 0, units: int = 0, fee: int = 0,
             tax: int = 0, **details):
        """cash = biến động tiền tổng đã trừ phí, không gồm khoản phải thu."""
        if self.units + units < 0 or min(fee, tax) < 0:
            raise ValueError('Vị thế hoặc chi phí âm')
        self.units += units
        self.events.append(dict(kind=kind, cash=cash, units=units, fee=fee, tax=tax, details=details))

    def credit(self, amount: int, due: date, reason: str):
        if amount < 0:
            raise ValueError('Khoản phải thu âm')
        self.receivables.append(dict(amount=amount, due=due.isoformat(), reason=reason))

    def finish(self, status: str = 'filled', reason: str = ''):
        if not self.side:
            raise ValueError('Không có lệnh để kết thúc')
        self.post('order_closed', status=status, reason=reason, side=self.side, placed=self.placed)
        self.side, self.placed, self.reserved, self.order = '', '', 0, {}
