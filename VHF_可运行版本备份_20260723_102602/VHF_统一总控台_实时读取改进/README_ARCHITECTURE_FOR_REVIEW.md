# VHF 香橙派实时监测系统架构说明

本文档用于给外部模型或工程师做架构评审。请优先阅读本文，而不是直接阅读旧的实验流水账 README。

当前目标不是做一个离线算法 demo，而是做一个可以落地演示的 VHF 干扰监测系统：

- 香橙派 3B 连接 RTL-SDR，负责采集 IQ、解调、YAMNet/报警模型推理、保存结果、提供 HTTP API。
- Windows 电脑作为上位机，负责可视化控制、频点配置、状态显示、报警记录查看、报警 IQ 回传后的时频图查看。
- 监测频段为航空 VHF 118-136 MHz，按 2 MHz 带宽分组轮询采集。

## 当前部署信息

### Windows 本地项目

```text
D:\Users\13685\Desktop\my_code\VHF_统一总控台_实时读取改进
```

主要入口：

```text
run_orangepi_upper_control.bat
orangepi_upper_control.py
```

频点配置界面来自：

```text
D:\Users\13685\Desktop\my_code\VHF框架\vhf_frequency_gui.py
```

### 香橙派项目

```text
/home/orangepi/vhf_realtime_control_center_20260707
```

当前 API 地址：

```text
http://192.168.99.170:8787
```

主要服务端文件：

```text
scripts/orangepi_control_server.py
scripts/realtime_monitor.env
scripts/start_realtime_monitor.sh
scripts/start_capture_only.sh
scripts/stop_realtime_monitor.sh
scripts/clear_runtime_data.sh
rtl_iq_capture_windows/rtl_iq_capture.py
rtl_iq_capture_windows/build_capture_plan_from_targets.py
am解调算法/iq_watch_multi_am_pipeline.py
am解调算法/yamnet_alarm_local.py
am解调算法/alarm_iq_artifacts.py
```

## 一句话架构

当前系统本质是：

```text
Windows GUI
  -> HTTP API 控制香橙派后台服务
  -> 香橙派启动 capture / pipeline / local cloud 三类进程
  -> capture 轮询采集 1 秒 IQ 文件
  -> pipeline 监听 IQ 目录，解调固定频点并运行 YAMNet
  -> CSV / JSONL / alarm artifact 落盘
  -> API 通过 status/events 把状态推回 Windows GUI
```

这还不是纯内存流式架构。当前主干仍是“文件队列式实时”：采集进程写 `.iq.part`，写完后改名为 `.iq`；pipeline 监听 `.iq` 文件并处理。

## 数据流

### 1. 频点配置

用户在 Windows 频点配置界面选择监测频点，例如：

```json
{
  "group_start": "118M",
  "group_width": "2M",
  "sample_rate": "2.048M",
  "duration": 5.0,
  "interval": 0.0,
  "gain": "30",
  "target_freqs": [
    "119.600M",
    "120.300M"
  ]
}
```

其中：

- `group_start=118M`：轮询起点。
- `group_width=2M`：每个采集频段宽度。
- `sample_rate=2.048M`：RTL-SDR 采样率，约覆盖 2 MHz。
- `duration=5.0`：一个频段一轮采 5 秒。
- `target_freqs`：要监测的固定频点。

配置会同步到香橙派：

```text
rtl_iq_capture_windows/target_freqs_auto_group.json
```

采集计划生成器会把目标频点映射到 2 MHz 分组。例如 119.600 MHz 属于 118-120 MHz，120.300 MHz 属于 120-122 MHz。

### 2. 轮询采集

采集脚本：

```text
rtl_iq_capture_windows/rtl_iq_capture.py
```

重要逻辑：

- 读取 capture plan。
- RTL-SDR 设备保持打开，多个 profile 之间尽量只切中心频率，不反复关闭/重开设备。
- 每个 2 MHz 分组采 5 个 1 秒 IQ 文件。
- 写入时先生成 `.iq.part`，写完后改名为 `.iq`，避免 pipeline 读到半截文件。

文件示例：

