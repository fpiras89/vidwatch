"""Export a run as a Markdown or plain-text document."""
from __future__ import annotations

import re
import sys
from datetime import datetime
from pathlib import Path

from . import report

FORMATS = ("md", "txt")


def resolve_format(path: str, explicit: str | None) -> str:
    if explicit:
        return explicit
    return "txt" if Path(path).suffix.lower() == ".txt" else "md"


def _meta_lines(ev: dict | None, engine: str, model: str | None, question: str | None) -> list[tuple[str, str]]:
    rows = []
    if ev:
        rows.append(("Source", ev.get("origin_url") or ev["source"]))
        if ev.get("uploader"):
            rows.append(("Uploader", ev["uploader"]))
        rows.append(("Duration", report.ts(ev["duration"])))
        if ev.get("selected_chapter"):
            rows.append(("Chapter", ev["selected_chapter"]))
        elif ev["focused"]:
            rows.append(("Range", f"{report.ts(ev['focus_start'])} - {report.ts(ev['focus_end'])}"))
        rows.append(("Evidence", f"{len(ev['frames'])} frames ({ev['detail']} detail), transcript: "
                                 f"{ev['transcript_source'] or ev['transcript_state']}"))
    rows.append(("Engine", f"{engine}{f' ({model})' if model else ''}"))
    if question:
        rows.append(("Question", question))
    rows.append(("Generated", datetime.now().strftime("%Y-%m-%d %H:%M")))
    return rows


def markdown(*, ev: dict | None, title: str, engine: str, model: str | None, question: str | None,
             answer: str | None, include_transcript: bool, include_report: bool) -> str:
    out = [f"# {title}", ""]
    out += [f"- **{k}:** {v}" for k, v in _meta_lines(ev, engine, model, question)]
    if answer:
        out += ["", "## Answer", "", answer.strip()]
    if ev and ev.get("chapters") and not include_report:  # the report has its own chapter table
        out += ["", "## Chapters", "", report.chapter_table(ev)]
    if ev and include_transcript:
        out += ["", "## Transcript", ""]
        out += ["```", ev["transcript_text"], "```"] if ev["transcript_text"] else [f"_{ev['transcript_state']}_"]
    if ev and include_report:
        body = report.render(ev, keep_hint=False).split("\n", 2)[-1]  # drop the report's own H1
        out += ["", "## Evidence report", "", body.replace("\n## ", "\n### ")]
    return "\n".join(out).rstrip() + "\n"


def to_text(md: str) -> str:
    """Plain-text rendering of the Markdown document: headings underlined, inline markup removed."""
    lines, in_code = [], False
    for line in md.splitlines():
        if line.startswith("```"):
            in_code = not in_code
            continue
        if in_code:
            lines.append(line)
            continue
        m = re.match(r"^(#{1,6})\s+(.*)$", line)
        if m:
            text = _inline(m.group(2))
            lines += [text, ("=" if len(m.group(1)) == 1 else "-") * len(text)]
            continue
        if re.match(r"^\|[-| :]+\|$", line):  # table separator row
            continue
        if line.startswith("|"):
            line = "  ".join(cell.strip() for cell in line.strip("|").split("|"))
        line = re.sub(r"^(\s*)[-*]\s+", r"\1- ", line)
        lines.append(_inline(line))
    return "\n".join(lines).rstrip() + "\n"


def _inline(text: str) -> str:
    text = re.sub(r"\*\*(.+?)\*\*", r"\1", text)
    text = re.sub(r"(?<![\w*])\*(?!\s)(.+?)(?<!\s)\*(?!\w)", r"\1", text)
    text = re.sub(r"(?<!\w)_(?!\s)(.+?)(?<!\s)_(?!\w)", r"\1", text)
    text = re.sub(r"`([^`]*)`", r"\1", text)
    return re.sub(r"\[([^\]]+)\]\(([^)]+)\)", r"\1 (\2)", text)


def write(path: str, fmt: str, document_md: str) -> Path:
    target = Path(path).expanduser().resolve()
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text(to_text(document_md) if fmt == "txt" else document_md, encoding="utf-8")
    print(f"[vidwatch] saved {fmt} to {target}", file=sys.stderr)
    return target


def default_title(ev: dict | None, source: str) -> str:
    if ev and ev.get("title"):
        return ev["title"] + (f" - {ev['selected_chapter']}" if ev.get("selected_chapter") else "")
    return Path(source).name if not re.match(r"^https?://", source) else source
