"""Chapter-aware frame selection from YouTube metadata (chapters + "most replayed" heatmap).

Scene detection alone over-samples busy footage (handheld intros) and misses
screen recordings whose content changes gradually. When a video has chapters,
the frame budget is shared across chapters by length; inside each chapter the
range is split into equal slots, and each slot takes a scene-change frame when
one falls inside it, otherwise a frame at the slot's midpoint. Peaks of the
"most replayed" heatmap get a share of the budget. Blank title cards are skipped.
"""
from __future__ import annotations

import json
import math
import re
import shutil
import subprocess
from pathlib import Path

from . import vendor  # noqa: F401
from frames import extract_at_timestamps, extract_scene_candidates  # noqa: E402
from runtime import run_text  # noqa: E402

TITLE_CARD_SKIP = 4.0        # seconds after a chapter start where grid frames are not placed
BLANK_EDGE_DENSITY = 3.0     # per-mille strong edges; title cards/gradients score ~0, UI screens 20+
EDGE_STEP = 20               # grayscale step counted as a strong edge
THUMB_W, THUMB_H = 128, 72
HEATMAP_MIN_VALUE = 0.5      # normalized "most replayed" value (0-1) a peak must reach
UNCAPPED_SLOT_SECONDS = 30   # token-burner: at least one frame per this many seconds
DUPLICATE_MAX_PIXELS = 2     # frames are duplicates when at most this many 128x72 pixels change strongly


# --------------------------------------------------------------------------- metadata

def load_metadata(info_path: str | None, video_path: str | None) -> dict:
    """Chapters and heatmap from yt-dlp's info.json, else chapters embedded in a local file."""
    chapters, heatmap, source = [], [], None
    if info_path and Path(info_path).is_file():
        try:
            raw = json.loads(Path(info_path).read_text(encoding="utf-8"))
        except (OSError, ValueError):
            raw = {}
        chapters = _clean_chapters(raw.get("chapters"))
        heatmap = [{"start": float(h["start_time"]), "end": float(h["end_time"]), "value": float(h["value"])}
                   for h in raw.get("heatmap") or []
                   if isinstance(h, dict) and {"start_time", "end_time", "value"} <= h.keys()]
        source = "youtube" if chapters else None
    if not chapters and video_path:
        chapters = _embedded_chapters(video_path)
        source = "embedded" if chapters else None
    return {"chapters": chapters, "heatmap": heatmap, "chapter_source": source}


def _clean_chapters(items) -> list[dict]:
    out = []
    for c in items or []:
        try:
            start, end = float(c["start_time"]), float(c["end_time"])
        except (KeyError, TypeError, ValueError):
            continue
        if end > start:
            out.append({"title": str(c.get("title") or f"Chapter {len(out) + 1}").strip(), "start": start, "end": end})
    return sorted(out, key=lambda c: c["start"])


def _embedded_chapters(video_path: str) -> list[dict]:
    if not shutil.which("ffprobe"):
        return []
    result = run_text(["ffprobe", "-v", "error", "-print_format", "json", "-show_chapters", str(video_path)])
    if result.returncode != 0:
        return []
    try:
        items = json.loads(result.stdout).get("chapters") or []
    except ValueError:
        return []
    return _clean_chapters([{"start_time": c.get("start_time"), "end_time": c.get("end_time"),
                             "title": (c.get("tags") or {}).get("title")} for c in items])


def find_chapter(chapters: list[dict], query: str) -> dict:
    """Match --chapter by 1-based number or case-insensitive title substring."""
    if not chapters:
        raise SystemExit("--chapter needs a video with chapters; this one has none.")
    listing = "\n".join(f"  {i}. {c['title']}" for i, c in enumerate(chapters, 1))
    if query.strip().isdigit():
        n = int(query)
        if 1 <= n <= len(chapters):
            return chapters[n - 1]
        raise SystemExit(f"--chapter {n} is out of range. Chapters:\n{listing}")
    q = query.strip().lower()
    exact = [c for c in chapters if c["title"].lower() == q]
    matches = exact or [c for c in chapters if q in c["title"].lower()]
    if len(matches) == 1:
        return matches[0]
    problem = "matches several chapters" if matches else "matches no chapter"
    raise SystemExit(f"--chapter {query!r} {problem}. Use a number or a more specific title:\n{listing}")


def clip_chapters(chapters: list[dict], start: float, end: float) -> list[dict]:
    out = []
    for c in chapters:
        s, e = max(c["start"], start), min(c["end"], end)
        if e - s >= 1.0:
            out.append({**c, "start": s, "end": e})
    return out


