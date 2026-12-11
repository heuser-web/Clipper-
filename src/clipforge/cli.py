"""ClipForge CLI (M1). `clipforge --help` for commands.

clipforge doctor
clipforge run "https://youtu.be/..." --rights creator_campaign --proof https://... --count 10
clipforge run --file talk.mp4 --rights owned --creator "My Show"
clipforge status <source_id>
"""

from __future__ import annotations

import json
import logging
import shutil
import sys
from pathlib import Path
from typing import Annotated

import typer
from rich.console import Console
from rich.table import Table

from .config import Settings, get_settings, is_apple_silicon
from .errors import ClipForgeError, RightsGateError
from .log import setup_logging
from .models import ClipRecord, HighlightResult, Rights, Transcript
from .pipeline.highlights import HighlightOptions
from .pipeline.render import RenderOptions
from .rights import VALID_BASES, parse_rights
from .workspace import SourceWorkspace, read_model

app = typer.Typer(
    add_completion=False, no_args_is_help=True, help="Long-form video -> vertical captioned clips."
)
console = Console()
log = logging.getLogger("clipforge")

RightsOpt = Annotated[str, typer.Option("--rights", help=f"Required. One of: {VALID_BASES}")]
ProofOpt = Annotated[
    str | None, typer.Option("--proof", help="Link proving the rights basis (license, campaign page, email).")
]
NoteOpt = Annotated[str | None, typer.Option("--note", help="Free-text note about the rights basis.")]


@app.callback()
def _main(verbose: Annotated[bool, typer.Option("--verbose", "-v")] = False) -> None:
    setup_logging(verbose)


def _settings(whisper_model: str | None = None, model: str | None = None) -> Settings:
    s = get_settings()
    upd = {k: v for k, v in {"whisper_model": whisper_model, "llm_model": model}.items() if v}
    return s.model_copy(update=upd) if upd else s


def _collect_inputs(urls: list[str], files: list[Path], urls_file: Path | None) -> list[tuple[str, str]]:
    items = [("url", u) for u in urls]
    if urls_file:
        for line in urls_file.read_text(encoding="utf-8").splitlines():
            line = line.strip()
            if line and not line.startswith("#"):
                items.append(("url", line))
    items += [("file", str(f)) for f in files]
    if not items:
        raise typer.BadParameter("give at least one URL, --urls-file, or --file")
    return items


def _ingest_one(
    kind: str, value: str, rights: Rights, settings: Settings, creator: str | None, original_url: str | None
):
    from .pipeline.ingest import ingest_file, ingest_url
    from .pipeline.runner import ingest_source

    if kind == "url":
        return ingest_source(lambda: ingest_url(value, rights, settings, creator_name=creator), settings)
    return ingest_source(
        lambda: ingest_file(Path(value), rights, settings, creator_name=creator, original_url=original_url),
        settings,
    )


def _render_opts(
    settings: Settings, *, preset=None, no_hook: bool = False, layout=None, no_tighten: bool = False
) -> RenderOptions:
    from .pipeline.render import LAYOUTS

    if layout is not None and layout not in LAYOUTS:
        _fail(f"--layout must be one of: {', '.join(LAYOUTS)}", 2)
    return RenderOptions.from_settings(
        settings,
        preset=preset,
        hook_overlay=False if no_hook else None,
        layout=layout,
        tighten=False if no_tighten else None,
    )


def _auto_scorer(settings: Settings, scorer: str) -> str:
    if scorer != "auto":
        return scorer
    from .llm.local import best_scorer

    picked = best_scorer(settings)
    console.print(f"[dim]clip picker: {picked}[/dim]")
    return picked


def _check_niche(niche: str) -> None:
    from .niches import NICHES

    if niche != "auto" and niche not in NICHES:
        _fail(f"--niche must be auto or one of: {', '.join(NICHES)}", 2)


def _check_scorer(settings: Settings, scorer: str) -> None:
    if scorer not in ("llm", "local", "heuristic"):
        _fail("--scorer must be llm, local or heuristic", 2)
    if scorer == "local":
        from .llm.local import local_llm_status

        st = local_llm_status(settings)
        if not st.ready:
            _fail(st.detail, 2)


def _fail(msg: str, code: int = 1) -> None:
    console.print(f"[bold red]error:[/] {msg}")
    raise typer.Exit(code)


# --------------------------------------------------------------------------- run


