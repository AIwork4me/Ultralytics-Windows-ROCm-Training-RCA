"""Observe descendants independently; never authorize cleanup from a receipt PID."""
from __future__ import annotations

import json
import math
import os
from pathlib import Path
import subprocess
import time

from common import ValidationFailure, utc


def same_creation(left, right):
    return abs(float(left) - float(right)) <= 0.000001


def matching_process(pid, created):
    import psutil
    try:
        process = psutil.Process(int(pid))
        if not same_creation(process.create_time(), created) or not process.is_running():
            return None
        if process.status() == psutil.STATUS_ZOMBIE:
            return None
        return process
    except (psutil.NoSuchProcess, psutil.ZombieProcess):
        return None


def process_row(process):
    with process.oneshot():
        return {"pid": process.pid, "ppid": process.ppid(), "create_time": process.create_time(),
                "name": process.name(), "cmdline": process.cmdline()}


class OwnedTree:
    def __init__(self, popen):
        import psutil
        self.popen = popen
        root = process_row(psutil.Process(popen.pid))
        self.root = root
        self.known = {(root["pid"], root["create_time"]): root}
        self.links = {(root["pid"], root["create_time"]): None}

    def observe(self):
        """Walk only live roots/previously proven descendants, including orphans."""
        import psutil
        queue = list(self.known.values())
        visited = set()
        live = []
        while queue:
            prior = queue.pop(0)
            identity = (prior["pid"], prior["create_time"])
            if identity in visited:
                continue
            visited.add(identity)
            current = matching_process(*identity)
            if current is None:
                continue
            try:
                row = process_row(current)
                self.known[identity] = row
                live.append(row)
                for child in current.children(recursive=False):
                    child_row = process_row(child)
                    # Race guard: the observed parent must still be this identity.
                    if child_row["ppid"] != current.pid or child_row["create_time"] < prior["create_time"]:
                        continue
                    if matching_process(*identity) is None:
                        continue
                    key = (child_row["pid"], child_row["create_time"])
                    if key not in self.known:
                        self.links[key] = identity
                    self.known[key] = child_row
                    queue.append(child_row)
            except (psutil.NoSuchProcess, psutil.ZombieProcess):
                continue
        return live

    def claim(self, receipt, script=None, case_dir=None, require_alive=False):
        """A receipt selects an independently observed identity; it grants none."""
        self.observe()
        pid = receipt.get("pid")
        created = receipt.get("process_create_time")
        if type(pid) is not int or pid <= 0 or isinstance(created, bool):
            raise ValidationFailure("INVALID_REPORTED_PROCESS_IDENTITY")
        try:
            created = float(created)
        except (ValueError, TypeError):
            raise ValidationFailure("MISSING_REPORTED_PROCESS_CREATE_TIME") from None
        if not math.isfinite(created) or created <= 0:
            raise ValidationFailure("INVALID_REPORTED_PROCESS_CREATE_TIME")
        matches = [row for (known_pid, known_created), row in self.known.items()
                   if known_pid == pid and same_creation(known_created, created)]
        if len(matches) != 1:
            raise ValidationFailure("REPORTED_PROCESS_NOT_IN_OWNED_TREE")
        row = matches[0]
        command = row.get("cmdline") or []
        normalize = lambda value: os.path.normcase(os.path.abspath(str(value)))
        if script is not None and not any(normalize(arg) == normalize(script) for arg in command):
            raise ValidationFailure("REPORTED_PROCESS_WRONG_SCRIPT")
        if case_dir is not None:
            values = [command[i + 1] for i, arg in enumerate(command[:-1]) if arg == "--out-dir"]
            if len(values) != 1 or normalize(values[0]) != normalize(case_dir):
                raise ValidationFailure("REPORTED_PROCESS_WRONG_CASE_DIRECTORY")
        if require_alive and matching_process(row["pid"], row["create_time"]) is None:
            raise ValidationFailure("REPORTED_OWNED_PROCESS_ALREADY_EXITED")
        return dict(row)

    def survivors(self):
        return self.observe()

    def ownership_links(self):
        return [{"pid": key[0], "create_time": key[1],
                 "observed_parent": None if parent is None else {"pid": parent[0], "create_time": parent[1]}}
                for key, parent in self.links.items()]

    def wait_for_exit(self, seconds=10):
        deadline = time.monotonic() + seconds
        while True:
            rows = self.survivors()
            if not rows or time.monotonic() >= deadline:
                return rows
            time.sleep(0.1)

    def terminate(self, out, label="owned", prefer_launcher=True):
        """Windows /T for a verified live launcher, then identity-checked cleanup."""
        import psutil
        out = Path(out)
        out.mkdir(parents=True, exist_ok=True)
        before = self.observe()
        attempts = []
        root = matching_process(self.root["pid"], self.root["create_time"])
        if prefer_launcher and os.name == "nt" and root is not None:
            try:
                completed = subprocess.run(
                    ["taskkill", "/PID", str(root.pid), "/T", "/F"], capture_output=True, timeout=45)
                (out / (label + "-taskkill.stdout.raw")).write_bytes(completed.stdout)
                (out / (label + "-taskkill.stderr.raw")).write_bytes(completed.stderr)
                attempts.append({"method": "verified_launcher_taskkill_T", "pid": root.pid,
                                 "create_time": self.root["create_time"], "returncode": completed.returncode})
            except (OSError, subprocess.TimeoutExpired) as error:
                attempts.append({"method": "verified_launcher_taskkill_T", "error": repr(error)})
        # Include newly observed descendants before killing live known identities.
        for row in reversed(self.observe()):
            current = matching_process(row["pid"], row["create_time"])
            if current is None:
                continue
            try:
                current.kill()
                attempts.append({"method": "verified_identity_kill", "pid": row["pid"],
                                 "create_time": row["create_time"]})
            except (psutil.NoSuchProcess, psutil.ZombieProcess):
                continue
            except psutil.AccessDenied as error:
                attempts.append({"method": "verified_identity_kill", "pid": row["pid"], "error": repr(error)})
        try:
            self.popen.wait(timeout=5)
        except subprocess.TimeoutExpired:
            pass
        survivors = self.wait_for_exit(5)
        return {"status": "OWNED_TREE_TERMINATED" if not survivors else "OWNED_TREE_SURVIVORS",
                "before": before, "attempts": attempts, "survivors": survivors,
                "known_processes": list(self.known.values()), "utc": utc()}


