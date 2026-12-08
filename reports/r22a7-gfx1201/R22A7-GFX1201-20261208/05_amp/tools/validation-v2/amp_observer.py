"""Observe standard Ultralytics training without replacing its optimization step."""
from __future__ import annotations

import json
import math
import os
from pathlib import Path
import time

from common import ValidationFailure, own_process_identity, process_snapshot, sha256, utc, write_json


def tensor_leaves(value, torch):
    if isinstance(value, torch.Tensor):
        yield value
    elif isinstance(value, dict):
        for item in value.values():
            yield from tensor_leaves(item, torch)
    elif isinstance(value, (list, tuple)):
        for item in value:
            yield from tensor_leaves(item, torch)


def scalar_losses(value, torch):
    if isinstance(value, dict):
        return {str(k): scalar_losses(v, torch) for k, v in value.items()}
    if isinstance(value, torch.Tensor):
        values = value.detach().float().reshape(-1).cpu().tolist()
        return [v if math.isfinite(v) else str(v) for v in values]
    if isinstance(value, (int, float)):
        return value if math.isfinite(value) else str(value)
    return str(value)


class TrainingObserver:
    def __init__(self, torch, out_dir, requested_precision="amp", expected_device=None, resume_reference=None, pause_epoch=None):
        self.torch = torch
        self.out_dir = Path(out_dir)
        self.requested_precision = requested_precision
        self.expected_device = expected_device
        self.resume_reference = resume_reference
        self.pause_epoch = pause_epoch
        self.batch_count = 0
        self.attempts = []
        self.dtype_counts = {}
        self.hooked_modules = []
        self.handles = []
        self.worker_snapshots = []
        self.last_census = 0.0
        self.loss_nonfinite_batches = []
        self.optimizer_calls = 0
        self.pending = None
        self.actual_amp = None
        self.scaler_enabled = None
        self.trainer_info = {}
        self.resume_observation = None
        self.baseline = process_snapshot()
        self._events = (self.out_dir / "training-events.jsonl").open("x", encoding="utf-8", buffering=1)
        self.emit("observer_started", {"pid": os.getpid(), "precision_requested": requested_precision, "baseline": self.baseline})

    def emit(self, kind, value):
        self._events.write(json.dumps({"utc": utc(), "kind": kind, **value}, ensure_ascii=False, default=str, allow_nan=False) + "\n")
        self._events.flush()

    def census(self, trainer, reason):
        row = process_snapshot()
        row.update({"reason": reason, "epoch": getattr(trainer, "epoch", None), "batch_count": self.batch_count})
        self.worker_snapshots.append(row)
        self.last_census = time.monotonic()
        self.emit("worker_census", row)

    def _sample_parameters(self, optimizer):
        torch = self.torch
        selected = []
        seen = set()
        # Sample each optimizer group first; a zero-LR warmup weight must not hide bias updates.
        for group_index, group in enumerate(optimizer.param_groups):
            candidates = [p for p in group["params"] if p.requires_grad and p.grad is not None and p.is_floating_point()]
            for parameter in candidates[:2]:
                if id(parameter) in seen:
                    continue
                seen.add(id(parameter))
                flat = parameter.detach().reshape(-1)
                count = min(flat.numel(), 4096)
                if count:
                    # Fixed regularly spaced samples, including the first and last element.
                    indices = torch.linspace(0, flat.numel() - 1, count, device=flat.device).long()
                    selected.append((group_index, parameter, indices, flat[indices].clone()))
        return selected

    def _found_inf(self, scaler, optimizer):
        if not scaler.is_enabled():
            return {"status": "SCALER_DISABLED", "value": 0.0, "per_device": {}}
        method = getattr(scaler, "_found_inf_per_device", None)
        if not callable(method):
            return {"status": "UNAVAILABLE", "value": None, "per_device": {}}
        values = {str(k): float(v.detach().item()) for k, v in method(optimizer).items()}
        if not values:
            return {"status": "UNAVAILABLE", "value": None, "per_device": {}}
        return {"status": "OBSERVED", "value": sum(values.values()), "per_device": values}

    def _resume_evidence(self, trainer):
        torch = self.torch
        reference = self.resume_reference
        if reference is None:
            return None
        if sha256(reference["path"]) != reference["sha256"]:
            raise ValidationFailure("RESUME_CHECKPOINT_BYTES_CHANGED_DURING_SETUP")
        saved = reference["optimizer"]
        current = trainer.optimizer.state_dict()
        slots = []
        for key, expected in saved["state"].items():
            actual = current["state"].get(key)
            okay = isinstance(actual, dict)
            reason = None
            if okay:
                for name, value in expected.items():
                    observed = actual.get(name)
                    if isinstance(value, torch.Tensor):
                        okay = isinstance(observed, torch.Tensor) and value.shape == observed.shape and torch.equal(value.to(device="cpu", dtype=observed.dtype), observed.detach().cpu())
                    else:
                        okay = observed == value
                    if not okay:
                        reason = name
                        break
            slots.append({"state_id": str(key), "restored_equal_after_dtype_cast": bool(okay), "mismatch_field": reason})
        scaler_equal = trainer.scaler.state_dict() == reference.get("scaler")
        ema_current = trainer.ema.ema.state_dict() if trainer.ema else {}
        ema_expected = reference["ema_state"]
        ema_equal = set(ema_current) == set(ema_expected) and all(torch.equal(value.to(dtype=ema_current[key].dtype, device="cpu"), ema_current[key].detach().cpu()) for key, value in ema_expected.items())
        ema_updates_equal = trainer.ema is not None and trainer.ema.updates == reference["ema_updates"]
        fitness_equal = trainer.best_fitness == reference["best_fitness"]
        start_epoch = int(trainer.start_epoch)
        continuity = start_epoch == reference["epoch"] + 1 and 0 < start_epoch < trainer.epochs
        result = {"checkpoint_sha256": reference["sha256"], "saved_epoch": reference["epoch"], "resume_start_epoch": start_epoch, "total_epochs": int(trainer.epochs), "epoch_continuity": continuity, "optimizer_state_entries": len(slots), "optimizer_slots": slots, "scaler_state_restored_equal": scaler_equal, "ema_tensor_count": len(ema_expected), "ema_tensors_restored_equal": ema_equal, "ema_updates_restored_equal": ema_updates_equal, "best_fitness_restored_equal": fitness_equal, "checkpoint_state_keys": reference["keys"], "scheduler_restore": "NOT_SERIALIZED_BY_CHECKPOINT" if "scheduler" not in reference["keys"] else "NOT_INSTRUMENTED", "ceiling": "RESUME_PASS_CORE_STATE_VERIFIED"}
        result["core_restore_verified"] = continuity and bool(slots) and all(x["restored_equal_after_dtype_cast"] for x in slots) and ema_equal and ema_updates_equal and fitness_equal
        if reference.get("scaler"):
            result["core_restore_verified"] = result["core_restore_verified"] and scaler_equal
        return result

    def on_pretrain_routine_end(self, trainer):
        torch = self.torch
        actual_device = trainer.device
        if actual_device.type != "cuda" or (actual_device.index or 0) != self.expected_device:
            raise ValidationFailure("TRAINER_WRONG_DEVICE: " + str(actual_device))
        devices = sorted({str(p.device) for p in trainer.model.parameters()})
        expected_string = "cuda:" + str(self.expected_device)
        if devices != [expected_string]:
            raise ValidationFailure("MODEL_PARAMETERS_WRONG_DEVICE: " + str(devices))
        self.actual_amp = bool(trainer.amp)
        self.scaler_enabled = bool(trainer.scaler.is_enabled())
        self.trainer_info = {"pid": os.getpid(), "device": str(actual_device), "parameter_devices": devices, "actual_amp": self.actual_amp, "scaler_enabled": self.scaler_enabled, "optimizer_class": type(trainer.optimizer).__module__ + "." + type(trainer.optimizer).__qualname__, "optimizer_groups": [{k: v for k, v in group.items() if k != "params"} for group in trainer.optimizer.param_groups], "start_epoch": int(trainer.start_epoch), "epochs": int(trainer.epochs), "save_dir": str(trainer.save_dir), "train_loader_num_workers": trainer.train_loader.num_workers, "val_loader_num_workers": getattr(trainer.test_loader, "num_workers", None), "actual_arguments": vars(trainer.args), "data": trainer.data}
        self.emit("trainer_ready", self.trainer_info)
        if self.requested_precision in {"amp", "bf16"} and not self.actual_amp:
            raise ValidationFailure("AMP_DISABLED_BY_FRAMEWORK_CHECK: not an AMP PASS")
        if self.requested_precision == "amp" and not self.scaler_enabled:
            raise ValidationFailure("EXPECTED_FP16_GRADSCALER_IS_DISABLED")
        self.resume_observation = self._resume_evidence(trainer)
        if self.resume_observation is not None:
            self.emit("resume_state", self.resume_observation)
            if not self.resume_observation["core_restore_verified"]:
                raise ValidationFailure("RESUME_CORE_STATE_NOT_RESTORED")

        for name, module in trainer.model.named_modules():
            if isinstance(module, torch.nn.Conv2d) and len(self.hooked_modules) < 8:
                self.hooked_modules.append(name)
                def hook(observed_module, inputs, outputs, module_name=name):
                    if not observed_module.training or not torch.is_grad_enabled():
                        return
                    for tensor in tensor_leaves(outputs, torch):
                        key = module_name + ":" + str(tensor.dtype) + ":" + str(tensor.device)
                        self.dtype_counts[key] = self.dtype_counts.get(key, 0) + 1
                self.handles.append(module.register_forward_hook(hook))
        if not self.hooked_modules:
            raise ValidationFailure("NO_BACKBONE_CONV_MODULE_FOR_DTYPE_OBSERVATION")
        self.handles.append(trainer.optimizer.register_step_post_hook(lambda *unused: setattr(self, "optimizer_calls", self.optimizer_calls + 1)))
        scaler = trainer.scaler
        original_step = scaler.step
        original_update = scaler.update

        def observed_step(optimizer, *args, **kwargs):
            samples = self._sample_parameters(optimizer)
            flags = [p.grad.detach().isfinite().all() for group in optimizer.param_groups for p in group["params"] if p.grad is not None]
            gradients_finite = bool(torch.stack(flags).all()) if flags else None
            inf = self._found_inf(scaler, optimizer)
            before_calls = self.optimizer_calls
            full_skip_reference = None
            if inf["value"] is not None and inf["value"] > 0:
                full_skip_reference = [(p, p.detach().cpu().clone()) for group in optimizer.param_groups for p in group["params"] if p.requires_grad]
            event = {"attempt": len(self.attempts), "epoch": int(trainer.epoch), "batch_count_before_end_callback": self.batch_count, "scale_before": float(scaler.get_scale()), "found_inf": inf, "gradients_finite": gradients_finite, "sampled_parameter_count": len(samples), "group_learning_rates": [float(g["lr"]) for g in optimizer.param_groups]}
            try:
                returned = original_step(optimizer, *args, **kwargs)
                deltas = [float((p.detach().reshape(-1)[indices] - old).abs().max()) for _, p, indices, old in samples]
                deltas_finite = all(math.isfinite(value) for value in deltas)
                delta = max(deltas, default=0.0) if deltas_finite else "NON_FINITE"
                unchanged = all(torch.equal(p.detach().cpu(), old) for p, old in full_skip_reference) if full_skip_reference is not None else None
                event.update({"optimizer_invocations": self.optimizer_calls - before_calls, "max_sampled_parameter_delta": delta, "sample_delta_finite": deltas_finite, "all_parameters_unchanged_on_inf": unchanged, "effective_update": bool(gradients_finite and inf["value"] == 0 and deltas_finite and delta > 0)})
                self.pending = event
                self.emit("scaler_step", event)
                return returned
            except Exception as exc:
                event["error"] = repr(exc)
                self.emit("scaler_step_failed", event)
                raise

        def observed_update(*args, **kwargs):
            returned = original_update(*args, **kwargs)
            event = self.pending
            if event is None:
                self.emit("unpaired_scaler_update", {"scale_after": float(scaler.get_scale())})
                raise ValidationFailure("SCALER_UPDATE_WITHOUT_OBSERVED_STEP")
            event["scale_after"] = float(scaler.get_scale())
            positive_inf = event["found_inf"]["value"] is not None and event["found_inf"]["value"] > 0
            event["inf_skip_backoff_verified"] = (event["all_parameters_unchanged_on_inf"] is True and event["scale_after"] < event["scale_before"]) if positive_inf else None
            self.attempts.append(dict(event))
            self.pending = None
            self.emit("scaler_update", event)
            if positive_inf and not event["inf_skip_backoff_verified"]:
                raise ValidationFailure("INF_STEP_CHANGED_PARAMETERS_OR_NO_SCALE_BACKOFF")
            if not event["sample_delta_finite"]:
                raise ValidationFailure("PARAMETER_UPDATE_NOT_FINITE")
            return returned

        scaler.step = observed_step
        scaler.update = observed_update
        self.census(trainer, "pretrain_routine_end")

    def on_train_epoch_start(self, trainer):
        self.census(trainer, "epoch_start")

    def on_train_batch_end(self, trainer):
        self.batch_count += 1
        finite = bool(trainer.loss.detach().isfinite().all())
        if not finite:
            self.loss_nonfinite_batches.append({"epoch": int(trainer.epoch), "batch_count": self.batch_count})
        self.emit("batch_end", {"epoch": int(trainer.epoch), "batch_count": self.batch_count, "loss_finite": finite, "loss_items": scalar_losses(trainer.loss_items, self.torch)})
        if time.monotonic() - self.last_census >= 15:
            self.census(trainer, "periodic_batch_end")

    def on_model_save(self, trainer):
        row = {"epoch": int(trainer.epoch), "total_epochs": int(trainer.epochs), "last_path": str(trainer.last), "last_sha256": sha256(trainer.last), "last_bytes": Path(trainer.last).stat().st_size}
        self.emit("checkpoint_saved", row)
        if self.pause_epoch and trainer.epoch + 1 >= self.pause_epoch and trainer.epoch + 1 < trainer.epochs:
            # The external supervisor can now snapshot/kill this real unfinished training process.
            row.update({**own_process_identity(), "pause_reason": "CONTROLLED_INTERRUPT_CHECKPOINT_BARRIER", "utc": utc()})
            write_json(self.out_dir / "interrupt-ready.json", row)
            while True:
                time.sleep(1)

    def on_train_end(self, trainer):
        self.census(trainer, "train_end")
        self.emit("train_end", {"epoch": int(trainer.epoch), "start_epoch": int(trainer.start_epoch), "total_epochs": int(trainer.epochs)})

    def summary(self):
        low = sum(v for k, v in self.dtype_counts.items() if ":torch.float16:" in k or ":torch.bfloat16:" in k)
        effective = sum(x["effective_update"] for x in self.attempts)
        positive_inf = [x for x in self.attempts if x["found_inf"]["value"] is not None and x["found_inf"]["value"] > 0]
        errors = []
        if self.actual_amp is None:
            errors.append("TRAINER_SETUP_NOT_REACHED")
        if self.requested_precision in {"amp", "bf16"} and (not self.actual_amp or low == 0):
            errors.append("REAL_LOW_PRECISION_TRAINING_NOT_OBSERVED")
        if not effective:
            errors.append("NO_OBSERVED_EFFECTIVE_OPTIMIZER_UPDATE")
        if not self.attempts or self.pending is not None:
            errors.append("OPTIMIZER_STEP_UPDATE_EVIDENCE_INCOMPLETE")
        if any(x["found_inf"]["status"] == "UNAVAILABLE" for x in self.attempts):
            errors.append("GRADSCALER_FOUND_INF_NOT_OBSERVED")
        if self.loss_nonfinite_batches:
            errors.append("NONFINITE_TRAINING_LOSS_OBSERVED")
        return {"status": "PASS" if not errors else "FAIL", "errors": errors, "requested_precision": self.requested_precision, "actual_amp": self.actual_amp, "scaler_enabled": self.scaler_enabled, "hooked_modules": self.hooked_modules, "activation_dtype_calls": self.dtype_counts, "low_precision_activation_calls": low, "optimizer_step_attempts": len(self.attempts), "optimizer_invocations": self.optimizer_calls, "effective_sampled_parameter_updates": effective, "inf_attempts": len(positive_inf), "inf_skip_backoff_all_verified": all(x["inf_skip_backoff_verified"] for x in positive_inf), "inf_skip_path_exercised": bool(positive_inf), "batch_count": self.batch_count, "nonfinite_loss_batches": self.loss_nonfinite_batches, "trainer": self.trainer_info, "resume": self.resume_observation, "worker_snapshots": self.worker_snapshots, "step_events": self.attempts, "limitations": ["Parameter deltas use up to 4096 fixed samples per selected parameter; a positive delta proves a real update, a zero sample delta does not prove every parameter was unchanged.", "Timing is instrumented diagnostic timing, not performance benchmark timing.", "Worker census is same-process observation; independent supervisor must verify process exit/orphan cleanup.", "No forced overflow injection: if no natural overflow occurs, inf-skip/backoff coverage is NOT_EXERCISED."]}

    def close(self):
        for handle in self.handles:
            handle.remove()
        self._events.close()