```text
live_group_118_000M-120_000M_fc119000000_fs2048000_g30_ppm0_..._seg000001.iq
live_group_118_000M-120_000M_fc119000000_fs2048000_g30_ppm0_..._seg000002.iq
```

文件名中包含：

- `fc119000000`：采集中心频率 119 MHz。
- `fs2048000`：采样率 2.048 MHz。
- `seg000001`：该 5 秒轮次中的第几个 1 秒窗口。

### 3. IQ 处理和解调

pipeline 脚本：

```text
am解调算法/iq_watch_multi_am_pipeline.py
```

当前主逻辑：

```text
监听 IQ 输出目录
  -> 发现完整 .iq 文件
  -> 从文件名解析中心频率和采样率
  -> 根据 target_freqs_auto_group.json 选择落在当前 2 MHz 采集频段内的固定频点
  -> 对这些固定频点做 AM 解调
  -> 输出 WAV
  -> 对 WAV 跑 YAMNet + 自训练报警模型
  -> 写入 CSV
  -> 跨 IQ 累计报警
  -> 如触发报警，生成 alarm artifact 供 Windows 回传/画时频图
```

当前默认解调方式：

```text
DEMOD_METHOD=sdr-narrowband
DEMOD_BANDWIDTH=10000
DEMOD_DECIM=32
DEMOD_DECIM_METHOD=moving-average
AUDIO_RATE=16000
```

含义：

- 参考 SDR++ 思路，不再对每个音频点做全频 FFT bin 抽取。
- 先把目标频点混频到基带附近。
- 做简单窄带低通/降采样。
- AM 包络检波。
- 输出 16 kHz WAV 给 YAMNet。

当前固定频点能量预检为关闭：

```text
FIXED_ENERGY_CHECK=0
```

含义是：不先判断固定频点有没有能量，直接强制解调固定频点并送 YAMNet。这是为了避免“无信号判断”漏掉真实干扰。

### 4. Unknown Scan

Unknown Scan 是可选功能：

```text
ENABLE_UNKNOWN_SCAN=0
UNKNOWN_SCAN_EVERY_N_FILES=5
UNKNOWN_IGNORE_KNOWN_HZ=50000
UNKNOWN_MIN_MARGIN_DB=12
UNKNOWN_MAX_FREQS=3
```

用途：

- 不只看配置里的固定频点。
- 每 N 个 IQ 对整个 2 MHz 频段做一次频率扫描。
- 找出距离已知频点足够远、能量明显高于噪声的未知候选频点。

当前默认关闭，因为它会增加额外计算和界面复杂度。需要时可在高级配置里开启。

### 5. YAMNet 和报警逻辑

模型路径：

```text
yamnet_1
my_yamnet_jam_model_v6
```

当前策略：

```text
每个 1 秒 IQ -> 解调成对应频点 WAV -> YAMNet/报警模型判断该段是否 Bad
```

跨 IQ 报警规则：

```text
ENABLE_CROSS_IQ_ALARM=1
CROSS_IQ_WINDOW_FILES=5
CROSS_IQ_BAD_RATIO=0.60
```

业务含义：

- 一个频段一次采集 5 个 1 秒 IQ。
- 这 5 个 IQ 对应 UI 上的 W1-W5。
- 同一个频点在同一轮 5 个窗口中，如果连续 Bad 达到 60%，即 3/5，则触发报警。
- UI 显示中的“连续 Bad”应该按当前 5 窗口轮次理解，不应该无限跨轮次累加。

### 6. 报警 IQ 回传和时频图

报警时，香橙派会保留对应 IQ 和 metadata，形成 alarm artifact。

Windows 上位机可以：

- 显示报警记录。
- 点击报警详情。
- 下载对应 IQ。
- 在 Windows 本机调用时频图处理器生成图像。
- 打开时频图详情窗口。

当前设计中，为避免连续报警导致频繁回传：

- 同一轮窗口内只应回传一次。
- 不应该每个 Bad 窗口都回传 IQ。
- 频点配置窗口中只展示已经准备好的报警记录，避免在 UI 线程里触发重下载/重画图。

## 进程模型

香橙派端由控制 API 管理几个长期/半长期进程：

