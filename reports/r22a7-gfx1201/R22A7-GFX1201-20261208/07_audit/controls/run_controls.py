"""Run the #24 supplementary training controls in a dedicated native Windows venv.

Each leg owns a fresh process. A new --root is required for each attempt.
The archive omits fixture weights, model outputs, caches and images.
"""
import argparse
import datetime as dt
import hashlib
import importlib.metadata
import json
import os
import re
from pathlib import Path
import subprocess
import sys
import time
import traceback
import zipfile


MODEL_SHA = "9b09cc8bf347f0fc8a5f7657480587f25db09b34bf33b0652110fb03a8ad4fef"
SOURCE_SHA = "c75c326ae99d533b23c70d7f827ad8ace681adcf40f4078b8a5f4933ba80f496"
SAMPLE_SHA = "c02019c4979c191eb739ddd944445ef408dad5679acab6fd520ef9d434bfbc63"
WHEEL_LOCK_SHA = "12030c2c69e0c1e9b43de5f517ebc27994cdad38971ee6ebb83a6fc8c9088c6e"
HARNESS_SHA = {
    "supervise_case.py": "0aa3bd12169907474aaaaf897e4c487a3cefe8779d1c840c4ea635023edd66e8",
    "supervisor_runtime.py": "340118fad62204c4903cd9aff940aa0c074ec058d6011cc656918b58b69d4a14",
    "process_ownership.py": "09b5c920a124390725341ce08de525dd4f4e019c0f463e737495e4a80c2f10dd",
    "common.py": "0c7032c5b35119df07034995412e9cdd7d6b267f7f1f13bee0d65e89d918d99e",
    "amp_observer.py": "1971aed1dd535b3b64aed78171d4bf92980986c932a7482d722e1a1c881b5b30",
    "train_case.py": "3b61e44bca60426f23269024b539197b5673449f38c85fd6236df839dd527583",
}
CACHE_ENV = {"MIOPEN_CUSTOM_CACHE_DIR": "kernels", "MIOPEN_USER_DB_PATH": "db", "AMD_COMGR_CACHE_DIR": "comgr"}
ALL_LEGS = ("workers0", "cold-a", "warm-a", "cold-b", "warm-b", "corrupt", "no-optimizer",
            "bad-epoch", "bad-data", "empty-data", "limited-oom", "recovery")
CORRUPT_IMAGE_BYTES = b"#24 deliberately invalid test RGB.\n"


def utc():
    return dt.datetime.now(dt.timezone.utc).isoformat()


def digest(file):
    with file.open("rb") as stream:
        return hashlib.file_digest(stream, "sha256").hexdigest()


def write(path, obj):
    tmp = path.with_name(path.name + ".tmp")
    tmp.write_text(json.dumps(obj, indent=2, ensure_ascii=False, allow_nan=False, default=str) + "\n", encoding="utf-8")
    tmp.replace(path)


def file_info(file):
    return {"path": str(file), "bytes": file.stat().st_size, "sha256": digest(file)}


def assert_digest(file, expected):
    actual = digest(file)
    if actual != expected:
        raise ValueError(f"Input changed: {file} {actual}")
    return actual


def cache_files(root):
    return [{"path": p.relative_to(root).as_posix(), "bytes": p.stat().st_size, "sha256": digest(p)}
            for p in sorted(root.rglob("*")) if p.is_file()]


def make_data_fixture(folder, name):
    train, val = [folder / "data" / "images" / split for split in ("train", "val")]
    for p in (train, val):
        p.mkdir(parents=True)
        if name == "bad-data":
            (p / "damaged.jpg").write_bytes(CORRUPT_IMAGE_BYTES)
    yaml = folder / "data" / "fixture.yaml"
    yaml.write_text(f"path: {yaml.parent.as_posix()}\ntrain: images/train\nval: images/val\nnames: [object]\n",
                    encoding="utf-8")
    return yaml, [file_info(p) for p in (yaml, *sorted(train.iterdir()), *sorted(val.iterdir()))]


def copy_for_resume(torch, source, expected_sha, folder, name):
    # The source is our recorded interrupted checkpoint. Read it only after hash validation.
    assert_digest(source, expected_sha)
    saved = torch.load(source, weights_only=False, map_location="cpu")
    if not saved["optimizer"]["state"] or not 0 <= saved["epoch"] < saved["train_args"]["epochs"] - 1:
        raise ValueError("The frozen checkpoint has no live resume state")
    fixture = folder / "fixture.pt"
    change = {"source": file_info(source), "original_epoch": saved["epoch"],
              "original_optimizer_tensor_states": len(saved["optimizer"]["state"])}
    if name == "corrupt":
        with source.open("rb") as f:
            fixture.write_bytes(f.read(64))
        change["mutation"] = "first 64 bytes only"
    elif name == "no-optimizer":
        saved.pop("optimizer")
        torch.save(saved, fixture)
        change["mutation"] = "delete optimizer key only"
    else:
        saved["epoch"] = saved["train_args"]["epochs"] + 1
        change["mutation"] = f"set epoch={saved['epoch']}, beyond total={saved['train_args']['epochs']}"
        torch.save(saved, fixture)
    change["input"] = file_info(fixture)
    return fixture, change


