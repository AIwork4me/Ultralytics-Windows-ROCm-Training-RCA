"""Strict native Windows gfx1201 GPU/AMP smoke; run only with the target venv."""
from __future__ import annotations

import argparse
import copy
import json
from pathlib import Path
import time
import traceback

from common import ValidationFailure, environment, loaded_rocm_dlls, select_device, utc, write_json


def require(condition, reason):
    if not condition:
        raise ValidationFailure(reason)


def run(args):
    import torch
    import torchvision
    ordinal, devices = select_device(torch, args.device)
    device = torch.device("cuda", ordinal)
    result = {"schema": "rdna4-primitives-v1", "status": "RUNNING", "start_utc": utc(), "environment": environment(torch), "selected_ordinal": ordinal, "devices": devices, "checks": {}}
    write_json(args.out, result)
    checks = result["checks"]
    try:
        torch.manual_seed(7731)
        a = torch.randn(128, 128)
        b = torch.randn(128, 128)
        ref = a @ b
        for dtype in (torch.float32, torch.float16):
            got = (a.to(device=device, dtype=dtype) @ b.to(device=device, dtype=dtype)).float().cpu()
            abs_error = float((got - ref).abs().max())
            okay = bool(torch.allclose(got, ref, atol=0.04 if dtype == torch.float16 else 0.002, rtol=0.02 if dtype == torch.float16 else 0.0005))
            checks[str(dtype) + "_gemm"] = {"allclose": okay, "finite": bool(got.isfinite().all()), "max_abs": abs_error, "shape": [128, 128]}
            require(okay, str(dtype) + "_GEMM_PARITY_FAIL")

        base = torch.nn.Sequential(torch.nn.Conv2d(3, 16, 3, padding=1), torch.nn.BatchNorm2d(16), torch.nn.SiLU(), torch.nn.AdaptiveAvgPool2d(1), torch.nn.Flatten(), torch.nn.Linear(16, 5))
        x = torch.randn(4, 3, 32, 32)
        y = torch.tensor([0, 1, 2, 3])
        cpu = copy.deepcopy(base).train()
        cpu_loss = torch.nn.functional.cross_entropy(cpu(x), y)
        cpu_loss.backward()
        for use_amp in (False, True):
            model = copy.deepcopy(base).to(device).train()
            optimizer = torch.optim.AdamW(model.parameters(), lr=0.001)
            scaler = torch.amp.GradScaler("cuda", enabled=use_amp)
            events = []
            dtypes = {}
            def hook(module, inputs, output):
                key = str(output.dtype)
                dtypes[key] = dtypes.get(key, 0) + 1
            handle = model[0].register_forward_hook(hook)
            try:
                for step in range(args.amp_steps if use_amp else 1):
                    optimizer.zero_grad(set_to_none=True)
                    before = [p.detach().clone() for p in model.parameters()]
                    scale_before = scaler.get_scale()
                    with torch.autocast("cuda", dtype=torch.float16, enabled=use_amp):
                        outputs = model(x.to(device))
                        loss = torch.nn.functional.cross_entropy(outputs, y.to(device))
                    require(bool(loss.isfinite()), "LOSS_NOT_FINITE")
                    scaler.scale(loss).backward()
                    scaler.unscale_(optimizer)
                    grad_flags = [g.grad.detach().isfinite().all() for g in model.parameters() if g.grad is not None]
                    grads_finite = bool(torch.stack(grad_flags).all())
                    found = scaler._found_inf_per_device(optimizer) if scaler.is_enabled() else {}
                    found_inf = sum(float(v.item()) for v in found.values())
                    if step == 0 and not use_amp:
                        gpu_grads = [p.grad.detach().cpu() for p in model.parameters()]
                        cpu_grads = [p.grad.detach() for p in cpu.parameters()]
                        parity = all(torch.allclose(g, r, atol=0.002, rtol=0.002) for g, r in zip(gpu_grads, cpu_grads))
                        require(parity, "CONV_BN_BACKWARD_CPU_PARITY_FAIL")
                        checks["conv_bn_fp32_backward_parity"] = {"allclose": parity, "atol": 0.002, "rtol": 0.002}
                    scaler.step(optimizer)
                    scaler.update()
                    torch.cuda.synchronize(device)
                    delta = max(float((p.detach() - old).abs().max()) for p, old in zip(model.parameters(), before))
                    event = {"step": step, "loss": float(loss.detach()), "grads_finite": grads_finite, "found_inf": found_inf, "scale_before": scale_before, "scale_after": scaler.get_scale(), "max_parameter_delta": delta, "effective_update": grads_finite and found_inf == 0 and delta > 0}
                    events.append(event)
                    require(found_inf == 0 or (delta == 0 and scaler.get_scale() < scale_before), "INF_SKIP_BACKOFF_CONTRACT_FAIL")
                    require(all(bool(p.detach().isfinite().all()) for p in model.parameters()), "PARAMETERS_NOT_FINITE")
            finally:
                handle.remove()
            checks["conv_bn_amp" if use_amp else "conv_bn_fp32"] = {"events": events, "activation_dtype_calls": dtypes, "effective_updates": sum(e["effective_update"] for e in events)}
            require(any(e["effective_update"] for e in events), "NO_EFFECTIVE_OPTIMIZER_UPDATE")
            if use_amp:
                require(dtypes.get("torch.float16", 0) > 0, "NO_FP16_ACTIVATION")

        boxes = torch.tensor([[0, 0, 10, 10], [1, 1, 9, 9], [20, 20, 30, 30]], dtype=torch.float32, device=device)
        scores = torch.tensor([0.9, 0.8, 0.7], device=device)
        keep = torchvision.ops.nms(boxes, scores, 0.5)
        require(keep.device.type == "cuda" and keep.tolist() == [0, 2], "TORCHVISION_GPU_NMS_FAIL")
        checks["torchvision_nms"] = {"device": str(keep.device), "indices": keep.tolist()}
        result["status"] = "PASS"
    except Exception as e:
        result["status"] = "FAIL"
        result["error"] = repr(e)
        result["traceback"] = traceback.format_exc()
        raise
    finally:
        result["loaded_rocm_dlls"] = loaded_rocm_dlls()
        result["end_utc"] = utc()
        write_json(args.out, result)
        print(json.dumps({"status": result["status"], "out": str(Path(args.out).resolve())}), flush=True)
    return 0


def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("--device", type=int, default=None, help="Default: uniquely select RX 9070 XT / gfx1201")
    p.add_argument("--out", required=True)
    p.add_argument("--amp-steps", type=int, default=12)
    args = p.parse_args()
    if args.amp_steps < 2:
        p.error("--amp-steps must be >=2")
    if Path(args.out).exists():
        p.error("refusing to overwrite an existing attempt")
    try:
        return run(args)
    except Exception as e:
        if not Path(args.out).exists():
            write_json(args.out, {"schema": "rdna4-primitives-v1", "status": "FAIL", "error": repr(e), "traceback": traceback.format_exc(), "utc": utc()})
        traceback.print_exc()
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
