# ClipForge — build plan

ClipForge turns long-form video (podcasts, streams, interviews) into vertical, captioned clips
for TikTok, Reels and Shorts. People choose the sources and confirm the rights. Everything
after that is automatic, up to a human review gate. Revenue and donations are tracked per
clip, account and month.

## Architecture

```
            ┌──────────── rights gate (every stage) ────────────┐
URL/file ─▶ INGEST ─▶ TRANSCRIBE ─▶ SIGNALS ─▶ HIGHLIGHTS ─▶ EDIT/RENDER ─▶ METADATA ─▶ REVIEW ─▶ PUBLISH
            yt-dlp    whisper       energy      LLM windows   ffmpeg+libass   LLM          approve    adapters /
                      (word-level)  pace, cuts  + signal      9:16, captions  captions,    reject     export package
                                    faces (M2)  fusion        hook, loudness  hashtags     nudge ±1s
```

- **Each stage is a plain function over a per-source workspace** (`data/sources/{id}/`) that reads
  and writes JSON. The workspace is the cache: if a stage's output exists with a matching cache key,
  the stage is skipped, so re-runs are free. M1 runs the stages in-process from the CLI. M3
  enqueues the same functions as RQ jobs and adds SQL rows for querying, without rewriting them.
- **Rights gate.** `rights_basis` (owned, licensed, creator_campaign, permission_granted) plus an
  optional proof link or note is required at ingest and re-checked at the start of every stage.
  Clips carry the creator name and original URL for credit.
- **The LLM picks sentence ranges, not timestamps.** The transcript is split into sentences from
  the word timestamps and sent in overlapping windows as `[id] start–end (duration) text`. The
  model returns `start_sentence`/`end_sentence`. Because of that, a clip can't start mid-sentence or
  cut a word, and boundaries snap to word edges with a small lead-in and tail.
- **Scores are fused, not trusted blindly.** `final = 0.8·LLM + 0.2·signals` (configurable), with a
  penalty for clips that open on a connector ("and", "so"). Overlapping picks are de-duplicated,
  then the top N are kept. Rejected candidates are saved with reasons so the rubric can be tuned.
- **Provider-agnostic LLM.** Any OpenAI-compatible endpoint works (OpenRouter by default). Prompts
  are editable Markdown in `/prompts`. Responses are cached by request hash. Tokens and USD are
  recorded per call (provider-reported cost when available, otherwise a price table).
- **Unit economics.** `run.json` per source records stage timings, LLM tokens and cost, cost per
  clip, and processing seconds per source minute.
- **Mac first, GPU later.** MLX Whisper and `h264_videotoolbox` on Apple Silicon; faster-whisper
  (CUDA) and libx264/NVENC on a Linux GPU box. Backends are picked by config, not code changes.

## Folder structure

