# 训练环境的包来源与安装

本轮原生训练沿用 `C:\r22a7\venv\Scripts\python.exe`。历史算子与该解释器一致。两轮 MIOpen 冷缓存测试另用 `C:\r22a7\clean-train-001\Scripts\python.exe`，在该环境单独核查 47 个运行包的版本和安装制品散列。两者的运行包锁 SHA256 均为 `12030c2c69e0c1e9b43de5f517ebc27994cdad38971ee6ebb83a6fc8c9088c6e`。[逐包 URL、版本、大小与 SHA256](lock-gfx1201-nightly.json) · [本轮环境收据](../00_preflight/current/) · [冷缓存环境的安装清单](clean-train-install-001/installation.json)

| 组件 | 锁中版本 |
| --- | --- |
| Python | CPython 3.12.10，Windows x64 / cp312 |
| torch / torchvision | `2.16.0a0+rocm10.3.0a20261116` / `0.30.0a0+rocm10.3.0a20261116` |
| rocm、SDK core / libraries / gfx1201 | `10.3.0a20261116` |
| Ultralytics | PyPI `8.4.214`，wheel SHA256 `d3288d08f903a3ad848f5a66142210b27bbfbfd1ab35eab45bebed0503815037` |

2026-11-27 的 Nightly 索引采集保留完整 gzip 压缩原文、候选矩阵，以及在 Windows 上用 pip metadata 对选定版本执行解析的命令和输出。`rocm` 本身以 sdist 发布，锁中另外 46 个制品为 wheel。安装前逐件与本地缓存比对，47/47 通过。[索引原文](discovery/wheel_discovery.json.gz) · [候选矩阵](discovery/candidate_matrix.json) · [解析作业](resolve-002/spec.json) · [Windows 缓存逐包验收](training-install-001/lock-audit-files.json)

主训练 venv 的原始安装命令、包装进程退出码和日志均在 `training-install-001`。首次纯离线安装 `rocm` sdist 时，隔离构建环境无法取得 `setuptools>=70.2.0`。原版安装器按其内置逻辑使用 PyPI 补充构建依赖，保留本地已验 AMD 制品并安装成功，外层退出码 0。日志保留两次尝试。[原命令](training-install-001/spec.json) · [外层原始输出](training-install-001/stdout.raw) · [安装输出脱敏副本](training-install-001/install_official.redacted.log) · [退出状态](training-install-001/state.json)

独立冷缓存 venv 使用离线安装，核对 47 个锁定运行包以及额外的 pip、wheel 后共 49 个包。它的三条安装/检查命令均退出 0，`pip check` 返回 `No broken requirements found.`。安装清单保留实际版本、输入制品散列和逐命令输出名。[安装记录](clean-train-install-001/installation.json) · [构建工具锁](clean-train-install-001/install-tooling-lock-v1.json) · [pip check 原件](clean-train-install-001/pip-check.stdout.raw)

`sources.tsv` 给出每个历史附件在 WSL 项目归档内的相对位置、原件及发布副本的字节数和 SHA256。`redacted-user-profile` 只把安装日志单个 Windows 用户缓存前缀换为 `C:/Users/<profile>`，保留原编码和换行。完整安装日志由提交者本地留存至审阅完成，审阅者访问或转存原件待授权。索引的 `gzip-lossless` 项可解压还原原始字节。官方依赖的下载地址和制品大小在包锁中，复现者可以按 SHA 检查下载结果。[附件与转存索引](sources.tsv) · [跨记录复验工具](../03_ops/verify_foundation.py)
