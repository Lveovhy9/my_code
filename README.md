# VHF 航空频段干扰监测系统

这是 2026-07-29 的当前可运行源码备份。仓库保留 Windows 上位机、香橙派后端、RTL-SDR 采集、AM 解调、YAMNet 判定、报警 IQ 归档和 IQ 图形查看器所需的源码、配置、模型及 DLL。

仓库地址：<https://github.com/Lveovhy9/my_code>

## 当前目录

```text
my_code/
├─ VHF框架/
│  ├─ vhf_frequency_gui.py        Windows 主界面
│  ├─ monitor_points.json         当前生效的频段/频点配置
│  ├─ monitor_points_custom.json  上次自定义配置
│  └─ full_band_auto_118_136.json 118-136 MHz 自动轮询模板
├─ VHF_统一总控台_实时读取改进/
│  ├─ scripts/orangepi_control_server.py  香橙派 HTTP/SSE 控制服务
│  ├─ scripts/realtime_monitor.env        后端运行参数
│  ├─ rtl_iq_capture_windows/             RTL-SDR 采集和计划生成
│  ├─ am解调算法/                          解调、YAMNet 和报警流水线
│  ├─ yamnet_1/                           YAMNet SavedModel
│  ├─ my_yamnet_jam_model_v6/             干扰分类模型
│  ├─ orangepi_api_client.py              Windows 公共 API/SSE 客户端
│  └─ orangepi_control_urls.py            香橙派地址配置
├─ VHF-报警iq图/
│  └─ main.py                     报警 IQ 时频图/频谱图查看器
├─ VHF系统_PPT制作提纲_20260727.md  系统介绍与答辩材料提纲
├─ diagnose_orangepi_status.py     本地后端状态构建诊断
├─ requirements-windows.txt
├─ setup_windows.bat
└─ run_windows_gui.bat
```

三个主目录必须保持同级。`VHF框架/vhf_frequency_gui.py` 会按相对路径导入公共 API 客户端，并打开 `VHF-报警iq图/main.py`。

## 系统数据流

```text
Windows 频段配置
  -> /api/config
  -> 香橙派控制服务
  -> 生成 capture plan
  -> RTL-SDR 分段采集 IQ
  -> 能量检测 / AM 解调 / YAMNet
  -> 60% 窗口规则形成报警
  -> SSE 推送轻量状态和结果
  -> Windows 实时日志与频段状态

报警发生时：
香橙派保存报警 IQ artifact
  -> Windows 报警记录按需下载 IQ
  -> 打开详情时才绘制频谱和时频图
```

## 换一台 Windows 电脑

建议使用 64 位 Windows 10/11 和 Python 3.11。

1. 安装 Git 和 Python 3.11，安装 Python 时勾选 `Add Python to PATH`。
2. 克隆仓库：

```powershell
git clone https://github.com/Lveovhy9/my_code.git
cd my_code
```

3. 双击 `setup_windows.bat`。它会创建 `.venv` 并安装 GUI、频谱查看器所需依赖。
4. 双击 `run_windows_gui.bat`。
5. 在界面顶部选择香橙派地址。当前内置候选地址是：

```text
http://192.168.50.2:8787
http://192.168.177.170:8787
```

也可以在启动前覆盖地址：

```powershell
$env:VHF_CONTROL_URL = "http://新的IP:8787"
.\run_windows_gui.bat
```

报警详情依赖 `PySide6 + pyqtgraph + scipy`，已经写入 `requirements-windows.txt`。

### WinSCP

远程启动、停止、校时和清理脚本使用 WinSCP 命令行程序。当前代码默认位置是：

```text
D:\WinSCP\WinSCP.com
```

新电脑需要把 WinSCP 安装或解压到该位置。只使用 GUI 的 HTTP/SSE 控制功能时，WinSCP 不是必需的。

## 换一块香橙派

当前脚本按 Linux/Orange Pi 运行，建议使用 64 位系统、Python 3.11、RTL-SDR 驱动，并将项目部署到以下兼容路径：