@app.command()
def run(
    urls: Annotated[list[str] | None, typer.Argument(help="One or more video URLs.")] = None,
    rights: RightsOpt = "",
    proof: ProofOpt = None,
    note: NoteOpt = None,
    file: Annotated[
        list[Path] | None, typer.Option("--file", "-f", help="Local video file (repeatable).")
    ] = None,
    urls_file: Annotated[
        Path | None, typer.Option("--urls-file", help="Text file with one URL per line.")
    ] = None,
    creator: Annotated[
        str | None, typer.Option(help="Creator name for credit (defaults to the channel name).")
    ] = None,
    original_url: Annotated[
        str | None, typer.Option(help="Original URL for credit when using --file.")
    ] = None,
    count: Annotated[int | None, typer.Option(help="Clips per source.")] = None,
    min_s: Annotated[float | None, typer.Option("--min", help="Min clip length (s).")] = None,
    max_s: Annotated[float | None, typer.Option("--max", help="Max clip length (s).")] = None,
    preset: Annotated[str | None, typer.Option(help="Caption preset: bold-pop | minimal | karaoke.")] = None,
    scorer: Annotated[
        str,
        typer.Option(
            help="auto (cloud if its key looks right, else local, else offline), llm (cloud), "
            "local (Ollama on this Mac, free) or heuristic (offline)."
        ),
    ] = "auto",
    niche: Annotated[
        str, typer.Option(help="Audience niche (see `clipforge niches`), or auto to detect it.")
    ] = "auto",
    model: Annotated[
        str | None, typer.Option(help="LLM model id override (e.g. anthropic/claude-haiku-5.5).")
    ] = None,
    whisper_model: Annotated[
        str | None, typer.Option(help="Whisper model override (e.g. tiny, large-v3-turbo).")
    ] = None,
    no_hook: Annotated[bool, typer.Option("--no-hook", help="Disable the hook text overlay.")] = False,
    layout: Annotated[
        str | None, typer.Option(help="auto | center | face | letterbox | stacked (clip over gameplay).")
    ] = None,
    no_tighten: Annotated[bool, typer.Option("--no-tighten", help="Keep pauses and filler words.")] = False,
    no_render: Annotated[bool, typer.Option("--no-render", help="Stop after highlight detection.")] = False,
    force: Annotated[
        list[str] | None, typer.Option(help="Recompute a stage even if cached (repeatable).")
    ] = None,
) -> None:
    """Ingest -> transcribe -> signals -> highlights -> render, for each input."""
    from .pipeline.runner import process_source

    settings = _settings(whisper_model, model)
    try:
        r = parse_rights(rights, proof, note)
    except RightsGateError as e:
        _fail(str(e), 2)
    scorer = _auto_scorer(settings, scorer)
    _check_scorer(settings, scorer)
    if scorer == "llm" and settings.llm_api_key is None:
        _fail(
            "No LLM API key. Put OPENAI_API_KEY=sk-... in .env, "
            "or pass --scorer heuristic for an offline run.",
            2,
        )
    _check_niche(niche)
    hopts = HighlightOptions.from_settings(
        settings, count=count, min_s=min_s, max_s=max_s, scorer=scorer, niche=niche
    )
    ropts = _render_opts(settings, preset=preset, no_hook=no_hook, layout=layout, no_tighten=no_tighten)
    try:
        hopts.validate()
    except ValueError as e:
        _fail(str(e), 2)

    results = []
    for kind, value in _collect_inputs(urls or [], file or [], urls_file):
        console.rule(f"[bold]{value}")
        try:
            ws = _ingest_one(kind, value, r, settings, creator, original_url)
            res = process_source(
                ws, settings, hopts=hopts, ropts=ropts, force=set(force or []), render=not no_render
            )
            results.append((value, ws.id, "ok", res))
            _print_clips(ws, res.highlights, rendered=not no_render)
            if res.render_failures:
                console.print(
                    f"[yellow]{len(res.render_failures)} clip(s) failed to render; see run.json / logs."
                )
        except ClipForgeError as e:
            log.error("%s", e)
            results.append((value, None, f"failed: {type(e).__name__}", None))
        except KeyboardInterrupt:
            console.print("[yellow]interrupted; finished stages are cached, re-run to resume.")
            raise typer.Exit(130) from None

    _print_summary(results)
    if any(r[2] != "ok" for r in results):
        raise typer.Exit(1)


