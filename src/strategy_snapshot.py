"""Chốt một lần mỗi phiên, độc lập với mart bị ghi đè khi dbt build lại."""
from datetime import date, datetime
import json

from . import graham_screen
from .dq import SchemaError
from .simulation.model import closing_day

# Chỉ lưu các trường phễu sử dụng, không sao chép facts/toàn bộ scorecard.
_FIELDS = sorted((graham_screen.REQUIRED_COLUMNS | set(graham_screen.OUTPUT_COLUMNS))
                 - {"pe_x_pb", "price_to_graham"})
_INPUTS = f"""
    SELECT {', '.join('s.' + col for col in _FIELDS)},
           p.open, p.high, p.low, p.close, p.ref_price, p.volume, p.adj_close, p.ma50,
           d.sessions_1y
    FROM ({graham_screen.INPUT_SQL}) s
    LEFT JOIN fct_price_daily p ON s.symbol=p.symbol AND p.trade_date=?
    LEFT JOIN dim_stock d ON d.symbol=s.symbol
"""


def init_snapshots(con) -> None:
    con.execute("""
        CREATE TABLE IF NOT EXISTS strategy_sessions (
            trade_date DATE PRIMARY KEY, first_seen_at TIMESTAMPTZ NOT NULL,
            config_version VARCHAR NOT NULL, screen_config JSON NOT NULL,
            vnindex_close DOUBLE NOT NULL, vnindex_ma200 DOUBLE, priced_symbols INTEGER
        );
        CREATE TABLE IF NOT EXISTS strategy_screens (
            trade_date DATE, lens VARCHAR, steps JSON, passed JSON, waiting JSON,
            unverifiable JSON, PRIMARY KEY (trade_date, lens)
        )
    """)


def snapshot(con, observed: datetime, day: date | None = None) -> int:
    """Bên gọi quản lý transaction. Chỉ chốt phiên vừa đóng; first_seen_at giữ giờ thật."""
    day = day or closing_day(observed)
    if con.execute("SELECT 1 FROM strategy_sessions WHERE trade_date=?", [day]).fetchone():
        return 0
    if day.weekday() >= 5 or day > closing_day(observed):
        raise SchemaError("Chỉ chốt phiên đã đóng cửa (giờ VN)")
    benchmark = con.execute("""
        SELECT max(trade_date), arg_max(close, trade_date),
               CASE WHEN count(close)=200 THEN avg(close) END
        FROM (SELECT trade_date, close FROM fct_index_daily WHERE index_code='VNINDEX'
              ORDER BY trade_date DESC LIMIT 200)
    """).fetchone()
    if benchmark[0] != day or not benchmark[1] or benchmark[1] <= 0:
        raise SchemaError(f"VNINDEX chưa có giá đóng cửa {day}: {benchmark[0]}")
    # CREATE AS giữ đúng kiểu SQL của kho, kể cả khi cả cột của một phiên NULL.
    con.execute(f"""CREATE TABLE IF NOT EXISTS strategy_inputs AS
                    SELECT ?::DATE AS trade_date, t.* FROM ({_INPUTS}) t LIMIT 0""", [day, day])
    con.execute(f"INSERT INTO strategy_inputs BY NAME SELECT ?::DATE AS trade_date, t.* "
                f"FROM ({_INPUTS}) t", [day, day])
    rows = con.execute("SELECT * FROM strategy_inputs WHERE trade_date=?", [day]).df()
    priced = int(rows["close"].notna().sum())
    if (not priced or rows.symbol.duplicated().any() or rows.price_as_of.max().date() != day
            or not rows["close"].notna().equals(rows.price_as_of.dt.date == day)):
        raise SchemaError("Giá phiên và scorecard không đồng bộ hoặc trùng mã")
    cfg = graham_screen.load_config()
    con.execute("INSERT INTO strategy_sessions VALUES (?,?,?,?,?,?,?)",
                [day, observed, cfg["version"], json.dumps(cfg, ensure_ascii=False),
                 benchmark[1], benchmark[2], priced])
    for lens in ("gia_tri", "tang_truong"):
        result = graham_screen.run(rows, lens, cfg)
        con.execute("INSERT INTO strategy_screens VALUES (?,?,?,?,?,?)", [
            day, lens, json.dumps(result["steps"], ensure_ascii=False),
            json.dumps(result["passed"].symbol.tolist()),
            json.dumps(result["waiting"].symbol.tolist()),
            json.dumps(result["unverifiable"]),
        ])
    return len(rows)
