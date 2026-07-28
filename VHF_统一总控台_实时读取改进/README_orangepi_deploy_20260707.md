# Orange Pi deployment record

Date: 2026-07-07

Remote host:

```text
orangepi@192.168.235.170
```

Remote project path:

```text
/home/orangepi/vhf_realtime_control_center_20260707
```

Python environment:

```text
/home/orangepi/vhf_realtime_control_center_20260707/.venv
-> /home/orangepi/vhf_control_center/.venv
```

This deployment keeps the realtime/original pipeline as-is. It does not use the separate fast fixed-frequency project.

## Basic Checks

```text
Python: 3.10.12
numpy: 1.26.4
tensorflow: 2.15.1
librosa: 0.10.2.post1
soundfile: 0.12.1
compileall: OK
YAMNet model file: OK
alarm model file: OK
RTL-SDR: Device count 1, Realtek RTL2838UHIDIR
pipeline help: OK
```

## Flow Verification

Test output directory:

```text
/tmp/realtime_flow_verify_20260707_060657
```

Test command flow:

```text
RTL-SDR capture 1 second IQ
-> iq_watch_multi_am_pipeline.py
-> auto signal judgment
-> AM demod
-> YAMNet alarm judgment
```

Timing:

```text
capture_sec: 2.761
pipeline_after_capture_sec: 61.284
total_sec: 64.045
```

Result:

```text
Decision: KEEP
Detected frequency: 119.599500 MHz
WAV: am_119_5995MHz.wav
YAMNet/alarm: NORMAL
bad_windows: 1/1
max_prob: 0.874113
```

Note: `pipeline_after_capture_sec` includes TensorFlow/YAMNet/model cold start because this was a fresh one-shot process.

## 2026-07-08 Realtime Script Timing Breakdown

Remote host:

```text
orangepi@192.168.99.170
```

Project path:

```text
/home/orangepi/vhf_realtime_control_center_20260707
```

### Fresh 3s Capture, No Signal Branch

Test output:

```text
/tmp/realtime_parts_bench_20260708_091516
```

Input:

```text
center=120.4MHz
sample_rate=2.048MHz
gain=30
duration=3s
IQ bytes=12,288,000
```

Timing:

```text
RTL-SDR capture command: 4.836s
CLI pipeline without YAMNet: 30.609s
CLI pipeline with YAMNet enabled: 26.428s
```

Pipeline result:

```text
Decision: NO SIGNAL
Frames: 2999
Signal frame ratio: 0.138046
Detected frequencies: none
```

Internal timing:

```text
read IQ for judge: 0.571s
judge/analyze FFT: 10.136s
read IQ for demod: 0.521s
demod compute with no selected channel: 6.013s
YAMNet ensure_loaded: 25.678s
```

Note: this fresh capture was judged as `NO SIGNAL`, so the normal pipeline skipped real AM WAV output and skipped YAMNet audio inference.

### Known 3s Signal Sample, KEEP Branch

Input:

```text
/home/orangepi/vhf_control_center/current/rtl_iq_capture_windows/iq_output/test_fc120400000_fs2048000_g30_ppm0_20260706_092329.iq
```

Test output:

```text
/tmp/realtime_signal_parts_bench_20260708_091828
```

Command-level timing:

```text
CLI pipeline without YAMNet: 33.432s
CLI pipeline with YAMNet cold start: 73.381s
Internal stage benchmark process: 71.501s
```

Pipeline result:

```text
Decision: KEEP
Detected frequency: 120.196000 MHz
WAV: am_120_196MHz.wav
YAMNet/alarm: NORMAL
```

Internal timing:

```text
read IQ for judge: 0.580s
judge/analyze FFT: 10.079s
read IQ for demod: 0.540s
AM demod compute, 1 channel: 7.563s
write WAV: 0.002s
YAMNet ensure_loaded: 24.920s
YAMNet first analyze after load: 10.363s
YAMNet second hot analyze: 0.140s
```

Practical interpretation for watch mode:

```text
First startup with --enable-yamnet-alert is slow because TensorFlow/YAMNet/model loading happens once.
After the watcher is already running and YAMNet is warm, one 3s KEEP IQ file costs roughly:
read for judge 0.58s
+ judge FFT 10.08s
+ read for demod 0.54s
+ AM demod 7.56s
+ write WAV 0.002s
+ hot YAMNet 0.14s
= about 18.9s after the IQ file is ready.
```

The original realtime script is therefore not limited by YAMNet hot inference. The main runtime is the original full-spectrum signal judgment and FFT-bin AM demodulation.

## 2026-07-08 One-Channel Extreme Watch Test

Remote host:

```text
orangepi@192.168.99.170
```

Known KEEP sample:

```text
/home/orangepi/vhf_control_center/current/rtl_iq_capture_windows/iq_output/test_fc120400000_fs2048000_g30_ppm0_20260706_092329.iq
```

Original realtime script extreme parameters:

```text
max-seconds: 1
judge-hop-size: 8192
max-detected-freqs: 1
watch-interval-sec: 0.1
ready-checks: 1
ready-check-interval-sec: 0.1
```

One-shot CLI timing:

```text
original realtime extreme, no YAMNet: 18.462s
original realtime extreme, with YAMNet cold start: 57.628s
```

Warm watch timing, after the watcher has already printed `Watching folder`:

```text
original realtime watch, no YAMNet, after copy to result: 4.032s
original realtime watch, with YAMNet, first IQ after copy to result: 40.163s
original realtime watch, with YAMNet, second IQ after copy to result: 4.063s
```

For comparison, the separate fast fixed-frequency project under the same one-channel 1s condition:

```text
fast fixed watch, no YAMNet, after copy to result: 0.851s
fast fixed watch, with YAMNet, first IQ after copy to result: 11.211s
fast fixed watch, with YAMNet, second IQ after copy to result: 0.988s
```

Interpretation:

```text
The original realtime script can be pushed to about 4 seconds per 1s IQ after warm-up.
The fast fixed-frequency project can be pushed to about 1 second per 1s IQ after warm-up.
The first YAMNet result is slower because the first inference still warms TensorFlow/model execution.

## 2026-07-08 SDR Narrowband AM Demod Integration

Change:

```text
multi_channel_am_demod.py now supports:
  --method sdr-narrowband
  --method fft-bin

iq_watch_multi_am_pipeline.py now supports:
  --demod-method sdr-narrowband
  --demod-method fft-bin
  --demod-bandwidth
  --demod-decim
  --demod-decim-method
