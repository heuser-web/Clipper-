import { useCallback, useEffect, useState } from "react";
import { AUDIENCE_TZS, type Clip, type Coach as C, type Config, PLATFORM_LABEL, fmtUsd, fmtViews, get, getAudienceTz, post, setAudienceTz, tzQuery } from "./api";
import { IconCalendar, IconChart, IconRefresh, IconSpark, IconTrend } from "./icons";
import { Confidence, CopyButton, Empty, PageHeader, Stat } from "./ui";

const DAYS = ["Mon", "Tue", "Wed", "Thu", "Fri", "Sat", "Sun"];
const hourLabel = (h: number) => (h === 0 ? "12a" : h < 12 ? `${h}a` : h === 12 ? "12p" : `${h - 12}p`);

export default function Coach({ clips, config, onReview, onChanged }: { clips: Clip[]; config: Config | null; onReview: () => void; onChanged: () => void }) {
  const [data, setData] = useState<C | null>(null);
  const [error, setError] = useState("");
  const [platform, setPlatform] = useState("tiktok");
  const [niche, setNiche] = useState("");
  const [tz, setTz] = useState(getAudienceTz());
  const [refreshing, setRefreshing] = useState<{ running: boolean; done: number; total: number } | null>(null);

  const load = useCallback(
    () => get<C>(`/api/coach?${[niche ? `niche=${niche}` : "", tzQuery(tz)].filter(Boolean).join("&")}`).then(setData, (e: Error) => setError(e.message)),
    [niche, tz],
  );
  useEffect(() => {
    load();
  }, [load, clips.length]);

  useEffect(() => {
    if (!refreshing?.running) return;
    const t = setInterval(async () => {
      const s = await get<{ running: boolean; done: number; total: number }>("/api/posts/refresh-all");
      setRefreshing(s);
      if (!s.running) {
        load();
        onChanged();
      }
    }, 2000);
    return () => clearInterval(t);
  }, [refreshing?.running, load, onChanged]);

  if (error) return <p role="alert" className="text-sm text-rose-300">{error}</p>;
  if (!data) return <p className="text-sm text-zinc-400">Loading the coach…</p>;

  const byDay = new Map<string, typeof data.plan>();
  for (const p of data.plan) {
    const d = new Date(p.at).toLocaleDateString(undefined, { weekday: "long", month: "short", day: "numeric" });
    byDay.set(d, [...(byDay.get(d) ?? []), p]);
  }
  const totalUsd = data.plan.reduce((s, p) => s + (p.payout?.usd ?? 0), 0);
  const totalViews = data.plan.reduce((s, p) => s + p.predicted_views, 0);
  const e = data.engagement;
  const heat = data.heatmaps[platform];
  const nicheLabel = config?.niches.find((n) => n.id === data.niche)?.label ?? "General";

  return (
    <>
      <PageHeader
        title="Posting coach"
        sub={
          <>
            When to post each approved clip, with which caption, and what's working. Slots are picked for viewers on {data.timezone} time and shown on your
            clock. Advice starts from published studies and switches to your own results as you log posts and views.
          </>
        }
      >
        <select
          aria-label="Audience time zone"
          className="field w-auto py-1.5"
          value={tz}
          onChange={(e) => {
            setAudienceTz(e.target.value);
            setTz(e.target.value);
          }}
        >
          {AUDIENCE_TZS.map(([id, label]) => (
            <option key={id} value={id}>
              Viewers: {label}
            </option>
          ))}
        </select>
        <button
          className="btn"
          disabled={refreshing?.running || data.data.posts === 0}
          onClick={async () => setRefreshing(await post("/api/posts/refresh-all"))}
          title="Re-read view counts for your TikTok and YouTube posts from the last 30 days"
        >
          <IconRefresh className={`size-4 ${refreshing?.running ? "animate-spin" : ""}`} />
          {refreshing?.running ? `Refreshing ${refreshing.done}/${refreshing.total}` : "Refresh view counts"}
        </button>
      </PageHeader>

      <div className="mb-6 grid grid-cols-2 gap-3 lg:grid-cols-4">
        <Stat label="Ready to post" value={String(data.data.approved)} hint={`${data.data.pending_review} waiting for review`} />
        <Stat label="Planned posts" value={String(data.plan.length)} hint="over the next days" />
        <Stat label="Predicted views" value={fmtViews(totalViews)} hint="median estimate, all planned posts" tone="accent" />
        <Stat
          label={totalUsd ? "Expected payout" : "Posts with views"}
          value={totalUsd ? fmtUsd(totalUsd) : `${data.data.with_views}/${data.data.posts}`}
          hint={totalUsd ? "campaign clips in the plan" : "log views to personalise"}
          tone={totalUsd ? "good" : undefined}
        />
      </div>

      <div className="grid grid-cols-1 gap-6 xl:grid-cols-[minmax(0,1fr)_24rem]">
        <section className="space-y-6">
          <div className="card p-5">
            <h2 className="mb-1 flex items-center gap-2 font-semibold">
              <IconCalendar className="size-4 text-accent" /> Posting plan
            </h2>
            <p className="mb-4 text-sm text-zinc-400">
              Best clip into the best open slot, at most {2} posts a day per app, 3+ hours apart. After posting, open the clip's <b>Posted</b> tab and paste the link.
            </p>
            {data.plan.length === 0 ? (
              <Empty title="Nothing to schedule yet">
                {data.data.pending_review > 0 ? (
                  <button className="btn-primary mt-3" onClick={onReview}>
                    Review {data.data.pending_review} clip{data.data.pending_review > 1 ? "s" : ""}
                  </button>
                ) : (
                  "Approve clips in Review and they'll be planned here."
                )}
              </Empty>
            ) : (
              <div className="space-y-5">
                {[...byDay.entries()].map(([day, items]) => (
                  <div key={day}>
                    <p className="eyebrow mb-2">{day}</p>
                    <ul className="space-y-2">
                      {items.map((p) => (
                        <li key={`${p.clip_id}-${p.platform}`} className="rounded-lg border border-line bg-raised/40 p-3">
                          <div className="flex flex-wrap items-center gap-x-3 gap-y-1">
                            <span className="tabular w-16 text-sm font-semibold text-accent">
                              {new Date(p.at).toLocaleTimeString(undefined, { hour: "numeric", minute: "2-digit" })}
                            </span>
                            <span className="chip">{PLATFORM_LABEL[p.platform]}</span>
                            <span className="min-w-0 flex-1 truncate text-sm font-medium" title={p.title}>
                              {p.title}
                            </span>
                            <span className="tabular text-xs text-zinc-400">
                              ~{fmtViews(p.predicted_views)} views{p.payout ? ` · ${fmtUsd(p.payout.usd)}` : ""}
                            </span>
                          </div>
                          <div className="mt-2 flex flex-wrap items-center gap-1.5 text-xs text-zinc-400">
                            {p.variant && <span className="chip">hook version {p.variant.replace("hook", "")}</span>}
                            <span>score {Math.round(p.score)}</span>
                            <span>· slot {p.lift >= 1 ? "+" : ""}{Math.round((p.lift - 1) * 100)}%</span>
                            <span className="ml-auto flex gap-1">
                              {p.title_text && <CopyButton text={p.title_text} label="Title" />}
                              {p.caption && <CopyButton text={p.caption} label={p.platform === "youtube" ? "Description" : "Caption"} />}
                              {p.hashtags.length > 0 && <CopyButton text={p.hashtags.join(" ")} label="Tags" />}
                            </span>
                          </div>
                        </li>
                      ))}
                    </ul>
                  </div>
                ))}
              </div>
            )}
          </div>

          <div className="card p-5">
            <div className="mb-3 flex flex-wrap items-center justify-between gap-2">
              <h2 className="flex items-center gap-2 font-semibold">
                <IconChart className="size-4 text-accent" /> Best times to post
              </h2>
              <div className="flex flex-wrap gap-2">
                <div className="seg" role="tablist" aria-label="Platform">
                  {Object.keys(data.heatmaps).map((p) => (
                    <button key={p} role="tab" aria-selected={platform === p} onClick={() => setPlatform(p)}>
                      {PLATFORM_LABEL[p]}
                    </button>
                  ))}
                </div>
                <select aria-label="Audience niche" className="field w-auto py-1" value={niche} onChange={(e) => setNiche(e.target.value)}>
                  <option value="">{data.niche ? `Your niche: ${nicheLabel}` : "General audience"}</option>
                  {config?.niches.map((n) => (
                    <option key={n.id} value={n.id}>
                      {n.label}
                    </option>
                  ))}
                </select>
              </div>
            </div>
            {heat && <Heatmap matrix={heat.matrix} />}
            <p className="mt-2 text-xs text-zinc-400">
              Brighter = posts published then tend to get more views. Based on {heat?.confidence}
              {heat && heat.posts > 0 ? ` (${heat.posts} of your posts)` : ""}. Studies disagree on exact hours, so treat this as a starting point and let your data take over.
            </p>
          </div>
        </section>

        <aside className="space-y-4">
          <div className="card p-4">
            <h2 className="mb-2 flex items-center gap-2 font-semibold">
              <IconTrend className="size-4 text-accent" /> What's working for you
            </h2>
            {data.insights.length === 0 ? (
              <p className="text-sm text-zinc-400">
                Log at least 6 posts with view counts (3+ days old) and the coach will compare clip lengths, hook types, captions, hashtags and posting times. You have{" "}
                {data.data.mature} so far.
              </p>
            ) : (
              <ul className="space-y-2.5">
                {data.insights.map((i) => (
                  <li key={`${i.group}-${i.level}`} className="text-sm">
                    <p className={i.lift >= 1 ? "text-zinc-100" : "text-zinc-300"}>{i.text}</p>
                    <Confidence level={i.confidence} />
                  </li>
                ))}
              </ul>
            )}
          </div>

          <div className="card p-4">
            <h2 className="mb-2 flex items-center gap-2 font-semibold">
              <IconSpark className="size-4 text-accent" /> Clip picker learning
            </h2>
            {data.learning.active ? (
              <>
                <p className="mb-2 text-sm text-zinc-300">Weights learned from {data.learning.posts} of your posts. New videos are ranked with these:</p>
                <WeightBars weights={data.learning.weights} />
              </>
            ) : (
              <p className="text-sm text-zinc-400">
                {data.learning.posts}/{data.learning.needed} posts with views. At {data.learning.needed}, the clip picker starts weighting hooks, payoffs and shareability by what
                actually got you views.
              </p>
            )}
          </div>

          <div className="card p-4">
            <h2 className="mb-2 font-semibold">Hashtags</h2>
            {data.hashtags.length === 0 ? (
              <p className="text-sm text-zinc-400">No tag has been used on 2+ posts with views yet. 3–5 accurate tags per post; they label the clip more than they reach people.</p>
            ) : (
              <ul className="space-y-1 text-sm">
                {data.hashtags.slice(0, 12).map((t) => (
                  <li key={t.tag} className="flex items-center justify-between">
                    <span className={t.verdict === "keep" ? "text-emerald-300" : t.verdict === "drop" ? "text-rose-300" : "text-zinc-300"}>{t.tag}</span>
                    <span className="tabular text-xs text-zinc-400">
                      {t.lift.toFixed(2)}x · {t.n} posts
                    </span>
                  </li>
                ))}
              </ul>
            )}
          </div>

          <div className="card p-4 text-sm">
            <h2 className="mb-2 font-semibold">Engagement</h2>
            {e.posts_with_engagement === 0 ? (
              <p className="text-zinc-400">
                Add likes, shares, saves and completion % from each app's analytics under a clip's <b>Posted</b> tab. Completion (how many watch to the end) is the signal the
                feeds weigh most.
              </p>
            ) : (
              <dl className="grid grid-cols-2 gap-2">
                <Kv k="Completion" v={e.completion_pct == null ? "–" : `${e.completion_pct}%`} />
                <Kv k="Avg watch" v={e.avg_watch_s == null ? "–" : `${e.avg_watch_s}s`} />
                <Kv k="Shares / 1k views" v={e.share_rate == null ? "–" : (e.share_rate * 1000).toFixed(1)} />
                <Kv k="Saves / 1k views" v={e.save_rate == null ? "–" : (e.save_rate * 1000).toFixed(1)} />
              </dl>
            )}
          </div>

          <div className="card p-4 text-sm">
            <h2 className="mb-2 font-semibold">Cadence</h2>
            <p className="tabular mb-2 text-zinc-300">
              Last 4 weeks:{" "}
              {Object.entries(data.cadence.per_week)
                .map(([p, n]) => `${PLATFORM_LABEL[p]} ${n}/wk`)
                .join(" · ")}
            </p>
            <p className="text-zinc-400">{data.cadence.advice}</p>
          </div>

          <p className="px-1 text-xs text-zinc-500">
            Timing priors from{" "}
            {data.sources.map((s, i) => (
              <span key={s.name}>
                {i > 0 && ", "}
                <a href={s.url} target="_blank" rel="noreferrer" className="underline" title={s.detail}>
                  {s.name}
                </a>
              </span>
            ))}
            . Predicted views use your typical post (or a new-account default of a few hundred views) scaled by clip score and slot.
          </p>
        </aside>
      </div>
    </>
  );
}

