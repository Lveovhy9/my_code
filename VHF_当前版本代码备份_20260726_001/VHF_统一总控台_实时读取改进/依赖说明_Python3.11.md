# Python 3.11 依赖说明

本项目按 Windows + Python 3.11 环境整理。代码本身不自带虚拟环境，建议队友合并时单独建一个 venv，避免和主软件已有依赖冲突。

## 推荐环境

- Windows 10/11，64 位
- Python 3.11.x，64 位
- pip 最新版
- 项目内已包含 RTL-SDR 运行所需 DLL：
  - `rtl_iq_capture_windows\rtlsdr.dll`
  - `rtl_iq_capture_windows\libusb-1.0.dll`
  - `rtl_iq_capture_windows\pthreadVC2.dll`

## 安装命令

在项目根目录执行：

```bat
py -3.11 -m venv .venv
.venv\Scripts\activate
python -m pip install --upgrade pip
pip install -r requirements-py311.txt
```

如果电脑上没有 `py` 启动器，也可以用：

```bat
python -m venv .venv
.venv\Scripts\activate
python -m pip install --upgrade pip
pip install -r requirements-py311.txt
```

## requirements-py311.txt

当前最简依赖为：

```text
numpy>=1.26,<2.0
tensorflow>=2.15,<2.17
librosa>=0.10,<0.11
soundfile>=0.12,<0.13
```

说明：

- `numpy`：IQ 数组处理、FFT、AM 解调等核心数值计算。
- `tensorflow`：加载 `yamnet_1` 和 `my_yamnet_jam_model_v6` 两个 SavedModel。
- `librosa`：读取和重采样解调后的 WAV 音频，供报警模型识别。
- `soundfile`：normal 数据集构建时读取完整解调 WAV，并写出训练切片 WAV。

`librosa` 安装时会自动安装它需要的间接依赖，例如 `scipy`、`numba`、`scikit-learn` 等。`soundfile` 被 normal 数据集构建脚本直接导入，所以这里显式写进 requirements。

## 标准库依赖

这些由 Python 3.11 自带，不需要 pip 安装：

- `tkinter`：总控台 GUI。
- `ctypes`：加载 RTL-SDR DLL。
- `http.server`、`urllib`：本地报警服务和上传。
- `csv`、`json`、`wave`、`argparse`、`pathlib` 等。

如果运行 `vhf_control_center.py` 时提示没有 `tkinter`，说明当前 Python 安装不完整，需要重新安装官方 Windows 版 Python，并勾选 Tcl/Tk。

## 快速验证

安装完成后，在项目根目录执行：

```bat
python -c "import numpy, librosa, soundfile, tensorflow; import tkinter; print('deps ok')"
python -m py_compile vhf_control_center.py iq_signal_judge.py rtl_iq_capture_windows\rtl_iq_capture.py am解调算法\iq_watch_multi_am_pipeline.py am解调算法\multi_channel_am_demod.py am解调算法\yamnet_alarm_local.py am解调算法\local_alarm_cloud.py am解调算法\build_normal_yamnet_dataset.py am解调算法\normal_dataset_collector_gui.py
```

第一条用于确认第三方库和 Tkinter 可导入；第二条只做语法检查，不会启动硬件采集或模型推理。

## 常见问题

### TensorFlow 安装失败

确认使用的是 64 位 Python 3.11，并先升级 pip：

```bat
python -m pip install --upgrade pip setuptools wheel
pip install -r requirements-py311.txt
```

### librosa 或 soundfile 读取音频失败

优先重新安装依赖：

```bat
pip install --upgrade --force-reinstall librosa soundfile
```

### 找不到 RTL-SDR 设备

这不是 Python 包依赖问题。需要确认：

- RTL-SDR USB 设备已插入。
- Windows 驱动已正确安装。
- 没有 SDR++、SDR# 或其他采集程序占用设备。
- 项目内三个 DLL 没有被删除。

## 合并建议

如果队友软件已有自己的 Python 环境，先对照 `requirements-py311.txt` 检查版本冲突。最稳妥做法是让队友软件通过子进程启动本项目的 `.venv\Scripts\python.exe`，这样 TensorFlow、librosa 等重依赖不会污染主程序环境。
