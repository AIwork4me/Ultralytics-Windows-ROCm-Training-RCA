"""Rebuild the model, checkpoint and depth-pixel tables from the committed receipts."""
import argparse
import csv
from datetime import datetime
import hashlib
import io
import json
import math
from pathlib import Path
import subprocess

PACK = Path(__file__).resolve().parents[1]
REPO = PACK.parents[2]


def read(path):
    return json.loads(path.read_text(encoding="utf-8-sig"))


def digest(path):
    return hashlib.sha256(path.read_bytes()).hexdigest()


def require(condition, message):
    if not condition:
        raise ValueError(message)


def table(rows, fields):
    out = io.StringIO()
    writer = csv.DictWriter(out, fields, delimiter="\t", lineterminator="\n")
    writer.writeheader()
    writer.writerows(rows)
    return out.getvalue().encode("utf-8")


def args_yaml(path):
    # These scalar arguments are emitted one per line by the stock Ultralytics trainer.
    args = {}
    for line in path.read_text("utf-8").splitlines():
        key, sep, value = line.partition(": ")
        if sep:
            args[key] = value.strip().strip('"').strip("'")
    return args


def csv_counts(path):
    with path.open(encoding="utf-8-sig", newline="") as f:
        rows = list(csv.DictReader(f))
    values = [float(v) for row in rows for v in row.values()]
    return [int(r["epoch"]) for r in rows], len(values), sum(not math.isfinite(v) for v in values)


def pixel_row(folder, child, role, cfg, run):
    source = folder / role / "pixels.json"
    exe = folder / role / "reload.exit.json"
    if not source.is_file():
        return None
    result = read(source)
    ckpt = child["checkpoints"][role]
    cid = child["case_id"]
    require(result["checkpoint"] == ckpt and result["attempt"] == run.name and result["model"] == cid and result["role"] == role, f"{cid}: checkpoint binding")
    require(result["sample_sha256"] == cfg["sample_sha256"] and result["imgsz"] == cfg["imgsz"], f"{cid}: reload input")
    require((result["gpu"], result["gfx"], result["device"], result["ultralytics"], result["torch"]) ==
            ("AMD Radeon RX 9070 XT", "gfx1201", "cuda:"+str(cfg["device"]), child["runtime"]["ultralytics"], child["runtime"]["torch"]), f"{cid}: pixel runtime")
    n = result["pixels"]
    bad = result["nan"] + result["positive_inf"] + result["negative_inf"]
    require(result["shape"] == [1080, 810] and math.prod(result["shape"]) == n and result["finite"] + bad == n, f"{cid}: pixel counts")
    lo, hi = result["finite_min"], result["finite_max"]
    if result["finite"]:
        require(math.isfinite(lo) and math.isfinite(hi) and lo <= hi and (lo < hi) == result["nonconstant"], f"{cid}: finite range")
    else:
        require(lo is None and hi is None, f"{cid}: empty finite subset")
    status = "NONFINITE" if bad else "FINITE"
    require(result["status"] == status and read(exe)["exit"] == (2 if bad else 0), f"{cid}: pixel status")
    return {"model_id":cid, "attempt":run.name, "role":role, "checkpoint_sha256":ckpt["sha256"], "gpu":result["device"],
            "shape":"x".join(map(str,result["shape"])), "pixels":n,"finite":result["finite"], "nan":result["nan"],
            "positive_inf":result["positive_inf"], "negative_inf":result["negative_inf"],
            "finite_min":lo, "finite_max":hi, "nonconstant":result["nonconstant"], "verdict":status,
            "receipt":source.relative_to(PACK).as_posix()}


