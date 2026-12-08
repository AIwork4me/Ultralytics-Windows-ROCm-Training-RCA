"""Independently check a gfx1201 official-nightly lock before installation."""
from __future__ import annotations
import argparse
import hashlib
import json
from pathlib import Path
import re
from urllib.parse import unquote, urlparse

REQUIRED = {"torch", "torchvision", "rocm", "rocm-sdk-core", "rocm-sdk-libraries",
            "rocm-sdk-device-gfx1201", "amd-torch-device-gfx1201",
            "amd-torchvision-device-gfx1201", "ultralytics"}


def validate(lock, verify_files=False):
    errors, names, families = [], set(), set()
    if lock.get("channel") != "nightly" or lock.get("gfx_target") != "gfx1201":
        errors.append("lock target/channel mismatch")
    if lock.get("python_tag") != "cp312":
        errors.append("expected cp312 lock")
    for p in lock.get("packages", []):
        name = p.get("name", "").lower().replace("_", "-")
        if not name or name in names:
            errors.append("empty/duplicate package: " + name)
        names.add(name)
        version = unquote(p.get("version", ""))
        url = urlparse(p.get("url", ""))
        native = name != "rocm-bootstrap" and name.startswith(("torch", "rocm", "amd-torch"))
        if native and (url.scheme != "https" or url.hostname != "nightly.repo.amd.com"
                       or not url.path.startswith("/rocm/")):
            errors.append("native package is not official nightly: " + name)
        if name in {"torch", "torchvision"} and "+rocm" not in version:
            errors.append("non-ROCm framework: " + name)
        match = re.search(r"rocm(\d+)", version)
        if native:
            family = match.group(1) if match else version.split(".")[0] if name.startswith("rocm") else None
            if family:
                families.add(family)
        if not re.fullmatch(r"[0-9a-fA-F]{64}", p.get("sha256", "")):
            errors.append("invalid digest: " + name)
        filename = unquote(p.get("wheel_filename", ""))
        if filename.endswith(".whl") and not filename.endswith(("win_amd64.whl", "any.whl")):
            errors.append("non-Windows artifact: " + name)
        if verify_files:
            path = Path(p.get("local_path", ""))
            if not path.is_file():
                errors.append("missing artifact: " + name)
            else:
                h = hashlib.sha256()
                with path.open("rb") as f:
                    for b in iter(lambda: f.read(1 << 20), b""):
                        h.update(b)
                if h.hexdigest() != p.get("sha256", "").lower():
                    errors.append("artifact digest mismatch: " + name)
    errors.extend("missing required package: " + n for n in sorted(REQUIRED - names))
    if families != {"10"}:
        errors.append("unexpected/mixed ROCm families: " + repr(sorted(families)))
    # Stored summaries are advisory. A nested {ok: false} must never be truthy PASS.
    for key, value in lock.get("rules_checked", {}).items():
        okay = value.get("ok") if isinstance(value, dict) else value
        if okay is not True:
            errors.append("producer rule failed or malformed: " + key)
    return {"status": "PASS" if not errors else "FAIL", "package_count": len(names),
            "verified_local_files": verify_files, "errors": errors}


def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("lock")
    p.add_argument("--verify-files", action="store_true")
    p.add_argument("--out", required=True)
    a = p.parse_args()
    result = validate(json.loads(Path(a.lock).read_text(encoding="utf-8-sig")), a.verify_files)
    Path(a.out).write_text(json.dumps(result, indent=2) + "\n", encoding="utf-8")
    print(json.dumps(result))
    return 0 if result["status"] == "PASS" else 2


if __name__ == "__main__":
    raise SystemExit(main())
