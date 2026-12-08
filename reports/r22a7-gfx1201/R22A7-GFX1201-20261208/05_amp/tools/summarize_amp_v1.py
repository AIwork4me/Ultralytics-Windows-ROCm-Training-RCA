"""Read-only nano/s AMP evidence summary; no torch/model/checkpoint execution."""
import argparse
import csv
import datetime as dt
import hashlib
import json
import math
from pathlib import Path, PureWindowsPath


COLUMNS = ["cohort", "case_id", "model", "amp_evidence_status", "harness_status_actual",
           "training_detail_status_actual", "case_receipt_status_actual", "evaluation_status_actual",
           "reload_evaluation_audit_status", "complete_case_evidence_status", "cleanup_evidence_status",
           "evaluation_sha_matches_best", "fp16_gpu_activation_calls", "optimizer_step_attempts",
           "effective_sampled_parameter_updates", "natural_overflow_attempts", "verified_overflow_skips",
           "overflow_path_coverage", "finite_loss_batches", "step_events_match_jsonl", "completed_epochs", "actual_batch", "actual_nbs", "device", "gfx",
           "python", "torch", "hip_build", "rocm", "ultralytics", "detail_sha256", "errors"]


def sha(path):
    h = hashlib.sha256()
    with Path(path).open("rb") as stream:
        for chunk in iter(lambda: stream.read(4 * 1024 * 1024), b""):
            h.update(chunk)
    return h.hexdigest()


def read_reference(path):
    path = Path(path)
    ref = {"path": str(path), "exists": path.is_file()}
    payload = None
    if ref["exists"]:
        ref.update(bytes=path.stat().st_size, sha256=sha(path))
        try:
            payload = json.loads(path.read_text(encoding="utf-8-sig"))
            ref["reported_status"] = payload.get("status") if isinstance(payload, dict) else None
        except (OSError, ValueError) as error:
            ref["parse_error"] = repr(error)
    return ref, payload if isinstance(payload, dict) else {}


def finite(value):
    return type(value) in (int, float) and math.isfinite(value)


def model_basename(value):
    return PureWindowsPath(str(value)).name if "\\" in str(value) else Path(str(value)).name


def audit_observation(detail, expected):
    errors = []

    def check(okay, message):
        if not okay:
            errors.append(message)

    observation = detail.get("training_observation", {})
    trainer = observation.get("trainer", {})
    arguments = trainer.get("actual_arguments", {})
    events = observation.get("step_events", [])
    if not isinstance(events, list):
        events = []
        errors.append("Malformed step_events")
    check(observation.get("status") == "PASS", "Observer did not PASS")
    check(observation.get("requested_precision") == "amp", "Requested phase was not FP16 AMP")
    check(observation.get("actual_amp") is True and observation.get("scaler_enabled") is True,
          "AMP or GradScaler was disabled")
    check(arguments.get("amp") is True, "Actual framework amp argument differs from True")
    check(trainer.get("device") == "cuda:0" and trainer.get("parameter_devices") == ["cuda:0"],
          "Trainer/parameters were not on target logical GPU0")
    dtypes = observation.get("activation_dtype_calls", {})
    fp16 = sum(value for key, value in dtypes.items() if ":torch.float16:" in key and key.endswith(":cuda:0"))
    low = sum(value for key, value in dtypes.items() if ":torch.float16:" in key or ":torch.bfloat16:" in key)
    check(fp16 > 0, "No real FP16 target-GPU activations")
    check(low == observation.get("low_precision_activation_calls"), "Low-precision activation count mismatch")
    effective = overflow = verified = 0
    for index, event in enumerate(events):
        if not isinstance(event, dict):
            errors.append("Malformed step event " + str(index))
            continue
        inf = event.get("found_inf", {})
        value = inf.get("value")
        delta = event.get("max_sampled_parameter_delta")
        check(inf.get("status") == "OBSERVED" and finite(value) and value >= 0,
              "Missing found_inf evidence at step " + str(index))
        check(event.get("sample_delta_finite") is True and finite(delta),
              "Non-finite/unobserved parameter delta at step " + str(index))
        derived = (event.get("gradients_finite") is True and inf.get("status") == "OBSERVED"
                   and value == 0 and event.get("sample_delta_finite") is True and finite(delta) and delta > 0)
        check(event.get("effective_update") is derived, "Effective-update flag inconsistent at step " + str(index))
        effective += int(derived)
        if finite(value) and value > 0:
            overflow += 1
            before, after = event.get("scale_before"), event.get("scale_after")
            okay = (event.get("all_parameters_unchanged_on_inf") is True
                    and finite(before) and finite(after) and 0 < after < before
                    and event.get("inf_skip_backoff_verified") is True)
            verified += int(okay)
            check(okay, "Overflow skip/backoff not proved at step " + str(index))
    check(bool(events), "No optimizer attempts")
    check(effective > 0, "No real effective parameter update")
    check(observation.get("optimizer_step_attempts") == len(events), "Optimizer-attempt count mismatch")
    check(observation.get("effective_sampled_parameter_updates") == effective, "Effective-update count mismatch")
    check(observation.get("inf_attempts") == overflow, "Natural overflow count mismatch")
    check(not observation.get("nonfinite_loss_batches"), "Non-finite training loss was observed")
    total, final, start = detail.get("total_epochs"), detail.get("final_epoch"), detail.get("start_epoch")
    completed = final + 1 - start if all(type(value) is int for value in (total, final, start)) else None
    check(type(total) is int and type(final) is int and final + 1 == total, "Training epoch completion is unproved")
    for name, actual in [("expected_epochs", total), ("expected_nbs", arguments.get("nbs")),
                         ("expected_batch", arguments.get("batch"))]:
        if name in expected:
            check(expected[name] == actual, name + " differs from actual args")
    actual_model = model_basename(detail.get("input_model", {}).get("resolved_path", ""))
    if expected.get("model"):
        check(expected["model"] == actual_model, "Model identity differs from manifest")
    return {"amp_evidence_status": "PASS" if not errors else "FAIL", "errors": errors,
            "fp16_gpu_activation_calls": fp16, "optimizer_step_attempts": len(events),
            "effective_sampled_parameter_updates": effective, "natural_overflow_attempts": overflow,
            "verified_overflow_skips": verified,
            "overflow_path_coverage": "EXERCISED_VERIFIED" if overflow and verified == overflow else
                                      "NOT_EXERCISED" if not overflow else "FAILED_VERIFICATION",
            "completed_epochs": completed, "actual_batch": arguments.get("batch"), "actual_nbs": arguments.get("nbs")}


