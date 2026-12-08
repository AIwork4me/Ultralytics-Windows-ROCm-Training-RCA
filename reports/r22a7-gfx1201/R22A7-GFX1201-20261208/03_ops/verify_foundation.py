"""Offline cross-check of the archived package, MIOpen and primitive records."""

import argparse
import base64
import csv
import gzip
import hashlib
import json
import math
import re
from pathlib import Path, PureWindowsPath

ROOT = Path(__file__).resolve().parents[1]
PACKAGES = ROOT / "01_packages"
G1 = ROOT / "02_g1"
OPS = ROOT / "03_ops"
LOCK_SHA = "12030c2c69e0c1e9b43de5f517ebc27994cdad38971ee6ebb83a6fc8c9088c6e"
FIX = "f0a5d2664cf3334161f7b82c02dfcd2213988a8a"


def read(path):
    return json.loads(path.read_text(encoding="utf-8-sig"))


def digest(data):
    return hashlib.sha256(data).hexdigest()


def require(condition, message):
    if not condition:
        raise ValueError(message)


def check_bytes(data, size, sha, label):
    require(len(data) == int(size) and digest(data) == sha, f"Byte identity differs for {label}")


def check_sources():
    for group in (PACKAGES, G1, OPS):
        with (group / "sources.tsv").open(encoding="utf-8", newline="") as stream:
            for row in csv.DictReader(stream, delimiter="\t"):
                name = group / row["published"]
                data = name.read_bytes()
                check_bytes(data, row["published_bytes"], row["published_sha256"], name)
                if row["transformation"] in ("verbatim", "gzip-lossless"):
                    original = gzip.decompress(data) if row["transformation"] == "gzip-lossless" else data
                    check_bytes(
                        original, row["original_bytes"], row["original_sha256"], row["source_locator"]
                    )


def package_identity():
    lock_path = PACKAGES / "lock-gfx1201-nightly.json"
    require(digest(lock_path.read_bytes()) == LOCK_SHA, "Wrong training package lock")
    lock = read(lock_path)
    require(
        (lock["channel"], lock["gfx_target"], lock["python_tag"]) == ("nightly", "gfx1201", "cp312"),
        "Wrong lock target",
    )
    packages = lock["packages"]

    def normalize(name):
        return re.sub(r"[-_.]+", "-", name).lower()

    entries = {normalize(p["name"]): p for p in packages}
    require(len(entries) == len(packages) == 47, "Incomplete package resolution")
    audit = read(PACKAGES / "training-install-001/lock-audit-files.json")
    require(
        audit == {"status": "PASS", "package_count": 47, "verified_local_files": True, "errors": []},
        "Wheel cache was not verified",
    )
    install = read(PACKAGES / "clean-train-install-001/installation.json")
    verified = {normalize(p["name"]): p for p in install["verified_artifacts"]}
    versions = {normalize(n): v for n, v in install["installed_versions"].items()}
    require(
        install["lock_sha256"] == LOCK_SHA and all(step["exit_code"] == 0 for step in install["commands"]),
        "Cold venv installation failed",
    )
    for name, package in entries.items():
        require(
            package["sha256"] == verified[name]["sha256"] and package["version"] == versions[name],
            f"Cold venv differs for {name}",
        )
    require(
        (PACKAGES / "clean-train-install-001/pip-check.stdout.raw").read_bytes().strip()
        == b"No broken requirements found.",
        "Cold venv pip check",
    )
    require(entries["ultralytics"]["version"] == "8.4.214", "Wrong Ultralytics")
    for job in ("resolve-002", "training-install-001"):
        check_job(PACKAGES / job, 0)
    return entries


def check_job(directory, expected_exit):
    state = read(directory / "state.json")
    require(state["status"] == "EXITED" and state["exit_code"] == expected_exit, str(directory))
    for name, entry in state["streams"].items():
        check_bytes((directory / name).read_bytes(), entry["bytes"], entry["sha256"], directory / name)


