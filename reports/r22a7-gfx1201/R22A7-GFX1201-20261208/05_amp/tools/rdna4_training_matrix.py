"""Run declared official training cases serially; retain every failure unchanged.

Root schedules this whole job exclusively on the target GPU. This coordinator
does not retry, shrink models, change precision, or decide to skip AMP checks.
"""
import argparse
import datetime as dt
import hashlib
import json
from pathlib import Path
import subprocess
import sys


def main():
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--python", required=True)
    ap.add_argument("--harness", type=Path, required=True)
    ap.add_argument("--matrix", type=Path, required=True)
    ap.add_argument("--ids", required=True, help="Comma-separated frozen matrix case IDs")
    ap.add_argument("--models", type=Path, required=True)
    ap.add_argument("--sample", required=True)
    ap.add_argument("--precision", choices=("amp", "fp32"), default="amp")
    ap.add_argument("--nbs", type=int, help="Explicit short-smoke accumulation parameter; omitted means framework default")
    ap.add_argument("--out", type=Path, required=True)
    args = ap.parse_args()
    matrix = json.loads(args.matrix.read_text(encoding="utf-8-sig"))
    inventory = {case["id"]: case for case in matrix["mandatory"]}
    requested = args.ids.split(",")
    if len(requested) != len(set(requested)) or any(key not in inventory for key in requested):
        raise ValueError("Case IDs must be unique members of the frozen mandatory matrix")
    if args.nbs is not None and args.nbs < 1:
        raise ValueError("nbs must be positive")
    args.out.mkdir(parents=True, exist_ok=False)
    report = {"status": "RUNNING", "started_utc": dt.datetime.now(dt.timezone.utc).isoformat(),
              "precision": args.precision, "nbs": args.nbs, "workers": 0,
              "matrix_sha256": hashlib.sha256(args.matrix.read_bytes()).hexdigest(), "cases": []}

    def save():
        (args.out / "matrix.json").write_text(json.dumps(report, indent=2) + "\n", encoding="utf-8")

    save()
    for key in requested:
        case = inventory[key]
        case_root = args.out / key
        command = [args.python, str(args.harness / "supervise_case.py"),
                   "--model", str(args.models / case["model"]), "--data", case["dataset"],
                   "--sample", args.sample, "--device", "0", "--epochs", str(case["training_epochs"]),
                   "--imgsz", str(case["smoke_imgsz"]), "--batch", str(case["default_batch"]),
                   "--workers", "0", "--precision", args.precision,
                   "--timeout", "1800", "--out-dir", str(case_root)]
        if args.nbs is not None:
            command.extend(("--nbs", str(args.nbs)))
        row = {"id": key, "task": case["task"], "model": case["model"],
               "status": "RUNNING", "command": command, "started_utc": dt.datetime.now(dt.timezone.utc).isoformat()}
        report["cases"].append(row)
        save()
        print("START", key, args.precision, flush=True)
        with (args.out / (key + ".stdout.raw")).open("xb") as stdout, (args.out / (key + ".stderr.raw")).open("xb") as stderr:
            completed = subprocess.run(command, cwd=args.models, stdout=stdout, stderr=stderr)
        receipt = case_root / "supervisor-result.json"
        detail = json.loads(receipt.read_text(encoding="utf-8")) if receipt.is_file() else {}
        row.update(exit_code=completed.returncode, receipt=str(receipt),
                   receipt_sha256=hashlib.sha256(receipt.read_bytes()).hexdigest() if receipt.is_file() else None,
                   status="PASS" if completed.returncode == 0 and detail.get("status") == "PASS" else "FAIL",
                   finished_utc=dt.datetime.now(dt.timezone.utc).isoformat())
        if row["status"] == "FAIL":
            row["error"] = detail.get("error", "MISSING_OR_FAILED_RECEIPT")
        save()
        print("END", key, row["status"], flush=True)
    report["finished_utc"] = dt.datetime.now(dt.timezone.utc).isoformat()
    report["status"] = "PASS" if all(row["status"] == "PASS" for row in report["cases"]) else "HAS_FAILURES_REVIEW_EACH_CASE"
    save()
    return 0 if report["status"] == "PASS" else 1


if __name__ == "__main__":
    raise SystemExit(main())
