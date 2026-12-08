"""Read-only identity and evidence helpers for native Windows ROCm validation."""
from __future__ import annotations

import ctypes
import datetime as dt
import hashlib
import importlib.metadata
import json
import os
from pathlib import Path
import platform
import sys
import time


class ValidationFailure(RuntimeError):
    pass


def utc():
    return dt.datetime.now(dt.timezone.utc).isoformat()


def sha256(path):
    h = hashlib.sha256()
    with Path(path).open("rb") as f:
        for block in iter(lambda: f.read(4 * 1024 * 1024), b""):
            h.update(block)
    return h.hexdigest()


def write_json(path, value):
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_suffix(path.suffix + ".tmp")
    temporary.write_text(json.dumps(value, ensure_ascii=False, indent=2, default=str, allow_nan=False) + "\n", encoding="utf-8")
    temporary.replace(path)


def require_venv():
    if sys.prefix == sys.base_prefix:
        raise ValidationFailure("NOT_A_VENV: use the dedicated venv Scripts\\python.exe")


def own_process_identity():
    import psutil
    process = psutil.Process(os.getpid())
    return {"pid": process.pid, "ppid": process.ppid(), "process_create_time": process.create_time()}


def environment(torch):
    distributions = {}
    for name in ("torch", "torchvision", "ultralytics", "rocm", "rocm-sdk-core", "rocm-sdk-libraries", "rocm-sdk-device-gfx1201", "amd-torch-device-gfx1201", "amd-torchvision-device-gfx1201", "psutil"):
        try:
            distributions[name] = importlib.metadata.version(name)
        except importlib.metadata.PackageNotFoundError:
            distributions[name] = None
    names = {"PYTORCH_CUDA_ALLOC_CONF", "PYTORCH_HIP_ALLOC_CONF", "PYTORCH_ALLOC_CONF",
             "HIP_VISIBLE_DEVICES", "CUDA_VISIBLE_DEVICES", "ROCR_VISIBLE_DEVICES", "GPU_DEVICE_ORDINAL",
             "ROCM_PATH", "HIP_PATH", "HIPRTC_COMPILE_OPTIONS_APPEND", "PYTHONPATH", "PYTHONNOUSERSITE"}
    selected_env = {key: os.environ.get(key) for key in sorted(names)}
    selected_env.update({key: value for key, value in os.environ.items() if key.startswith("MIOPEN_")})
    return {"utc": utc(), "pid": os.getpid(), "ppid": os.getppid(), "platform": platform.platform(), "python": platform.python_version(), "executable": sys.executable, "prefix": sys.prefix, "base_prefix": sys.base_prefix, "torch": torch.__version__, "torch_file": torch.__file__, "hip_build": torch.version.hip, "distributions": distributions, "relevant_environment": selected_env}


def select_device(torch, ordinal=None, require_windows=True):
    require_venv()
    if require_windows and sys.platform != "win32":
        raise ValidationFailure("NOT_NATIVE_WINDOWS")
    if not torch.version.hip or not torch.cuda.is_available():
        raise ValidationFailure("ROCM_GPU_UNAVAILABLE")
    devices = []
    for i in range(torch.cuda.device_count()):
        p = torch.cuda.get_device_properties(i)
        devices.append({"ordinal": i, "name": p.name, "gcn_arch_name": getattr(p, "gcnArchName", None), "total_memory": p.total_memory, "properties": str(p)})
    matches = [d for d in devices if "9070" in d["name"] and "gfx1201" in str(d["gcn_arch_name"]).lower()]
    if ordinal is None:
        if len(matches) != 1:
            raise ValidationFailure("TARGET_DEVICE_NOT_UNIQUE: " + json.dumps(devices))
        ordinal = matches[0]["ordinal"]
    if not any(d["ordinal"] == ordinal for d in matches):
        raise ValidationFailure("WRONG_DEVICE: expected physical RX 9070 XT / gfx1201")
    torch.cuda.set_device(ordinal)
    return ordinal, devices


def loaded_rocm_dlls(hash_files=True):
    """Observe DLLs loaded in this process; does not change any DLL search path."""
    if sys.platform != "win32":
        return {"status": "NOT_WINDOWS", "modules": []}
    from ctypes import wintypes
    try:
        kernel = ctypes.WinDLL("kernel32", use_last_error=True)
        psapi = ctypes.WinDLL("psapi", use_last_error=True)
        kernel.GetCurrentProcess.restype = wintypes.HANDLE
        enum = psapi.EnumProcessModulesEx
        enum.argtypes = [wintypes.HANDLE, ctypes.POINTER(wintypes.HMODULE), wintypes.DWORD, ctypes.POINTER(wintypes.DWORD), wintypes.DWORD]
        enum.restype = wintypes.BOOL
        get_name = psapi.GetModuleFileNameExW
        get_name.argtypes = [wintypes.HANDLE, wintypes.HMODULE, wintypes.LPWSTR, wintypes.DWORD]
        get_name.restype = wintypes.DWORD
        handle = kernel.GetCurrentProcess()
        modules = (wintypes.HMODULE * 4096)()
        needed = wintypes.DWORD()
        if not enum(handle, modules, ctypes.sizeof(modules), ctypes.byref(needed), 3):
            raise ctypes.WinError(ctypes.get_last_error())
        if needed.value > ctypes.sizeof(modules):
            raise RuntimeError("MODULE_LIST_TRUNCATED")
        results = []
        for module in modules[: needed.value // ctypes.sizeof(wintypes.HMODULE)]:
            name = ctypes.create_unicode_buffer(32768)
            if not get_name(handle, module, name, len(name)):
                continue
            path = Path(name.value)
            if not any(x in path.name.lower() for x in ("miopen", "amdhip", "hipblas", "rocblas", "hiprtc", "rocm", "hipfft", "rocfft")):
                continue
            row = {"path": str(path), "bytes": path.stat().st_size}
            if hash_files:
                row["sha256"] = sha256(path)
            results.append(row)
        return {"status": "OBSERVED_IN_PROCESS", "modules": results}
    except Exception as e:
        return {"status": "OBSERVATION_FAILED", "error": repr(e), "modules": []}


def process_snapshot():
    """One simultaneous psutil census, with process command lines and lineage."""
    try:
        import psutil
        rows = []
        errors = []
        for p in psutil.process_iter(["pid", "ppid", "name", "cmdline", "create_time"]):
            try:
                info = p.info
                if "python" in (info.get("name") or "").lower() or info["pid"] == os.getpid():
                    rows.append(info)
            except (psutil.NoSuchProcess, psutil.AccessDenied) as e:
                errors.append(type(e).__name__)
        return {"status": "OBSERVED", "utc": utc(), "monotonic": time.monotonic(), "observer_pid": os.getpid(), "python_processes": rows, "observation_errors": errors}
    except Exception as e:
        return {"status": "UNAVAILABLE", "utc": utc(), "error": repr(e)}
