"""Two isolated native-Windows MIOpen RTC legs; CPU-only parent, GPU children serial."""
from __future__ import annotations

import argparse
import json
import os
from pathlib import Path
import re
import subprocess
import sys
import time
import traceback

sys.path.insert(0, str(Path(__file__).resolve().parent))
from common import ValidationFailure, require_venv, sha256, utc, write_json
from process_ownership import OwnedTree, finish_owned_tree, read_receipt

EXPECTED_MIOPEN = "f9312c3e646f5f871d30abfcb310cc5f7137499511e20e5e4b68d82d49a40cb6"
BN_SOURCE = re.compile(r"MIOpenBatchNorm[^\s'\"]*\.(?:cpp|hip)\b", re.IGNORECASE)
CACHE_NAMES = ("miopen-kernels", "miopen-user-db", "miopen-system-db", "comgr")


def rtc_evidence(text):
    """Only actual successful HIPRTC compile calls count; source dumps/cache hits do not."""
    calls = []
    for number, line in enumerate(text.splitlines(), 1):
        if "Ok 'hiprtcCompileProgram(" not in line:
            continue
        sources = BN_SOURCE.findall(line)
        calls.append({"combined_log_line": number, "text": line, "bn_sources": sources})
    bn_calls = [row for row in calls if row["bn_sources"]]
    sources = [source for row in bn_calls for source in row["bn_sources"]]
    return {"successful_compile_calls": len(calls), "successful_bn_compile_calls": len(bn_calls),
            "bn_forward_compile": any("fwd" in source.lower() for source in sources),
            "bn_backward_compile": any("bwd" in source.lower() for source in sources),
            "successful_bn_call_lines": bn_calls,
            "limitation": "Behavioral host-header isolation; no direct fallback-branch instrumentation."}


def file_manifest(root):
    return [{"path": str(p.relative_to(root)), "bytes": p.stat().st_size, "sha256": sha256(p)}
            for p in sorted(root.rglob("*")) if p.is_file()]


def child_environment(leg):
    env = dict(os.environ)
    inherited = {k: v for k, v in env.items() if k.startswith(("MIOPEN_", "HIPRTC_", "AMD_COMGR_")) or k in (
                     "PYTORCH_HIP_ALLOC_CONF", "PYTORCH_CUDA_ALLOC_CONF", "PYTORCH_ALLOC_CONF",
                     "CPATH", "CPLUS_INCLUDE_PATH", "C_INCLUDE_PATH", "CL", "_CL_",
                     "VCToolsInstallDir", "INCLUDE", "ROCM_PATH", "HIP_PATH", "PYTHONPATH", "LLVM_PATH")}
    # Reject inherited solver/feature controls instead of silently carrying them into the test.
    permitted_prefixes = ("MIOPEN_DEBUG_COMGR_LOG_",)
    permitted_names = {"MIOPEN_CUSTOM_CACHE_DIR", "MIOPEN_USER_DB_PATH", "MIOPEN_SYSTEM_DB_PATH",
                       "MIOPEN_ENABLE_LOGGING", "MIOPEN_LOG_LEVEL",
                       "MIOPEN_DEBUG_LOGGING_QUIETING_DISABLE"}
    unexpected = [k for k in env if k.startswith("MIOPEN_") and env[k] and
                  k not in permitted_names and not k.startswith(permitted_prefixes)]
    unexpected += [k for k in env if k.startswith("HIPRTC_") and env[k] and k not in (
        "HIPRTC_COMPILE_OPTIONS_APPEND", "HIPRTC_COMPILE_OPTIONS_PREPEND")]
    unexpected += [k for k in env if k.startswith("AMD_COMGR_") and env[k] and k not in (
        "AMD_COMGR_CACHE_DIR", "AMD_COMGR_CACHE")]
    unexpected += [k for k in ("ROCM_PATH", "HIP_PATH", "LLVM_PATH") if env.get(k)]
    if unexpected:
        raise ValidationFailure("UNEXPECTED_AMBIENT_RUNTIME_CONTROL: " + repr(sorted(unexpected)))
    for key in ("PYTHONPATH", "HIPRTC_COMPILE_OPTIONS_APPEND", "HIPRTC_COMPILE_OPTIONS_PREPEND",
                "CPATH", "CPLUS_INCLUDE_PATH", "C_INCLUDE_PATH", "CL", "_CL_",
                "PYTORCH_CUDA_ALLOC_CONF", "PYTORCH_ALLOC_CONF"):
        env.pop(key, None)
    paths = {name: leg / "isolation" / name for name in CACHE_NAMES + (
        "home", "appdata", "localappdata", "fakevc", "tmp")}
    for path in paths.values():
        path.mkdir(parents=True, exist_ok=False)
    assignments = {
        "MIOPEN_CUSTOM_CACHE_DIR": str(paths["miopen-kernels"]),
        "MIOPEN_USER_DB_PATH": str(paths["miopen-user-db"]),
        "MIOPEN_SYSTEM_DB_PATH": str(paths["miopen-system-db"]),
        "AMD_COMGR_CACHE_DIR": str(paths["comgr"]),
        "AMD_COMGR_CACHE": "1",
        "USERPROFILE": str(paths["home"]), "APPDATA": str(paths["appdata"]),
        "LOCALAPPDATA": str(paths["localappdata"]), "VCToolsInstallDir": str(paths["fakevc"]),
        "TEMP": str(paths["tmp"]), "TMP": str(paths["tmp"]), "INCLUDE": "",
        "PYTHONNOUSERSITE": "1", "PYTHONUNBUFFERED": "1",
        "PYTORCH_HIP_ALLOC_CONF": "pinned_use_hip_host_register:True",
        "MIOPEN_ENABLE_LOGGING": "1", "MIOPEN_LOG_LEVEL": "6",
        "MIOPEN_DEBUG_COMGR_LOG_CALLS": "1", "MIOPEN_DEBUG_COMGR_LOG_SOURCE_NAMES": "1",
        "MIOPEN_DEBUG_COMGR_LOG_OPTIONS": "1", "MIOPEN_DEBUG_LOGGING_QUIETING_DISABLE": "1"}
    env.update(assignments)
    return env, assignments, inherited, paths