```

Default method in the realtime pipeline is now:

```text
sdr-narrowband
```

The old FFT-bin demod path is still available with:

```text
--demod-method fft-bin
```

SDR-style demod flow:

```text
wideband IQ
-> mix target channel to baseband
-> early decimation
-> low-rate FIR filtering
-> AM envelope abs()
-> DC block and normalization
-> WAV
```

Current control-center defaults:

```text
--demod-method sdr-narrowband
--demod-bandwidth 10000
--demod-decim 32
--demod-decim-method moving-average
```

Validation on Orange Pi:

```text
compileall: OK
pipeline help: OK
YAMNet/alarm result: NORMAL
```

One-shot CLI comparison, 3s KEEP sample, `max-seconds=3`, `judge-hop-size=8192`, `max-detected-freqs=1`:

```text
sdr-narrowband, no YAMNet: 20.484s
fft-bin, no YAMNet: 26.442s
sdr-narrowband, with YAMNet cold start: 57.910s
```

Warm watch comparison with YAMNet enabled, second IQ after model warm-up:

```text
1s window, sdr-narrowband: 1.871s
1s window, fft-bin: 4.284s

3s window, sdr-narrowband: 5.693s
3s window, fft-bin: 12.374s
```

Interpretation:

```text
The realtime project now uses the SDR++-style narrowband demod idea in its normal pipeline.
The 1s hot-watch path is about 2.3x faster than the old FFT-bin demod path.
The 3s hot-watch path is about 2.2x faster than the old FFT-bin demod path.
The remaining major cost is still the automatic full-spectrum signal judgment/frequency search.
```

## 2026-07-08 Live Keep-up Test, No Signal Delete Branch

Remote host:

```text
orangepi@192.168.99.170
```

Test directory:

```text
/tmp/realtime_keepup_test_20260708_131530
```

Experiment:

```text
1. Start iq_watch_multi_am_pipeline.py first and wait for `Watching folder`.
2. Start rtl_iq_capture.py after watcher is hot.
3. Capture 20 seconds total.
4. Publish one IQ segment every 1 second with --segment-seconds 1.
5. Use --delete-no-signal in the watcher.
```

Key parameters:

```text
segment-seconds: 1
capture duration: 20s
max-seconds: 1
judge-hop-size: 8192
max-detected-freqs: 1
demod-method: sdr-narrowband
delete-no-signal: enabled
```

Result:

```text
capture elapsed: 22s
published IQ segments: 20
processed at capture end: 15
remaining .iq at capture end: 5
remaining .iq.part at capture end: 0

final processed: 20
final remaining .iq: 0
final remaining .iq.part: 0
drain time after capture ended: 6s
decision counts: NO_SIGNAL 20
```

Interpretation:

```text
The delete path works: every no-signal IQ segment and its JSON metadata were deleted.
The watcher can eventually drain all files, but at 1-second segments it did not strictly keep up in real time.
After 20 published segments, 5 segments were still waiting; it needed another 6 seconds to catch up.
For strict no-backlog operation on this Orange Pi, use longer segments such as 2s or 3s, reduce judge cost further, or switch to fixed-frequency energy checking instead of full-spectrum auto signal judgment.
```

## 2026-07-08 Fixed-Frequency Mode

Change:

```text
iq_watch_multi_am_pipeline.py now supports fixed-frequency mode:
  --fixed-channels 119.6M
  --fixed-energy-check
  --fixed-energy-hop-size 8192

When --fixed-channels is set, the pipeline skips full-spectrum auto frequency search.
```

Fixed-frequency no-signal flow:

```text
new IQ segment
-> read IQ
-> check energy only near the fixed channel(s)
-> NO_SIGNAL: write CSV and delete IQ/JSON
-> KEEP: SDR narrowband demod + YAMNet
```

Control center default:

```text
fixed channel: 119.6M
fixed energy check: enabled
demod method: sdr-narrowband
max-seconds: follows the segment seconds field
```

Remote deployment:

```text
/home/orangepi/vhf_realtime_control_center_20260707
```

Validation:

```text
compileall: OK
```

## 2026-07-08 Fixed-Frequency Keep-up Test

Test directory:

```text
/tmp/realtime_fixed_keepup_test_20260708_132515
```

Experiment:

```text
1. Start fixed-frequency watcher first and wait for `Watching folder`.
2. Start RTL-SDR capture after watcher is hot.
3. Capture 20 seconds total.
4. Publish one IQ segment every 1 second with --segment-seconds 1.
5. Use --delete-no-signal.
```

Key parameters:

```text
fixed channel: 119.6M
fixed-energy-check: enabled
fixed-energy-hop-size: 8192
segment-seconds: 1
capture duration: 20s
max-seconds: 1
demod-method: sdr-narrowband
delete-no-signal: enabled
```

Result:

```text
capture elapsed: 23s
published IQ segments: 20
processed at capture end: 19
remaining .iq at capture end: 1
remaining .iq.part at capture end: 0

final processed: 20
final remaining .iq: 0
final remaining .iq.part: 0
drain time after capture ended: 0s
decision counts: NO_SIGNAL 20
```

Comparison with previous full-spectrum no-signal test:

```text
full-spectrum auto judge:
  processed at capture end: 15/20
  remaining .iq at capture end: 5
  drain after capture: 6s

fixed-frequency energy check:
  processed at capture end: 19/20
  remaining .iq at capture end: 1
  drain after capture: 0s
```

Interpretation:

```text
The no-signal delete branch is now close enough to keep up with 1-second IQ segments on the Orange Pi.
The remaining one-file gap at capture end was drained immediately within the same timestamp second.
The main speed improvement comes from skipping full-spectrum FFT auto frequency search.
```

## 2026-07-08 Fixed-Frequency Demod/YAMNet Keep-up Test

Test directory:

```text
/tmp/realtime_demod_yamnet_keepup_20260708_133115
```

Purpose:

```text
Check whether the Orange Pi can keep up when every 1s IQ segment enters SDR demod,
and then whether it can still keep up when YAMNet validation is also enabled.
```

Shared parameters:

```text
fixed channel: 119.6M
fixed-energy-check: disabled for this test
segment-seconds: 1
capture duration: 20s
max-seconds: 1
demod-method: sdr-narrowband
demod-bandwidth: 10000
demod-decim: 32
```

### Demod Only

Flow:

```text
IQ segment -> fixed-frequency SDR demod -> WAV -> CSV
```

Result:

```text
capture elapsed: 22s
published IQ segments: 20
processed at capture end: 19
WAVs at capture end: 19

final processed: 20
final WAVs: 20
drain time after capture ended: 1s
```

Interpretation:

```text
With fixed-frequency SDR demod on every 1s segment, the pipeline is close to real time.
It lagged by one segment at capture end and caught up one second later.
```

### Demod Plus YAMNet

Warm-up:

```text
The watcher was started first.
A warmup IQ was processed before formal capture to pay the first TensorFlow/YAMNet inference cost.
warmup elapsed: 38s
```

Flow:

```text
IQ segment -> fixed-frequency SDR demod -> WAV -> YAMNet/alarm model -> CSV
```

Result:

```text
capture elapsed: 22s
published IQ segments: 20
processed at capture end: 19
alarm rows at capture end: 19
WAVs at capture end: 20

