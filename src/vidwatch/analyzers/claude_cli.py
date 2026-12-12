"""Analyze collected evidence with headless Claude Code (`claude -p`).

Uses your Claude Code login; no API key. Only the Read tool is available, and
only inside the run's work dir, so Claude can view the frame images and nothing else.
"""
from __future__ import annotations

import os
import shutil
import subprocess
import sys

from .. import report
from .prompts import SYSTEM, question_text

DEFAULT_TIMEOUT = 1800.0


def _log(message: str) -> None:
    print(f"[vidwatch] {message}", file=sys.stderr)


def find_claude() -> str | None:
    return shutil.which("claude")


def build_prompt(ev: dict, question: str | None) -> str:
    frames = "\n".join(f"- {report.frame_label(f)}: {f['path']}" for f in ev["frames"]) or "(no frames extracted)"
    transcript = ev["transcript_text"] or f"(No transcript: {ev['transcript_state']}.)"
    read_step = ("First use the Read tool to view EVERY frame image listed below (read them in parallel "
                 "batches); do not skip any. Then answer.\n\n") if ev["frames"] else ""
    return (f"{SYSTEM}\n\n{read_step}"
            f"<video_metadata>\n{report.header(ev)}\n</video_metadata>\n\n"
            f"<frames>\n{frames}\n</frames>\n\n"
            f"<transcript>\n{transcript}\n</transcript>\n\n"
            f"Question: {question_text(question)}\n\n"
            "Reply with only the answer, in Markdown.")


def analyze(ev: dict, question: str | None, *, model: str | None = None, effort: str | None = None) -> str:
    exe = find_claude()
    if not exe:
        raise SystemExit("The claude-cli engine needs Claude Code (`claude`) on PATH.")
    work = ev["work_dir"]
    cmd = [exe, "-p", "--output-format", "text", "--tools", "Read", "--allowedTools", "Read",
           "--add-dir", work, "--no-session-persistence"]
    if model:
        cmd += ["--model", model]
    timeout = float(os.environ.get("WATCH_CLAUDE_CLI_TIMEOUT") or DEFAULT_TIMEOUT)
    if effort:
        _log("note: --effort is ignored by the claude-cli engine.")
    _log(f"asking Claude Code ({len(ev['frames'])} frames)… this can take a few minutes")
    try:
        result = subprocess.run(cmd, input=build_prompt(ev, question), cwd=work, capture_output=True,
                                encoding="utf-8", errors="replace", timeout=timeout)
    except subprocess.TimeoutExpired:
        raise SystemExit(f"claude -p timed out after {int(timeout)}s (set WATCH_CLAUDE_CLI_TIMEOUT).") from None
    except OSError as exc:
        raise SystemExit(f"Cannot run claude ({type(exc).__name__}: {exc}).") from None
    answer = (result.stdout or "").strip()
    if result.returncode != 0 or not answer:
        detail = (result.stderr or result.stdout or "").strip()[-1500:]
        raise SystemExit(f"claude -p failed (exit {result.returncode}): {detail or 'no output'}")
    return answer
