# 八个跨进程中断续训

7 个 nano 任务和 detect-x 在单独的 5 轮训练中完成真实中断恢复。每例在第 3 轮保存后暂停此训练进程，保存一份带 SHA 的不可变 checkpoint 副本，并记录训练 PID、创建时间和进程树退出。新进程从同一 SHA 恢复，逐例验证已保存的 epoch=2、下一轮从 epoch=3 开始（均从 0 计数），完成第 4、5 轮后独立重载 best 做验证和 GPU 预测。以下更新数分别属于中断前后两个进程。[原始目录和 SHA 索引](archive-index.json) · [训练、中断和恢复日志](receipts.zip)

| 模型 | 中断前有效更新 | 恢复后有效更新 | 比对的优化器槽 | 比对的 EMA 张量 |
| --- | ---: | ---: | ---: | ---: |
| [detect-n](../05_amp/models/yolo26n.json) | 8 | 8 | 366 | 708 |
| [segment-n](../05_amp/models/yolo26n-seg.json) | 7 | 8 | 442 | 844 |
| [semantic-n](../05_amp/models/yolo26n-sem.json) | 11 | 8 | 184 | 364 |
| [depth-n](../05_amp/models/yolo26n-depth.json) | 7 | 8 | 265 | 528 |
| [classify-n](../05_amp/models/yolo26n-cls.json) | 33 | 24 | 119 | 236 |
| [pose-n](../05_amp/models/yolo26n-pose.json) | 6 | 8 | 498 | 879 |
| [obb-n](../05_amp/models/yolo26n-obb.json) | 10 | 8 | 414 | 792 |
| [detect-x](../05_amp/models/yolo26x.json) | 8 | 8 | 558 | 1,092 |

每例均比对 optimizer 非空槽（按 checkpoint 存盘精度转型）、GradScaler 状态、EMA 张量及更新计数、best fitness。其余键的存在只能证明序列化。scheduler 对象未存入 checkpoint，两个进程记录的逐步学习率分别与重建的调度序列一致。逐位比较连续训练、RNG 和未完成的梯度累积超出该覆盖范围。8 个受测模型在中断及恢复后均未留下已知归属进程。[状态审计源码](tools/audit_training_events_v1.py) · [采集训练器](../05_amp/tools/validation-v3/train_case.py) · [离线复核说明](../05_amp/README_zh.md)

## 在 Windows 上重跑

先在同一 PowerShell 窗口执行“历史专项的复跑环境”。以下命令依次运行 detect-n 及另外七例，使用全新的输出目录。每例在第三个 epoch 保存中断快照，再由独立进程恢复。detect-n 显式调用与后七例相同的审计器。[共用变量、设备与环境准备](../execution/README_zh.md#历史专项的复跑环境)

```powershell
$harness = Join-Path $pack '05_amp\tools\validation-v3'
$auditor = Join-Path $pack '04_resume\tools\audit_training_events_v1.py'
$one = Join-Path $replay 'resume-detect-n'
& $py -B "$harness\supervise_case.py" --model "$models\yolo26n.pt" --data coco8.yaml --sample $sample --device 0 --epochs 5 --interrupt-epoch 3 --imgsz 320 --batch 1 --nbs 1 --workers 0 --precision amp --timeout 3600 --out-dir $one
if ($LASTEXITCODE) { throw 'detect-n interruption or recovery failed.' }
& $py -B $auditor --events "$one\interrupted\case\training-events.jsonl" --resumed-events "$one\resumed\case\training-events.jsonl" --resumed-detail "$one\resumed\case\train-detail.json" --interrupted-envelope "$one\interrupted\envelope.json" --epochs 5 --interrupt-epoch 3 --out "$one\resume-audit.json"
if ($LASTEXITCODE) { throw 'detect-n state verification failed.' }
& $py -B "$pack\04_resume\tools\replay_public_plan.py" --root $replay --python $py --harness $harness --models $models --sample $sample --out "$replay\resume-seven"
if ($LASTEXITCODE) { throw 'See resume-seven\resume-matrix.json for the per-case results.' }
```

原始协调器固定核对采集计划 SHA256 `0b9cec611ac93ff47e6ea779beb078464c3efbccadcd535aee6a8ea3dc9122a2`。公开计划将历史路径中的账户名替换为 `REDACTED`。复跑入口使用该副本的 SHA256 `64803e92b8ce310d9c6489625a0f8a6fdd31592b846a0dcdf0cb4f8a5724a7c1`，随后调用归档协调器。它继续核对原审计器散列，训练命令使用调用者传入的实际目录。离线复算会逐字节对照工具旁的计划和 ZIP 原有的公开成员。[复跑入口](tools/replay_public_plan.py) · [公开计划](tools/resume-specialty-plan-v1.json) · [原采集协调器](tools/resume_coordinator_v1.py)
