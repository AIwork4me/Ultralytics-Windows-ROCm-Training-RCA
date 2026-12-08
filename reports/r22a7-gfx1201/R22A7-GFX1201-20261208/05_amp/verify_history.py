"""Recompute per-attempt AMP, resume, and depth evidence offline with the Python standard library."""
import argparse
import csv
import hashlib
import importlib.util
import io
import json
import math
from pathlib import Path, PurePosixPath, PureWindowsPath
import sys
import tempfile
from zipfile import ZipFile

PACK = Path(__file__).resolve().parent.parent
SOURCE = Path("outputs/rdna4-execution-20261127")
EVIDENCE = SOURCE / "snapshot-009-compact/evidence"
RESUMES = SOURCE / "latest-training-specials-complete-001/evidence/remaining-resume-matrix-001"
RECIPES = SOURCE / "official-depth-complete-001/evidence/official-pretrained-depth-finetune-001"
RANGES = SOURCE / "official-depth-ranges-complete-001/evidence/official-depth-ranges-001"
FIXED_SAMPLE = "c02019c4979c191eb739ddd944445ef408dad5679acab6fd520ef9d434bfbc63"


def require(condition, explanation):
    if not condition:
        raise ValueError(explanation)


def read(path):
    return json.loads(path.read_bytes())


def digest(data):
    return hashlib.sha256(data).hexdigest()


