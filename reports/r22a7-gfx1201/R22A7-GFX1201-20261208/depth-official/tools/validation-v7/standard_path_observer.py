"""Read-only MuSGD/BF16 and public-callback mosaic/worker observations."""
from __future__ import annotations

import functools
import importlib
import inspect
import json
import math
import os
from pathlib import Path

from common import sha256, utc, write_json
from process_ownership import matching_process

PROBABILITIES = {"Mosaic": "mosaic", "MixUp": "mixup", "CutMix": "cutmix", "CopyPaste": "copy_paste"}


def hyp_snapshot(hyp):
    if hyp is None:
        return {"status": "NOT_EXPOSED"}
    values = {}
    for name in (*PROBABILITIES.values(), "copy_paste_mode", "close_mosaic", "epochs"):
        if hasattr(hyp, name):
            value = getattr(hyp, name)
            values[name] = value if isinstance(value, (str, bool, int, float, type(None))) else str(value)
    return {"status": "OBSERVED", "type": type(hyp).__module__ + "." + type(hyp).__qualname__,
            "object_identity": id(hyp), "attributes": values}


def transform_graph(root):
    """Read only known pipeline edges; never follow dataset back-references or call transforms."""
    nodes, seen = [], {}
    truncated = False
    def visit(value, depth):
        nonlocal truncated
        if value is None: return None
        if id(value) in seen: return seen[id(value)]
        if len(nodes) >= 512 or depth > 24:
            truncated = True; return None
        key = "n" + str(len(nodes)); seen[id(value)] = key
        cls = type(value)
        mro = [c.__module__ + "." + c.__qualname__ for c in cls.__mro__]
        kind = next((name for name in PROBABILITIES if "ultralytics.data.augment." + name in mro), None)
        attributes = {}
        for name in ("p", "mode", "imgsz", "n", "border", "preserve_obb"):
            if hasattr(value, name):
                item = getattr(value, name)
                if isinstance(item, (str, bool, int, float, type(None))): attributes[name] = item
                elif isinstance(item, (tuple, list)) and all(isinstance(x, (int, float, str, bool)) for x in item): attributes[name] = list(item)
        row = {"node": key, "object_identity": id(value), "type": cls.__module__ + "." + cls.__qualname__,
               "mro": mro, "augmentation_kind": kind, "attributes": attributes, "edges": []}
        nodes.append(row)
        for edge in ("transforms", "pre_transform"):
            child = getattr(value, edge, None)
            if child is None: continue
            children = list(enumerate(child)) if isinstance(child, (list, tuple)) else [(None, child)]
            for index, item in children:
                target = visit(item, depth + 1)
                row["edges"].append({"attribute": edge, "index": index, "to": target})
        return key
    root_key = visit(root, 0)
    return {"status": "OBSERVED" if root is not None else "NOT_EXPOSED", "root": root_key,
            "root_object_identity": id(root) if root is not None else None, "nodes": nodes, "truncated": truncated,
            "edge_scope": ["transforms", "pre_transform"], "dataset_back_references_followed": False}


def augmentation_transition(before, after):
    result = {}
    okay = before.get("status") == after.get("status") == "OBSERVED" and not before.get("truncated") and not after.get("truncated")
    for kind in PROBABILITIES:
        def values(graph):
            return [row.get("attributes", {}).get("p") for row in graph.get("nodes", []) if row.get("augmentation_kind") == kind]
        old, new = values(before), values(after)
        valid = lambda items: bool(items) and all(isinstance(x, (int, float)) and math.isfinite(x) and 0 <= x <= 1 for x in items)
        if kind == "Mosaic": passed = valid(old) and any(x > 0 for x in old) and valid(new) and all(x == 0 for x in new)
        elif old: passed = valid(old) and valid(new) and all(x == 0 for x in new)
        else: passed = not new or (valid(new) and all(x == 0 for x in new))
        result[kind] = {"before_p": old, "after_p": new, "status": "PASS" if passed else "FAIL",
                        "coverage": "POSITIVE_TO_ZERO" if valid(old) and any(x > 0 for x in old) else "ALREADY_ZERO_OR_NOT_PRESENT"}
        okay = okay and passed
    return {"status": "PASS" if okay else "FAIL", "probabilities": result}


