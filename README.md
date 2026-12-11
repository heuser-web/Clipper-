# ClipForge

Long-form video (podcasts, streams, interviews) in, vertical captioned clips for TikTok,
Instagram Reels and YouTube Shorts out. People pick the sources and confirm the rights; ClipForge
finds the best moments, edits them, and leaves them **pending review**. Nothing posts on its own.

The full plan, architecture and milestones are in [docs/PLAN.md](docs/PLAN.md). The research
behind the clip picker, the edit and the posting coach is in [docs/RESEARCH.md](docs/RESEARCH.md).

## Start here

```bash
export PATH=/opt/homebrew/bin:$PATH   # Homebrew's ffmpeg-full
npm run dev                            # dashboard at http://127.0.0.1:5173
```

1. **Create**: paste a video link, choose your right to clip it, and pick the audience niche
   (or leave it on auto-detect). Press **Find the best clips**.
2. **Review**: best clips first. Each card shows the score, why it should work, the hook,
   search keywords and an originality checklist. Approve the ones you'd post.
3. **Coach**: approved clips are scheduled into the best upcoming slots per app, with the
   caption, title and hashtags one click away. Post, then paste the link under the clip's
   **Posted** tab and add views (and likes, shares, completion % if you have them).
4. As posts mature, the coach replaces the research defaults with your own results: best
   times, which hook and caption styles win, which hashtags help, and how much each quality
   dimension is worth when the clip picker ranks your next video.

**AI model:** put `OPENAI_API_KEY=sk-...` in `.env` and every clip pick and caption goes to OpenAI
(`gpt-4.1` by default; `CLIPFORGE_OPENAI_MODEL=gpt-4.1-mini` is cheaper, `gpt-5`/`gpt-5-mini` also work).
No key? The free model on this Mac (Ollama, `gemma4:26b-mlx`) is used automatically.

## Autopilot: one click to campaign clips

The **Autopilot** page ranks the scouted campaigns by how likely a clip is to pay (expected $ per
clip, discounted for thin data, a budget about to run out, or stalled approvals), finds fresh
long-form uploads from each campaign's own source, and queues them. Clips land in Review with
the campaign's hashtags, disclosure, length rules and post text applied.

- Sources come from the brief's links, or from a channel/video you add once per campaign (many
  campaigns share footage only after you join). It never clips the same video twice.
- It refreshes the campaign list first when it's over 20 hours old. An offline scout run no
  longer wipes the list (the last good report is kept).
- It does **not** log in or join campaigns for you: you join each one on its marketplace (once)
  and tick **Joined**. Clips for campaigns you haven't ticked are flagged in Review.
- Settings: `CLIPFORGE_AUTOPILOT_VIDEOS_PER_RUN` (3), `CLIPFORGE_AUTOPILOT_CLIPS_PER_VIDEO` (4).

## Shared vault: one library for you and your friends

Each person makes clips on their own computer with their own OpenAI key. Every finished clip then
uploads to one private **vault** on Render, where everyone can watch it, save it to their phone,
copy the caption and log where it was posted, so nobody posts the same clip twice.

- Set up once: put this repo on GitHub (private), create the vault from `render.yaml`
  (**New → Blueprint** on Render, about $9.50 a month), and invite your friends from the vault's
  Team page. Each person gets their own key. Full guide: [docs/VAULT.md](docs/VAULT.md).
- Then on each computer: dashboard → **Vault** → paste the vault's address and your key.
  Rejected clips stay on your computer; approved clips show as **Ready to post**; posts sync
  both ways, so the coach still learns.
