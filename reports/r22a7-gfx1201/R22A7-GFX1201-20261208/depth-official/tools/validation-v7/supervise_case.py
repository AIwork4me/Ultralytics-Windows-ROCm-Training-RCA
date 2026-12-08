"""Own one training process tree and optionally interrupt/resume a live checkpoint.

Uses psutil already required by Ultralytics. GPU work remains in train_case.py.
No remote access, environment installation, or other users' process cleanup.
"""
from __future__ import annotations

import argparse
import json
import math
import os
from pathlib import Path
import re
import shutil
import subprocess
import sys
import time
import traceback

from common import ValidationFailure, require_venv, utc, write_json
from process_ownership import same_creation
from supervisor_runtime import run_child


def worker_proof(case_dir, trainer_pid, requested_workers, trainer_created=None):
    detail = Path(case_dir) / "train-detail.json"
    if not detail.is_file():
        return {"status": "NOT_AVAILABLE", "required": requested_workers}
    data = json.loads(detail.read_text(encoding="utf-8"))
    observation = data.get("training_observation", {})
    snapshots = observation.get("worker_snapshots", [])
    peaks = []
    for snapshot in snapshots:
        if snapshot.get("status") != "OBSERVED":
            continue
        rows = snapshot["python_processes"]
        trainers = [row for row in rows if row["pid"] == trainer_pid]
        if len(trainers) != 1:
            continue
        if trainer_created is not None and not same_creation(trainers[0].get("create_time", -1), trainer_created):
            continue
        workers = []
        for row in rows:
            command = " ".join(row.get("cmdline") or [])
            parent = re.search(r"parent_pid\s*=\s*(\d+)", command)
            if row["ppid"] == trainer_pid and "multiprocessing.spawn" in command and "spawn_main" in command and parent and int(parent[1]) == trainer_pid:
                workers.append(row)
        peaks.append({"utc": snapshot["utc"], "count": len({row["pid"] for row in workers}), "workers": workers})
    peak = max(peaks, key=lambda row: row["count"], default={"count": 0, "workers": []})
    actual = observation.get("trainer", {}).get("train_loader_num_workers")
    if requested_workers == 0:
        status = "NOT_REQUESTED"
    else:
        status = "PASS" if actual == requested_workers and peak["count"] >= requested_workers else "FAIL"
    return {"status": status, "required": requested_workers, "actual_train_loader_workers": actual, "peak_single_snapshot": peak, "note": "Only simultaneous direct trainer children with matching spawn parent_pid count; train/val worker roles are not inferred."}


def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("--model", default="yolo26n.pt")
    p.add_argument("--data", required=True)
    p.add_argument("--sample", required=True)
    p.add_argument("--device", type=int)
    p.add_argument("--epochs", type=int, default=3)
    p.add_argument("--imgsz", type=int, default=320)
    p.add_argument("--batch", type=int, default=1)
    p.add_argument("--optimizer", default=None, help="Optional standard optimizer selection; omitted preserves upstream auto")
    p.add_argument("--lr0", type=float, default=None, help="Optional ordinary initial learning rate; omitted preserves upstream default")
    p.add_argument("--warmup-bias-lr", type=float, default=None, help="Optional ordinary warmup bias learning rate; omitted preserves upstream default")
    p.add_argument("--nbs", type=int, default=None, help="Optional standard Ultralytics nominal batch size")
    p.add_argument("--workers", type=int, default=0)
    p.add_argument("--precision", choices=["amp", "fp32", "bf16"], default="amp")
    p.add_argument("--seed", type=int, default=7731)
    p.add_argument("--interrupt-epoch", type=int, default=None, help="Run a genuine interrupted-checkpoint/resume pair")
    p.add_argument("--timeout", type=float, default=3600)
    p.add_argument("--out-dir", required=True)
    args = p.parse_args()
    if any(value is not None and (not math.isfinite(value) or value <= 0) for value in (args.lr0, args.warmup_bias_lr)):
        p.error("lr0 and warmup-bias-lr must be positive finite values when supplied")
    if args.nbs is not None and args.nbs < 1:
        p.error("nbs must be positive")
    require_venv()
    if sys.platform != "win32":
        p.error("native Windows is required")
    if args.interrupt_epoch is not None and not 0 < args.interrupt_epoch < args.epochs:
        p.error("interrupt epoch must be before final epoch")
    root = Path(args.out_dir).resolve()
    root.mkdir(parents=True, exist_ok=False)
    result = {"schema": "rdna4-supervised-case-v2", "status": "RUNNING", "start_utc": utc(), "arguments": vars(args), "stages": []}
    write_json(root / "supervisor-result.json", result)
    try:
        if args.interrupt_epoch:
            interrupted = run_child(args, root, "interrupted", interrupt_epoch=args.interrupt_epoch, worker_proof_fn=worker_proof)
            result["stages"].append(interrupted)
            if interrupted["status"] != "CONTROLLED_INTERRUPTION":
                raise ValidationFailure("CONTROLLED_INTERRUPT_NOT_VERIFIED")
            resumed = run_child(args, root, "resumed", resume=root / "interrupted-source.pt", worker_proof_fn=worker_proof)
            result["stages"].append(resumed)
            if resumed["status"] != "PASS":
                raise ValidationFailure("RESUMED_CHILD_NOT_ACCEPTED")
        else:
            completed = run_child(args, root, "training", worker_proof_fn=worker_proof)
            result["stages"].append(completed)
            if completed["status"] != "PASS":
                raise ValidationFailure("TRAINING_CHILD_NOT_ACCEPTED")
        result["status"] = "PASS"
        return 0
    except Exception as e:
        result.update({"status": "FAIL", "error": repr(e), "traceback": traceback.format_exc()})
        traceback.print_exc()
        return 1
    finally:
        result["end_utc"] = utc()
        write_json(root / "supervisor-result.json", result)
        print(json.dumps({"status": result["status"], "result": str(root / "supervisor-result.json")}), flush=True)


if __name__ == "__main__":
    raise SystemExit(main())
