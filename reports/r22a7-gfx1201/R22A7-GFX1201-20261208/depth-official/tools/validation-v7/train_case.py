"""Standard Ultralytics train/evaluate worker with strict, observable AMP evidence.

Run under a native Windows ROCm venv. A parent must capture stdout/stderr and
independently own timeouts/process-tree cleanup. No CPU fallback or AMP override.
"""
from __future__ import annotations

import argparse
import json
import math
import os
from pathlib import Path
import platform
import subprocess
import sys
import time
import traceback

from common import ValidationFailure, environment, loaded_rocm_dlls, own_process_identity, process_snapshot, sha256, utc, write_json
from process_ownership import monitor_owned_command


def metrics_dict(metrics):
    values = getattr(metrics, "results_dict", {}) or {}
    result = {}
    for key, value in values.items():
        number = float(value)
        if not math.isfinite(number):
            raise ValidationFailure("NONFINITE_METRIC: " + str(key))
        result[str(key)] = number
    return result


def resolved_model_file(model, requested):
    path = Path(getattr(model, "ckpt_path", None) or requested)
    if not path.is_file():
        return {"requested": requested, "resolved_path": str(path), "sha256": None, "status": "NOT_LOCALLY_IDENTIFIED"}
    return {"requested": requested, "resolved_path": str(path.resolve()), "sha256": sha256(path), "bytes": path.stat().st_size, "status": "HASHED_LOCAL_BYTES"}


def dataset_inventory(trainer, out):
    rows = []
    for split, loader in (("train", trainer.train_loader), ("val", trainer.test_loader)):
        dataset = loader.dataset
        images = getattr(dataset, "im_files", None)
        if images is None:
            images = [x[0] for x in getattr(dataset, "samples", [])]
        labels = getattr(dataset, "label_files", [])
        for kind, paths in (("image", images), ("label", labels)):
            for value in paths or []:
                path = Path(value)
                if path.is_file():
                    rows.append({"split": split, "kind": kind, "path": str(path.resolve()), "bytes": path.stat().st_size, "sha256": sha256(path)})
    payload = {"status": "OBSERVED_DATASET_FILE_LISTS", "files": rows, "note": "Only paths exposed by each actual dataset's im_files/samples and label_files are inventoried; missing lists are not invented."}
    write_json(out, payload)
    return {"path": str(Path(out).resolve()), "sha256": sha256(out), "file_count": len(rows)}


def checkpoint_reference(torch, path):
    path = Path(path)
    if not path.is_file():
        raise ValidationFailure("RESUME_CHECKPOINT_MISSING")
    digest = sha256(path)
    checkpoint = torch.load(path, map_location="cpu", weights_only=False)
    if not isinstance(checkpoint, dict) or type(checkpoint.get("epoch")) is not int or checkpoint["epoch"] < 0:
        raise ValidationFailure("RESUME_CHECKPOINT_FINISHED_OR_INVALID_EPOCH")
    optimizer = checkpoint.get("optimizer")
    if not isinstance(optimizer, dict) or not optimizer.get("state"):
        raise ValidationFailure("RESUME_CHECKPOINT_MISSING_OPTIMIZER")
    ema = checkpoint.get("ema")
    if ema is None or not hasattr(ema, "state_dict"):
        raise ValidationFailure("RESUME_CHECKPOINT_MISSING_EMA_MODEL")
    reference = {"path": str(path.resolve()), "sha256": digest, "bytes": path.stat().st_size, "epoch": checkpoint["epoch"], "optimizer": optimizer, "scaler": checkpoint.get("scaler"), "ema_state": ema.float().state_dict(), "ema_updates": checkpoint.get("updates"), "best_fitness": checkpoint.get("best_fitness"), "keys": sorted(checkpoint.keys())}
    del checkpoint
    return reference


def compact_checkpoint_reference(reference):
    return {key: value for key, value in reference.items() if key not in {"optimizer", "scaler", "ema_state"}} | {"optimizer_state_entries": len(reference["optimizer"]["state"]), "scaler_serialized": bool(reference.get("scaler")), "ema_tensor_count": len(reference["ema_state"])}


