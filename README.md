# vidwatch

Download a video (or use a local file), extract timestamped frames and a transcript, and have an AI
answer questions about it, from the terminal.

Built on the scripts of the [`watch` skill from claude-video](https://github.com/bradautomates/claude-video/tree/main/skills/watch/scripts)
(MIT, vendored unmodified in `src/vidwatch/vendor/`). The skill relies on Claude Code itself to look at the
frames; vidwatch adds that step as selectable AI engines so it works as a plain CLI.

You can use it two ways:

- **Standalone CLI:** `vidwatch analyze <video> -q "..."` in a terminal. By default the analysis
  runs through Claude Code (`claude -p`); without Claude Code you get the evidence report.
- **As a Claude Code skill:** ask Claude about a video in any session. The `vidwatch` skill runs
  the CLI to extract the evidence, and Claude looks at the frames itself (see
  [Claude Code skill](#claude-code-skill)).

## Requirements

- [uv](https://docs.astral.sh/uv/) (`winget install astral-sh.uv`). uv fetches Python and the dependencies itself.
- `ffmpeg`/`ffprobe` and `yt-dlp` on PATH: `winget install Gyan.FFmpeg yt-dlp.yt-dlp`
- For AI answers: Claude Code installed and logged in (`claude`), which is the default engine.
  Optional alternatives: an `ANTHROPIC_API_KEY` (`--engine claude-api`) or a `GEMINI_API_KEY`
  (`--engine gemini`).

## Quick start (no install)

From the project folder, `uv run` creates a private `.venv` on first use and keeps it in sync.
Nothing is installed globally.

```powershell
cd C:\path\to\vidwatch
uv run vidwatch setup --check            # exit 0 = ffmpeg/yt-dlp found
uv run vidwatch env --init               # create .env, then paste your keys into it
uv run vidwatch analyze "https://www.youtube.com/watch?v=..." -q "Summarize the key points"
```

### From any other folder

Point uv at the project with `--project`:

```powershell
uv run --project C:\path\to\vidwatch vidwatch analyze .\meeting.mp4 -q "List the decisions"
```

Or use `uvx`, which builds the tool into uv's cache and runs it:

```powershell
uvx --from C:\path\to\vidwatch vidwatch analyze .\meeting.mp4
```

`uvx` caches the build. After you change the code, add `--refresh` once
(`uvx --refresh --from ... vidwatch ...`). `uv run` picks up changes automatically.

A PowerShell shortcut for your `$PROFILE` saves typing:

```powershell
function vidwatch { uv run --project C:\path\to\vidwatch vidwatch @args }
```

### Installing permanently (optional)

```powershell
uv tool install -e C:\path\to\vidwatch   # puts `vidwatch` on PATH
uv tool uninstall vidwatch                                # removes it
```

The examples below write `vidwatch ...`. Without an install, prefix them with `uv run`, or use the
shortcut above.

## API keys (.env)

```powershell
vidwatch env --init        # creates .env from the template (same as .env.example)
notepad .env               # paste your keys after the = signs
vidwatch env               # shows which keys are set (never prints the values)
```

```ini
ANTHROPIC_API_KEY=sk-ant-...
GEMINI_API_KEY=...
GROQ_API_KEY=
OPENAI_API_KEY=
```

When a key is set in more than one place, the first one in this list wins:

1. variables already set in your shell
2. `--env-file PATH`, e.g. `vidwatch --env-file D:\keys\vidwatch.env analyze ...`
3. `.env` in the current folder
4. `~/.config/watch/.env` (the upstream skill's config; `vidwatch setup` writes here)

A `.env` in the current folder is only read when you run from that folder. To have your keys
work from anywhere, put them in `~/.config/watch/.env` or pass `--env-file`. `.env` is git-ignored;
never commit it.

## Usage

```powershell
# Summarize a video (engine picked automatically)
vidwatch analyze "https://www.youtube.com/watch?v=..."

# Ask a question with a specific engine
vidwatch analyze .\demo.mp4 -q "What commands are typed in the terminal?" --engine claude-api
vidwatch analyze "https://..." -q "Summarize the key points" --engine claude-cli
vidwatch analyze "https://youtu.be/..." -q "When does the speaker show the chart?" --engine gemini

# Just extract the evidence (frames + transcript report), no AI
vidwatch analyze "https://..." --engine local

# Keep the evidence and ask follow-ups without re-downloading
vidwatch analyze "https://..." --keep -q "Summarize"
vidwatch ask "C:\Users\me\AppData\Local\Temp\watch-abc123" -q "What happens at 4:30?"

# Analyze one chapter (title substring or number)
vidwatch analyze "https://..." --chapter "enemy" -q "What does the presenter build?"

# Save the result as Markdown or plain text
vidwatch analyze "https://..." -q "Summarize" -o summary.md
vidwatch analyze "https://..." -q "Summarize" -o summary.txt --include-transcript

# Focus on a time range, sharper frames
vidwatch analyze "https://..." --start 10:00 --end 15:00 --resolution 1024
```

Commands:

| Command | Purpose |
|---|---|
| `vidwatch analyze SOURCE` | Download or open a video, extract evidence, analyze it |
| `vidwatch ask WORKDIR -q ...` | Follow-up question on evidence kept with `--keep` |
| `vidwatch export WORKDIR --answer FILE -o OUT` | Save an answer written elsewhere (e.g. by Claude) as a vidwatch document |
| `vidwatch env [--init]` | Show which keys and `.env` files are used; create a template |
| `vidwatch setup [--check \| --json \| --backend ...]` | Check dependencies, configure transcription (upstream setup) |

Run `vidwatch analyze --help` for every option.

### Engines (`--engine`)

| Engine | What happens | Needs |
|---|---|---|
| `claude-api` | Frames and transcript go to Claude through the Anthropic SDK (default model `claude-opus-5-5`, effort `high`) | `ANTHROPIC_API_KEY` or `ant auth login` |
| `claude-cli` | Runs `claude -p` headless; Claude Code reads the frame images (Read tool only, limited to the work dir) | Claude Code login |
| `gemini` | Google's Gemini watches the full video (upstream engine) | `GEMINI_API_KEY` |
| `local` | No AI: prints the frame list and transcript report | nothing |

`auto` (the default) uses **claude-cli** when Claude Code (`claude`) is on PATH, and otherwise
falls back to **local** (the evidence report, no AI). The other engines are used only when you ask
for them with `--engine`, or set `VIDWATCH_ENGINE` to change the default.

### Detail levels (`--detail`)

| Detail | Frames |
|---|---|
| `transcript` | None |
| `efficient` | Keyframes, up to 50 |
| `balanced` | Scene changes, up to 100 (default) |
| `token-burner` | Scene changes, no limit |

Accuracy is best on videos under about 10 minutes; for longer ones use `--start`/`--end`. With
claude-api, more than 100 frames are analyzed in parts, then combined in a final call (extra API calls).

### Chapters and most-replayed moments

When a YouTube video has chapters (the timestamps in its description), vidwatch reads them,
together with YouTube's "most replayed" heatmap, from the metadata yt-dlp already downloads.
Local files with chapters embedded in the file (for example an MP4 with chapter markers) work too.
Frames are then chosen per chapter instead of across the whole video:

- **Frames per chapter:** the frame budget is shared across chapters by their length, with at least
  one or two per chapter.
- **Within each chapter:** the time is split into equal slots. Each slot takes a scene-change frame
  if one falls inside it, otherwise a frame at its midpoint (`reason=chapter-coverage`). This
  covers screen recordings whose content changes gradually, which plain scene detection skips.
- **Most-replayed peaks:** up to 10% of the budget goes to the heatmap's peaks
  (`reason=most-replayed`).
- **Title cards:** near-blank frames (title cards, gradient slides) are skipped.
- **Duplicates:** only frames identical to the previous one are dropped. A newly typed line of
  code counts as a change.

The chapter list goes into the report and the AI prompt, and each frame is labeled with its
chapter, so answers can say which chapter a moment belongs to.

| Option | Effect |
|---|---|
| `--chapter NAME\|N` | Analyze one chapter only; it gets the whole frame budget. Matches a title substring (case-insensitive) or a 1-based number. Not available with `--engine gemini`. |
| `--no-chapters` | Ignore chapters and use plain scene/keyframe sampling |

With `--detail efficient`, chapter mode skips scene detection and only takes the per-slot frames,
which is faster. With `token-burner`, every chapter gets a frame at least every 30 s plus every
scene change. Videos without chapters behave exactly as before.

### Saving results (`-o`)

The answer is always printed. With `-o FILE`, vidwatch also saves a document with:

- metadata: title, source, duration, chapter, evidence, engine and model, question, date
- the answer
- the chapter table with frames per chapter

The file extension picks the format: `.md` saves Markdown, `.txt` saves plain text (headings
underlined, Markdown markup removed). `--format md|txt` overrides it.

| Option | Adds to the document |
|---|---|
| `--include-transcript` | The full transcript |
| `--report` | The evidence report: the frame list with timestamps and reasons (also printed to stderr) |

With `--engine local`, the document is the evidence report. `-o` also works with `vidwatch ask`.
Add `--quiet` to only save the file, without also printing it.

Re-running on a video vidwatch downloaded earlier (the **Local media** path in the report) reuses
the metadata and captions saved beside it, so chapters, the original URL and the captions all
still work, with no new download.

### Transcription

Native captions are used first. For videos without captions, a fallback transcribes the audio:

- `whisperx`: local, nothing leaves your machine (`vidwatch setup --backend whisperx`, about 1.5 GB)
- `groq` or `openai`: cloud, needs that key in your `.env`
- `none`: captions only

Set it once with `vidwatch setup --backend ...`, or per run with `--whisper ...` / `--no-whisper`.

## Claude Code skill

`skills/vidwatch/` is a Claude Code skill. It is installed for your user as a link, so edits in
the repo apply directly:

```powershell
New-Item -ItemType Junction -Path "$env:USERPROFILE\.claude\skills\vidwatch" -Target "C:\path\to\vidwatch\skills\vidwatch"
```

The skill triggers when you share a video and ask about it ("what does this tutorial build?",
"summarize https://youtu.be/... into notes.md"). It then:

1. runs `vidwatch analyze <video> --engine local --keep -o <report> --quiet`, scoped by the
   question (`--chapter`, `--start/--end`, `--detail`). For long videos it first runs a quick
   transcript-only pass to see the chapters;
2. reads the report and views every frame itself, then answers with timestamps and chapters;
3. for follow-ups, reruns on the downloaded file with `--timestamps` or another `--chapter`;
4. when you want a file, writes its answer and runs `vidwatch export` for the same `.md`/`.txt`
   document the CLI produces.

`skills/vidwatch/scripts/vidwatch.py` launches the CLI. It tries `$VIDWATCH_HOME` first, then the
repo the skill lives in (both run with `uv run`), then a `vidwatch` on PATH. In the skill, Claude
is the viewer, so frames and transcript stay inside your Claude session. No second `claude -p`
is started, and nothing goes to Gemini or other services unless you ask for it.

## Claude Desktop (MCP server)

`vidwatch-mcp` runs vidwatch as a local MCP server, so Claude Desktop's chat can watch videos
too. As in the skill, Claude is the viewer: the server only extracts the evidence. It offers three
tools:

- `analyze_video`: downloads or opens the video and returns the report, with numbered frames
  and a work dir. Takes the same scope options as the CLI: `chapter`, `start`/`end`, `detail`,
  `timestamps`, `resolution` and `max_frames`.
- `get_frames`: returns frames as images, up to 20 per call (fewer when they are large).
- `export_answer`: saves Claude's answer as the same `.md`/`.txt` document the CLI writes.

Add it to `%APPDATA%\Claude\claude_desktop_config.json` (Settings > Developer > Edit Config),
then restart Claude Desktop:

```json
{
  "mcpServers": {
    "vidwatch": {
      "command": "C:\\Users\\<you>\\.local\\bin\\uv.exe",
      "args": ["run", "--quiet", "--project", "C:\\path\\to\\vidwatch", "vidwatch-mcp"]
    }
  }
}
```

Use the full path to `uv` (`(Get-Command uv).Source`). Claude Desktop starts the server with
your saved PATH, so ffmpeg and yt-dlp must be on it, as `winget` installs them. Keys and
settings come from `~/.config/watch/.env`: the server's working folder isn't the project, so
the project's `./.env` isn't read. Work dirs stay in the temp folder after each run.

## Configuration

Any of the `.env` files above can hold these settings:

| Variable | Default | Purpose |
|---|---|---|
| `VIDWATCH_ENGINE` | `auto` | Default engine |
| `WATCH_CLAUDE_MODEL` | `claude-opus-5-5` | claude-api model |
| `WATCH_CLAUDE_EFFORT` | `high` | claude-api effort (`low` … `max`) |
| `WATCH_CLAUDE_CLI_TIMEOUT` | `1800` | claude-cli timeout in seconds |
| `WATCH_DETAIL` | `balanced` | Default detail level |
| `WATCH_WHISPER_BACKEND` | `auto` | Transcription fallback |
| `WATCH_COOKIES_FROM_BROWSER` | (empty) | yt-dlp browser cookies, for videos that need a login |

Other upstream settings (`WATCH_GEMINI_MODEL`, `WATCH_WHISPERX_MODEL`, …) are described in the
upstream SKILL.md.

## Where data goes

- **claude-api / claude-cli**: the extracted frames and transcript are sent to Anthropic.
- **gemini**: YouTube URLs are sent to Google; other videos are uploaded to Google, then deleted.
- **groq / openai transcription**: the extracted audio is uploaded to that provider.
- **local / whisperx**: everything stays on this machine.

Check that the engine you use is allowed by your organization's policy before analyzing work videos.

Each run works in a `watch-*` folder in your temp directory (or under `--out-dir`). After an AI run
that folder is deleted, unless you pass `--keep` or `--out-dir`. `--engine local` always keeps it so
you can open the frames.

## Project layout

```
pyproject.toml              package metadata, `vidwatch` entry point
src/vidwatch/cli.py         command line
src/vidwatch/envfile.py     .env loading
src/vidwatch/evidence.py    frames + transcript pipeline (from upstream watch.py)
src/vidwatch/chapters.py    chapter / heatmap-aware frame selection
src/vidwatch/export.py      Markdown / plain-text documents (-o)
src/vidwatch/report.py      markdown evidence report
src/vidwatch/mcp_server.py  MCP server for Claude Desktop (`vidwatch-mcp`)
skills/vidwatch/            Claude Code skill (SKILL.md + launcher script)
src/vidwatch/analyzers/     claude_api.py, claude_cli.py, shared prompts
src/vidwatch/vendor/        upstream scripts, unmodified (see UPSTREAM.md)
```