def read_receipt(path):
    try:
        return json.loads(Path(path).read_text(encoding="utf-8"))
    except FileNotFoundError:
        return None


def finish_owned_tree(tree, out, grace=10):
    survivors = tree.wait_for_exit(grace)
    result = {"survivors_before_cleanup": survivors, "cleanup": None, "survivors_after_cleanup": []}
    if survivors:
        result["cleanup"] = tree.terminate(out, "post-exit", prefer_launcher=False)
        result["survivors_after_cleanup"] = tree.survivors()
    result["known_owned_processes"] = list(tree.known.values())
    result["ownership_links"] = tree.ownership_links()
    return result


def monitor_owned_command(process, out, receipt_path, script, case_dir, timeout):
    """Monitor an independent evaluation launcher and resolve its actual worker."""
    tree = OwnedTree(process)
    result = {"status": "RUNNING", "launcher": tree.root}
    started = time.monotonic()
    try:
        while True:
            tree.observe()
            if "worker" not in result:
                receipt = read_receipt(receipt_path)
                if receipt is not None:
                    result["worker"] = tree.claim(receipt, script, case_dir)
            if process.poll() is not None:
                break
            if time.monotonic() - started > timeout:
                result["termination"] = tree.terminate(out, "eval-timeout")
                raise ValidationFailure("INDEPENDENT_EVAL_TIMEOUT")
            time.sleep(0.1)
        result["exit_code"] = process.wait(timeout=5)
        receipt = read_receipt(receipt_path)
        if receipt is None:
            raise ValidationFailure("INDEPENDENT_EVAL_RECEIPT_MISSING")
        result["worker"] = tree.claim(receipt, script, case_dir)
        if process.returncode != 0 or receipt.get("status") != "PASS":
            raise ValidationFailure("INDEPENDENT_EVAL_FAILED")
        result["status"] = "PASS"
    except Exception as error:
        result.update(status="FAIL", error=repr(error))
        if tree.survivors():
            result["failure_cleanup"] = tree.terminate(out, "eval-failure")
    finally:
        result["process_exit"] = finish_owned_tree(tree, out, grace=1 if result["status"] == "FAIL" else 10)
        if result["process_exit"]["survivors_before_cleanup"]:
            result.update(status="FAIL", orphan_error="KNOWN_OWNED_PROCESSES_SURVIVED")
    return result