final processed: 20
final alarm rows: 20
final WAVs including warmup: 21
drain time after capture ended: 0s
formal segment decisions: NORMAL in the observed alarm log
```

Interpretation:

```text
After YAMNet is warmed up, fixed-frequency SDR demod plus YAMNet can effectively keep up with 1s IQ segments.
It may be one segment behind at the exact capture-end instant, but it catches up immediately and does not show sustained backlog in this 20s run.
```

## 2026-07-08 Start/Stop/Status Scripts

Added scripts:

```text
scripts/realtime_monitor.env
scripts/start_realtime_monitor.sh
scripts/stop_realtime_monitor.sh
scripts/status_realtime_monitor.sh
```

Remote path:

```text
/home/orangepi/vhf_realtime_control_center_20260707/scripts
```

Default config:

```text
CENTER_FREQ=120.4M
SAMPLE_RATE=2.048M
GAIN=30
SEGMENT_SECONDS=1
FIXED_CHANNELS=119.6M
FIXED_ENERGY_CHECK=1
ENABLE_YAMNET=1
DELETE_NO_SIGNAL=1
ENABLE_LOCAL_CLOUD=1
```

Start:

```bash
cd /home/orangepi/vhf_realtime_control_center_20260707
./scripts/start_realtime_monitor.sh
```

Stop:

```bash
cd /home/orangepi/vhf_realtime_control_center_20260707
./scripts/stop_realtime_monitor.sh
```

Status:

```bash
cd /home/orangepi/vhf_realtime_control_center_20260707
./scripts/status_realtime_monitor.sh
```

What `start_realtime_monitor.sh` starts:

```text
local_alarm_cloud.py
iq_watch_multi_am_pipeline.py
rtl_iq_capture.py
```

Runtime files:

```text
run/cloud.pid
run/pipeline.pid
run/capture.pid
logs/cloud.log
logs/pipeline.log
logs/capture.log
```

Validation on Orange Pi:

```text
sh -n start/stop/status: OK
start: started cloud, pipeline, capture
status while running: all three RUNNING
stop: stopped capture, pipeline, cloud
status after stop: all three STOPPED
stop cleanup: stale .iq.part files removed
```

Notes:

```text
FIXED_ENERGY_CHECK=1 means no-signal IQ segments are checked near the fixed channel and deleted quickly.
Set FIXED_ENERGY_CHECK=0 to force every IQ segment into SDR demod and YAMNet.
The scripts are process-based. They are not systemd services yet.
```
```

## Common Commands

List RTL-SDR devices:

```bash
cd /home/orangepi/vhf_realtime_control_center_20260707/rtl_iq_capture_windows
../.venv/bin/python rtl_iq_capture.py --list-devices
```

Capture a short IQ file:

```bash
cd /home/orangepi/vhf_realtime_control_center_20260707/rtl_iq_capture_windows
../.venv/bin/python rtl_iq_capture.py \
  -f 120.4M -s 2.048M -g 30 -t 3 \
  -o iq_output --prefix live
```

Run the original realtime pipeline in watch mode:

```bash
cd /home/orangepi/vhf_realtime_control_center_20260707/am解调算法
../.venv/bin/python iq_watch_multi_am_pipeline.py \
  --input ../rtl_iq_capture_windows/iq_output \
  --watch \
  --parse-rf-from-filename \
  --enable-yamnet-alert \
  --yamnet-path ../yamnet_1 \
  --alarm-model-path ../my_yamnet_jam_model_v6
```

Run one IQ file manually:

```bash
cd /home/orangepi/vhf_realtime_control_center_20260707/am解调算法
../.venv/bin/python iq_watch_multi_am_pipeline.py \
  --input ../rtl_iq_capture_windows/iq_output/example.iq \
  --parse-rf-from-filename \
  --enable-yamnet-alert \
  --yamnet-path ../yamnet_1 \
  --alarm-model-path ../my_yamnet_jam_model_v6
```
## 2026-07-08 30 Minute Continuous Run

Remote host used for this test:

```text
orangepi@192.168.99.170
```

Remote test path:

```text
/home/orangepi/vhf_realtime_control_center_20260707/runtime_tests/monitor_30min_20260708_140419
```

Local copied logs:

```text
VHF_统一总控台_实时读取改进/orangepi_runtime_tests/monitor_30min_20260708_140419/
  summary.txt
  progress.log
  results.csv
  alarms.csv
```

Test configuration:

```text
Duration target: 1800 s
Actual duration: 1819 s
Segment length: 1 s
Center frequency: 120.4 MHz
Sample rate: 2.048 MS/s
Fixed channel: 119.6 MHz
Energy check: enabled
Demod method: sdr-narrowband
YAMNet/alarm model: enabled only after KEEP
No-signal policy: delete IQ/json after NO_SIGNAL
```

Final summary:

```text
capture rows: 1738
pipeline rows: 1736
processed gap at stop: 2 segments
NO_SIGNAL rows: 1312
KEEP rows: 424
alarm rows: 424
alarm NORMAL rows: 424
alarm ALARM rows: 0
wav files: 424
remaining .iq files: 426
remaining .iq meaning: mostly retained KEEP files, not unprocessed backlog
remaining .iq.part files: 0
cloud/pipeline/capture after test: STOPPED
```

Progress observation:

```text
0-21 min:
  Mostly NO_SIGNAL.
  Pipeline kept up with capture.
  Typical backlog: 0-1 complete IQ file.
  Pipeline CPU after warmup: about 52%.

After about 22 min:
  Fixed energy check started returning KEEP frequently.
  Demod + YAMNet were triggered for many 1 s segments.
  Remaining IQ files grew from 27 at elapsed=1336 s to 426 at elapsed=1818 s.
  This growth mainly came from KEEP files being retained after processing.
  The actual capture/process count gap at the end was only 2 segments.
  Pipeline CPU rose to about 70%+.
```

Resource peaks from progress log:

```text
pipeline max CPU: 96.7% during startup/warmup
pipeline max RSS: 874752 KB, about 855 MB
capture max CPU: 5.1%
cloud CPU: near 0%
```

Conclusion:

```text
The current fixed-frequency realtime pipeline basically kept up in this 30 minute run.

At stop time, capture had 1738 rows and the pipeline had 1736 rows, so the real processing gap was about 2 segments. The 426 remaining IQ files should not be read as 426 unprocessed backlog files; they are mainly KEEP files retained by policy, while NO_SIGNAL files were deleted.

The important risk is resource pressure and disk growth during sustained KEEP traffic: demod + YAMNet increased CPU and memory use, and retained IQ/WAV outputs can accumulate quickly unless cleanup or retention rules are added.
```

