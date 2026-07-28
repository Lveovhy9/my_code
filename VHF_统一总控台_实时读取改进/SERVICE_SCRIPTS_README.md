# VHF service scripts

## Run from Windows

Double-click:

- `start_orangepi_control_server.bat`: start only the control server.
- `stop_orangepi_control_server.bat`: stop only the control server.
- `restart_orangepi_control_server.bat`: restart only the control server.
- `stop_orangepi_services.bat`: stop capture, pipeline, cloud, and control server.
- `restart_orangepi_services.bat`: stop all services, then start control server and the complete realtime monitor.
- `clear_orangepi_runtime_data.bat`: stop monitoring and clear normal IQ files,
  processing CSV files, temporary demodulated audio, and runtime logs.

The BAT files use the Ethernet address `192.168.50.2`. The all-service BAT
files also try the WiFi address `192.168.177.170` if Ethernet is unavailable.

Each complete restart creates a new `run_id` and passes it to the capture,
pipeline, and cloud processes.

## Run on Orange Pi

From the project directory:

```sh
sh scripts/stop_all_services.sh
sh scripts/restart_all_services.sh
```

The remote project path used by the Windows scripts is:

```text
/home/orangepi/vhf_realtime_control_center_20260707
```

Stopping these services does not delete IQ files, result tables, alarm records,
configuration files, or logs.

## Clear runtime data

Double-click `clear_orangepi_runtime_data.bat`, enter the Orange Pi IP address,
and type `CLEAR` when prompted.

The clear script preserves source code, models, frequency configuration, and
archived alarm artifacts. Monitoring remains stopped after the operation and
must be started again from the GUI.

## Control server boot autostart

Only the Orange Pi control server is currently configured to start at boot:

```text
vhf-control-autostart.service
```

This unit calls the existing `scripts/start_control_server.sh`. It does not
start or stop cloud, pipeline, the model, or RTL-SDR capture.

Check status:

```sh
systemctl is-enabled vhf-control-autostart.service
systemctl status vhf-control-autostart.service
```

Disable boot autostart:

```sh
sudo systemctl disable vhf-control-autostart.service
```