@app.command()
def ingest(
    urls: Annotated[list[str] | None, typer.Argument()] = None,
    rights: RightsOpt = "",
    proof: ProofOpt = None,
    note: NoteOpt = None,
    file: Annotated[list[Path] | None, typer.Option("--file", "-f")] = None,
    urls_file: Annotated[Path | None, typer.Option("--urls-file")] = None,
    creator: Annotated[str | None, typer.Option()] = None,
    original_url: Annotated[str | None, typer.Option()] = None,
) -> None:
    """Download / import sources only."""
    settings = _settings()
    try:
        r = parse_rights(rights, proof, note)
    except RightsGateError as e:
        _fail(str(e), 2)
    for kind, value in _collect_inputs(urls or [], file or [], urls_file):
        try:
            ws = _ingest_one(kind, value, r, settings, creator, original_url)
            src = ws.load_source()
            console.print(
                f"[green]ingested[/] {ws.id}  {src.title!r}  {src.duration_s / 60:.1f} min  ({src.width}x{src.height})"
            )
        except ClipForgeError as e:
            console.print(f"[red]failed[/] {value}: {e}")


@app.command()
def process(
    source_id: str,
    count: Annotated[int | None, typer.Option()] = None,
    min_s: Annotated[float | None, typer.Option("--min")] = None,
    max_s: Annotated[float | None, typer.Option("--max")] = None,
    preset: Annotated[str | None, typer.Option()] = None,
    layout: Annotated[
        str | None, typer.Option(help="auto | center | face | letterbox | stacked (clip over gameplay).")
    ] = None,
    no_tighten: Annotated[bool, typer.Option("--no-tighten", help="Keep pauses and filler words.")] = False,
    scorer: Annotated[str, typer.Option(help="auto | llm | local | heuristic")] = "auto",
    niche: Annotated[
        str, typer.Option(help="Audience niche (see `clipforge niches`), or auto to detect it.")
    ] = "auto",
    model: Annotated[str | None, typer.Option()] = None,
    whisper_model: Annotated[str | None, typer.Option()] = None,
    no_render: Annotated[bool, typer.Option("--no-render")] = False,
    force: Annotated[list[str] | None, typer.Option()] = None,
) -> None:
    """Run (or resume) the pipeline for an already-ingested source."""
    from .pipeline.runner import process_source

    settings = _settings(whisper_model, model)
    ws = _ws(settings, source_id)
    scorer = _auto_scorer(settings, scorer)
    _check_scorer(settings, scorer)
    _check_niche(niche)
    hopts = HighlightOptions.from_settings(
        settings, count=count, min_s=min_s, max_s=max_s, scorer=scorer, niche=niche
    )
    ropts = _render_opts(settings, preset=preset, layout=layout, no_tighten=no_tighten)
    try:
        res = process_source(
            ws, settings, hopts=hopts, ropts=ropts, force=set(force or []), render=not no_render
        )
    except ClipForgeError as e:
        _fail(str(e))
    _print_clips(ws, res.highlights, rendered=not no_render)
    _print_status(ws)


@app.command()
def render(
    source_id: str,
    clip: Annotated[list[str] | None, typer.Option(help="Only these clip ids (repeatable).")] = None,
    preset: Annotated[str | None, typer.Option()] = None,
    no_hook: Annotated[bool, typer.Option("--no-hook")] = False,
    layout: Annotated[
        str | None, typer.Option(help="auto | center | face | letterbox | stacked (clip over gameplay).")
    ] = None,
    no_tighten: Annotated[bool, typer.Option("--no-tighten", help="Keep pauses and filler words.")] = False,
    force: Annotated[bool, typer.Option("--force")] = False,
) -> None:
    """Re-render selected clips (e.g. with a different caption preset or layout)."""
    from .models import Signals
    from .pipeline.render import render_all

    settings = _settings()
    ws = _ws(settings, source_id)
    tr = read_model(ws.transcript_json, Transcript)
    hl = read_model(ws.highlights_json, HighlightResult)
    if not tr or not hl:
        _fail("run transcribe + highlights first (`clipforge process <id> --no-render`)")
    sig = read_model(ws.signals_json, Signals)
    ropts = _render_opts(settings, preset=preset, no_hook=no_hook, layout=layout, no_tighten=no_tighten)
    try:
        clips, failures, _ = render_all(ws, settings, tr, sig, hl, ropts, only=clip, force=force)
    except ClipForgeError as e:
        _fail(str(e))
    console.print(f"[green]{len(clips)} rendered[/], {len(failures)} failed -> {ws.clips_dir}")