def child(cfg, name):
    folder = Path(cfg["root"]) / name
    row = {"name": name, "started_utc": utc(), "pid": os.getpid(), "ppid": os.getppid(), "stage": "identity",
           "training_events": [], "actual_batch_count": 0}
    try:
        import torch
        import ultralytics
        from ultralytics import YOLO, settings
        if not torch.version.hip or ultralytics.__version__ != "8.4.214":
            raise RuntimeError("Unexpected training build")
        devices = [torch.cuda.get_device_properties(i) for i in range(torch.cuda.device_count())]
        selected = [i for i, p in enumerate(devices) if p.gcnArchName.split(":")[0] == "gfx1201" and "9070" in p.name]
        if len(selected) != 1:
            raise RuntimeError(f"Physical RX 9070 XT ambiguous: {devices}")
        gpu = selected[0]
        torch.cuda.set_device(gpu)
        row["device"] = {"ordinal": gpu, "name": devices[gpu].name, "gfx": devices[gpu].gcnArchName,
                         "total_bytes": devices[gpu].total_memory, "visible": [p.name for p in devices]}
        row["runtime"] = {"torch": torch.__version__, "hip": torch.version.hip, "ultralytics": ultralytics.__version__,
                          "rocm": importlib.metadata.version("rocm-sdk-core"), "python": sys.version,
                          "executable": sys.executable}
        model_path = Path(cfg["model"])
        assert_digest(model_path, MODEL_SHA)
        settings.update({"datasets_dir": cfg["datasets"], "weights_dir": str(model_path.parent),
                         "runs_dir": str(Path(cfg["root"]) / "runs")})
        if name == "workers0":
            print(json.dumps({"selected_ordinal": gpu, "yolo_settings_initialized": True}))
            row["identity_only"] = True
            return 0

        data = "coco8.yaml"
        if name in ("bad-data", "empty-data"):
            data_file, row["input_files"] = make_data_fixture(folder, name)
            row["split_files"] = {s: sorted(p.name for p in (data_file.parent / "images" / s).iterdir())
                                  for s in ("train", "val")}
            data = str(data_file)
        resume = name in ("corrupt", "no-optimizer", "bad-epoch")
        if resume:
            row["stage"] = "prepare fixture"
            model_path, row["fixture"] = copy_for_resume(torch, Path(cfg["source"]), cfg["expected_source_sha256"], folder, name)
        else:
            row["model"] = file_info(model_path)
        train = {"data": data, "epochs": 3, "batch": 1, "imgsz": 320, "device": gpu, "workers": 0,
                 "nbs": 64, "seed": 0, "amp": True, "plots": False, "verbose": False, "cache": False,
                 "save": True, "project": str(folder), "name": "train", "save_dir": str(folder / "train")}
        if resume:
            train["resume"] = True
        row["requested_args"] = train
        if name == "limited-oom":
            row["limit_bytes"] = 128 * 1024**2
            row["limit_fraction"] = row["limit_bytes"] / devices[gpu].total_memory
            row["stage"] = "set per-process allocator cap"
            torch.cuda.set_per_process_memory_fraction(row["limit_fraction"], gpu)
            if hasattr(torch.cuda, "get_per_process_memory_fraction"):
                row["readback_fraction"] = torch.cuda.get_per_process_memory_fraction(gpu)

        elif name == "recovery" and hasattr(torch.cuda, "get_per_process_memory_fraction"):
            row["readback_fraction"] = torch.cuda.get_per_process_memory_fraction(gpu)

        row["stage"] = "YOLO(checkpoint)"
        model = YOLO(str(model_path))

        def started(trainer):
            if name.startswith(("cold-", "warm-")) or name == "recovery":
                data_root = Path(trainer.data["path"])
                data_files = [{"path": f.relative_to(data_root).as_posix(), "bytes": f.stat().st_size, "sha256": digest(f)}
                              for f in sorted(data_root.rglob("*")) if f.is_file() and f.suffix.lower() in
                              {".jpg", ".jpeg", ".png", ".txt", ".yaml"}]
                row["dataset"] = {"root": str(data_root), "files": data_files}
            row["training_events"].append({"hook": "on_train_start", "start_epoch": trainer.start_epoch,
                                           "resume": trainer.resume, "device": str(trainer.device),
                                           "epochs": trainer.epochs, "optimizer": type(trainer.optimizer).__name__,
                                           "actual_amp": bool(trainer.amp), "save_dir": str(trainer.save_dir)})

        def batch_end(trainer):
            if next(trainer.model.parameters()).device == torch.device("cuda", gpu):
                row["actual_batch_count"] += 1

        model.add_callback("on_train_start", started)
        model.add_callback("on_train_batch_end", batch_end)
        row["stage"] = "YOLO.train"
        model.train(**train)
        row["stage"] = "return"
        row["checkpoints"] = [file_info(p) for p in (model.trainer.best, model.trainer.last) if p.is_file()]
        row["call_returned"] = True
        return 0
    except Exception as ex:
        row.update({"call_returned": False, "error_type": f"{type(ex).__module__}.{type(ex).__qualname__}",
                    "error": str(ex), "traceback": traceback.format_exc()})
        traceback.print_exc()
        return 1
    finally:
        row["finished_utc"] = utc()
        write(folder / "result.json", row)