```
.
├── Makefile                 one-command entry points (make help)
├── pyproject.toml / uv.lock Python 3.12, uv-managed
├── .env.example             all config knobs; secrets only in .env
├── prompts/                 editable LLM prompts (system + user per task)
├── assets/fonts/            OFL caption fonts (Montserrat) + licence
├── docs/PLAN.md             this file
├── scripts/                 fetch_fixture.py (CC test video)
├── src/clipforge/
│   ├── cli.py               M1 CLI (typer): run, ingest, process, render, status, list, doctor, scout
│   ├── scout/               campaign scout: marketplace readers, payout model, daily report, launchd schedule
│   ├── config.py            pydantic-settings (.env / CLIPFORGE_*)
│   ├── models.py            artifacts: SourceRecord, Rights, Transcript, Candidate, ClipRecord, …
│   ├── rights.py            rights gate
│   ├── workspace.py         on-disk layout + atomic JSON
│   ├── telemetry.py         stage timings, LLM usage ledger, unit economics
│   ├── errors.py, log.py
│   ├── media/ffmpeg.py      probe, audio extract, encoder pick (VideoToolbox→x264), filter escaping
│   ├── llm/                 OpenAI-compatible client (retry, JSON repair, cache, cost), prompt loader
│   ├── captions/            word grouping, presets, ASS (animated) + SRT writers
│   ├── pipeline/            ingest, transcribe, signals, sentences, highlights, scoring, render, runner
│   ├── edit/          (M2)  reframe (face track + smoothing), silence/filler cuts, zooms, layouts, loudness
│   ├── metadata/      (M4)  per-platform caption/hashtags/title generation
│   ├── db/            (M3)  SQLAlchemy models + Alembic migrations (SQLite → Postgres)
│   ├── jobs/          (M3)  RQ queues/tasks wrapping pipeline stages
│   ├── api/           (M3)  FastAPI: auth/roles, sources, jobs (WebSocket progress), clips, bulk ops
│   ├── publish/       (M5)  Publisher ABC + TikTok / Instagram / YouTube adapters, export package, scheduler
│   ├── analytics/     (M5)  per-clip metrics pull → performance table for rubric tuning
│   └── ledger/        (M5)  revenue entries, donation %, donations log
├── web/               (M3)  React 19 + Vite + Tailwind v4 dashboard
├── docker/            (M3)  compose (api, worker, redis) + GPU Dockerfile
├── tests/                   unit, integration, slow (real Whisper), e2e (CC fixture)
└── data/              (gitignored) sources/{id}/… per-source workspaces
```

## Milestones

Each milestone ships with tests, a README section and a `make` target, and must run
end-to-end before the next one starts.

### M1 — CLI: ingest → transcribe → highlights → centre-crop export with captions
- Ingest: URLs (single, list, `--urls-file`) via yt-dlp up to 2160p, or local files (content-hash
  ids, hard-linked). Refuses playlists, live streams, private or removed videos, and files without
  audio. Transient download errors are retried.
- Transcribe: MLX Whisper (`large-v3-turbo`) or faster-whisper, with word timestamps. Sources
  over 2 h are split into chunks, each cached. Diarization flag (implementation lands in M2).
- Signals: per-second loudness and energy z-score, speech rate, scene cuts (PySceneDetect on a
  10 fps/360p proxy).
- Highlights: windowed LLM scoring with the rubric. Length repair, snapping, dedupe, fusion, top N.
  `--scorer heuristic` runs offline with no API key.
- Render: 1080×1920, 30 fps, H.264/AAC, burned-in word-by-word captions (presets `bold-pop`,
  `minimal`, `karaoke`), hook overlay for the first 3 s, plus `.srt`, `cover.jpg`, and `clip.json`
  with status `pending_review` and credit.
- Telemetry: `run.json` per source (timings, tokens, $, $/clip).

### M2 — Editing quality
*Status (2026-12-09): built, not yet run on real video (no ffmpeg on the dev Mac). Face detection
uses OpenCV's YuNet (`cv2.FaceDetectorYN`; OpenCV 5 dropped the Haar cascades) instead of
MediaPipe, and picks the largest face with hysteresis rather than following diarization turns.
Two-pass loudness and laughter detection are not built; loudness is single-pass `loudnorm`.*
- Face-tracked reframe: MediaPipe on the analysis proxy, then a crop path smoothed with a
  dead-zone and critically damped spring (no jitter). Switches speaker on diarization turns
  (pyannote, behind a flag). Fallbacks: centre crop when no face is found; blurred-background
  letterbox for wide shots and screen shares.
- Silence (>0.4 s) and filler ("um", "uh") removal as clean jump cuts. Captions re-time through
  the time map they already accept.
- Two-pass loudness normalisation to −14 LUFS, and an optional music bed from user-supplied
  royalty-free tracks.
- Laughter/applause detection and face count added to signals.

### M3 — Service + dashboard
- SQLAlchemy models (users, sources, jobs, clips, clip_renders, settings) with Alembic migrations.
  SQLite now, Postgres later via `DATABASE_URL`.
