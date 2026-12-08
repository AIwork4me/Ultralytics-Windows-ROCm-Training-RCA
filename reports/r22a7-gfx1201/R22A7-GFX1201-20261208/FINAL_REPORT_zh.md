# RX 9070 XT 原生 Windows 训练证据

原版 #24 严格验收器接收 **35/35** 个必测模型。共收录 35 个原生训练 attempt，`rejected` 0 项，`failed_attempts` 0 项，严格退出码 **0**。五个 depth 尺寸的本轮 best、last 共取得 10 份同 SHA 独立重载收据，**10/10** 份深度图的全部像素有限。逐模型表同时给出原生收据、CSV 和独立功能实测。[严格审计](07_audit/native-structure.json) · [35 行结果表](model-results.tsv) · [深度图数值](depth-pixels.tsv) · [复核范围](UNRESOLVED_zh.md)

## 设备、源码和输入

Halo 原生 Windows 11 专业版 build 26300，Adrenalin 26.11.2（显示驱动 32.0.32029.2010），Ryzen AI MAX+ PRO 395。双卡均可见，PyTorch 按 `gfx1201` 和设备名选中 ordinal 0 的 RX 9070 XT，报告 16,304 MiB 设备内存。通过 GPU 矩阵乘法反向和梯度有限性 preflight。训练进程设置 `PYTORCH_HIP_ALLOC_CONF=pinned_use_hip_host_register:True`。[设备和 preflight](00_preflight/current/physical-preflight.json) · [驱动发行号](00_preflight/current/display-versions.json) · [资源快照](00_preflight/current/resources.json)

专用 CPython 3.12.10，AMD ROCm SDK `10.3.0a20261116`，PyTorch `2.16.0a0+rocm10.3.0a20261116`、torchvision `0.30.0a0+rocm10.3.0a20261116`、PyTorch HIP `7.18.26455`、PyPI Ultralytics **8.4.214**。47 个锁定包与安装版本逐项一致，环境另有 pip 25.0.1，`pip check` 退出 0。锁 SHA256 为 `12030c2c69e0c1e9b43de5f517ebc27994cdad38971ee6ebb83a6fc8c9088c6e`。[包来源和安装](01_packages/README_zh.md) · [完整安装清单](00_preflight/current/installed.stdout.log) · [pip check](00_preflight/current/pip-check.stdout.log)

#24 父 head 为 `6565026e88ad2fde3da485a4d262568e5eda2569`。preflight、runner、验收器和矩阵的实机 SHA 与该提交相符。父分支的 cpu-contract 已成功，当前 evidence 提交的托管 CI 待发布后核对。35 份预训练权重按官方 v8.4.0 资产大小和 SHA 验过。原 runner 对通过设置目录解析的权重记 `NOT_LOCALLY_IDENTIFIED`，补充收据在每个 attempt 的工作目录用同一版 YOLO 重新打开该名称，核对实际 ckpt_path、任务和 SHA，同时复读保存的 best / last。七套小数据集均留有逐文件清单、标签类型和各 split 的图像数。六套 YAML 配置另列 SHA，ImageNet10 按类别目录加载。固定 bus.jpg 的 SHA256 为 `c02019c4979c191eb739ddd944445ef408dad5679acab6fd520ef9d434bfbc63`。[父 PR 状态](07_audit/parent-pr-status.json) · [工具身份](00_preflight/current/source.json) · [数据](00_preflight/current/datasets.json) · [权重来源](00_preflight/current/official-weights.json) · [本轮输入重放](00_preflight/current/input-reload-matrix.json) · [detect-n 输入重放](00_preflight/current/input-reload-pilot.json)

## 35 个模型的训练、重载和数值

12 月 4 日首次在线准备源码时连接中断，控制进程在启动原生 runner 前结束。离线检出同一父提交后生成的 detect-n attempt 已沿用。[准备中断原件](00_preflight/detect-n/setup-interrupted/cancelled-setup.json)

