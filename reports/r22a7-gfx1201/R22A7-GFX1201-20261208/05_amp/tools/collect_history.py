"""Rebuild the three historical attachments from the original WSL project archive."""
import argparse
import hashlib
import json
from pathlib import Path
import re
import zipfile

DATA = Path("outputs/rdna4-execution-20261127")
SNAP = DATA / "snapshot-009-compact"
EVIDENCE = SNAP / "evidence"
HARNESS = DATA / "training-harness"
REVIEW = HARNESS / "resume-review"
DEPTH = HARNESS / "depth-official-finetune-v1/coordinator-v3/combined"
RESUMES = DATA / "latest-training-specials-complete-001/evidence/remaining-resume-matrix-001"
RANGES = DATA / "official-depth-ranges-complete-001"
RECIPE = DATA / "official-depth-complete-001"
RUNNERS = ["amp_observer.py", "common.py", "process_ownership.py", "supervise_case.py", "supervisor_runtime.py", "train_case.py"]
PACK = Path(__file__).resolve().parents[2]


def digest(data):
    return hashlib.sha256(data).hexdigest()


def write_json(path, value):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(value, ensure_ascii=False, indent=2, allow_nan=False) + "\n", encoding="utf-8")


def mask_paths(raw, workspace):
    # Preserve original newlines, byte order and JSON escape characters.
    encoding = "utf-16-le" if b"\x00" in raw[:100] else "utf-8"
    value = raw.decode(encoding, errors="surrogateescape")
    value = value.replace(str(workspace), "<WSL_PROJECT>")
    value = re.sub(r"/home/[^/\s]+/work_with_agents/ultralytics_windows(?=/|\s|\"|$)", "<WSL_PROJECT>", value)
    value = re.sub(r"(?i)(\b[A-Z]:[/\\]+Users[/\\]+)[A-Za-z0-9._-]+", r"\g<1>REDACTED", value)
    return value.encode(encoding, errors="surrogateescape")


def receipt_files(workspace, folder):
    extensions = {".json", ".jsonl", ".yaml", ".csv", ".raw", ".log"}
    return {p.relative_to(workspace) for p in (workspace / folder).rglob("*")
            if p.is_file() and p.suffix in extensions and "yolo-config" not in p.parts}


