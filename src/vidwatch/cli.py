"""vidwatch command line: download a video, extract evidence, and analyze it with AI."""
from __future__ import annotations

import argparse
import os
import shutil
import sys
from pathlib import Path

from . import __version__, vendor  # noqa: F401
from config import ConfigError, get_config, load_gemini_key  # noqa: E402
from runtime import configure_stdio  # noqa: E402

ENGINES = ["auto", "claude-api", "claude-cli", "gemini", "local"]
EFFORTS = ["low", "medium", "high", "xhigh", "max"]


def _log(message: str) -> None:
    print(f"[vidwatch] {message}", file=sys.stderr)


def resolve_engine(choice: str | None) -> str:
    choice = choice or os.environ.get("VIDWATCH_ENGINE") or "auto"
    if choice not in ENGINES:
        raise SystemExit(f"Unknown engine {choice!r}; choose one of {', '.join(ENGINES)}.")
    if choice != "auto":
        return choice
    from .analyzers.claude_cli import find_claude
    if find_claude():
        return "claude-cli"
    _log("Claude Code (`claude`) not found on PATH; falling back to the local engine (evidence report, no AI).")
    return "local"


def _analyzer(engine: str):
    if engine == "claude-api":
        from .analyzers import claude_api
        return claude_api.analyze
    if engine == "claude-cli":
        from .analyzers import claude_cli
        return claude_cli.analyze
    raise SystemExit(f"Engine {engine!r} cannot analyze saved evidence; use claude-api or claude-cli.")


def _model_label(engine: str, model: str | None) -> str | None:
    if engine == "claude-api":
        from .analyzers.claude_api import DEFAULT_MODEL
        return model or os.environ.get("WATCH_CLAUDE_MODEL") or DEFAULT_MODEL
    return model


def _finish(args, *, ev, engine, answer, source) -> None:
    """Print the answer and, with -o, save the full document."""
    from . import export
    if answer and not (getattr(args, "quiet", False) and args.output):
        print(answer)
    if not args.output:
        return
    fmt = export.resolve_format(args.output, args.format)
    doc = export.markdown(ev=ev, title=export.default_title(ev, source), engine=engine,
                          model=_model_label(engine, getattr(args, "model", None)),
                          question=args.question, answer=answer,
                          include_transcript=args.include_transcript,
                          include_report=getattr(args, "report", False) or engine == "local")
    export.write(args.output, fmt, doc)


def _add_watch_options(p: argparse.ArgumentParser) -> None:
    g = p.add_argument_group("evidence options (same as the upstream watch skill)")
    g.add_argument("--detail", choices=["transcript", "efficient", "balanced", "token-burner"], default=None,
                   help="transcript (no frames), efficient (keyframes, cap 50), balanced (scene, cap 100; default), "
                        "token-burner (scene, uncapped)")
    g.add_argument("--start", default=None, help="Range start (SS, MM:SS, or HH:MM:SS)")
    g.add_argument("--end", default=None, help="Range end (SS, MM:SS, or HH:MM:SS)")
    g.add_argument("--timestamps", default=None, help="Comma-separated timestamps to grab extra cue frames at")
    g.add_argument("--max-frames", type=int, default=None, help="Override frame cap")
    g.add_argument("--resolution", type=int, default=512, help="Frame width in px (default 512; 1024 for small text)")
    g.add_argument("--fps", type=float, default=None, help="Uniform sampling rate override (max 2)")
    g.add_argument("--no-dedup", action="store_true", help="Keep near-identical frames")
    w = g.add_mutually_exclusive_group()
    w.add_argument("--whisper", choices=["groq", "openai", "whisperx"], default=None,
                   help="Transcription fallback when the video has no captions")
    w.add_argument("--no-whisper", action="store_true", help="Disable every transcription fallback")
    g.add_argument("--sub-lang", default=None, help="Exact caption language (default: original language)")
    c = g.add_mutually_exclusive_group()
    c.add_argument("--cookies", default=None, help="yt-dlp cookie file")
    c.add_argument("--cookies-from-browser", default=None, help="yt-dlp browser selector, e.g. firefox")
    g.add_argument("--out-dir", default=None, help="Parent dir for the run's work dir (kept afterwards)")
    ch = p.add_argument_group("chapters (YouTube chapters / embedded chapters, and the most-replayed heatmap)")
    ch.add_argument("--chapter", default=None, metavar="NAME|N",
                    help="Analyze only this chapter (title substring or 1-based number)")
    ch.add_argument("--no-chapters", action="store_true",
                    help="Ignore chapters for frame selection (plain scene/keyframe sampling)")


