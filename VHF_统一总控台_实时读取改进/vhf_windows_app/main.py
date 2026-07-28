from __future__ import annotations

import sys
from pathlib import Path


def _ensure_project_root_on_path() -> None:
    project_root = Path(__file__).resolve().parent.parent
    text = str(project_root)
    if text not in sys.path:
        sys.path.insert(0, text)


def main() -> int:
    _ensure_project_root_on_path()
    from vhf_windows_app.ui.main_window import run

    return run()


if __name__ == "__main__":
    raise SystemExit(main())