12 月 8 日先补另外六个 nano，再逐任务串行跑 s/m/l/x，每个模型各用一个新的 Windows 原版 runner 和训练子进程。实际参数为 3 epochs、batch=1、workers=0、AMP 请求开启、optimizer=auto、seed=0、nbs=64，分辨率取自父矩阵。35 个模型各写满 3 行 epoch，105 行 CSV 共 1,755 个数值字段，其中 0 个非有限值。表中时间来自 envelope，包括训练、保存、重载、val 和 predict。显存为 runner 在训练完成后记录的本进程 PyTorch 分配器峰值。下表最后一列来自历史训练器的逐步参数观测。[原始参数和命令](execution/README_zh.md) · [完整结果及每次尝试](model-results.tsv)

| 模型和原件 | 原版验收 | 训练 CSV | 本轮 depth best / last | 秒 / 分配器 MiB | 历史同 ID 实测 |
| --- | --- | --- | --- | ---: | --- |
| [yolo26n](cases/yolo26n/20261204T090740022005Z-483bae5d/child_result.json) | 通过 | [3/3](cases/yolo26n/20261204T090740022005Z-483bae5d/ultralytics/train/results.csv) | — | 74.6 / 159.4 | [9 次更新，续训](05_amp/models/yolo26n.json) |
| [yolo26s](cases/yolo26s/20261208T074430230793Z-b3b95e30/child_result.json) | 通过 | [3/3](cases/yolo26s/20261208T074430230793Z-b3b95e30/ultralytics/train/results.csv) | — | 35.0 / 339.5 | [8 次更新](05_amp/models/yolo26s.json) |
| [yolo26m](cases/yolo26m/20261208T074505391656Z-3bc656e0/child_result.json) | 通过 | [3/3](cases/yolo26m/20261208T074505391656Z-3bc656e0/ultralytics/train/results.csv) | — | 37.5 / 641.6 | [8 次更新](05_amp/models/yolo26m.json) |
| [yolo26l](cases/yolo26l/20261208T074543055783Z-1cd09084/child_result.json) | 通过 | [3/3](cases/yolo26l/20261208T074543055783Z-1cd09084/ultralytics/train/results.csv) | — | 42.5 / 767.6 | [7 次更新](05_amp/models/yolo26l.json) |
| [yolo26x](cases/yolo26x/20261208T074625744983Z-0f0fc496/child_result.json) | 通过 | [3/3](cases/yolo26x/20261208T074625744983Z-0f0fc496/ultralytics/train/results.csv) | — | 47.1 / 1734.1 | [8 次更新，续训](05_amp/models/yolo26x.json) |
| [yolo26n-seg](cases/yolo26n-seg/20261208T073801671740Z-c33ed3a4/child_result.json) | 通过 | [3/3](cases/yolo26n-seg/20261208T073801671740Z-c33ed3a4/ultralytics/train/results.csv) | — | 56.5 / 200.8 | [8 次更新，续训](05_amp/models/yolo26n-seg.json) |
| [yolo26s-seg](cases/yolo26s-seg/20261208T074743814409Z-34f10e91/child_result.json) | 通过 | [3/3](cases/yolo26s-seg/20261208T074743814409Z-34f10e91/ultralytics/train/results.csv) | — | 39.6 / 415.1 | [8 次更新](05_amp/models/yolo26s-seg.json) |
| [yolo26m-seg](cases/yolo26m-seg/20261208T074823585439Z-3b1cd984/child_result.json) | 通过 | [3/3](cases/yolo26m-seg/20261208T074823585439Z-3b1cd984/ultralytics/train/results.csv) | — | 44.5 / 827.1 | [8 次更新](05_amp/models/yolo26m-seg.json) |
| [yolo26l-seg](cases/yolo26l-seg/20261208T074908204517Z-9c0ae643/child_result.json) | 通过 | [3/3](cases/yolo26l-seg/20261208T074908204517Z-9c0ae643/ultralytics/train/results.csv) | — | 46.6 / 951.9 | [8 次更新](05_amp/models/yolo26l-seg.json) |
| [yolo26x-seg](cases/yolo26x-seg/20261208T074954951050Z-6f02150a/child_result.json) | 通过 | [3/3](cases/yolo26x-seg/20261208T074954951050Z-6f02150a/ultralytics/train/results.csv) | — | 54.1 / 2074.3 | [8 次更新](05_amp/models/yolo26x-seg.json) |
| [yolo26n-sem](cases/yolo26n-sem/20261208T073858340016Z-0c1370d1/child_result.json) | 通过 | [3/3](cases/yolo26n-sem/20261208T073858340016Z-0c1370d1/ultralytics/train/results.csv) | — | 30.5 / 253.8 | [11 次更新，续训](05_amp/models/yolo26n-sem.json) |
| [yolo26s-sem](cases/yolo26s-sem/20261208T075328792101Z-9dc05125/child_result.json) | 通过 | [3/3](cases/yolo26s-sem/20261208T075328792101Z-9dc05125/ultralytics/train/results.csv) | — | 31.1 / 411.6 | [11 次更新](05_amp/models/yolo26s-sem.json) |
| [yolo26m-sem](cases/yolo26m-sem/20261208T075400015726Z-24cf1284/child_result.json) | 通过 | [3/3](cases/yolo26m-sem/20261208T075400015726Z-24cf1284/ultralytics/train/results.csv) | — | 33.2 / 699.6 | [11 次更新](05_amp/models/yolo26m-sem.json) |
| [yolo26l-sem](cases/yolo26l-sem/20261208T075433368955Z-3ec8d207/child_result.json) | 通过 | [3/3](cases/yolo26l-sem/20261208T075433368955Z-3ec8d207/ultralytics/train/results.csv) | — | 36.2 / 843.2 | [11 次更新](05_amp/models/yolo26l-sem.json) |
| [yolo26x-sem](cases/yolo26x-sem/20261208T075509752623Z-1faf6d54/child_result.json) | 通过 | [3/3](cases/yolo26x-sem/20261208T075509752623Z-1faf6d54/ultralytics/train/results.csv) | — | 40.2 / 1482.4 | [11 次更新](05_amp/models/yolo26x-sem.json) |
| [yolo26n-depth](cases/yolo26n-depth/20261208T073928963682Z-4921eca5/child_result.json) | 通过 | [3/3](cases/yolo26n-depth/20261208T073928963682Z-4921eca5/ultralytics/train/results.csv) | [FINITE / FINITE](07_audit/depth-pixels/yolo26n-depth/) | 28.5 / 250.9 | [7 次更新，续训，官方配方](05_amp/models/yolo26n-depth.json) |
| [yolo26s-depth](cases/yolo26s-depth/20261208T075616917551Z-40c1be57/child_result.json) | 通过 | [3/3](cases/yolo26s-depth/20261208T075616917551Z-40c1be57/ultralytics/train/results.csv) | [FINITE / FINITE](07_audit/depth-pixels/yolo26s-depth/) | 30.9 / 430.4 | [8 次更新，官方配方](05_amp/models/yolo26s-depth.json) |
| [yolo26m-depth](cases/yolo26m-depth/20261208T075647971537Z-47e1296b/child_result.json) | 通过 | [3/3](cases/yolo26m-depth/20261208T075647971537Z-47e1296b/ultralytics/train/results.csv) | [FINITE / FINITE](07_audit/depth-pixels/yolo26m-depth/) | 33.4 / 717.4 | [8 次更新，官方配方](05_amp/models/yolo26m-depth.json) |
| [yolo26l-depth](cases/yolo26l-depth/20261208T075721486833Z-0f6d195b/child_result.json) | 通过 | [3/3](cases/yolo26l-depth/20261208T075721486833Z-0f6d195b/ultralytics/train/results.csv) | [FINITE / FINITE](07_audit/depth-pixels/yolo26l-depth/) | 37.7 / 851.6 | [10 次更新，官方配方](05_amp/models/yolo26l-depth.json) |
| [yolo26x-depth](cases/yolo26x-depth/20261208T075759351823Z-883853c9/child_result.json) | 通过 | [3/3](cases/yolo26x-depth/20261208T075759351823Z-883853c9/ultralytics/train/results.csv) | [FINITE / FINITE](07_audit/depth-pixels/yolo26x-depth/) | 43.0 / 1643.4 | [10 次更新，官方配方](05_amp/models/yolo26x-depth.json) |
| [yolo26n-cls](cases/yolo26n-cls/20261208T073957560567Z-474c853b/child_result.json) | 通过 | [3/3](cases/yolo26n-cls/20261208T073957560567Z-474c853b/ultralytics/train/results.csv) | — | 25.8 / 122.1 | [33 次更新，续训](05_amp/models/yolo26n-cls.json) |
| [yolo26s-cls](cases/yolo26s-cls/20261208T075902296008Z-5ee617d6/child_result.json) | 通过 | [3/3](cases/yolo26s-cls/20261208T075902296008Z-5ee617d6/ultralytics/train/results.csv) | — | 27.1 / 213.4 | [35 次更新](05_amp/models/yolo26s-cls.json) |
| [yolo26m-cls](cases/yolo26m-cls/20261208T075929519435Z-0a2d4154/child_result.json) | 通过 | [3/3](cases/yolo26m-cls/20261208T075929519435Z-0a2d4154/ultralytics/train/results.csv) | — | 27.7 / 338.7 | [34 次更新](05_amp/models/yolo26m-cls.json) |
| [yolo26l-cls](cases/yolo26l-cls/20261208T075957380698Z-004fdb94/child_result.json) | 通过 | [3/3](cases/yolo26l-cls/20261208T075957380698Z-004fdb94/ultralytics/train/results.csv) | — | 30.0 / 397.1 | [35 次更新](05_amp/models/yolo26l-cls.json) |
| [yolo26x-cls](cases/yolo26x-cls/20261208T080027563987Z-9facd616/child_result.json) | 通过 | [3/3](cases/yolo26x-cls/20261208T080027563987Z-9facd616/ultralytics/train/results.csv) | — | 33.0 / 833.1 | [35 次更新](05_amp/models/yolo26x-cls.json) |
| [yolo26n-pose](cases/yolo26n-pose/20261208T074023529119Z-4506e4f6/child_result.json) | 通过 | [3/3](cases/yolo26n-pose/20261208T074023529119Z-4506e4f6/ultralytics/train/results.csv) | — | 34.9 / 199.5 | [7 次更新，续训](05_amp/models/yolo26n-pose.json) |
| [yolo26s-pose](cases/yolo26s-pose/20261208T080129037486Z-2581e733/child_result.json) | 通过 | [3/3](cases/yolo26s-pose/20261208T080129037486Z-2581e733/ultralytics/train/results.csv) | — | 38.3 / 407.9 | [7 次更新](05_amp/models/yolo26s-pose.json) |
| [yolo26m-pose](cases/yolo26m-pose/20261208T080207456135Z-37202081/child_result.json) | 通过 | [3/3](cases/yolo26m-pose/20261208T080207456135Z-37202081/ultralytics/train/results.csv) | — | 40.3 / 729.8 | [7 次更新](05_amp/models/yolo26m-pose.json) |
| [yolo26l-pose](cases/yolo26l-pose/20261208T080247856084Z-e5137cba/child_result.json) | 通过 | [3/3](cases/yolo26l-pose/20261208T080247856084Z-e5137cba/ultralytics/train/results.csv) | — | 43.2 / 855.2 | [7 次更新](05_amp/models/yolo26l-pose.json) |
| [yolo26x-pose](cases/yolo26x-pose/20261208T080331234606Z-dc043f3f/child_result.json) | 通过 | [3/3](cases/yolo26x-pose/20261208T080331234606Z-dc043f3f/ultralytics/train/results.csv) | — | 50.6 / 1842.3 | [7 次更新](05_amp/models/yolo26x-pose.json) |
| [yolo26n-obb](cases/yolo26n-obb/20261208T074058555220Z-28be8d0a/child_result.json) | 通过 | [3/3](cases/yolo26n-obb/20261208T074058555220Z-28be8d0a/ultralytics/train/results.csv) | — | 33.8 / 161.1 | [10 次更新，续训](05_amp/models/yolo26n-obb.json) |
| [yolo26s-obb](cases/yolo26s-obb/20261208T080449250799Z-0e44a4f7/child_result.json) | 通过 | [3/3](cases/yolo26s-obb/20261208T080449250799Z-0e44a4f7/ultralytics/train/results.csv) | — | 35.2 / 349.6 | [8 次更新](05_amp/models/yolo26s-obb.json) |
| [yolo26m-obb](cases/yolo26m-obb/20261208T080524658189Z-58d0843b/child_result.json) | 通过 | [3/3](cases/yolo26m-obb/20261208T080524658189Z-58d0843b/ultralytics/train/results.csv) | — | 39.2 / 686.3 | [9 次更新](05_amp/models/yolo26m-obb.json) |
| [yolo26l-obb](cases/yolo26l-obb/20261208T080604014698Z-88545057/child_result.json) | 通过 | [3/3](cases/yolo26l-obb/20261208T080604014698Z-88545057/ultralytics/train/results.csv) | — | 41.9 / 812.5 | [8 次更新](05_amp/models/yolo26l-obb.json) |
| [yolo26x-obb](cases/yolo26x-obb/20261208T080646100181Z-301236b0/child_result.json) | 通过 | [3/3](cases/yolo26x-obb/20261208T080646100181Z-301236b0/ultralytics/train/results.csv) | — | 49.0 / 1839.7 | [8 次更新](05_amp/models/yolo26x-obb.json) |