- Redis + RQ: one job per stage, each with status, logs and retries. Workers call the M1/M2
  functions unchanged.
- FastAPI: submit URLs or uploads with rights and clip settings, live progress over WebSocket,
  clip review (approve/reject, caption text edits, nudge start/end ±1 s and re-render, download).
- React 19 + Vite + Tailwind v4 dashboard. `docker compose up` for api, worker and redis.

### M4 — Scale features
*Status (2026-12-09): metadata generation is built (`pipeline/metadata.py`: per-platform post text,
hashtags from editable niche lists, campaign-required tags/mentions, disclosure), plus campaign
rules and an Approve gate (`campaigns.py`), and 2–3 hook variants per clip with per-hook renders.
Split-screen, zooms, bulk actions and roles are still to do.*
- Split-screen layout for two-person podcasts (speaker A top, speaker B bottom).
- Punch-in zooms on energy spikes.
- Metadata generation: per-platform caption, 3–5 hashtags, title, creator credit.
- Bulk actions: approve all above score X, re-render with another preset.
- Roles (admin, editor) and simple auth for the team.

### Campaign scout (built alongside M3)
- Daily `clipforge scout` reads the public campaign pages of Content Rewards and Vyro (robots.txt
  respected, no private APIs), models views per clip as log-normal from each campaign's own mean
  and top clip, and ranks campaigns by expected payout per clip, discounted for budget runway,
  stalled reviews and falling views. Reports go to `data/scout/`, the dashboard shows them, and
  `clipforge scout-schedule` runs it daily via launchd.
- M5's analytics pull should replace `scout_view_factor` with a measured ratio of our clips'
  views to each campaign's typical clip.

### M5 — Distribution + money
*Status (2026-12-09): the earnings ledger is built (`posts` table, `ledger.py`): posted links,
views (typed in, or read with yt-dlp from public posts), payouts, summaries by month/campaign/
platform, and a measured reach factor the scout uses instead of a guess. Publisher adapters,
the scheduler and the donation ledger are still to do.*
- `Publisher` interface with TikTok (Content Posting API), Instagram (Graph API Reels, business
  account) and YouTube Shorts (Data API) adapters. All three need app review, so the **manual
  export package** (video + caption + hashtags) is the default. Re-check each platform's current
  docs before implementing.
- Scheduler (per-account posting queue) and analytics pull (views, likes, shares) into a
  performance table that feeds back into rubric tuning.
- Ledger: revenue entries (campaign payout, platform payout, client retainer) per
  clip/account/month, a configurable donation %, and allocated vs. donated amounts with a
  donations log (recipient, date, amount, receipt link).

## Cost estimate (from today's OpenRouter list prices; `run.json` records actuals)

One hour of podcast is about 9k words, which gives about 15 windows of 5 minutes with 1 minute of
overlap. That comes to roughly 40k input and 9k output tokens per source hour:

| model (OpenRouter id)          | $/1M in / out | ≈ LLM cost per source hour |
|--------------------------------|---------------|----------------------------|
| anthropic/claude-sonnet-5.5    | 2.00 / 10.00  | ~$0.17 (default: quality)  |
| anthropic/claude-haiku-5.5     | 0.10 / 0.50   | ~$0.01 (budget)            |

Transcription and rendering run locally, so their only cost is machine time.

## Failure handling
- Bad or unavailable downloads: permanent errors (private, removed, unsupported, live) fail fast
  with a clear message. Network and 5xx errors retry with backoff.
- LLM: retries 408/429/5xx with `Retry-After`; falls back from JSON mode if the provider rejects
  it; one repair pass for invalid JSON; a failed window is logged and the others still count.
- Render: one bad clip doesn't fail the batch. Failures go into the run summary.
- Long videos: chunked transcription with per-chunk cache. Analysis runs on a low-res proxy.
- No faces found (M2): centre crop or letterbox fallback, recorded on the clip.
