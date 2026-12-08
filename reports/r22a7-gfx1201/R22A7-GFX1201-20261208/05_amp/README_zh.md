# 35 个模型的实际混合精度训练

历史项目训练器使用 PyPI Ultralytics 8.4.214 标准训练 API，采集每批 FP16 卷积输出、GradScaler 状态与参数变化。35 个模型均有目标 GPU 上的 FP16 激活和至少一次有效更新。35 份 best 的独立重载中，34 份通过验证和有限张量预测，x-depth 的深度图含非有限像素。30 个非 depth 模型沿用本组通过记录，5 个 depth 的官方微调配方另有独立记录。[35 行索引](model-evidence.json) · [官方 depth 配方](../depth-official/README_zh.md)

实测平台为 Windows 11 build 26300、RX 9070 XT（gfx1201）、Python 3.12.10、ROCm SDK 10.3.0a20261116、PyTorch 2.16.0a0+rocm10.3.0a20261116、HIP 7.18.26455。历史通用矩阵使用 3 个 epoch、batch=1、workers=0、seed=7731、nbs=1。每份 args.yaml 记录 optimizer=auto，日志记录自动选择，本组实际类均为 torch.optim.adamw.AdamW。本轮 #24 原生运行采用 seed=0、默认 nbs=64，其 AMP 标志为 NOT_INSTRUMENTED。历史更新次数仅属于各自的项目训练器进程。

| 历史通用矩阵的观测 | 总数 |
| --- | ---: |
| 目标卡上的 FP16 激活回调 | 4,320 |
| 批次损失有限 | 540 / 540 |
| GradScaler step 尝试 | 540 |
| 梯度有限、found_inf=0 且采样参数改变量大于 0 | 428 |
| 自然溢出后 scale 降低、整组参数保持不变 | 107 |
| 梯度有限、采样参数改变量为 0 | 5 |

每个 semantic 尺寸均未触发自然溢出。有效更新只要求观测到一个采样参数变化。重载检查关联训练 best SHA、验证器设备和预测张量。detect-n 最早的 nbs=64 pilot 有 0 次有效更新，随后 nbs=1 训练得到 best，原验证回调读取 DetectionValidator.model 报错。同 SHA 的独立验证回调复测通过。x-depth 原始通用 3 轮训练的 best 在 cuda:0 的 1080×810 预测出现非有限值，保留其失败返回与命令。两者的原始失败均可从逐模型条目找到。零更新用例的 best 和 last 已在 Halo 按执行时 SHA 再次核对。[两份权重的复读结果](detect-pilot-001-retained.json)[detect-n](models/yolo26n.json) · [x-depth](models/yolo26x-depth.json)

## 离线复核

在报告根目录运行以下命令。需要 Python 3.10 或更新版本的标准库以及克隆中的父分支模型矩阵。程序在系统临时目录展开三个附件，核对成员名、字节数和 SHA，再用历史审计器重算逐步观测、checkpoint 关联、恢复状态及五尺寸像素统计，与交付的 35 行机器索引逐字节比对。

```sh
python3 -B 05_amp/verify_history.py
```

三个目录的 receipts.zip 保留原工作区目录层次。archive-index.json 为每个成员列出原文件相对于 WSL 项目根目录的位置、原字节数和原 SHA256。MASK_PATHS 成员仅将 Windows 用户资料夹的账户名替换为 REDACTED，将本地 WSL 项目绝对路径替换为 <WSL_PROJECT>，同时列出派生副本的字节数和 SHA。原日志内引用的摘要保留实测值，可与索引中的原件摘要对照。原件保存在受限的 WSL 项目归档中，对外访问截至本地交付时尚待授权。ZIP 和派生记录均独立于严格验收器的 cases 目录。[AMP 附件索引](archive-index.json) · [训练收据](receipts.zip) · [历史收集脚本](tools/collect_history.py)

公开模型以 Ultralytics v8.4.0 release 的大小与 SHA256 对照训练实载输入。训练和中断产生的 checkpoint 在清单中记录执行时的路径、字节数和 SHA256。本次交付训练收据，输出权重由提交方留存。张量数值来自每个相应进程的实测记录。[官方权重摘录](public-weights.json) · [146 行 checkpoint 清单](checkpoint-inventory.tsv) · [公开 release](https://github.com/ultralytics/assets/releases/tag/v8.4.0)