Recommended next steps:

```text
1. Tune fixed-energy thresholds to reduce false KEEP under noisy/no-signal conditions.
2. Add retention rules for KEEP IQ/WAV files, for example keep newest N files or archive by hour.
3. Add status metrics that distinguish unprocessed backlog from retained KEEP files.
4. Run YAMNet less frequently only if later tests show CPU pressure during real sustained signal.
5. Add a watchdog/status summary command that reports process gap, retained file count, CPU, memory, KEEP ratio, and alarm ratio.
```

## 2026-07-12 Auto-Grouped Round-Robin Capture

Purpose:

```text
Only edit monitored target frequencies.
The system groups targets into 2 MHz RF windows and captures each occupied window in round-robin order.
For the 118-136 MHz aviation VHF range, group_start=118M and group_width=2M produce these possible windows:
118-120, 120-122, 122-124, 124-126, 126-128, 128-130, 130-132, 132-134, 134-136 MHz.
Only windows containing configured target frequencies are captured.
```

Deployed files:

```text
rtl_iq_capture_windows/build_capture_plan_from_targets.py
rtl_iq_capture_windows/target_freqs_auto_group.json
rtl_iq_capture_windows/target_freqs_auto_group.txt
rtl_iq_capture_windows/capture_plan_auto_group.json
scripts/realtime_monitor.env
scripts/start_realtime_monitor.sh
scripts/status_realtime_monitor.sh
am解调算法/iq_watch_multi_am_pipeline.py
```

Default target config:

```json
{
  "group_start": "118M",
  "group_width": "2M",
  "sample_rate": "2.048M",
  "duration": 5,
  "interval": 1,
  "gain": "30",
  "tuner_bandwidth": "0",
  "target_freqs": [
    "119.600M",
    "120.300M",
    "126.000M",
    "126.350M"
  ]
}
```

Default runtime env changes:

```text
USE_CAPTURE_PLAN=1
TARGET_CONFIG=rtl_iq_capture_windows/target_freqs_auto_group.json
CAPTURE_PLAN_FILE=rtl_iq_capture_windows/capture_plan_auto_group.json
FIXED_CHANNELS=auto
```

Start behavior:

```text
start_realtime_monitor.sh reads TARGET_CONFIG.
It runs build_capture_plan_from_targets.py before starting capture.
It writes CAPTURE_PLAN_FILE.
It derives FIXED_CHANNELS automatically from target_freqs.
rtl_iq_capture.py runs with --plan-file and --segment-seconds 1.
iq_watch_multi_am_pipeline.py receives the full fixed-channel list, then filters it per IQ file using that file's center frequency and sample rate.
```

Generated smoke-test plan on Orange Pi:

```text
group_118.000M-120.000M -> center 119.000M -> targets 119.600M
group_120.000M-122.000M -> center 121.000M -> targets 120.300M
group_126.000M-128.000M -> center 127.000M -> targets 126.000M, 126.350M
```

Smoke test:

```text
Remote host: orangepi@192.168.99.170
Test env: /tmp/plan_smoke.env
YAMNet: disabled for smoke test
CAPTURE_REPEAT: 1
Profiles: 3
Profile duration: 5 s
Segment length: 1 s
Expected IQ segments: 15
Capture rows: 15
Pipeline rows: 15
Remaining .iq files: 0
Remaining .iq.part files: 0
cloud/pipeline/capture after stop: STOPPED
```

Observed per-window filtering:

```text
center=119.000MHz -> active fixed channels: 119.600MHz
center=121.000MHz -> active fixed channels: 120.300MHz
center=127.000MHz -> active fixed channels: 126.000MHz, 126.350MHz
Out-of-band fixed channels were skipped for each IQ file before energy check and demod.
```

Run commands:

```bash
cd /home/orangepi/vhf_realtime_control_center_20260707
scripts/start_realtime_monitor.sh scripts/realtime_monitor.env
scripts/status_realtime_monitor.sh scripts/realtime_monitor.env
scripts/stop_realtime_monitor.sh scripts/realtime_monitor.env
```

Edit monitored frequencies:

```text
/home/orangepi/vhf_realtime_control_center_20260707/rtl_iq_capture_windows/target_freqs_auto_group.json
```

## 2026-07-12 Forced 5 Minute Full-Flow Test

Purpose:

```text
Verify the auto-grouped round-robin mode through the full processing path:
RTL-SDR capture -> IQ watch -> per-window fixed channel filtering -> AM demod -> WAV -> YAMNet/alarm model -> CSV results.
This test intentionally disabled the fixed-energy precheck so every IQ segment was forced through KEEP/full-flow processing.
```

Remote test path:

```text
/home/orangepi/vhf_realtime_control_center_20260707/runtime_tests/fullflow_5min_20260712_034624
```

Local copied logs:

```text
VHF_统一总控台_实时读取改进/orangepi_runtime_tests/fullflow_5min_20260712_034624/
  summary.txt
  progress.log
  results.csv
  alarms.csv
```

Test configuration:

```text
Duration target: 300 s
Actual duration: 316 s
USE_CAPTURE_PLAN: 1
FIXED_CHANNELS: auto
FIXED_ENERGY_CHECK: 0
ENABLE_YAMNET: 1
ENABLE_LOCAL_CLOUD: 1
Segment length: 1 s
Profile duration: 5 s
Profiles: 3
```

Generated plan:

```text
group_118.000M-120.000M -> center 119.000M -> targets 119.600M
group_120.000M-122.000M -> center 121.000M -> targets 120.300M
group_126.000M-128.000M -> center 127.000M -> targets 126.000M, 126.350M
```

Final summary:

```text
capture rows: 210
pipeline rows: 208
processed gap at stop: 2 segments
KEEP rows: 208
NO_SIGNAL rows: 0
WAV files: 276
YAMNet/alarm rows: 276
YAMNet NORMAL rows: 276
YAMNet ALARM rows: 0
remaining .iq files: 210
remaining .iq.part files: 0
cloud/pipeline/capture after stop: STOPPED
```

YAMNet rows by frequency:

```text
119.600 MHz: 70
120.300 MHz: 70
126.000 MHz: 68
126.350 MHz: 68
```

Resource peaks from progress log:

```text
pipeline max CPU: 105%
pipeline max RSS: 851408 KB, about 831 MB
capture max CPU: 6.2%
cloud CPU: near 0%
```

Notes:

