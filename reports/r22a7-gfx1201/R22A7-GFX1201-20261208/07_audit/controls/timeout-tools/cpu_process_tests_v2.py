"""Real CPU tree tests; Windows also exercises taskkill and the actual venv stub."""
import argparse
import json
import os
from pathlib import Path
import platform
import subprocess
import sys
import time
import traceback
from types import SimpleNamespace

import psutil

from common import ValidationFailure, environment, own_process_identity, require_venv, write_json
from process_ownership import OwnedTree, finish_owned_tree, matching_process, monitor_owned_command, read_receipt
from supervise_case import worker_proof
from supervisor_runtime import verify_barrier


def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("--out", required=True)
    args = p.parse_args()
    require_venv()
    out = Path(args.out).resolve()
    if out.exists():
        p.error("Refusing to overwrite test evidence")
    work = out.with_suffix("")
    work.mkdir(parents=True, exist_ok=False)
    fixture = Path(__file__).with_name("process_fixture_v2.py").resolve()
    result = {"status": "RUNNING", "tests": [], "environment": {"python": platform.python_version(),
              "executable": sys.executable, "platform": platform.platform(), "psutil": psutil.__version__},
              "gpu_executed": False}
    trees = []

    def check(name, okay, details=None):
        result["tests"].append({"name": name, "passed": bool(okay), "details": details})
        write_json(out, result)
        print(name + ": " + ("PASS" if okay else "FAIL"), flush=True)
        if not okay:
            raise AssertionError(name)

    def launch(name, role="launcher", extras=()):
        case = work / name
        command = [sys.executable, str(fixture), "--role", role, "--out-dir", str(case), *extras]
        process = subprocess.Popen(command, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        tree = OwnedTree(process)
        trees.append(tree)
        return process, tree, case

    def wait_claim(tree, case, count=1):
        deadline = time.monotonic() + 10
        last_error = None
        while time.monotonic() < deadline:
            tree.observe()
            receipt = read_receipt(case / "result.json")
            if receipt is not None:
                try:
                    claimed = tree.claim(receipt, fixture, case, require_alive=True)
                    if len(tree.survivors()) >= count:
                        return claimed
                except ValidationFailure as error:
                    last_error = error
            time.sleep(0.02)
        raise AssertionError("Trainer claim timed out: " + str(last_error))

    def rejected(call):
        try:
            call()
        except ValidationFailure:
            return True
        return False

    try:
        unrelated, unrelated_tree, _ = launch("unrelated", role="worker")
        process, tree, case = launch("identity", extras=["--workers", "2"])
        trainer = wait_claim(tree, case, count=4)
        check("launcher_differs_from_actual_trainer", trainer["pid"] != process.pid,
              {"launcher": tree.root, "trainer": trainer})
        check("unrelated_pid_cannot_claim", rejected(lambda: tree.claim(own_process_identity())))
        forged = {"pid": trainer["pid"], "process_create_time": trainer["create_time"] + 1}
        check("reused_pid_creation_mismatch_rejected", rejected(lambda: tree.claim(forged)))
        ready = {"pid": trainer["pid"], "process_create_time": trainer["create_time"], "epoch": 0, "total_epochs": 4}
        check("actual_trainer_barrier_accepted", verify_barrier(tree, trainer, ready)["pid"] == trainer["pid"])
        wrong = ready | {"pid": process.pid, "process_create_time": tree.root["create_time"]}
        check("launcher_cannot_impersonate_trainer_barrier", rejected(lambda: verify_barrier(tree, trainer, wrong)))
        check("unowned_barrier_rejected", rejected(lambda: verify_barrier(tree, trainer, ready | own_process_identity())))
        check("wrong_case_claim_rejected", rejected(lambda: tree.claim(ready, fixture, work / "different-case")))

        workers = [{"pid": 900001 + i, "ppid": trainer["pid"], "create_time": trainer["create_time"] + 0.1 + i,
                    "cmdline": ["python", "-c", "from multiprocessing.spawn import spawn_main; "
                                + "spawn_main(parent_pid=" + str(trainer["pid"]) + ")"]} for i in range(2)]
        snapshot = {"status": "OBSERVED", "utc": "fixture", "python_processes": [trainer, *workers]}
        detail = {"training_observation": {"trainer": {"train_loader_num_workers": 2}, "worker_snapshots": [snapshot]}}
        write_json(case / "train-detail.json", detail)
        check("workers_use_actual_trainer", worker_proof(case, trainer["pid"], 2, trainer["create_time"])["status"] == "PASS")
        check("launcher_worker_proof_rejected", worker_proof(case, process.pid, 2, tree.root["create_time"])["status"] == "FAIL")
        check("worker_trainer_creation_mismatch_rejected", worker_proof(case, trainer["pid"], 2, trainer["create_time"] + 1)["status"] == "FAIL")
        snapshot["python_processes"] = [trainer, workers[0], workers[0]]
        write_json(case / "train-detail.json", detail)
        check("duplicate_workers_not_counted_twice", worker_proof(case, trainer["pid"], 2, trainer["create_time"])["status"] == "FAIL")
        cleanup = tree.terminate(work, "test-tree")
        check("owned_launcher_trainer_worker_tree_terminated", cleanup["status"] == "OWNED_TREE_TERMINATED", cleanup)
        check("unrelated_process_survives_tree_cleanup", unrelated.poll() is None)

        release = work / "release-launcher"
        orphan_process, orphan_tree, orphan_case = launch("orphan", extras=["--workers", "1", "--release-file", str(release)])
        wait_claim(orphan_tree, orphan_case, count=3)
        release.write_text("release")
        orphan_process.wait(timeout=10)
        exit_state = finish_owned_tree(orphan_tree, work, grace=0)
        check("post_launcher_exit_orphans_detected", bool(exit_state["survivors_before_cleanup"]), exit_state)
        check("post_launcher_exit_orphans_cleaned", not exit_state["survivors_after_cleanup"])
        check("unrelated_process_survives_orphan_cleanup", unrelated.poll() is None)

        eval_process, eval_tree, eval_case = launch("eval-timeout", extras=["--workers", "1"])
        evaluation = monitor_owned_command(eval_process, work, eval_case / "result.json", fixture, eval_case, 0.6)
        check("eval_timeout_reported", evaluation["status"] == "FAIL" and "INDEPENDENT_EVAL_TIMEOUT" in evaluation.get("error", ""), evaluation)
        check("eval_timeout_kills_whole_tree", not evaluation["process_exit"]["survivors_after_cleanup"]
              and not eval_tree.survivors())
        check("unrelated_process_survives_eval_timeout", unrelated.poll() is None)

        normal, normal_tree, normal_case = launch("eval-normal", extras=["--lifetime", "0.4", "--success"])
        completed = monitor_owned_command(normal, work, normal_case / "result.json", fixture, normal_case, 10)
        check("independent_eval_actual_trainer_and_clean_exit", completed["status"] == "PASS"
              and completed["worker"]["pid"] != normal.pid, completed)

        # Exercise the real Windows venv launcher, independently of the emulated
        # wrapper above. Linux is a direct-Python comparison, not a Windows PASS.
        direct, direct_tree, direct_case = launch("actual-venv", role="trainer", extras=["--lifetime", "0.5", "--success"])
        direct_result = monitor_owned_command(direct, work, direct_case / "result.json", fixture, direct_case, 10)
        check("actual_current_platform_venv_launch", direct_result["status"] == "PASS", direct_result)
        result["actual_venv_launcher_differs"] = direct_result["worker"]["pid"] != direct.pid
        result["windows_native_launcher_test"] = "EXECUTED" if os.name == "nt" else "NOT_EXECUTED"

        keys = ["PYTORCH_CUDA_ALLOC_CONF", "PYTORCH_HIP_ALLOC_CONF", "PYTORCH_ALLOC_CONF", "HIP_VISIBLE_DEVICES"]
        previous = {key: os.environ.get(key) for key in keys}
        try:
            for i, key in enumerate(keys):
                os.environ[key] = "observed-" + str(i)
            observed = environment(SimpleNamespace(__version__="FAKE_NO_TORCH_IMPORT", __file__=__file__, version=SimpleNamespace(hip="FAKE")))
            check("actual_allocator_visibility_environment_recorded", all(observed["relevant_environment"][key] == os.environ[key] for key in keys))
        finally:
            for key, value in previous.items():
                if value is None:
                    os.environ.pop(key, None)
                else:
                    os.environ[key] = value
        check("unrelated_still_alive_at_end", unrelated.poll() is None)
        result["status"] = "PASS_CPU_PROCESS_CONTRACTS"
        return 0
    except Exception:
        result.update(status="FAIL_CPU_PROCESS_CONTRACTS", traceback=traceback.format_exc())
        traceback.print_exc()
        return 1
    finally:
        cleanup_results = []
        for i, tree in reversed(list(enumerate(trees))):
            try:
                if tree.survivors():
                    cleanup_results.append(tree.terminate(work, "final-" + str(i)))
            except Exception as error:
                cleanup_results.append({"error": repr(error)})
        result["final_cleanup"] = cleanup_results
        cleanup_failed = any(row.get("status") != "OWNED_TREE_TERMINATED" for row in cleanup_results)
        if cleanup_failed:
            result["status"] = "FAIL_CPU_PROCESS_CLEANUP"
        write_json(out, result)
        if cleanup_failed:
            raise RuntimeError("CPU process fixture cleanup failed")


if __name__ == "__main__":
    raise SystemExit(main())