def publish(workspace, section, files, tools):
    destination = PACK / section
    destination.mkdir(parents=True, exist_ok=True)
    index = {}
    with zipfile.ZipFile(destination / "receipts.zip", "w") as archive:
        for source in sorted(files):
            raw = (workspace / source).read_bytes()
            artifact = mask_paths(raw, workspace)
            meta = zipfile.ZipInfo(source.as_posix(), (2026, 12, 8, 0, 0, 0))
            meta.external_attr = 0o100644 << 16
            archive.writestr(meta, artifact, compress_type=zipfile.ZIP_DEFLATED, compresslevel=9)
            entry = {"source_bytes": len(raw), "source_sha256": digest(raw)}
            if artifact != raw:
                entry.update(transform="MASK_PATHS", public_bytes=len(artifact), public_sha256=digest(artifact))
            index[source.as_posix()] = entry
    scripts = {}
    for public_name, source in sorted(tools.items()):
        path = destination / "tools" / public_name
        path.parent.mkdir(parents=True, exist_ok=True)
        raw = (workspace / source).read_bytes()
        if mask_paths(raw, workspace) != raw:
            raise ValueError(f"Original tool needs a separate redaction record: {source}")
        path.write_bytes(raw)
        scripts["tools/" + public_name] = {"source": source.as_posix(), "bytes": len(raw), "sha256": digest(raw)}
    write_json(destination / "archive-index.json", {
        "path_basis": "Each ZIP member is named by its original path relative to the private WSL project.",
        "transform": "MASK_PATHS substitutes the local WSL project root by <WSL_PROJECT> and the Windows user-profile component by REDACTED. All other bytes, including original hashes inside receipts, are retained. Entries without transform retain all original bytes.",
        "receipts": index, "original_tools": scripts,
    })


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("workspace", type=Path, help="WSL project archive")
    workspace = parser.parse_args().workspace.resolve()
    manifest = DATA / "amp-summary-manifest-all35-v2.json"
    audit = DATA / "amp-evidence-all35-root-audit-001/amp-summary.json"
    # The original historical summary already recorded each selected source digest.
    for model in json.loads((workspace / audit).read_bytes())["cases"]:
        for ref in model["evidence"].values():
            local = Path(ref["path"])
            if not local.is_relative_to(workspace):
                local = workspace / DATA / "snapshot-009-compact" / local.relative_to(next(p for p in local.parents if p.name == "snapshot-009-compact"))
            raw = local.read_bytes()
            if len(raw) != ref["bytes"] or digest(raw) != ref["sha256"]:
                raise ValueError(f"Historic archive differs from measured hash: {local.name}")
    cases = json.loads((workspace / manifest).read_bytes())["cases"]
    release_path = Path("outputs/windows-radeon-development-20261202/inventory/ultralytics-assets-v8.4.0.json")
    release_bytes = (workspace / release_path).read_bytes()
    release = json.loads(release_bytes)
    assets = {asset["name"]: asset for asset in release["assets"]}
    write_json(PACK / "05_amp/public-weights.json", {
        "api": release["url"], "release": release["html_url"], "source": release_path.as_posix(),
        "source_sha256": digest(release_bytes),
        "assets": {case["case_id"]: {key: assets[case["model"]][key] for key in ("id", "name", "size", "digest", "browser_download_url")}
                   for case in cases},
    })
    groups = {Path(row["case_root"]).parts[0] for row in cases}
    groups.update(["detect-pilot-001", "detect-pilot-002-independent-eval-v3-001"])
    amp_files = {manifest, audit}
    for group in groups:
        amp_files.update(receipt_files(workspace, EVIDENCE / group), [SNAP / (group + "-spec.json")])
    gen = {"rdna4_training_matrix.py": SNAP / "rdna4_training_matrix.py",
           "summarize_amp_v1.py": REVIEW / "amp-summary-v1/summarize_amp_v1.py"}
    for version in ("validation-v2", "validation-v3"):
        for name in RUNNERS:
            gen[f"{version}/{name}"] = HARNESS / version / name
    publish(workspace, "05_amp", amp_files, gen)

    resume_files = receipt_files(workspace, EVIDENCE / "detect-resume-001")
    resume_files.update(receipt_files(workspace, RESUMES), [
        SNAP / "detect-resume-001-spec.json", DATA / "detect-resume-001-audit.json",
        DATA / "remaining-resume-matrix-001-resume-matrix-recovered.json",
        REVIEW / "remaining-resume-coordinator-v1/resume-specialty-plan-v1.json",
    ])
    gen = {"audit_training_events_v1.py": REVIEW / "audit_training_events_v1.py",
           "resume_coordinator_v1.py": REVIEW / "remaining-resume-coordinator-v1/resume_coordinator_v1.py"}
    publish(workspace, "04_resume", resume_files, gen)

    depth_files = receipt_files(workspace, RECIPE / "evidence") | receipt_files(workspace, RECIPE / "jobs")
    depth_files.update(receipt_files(workspace, RANGES / "jobs"), receipt_files(workspace, RANGES / "evidence/official-depth-ranges-001-ledger"))
    for row in json.loads((workspace / DATA / "official-depth-root-range-audit-001.json").read_bytes())["rows"]:
        folder = RANGES / "evidence/official-depth-ranges-001" / row["id"]
        depth_files.update(folder / name for name in ("diagnostic.json", "raw-nn.json", "standard-postprocess.json"))
    depth_files.update([DATA / f"official-depth-root-lifecycle-audit-00{i}.json" for i in (1, 2)])
    depth_files.update([DATA / "official-depth-root-range-audit-001.json", DEPTH / "official-depth-plan.json",
                        DEPTH / "official-source/PROVENANCE.json"])
    gen = {"run_official_depth_matrix.py": DEPTH / "run_official_depth_matrix.py",
           "rdna4_serial_inference_checks.py": DATA / "snapshot-010-compact/rdna4_serial_inference_checks.py"}
    for name in [*RUNNERS, "standard_path_observer.py"]:
        gen[f"validation-v7/{name}"] = DEPTH / "validation-v7" / name
    for name in ("diagnostic_common.py", "diagnose_depth.py"):
        gen[name] = DATA / "inference-research/x-depth-rca-v1" / name
    publish(workspace, "depth-official", depth_files, gen)


if __name__ == "__main__":
    main()
