# Traccar 上报字段（0.3.8）

采用 OsmAnd HTTP 表单协议。优先使用 Traccar Position 原生字段或通用属性键；RTK 没有通用原生枚举或完整质量字段，其余以自定义位置属性发送。

依据：[OsmAnd 官方协议](https://www.traccar.org/osmand/)、[官方解码器](https://github.com/traccar/traccar/blob/master/src/main/java/org/traccar/protocol/OsmAndProtocolDecoder.java)、[Position 模型](https://github.com/traccar/traccar/blob/master/src/main/java/org/traccar/model/Position.java)。当前上游将其他表单参数自动识别为数字、布尔或字符串，存入 `attributes`。本次不依赖 JSON 上传，也无需修改服务端协议配置。

## 原生字段和通用属性键

| 字段 | 含义 |
| --- | --- |
| `timestamp` | 有位置时为 GNSS UTC；无定位遥测为采样时的系统 UTC；发出时为 ISO 8601 毫秒格式 |
| `lat` / `lon` | 当前选用的真实位置；无定位遥测省略 |
| `valid` | 有效位置为 `true`；无定位遥测请求中为 `false` |
| `accuracy` | 只在采用软件 RTK 时填写，单位 m，等于 `sqrt(σN²+σE²)`；不是实测误差或 95% 误差半径 |
| `status` | Traccar 标准属性键；本项目自定义枚举 `FIX` / `FLOAT` / `GGA` / `NO_FIX`，最后一种表示无定位遥测，不声称这是 Traccar 内置 RTK 枚举 |
| `sat` | 当前选用定位的参与卫星数；无定位遥测省略 |
| `satVisible` | 接收机 GSV 可见卫星去重数，不重复计算同一星座/PRN 的多信号；未知时省略 |
| `hdop` | 同时刻接收机 GGA 的 HDOP；不是米制精度，不由标准差换算 |
| `speed` / `bearing` / `altitude` | 保留现有速度、航向和高度语义；未知项省略 |
| `motion` | 当前运动判定；无定位遥测省略，使用停止周期不代表车辆已确定静止 |
| `deviceTemp` | 设备温度，°C；未知或过期时省略 |

GGA 回退时省略 `accuracy`，不能拿被拒绝或过期的 RTK 标准差当作 GGA 精度。服务端 Position 的默认 accuracy 可能显示 0，这不代表 GGA 零误差。

`status` 位于每条位置的 `attributes` 中，不改变 Traccar 设备本身的在线/离线状态。

## 自定义定位与 RTK 诊断

| 字段 | 类型 / 单位 | 含义 |
| --- | --- | --- |
| `positionSource` | 字符串 | `rtk_fix` / `rtk_float` / `gga`；无定位遥测为 `none` |
| `fixQuality` | 数字 | 当前位置的 NMEA 质量码；软件 FIX=4、FLOAT=5，GGA 保留接收机质量码，无定位遥测为 0 |
| `telemetryOnly` | 布尔 | `true` 表示只有非位置数据，正常位置报文为 `false` |
| `timestampSource` | 字符串 | `gnss` 或 `system`，说明采样时间来源 |
| `telemetryTime` | UTC 字符串 | 无定位遥测的系统采样时间，ISO 8601 毫秒格式；即使服务端沿用旧定位时间，仍可确定遥测的采样时刻 |
| `rtkEnabled` | 布尔 | 是否配置启用软件 RTK |
| `rtkUsed` | 布尔 | 此位置是否实际采用软件 RTK；判断是否使用 RTK 应优先看它或 `positionSource` |
| `rtkState` | 字符串 | 原生求解器状态，如 `fix`、`float`、`no_rtk`、`waiting_solution`、`error`、`disabled` |
| `rtkQuality` | 数字 | 最近原生解的 RTKLIB Q 码，如 1=FIX、2=FLOAT、5=SINGLE；未知时省略 |
| `rtkSigmaH` / `rtkSigmaV` | m | 最近原生解的水平合成标准差、垂直标准差；可以是被拒绝的结果 |
| `rtkSat` | 数字 | 最近原生解的卫星数 |
| `rtkRatio` | 数字 | 最近原生解的模糊度比值；不是精度或概率 |
| `rtkAge` | s | 最近原生解报告的基站差分龄期 |
| `rtkSolutionAge` | s | 距离上一次前进的有效解算历元被接收的时间 |
| `rtkSolutionFresh` | 布尔 | 解算更新年龄是否在配置的 `fix_timeout` 内；不等于通过全部质量门槛 |
| `rtkTimestamp` | UTC 字符串 | 最近原生解的 GNSS 历元；可能落后于当前 GGA |
| `rtkGgaTimeOffset` | s | 原生 RTK 历元减原始 GGA 历元；负值表示 RTK 落后，用于排查配对失败 |
| `ggaLat` / `ggaLon` | 度 | 原始接收机 GGA/RMC 组合定位坐标；仅在有位置报文且接收机定位有效时提供。坐标来自同历元 RMC，质量来自 GGA |
| `ggaTimestamp` | UTC 字符串 | 上述接收机定位的原始 GNSS 历元，不改成 RTK 历元 |
| `rtkLat` / `rtkLon` | 度 | 最近原生解的坐标，包括被拒绝的结果；仅在有位置报文时提供，须结合 `rtkTimestamp` 和采用状态判断 |
| `rtkGgaDistance` | m | 有效接收机定位与原生解的水平球面距离；仅在历元差≤1.5 s 且有位置报文时提供，不是对真值的误差 |
| `rtkGgaLimit` | m | 本次空间检查门槛：配置的 `rtk_max_gga_distance`（默认 30 m）＋接收机速度×历元差绝对值，速度从 knots 转为 m/s；速度未知则不加移动余量 |
| `rtkMsmAge` | s | 本机最近 MSM 观测的接收年龄 |
| `rtkFallbackReason` | 字符串 | 未采用软件 RTK 的原因；无回退原因为 `none` |
| `ggaValid` | 布尔 | 原始接收机 GGA/RMC 定位在采样时是否有效 |
| `ggaAge` | s | 原始接收机定位在采样时的更新年龄 |
| `ntripState` | 字符串 | 差分连接状态，如 `streaming`、`waiting_gga`、`retry`、`disabled` |
| `ntripAge` | s | 最近有效差分 RTCM 帧的接收年龄，与原生解的 `rtkAge` 分开 |
| `rtcmFrames` / `rtcmCrcErrors` | 数字 | 当前 USB 连接以来，本机 RTCM 有效帧数和 CRC 错误数；重连时可能重置 |

回退 GGA 时仍上报可用的原生诊断值，例如 `status=GGA`、`rtkUsed=false`、`rtkState=fix`、`rtkSolutionFresh=false` 可以同时成立，表示“最近求解器曾报告 FIX，但结果已过期，当前采用 GGA”。不能只用 `rtkState` 或 `rtkSigmaH` 判断当前定位来源。

上述双坐标、`ggaTimestamp`、距离和门槛在 0.3.8 中新增，不存在于 2026-11-22 本次路测的 0.3.7 历史记录中。空间偏差超限回退原因为 `RTK/GGA position disagreement`；无法取得有效接收机交叉检查时为 `RTK requires valid GGA cross-check`。这些保护同时用于位置选择和发给 NTRIP 的 GGA。无定位遥测不携带双坐标、距离或门槛；完整分析见 [路测漂移排查](RTK-ROADTEST-20261122.md)。

## 一致性和补传

- 每个采样点使用与定位选择相同的 RTK 状态快照，避免选点和诊断字段分别读取不同历元。
- 所有质量、年龄、布尔和连接状态在采样入队时冻结；补传不会替换为发送时的新状态，也不会修改旧队列已有字段。
- 无定位遥测在冷启动时立即采样，之后按 Traccar `stopped_interval` 调度；丢失定位后从上次 Traccar 采样计算此间隔，定位恢复立即采样。调度使用单调时钟，不受系统 UTC 校时影响。系统时钟遥测不推进位置的 GNSS 去重水位，校时回拨时仍可入队。
- 因此接收到历史点时，`rtkSolutionFresh=true` 只代表当时新鲜，需结合该点原始 `timestamp` 判断时间。
- 未知值省略，不发送 `None`、NaN 或 Infinity；没有 RTK 时不伪造精度、ratio 或质量码。
- 仅白名单字段上报，不包含 NTRIP 账号、密码、服务器反射错误或配置内容。APRS 报文格式保持原样。

## 无定位遥测的服务端处理

无定位报文包含可用温度及上述诊断字段，但不发送 `lat`、`lon`、`sat`、`motion`、`speed`、`bearing`、`altitude`、`hdop` 或 `accuracy`。不会将旧坐标或零坐标包装为新定位；没有温度时省略 `deviceTemp`，状态仍按期发送。最近求解器的 `rtkSigmaH` 等诊断可能保留，但 `rtkUsed=false`、`positionSource=none`、`status=NO_FIX` 明确表示没有采用它。

OsmAnd 解码器允许缺省经纬度，并通过 `getLastLocation` 标记为过期位置（[6.6 解码器](https://github.com/traccar/traccar/blob/v6.6/src/main/java/org/traccar/protocol/OsmAndProtocolDecoder.java)）。后续服务端处理可能关联最后已知坐标或时间，不能把地图上的旧位置当成本次重新定位；遥测时间看 `telemetryTime`。服务端如配置过滤过期/无效数据，需确认这类遥测仍会保存；HTTP 2xx 本身不是数据库属性入库的证明。

## 验证

原有 56 项测试及新增字段测试覆盖：FIX/FLOAT/GGA 语义、原生 accuracy 仅用于实际 RTK 位置、过期和未知字段、可见卫星去重、凭据不泄露、HTTP 表单编码、同一状态快照和队列重开后仍保留原始属性。人工数据只发往环回测试服务器；实机验证仅使用真实定位上报。

测试机自然采样的 FLOAT 点已包含 `status=FLOAT`、`accuracy=1.689`、`rtkSigmaV=2.639`、`rtkQuality=2`、`rtkSat=7`、`rtkAge=1.0`、`rtkRatio=1.0` 和其余可用诊断，HTTP 返回 200、队列清空；启动时 GGA 点省略 accuracy。此验证证明客户端报文与接收响应正常，未使用服务端管理员 API 核实数据库属性或自定义服务端过滤规则。

2026-11-22，0.3.7 本地回归共 75 项：74 项通过，1 项 FreeBSD 原生解算器测试因缺少目标环境而跳过。新增覆盖无接收机冷启动、无定位温度与诊断报文、丢定位后的停止周期、立即恢复位置、系统时间与 GNSS 时间交错/回拨及跨重启队列恢复；环回 HTTP 集成测试验证无定位期间继续入队、断网补传及定位恢复。随后在目标机 `10.0.9.1` 运行含原生解算器测试的全部 75 项测试，全部通过；PHP 语法检查通过。已安装 0.3.7，包完整性校验通过，运行配置保持不变。

实机在无有效位置（`position stale`）时，于北京时间 2026-11-22 16:28:49 采集首条遥测：温度 40.1°C、`status=NO_FIX`、`valid=false`、`positionSource=none`、`telemetryOnly=true`、`timestampSource=system`，含 GGA/RTK/NTRIP 状态，未含坐标、速度、航向、高度、运动判定、HDOP、位置精度或定位卫星数字段。随后状态显示 HTTP 200、队列为 0。停止周期仍为原配置 120 秒；后续 SSH 连接中断，未取回第二周期记录，未核对真实服务端数据库中的属性。

安装包为 `dist/pfSense-pkg-Traccar-0.3.7.pkg`，SHA256：`ebf24ea9ad5b748d1bd32291114e008e83e4aa85ded9f62c9a7f0d132ab017c3`，本地副本与目标机一致。升级前旧包和运行配置临时备份位于目标机 `/tmp/pftracker-deploy-0.3.7/backup/`。

同日合并远端后，使用提交 `6cee519` 重新构建并部署 0.3.7，纳入 macOS 元数据过滤和 Dashboard DOCTYPE 检查。目标机全部 77 项测试、包完整性、Dashboard（含已启用组件）及五页原生渲染检查通过；包中元数据文件为 0，已安装 Python 文件与该提交一致，运行配置未变。

部署前补查到连续无定位遥测，系统 UTC 时间戳间隔约 119–120 秒，HTTP 200、队列为空，补足此前未完成的周期观察。部署后北京时间 16:41:57 的新遥测为 `NO_FIX`、温度 43.1°C、无坐标字段，HTTP 200、队列为空。

最新 `dist/pfSense-pkg-Traccar-0.3.7.pkg` SHA256：`fae58803ce642433de047c6f55dd7e7d79319e92b6d5fff7ea7ed859636a6346`；取代上述首次构建产物，旧产物保存在本地 `dist/rollback/pfSense-pkg-Traccar-0.3.7-before-6cee519.pkg`，目标机部署备份目录为 `/tmp/pftracker-deploy-6cee519/backup/`。
