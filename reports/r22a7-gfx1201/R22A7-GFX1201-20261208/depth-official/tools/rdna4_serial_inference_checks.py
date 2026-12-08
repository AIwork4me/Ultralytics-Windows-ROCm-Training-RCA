"""Execute root-declared independent GPU checks serially, preserving all results.

Root admits the entire plan exclusively. Receipt matching is not a wider product
qualification; physical-device, profile and numeric evidence stays in each worker.
"""
from pathlib import Path
import argparse
import hashlib
import json
import os
import subprocess
import sys
import time


def main():
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument('--plan', type=Path, required=True)
    ap.add_argument('--out', type=Path, required=True)
    args = ap.parse_args()
    if sys.platform != 'win32' or sys.prefix == sys.base_prefix:
        ap.error('Explicit native Windows venv required')
    plan_bytes = args.plan.read_bytes()
    plan = json.loads(plan_bytes)
    args.out.mkdir(parents=True, exist_ok=False)
    (args.out / 'plan.json').write_bytes(plan_bytes)
    report = {'status': 'RUNNING', 'plan_sha256': hashlib.sha256(plan_bytes).hexdigest(), 'pid': os.getpid(),
              'scope': 'Serial declared worker requests; inspect original receipts for exact qualification', 'checks': []}

    def save():
        (args.out / 'checks.json').write_text(json.dumps(report, indent=2) + '\n')

    passed = {}
    save()
    for entry in plan['checks']:
        row = {'id': entry['id'], 'argv': entry['argv'], 'status': 'STARTED'}
        report['checks'].append(row)
        folder = args.out / entry['id']
        folder.mkdir()
        if entry.get('requires') and not passed.get(entry['requires']):
            row['status'] = 'NOT_RUN_DEPENDENCY_FAILED'
            passed[entry['id']] = False
            save()
            continue
        env = dict(os.environ)
        env.update({'YOLO_AUTOINSTALL': 'false', 'YOLO_CONFIG_DIR': str(folder / 'config'),
                    'MPLCONFIGDIR': str(folder / 'mpl'), 'PYTHONNOUSERSITE': '1', 'PYTHONUTF8': '1'})
        started = time.monotonic()
        print('START', entry['id'], flush=True)
        with (folder / 'stdout.raw').open('xb') as so, (folder / 'stderr.raw').open('xb') as se:
            child = subprocess.Popen(entry['argv'], env=env, stdout=so, stderr=se)
            row['pid'] = child.pid
            save()
            row['exit_code'] = child.wait()
        row['elapsed_seconds'] = time.monotonic() - started
        receipt = Path(entry['receipt'])
        if receipt.is_file():
            payload = receipt.read_bytes()
            row['receipt'] = str(receipt)
            row['receipt_sha256'] = hashlib.sha256(payload).hexdigest()
            row['worker_status'] = json.loads(payload.decode('utf-8-sig')).get('status')
        passed[entry['id']] = row['exit_code'] == 0 and row.get('worker_status') == entry['expected_status']
        row['status'] = 'DECLARED_RECEIPT_MATCH' if passed[entry['id']] else 'FAILED_REQUEST_PRESERVED'
        row['streams'] = {f.name: {'bytes': f.stat().st_size, 'sha256': hashlib.sha256(f.read_bytes()).hexdigest()}
                          for f in (folder / 'stdout.raw', folder / 'stderr.raw')}
        save()
        print('END', entry['id'], row['status'], flush=True)
    report['status'] = 'ALL_DECLARED_RECEIPTS_MATCH' if all(passed.values()) else 'HAS_FAILURES_REVIEW_INDIVIDUAL_RECEIPTS'
    save()
    return 0 if all(passed.values()) else 1


if __name__ == '__main__':
    raise SystemExit(main())
