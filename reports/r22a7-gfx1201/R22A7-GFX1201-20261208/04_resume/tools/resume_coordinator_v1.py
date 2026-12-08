"""Serial execution of the seven remaining frozen resume specialties.

Each case is attempted once. Native Windows/GPU enforcement and owned cleanup
remain in the existing supervisor. The separate offline auditor is unchanged.
"""
from __future__ import annotations

import argparse
import datetime as dt
import hashlib
import json
import os
from pathlib import Path
import platform
import subprocess
import sys
import traceback


PLAN_SHA256 = "0b9cec611ac93ff47e6ea779beb078464c3efbccadcd535aee6a8ea3dc9122a2"
AUDITOR_SHA256 = "36d59fc6af0bf8027fbd476bac7587dfbd9a5b10ff9dd06285dbdcb31a29e5aa"
ALREADY_COMPLETED = "yolo26n"
REMAINING = ["yolo26n-seg", "yolo26n-sem", "yolo26n-depth", "yolo26n-cls",
             "yolo26n-pose", "yolo26n-obb", "yolo26x"]
AUDIT_PASS = "PASS_RESUME_CORE_AND_RECONSTRUCTED_LR"


def utc():
    return dt.datetime.now(dt.timezone.utc).isoformat()


def digest(path):
    h = hashlib.sha256()
    with Path(path).open("rb") as stream:
        for block in iter(lambda: stream.read(4 * 1024 * 1024), b""):
            h.update(block)
    return h.hexdigest()


def save_json(path, value):
    path = Path(path)
    temporary = path.with_suffix(path.suffix + ".tmp")
    temporary.write_text(json.dumps(value, indent=2, allow_nan=False) + "\n", encoding="utf-8")
    temporary.replace(path)


def reference(path, parse=False):
    path = Path(path)
    row = {"path": str(path), "exists": path.is_file()}
    payload = None
    if row["exists"]:
        row.update(bytes=path.stat().st_size, sha256=digest(path))
        if parse:
            try:
                payload = json.loads(path.read_text(encoding="utf-8-sig"))
                row["reported_status"] = payload.get("status") if isinstance(payload, dict) else None
            except (ValueError, OSError) as error:
                row["parse_error"] = repr(error)
    return row, payload


def receipt_references(case_root):
    paths = ["supervisor-result.json", "interrupted/envelope.json", "interrupted/case/result.json",
             "interrupted/case/interrupt-ready.json", "interrupted/case/training-events.jsonl",
             "resumed/envelope.json", "resumed/case/result.json", "resumed/case/train-detail.json",
             "resumed/case/training-events.jsonl", "resumed/case/independent-eval/result.json"]
    return {name: reference(case_root / name)[0] for name in paths}


def cleanup_evidence(receipt):
    if not isinstance(receipt, dict) or not receipt.get("stages"):
        return "UNCONFIRMED"
    for stage in receipt["stages"]:
        evidence = stage.get("process_exit")
        if not isinstance(evidence, dict) or "survivors_after_cleanup" not in evidence:
            return "UNCONFIRMED"
        if evidence["survivors_after_cleanup"]:
            return "KNOWN_SURVIVORS"
    return "NO_KNOWN_SURVIVORS"


def run_logged(command, cwd, env, stdout, stderr):
    with Path(stdout).open("xb") as out, Path(stderr).open("xb") as err:
        return subprocess.run(command, cwd=cwd, env=env, stdout=out, stderr=err).returncode


