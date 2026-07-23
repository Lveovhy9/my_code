# VHF 统一总控台最简合并版

这个目录是从原始 `VHF\全流程rtl` 中抽出的最简运行项目，目标是方便和队友的软件界面合并。原始项目没有被移动或删除。

## 推荐入口

双击运行：

```bat
run_vhf_control_center.bat
```

等价命令：

```bat
python vhf_control_center.py
```

队友界面如果要集成，可以直接启动 `vhf_control_center.py`，或参考里面的三个子流程命令：

- 采集：在 `rtl_iq_capture_windows` 目录下运行 `rtl_iq_capture.py`
- 本地报警接收服务：在 `am解调算法` 目录下运行 `local_alarm_cloud.py`
- 监听/判信号/AM 解调/AI 报警流水线：在 `am解调算法` 目录下运行 `iq_watch_multi_am_pipeline.py`

## 必要文件结构

```text
VHF_统一总控台_干净项目
├─ run_vhf_control_center.bat
├─ vhf_control_center.py
├─ iq_signal_judge.py
├─ README_统一总控台.md
├─ rtl_iq_capture_windows
│  ├─ rtl_iq_capture.py
│  ├─ capture_plan_example.json
│  ├─ rtlsdr.dll
│  ├─ libusb-1.0.dll
│  ├─ pthreadVC2.dll
│  └─ iq_output
├─ am解调算法
│  ├─ iq_watch_multi_am_pipeline.py
│  ├─ multi_channel_am_demod.py
│  ├─ yamnet_alarm_local.py
│  ├─ local_alarm_cloud.py
│  ├─ build_normal_yamnet_dataset.py
│  ├─ normal_dataset_collector_gui.py
│  ├─ run_normal_dataset_collector_gui.bat
│  └─ auto_multi_am_output
├─ yamnet_1
│  ├─ saved_model.pb
│  ├─ variables
│  └─ assets
└─ my_yamnet_jam_model_v6
   ├─ saved_model.pb
   ├─ keras_metadata.pb
   ├─ variables
   └─ assets
```

## 每个必要文件的作用

- `vhf_control_center.py`：单窗口总控台。负责界面、启动采集、启动本地报警服务、启动监听流水线。
- `run_vhf_control_center.bat`：Windows 启动脚本，会设置 UTF-8 环境后运行总控台。
- `iq_signal_judge.py`：IQ 信号判定模块，输出 KEEP / NO_SIGNAL，并记录检测到的频点。
- `rtl_iq_capture_windows\rtl_iq_capture.py`：RTL-SDR IQ 采集脚本。
- `rtl_iq_capture_windows\capture_plan_example.json`：默认采集计划，总控台首次打开时会读取它。
- `rtl_iq_capture_windows\*.dll`：Windows 下访问 RTL-SDR 硬件需要的库。
- `am解调算法\iq_watch_multi_am_pipeline.py`：监听 IQ 文件、判信号、调用 AM 解调和报警识别的主流水线。
- `am解调算法\multi_channel_am_demod.py`：多频点 AM 解调，生成 WAV。
- `am解调算法\yamnet_alarm_local.py`：加载 YAMNet 和本地报警模型，判断 NORMAL / ALARM。
- `am解调算法\local_alarm_cloud.py`：本地 HTTP 报警接收服务，默认端口 `8765`。
- `am解调算法\normal_dataset_collector_gui.py`：Normal 训练数据可视化采集界面，已集成到总控台“训练数据”标签页。
- `am解调算法\build_normal_yamnet_dataset.py`：把 IQ 文件判信号、AM 解调、切片成 normal 类 WAV 训练样本。
- `am解调算法\run_normal_dataset_collector_gui.bat`：训练数据采集界面的独立双击入口，也可从总控台打开。
- `yamnet_1`：YAMNet SavedModel。
- `my_yamnet_jam_model_v6`：本地报警分类 SavedModel。

## 运行时自动生成的文件

这些文件不需要随项目合并，运行时会自动创建：

