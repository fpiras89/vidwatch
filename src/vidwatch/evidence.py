"""Collect video evidence (frames + transcript) without printing a report.

This is upstream watch.py main() (local engine) restructured to return a dict,
so the same evidence can feed the markdown report or an AI analyzer.
"""
from __future__ import annotations

import json
import math
import sys
import tempfile
from pathlib import Path

from . import chapters as chapter_mod
from . import vendor  # noqa: F401  (puts vendored modules on sys.path)
from config import frame_cap, get_config  # noqa: E402
from download import auth_args, download, fetch_captions, is_url  # noqa: E402
from frames import (MAX_FPS, auto_fps, auto_fps_focus, extract_at_timestamps,  # noqa: E402
                    extract_keyframes, extract_scene_or_uniform, get_metadata, merge_frames, parse_time,
                    parse_timestamps, validate_controls)
from frames import format_time  # noqa: E402
from transcribe import filter_range, format_transcript, parse_vtt  # noqa: E402
from whisper import load_api_key, transcribe_video  # noqa: E402

EVIDENCE_FILE = "evidence.json"


def glob_escape(text: str) -> str:
    return "".join(f"[{c}]" if c in "*?[" else c for c in text)


def _log(message: str) -> None:
    print(f"[vidwatch] {message}", file=sys.stderr)


def resolve_auth(args, config) -> dict:
    cookies_file = args.cookies if args.cookies is not None else (
        None if args.cookies_from_browser else config["cookies_file"])
    cookies_browser = args.cookies_from_browser if args.cookies_from_browser is not None else (
        None if args.cookies else config["cookies_from_browser"])
    auth_args(cookies_file, cookies_browser)  # Validate before any network work.
    return {"cookies_file": cookies_file, "cookies_from_browser": cookies_browser}


