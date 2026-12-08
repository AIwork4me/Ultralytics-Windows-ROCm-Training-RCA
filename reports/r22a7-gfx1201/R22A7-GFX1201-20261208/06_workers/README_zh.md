# Windows DataLoader 进程计数

<!-- generated-control-results -->

## 配对结果

| workers=0 attempt | 实际 train / val | 同刻 spawn 峰值 | 快照数 | 基线进程 | trainer PID / PPID | 退出后孤儿 |
| --- | --- | ---: | ---: | ---: | --- | ---: |
| [pr24-controls-001](pr24-controls-001/original/training/envelope.json) | 0 / 0 | 0 | 7 | 4 | 14188 / 23380 | 0 |

两侧的权重、样图和 COCO128 的 508 条文件记录一致，数据记录按 train/val 和图像/标签区分。规范化数据清单 SHA256 为 `11d23d3058b9383be95923e9dff8c8bf1c1dd4928b57948825390b9521b11974`。validation-v3 将零 worker 请求的原始判定位记为 `NOT_REQUESTED`。离线脚本复核了 train / val loader 的实际配置与训练期间每次同步进程快照。两次运行的设备和训练参数相同，时间取自不同日期。[配对复核](../07_audit/controls/verification.json)

<!-- end-control-results -->

两侧采用 YOLO26n detect、COCO128、imgsz 320、batch 8、5 epoch、seed 7731、nbs 64，使用同版 8.4.214 训练 venv 和支持实际进程 census 的 validation-v3 工具。配对按输入权重、样图和逐 split 图像与标注的路径、字节数及 SHA256 核实；工作目录随每次运行独立。8-worker 收据来自 2026-11-27。训练和验证都有独立的 loader。

| attempt | 实际 train / val loader workers | 同一快照中属于 trainer 的 spawn 子进程峰值 | 基线 Python 进程 | 训练 PID / PPID | 已知归属进程退出后存活 |
| --- | --- | ---: | ---: | --- | ---: |
| detect-default-accum-workers8-001 | 8 / 8 | 16 | 4 | 3516 / 1848 | 0 |

这次训练有 8 份进程快照。峰值出现在 2026-11-27T08:26:52.175187Z。复核逐条匹配训练进程的 PID、创建时间、子进程 PPID 和 `spawn_main(parent_pid=...)` 命令，并对同刻子进程去重。快照中 16 个 PID 的归属均能在 envelope 的退出清单找到；无法从 spawn 命令给单个子进程分配 train 或 val 角色。[训练收据索引](detect-default-accum-workers8-001/origins.json)

复算入口是 `python -B 07_audit/controls/verify_controls.py`，在本次报告目录运行。每个来源索引中的 `original` 保留采集字节，`redacted` 仅把 Windows 用户主目录前缀替换为 `%USERPROFILE%`。索引保留替换次数、原件与发布文件的字节数和 SHA256。原始文件在 WSL 受控归档按索引中的相对路径保存，公开转存待授权。配对的生成工具见历史 AMP 附件。[训练工具](../05_amp/tools/validation-v3/) · [离线复算脚本](../07_audit/controls/verify_controls.py)
