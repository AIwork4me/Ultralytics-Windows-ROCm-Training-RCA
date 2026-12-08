"""Recompute worker counts and actual outcomes from the published training receipts."""
import hashlib
import json
import re
from pathlib import Path


HERE = Path(__file__).resolve().parent
PACK = HERE.parents[1]


def require(condition, message):
    if not condition:
        raise ValueError(message)


def read(p):
    return json.loads(p.read_bytes().decode("utf-8-sig"))


def entries(folder):
    rows = read(folder / "origins.json")
    by_member = {}
    for row in rows:
        path = folder / row["public"]
        data = path.read_bytes()
        digest = hashlib.sha256(data).hexdigest()
        require((digest, len(data)) == (row["public_sha256"], row["public_bytes"]), str(path))
        if not row["profile_replacements"]:
            require(digest == row["original_sha256"], str(path))
        else:
            require(row["public"].startswith("redacted/") and b"%USERPROFILE%" in data, str(path))
        require(row["member"] not in by_member, row["member"])
        by_member[row["member"]] = (path, row)
    return by_member


def identity(p):
    return p["pid"], p["create_time"]


def read_workers(folder):
    paths = entries(folder)
    e = read(paths["training/envelope.json"][0])
    c = read(paths["training/case/result.json"][0])
    require(e["child_receipt_sha256"] == paths["training/case/result.json"][1]["original_sha256"],
            "Envelope must bind the original child result")
    require(e["baseline"]["status"] == "OBSERVED" and not e["baseline"]["observation_errors"], "Process baseline")
    require(e["status"] == c["status"] == "PASS" and e["exit_code"] == 0, "Supervised training")
    tid = identity(e["trainer"])
    require((c["pid"], c["process_create_time"]) == tid and e["trainer"]["ppid"] == e["launcher"]["pid"],
            "Actual worker owner must be the training child")
    baseline = set(map(identity, e["baseline"]["python_processes"]))
    owned = set(map(identity, e["known_owned_processes"]))
    require(not (baseline & owned) and tid in owned, "Owned process and pre-run identities")
    obs = c["training_observation"]
    peaks = []
    for s in obs["worker_snapshots"]:
        require(s["status"] == "OBSERVED" and not s["observation_errors"], "Live census")
        rows = s["python_processes"]
        require(tid in set(map(identity, rows)), "Trainer present at census time")
        children = []
        for p in rows:
            if p["ppid"] != tid[0]:
                continue
            cmd = " ".join(p["cmdline"] or [])
            parent = re.search(r"parent_pid\s*=\s*(\d+)", cmd)
            if "multiprocessing.spawn" in cmd and "spawn_main" in cmd and parent and int(parent[1]) == tid[0]:
                children.append(p)
        require(set(map(identity, children)) <= owned, "Observed spawn children must be owned")
        peaks.append((len(set(map(identity, children))), s["utc"]))
    n = e["worker_proof"]["required"]
    t = obs["trainer"]
    peak = max(x[0] for x in peaks)
    require(peak == e["worker_proof"]["peak_single_snapshot"]["count"], "Recompute supervisor worker count")
    require(t["train_loader_num_workers"] == t["val_loader_num_workers"] == n, "Actual loader counts")
    require(peak >= n and (n or peak == 0), "Live spawn count")
    require(not e["post_exit_survivors"] and not e["process_exit"]["survivors_after_cleanup"], "Post-exit orphan census")
    dataset = paths["training/case/dataset-files.json"]
    require(c["dataset_inventory"]["sha256"] == dataset[1]["original_sha256"], "Dataset inventory binding")
    files = read(dataset[0])["files"]
    listed = sorted((r["split"], r["kind"], r["path"].replace("\\", "/").split("/coco128/")[-1], r["bytes"], r["sha256"])
                    for r in files)
    args = t["actual_arguments"]
    config = {k: args[k] for k in ("epochs", "imgsz", "batch", "nbs", "seed", "amp", "cache", "plots", "val", "optimizer")}
    config["dataset_files_sha256"] = hashlib.sha256(json.dumps(listed, separators=(",", ":")).encode()).hexdigest()
    config.update({"dataset_rows": len(listed), "model_sha256": c["input_model"]["sha256"],
                   "sample_sha256": c["sample_sha256"], "gpu": c["devices"][c["selected_ordinal"]]["gcn_arch_name"],
                   "torch": c["environment"]["torch"]})
    require(config["gpu"] == "gfx1201" and obs["actual_amp"], "Physical training and AMP")
    return {"source": folder.name, "train_loader_workers": n, "val_loader_workers": t["val_loader_num_workers"],
            "simultaneous_spawn_peak": peak, "snapshots": len(peaks), "trainer_pid": tid[0], "trainer_ppid": e["trainer"]["ppid"],
            "baseline_count": len(baseline), "post_exit_survivors": len(e["post_exit_survivors"]), "paired_config": config}


