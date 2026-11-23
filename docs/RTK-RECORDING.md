# RTK Debug USB 录制（0.3.9）

> 换电脑交接更新：2026-11-23（北京时间）。本文件同时保存本会话结论与操作交接；现场状态以下文最后一次实机检查为准，本次文档整理没有重新连接设备或改变配置。继续工作先看文末“本会话交接”。

入口：Services → Traccar GPS → RTK 与 MSM → Debug 调试录制（USB）。

| 配置 | 默认值 | 含义 |
| --- | --- | --- |
| `debug_recording` | 关闭 | 开启原始输入录制，与是否采用 RTK 坐标无关 |
| `debug_usb_device` | `/dev/gpt/TRACCAR_DEBUG` | 已有 FAT 分区，支持 GPT/FAT 标签或 `/dev/daNpN`；现场使用 `/dev/gpt/VEHICLE_BACKUP` |
| `debug_record_mb` | 128 MiB | USB `pftracker-debug` 目录的总文件预算，范围 8–4096 MiB，不自动删除旧文件 |

需要启用 MSM 输出并填写有效 NTRIP 账户。软件 RTK 已启用时复用它的差分连接；软件 RTK 关闭时单独建立一条只供录制的 NTRIP 连接，继续使用接收机原始 GGA。两种模式均不增加 USB 读取进程。基站差分仍受服务方的有效 GGA 要求约束；本机有载波观测但尚无有效 GGA 时，可能先只有移动站记录，状态页分别显示两路记录数量。

## 信号条件

检查 CRC 通过的移动站 MSM4/5/6/7 卫星掩码、信号掩码和单元掩码。至少一个星座存在观测单元才允许录制；只收到空 MSM 不触发录制。不是以 RTK FIX 或接收机已定位为条件，因此弱信号、FLOAT、GGA 无效时的真实观测仍有机会保留，供排错使用。

某星座报告空观测时立即取消该星座的信号标记；所有星座为空则暂停。没有新观测时，信号标记最多保留 5 秒；USB 接收机断开立即清除。暂停后不再接受新录制数据，之前已采集的少量尾部缓冲仍会刷盘。窗口开关不改变生产 RTK 采用策略，也不制造定位点。

## USB 与容量

- 每约 10 秒，后台线程短时挂载到 `/mnt/traccar-debug`，写入 USB 根目录下的 `pftracker-debug/`，同步并卸载。不开启启动挂载或 fstab 依赖，不格式化、自动修复磁盘。
- 与本机备份程序共用 `/var/run/vehicle-backup.lock`，另有录制专用锁。读取现有 crontab 中该备份任务的分钟/小时，提前30秒至计划分钟结束主动让出USB，避免其非等待式锁调度被录制抢占；不修改备份脚本或计划。备份运行时暂存内存，备份结束后重试。其他程序已经挂载该设备时不接管其挂载点。服务异常中断遗留的录制专用挂载，经设备和文件系统验证后可卸载重试。
- 必须验证设备和 FAT 挂载后才创建录制目录/文件。USB 缺失、忙碌、挂载失败或写入失败不会改写到挂载点下的系统盘目录。
- 总录制预算默认 128 MiB，同时要求写入后至少剩余 32 MiB。达到任一限制暂停刷盘，不清除旧录制或备份文件。用户取回并清理旧录制后自动重试。
- 接收队列最多约 4 MiB，另有一个最多约 4 MiB 的待写批次。存储故障持续过久会丢弃新记录，并明确累计 `dropped_records`；有丢弃的录制不可视为无损记录。队列、磁盘等待都不阻塞定位和上报线程。
- 文件先写为 `.partial`，同步后改名 `.rtkcap`。成功文件不会被重复追加；断电可能遗留 `.partial`，不自动删除它们。异常断电/拔盘仍可能损坏 FAT，正常卸载不能代替存储硬件的断电保护。

状态页显示等待信号、缓存、录制、存储错误、本次写入字节、两路记录数、文件名、最近写入和丢弃计数。统计按服务启动重置；容量预算计算的是 USB 目录内所有文件，不随服务重启重置。

## 保存的数据与格式

按一次进程启动生成唯一 `capture-UTC-ID` 前缀，分片名为 `capture-UTC-ID-000001.rtkcap`。每条记录为网络字节序 `!dBI`（8 字节单调时间、1 字节来源、4 字节长度），紧随原始负载。