- Try it on one machine first: `uv run clipforge vault serve` (vault at http://127.0.0.1:8100).

## Quality, niches and the posting coach

- **Niches** (`clipforge niches`): 13 audience playbooks (business, money, dating, comedy,
  gaming, sports, tech, health, stories, …). Each sets what the clip picker looks for, the
  length sweet spot, caption style, zoom strength, caption voice, starter hashtags and when
  that audience scrolls. Detected from the title and transcript unless you pick one.
- **Quality over quantity**: clips are scored on 7 dimensions weighted by what the feeds
  reward (first-3-second hook, payoff, zero-context clarity, shareability, emotion, surprise,
  rewatch value). Clips that fail clarity or payoff are dropped, and clips under the quality
  floor (55/100) are dropped once 3 better ones exist.
- **Original, not re-uploaded**: hook overlay, word-by-word captions with numbers and power
  words highlighted, face-tracked framing, punch-in zooms at sentence breaks and on the
  payoff, dead air cut. TikTok keeps unedited re-uploads off the For You feed; every clip
  card shows an originality checklist.
- **Posting coach**: a best-time heatmap per app (research prior, shifted by niche, then
  learned from your posts), a posting plan that puts your best clips in the best open slots
  (2 a day per app, 3 h apart, sooner beats slightly better), predicted views and expected
  campaign payout per post, insights with how sure they are, and a hashtag leaderboard.
- **Feedback loop**: after 8 posts with view counts, the rubric weights are re-fitted to
  what got *you* views (`data/coach/weights.json`) and the next video is ranked with them.

| Milestone | Scope | Status |
|---|---|---|
| **M1** | CLI: ingest → transcribe → highlights → centre-crop export with captions | built; render path waits on ffmpeg (see below) |
| **M2** | face-tracked reframe, silence/filler cuts, loudness, letterbox + gameplay layouts | built; waits on ffmpeg to run |
| **M3** | FastAPI + job queue + SQLite + React dashboard review flow | built before M2; not yet run on a real video |
| M4 | per-platform post text, hashtags, campaign rules, hook versions, punch-in zooms, niches **(built)**; split-screen, bulk actions, roles | partly built |
| M5 | earnings ledger, measured reach, posting coach + learned rubric **(built)**; publisher adapters, auto-posting, donation ledger | partly built |

---

## Campaign scout: what to clip today

Brands and creators pay clippers per 1,000 views on clipping marketplaces. `clipforge scout`
reads the live campaigns on [Content Rewards](https://contentrewards.com/c/discover/clipping)
(about 500 clipping campaigns) and [Vyro](https://vyro.com/campaigns). It estimates what one
clip would earn on each, and writes a ranked report.

```bash
uv run clipforge scout                      # ~2 min: reads ~70 public pages, 1.5 s apart
uv run clipforge scout-schedule --at 08:30  # every day at 08:30, with a Mac notification
uv run clipforge scout-schedule --remove    # stop the daily run
uv run clipforge scout --offline            # re-rank the last fetch after changing settings
```

Reports land in `data/scout/<date>/report.md` (plus `report.json`), and the newest is always
`data/scout/latest.md`. The dashboard's **Campaigns to clip for** tab shows the same list.
There, **Clip for this campaign** fills the Add-a-source form with `creator_campaign` rights,
with the campaign page as proof.

How a campaign is scored:

- **Expected $ per clip.** Views per clip are modelled as log-normal, fitted to the campaign's
  own numbers: its mean views per approved clip and its best clip. The model then applies the
  campaign's rate, its minimum payout (clips below it earn nothing) and its per-clip cap.
  Campaigns with few clips lean on the marketplace average.
- **P(paid)** is the chance a clip clears the minimum payout. **P(100k+)** is the chance it
  blows up.
- **Runway**: remaining budget ÷ recent daily spend. Clips earn for about a week after posting,
  so a campaign about to run dry ranks lower. Campaigns that approved no new clips in 7 days
  are marked down.
- Campaigns with fewer than 30 approved clips go in a separate **New or unproven** list.
  Campaigns that need original filming (UGC) or don't pay on your platforms are skipped.

These numbers come from other clippers' results, often established accounts. If yours are
newer, set `CLIPFORGE_SCOUT_VIEW_FACTOR=0.3` (or whatever matches your reach) and the
estimates scale down. Once you've logged views on 3+ campaign posts (Earnings tab), the scout
uses your **measured** reach instead (`CLIPFORGE_SCOUT_VIEW_FACTOR_AUTO=false` turns that off). Other settings: `CLIPFORGE_SCOUT_PLATFORMS`, `CLIPFORGE_SCOUT_LANGUAGES`
(briefs in other languages are flagged), `CLIPFORGE_SCOUT_DETAIL_LIMIT`.

The scout reads only public pages, identifies itself honestly, and follows each site's
robots.txt (both sites disallow `/api/`, which it never touches). Always read a campaign's
brief before posting: content rules, required hashtags and audience-country limits are
there, and not all of them reach the report.

---

## Getting paid: campaign rules, post text, hook versions, earnings

The goal is simple: more of your clips accepted by the campaign, and more views on each.

**1. Campaign rules follow the clip.** When a source's rights are `creator_campaign` with the
campaign page as proof (what **Clip for this campaign** sets up), ClipForge looks the campaign up
in the latest scout report and saves a snapshot of its brief to the source
(`data/sources/<id>/campaign.json`). Vyro publishes required hashtags, disclosure tags and
minimum length. Content Rewards only publishes the description, so `#tags`, `@mentions` and
"30–60 seconds" are parsed out of it. Fix or add rules on any clip under **Post text → Campaign
rules**; post text updates at once.

- The clip picker gets the brief (topic, product, people) and the campaign's length limits.
- **Approve** is blocked until the clip passes: rendered, right length, post text exists, and
  every platform's text has the required hashtags/@mentions and a paid-post disclosure. You can
  still **Approve anyway** if you've checked the brief yourself.

**2. Post text you can paste.** After render, each clip gets `post.json` with, per platform:
a caption (YouTube: title + description), hashtags, required @mentions, the creator credit, and
the disclosure first (`#ad`, or the campaign's own tag like `#HuluPartner`). Each clip card has
copy buttons. Without an API key a plain template is used.

- **Hashtags** are the campaign's required tags + 1–3 topic tags + one broad tag, capped per
  platform (5; 3 on YouTube). Reach on these platforms depends mostly on watch time, so a few
  accurate tags beat a long list. Topic tags come preferably from your lists on the
  **Hashtags** tab: refresh them weekly from what's trending in your niche (TikTok's Creative
  Center, each app's search). ClipForge doesn't scrape the platforms for trends.
- Paid campaign posts must be disclosed (FTC rules in the US). Also switch on each platform's
  paid-partnership / branded-content setting when you post.
- `uv run clipforge post-text <source_id>` prints it all in the terminal.

**3. Better edits keep people watching** (all in one ffmpeg pass per clip):

- **Auto layout** follows the speaker's face (OpenCV YuNet on the analysis proxy, dead-zone +
  spring smoothing, so no jitter). Run `make face-model` once (230 KB). With no steady face it
  shows the whole frame over a blurred fill (screen shares, wide shots).
- **Over gameplay** (`stacked`): clip on top, looping gameplay below, captions on the seam. Add
  gameplay under **Gameplay** in the sidebar (your own recordings: rights `owned`).
- **Pauses over 0.4 s and "um"/"uh" are cut**; captions are re-timed to match. A clip is never cut
  below its campaign's minimum length.
- Audio is normalised to −14 LUFS.

**4. Several hooks per clip.** The clip picker writes 2 alternative hook lines per clip. Swap
one in with **Use**, or **Render a version per hook** to get one MP4 each
(`clips/<id>/variants/`), and post different versions on different platforms or accounts.

**5. Earnings.** Under a clip's **Posted** tab, paste the link after posting. **↻ views**
reads the public view count (TikTok and YouTube; Instagram usually needs a login, so type it
in), and you type in payouts from the marketplace. The **Earnings** tab totals it by month,
campaign and platform, and compares your views with each campaign's typical clip. That ratio
feeds the scout's $/clip estimates. `uv run clipforge earnings` prints the same summary.

---

## M3 — dashboard

```bash
npm run dev      # or: make dev  ->  http://127.0.0.1:5173   (Ctrl-C stops API and web)
```

The first run installs the web packages. Add sources (URL or upload) with a rights basis, watch
jobs, then review clips: preview, scores, approve/reject, edit hook and caption words, nudge
start/end by 1 s, switch caption style, download the MP4. Any edit sends a clip back to review.

- **Jobs** run one at a time in a worker thread. To use Redis instead, set
  `CLIPFORGE_REDIS_URL=redis://localhost:6379/0` and run `uv run rq worker clipforge`.
- **Database** is SQLite at `data/clipforge.db` (`CLIPFORGE_DATABASE_URL` for Postgres, which also
  needs a driver such as `psycopg`).
- **No logins yet** (M4): the server listens on 127.0.0.1 only. Don't expose it to a network.
- **Not yet here:** docker-compose, Alembic migrations (new tables are created automatically;
  column changes aren't), bulk actions, roles, posting straight to the platforms.

---

## M1 — command-line pipeline

### Setup (macOS, Apple Silicon)

```bash
# 1. Homebrew, if you don't have it (asks for your password)
/bin/bash -c "$(curl -fsSL https://raw.githubusercontent.com/Homebrew/install/HEAD/install.sh)"

# 2. System tools
brew install ffmpeg             # libass (captions) + VideoToolbox (hardware H.264). Also `brew install uv` if missing
brew install deno               # optional: yt-dlp's preferred JS runtime for YouTube (Node also works)

# 3. Project
make setup                      # uv sync, creates .env, runs `clipforge doctor`
#    then put your key in .env:  OPENAI_API_KEY=sk-...
make face-model                 # optional: OpenCV face detector for face-tracked crops (230 KB)
make doctor                     # everything should say "ok"
```

If `make doctor` reports **libass missing**, your ffmpeg build can't burn in captions. Install a
fuller build (`brew install ffmpeg-full`) and point ClipForge at it in `.env`:
`CLIPFORGE_FFMPEG_BIN=/opt/homebrew/opt/ffmpeg-full/bin/ffmpeg` (and the same for `CLIPFORGE_FFPROBE_BIN`).

Linux / GPU server: `apt-get install ffmpeg`, then `uv sync --extra server` (faster-whisper on CUDA).
The transcription backend switches automatically (`CLIPFORGE_TRANSCRIBE_BACKEND=auto`).

### Run it

```bash
# One URL. --rights is required: owned | licensed | creator_campaign | permission_granted
uv run clipforge run "https://www.youtube.com/watch?v=..." \
    --rights creator_campaign --proof "https://campaign-page/..." --count 10

# Several sources: a text file with one URL per line, or local files
uv run clipforge run --urls-file batch.txt --rights permission_granted --note "email from host, 2026-12-01"
uv run clipforge run --file ~/Movies/ep42.mp4 --rights owned --creator "My Podcast"

# Options: --niche relationships|business|comedy|... (default auto), --scorer auto|llm|local|heuristic,
#          --min/--max (clip length, s), --preset bold-pop|podcast-pro|minimal|karaoke, --no-hook,
#          --model anthropic/claude-haiku-5.5, --whisper-model large-v3-turbo, --no-render

# Same thing through make
make run URL="https://www.youtube.com/watch?v=..." RIGHTS=creator_campaign PROOF="https://..."

# Offline demo on the Creative Commons fixture (no API key: --scorer heuristic)
make demo
```

Other commands:

```bash
uv run clipforge list                       # sources, clip counts, LLM spend
uv run clipforge status <source_id>         # per-stage status/timings + unit economics
uv run clipforge process <source_id>        # resume / re-run (finished stages are cached)
uv run clipforge render <source_id> --preset karaoke --force   # re-render with another caption style
```

### What you get

```
data/sources/<source_id>/
  source.json         title, creator, original URL, rights basis + proof
  transcript.json     word-level timestamps (cached; re-runs are free)
  signals.json        per-second loudness/energy, speech rate, scene cuts
  highlights.json     ranked picks with score breakdown, alternative hooks, rejected candidates and why
  campaign.json       snapshot of the campaign brief and rules (campaign sources only; editable)
  clips/<clip_id>/
    clip.mp4          1080x1920, 30 fps, H.264/AAC, burned-in animated captions + hook overlay,
                      pauses/fillers cut, face-tracked or letterboxed, loudness-normalised
    clip.srt          sidecar captions to upload to the platform
    cover.jpg         thumbnail (loudest moment in the first 60% of the clip)
    clip.json         status=pending_review, scores, reason, credit, layout + cut notes
    post.json         per-platform caption/title, hashtags, @mentions, disclosure, credit
    faces.json        cached face detections (face-tracked layouts)
    variants/         hook{n}.mp4: the same edit with each alternative hook
  run.json            stage timings, LLM tokens + $ cost, $/clip, processing s per source minute
  logs/pipeline.log
```

### How clips are chosen

1. The transcript is split into sentences and sent to the LLM in overlapping 5-minute windows
   with the rubric in [prompts/highlight_detection.system.md](prompts/highlight_detection.system.md).
   Edit that file to tune it.
2. The model picks **sentence ranges** (so no mid-sentence starts) and scores hook strength,
   standalone clarity, emotional intensity, controversy/surprise, payoff and shareability.
3. Lengths are repaired to 20–60 s by whole sentences, and boundaries snap to word edges.
4. The final score is 80% LLM and 20% audio/scene signals, minus a penalty for opening on
   "and/so/but". Overlaps are de-duplicated and the top N are kept.

### Cost and time

`run.json` records actual spend. At today's OpenRouter prices, highlight detection costs about
**$0.17 per source hour** on the default `anthropic/claude-sonnet-5.5`, or about **$0.01** with
`--model anthropic/claude-haiku-5.5`. Transcription and rendering run locally.

### Tests

```bash
make test        # unit + integration (no ffmpeg / network needed)
make test-slow   # real Whisper (tiny) on synthetic speech from macOS `say`
make fixture     # fetch the CC BY 3.0 test clip (needs ffmpeg); see tests/fixtures/ATTRIBUTION.md
make test-e2e    # full pipeline on that clip: ingest → Whisper → scenes → LLM (mocked) → render → verify
make lint
```

### Troubleshooting

| Symptom | Fix |
|---|---|
| `ffmpeg/ffprobe not found` | `brew install ffmpeg`, or set `CLIPFORGE_FFMPEG_BIN` / `CLIPFORGE_FFPROBE_BIN` |
| `no libass` | see Setup above (fuller ffmpeg build) |
| `rights_basis is required` | add `--rights …` (and ideally `--proof`); this is intentional |
| `No LLM API key` | set `OPENAI_API_KEY` in `.env` (or use the local picker) |
| `Sign in to confirm you're not a bot` | YouTube is rate-limiting this IP; wait, or use a file you have rights to |
| H.264 encoder errors | `CLIPFORGE_VIDEO_ENCODER=libx264` forces software encoding |