def collect(args, config: dict | None = None) -> dict:
    """Run the local evidence pipeline. `args` carries the upstream watch.py options."""
    config = config or get_config(backend_override="none" if args.no_whisper else args.whisper)
    detail = args.detail or config["detail"]
    max_frames = args.max_frames if args.max_frames is not None else frame_cap(detail)
    budget_cap = max_frames if max_frames is not None else 100
    start_sec, end_sec = parse_time(args.start), parse_time(args.end)
    validate_controls(args.resolution, max_frames, start_sec, end_sec, args.fps)
    cue_timestamps = parse_timestamps(args.timestamps)
    backend_choice = "none" if args.no_whisper else args.whisper or config["whisper_backend"]
    auth = resolve_auth(args, config)

    parent = Path(args.out_dir).expanduser().resolve() if args.out_dir else None
    if parent:
        parent.mkdir(parents=True, exist_ok=True)
    work = Path(tempfile.mkdtemp(prefix="watch-", dir=parent))
    _log(f"working dir: {work}")
    url_source = is_url(args.source)
    dl = {"subtitle_path": None, "info": {}, "downloaded": False}
    errors: list[str] = []
    all_segments = []
    track_available = False
    transcript_source = None
    video_path = None
    visual_error = None
    gaps = []

    if url_source:
        _log("checking metadata/captions via yt-dlp…")
        dl = fetch_captions(args.source, work / "download", sub_lang=args.sub_lang or config["sub_lang"], **auth)
        errors.extend(dl.get("errors", []))
        if dl.get("subtitle_path"):
            try:
                all_segments = parse_vtt(dl["subtitle_path"])
                track_available = bool(all_segments)
                track = dl.get("caption_track") or {}
                transcript_source = (f"captions ({track.get('language', 'unknown')}, "
                                     f"{track.get('kind', 'unknown')}, {track.get('provenance', 'unknown')})")
            except (OSError, ValueError) as exc:
                errors.append(f"Caption parsing failed: {exc}")
    else:  # A file vidwatch downloaded earlier: reuse the caption track saved beside it.
        local = Path(args.source).expanduser()
        saved = sorted(local.parent.glob(f"{glob_escape(local.stem)}.*.vtt")) if local.is_file() else []
        if saved:
            try:
                all_segments = parse_vtt(str(saved[0]))
                track_available = bool(all_segments)
                language = saved[0].name[len(local.stem) + 1:-len(".vtt")]
                transcript_source = f"captions ({language}, saved with the earlier download)"
            except (OSError, ValueError) as exc:
                errors.append(f"Caption parsing failed: {exc}")

    audio_only = detail == "transcript" and not cue_timestamps
    # Captions are assessed before range filtering: a quiet interval is not a missing track.
    need_media = not (audio_only and (track_available or backend_choice == "none") and url_source)
    if need_media:
        try:
            _log("downloading media…" if url_source else "using local file…")
            media = download(args.source, work / "download", audio_only=audio_only,
                             **({"context": dl, **auth} if url_source else {}))
            dl.update(media)
            video_path = dl["video_path"]
        except SystemExit as exc:
            visual_error = f"Media unavailable: {exc}"
            errors.append(visual_error)

    try:
        duration = float((dl.get("info") or {}).get("duration") or 0)
        if not math.isfinite(duration) or duration < 0:
            duration = 0.0
    except (TypeError, ValueError):
        duration = 0.0
    meta = {"duration_seconds": duration, "width": None, "height": None, "codec": None,
            "has_audio": False, "has_video": False}
    if video_path:
        try:
            meta = get_metadata(video_path)
        except SystemExit as exc:
            visual_error = f"Visuals/audio metadata unavailable: {exc}"
            errors.append(visual_error)
    full_duration = meta["duration_seconds"]
    info_path = dl.get("info_path")
    origin_url = None
    if not info_path and video_path:  # A file vidwatch downloaded earlier keeps yt-dlp's metadata beside it.
        sibling = Path(video_path).with_name(Path(video_path).stem + ".info.json")
        if sibling.is_file():
            info_path = str(sibling)
            try:
                raw = json.loads(sibling.read_text(encoding="utf-8"))
                dl["info"] = {**(dl.get("info") or {}), "title": raw.get("title"),
                              "uploader": raw.get("uploader") or raw.get("channel")}
                origin_url = raw.get("webpage_url")
            except (OSError, ValueError):
                pass
    vmeta = chapter_mod.load_metadata(info_path, video_path)
    selected_chapter = None
    if getattr(args, "chapter", None):
        if args.start or args.end:
            raise SystemExit("--chapter cannot be combined with --start/--end.")
        selected_chapter = chapter_mod.find_chapter(vmeta["chapters"], args.chapter)
        start_sec, end_sec = selected_chapter["start"], selected_chapter["end"]
        _log(f"chapter: {selected_chapter['title']} ({format_time(start_sec)}-{format_time(end_sec)})")
    if full_duration > 0 and start_sec is not None and start_sec >= full_duration:
        raise SystemExit(f"--start {start_sec:.1f}s is past end of video ({full_duration:.1f}s)")
    effective_start = start_sec or 0.0
    effective_end = min(end_sec, full_duration) if end_sec is not None and full_duration > 0 else end_sec or full_duration
    effective_duration = max(0.0, effective_end - effective_start)
    focused = start_sec is not None or end_sec is not None
    if focused:
        fps, target = auto_fps_focus(effective_duration, max_frames=budget_cap)
    else:
        fps, target = auto_fps(effective_duration, max_frames=budget_cap)
    if args.fps is not None:
        fps = min(args.fps, MAX_FPS)
        target = max(1, int(round(fps * effective_duration)))

    frames, cue_frames = [], []
    frame_meta = {"engine": "none", "candidate_count": 0, "selected_count": 0, "fallback": False}
    cue_meta = {}
    detail_budget = max_frames
    if video_path and meta.get("has_video", bool(meta.get("width"))):
        try:
            if cue_timestamps:
                cue_frames, cue_meta = extract_at_timestamps(
                    video_path, work / "frames", cue_timestamps, resolution=args.resolution,
                    max_frames=max_frames, start_seconds=start_sec, end_seconds=effective_end or end_sec)
            detail_budget = None if max_frames is None else max_frames - len(cue_frames)
            use_chapters = bool(vmeta["chapters"]) and not getattr(args, "no_chapters", False)
            if detail != "transcript" and detail_budget != 0 and use_chapters:
                _log(f"chapter-aware frame selection ({len(vmeta['chapters'])} chapters"
                     f"{', most-replayed heatmap' if vmeta['heatmap'] else ''})…")
                frames, frame_meta = chapter_mod.select_frames(
                    video_path, work, chapters=vmeta["chapters"], heatmap=vmeta["heatmap"],
                    start=effective_start, end=effective_end or full_duration,
                    max_frames=None if detail_budget is None else min(detail_budget, max(1, target)),
                    resolution=args.resolution, use_scenes=detail != "efficient", dedup=not args.no_dedup)
            elif detail != "transcript" and detail_budget != 0:
                kwargs = dict(resolution=args.resolution, max_frames=detail_budget,
                              start_seconds=start_sec, end_seconds=effective_end or end_sec, dedup=not args.no_dedup)
                if detail == "efficient":
                    frames, frame_meta = extract_keyframes(video_path, work / "frames", **kwargs)
                else:
                    frames, frame_meta = extract_scene_or_uniform(video_path, work / "frames", fps=fps,
                                                                  target_frames=target, **kwargs)
        except SystemExit as exc:
            visual_error = f"Visual extraction unavailable: {exc}"
            errors.append(visual_error)
    elif video_path and not visual_error and (detail != "transcript" or cue_timestamps):
        visual_error = "No video stream; visual evidence is unavailable."
    if cue_frames:
        frames = merge_frames(frames, cue_frames)

    transcript_state = "missing"
    if not track_available and backend_choice != "none" and video_path and meta.get("has_audio"):
        backend, api_key = (("whisperx", None) if backend_choice == "whisperx"
                            else load_api_key(None if backend_choice == "auto" else backend_choice))
        if backend:
            try:
                _log(f"transcribing audio with {backend}…")
                all_segments, used_backend = transcribe_video(video_path, work / "audio.mp3",
                                                              backend=backend, api_key=api_key)
                gaps = getattr(all_segments, "gaps", [])
                track_available = True
                transcript_state = "no speech" if not all_segments else "available"
                if used_backend == "whisperx":
                    language = config["whisperx_language"] or "auto (unverified)"
                    transcript_source = f"whisper (whisperx {config['whisperx_model']}, language {language})"
                else:
                    transcript_source = f"whisper ({used_backend})"
            except SystemExit as exc:
                transcript_state = "failed"
                errors.append(f"Transcription failed: {exc}")
        else:
            transcript_state = f"unavailable: no matching API key for {backend_choice}"
    elif not track_available and backend_choice == "none":
        transcript_state = "fallback disabled; no captions available"
    elif not track_available and video_path and not meta.get("has_audio"):
        transcript_state = "no audio stream" if not visual_error else "audio metadata unavailable"

    transcript_segments = filter_range(all_segments, start_sec, end_sec) if focused else all_segments
    transcript_text = format_transcript(transcript_segments)
    if track_available:
        transcript_state = "available" if transcript_segments else (
            "no speech in selected range" if focused and all_segments else "no speech")
    for error in errors:
        _log(error)

    info = dl.get("info") or {}
    evidence = {
        "source": args.source,
        "origin_url": origin_url,
        "title": info.get("title"),
        "uploader": info.get("uploader"),
        "video_path": str(video_path) if video_path else None,
        "work_dir": str(work),
        "detail": detail,
        "resolution": args.resolution,
        "duration": full_duration,
        "focused": focused,
        "focus_start": effective_start,
        "focus_end": effective_end,
        "focus_duration": effective_duration,
        "width": meta.get("width"),
        "height": meta.get("height"),
        "codec": meta.get("codec"),
        "frames": [{"path": str(f["path"]), "t": float(f["timestamp_seconds"]),
                    "reason": f.get("reason", "selected"),
                    "chapter": f.get("chapter") or chapter_mod.chapter_at(vmeta["chapters"], float(f["timestamp_seconds"]))}
                   for f in frames],
        "chapters": vmeta["chapters"],
        "chapter_source": vmeta["chapter_source"],
        "selected_chapter": selected_chapter["title"] if selected_chapter else None,
        "heatmap_peaks": chapter_mod.heatmap_peaks(vmeta["heatmap"], effective_start,
                                                   effective_end or full_duration, 10),
        "frame_meta": frame_meta,
        "frame_budget": target,
        "detail_budget": detail_budget,
        "cue_count": len(cue_frames),
        "cue_dropped": cue_meta.get("dropped_out_of_window", 0),
        "transcript_text": transcript_text,
        "transcript_segment_count": len(transcript_segments),
        "transcript_source": transcript_source,
        "transcript_state": transcript_state,
        "track_available": track_available,
        "gaps": [{"start": g["start"], "end": g["end"]} for g in gaps],
        "visual_error": visual_error,
        "errors": errors,
    }
    save(evidence)
    return evidence


def save(evidence: dict) -> Path:
    path = Path(evidence["work_dir"]) / EVIDENCE_FILE
    path.write_text(json.dumps(evidence, indent=2, ensure_ascii=False), encoding="utf-8")
    return path


def load(work_dir: str) -> dict:
    path = Path(work_dir).expanduser().resolve() / EVIDENCE_FILE
    if not path.is_file():
        raise SystemExit(f"No {EVIDENCE_FILE} in {path.parent}; run `vidwatch analyze ... --keep` first.")
    evidence = json.loads(path.read_text(encoding="utf-8"))
    missing = [f["path"] for f in evidence.get("frames", []) if not Path(f["path"]).is_file()]
    if missing:
        raise SystemExit(f"{len(missing)} frame file(s) listed in {path} no longer exist.")
    return evidence


def is_usable(evidence: dict) -> bool:
    return bool(evidence["frames"] or evidence["transcript_text"])