| 来源 | 内容 |
| --- | --- |
| 0 | 移动站 CRC 通过的完整 RTCM，包括 MSM、广播星历等 |
| 1 | NTRIP 解码后的 CRC 通过的完整 RTCM，包括基站 MSM、1005/1006 等；不含 HTTP 登录请求 |
| 2 | 原生解算器 CSV 输出，软件 RTK 关闭或尚无解时可以缺少 |
| 3 | 校验通过的接收机 NMEA，含 GGA/RMC 及其他有效语句 |
| 4 | JSON 元数据：格式版本、UTC/单调时间锚点、白名单配置、解算配置、预置星历说明、分片与丢弃计数 |
| 5 | JSON 诊断：接收机定位、采用来源、回退原因、原生解、NTRIP 状态、RTCM/CRC 统计及解算器重置事件 |

不保存 NTRIP 用户名、密码、APRS Passcode、HTTP 认证请求头或完整运行配置。录制仍包含真实位置，应按定位隐私资料保护。

每次信号恢复时，可预置近期缓存的非 MSM RTCM（最多 128 条，最长 2 小时），帮助重放获得星历和基站元数据；预置帧放在会话开始时刻，原始接收时间逐条保留在 `bootstrap` 元数据中。不会预置旧 MSM 观测。后续实际观测保留原始单调接收时间。CRC 失败的 RTCM、校验失败的 NMEA 不作为解算输入录制，诊断保留错误计数；这不是串口逐字节取证工具。

## 取回与重放

关闭录制、待后台完成卸载后，取回 USB 的 `pftracker-debug` 目录。不要在录制运行中由其他程序强制卸载 USB。

在独立 FreeBSD 环境，使用同版本源码与原生解算器重放一个运行批次：

```sh
PYTHONPATH=src python3.11 tools/replay-rtk.py /path/to/pftracker-debug \
  --run capture-20261122T000000Z-exampleid --seconds 600 \
  --profiles baseline,dynamics --output replay.json
```

`--run` 使用文件名去掉最后的 `-000001.rtkcap` 部分；目录只有一个运行批次时可以省略。也支持单个 `.rtkcap` 或旧 `.bin` 文件。多批次不能按单调时间直接合并，工具要求明确选择。

现有重放工具按原始相对到达间隔发送来源 0/1，忽略 NMEA/CSV/诊断，遇到丢弃计数会警告。它不自动恢复捕获配置、解算器重启和其他应用事件；这些保存在元数据中供进一步复现。对实际漂移排查，应同时检查 GGA/原生解及对应时间，不能只用重放的 FIX 占比评价精度。

## 验证

自动化覆盖空 MSM、非空单元、多个星座清空、5 秒超时、接收机断开、双路原始时序、元数据和凭据排除、USB 不存在/未验证挂载拒绝落盘、预算/剩余空间限制、失败重试、缓冲有界及多分片重放。环回集成测试验证：关闭软件 RTK 时接收并保存两路输入，随后模拟无卫星并停止生成分片；不向真实服务器发送模拟位置。

## 10.0.9.1 部署记录

2026-11-22 已部署 0.3.9，并通过 Web 页面的保存处理路径开启 `debug_recording=true`，设置设备为 `/dev/gpt/VEHICLE_BACKUP`、预算 128 MiB。运行配置与 pfSense 持久配置一致，其余设置与升级前一致，包括现场已经启用的软件 RTK。

- 目标 pfSense 全部 **97 项测试通过**，包含原生解算器测试。配置页、RTK 页、状态 JSON、其余原生页面及已启用 Dashboard 组件检查通过。Web 保存拒绝 7 MiB 的非法预算，拒绝时运行配置没有改变。
- 在真实 USB 上写入无定位内容的独立自检文件，fsync、卸载、重新挂载读回完全一致；随后只删除该自检文件并卸载。原有 `recovery/`、`diagnostics/` 保留。验证持有备份锁时录制写盘被阻止；代码另主动避开该任务的计划启动窗口，不修改备份任务。
- 开启后连续观察约 15 秒：移动站 RTCM 帧数从 153 增至 230，但所有 MSM 卫星数为 0，录制文件数/字节数/丢弃数全部为 0。最终状态为 `waiting_signal`，没有存储错误，USB 没有遗留挂载。
- 安装文件与构建源码逐字节一致，包完整性检查通过，无 macOS 元数据。Traccar 最近 HTTP 200、队列 0。