```text
orangepi_control_server.py
  -> cloud      local_alarm_cloud.py
  -> pipeline   iq_watch_multi_am_pipeline.py
  -> capture    rtl_iq_capture.py
```

目前不是一个统一的大型守护进程，而是 HTTP 服务负责启动/停止多个脚本。系统已经开始向“后台服务 + 状态机”过渡，但仍保留脚本拼接痕迹。

当前状态机大致包括：

- `STOPPED`：全部停止。
- `SERVICE_ONLY`：仅控制/报警服务运行。
- `RUNNING`：采集和 pipeline 都在运行。
- `PAUSED_CAPTURE`：采集暂停，pipeline 继续追处理积压 IQ。
- `BUSY`：正在执行启动、停止、清空等后台操作。

## HTTP API

香橙派控制服务：

```text
scripts/orangepi_control_server.py
```

常用接口：

```text
GET  /api/health
GET  /api/status
GET  /api/status?logs=0
GET  /api/status?logs=0&monitor=1
GET  /api/status?logs=0&monitor=1&lite=1
GET  /api/events?logs=0&interval=1
GET  /api/events?logs=0&monitor=1&lite=1&interval=0.75
GET  /api/config
POST /api/config
POST /api/start
POST /api/start-capture
POST /api/stop-capture
POST /api/stop
POST /api/restart
POST /api/clear-runtime
GET  /api/alarm-artifacts/{event_id}
GET  /api/alarm-artifacts/{event_id}/download
GET  /api/alarm-artifacts/{event_id}/metadata
```

### 状态接口分层

现在有两类状态接口：

#### 完整状态

```text
/api/status?logs=0&monitor=1
```

会统计 IQ 文件数、CSV 行数、pipeline 进度、磁盘状态、报警产物等。信息完整，但在 IQ/CSV 文件很多时会变慢。

#### 轻量实时状态

```text
/api/status?logs=0&monitor=1&lite=1
/api/events?logs=0&monitor=1&lite=1&interval=0.75
```

只返回实时窗口需要的关键信息：

- 当前状态。
- capture/pipeline 进程状态。
- 当前采集频段。
- 当前处理频段。
- 频点 W1-W5 窗口结果。

最近一次优化后，频点配置窗口已经改用轻量推送，避免每条推送都触发完整状态扫描。

## Windows 上位机

### 主控窗口

文件：

```text
orangepi_upper_control.py
```

职责：

- 输入香橙派地址。
- 连接/刷新。
- 保存频点和配置。
- 启动监测。
- 暂停采集，让 pipeline 追平。
- 恢复采集，不重启模型。
- 全部停止。
- 清空历史。
- 显示实时推送摘要。
- 显示报警记录并打开时频图。

### 频点配置窗口

文件：

```text
D:\Users\13685\Desktop\my_code\VHF框架\vhf_frequency_gui.py
```

职责：

- 以 118-136 MHz、每 2 MHz 一个分区的形式配置频点。
- 每个分区显示：未配置、已配置、监测中、检测到信号、报警等状态。
- 每个频点可打开 W1-W5 实时窗口。
- 支持显示报警记录，并打开时频图详情。

频点实时窗口当前依赖：

```text
/api/events?logs=0&monitor=1&lite=1&interval=0.75
```

## 当前关键运行配置

文件：

```text
scripts/realtime_monitor.env
```

当前重点配置：

```text
SAMPLE_RATE=2.048M
SEGMENT_SECONDS=1
USE_CAPTURE_PLAN=1
FIXED_CHANNELS=auto
FIXED_ENERGY_CHECK=0
ENABLE_UNKNOWN_SCAN=0
MAX_SECONDS=1
WATCH_INTERVAL_SEC=0.1
READY_CHECKS=1
DEMOD_METHOD=sdr-narrowband
DEMOD_BANDWIDTH=10000
DEMOD_DECIM=32
AUDIO_RATE=16000
ENABLE_YAMNET=1
WARMUP_YAMNET_ON_START=1
WARMUP_PIPELINE_ON_START=1
ENABLE_CROSS_IQ_ALARM=1
CROSS_IQ_WINDOW_FILES=5
CROSS_IQ_BAD_RATIO=0.60
DELETE_NO_SIGNAL=1
ENABLE_LOCAL_CLOUD=1
```