```text
The pipeline was started before capture. start_realtime_monitor.sh waited for the watch pipeline to enter "Watching folder" before starting RTL-SDR capture.

The remaining 210 IQ files are retained KEEP files from the forced full-flow test, not 210 unprocessed backlog files. The actual capture/process count gap at stop time was about 2 segments.

The 126-128 MHz window produces two WAV/YAMNet rows per IQ segment because it has two configured target channels: 126.000 MHz and 126.350 MHz.
```

Conclusion:

```text
The forced full-flow round-robin path works on Orange Pi:
capture plan generation, multi-window RTL-SDR capture, per-window channel filtering, AM demod, WAV generation, and YAMNet classification all ran successfully.

For a 5 minute forced full-flow run, processing stayed close to capture speed, with a final gap of about 2 IQ segments. CPU was essentially saturated by the pipeline during this test, so longer forced-full-flow or more channels should be tested before treating this as a comfortable production margin.
```

## 2026-07-12 Plan Capture Device-Reuse Optimization

Purpose:

```text
Reduce round-robin band-switch overhead.
Before this change, plan mode opened/configured/closed the RTL-SDR once per profile.
After this change, plan mode opens the RTL-SDR once and reuses the same device while switching profiles with set_sample_rate/set_center_freq/reset_buffer.
```

Code change:

```text
rtl_iq_capture_windows/rtl_iq_capture.py

capture_once() now accepts an already-open RtlSdrDevice.
run_capture_plan() opens one RTL-SDR device for the whole plan loop.
Linux warmup is done only once after the device is first opened.
Each later profile still calls configure(), including frequency/sample-rate/gain setup and reset_buffer.
Single-profile/non-plan capture keeps the old behavior.
```

Capture-only validation on Orange Pi:

```text
Remote test path:
/home/orangepi/vhf_realtime_control_center_20260707/runtime_tests/plan_reuse_capture_only

Command shape:
rtl_iq_capture.py --plan-file ... --repeat 1 --segment-seconds 1

Plan:
119.000 MHz center, target 119.600 MHz
121.000 MHz center, target 120.300 MHz
127.000 MHz center, targets 126.000 MHz and 126.350 MHz
```

Before optimization, similar plan-smoke captures took about:

```text
6.49 s
6.65 s
6.57 s
```

After optimization:

```text
119 MHz profile: 6.16 s
121 MHz profile: 5.68 s
127 MHz profile: 5.64 s
```

Interpretation:

```text
The first profile still includes initial device warmup.
Later profile switches dropped to about 5.6-5.7 s for 5 s of IQ capture.
So the per-switch overhead fell from roughly 1.5 s to roughly 0.6-0.7 s.

For the current 3-profile plan, this saves about 2.2 s per full round compared with the previous capture-only profile timings.
For a 9-window 118-136 MHz plan, the expected saving is roughly 7-8 s per full scan, assuming similar hardware behavior.
```

## 2026-07-12 Unknown Frequency Scan Experiment

Purpose:

```text
Fixed-channel monitoring can miss interference that does not land exactly on a configured target frequency.
This experiment adds a lightweight unknown-frequency scan beside the fixed-channel path.
It scans the current 2 MHz IQ window, finds strong frequency candidates, filters out candidates near known fixed channels, and writes remaining candidates to a CSV.
It does not demodulate unknown candidates yet.
```

Implemented files:

```text
am解调算法/iq_watch_multi_am_pipeline.py
scripts/start_realtime_monitor.sh
scripts/realtime_monitor.env
```

Runtime defaults:

```text
ENABLE_UNKNOWN_SCAN=1
UNKNOWN_SCAN_EVERY_N_FILES=5
UNKNOWN_IGNORE_KNOWN_HZ=50000
UNKNOWN_MIN_MARGIN_DB=12
UNKNOWN_MAX_FREQS=3
UNKNOWN_FFT_SIZE=4096
UNKNOWN_HOP_SIZE=8192
UNKNOWN_MIN_FREQUENCY_FRAME_RATIO=0.05
UNKNOWN_FREQ_TABLE defaults to am解调算法/unknown_detected_freqs.csv
```

Behavior:

```text
For each IQ file, the pipeline still follows the fixed-channel path.
Every N files, it also runs unknown scan before any NO_SIGNAL IQ deletion.
Candidates within UNKNOWN_IGNORE_KNOWN_HZ of configured known frequencies are ignored.
Remaining candidates are written as UNKNOWN_CANDIDATE rows.
The scan does not change KEEP/NO_SIGNAL and does not trigger YAMNet in this version.
```

Comparison test on Orange Pi:

```text
Purpose: estimate time/CPU impact of unknown scan.
YAMNet: disabled to isolate scanning cost.
Fixed energy check: enabled.
Capture plan: enabled, 3 occupied RF windows.
Duration: about 104 s per case.
```

Unknown scan OFF:

```text
capture rows: 71
pipeline rows: 71
unknown rows: 0
final .iq files: 1
final .part files: 0
pipeline CPU after warmup: about 53-62%
```

Unknown scan ON, every 5 IQ files:

```text
capture rows: 71
pipeline rows: 70
unknown rows: 0
final .iq files: 1
final .part files: 0
pipeline CPU after warmup: about 62-70%
pipeline log: Unknown scan ran repeatedly and reported no unknown candidates in this RF environment.
```

Conclusion:

```text
At UNKNOWN_SCAN_EVERY_N_FILES=5, the current unknown scan did not create meaningful processing backlog in the short comparison test.
The observed CPU cost was roughly +8 to +10 percentage points on the pipeline process.
No unknown candidates were detected in this test environment with UNKNOWN_MIN_MARGIN_DB=12 and UNKNOWN_MIN_FREQUENCY_FRAME_RATIO=0.05.

This setting is acceptable for an initial field experiment. If the device later shows backlog, increase UNKNOWN_SCAN_EVERY_N_FILES to 10 or more.
```

## Cross-IQ alarm accumulation, 2026-07-12

Purpose:

```text
The original YAMNet/alarm model decision is per generated WAV.
For realtime VHF monitoring, one bad model window inside one WAV is too sensitive if it immediately becomes a site alarm.
The new rule accumulates bad segments across consecutive IQ files for the same RF channel.
```

Implemented behavior:

```text
ENABLE_CROSS_IQ_ALARM=1
CROSS_IQ_WINDOW_FILES=5
CROSS_IQ_BAD_RATIO=0.60

required_consecutive_bad_iq = ceil(5 * 0.60) = 3
```

Decision rule:

```text
For each demodulated WAV, YAMNet still reports bad_windows/total_windows.
If bad_windows > 0, this IQ segment is counted as bad for that frequency.
The pipeline keeps a separate consecutive-bad counter per frequency_hz.
If the same frequency has 3 consecutive bad IQ segments, cross-IQ ALARM is triggered.
If a normal segment appears for that frequency, the counter resets to 0.
```

Output:

