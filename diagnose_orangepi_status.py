import traceback
import sys
from pathlib import Path

PROJECT_DIR = Path(__file__).resolve().parent / "VHF_统一总控台_实时读取改进"
if str(PROJECT_DIR) not in sys.path:
    sys.path.insert(0, str(PROJECT_DIR))

from scripts.orangepi_control_server import get_status

try:
    status = get_status(include_logs=False, include_monitor=False)
    print("OK", status.get("machine_state"), status.get("counts", {}))
except Exception:
    traceback.print_exc()
