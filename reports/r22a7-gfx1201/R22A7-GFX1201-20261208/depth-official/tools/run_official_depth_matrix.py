"""Serial documented-pretrained-depth recipe matrix; never rewrites original auto results."""
from __future__ import annotations
import argparse
import datetime as dt
import hashlib
import json
import math
from pathlib import Path
import subprocess
import sys
import traceback

ROOT = Path(__file__).resolve().parent


def save_json(path, value):
    temporary = path.with_suffix(path.suffix + ".tmp")
    temporary.write_text(json.dumps(value, indent=2, allow_nan=False) + "\n", encoding="utf-8")
    temporary.replace(path)


def finite_json_number(text):
    value = float(text)
    if not math.isfinite(value):
        raise ValueError("Nonfinite JSON number in supervisor receipt")
    return value


def read_receipt(path):
    reference = {"path": str(path)}
    try:
        reference["exists"] = path.is_file()
        if not reference["exists"]:
            reference["error"] = "SUPERVISOR_RECEIPT_MISSING"
            return None, reference
        data = path.read_bytes()
        reference.update(bytes=len(data), sha256=hashlib.sha256(data).hexdigest())
        payload = json.loads(data.decode("utf-8-sig"), parse_float=finite_json_number, parse_constant=finite_json_number)
        return payload, reference
    except (OSError, ValueError, RecursionError) as error:
        reference["error"] = repr(error)
        return None, reference


def cleanup_evidence(receipt, exit_code):
    """Read-only continuation gate for the original supervisor's known-owned-tree scope."""
    reasons, reported = [], []
    if not isinstance(receipt, dict):
        return {"status": "UNCONFIRMED", "reasons": ["SUPERVISOR_RECEIPT_NOT_VALID_OBJECT"]}
    status = receipt.get("status")
    if status not in ("PASS", "FAIL"):
        reasons.append("SUPERVISOR_STATUS_NOT_FINAL_PASS_OR_FAIL")
    if type(exit_code) is not int or (exit_code == 0) != (status == "PASS"):
        reasons.append("SUPERVISOR_STATUS_EXIT_CODE_MISMATCH")
    if receipt.get("orphan_error") not in (None, ""):
        reported.append("SUPERVISOR_REPORTED_ORPHAN_ERROR")
    if "post_exit_survivors" in receipt:
        if not isinstance(receipt["post_exit_survivors"], list): reasons.append("SUPERVISOR_SURVIVOR_FIELD_NOT_LIST")
        elif receipt["post_exit_survivors"]: reported.append("SUPERVISOR_REPORTED_SURVIVORS")
    stages = receipt.get("stages")
    if not isinstance(stages, list) or not stages:
        reasons.append("STAGES_MISSING_EMPTY_OR_NOT_LIST")
        stages = []
    def list_field(container, key, label):
        if key not in container or not isinstance(container[key], list):
            reasons.append(label + ":MISSING_OR_NONLIST_" + key)
        elif container[key]:
            reported.append(label + ":REPORTED_" + key)
    def termination(container, label):
        if not isinstance(container, dict):
            reasons.append(label + ":CLEANUP_RESPONSE_NOT_OBJECT"); return
        list_field(container, "survivors", label)
        if container.get("status") != "OWNED_TREE_TERMINATED":
            reasons.append(label + ":CLEANUP_NOT_CONFIRMED_TERMINATED")
    for index, stage in enumerate(stages):
        label = "stage_" + str(index)
        if not isinstance(stage, dict):
            reasons.append(label + ":STAGE_NOT_OBJECT"); continue
        if stage.get("status") not in ("PASS", "FAIL", "CONTROLLED_INTERRUPTION"):
            reasons.append(label + ":STAGE_STATUS_NOT_FINAL")
        if status == "PASS" and stage.get("status") != "PASS":
            reasons.append(label + ":TOP_PASS_WITH_NONPASS_FRESH_TRAINING_STAGE")
        if stage.get("orphan_error") not in (None, ""):
            reported.append(label + ":ORPHAN_ERROR_REPORTED")
        list_field(stage, "post_exit_survivors", label)
        evidence = stage.get("process_exit")
        if not isinstance(evidence, dict):
            reasons.append(label + ":PROCESS_EXIT_MISSING_OR_NOT_OBJECT"); continue
        for key in ("survivors_before_cleanup", "survivors_after_cleanup"):
            list_field(evidence, key, label + ".process_exit")
        if "cleanup" not in evidence:
            reasons.append(label + ":CLEANUP_ACTION_FIELD_NOT_REPORTED")
        elif evidence["cleanup"] is not None:
            termination(evidence["cleanup"], label + ".process_exit.cleanup")
        for key in ("termination", "failure_cleanup"):
            if key in stage and stage[key] is not None:
                termination(stage[key], label + "." + key)
    return {"status": "REPORTED_SURVIVOR_OR_ORPHAN" if reported else "UNCONFIRMED" if reasons else "NO_KNOWN_SURVIVORS",
            "reasons": reported + reasons,
            "scope": "Original supervisor known-owned-tree receipt only; not a global process census or cleanup authority"}


def command_for(args, case, recipe):
    return [args.python, str(args.harness / "supervise_case.py"), "--model", str(args.models / case["model"]),
            "--data", case["dataset"], "--sample", args.sample, "--device", "0",
            "--epochs", str(case["training_epochs"]), "--imgsz", str(case["smoke_imgsz"]),
            "--batch", str(recipe["batch"]), "--nbs", str(recipe["nbs"]), "--workers", str(recipe["workers"]),
            "--seed", str(recipe["seed"]), "--precision", recipe["precision"], "--optimizer", recipe["optimizer"],
            "--lr0", str(recipe["lr0"]), "--warmup-bias-lr", str(recipe["warmup_bias_lr"]),
            "--timeout", "1800", "--out-dir", str(args.out / case["id"])]


