"""Sổ cái chỉ nối thêm. Khóa ngày và giao dịch DB bảo vệ khi chạy lại job."""
from contextlib import ExitStack
from datetime import date
import json

from .book import Book
from .model import Lot


def encode(value):
    return json.dumps(value, ensure_ascii=False, allow_nan=False, default=date.isoformat)


def init(con):
    con.execute('''
        CREATE TABLE IF NOT EXISTS sim_runs (
            run_id VARCHAR PRIMARY KEY, mode VARCHAR NOT NULL, parent_id VARCHAR,
            started_at TIMESTAMPTZ NOT NULL, config_version VARCHAR NOT NULL,
            capital BIGINT NOT NULL CHECK (capital>0), rules JSON NOT NULL
        );
        CREATE TABLE IF NOT EXISTS sim_decisions (
            run_id VARCHAR, book VARCHAR, decided_at TIMESTAMPTZ NOT NULL,
            action VARCHAR NOT NULL, budget BIGINT NOT NULL, reason VARCHAR NOT NULL,
            PRIMARY KEY (run_id, book, decided_at)
        );
        CREATE TABLE IF NOT EXISTS sim_ledger (
            run_id VARCHAR, book VARCHAR, day DATE, seq INTEGER,
            lot_key VARCHAR, asset VARCHAR, kind VARCHAR NOT NULL,
            cash_delta BIGINT NOT NULL, units_delta BIGINT NOT NULL,
            fee BIGINT NOT NULL, tax BIGINT NOT NULL, details JSON NOT NULL,
            PRIMARY KEY (run_id, book, day, seq)
        );
        CREATE TABLE IF NOT EXISTS sim_daily (
            run_id VARCHAR, book VARCHAR, day DATE, cutoff TIMESTAMPTZ NOT NULL,
            cash BIGINT NOT NULL, reserved BIGINT NOT NULL, available BIGINT NOT NULL,
            receivable BIGINT NOT NULL, fees BIGINT NOT NULL, taxes BIGINT NOT NULL,
            total BIGINT, exit_value BIGINT, pnl BIGINT, exit_pnl BIGINT,
            status VARCHAR NOT NULL, positions JSON NOT NULL, warnings JSON NOT NULL,
            PRIMARY KEY (run_id, book, day),
            CHECK (available=cash-reserved AND available>=0 AND reserved>=0 AND receivable>=0)
        );
        CREATE TABLE IF NOT EXISTS sim_trial_days (
            run_id VARCHAR, day DATE, observed_at TIMESTAMPTZ NOT NULL,
            inputs JSON NOT NULL, PRIMARY KEY (run_id, day)
        );
        CREATE TABLE IF NOT EXISTS sim_reviews (
            run_id VARCHAR, book VARCHAR, day DATE,
            previous_target JSON NOT NULL, target JSON NOT NULL,
            before_bps JSON NOT NULL, actual_bps JSON NOT NULL, next_review DATE,
            settling BOOLEAN NOT NULL, flags JSON NOT NULL, allocation JSON NOT NULL,
            next_session DATE, PRIMARY KEY (run_id, book, day)
        );
        CREATE VIEW IF NOT EXISTS sim_orders AS
        WITH actions AS (
            SELECT run_id, book, day, lot_key, asset, kind, details,
                   (details ->> 'placed')::TIMESTAMPTZ AS placed_at,
                   details ->> 'side' AS side
            FROM sim_ledger WHERE kind IN ('order_opened','order_closed')
        )
        SELECT o.run_id, o.book, o.lot_key, o.asset, o.side, o.placed_at,
               (o.details ->> 'budget')::BIGINT AS budget, c.day AS closed_day,
               coalesce(c.details ->> 'status', 'pending') AS status,
               c.details ->> 'reason' AS reason
        FROM actions o LEFT JOIN actions c ON c.kind='order_closed'
            AND (o.run_id,o.book,o.lot_key,o.side,o.placed_at)=(c.run_id,c.book,c.lot_key,c.side,c.placed_at)
        WHERE o.kind='order_opened';
    ''')


def atomic(con, operation, *args):
    with ExitStack() as stack:
        con.begin()
        stack.callback(con.rollback)
        result = operation(con, *args)
        con.commit()
        stack.pop_all()
        return result


def _decode(cash, fees, taxes, raw):
    positions = json.loads(raw)
    return positions, Book(cash, [Lot(**p['lot']) for p in positions], fees, taxes)


def restore(con, run_id, book):
    row = con.execute('''
        SELECT cash, fees, taxes, positions FROM sim_daily
        WHERE run_id=? AND book=? ORDER BY day DESC LIMIT 1
    ''', [run_id, book]).fetchone()
    return _decode(*row)


def at_cutoff(con, run_id, cutoff, *, pending_only=False):
    """Khôi phục cùng một lần chốt cho cả nhóm, không lẫn với trạng thái mới nhất."""
    rows = con.execute('''
        SELECT book, cash, fees, taxes, positions FROM sim_daily
        WHERE run_id=? AND cutoff=? AND (NOT ? OR status<>'ok')
    ''', [run_id, cutoff, pending_only]).fetchall()
    return {book: _decode(*row) for book, *row in rows}


def save(con, run_id, book, ctx, capital, result, journal):
    key = [run_id, book, ctx.day]
    if journal:
        entries = [key + [seq, lot.key, lot.asset, event['kind'], event['cash'], event['units'],
                          event['fee'], event['tax'], encode(event['details'])]
                   for seq, (lot, event) in enumerate(journal)]
        con.executemany('INSERT INTO sim_ledger VALUES (?,?,?,?,?,?,?,?,?,?,?,?)', entries)
    confirmed = result['status'] != 'unconfirmed' and not result['reserved']
    pnl = result['total'] - capital if confirmed and result['total'] is not None else None
    exit_pnl = result['exit_value'] - capital if confirmed and result['exit_value'] is not None else None
    con.execute('INSERT INTO sim_daily VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)', key + [
        ctx.now, result['cash'], result['reserved'], result['available'], result['receivable'],
        result['fees'], result['taxes'], result['total'], result['exit_value'], pnl, exit_pnl,
        result['status'], encode(result['positions']), encode(result['warnings']),
    ])
