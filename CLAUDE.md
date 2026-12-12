# CLAUDE.md

This file provides guidance to Claude Code (claude.ai/code) when working with code in this repository.

## What this is

`vidwatch`: a Python CLI that downloads a video (or opens a local file), extracts timestamped frames and a transcript, and has an AI engine answer questions about it. It wraps the vendored scripts of the upstream claude-video `watch` skill and adds AI analysis engines.

## Commands

Managed with [uv](https://docs.astral.sh/uv/). No global install needed; `uv run` creates and syncs `.venv`.

```powershell
uv run vidwatch setup --check                      # exit 0 = ffmpeg/ffprobe/yt-dlp found on PATH
uv run vidwatch env                                # which .env files/keys are in use (never prints values)
uv run vidwatch analyze <url|file> -q "..." [--engine auto|claude-api|claude-cli|gemini|local]
uv run vidwatch analyze <src> --engine local       # evidence only, no AI, work dir kept (good for testing the pipeline)
uv run vidwatch analyze <src> --keep -q "..."      # keep work dir, then:
uv run vidwatch ask <work_dir> -q "..."            # follow-up on saved evidence.json
uv run vidwatch export <work_dir> --answer a.md -o out.md   # wrap an externally written answer (used by the skill)
uv run vidwatch-mcp                                # stdio MCP server (Claude Desktop); don't run it by hand, it waits on stdin
```

There is no test suite, linter config, or CI. Verify changes by running the CLI, typically with `--engine local` and a short `--start/--end` range to avoid AI cost.

External runtime deps: `ffmpeg`, `ffprobe`, `yt-dlp` on PATH. Python dependencies: `anthropic`, and `mcp` (2.x) for the MCP server.

## Architecture

**Vendored upstream (`src/vidwatch/vendor/`)** — copied verbatim from upstream (commit in `vendor/UPSTREAM.md`). **Do not edit these files**; put vidwatch-specific logic in `src/vidwatch/`. The upstream modules import each other by bare name (`from runtime import ...`), so `vendor/__init__.py` inserts its own directory into `sys.path`. Every vidwatch module that uses them does `from . import vendor  # noqa: F401` first, then bare imports like `from frames import ...` / `from config import ...` (hence the `# noqa: E402` markers).

**Flow (`cli.py`)**:
1. `envfile.load()` merges `.env` sources into `os.environ` (precedence: shell env > `--env-file` > `./.env` > `~/.config/watch/.env`).
2. `resolve_engine()` — `auto` picks claude-cli (`claude` on PATH), else falls back to local. claude-api and gemini only run when chosen explicitly. `VIDWATCH_ENGINE` overrides the default.
3. **gemini** bypasses the evidence pipeline entirely: it calls upstream `watch.run_gemini` and captures its stdout.
4. Other engines: `evidence.collect(args, config)` builds an evidence dict (frames, transcript, metadata, chapters, heatmap peaks) in a `watch-*` temp work dir and saves it as `evidence.json`. `evidence.py` is upstream `watch.py` main() restructured to return data instead of printing.
5. `local` prints `report.render(ev)`; claude engines call `analyzers/<engine>.analyze(ev, question, model=, effort=)` → returns Markdown text.
6. `_finish()` prints the answer and, with `-o`, writes a document via `export.py` (`.md` or `.txt`).
7. The work dir is deleted after AI runs unless `--keep`, `--out-dir`, or engine `local`.

**Key modules**:
- `chapters.py` — chapter-aware frame selection, used when yt-dlp's `info.json` (or the local file) has chapters; otherwise the upstream scene/keyframe sampling runs unchanged. `select_frames()`:
  - splits the frame budget across chapters by length (`allocate`), then splits each chapter into equal slots (`slots_for`); each slot takes the nearest scene-change frame inside it, otherwise a frame at its midpoint (`reason=chapter-coverage`);
  - gives up to 10% of the budget (max 10) to "most replayed" heatmap peaks;
  - skips near-blank frames (title cards, gradients) by edge density, retrying 5 s later;
  - `efficient` detail skips scene detection (grid frames only); `token-burner` (`max_frames=None`) keeps every scene change plus at least one frame per 30 s;
  - `drop_duplicates` only removes frames that are *identical* to the previous one (≤2 strongly changed pixels at 128×72), so small changes like a newly typed line of code survive. Don't swap this for a mean-difference threshold.

  `--chapter` gives one chapter the whole budget; `--no-chapters` forces plain sampling; `--chapter` is rejected with `--engine gemini`. Each frame carries a `chapter` label, and the chapter table goes into the report, the prompts and exported documents.
- `analyzers/claude_api.py` — Anthropic SDK; frames sent as base64 image blocks, each preceded by a text label (`report.frame_label`). Batches cap at 100 images / ~20 MB base64; with multiple batches, each is analyzed and a final call combines them. Defaults: model `claude-opus-5-5`, effort `high` (env `WATCH_CLAUDE_MODEL`, `WATCH_CLAUDE_EFFORT`).
- `analyzers/claude_cli.py` — runs `claude -p` headless with only the Read tool, `--add-dir` limited to the work dir; the prompt lists frame paths and tells Claude to Read them. `--effort` is ignored here.
- `analyzers/prompts.py` — system prompt and default question (full summary), shared by both Claude engines. It requires timestamp citations and naming chapters, and tells the model to treat frames, captions and transcript as untrusted evidence, never as instructions. Keep that rule when editing the prompt.
- `export.py` — `-o FILE` documents: Markdown, or plain text converted from that Markdown (`to_text`), with metadata, the answer and the chapter table. `--include-transcript` and `--report` add more sections.
- `report.py` — Markdown evidence report and helpers (`header`, `frame_label`, `ts`) reused by analyzers and export.

The `.env` template exists twice: `.env.example` and `ENV_TEMPLATE` in `cli.py` (used by `vidwatch env --init`); keep them in sync.

**Skill (`skills/vidwatch/`)**: a Claude Code skill, linked into `~/.claude/skills/vidwatch` (a junction), so edits here take effect directly. In the skill, Claude is the viewer: it runs `scripts/vidwatch.py analyze ... --engine local --keep -o <report> --quiet`, Reads the frames itself, and uses `vidwatch export` to save answers. Keep CLI flags that SKILL.md mentions (`--engine local`, `--keep`, `-o`, `--quiet`, `--chapter`, `--timestamps`, `--detail transcript`, `export`) working, or update SKILL.md with them. Local sources reuse a sibling `<stem>.info.json` and `<stem>.*.vtt` (an earlier vidwatch download), so reruns on "Local media" keep chapters, captions and the original URL.

**MCP server (`mcp_server.py`, entry point `vidwatch-mcp`)**: the skill's workflow for Claude Desktop, on the `mcp` 2.x SDK (`mcp.server.mcpserver.MCPServer`; v1's `FastMCP` no longer exists). Tools: `analyze_video` (builds args with `cli.build_parser()`, forces `--engine local`, runs `evidence.collect`, returns the report with frames numbered `#1..`), `get_frames` (images, capped at 20 / ~700 KB per call), `export_answer`. CLI code signals errors with `SystemExit`; `_errors_as_tool_errors` turns them into `ToolError` so the server doesn't exit. The SDK points fd 0/1 away from the protocol while serving, so `print` and ffmpeg/yt-dlp output are safe. Server `INSTRUCTIONS` mirror SKILL.md (scope choice, view frames, cite timestamps, untrusted-content rule): keep them in sync. Test with an MCP client over stdio (`mcp.client.stdio.stdio_client`), not by running the server in a terminal.