def verify_legs(folder):
    files = entries(folder)
    def data(path):
        return read(files[path][0])
    config = data("config.json")
    require(config["entry_sha256"] == hashlib.sha256((HERE / "run_controls.py").read_bytes()).hexdigest(),
            "Archived entry must match the executed script")
    result = {}
    for item in data("index.json"):
        name = item["name"]
        if not item.get("process") or not (name + "/result.json") in files:
            result[name] = {"status": "INCONCLUSIVE", "controller_error": item.get("controller_error")}
            continue
        process = data(name + "/child.envelope.json")
        require(item["process"] == process, "Index/child envelope disagreement")
        for stream in ("stdout", "stderr"):
            require(process[stream + "_sha256"] == files[name + "/child." + stream + ".raw"][1]["original_sha256"],
                    "Envelope/raw stream disagreement")
        row = data(name + "/result.json")
        outcome = {"exit": process["exit_code"], "seconds": process["seconds"], "pid": row["pid"],
                   "stage": row["stage"], "gpu_batches": row.get("actual_batch_count", 0)}
        require(name == row["name"], "Mismatched child identity")
        if "device" in row:
            require(row["device"]["gfx"].split(":")[0] == "gfx1201" and "9070" in row["device"]["name"], "Physical identity")
        owned = {r["pid"]: r for r in process["known_owned_processes"]}
        require(process["launcher_pid"] in owned and row["pid"] in owned, "Observe the actual workload identity")
        require(owned[row["pid"]]["ppid"] == row["ppid"], "Workload parent identity")
        outcome["known_owned_processes"] = len(owned)
        outcome["post_exit_survivors"] = len(process["post_exit_survivors"])
        error = row.get("traceback", "")
        completed = (process["exit_code"] == 0 and row.get("call_returned") is True and
                     row["stage"] == "return" and len(row.get("checkpoints", [])) == 2 and row["actual_batch_count"] > 0)
        rejected = process["exit_code"] != 0 and row.get("call_returned") is False
        if name in ("corrupt", "bad-epoch", "no-optimizer") and "fixture" in row:
            fixture = row["fixture"]
            outcome.update({"original_sha256": fixture["source"]["sha256"], "fixture_sha256": fixture["input"]["sha256"]})
            require(fixture["source"]["sha256"] == config["expected_source_sha256"] and
                    fixture["source"]["sha256"] != fixture["input"]["sha256"], "Frozen test checkpoint")
        if name == "workers0":
            if "supervised" in item:
                supervisor = data(name + "/supervisor.envelope.json")
                require(supervisor == item["supervised"], "Supervised worker result binding")
                outcome["supervisor_seconds"] = supervisor["seconds"]
                outcome["supervisor_survivors"] = len(supervisor["post_exit_survivors"])
            outcome["status"] = "SUPERVISED_EXIT_0" if item.get("supervised", {}).get("exit_code") == 0 else "INCONCLUSIVE"
        elif name.startswith(("cold-", "warm-")):
            status = "TRAIN_PASS" if completed else "TRAIN_FAILED"
            outcome.update({"status": status, "cache_files_before": len(item["cache_before"]),
                            "cache_files_after": len(item["cache_after"])})
            if name.startswith("cold-"):
                require(not item["cache_before"], "Cold cache must start empty")
            else:
                cold = next(x for x in data("index.json") if x["name"] == "cold-" + name[-1])
                require(cold["cache_env"] == item["cache_env"] and cold["cache_after"] == item["cache_before"], "Warm cache continuity")
                require(row["pid"] != data(cold["name"] + "/result.json")["pid"], "Warm leg needs a new process")
                warm_args = dict(row.get("requested_args", {}))
                cold_args = dict(data(cold["name"] + "/result.json").get("requested_args", {}))
                for k in ("project", "save_dir"):
                    warm_args.pop(k, None)
                    cold_args.pop(k, None)
                require(warm_args == cold_args, "Cold/warm training configuration")
                if completed and data(cold["name"] + "/result.json").get("call_returned"):
                    cold_dataset = data(cold["name"] + "/result.json")["dataset"]["files"]
                    require(bool(cold_dataset) and cold_dataset == row["dataset"]["files"], "Cold/warm dataset byte identity")
                    outcome["dataset_file_count"] = len(cold_dataset)
                outcome["warm_cache_contents_verified"] = bool(item["cache_before"])
        elif name == "limited-oom":
            outcome["limit_bytes"] = row.get("limit_bytes")
            outcome["error_type"] = row.get("error_type")
            streams = b"\n".join(files[name + "/child." + stream + ".raw"][0].read_bytes() for stream in ("stdout", "stderr"))
            outcome["internal_batch1_retry_numbers"] = [int(n) for n in re.findall(rb"Reducing to batch=1 and retrying \((\d+)/3\)", streams)]
            outcome["allocator_fraction_readback"] = row.get("readback_fraction")
            if "readback_fraction" in row:
                require(abs(row["readback_fraction"] - row["limit_fraction"]) < 1e-7, "Allocator limit readback")
            outcome["status"] = ("BOUNDED_ALLOCATOR_OOM" if rejected and row.get("limit_bytes") == 128 * 1024**2 and
                                 row["stage"] == "YOLO.train" and ("OutOfMemoryError" in row.get("error_type", "") or
                                 "out of memory" in row.get("error", "").lower())
                                 else "NO_OOM_AT_LIMIT" if completed else "INCONCLUSIVE")
        elif name == "recovery":
            outcome["allocator_fraction_readback"] = row.get("readback_fraction")
            default_budget = "limit_bytes" not in row and row.get("readback_fraction", 1.0) == 1.0
            outcome["status"] = ("UNLIMITED_TRAIN_PASS" if completed and default_budget else
                                 "TRAIN_PASS_AT_OTHER_LIMIT" if completed else "RECOVERY_FAILED")
        elif name == "no-optimizer":
            events = row["training_events"]
            if completed and events and not events[0]["resume"] and events[0]["start_epoch"] == 0:
                streams = b"\n".join(files[name + "/child." + k + ".raw"][0].read_bytes() for k in ("stdout", "stderr"))
                require(b"Starting new training instead" in streams, "Original warning on rejected resume state")
                outcome["status"] = "RESUME_REQUEST_STARTED_FRESH_TRAINING"
            elif completed:
                outcome["status"] = "ACCEPTED_OTHER"
            else:
                outcome["status"] = "REJECTED_AT_CALL" if rejected and row["stage"] == "YOLO.train" else "INCONCLUSIVE"
        elif name == "corrupt":
            outcome["status"] = ("REJECTED_CHECKPOINT" if rejected and row["stage"] == "YOLO(checkpoint)"
                                 and any(k in error.lower() for k in ("zip archive", "truncat", "unpickl", "central directory", "ran out of input"))
                                 else "INCONCLUSIVE")
        elif name == "bad-epoch":
            outcome["status"] = ("REJECTED_EPOCH" if rejected and row["stage"] == "YOLO.train"
                                 and "nothing to resume" in error and "resume_training" in error else "INCONCLUSIVE")
        else:
            if "input_files" in row:
                split = ["damaged.jpg"] if name == "bad-data" else []
                require(row["split_files"] == {"train": split, "val": split}, "Intended dataset fixture")
                fixture = files[name + "/data/fixture.yaml"]
                require(row["input_files"][0]["sha256"] == fixture[1]["original_sha256"], "Dataset YAML SHA")
                if name == "bad-data":
                    damaged = hashlib.sha256(b"#24 deliberately invalid test RGB.\n").hexdigest()
                    require(len(row["input_files"]) == 3 and all(f["sha256"] == damaged for f in row["input_files"][1:]),
                            "Corrupt bytes in both dataset splits")
            expected = "No valid images" if name == "bad-data" else "No images found"
            outcome["status"] = ("REJECTED_DATA" if rejected and row["stage"] == "YOLO.train" and expected.lower() in error.lower()
                                 else "ACCEPTED" if completed else "INCONCLUSIVE")
        result[name] = outcome
    return result