```text
Default table: am解调算法/cross_iq_alarm_results.csv
Runtime env override: CROSS_IQ_TABLE=...

Important columns:
frequency_hz
segment_bad
bad_windows
total_windows
max_prob
consecutive_bad_iq
required_consecutive_bad_iq
decision
triggered
```

Validation on Orange Pi:

```text
Logic simulation:
bad pattern: 1, 1, 1, 0, 1
result:
1 -> PENDING_BAD, streak 1/3, triggered 0
2 -> PENDING_BAD, streak 2/3, triggered 0
3 -> ALARM,       streak 3/3, triggered 1
4 -> NORMAL,      streak 0/3, triggered 0
5 -> PENDING_BAD, streak 1/3, triggered 0
```

Short real-flow smoke test:

```text
Test config:
capture plan enabled
fixed channels auto
fixed energy check disabled, so demod/YAMNet path is forced
unknown scan disabled
YAMNet enabled
cross-IQ alarm enabled

Observed final stats:
capture rows: 90
pipeline rows: 79
YAMNet rows: 100
cross-IQ rows: 100
cross-IQ decisions: NORMAL 97, PENDING_BAD 3
cross-IQ triggered: 0
.part files left: 0
```

Interpretation:

```text
The cross-IQ table is being written correctly.
This RF environment produced only 3 scattered bad WAV decisions, not 3 consecutive bad decisions on the same frequency, so no ALARM was triggered.
That is expected for the current threshold.
```

## Single-frequency and polling tests, 2026-07-12

Purpose:

```text
Clarify the row-count relationship between IQ files, WAV files, YAMNet rows, and cross-IQ rows.
```

Single-frequency test:

```text
Target config:
126.000M only
Generated capture group:
126M-128M, center 127M

Startup order:
cloud/pipeline first, wait for watching state, then capture.

Result:
capture rows: 55
pipeline rows: 30
WAV files: 30
YAMNet rows: 30
cross-IQ rows: 30
distinct IQ in YAMNet: 30
YAMNet rows per IQ: {1: 30}
center_freqs in YAMNet rows: 127000000 -> 30
target_freqs in YAMNet rows: 126000000 -> 30
YAMNet decisions: NORMAL 30
cross decisions: NORMAL 29, PENDING_BAD 1
cross triggered: 0
.part files left: 0
```

Interpretation:

```text
With one target frequency in the captured 2 MHz group:
1 processed IQ file -> 1 WAV -> 1 YAMNet row -> 1 cross-IQ row.
```

Polling test with one target frequency per RF group:

```text
Target config:
119.600M
120.300M
126.000M

Generated capture groups:
118M-120M, center 119M, target 119.600M
120M-122M, center 121M, target 120.300M
126M-128M, center 127M, target 126.000M

Startup order:
cloud/pipeline first, wait for watching state, then capture.

Result:
capture rows: 69
pipeline rows: 49
WAV files: 49
YAMNet rows: 49
cross-IQ rows: 49
distinct IQ in YAMNet: 49
YAMNet rows per IQ: {1: 49}
center_freqs in YAMNet rows:
  119000000 -> 20
  121000000 -> 19
  127000000 -> 10
target_freqs in YAMNet rows:
  119600000 -> 20
  120300000 -> 19
  126000000 -> 10
YAMNet decisions: NORMAL 49
cross decisions: NORMAL 45, PENDING_BAD 4
cross triggered: 0
.part files left: 0
```

Interpretation:

```text
Polling changes which RF group the RTL-SDR captures.
Because this test used only one target frequency per RF group, each processed IQ still produced exactly one WAV/YAMNet/cross-IQ row.
The unequal counts per center frequency are from stopping the test mid-cycle while YAMNet/pipeline still had backlog.
```

## Warmed YAMNet Formal Single-Frequency Test, 2026-07-12

Purpose:

```text
Separate TensorFlow/YAMNet cold-start cost from steady-state processing speed.
The watcher/pipeline is started first, then one warmup capture is processed before formal capture begins.
```

Test method:

```text
Target frequency: 126.000M
Capture group: 126M-128M, center 127M
Fixed energy check: disabled
Unknown scan: disabled
YAMNet: enabled
Cross-IQ alarm: enabled

Warmup:
1 capture cycle, 5 one-second IQ files.
Wait until YAMNet/alarm rows are written.

Formal test:
Clear formal CSV/WAV/IQ outputs after warmup.
Run 12 capture cycles.
Each cycle publishes 5 one-second IQ files.
Expected formal IQ files: 60.
```

Final formal result:

```text
formal capture rows: 60
pipeline CSV rows: 60
YAMNet/alarm rows: 60
cross-IQ rows: 60
WAV files: 60
.part files: 0

YAMNet decisions:
NORMAL: 60
ALARM: 0

Cross-IQ decisions:
NORMAL: 56
PENDING_BAD: 4
triggered: 0
```

Interpretation:

```text
After the YAMNet/TensorFlow cold start is paid before formal capture, the single-frequency forced full-flow path processed every formal IQ file.
The earlier short single-frequency test looked slower because it included the first model load/first inference inside the measured capture window.
For production tests, warm the watcher/model first, then begin formal capture/statistics.
```

## Warmed YAMNet Polling Formal Test, 2026-07-12

Purpose:

```text
Verify round-robin polling performance after TensorFlow/YAMNet cold start has already been paid.
This test uses one target frequency per RF group, so each processed IQ should produce one WAV/YAMNet/cross-IQ row.
```

Target config:

```text
119.600M -> 118M-120M group, center 119M
120.300M -> 120M-122M group, center 121M
126.000M -> 126M-128M group, center 127M
```

Test method:

```text
Pipeline/cloud started first.
Warmup capture:
  1 full polling cycle
  3 RF groups * 5 one-second IQ files = 15 IQ files
  Wait until 15 YAMNet/alarm rows are written.

Formal capture:
  Clear formal CSV/WAV/IQ outputs after warmup.
  Run 4 full polling cycles.
  3 RF groups * 5 one-second IQ files * 4 cycles = 60 IQ files.
```

Result:

```text
warmup capture rows: 15
warmup alarm rows: 15

formal capture elapsed: 68 s
formal capture rows: 60

at capture end:
pipeline rows: 59
YAMNet/alarm rows: 59
cross-IQ rows: 59

after drain:
drain wait: 1 s
pipeline rows: 60
YAMNet/alarm rows: 60
cross-IQ rows: 60
WAV files: 60
.part files: 0
```

Rows by RF center and target:

```text
center_freqs:
119000000 -> 20
121000000 -> 20
127000000 -> 20

target_freqs:
119600000 -> 20
120300000 -> 20
126000000 -> 20
```

YAMNet decisions:

```text
NORMAL: 60
ALARM: 0
```

Cross-IQ note:

