"""Read-only LR/accumulation and resume audit for frozen v3 JSON evidence.

Standard library only. No torch import, checkpoint unpickling or GPU execution.
This validates observed optimizer LR/cadence, not a serialized scheduler state.
"""
import argparse
from collections import Counter
import json
import math
from pathlib import Path


class AuditFailure(RuntimeError):
    pass


def require(condition, message):
    if not condition:
        raise AuditFailure(message)


def read_events(path):
    return [json.loads(line) for line in Path(path).read_text(encoding="utf-8").splitlines() if line.strip()]


def schedule_multiplier(epoch, epochs, lrf, cosine):
    if cosine:
        return ((1 - math.cos(epoch * math.pi / epochs)) / 2) * (lrf - 1) + 1
    return max(1 - epoch / epochs, 0) * (1 - lrf) + lrf


def phase_audit(events):
    ready = [row for row in events if row.get("kind") == "trainer_ready"]
    require(len(ready) == 1, "Expected one trainer_ready event")
    ready = ready[0]
    arguments = ready["actual_arguments"]
    require(not arguments.get("time"), "Time-reestimated schedules require separate analysis")
    batch = arguments["batch"]
    require(type(batch) is int and batch > 0, "Expected a fixed positive batch size")
    require(ready["actual_amp"] is True and ready["scaler_enabled"] is True, "Real FP16 AMP/scaler required")
    batches = [row for row in events if row.get("kind") == "batch_end"]
    require(bool(batches), "No completed batches")
    require([row["batch_count"] for row in batches] == list(range(1, len(batches) + 1)), "Batch counter has gaps/repeats")
    require(all(row["loss_finite"] is True for row in batches), "Non-finite training loss")
    counts = Counter(row["epoch"] for row in batches)
    require(len(set(counts.values())) == 1, "Unequal/partial epoch batches; cannot infer fixed nb")
    nb = next(iter(counts.values()))
    start = ready["start_epoch"]
    require(sorted(counts) == list(range(start, max(counts) + 1)), "Epoch sequence has gaps")
    starts = [row for row in events if row.get("kind") == "worker_census" and row.get("reason") == "epoch_start"]
    require([row["epoch"] for row in starts] == sorted(counts), "Repeated/missing epoch_start (possible OOM/NaN retry)")
    epochs = ready["epochs"]
    require(max(counts) < epochs, "Observed epoch exceeds requested total")
    nw = round(min(arguments["warmup_epochs"], max(epochs - 1, 0)) * nb) if arguments["warmup_epochs"] > 0 else 0
    nominal = min(max(round(arguments["nbs"] / batch), 1), nb * epochs)
    groups = ready["optimizer_groups"]
    require(bool(groups) and all("initial_lr" in group for group in groups), "Missing initial LR evidence")
    updates = [row for row in events if row.get("kind") == "scaler_update"]
    starts_by_epoch = {row["epoch"]: row["batch_count"] for row in starts}
    expected_steps = []
    last_opt_step = -1  # Official _do_train resets this in each new process.
    for completed in batches:
        epoch = completed["epoch"]
        local = completed["batch_count"] - 1
        within_epoch = local - starts_by_epoch[epoch]
        ni = nb * epoch + within_epoch
        accumulate = max(1, round(1 + (nominal - 1) * ni / nw)) if nw and ni <= nw else nominal
        if ni - last_opt_step >= accumulate:
            expected_steps.append((local, epoch, ni, accumulate))
            last_opt_step = ni
    require([row["batch_count_before_end_callback"] for row in updates] == [row[0] for row in expected_steps],
            "Observed scaler attempts do not match official accumulation cadence")
    actual_steps = [row for row in events if row.get("kind") == "scaler_step"]
    require(len(actual_steps) == len(updates), "Unpaired scaler step/update")
    checks = []
    for update, (local, epoch, ni, accumulate) in zip(updates, expected_steps):
        require(update["epoch"] == epoch, "Step epoch differs from batch evidence")
        require(len(update["group_learning_rates"]) == len(groups), "Optimizer group count changed")
        expected = []
        for group in groups:
            target = group["initial_lr"] * schedule_multiplier(epoch, epochs, arguments["lrf"], arguments["cos_lr"])
            beginning = arguments["warmup_bias_lr"] if group.get("param_group") == "bias" else 0.0
            expected.append(beginning + (target - beginning) * ni / nw if nw and ni <= nw else target)
        require(all(math.isclose(actual, reference, rel_tol=1e-7, abs_tol=1e-12)
                    for actual, reference in zip(update["group_learning_rates"], expected)),
                "Optimizer LR differs from official warmup/scheduler reconstruction")
        require(update["sample_delta_finite"] is True and update["found_inf"]["status"] == "OBSERVED",
                "Missing finite step/GradScaler evidence")
        if update["found_inf"]["value"] > 0:
            require(update["inf_skip_backoff_verified"] is True, "Overflow skip/backoff not verified")
        checks.append({"epoch": epoch, "global_batch": ni, "phase_batch": local,
                       "accumulate": accumulate, "after_warmup": ni > nw,
                       "actual_lr": update["group_learning_rates"], "expected_lr": expected,
                       "effective_update": update["effective_update"]})
    return {"status": "PASS_OBSERVED_LR_AND_ACCUMULATION", "start_epoch": start, "total_epochs": epochs,
            "completed_epochs": sorted(counts), "batches_per_epoch": nb, "warmup_iterations": nw,
            "nominal_accumulate": nominal, "batch_size": batch, "nbs": arguments["nbs"],
            "optimizer_step_attempts": len(checks),
            "effective_updates": sum(row["effective_update"] for row in checks),
            "post_warmup_effective_accumulated_updates": sum(row["effective_update"] and row["after_warmup"]
                                                              and row["accumulate"] > 1 for row in checks),
            "steps": checks, "actual_arguments": arguments,
            "optimizer_class": ready["optimizer_class"],
            "optimizer_initial_learning_rates": [group["initial_lr"] for group in groups],
            "optimizer_group_labels": [group.get("param_group") for group in groups],
            "scheduler_claim": "OBSERVED_LR_SEQUENCE_MATCHES_RECONSTRUCTION_NOT_SERIALIZED_SCHEDULER_RESTORE"}