def build():
    matrix = read(REPO / "validation/gfx1201-rx9070xt/yolo26_model_matrix.json")
    strict = read(PACK / "07_audit/native-structure.json")
    history = read(PACK / "05_amp/model-evidence.json")["models"]
    plan = read(PACK / "execution/plan.json")
    env = PACK / "00_preflight/current"
    weights = read(env / "official-weights.json")
    lock_sha = digest(PACK / "01_packages/lock-gfx1201-nightly.json")
    for archive in read(PACK / "07_audit/transfer-index.json"):
        for member in archive["members"]:
            published = PACK / member["path"]
            require(published.stat().st_size == member["bytes"] and digest(published) == member["sha256"],
                    f"Transferred bytes differ in {member['path']}")
    source_commit = plan["source_commit"]
    for relative, expected in plan["source_files"].items():
        blob = subprocess.check_output(["git", "cat-file", "blob", f"{source_commit}:{relative}"], cwd=REPO)
        require(hashlib.sha256(blob).hexdigest() == expected, f"Frozen Git source differs in {relative}")
    subprocess.run(["git", "diff", "--quiet", source_commit, "--", *plan["source_files"]], cwd=REPO, check=True)
    replay = {}
    for f in sorted(env.glob("input-reload-*.json")):
        for item in read(f)["rows"]:
            key = item["model"], item["attempt"]
            require(key not in replay, f"Repeated input replay {key}")
            replay[key] = item
    models, artifacts, pixels = [], [], []
    for case in matrix["mandatory"]:
        cid, task = case["id"], case["task"]
        native = strict["cases"][cid]
        historic = history[cid]
        inputs = weights[cid]
        require(inputs["verified_sha256"] == inputs["sha256"] == plan["weights"][cid]["sha256"], f"{cid}: weight inventory")
        require((PACK / historic["row"]).is_file(), f"{cid}: historical receipt")
        row = {"model_id":cid, "task":task, "size":case["size"], "dataset":case["dataset"], "imgsz":case["smoke_imgsz"],
               "attempts":native["attempt_count"], "native_train":"NOT_RUN", "input_sha256":inputs["sha256"],
               "native_updates":"NOT_INSTRUMENTED", "history_amp":historic["amp"], "history_effective_updates":historic["effective_updates"],
               "history_generic_reload":historic["generic_reload"], "history_resume":historic["resume"] or "NOT_RUN",
               "history_official_depth":historic["official_depth"] or "N/A", "history_receipt":historic["row"]}
        all_attempts = []
        for audited in native["attempts"]:
            run = PACK / "cases" / cid / Path(audited["path"]).name
            relative = run.relative_to(PACK).as_posix()
            all_attempts.append(f"{relative} ({audited['verdict']})")
            if not (run / "config.json").is_file() or not (run / "child_result.json").is_file():
                if not native["train"]:
                    row["native_train"] = audited["verdict"]
                continue
            cfg, child = (read(run / n) for n in ("config.json", "child_result.json"))
            for role, ckpt in child.get("checkpoints", {}).items():
                artifacts.append({"model_id":cid, "attempt":run.name, "role":role, "bytes":ckpt["bytes"], "sha256":ckpt["sha256"],
                                  "windows_path":ckpt["path"], "source_receipt":relative+"/child_result.json",
                                  "retention":"运行机留存，无预设清理日期","review_access":"本次仅提供训练收据和权重哈希"})
            if audited["verdict"] != "STRUCTURALLY_VERIFIED" or audited["phase"] != "train":
                if not native["train"]:
                    row["native_train"] = audited["verdict"]
                continue
            envelope = read(run / "envelope.json")
            pre = PACK/"00_preflight"/("detect-n" if cid == plan["reuse"] else "current")/"physical-preflight.json"
            require(digest(pre) == cfg["preflight_sha256"] == envelope["preflight_sha256"], f"{cid}: preflight identity")
            require(envelope["git_source"] == plan["source_commit"] and lock_sha == cfg["wheel_lock_sha256"] == plan["lock_sha256"], f"{cid}: package or Git identity")
            require(cfg["case"] == case and cfg["sample_sha256"] == plan["sample_sha256"] and cfg["imgsz"] == case["smoke_imgsz"], f"{cid}: matrix input")
            replayed = replay[(cid,run.name)]
            require(replayed["config_sha256"] == digest(run/"config.json") and replayed["sha256"] == inputs["verified_sha256"]
                    and replayed["bytes"] == inputs["bytes"] and replayed["release_url"] == inputs["url"], f"{cid}: actual input replay")
            for role, ckpt in child["checkpoints"].items():
                retained = replayed["retained_training_weights"][role]
                require(retained["matches_receipt"] and retained["sha256"] == ckpt["sha256"] and retained["bytes"] == ckpt["bytes"],
                        f"{cid}: retained {role} differs from the training receipt")
            train = run / "ultralytics/train"
            args = args_yaml(train/"args.yaml")
            wanted={"task":task,"model":case["model"],"data":case["dataset"],"imgsz":str(cfg["imgsz"]),"device":str(cfg["device"]),
                    "nbs":"64","amp":"true","workers":"0","seed":"0","batch":"1","epochs":"3","optimizer":"auto"}
            require(all(args.get(k) == v for k,v in wanted.items()),f"{cid}: actual train arguments differ: "+str({k:args.get(k) for k,v in wanted.items() if args.get(k)!=v}))
            epochs, values, nonfinite = csv_counts(train/"results.csv")
            require(epochs == [1,2,3] and len(epochs) == child["epoch_rows"],f"{cid}: epoch rows")
            peak = child["gpu_process_peak_allocated_bytes"]
            require(peak > 0 and envelope["duration_seconds"] > 0 and child["runtime"]["ultralytics"] == "8.4.214",f"{cid}: runtime")
            require(child["amp_low_precision_observed"] == "NOT_INSTRUMENTED",f"{cid}: stock AMP reporting changed")
            row.update(native_train=audited["verdict"], epochs=len(epochs), val=child["stage_status"]["val"], reload=child["stage_status"]["reload"],
                       predict=child["stage_status"]["predict"], gpu_batches=child["gpu_train_batch_events"], seconds=envelope["duration_seconds"],
                       peak_allocated_bytes=peak, csv_numeric_fields=values, csv_nonfinite=nonfinite,
                       native_amp=child["amp_low_precision_observed"], best_depth="N/A",last_depth="N/A")
            if task == "depth":
                for role in ("best","last"):
                    folder = PACK/"07_audit/depth-pixels"/cid/run.name
                    item = pixel_row(folder,child,role,cfg,run)
                    row[role+"_depth"] = item["verdict"] if item else "MISSING"
                    if item:
                        pixels.append(item)
        row["native_receipts"] = " | ".join(all_attempts)
        models.append(row)
    timeline = []
    for file in (PACK/"cases").glob("*/*/envelope.json"):
        envelope = read(file)
        cid = file.parents[1].name
        if cid != plan["reuse"]:
            timeline.append((datetime.fromisoformat(envelope["start_utc"]), datetime.fromisoformat(envelope["finish_utc"]), cid))
    timeline.sort()
    for previous, following in zip(timeline, timeline[1:]):
        require(previous[1] <= following[0], f"Native GPU attempts overlapped: {previous[2]}, {following[2]}")
    observed = list(dict.fromkeys(cid for _, _, cid in timeline))
    require(observed == [cid for cid in plan["execution_order"] if cid in observed], "Native first attempts do not follow the frozen work order")
    model_keys="model_id task size dataset imgsz attempts native_train epochs val reload predict gpu_batches seconds peak_allocated_bytes csv_numeric_fields csv_nonfinite best_depth last_depth native_amp native_updates input_sha256 history_amp history_effective_updates history_generic_reload history_resume history_official_depth native_receipts history_receipt".split()
    artifact_keys="model_id attempt role bytes sha256 windows_path source_receipt retention review_access".split()
    pixel_keys="model_id attempt role checkpoint_sha256 gpu shape pixels finite nan positive_inf negative_inf finite_min finite_max nonconstant verdict receipt".split()
    return {"model-results.tsv":table(models,model_keys),"checkpoints.tsv":table(artifacts,artifact_keys),"depth-pixels.tsv":table(pixels,pixel_keys)}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--write",action="store_true",help="Produce tables. The default compares with the committed bytes.")
    args = parser.parse_args()
    for name, content in build().items():
        path = PACK / name
        if args.write:
            path.write_bytes(content)
        else:
            require(path.read_bytes()==content, f"{name}: committed table differs from recomputed receipts")
        print(f"{name} {len(content.splitlines())-1} rows {hashlib.sha256(content).hexdigest()}")


if __name__ == "__main__":
    main()
