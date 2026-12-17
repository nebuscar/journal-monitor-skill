#!/usr/bin/env python3
"""Launch the packaged journal-monitor runtime with the per-user environment."""
from __future__ import annotations

import os
from pathlib import Path
import runpy
import sys


def _state_root() -> Path:
    configured = os.environ.get("JOURNAL_MONITOR_HOME")
    return Path(configured).expanduser().resolve() if configured else Path.home() / ".journal-monitor"


def _reexec_user_environment() -> None:
    if os.environ.get("JOURNAL_MONITOR_BOOTSTRAPPED") == "1":
        return
    state = _state_root()
    python = state / "venv" / ("Scripts/python.exe" if os.name == "nt" else "bin/python")
    if not python.is_file():
        return
    try:
        same = Path(sys.executable).resolve() == python.resolve()
    except OSError:
        same = False
    if same:
        return
    environment = os.environ.copy()
    environment["JOURNAL_MONITOR_BOOTSTRAPPED"] = "1"
    os.execve(str(python), [str(python), str(Path(__file__).resolve()), *sys.argv[1:]], environment)


def main() -> int:
    _reexec_user_environment()
    here = Path(__file__).resolve()
    skill_root = here.parents[1]
    package_runtime = skill_root / "runtime" / "journal_monitor.py"
    repo_runtime = skill_root.parents[1] / "journal_monitor.py"
    runtime = package_runtime if package_runtime.is_file() else repo_runtime
    if not runtime.is_file():
        print("未找到 journal_monitor.py；请先运行安装包中的 setup.py。", file=sys.stderr)
        return 2
    sys.path.insert(0, str(runtime.parent))
    sys.argv[0] = str(runtime)
    runpy.run_path(str(runtime), run_name="__main__")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
