# What the research says, and where it lives in the code

Researched 2026-12-10. Most public data on short-form performance comes from social-media tool
vendors (Buffer, Sprout Social, Metricool, Hootsuite) analysing their customers' posts. None of
it is peer-reviewed, the studies disagree on details, and the platforms don't publish their
ranking weights. ClipForge therefore treats this research as a **prior**: a starting point that
the coach replaces with your own results as you log posts (`src/clipforge/coach.py`).

## 1. What the feeds reward → how clips are picked

| Finding | Evidence | In the code |
|---|---|---|
| Viewers decide in the first 1–3 seconds; the 3-second hold is the first gate | Retention benchmarks put a "strong" 3-second hold at roughly 60–70% (vendor data, varies widely) | `hook_strength` has the largest rubric weight (0.24); the hook overlay sits on screen for the first 3 s |
| Completion / watch time is the strongest ranking signal on TikTok | Consistent across Hootsuite, Buffer, Sprout and SocialPilot algorithm guides; TikTok doesn't publish weights | `payoff` (0.18) rewards ending on the point; quality gate drops clips with payoff < 4 |
| For You viewers have never seen the show | Platform design | `standalone_clarity` (0.16); quality gate drops clips < 4 |
| Shares and saves outweigh likes; rewatches count | Same algorithm guides; ordering disputed | `shareability` (0.14), `rewatch_value` (0.08), clean-ending instruction in the prompt |
| Comments are driven by debate and surprise | Metricool 2026 (2.3M TikTok posts): questions +26% comments | `controversy_or_surprise` (0.10), one-question captions |
| Shorter clips finish more often, but absolute watch time also matters | Completion falls with length in every source; ideal ranges quoted from 15–45 s to 35–55 s depending on content | Per-niche "sweet spot" (`niches.py`), e.g. comedy 15–35 s, stories 40–75 s |

Weights: `pipeline/scoring.py::RESEARCH_WEIGHTS`. Once you have 8+ posts with view counts, the
coach re-weights them by how each dimension correlates with *your* views
(`coach.learn_weights` → `data/coach/weights.json` → used by the next highlight run).

**Ranking bug fixed on the way.** The local model sometimes leaves out `overall_score`. It used
to default to 0, so those clips were ranked on audio energy alone (scores around 15/100). The
ranking now uses the average of the model's overall score and the weighted rubric, or the rubric
alone when the overall score is missing (`scoring.llm_component`).

## 2. Originality: why "quantity" clippers get throttled

- **TikTok**: content that "includes unoriginal or reused material without anything new" isn't
  eligible for the For You feed. It stays on your profile but isn't recommended. Watermarks and
  unedited re-uploads are the classic triggers.
- **YouTube**: renamed its repetitious-content policy to "inauthentic content" (July 2025) and
  judges reuse across the whole channel for monetisation.
- **Instagram**: reported (April 2026) to stop recommending accounts whose output is mostly
  reposted material.

What counts as "something new" in practice: your own hook text, edited captions, reframing,
cuts, zooms, narration. ClipForge does all of these on every clip, and the clip card shows an
**originality checklist** (`coach.originality`): hook overlay, animated captions, punch-in
zooms, dead air cut, reframing for vertical, and your own caption text.

## 3. The edit → what holds attention

| Technique | Evidence | In the code |
|---|---|---|
| Burned-in captions (most feed viewing starts muted) | Widely reported; specific "+40%" figures are uncited marketing | Word-by-word captions on every clip |
| Highlight only key words, not everything | Creator editing guides | Numbers, money and power words take the preset's emphasis colour (`captions/ass.py::is_emphasis`) |
| Pattern interrupts / punch-in zooms every few seconds; one before ~7 s | Editing guides (CapCut, Opus, Pixflow); no rigorous study | `render.plan_zooms`: alternate wide/tight at sentence breaks (hold 2.5–7 s), punch in on the payoff; strength per niche (1.06× gaming … 1.18× comedy) |
| Cut dead air | Universal editing advice | Pauses > 0.4 s and "um/uh" removed |

## 4. Posting times → the coach's prior

| Study | Sample | Best slots |
|---|---|---|
| Buffer (TikTok) | 7.1M posts | Sun 9 am, Mon 1 pm, Sun 1 pm; Saturday strongest day (5 pm) |
| Sprout Social (TikTok) | ~2B engagements | Tue–Thu 2–6 pm; avoid weekends |
| Virlo (TikTok) | 1.29M US videos | 4 pm ET (+14%); Sunday (+11%); worst 8 am |
| Metricool (TikTok) | 2.3M posts, 92k accounts | ~8 pm most days; Sunday 8 pm peak |
| Hootsuite 2025 (TikTok) | – | Thursday morning, Saturday midday |
| Buffer (Instagram) | 9.6M posts | Thu 9 am, Wed 12 pm, Wed 6 pm; Reels: evenings from 6 pm |
| Sprout Social (Reels) | – | Mon 2–4 pm, Tue 1–7 pm, Wed 12–9 pm, Thu 12–2 pm |
| Buffer (Shorts) | 52M cross-platform posts | Friday 4 pm |
| Shorts guides | – | Tue–Thu 2–6 pm; weekdays 7–9 pm |