def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("--python", required=True, help="Existing explicit native-Windows ROCm venv python.exe")
    p.add_argument("--harness", type=Path, required=True)
    p.add_argument("--models", type=Path, required=True)
    p.add_argument("--sample", required=True)
    p.add_argument("--out", type=Path, required=True)
    args = p.parse_args()
    plan_path = ROOT / "official-depth-plan.json"
    plan = json.loads(plan_path.read_text(encoding="utf-8"))
    recipe = plan["recipe"]
    if recipe != {"optimizer": "AdamW", "lr0": 1e-4, "warmup_bias_lr": 1e-4, "precision": "amp",
                  "batch": 1, "nbs": 1, "workers": 0, "seed": 7731, "epochs": 3}:
        raise ValueError("Frozen official fine-tuning smoke recipe differs")
    if [row["size"] for row in plan["cases"]] != list("nsmlx") or any(row["task"] != "depth" for row in plan["cases"]):
        raise ValueError("Expected the separate five-size depth matrix")
    if not Path(args.python).is_file() or not (args.harness / "supervise_case.py").is_file() or not Path(args.sample).is_file():
        raise ValueError("Use existing interpreter/harness/sample files")
    for row in plan["cases"]:
        if not (args.models / row["model"]).is_file(): raise ValueError("Missing existing pretrained weights: " + row["model"])
    args.out.mkdir(parents=True, exist_ok=False)
    now = lambda: dt.datetime.now(dt.timezone.utc).isoformat()
    report = {"schema": "official-pretrained-depth-finetune-results-v2", "recipe_id": plan["recipe_id"],
              "status": "RUNNING", "started_utc": now(), "recipe": recipe,
              "plan_sha256": hashlib.sha256(plan_path.read_bytes()).hexdigest(), "cases": [],
              "scope": "Separate documented pretrained fine-tuning smoke; original generic auto results untouched"}
    def save():
        for case_row in report["cases"]:
            save_json(args.out / (case_row["id"] + ".coordinator-case.json"), case_row)
        save_json(args.out / "matrix.json", report)
    report["cases"] = [{"id": case["id"], "source_case_id": case["source_case_id"], "size": case["size"],
                        "status": "NOT_RUN", "argv": command_for(args, case, recipe)} for case in plan["cases"]]
    def block_remaining(reason):
        report.update(status="STOPPED_CLEANUP_BLOCKED", stop_reason=reason)
        for remaining in report["cases"]:
            if remaining["status"] == "NOT_RUN":
                remaining.update(status="NOT_RUN_CLEANUP_BLOCKED", blocked_reason=reason)
        save()
    row = None
    try:
        save()
        for row in report["cases"]:
            command = row["argv"]
            receipt = args.out / row["id"] / "supervisor-result.json"
            row.update(status="RUNNING", started_utc=now(), receipt={"path": str(receipt)}); save()
            print("START", plan["recipe_id"], row["id"], flush=True)
            with (args.out / (row["id"] + ".stdout.raw")).open("xb") as stdout, (args.out / (row["id"] + ".stderr.raw")).open("xb") as stderr:
                done = subprocess.run(command, cwd=args.models, stdout=stdout, stderr=stderr)
            detail, reference = read_receipt(receipt)
            gate = cleanup_evidence(detail, done.returncode)
            row.update(exit_code=done.returncode, receipt=reference, cleanup_evidence=gate,
                       harness_status_actual=detail.get("status") if isinstance(detail, dict) else None, finished_utc=now())
            if gate["status"] != "NO_KNOWN_SURVIVORS":
                row.update(status="INCONCLUSIVE_CLEANUP_BLOCKED", error=reference.get("error") or "CLEANUP_NOT_ACCEPTED_REQUIRES_ROOT_REVIEW")
                block_remaining("CLEANUP_UNCONFIRMED_OR_REPORTED_SURVIVORS_AFTER_" + row["id"])
                break
            row["status"] = "PASS" if done.returncode == 0 and detail["status"] == "PASS" else "FAIL"
            if row["status"] == "FAIL": row["error"] = detail.get("error", "SUPERVISOR_REPORTED_FAIL")
            save(); print("END", row["id"], row["status"], flush=True)
        if report["status"] != "STOPPED_CLEANUP_BLOCKED":
            report["status"] = "PASS" if all(r["status"] == "PASS" for r in report["cases"]) else "HAS_FAILURES_REVIEW_EACH_CASE"
        return 0 if report["status"] == "PASS" else 1
    except Exception as error:
        report.update(coordinator_error=repr(error), coordinator_traceback=traceback.format_exc())
        if row is not None:
            _, reference = read_receipt(args.out / row["id"] / "supervisor-result.json")
            row.update(status="INCONCLUSIVE_CLEANUP_BLOCKED", error=repr(error), finished_utc=now(),
                       receipt=reference,
                       cleanup_evidence={"status": "UNCONFIRMED", "reasons": ["COORDINATOR_OR_LAUNCH_EXCEPTION"]})
        block_remaining("COORDINATOR_EXCEPTION_REQUIRES_ROOT_REVIEW")
        traceback.print_exc()
        return 1
    finally:
        report["finished_utc"] = now(); save()


if __name__ == "__main__": raise SystemExit(main())