def heatmap_peaks(heatmap: list[dict], start: float, end: float, limit: int) -> list[dict]:
    """Local maxima of the heatmap inside [start, end], strongest first, spaced apart."""
    if limit <= 0 or len(heatmap) < 3:
        return []
    peaks = []
    for i, h in enumerate(heatmap):
        prev_v = heatmap[i - 1]["value"] if i > 0 else -1
        next_v = heatmap[i + 1]["value"] if i + 1 < len(heatmap) else -1
        mid = (h["start"] + h["end"]) / 2
        if h["value"] >= HEATMAP_MIN_VALUE and h["value"] >= prev_v and h["value"] >= next_v and start <= mid <= end:
            peaks.append({"t": mid, "value": h["value"]})
    spacing = 2 * max((h["end"] - h["start"]) for h in heatmap)
    chosen: list[dict] = []
    for p in sorted(peaks, key=lambda p: -p["value"]):
        if all(abs(p["t"] - c["t"]) >= spacing for c in chosen):
            chosen.append(p)
        if len(chosen) >= limit:
            break
    return sorted(chosen, key=lambda p: p["t"])


def chapter_at(chapters: list[dict], t: float) -> str | None:
    for c in chapters:
        if c["start"] <= t < c["end"]:
            return c["title"]
    return chapters[-1]["title"] if chapters and t >= chapters[-1]["end"] - 0.5 else None


# --------------------------------------------------------------------------- budget

def allocate(chapters: list[dict], budget: int | None) -> list[int]:
    """Frames per chapter, proportional to length (largest remainder), at least one each."""
    lengths = [c["end"] - c["start"] for c in chapters]
    if budget is None:
        return [max(1, math.ceil(n / UNCAPPED_SLOT_SECONDS)) for n in lengths]
    if budget < len(chapters):  # Fewer frames than chapters: the longest chapters get one each.
        order = sorted(range(len(chapters)), key=lambda i: -lengths[i])[:budget]
        return [1 if i in order else 0 for i in range(len(chapters))]
    minimum = 2 if budget >= 2 * len(chapters) else 1
    spare = budget - minimum * len(chapters)
    total = sum(lengths)
    shares = [spare * n / total for n in lengths]
    counts = [minimum + int(s) for s in shares]
    leftover = budget - sum(counts)
    for i in sorted(range(len(chapters)), key=lambda i: -(shares[i] - int(shares[i])))[:leftover]:
        counts[i] += 1
    return counts


def slots_for(chapter: dict, n: int) -> list[tuple[float, float]]:
    """n equal slots inside the chapter, skipping the title-card seconds at its start."""
    start = chapter["start"] + min(TITLE_CARD_SKIP, (chapter["end"] - chapter["start"]) / 4)
    width = (chapter["end"] - start) / n
    return [(start + i * width, start + (i + 1) * width) for i in range(n)]


# --------------------------------------------------------------------------- image checks

def _gray_thumbs(paths: list[Path]) -> list[bytes | None]:
    out = []
    for p in paths:
        r = subprocess.run(["ffmpeg", "-hide_banner", "-loglevel", "error", "-i", str(p), "-vf",
                            f"scale={THUMB_W}:{THUMB_H},format=gray", "-f", "rawvideo", "-"], capture_output=True)
        out.append(r.stdout if r.returncode == 0 and len(r.stdout) == THUMB_W * THUMB_H else None)
    return out


def edge_density(thumb: bytes) -> float:
    strong = 0
    for y in range(THUMB_H):
        row = thumb[y * THUMB_W:(y + 1) * THUMB_W]
        strong += sum(1 for a, b in zip(row, row[1:]) if abs(a - b) > EDGE_STEP)
    return 1000 * strong / (THUMB_H * (THUMB_W - 1))


def blank_flags(paths: list[Path]) -> list[bool]:
    """True for near-featureless frames (title cards, solid/gradient slides). Fail-open: False."""
    return [t is not None and edge_density(t) < BLANK_EDGE_DENSITY for t in _gray_thumbs(paths)]


def drop_duplicates(frames: list[dict]) -> tuple[list[dict], int]:
    """Drop frames identical to the previous kept one (static screen while the presenter talks).

    Compared at 128x72 and counting strongly changed pixels, so a newly typed line of code
    still counts as a change (a mean over a tiny thumbnail would hide it).
    """
    thumbs = _gray_thumbs([Path(f["path"]) for f in frames])
    kept, last, dropped = [], None, 0
    for frame, thumb in zip(frames, thumbs):
        if thumb is not None and last is not None and \
                sum(1 for a, b in zip(thumb, last) if abs(a - b) > EDGE_STEP) <= DUPLICATE_MAX_PIXELS:
            Path(frame["path"]).unlink(missing_ok=True)
            dropped += 1
            continue
        kept.append(frame)
        last = thumb if thumb is not None else last
    for i, frame in enumerate(kept):
        frame["index"] = i
    return kept, dropped


# --------------------------------------------------------------------------- selection