## 当前已知痛点

### 1. 仍然是文件队列式实时，不是纯流式实时

当前实时性依赖：

```text
capture 写 IQ 文件 -> pipeline 发现文件 -> 解调/推理 -> CSV 落盘 -> API 读 CSV -> GUI 更新
```

优点：

- 容易调试。
- 每段 IQ 可追溯。
- 崩溃后不容易丢数据。

缺点：

- 文件系统和 CSV 会成为状态更新瓶颈。
- W1-W5 窗口可能出现跳变，而不是平滑逐秒变化。
- 旧文件很多时，状态统计容易变慢。

### 2. 控制服务仍在管理多个脚本

虽然已经有 HTTP API 和状态机，但底层仍是脚本进程拼接：

```text
control_server -> shell scripts -> capture/pipeline/cloud
```

这比正式工程中的单一守护进程更容易出现：

- 状态不同步。
- 子进程残留。
- 日志分散。
- 启停时序复杂。

### 3. UI 和后端状态耦合仍偏重

Windows GUI 需要理解不少后端细节：

- IQ 文件名里的频段和窗口号。
- W1-W5 的轮次。
- active_capture 和 active_processing。
- cross-IQ CSV 字段。
- alarm artifact 状态。

这让 UI 容易因为后端字段变化而失效。

### 4. 报警窗口语义容易混乱

业务上希望：

```text
同一个频点的一轮 5 个 1 秒窗口内，连续 Bad 达 3/5 才报警。
```

不能无限累计成 `连续 Bad: 180/3` 这种显示。

UI 现在已经朝“一轮窗口归零”的方向修，但这块仍需要重点评审，确认后端和前端的报警状态语义一致。

### 5. 多频点同频段处理仍可能拖慢

当一个 2 MHz 分组内有多个监测频点时：

- 同一个 IQ 文件需要解调多个频点。
- 当前 pipeline 支持 `DEMOD_WORKERS`，但并行度、CPU 占用、YAMNet 推理排队之间的平衡仍需评估。

香橙派算力有限，不能无限并行。

### 6. Unknown Scan 和固定频点监测的关系还没有完全产品化

Unknown Scan 能补导师提出的需求：干扰可能不刚好落在配置频点上。

但需要明确：

- Unknown Scan 的结果是否也要进入 YAMNet。
- Unknown 频点是否要在 UI 上临时显示。
- Unknown 报警是否要触发 IQ 回传和时频图。
- Unknown Scan 每 N 段执行一次是否足够。
- Unknown Scan 是否会影响主固定频点实时性。

### 7. 报警 IQ 回传和时频图生成仍偏临时

当前报警详情链路是：

```text
香橙派保存 alarm artifact
Windows 点击报警记录
下载 IQ/metadata
Windows 本地生成时频图
打开详情
```

需要进一步评估：

- 是否应该由香橙派直接生成缩略图。
- 是否应该 Windows 后台队列化生成，避免 UI 卡顿。
- 连续报警时如何限流。
- artifact 清理策略是什么。

## 已做过的关键优化和结论

### 1. SDR++ 风格窄带解调

原始做法偏 FFT-bin，后改成：

```text
mix to baseband -> narrowband low-pass/downsample -> AM envelope -> WAV
```

结论：

- 比原始逐频点 FFT 解调更适合香橙派。
- 对固定频点解调更直接。
- 对音频质量影响主要由 `DEMOD_BANDWIDTH` 和降采样方法决定。

### 2. RTL 设备复用

采集计划轮询时，优化为尽量保持 RTL-SDR 打开，只切中心频率，减少每个 profile 关闭/重开设备造成的延迟。

### 3. 启动预热

当前倾向使用全预热：

```text
WARMUP_YAMNET_ON_START=1
WARMUP_PIPELINE_ON_START=1
WARMUP_ALARM_ANALYSIS_ON_START=1
```

目的：