```text
The formal CSV was cleared after warmup, but the pipeline process stayed alive to preserve YAMNet warm state.
Therefore the in-memory cross-IQ consecutive counter also carried over from warmup.
For this test, use final rows and triggered count for sanity, not cross decision counts as a clean formal alarm statistic.

cross triggered: 0
```

Interpretation:

```text
After cold start is paid, the polling full-flow path kept up with 60 one-second IQ segments across three RF groups.
At capture end it was one segment behind, and it caught up after about one second.
This matches the earlier 30 minute and 5 minute results: steady-state is close to realtime; cold start and test-window accounting are the main source of confusing short-test results.
```

## Final Alarm Policy Update, 2026-07-12

Reason:

```text
The audio files are one-second segments.
The older per-WAV alarm decision still has thresholds such as min consecutive bad windows inside one audio file.
For one-second audio, this can produce:
bad_windows > 0
but YAMNet decision = NORMAL
```

Observed example from the warmed polling test:

```text
119.600 MHz:
rows: 20
bad_segments: 20
bad_windows: 20
max_prob: 0.963

This means the 119.600 MHz interference was detected in every formal segment.
```

Current final alarm policy:

```text
YAMNet/alarm CSV still records per-WAV evidence:
bad_windows
total_windows
max_prob
single-WAV decision

Final site alarm output is based on cross-IQ accumulation:
segment_bad = bad_windows > 0
same frequency consecutive bad IQ count >= ceil(CROSS_IQ_WINDOW_FILES * CROSS_IQ_BAD_RATIO)
default: ceil(5 * 0.60) = 3
```

Runtime behavior:

```text
When ENABLE_CROSS_IQ_ALARM=1:
single-WAV alarm decisions are kept for diagnostics only.
popup/upload final alarm is triggered only by cross-IQ triggered=1.

When ENABLE_CROSS_IQ_ALARM=0:
the old single-WAV alarm upload behavior is used.
```

Important columns:

```text
yamnet_alarm_results.csv:
frequency_hz, bad_windows, total_windows, max_prob, decision

cross_iq_alarm_results.csv:
frequency_hz, segment_bad, consecutive_bad_iq, required_consecutive_bad_iq, decision, triggered
```

Recommended reading:

```text
For interference evidence, check bad_windows/max_prob by frequency.
For final alarm events, check cross_iq_alarm_results.csv triggered=1.
```

## Clean Warmup Cross-IQ Alarm Test, 2026-07-12

Purpose:

```text
Verify the final alarm policy after cold start is paid, without letting warmup push the 119.600 MHz cross-IQ counter over threshold before formal capture.
```

Method:

```text
Pipeline/cloud started first.

Warmup:
  Warmup target: 126.000M only
  Warmup capture rows: 5
  Warmup alarm rows: 5
  This pays TensorFlow/YAMNet cold start.

Formal:
  Clear formal CSV/WAV/IQ outputs after warmup.
  Formal targets:
    119.600M
    120.300M
    126.000M
  4 polling cycles, 3 RF groups, 5 one-second IQ files per group.
  Expected formal IQ files: 60.
```

Realtime result:

```text
formal capture elapsed: 67 s

at capture end:
capture rows: 60
pipeline rows: 59
YAMNet rows: 59
cross-IQ rows: 59

after drain:
drain wait: 1 s
capture rows: 60
pipeline rows: 60
YAMNet rows: 60
cross-IQ rows: 60
WAV files: 60
IQ files retained: 60
.part files: 0
```

Bad-window evidence by frequency:

```text
119.600 MHz:
rows: 20
bad_segments: 20
bad_windows: 20
max_prob: 0.965
single-WAV decisions: NORMAL 20

120.300 MHz:
rows: 20
bad_segments: 0
bad_windows: 0
max_prob: 0.524
single-WAV decisions: NORMAL 20

126.000 MHz:
rows: 20
bad_segments: 0
bad_windows: 0
max_prob: 0.484
single-WAV decisions: NORMAL 20
```

Cross-IQ final alarm:

```text
119.600 MHz:
rows: 20
bad_segments: 20
max_streak: 20
cross decisions:
  PENDING_BAD: 2
  ALARM: 18
triggered:
  1: 1
  0: 19

120.300 MHz:
triggered: 0

126.000 MHz:
triggered: 0
```

Uploaded alarm event:

```text
local_alarm_events.jsonl rows: 1
event_type: cross_iq_audio_alarm
frequency_hz: 119600000
consecutive_bad_iq: 3
required_consecutive_bad_iq: 3
triggered: 1
trigger IQ: formal_group_118_000M-120_000M_fc119000000_..._seg000003.iq
```

Interpretation:

```text
The 119.600 MHz interference was detected in every formal 119.600 MHz segment.
The final alarm policy triggered exactly once when the same frequency reached 3 consecutive bad IQ segments.
Single-WAV decisions remained NORMAL because one-second WAV files do not satisfy the old per-WAV consecutive-window alarm threshold; this is expected and no longer used as final alarm output when cross-IQ is enabled.
```

## Startup Warmup and Unknown Scan Test, 2026-07-12

Startup change:

```text
Added pipeline option:
--warmup-yamnet-on-start

Added runtime env:
WARMUP_YAMNET_ON_START=1
```

Behavior:

```text
When ENABLE_YAMNET=1 and WARMUP_YAMNET_ON_START=1, the pipeline loads and warms YAMNet/alarm models before it prints "Watching folder".
start_realtime_monitor.sh waits for "Watching folder" before starting RTL-SDR capture.
Therefore normal script startup can now pay TensorFlow/YAMNet cold start before formal capture begins.
```

Test purpose:

```text
Verify startup warmup plus full-flow polling plus cross-IQ alarm plus whole-2MHz unknown scan.
Unknown scan setting: every 5 IQ files.
```

Test config:

```text
WARMUP_YAMNET_ON_START=1
ENABLE_UNKNOWN_SCAN=1
UNKNOWN_SCAN_EVERY_N_FILES=5
FIXED_ENERGY_CHECK=0
ENABLE_YAMNET=1
ENABLE_CROSS_IQ_ALARM=1

Targets:
119.600M
120.300M
126.000M

4 polling cycles:
3 RF groups * 5 one-second IQ files * 4 cycles = 60 IQ files.
```

Startup warmup observation:

```text
start script return elapsed: 38 s
pipeline log:
Warming up YAMNet/alarm models before IQ processing...
YAMNet/alarm warmup complete, elapsed=25.015s
Watching folder: runtime_tests/unknown_scan_warm/iq_output
```

Realtime result:

```text
capture rows: 60

at capture end:
pipeline rows: 53
YAMNet rows: 53
cross-IQ rows: 53

after drain:
drain wait: 7 s
pipeline rows: 60
YAMNet rows: 60
cross-IQ rows: 60
WAV files: 60
IQ files retained: 60
.part files: 0
```