def _add_ai_options(p: argparse.ArgumentParser, engines: list[str]) -> None:
    p.add_argument("-q", "--question", default=None, help="What to ask about the video (default: full summary)")
    p.add_argument("--engine", choices=engines, default=None,
                   help="auto (default): claude-cli if `claude` is on PATH, else local. "
                        "claude-cli: headless `claude -p`; claude-api: Anthropic SDK; gemini: Google watches the "
                        "video; local: no AI, print the evidence report. Default: $VIDWATCH_ENGINE or auto")
    p.add_argument("--model", default=None, help="Model override (claude-api default: claude-opus-5-5)")
    p.add_argument("--effort", choices=EFFORTS, default=None, help="claude-api effort (default high)")
    x = p.add_argument_group("export")
    x.add_argument("-o", "--output", default=None, metavar="FILE",
                   help="Also save the result as a document (.md = Markdown, .txt = plain text)")
    x.add_argument("--format", choices=["md", "txt"], default=None, help="Override the format chosen from -o's extension")
    x.add_argument("--include-transcript", action="store_true", help="Add the full transcript to the saved document")
    x.add_argument("--quiet", action="store_true", help="With -o, only save the file; don't print it to stdout")


def build_parser() -> argparse.ArgumentParser:
    ap = argparse.ArgumentParser(prog="vidwatch", description=__doc__)
    ap.add_argument("--version", action="version", version=f"vidwatch {__version__}")
    ap.add_argument("--env-file", default=None,
                    help="Load API keys/settings from this .env (also read: ./.env, ~/.config/watch/.env)")
    sub = ap.add_subparsers(dest="command", required=True)

    e = sub.add_parser("env", help="Show which API keys and .env files are in use (never prints values)")
    e.add_argument("--init", nargs="?", const=".env", default=None, metavar="PATH",
                   help="Create a .env template (default ./.env) if it does not exist")

    s = sub.add_parser("setup", help="Check dependencies and configure transcription/Gemini (upstream setup.py)")
    mode = s.add_mutually_exclusive_group()
    mode.add_argument("--check", action="store_true", help="Fast preflight; exit 0 when ready")
    mode.add_argument("--json", action="store_true", help="Print detailed status as JSON")
    mode.add_argument("--install-whisperx", action="store_true", help="Install local WhisperX (~1.5 GB)")
    s.add_argument("--backend", choices=["auto", "whisperx", "groq", "openai", "none"])
    s.add_argument("--detail", choices=["transcript", "efficient", "balanced", "token-burner"])
    s.add_argument("--engine", choices=["auto", "gemini", "local"],
                   help="Upstream WATCH_ENGINE (only for the gemini/local choice)")

    a = sub.add_parser("analyze", help="Download/inspect a video and analyze it")
    a.add_argument("source", help="Video URL or local file path")
    _add_ai_options(a, ENGINES)
    _add_watch_options(a)
    a.add_argument("--report", action="store_true",
                   help="Also print the evidence report (to stderr) and add it to the saved document")
    a.add_argument("--keep", action="store_true", help="Keep the work dir for follow-up `vidwatch ask`")

    q = sub.add_parser("ask", help="Ask a follow-up about evidence kept by `analyze --keep`")
    q.add_argument("work_dir", help="Work dir printed by a previous run")
    _add_ai_options(q, ["auto", "claude-cli", "claude-api", "local"])
    x = sub.add_parser("export", help="Save an answer written elsewhere (e.g. by Claude) as a vidwatch document")
    x.add_argument("work_dir", help="Work dir of a kept run (holds evidence.json)")
    x.add_argument("--answer", required=True, metavar="FILE", help="Markdown file with the answer, or - for stdin")
    x.add_argument("-q", "--question", default=None, help="The question that was answered")
    x.add_argument("-o", "--output", required=True, metavar="FILE", help=".md = Markdown, .txt = plain text")
    x.add_argument("--format", choices=["md", "txt"], default=None, help="Override the format chosen from -o")
    x.add_argument("--include-transcript", action="store_true", help="Add the full transcript")
    x.add_argument("--report", action="store_true", help="Add the evidence report (frame list)")
    x.add_argument("--engine-label", default="claude (vidwatch skill)", help="Engine shown in the document")
    return ap


def cmd_export(args) -> int:
    from . import evidence, export
    ev = evidence.load(args.work_dir)
    answer = sys.stdin.read() if args.answer == "-" else Path(args.answer).read_text(encoding="utf-8")
    if not answer.strip():
        raise SystemExit("The answer is empty.")
    doc = export.markdown(ev=ev, title=export.default_title(ev, ev["source"]), engine=args.engine_label,
                          model=None, question=args.question, answer=answer,
                          include_transcript=args.include_transcript, include_report=args.report)
    export.write(args.output, export.resolve_format(args.output, args.format), doc)
    return 0


ENV_TEMPLATE = """# vidwatch API keys and settings. Plain KEY=value; no quotes needed, no shell expansion.
# Shell environment variables override this file. Keep it private: do not commit it.

# claude-api engine (or use `ant auth login` instead)
ANTHROPIC_API_KEY=
# gemini engine (https://aistudio.google.com/apikey)
GEMINI_API_KEY=
# cloud transcription fallbacks for videos without captions
GROQ_API_KEY=
OPENAI_API_KEY=

# Optional settings
# VIDWATCH_ENGINE=auto            # auto (claude-cli, else local) | claude-cli | claude-api | gemini | local
# WATCH_CLAUDE_MODEL=claude-opus-5-5
# WATCH_CLAUDE_EFFORT=high        # low | medium | high | xhigh | max
# WATCH_DETAIL=balanced           # transcript | efficient | balanced | token-burner
# WATCH_WHISPER_BACKEND=auto      # auto | whisperx | groq | openai | none
"""