class StandardPathObserver:
    def __init__(self, torch, out_dir, expected_device):
        self.torch, self.out_dir, self.expected_device = torch, Path(out_dir), expected_device
        self.trainer_info = None
        self.calls = []
        self.errors = []
        self.epoch_starts, self.first_batches, self.epoch_ends = {}, {}, {}
        self.module = self.original = self.wrapped = None
        self.close_owner = self.close_target = self.close_original = self.close_wrapper = None
        self.close_had_class_attribute = False
        self.close_class_attribute = None
        self.close_calls = []
        self.source_snapshots = []
        self._events = (self.out_dir / "standard-path-events.jsonl").open("x", encoding="utf-8", buffering=1)

    def emit(self, kind, row):
        self._events.write(json.dumps({"utc": utc(), "kind": kind, **row}, allow_nan=False, default=str) + "\n")
        self._events.flush()

    def _tensor_description(self, value, finite=False):
        if not isinstance(value, self.torch.Tensor):
            return {"type": type(value).__name__, "is_tensor": False}
        row = {"is_tensor": True, "shape": list(value.shape), "dtype": str(value.dtype), "device": str(value.device)}
        if finite:
            row["finite"] = bool(value.detach().isfinite().all())
        return row

    def _install_zeropower(self, module):
        original = module.zeropower_via_newtonschulz5
        self.module, self.original = module, original
        @functools.wraps(original)
        def observed(*args, **kwargs):
            row = {"call": len(self.calls)}
            try:
                row["input"] = self._tensor_description(args[0] if args else kwargs.get("G"))
            except Exception as error:
                row["input_observation_error"] = repr(error)
            try:
                returned = original(*args, **kwargs)
            except Exception as error:
                row.update(status="ORIGINAL_FUNCTION_RAISED", error=repr(error))
                self.calls.append(row); self.emit("zeropower", row)
                raise
            # Pure observation: no casts, copies into, replacement of, or arithmetic on returned data.
            row["status"] = "RETURNED"
            try:
                row["output"] = self._tensor_description(returned, finite=True)
            except Exception as error:
                row["output_observation_error"] = repr(error)
            self.calls.append(row); self.emit("zeropower", row)
            return returned
        self.wrapped = observed
        module.zeropower_via_newtonschulz5 = observed

    def _restore(self):
        if self.module is not None:
            if self.module.zeropower_via_newtonschulz5 is self.wrapped:
                self.module.zeropower_via_newtonschulz5 = self.original
            else:
                self.errors.append("ZEROP0WER_OBSERVER_UNEXPECTEDLY_REPLACED")
            self.module = None
        self._restore_close_mosaic()

    def _restore_close_mosaic(self):
        if self.close_owner is None:
            return True
        owner = self.close_owner
        restored = vars(owner).get("close_mosaic") is self.close_wrapper
        if restored:
            if self.close_had_class_attribute:
                setattr(owner, "close_mosaic", self.close_class_attribute)
            else:
                delattr(owner, "close_mosaic")
        else:
            self.errors.append("CLOSE_MOSAIC_OBSERVER_UNEXPECTEDLY_REPLACED")
        self.close_owner = self.close_target = None
        return restored

    def _snapshot_source(self, role, obj):
        try:
            source = inspect.getsourcefile(obj)
            if source is None:
                self.source_snapshots.append({"role": role, "status": "SOURCE_NOT_EXPOSED"}); return
            source = Path(source)
            digest = sha256(source)
            target = self.out_dir / "standard-path-sources" / (digest + ".py")
            if not target.exists():
                target.parent.mkdir(exist_ok=True); target.write_bytes(source.read_bytes())
            self.source_snapshots.append({"role": role, "original_path": str(source), "sha256": digest,
                                          "snapshot_path": str(target), "status": "SAVED_ACTUAL_SOURCE"})
        except Exception as error:
            self.source_snapshots.append({"role": role, "status": "SOURCE_OBSERVATION_FAILED", "error": repr(error)})

    def _install_close_mosaic(self, trainer):
        dataset = trainer.train_loader.dataset
        owner = type(dataset)
        original = inspect.getattr_static(owner, "close_mosaic", None)
        if not inspect.isfunction(original):
            self.errors.append("ACTUAL_DATASET_CLOSE_MOSAIC_PLAIN_METHOD_UNAVAILABLE"); return
        if self.close_owner is not None:
            self.errors.append("CLOSE_MOSAIC_OBSERVER_ALREADY_INSTALLED"); return
        self.close_owner, self.close_target, self.close_original = owner, dataset, original
        # This state belongs to the CLASS, never to the dataset instance that spawn pickles.
        self.close_had_class_attribute = "close_mosaic" in vars(owner)
        self.close_class_attribute = vars(owner).get("close_mosaic")
        @functools.wraps(original)
        def observed(actual_self, *args, **kwargs):
            bound_original = original.__get__(actual_self, type(actual_self))
            if actual_self is not dataset:
                return bound_original(*args, **kwargs)
            row = {"epoch": int(trainer.epoch), "hook_scope": "TARGET_INSTANCE_FILTERED_CLASS_METHOD"}
            try:
                hyp = kwargs.get("hyp") if "hyp" in kwargs else args[0] if args else None
                before_root = getattr(dataset, "transforms", None)
                row.update(hyp_before=hyp_snapshot(hyp), transforms_before=transform_graph(before_root))
                try:
                    returned = bound_original(*args, **kwargs)
                except Exception as error:
                    row.update(status="ORIGINAL_METHOD_RAISED", error=repr(error)); raise
                row.update(status="RETURNED", hyp_after=hyp_snapshot(hyp),
                           transforms_after=transform_graph(getattr(dataset, "transforms", None)),
                           transforms_object_replaced=before_root is not getattr(dataset, "transforms", None),
                           return_type=type(returned).__name__)
                return returned
            finally:
                # Framework's loader.reset/spawn follows this call; restore before returning to it.
                row["class_method_restored_before_wrapper_exit"] = self._restore_close_mosaic()
                self.close_calls.append(row); self.emit("close_mosaic_call", row)
        self.close_wrapper = observed
        setattr(owner, "close_mosaic", observed)

    def on_pretrain_routine_end(self, trainer):
        optimizer = trainer.optimizer
        groups = [{"index": i, "use_muon": bool(g.get("use_muon", False)),
                   "parameter_count": len(g["params"]), "parameter_ndims": sorted({p.ndim for p in g["params"]}),
                   "lr": g.get("lr"), "momentum": g.get("momentum"), "param_group": g.get("param_group")}
                  for i, g in enumerate(optimizer.param_groups)]
        self.trainer_info = {"optimizer_class": type(optimizer).__module__ + "." + type(optimizer).__qualname__,
            "optimizer_requested": trainer.args.optimizer, "groups": groups, "epochs": int(trainer.epochs),
            "close_mosaic": int(trainer.args.close_mosaic), "nbs": trainer.args.nbs,
            "batch_size": trainer.batch_size, "train_loader_num_workers": trainer.train_loader.num_workers,
            "deterministic_argument": trainer.args.deterministic,
            "deterministic_algorithms_enabled": self.torch.are_deterministic_algorithms_enabled(),
            "deterministic_warn_only": self.torch.is_deterministic_algorithms_warn_only_enabled(),
            "lr0": trainer.args.lr0, "momentum": trainer.args.momentum,
            "warmup_bias_lr": trainer.args.warmup_bias_lr, "amp_argument": trainer.args.amp}
        if type(optimizer).__name__ != "MuSGD" or type(optimizer).__module__ != "ultralytics.optim.muon":
            self.errors.append("ACTUAL_OPTIMIZER_NOT_ULTRALYTICS_MUSGD")
        if not any(g["use_muon"] and g["parameter_count"] for g in groups):
            self.errors.append("NO_NONEMPTY_USE_MUON_GROUP")
        module = importlib.import_module(type(optimizer).__module__)
        function = getattr(module, "zeropower_via_newtonschulz5", None)
        if not callable(function):
            self.errors.append("ZEROP0WER_FUNCTION_UNAVAILABLE")
        else:
            source = inspect.getsourcefile(function)
            self.trainer_info["muon_source"] = {"path": source, "sha256": sha256(source) if source else None,
                                                "function": function.__qualname__}
            self._install_zeropower(module)
        self.emit("musgd_trainer_ready", self.trainer_info)
        self.trainer_info["dataset_type"] = type(trainer.train_loader.dataset).__module__ + "." + type(trainer.train_loader.dataset).__qualname__
        self.trainer_info["loader_type"] = type(trainer.train_loader).__module__ + "." + type(trainer.train_loader).__qualname__
        for role, obj in (("dataset_class", type(trainer.train_loader.dataset)),
                          ("dataset_close_mosaic", getattr(trainer.train_loader.dataset, "close_mosaic", None)),
                          ("trainer_mosaic_gate", getattr(trainer, "_close_dataloader_mosaic", None)),
                          ("loader_class", type(trainer.train_loader))):
            self._snapshot_source(role, obj)
        root_transforms = getattr(trainer.train_loader.dataset, "transforms", None)
        self._snapshot_source("augmentation_root_class", type(root_transforms))
        if self.original is not None: self._snapshot_source("actual_muon_function", self.original)

    def _loader_snapshot(self, trainer, reason):
        import psutil
        loader = trainer.train_loader
        iterator = getattr(loader, "iterator", None)
        handles = getattr(iterator, "_workers", None)
        workers = []
        for handle in handles or []:
            row = {"pid": handle.pid, "handle_alive": handle.is_alive(), "handle_exitcode": handle.exitcode}
            try:
                process = psutil.Process(handle.pid)
                row.update(create_time=process.create_time(), ppid=process.ppid(),
                           identity_observation="OBSERVED_LIVE_PROCESS")
            except (psutil.NoSuchProcess, psutil.ZombieProcess):
                row["identity_observation"] = "EXITED_BEFORE_QUERY"
            workers.append(row)
        return {"reason": reason, "epoch": int(trainer.epoch), "trainer_pid": os.getpid(),
                "loader_identity": id(loader), "iterator_identity": id(iterator) if iterator is not None else None,
                "dataset_mosaic": getattr(loader.dataset, "mosaic", None), "num_workers": loader.num_workers,
                "dataset_mosaic_attribute_status": "OBSERVED" if hasattr(loader.dataset, "mosaic") else "NOT_EXPOSED",
                "trainer_hyp": hyp_snapshot(trainer.args),
                "dataset_hyp": hyp_snapshot(getattr(loader.dataset, "hyp", None)),
                "transforms_graph": transform_graph(getattr(loader.dataset, "transforms", None)),
                "worker_handles_status": "OBSERVED_READ_ONLY" if handles is not None else "ITERATOR_NOT_STARTED_OR_UNEXPOSED",
                "workers": workers}

    def on_train_epoch_start(self, trainer):
        row = self._loader_snapshot(trainer, "epoch_start_before_framework_mosaic_gate")
        self.epoch_starts[int(trainer.epoch)] = row
        self.emit("loader", row)
        if self.trainer_info is not None and int(trainer.epoch) == self.trainer_info["epochs"] - self.trainer_info["close_mosaic"]:
            self._install_close_mosaic(trainer)

    def on_train_batch_start(self, trainer):
        self._restore_close_mosaic()  # fallback if the framework did not call close_mosaic
        epoch = int(trainer.epoch)
        if epoch in self.first_batches:
            return
        row = self._loader_snapshot(trainer, "first_batch_after_framework_loader_iteration")
        before = self.epoch_starts.get(epoch, {})
        row["epoch_start_worker_survivors"] = [old for old in before.get("workers", [])
            if old.get("create_time") is not None and matching_process(old["pid"], old["create_time"]) is not None]
        self.first_batches[epoch] = row
        self.emit("loader", row)

    def on_train_epoch_end(self, trainer):
        row = self._loader_snapshot(trainer, "epoch_end")
        row["last_training_loss_finite"] = bool(trainer.loss.detach().isfinite().all())
        self.epoch_ends[int(trainer.epoch)] = row
        self.emit("loader", row)

    def on_train_end(self, trainer):
        self._restore()

    def summary(self):
        errors = list(self.errors)
        trainer = self.trainer_info or {}
        if self.trainer_info is None:
            errors.append("MUSGD_TRAINER_SETUP_NOT_REACHED")
        good = [row for row in self.calls if row.get("status") == "RETURNED"
                and row.get("output", {}).get("dtype") == "torch.bfloat16"
                and row.get("output", {}).get("device") == "cuda:" + str(self.expected_device)
                and row.get("output", {}).get("finite") is True]
        if not good or len(good) != len(self.calls):
            errors.append("REAL_FINITE_TARGET_BF16_ZEROP0WER_NOT_FULLY_OBSERVED")
        close_epoch = trainer.get("epochs", 0) - trainer.get("close_mosaic", 0)
        transition = {"expected_zero_based_epoch": close_epoch, "status": "NOT_EXERCISED"}
        if trainer.get("close_mosaic", 0) > 0 and 0 < close_epoch < trainer.get("epochs", 0):
            before = self.epoch_starts.get(close_epoch, {})
            after = self.first_batches.get(close_epoch, {})
            def identities(row):
                return {(w["pid"], w["create_time"]) for w in row.get("workers", [])
                        if w.get("create_time") is not None and w.get("handle_alive") is True
                        and w.get("ppid") == row.get("trainer_pid")}
            old, new = identities(before), identities(after)
            count = trainer.get("train_loader_num_workers", 0)
            transition.update(before=before, after=after,
                augmentation_probabilities=augmentation_transition(before.get("transforms_graph", {}), after.get("transforms_graph", {})),
                worker_sets_replaced=count > 0 and len(old) == count and len(new) == count and old.isdisjoint(new),
                old_workers_exited=bool(old) and not after.get("epoch_start_worker_survivors", ["UNOBSERVED"]))
            calls = [row for row in self.close_calls if row.get("epoch") == close_epoch and row.get("status") == "RETURNED"]
            hyp_verified = len(calls) == 1
            if hyp_verified:
                hb = calls[0]["hyp_before"].get("attributes", {}); ha = calls[0]["hyp_after"].get("attributes", {})
                hyp_verified = (isinstance(hb.get("mosaic"), (int, float)) and hb["mosaic"] > 0
                                and all(ha.get(key) == 0 for key in PROBABILITIES.values())
                                and calls[0].get("transforms_object_replaced") is True
                                and calls[0].get("class_method_restored_before_wrapper_exit") is True
                                and augmentation_transition(calls[0]["transforms_before"], calls[0]["transforms_after"])["status"] == "PASS")
            transition.update(actual_close_calls=calls, actual_close_hyp_and_transforms_verified=hyp_verified)
            okay = (transition["augmentation_probabilities"]["status"] == "PASS" and hyp_verified
                    and transition["worker_sets_replaced"] and transition["old_workers_exited"])
            transition["status"] = "PASS" if okay else "FAIL"
            if not okay:
                errors.append("MOSAIC_LOADER_WORKER_TRANSITION_NOT_VERIFIED")
        if any(row.get("last_training_loss_finite") is False for row in self.epoch_ends.values()):
            errors.append("NONFINITE_EPOCH_END_LOSS")
        result = {"schema": "standard-musgd-observation-v3", "status": "PASS" if not errors else "FAIL",
                  "errors": errors, "trainer": self.trainer_info, "zeropower_calls": len(self.calls),
                  "finite_target_bf16_returns": len(good), "zeropower_events": self.calls,
                  "mosaic_transition": transition, "epoch_ends": self.epoch_ends,
                  "actual_close_mosaic_calls": self.close_calls, "source_snapshots": self.source_snapshots,
                  "limitations": ["Explicit MuSGD algorithm test; does not execute auto >10000 selection or a long convergence schedule.",
                    "Finite BF16 outputs and real training updates do not establish a full BF16 numerical accuracy oracle.",
                    "Worker handles are observed read-only at public callbacks, not used as cleanup authority.",
                    "Instrumented diagnostic run; no performance claim."]}
        write_json(self.out_dir / "standard-path-summary.json", result)
        return result

    def close(self):
        self._restore()
        self._events.close()
