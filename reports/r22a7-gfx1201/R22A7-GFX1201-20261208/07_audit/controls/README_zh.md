# 训练专项

<!-- generated-control-results -->

## 原生 Windows 实测

训练入口为 PyPI Ultralytics 8.4.214。每项使用一份新进程的运行收据。

| 冷暖训练 | 结果、退出码 | 秒 | 指定缓存中的文件数，前 → 后 | GPU 批次 | 退出后存活 |
| --- | --- | ---: | ---: | ---: | ---: |
| cold-a · [pr24-controls-001](pr24-controls-001/original/cold-a/result.json) | TRAIN_PASS / 0 | 150.188 | 0 → 754 | 12 | 0 |
| warm-a · [pr24-controls-001](pr24-controls-001/original/warm-a/result.json) | TRAIN_PASS / 0 | 48.016 | 754 → 758 | 12 | 0 |
| cold-b · [pr24-controls-001](pr24-controls-001/original/cold-b/result.json) | TRAIN_PASS / 0 | 150.203 | 0 → 754 | 12 | 0 |
| warm-b · [pr24-controls-001](pr24-controls-001/original/warm-b/result.json) | TRAIN_PASS / 0 | 47.532 | 754 → 758 | 12 | 0 |

| 负向输入或恢复 | 实际结果 | 退出码 | GPU 批次 | 退出后存活 |
| --- | --- | ---: | ---: | ---: |
| 截断 checkpoint · [pr24-controls-001](pr24-controls-001/original/corrupt/result.json) | 检查点反序列化拒绝 | 1 | 0 | 0 |
| 删除 optimizer · [pr24-controls-001](pr24-controls-001/original/no-optimizer/result.json) | 发出警告后从 epoch 0 新训 | 0 | 12 | 0 |
| epoch 超出总轮次 · [pr24-controls-001](pr24-controls-001/original/bad-epoch/result.json) | 续训 epoch 范围检查拒绝 | 1 | 0 | 0 |
| 损坏图像 · [pr24-controls-001](pr24-controls-001/original/bad-data/result.json) | 数据加载拒绝 | 1 | 0 | 0 |
| 空图像目录 · [pr24-controls-001](pr24-controls-001/original/empty-data/result.json) | 数据加载拒绝 | 1 | 0 | 0 |
| 限额 OOM · [pr24-controls-001](pr24-controls-001/original/limited-oom/result.json) | 128 MiB 进程限额触发分配失败 | 1 | 0 | 0 |
| 恢复 · [pr24-controls-001](pr24-controls-001/original/recovery/result.json) | 独立进程完成训练 | 0 | 12 | 0 |

