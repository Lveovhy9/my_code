Double-click one of these files:

1. enable_normal_detection.bat
   Uses the real YAMNet and alarm model results.

2. enable_demo_alarm_pattern.bat
   Uses this deterministic five-window demonstration pattern:
   BAD, NORMAL, BAD, NORMAL, BAD
   The alarm is triggered at W5 when the count reaches 3/5.

Both files:
- update only scripts\realtime_monitor.env;
- upload the env file to the Orange Pi;
- restart the existing VHF services so the setting takes effect;
- do not modify any Python source code;
- save the previous local env in mode_switch_backups.

Normal mode values:
TEST_FORCE_BAD_IQ_FILES=0
TEST_FORCE_WINDOW_PATTERN=

Demo mode values:
TEST_FORCE_BAD_IQ_FILES=0
TEST_FORCE_WINDOW_PATTERN=BAD,NORMAL,BAD,NORMAL,BAD