- 先加载模型。
- 先完成冷启动。
- 正式采集开始后减少第一批 IQ 的积压。

### 4. 轻量实时推送

频点实时窗口以前走完整状态接口，容易卡顿。现在改为：

```text
/api/events?logs=0&monitor=1&lite=1&interval=0.75
```

目的：

- 避免每次推送都数几千个 IQ 文件和大 CSV。
- 让 W1-W5 窗口尽量接近 1 秒节奏。

## 希望 Gemini 重点评审的问题

请重点从“能否变成可靠落地项目”的角度评审，而不是只看算法是否能跑。

### 问题 1：是否应该继续文件队列式实时，还是改成环形缓冲区

当前文件队列式实时比较稳，但状态刷新和实时窗口有天然延迟。

请评估：

- 继续使用 1 秒 IQ 文件作为队列是否合理。
- 是否应该引入环形缓冲区。
- 如果引入环形缓冲区，capture、demod、YAMNet、alarm artifact 应如何分层。
- 环形缓冲和保留报警 IQ 证据之间如何兼容。

### 问题 2：香橙派端是否应该重构成单一后台服务

当前是：

```text
control_server + capture进程 + pipeline进程 + cloud进程
```

请评估是否应改为：

```text
一个 vhf_monitor_daemon
  - 内部线程/任务管理采集
  - 内部队列传递 IQ block
  - 内部状态机
  - HTTP/WebSocket/SSE 对外提供控制和状态
```

需要给出迁移路线，最好能分阶段做，不要一次大改。

### 问题 3：实时推送应该用 SSE、WebSocket 还是轮询

当前使用 SSE：

```text
/api/events
```

请评估：

- SSE 对这个系统是否足够。
- 是否需要 WebSocket。
- 主控窗口和频点配置窗口是否应该共享一个推送连接。
- 如何避免多个 GUI 窗口同时订阅导致香橙派负载上升。

### 问题 4：报警状态和 UI W1-W5 的语义应如何统一

请明确建议：

- 后端应该输出怎样的结构，才能让 UI 不需要猜文件名。
- 每轮 5 个窗口如何标识 session/round。
- 同一频点跨轮次如何清零。
- `PENDING_BAD`、`NORMAL`、`ALARM` 应该如何显示。

### 问题 5：同频段多频点如何并行

当一个 2 MHz 频段内有多个监测频点，例如：

```text
119.600M
119.800M
```

请评估：

- 解调可以并行到几路。
- YAMNet 推理是否应该串行、批量或并行。
- 香橙派 3B 上推荐的并行度。
- 如何防止多频点导致采集积压。

### 问题 6：Unknown Scan 应该如何产品化

导师需求是：干扰可能不落在固定频点。

请评估：

- Unknown Scan 是否应作为独立低频任务。
- Unknown 候选是否要自动加入临时监测频点。
- Unknown 候选是否要解调并送 YAMNet。
- UI 上如何展示 Unknown 频点才不会干扰固定频点监测。

### 问题 7：报警 IQ 回传和时频图生成如何设计更稳

请评估：

- 时频图在 Windows 画还是香橙派画。
- 只回传 1 段 IQ 是否足够，什么时候需要回传 3 段。
- 连续报警如何限流。
- artifact 生命周期如何管理。
- UI 点击报警详情时应如何避免卡顿。

## 建议评审输出格式

请 Gemini 按下面格式输出：

```text
1. 当前架构最大风险
2. 最小改动可落地方案
3. 中期重构方案
4. 是否建议使用环形缓冲区，理由
5. 香橙派端状态机建议
6. Windows 上位机界面和通信建议
7. 多频点和 Unknown Scan 建议
8. 报警 IQ 回传和时频图建议
9. 按优先级排序的下一步任务清单
```

## 当前最希望得到的结论

我最需要判断的是：

- 现在这个“文件队列式实时 + HTTP/SSE 控制”的方案，是否足够作为毕业设计/演示项目继续完善。
- 如果要继续，下一步最值得做的是状态机整理、推送优化、多频点并行、还是环形缓冲区。
- 如果要改成环形缓冲区，应该从哪一层开始改，如何避免把当前能跑的系统改崩。