现场没有真实卫星观测，因此尚未验证真实道路上的双路录制；双路录制、信号消失与恢复条件由环回/单元测试覆盖，USB 持久写入另作实盘验证，不把模拟数据写入实际轨迹服务器。

安装包 `dist/pfSense-pkg-Traccar-0.3.9.pkg`；本机与目标机 SHA256：`90c056f4871db4a0d51d149b5fdbb1ef42bd11eab4c78c8ca6e97a04adbc5230`。

升级前 0.3.8 包、运行配置、pfSense XML 备份在目标机权限 0700 的 `/conf/traccar/rollback-0.3.9-20261122/`。回退时需要恢复相应旧配置，旧版不接受新增的三个 Debug 参数。该备份含账户资料，不能公开分发。隔离构建/测试目录为 `/tmp/pftracker-deploy-0.3.9/`。

## 本会话交接（2026-11-23 整理）

### 目标与已完成状态

用户先要求排查车载软件 RTK 严重漂移，再要求部署可配置的异常位置保护，最后要求开发 USB 调试录制、部署并打开开关。这些开发与部署已完成；尚未完成的是用真实路测录制确定软解异常根因，以及当前 RTKLIB 与 demo5 的同输入对比。

| 项目 | 已确认的信息 |
| --- | --- |
| 项目仓库 | `https://github.com/ytlzq0228/pfsense_traccar` |
| 本机工作目录 | `/Users/liziqi/Projects/pfsense_traccar`；换电脑后路径可不同 |
| pfSense SSH | `admin@10.0.9.1`；本机原会话可用密钥登录，新电脑需具备相应 SSH 权限 |
| 现场平台 | pfSense CE 2.9.2 快照，FreeBSD 16 / amd64，Python 3.11；早期文档中的 2.9.0 是此前验证平台 |
| Traccar | `https://traccar.ctsdn.com:4343/` |
| 本项目设备 | 唯一标识 `BI1FQO-SK-PF`，服务器 deviceId=189；LC76G＋RTKLIB |
| 对照设备 | 唯一标识 `BI1FQO-SK`，服务器 deviceId=188；用户说明为 LC29H 硬件 RTK |
| 射频连接 | 两台设备共用双频天线，经功分器分别接收 |
| 已部署版本 | 0.3.9，包路径和 SHA256 见上节 |
| 最后确认开关 | `debug_recording=true`、`rtk_enabled=true`、MSM7、230400 baud |
| Debug 存储 | `/dev/gpt/VEHICLE_BACKUP`；USB 根目录 `pftracker-debug/`；128 MiB 上限、32 MiB 空间保留 |
| 最后实机状态 | `waiting_signal`；录制 0 字节/0 文件/0 丢弃；Traccar HTTP 200、队列 0，USB 未遗留挂载 |

开始排查时用户已关闭软件 RTK，0.3.8 部署保留关闭状态；后来只读检查发现用户已将 RTK 打开，0.3.9 部署保留该状态。不要根据旧对话把当前 RTK 再关闭或宣称它仍关闭。继续处理时先读取最新状态。

原会话提供过临时 Traccar API token；**不将 token 写入文档、源码、安装包或 Git**。新电脑需要访问服务器历史数据时使用用户另行提供的有效凭据，不从此文档推测凭据。

### 漂移调查结论

- 2026-11-22 路测，18:00:32 起关闭软解后改用纯接收机定位，用户观察到轨迹恢复正常。
- 本次复核的 **3,799 个有效位置**在 pfSense 本地日志和服务器中的坐标完全一致，排除了这些点在上传或服务端存储时被改坏。早先提及的 3,808 条不作为最终有效位置计数；应排除无定位遥测。
- 17:14:58 的软件 FIX：6 星、水平标准差 0.210 m、ratio 4.5。与前一秒 GGA 相距约 187.4 m；对参考轨迹作约 1 秒相对时间对齐后，仍偏离约 180.5 m，前后 GGA 仅相差数米。FLOAT 同样出现严重偏离。
- 参考设备存在约 1 秒的有效相对时间偏差，仅由轨迹估计，不能断定是时钟错误。其历史报文没有硬件 FIX/FLOAT 状态，因此对照设备不能被当作所有时刻都正确的厘米级真值。
- 共用天线不等于原始观测完全一致。本项目使用 LC76G 的 L1 单频解算；接收机跟踪、载波质量、测量时序和算法仍不同。不能把单频本身当作百米错误的充分解释。
- 当前固定上游提交为 `180043ee24b6d2b168f98b64be15f69d50046b1a`。其 `valpos()` 后验残差超限只记录异常，仍返回通过；本会话还核查到 demo5 对应代码保留类似行为。因此这不是已证实的唯一根因，也不能保证改为返回失败就会解决。
- 目前优先排查“异常观测/模型不匹配导致 FLOAT 带偏，部分历元进一步错误固定”，但这仍是假设。上次路测没有保存双路 RTCM，无法补做逐历元因果验证。详细统计见 [路测漂移排查](RTK-ROADTEST-20261122.md)；此前 dynamics、周跳/半周状态调查见 [RTK 稳定性记录](RTK-STABILITY.md)。

