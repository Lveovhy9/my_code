# VHF runnable backup 20260723_102602

This backup keeps the runnable code path that was verified against the Orange Pi control server.

## Included

- `VHF_统一总控台_实时读取改进`
  - Windows upper-control GUI: `orangepi_upper_control.py`
  - legacy/local control entry: `vhf_control_center.py`
  - Orange Pi control scripts: `scripts/`
  - realtime capture code and required RTL-SDR DLLs: `rtl_iq_capture_windows/`
  - AM demodulation, YAMNet alarm, local alarm, artifact helpers: `am解调算法/`
  - model directories: `yamnet_1/`, `my_yamnet_jam_model_v6/`
  - run scripts, requirements, architecture/deployment docs
- `VHF框架`
  - frequency configuration GUI: `vhf_frequency_gui.py`
  - current monitor point config files
  - README and run script

## Excluded

- runtime IQ files and `.iq.part`
- logs
- alarm artifacts
- generated WAV/audio output
- generated CSV/JSONL result tables
- `__pycache__`
- old copied GUI source and packaged `.dist` output
- historical runtime test folders

## Last smoke test

On 2026-07-23, the following chain was verified:

```text
Windows -> http://192.168.99.170:8787
GET /api/health -> ok=true
POST /api/start -> cloud/pipeline/capture started
GET /api/status?logs=0&monitor=1&lite=1 -> RUNNING
GET /api/events?logs=0&monitor=1&lite=1&interval=1 -> SSE status events received
POST /api/stop -> capture/pipeline/cloud stopped
```

Final state after the smoke test was `STOPPED`.