@app.command()
def status(source_id: str) -> None:
    """Stage statuses, timings and LLM cost for a source."""
    ws = _ws(_settings(), source_id)
    _print_status(ws)


@app.command("list")
def list_sources() -> None:
    """All ingested sources."""
    from .pipeline.runner import load_state

    s = _settings()
    t = Table("source", "title", "creator", "min", "rights", "clips", "LLM $")
    if s.sources_dir.exists():
        for d in sorted(s.sources_dir.iterdir()):
            ws = SourceWorkspace(s.sources_dir, d.name)
            src = ws.load_source()
            if not src:
                continue
            st = load_state(ws)
            t.add_row(
                ws.id, src.title[:40], src.creator_name[:20], f"{src.duration_s / 60:.1f}", src.rights.basis.value,
                str(st.clips_rendered if st else 0), f"{st.llm.cost_usd:.4f}" if st else "-",
            )  # fmt: skip
    console.print(t)


@app.command()
def serve(port: int = 8000) -> None:
    """Run the dashboard API (localhost only; there are no logins yet)."""
    import uvicorn

    from .api import create_app

    uvicorn.run(create_app(), host="127.0.0.1", port=port)


@app.command()
def doctor() -> None:
    """Check external dependencies and configuration."""
    from .media import ffmpeg

    s = _settings()
    ok = True
    rows: list[tuple[str, str, str]] = []

    def add(name: str, good: bool, detail: str, required: bool = True) -> None:
        nonlocal ok
        ok = ok and (good or not required)
        rows.append(
            (
                name,
                "[green]ok[/]" if good else ("[red]missing[/]" if required else "[yellow]optional[/]"),
                detail,
            )
        )

    add("python", sys.version_info[:2] == (3, 12), sys.version.split()[0])
    has_ff = ffmpeg.ffmpeg_available(s)
    add("ffmpeg / ffprobe", has_ff, shutil.which(s.ffmpeg_bin) or ffmpeg.INSTALL_HINT)
    if has_ff:
        add("libass (ass filter)", ffmpeg.has_filter("ass", s), "needed to burn in captions")
        try:
            enc = ffmpeg.pick_video_encoder(s)
            add("H.264 encoder", True, enc)
        except ClipForgeError as e:
            add("H.264 encoder", False, str(e))
        add(
            "h264_videotoolbox",
            ffmpeg.has_encoder("h264_videotoolbox", s),
            "hardware encode on Mac",
            required=False,
        )
    try:
        import yt_dlp

        add("yt-dlp", True, yt_dlp.version.__version__)
    except ImportError:
        add("yt-dlp", False, "uv sync")
    backend = s.resolved_transcribe_backend()
    try:
        __import__("mlx_whisper" if backend == "mlx" else "faster_whisper")
        add(f"whisper backend ({backend})", True, s.whisper_model)
    except ImportError:
        add(
            f"whisper backend ({backend})", False, "uv sync" if backend == "mlx" else "uv sync --extra server"
        )
    add("Apple Silicon", is_apple_silicon(), "mlx + videotoolbox fast paths", required=False)
    key_hint = s.llm_key_hint()
    add(
        "LLM API key",
        s.llm_api_key is not None and key_hint is None,
        key_hint or f"{s.llm_base_url} model={s.llm_model}",
        required=False,
    )
    fonts = sorted(p.name for p in s.fonts_dir.glob("*.ttf"))
    add("caption fonts", bool(fonts), ", ".join(fonts) or f"none in {s.fonts_dir}")
    add("prompts", (s.prompts_dir / "highlight_detection.system.md").exists(), str(s.prompts_dir))
    add(
        "face model (YuNet)",
        s.face_model_path.exists(),
        str(s.face_model_path) if s.face_model_path.exists() else "make face-model (face-tracked crops)",
        required=False,
    )

    t = Table("check", "status", "detail")
    for r in rows:
        t.add_row(*r)
    console.print(t)
    if not ok:
        raise typer.Exit(1)