缺 optimizer 的工作副本在 `resume=True` 下返回 0。运行日志记录了重新训练警告，实际训练从 epoch 0 开始，`trainer.resume=False`，完成 12 个 GPU 批次。将它计为缺失状态下未拒绝续训请求的反例。[原版入口](https://github.com/ultralytics/ultralytics/blob/v8.4.214/ultralytics/engine/model.py#L878-L887)
分配限额为 134,217,728 字节，设备总量 17,095,983,104 字节。原版训练器记录了 batch=1 的 3 次自动重试，序号为 1, 2, 3，最终在 `YOLO.train` 报告 `torch.OutOfMemoryError`。实际分配请求取自原异常。

> CUDA out of memory. Tried to allocate 80.00 MiB.

冷暖条件只覆盖任务指定的 MIOpen 内核缓存、用户数据库和 COMGR 缓存。两组训练使用独立目录，暖启动前逐文件核对冷启动后留存的 SHA。同一轮的用例按顺序执行，检查退出的 PID 和创建时间，独立恢复进程使用默认分配器预算。[复算结果](verification.json) · [大文件交接](artifacts.tsv)

<!-- end-control-results -->

Windows 进程控制使用 2026-11-27 的原始 CPU 对照。23 项断言包括超时报告、已知训练树关闭、无关进程存活、launcher 退出后孤儿的发现与清理，以及创建时间不匹配的 PID 复用识别。子测试 `eval_timeout_reported` 的状态 FAIL 是测试有意触发的超时，`eval_timeout_kills_whole_tree` 与 `unrelated_process_survives_eval_timeout` 均通过。原件包括 taskkill 输出和被控进程的身份文件。[原始对照](validation-v2-cpu-windows-002/original/validation-v2-cpu-windows-002.json) · [原始文件索引](validation-v2-cpu-windows-002/origins.json)

`run_controls.py` 使用专用 venv 和任务独占输出目录。每个负向子进程将调用栈、实际退出码、输入 SHA256 和异常阶段写入该目录。检查点变异从同 SHA 的原始中断 checkpoint 制作，固定源文件按只读方式打开。缓存配对固定同一训练配置和输入，每组首次启动使用空的 MIOpen 内核缓存、用户数据库和 COMGR 缓存，下一个独立进程复用同一组目录。受控 OOM 只设置当前进程的 PyTorch allocator 限额。每次记录的耗时包括子进程启动、模型载入和训练，Windows 系统显存峰值未采集。

原生 Windows 重跑时，使用同一包锁的 venv，准备已验 SHA 的模型、数据、样图及 11 月中断权重。将实际路径传给 `--model`、`--datasets`、`--sample` 和 `--source`，把 `--harness` 指向随附的 validation-v3 目录。`--root` 选择尚未使用的新目录。每次重试另取目录。

```powershell
& 'C:\r22a7\venv\Scripts\python.exe' -B .\run_controls.py --root C:\pr24-controls-001
```

在报告根目录执行 `python -B 07_audit/controls/verify_controls.py` 可离线重算。完整复制的收据保留原始字节；`redacted/` 中的派生副本将 Windows 用户目录前缀替换为 `%USERPROFILE%`。相应 `origins.json` 列出原件与公开副本的字节数、SHA 和替换次数。Windows 超时 fixture 与测试入口在 `timeout-tools/`，其 `common`、`process_ownership`、`supervise_case`、`supervisor_runtime` 等依赖与历史 validation-v3 同 SHA。[超时测试](timeout-tools/cpu_process_tests_v2.py) · [配对与专项脚本](run_controls.py) · [历史训练工具](../../05_amp/tools/validation-v3/)

### 自行生成可续训的负向测试输入

原始中断源由训练进程在第 3 个 epoch 保存，监督器复制并核对 SHA 后终止该次拥有的进程树。审阅者可使用 Ultralytics 发布的 YOLO26n、COCO8 和包内的训练工具，在自己的原生 Windows RX 9070 XT 上生成独立输入；下例在报告根目录运行。`$model` 和 `$datasets` 按本机缓存修改，包锁、原始模型、样图及各自 SHA 见训练附件。复造权重的序列化时间与运行信息可与原件不同，后续试验显式传入本机生成的 SHA。

```powershell
$py = 'C:\r22a7\venv\Scripts\python.exe'
$model = 'C:\pr24-inputs\yolo26n.pt'
$datasets = 'C:\r22a7\datasets'
$sample = 'C:\r22a7\venv\Lib\site-packages\ultralytics\assets\bus.jpg'
$env:YOLO_CONFIG_DIR = 'C:\pr24-replay\settings'
$env:PYTORCH_HIP_ALLOC_CONF = 'pinned_use_hip_host_register:True'
$env:YOLO_AUTOINSTALL = 'false'
$env:PYTHONNOUSERSITE = '1'
& $py -c "import sys; from ultralytics import settings; settings.update(dict(datasets_dir=sys.argv[1], weights_dir=sys.argv[2]))" $datasets (Split-Path $model)
$gpu = & $py -c "import torch; print(next(i for i in range(torch.cuda.device_count()) if torch.cuda.get_device_properties(i).gcnArchName.split(':')[0]=='gfx1201'))"
& $py -B .\05_amp\tools\validation-v3\supervise_case.py --model $model --data coco8.yaml --sample $sample --epochs 5 --batch 1 --workers 0 --precision amp --device $gpu --nbs 1 --interrupt-epoch 3 --out-dir C:\pr24-replay\resume-001
if ($LASTEXITCODE -ne 0) { throw 'The supervised interrupted/resumed run did not complete.' }
$source = 'C:\pr24-replay\resume-001\interrupted-source.pt'
$fingerprint = (Get-FileHash -Algorithm SHA256 $source).Hash.ToLower()
& $py -B .\07_audit\controls\run_controls.py --root C:\pr24-replay\negative-001 --model $model --sample $sample --datasets $datasets --source $source --expected-source-sha256 $fingerprint --only corrupt no-optimizer bad-epoch
```

三种输入均在独立工作目录中制作。损坏用例保留原文件的前 64 字节；缺 optimizer 用例只移除该键；非法 epoch 用例把计数设为 `train_args.epochs + 1` 并保留 optimizer。每个子进程调用原版 `YOLO(checkpoint)` 和 `train(resume=True)`。判读结合原始退出码、警告、调用栈和实际训练起点。[生成及采集代码](run_controls.py) · [离线判读](verify_controls.py)

大文件交接表保留每个 attempt 的权重角色、字节数、SHA 和本轮保留位置。三个变异可以共享同一份源 checkpoint，转存时可按 SHA 去重。审阅者可先用包内的小型收据复核，需访问原始中断权重时可按上述步骤独立生成，或等待原件转存获授权。[权重与工作副本](artifacts.tsv)
