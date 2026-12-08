"""Collect sidecar evidence for the unmodified #24 training tools on native Windows."""
from __future__ import annotations

import argparse
import csv
import hashlib
import json
import os
import platform
import shutil
import subprocess
import sys
import time
import traceback
import zipfile
from pathlib import Path

STAGE = Path(__file__).resolve().parent
ROOT = STAGE.parent
BASE = Path(r"C:\r22a7")
OLD_STAGE = Path(r"C:\wr1202\stage\mainline-training-native-20261204-004")
REPO = OLD_STAGE / "source"
TOOLS = REPO / "scripts/r22a7_gfx1201"
PLAN = json.loads((STAGE / "plan.json").read_text(encoding="utf-8"))
RECEIPTS = ROOT / "receipts"
ENV = RECEIPTS / "environment"
CASES = ROOT / "cases"
SAMPLE = ROOT / "inputs/bus.jpg"
LOCK = BASE / "lock-gfx1201-nightly.json"
PREFLIGHT = ENV / "physical-preflight.json"


def digest(path):
    with path.open("rb") as f:
        return hashlib.file_digest(f, "sha256").hexdigest()


def read(path):
    return json.loads(path.read_text(encoding="utf-8-sig"))


def write(path, data):
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(path.suffix + ".partial")
    tmp.write_text(json.dumps(data, ensure_ascii=False, indent=2, allow_nan=False) + "\n", encoding="utf-8")
    tmp.replace(path)


def command(directory, name, args, cwd=ROOT):
    directory.mkdir(parents=True, exist_ok=True)
    argv = [str(s) for s in args]
    write(directory / (name + ".command.json"), {"argv": argv, "cwd": str(cwd)})
    start = time.monotonic()
    with (directory / (name + ".stdout.log")).open("xb") as out, (directory / (name + ".stderr.log")).open("xb") as err:
        proc = subprocess.Popen(argv, cwd=cwd, stdout=out, stderr=err)
        code = proc.wait()
    write(directory / (name + ".exit.json"), {"pid": proc.pid, "exit": code, "seconds": round(time.monotonic()-start, 3)})
    return code


def bundle(name, files):
    directory = ROOT / "transfer"
    directory.mkdir(exist_ok=True)
    target = directory / (name + ".zip")
    if target.exists():
        raise FileExistsError(target)
    tmp = target.with_suffix(".partial")
    with zipfile.ZipFile(tmp, "w", zipfile.ZIP_DEFLATED) as z:
        for path in sorted(set(files)):
            if path.is_file():
                z.write(path, path.relative_to(ROOT).as_posix())
    tmp.replace(target)
    write(target.with_suffix(".json"), {"file": target.name, "bytes": target.stat().st_size, "sha256": digest(target)})


