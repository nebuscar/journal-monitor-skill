#!/usr/bin/env python3
"""Build a credential-free, portable Journal Monitor skill package."""
from __future__ import annotations

import argparse
import json
from pathlib import Path
import shutil
import zipfile

VERSION = "1.0.0"
ROOT = Path(__file__).resolve().parents[1]
DIST = ROOT / "dist"
RUNTIME_FILES = (
    "additional_journals_portal.py", "cost_telemetry.py", "feishu_base.py",
    "frontiers_portal.py", "generic_profiles.py", "ieee_access_portal.py",
    "journal_monitor.py", "query_feishu.py", "query_feishu_sheet.py",
    "query_workbook.py", "schedule_queries.py", "selenium_compat.py",
    "springer_nature_profile.py", "status_report.py", "submission_rules.py",
    "submission_workbook.py",
)


def copy_file(source: Path, destination: Path) -> None:
    if not source.is_file():
        raise FileNotFoundError(f"缺少打包文件：{source}")
    destination.parent.mkdir(parents=True, exist_ok=True)
    shutil.copy2(source, destination)


def stage(stage_root: Path) -> None:
    skill = stage_root / "journal-monitor"
    (skill / "runtime").mkdir(parents=True)
    (skill / "scripts").mkdir(parents=True)
    (skill / "references").mkdir(parents=True)
    (skill / "agents").mkdir(parents=True)
    copy_file(ROOT / "skills/journal-monitor/SKILL.md", skill / "SKILL.md")
    copy_file(ROOT / "INSTALL.md", skill / "INSTALL.md")
    copy_file(ROOT / "skills/journal-monitor/agents/openai.yaml", skill / "agents/openai.yaml")
    copy_file(ROOT / "skills/journal-monitor/scripts/journal_monitor.py", skill / "scripts/journal_monitor.py")
    copy_file(ROOT / "skills/journal-monitor/scripts/setup.py", skill / "scripts/setup.py")
    copy_file(ROOT / "skills/journal-monitor/references/portable-config.md", skill / "references/portable-config.md")
    for name in RUNTIME_FILES:
        copy_file(ROOT / name, skill / "runtime" / name)
    copy_file(ROOT / "requirements.txt", skill / "runtime/requirements.txt")
    copy_file(ROOT / "LICENSE", skill / "runtime/LICENSE")
    vendor = ROOT / "vendor"
    if vendor.is_dir():
        shutil.copytree(vendor, skill / "runtime/vendor")
    copy_file(ROOT / "INSTALL.md", stage_root / "INSTALL.md")
    copy_file(ROOT / "install-skill.ps1", stage_root / "install-skill.ps1")
    (stage_root / "VERSION").write_text(VERSION + "\n", encoding="utf-8")
    forbidden = ("tcn30m513z7k", "NAS925", "19395", "D:\\Projects", "email@outlook.com")
    for path in stage_root.rglob("*"):
        if not path.is_file() or path.suffix.lower() not in {".py", ".md", ".yaml", ".json", ".ps1", ".txt"}:
            continue
        text = path.read_text(encoding="utf-8", errors="ignore")
        leaked = [term for term in forbidden if term in text]
        if leaked:
            raise RuntimeError(f"打包内容包含个人路径或标识：{path} / {leaked}")


def zip_tree(source: Path, archive: Path, top_name: str) -> None:
    archive.parent.mkdir(parents=True, exist_ok=True)
    with zipfile.ZipFile(archive, "w", compression=zipfile.ZIP_DEFLATED, compresslevel=9) as output:
        for path in sorted(source.rglob("*")):
            if path.is_file():
                relative = Path(top_name) / path.relative_to(source)
                output.write(path, relative.as_posix())


def main() -> int:
    parser = argparse.ArgumentParser(description="构建可分发的 Journal Monitor skill 安装包。")
    parser.add_argument("--output-dir", type=Path, default=DIST)
    args = parser.parse_args()
    output = args.output_dir.expanduser().resolve()
    stage_dir = output / ".stage-journal-monitor"
    if stage_dir.exists():
        shutil.rmtree(stage_dir)
    stage_dir.mkdir(parents=True)
    stage(stage_dir)
    zip_path = output / f"journal-monitor-skill-{VERSION}.zip"
    skill_path = output / f"journal-monitor-{VERSION}.skill"
    for path in (zip_path, skill_path):
        if path.exists():
            path.unlink()
    zip_tree(stage_dir, zip_path, f"journal-monitor-skill-{VERSION}")
    zip_tree(stage_dir / "journal-monitor", skill_path, "journal-monitor")
    manifest = {
        "version": VERSION,
        "zip": str(zip_path),
        "skill": str(skill_path),
        "credential_free": True,
        "excluded": [".git", ".venv", "evidence", ".journal-monitor", "private configs", "historical reports"],
    }
    (output / f"journal-monitor-skill-{VERSION}.manifest.json").write_text(
        __import__("json").dumps(manifest, ensure_ascii=False, indent=2), encoding="utf-8"
    )
    shutil.rmtree(stage_dir)
    print(json.dumps(manifest, ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