def resume_audit(prefix_events, resumed_events, resumed_detail, envelope, interrupt_epoch, epochs):
    before = phase_audit(prefix_events)
    after = phase_audit(resumed_events)
    require(before["completed_epochs"] == list(range(interrupt_epoch)), "Interrupted prefix did not complete requested epochs")
    require(before["total_epochs"] == epochs and after["total_epochs"] == epochs, "Total epoch budget changed")
    require(after["completed_epochs"] == list(range(interrupt_epoch, epochs)), "Resumed epoch continuity failed")
    require(before["effective_updates"] > 0, "No effective update before interruption; slots alone are insufficient")
    require(after["effective_updates"] > 0, "No effective update after resume")
    for key in ["optimizer_class", "optimizer_initial_learning_rates", "optimizer_group_labels"]:
        require(before[key] == after[key], "Resume changed optimizer/group initial LR identity: " + key)
    for key in ["nbs", "batch", "warmup_epochs", "warmup_bias_lr", "cos_lr", "lrf", "optimizer"]:
        require(before["actual_arguments"][key] == after["actual_arguments"][key], "Resume altered schedule/optimizer option: " + key)
    observation = resumed_detail["training_observation"]
    restored = observation["resume"]
    for key in ["core_restore_verified", "epoch_continuity", "scaler_state_restored_equal",
                "ema_tensors_restored_equal", "ema_updates_restored_equal", "best_fitness_restored_equal"]:
        require(restored.get(key) is True, "Resume state not verified: " + key)
    require("scaler" in restored["checkpoint_state_keys"], "AMP scaler was not serialized")
    require(restored["optimizer_state_entries"] > 0 and all(row["restored_equal_after_dtype_cast"]
                                                          for row in restored["optimizer_slots"]), "Optimizer slot evidence incomplete")
    require(restored["ema_tensor_count"] > 0, "No EMA tensors compared")
    interruption = envelope["interrupt"]
    require(envelope["status"] == "CONTROLLED_INTERRUPTION", "Controlled interruption envelope missing")
    require(interruption["copy_sha256"] == interruption["barrier"]["last_sha256"] == restored["checkpoint_sha256"],
            "Checkpoint byte-identity chain differs")
    require(restored["saved_epoch"] == interrupt_epoch - 1 and restored["resume_start_epoch"] == interrupt_epoch,
            "Saved epoch/start epoch do not meet contract")
    require(resumed_detail["status"] == "PASS", "Resumed train plus independent eval did not PASS")
    return {"status": "PASS_RESUME_CORE_AND_RECONSTRUCTED_LR", "before": before, "after": after,
            "resume_state": restored, "checkpoint_sha256": restored["checkpoint_sha256"],
            "limitations": ["Scheduler object state was not serialized or directly compared.",
                            "This does not claim bitwise equality with uninterrupted training or restored RNG/partial gradients.",
                            "Optimizer and EMA comparisons use checkpoint serialization precision as recorded by v3."]}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--events", required=True, help="Single phase, or interrupted prefix when --resumed-events is set")
    parser.add_argument("--resumed-events")
    parser.add_argument("--resumed-detail")
    parser.add_argument("--interrupted-envelope")
    parser.add_argument("--epochs", type=int, default=5)
    parser.add_argument("--interrupt-epoch", type=int, default=3)
    parser.add_argument("--out", required=True)
    args = parser.parse_args()
    out = Path(args.out)
    if out.exists():
        parser.error("Refusing to overwrite review evidence")
    try:
        if args.resumed_events:
            require(bool(args.resumed_detail and args.interrupted_envelope), "Resume detail and envelope are required")
            result = resume_audit(read_events(args.events), read_events(args.resumed_events),
                                  json.loads(Path(args.resumed_detail).read_text(encoding="utf-8")),
                                  json.loads(Path(args.interrupted_envelope).read_text(encoding="utf-8")),
                                  args.interrupt_epoch, args.epochs)
        else:
            result = phase_audit(read_events(args.events))
    except (AuditFailure, KeyError, ValueError) as error:
        result = {"status": "FAIL_OR_INSUFFICIENT_EVIDENCE", "error": str(error)}
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(json.dumps(result, indent=2, allow_nan=False) + "\n", encoding="utf-8")
    print(json.dumps({"status": result["status"], "out": str(out)}))
    return 0 if result["status"].startswith("PASS_") else 1


if __name__ == "__main__":
    raise SystemExit(main())
