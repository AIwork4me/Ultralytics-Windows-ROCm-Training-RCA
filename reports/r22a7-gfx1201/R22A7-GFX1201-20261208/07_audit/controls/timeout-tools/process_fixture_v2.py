"""CPU-only process fixture. Every child is created by this test invocation."""
import argparse
from pathlib import Path
import subprocess
import sys
import time

from common import own_process_identity, write_json


def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("--role", choices=["launcher", "trainer", "worker"], required=True)
    p.add_argument("--out-dir", required=True)
    p.add_argument("--lifetime", type=float, default=60)
    p.add_argument("--workers", type=int, default=0)
    p.add_argument("--release-file")
    p.add_argument("--success", action="store_true")
    args = p.parse_args()
    root = Path(args.out_dir)
    root.mkdir(parents=True, exist_ok=True)
    if args.role == "launcher":
        command = [sys.executable, str(Path(__file__).resolve()), "--role", "trainer",
                   "--out-dir", str(root), "--lifetime", str(args.lifetime), "--workers", str(args.workers)]
        if args.success:
            command.append("--success")
        child = subprocess.Popen(command)
        write_json(root / "launcher.json", own_process_identity() | {"trainer_launcher_pid": child.pid})
        if args.release_file:
            while not Path(args.release_file).exists():
                time.sleep(0.02)
            return 0  # Deliberately leave the known child for orphan cleanup test.
        return child.wait()
    if args.role == "trainer":
        children = [subprocess.Popen([sys.executable, str(Path(__file__).resolve()), "--role", "worker",
                                     "--out-dir", str(root / ("worker-" + str(i))), "--lifetime", "60"])
                    for i in range(args.workers)]
        identity = own_process_identity()
        write_json(root / "result.json", identity | {"status": "RUNNING", "created_worker_pids": [p.pid for p in children]})
        time.sleep(args.lifetime)
        if args.success:
            write_json(root / "result.json", identity | {"status": "PASS"})
        return 0
    write_json(root / "worker.json", own_process_identity())
    time.sleep(args.lifetime)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
