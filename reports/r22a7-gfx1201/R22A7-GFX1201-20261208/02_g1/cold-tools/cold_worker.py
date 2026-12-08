"""Fresh-process historical BN and unchanged full GPU primitives; no DLL injection."""
from __future__ import annotations

import argparse
import json
import os
from pathlib import Path
import sys
import traceback

sys.path.insert(0, str(Path(__file__).resolve().parent))
from common import (ValidationFailure, environment, loaded_rocm_dlls,
                    own_process_identity, select_device, utc, write_json)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--out-dir", required=True)
    parser.add_argument("--device", type=int, default=0)
    args = parser.parse_args()
    out = Path(args.out_dir).resolve()
    receipt_path = out / "worker.json"
    if receipt_path.exists():
        parser.error("refusing to overwrite worker receipt")
    result = {"schema": "miopen-cold-worker-v1", "status": "RUNNING",
              "start_utc": utc(), **own_process_identity(), "argv": sys.argv,
              "executable": sys.executable, "prefix": sys.prefix,
              "base_prefix": sys.base_prefix,
              "isolation_environment": {
                  key: os.environ.get(key) for key in (
                      "USERPROFILE", "APPDATA", "LOCALAPPDATA", "TEMP", "TMP",
                      "VCToolsInstallDir", "INCLUDE", "CPATH", "CPLUS_INCLUDE_PATH",
                      "C_INCLUDE_PATH", "CL", "_CL_", "HIPRTC_COMPILE_OPTIONS_APPEND",
                      "HIPRTC_COMPILE_OPTIONS_PREPEND", "AMD_COMGR_CACHE_DIR", "AMD_COMGR_CACHE",
                      "MIOPEN_CUSTOM_CACHE_DIR", "MIOPEN_USER_DB_PATH",
                      "MIOPEN_SYSTEM_DB_PATH", "PYTORCH_HIP_ALLOC_CONF", "LLVM_PATH")}}
    write_json(receipt_path, result)
    try:
        import torch
        import gpu_primitives
        ordinal, devices = select_device(torch, args.device)
        result.update(environment=environment(torch), selected_ordinal=ordinal,
                      devices=devices, miopen_enabled=torch.backends.cudnn.enabled)
        if not torch.backends.cudnn.enabled:
            raise ValidationFailure("MIOPEN_BACKEND_DISABLED")
        write_json(receipt_path, result)
        # The colleague's historical reproducer, using normal PyTorch dispatch.
        torch.manual_seed(0)
        device = torch.device("cuda", ordinal)
        model = torch.nn.BatchNorm2d(100).to(device).train()
        x = torch.randn(20, 100, 35, 45, device=device)
        y = model(x)
        loss = (y * y).mean()
        loss.backward()
        torch.cuda.synchronize(device)
        bn = {"shape": list(x.shape), "input_device": str(x.device),
              "output_device": str(y.device), "output_dtype": str(y.dtype),
              "loss": float(loss.detach()), "output_finite": bool(y.isfinite().all()),
              "weight_gradient_finite": bool(model.weight.grad.isfinite().all()),
              "bias_gradient_finite": bool(model.bias.grad.isfinite().all())}
        result["historical_bn"] = bn
        if not all(bn[key] for key in (
                "output_finite", "weight_gradient_finite", "bias_gradient_finite")):
            raise ValidationFailure("HISTORICAL_BN_NONFINITE")
        write_json(receipt_path, result)
        # Preserve the frozen v3 primitive implementation and its full 12-step AMP check.
        primitive_args = argparse.Namespace(device=args.device,
                                            out=str(out / "primitives.json"), amp_steps=12)
        rc = gpu_primitives.run(primitive_args)
        if rc != 0:
            raise ValidationFailure("PRIMITIVES_NONZERO_RETURN")
        result["status"] = "PASS"
    except Exception as error:
        result.update(status="FAIL", error=repr(error), traceback=traceback.format_exc())
        traceback.print_exc()
    finally:
        # Observe already-loaded modules. Never call LoadLibrary/CDLL for MIOpen identity.
        result["loaded_rocm_dlls"] = loaded_rocm_dlls()
        result["end_utc"] = utc()
        write_json(receipt_path, result)
        print(json.dumps({"worker_status": result["status"], "receipt": str(receipt_path)}), flush=True)
    return 0 if result["status"] == "PASS" else 1


if __name__ == "__main__":
    raise SystemExit(main())