运行耗时范围为 25.8–74.6 秒，最高训练分配器峰值为 2,074.3 MiB（yolo26x-seg）。系统级显存峰值记 `NOT_MEASURED`。本轮以各任务的小数据集和矩阵分辨率检验训练兼容性，业务精度和长期稳定性仍需相应数据与训练时长。15 个 optional 单列，其中 5 个 ADE20K 语义权重、10 个 P2/P6 架构均为 `NOT_RUN`。[逐模型时间与字节峰值](model-results.tsv) · [15 行 optional 表](optional.tsv)

## Depth 像素、真实 AMP 和续训

同一张固定图、目标 GPU、同一 PyPI 版本下，按本轮权重 SHA 启动独立进程检查后处理输出。每幅图 1080 × 810，10 份共 8,748,000 个像素，NaN 0，Inf 0。10 份具有空间变化。逐权重表列出形状、有限像素数、正负 Inf、有限像素的最小值和最大值。原 runner 验证结果非空及预测设备，像素结果由补充收据给出。[逐权重像素表](depth-pixels.tsv) · [计数程序](execution/capture.py)

原版 attempt 的实际低精度字段均为 `NOT_INSTRUMENTED`，训练 CSV 与保存的 checkpoint 本身也无法给出每步参数变化。历史通用 auto 采用 seed=7731、nbs=1，在 35/35 个对应 attempt 记录到目标 GPU 的 FP16 激活及有效参数更新。4,320 次激活观测、540 次 optimizer step 尝试中有 428 次有效采样参数更新、107 次溢出跳步和 5 次采样参数零变化。通用 best 重载预测通过 34/35，其中 detect-n 使用相同 SHA 的 best 复验，x-depth 的非有限深度图失败保留。官方 AdamW、lr0=0.0001、warmup_bias_lr=0.0001 另有 5/5 个 depth 实测，均发生有效更新且 best 的原始和后处理深度图有限、有空间变化。30 个非 depth 加这 5 个配方用例，按 ID 覆盖 35/35。[AMP 与原始失败](05_amp/README_zh.md) · [官方配方和逐尺寸结果](depth-official/README_zh.md)

