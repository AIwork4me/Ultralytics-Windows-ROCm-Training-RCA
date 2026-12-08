"""Read-only fresh-checkpoint ordinary depth prediction diagnostics; no fallback or fixes."""
from __future__ import annotations

import argparse
from collections import Counter
import gc
import hashlib
import inspect
import json
import math
import os
from pathlib import Path
import sys
import time
import traceback

from diagnostic_common import environment, loaded_rocm_dlls, require_venv, select_device, sha256


def safe(value):
    if isinstance(value, Path):
        return str(value)
    if isinstance(value, float) and not math.isfinite(value):
        return str(value)
    if isinstance(value, dict):
        return {str(k): safe(v) for k, v in value.items()}
    if isinstance(value, (list, tuple)):
        return [safe(v) for v in value]
    if value is None or isinstance(value, (str, int, float, bool)):
        return value
    return repr(value)


def write_json(path, value):
    Path(path).write_text(json.dumps(safe(value), indent=2, ensure_ascii=False, allow_nan=False) + "\n", encoding="utf-8")


def leaves(value, prefix="output"):
    import torch
    if isinstance(value, torch.Tensor):
        yield prefix, value
    elif isinstance(value, dict):
        for key, item in value.items():
            yield from leaves(item, prefix + "." + str(key))
    elif isinstance(value, (tuple, list)):
        for index, item in enumerate(value):
            yield from leaves(item, prefix + "." + str(index))


def tensor_stats(value, save=None):
    import numpy as np
    import torch
    detached = value.detach().cpu().contiguous()
    original_dtype = str(detached.dtype)
    # NumPy has no bfloat16: an explicitly recorded archival conversion only.
    if detached.dtype == torch.bfloat16:
        detached = detached.float()
    array = detached.numpy()
    finite = np.isfinite(array)
    finite_count = int(finite.sum())
    selected = array[finite]
    result = {"shape": list(value.shape), "dtype": str(value.dtype), "device": str(value.device),
              "numel": value.numel(), "finite": bool(finite.all()), "finite_count": finite_count,
              "nan_count": int(np.isnan(array).sum()), "positive_inf_count": int(np.isposinf(array).sum()),
              "negative_inf_count": int(np.isneginf(array).sum()),
              "finite_min": float(selected.min()) if finite_count else None,
              "finite_max": float(selected.max()) if finite_count else None,
              "finite_max_abs": float(np.abs(selected.astype(np.float64)).max()) if finite_count else None,
              "payload_sha256": hashlib.sha256(memoryview(array).cast("B")).hexdigest(),
              "archival_dtype": str(array.dtype), "bfloat16_archive_converted_to_float32": original_dtype == "torch.bfloat16"}
    if array.size <= 16:
        result["small_values"] = safe(array.tolist())
    if save is not None:
        np.save(save, array, allow_pickle=False)
        result.update(saved_npy=str(Path(save).name), saved_file_sha256=sha256(save))
    return result


def tensor_tree(value, folder, prefix):
    folder.mkdir(exist_ok=True)
    rows = []
    for index, (name, tensor) in enumerate(leaves(value)):
        rows.append({"name": name, **tensor_stats(tensor, folder / f"{prefix}-{index:03d}.npy")})
    return rows


