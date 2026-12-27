"""python -m src.simulation {run,trials,report,evaluate,exit} [--run-id ID]"""
import argparse
from datetime import datetime
import json

from dotenv import load_dotenv

from . import evaluation, trials
from .. import warehouse
from .engine import liquidate, run
from .model import VN, closing_day, stamp


def report(con, run_id):
    rows = con.execute('''
        SELECT day, book, available, reserved, receivable, total, exit_value, pnl,
               fees, taxes, status, warnings, positions, cutoff
        FROM sim_daily WHERE run_id=?
        QUALIFY row_number() OVER (PARTITION BY book ORDER BY day DESC)=1
        ORDER BY book
    ''', [run_id]).fetchall()
    if not rows:
        raise ValueError(f'Không có sổ {run_id}')
    latest = max(row[-1] for row in rows).astimezone(VN)
    print(f'{run_id} | {latest:%d/%m/%Y %H:%M} VN | VND, mỗi dòng một sổ ảo')
    print('Sổ          | Khả dụng | Giữ chỗ | Chờ về | Tài sản | Thoát ước tính | Lãi/lỗ | Phí | Thuế | Trạng thái')
    for day, asset, *values, status, warnings, positions, _ in rows:
        if day < latest.date():
            print(f'Đã chốt riêng ngày {day}:', end=' ')
        notes = json.loads(warnings)
        for p in json.loads(positions):
            lot, mark = p['lot'], p['mark']
            if lot['side']:
                notes.append(f"{lot['side']} chờ")
            if 'deal_date' in lot['order']:
                notes.append(f"kỳ {lot['order']['deal_date']}, đợi NAV {lot['order']['nav_date']}")
            meta = lot['meta']
            if lot['units'] and 'maturity' in meta:
                notes.append(f"{meta['annual_pct']}%/năm, đáo hạn {meta['maturity']}")
            elif mark['as_of']:
                notes.append(f"giá {mark['as_of']}")
            if lot['units'] and meta.get('available_on', '') > day.isoformat():
                notes.append(f"bán từ sáng {meta['available_on']}")
            for claim in lot['receivables']:
                notes.append(f"về {claim['due']}")
        amounts = ' | '.join(f'{v:,}' if v is not None else '—' for v in values)
        print(f"{asset:<11} | {amounts} | {status} {'; '.join(notes)}")
    print('Giá trị thoát là ước tính sau chi phí, không phải tiền khả dụng. Chưa xếp hạng khi còn chờ.')


def evaluate(con, run_id):
    if not con.execute("SELECT 1 FROM duckdb_tables() WHERE table_name='sim_runs' LIMIT 1").fetchone():
        print('Kho này chưa có sổ mô phỏng.')
        return
    if not run_id:
        row = con.execute('''SELECT run_id FROM sim_runs WHERE mode='trial' AND (rules ->> 'window')='long'
                             ORDER BY started_at DESC LIMIT 1''').fetchone()
        if not row:
            print('Chưa mở đợt chiến lược dài hạn nào.')
            return
        run_id, = row
    data = evaluation.evaluate(con, run_id)
    print(f"{run_id} | {data['opened']} → {data['through']}")
    if not data['plan']:
        print(data['reason'])
        return
    print(f"Sớm nhất có thể kết luận: {data['ready_on']}. Đạt tiêu chí thử không bảo đảm lợi nhuận sau này.")
    for book, r in data['books'].items():
        month = r['horizons'][1]
        median = f"{month['median_pct']:+.2f} điểm %" if month['count'] else 'chưa có'
        state = {'pending': 'chưa đủ bằng chứng', 'failed': 'không đạt', 'passed': 'đạt tiêu chí thử'}[r['status']]
        print(f"{book} so {r['peer']}: {state} | {month['count']}/{month['total']} tháng đủ dữ liệu, trung vị {median}")
        for note in r['reasons'] + r['failed']:
            print('  - ' + note)


def main():
    parser = argparse.ArgumentParser(description='Chốt hoặc xem các tài khoản đầu tư mô phỏng')
    parser.add_argument('action', choices=['run', 'trials', 'report', 'evaluate', 'exit'])
    parser.add_argument('--run-id')
    parser.add_argument('--target', help='Sổ riêng để tất toán thử')
    parser.add_argument('--notify', action='store_true', help='Gửi thông báo Telegram sau khi chốt trials')
    parser.add_argument('--fallback', action='store_true',
                        help='Lượt theo lịch, có thể chạy trước job giá: không báo thiếu nguồn')
    args = parser.parse_args()
    if args.notify and args.action != 'trials':
        parser.error('Chỉ lệnh trials hỗ trợ --notify')
    if bool(args.target) != (args.action == 'exit'):
        parser.error('Chỉ lệnh exit yêu cầu --target')
    if args.action == 'trials' and args.run_id:
        parser.error('Lệnh trials tự quản lý mã đợt theo phiên bản và tuần')
    load_dotenv()
    with warehouse.get_conn() as con:
        if args.action == 'evaluate':
            evaluate(con, args.run_id)
            return
        args.run_id = args.run_id or 'benchmarks-v1'
        if args.action == 'trials':
            now = datetime.now(VN)
            counts, issues = trials.schedule(con, now)
            if issues:
                print('Chưa mở đợt mới:', '; '.join(issues))
            for name, count in counts.items():
                print(f'{name}: chốt thêm {count} sổ-ngày.')
                if count and name.endswith(':long'):
                    trials.describe(con, name)
            if args.notify:
                from .alerts import publish
                print(f'Telegram: đã gửi {publish(con, stamp(now, closing_day(now)), [] if args.fallback else issues)} tin.')
            return
        if args.action == 'run':
            count = run(con, args.run_id, datetime.now(VN))
            print(f'Chốt thêm {count} sổ-ngày.')
        elif args.action == 'exit':
            liquidate(con, args.run_id, args.target)
        report(con, args.target or args.run_id)
        if args.run_id.startswith('trial:') and args.action != 'exit':
            trials.describe(con, args.run_id)


if __name__ == '__main__':
    main()