### 0.3.8 保护及时间戳结论

0.3.8 已增加 `rtk_max_gga_distance`：默认 30 m，Web 可修改为 1–200 m，最终现场保持 30 m。要求有效的接收机 GGA/RMC 组合定位，历元差≤1.5 s，并检查：

```text
水平距离 ≤ rtk_max_gga_distance + speed_knots × 1852 / 3600 × abs(epoch_delta)
```

超限回退 GGA；无法交叉检查时拒绝采用 RTK。位置上报和 NTRIP GGA 共用门槛。新增双坐标、各自原始历元、距离与门槛诊断，不改写或外推坐标。它是粗大偏差保护，不能保证精度或证明错误固定已解决。字段说明见 [Traccar 字段](TRACCAR-FIELDS.md)。

上报携带原始 GNSS 时间戳，SQLite 入队时冻结，事后补传不替换为发送时间。实际服务器样例：2026-11-22 北京时间 **18:07:55.000** 的位置在 **18:15:14.348** 才被接收，`fixTime` 和 `deviceTime` 仍为 18:07:55，`serverTime` 单独记录到达时间。无定位 `NO_FIX` 遥测使用系统采样时间，不能当作新轨迹点。

### RTKLIB 对比方案讨论

本会话查阅的 demo5 措施包括新恢复卫星的 AR filter、滤波收敛后再进行整数固定、最少固定卫星数、不同卫星组合以及观测残差剔除。尤其应评估当前 L1、`eratio1=300` 配置下的收敛与固定时机。参数需要按实际接收机和同一段数据验证，不能直接照搬其他接收机的最佳值。

参考资料：