def state_audit(model):
    rows = []
    for kind, iterator in (("parameter", model.named_parameters()), ("buffer", model.named_buffers())):
        for name, value in iterator:
            rows.append({"kind": kind, "name": name, **tensor_stats(value)})
    return {"tensor_count": len(rows), "all_finite": all(row["finite"] for row in rows),
            "max_finite_abs": max((row["finite_max_abs"] or 0 for row in rows), default=None),
            "dtype_counts": dict(Counter(row["dtype"] for row in rows)),
            "nonfinite_tensor_names": [row["name"] for row in rows if not row["finite"]], "tensors": rows}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--model", type=Path, required=True)
    parser.add_argument("--source", type=Path, required=True)
    parser.add_argument("--out", type=Path, required=True)
    parser.add_argument("--device", required=True, help="cpu or explicit target ordinal 0; never auto/fallback")
    parser.add_argument("--quantize", type=int, choices=(32, 16), default=32)
    parser.add_argument("--imgsz", type=int, default=384)
    parser.add_argument("--threads", type=int, default=4)
    parser.add_argument("--hooks", action="store_true", help="Read-only per-module actual-inference diagnostics; expensive sync/copies")
    parser.add_argument("--geometry-replay", action="store_true", help="Separate, labelled duplicate resize replay after unchanged ordinary postprocess")
    args = parser.parse_args()
    if args.imgsz <= 0 or args.threads <= 0:
        parser.error("positive imgsz and threads required")
    if args.device != "cpu" and not args.device.isdecimal():
        parser.error("device must be cpu or an explicit decimal GPU ordinal")
    if args.device == "cpu" and args.quantize != 32:
        parser.error("CPU reference must use full FP32; FP16 option is GPU diagnostic only")
    args.out = args.out.resolve()
    args.out.mkdir(parents=True, exist_ok=False)
    # Must precede ANY torch/Ultralytics import.
    os.environ["YOLO_CONFIG_DIR"] = str(args.out / "yolo-config")
    os.environ["MPLCONFIGDIR"] = str(args.out / "mpl-config")
    os.environ["YOLO_AUTOINSTALL"] = "false"
    report = {"scope": "READ_ONLY_FRESH_CHECKPOINT_STANDALONE_PREDICT_DIAGNOSTIC_NOT_MATRIX_PASS",
              "status": "STARTED", "diagnostic_completed": False, "prediction_finite": None,
              "argv": sys.argv, "requested": vars(args), "hooks": [],
              "precision_policy": "FP16 is diagnostic only; cannot replace required FP32 or AMP training acceptance",
              "original_eval_boundary": "Original evaluate did val then predict on one YOLO object. This command loads a fresh checkpoint and runs predict only; it does not reproduce prior val state.",
              "preprocess": [], "raw_nn": [], "standard_postprocess": []}
    pins = {}
    handles = []
    phase = {"name": "SETUP", "event": 0}
    started = time.perf_counter()
    try:
        require_venv()
        import torch
        import ultralytics
        from ultralytics import YOLO
        torch.set_num_threads(args.threads)
        report["environment"] = environment(torch)
        report["ultralytics_module"] = ultralytics.__file__
        for path in (args.model.resolve(strict=True), args.source.resolve(strict=True)):
            pins[path] = sha256(path)
        report["original_files"] = [{"path": str(path), "sha256": digest, "bytes": path.stat().st_size} for path, digest in pins.items()]
        device = "cpu"
        if args.device != "cpu":
            ordinal, devices = select_device(torch, int(args.device), require_windows=True)
            report.update(selected_ordinal=ordinal, devices=devices)
            device = ordinal
        # Trusted user-owned checkpoint only. Map every storage to CPU; inspect
        # serialized dtypes before the ordinary YOLO loader casts/fuses anything.
        serialized = torch.load(str(args.model.resolve()), map_location="cpu", weights_only=False)
        report["checkpoint_metadata"] = {key: safe(serialized.get(key)) for key in ("epoch", "best_fitness", "version", "date", "train_args")}
        report["serialized_checkpoint_states"] = {}
        for key in ("model", "ema"):
            obj = serialized.get(key)
            if isinstance(obj, torch.nn.Module):
                report["serialized_checkpoint_states"][key] = state_audit(obj)
        if not report["serialized_checkpoint_states"]:
            raise RuntimeError("No serialized checkpoint model/ema module to inspect")
        write_json(args.out / "checkpoint-state.json", report["serialized_checkpoint_states"])
        del serialized
        gc.collect()
        model = YOLO(str(args.model.resolve()), task="depth")
        if model.task != "depth":
            raise RuntimeError("Checkpoint is not depth task")
        report["ordinary_loader_state"] = state_audit(model.model)
        write_json(args.out / "ordinary-loader-state.json", report["ordinary_loader_state"])
        base = model._smart_load("predictor")
        report["source_files"] = {}
        for name, obj in (("depth_predictor", base), ("depth_head", type(model.model.model[-1]))):
            path = Path(inspect.getfile(obj)).resolve()
            report["source_files"][name] = {"path": str(path), "sha256": sha256(path)}
        (args.out / "depth-predictor-source.py").write_text(inspect.getsource(base), encoding="utf-8")
        (args.out / "depth-head-source.py").write_text(inspect.getsource(type(model.model.model[-1])), encoding="utf-8")

        class ObservedDepthPredictor(base):
            def setup_model(self, *values, **kwargs):
                result = super().setup_model(*values, **kwargs)
                backend = self.model.backend
                report["actual_backend"] = {"format": self.model.format, "device": str(backend.device),
                                             "fp16": backend.fp16, "quantize": self.args.quantize,
                                             "task": self.args.task}
                if self.model.format != "pt":
                    raise RuntimeError("Only the ordinary native PT backend is accepted")
                expected = "cpu" if args.device == "cpu" else f"cuda:{args.device}"
                if str(backend.device) != expected:
                    raise RuntimeError("Explicit backend device was not honored; no fallback")
                report["actual_backend_state"] = state_audit(backend.model)
                write_json(args.out / "actual-backend-state.json", report["actual_backend_state"])
                if args.hooks:
                    def observer(name):
                        def hooked(module, inputs, output):
                            if phase["name"] != "ACTUAL_INFERENCE":
                                return None  # warmup is not the requested real-image forward
                            phase["event"] += 1
                            row = {"order": phase["event"], "module": name, "class": type(module).__name__,
                                   "outputs": [{"name": n, **tensor_stats(t)} for n, t in leaves(output)]}
                            row["nonfinite"] = any(not item["finite"] for item in row["outputs"])
                            report["hooks"].append(row)
                            if row["nonfinite"] and "first_observed_nonfinite_module" not in report:
                                report["first_observed_nonfinite_module"] = row
                                write_json(args.out / "first-nonfinite-module.json", row)
                                tensor_tree(inputs, args.out / "first-nonfinite-input", "input")
                                tensor_tree(output, args.out / "first-nonfinite-output", "output")
                            return None  # forward output is never replaced
                        return hooked
                    for name, module in backend.model.named_modules():
                        handles.append(module.register_forward_hook(observer(name)))
                return result

            def preprocess(self, images):
                phase["name"] = "PREPROCESS"
                tensor = super().preprocess(images)
                report["preprocess"].append(tensor_stats(tensor, args.out / f"actual-preprocessed-{len(report['preprocess']):02d}.npy"))
                report["actual_preprocess_args"] = {"rect": self.args.rect, "imgsz": self.imgsz, "quantize": self.args.quantize, "scale_fill": self.scale_fill}
                phase["name"] = "WARMUP_OR_BEFORE_INFERENCE"
                return tensor

            def inference(self, tensor, *values, **kwargs):
                phase["name"] = "ACTUAL_INFERENCE"
                output = super().inference(tensor, *values, **kwargs)
                phase["name"] = "RAW_OUTPUT_OBSERVATION"
                report["raw_nn"] = tensor_tree(output, args.out / "raw-nn", "raw")
                write_json(args.out / "raw-nn.json", report["raw_nn"])
                return output

            def postprocess(self, preds, img, orig_imgs):
                phase["name"] = "STANDARD_POSTPROCESS"
                results = super().postprocess(preds, img, orig_imgs)
                for index, result in enumerate(results):
                    report["standard_postprocess"].append({"index": index, "orig_shape": list(result.orig_shape),
                        **tensor_stats(result.depth.data, args.out / f"standard-depth-{index:02d}.npy")})
                write_json(args.out / "standard-postprocess.json", report["standard_postprocess"])
                if args.geometry_replay:
                    import torch.nn.functional as F
                    phase["name"] = "SEPARATE_GEOMETRY_REPLAY_NEVER_SUBSTITUTED"
                    depth = preds[0] if isinstance(preds, (tuple, list)) else preds
                    if depth.ndim == 3:
                        depth = depth.unsqueeze(1)
                    first = F.interpolate(depth.float(), size=img.shape[2:], mode="bilinear", align_corners=True)
                    replay = {"scope": "SEPARATE_REPLAY_AFTER_ORIGINAL_POSTPROCESS_NOT_OBSERVED_ACTUAL_INTERMEDIATES",
                              "input_resize": tensor_stats(first, args.out / "replay-input-resolution.npy"), "original_resizes": []}
                    for index, (single, result) in enumerate(zip(first, results)):
                        value = F.interpolate(single[None], result.orig_shape, mode="bilinear", align_corners=True)[0, 0]
                        replay["original_resizes"].append(tensor_stats(value, args.out / f"replay-original-{index:02d}.npy"))
                    report["geometry_replay"] = replay
                return results

        kwargs = {"source": str(args.source.resolve()), "imgsz": args.imgsz, "device": device,
                  "quantize": args.quantize, "batch": 1, "save": False, "verbose": False}
        report["predict_args"] = kwargs
        write_json(args.out / "diagnostic.json", report)
        # Ordinary full-FP32 or explicitly requested GPU-FP16 execution, no AMP
        # context injected. Preserve actual framework defaults and raw outputs.
        results = model.predict(predictor=ObservedDepthPredictor, **kwargs)
        report["results_count"] = len(results)
        expected_device = "cpu" if args.device == "cpu" else f"cuda:{args.device}"
        checks = {
            "one_actual_preprocess": len(report["preprocess"]) == 1,
            "actual_backend_precision": bool(report["actual_backend"]["fp16"]) == (args.quantize == 16),
            "raw_outputs_present": bool(report["raw_nn"]), "standard_depth_present": bool(report["standard_postprocess"]),
            "actual_tensor_devices": all(row["device"] == expected_device for row in report["preprocess"] + report["raw_nn"] + report["standard_postprocess"]),
        }
        report["diagnostic_checks"] = checks
        report["diagnostic_completed"] = all(checks.values())
        report["prediction_finite"] = bool(report["standard_postprocess"]) and all(row["finite"] for row in report["standard_postprocess"])
        report["status"] = "DIAGNOSTIC_COMPLETE_FINITE" if report["prediction_finite"] else "DIAGNOSTIC_COMPLETE_NONFINITE_PRESERVED"
        if not report["diagnostic_completed"]:
            report["status"] = "DIAGNOSTIC_INCOMPLETE_TARGET_CONTRACT_FAILED"
    except Exception:
        report.update(status="DIAGNOSTIC_FAILED_OR_INCOMPLETE_NO_FALLBACK", error=traceback.format_exc())
    finally:
        for handle in handles:
            handle.remove()
        report["loaded_rocm_dlls"] = loaded_rocm_dlls(hash_files=True)
        report["immutable_files"] = [{"path": str(path), "before_sha256": digest,
                                      "after_sha256": sha256(path) if path.is_file() else None} for path, digest in pins.items()]
        if any(row["before_sha256"] != row["after_sha256"] for row in report["immutable_files"]):
            report.update(status="ORIGINAL_INPUT_FILE_CHANGED", diagnostic_completed=False)
        if args.device != "cpu" and (report["loaded_rocm_dlls"].get("status") != "OBSERVED_IN_PROCESS" or not report["loaded_rocm_dlls"].get("modules")):
            report.update(status="GPU_DLL_OBSERVATION_INCOMPLETE", diagnostic_completed=False)
        report["elapsed_seconds_instrumented_not_benchmark"] = time.perf_counter() - started
        write_json(args.out / "module-hooks.json", report["hooks"])
        write_json(args.out / "diagnostic.json", report)
        print({"status": report["status"], "completed": report["diagnostic_completed"], "prediction_finite": report["prediction_finite"], "receipt": str(args.out / "diagnostic.json")})
    # A completed nonfinite diagnostic is useful evidence, not a test pass.
    return 0 if report["diagnostic_completed"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
