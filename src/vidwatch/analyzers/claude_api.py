"""Analyze collected evidence with the Claude API (Anthropic Python SDK)."""
from __future__ import annotations

import base64
import os
import sys
from pathlib import Path

from .. import report
from .prompts import SYSTEM, question_text

DEFAULT_MODEL = "claude-opus-5-5"
DEFAULT_EFFORT = "high"
MAX_IMAGES_PER_REQUEST = 100
MAX_IMAGE_BYTES_PER_REQUEST = 20_000_000  # base64 payload budget, well under the 32 MB request cap
MEDIA_TYPES = {".jpg": "image/jpeg", ".jpeg": "image/jpeg", ".png": "image/png", ".webp": "image/webp"}


def _log(message: str) -> None:
    print(f"[vidwatch] {message}", file=sys.stderr)


def _client():
    try:
        import anthropic
    except ImportError:
        raise SystemExit("The claude-api engine needs the anthropic package: "
                         "run it with `uv run vidwatch ...` from the project folder.") from None
    return anthropic, anthropic.Anthropic(max_retries=3)


def _image_block(path: str) -> tuple[dict, int]:
    data = base64.standard_b64encode(Path(path).read_bytes()).decode("ascii")
    media = MEDIA_TYPES.get(Path(path).suffix.lower(), "image/jpeg")
    return {"type": "image", "source": {"type": "base64", "media_type": media, "data": data}}, len(data)


def _chunks(frames: list[dict]) -> list[list[tuple[dict, dict]]]:
    """Group frames into request-sized batches of (frame, image_block)."""
    batches, current, size = [], [], 0
    for frame in frames:
        block, n = _image_block(frame["path"])
        if current and (len(current) >= MAX_IMAGES_PER_REQUEST or size + n > MAX_IMAGE_BYTES_PER_REQUEST):
            batches.append(current)
            current, size = [], 0
        current.append((frame, block))
        size += n
    if current:
        batches.append(current)
    return batches


def _frame_content(batch) -> list[dict]:
    content = []
    for frame, block in batch:
        content.append({"type": "text", "text": report.frame_label(frame)})
        content.append(block)
    return content


def _transcript_block(ev: dict) -> dict:
    text = ev["transcript_text"] or f"(No transcript: {ev['transcript_state']}.)"
    return {"type": "text", "text": f"<transcript>\n{text}\n</transcript>"}


def _call(anthropic, client, content: list[dict], *, model: str, effort: str) -> str:
    request = dict(model=model, max_tokens=64000, system=SYSTEM, thinking={"type": "adaptive"},
                   output_config={"effort": effort}, messages=[{"role": "user", "content": content}])
    if "haiku" not in model:  # Server-side refusal fallback; Haiku has none.
        request.update(betas=["server-side-fallback-2026-07-01"], fallbacks="default")
    try:
        with client.beta.messages.stream(**request) as stream:
            message = stream.get_final_message()
    except TypeError as exc:
        if "authentication" not in str(exc):
            raise
        raise SystemExit("No Claude API credentials found. Add ANTHROPIC_API_KEY to a .env "
                         "(see `vidwatch env --init`), or run `ant auth login`.") from None
    except anthropic.AuthenticationError:
        raise SystemExit("Claude API authentication failed: check ANTHROPIC_API_KEY in your .env (or run `ant auth login`).") from None
    except anthropic.PermissionDeniedError as exc:
        raise SystemExit(f"Claude API refused access (403): {exc.message}") from None
    except anthropic.RateLimitError:
        raise SystemExit("Claude API rate limit reached; wait and retry, or lower --detail/--max-frames.") from None
    except anthropic.APIStatusError as exc:
        raise SystemExit(f"Claude API error {exc.status_code}: {exc.message}") from None
    except anthropic.APIConnectionError as exc:
        raise SystemExit(f"Could not reach the Claude API: {exc}") from None

    if message.stop_reason == "refusal":
        details = getattr(message, "stop_details", None)
        category = getattr(details, "category", None) if details else None
        raise SystemExit(f"Claude declined this request (refusal{f', {category}' if category else ''}).")
    text = "\n".join(b.text for b in message.content if b.type == "text").strip()
    if message.stop_reason == "max_tokens":
        _log("warning: the answer hit max_tokens and may be cut off.")
    if not text:
        raise SystemExit(f"Claude returned no answer text (stop_reason={message.stop_reason}).")
    usage = message.usage
    _log(f"{message.model}: {usage.input_tokens} input / {usage.output_tokens} output tokens")
    return text


def analyze(ev: dict, question: str | None, *, model: str | None = None, effort: str | None = None) -> str:
    anthropic, client = _client()
    model = model or os.environ.get("WATCH_CLAUDE_MODEL") or DEFAULT_MODEL
    effort = effort or os.environ.get("WATCH_CLAUDE_EFFORT") or DEFAULT_EFFORT
    header = {"type": "text", "text": f"<video_metadata>\n{report.header(ev)}\n</video_metadata>"}
    ask = {"type": "text", "text": f"Question: {question_text(question)}"}
    batches = _chunks(ev["frames"]) if ev["frames"] else [[]]

    if len(batches) == 1:
        _log(f"asking {model} ({len(ev['frames'])} frames)…")
        content = [header, *_frame_content(batches[0]), _transcript_block(ev), ask]
        return _call(anthropic, client, content, model=model, effort=effort)

    _log(f"{len(ev['frames'])} frames exceed one request; analyzing in {len(batches)} parts "
         f"plus a final synthesis ({len(batches) + 1} API calls).")
    notes = []
    for i, batch in enumerate(batches, 1):
        span = f"{report.ts(batch[0][0]['t'])}-{report.ts(batch[-1][0]['t'])}"
        _log(f"part {i}/{len(batches)} ({span})…")
        part_ask = {"type": "text", "text": (
            f"This is part {i} of {len(batches)} of the frames ({span}). Describe in detail, with timestamps, "
            "everything visible in these frames that could help answer the question below, and relate it to "
            f"the transcript for this span. Do not answer yet.\n\nQuestion: {question_text(question)}")}
        content = [header, *_frame_content(batch), _transcript_block(ev), part_ask]
        notes.append(f"<part index=\"{i}\" span=\"{span}\">\n"
                     f"{_call(anthropic, client, content, model=model, effort=effort)}\n</part>")
    final = [header, {"type": "text", "text": "<frame_notes>\n" + "\n".join(notes) + "\n</frame_notes>"},
             _transcript_block(ev),
             {"type": "text", "text": ("The frame notes above were written from the video's frames in parts. "
                                       f"Using them and the transcript, answer.\n\nQuestion: {question_text(question)}")}]
    _log("final synthesis…")
    return _call(anthropic, client, final, model=model, effort=effort)
