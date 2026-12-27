"""Mốc theo ngày lịch VN và điều kiện đã về đủ tiền cho từng sổ tất toán."""
import json


def settled(row) -> bool:
    """Dùng cả với ảnh Book.snapshot và dòng sim_daily trên dashboard."""
    if (row['status'] != 'ok' or row['reserved'] or row['receivable']
            or not row['available'] == row['cash'] == row['total']):
        return False
    positions = row['positions']
    if isinstance(positions, str):
        positions = json.loads(positions)
    for position in positions:
        lot = position['lot']
        if (lot['units'] or lot['side'] or lot['reserved'] or lot['order']
                or lot['receivables'] or lot['meta'].get('stock_rights')):
            return False
    return True


def due(con, now, parent=None):
    """Kể cả các đợt tuần đã ngừng chốt trước khi tính tới bản sao."""
    return con.execute('''
        WITH requests AS (
            SELECT r.run_id AS parent, r.run_id || ':D+' || n AS child, d.observed_at AS cutoff
            FROM sim_runs r JOIN sim_trial_days d USING (run_id)
            JOIN (VALUES (7), (14)) AS horizon(n)
              ON d.day = (r.started_at AT TIME ZONE 'Asia/Ho_Chi_Minh')::DATE + n
            WHERE r.mode='trial' AND (? IS NULL OR r.run_id=?) AND d.observed_at<=?
        ), latest AS (
            SELECT d.run_id, d.book, max(day) AS last_day, arg_max(status, day) AS state
            FROM sim_daily d JOIN requests m ON m.child=d.run_id
            GROUP BY d.run_id, d.book
        )
        SELECT DISTINCT m.parent, m.child, m.cutoff
        FROM requests m LEFT JOIN sim_runs c
          ON c.run_id=m.child AND c.mode='exit' AND c.parent_id=m.parent AND c.started_at=m.cutoff
        LEFT JOIN latest l ON l.run_id=m.child
        WHERE c.run_id IS NULL OR (l.last_day<? AND l.state<>'ok')
        ORDER BY m.cutoff, m.parent
    ''', [parent, parent, now, now.date()]).fetchall()