def audit_evaluation(evaluation, detail):
    errors = []
    if evaluation.get("status") != "PASS":
        errors.append("Independent evaluation receipt did not PASS")
    best = detail.get("best_checkpoint", {})
    last = detail.get("last_checkpoint", {})
    for name, checkpoint in [("best", best), ("last", last)]:
        if not (isinstance(checkpoint.get("sha256"), str) and len(checkpoint["sha256"]) == 64
                and finite(checkpoint.get("bytes")) and checkpoint["bytes"] > 0):
            errors.append("Missing saved checkpoint evidence: " + name)
    if not best.get("sha256") or evaluation.get("model", {}).get("sha256") != best.get("sha256"):
        errors.append("Independent reload did not identify the same best.pt SHA256")
    validation = evaluation.get("validation", {})
    observations = validation.get("device_observations", [])
    if not observations or any(row.get("device") != "cuda:0" for row in observations):
        errors.append("Validator target GPU observation missing/different")
    metrics = validation.get("metrics", {})
    if not metrics or not all(finite(value) for value in metrics.values()):
        errors.append("Validation metrics missing/non-finite")
    prediction = evaluation.get("prediction", {})
    tensors = prediction.get("result_tensors", [])
    if (not prediction.get("results_count") or prediction.get("predictor_device") != "cuda:0"
            or not tensors or any(row.get("device") != "cuda:0" or row.get("finite") is not True for row in tensors)):
        errors.append("Predict target-GPU/finite tensor evidence missing")
    return {"reload_evaluation_audit_status": "PASS" if not errors else "FAIL_OR_MISSING", "errors": errors}


def cleanup_status(supervisor):
    stages = supervisor.get("stages", [])
    if not stages:
        return "MISSING_OR_UNCONFIRMED"
    for stage in stages:
        state = stage.get("process_exit", {})
        if "survivors_after_cleanup" not in state:
            return "MISSING_OR_UNCONFIRMED"
        if state["survivors_after_cleanup"]:
            return "KNOWN_SURVIVORS"
    return "NO_KNOWN_SURVIVORS"