历史跨进程续训覆盖七个 nano 和 detect-x，8/8。逐例核对中断进程、源 checkpoint SHA、恢复 epoch、恢复后的有效更新、梯度及 best 重载。optimizer 槽、GradScaler、EMA 张量与更新计数、best fitness 均有状态对照，scheduler 按保存的训练参数重建并比对逐步 LR。其余记录的 checkpoint 键按序列化证据交付。父验收器的 `verified_resume=0` 统计原版 cases 目录。八例另有完整的训练器原件。[续训逐例结果和恢复边界](04_resume/README_zh.md)

## 算子、Windows worker 和负向入口

实际训练环境子进程加载的 MIOpen.dll SHA256 为 `f9312c3e646f5f871d30abfcb310cc5f7137499511e20e5e4b68d82d49a40cb6`，与官方 wheel 成员一致。SDK 的 rocm-libraries pin `25f289067ec511edef52696ed9dc02bb75d77cb2` 包含 #13437。两个同锁独立冷缓存进程各有 6 次成功的 BN HIPRTC 编译，覆盖前向和反向。历史 pre-fix 运行 180 秒超时，原判 `INCONCLUSIVE`，因果负对照为 `CONTROL_UNAVAILABLE`。[真实 DLL、冷缓存和历史负对照](02_g1/README_zh.md) · [当期 RECORD](00_preflight/current/sdk-record.json)

