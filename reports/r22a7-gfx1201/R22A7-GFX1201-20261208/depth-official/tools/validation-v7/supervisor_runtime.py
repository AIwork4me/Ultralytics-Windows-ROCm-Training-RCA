"""v2 launcher/trainer ownership and interrupt handling; no GPU imports."""
from __future__ import annotations

import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import time
import traceback

from common import ValidationFailure, process_snapshot, sha256, utc, write_json
from process_ownership import OwnedTree, finish_owned_tree, matching_process, read_receipt, same_creation


def verify_barrier(tree, trainer, ready):
    reported = tree.claim(ready, require_alive=True)
    if (reported["pid"] != trainer["pid"]
            or not same_creation(reported["create_time"], trainer["create_time"])):
        raise ValidationFailure("INTERRUPT_BARRIER_WRONG_TRAINER")
    epoch, total = ready.get("epoch"), ready.get("total_epochs")
    if type(epoch) is not int or type(total) is not int or epoch < 0 or epoch + 1 >= total:
        raise ValidationFailure("INVALID_INTERRUPT_BARRIER_EPOCH")
    return reported


def run_child(args, root, name, resume=None, interrupt_epoch=None, worker_proof_fn=None):
    stage = root / name
    stage.mkdir()
    case = stage / "case"
    script = Path(__file__).with_name("train_case.py").resolve()
    command = [sys.executable, str(script), "--model", args.model, "--data", args.data,
               "--sample", args.sample, "--epochs", str(args.epochs), "--imgsz", str(args.imgsz),
               "--batch", str(args.batch), "--workers", str(args.workers), "--precision", args.precision,
               "--seed", str(args.seed), "--out-dir", str(case)]
    if args.device is not None:
        command += ["--device", str(args.device)]
    if args.nbs is not None:
        command += ["--nbs", str(args.nbs)]
    if getattr(args, "optimizer", None) is not None:
        command += ["--optimizer", args.optimizer]
    if getattr(args, "lr0", None) is not None:
        command += ["--lr0", str(args.lr0)]
    if getattr(args, "warmup_bias_lr", None) is not None:
        command += ["--warmup-bias-lr", str(args.warmup_bias_lr)]
    if resume:
        command += ["--resume", str(resume)]
    if interrupt_epoch:
        command += ["--pause-after-checkpoint-epoch", str(interrupt_epoch)]
    envelope = {"schema": "rdna4-owned-process-v2", "status": "RUNNING", "command": command,
                "start_utc": utc(), "parent_pid": os.getpid(), "baseline": process_snapshot()}
    write_json(stage / "envelope.json", envelope)
    tree = None
    process = None
    snapshots = (stage / "process-tree.jsonl").open("x", encoding="utf-8", buffering=1)
    try:
        with (stage / "stdout.raw").open("xb") as stdout, (stage / "stderr.raw").open("xb") as stderr:
            process = subprocess.Popen(command, stdout=stdout, stderr=stderr)
            tree = OwnedTree(process)
            envelope.update({"launcher": tree.root, "child_pid": process.pid,
                             "child_create_time": tree.root["create_time"]})
            write_json(stage / "envelope.json", envelope)
            started = time.monotonic()
            while True:
                rows = tree.observe()
                snapshots.write(json.dumps({"utc": utc(), "processes": rows}) + "\n")
                if "trainer" not in envelope:
                    receipt = read_receipt(case / "result.json")
                    if receipt is not None:
                        envelope["trainer"] = tree.claim(receipt, script, case)
                if interrupt_epoch and (case / "interrupt-ready.json").is_file():
                    if "trainer" not in envelope:
                        raise ValidationFailure("INTERRUPT_WITHOUT_VERIFIED_TRAINER")
                    ready = read_receipt(case / "interrupt-ready.json")
                    verify_barrier(tree, envelope["trainer"], ready)
                    source = Path(ready["last_path"])
                    copied = root / "interrupted-source.pt"
                    if copied.exists():
                        raise ValidationFailure("INTERRUPTED_SOURCE_ALREADY_EXISTS")
                    shutil.copy2(source, copied)
                    if sha256(copied) != ready["last_sha256"]:
                        raise ValidationFailure("INTERRUPT_CHECKPOINT_HASH_MISMATCH")
                    envelope["interrupt"] = {"barrier": ready, "immutable_copy": str(copied),
                                             "copy_sha256": sha256(copied),
                                             "trainer_alive_before_kill": matching_process(
                                                 envelope["trainer"]["pid"], envelope["trainer"]["create_time"]) is not None}
                    write_json(stage / "envelope.json", envelope)
                    envelope["termination"] = tree.terminate(stage, "interrupt")
                    if envelope["termination"]["status"] != "OWNED_TREE_TERMINATED":
                        raise ValidationFailure("CONTROLLED_INTERRUPT_LEFT_SURVIVORS")
                    envelope["status"] = "CONTROLLED_INTERRUPTION"
                    break
                if process.poll() is not None:
                    break
                if time.monotonic() - started > args.timeout:
                    envelope["termination"] = tree.terminate(stage, "timeout")
                    raise ValidationFailure("TRAINING_TIMEOUT")
                time.sleep(0.2)
            envelope["exit_code"] = process.wait(timeout=10)
            if interrupt_epoch:
                if envelope["status"] != "CONTROLLED_INTERRUPTION":
                    raise ValidationFailure("CHILD_EXITED_BEFORE_INTERRUPT_CHECKPOINT")
            else:
                receipt_path = case / "result.json"
                receipt = read_receipt(receipt_path)
                if receipt is None:
                    raise ValidationFailure("TRAIN_RECEIPT_MISSING")
                trainer = tree.claim(receipt, script, case)
                envelope["trainer"] = trainer
                envelope.update({"child_receipt": str(receipt_path), "child_receipt_sha256": sha256(receipt_path),
                                 "worker_proof": worker_proof_fn(case, trainer["pid"], args.workers, trainer["create_time"])})
                expected_worker_status = "PASS" if args.workers else "NOT_REQUESTED"
                if (process.returncode != 0 or receipt.get("status") != "PASS"
                        or envelope["worker_proof"]["status"] != expected_worker_status):
                    raise ValidationFailure("TRAIN_OR_WORKER_ACCEPTANCE_FAILED")
                envelope["status"] = "PASS"
    except Exception as error:
        envelope.update(status="FAIL", error=repr(error), traceback=traceback.format_exc())
        if tree is not None and tree.survivors():
            envelope["failure_cleanup"] = tree.terminate(stage, "failure")
    finally:
        snapshots.close()
        if tree is not None:
            # Child censuses are evidence, not authority to kill a claimed PID.
            envelope["process_exit"] = finish_owned_tree(tree, stage, grace=1 if envelope["status"] == "FAIL" else 10)
            envelope["known_owned_processes"] = envelope["process_exit"]["known_owned_processes"]
            envelope["post_exit_survivors"] = envelope["process_exit"]["survivors_before_cleanup"]
            if envelope["post_exit_survivors"]:
                envelope.update(status="FAIL", orphan_error="KNOWN_OWNED_PROCESSES_SURVIVED")
            events = case / "training-events.jsonl"
            if events.is_file():
                for line_number, line in enumerate(events.read_bytes().splitlines(), 1):
                    try:
                        json.loads(line.decode("utf-8"))
                    except (json.JSONDecodeError, UnicodeDecodeError):
                        envelope.setdefault("truncated_event_lines", []).append(line_number)
                        envelope["status"] = "FAIL"
        envelope["end_utc"] = utc()
        write_json(stage / "envelope.json", envelope)
    return envelope
