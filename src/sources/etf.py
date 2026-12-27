"""ETF VN30: không đưa vào dim_symbols (vũ trụ cổ phiếu của phễu)."""
from datetime import date, timedelta

import pandas as pd

from . import vci
from .http import SourceError

SYMBOL = "E1VFVN30"


def _validate(frame: pd.DataFrame) -> None:
    # Nguồn trả đồng, không phải nghìn đồng. Không coi giá tham chiếu là khớp.
    if frame.empty or frame.time.duplicated().any() or frame.time.isna().any():
        raise SourceError(f"{SYMBOL}: thiếu hoặc trùng phiên")
    valid = (frame.low.ge(1000) & frame.high.lt(1_000_000)
             & frame.open.between(frame.low, frame.high)
             & frame.close.between(frame.low, frame.high) & frame.volume.gt(0))
    if not valid.all():
        raise SourceError(f"{SYMBOL}: OHLCV hoặc đơn vị VND bất thường")


def fetch_board() -> pd.DataFrame:
    board = vci.price_board([SYMBOL])
    fields = {"listing.trading_date": "time", "match.open_price": "open",
              "match.highest": "high", "match.lowest": "low",
              "match.match_price": "close", "match.accumulated_volume": "volume"}
    if (len(board) != 1 or board.iloc[0].get("listing.symbol") != SYMBOL
            or board.iloc[0].get("listing.stock_type") != "ETF"
            or not fields.keys() <= set(board.columns)):
        raise SourceError(f"{SYMBOL}: sai mã, loại hoặc thiếu cột bảng giá")
    frame = board[list(fields)].rename(columns=fields)
    frame["time"] = pd.to_datetime(frame.time, errors="coerce").dt.date
    _validate(frame)
    return frame.assign(symbol=SYMBOL, price_basis="board",
                        source_url=f"{vci.TRADING}/price/symbols/getList")


def fetch_history(end: date) -> pd.DataFrame:
    """Một năm gần nhất để kiểm tra độ phủ. Không dùng thay giá khớp thật."""
    start = end - timedelta(days=365)
    frame = vci.ohlc_history(SYMBOL, start.isoformat(), end.isoformat())
    if frame.empty:
        raise SourceError(f"{SYMBOL}: lịch sử rỗng")
    frame["time"] = frame.time.dt.date
    frame = frame[frame.time.between(start, end)]
    _validate(frame)
    if frame.time.max() != end:
        raise SourceError(f"{SYMBOL}: thiếu nến cuối {end}")
    return frame.assign(symbol=SYMBOL, price_basis="chart_adjusted",
                        source_url=f"{vci.TRADING}/chart/OHLCChart/gap-chart")