def select_frames(video_path: str, work: Path, *, chapters: list[dict], heatmap: list[dict],
                  start: float, end: float, max_frames: int | None, resolution: int,
                  use_scenes: bool, dedup: bool) -> tuple[list[dict], dict]:
    """Pick frames per chapter. Returns (frames, meta) like upstream's extract_* engines."""
    chapters = clip_chapters(chapters, start, end)
    if not chapters:
        raise SystemExit("No chapters overlap the selected range.")
    out_dir = work / "frames"
    scene_dir, grid_dir = work / "candidates-scene", work / "candidates-grid"

    peak_budget = 0 if max_frames is None else min(10, max_frames // 10)
    peaks = heatmap_peaks(heatmap, start, end, peak_budget if max_frames is not None else 10)
    chapter_budget = None if max_frames is None else max_frames - len(peaks)
    counts = allocate(chapters, chapter_budget)

    scenes: list[dict] = []
    blank_scenes = 0
    if use_scenes:
        scenes = extract_scene_candidates(video_path, scene_dir, resolution=resolution, max_frames=None,
                                          start_seconds=start or None, end_seconds=end)
        flags = blank_flags([Path(s["path"]) for s in scenes])
        blank_scenes = sum(flags)
        scenes = [s for s, blank in zip(scenes, flags) if not blank]

    picks: list[dict] = []   # {"t", "reason", "chapter", "scene"?}
    for chapter, n in zip(chapters, counts):
        for lo, hi in slots_for(chapter, n) if n else []:
            mid = (lo + hi) / 2
            inside = [s for s in scenes if lo <= s["timestamp_seconds"] < hi]
            if inside:
                best = min(inside, key=lambda s: abs(s["timestamp_seconds"] - mid))
                picks.append({"t": best["timestamp_seconds"], "reason": "scene-change",
                              "chapter": chapter["title"], "scene": best})
            else:
                picks.append({"t": mid, "reason": "chapter-coverage", "chapter": chapter["title"]})
        if max_frames is None:  # token-burner: also keep every remaining scene change in the chapter
            used = {id(p.get("scene")) for p in picks}
            for s in scenes:
                if chapter["start"] <= s["timestamp_seconds"] < chapter["end"] and id(s) not in used:
                    picks.append({"t": s["timestamp_seconds"], "reason": "scene-change",
                                  "chapter": chapter["title"], "scene": s})
    for p in peaks:
        picks.append({"t": p["t"], "reason": f"most-replayed ({p['value']:.2f})",
                      "chapter": chapter_at(chapters, p["t"])})

    # Grab the non-scene picks in one pass, retrying blank ones a few seconds later.
    grid = [p for p in picks if "scene" not in p]
    if grid:
        frames, _ = extract_at_timestamps(video_path, grid_dir, [p["t"] for p in grid], resolution=resolution)
        by_time = {round(f["requested_timestamp_seconds"], 3): f for f in frames}
        flags = blank_flags([Path(f["path"]) for f in frames])
        blank_times = {round(f["requested_timestamp_seconds"], 3) for f, b in zip(frames, flags) if b}
        for p in grid:
            key = round(p["t"], 3)
            if key in blank_times:
                retry, _ = extract_at_timestamps(video_path, work / "candidates-retry", [p["t"] + 5],
                                                 resolution=resolution)
                if retry and not blank_flags([Path(retry[0]["path"])])[0]:
                    moved = grid_dir / f"retry_{key:.3f}.jpg".replace(".", "_", 1)
                    shutil.move(retry[0]["path"], moved)
                    by_time[key] = {**retry[0], "path": str(moved)}
                else:
                    by_time.pop(key, None)  # still blank: drop it
            p["frame"] = by_time.get(key)
    for p in picks:
        if "scene" in p:
            p["frame"] = p["scene"]

    # Copy the chosen images into frames/ in chronological order, then deduplicate.
    out_dir.mkdir(parents=True, exist_ok=True)
    chosen, seen = [], set()
    for p in sorted((p for p in picks if p.get("frame")), key=lambda p: p["frame"]["timestamp_seconds"]):
        source = p["frame"]["path"]
        if source in seen:
            continue
        seen.add(source)
        target = out_dir / f"frame_{len(chosen) + 1:04d}.jpg"
        shutil.copyfile(source, target)
        chosen.append({"index": len(chosen), "timestamp_seconds": p["frame"]["timestamp_seconds"],
                       "path": str(target), "reason": p["reason"], "chapter": p["chapter"]})
    for d in (scene_dir, grid_dir, work / "candidates-retry"):
        shutil.rmtree(d, ignore_errors=True)
    deduped = 0
    if dedup:
        chosen, deduped = drop_duplicates(chosen)

    meta = {
        "engine": "chapters+scene" if use_scenes else "chapters",
        "candidate_count": len(picks),
        "deduped_count": deduped,
        "selected_count": len(chosen),
        "fallback": False,
        "blank_skipped": blank_scenes,
        "chapter_count": len(chapters),
        "heatmap_peaks": len(peaks),
        "per_chapter": {c["title"]: n for c, n in zip(chapters, counts)},
    }
    return chosen, meta