def setup():
    import psutil
    import torch
    from ultralytics import settings
    from ultralytics.utils import downloads

    ENV.mkdir(parents=True, exist_ok=False)
    if Path(sys.executable).resolve() != BASE / "venv/Scripts/python.exe" or digest(LOCK) != PLAN["lock_sha256"]:
        raise RuntimeError("Unexpected interpreter or lock")
    parent = subprocess.check_output(["git", "rev-parse", "HEAD"], cwd=REPO, text=True).strip()
    files = {name: digest(REPO / name) for name in PLAN["source_files"]}
    if parent != PLAN["source_commit"] or files != PLAN["source_files"]:
        raise ValueError("Parent release files differ from the frozen source")
    write(ENV / "source.json", {"head": parent, "files": files, "source_tree": str(REPO)})
    shutil.copyfile(LOCK, ENV / "wheel-lock.json")
    for label, arguments in (("pip-check", ["check"]), ("installed", ["list", "--format=json"])):
        if command(ENV, label, [sys.executable, "-I", "-m", "pip", *arguments]):
            raise RuntimeError(label)
    indices = [i for i in range(torch.cuda.device_count())
               if "9070 XT" in torch.cuda.get_device_name(i) and torch.cuda.get_device_properties(i).gcnArchName.split(":")[0] == "gfx1201"]
    if len(indices) != 1:
        raise RuntimeError(f"RX 9070 XT device selection: {indices}")
    i = indices[0]
    write(ENV / "resources.json", {"gpu_free_total_bytes": list(torch.cuda.mem_get_info(i)), "system_memory": psutil.virtual_memory()._asdict(),
                                  "cpu_count": os.cpu_count(), "cpu_percent": psutil.cpu_percent(0.5), "processor": platform.processor(),
                                  "disk_free": shutil.disk_usage(ROOT).free, "devices": [torch.cuda.get_device_name(j) for j in range(torch.cuda.device_count())],
                                  "environment": {key: os.getenv(key) for key in ("PYTORCH_HIP_ALLOC_CONF","HIP_VISIBLE_DEVICES","CUDA_VISIBLE_DEVICES","GPU_DEVICE_ORDINAL","ROCR_VISIBLE_DEVICES","YOLO_CONFIG_DIR")}})
    if command(ENV, "preflight", [sys.executable, "-B", TOOLS / "preflight.py", "--wheel-lock", LOCK, "--device-index", i, "--out", PREFLIGHT]):
        raise RuntimeError("Physical preflight failed")
    shared_weights = Path(os.environ["USERPROFILE"]) / "models/ultralytics/v8.4.0"
    weight_dir = ROOT / "inputs/weights"
    weight_dir.mkdir(parents=True, exist_ok=True)
    sample_source = Path(r"C:\g3q001\bundle-v4b\assets\bus.jpg")
    shutil.copyfile(sample_source, SAMPLE)
    if digest(SAMPLE) != PLAN["sample_sha256"]:
        raise RuntimeError("Sample differs")
    settings.update({"datasets_dir": str(BASE / "datasets"), "weights_dir": str(weight_dir), "runs_dir": str(ROOT / "yolo-runs"), "sync": False})
    weights = {}
    for cid, asset in PLAN["weights"].items():
        resolved = weight_dir / asset["file"]
        if not resolved.exists():
            os.link(shared_weights / asset["file"], resolved)
        weight_sha = digest(resolved)
        if weight_sha != asset["sha256"] or resolved.stat().st_size != asset["bytes"]:
            raise RuntimeError(f"Official release digest or length differs: {cid}")
        weights[cid] = {**asset, "path": str(resolved), "verified_sha256": weight_sha}
    write(ENV / "official-weights.json", weights)
    # A fresh interpreter resolves every basename through the new process-local Ultralytics settings.
    if command(ENV, "resolve-weights", [sys.executable, "-B", __file__, "resolve"]):
        raise RuntimeError("The training weight names did not resolve to the verified files")
    datasets = {}
    for name, info in PLAN["datasets"].items():
        data = BASE / "datasets" / info["directory"]
        rows = [{"file": p.relative_to(data).as_posix(), "bytes": p.stat().st_size, "sha256": digest(p)}
                for p in sorted(data.rglob("*")) if p.is_file() and p.suffix.lower() in {".jpg", ".jpeg", ".png", ".bmp", ".tif", ".tiff", ".txt", ".yaml"}]
        if not rows:
            raise ValueError(f"Empty dataset {data}")
        cfg = Path(sys.prefix) / "Lib/site-packages/ultralytics/cfg/datasets" / name
        if cfg.is_file():
            (ENV / "dataset-configs").mkdir(exist_ok=True)
            shutil.copyfile(cfg, ENV / "dataset-configs" / name)
        datasets[name] = {**info, "root": str(data), "config_sha256": digest(cfg) if cfg.is_file() else None,
                          "images_by_split": {split: sum(split in Path(r["file"]).parts and Path(r["file"]).suffix.lower() in {".jpg",".png",".jpeg"}
                                                         and not {"labels","masks","depth"}.intersection(Path(r["file"]).parts) for r in rows)
                                              for split in ("train","val","test")}, "files": rows}
    write(ENV / "datasets.json", datasets)
    write(ENV / "sample.json", {"source": PLAN["sample_source"], "file": str(SAMPLE), "bytes": SAMPLE.stat().st_size, "sha256": digest(SAMPLE)})
    from importlib.metadata import distribution
    record = []
    for package, filename in (("rocm-sdk-libraries", "miopen.dll"), ("rocm-sdk-core", "therock_manifest.json")):
        for item in distribution(package).files or []:
            if item.name.lower() == filename:
                p = Path(item.locate())
                record.append({"package": package, "relative_file": str(item), "record_size": item.size,
                               "record_hash": str(item.hash) if item.hash else None,
                               "sha256": digest(p), "bytes": p.stat().st_size})
    write(ENV / "sdk-record.json", record)
    bundle("environment", ENV.rglob("*"))


def resolve():
    from ultralytics.utils.downloads import attempt_download_asset
    observed = {}
    for cid, asset in read(ENV / "official-weights.json").items():
        p = Path(attempt_download_asset(asset["file"])).resolve()
        if p != Path(asset["path"]):
            raise RuntimeError(f"Unexpected resolved weight for {cid}: {p}")
        observed[cid] = {"basename": asset["file"], "loaded_path": str(p), "sha256": asset["sha256"]}
    write(ENV / "weight-resolution.json", observed)


def train(cid):
    prior = set((CASES / cid).glob("*"))
    side = RECEIPTS / "commands" / cid / f"{len(prior)+1:02}"
    index = read(PREFLIGHT)["device_index"]
    args = [sys.executable, "-B", TOOLS / "run_case.py", "run", "--model", cid, "--phase", "train",
            "--preflight", PREFLIGHT, "--wheel-lock", LOCK, "--sample-image", SAMPLE, "--out-root", CASES,
            "--device", index, "--batch", 1, "--epochs", 3, "--workers", 0, "--timeout-seconds", 900]
    code = command(side, "native", args)
    attempts = sorted(set((CASES / cid).glob("*")) - prior)
    files = list(side.rglob("*"))
    for run in attempts:
        files += [p for p in run.rglob("*") if p.is_file() and p.name in {
            "config.json","envelope.json","child_result.json","stdout.raw","stderr.raw","args.yaml","results.csv"}]
    write(side / "attempts.json", {"model": cid, "attempts": [p.name for p in attempts], "exit": code})
    files.append(side / "attempts.json")
    bundle(f"{cid}-{side.name}", files)
    return code