def evaluate(args, torch, ordinal):
    from ultralytics import YOLO
    from amp_observer import tensor_leaves
    root = Path(args.out_dir)
    model = YOLO(args.model)
    observed = []
    def val_started(validator):
        owner = getattr(validator, "model", None)
        owner_device = getattr(owner, "device", None)
        observed.append({"device": str(validator.device),
                         "model_device": "UNKNOWN" if owner_device is None else str(owner_device),
                         "model_device_status": "NOT_EXPOSED_BY_VALIDATOR" if owner_device is None else "OBSERVED"})
    model.add_callback("on_val_start", val_started)
    validation = model.val(data=args.data, imgsz=args.imgsz, batch=args.batch, device=ordinal, workers=args.workers, plots=False, verbose=False, project=str(root), name="validation", exist_ok=False)
    if not observed or any(row["device"] != "cuda:" + str(ordinal) for row in observed):
        raise ValidationFailure("VALIDATOR_WRONG_DEVICE: " + str(observed))
    predictions = model.predict(source=args.sample, imgsz=args.imgsz, device=ordinal, save=False, verbose=False)
    tensors = []
    for result in predictions:
        for key, value in vars(result).items():
            data = getattr(value, "data", value)
            for tensor in tensor_leaves(data, torch):
                tensors.append({"field": key, "shape": list(tensor.shape), "dtype": str(tensor.dtype), "device": str(tensor.device), "finite": bool(tensor.isfinite().all())})
    if not predictions or not tensors or any(row["device"] != "cuda:" + str(ordinal) or not row["finite"] for row in tensors):
        raise ValidationFailure("PREDICT_RESULT_NOT_FINITE_TARGET_GPU: " + str(tensors))
    metrics = metrics_dict(validation)
    if not metrics:
        raise ValidationFailure("VALIDATION_METRICS_EMPTY")
    return {"status": "PASS", "model": resolved_model_file(model, args.model), "validation": {"metrics": metrics, "device_observations": observed}, "prediction": {"results_count": len(predictions), "predictor_device": str(model.predictor.device), "result_tensors": tensors}, "sample": {"path": str(Path(args.sample).resolve()), "sha256": sha256(args.sample)}, "loaded_rocm_dlls": loaded_rocm_dlls()}