function Kv({ k, v }: { k: string; v: string }) {
  return (
    <div>
      <dt className="text-xs text-zinc-400">{k}</dt>
      <dd className="tabular font-semibold">{v}</dd>
    </div>
  );
}

function WeightBars({ weights }: { weights: Record<string, number> }) {
  const max = Math.max(...Object.values(weights));
  return (
    <ul className="space-y-1">
      {Object.entries(weights)
        .sort((a, b) => b[1] - a[1])
        .map(([k, w]) => (
          <li key={k} className="grid grid-cols-[8rem_1fr_2.5rem] items-center gap-2 text-xs">
            <span className="truncate text-zinc-400">{k.replaceAll("_", " ")}</span>
            <span className="h-1.5 rounded-full bg-zinc-800">
              <span className="block h-full rounded-full bg-accent" style={{ width: `${(w / max) * 100}%` }} />
            </span>
            <span className="tabular text-right">{Math.round(w * 100)}%</span>
          </li>
        ))}
    </ul>
  );
}

function Heatmap({ matrix }: { matrix: number[][] }) {
  const flat = matrix.flat();
  const lo = Math.min(...flat);
  const hi = Math.max(...flat);
  const best = new Set(
    flat
      .map((v, i) => [v, i] as const)
      .sort((a, b) => b[0] - a[0])
      .slice(0, 5)
      .map(([, i]) => i),
  );
  return (
    <div className="overflow-x-auto">
      <table className="w-full border-separate border-spacing-[2px] text-[10px]" aria-label="Relative views by weekday and hour">
        <thead>
          <tr>
            <th />
            {Array.from({ length: 24 }, (_, h) => (
              <th key={h} className="font-normal text-zinc-500">
                {h % 3 === 0 ? hourLabel(h) : ""}
              </th>
            ))}
          </tr>
        </thead>
        <tbody>
          {matrix.map((row, d) => (
            <tr key={DAYS[d]}>
              <th className="pr-1 text-left font-normal text-zinc-400">{DAYS[d]}</th>
              {row.map((v, h) => {
                const t = hi > lo ? (v - lo) / (hi - lo) : 0;
                const isBest = best.has(d * 24 + h);
                return (
                  <td
                    key={h}
                    title={`${DAYS[d]} ${hourLabel(h)}: ${v.toFixed(2)}x the average slot`}
                    className={`h-5 min-w-4 rounded-[3px] ${isBest ? "ring-1 ring-white/80" : ""}`}
                    style={{ background: `rgba(251, 191, 36, ${0.06 + 0.9 * t * t})` }}
                  />
                );
              })}
            </tr>
          ))}
        </tbody>
      </table>
    </div>
  );
}