@app.command("post-text")
def post_text(
    source_id: str,
    clip: Annotated[list[str] | None, typer.Option(help="Only these clip ids (repeatable).")] = None,
    force: Annotated[bool, typer.Option("--force", help="Regenerate, discarding edits.")] = False,
    offline: Annotated[bool, typer.Option("--offline", help="Template only, no LLM call.")] = False,
) -> None:
    """Write (or rewrite) per-platform captions, titles and hashtags for rendered clips."""
    from .pipeline.metadata import generate_post_kit

    settings = _settings()
    ws = _ws(settings, source_id)
    tr = read_model(ws.transcript_json, Transcript)
    if tr is None:
        _fail("this source has no transcript yet")
    recs = [r for d in sorted(ws.clips_dir.glob("*")) if (r := read_model(d / "clip.json", ClipRecord))]
    for rec in recs:
        if clip and rec.id not in clip:
            continue
        kit, cached = generate_post_kit(ws, settings, rec, tr, use_llm=not offline, force=force)
        console.rule(f"{rec.id} · {rec.candidate.title} ({kit.generated_by}{', cached' if cached else ''})")
        for p, post in kit.posts.items():
            console.print(f"[bold]{p}[/]" + (f" · title: {post.title}" if post.title else ""))
            console.print(post.text, markup=False, highlight=False)


@app.command()
def earnings() -> None:
    """Views and payouts logged on the dashboard, and your measured reach factor."""
    from sqlalchemy import select

    from .db import Post, make_sessions
    from .ledger import MIN_POSTS_FOR_FACTOR, measured_view_factor, summary

    settings = _settings()
    with make_sessions(settings)() as db:
        rows = list(db.scalars(select(Post)))
    out = summary(rows)
    t = Table("month", "posts", "views", "payout $", "$ / 1k views")
    for m in out["by_month"]:
        t.add_row(
            m["month"],
            str(m["posts"]),
            f"{m['views']:,}",
            f"{m['payout_usd']:,.2f}",
            str(m["usd_per_1k_views"] or "–"),
        )
    console.print(t)
    tot = out["total"]
    console.print(f"total: {tot['posts']} posts, {tot['views']:,} views, ${tot['payout_usd']:,.2f}")
    m = measured_view_factor(settings, rows)
    if m and m.get("factor"):
        console.print(
            f"your reach vs. the average clipper: [bold]{m['factor']}x[/] from {m['posts']} posts on {m['campaigns']} campaigns"
            + (
                " (the scout uses this)"
                if settings.scout_view_factor_auto
                else " (set CLIPFORGE_SCOUT_VIEW_FACTOR to use it)"
            )
        )
    else:
        n = (m or {}).get("posts", 0)
        console.print(
            f"reach factor: needs {MIN_POSTS_FOR_FACTOR} posts on scouted campaigns, 3+ days old, with views ({n} so far)"
        )


# --------------------------------------------------------------------------- campaign scout


@app.command()
def scout(
    top: Annotated[int, typer.Option(help="Rows to print here (the report has more).")] = 15,
    details: Annotated[
        int | None,
        typer.Option(help="Campaign pages to read in full (default CLIPFORGE_SCOUT_DETAIL_LIMIT)."),
    ] = None,
    only: Annotated[str | None, typer.Option(help="One marketplace: contentrewards or vyro.")] = None,
    notify: Annotated[bool, typer.Option("--notify", help="macOS notification with the top pick.")] = False,
    quiet: Annotated[bool, typer.Option("--quiet", help="No table; just the report paths.")] = False,
    offline: Annotated[
        bool,
        typer.Option("--offline", help="Re-rank the last fetched data with current settings (no network)."),
    ] = False,
) -> None:
    """Find today's best-paying clipping campaigns (Content Rewards, Vyro) and write a ranked report."""
    from .scout.report import fmt_runway
    from .scout.run import MARKETPLACES, rescore_latest, run_scout, save_report
    from .scout.schedule import notify as send_notification

    s = _settings()
    markets = MARKETPLACES
    if only:
        if only not in MARKETPLACES:
            _fail(f"--only must be one of: {', '.join(MARKETPLACES)}")
        markets = (only,)
    try:
        report = rescore_latest(s) if offline else run_scout(s, marketplaces=markets, detail_limit=details)
    except ClipForgeError as e:
        _fail(str(e))
    paths = save_report(s, report)

    if not quiet:
        t = Table(
            "#",
            "campaign",
            "$/1k",
            "exp $/clip",
            "typical clip",
            "P(paid)",
            "P(100k+)",
            "budget left",
            "runway",
        )
        for item in report.ranked[:top]:
            c, sc = item.campaign, item.score
            t.add_row(
                str(item.rank), ("NEW " if item.is_new else "") + c.title[:44], f"{c.cpm_usd:g}",
                f"{sc.ev_per_clip_usd:,.2f}", f"{sc.median_views:,.0f}", f"{sc.p_paid:.0%}", f"{sc.p_100k:.1%}",
                f"{c.budget_remaining_usd:,.0f}" if c.budget_remaining_usd is not None else "?",
                fmt_runway(sc.runway_days),
            )  # fmt: skip
        console.print(t)
        console.print(f"{len(report.unproven)} new/unproven campaigns are listed separately in the report.")
    for e in report.errors:
        console.print(f"[yellow]warning:[/] {e}")
    console.print(f"report: {paths['markdown']}")

    if notify:
        if report.ranked:
            best = report.ranked[0]
            msg = f"#1 {best.campaign.title[:60]}: ~${best.score.ev_per_clip_usd:,.2f}/clip. {len(report.ranked)} ranked."
        else:
            msg = "No proven campaigns today." + (f" {len(report.errors)} errors." if report.errors else "")
        send_notification("ClipForge campaign scout", msg)
    if not report.ranked and not report.unproven and report.errors:
        raise typer.Exit(1)


