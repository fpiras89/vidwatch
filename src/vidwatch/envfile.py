"""Load API keys and settings from .env files into the process environment.

Precedence (first wins): variables already set in the shell, --env-file PATH,
./.env in the current directory, then ~/.config/watch/.env. Values are parsed
literally (no expansion) by upstream's parser and are never printed.
"""
from __future__ import annotations

import os
from pathlib import Path

from . import vendor  # noqa: F401
from config import CONFIG_FILE, read_env_file  # noqa: E402

KNOWN_KEYS = ("ANTHROPIC_API_KEY", "GEMINI_API_KEY", "GROQ_API_KEY", "OPENAI_API_KEY")


def candidate_files(explicit: str | None) -> list[Path]:
    files = []
    if explicit:
        path = Path(explicit).expanduser().resolve()
        if not path.is_file():
            raise SystemExit(f"--env-file not found: {path}")
        files.append(path)
    files += [Path.cwd() / ".env", CONFIG_FILE]
    seen, unique = set(), []
    for path in files:
        key = str(path.resolve()) if path.exists() else str(path)
        if key not in seen:
            seen.add(key)
            unique.append(path)
    return unique


def load(explicit: str | None = None) -> list[Path]:
    """Apply .env files without overriding variables that are already set. Returns files used."""
    used = []
    for path in candidate_files(explicit):
        if not path.is_file():
            continue
        values = read_env_file(path)
        applied = False
        for name, value in values.items():
            if value and not os.environ.get(name):
                os.environ[name] = value
                applied = True
        if applied:
            used.append(path)
    return used


def key_status() -> dict[str, bool]:
    """Which known API keys resolve (presence only, never values)."""
    return {name: bool(os.environ.get(name, "").strip()) for name in KNOWN_KEYS}