历史算子首次退出 1。相同目标设备采用本轮使用的进程级 HostRegister 设置后，FP32/FP16 GEMM、Conv+BN 前反向和 GPU NMS 通过。GEMM 最大绝对差约为 1.91e-5 / 0.02179，GPU NMS 返回预期的索引 [0, 2]。[算子首次失败和复测](03_ops/README_zh.md)

在相同 YOLO26n、COCO128、imgsz=320、batch=8 配置下，workers=0 与历史 workers=8 的 train / val loader 实测分别为 0/0、8/8。按同一时刻的 PID、PPID 和 spawn 命令计数，两组训练进程的子进程峰值分别为 0 和 16，退出后孤儿均为 0。另有两个独立缓存的冷暖训练配对，每次在新进程中完成 12 个 GPU 批次。A 组冷 / 暖为 150.188 / 48.016 秒，B 组为 150.203 / 47.532 秒。暖进程启动时，冷进程生成的 754 个缓存文件逐一匹配 SHA。[workers 配对收据](06_workers/README_zh.md) · [冷暖时间与缓存](07_audit/controls/README_zh.md)

截断 checkpoint、超出训练总轮次的 epoch、坏图和空数据目录均被原版入口拒绝，退出码均为 1。对于缺少 optimizer 状态的快照，原版 `train(resume=True)` 识别出无法续训，发出警告并设置 `trainer.resume=False`。它沿用快照中的模型权重，从 epoch 0 开始新训练，跑完 12 个 GPU 批次，退出 0。该用例符合原版的处理逻辑，续训成功计数只含八个实际恢复的用例。128 MiB 进程分配限额触发真实 `torch.OutOfMemoryError`，batch=1 的三次内置重试均有原始日志，最终退出 1。随后用默认预算的新进程完成 12 个 GPU 批次并退出 0。35 个必测模型均未发生 OOM。历史 Windows 超时与进程树清理的 23 项检查通过。[专项逐项复算](07_audit/controls/verification.json) · [缺 optimizer 的原始收据](07_audit/controls/pr24-controls-001/original/no-optimizer/result.json) · [复现步骤](UNRESOLVED_zh.md)