def train(args, torch, ordinal):
    from ultralytics import YOLO
    from amp_observer import TrainingObserver
    root = Path(args.out_dir)
    reference = checkpoint_reference(torch, args.resume) if args.resume else None
    model = YOLO(args.resume or args.model)
    observer = TrainingObserver(torch, root, requested_precision=args.precision, expected_device=ordinal, resume_reference=reference, pause_epoch=args.pause_after_checkpoint_epoch)
    for event in ("on_pretrain_routine_end", "on_train_epoch_start", "on_train_batch_end", "on_model_save", "on_train_end"):
        model.add_callback(event, getattr(observer, event))
    standard_observer = None
    if args.optimizer is not None and str(args.optimizer).lower() == "musgd":
        from standard_path_observer import StandardPathObserver
        standard_observer = StandardPathObserver(torch, root, ordinal)
        for event in ("on_pretrain_routine_end", "on_train_epoch_start", "on_train_batch_start", "on_train_epoch_end", "on_train_end"):
            model.add_callback(event, getattr(standard_observer, event))
    inventory = {}
    def record_dataset(trainer):
        inventory.update(dataset_inventory(trainer, root / "dataset-files.json"))
    model.add_callback("on_pretrain_routine_end", record_dataset)
    result = {"status": "RUNNING", "input_model": resolved_model_file(model, args.resume or args.model), "resume_source": compact_checkpoint_reference(reference) if reference else None}
    try:
        if args.resume:
            training_metrics = model.train(resume=True, device=ordinal, workers=args.workers)
        else:
            precision = {"amp": True, "fp32": False, "bf16": "bf16"}[args.precision]
            extra = {"nbs": args.nbs} if args.nbs is not None else {}
            if args.optimizer is not None:
                extra["optimizer"] = args.optimizer
            if args.lr0 is not None:
                extra["lr0"] = args.lr0
            if args.warmup_bias_lr is not None:
                extra["warmup_bias_lr"] = args.warmup_bias_lr
            training_metrics = model.train(data=args.data, epochs=args.epochs, imgsz=args.imgsz, batch=args.batch, device=ordinal, workers=args.workers, amp=precision, project=str(root / "runs"), name="train", exist_ok=False, save=True, plots=False, seed=args.seed, verbose=True, **extra)
        trainer = model.trainer
        observed = observer.summary()
        result.update({"training_observation": observed, "dataset_inventory": inventory, "metrics": metrics_dict(training_metrics), "save_dir": str(trainer.save_dir), "final_epoch": int(trainer.epoch), "start_epoch": int(trainer.start_epoch), "total_epochs": int(trainer.epochs), "peak_torch_allocated_bytes": torch.cuda.max_memory_allocated(ordinal)})
        for key, checkpoint in (("best", trainer.best), ("last", trainer.last)):
            path = Path(checkpoint)
            if not path.is_file():
                raise ValidationFailure("MISSING_" + key.upper() + "_CHECKPOINT")
            result[key + "_checkpoint"] = {"path": str(path.resolve()), "sha256": sha256(path), "bytes": path.stat().st_size}
        if standard_observer is not None:
            result["standard_path_observation"] = standard_observer.summary()
            if result["standard_path_observation"]["status"] != "PASS":
                raise ValidationFailure("STANDARD_PATH_OBSERVER_FAILED: " + ",".join(result["standard_path_observation"]["errors"]))
        if observed["status"] != "PASS":
            raise ValidationFailure("TRAINING_OBSERVER_FAILED: " + ",".join(observed["errors"]))
        if trainer.epoch + 1 != trainer.epochs:
            raise ValidationFailure("REQUESTED_EPOCHS_NOT_COMPLETED")
        if args.resume and not observed["resume"]["core_restore_verified"]:
            raise ValidationFailure("RESUME_NOT_VERIFIED")
        result["status"] = "PASS_TRAIN_FEATURES"
        # Evaluation must be a new Python process, without training hooks or live model state.
        eval_dir = root / "independent-eval"
        cmd = [sys.executable, str(Path(__file__).resolve()), "--phase", "evaluate", "--model", result["best_checkpoint"]["path"], "--data", str(args.data or trainer.args.data), "--device", str(ordinal), "--sample", args.sample, "--imgsz", str(args.imgsz), "--batch", str(args.batch), "--workers", "0", "--out-dir", str(eval_dir)]
        result["independent_eval_command"] = cmd
        with (root / "independent-eval.stdout.log").open("wb") as stdout, (root / "independent-eval.stderr.log").open("wb") as stderr:
            process = subprocess.Popen(cmd, stdout=stdout, stderr=stderr)
            result["independent_eval_launcher_pid"] = process.pid
            evaluation = monitor_owned_command(process, root, eval_dir / "result.json", Path(__file__).resolve(), eval_dir, args.eval_timeout)
            result["independent_eval_process"] = evaluation
            if evaluation["status"] != "PASS":
                raise ValidationFailure("INDEPENDENT_EVAL_PROCESS_FAILED: " + str(evaluation.get("error")))
            exit_code = evaluation["exit_code"]
        eval_receipt = eval_dir / "result.json"
        if exit_code != 0 or not eval_receipt.is_file():
            raise ValidationFailure("INDEPENDENT_EVAL_FAILED: " + str(exit_code))
        receipt = json.loads(eval_receipt.read_text(encoding="utf-8"))
        if receipt.get("status") != "PASS" or receipt.get("model", {}).get("sha256") != result["best_checkpoint"]["sha256"]:
            raise ValidationFailure("INDEPENDENT_EVAL_MODEL_OR_RESULT_MISMATCH")
        result["independent_eval"] = {"launcher_pid": process.pid, "pid": evaluation["worker"]["pid"], "process_create_time": evaluation["worker"]["create_time"], "exit_code": exit_code, "path": str(eval_receipt.resolve()), "sha256": sha256(eval_receipt), "model_sha256": receipt["model"]["sha256"]}
        result["status"] = "PASS"
        return result
    except Exception as e:
        result.update({"status": "FAIL", "error": repr(e), "traceback": traceback.format_exc(), "training_observation": observer.summary(), "dataset_inventory": inventory})
        if standard_observer is not None:
            result["standard_path_observation"] = standard_observer.summary()
        raise
    finally:
        if standard_observer is not None:
            standard_observer.close()
        result["loaded_rocm_dlls"] = loaded_rocm_dlls()
        write_json(root / "train-detail.json", result)
        observer.close()