- `rtl_iq_capture_windows\iq_output\*.iq`
- `rtl_iq_capture_windows\iq_output\*.json`
- `rtl_iq_capture_windows\iq_output\capture_log.csv`
- `iq_detected_freqs.csv`
- `am解调算法\multi_am_pipeline_results.csv`
- `am解调算法\yamnet_alarm_results.csv`
- `am解调算法\local_alarm_events.jsonl`
- `am解调算法\auto_multi_am_output\*.wav`
- `am解调算法\yamnet_normal_dataset\normal\*.wav`
- `am解调算法\normal_dataset_demod_wav\*.wav`
- `am解调算法\normal_dataset_metadata.csv`
- `am解调算法\normal_dataset_detected_freqs.csv`

## Normal 训练数据采集

总控台新增了 `训练数据` 标签页：

- 点击 `启动数据集采集`：直接运行 `am解调算法\build_normal_yamnet_dataset.py`，日志会显示在当前页的 `数据集采集日志` 区域。
- 点击 `停止数据集采集`：停止正在监听/构建 normal 数据集的进程。
- 点击 `打开训练数据采集界面`：打开独立的详细参数界面。

独立详细参数界面对应：

```text
am解调算法\normal_dataset_collector_gui.py
```

独立双击入口也保留：

```bat
am解调算法\run_normal_dataset_collector_gui.bat
```

这个界面来自原项目的 normal 数据集构建流程，用于把 IQ 文件生成 YAMNet 继续训练所需的 normal 类 WAV 切片。它默认监听虚拟机共享目录：

```text
\\192.168.88.100\airband
```

虚拟机没开时不要启动采集；界面默认也不会自动统计共享目录文件数，避免 Windows 访问不可用共享路径时卡住。

默认勾选 `无信号后删除 IQ 和同名 JSON`。当 IQ 被判定为 `NO_SIGNAL` 且没有用于生成训练样本时，会同时删除：

```text
xxx.iq
xxx.json
```

两个文件会分别删除；即使 IQ 已经被其他进程先删掉，也会继续尝试清理同名 JSON。

## 合并时需要注意的固定路径

当前代码使用相对路径，核心根目录由 `vhf_control_center.py` 所在目录决定：

```python
ROOT_DIR = Path(__file__).resolve().parent
CAPTURE_DIR = ROOT_DIR / "rtl_iq_capture_windows"
MONITOR_DIR = ROOT_DIR / "am解调算法"
```

所以合并时建议保持上面的目录名不变。如果队友软件要改变目录结构，需要同步修改：

- `vhf_control_center.py` 顶部的 `CAPTURE_DIR`、`MONITOR_DIR`
- `vhf_control_center.py` 中 `--yamnet-path`
- `vhf_control_center.py` 中 `--alarm-model-path`
- `am解调算法\iq_watch_multi_am_pipeline.py` 默认的模型路径

## Python 依赖

项目按 Python 3.11 环境整理，详细安装步骤见：

```text
依赖说明_Python3.11.md
requirements-py311.txt
```

项目代码本身没有虚拟环境，依赖由当前 Python 环境提供。主要需要：

```text
numpy>=1.26,<2.0
tensorflow>=2.15,<2.17
librosa>=0.10,<0.11
soundfile>=0.12,<0.13
```

界面使用 Python 标准库 `tkinter`，采集使用项目内的 RTL-SDR DLL。

## 与队友界面合并建议

最稳妥的合并方式是先把整个目录作为一个子模块目录保留，由队友界面通过子进程启动：

```bat
python path\to\VHF_统一总控台_干净项目\vhf_control_center.py
```

如果要把功能嵌入到队友界面内部，可以只复用三个命令入口：

```text
rtl_iq_capture_windows\rtl_iq_capture.py
am解调算法\local_alarm_cloud.py
am解调算法\iq_watch_multi_am_pipeline.py
```

总控台当前默认参数包括：

- 采样率：`2048000`
- 中心频率：`120400000`
- IQ 格式：`cu8`
- 音频输出采样率：`16000`
- 本地报警服务：`http://127.0.0.1:8765/alarm`
- YAMNet 模型：`yamnet_1`
- 报警模型：`my_yamnet_jam_model_v6`
