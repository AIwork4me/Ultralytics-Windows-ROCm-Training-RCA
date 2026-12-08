# 在原生 Windows 重放训练

本包的训练入口、矩阵和验收器来自父提交 `6565026e88ad2fde3da485a4d262568e5eda2569`。下例创建新的 attempt，已保存的原始命令在各模型的命令目录；detect-n 命令在其旧 preflight 目录。每个训练进程的子命令、PID、工作目录均在对应 envelope 中。[模型顺序及冻结 SHA](plan.json) · [训练命令](commands/) · [detect-n 命令](../00_preflight/detect-n/native-detect.command.json)

使用原生 Windows Git 与 CPython 3.12 专用 venv。按父分支执行手册和 47 包锁准备 venv、官方模型和数据缓存。官方模型发布于 Ultralytics assets v8.4.0。数据缓存应包含 coco8、coco8-seg、cityscapes8、depth8-png、imagenet10、coco8-pose 和 dota8。权重和数据都可按逐文件清单核对。把样图 bus.jpg 与 SHA 对上后再执行。[安装和包锁](../01_packages/README_zh.md) · [权重](../00_preflight/current/official-weights.json) · [数据](../00_preflight/current/datasets.json) · [样图](../00_preflight/current/sample.json)

以下为 PowerShell 示例。从 evidence 提交的检出目录启动，另用一个空目录检出父提交，让原 runner 在 envelope 中记录正确的 Git SHA。可将示例目录替换为本机路径。所选 GPU 序号从两张可见设备的属性读取。

```powershell
$evidenceRepo = (Get-Location).Path
$src = 'C:\pr24'
git clone --no-hardlinks $evidenceRepo $src
if ($LASTEXITCODE) { throw 'Create a new source checkout first' }
git -C $src checkout --detach 6565026e88ad2fde3da485a4d262568e5eda2569
if ($LASTEXITCODE) { throw 'Frozen parent unavailable' }
$py = 'C:\r22a7\venv\Scripts\python.exe'
$lock = 'C:\r22a7\lock-gfx1201-nightly.json'
$weights = 'C:\r24d08\inputs\weights'
$data = 'C:\r22a7\datasets'
$sample = 'C:\r24d08\inputs\bus.jpg'
$out = 'C:\pr24-replay'
$env:PYTORCH_HIP_ALLOC_CONF = 'pinned_use_hip_host_register:True'
$env:YOLO_CONFIG_DIR = "$out\settings"
$env:PYTHONNOUSERSITE = '1'
$env:PYTHONIOENCODING = 'utf-8'
$env:YOLO_AUTOINSTALL = 'false'
$env:YOLO_OFFLINE = 'true'
Remove-Item Env:\CUDA_VISIBLE_DEVICES,Env:\HIP_VISIBLE_DEVICES,Env:\GPU_DEVICE_ORDINAL,Env:\ROCR_VISIBLE_DEVICES -ErrorAction SilentlyContinue
& $py -m pip check
if ($LASTEXITCODE) { throw 'pip check failed' }
& $py -c "from ultralytics import settings; import sys; settings.update(dict(weights_dir=sys.argv[1],datasets_dir=sys.argv[2],runs_dir=sys.argv[3],sync=False))" $weights $data "$out\yolo-runs"
$dev = & $py -c "import torch; ids=[i for i in range(torch.cuda.device_count()) if torch.cuda.get_device_properties(i).gcnArchName.split(':')[0]=='gfx1201' and '9070 XT' in torch.cuda.get_device_name(i)]; assert len(ids)==1; print(ids[0])"
& $py -B "$src\scripts\r22a7_gfx1201\preflight.py" --wheel-lock $lock --device-index $dev --out "$out\preflight.json"
if ($LASTEXITCODE) { throw 'Physical preflight failed' }
& $py -B "$src\scripts\r22a7_gfx1201\run_case.py" run --model yolo26n-depth --phase train --preflight "$out\preflight.json" --wheel-lock $lock --sample-image $sample --out-root "$out\cases" --device $dev --epochs 3 --batch 1 --workers 0 --timeout-seconds 900
```

