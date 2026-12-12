"""Render collected evidence as upstream watch.py's markdown report."""
from __future__ import annotations

from . import vendor  # noqa: F401
from frames import format_time  # noqa: E402


def render(ev: dict, *, keep_hint: bool = True) -> str:
    out: list[str] = []
    p = out.append
    p("# watch: video report")
    p("")
    p(f"- **Source:** {ev['source']}")
    if ev.get("origin_url"):
        p(f"- **Original URL:** {ev['origin_url']}")
    if ev.get("video_path"):
        p(f"- **Local media:** `{ev['video_path']}`")
    if ev.get("visual_error"):
        p(f"- **Visual status:** {ev['visual_error']}")
    if ev["errors"]:
        p("- **Result:** partial evidence" if ev["frames"] or ev["transcript_text"] else "- **Result:** unavailable evidence")
    if ev.get("title"):
        p(f"- **Title:** {ev['title']}")
    if ev.get("uploader"):
        p(f"- **Uploader:** {ev['uploader']}")
    p(f"- **Duration:** {format_time(ev['duration'])} ({ev['duration']:.1f}s)")
    if ev["focused"]:
        p(f"- **Focus range:** {format_time(ev['focus_start'])} → {format_time(ev['focus_end'])} "
          f"({ev['focus_duration']:.1f}s)")
    if ev.get("width") and ev.get("height"):
        p(f"- **Resolution:** {ev['width']}x{ev['height']} ({ev.get('codec') or 'unknown codec'})")
    p(f"- **Detail:** {ev['detail']}")
    fm = ev["frame_meta"]
    if ev["detail"] != "transcript":
        count = fm.get("selected_count", 0)
        cap = "unlimited" if ev["detail_budget"] is None else str(ev["detail_budget"])
        fallback = " fallback" if fm.get("fallback") else ""
        deduped = fm.get("deduped_count", 0)
        dedup = f", {deduped} near-duplicate{'s' if deduped != 1 else ''} dropped" if deduped else ""
        mode = "focused" if ev["focused"] else "full"
        p(f"- **Frames:** {count} selected from {fm.get('candidate_count', count)} candidates "
          f"({fm.get('engine', 'scene')}{fallback}{dedup}, {mode} range, budget {ev['frame_budget']}, cap {cap})")
    elif not ev["cue_count"]:
        p("- **Frames:** skipped (transcript detail)")
    if ev["cue_count"]:
        drop = f", {ev['cue_dropped']} dropped outside range" if ev["cue_dropped"] else ""
        p(f"- **Cue frames:** {ev['cue_count']} at transcript-flagged timestamps (transcript-cue{drop})")
    if ev.get("selected_chapter"):
        p(f"- **Chapter:** {ev['selected_chapter']}")
    if ev.get("chapters"):
        per = fm.get("per_chapter")
        note = (f", frames shared by chapter length, {fm.get('heatmap_peaks', 0)} most-replayed"
                f"{', ' + str(fm['blank_skipped']) + ' blank title cards skipped' if fm.get('blank_skipped') else ''}"
                if per else "")
        p(f"- **Chapters:** {len(ev['chapters'])} ({ev.get('chapter_source') or 'metadata'}{note})")
    if ev["frames"]:
        p(f"- **Frame size:** max {ev['resolution']}px wide, max 1998px tall")
    if ev["transcript_text"]:
        in_range = " in range" if ev["focused"] else ""
        p(f"- **Transcript:** {ev['transcript_segment_count']} segments{in_range} "
          f"(via {ev['transcript_source'] or 'captions'})")
    else:
        p(f"- **Transcript:** {ev['transcript_state']}")
    if ev["gaps"]:
        p("- **Transcript status:** partial; missing intervals:")
        for gap in ev["gaps"]:
            end = gap["end"] if gap["end"] is not None else ev["duration"]
            p(f"  - {format_time(gap['start'])} → {format_time(end)}")
    if ev["detail"] == "token-burner" and len(ev["frames"]) > 250:
        p("")
        p(f"> **Warning:** token-burner detail selected {len(ev['frames'])} frames. "
          "This may use a large number of image tokens.")
    if not ev["focused"] and ev["duration"] > 600 and ev["detail"] not in ("transcript", "token-burner"):
        p("")
        p(f"> **Warning:** This is a {int(ev['duration'] // 60)}-minute video. Frame coverage is sparse at this "
          f"length under `{ev['detail']}` detail. "
          + ("Use `--chapter NAME` to give one chapter the whole frame budget, or `--detail token-burner` "
             "for a frame every 30 s plus every scene change." if ev.get("chapters") else
             "Use `--start`/`--end` to zoom into a section, or `--detail token-burner` to keep every "
             "scene-change frame."))
    if ev.get("chapters"):
        p("")
        p("## Chapters")
        p("")
        p(chapter_table(ev))
    if ev.get("heatmap_peaks"):
        p("")
        p("**Most replayed moments:** " + ", ".join(
            f"{format_time(h['t'])} ({h['value']:.2f})" for h in ev["heatmap_peaks"]))
    p("")
    p("## Frames")
    p("")
    if ev["frames"]:
        p("Frames are in chronological order; `t=MM:SS` is the absolute timestamp in the source video.")
        p("")
        for f in ev["frames"]:
            chapter = f", chapter={f['chapter']}" if f.get("chapter") else ""
            p(f"- `{f['path']}` (t={format_time(f['t'])}, reason={f['reason']}{chapter})")
    else:
        p("_No frames extracted._")
    p("")
    p("## Transcript")
    p("")
    if ev["transcript_text"]:
        label = ev["transcript_source"] or "captions"
        if ev["focused"]:
            p(f"_Source: {label}. Filtered to {format_time(ev['focus_start'])} → {format_time(ev['focus_end'])}:_")
        else:
            p(f"_Source: {label}._")
        p("")
        p("```")
        p(ev["transcript_text"])
        p("```")
    else:
        p(f"_{ev['transcript_state'].capitalize()}._")
    if ev["errors"]:
        p("")
        p("## Unavailable evidence")
        for error in ev["errors"]:
            p(f"- {error}")
    if keep_hint:
        p("")
        p("---")
        p(f"_Work dir: `{ev['work_dir']}` (ask follow-ups with `vidwatch ask \"{ev['work_dir']}\" -q ...`)._")
    return "\n".join(out)


