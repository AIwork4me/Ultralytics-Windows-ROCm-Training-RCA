# MIOpen 的实际加载、源码谱系与冷缓存

在 RX 9070 XT / gfx1201 上，本项目的主 venv 算子进程和两个独立冷缓存进程均枚举到已加载的 MIOpen.dll，大小为 519,806,464 字节，SHA256 为 `f9312c3e646f5f871d30abfcb310cc5f7137499511e20e5e4b68d82d49a40cb6`。算子进程通过 `EnumProcessModulesEx` 读取本进程的模块路径，随后计算该文件散列。本轮主 venv 重新读取 SDK 包的安装 RECORD，文件的实际散列和大小与 RECORD 一致。[主 venv 算子收据](../03_ops/primitives-002/primitives.json) · [冷缓存 A](miopen-cold-v1-001/cold-a/worker.json) · [冷缓存 B](miopen-cold-v1-001/cold-b/worker.json) · [本轮 SDK 文件核验](../00_preflight/current/sdk-record.json)

父分支原有的轮包审计打开了 SHA256 `b11baad94242690642f95687993f200fe9ef27fcdbe34e2bbf4605e0407599f0` 的 `rocm-sdk-libraries`。该制品 URL、版本、大小与本卡 47 包锁一致。ZIP 成员 `_rocm_sdk_libraries/bin/MIOpen.dll` 具有上述相同大小和散列，版本串为 `3.6.3.25f28906`。此处复用的是同一发布物的字节身份。本卡的执行证据来自上述三个 gfx1201 进程。[父分支轮包审计原件](source/parent-wheel-audit.json) · [本卡运行包锁](../01_packages/lock-gfx1201-nightly.json)

SDK core 同包 TheRock 清单 SHA256 为 `473ca17ee5ee5dcb0e212f5d40c8149199c809069be75a53914caf9b82235cda`，本轮用安装 RECORD 再验。清单记录 TheRock 构建 `1e21477a5ca2ac34ffcf4e80b2955e46ddaa9f09`，`rocm-libraries` 固定在 `25f289067ec511edef52696ed9dc02bb75d77cb2`，该条目 patches 为空。ROCm #13437 合入提交 `f0a5d2664cf3334161f7b82c02dfcd2213988a8a` 是该 pin 的祖先。父分支 GitHub compare 观测到 ahead 1074、behind 0，在包含这两提交的本地 Git 仓库执行以下命令返回 0。[TheRock 原始清单](source/installed-therock-manifest.json) · [Git 谱系记录](source/miopen-ancestry.log) · [ROCm #13437](https://github.com/ROCm/rocm-libraries/pull/13437)

```sh
git merge-base --is-ancestor f0a5d2664cf3334161f7b82c02dfcd2213988a8a 25f289067ec511edef52696ed9dc02bb75d77cb2
```

## 两次冷缓存正例

同一 47 包锁的独立干净 venv 在两个新 Windows 进程上各运行一次，CPU 头文件搜索路径按进程隔离，`INCLUDE` 为空，`VCToolsInstallDir` 指向隔离目录。两次运行分别创建各自的 MIOpen 内核、用户数据库、系统数据库及 COMGR 缓存目录，四个目录运行前的文件清单都为空。BatchNorm 输入形状为 `[20, 100, 35, 45]`，输出和权重、bias 梯度有限。日志中的 HIPRTC 成功记录覆盖 BatchNorm 前向与反向。该实验能验证隔离设置下的行为，源码 fallback 分支是否实际命中仍缺少直接插桩。[冻结采集脚本](cold-tools/) · [缓存、原始日志哈希与编译行号](miopen-cold-v1-001/summary.json)

| 运行 | 执行 PID | 总耗时（秒） | 成功编译总数 | 其中 BN 成功数 | 进程退出 / 遗留 |
| --- | ---: | ---: | ---: | ---: | --- |
| cold-a | 3732 | 64.125 | 15 | 6 | 0 / 0 |
| cold-b | 9788 | 56.687 | 15 | 6 | 0 / 0 |

每个目录下的 `stderr.raw.gz` 可无损解压为当时的 `stderr.raw`。离线复验会重算两份原始 stderr 的 SHA256，并对照汇总中每条成功 HIPRTC 调用的原始行号和内容。[cold-a 原始日志](miopen-cold-v1-001/cold-a/stderr.raw.gz) · [cold-b 原始日志](miopen-cold-v1-001/cold-b/stderr.raw.gz) · [复验脚本](../03_ops/verify_foundation.py)

## pre-fix 尝试与因果范围

Stable 10.2 的独立 47 包环境使用官方制品和专用缓存。该次尝试进入 BN forward，子进程超过 180 秒预算，终止后退出码 1，外层收据退出码 2，已登记的所属进程无遗留。运行时没有采到旧 MIOpen、COMGR、HIPRTC 的预期模块散列，也没有记录 `missing type_traits`。保留原判 `INCONCLUSIVE`。本组能证明修复前后差异的因果负对照为 **`CONTROL_UNAVAILABLE`**。[完整分类与未满足的门禁](prefx-bn-control-001/control.json) · [实际工作进程](prefx-bn-control-001/child/worker.json) · [子进程 stderr](prefx-bn-control-001/child/stderr.raw) · [外层退出](prefx-bn-control-001/supervisor/state.json)

同机后来的 Stable 10.2 基础复核使用旧 MIOpen `2a3a026c…`，在两个独立冷缓存上各记录 6 次成功 BN HIPRTC 编译。旧环境元数据与分支关系本身不足以推断特定机器必现编译错误。两次成功属于 Stable 的另一次运行。[Stable 后续验证记录](stable102-foundation-003/verification.json) · [旧版官方归档成员](prefx-bn-control-001/inputs/official-stable-archive-identity.json)

`runner.redacted.zip` 随附 pre-fix 采集程序。为隐藏工作机账户，替换其中 `REUSED-SOURCE.json` 的绝对 home 前缀，并重新计算该元数据在内部 `MANIFEST.json` 的大小和 SHA。其余 ZIP 成员的解压字节，包括所有执行代码，均与原始工具相同。完整原 ZIP 在 WSL 项目留存至审阅完成，原始字节转存及访问待授权。原始退出、raw、选用的包锁、安装记录及源码审查字节未修改。[制品源路径和原始散列](sources.tsv) · [采集程序副本](prefx-bn-control-001/runner.redacted.zip) · [运行输入原件](prefx-bn-control-001/inputs/)