def source_chain(packages, sdk_record_path):
    parent = read(G1 / "source/parent-wheel-audit.json")
    (wheel,) = parent["audits"]
    for ours, theirs in [("sha256", "wheel_sha256"), ("size_bytes", "wheel_bytes"), ("url", "wheel_url")]:
        require(
            packages["rocm-sdk-libraries"][ours] == wheel[theirs], "Parent examined a different SDK wheel"
        )
    dll = wheel["miopen_dll"]
    receipt = {r["package"]: r for r in read(sdk_record_path)}
    manifest_path = G1 / "source/installed-therock-manifest.json"
    manifest = read(manifest_path)
    for pkg, member, sha, size in [
        ("rocm-sdk-libraries", dll["member"], dll["sha256"], dll["bytes"]),
        (
            "rocm-sdk-core",
            "_rocm_sdk_core/share/therock/therock_manifest.json",
            digest(manifest_path.read_bytes()),
            manifest_path.stat().st_size,
        ),
    ]:
        row = receipt[pkg]
        record_hash = base64.urlsafe_b64encode(bytes.fromhex(sha)).decode().rstrip("=")
        require(row["record_hash"] == f"<FileHash mode: sha256 value: {record_hash}>", f"{pkg} RECORD hash")
        require(
            row["sha256"] == sha
            and row["record_size"] == row["bytes"] == size
            and row["relative_file"] == member,
            f"{pkg} installed member",
        )
    (pin,) = [s for s in manifest["submodules"] if s["submodule_name"] == "rocm-libraries"]
    require(
        manifest["rocm_package_version"] == packages["rocm-sdk-core"]["version"], "TheRock package version"
    )
    require(pin["pin_sha"].startswith(dll["build_commit"]) and not pin["patches"], "Build pin differs")
    require(
        parent["merged_fix_commit"] == FIX
        and wheel["ancestry"]["status"] == "ahead"
        and wheel["ancestry"]["behind_by"] == 0,
        "Upstream ancestry",
    )
    require(
        f"{pin['pin_sha']} merge-base --is-ancestor returned 0"
        in (G1 / "source/miopen-ancestry.log").read_text(encoding="utf-8"),
        "Historical git ancestry",
    )
    return dll, pin["pin_sha"]


def check_device_and_dll(item, dll):
    prop = item["devices"][item["selected_ordinal"]]
    require(prop["gcn_arch_name"] == "gfx1201" and "9070 XT" in prop["name"], "Wrong physical device")
    mods = item["loaded_rocm_dlls"]
    require(mods["status"] == "OBSERVED_IN_PROCESS", "Missing in-process observation")
    (module,) = [r for r in mods["modules"] if PureWindowsPath(r["path"]).name.lower() == "miopen.dll"]
    require(
        (module["sha256"], module["bytes"]) == (dll["sha256"], dll["bytes"]),
        "Wrong MIOpen in the GPU process",
    )


def check_primitives(dll):
    first = OPS / "primitives-001"
    second = OPS / "primitives-002"
    check_job(first, 1)
    check_job(second, 0)
    require(
        "unspecified launch failure" in read(first / "primitives.json")["error"],
        "First failure not preserved",
    )
    result = read(second / "primitives.json")
    require(result["status"] == "PASS", "Primitive status")
    check_device_and_dll(result, dll)
    checks = result["checks"]
    for kind in ("torch.float32_gemm", "torch.float16_gemm"):
        r = checks[kind]
        require(r["allclose"] and r["finite"] and math.isfinite(r["max_abs"]), kind)
    require(checks["conv_bn_fp32_backward_parity"]["allclose"], "FP32 gradient parity")
    amp = checks["conv_bn_amp"]
    require(amp["activation_dtype_calls"] == {"torch.float16": 12}, "Primitive activation types")
    for name, n_steps in [("conv_bn_fp32", 1), ("conv_bn_amp", 12)]:
        leg = checks[name]
        require(leg["effective_updates"] == len(leg["events"]) == n_steps, name)
        for step in leg["events"]:
            require(
                step["effective_update"]
                and step["grads_finite"]
                and math.isfinite(step["loss"])
                and math.isfinite(step["max_parameter_delta"])
                and step["max_parameter_delta"] > 0,
                name,
            )
    require(checks["torchvision_nms"] == {"device": "cuda:0", "indices": [0, 2]}, "NMS result")


