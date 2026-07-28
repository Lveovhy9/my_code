# VHF 系统当前状态记录（2026-07-23）

本文档用于记录当前已经完成并验证过的稳定状态。后续如果优先做老师要求的功能，可以先不继续推进架构重构。

## 当前结论

- Windows 主控 GUI 和频点 GUI 当前都能正常运行。
- 香橙派后端当前链路可跑通：control server、cloud、pipeline、capture。
- pipeline 当前不是主要瓶颈：
  - `process_ms` 平均约 0.71 秒。
  - 正常运行时 `queue_wait_ms` 约 0.2 到 0.4 秒。
  - `pending_iq_files` 长期稳定在 0 到 1 附近时，不代表持续积压。
- `/api/status` 当前可用，`monitor=1` 约 300 ms，暂时不需要优化。
- Windows 实时界面状态来源已经收敛为后端状态：
  - SSE 正常时使用 `/api/events`。
  - SSE 断开时用 `/api/status` 兜底。
  - Windows 不再自行扫描 IQ、CSV 或 artifact 来推断实时状态。

## 已完成改动

### Windows GUI

- 主控 GUI 和频点 GUI 都已使用公共通信客户端 `orangepi_api_client.py`。
- 公共客户端负责：
  - base URL
  - token/header
  - HTTP 请求
  - JSON 编解码
  - SSE `data:` 行解析
  - artifact 下载
- GUI 自己仍然负责：
  - 线程
  - queue
  - Tkinter `after()`
  - 重连策略
  - 界面渲染
  - 按钮逻辑

### 香橙派 pipeline 指标

- `am解调算法/iq_watch_multi_am_pipeline.py` 已增加 pipeline 耗时日志：
  - `queue_wait_ms`
  - `process_ms`
  - `result`
- 日志格式包含：
  - `[PIPELINE_METRIC]`
  - `[PIPELINE_METRIC_SUMMARY]`

### pending 统计

- `scripts/orangepi_control_server.py` 中 `/api/status` 和 SSE 的 pending 统计已统一走 `build_pipeline_progress()`。
- 不再简单用 `capture_rows - pipeline_rows` 代表 pending。

### run_id 第一阶段

- `scripts/orangepi_control_server.py` 已增加 `run_id`。
- `/api/start` 会生成新的运行 ID。
- `/api/status` 和 SSE 顶层状态中可以看到当前 `run_id`。
- `run_id` 持久化位置：
  - `run/control_run_state.json`

### run_id 第二阶段

- 控制服务启动子进程时，会通过环境变量传递当前运行 ID：
  - `VHF_RUN_ID=<当前 run_id>`
- 涉及启动路径：
  - `/api/start`
  - `/api/start-capture`
  - `/api/restart`
- 只改了控制服务，不改 pipeline、capture、cloud 的业务逻辑。
- 当前阶段只是把“运行批次身份证”传给子进程，pipeline 还没有真正使用它写入结果。

## 最近一次验证状态

- 最终远端状态：`RUNNING`
- 最终 `run_id`：`run_20260723T083721_2198`
- 进程：
  - cloud PID：`16353`
  - pipeline PID：`16355`
  - capture PID：`16831`
- `operation_running=False`
- 本地 `scripts/orangepi_control_server.py` 已通过 `py_compile`。

## 已验证行为

- 停止后重新启动，会生成新的 `run_id`。
- 暂停采集后再恢复采集，`run_id` 保持不变。
- 正在启动时再次调用 `/api/start` 会被拒绝：
  - reason：`operation already running`
  - 已接受的那一轮 `run_id` 不会被重复覆盖。

## 暂时不继续做的内容

下面这些先暂停，等老师要求的功能完成后再继续：

- 不继续重构 GUI 架构。
- 不继续合并两个 GUI。
- 不继续优化 pipeline。
- 不继续改 YAMNet。
- 不继续改 cross-IQ。
- 不继续改 SSE 数据结构。
- 不继续改 artifact 下载逻辑。
- 不继续把 `run_id` 写入 CSV、IQ metadata、报警记录或界面。

## 后续可选下一步

如果之后继续推进链路身份标记，建议仍然一次只改一件事：

1. 让 pipeline 读取 `VHF_RUN_ID`。
2. 先只写入 pipeline 日志，不改 CSV、SSE、界面。
3. 验证 pipeline 日志中每条处理记录都带同一个 `run_id`。
4. 再考虑给每个 IQ 处理任务生成 `segment_id`。

这一步的目的不是立刻改变功能，而是为后续准确区分不同启动轮次的数据做准备。

## 待后续检查的问题

### 香橙派系统时间可能不正确

- 发现时间：2026-07-24。
- 当前先记录，不现场处理，因为香橙派设备暂时不在手边。
- 可能影响：
  - 后端日志时间戳。
  - SSE 推送中的时间显示。
  - Windows 实时检测日志中的“时间戳：频段：频点：状态”。
  - IQ 文件名、CSV 行时间、报警 artifact 时间。
- 后续检查建议：
  - 先查看香橙派 `date`、`timedatectl`、时区和 NTP 同步状态。
  - 确认系统时区是否为 `Asia/Shanghai`。
  - 如果没有联网或 NTP 不可用，再考虑手动同步时间。
  - 修复前不要把日志时间异常误判为 pipeline 或 GUI 问题。
