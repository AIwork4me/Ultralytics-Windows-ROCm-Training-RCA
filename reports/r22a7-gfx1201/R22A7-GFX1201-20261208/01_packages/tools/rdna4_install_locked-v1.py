"""Install the reviewed training lock into a fresh native Windows CPython venv.

All artifacts are verified before pip runs. Source archives build with explicitly
locked build tools and no build isolation/network dependency resolution. This
installs no system SDK, driver, global Python package or environment variable.
GPU qualification remains a separate step.
"""
from __future__ import annotations
import argparse
import hashlib
import importlib.metadata
import json
import os
from pathlib import Path
import re
import shutil
import subprocess
import sys
import traceback
import urllib.parse
import urllib.request

from rdna4_lock_check import validate


def sha(path):
    with path.open("rb") as stream:
        return hashlib.file_digest(stream, "sha256").hexdigest()


def artifact(item, cache):
    name = item["wheel_filename"]
    if Path(name).name != name or any(c in name for c in ("/", "\\", ":")):
        raise ValueError("Artifact filename must be a basename")
    url = urllib.parse.urlparse(item["url"])
    if url.scheme != "https" or url.hostname not in {"nightly.repo.amd.com", "files.pythonhosted.org"}:
        raise ValueError("Artifact source is not an approved official HTTPS origin")
    if not re.fullmatch("[0-9a-f]{64}", item["sha256"]):
        raise ValueError("Invalid locked digest")
    path = cache / name
    if not path.exists():
        partial = path.with_name(path.name + ".partial")
        if partial.exists():
            raise RuntimeError("Inspect prior incomplete download before retry: " + str(partial))
        request = urllib.request.Request(item["url"], headers={"Accept-Encoding": "identity"})
        with urllib.request.urlopen(request, timeout=120) as response:
            final = urllib.parse.urlparse(response.url)
            if final.scheme != "https" or final.hostname not in {"nightly.repo.amd.com", "files.pythonhosted.org"}:
                raise RuntimeError("Unexpected download redirect")
            with partial.open("xb") as stream:
                shutil.copyfileobj(response, stream, 1 << 20)
        if partial.stat().st_size != item["size_bytes"] or sha(partial) != item["sha256"]:
            raise RuntimeError("Downloaded artifact size/hash mismatch: " + name)
        partial.replace(path)
    if path.stat().st_size != item["size_bytes"] or sha(path) != item["sha256"]:
        raise RuntimeError("Cached artifact size/hash mismatch: " + name)
    print("VERIFIED", name, flush=True)
    return path.resolve()


def main():
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--lock", type=Path, required=True)
    ap.add_argument("--tooling-lock", type=Path, required=True)
    ap.add_argument("--cache", type=Path, required=True)
    ap.add_argument("--out", type=Path, required=True)
    args = ap.parse_args()
    args.out.mkdir(parents=True, exist_ok=False)
    result = {"status": "STARTED", "python": sys.version, "executable": sys.executable,
              "gpu_qualification": "NOT_PERFORMED_BY_INSTALLER", "commands": []}
    try:
        if sys.platform != "win32" or sys.prefix == sys.base_prefix or sys.version_info[:2] != (3, 12):
            raise RuntimeError("Run with a dedicated native Windows CPython3.12 venv")
        cfg = (Path(sys.prefix) / "pyvenv.cfg").read_text().lower()
        if not re.search(r"include-system-site-packages\s*=\s*false", cfg):
            raise RuntimeError("The venv must exclude system site-packages")
        installed = {d.metadata["Name"].lower().replace("_", "-") for d in importlib.metadata.distributions()}
        if installed - {"pip", "setuptools", "wheel", "packaging"}:
            raise RuntimeError("Use a fresh venv; existing project dependencies found")
        payload = args.lock.read_bytes()
        lock = json.loads(payload.decode("utf-8-sig"))
        check = validate(lock)
        if check["status"] != "PASS":
            raise RuntimeError("Lock rejected: " + json.dumps(check))
        tools = json.loads(args.tooling_lock.read_text(encoding="utf-8-sig"))["artifacts"]
        if {x["name"] for x in tools} != {"pip", "wheel"}:
            raise RuntimeError("Unexpected build tooling lock")
        result.update(lock_sha256=hashlib.sha256(payload).hexdigest(),
                      tooling_lock_sha256=sha(args.tooling_lock), lock_check=check)
        args.cache.mkdir(parents=True, exist_ok=True)
        files = {x["name"].lower().replace("_", "-"): artifact(x, args.cache) for x in [*lock["packages"], *tools]}
        result["verified_artifacts"] = [{"name": x["name"], "version": x["version"], "sha256": x["sha256"],
                                          "path": str(files[x["name"].lower().replace("_", "-")])}
                                         for x in [*lock["packages"], *tools]]

        def run(label, command):
            completed = subprocess.run(command, capture_output=True)
            (args.out / (label + ".stdout.raw")).write_bytes(completed.stdout)
            (args.out / (label + ".stderr.raw")).write_bytes(completed.stderr)
            result["commands"].append({"argv": [str(x) for x in command], "exit_code": completed.returncode,
                                       "stdout": label + ".stdout.raw", "stderr": label + ".stderr.raw"})
            print(label, completed.returncode, flush=True)
            if completed.returncode:
                raise RuntimeError(label + " failed; inspect raw logs")

        run("build-tools", [sys.executable, "-m", "pip", "install", "--no-index", "--no-deps",
                            *[str(files[k]) for k in ("pip", "setuptools", "packaging", "wheel")]])
        run("install", [sys.executable, "-m", "pip", "install", "--no-index", "--no-deps", "--no-build-isolation",
                        "--report", str(args.out / "pip-report.json"),
                        *[str(files[x["name"].lower().replace("_", "-")]) for x in lock["packages"]]])
        run("pip-check", [sys.executable, "-m", "pip", "check"])
        actual = {d.metadata["Name"].lower().replace("_", "-"): d.version for d in importlib.metadata.distributions()}
        mismatches = [x["name"] for x in lock["packages"] if actual.get(x["name"].lower().replace("_", "-")) != x["version"]]
        result["installed_versions"] = actual
        if mismatches:
            raise RuntimeError("Installed distributions differ from lock: " + repr(mismatches))
        result["status"] = "INSTALLED_LOCK_MATCHES_NOT_GPU_QUALIFIED"
        return 0
    except Exception:
        result["status"] = "FAIL"
        result["traceback"] = traceback.format_exc()
        traceback.print_exc()
        return 1
    finally:
        (args.out / "installation.json").write_text(json.dumps(result, indent=2) + "\n", encoding="utf-8")


if __name__ == "__main__":
    raise SystemExit(main())