def tool(path):
    spec = importlib.util.spec_from_file_location(path.stem, path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def unpack(section, target):
    folder = PACK / section
    index = read(folder / "archive-index.json")
    for name, entry in index["original_tools"].items():
        data = (folder / name).read_bytes()
        require(len(data) == entry["bytes"] and digest(data) == entry["sha256"], f"Changed producer {name}")
    with ZipFile(folder / "receipts.zip") as archive:
        require(sorted(archive.namelist()) == sorted(index["receipts"]), f"Unexpected archive members in {section}")
        for name, entry in index["receipts"].items():
            relative = PurePosixPath(name)
            require(not relative.is_absolute() and ".." not in relative.parts and "\\" not in name and ":" not in name,
                    f"Unsafe source path {name}")
            data = archive.read(name)
            if "transform" in entry:
                require(entry["transform"] == "MASK_PATHS", f"Unknown transformation for {name}")
            require(len(data) == entry.get("public_bytes", entry["source_bytes"])
                    and digest(data) == entry.get("public_sha256", entry["source_sha256"]), f"Changed receipt {name}")
            path = target / relative
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_bytes(data)
    plans = {"04_resume": "resume-specialty-plan-v1.json", "depth-official": "official-depth-plan.json"}
    if section in plans:
        name = plans[section]
        members = [m for m in index["receipts"] if PurePosixPath(m).name == name]
        require(len(members) == 1 and (target / members[0]).read_bytes() == (folder / "tools" / name).read_bytes(),
                f"Published replay plan differs from its indexed archive member in {section}")
    return index["receipts"]


def archive_ref(section, member):
    return {"archive": f"{section}/receipts.zip", "member": member.as_posix()}


def package_ref(section, obj, member):
    return {**archive_ref(section, member), "original_sha256": obj[member.as_posix()]["source_sha256"]}


def measure_amp(temp, index, auditor, entry, original):
    model_id = entry["case_id"]
    base = EVIDENCE / entry["case_root"]
    section = "05_amp"
    row = auditor.summarize_case(entry, temp / EVIDENCE)
    compared = ["amp_evidence_status", "harness_status_actual", "training_detail_status_actual",
                "evaluation_status_actual", "evaluation_recovery_declared", "reload_evaluation_audit_status",
                "fp16_gpu_activation_calls", "optimizer_step_attempts", "effective_sampled_parameter_updates",
                "natural_overflow_attempts", "verified_overflow_skips", "overflow_path_coverage",
                "completed_epochs", "actual_batch", "actual_nbs", "finite_loss_batches", "step_events_match_jsonl",
                "best_checkpoint_sha256", "evaluation_sha_matches_best", "cleanup_evidence_status", "complete_case_evidence_status"]
    require(all(row[field] == original[field] for field in compared), f"{model_id}: differs from the captured AMP audit")
    require(row["amp_evidence_status"] == "PASS" and row["gfx"] == "gfx1201" and row["ultralytics"] == "8.4.214",
            f"{model_id}: incomplete AMP or GPU identity")
    refs = {}
    for key, entry_ref in row["evidence"].items():
        member = Path(entry_ref["path"]).relative_to(temp)
        source_hash = index[member.as_posix()]["source_sha256"]
        require(source_hash == original["evidence"][key]["sha256"], f"{model_id}: original {key} identity mismatch")
        refs[key] = package_ref(section, index, member)
    detail = read(temp / refs["detail"]["member"])
    evaluation = read(temp / refs["evaluation"]["member"])
    actual = detail["training_observation"]["trainer"]
    args = actual["actual_arguments"]
    saved_args = base / "training/case/runs/train/args.yaml"
    require(b"optimizer: auto" in (temp / saved_args).read_bytes().splitlines()
            and b"'optimizer=auto' found" in (temp / base / "training/stdout.raw").read_bytes()
            and args["nbs"] == 1 and args["seed"] == 7731 and args["batch"] == 1,
            f"{model_id}: unexpected historical arguments")
    require(evaluation["arguments"]["model"] == detail["best_checkpoint"]["path"]
            and evaluation["sample_sha256"] == FIXED_SAMPLE, f"{model_id}: reload input mismatch")
    state = {key: row[key] for key in compared}
    state.update({"attempt": entry["case_root"], "status": row["amp_evidence_status"],
                  "optimizer_requested": "auto", "optimizer_resolved": args["optimizer"], "optimizer_class": actual["optimizer_class"],
                  "seed": args["seed"], "nbs": args["nbs"], "imgsz": args["imgsz"],
                  "input_checkpoint": detail["input_model"], "best": detail["best_checkpoint"], "last": detail["last_checkpoint"],
                  "reload_error": evaluation.get("error"), "sample_sha256": evaluation["sample_sha256"], "evidence": refs})
    state["evidence"]["envelope"] = package_ref(section, index, base / "training/envelope.json")
    state["evidence"]["args_yaml"] = package_ref(section, index, saved_args)
    if model_id == "yolo26n":
        pilot = EVIDENCE / "detect-pilot-001/training/case/train-detail.json"
        measured = read(temp / pilot)
        require(measured["status"] == "FAIL" and measured["training_observation"]["effective_sampled_parameter_updates"] == 0
                and measured["training_observation"]["trainer"]["actual_arguments"]["nbs"] == 64,
                "Original nbs=64 pilot failure is missing")
        retained = {item["path"]: item for item in read(PACK / "05_amp/detect-pilot-001-retained.json")["files"]}
        for role in ("best_checkpoint", "last_checkpoint"):
            checkpoint = measured[role]
            require(retained.get(checkpoint["path"]) == {**checkpoint, "exists": True}, f"Stored pilot weight differs: {role}")
        state["preceding_pilot"] = {"attempt": "detect-pilot-001", "status": "FAIL", "nbs": 64, "effective_updates": 0,
                                    "best": measured["best_checkpoint"], "last": measured["last_checkpoint"],
                                    "error": measured["error"], "detail": package_ref(section, index, pilot)}
    if model_id == "yolo26x-depth":
        require("PREDICT_RESULT_NOT_FINITE_TARGET_GPU" in evaluation["error"], "Original depth failure is missing")
    return state


def measure_resume(temp, index, auditor, amp, model_id, base, audit_member):
    section = "04_resume"
    resumed = base / "resumed/case"
    before = base / "interrupted/case"
    before_env = read(temp / base / "interrupted/envelope.json")
    after_env = read(temp / base / "resumed/envelope.json")
    interrupted = read(temp / before / "interrupt-ready.json")
    detail = read(temp / resumed / "train-detail.json")
    evaluation = read(temp / resumed / "independent-eval/result.json")
    audit = auditor.resume_audit(auditor.read_events(temp / before / "training-events.jsonl"),
                                 auditor.read_events(temp / resumed / "training-events.jsonl"),
                                 detail, before_env, 3, 5)
    require(audit == read(temp / audit_member), f"{model_id}: reconstructed resume audit differs")
    restored = audit["resume_state"]
    source = detail["resume_source"]
    require(source["sha256"] == audit["checkpoint_sha256"] == interrupted["last_sha256"]
            and source["bytes"] == interrupted["last_bytes"] and source["scaler_serialized"]
            and len(restored["optimizer_slots"]) == restored["optimizer_state_entries"] == source["optimizer_state_entries"],
            f"{model_id}: checkpoint identity or optimizer slots differ")
    require(before_env["termination"]["status"] == "OWNED_TREE_TERMINATED" and before_env["exit_code"] != 0
            and after_env["status"] == "PASS" and after_env["exit_code"] == 0
            and not before_env["post_exit_survivors"] and not after_env["post_exit_survivors"]
            and before_env["trainer"]["pid"] == interrupted["pid"] != after_env["trainer"]["pid"],
            f"{model_id}: cross-process interruption/cleanup not observed")
    require(amp.audit_evaluation(evaluation, detail)["reload_evaluation_audit_status"] == "PASS"
            and evaluation["sample_sha256"] == FIXED_SAMPLE, f"{model_id}: resumed checkpoint reload failed")
    require(detail["independent_eval"]["sha256"] == index[(resumed / "independent-eval/result.json").as_posix()]["source_sha256"],
            f"{model_id}: wrong evaluation receipt")
    members = {"interrupt_ready": before / "interrupt-ready.json", "interrupted_envelope": base / "interrupted/envelope.json",
               "interrupted_events": before / "training-events.jsonl", "resumed_envelope": base / "resumed/envelope.json",
               "resumed_events": resumed / "training-events.jsonl", "detail": resumed / "train-detail.json",
               "reloaded_best": resumed / "independent-eval/result.json", "audit": audit_member}
    return {
        "status": audit["status"], "attempt": base.name if model_id == "yolo26n" else "/".join(base.parts[-2:]),
        "interrupted_checkpoint": {"path": before_env["interrupt"]["immutable_copy"], "sha256": source["sha256"], "bytes": source["bytes"]},
        "best": detail["best_checkpoint"], "last": detail["last_checkpoint"],
        "interrupted_trainer_pid": interrupted["pid"], "resumed_trainer_pid": after_env["trainer"]["pid"],
        "interrupted_exit": before_env["exit_code"], "resumed_exit": after_env["exit_code"],
        "saved_epoch_zero_based": restored["saved_epoch"], "resumed_epoch_zero_based": restored["resume_start_epoch"],
        "effective_updates_before": audit["before"]["effective_updates"], "effective_updates_after": audit["after"]["effective_updates"],
        "optimizer_slots_verified": restored["optimizer_state_entries"], "scaler_state_restored_equal": restored["scaler_state_restored_equal"],
        "ema_tensors_verified": restored["ema_tensor_count"], "ema_updates_restored_equal": restored["ema_updates_restored_equal"],
        "best_fitness_restored_equal": restored["best_fitness_restored_equal"], "scheduler": restored["scheduler_restore"],
        "evidence": {k: package_ref(section, index, p) for k,p in members.items()},
    }


def measure_recipe(temp, index, amp, training):
    model_id = training["source_case_id"]
    attempt = training["id"]
    base = RECIPES / attempt
    detail = read(temp / base / "training/case/train-detail.json")
    observed = detail["training_observation"]["trainer"]
    args = observed["actual_arguments"]
    expected = {"optimizer": "AdamW", "lr0": 1e-4, "warmup_bias_lr": 1e-4, "seed": 7731, "nbs": 1,
                "batch": 1, "amp": True, "workers": 0, "imgsz": 384}
    require(all(args[k] == v for k,v in expected.items()) and observed["optimizer_class"].endswith(".AdamW"),
            f"{model_id}: missing official recipe")
    row = amp.summarize_case({"case_root": str(base), "case_id": model_id, "model": model_id + ".pt",
                              "expected_epochs": 3, "expected_batch": 1, "expected_nbs": 1}, temp)
    require(row["complete_case_evidence_status"] == "PASS" and row["finite_loss_batches"] == 12 and row["gfx"] == "gfx1201"
            and row["ultralytics"] == "8.4.214", f"{model_id}: recipe training evidence mismatch")
    pixel_record = RANGES / model_id
    diagnostic = read(temp / pixel_record / "diagnostic.json")
    require(diagnostic["prediction_finite"] and diagnostic["requested"]["imgsz"] == 384 and diagnostic["selected_ordinal"] == 0
            and diagnostic["devices"][0]["gcn_arch_name"] == "gfx1201" and diagnostic["actual_backend"]["device"] == "cuda:0"
            and not diagnostic["actual_backend"]["fp16"], f"{model_id}: wrong depth backend")
    input_hashes = [f["sha256"] for f in diagnostic["original_files"]]
    require(input_hashes == [detail["best_checkpoint"]["sha256"], FIXED_SAMPLE], f"{model_id}: wrong depth inputs")
    require(all(f["before_sha256"] == f["after_sha256"] == h for f,h in zip(diagnostic["immutable_files"],input_hashes,strict=True)),
            f"{model_id}: depth checkpoint or sample changed during readback")
    stats = {}
    for label, file in (("raw_nn","raw-nn.json"), ("standard_postprocess","standard-postprocess.json")):
        pixels = read(temp / pixel_record / file)
        require(pixels == diagnostic[label] and len(pixels) == 1, f"{model_id}: mismatched frame")
        p = pixels[0]
        require(p["dtype"] == "torch.float32" and p["device"] == "cuda:0" and p["finite"]
                and p["numel"] == p["finite_count"] == math.prod(p["shape"]) > 0
                and p["nan_count"] == p["positive_inf_count"] == p["negative_inf_count"] == 0
                and math.isfinite(p["finite_min"]) and math.isfinite(p["finite_max"]) and p["finite_min"] < p["finite_max"],
                f"{model_id}: non-finite or constant depth for {label}")
        stats[label] = p
    members = {"detail": base / "training/case/train-detail.json", "events": base / "training/case/training-events.jsonl",
               "reload": base / "training/case/independent-eval/result.json", "diagnostic": pixel_record / "diagnostic.json",
               "pixels_raw": pixel_record / "raw-nn.json", "pixels_postprocessed": pixel_record / "standard-postprocess.json"}
    return {"status": "PASS", "attempt": attempt, "recipe": expected, "input_checkpoint": detail["input_model"],
            "best": detail["best_checkpoint"], "last": detail["last_checkpoint"],
            "optimizer_class": observed["optimizer_class"], "optimizer_attempts": row["optimizer_step_attempts"],
            "effective_updates": row["effective_sampled_parameter_updates"], "fp16_gpu_activation_calls": row["fp16_gpu_activation_calls"],
            "finite_loss_batches": row["finite_loss_batches"], "verified_overflow_skips": row["verified_overflow_skips"],
            "sample_sha256": FIXED_SAMPLE, "pixels": stats, "evidence": {k: package_ref("depth-official", index, p) for k,p in members.items()}}


def inventory(rows):
    assets = read(PACK / "05_amp/public-weights.json")["assets"]
    stream = io.StringIO(newline="")
    writer = csv.writer(stream, delimiter="\t", lineterminator="\n")
    writer.writerow(["model_id","attempt","role","source","bytes","sha256","retention","reviewer_access"])
    for model_id, groups in rows.items():
        for group in (groups["amp"].get("preceding_pilot"), groups["amp"], groups.get("resume"), groups.get("official_depth")):
            if not group:
                continue
            for role in ("input_checkpoint","interrupted_checkpoint","best","last"):
                cp = group.get(role)
                if not cp:
                    continue
                if role == "input_checkpoint":
                    asset = assets[model_id]
                    require((asset["name"], asset["size"], asset["digest"]) ==
                            (PureWindowsPath(cp["resolved_path"]).name, cp["bytes"], "sha256:" + cp["sha256"]),
                            f"{model_id}: input differs from the publisher's release")
                    source = asset["browser_download_url"]
                    access, retention = "public release", "upstream release policy"
                else:
                    source = cp["path"]
                    access = "待授权发布，历史运行位置见 source，公共下载地址未分配"
                    retention = "未约定对外保留期，当前仅有执行时清单"
                    if group["attempt"] == "detect-pilot-001":
                        retention = "2026-12-08 已在 Halo 重读大小与 SHA，保留至审阅及转存完成"
                writer.writerow([model_id,group["attempt"],role,source,cp["bytes"],cp["sha256"],retention,access])
    return stream.getvalue().encode()


def write_or_verify(outputs, write):
    for rel, data in outputs.items():
        path = PACK / rel
        if not isinstance(data, bytes):
            data = (json.dumps(data, ensure_ascii=False, indent=2, allow_nan=False) + "\n").encode()
        if write:
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_bytes(data)
        else:
            require(path.is_file() and path.read_bytes() == data, f"Derived table disagrees with receipts: {rel}")


def main():
    # Rechecking this immutable pack must not create __pycache__ next to its producer scripts.
    sys.dont_write_bytecode = True
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--write-index", action="store_true", help="Regenerate derived files when preparing an evidence commit")
    write = parser.parse_args().write_index
    amp = tool(PACK / "05_amp/tools/summarize_amp_v1.py")
    resume_auditor = tool(PACK / "04_resume/tools/audit_training_events_v1.py")
    with tempfile.TemporaryDirectory(prefix="r22a7-") as tmp:
        temp = Path(tmp)
        indexes = {s: unpack(s,temp) for s in ("04_resume","05_amp","depth-official")}
        original = {r["case_id"]: r for r in read(temp / SOURCE / "amp-evidence-all35-root-audit-001/amp-summary.json")["cases"]}
        case_lookup = {e["case_id"]:e for e in read(temp / SOURCE / "amp-summary-manifest-all35-v2.json")["cases"]}
        required_ids = [r["id"] for r in read(PACK.parents[2] / "validation/gfx1201-rx9070xt/yolo26_model_matrix.json")["mandatory"]]
        require(set(original) == set(case_lookup) == set(required_ids) and len(required_ids) == 35, "Historical matrix coverage changed")
        rows = {k: {"model_id": k, "amp": measure_amp(temp,indexes["05_amp"],amp,case_lookup[k],original[k]),
                    "resume": None, "official_depth": None} for k in required_ids}
        resumed = read(temp / SOURCE / "remaining-resume-matrix-001-resume-matrix-recovered.json")
        resume_jobs = {"yolo26n": (EVIDENCE / "detect-resume-001", SOURCE / "detect-resume-001-audit.json")}
        for entry in resumed["cases"]:
            key = entry["id"]
            resume_jobs[key] = RESUMES / key, RESUMES / (key + ".audit.json")
        require(set(resume_jobs) == {k for k in rows if k.startswith("yolo26n")} | {"yolo26x"}, "Resume scope mismatch")
        for key,(base,audit) in resume_jobs.items():
            rows[key]["resume"] = measure_resume(temp,indexes["04_resume"],resume_auditor,amp,key,base,audit)
        for entry in read(temp / RECIPES / "matrix.json")["cases"]:
            rows[entry["source_case_id"]]["official_depth"] = measure_recipe(temp,indexes["depth-official"],amp,entry)
    models = {}
    for key,row in rows.items():
        a, s, d = row["amp"],row["resume"],row["official_depth"]
        models[key] = {"row": f"05_amp/models/{key}.json", "amp": a["amp_evidence_status"],
                       "effective_updates": a["effective_sampled_parameter_updates"],
                       "generic_reload": a["reload_evaluation_audit_status"],
                       "official_depth": d["status"] if d else None, "resume": s["status"] if s else None}
    counts = {"models": len(rows), "amp": sum(m["amp"] == "PASS" for m in models.values()),
              "effective_sampled_updates": sum(m["effective_updates"] for m in models.values()),
              "generic_best_reload_pass": sum(m["generic_reload"] == "PASS" for m in models.values()),
              "resume_core_and_reconstructed_lr": len(resume_jobs),
              "official_depth_best_numeric_pass": sum(m["official_depth"] == "PASS" for m in models.values())}
    require(counts["amp"] == 35 and counts["generic_best_reload_pass"] == 34 and counts["official_depth_best_numeric_pass"] == 5,
            "Historical verdict differs")
    outputs = {models[k]["row"]: row for k,row in rows.items()}
    outputs["05_amp/model-evidence.json"] = {"counts": counts, "models": models}
    outputs["05_amp/checkpoint-inventory.tsv"] = inventory(rows)
    write_or_verify(outputs, write)
    print(json.dumps(counts))


if __name__ == "__main__":
    main()
