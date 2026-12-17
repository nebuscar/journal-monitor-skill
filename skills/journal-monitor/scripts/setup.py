#!/usr/bin/env python3
"""Create a per-user runtime environment for journal-monitor.

This script only prepares dependencies. It never reads source credentials,
opens a journal portal, writes a spreadsheet, or enables a schedule.
"""
from __future__ import annotations
import argparse
import os
from pathlib import Path
import shutil
import subprocess
import sys
import venv


def _package_root() -> Path:
    return Path(__file__).resolve().parents[1]


def _state_root(value: str | None) -> Path:
    if value:
        return Path(os.path.expandvars(value)).expanduser().resolve()
    configured = os.environ.get("JOURNAL_MONITOR_HOME")
    return Path(configured).expanduser().resolve() if configured else Path.home() / ".journal-monitor"


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="为当前用户准备 Journal Monitor 运行环境。")
    parser.add_argument("--state-root", help="状态和虚拟环境目录；默认 ~/.journal-monitor")
    parser.add_argument("--python", default=sys.executable, help="创建虚拟环境所用的 Python")
    parser.add_argument("--skip-browser", action="store_true", help="不安装 Playwright Chromium")
    parser.add_argument("--upgrade-pip", action="store_true")
    args = parser.parse_args(argv)
    state = _state_root(args.state_root)
    env_dir = state / "venv"
    package = _package_root()
    requirements = package / "runtime" / "requirements.txt"
    if not requirements.is_file():
        requirements = package / "requirements.txt"
    state.mkdir(parents=True, exist_ok=True)
    if not env_dir.exists():
        builder = venv.EnvBuilder(with_pip=True, clear=False, symlinks=False)
        builder.create(env_dir)
    scripts = env_dir / ("Scripts" if os.name == "nt" else "bin")
    python = scripts / ("python.exe" if os.name == "nt" else "python")
    if not python.is_file():
        raise SystemExit("虚拟环境创建失败。")
    if args.upgrade_pip:
        subprocess.run([str(python), "-m", "pip", "install", "--upgrade", "pip"], check=True)
    subprocess.run([str(python), "-m", "pip", "install", "-r", str(requirements)], check=True)
    if not args.skip_browser:
        subprocess.run([str(python), "-m", "playwright", "install", "chromium"], check=True)
    print(f"环境已准备：{env_dir}")
    print("下一步：使用 skills/journal-monitor/scripts/journal_monitor.py doctor 检查依赖。")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