def invoke(cmd, env, folder, label, timeout):
    import psutil

    def live_processes(owned):
        live = []
        for pid, born in owned:
            try:
                p = psutil.Process(pid)
                if p.create_time() == born and p.is_running():
                    live.append(p)
            except psutil.NoSuchProcess:
                pass
        return live

    before = time.monotonic()
    result = {"command": list(map(str, cmd)), "start_utc": utc(), "timeout_seconds": timeout}
    with (folder / (label + ".stdout.raw")).open("xb") as out, (folder / (label + ".stderr.raw")).open("xb") as err:
        proc = subprocess.Popen(cmd, cwd=folder, env=env, stdout=out, stderr=err)
        result["launcher_pid"] = proc.pid
        root = psutil.Process(proc.pid)
        known = {}
        while proc.poll() is None:
            try:
                for item in [root, *root.children(recursive=True)]:
                    try:
                        info = item.as_dict(attrs=("pid", "ppid", "name", "create_time"))
                        known[(item.pid, info["create_time"])] = info
                    except psutil.NoSuchProcess:
                        pass
            except psutil.NoSuchProcess:
                pass
            if time.monotonic() - before >= timeout and proc.poll() is None:
                result["timed_out"] = True
                try:
                    stopped = subprocess.run(["taskkill", "/PID", str(proc.pid), "/T", "/F"], capture_output=True, timeout=30)
                    result["taskkill_exit"] = stopped.returncode
                    (folder / (label + ".taskkill.raw")).write_bytes(stopped.stdout + stopped.stderr)
                except subprocess.TimeoutExpired as ex:
                    result["taskkill_timeout"] = True
                    (folder / (label + ".taskkill.raw")).write_bytes((ex.stdout or b"") + (ex.stderr or b""))
                break
            time.sleep(0.5)
        survivors = live_processes(known)
        if survivors:
            psutil.wait_procs(survivors, timeout=3)
        remaining = live_processes(known)
        result["known_owned_processes"] = list(known.values())
        result["survivors_before_cleanup"] = [known[(p.pid, p.create_time())] for p in remaining]
        for p in remaining:
            try:
                p.kill()
            except psutil.NoSuchProcess:
                pass
        if remaining:
            psutil.wait_procs(remaining, timeout=5)
        result["post_exit_survivors"] = [known[(p.pid, p.create_time())] for p in live_processes(known)]
        result["exit_code"] = proc.poll()
    result.update({"seconds": round(time.monotonic() - before, 3), "finish_utc": utc(),
                   "stdout_sha256": digest(folder / (label + ".stdout.raw")), "stderr_sha256": digest(folder / (label + ".stderr.raw"))})
    write(folder / (label + ".envelope.json"), result)
    return result


def archive(root):
    dest = root.with_suffix(".zip")
    allowed = {".raw", ".json", ".jsonl", ".log", ".yaml", ".csv"}
    temporary = dest.with_suffix(".part")
    with zipfile.ZipFile(temporary, "w", compression=zipfile.ZIP_DEFLATED, compresslevel=3) as out:
        for file in sorted(root.rglob("*")):
            if file.is_file() and file.suffix in allowed and not {"caches", "settings"} & set(file.relative_to(root).parts):
                out.write(file, arcname=file.relative_to(root))
    temporary.replace(dest)
    print("Archive", dest, digest(dest), flush=True)


