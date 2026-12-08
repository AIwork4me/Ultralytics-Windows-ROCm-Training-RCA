# 官方预训练 depth 微调配方

PyPI Ultralytics 8.4.214 的五个预训练尺寸都以 AdamW、lr0=0.0001、warmup_bias_lr=0.0001 在目标 gfx1201 上训练。每项为 depth8、imgsz=384、3 轮、batch=1、workers=0、seed=7731、nbs=1、真实 FP16 AMP。每例 12 批损失有限，96 次目标 GPU FP16 激活，均有有效权重更新。每份 best 另在新进程用 FP32 重载 bus.jpg，按训练时的 checkpoint SHA 和固定图像 SHA 对齐。每次实际统计原始网络的 9,216 个像素和后处理的 874,800 个像素，两种输出均有限且有空间变化。[官方配方原文](https://github.com/ultralytics/ultralytics/blob/20da7d2f5d9de4184ba317fc63aaee21161975a0/docs/en/tasks/depth.md#L162) · [执行记录索引](archive-index.json)

| 模型 | 有效更新 / 尝试 | 溢出跳步 | best 后处理最小值 | best 后处理最大值 |
| --- | ---: | ---: | ---: | ---: |
| [n-depth](../05_amp/models/yolo26n-depth.json) | 6 / 12 | 6 | 2.516903 | 19.182367 |
| [s-depth](../05_amp/models/yolo26s-depth.json) | 8 / 12 | 4 | 2.933907 | 26.354408 |
| [m-depth](../05_amp/models/yolo26m-depth.json) | 8 / 12 | 4 | 4.082299 | 25.858887 |
| [l-depth](../05_amp/models/yolo26l-depth.json) | 9 / 12 | 3 | 4.420763 | 18.396437 |
| [x-depth](../05_amp/models/yolo26x-depth.json) | 10 / 12 | 2 | 3.076242 | 16.893345 |

每行对应一个官方配方训练 attempt 和一个独立重载进程。模型记录中含实际优化器、有效更新数、输入及 best/last 大小和 SHA、样图 SHA、输出形状、NaN/Inf 计数、范围与张量摘要。范围专项对历史官方配方的 best 做了验证。验证只覆盖单张固定图像上的短训链路。附件保存首个历史生命周期审计文件及其更正版本，后者修正了报告中标量与列表的处理，训练收据保持原有数值。下载并转存权重后可重复实机读回；CPU 离线复核按采集时记录的逐像素统计重算结论。[完整训练与像素收据](receipts.zip) · [像素采集程序](tools/diagnose_depth.py) · [权重清单](../05_amp/checkpoint-inventory.tsv) · [复核命令](../05_amp/README_zh.md)