The studies conflict (Sprout says avoid weekends; Buffer finds Saturday strongest), so the prior
is a blend: an audience-activity curve times a bump for each study's top slots, weighted by
sample size, plus niche shifts (gaming → weekend nights; business → weekday mornings and noon;
fitness → early morning and after work; self-improvement → early morning and Sunday evening).
Niche timing evidence is thin and conflicting (Sotrender, Kapwing, Adobe Express, Brandwatch),
so niche bumps are deliberately smaller than the platform bumps.

**Your data takes over** via empirical-Bayes shrinkage: each weekday × 3-hour block moves toward
your average residual log-views there with weight n / (n + 3). Three posts in a block move it
halfway; twenty make it mostly yours.

## 5. Frequency

Buffer (11.4M TikTok posts): compared with one post a week, 2–5 posts/week gave ~17% more views
per post, 6–10 gave ~29%, 11+ gave ~34%. The median post stayed near 500 views at every
frequency: the gain comes from more shots at the heavy tail. The coach defaults to 2 posts per
app per day, 3+ hours apart (`CLIPFORGE_COACH_POSTS_PER_DAY`, `CLIPFORGE_COACH_MIN_GAP_H`), and
uses ~500 views as a new account's typical TikTok post until you log your own.

## 6. Captions, keywords, hashtags

- **Search**: TikTok indexes captions, on-screen text and the spoken words. Put the words people
  would search for in the first caption line and the on-screen hook. The clip picker now returns
  `keywords` per clip, and the caption writer uses them.
- **One call to action**: questions lift comments (+26%, Metricool); several CTAs dilute each other.
- **Hashtags are labels, not reach**: Instagram has hard-capped posts at 5 hashtags since December
  2025; TikTok reportedly 5 (unconfirmed). Adam Mosseri: hashtags help discovery but "won't
  necessarily increase your content's visibility". Metricool found posts with hashtags got fewer
  views (correlational). ClipForge uses campaign-required tags + 1–3 topic tags + 1 broad tag,
  capped at 5 (3 on YouTube), and the coach tracks per-tag lift on your posts so you can drop
  tags that don't help.

## 7. What makes money on clipping campaigns

- Pay is per 1,000 verified views, commonly $1–5 CPM, often capped per clip (e.g. at 100k views).
- Most clips get a few hundred to a few thousand views; a handful carry the month. Views per clip
  are heavy-tailed, so ClipForge models them as log-normal (`scout/scoring.py`,
  `coach.expected_payout`) and ranks by expected payout, not by typical views.
- That's why **quality beats quantity** here: one clip in the tail beats twenty at the median,
  and platforms are actively suppressing unedited volume. ClipForge drops weak moments
  (quality gate + floor), makes every clip demonstrably original, and spreads hook versions over
  platforms so you learn which style reaches the tail.

## Sources

- Buffer: [TikTok times](https://buffer.com/resources/best-time-to-post-on-tiktok/), [Instagram times](https://buffer.com/resources/when-is-the-best-time-to-post-on-instagram/), [all platforms](https://buffer.com/resources/best-time-to-post-social-media/), [TikTok frequency](https://buffer.com/resources/how-often-should-you-post-on-tiktok/), [TikTok algorithm](https://buffer.com/library/tiktok-algorithm/)
- [Sprout Social: best times on TikTok](https://sproutsocial.com/insights/best-time-to-post-on-tiktok/)
- [Virlo: 1.29M TikTok videos](https://virlo.ai/data/best-time-to-post-on-tiktok)
- [Metricool: TikTok study / trends](https://metricool.com/tiktok-trends/), [short video report 2026](https://metricool.com/short-video-report-2026)
- [Search Engine Journal on Buffer's frequency study](https://www.searchenginejournal.com/study-shows-2-5-weekly-tiktoks-deliver-biggest-view-increase/558641/)
- [Hootsuite: TikTok algorithm](https://blog.hootsuite.com/tiktok-algorithm/), [TikTok SEO](https://blog.hootsuite.com/tiktok-seo/)
- [Later: Instagram's 5-hashtag limit](https://later.com/blog/ultimate-guide-to-using-instagram-hashtags/)
- Unoriginal content: [overview of TikTok/YouTube/Instagram rules](https://shapelessai.com/notes/unoriginal-content-rules-youtube-tiktok-instagram), [policy change log](https://contentiq.media/rules/changes)
- Niche timing: [Kapwing](https://www.kapwing.com/resources/best-time-to-post-on-tiktok/), [Brandwatch](https://www.brandwatch.com/blog/best-time-to-post-on-tiktok/), [Backstage on Adobe Express](https://www.backstage.com/magazine/article/best-times-to-post-on-tiktok-79466/)
- Clipping economics: [StoryCut](https://www.storycut.com/blog/how-to-make-money-clipping), [Socialync](https://www.socialync.io/blog/clipping-campaigns-pay-per-view-2026)
- Editing: [CapCut on pattern interrupts](https://www.capcut.com/create/pattern-interrupt-technique-short-form-video), [Opus on auto-zoom](https://www.opus.pro/blog/best-auto-zoom-in-tools)
