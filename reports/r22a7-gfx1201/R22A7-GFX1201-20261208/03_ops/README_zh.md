# GPU 算子与首次失败

原生 Windows 11 build 26300、RX 9070 XT / gfx1201、Python 3.12.10、PyTorch `2.16.0a0+rocm10.3.0a20261116`、torchvision `0.30.0a0+rocm10.3.0a20261116`、SDK `10.3.0a20261116`、HIP `7.18.26455`、PyPI Ultralytics `8.4.214`。两个 AMD 适配器均可见。此处保留同一 `C:\r22a7\venv` 的独立算子收据。[解释器、已安装版本与 GPU 枚举](primitives-002/primitives.json)

| 项目 | 原始实测 |
| --- | --- |
| 首次尝试 `primitives-001` | 两种 GEMM 通过，随后读取 `loss.isfinite()` 时出现 `hipErrorLaunchFailure`，退出码 1。 |
| 重试 `primitives-002` | 该进程设置 `PYTORCH_HIP_ALLOC_CONF=pinned_use_hip_host_register:True`，退出码 0。 |
| FP32 / FP16 GEMM | 相同的随机输入，分别与 CPU FP32 参考比较。两种输出均有限且通过各自容差，最大绝对误差分别为 `1.90735e-5`、`0.0217896`。输出为 128 × 128。 |
| Conv + BN 前反向 | FP32 梯度与 CPU 的 allclose 通过，绝对和相对容差均为 0.002，1 次有效更新。AMP 观测到 12 次 FP16 卷积输出，各步 loss 与梯度有限，12 次有效参数更新。 |
| torchvision NMS | 输出设备 `cuda:0`，保留索引 `[0, 2]`。 |

首次失败和重试各自包含 `spec.json`、`state.json`、raw stdout、raw stderr 和实际算子 `primitives.json`。上表的 12 步只发生在此算子子进程，逐模型 AMP 另见各自的训练记录。[首次原判](primitives-001/primitives.json) · [首次 stderr](primitives-001/stderr.raw) · [重试参数](primitives-002/spec.json) · [重试结果](primitives-002/primitives.json) · [实测算子源程序](tools/gpu_primitives.py) · [逐模型 AMP](../05_amp/)

在报告根目录，以下离线检查使用 Python 标准库。它核对三个附件目录的历史来源清单、47 包身份、当前 SDK RECORD、同一官方制品的 DLL 成员与源码 pin、算子数值、两个冷缓存原始日志的哈希和精确编译行，以及历史超时的实际退出状态。

```sh
python3 -B 03_ops/verify_foundation.py
```