@app.command("scout-schedule")
def scout_schedule(
    at: Annotated[str, typer.Option(help="Local time to run every day, HH:MM (24h).")] = "08:30",
    remove: Annotated[bool, typer.Option("--remove", help="Stop the daily run.")] = False,
) -> None:
    """Run `clipforge scout` every day on this Mac (launchd), with a notification."""
    from .scout import schedule

    s = _settings()
    if remove:
        removed = schedule.uninstall()
        console.print("daily scout removed" if removed else "no daily scout was scheduled")
        return
    try:
        path = schedule.install(s, at)
    except ClipForgeError as e:
        _fail(str(e))
    console.print(f"daily scout scheduled at {at} ({path})")
    console.print(f"reports: {s.scout_dir}/<date>/report.md · log: {s.scout_dir / 'scout.log'}")
    console.print("stop it with: uv run clipforge scout-schedule --remove")


# --------------------------------------------------------------------------- output helpers


def _ws(settings: Settings, source_id: str) -> SourceWorkspace:
    ws = SourceWorkspace(settings.sources_dir, source_id)
    if not ws.exists():
        _fail(f"unknown source {source_id!r} (see `clipforge list`)")
    return ws


def _print_clips(ws: SourceWorkspace, hl: HighlightResult, *, rendered: bool) -> None:
    t = Table(
        "#",
        "clip",
        "time",
        "len",
        "score",
        "llm",
        "sig",
        "hook / title",
        title=f"{ws.id} — {hl.scorer} picks",
    )
    for i, c in enumerate(hl.selected, 1):
        m, s = divmod(int(c.start), 60)
        t.add_row(
            str(i), c.id, f"{m}:{s:02d}", f"{c.duration:.0f}s", f"{c.final_score:.0f}",
            f"{c.overall_score:.1f}", f"{c.signal_score:.2f}", f"{c.hook_line}\n[dim]{c.title}",
        )  # fmt: skip
    console.print(t)
    if rendered:
        console.print(f"clips: {ws.clips_dir}")


def _print_status(ws: SourceWorkspace) -> None:
    from .pipeline.runner import load_state

    st = load_state(ws)
    if not st:
        console.print("no run yet")
        return
    t = Table("stage", "status", "secs", "attempts", "error", title=ws.id)
    for name, s in st.stages.items():
        t.add_row(
            name,
            s.status + (" (cached)" if s.cached else ""),
            f"{s.seconds or 0:.1f}",
            str(s.attempts),
            (s.error or "")[:80],
        )
    console.print(t)
    console.print_json(json.dumps(st.economics()))


def _print_summary(results) -> None:
    if len(results) < 2:
        return
    t = Table("input", "source", "result", "clips", "secs", "LLM $")
    for value, sid, status_, res in results:
        econ = res.state.economics() if res else {}
        t.add_row(
            value[:50], sid or "-", status_, str(len(res.clips)) if res else "-",
            f"{econ.get('processing_seconds', 0):.0f}", f"{econ.get('llm_cost_usd', 0):.4f}",
        )  # fmt: skip
    console.print(t)