def run_leg(args, leg):
    leg.mkdir(parents=True, exist_ok=False)
    env, assigned, inherited, paths = child_environment(leg)
    before = {name: file_manifest(paths[name]) for name in CACHE_NAMES}
    result = {"status": "RUNNING", "start_utc": utc(), "assigned_environment": assigned,
              "inherited_selected_environment": inherited, "caches_before": before,
              "cache_paths": {k: str(v) for k, v in paths.items() if k in CACHE_NAMES}}
    write_json(leg / "runner.json", result)
    worker_script = Path(__file__).resolve().with_name("cold_worker.py")
    command = [sys.executable, "-I", "-u", str(worker_script), "--out-dir", str(leg),
               "--device", str(args.device)]
    result["command"] = command
    tree = None
    started = time.monotonic()
    try:
        with (leg / "stdout.raw").open("wb") as stdout, (leg / "stderr.raw").open("wb") as stderr:
            process = subprocess.Popen(command, stdout=stdout, stderr=stderr, cwd=leg, env=env)
            tree = OwnedTree(process)
            result["launcher"] = tree.root
            while True:
                tree.observe()
                receipt = read_receipt(leg / "worker.json")
                if receipt is not None and "worker_identity" not in result:
                    result["worker_identity"] = tree.claim(receipt, worker_script, leg)
                    write_json(leg / "runner.json", result)
                if process.poll() is not None:
                    break
                if time.monotonic() - started > args.timeout:
                    result["timeout_cleanup"] = tree.terminate(leg, "cold-timeout")
                    raise ValidationFailure("COLD_LEG_TIMEOUT")
                time.sleep(0.1)
            result["exit_code"] = process.wait(timeout=5)
        receipt = read_receipt(leg / "worker.json")
        if receipt is None:
            raise ValidationFailure("WORKER_RECEIPT_MISSING")
        result["worker_identity"] = tree.claim(receipt, worker_script, leg)
        primitive = read_receipt(leg / "primitives.json")
        result["worker_status"] = receipt.get("status")
        result["primitive_status"] = (primitive or {}).get("status")
        result["loaded_miopen"] = [row for row in receipt.get("loaded_rocm_dlls", {}).get("modules", [])
                                   if row["path"].replace("\\", "/").split("/")[-1].lower() == "miopen.dll"]
        raw = "\n".join((leg / name).read_bytes().decode("utf-8", errors="replace")
                         for name in ("stdout.raw", "stderr.raw"))
        result["rtc_evidence"] = rtc_evidence(raw)
        modules = result["loaded_miopen"]
        expected_dll = len(modules) == 1 and modules[0].get("sha256") == args.expected_miopen_sha256
        result["gates"] = {"fresh_empty_caches": all(not rows for rows in before.values()),
                           "worker_pass": result["exit_code"] == 0 and receipt.get("status") == "PASS",
                           "stock_primitives_pass": (primitive or {}).get("status") == "PASS",
                           "expected_loaded_miopen": expected_dll,
                           "bn_forward_rtc": result["rtc_evidence"]["bn_forward_compile"],
                           "bn_backward_rtc": result["rtc_evidence"]["bn_backward_compile"]}
        gates = result["gates"]
        if not all(gates[k] for k in ("fresh_empty_caches", "worker_pass", "stock_primitives_pass",
                                       "expected_loaded_miopen")):
            raise ValidationFailure("COLD_LEG_EXECUTION_OR_IDENTITY_GATE_FAILED")
        result["status"] = "PASS" if all(gates.values()) else "INCONCLUSIVE"
    except Exception as error:
        result.update(status="FAIL", error=repr(error), traceback=traceback.format_exc())
        if tree is not None and tree.survivors():
            result["failure_cleanup"] = tree.terminate(leg, "cold-failure")
    finally:
        if tree is not None:
            result["process_exit"] = finish_owned_tree(tree, leg, grace=1)
            if result["process_exit"]["survivors_before_cleanup"]:
                result.update(status="FAIL", orphan_error="KNOWN_OWNED_PROCESSES_SURVIVED")
        result["caches_after"] = {name: file_manifest(paths[name]) for name in CACHE_NAMES}
        result["raw_logs"] = [{"path": name, "bytes": (leg / name).stat().st_size,
                               "sha256": sha256(leg / name)}
                              for name in ("stdout.raw", "stderr.raw") if (leg / name).exists()]
        result.update(end_utc=utc(), duration_s=time.monotonic() - started)
        write_json(leg / "runner.json", result)
    return result


