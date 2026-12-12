#!/usr/bin/env python3
"""Run the vidwatch CLI from the skill, wherever it is installed.

Order: $VIDWATCH_HOME (a vidwatch project folder, run with `uv run`), then the
project this skill lives in (skills/vidwatch/ inside the repo, also when the
skill folder is a link to it), then a `vidwatch` executable on PATH.
"""
from __future__ import annotations

import os
import shutil
import subprocess
import sys
from pathlib import Path


def _is_project(path: Path) -> bool:
    pyproject = path / "pyproject.toml"
    try:
        return pyproject.is_file() and 'name = "vidwatch"' in pyproject.read_text(encoding="utf-8")
    except OSError:
        return False


def find_command() -> list[str]:
    candidates = []
    if os.environ.get("VIDWATCH_HOME"):
        candidates.append(Path(os.environ["VIDWATCH_HOME"]).expanduser())
    here = Path(__file__).resolve()  # resolves a linked skill folder back to the repo
    candidates.append(here.parents[3] if len(here.parents) > 3 else here.parent)
    uv = shutil.which("uv")
    for project in candidates:
        if uv and _is_project(project):
            return [uv, "run", "--quiet", "--project", str(project), "vidwatch"]
    exe = shutil.which("vidwatch")
    if exe:
        return [exe]
    raise SystemExit("vidwatch not found. Install uv and set VIDWATCH_HOME to the vidwatch project folder, "
                     "or install it with `uv tool install -e <project folder>`.")


if __name__ == "__main__":
    raise SystemExit(subprocess.call([*find_command(), *sys.argv[1:]]))