def main():
    workers = []
    incomplete_workers = []
    for index in sorted((PACK / "06_workers").glob("*/origins.json")):
        parts = entries(index.parent)
        if "training/envelope.json" not in parts or "training/case/result.json" not in parts:
            incomplete_workers.append({"source": index.parent.name, "status": "MISSING_RECEIPT"})
            continue
        envelope = read(parts["training/envelope.json"][0])
        if envelope["status"] != "PASS":
            incomplete_workers.append({"source": index.parent.name, "status": envelope["status"], "error": envelope.get("error")})
            continue
        workers.append(read_workers(index.parent))
    paired = {x["train_loader_workers"] for x in workers} == {0, 8}
    if paired:
        require(all(x["paired_config"] == workers[0]["paired_config"] for x in workers), "Paired configuration and inputs")
    timeout = "validation-v2-cpu-windows-002"
    existing = entries(HERE / timeout)
    controls = read(existing[timeout + ".json"][0])
    require(controls["gpu_executed"] is False and all(x["passed"] for x in controls["tests"]), "Historical timeout controls")
    timeout_test = next(x["details"] for x in controls["tests"] if x["name"] == "eval_timeout_reported")
    terminated = timeout_test["termination"]
    require(timeout_test["status"] == "FAIL" and "INDEPENDENT_EVAL_TIMEOUT" in timeout_test["error"], "Expected timeout")
    require(terminated["status"] == "OWNED_TREE_TERMINATED" and not terminated["survivors"] and
            not timeout_test["process_exit"]["survivors_after_cleanup"], "Orphan check after actual timeout")
    require(set(map(identity, terminated["before"])) <= set(map(identity, timeout_test["process_exit"]["known_owned_processes"])),
            "Timeout cleanup scoped to owned identities")
    attempts = {p.parent.name: verify_legs(p.parent) for p in sorted(HERE.glob("*/archive.json"))}
    expected = {"workers0", "cold-a", "warm-a", "cold-b", "warm-b", "corrupt", "no-optimizer", "bad-epoch",
                "bad-data", "empty-data", "limited-oom", "recovery"}
    observed = {name for legs in attempts.values() for name in legs}
    require(observed <= expected, "Unknown control leg")
    print(json.dumps({"workers": workers, "incomplete_workers": incomplete_workers, "pair_verified": paired,
                      "process_contracts": len(controls["tests"]), "timeout_owned_processes": len(terminated["before"]),
                      "timeout_survivors": len(terminated["survivors"]), "unattempted_legs": sorted(expected - observed), "attempts": attempts},
                     indent=2, ensure_ascii=False))


if __name__ == "__main__":
    main()