if __name__ == "__main__":
    app()


@app.command()
def niches() -> None:
    """List the audience niches and what each one changes (pass one with --niche)."""
    from rich.table import Table

    from .niches import NICHES

    t = Table(title="Niches")
    for col in ("id", "niche", "sweet spot", "captions", "zoom", "what stops the scroll"):
        t.add_column(col, overflow="fold")
    for n in NICHES.values():
        t.add_row(
            n.id,
            n.label,
            f"{n.ideal_s[0]}-{n.ideal_s[1]} s",
            n.preset,
            f"{n.zoom:.2f}x",
            n.hook_playbook[:110] + "…",
        )
    console.print(t)


# --------------------------------------------------------------------------- shared vault

vault_app = typer.Typer(
    no_args_is_help=True,
    help="The shared vault: one library of finished clips for your team (docs/VAULT.md).",
)
app.add_typer(vault_app, name="vault")


@vault_app.command("serve")
def vault_serve(
    data_dir: Annotated[
        Path | None, typer.Option(help="Where the vault keeps its database and videos.")
    ] = None,
    port: Annotated[int, typer.Option()] = 8100,
    name: Annotated[str, typer.Option(help="Your name, as your team sees it.")] = "Owner",
) -> None:
    """Run a vault on this computer, to try it out. Your team needs one online: see docs/VAULT.md."""
    import os
    import secrets

    import uvicorn

    from .vault.server import create_app as create_vault

    folder = data_dir or get_settings().data_dir / "vault-server"
    key = os.environ.get("VAULT_OWNER_KEY", "").strip()
    key_file = folder / "owner.key"
    if not key:
        folder.mkdir(parents=True, exist_ok=True)
        if not key_file.exists():
            key_file.write_text(secrets.token_urlsafe(32), encoding="utf-8")
            key_file.chmod(0o600)
        key = key_file.read_text(encoding="utf-8").strip()
    console.print(f"Vault: [bold]http://127.0.0.1:{port}[/]   data: {folder}")
    console.print(
        f"Your owner key is in {key_file} (or VAULT_OWNER_KEY). Sign in with it, then add your team."
    )
    uvicorn.run(create_vault(folder, key, name), host="127.0.0.1", port=port, log_level="warning")


@vault_app.command("status")
def vault_status() -> None:
    """Is this computer connected to a vault, and what has it sent?"""
    from .db import make_sessions
    from .vault.sync import VaultSync, overview

    settings = get_settings()
    sessions = make_sessions(settings)
    ov = overview(settings, sessions, VaultSync(settings, sessions))
    if not ov["connected"]:
        console.print(
            "Not connected. Open the dashboard's Vault page, or set CLIPFORGE_VAULT_URL and CLIPFORGE_VAULT_KEY."
        )
        raise typer.Exit(1)
    who = (ov["member"] or {}).get("name", "?")
    console.print(f"Connected to [bold]{ov['url']}[/] as {who}" + (" (from .env)" if ov["from_env"] else ""))
    labels = {"in_vault": "in the vault", "waiting": "waiting to upload", "error": "failed", "deleted": "deleted there",
              "kept": "rejected, kept here", "off": "not sent (auto-upload off)"}  # fmt: skip
    for state, n in sorted(ov["counts"].items()):
        console.print(f"  {n:>4}  {labels.get(state, state)}")
    for p in ov["problems"]:
        console.print(f"  [red]failed[/] {p['title']}: {p['error']}")


@vault_app.command("push")
def vault_push() -> None:
    """Send everything that's waiting, now (the dashboard does this by itself every few seconds)."""
    from .db import make_sessions
    from .vault.client import VaultError
    from .vault.sync import VaultSync, load_connection

    settings = get_settings()
    conn = load_connection(settings)
    if conn is None:
        _fail("not connected to a vault (open the dashboard's Vault page first)")
    sessions = make_sessions(settings)
    sync = VaultSync(settings, sessions)
    sync.retry()
    try:
        s = sync.run_once(conn)
    except VaultError as e:
        _fail(str(e))
    console.print(
        f"[green]{s['uploaded']} uploaded[/], {s['updated']} updated, {s['posts']} posts sent, "
        f"{s['imported']} posts brought back"
        + (f", [red]{s['failed']} failed[/] (`clipforge vault status`)" if s["failed"] else "")
    )