def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("--phase", choices=["train", "evaluate"], default="train")
    p.add_argument("--model", default="yolo26n.pt")
    p.add_argument("--data", required=True)
    p.add_argument("--sample", required=True, help="Existing local input image")
    p.add_argument("--device", type=int, default=None)
    p.add_argument("--epochs", type=int, default=3)
    p.add_argument("--imgsz", type=int, default=320)
    p.add_argument("--batch", type=int, default=1)
    p.add_argument("--optimizer", default=None, help="Optional standard optimizer selection; omitted preserves upstream auto")
    p.add_argument("--lr0", type=float, default=None, help="Optional ordinary initial learning rate; omitted preserves upstream default")
    p.add_argument("--warmup-bias-lr", type=float, default=None, help="Optional ordinary warmup bias learning rate; omitted preserves upstream default")
    p.add_argument("--nbs", type=int, default=None, help="Optional standard nominal batch size; omitted preserves upstream default")
    p.add_argument("--workers", type=int, default=0)
    p.add_argument("--precision", choices=["amp", "fp32", "bf16"], default="amp")
    p.add_argument("--seed", type=int, default=7731)
    p.add_argument("--resume", default=None, help="Trusted local genuinely interrupted checkpoint")
    p.add_argument("--pause-after-checkpoint-epoch", type=int, default=None, help="1-based checkpoint barrier for external controlled kill; never final epoch")
    p.add_argument("--eval-timeout", type=int, default=1800)
    p.add_argument("--out-dir", required=True, help="New, unique attempt directory")
    args = p.parse_args()
    if any(value is not None and (not math.isfinite(value) or value <= 0) for value in (args.lr0, args.warmup_bias_lr)):
        p.error("lr0 and warmup-bias-lr must be positive finite values when supplied")
    if args.epochs < 1 or args.batch < 1 or args.workers < 0 or (args.nbs is not None and args.nbs < 1):
        p.error("invalid epochs, batch or workers")
    if args.pause_after_checkpoint_epoch is not None and not (0 < args.pause_after_checkpoint_epoch < args.epochs):
        p.error("checkpoint pause epoch must be before the final epoch")
    if not Path(args.sample).is_file():
        p.error("sample input must be an existing local file")
    root = Path(args.out_dir).resolve()
    if root.exists():
        p.error("refusing to overwrite existing attempt")
    root.mkdir(parents=True)
    args.out_dir = str(root)
    receipt = {"schema": "rdna4-train-case-v2", "status": "RUNNING", "start_utc": utc(), **own_process_identity(), "argv": sys.argv, "cwd": str(Path.cwd()), "arguments": vars(args), "sample_sha256": sha256(args.sample)}
    write_json(root / "result.json", receipt)
    exit_code = 1
    try:
        import torch
        from common import select_device
        ordinal, devices = select_device(torch, args.device)
        torch.cuda.reset_peak_memory_stats(ordinal)
        receipt.update({"environment": environment(torch), "selected_ordinal": ordinal, "devices": devices, "baseline_processes": process_snapshot()})
        write_json(root / "result.json", receipt)
        detail = evaluate(args, torch, ordinal) if args.phase == "evaluate" else train(args, torch, ordinal)
        receipt.update(detail)
        exit_code = 0 if receipt["status"] == "PASS" else 1
    except Exception as e:
        receipt.update({"status": "FAIL", "error": repr(e), "traceback": traceback.format_exc()})
        traceback.print_exc()
    finally:
        receipt["end_utc"] = utc()
        receipt["exit_code"] = exit_code
        write_json(root / "result.json", receipt)
        print(json.dumps({"status": receipt["status"], "result": str(root / "result.json")}), flush=True)
    return exit_code


if __name__ == "__main__":
    raise SystemExit(main())