def main(argv=None):
    package = Path(__file__).resolve().parent
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--root", type=Path, required=True, help="Windows project root, e.g. C:\\r22a7")
    parser.add_argument("--models", type=Path, required=True)
    parser.add_argument("--out", type=Path, required=True, help="New result root; never reused")
    parser.add_argument("--python", type=Path, help="Defaults to ROOT/venv/Scripts/python.exe")
    parser.add_argument("--harness", type=Path, help="Defaults to ROOT/validation-harness-v3")
    parser.add_argument("--sample", type=Path)
    parser.add_argument("--plan", type=Path, default=package / "resume-specialty-plan-v1.json")
    parser.add_argument("--auditor", type=Path, default=package / "audit_training_events_v1.py")
    parser.add_argument("--audit-python", type=Path, help="Defaults to the training venv Python; no torch imported by audit")
    parser.add_argument("--ids", help="Explicit ordered subset of the remaining seven; default all seven")
    args = parser.parse_args(argv)
    args.root = args.root.resolve()
    args.models = args.models.resolve()
    args.out = args.out.resolve()
    args.python = (args.python or args.root / "venv/Scripts/python.exe").resolve()
    args.harness = (args.harness or args.root / "validation-harness-v3").resolve()
    args.sample = (args.sample or args.root / "venv/Lib/site-packages/ultralytics/assets/bus.jpg").resolve()
    args.audit_python = (args.audit_python or args.python).resolve()
    args.plan = args.plan.resolve()
    args.auditor = args.auditor.resolve()
    args.out.mkdir(parents=True, exist_ok=False)
    report = {"schema": "rdna4-remaining-resume-coordinator-v1", "status": "RUNNING", "started_utc": utc(),
              "coordinator_environment": {"platform": platform.platform(), "python": sys.version,
                                          "executable": sys.executable},
              "already_completed_excluded": [ALREADY_COMPLETED], "cases": [],
              "gpu_qualification": "DERIVED_ONLY_FROM_CHILD_RECEIPTS_NOT_FROM_COORDINATOR"}
    save_json(args.out / "resume-matrix.json", report)
    current = None
    try:
        if digest(args.plan) != PLAN_SHA256 or digest(args.auditor) != AUDITOR_SHA256:
            raise ValueError("Frozen plan or auditor digest mismatch")
        plan = json.loads(args.plan.read_text(encoding="utf-8"))
        inventory = {row["id"]: row for row in plan["cases"]}
        selected = args.ids.split(",") if args.ids else list(REMAINING)
        if not selected or len(selected) != len(set(selected)) or any(key not in REMAINING for key in selected):
            raise ValueError("IDs must be unique remaining cases; completed yolo26n detect is excluded")
        if [key for key in inventory if key != ALREADY_COMPLETED] != REMAINING:
            raise ValueError("Frozen plan inventory differs from the reviewed remaining set")
        supervisor = args.harness / "supervise_case.py"
        for path in [args.python, args.audit_python, supervisor, args.sample]:
            if not path.is_file():
                raise FileNotFoundError(str(path))
        child_env = dict(os.environ)
        child_env.update(plan["common_environment"])
        child_env["YOLO_CONFIG_DIR"] = str(args.root / "settings")
        env_names = ["PYTORCH_CUDA_ALLOC_CONF", "PYTORCH_HIP_ALLOC_CONF", "PYTORCH_ALLOC_CONF",
                     "HIP_VISIBLE_DEVICES", "CUDA_VISIBLE_DEVICES", "ROCR_VISIBLE_DEVICES",
                     "PYTHONNOUSERSITE", "YOLO_AUTOINSTALL", "YOLO_CONFIG_DIR"]
        report.update({"requested_ids": selected, "plan": reference(args.plan)[0],
                       "auditor": reference(args.auditor)[0],
                       "child_environment": {name: child_env.get(name) for name in env_names},
                       "harness_sources": {name: reference(args.harness / name)[0] for name in
                                           ["supervise_case.py", "train_case.py", "common.py", "amp_observer.py",
                                            "process_ownership.py", "supervisor_runtime.py"]}})
        report["cases"] = [{"id": key, "task": inventory[key]["task"], "status": "NOT_RUN",
                            "harness_status_actual": "NOT_RUN", "audit_status_actual": "NOT_RUN"} for key in selected]

        def persist(row=None):
            if row is not None:
                save_json(args.out / (row["id"] + ".coordinator-case.json"), row)
            save_json(args.out / "resume-matrix.json", report)

        persist()
        for current in report["cases"]:
            case = inventory[current["id"]]
            case_root = args.out / case["id"]
            model = args.models / case["model"]
            current.update(started_utc=utc(), case_root=str(case_root), model=case["model"],
                           model_input=reference(model)[0], frozen_parameters={key: case[key] for key in
                               ["dataset", "imgsz", "batch", "nbs", "precision", "epochs", "interrupt_epoch_1based", "workers"]})
            if not model.is_file():
                current.update(status="FAIL_PRECHECK", harness_status_actual="NOT_RUN_MODEL_MISSING",
                               audit_status_actual="NOT_RUN_MODEL_MISSING", finished_utc=utc())
                persist(current)
                continue
            command = [str(args.python), str(supervisor), "--model", str(model), "--data", case["dataset"],
                       "--sample", str(args.sample), "--device", "0", "--epochs", str(case["epochs"]),
                       "--interrupt-epoch", str(case["interrupt_epoch_1based"]), "--imgsz", str(case["imgsz"]),
                       "--batch", str(case["batch"]), "--nbs", str(case["nbs"]), "--workers", str(case["workers"]),
                       "--precision", case["precision"], "--timeout", "3600", "--out-dir", str(case_root)]
            current.update(status="RUNNING_HARNESS", harness_command=command)
            persist(current)
            print("START", case["id"], flush=True)
            try:
                code = run_logged(command, args.models, child_env,
                                  args.out / (case["id"] + ".stdout.raw"), args.out / (case["id"] + ".stderr.raw"))
            except OSError as error:
                current.update(status="FAIL_HARNESS_LAUNCH", harness_status_actual="LAUNCH_ERROR", error=repr(error), finished_utc=utc())
                persist(current)
                continue
            ref, receipt = reference(case_root / "supervisor-result.json", parse=True)
            current.update(status="HARNESS_COMPLETED", harness_exit_code=code, supervisor_receipt=ref,
                           harness_status_actual=receipt.get("status") if isinstance(receipt, dict) else "MISSING_OR_INVALID",
                           raw_evidence=receipt_references(case_root), cleanup_evidence=cleanup_evidence(receipt),
                           harness_logs={"stdout": reference(args.out / (case["id"] + ".stdout.raw"))[0],
                                         "stderr": reference(args.out / (case["id"] + ".stderr.raw"))[0]})
            persist(current)
            inputs = {"events": case_root / "interrupted/case/training-events.jsonl",
                      "resumed-events": case_root / "resumed/case/training-events.jsonl",
                      "resumed-detail": case_root / "resumed/case/train-detail.json",
                      "interrupted-envelope": case_root / "interrupted/envelope.json"}
            audit_output = args.out / (case["id"] + ".audit.json")
            audit_command = [str(args.audit_python), str(args.auditor)]
            for flag, path in inputs.items():
                audit_command += ["--" + flag, str(path)]
            audit_command += ["--epochs", str(case["epochs"]), "--interrupt-epoch", str(case["interrupt_epoch_1based"]),
                              "--out", str(audit_output)]
            current["audit_command"] = audit_command
            before = {name: reference(path)[0] for name, path in inputs.items()}
            if all(row["exists"] for row in before.values()):
                current["status"] = "RUNNING_OFFLINE_AUDIT"
                persist(current)
                try:
                    audit_code = run_logged(audit_command, args.out, child_env,
                                            args.out / (case["id"] + ".audit.stdout.raw"),
                                            args.out / (case["id"] + ".audit.stderr.raw"))
                    audit_ref, audit = reference(audit_output, parse=True)
                    current.update(audit_exit_code=audit_code, audit_receipt=audit_ref,
                                   audit_status_actual=audit.get("status") if isinstance(audit, dict) else "MISSING_OR_INVALID",
                                   audit_logs={"stdout": reference(args.out / (case["id"] + ".audit.stdout.raw"))[0],
                                               "stderr": reference(args.out / (case["id"] + ".audit.stderr.raw"))[0]})
                    if isinstance(audit, dict):
                        current["audit_effective_updates_before"] = audit.get("before", {}).get("effective_updates")
                        current["audit_effective_updates_after"] = audit.get("after", {}).get("effective_updates")
                except OSError as error:
                    current.update(audit_status_actual="LAUNCH_ERROR", audit_error=repr(error))
            else:
                current["audit_status_actual"] = "NOT_RUN_MISSING_INPUT"
            after = {name: reference(path)[0] for name, path in inputs.items()}
            current["audit_inputs_unchanged"] = before == after
            current["audit_inputs"] = after
            passed = (code == 0 and current["harness_status_actual"] == "PASS"
                      and current.get("audit_exit_code") == 0 and current["audit_status_actual"] == AUDIT_PASS
                      and current["audit_inputs_unchanged"] and current["cleanup_evidence"] == "NO_KNOWN_SURVIVORS")
            current.update(status="PASS" if passed else "FAIL", finished_utc=utc())
            persist(current)
            print("END", case["id"], current["status"], current["harness_status_actual"], current["audit_status_actual"], flush=True)
            if current["cleanup_evidence"] != "NO_KNOWN_SURVIVORS":
                report["stop_reason"] = "CLEANUP_UNCONFIRMED_OR_KNOWN_SURVIVORS_REQUIRES_PARENT_REVIEW"
                for row in report["cases"]:
                    if row["status"] == "NOT_RUN":
                        row["status"] = "NOT_RUN_CLEANUP_BLOCKED"
                        persist(row)
                break
        report["status"] = "PASS" if all(row["status"] == "PASS" for row in report["cases"]) else "HAS_FAILURES_OR_INCOMPLETE_CASES"
        return 0 if report["status"] == "PASS" else 1
    except Exception as error:
        report.update(status="FAIL_INFRASTRUCTURE", error=repr(error), traceback=traceback.format_exc())
        if current is not None:
            current.update(status="FAIL_INFRASTRUCTURE", error=repr(error))
            save_json(args.out / (current["id"] + ".coordinator-case.json"), current)
        for row in report["cases"]:
            if row["status"] == "NOT_RUN":
                row["status"] = "NOT_RUN_INFRASTRUCTURE"
                save_json(args.out / (row["id"] + ".coordinator-case.json"), row)
        traceback.print_exc()
        return 1
    finally:
        report["finished_utc"] = utc()
        save_json(args.out / "resume-matrix.json", report)


if __name__ == "__main__":
    raise SystemExit(main())