def check_depth(checkpoint, role, sample, imgsz, device, output):
    import torch
    import ultralytics
    from ultralytics import YOLO
    receipt = read(checkpoint)
    registered = receipt["checkpoints"][role]
    path = Path(registered["path"])
    if digest(path) != registered["sha256"] or path.stat().st_size != registered["bytes"] or digest(sample) != PLAN["sample_sha256"]:
        raise RuntimeError("Bytes differ from capture")
    prop = torch.cuda.get_device_properties(device)
    if prop.gcnArchName.split(":")[0] != "gfx1201" or "9070 XT" not in prop.name or not torch.version.hip:
        raise RuntimeError("Unexpected physical device")
    model = YOLO(str(path))
    predictions = model.predict(source=str(sample), device=str(device), imgsz=imgsz, save=False, verbose=False)
    if model.predictor.device != torch.device(f"cuda:{device}") or len(predictions) != 1:
        raise RuntimeError("Unexpected predictor or frame count")
    image = predictions[0].depth.data
    if image.device != model.predictor.device or image.ndim != 2 or not image.is_floating_point() or image.numel() == 0:
        raise RuntimeError(f"Invalid depth output {image.shape}, {image.device}")
    finite = image.isfinite()
    values = image[finite]
    counts = {"pixels": image.numel(), "finite": values.numel(), "nan": int(image.isnan().sum().item()),
              "positive_inf": int(image.isposinf().sum().item()), "negative_inf": int(image.isneginf().sum().item())}
    lower = float(values.min()) if values.numel() else None
    upper = float(values.max()) if values.numel() else None
    write(output, {"model": receipt["case_id"], "attempt": checkpoint.parent.name,"role": role,
                   "checkpoint": registered, "sample": str(sample), "sample_sha256": digest(sample), "imgsz": imgsz,
                   "gpu": prop.name, "gfx": prop.gcnArchName, "device": str(image.device), "dtype": str(image.dtype),
                   "shape": list(image.shape), **counts, "finite_min": lower, "finite_max": upper,
                   "nonconstant": lower < upper if lower is not None else None, "torch": torch.__version__,
                   "ultralytics": ultralytics.__version__, "hip": torch.version.hip,
                   "status": "FINITE" if counts["finite"] == counts["pixels"] else "NONFINITE"})
    return 0 if counts["finite"] == counts["pixels"] else 2


def depth_all():
    for cfg_file in sorted(CASES.glob("*-depth/*/config.json")):
        cfg = read(cfg_file)
        source = cfg_file.parent / "child_result.json"
        if not source.exists():
            continue
        for role in read(source).get("checkpoints", {}):
            out = RECEIPTS / "depth" / cfg["case"]["id"] / cfg_file.parent.name / role
            out.mkdir(parents=True, exist_ok=False)
            command(out, "reload", [sys.executable, "-B", __file__, "depth", source, role, SAMPLE, cfg["imgsz"], cfg["device"], out / "pixels.json"])
            bundle(f"depth-{cfg_file.parent.parent.name}-{cfg_file.parent.name}-{role}", out.iterdir())


def main():
    action, *args = sys.argv[1:]
    os.environ.update(PYTHONNOUSERSITE="1", PYTHONIOENCODING="utf-8", YOLO_AUTOINSTALL="false", YOLO_OFFLINE="true",
                      YOLO_CONFIG_DIR=str(ROOT / "settings"), PYTORCH_HIP_ALLOC_CONF="pinned_use_hip_host_register:True")
    for key in ("CUDA_VISIBLE_DEVICES","HIP_VISIBLE_DEVICES","GPU_DEVICE_ORDINAL","ROCR_VISIBLE_DEVICES"):
        os.environ.pop(key, None)
    os.environ["PATH"] = str(OLD_STAGE / "git-local") + os.pathsep + os.environ["PATH"]
    if action == "resolve":
        resolve()
    elif action == "depth":
        return check_depth(Path(args[0]), args[1], Path(args[2]), int(args[3]), int(args[4]), Path(args[5]))
    elif action == "group":
        label, *models = args
        job = ROOT / "jobs" / label
        state = {"group": label, "pid": os.getpid(), "completed": []}
        try:
            if models == ["setup"]:
                setup()
            elif models == ["depth"]:
                depth_all()
            else:
                for cid in models:
                    if cid not in PLAN["execution_order"]:
                        raise ValueError(cid)
                    state["current"] = cid
                    write(job / "progress.json", state)
                    state["completed"].append({"model": cid, "exit": train(cid)})
            state["exit"] = 0
        except Exception:
            state.update(exit=1, error=traceback.format_exc())
        write(job / "done.json", state)
        return state["exit"]
    else:
        raise ValueError(action)
    return 0


if __name__ == "__main__":
    sys.exit(main())