## 收据、保留范围和复验

原版 cases 保留 envelope 绑定的原始字节。`.gitattributes` 对报告树设置 `-text`。按 attempt 回传的环境、命令、日志、CSV 和像素收据均在 WSL 核验传输包及成员 SHA。nano OBB 的收据传输出错后，调度器核对原进程并按原 SHA 重新取件。detect-n 权重首次复制超时，随后用绝对路径续传并复核两份文件。历史附件记录了原件和脱敏副本的长度、散列及变换。[调度和传输重试](07_audit/acquisition.json)

70 份原版 best/last 共 3,159,688,968 字节，受检权重已在运行机按 SHA 复读。其中 detect-n 两份也在 WSL 独立复算。本次交付训练结果、原始运行收据和逐文件 SHA256。训练生成的权重仅在测试方留存，审阅者可核验包内收据并从官方预训练权重复跑。此次交付不提供同一输出权重的下载复验。[传输核对](07_audit/transfer-index.json) · [本轮权重清单](checkpoints.tsv) · [历史权重清单](05_amp/checkpoint-inventory.tsv) · [专项制品](07_audit/controls/artifacts.tsv) · [复核范围](UNRESOLVED_zh.md)

以下命令可在 evidence 提交的新克隆中执行。严格审计输出放在包外的全新路径，脚本使用 Python 3.11+ 标准库。提交中的 SHA256MANIFEST 绑定父工具、run ID、包锁和全部原始及派生文件。干净克隆复核的严格退出码为 0，SHA256 清单校验退出码为 0。

```bash
repo=$(pwd)
pack=reports/r22a7-gfx1201/R22A7-GFX1201-20261208
audit_dir=$(mktemp -d)
(cd "$pack" && python3 -B "$repo/scripts/r22a7_gfx1201/verify_submission.py" --evidence-root cases --out "$audit_dir/strict.json")
python3 -B scripts/r22a5n1/evidence_pack.py verify --root "$pack" --run-id R22A7-GFX1201-20261208
python3 -B "$pack/07_audit/model_tables.py"
python3 -B "$pack/05_amp/verify_history.py"
python3 -B "$pack/03_ops/verify_foundation.py"
python3 -B "$pack/07_audit/controls/verify_controls.py"
```