def cmd_env(args, used: list[Path]) -> int:
    from . import envfile
    if args.init:
        path = Path(args.init).expanduser().resolve()
        if path.exists():
            print(f"{path} already exists; edit it to add your keys.")
        else:
            path.write_text(ENV_TEMPLATE, encoding="utf-8", newline="\n")
            print(f"Created {path}. Open it and paste your keys after the = signs.")
        return 0
    print(".env files that supplied values (in precedence order):")
    for path in used or []:
        print(f"  {path}")
    if not used:
        print("  (none)")
    print("API keys:")
    for name, present in envfile.key_status().items():
        print(f"  {name:<18} {'set' if present else 'missing'}")
    print(f"Engine (auto resolves to): {resolve_engine(None)}")
    return 0


def cmd_setup(args) -> int:
    import setup as upstream_setup
    argv = ["setup"]
    for flag in ("check", "json", "install_whisperx"):
        if getattr(args, flag):
            argv.append("--" + flag.replace("_", "-"))
    for opt in ("backend", "detail", "engine"):
        if getattr(args, opt):
            argv += [f"--{opt}", getattr(args, opt)]
    sys.argv = argv
    return upstream_setup.main()


def cmd_analyze(args) -> int:
    engine = resolve_engine(args.engine)
    _log(f"engine: {engine}")
    config = get_config(backend_override="none" if args.no_whisper else args.whisper)

    if engine == "gemini":
        import watch as upstream_watch
        from frames import parse_time
        from .evidence import resolve_auth
        import contextlib
        import io
        key = load_gemini_key()
        if not key:
            raise SystemExit("The gemini engine needs GEMINI_API_KEY (environment or ~/.config/watch/.env).")
        if args.chapter:
            raise SystemExit("--chapter is not supported with --engine gemini; use --start/--end.")
        buffer = io.StringIO()
        with contextlib.redirect_stdout(buffer):
            code = upstream_watch.run_gemini(args, config, key, parse_time(args.start), parse_time(args.end),
                                             resolve_auth(args, config))
        text = buffer.getvalue().strip()
        _finish(args, ev=None, engine="gemini", source=args.source,
                answer=text.replace("# watch: video report", "", 1).strip() if args.output else None)
        if not args.output:
            print(text)
        return code

    from . import evidence, report
    ev = evidence.collect(args, config)
    keep = args.keep or args.out_dir or engine == "local"
    try:
        if engine == "local":
            if not (args.quiet and args.output):
                print(report.render(ev))
            _finish(args, ev=ev, engine="local", answer=None, source=args.source)
            return 0 if evidence.is_usable(ev) else 1
        if args.report:
            print(report.render(ev, keep_hint=False), file=sys.stderr)
        if not evidence.is_usable(ev):
            raise SystemExit("No frames or transcript could be extracted; nothing to analyze. "
                             "Rerun with --engine local to see the evidence report.")
        answer = _analyzer(engine)(ev, args.question, model=args.model, effort=args.effort)
        _finish(args, ev=ev, engine=engine, answer=answer, source=args.source)
        return 0
    finally:
        if keep:
            _log(f"evidence kept in {ev['work_dir']}")
        else:
            shutil.rmtree(ev["work_dir"], ignore_errors=True)


def cmd_ask(args) -> int:
    from . import evidence
    ev = evidence.load(args.work_dir)
    engine = resolve_engine(args.engine)
    if engine == "gemini":
        raise SystemExit("`vidwatch ask` works on saved frames; use --engine claude-cli, claude-api or local.")
    _log(f"engine: {engine}")
    if engine == "local":
        from . import report
        if not (args.quiet and args.output):
            print(report.render(ev))
        _finish(args, ev=ev, engine="local", answer=None, source=ev["source"])
        return 0
    answer = _analyzer(engine)(ev, args.question, model=args.model, effort=args.effort)
    _finish(args, ev=ev, engine=engine, answer=answer, source=ev["source"])
    return 0


def main(argv: list[str] | None = None) -> int:
    configure_stdio()
    args = build_parser().parse_args(argv)
    try:
        from . import envfile
        used = envfile.load(args.env_file)
        if args.command == "env":
            return cmd_env(args, used)
        return {"setup": cmd_setup, "analyze": cmd_analyze, "ask": cmd_ask, "export": cmd_export}[args.command](args)
    except (ConfigError, OSError) as exc:
        print(f"[vidwatch] {exc}", file=sys.stderr)
        return 2
    except KeyboardInterrupt:
        return 130


if __name__ == "__main__":
    raise SystemExit(main())