```text
/home/orangepi/vhf_realtime_control_center_20260707
```

在香橙派执行：

```bash
sudo apt update
sudo apt install -y git
cd /home/orangepi
git clone https://github.com/Lveovhy9/my_code.git
mkdir -p /home/orangepi/vhf_realtime_control_center_20260707
cp -a "/home/orangepi/my_code/VHF_统一总控台_实时读取改进/." \
  /home/orangepi/vhf_realtime_control_center_20260707/
cd /home/orangepi/vhf_realtime_control_center_20260707
bash setup_orangepi.sh
```

插入 RTL-SDR 后检查：

```bash
rtl_test -t
```

启动控制服务：

```bash
cd /home/orangepi/vhf_realtime_control_center_20260707
./scripts/start_control_server.sh
./scripts/status_control_server.sh
curl http://127.0.0.1:8787/api/health
```

看到健康接口返回后，在 Windows GUI 中连接香橙派，再点击“启动监测”。控制服务默认不会设置为开机自启动。

停止全部监测进程：

```bash
cd /home/orangepi/vhf_realtime_control_center_20260707
./scripts/stop_realtime_monitor.sh
```

停止控制服务：

```bash
./scripts/stop_control_server.sh
```

## 当前检测模式

后端参数位于：

```text
VHF_统一总控台_实时读取改进/scripts/realtime_monitor.env
```

正常检测应保持：

```text
TEST_FORCE_BAD_IQ_FILES=0
TEST_FORCE_WINDOW_PATTERN=
```

演示 5 个窗口中 3 个异常、达到 60% 后报警：

```text
TEST_FORCE_BAD_IQ_FILES=0
TEST_FORCE_WINDOW_PATTERN=BAD,NORMAL,BAD,NORMAL,BAD
```

修改后需要停止并重新启动监测进程。仓库中的当前配置以提交时文件内容为准。

## 配置与迁移注意事项

- 当前频段/频点方案保存在 `VHF框架/monitor_points.json`。
- 自定义配置记忆保存在 `VHF框架/monitor_points_custom.json`。
- 全频段自动轮询模板保存在 `VHF框架/full_band_auto_118_136.json`。
- 香橙派运行时使用 `rtl_iq_capture_windows/target_freqs_auto_group.json`，由 Windows 保存配置后同步。
- 香橙派固定网口建议设为 `192.168.50.2/24`，Windows 网口设为 `192.168.50.1/24`。
- 若地址变化，可直接在 GUI 下拉框选择或设置 `VHF_CONTROL_URL`。
- 公网或不可信网络中应启用 `VHF_CONTROL_TOKEN`，并修改默认 SSH 密码。

## 没有上传的内容

以下内容体积大或属于运行产物，不影响从源码重新部署，因此被 `.gitignore` 排除：

- 报警 IQ 与历史 artifact
- 普通采集 IQ、临时 `.iq.part`
- WAV、CSV 结果、运行日志
- `run/` PID 和状态文件
- Python 缓存、虚拟环境
- 历史临时备份和测试输出

这些数据如果需要长期留档，应单独复制到移动硬盘或对象存储，不适合放进普通 Git 仓库。

## 快速自检

Windows：

```powershell
.\.venv\Scripts\python.exe -m py_compile `
  ".\VHF框架\vhf_frequency_gui.py" `
  ".\VHF_统一总控台_实时读取改进\scripts\orangepi_control_server.py" `
  ".\VHF_统一总控台_实时读取改进\am解调算法\iq_watch_multi_am_pipeline.py" `
  ".\VHF-报警iq图\main.py"
```

香橙派：

```bash
cd /home/orangepi/vhf_realtime_control_center_20260707
.venv/bin/python -m py_compile \
  scripts/orangepi_control_server.py \
  rtl_iq_capture_windows/rtl_iq_capture.py \
  am解调算法/iq_watch_multi_am_pipeline.py
```
