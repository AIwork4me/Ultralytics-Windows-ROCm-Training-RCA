# 证据边界与复现入口

| 项目 | 实测行为与范围 | 复核方法或后续条件 |
| --- | --- | --- |
| MIOpen pre-fix 因果负对照 | 历史旧官方运行在 180 秒超时，未捕获缺少 `type_traits` 的编译诊断，记 `INCONCLUSIVE`。另一旧版冷启动后能成功。当前因果结论为 `CONTROL_UNAVAILABLE`。 | 若能取得已知会触发该错误的官方构建与具体 solver 工作负载，固定同一输入、solver 和独立冷缓存，对照编译器原始 stderr 及加载 DLL SHA。[原始负例、正例与来源](02_g1/README_zh.md) |
| 原版 AMP 和参数更新的观测范围 | #24 原版矩阵的 35 份记录均为 `NOT_INSTRUMENTED`。不同 seed、nbs 下的历史 35 份有逐步观测，8 份有跨进程恢复验证。 | 若须判断某个原生权重是否实际经历了参数更新，需要在相同参数下新增对照并观测 GradScaler 与同一参数的 step 前后值。[逐模型原件索引](05_amp/README_zh.md) |
| 缺 optimizer 时的续训判读 | 原版 PyPI 8.4.214 识别了缺失的优化器状态，警告后用已有模型权重开始新的训练。`trainer.resume=False`、`start_epoch=0`，新训练退出 0。 | 这一负向用例符合原版行为。手册第 6 节要求“负对照 FAIL”，未指定进程退出码。八个完整快照的续训成功计数只包含实际恢复的运行。[专项原始收据](07_audit/controls/pr24-controls-001/original/no-optimizer/result.json) |
| 训练结果的复核范围 | 本次提交运行日志、训练和重载结果、配置、文件大小与 SHA256。训练生成的 checkpoint 仅有清单，无外部下载地址。受限数据按来源许可获取。 | 可从包内复核收据，或从官方输入按相同配置重新训练。#24 第 9 节所述的同一输出权重下载复验超出本次交付范围。[本轮权重](checkpoints.tsv) · [历史权重](05_amp/checkpoint-inventory.tsv) · [专项制品](07_audit/controls/artifacts.tsv) |
| 托管 CI | evidence 提交有本地干净克隆验证。当前父 PR 的 cpu-contract 已成功。 | evidence 提交获准发布后，核对该 SHA 上的托管 CI。[父分支状态](07_audit/parent-pr-status.json) |

## 历史 x-depth 数值反例

通用 auto 的历史 `size-x-amp-matrix-001/yolo26x-depth` 发生过有效更新，但保存的 best 在固定图像上产生非有限深度值。原版这轮和历史官方配方都有各自绑定的权重和重载收据。复现历史反例可用 `05_amp/receipts.zip` 中的原始参数和监督命令重新训练，再用同一张图检查输出。其主要参数为 PyPI 8.4.214、yolo26x-depth.pt、depth8、3 轮、384、batch=1、workers=0、seed=7731、nbs=1、amp=True、optimizer=auto。官方配方的对照固定 AdamW、lr0=0.0001 和 warmup_bias_lr=0.0001。[历史失败及权重 SHA](05_amp/models/yolo26x-depth.json) · [官方配方对照](depth-official/README_zh.md) · [本轮十份输出](depth-pixels.tsv)

## 缺 optimizer 后从 epoch 0 新训的最小复现

在报告根目录用锁定的 Windows venv 执行下列单例。输入是一次真实中断留下的 YOLO26n checkpoint，原件保存 epoch=2 和 366 个 optimizer 槽，SHA256 为 `c75c326ae99d533b23c70d7f827ad8ace681adcf40f4078b8a5f4933ba80f496`。脚本仅在工作副本删除 `optimizer` 键，随后调用 `YOLO(checkpoint).train(resume=True, ...)`。在其他机器使用时，可用专项说明中的公开输入和训练脚本先生成自己的中断 checkpoint，显式传入它的路径和 SHA。[复造中断输入的完整命令](07_audit/controls/README_zh.md#自行生成可续训的负向测试输入)

```powershell
& 'C:\r22a7\venv\Scripts\python.exe' -B .\07_audit\controls\run_controls.py --root C:\pr24-replay\no-optimizer-001 --only no-optimizer
```

实测工作副本 SHA256 为 `bb93cb5a8c7f704bf29d9d9d1468c367f65b510b98baaf482c56e8feb8de0bf8`。原版接受了调用，记录 `start_epoch=0`、`trainer.resume=False` 和 12 个 GPU 批次，返回 0。单看退出码会把新训误计为续训。[原始日志](07_audit/controls/pr24-controls-001/original/no-optimizer/child.stdout.raw) · [实际训练事件与输入身份](07_audit/controls/pr24-controls-001/original/no-optimizer/result.json) · [负向用例和恢复核查](07_audit/controls/verification.json)