def run(args):
    if os.name != "nt" or sys.prefix == sys.base_prefix:
        raise RuntimeError("Use the dedicated native Windows venv")
    cfg = {k: str(v.resolve()) for k, v in vars(args).items() if isinstance(v, Path)}
    root = Path(cfg["root"])
    root.mkdir(parents=True, exist_ok=False)
    index = []
    try:
        assert_digest(Path(sys.prefix).parent / "lock-gfx1201-nightly.json", WHEEL_LOCK_SHA)
        cfg["lock_sha256"] = WHEEL_LOCK_SHA
        assert_digest(Path(cfg["model"]), MODEL_SHA)
        assert_digest(Path(cfg["sample"]), SAMPLE_SHA)
        if not re.fullmatch(r"[0-9a-f]{64}", args.expected_source_sha256):
            raise ValueError("Use the recorded SHA256 of your trusted, locally produced interruption")
        cfg["expected_source_sha256"] = args.expected_source_sha256
        cfg["entry_sha256"] = digest(Path(__file__))
        cfg["order"] = args.only
        write(root / "config.json", cfg)
        env = os.environ.copy()
        env.update({"YOLO_CONFIG_DIR": str(root / "settings"), "PYTHONIOENCODING": "utf-8",
                    "PYTHONNOUSERSITE": "1", "YOLO_AUTOINSTALL": "false", "YOLO_OFFLINE": "true",
                    "PYTORCH_HIP_ALLOC_CONF": "pinned_use_hip_host_register:True"})
        for key in ("HIP_VISIBLE_DEVICES", "CUDA_VISIBLE_DEVICES", "ROCR_VISIBLE_DEVICES", "GPU_DEVICE_ORDINAL"):
            env.pop(key, None)
        driver = [sys.executable, "-B", str(Path(__file__).resolve()), "--child", str(root / "config.json")]
        for name in args.only:
            folder = root / name
            folder.mkdir()
            row = {"name": name}
            try:
                leg_env = env.copy()
                cache = None
                if name.startswith(("cold-", "warm-")):
                    cache = root / "caches" / name[-1]
                    if name.startswith("cold-"):
                        for part in CACHE_ENV.values():
                            (cache / part).mkdir(parents=True, exist_ok=False)
                    elif not cache.is_dir():
                        raise RuntimeError("No paired cold attempt for this cache")
                    row["cache_before"] = cache_files(cache)
                    leg_env.update({key: str(cache / part) for key, part in CACHE_ENV.items()})
                    leg_env["AMD_COMGR_CACHE"] = "1"
                    row["cache_env"] = {key: leg_env[key] for key in (*CACHE_ENV, "AMD_COMGR_CACHE")}
                row["process"] = invoke([*driver, name], leg_env, folder, "child", 480)
                if row["process"]["post_exit_survivors"]:
                    raise RuntimeError("Owned test processes still active")
                if cache is not None:
                    row["cache_after"] = cache_files(cache)
                if name == "workers0" and row["process"]["exit_code"] == 0:
                    harness = Path(cfg["harness"])
                    row["harness_sha256"] = {fn: assert_digest(harness / fn, sha) for fn, sha in HARNESS_SHA.items()}
                    ident = json.loads((folder / "result.json").read_text(encoding="utf-8"))
                    device = str(ident["device"]["ordinal"])
                    cmd = [sys.executable, "-B", str(harness / "supervise_case.py"), "--model", cfg["model"],
                           "--data", "coco128.yaml", "--sample", cfg["sample"], "--epochs", "5", "--batch", "8",
                           "--workers", "0", "--precision", "amp", "--device", device, "--out-dir", str(folder / "supervised")]
                    row["supervised"] = invoke(cmd, leg_env, folder, "supervisor", 900)
            except Exception:
                row["controller_error"] = traceback.format_exc()
            index.append(row)
            write(root / "index.json", index)
            print(name, row.get("process", {}).get("exit_code"), row.get("supervised", {}).get("exit_code"), flush=True)
            if any(row.get(k, {}).get("post_exit_survivors") for k in ("process", "supervised")):
                break
    finally:
        archive(root)


if __name__ == "__main__":
    if len(sys.argv) == 4 and sys.argv[1] == "--child":
        sys.exit(child(json.loads(Path(sys.argv[2]).read_text(encoding="utf-8")), sys.argv[3]))
    base = Path(sys.prefix).parent
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--root", type=Path, required=True)
    parser.add_argument("--model", type=Path, default=Path.home() / "models/ultralytics/v8.4.0/yolo26n.pt")
    parser.add_argument("--sample", type=Path, default=Path(sys.prefix) / "Lib/site-packages/ultralytics/assets/bus.jpg")
    parser.add_argument("--source", type=Path, default=base / "evidence/detect-resume-001/interrupted-source.pt")
    parser.add_argument("--expected-source-sha256", default=SOURCE_SHA,
                        help="Trusted interrupted-source.pt hash. Override for an independently reproduced checkpoint.")
    parser.add_argument("--harness", type=Path, default=base / "validation-harness-v3")
    parser.add_argument("--datasets", type=Path, default=base / "datasets")
    parser.add_argument("--only", nargs="+", choices=ALL_LEGS, default=list(ALL_LEGS))
    run(parser.parse_args())