def chapter_table(ev: dict) -> str:
    per = (ev.get("frame_meta") or {}).get("per_chapter") or {}
    counts = {}
    for f in ev["frames"]:
        counts[f.get("chapter")] = counts.get(f.get("chapter"), 0) + 1
    rows = ["| # | Start | End | Chapter | Frames |", "|---|---|---|---|---|"]
    for i, c in enumerate(ev["chapters"], 1):
        n = counts.get(c["title"], 0) if (per or counts) else ""
        rows.append(f"| {i} | {format_time(c['start'])} | {format_time(c['end'])} | {c['title']} | {n} |")
    return "\n".join(rows)


def header(ev: dict) -> str:
    """Compact metadata block used as context for AI analyzers."""
    lines = [f"Source: {ev['source']}"]
    if ev.get("title"):
        lines.append(f"Title: {ev['title']}")
    if ev.get("uploader"):
        lines.append(f"Uploader: {ev['uploader']}")
    lines.append(f"Duration: {format_time(ev['duration'])}")
    if ev["focused"]:
        lines.append(f"Focus range: {format_time(ev['focus_start'])} -> {format_time(ev['focus_end'])}")
    if ev.get("selected_chapter"):
        lines.append(f"Chapter: {ev['selected_chapter']}")
    if ev.get("chapters"):
        lines.append("Chapters (from the video's metadata):")
        lines += [f"  {format_time(c['start'])}-{format_time(c['end'])} {c['title']}" for c in ev["chapters"]]
    if ev.get("heatmap_peaks"):
        lines.append("Most replayed by viewers: " + ", ".join(format_time(h["t"]) for h in ev["heatmap_peaks"]))
    lines.append(f"Frames: {len(ev['frames'])} ({ev['detail']} detail)")
    lines.append(f"Transcript: {ev['transcript_source'] or ev['transcript_state']}")
    if ev["gaps"]:
        spans = ", ".join(f"{format_time(g['start'])}-{format_time(g['end'] if g['end'] is not None else ev['duration'])}"
                          for g in ev["gaps"])
        lines.append(f"Transcript missing intervals: {spans}")
    for error in ev["errors"]:
        lines.append(f"Unavailable evidence: {error}")
    return "\n".join(lines)


def frame_label(frame: dict) -> str:
    chapter = f" [chapter: {frame['chapter']}]" if frame.get("chapter") else ""
    replay = " [most replayed]" if str(frame.get("reason", "")).startswith("most-replayed") else ""
    return f"Frame t={format_time(frame['t'])}{chapter}{replay}"


def ts(seconds: float) -> str:
    return format_time(seconds)
