"""Reopen each official input in its native case directory and pin the actual checkpoint."""
import gc
import hashlib
import json
import os
import sys
from pathlib import Path

STAGE = Path(__file__).resolve().parent
ROOT = STAGE.parent
PILOT = Path(r"C:\wr1202\runs\mainline-training-native-20261204-004")


def sha(path):
    with path.open("rb") as f:
        return hashlib.file_digest(f, "sha256").hexdigest()


def main(which):
    pack = ROOT if which == "matrix" else PILOT
    os.environ.update(YOLO_CONFIG_DIR=str(pack / "settings"), YOLO_AUTOINSTALL="false", YOLO_OFFLINE="true", PYTHONNOUSERSITE="1")
    from ultralytics import YOLO
    import ultralytics
    from ultralytics.utils.downloads import attempt_download_asset

    plan = json.loads((STAGE / "plan.json").read_text("utf-8"))
    rows = []
    for file in sorted((pack / "cases").glob("*/*/config.json")):
        cfg = json.loads(file.read_text("utf-8"))
        os.chdir(file.parent)
        case = cfg["case"]
        expected = plan["weights"][case["id"]]
        weight = case["model"]
        shadow = Path(weight).is_file()
        path = Path(attempt_download_asset(weight)).resolve()
        actual = sha(path)
        if actual != expected["sha256"] or path.stat().st_size != expected["bytes"]:
            raise ValueError(f"Input mismatch for {case['id']}")
        model = YOLO(weight)
        if Path(model.ckpt_path).resolve() != path or model.task != case["task"]:
            raise ValueError(f"YOLO did not load the resolved input for {case['id']}")
        retained = {}
        child = file.parent / "child_result.json"
        if child.exists():
            for role, ckpt in json.loads(child.read_text("utf-8")).get("checkpoints", {}).items():
                trained = Path(ckpt["path"])
                observed = {"path": str(trained), "exists": trained.is_file()}
                if observed["exists"]:
                    observed.update(bytes=trained.stat().st_size, sha256=sha(trained))
                observed["matches_receipt"] = observed.get("bytes") == ckpt["bytes"] and observed.get("sha256") == ckpt["sha256"]
                retained[role] = observed
        rows.append({"model":case["id"], "retained_training_weights":retained, "attempt": file.parent.name, "config_sha256":sha(file), "case_cwd":str(file.parent),
                     "model_name":weight, "case_local_name_exists":shadow, "loaded_ckpt_path":str(path).replace(str(Path.home()), "%USERPROFILE%"),
                     "bytes":path.stat().st_size, "sha256":actual, "release_url":expected["url"]})
        del model
        gc.collect()
    output = ROOT / f"input-reload-{which}.json"
    if output.exists():
        raise FileExistsError(output)
    output.write_text(json.dumps({"scope":"Input identity replay from each captured case cwd using its settings; constructor only",
                                 "profile_path_format":"%USERPROFILE% is substituted at collection", "python":sys.executable,
                                 "ultralytics":ultralytics.__version__,"rows":rows},indent=2)+"\n", encoding="utf-8")


if __name__ == "__main__":
    main(sys.argv[1])