def check_cold(dll):
    root = G1 / "miopen-cold-v1-001"
    capture = read(root / "summary.json")
    require(capture["status"] == "PASS" and len(capture["legs"]) == 2, "Two cold cache runs")
    for file in capture["package_manifest"]["files"]:
        check_bytes(
            (G1 / "cold-tools" / file["path"]).read_bytes(), file["bytes"], file["sha256"], file["path"]
        )
    cache_dirs = set()
    workers = set()
    counts = []
    for side, leg in zip(("cold-a", "cold-b"), capture["legs"]):
        work = read(root / side / "worker.json")
        check_device_and_dll(work, dll)
        check_device_and_dll(read(root / side / "primitives.json"), dll)
        require(leg["exit_code"] == 0 and leg["status"] == work["status"] == "PASS", side)
        require(
            work["pid"] == leg["worker_identity"]["pid"] and work["pid"] not in workers,
            "Cold workers must be distinct",
        )
        workers.add(work["pid"])
        env = work["isolation_environment"]
        require(
            env["INCLUDE"] == "" and env["VCToolsInstallDir"].endswith("\\fakevc"), "Host header environment"
        )
        require(
            all(
                not env.get(k)
                for k in (
                    "CPATH",
                    "CPLUS_INCLUDE_PATH",
                    "C_INCLUDE_PATH",
                    "HIPRTC_COMPILE_OPTIONS_APPEND",
                    "HIPRTC_COMPILE_OPTIONS_PREPEND",
                )
            ),
            "Unexpected include override",
        )
        require(
            work["miopen_enabled"]
            and work["historical_bn"]["output_finite"]
            and work["historical_bn"]["weight_gradient_finite"]
            and work["historical_bn"]["bias_gradient_finite"],
            "BatchNorm values",
        )
        require(
            len(leg["caches_before"]) == 4 and not any(leg["caches_before"].values()), "Cold cache not empty"
        )
        dirs = set(leg["cache_paths"].values())
        require(len(dirs) == 4 and not cache_dirs.intersection(dirs), "Overlapping cold cache paths")
        cache_dirs.update(dirs)
        require(
            not leg["process_exit"]["survivors_after_cleanup"] and all(leg["gates"].values()),
            "Cold leg gates",
        )
        streams = []
        for file in leg["raw_logs"]:
            path = root / side / file["path"]
            data = (
                path.read_bytes()
                if path.is_file()
                else gzip.decompress(path.with_suffix(".raw.gz").read_bytes())
            )
            check_bytes(data, file["bytes"], file["sha256"], path)
            streams.append(data)
        lines = b"\n".join(streams).decode("utf-8", errors="replace").splitlines()
        rtc = leg["rtc_evidence"]
        calls = rtc["successful_bn_call_lines"]
        require(
            len(calls) == rtc["successful_bn_compile_calls"] and len(calls) > 0,
            "Missing recorded compile calls",
        )
        for call in calls:
            require(
                lines[call["combined_log_line"] - 1] == call["text"]
                and "Ok 'hiprtcCompileProgram" in call["text"],
                "HIPRTC raw log",
            )
        require(
            all(any(sign in c["text"] for c in calls) for sign in ("BatchNormFwd", "BatchNormBwd")),
            "Missing BN compile direction",
        )
        counts.append(len(calls))
    check_job(root / "supervisor", 0)
    return counts


def check_negative():
    root = G1 / "prefx-bn-control-001"
    result = read(root / "control.json")
    for key, path in [
        ("complete_lock_sha256", "stable102-complete-lock.json"),
        ("install_receipt_sha256", "installation.json"),
        ("source_audit_sha256", "source-audit.json"),
    ]:
        require(digest((root / "inputs" / path).read_bytes()) == result["preflight"][key], key)
    for file in result["raw_logs"]:
        check_bytes((root / "child" / file["path"]).read_bytes(), file["bytes"], file["sha256"], file["path"])
    require(
        result["timed_out"] and result["classification"]["status"] == "INCONCLUSIVE",
        "Expected negative-control timeout",
    )
    require(
        result["exit_code"] == 1 and read(root / "supervisor/state.json")["exit_code"] == 2,
        "Negative exit codes",
    )
    require(
        not result["rtc_evidence"]["missing_type_traits"]
        and not result["process_exit"]["survivors_after_cleanup"],
        "Negative-control evidence",
    )


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--sdk-record", type=Path, default=ROOT / "00_preflight/current/sdk-record.json")
    args = parser.parse_args()
    check_sources()
    packages = package_identity()
    dll, pin = source_chain(packages, args.sdk_record)
    check_primitives(dll)
    calls = check_cold(dll)
    check_negative()
    print(
        json.dumps(
            {
                "packages": len(packages),
                "loaded_miopen_sha256": dll["sha256"],
                "rocm_libraries_pin": pin,
                "primitive_attempt_exit_codes": [1, 0],
                "cold_bn_compile_calls": calls,
                "prefx_attempt": "INCONCLUSIVE",
                "causal_negative": "CONTROL_UNAVAILABLE",
            },
            indent=2,
        )
    )


if __name__ == "__main__":
    main()