def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("--out-dir", required=True)
    p.add_argument("--device", type=int, default=0)
    p.add_argument("--timeout", type=int, default=180)
    p.add_argument("--expected-miopen-sha256", default=EXPECTED_MIOPEN)
    args = p.parse_args()
    if not 30 <= args.timeout <= 180:
        p.error("timeout must be 30..180 seconds per leg")
    if not re.fullmatch(r"[0-9a-f]{64}", args.expected_miopen_sha256):
        p.error("expected MIOpen SHA256 must be 64 lowercase hexadecimal digits")
    require_venv()
    if sys.platform != "win32":
        p.error("this runner requires native Windows")
    out = Path(args.out_dir).resolve()
    out.mkdir(parents=True, exist_ok=False)
    package = Path(__file__).resolve().parent
    manifest = json.loads((package / "bundle-manifest.json").read_text(encoding="utf-8"))
    for row in manifest["files"]:
        if sha256(package / row["path"]) != row["sha256"]:
            raise ValidationFailure("BUNDLE_HASH_MISMATCH: " + row["path"])
    result = {"schema": "miopen-two-cold-legs-v1", "status": "RUNNING", "start_utc": utc(),
              "argv": sys.argv, "executable": sys.executable, "package_manifest": manifest,
              "negative_control": "CONTROL_UNAVAILABLE: no qualified complete pre-fix venv in this task",
              "legs": []}
    write_json(out / "summary.json", result)
    try:
        for name in ("cold-a", "cold-b"):
            leg = run_leg(args, out / name)
            result["legs"].append(leg)
            write_json(out / "summary.json", result)
            if leg["status"] == "FAIL":
                raise ValidationFailure("COLD_LEG_FAILED: " + name)
        identities = [(leg["worker_identity"]["pid"], leg["worker_identity"]["create_time"])
                      for leg in result["legs"]]
        cache_paths = [value for leg in result["legs"] for value in leg["cache_paths"].values()]
        if len(set(identities)) != 2 or len(set(cache_paths)) != 2 * len(CACHE_NAMES):
            raise ValidationFailure("LEGS_NOT_INDEPENDENT")
        result["status"] = "PASS" if all(leg["status"] == "PASS" for leg in result["legs"]) else "INCONCLUSIVE"
    except Exception as error:
        result.update(status="FAIL", error=repr(error), traceback=traceback.format_exc())
    finally:
        result["end_utc"] = utc()
        write_json(out / "summary.json", result)
        print(json.dumps({"status": result["status"], "out_dir": str(out)}), flush=True)
    return 0 if result["status"] == "PASS" else 2 if result["status"] == "INCONCLUSIVE" else 1


if __name__ == "__main__":
    raise SystemExit(main())