- [demo5 与标准 RTKLIB 的差异](https://rtkexplorer.com/downloads/rtklib-code/documentation-of-differences-between-rtklib-demo5-and-rtklib-2-4-3/)
- [demo5 手册](https://rtkexplorer.com/pdfs/manual_demo5.pdf)
- [demo5 解算源码](https://github.com/rtklibexplorer/RTKLIB/blob/demo5/src/rtkpos.c)
- [作者的移动设备对比与正反向 combined 验证](https://rtklibexplorer.wordpress.com/2020/01/25/rtklib-benchmarking-versions-2-4-2-2-4-3-and-demo5/)

PPK 正反向解算可用来交叉验证部分错误 FIX，但不能直接用于实时上报。**本会话没有迁移到 demo5，也没有完成两分支对比。** 现有 `tools/replay-rtk.py` 的 profiles 主要比较当前求解器配置；它尚未自动完成 demo5 构建、参数适配或两分支误差评估。迁移原生二进制还必须同步更新构建与来源标识，不能把 demo5 标记成旧的固定提交。

### 代码与工具位置

| 文件 | 作用 |
| --- | --- |
| `src/pftracker/recording.py` | 信号门控、有界缓冲、时序分片、元数据、USB 挂载/同步/卸载、预算与备份互斥 |
| `src/pftracker/service.py` | 唯一 USB 读取处录入移动站/NMEA；关闭 RTK 时的独立 NTRIP；状态和诊断采样 |
| `src/pftracker/rtk.py` | 基站和原生解录制、重置事件；原有空间一致性保护 |
| `src/pftracker/config.py` | 三个 Debug 配置的默认值与验证 |
| `package/files/usr/local/pkg/traccar.inc` | Web Debug 配置字段 |
| `package/files/usr/local/www/services_traccar.php` | 配置保存、录制状态/计数/错误展示 |
| `tests/test_recording.py` | 录制/存储故障与环回双输入测试 |
| `tests/test_replay.py`、`tools/replay-rtk.py` | 分片读取、运行批次选择及相对到达时间重放 |
| `tools/render-web-test.php`、`tools/test-web-render.py` | pfSense 原生页面保存/渲染验证；CLI 测试辅助文件不安装到 Web 目录 |
| `tools/build-package.py` | 在兼容 FreeBSD 环境构建安装包 |

已发现并处理的现场细节：FreeBSD `mount_msdosfs` 需要分别传递 `-o noatime -o nosuid -o noexec`，组合成单个逗号参数在这台设备上失败。实盘验证和最终安装包已使用正确参数。原 USB 备份通过 `lockf -t 0` 抢锁，不等待，因此录制除共享锁之外还主动避开其计划时段。

### 换电脑时必须携带的内容

2026-11-23 整理时，仓库 HEAD 为 `494c829`（0.3.8），**0.3.9 改动尚未提交或推送**。仅在另一台电脑拉取远端仓库，不会获得本会话新增功能。应先提交并同步，或完整复制当前工作区；本次文档请求未执行 Git 提交/推送。

特别注意以下三个文件当时仍为未跟踪文件，单独执行普通 `git diff` 无法带走它们：

- `src/pftracker/recording.py`
- `tests/test_recording.py`
- `docs/RTK-RECORDING.md`（本文件）

其余修改包括 README、配置/版本文件、Service/RTK 接入、Web 字段/状态以及重放/测试工具，以 `git status --short` 为准。

`dist/` 被 Git 忽略。安装包需要单独复制，或者从目标机 `/tmp/pftracker-deploy-0.3.9/dist/` 取回并核对前述 SHA256；目标机 `/tmp` 在重启后可能消失。当前 Mac 的 `/tmp/pftracker-roadtest-20261122/` 保存了先前的私有 Traccar 导出、本地日志副本和分析脚本，既不在 Git 中也不保证长期存在；若要保留历史证据，需另行安全迁移所需数据文件，不要把其中凭据文件打包进仓库。

### 下一次继续处理的顺序

1. 确认新电脑拿到完整 0.3.9 工作区，核对当前设备版本、最新状态与持久开关；不把本文件的最后状态当作实时状态。可读取 `/var/run/traccar-status.json`，无需打印含凭据的完整运行配置。
2. 在有实际卫星观测的路测中确认 `recording.signal=true`、文件数/字节数增长、来源 0 与 1 的记录都增长，并检查 NTRIP 是否 streaming、是否出现 `dropped_records`。当前只验证过空 MSM 不录制、环回双输入以及 USB 实盘读写，尚欠这一步真实道路验证。
3. 同步保留 LC29H 的原始 GNSS 历元、坐标和 FIX/FLOAT 状态，记录明显漂移发生的时间。不能仅用上传接收时间做对齐。
4. 结束后关闭录制并确认卸载，复制全部相关 `.rtkcap` 分片和必要的 `.partial` 证据。按同一 `capture-UTC-ID` 批次整理；检查元数据中的丢弃计数、实际配置、bootstrap 及重置事件。
5. 先复现当前求解器输出，再对比 demo5 或针对性验证策略。检查基站 1005/1006 坐标稳定性、MSM 历元配对、锁定/半周/周跳标志、相位/伪距残差及错误固定的起点。比较坐标偏差、错误 FIX 次数、连续性与恢复时间，不能仅以 FIX 比例提升作为成功。

容量讨论时给出的未压缩估算为约 **0.3–1 MB/分钟**，按 1 MB/分钟预算一小时约 60 MB；这尚不是实测录制速率。230400 baud、8N1 的本机串口理论上限约 1.38 MB/分钟，另有 NTRIP 和录制元数据。详细原生 trace 可在离线重放时生成，当前没有持续向 USB 输出高详细度 trace。

后续修改的基本测试命令：

```sh
# 本地 Python 测试；没有原生环境时会跳过对应测试
PYTHONPATH=src python3 -m unittest discover -s tests -v

# 在隔离 FreeBSD 源码目录验证，避免覆盖生产文件
PYTHONPATH=src PFTRACKER_RTKLIB=/usr/local/libexec/pftracker-rtkrcv \
  python3.11 -m unittest discover -s tests -v
```

部署、开启录制和保留现有配置已经获得用户授权并完成；新的路测原始数据分析是后续工作。本次换电脑交接只更新文档，没有重新部署、切换开关、改动 USB 文件或提交代码。