更换 `--model` 即可按矩阵运行其他 ID。runner 自行选择该模型的分辨率并设置 `amp=True, seed=0`，Ultralytics 的默认 `nbs=64`。实际训练参数由每份 `ultralytics/train/args.yaml` 记录。重放可能得到不同的 checkpoint 文件 SHA，像素复查需要绑定所用 attempt 自己记录的 SHA。

`capture.py` 是实机采集脚本原件，`plan.json` 与其同目录。depth 子命令读该次训练的 child_result，先重算指定权重的 SHA 和字节数，再在同一张卡上预测并统计整幅图的像素。以下示例绑定刚完成的 depth attempt。

```powershell
$tools = "$evidenceRepo\reports\r22a7-gfx1201\R22A7-GFX1201-20261208\execution"
New-Item -ItemType Directory "$out\stage" -Force | Out-Null
Copy-Item "$tools\capture.py","$tools\plan.json" "$out\stage"
$script = "$out\stage\capture.py"
$attempt = Get-ChildItem "$out\cases\yolo26n-depth" -Directory | Sort-Object Name | Select-Object -Last 1
$cfg = Get-Content "$($attempt.FullName)\config.json" -Raw | ConvertFrom-Json
foreach ($kind in 'best','last') {
    & $py -B $script depth "$($attempt.FullName)\child_result.json" $kind $sample $cfg.imgsz $dev "$out\pixels-$kind.json"
}
```

`confirm_inputs.py` 在每个 attempt 的原工作目录和对应 settings 下重放 `YOLO(权重名)`，记录模型实际打开的 ckpt_path，并与官方 SHA 对照。这份旁证补充原 runner 的 `NOT_LOCALLY_IDENTIFIED` 字段。包内保留了原字段。[当期环境及输入收据](../00_preflight/current/)

## 历史专项的复跑环境

复跑八例中断续训或五尺寸官方 depth 配方时，在本报告根目录打开 Windows PowerShell。下面的片段设置两个示例共用的变量。将模型与数据路径指向已按清单核验的本机缓存，为本次复跑选择新的输出目录。历史协调器使用 ordinal 0，命令会先核实设备名与架构。[环境与输入准备](../01_packages/README_zh.md) · [七套数据](../00_preflight/current/datasets.json)

```powershell
$pack = (Get-Location).Path
$py = 'C:\r22a7\venv\Scripts\python.exe'
$models = Join-Path $env:USERPROFILE 'models\ultralytics\v8.4.0'
$datasets = 'C:\r22a7\datasets'
$sample = 'C:\r22a7\venv\Lib\site-packages\ultralytics\assets\bus.jpg'
$replay = 'C:\pr24-historical-replay-001'
$env:YOLO_CONFIG_DIR = Join-Path $replay 'settings'
$env:PYTORCH_HIP_ALLOC_CONF = 'pinned_use_hip_host_register:True'
$env:PYTHONNOUSERSITE = '1'
$env:PYTHONIOENCODING = 'utf-8'
$env:YOLO_AUTOINSTALL = 'false'
$env:YOLO_OFFLINE = 'true'
& $py -B -c "import torch; p=torch.cuda.get_device_properties(0); assert p.gcnArchName.split(':')[0]=='gfx1201' and '9070 XT' in p.name, p"
if ($LASTEXITCODE) { throw 'The historical coordinator requires the RX 9070 XT at ordinal 0.' }
& $py -B -c "import sys; from ultralytics import settings; settings.update(dict(weights_dir=sys.argv[1], datasets_dir=sys.argv[2], runs_dir=sys.argv[3], sync=False))" $models $datasets "$replay\runs"
if ($LASTEXITCODE) { throw 'Could not configure replay settings.' }
```