def summarize_case(entry, evidence_root):
    case_root = evidence_root / entry.get("case_root", "")

    def path(key, fallback):
        value = Path(entry[key]) if entry.get(key) else fallback
        return value if value.is_absolute() else evidence_root / value

    paths = {"detail": path("detail", case_root / "training/case/train-detail.json"),
             "case_receipt": path("case_receipt", case_root / "training/case/result.json"),
             "supervisor": path("supervisor_receipt", case_root / "supervisor-result.json"),
             "evaluation": path("evaluation_receipt", case_root / "training/case/independent-eval/result.json"),
             "original_evaluation": case_root / "training/case/independent-eval/result.json"}
    refs, payloads = {}, {}
    for name, value in paths.items():
        refs[name], payloads[name] = read_reference(value)
    detail = payloads["detail"]
    row = {"cohort": entry.get("cohort"), "case_id": entry["case_id"], "model": entry.get("model"),
           "harness_status_actual": payloads["supervisor"].get("status", "MISSING_OR_INVALID"),
           "training_detail_status_actual": detail.get("status", "MISSING_OR_INVALID"),
           "case_receipt_status_actual": payloads["case_receipt"].get("status", "MISSING_OR_INVALID"),
           "evaluation_status_actual": payloads["evaluation"].get("status", "MISSING_OR_INVALID"),
           "evaluation_recovery_declared": bool(entry.get("evaluation_receipt")), "evidence": refs,
           "detail_sha256": refs["detail"].get("sha256")}
    if detail:
        try:
            row.update(audit_observation(detail, entry))
        except (KeyError, TypeError, ValueError) as error:
            row.update(amp_evidence_status="FAIL_MALFORMED_EVIDENCE", errors=[repr(error)])
    else:
        row.update(amp_evidence_status="MISSING", errors=["Training detail is missing or malformed"])
    event_path = path("events", case_root / "training/case/training-events.jsonl")
    event_ref = {"path": str(event_path), "exists": event_path.is_file()}
    row["evidence"]["events"] = event_ref
    row["finite_loss_batches"] = None
    row["step_events_match_jsonl"] = False
    if event_ref["exists"]:
        event_ref.update(bytes=event_path.stat().st_size, sha256=sha(event_path))
        events = [json.loads(line) for line in event_path.read_text(encoding="utf-8").splitlines() if line.strip()]
        batches = [item for item in events if item.get("kind") == "batch_end"]
        updates = [item for item in events if item.get("kind") == "scaler_update"]
        reported = detail.get("training_observation", {})
        row["finite_loss_batches"] = sum(item.get("loss_finite") is True for item in batches)
        loss_proved = (bool(batches) and len(batches) == reported.get("batch_count")
                       and row["finite_loss_batches"] == len(batches)
                       and [item.get("batch_count") for item in batches] == list(range(1, len(batches) + 1)))
        fields = ["attempt", "epoch", "batch_count_before_end_callback", "found_inf", "scale_before", "scale_after",
                  "gradients_finite", "max_sampled_parameter_delta", "sample_delta_finite", "effective_update",
                  "all_parameters_unchanged_on_inf", "inf_skip_backoff_verified", "group_learning_rates"]
        comparison = lambda items: [{key: item.get(key) for key in fields} for item in items]
        row["step_events_match_jsonl"] = comparison(updates) == comparison(reported.get("step_events", []))
        if not loss_proved or not row["step_events_match_jsonl"]:
            row["amp_evidence_status"] = "FAIL_BATCH_OR_EVENT_EVIDENCE"
            row["errors"].append("Raw batch loss/counter or scaler-update JSONL differs from training detail")
    elif row["amp_evidence_status"] == "PASS":
        row["amp_evidence_status"] = "MISSING_BATCH_EVENTS"
        row["errors"].append("Raw training-events.jsonl is required for independent finite-loss checks")
    best = detail.get("best_checkpoint", {}).get("sha256")
    evaluated = payloads["evaluation"].get("model", {}).get("sha256")
    row["best_checkpoint_sha256"] = best
    row["evaluation_sha_matches_best"] = bool(best == evaluated) if best and evaluated else None
    evaluation_check = audit_evaluation(payloads["evaluation"], detail)
    row["reload_evaluation_audit_status"] = evaluation_check["reload_evaluation_audit_status"]
    row["errors"].extend(evaluation_check["errors"])
    row["cleanup_evidence_status"] = cleanup_status(payloads["supervisor"])
    environment = payloads["case_receipt"].get("environment", {})
    distributions = environment.get("distributions", {})
    selected = payloads["case_receipt"].get("selected_ordinal")
    physical = next((item for item in payloads["case_receipt"].get("devices", []) if item.get("ordinal") == selected), {})
    row.update(device=physical.get("name", detail.get("training_observation", {}).get("trainer", {}).get("device")),
               gfx=physical.get("gcn_arch_name"), python=environment.get("python"), torch=environment.get("torch"),
               hip_build=environment.get("hip_build"), rocm=distributions.get("rocm"), ultralytics=distributions.get("ultralytics"))
    row["actual_environment"] = {"platform": environment.get("platform"), "executable": environment.get("executable"),
                                  "relevant_environment": environment.get("relevant_environment"),
                                  "identity_scope": "PHYSICAL_DEVICE_RECEIPT" if physical else "LOGICAL_ONLY_OR_MISSING"}
    platform_proved = ("Windows" in str(environment.get("platform")) and "9070 XT" in str(physical.get("name"))
                       and "gfx1201" in str(physical.get("gcn_arch_name")) and bool(environment.get("hip_build")))
    normal = (row["harness_status_actual"] == "PASS" and row["training_detail_status_actual"] == "PASS"
              and row["case_receipt_status_actual"] == "PASS")
    recovered = (entry.get("allow_documented_eval_recovery") is True and entry.get("evaluation_receipt")
                 and "INDEPENDENT_EVAL_PROCESS_FAILED" in str(detail.get("error")))
    complete = (row["amp_evidence_status"] == "PASS" and row["reload_evaluation_audit_status"] == "PASS"
                and row["cleanup_evidence_status"] == "NO_KNOWN_SURVIVORS" and platform_proved)
    row["complete_case_evidence_status"] = ("PASS" if complete and normal else
                                            "PASS_WITH_EXPLICIT_EVAL_RECOVERY" if complete and recovered else
                                            "INCOMPLETE_OR_FAILED")
    if not platform_proved:
        row["errors"].append("Physical native-Windows gfx1201/ROCm identity receipt unproved")
    return row


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--manifest", type=Path, required=True)
    parser.add_argument("--evidence-root", type=Path, required=True)
    parser.add_argument("--out", type=Path, required=True, help="New local summary directory")
    args = parser.parse_args(argv)
    manifest = json.loads(args.manifest.read_text(encoding="utf-8-sig"))
    entries = manifest["cases"]
    keys = [(entry.get("cohort"), entry["case_id"]) for entry in entries]
    if not entries or len(keys) != len(set(keys)):
        parser.error("Manifest must contain unique cohort/case entries")
    args.out.mkdir(parents=True, exist_ok=False)
    rows = []
    for entry in entries:
        try:
            rows.append(summarize_case(entry, args.evidence_root.resolve()))
        except (OSError, ValueError, TypeError, KeyError, AttributeError) as error:
            rows.append({"cohort": entry.get("cohort"), "case_id": entry["case_id"], "model": entry.get("model"),
                         "amp_evidence_status": "FAIL_MALFORMED_EVIDENCE", "reload_evaluation_audit_status": "MALFORMED",
                         "complete_case_evidence_status": "INCOMPLETE_OR_FAILED", "errors": [repr(error)]})
    report = {"schema": "rdna4-amp-evidence-summary-v1", "generated_utc": dt.datetime.now(dt.timezone.utc).isoformat(),
              "scope": "READ_ONLY_ARCHIVED_TRAINING_AMP_AND_RELOAD_EVIDENCE; original results retained separately",
              "manifest_sha256": sha(args.manifest), "evidence_root": str(args.evidence_root.resolve()),
              "status": "EVIDENCE_COMPLETE" if all(row["complete_case_evidence_status"].startswith("PASS") for row in rows)
                        else "EVIDENCE_INCOMPLETE_OR_FAILED",
              "counts": {"requested": len(rows), "amp_pass": sum(row["amp_evidence_status"] == "PASS" for row in rows),
                         "reload_eval_pass": sum(row["reload_evaluation_audit_status"] == "PASS" for row in rows),
                         "explicit_eval_recoveries": sum(row["complete_case_evidence_status"] == "PASS_WITH_EXPLICIT_EVAL_RECOVERY" for row in rows),
                         "missing": sum(row["amp_evidence_status"] == "MISSING" for row in rows)},
              "cases": rows}
    (args.out / "amp-summary.json").write_text(json.dumps(report, indent=2, allow_nan=False) + "\n", encoding="utf-8")
    with (args.out / "amp-summary.csv").open("x", encoding="utf-8-sig", newline="") as stream:
        writer = csv.DictWriter(stream, fieldnames=COLUMNS)
        writer.writeheader()
        for row in rows:
            output = {key: row.get(key) for key in COLUMNS}
            output["errors"] = "; ".join(row["errors"])
            writer.writerow(output)
    print(json.dumps({"status": report["status"], "counts": report["counts"], "out": str(args.out)}))
    return 0 if report["status"] == "EVIDENCE_COMPLETE" else 1


if __name__ == "__main__":
    raise SystemExit(main())