Unknown scan result:

```text
unknown scan log entries: 12
unknown candidate rows: 6

Example log lines:
Unknown scan: wrote 1 candidate(s); top detected=119.599500MHz, 119.670000MHz
Unknown scan: wrote 1 candidate(s); top detected=120.350000MHz, 120.949500MHz
Unknown scan: wrote 2 candidate(s); top detected=119.600000MHz, 119.638000MHz, 119.738500MHz
```

Bad-window evidence by frequency:

```text
119.600 MHz:
rows: 20
bad_segments: 20
bad_windows: 20
max_prob: 0.984

120.300 MHz:
rows: 20
bad_segments: 2
bad_windows: 2
max_prob: 0.685

126.000 MHz:
rows: 20
bad_segments: 5
bad_windows: 5
max_prob: 0.719
```

Cross-IQ final alarm:

```text
119.600 MHz:
max_streak: 20
PENDING_BAD: 2
ALARM: 18
triggered=1: 1

120.300 MHz:
max_streak: 1
triggered=1: 0

126.000 MHz:
max_streak: 1
triggered=1: 0
```

Uploaded alarm event:

```text
local_alarm_events.jsonl rows for this run: 1
event_type: cross_iq_audio_alarm
frequency_hz: 119600000
consecutive_bad_iq: 3
required_consecutive_bad_iq: 3
trigger IQ: live_group_118_000M-120_000M_fc119000000_..._seg000003.iq
```

Interpretation:

```text
The new startup warmup works in the normal start script path.
With whole-2MHz unknown scan every 5 IQ files enabled, the pipeline still completed all 60 segments, but drain time grew to about 7 seconds.
The unknown scan adds measurable CPU cost, so for field use UNKNOWN_SCAN_EVERY_N_FILES=5 is acceptable for experiments; increase it to 10 or more if long runs show backlog.
```

## Windows Upper-Computer Control GUI, 2026-07-12

Purpose:

```text
Keep the Orange Pi responsible for realtime capture/demod/YAMNet/alarm processing.
Use a Windows upper-computer GUI to edit monitored frequencies, enable/disable polling options, and control start/stop/status over the network.
```

Added files:

```text
scripts/orangepi_control_server.py
scripts/start_control_server.sh
scripts/stop_control_server.sh
scripts/status_control_server.sh
orangepi_upper_control.py
run_orangepi_upper_control.bat
```

Architecture:

```text
Windows GUI
  -> HTTP API http://192.168.99.170:8787
  -> Orange Pi control server
  -> existing scripts/start_realtime_monitor.sh
  -> existing scripts/stop_realtime_monitor.sh
  -> existing scripts/status_realtime_monitor.sh
```

Orange Pi control server:

```bash
cd /home/orangepi/vhf_realtime_control_center_20260707
scripts/start_control_server.sh
scripts/status_control_server.sh
scripts/stop_control_server.sh
```

Default endpoint:

```text
http://192.168.99.170:8787
```

API coverage:

```text
GET  /api/health
GET  /api/status
GET  /api/config
POST /api/config
POST /api/start
POST /api/start-capture
POST /api/stop-capture
POST /api/stop
POST /api/restart
POST /api/clear-runtime
```

Windows GUI:

```text
Run:
run_orangepi_upper_control.bat

Simple-mode workflow:
1. Click "连接/刷新".
2. Edit "监测频点", one frequency per line.
3. Click "保存频点和配置到香橙派".
4. Click "启动监测".
5. If processing falls behind, click "暂停采集，让处理追完".
6. After processing catches up, click "恢复采集，不重启模型".
7. Watch "状态", "报警事件", and "运行日志".
8. Click "停止监测" when finished.

The main screen intentionally shows only:
connection address
target frequency list
save config
start monitor
stop monitor
summary status
alarm events
recent logs

Advanced settings are hidden under "高级设置":
auto-group polling range
sample rate
profile duration
gain
fixed energy check
unknown scan
YAMNet startup warmup
cross-IQ alarm threshold
```

Pause/resume behavior:

```text
"暂停采集，让处理追完" stops only the RTL-SDR capture process.
The pipeline and YAMNet process stay running and remain warm.

"恢复采集，不重启模型" starts only the capture process again.
It does not restart pipeline and does not reload YAMNet.

"启动监测" is a full start/restart path.
Use it for the first run or after "全部停止", not for resume after pause.
```

Default production setting:

```text
ENABLE_UNKNOWN_SCAN=0
```

Validation:

```text
Control server deployed on Orange Pi.
Control server status:
RUNNING on port 8787.

Windows API test:
GET /api/status -> ok=True
ENABLE_UNKNOWN_SCAN -> 0
cloud/pipeline/capture -> STOPPED
```

Security note:

```text
The control server currently runs without a token on the lab LAN.
If needed, start it with VHF_CONTROL_TOKEN set, then enter the same token in the Windows GUI.
```

## 2026-07-12 two-frequency realtime test

Test target frequencies:

```text
119.600M
120.350M
```

Runtime settings:

```text
group_start=118M
group_width=2M
duration=5.0
SEGMENT_SECONDS=1
ENABLE_YAMNET=1
ENABLE_CROSS_IQ_ALARM=1
ENABLE_UNKNOWN_SCAN=0
WARMUP_YAMNET_ON_START=1
```

Meaning:

```text
119.600M belongs to 118-120 MHz group, center 119.000M.
120.350M belongs to 120-122 MHz group, center 121.000M.
Each group stays for 5 seconds and writes five 1-second IQ files.
The capture script then switches to the next group and repeats.
```

Result:

```text
IQ files: 134
Pipeline rows: 134
YAMNet rows: 134
Cross-IQ rows: 134
Unknown scan rows: 0
.part files after full stop: 0
Final processes: STOPPED
```

Capture timing:

```text
Completed capture profiles: 26
Average profile elapsed: 5.517 s for 5 IQ segments
119.000M center: 13 profiles, avg 5.532 s
121.000M center: 13 profiles, avg 5.503 s
```

Frequency result:

```text
119.600M: 69 YAMNet rows, 68 bad segments, 2 cross-IQ trigger events
120.350M: 65 YAMNet rows, 6 bad segments, 0 cross-IQ trigger events
```

Conclusion:

```text
In this clean two-frequency test, the pipeline did not fall behind.
The apparent backlog before this test was mainly caused by old runtime data
and temporary .part files while capture was still writing.

The current main overhead is not YAMNet/pipeline throughput.
It is the capture polling structure: each 5-second profile actually takes
about 5.5 seconds, so every frequency group adds about 0.5 seconds overhead.
With more groups, this overhead accumulates.
```
