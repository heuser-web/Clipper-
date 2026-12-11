import { type FormEvent, useCallback, useEffect, useState } from "react";
import { type AutoCampaign, type Autopilot as A, type Job, fmtUsd, get, post } from "./api";
import { IconCheck, IconLink, IconX, IconZap } from "./icons";
import Jobs from "./Jobs";
import { Banner, Empty, PageHeader } from "./ui";

export default function Autopilot({ jobs, onChanged, onReview }: { jobs: Job[]; onChanged: () => void; onReview: () => void }) {
  const [data, setData] = useState<A | null>(null);
  const [error, setError] = useState("");
  const [videos, setVideos] = useState(3);

  const load = useCallback(() => get<A>("/api/autopilot").then(setData, (e: Error) => setError(e.message)), []);
  useEffect(() => {
    load();
  }, [load]);
  useEffect(() => {
    if (!data?.running) return;
    const t = setInterval(() => {
      load();
      onChanged();
    }, 2500);
    return () => clearInterval(t);
  }, [data?.running, load, onChanged]);
  useEffect(() => {
    if (data) setVideos(data.settings.videos);
  }, [data?.settings.videos]); // eslint-disable-line react-hooks/exhaustive-deps

  async function act(fn: () => Promise<A | unknown>) {
    setError("");
    try {
      const r = await fn();
      if (r && typeof r === "object" && "campaigns" in r) setData(r as A);
      else await load();
    } catch (e) {
      setError((e as Error).message);
    }
  }

  const run = () => act(async () => post("/api/autopilot/run", { videos }));
  const autoJobs = new Set(data?.last_run?.queued.map((q) => q.job_id));
  const runJobs = jobs.filter((j) => autoJobs.has(j.id));
  const withSource = data?.campaigns.filter((c) => c.links.length > 0).length ?? 0;

  return (
    <>
      <PageHeader
        title="Autopilot"
        sub="One click: picks the campaigns most likely to pay, finds fresh long videos from each campaign's own source, and turns them into finished clips with the campaign's hashtags, disclosure and post text. You review and post."
      />

      <div className="card mb-6 flex flex-wrap items-center gap-4 p-5">
        <div className="min-w-0 flex-1">
          <p className="font-semibold">Make campaign clips now</p>
          <p className="text-sm text-zinc-400">
            {withSource} of the top {data?.campaigns.length ?? 0} campaigns have a source it can use.
            {data?.report_at && ` Campaign list from ${new Date(data.report_at).toLocaleString()}; it refreshes itself when older than a day.`}
          </p>
        </div>
        <label className="text-sm text-zinc-300">
          Videos
          <select className="field ml-2 w-auto py-1.5" value={videos} onChange={(e) => setVideos(+e.target.value)} aria-label="Source videos to process">
            {[1, 2, 3, 4, 5, 6, 8, 10].map((n) => (
              <option key={n} value={n}>
                {n}
              </option>
            ))}
          </select>
        </label>
        <button className="btn-primary px-6 py-3 text-base" onClick={run} disabled={!data || data.running}>
          <IconZap className="size-5" />
          {data?.running ? data.step ?? "Working…" : "Run autopilot"}
        </button>
      </div>

      <div className="mb-6 space-y-2 empty:hidden">
        {(error || data?.error) && <Banner tone="amber">{error || data?.error}</Banner>}
      </div>

      {data?.last_run && data.last_run.queued.length > 0 && (
        <div className="mb-6 grid grid-cols-1 gap-4 lg:grid-cols-[minmax(0,1fr)_22rem]">
          <div className="card p-5">
            <p className="eyebrow mb-2">Last run · {new Date(data.last_run.at).toLocaleString()}</p>
            <ul className="space-y-2 text-sm">
              {data.last_run.queued.map((q) => (
                <li key={q.job_id} className="flex flex-wrap items-baseline gap-x-2">
                  <span className="font-medium">{q.campaign}</span>
                  <a href={q.url} target="_blank" rel="noreferrer" className="truncate text-zinc-400 underline">
                    {q.title || q.url}
                  </a>
                </li>
              ))}
            </ul>
            <button className="btn mt-4" onClick={onReview}>
              Open Review
            </button>
          </div>
          {runJobs.length > 0 && <Jobs jobs={runJobs} onChanged={onChanged} onReview={onReview} />}
        </div>
      )}

      <div className="card p-5">
        <h2 className="mb-1 font-semibold">Campaigns, most likely to pay first</h2>
        <p className="mb-4 text-sm text-zinc-400">
          Ranked by expected $ per clip, discounted when the data is thin, the budget is running out or approvals have stalled. Many campaigns share their footage only
          after you join: paste the channel or video the brief says to clip, once, and Autopilot uses its newest uploads from then on.
        </p>
        {!data ? (
          <p className="text-sm text-zinc-400">Loading…</p>
        ) : data.campaigns.length === 0 ? (
          <Empty title="No campaigns yet">Open Campaigns and press Refresh, or just run Autopilot: it fetches the list first.</Empty>
        ) : (
          <ul className="divide-y divide-line">
            {data.campaigns.map((c, i) => (
              <Row key={c.url} c={c} rank={i + 1} act={act} />
            ))}
          </ul>
        )}
      </div>

      <p className="mt-4 px-1 text-xs text-zinc-500">
        Autopilot never logs in or joins anything for you. To get paid you must be a member of each campaign on its marketplace: open it, join (one click on most), then
        tick “Joined”. Clips from campaigns you haven't ticked are marked in Review so you don't post work that can't be paid.
      </p>
    </>
  );
}

function Row({ c, rank, act }: { c: AutoCampaign; rank: number; act: (fn: () => Promise<unknown>) => Promise<void> }) {
  const [link, setLink] = useState("");
  const ref = { campaign_url: c.url };
  function add(e: FormEvent) {
    e.preventDefault();
    act(() => post("/api/autopilot/source", { ...ref, link })).then(() => setLink(""));
  }
  return (
    <li className="py-3">
      <div className="flex flex-wrap items-start gap-3">
        <span className="tabular w-6 pt-0.5 text-sm text-zinc-500">{rank}</span>
        <div className="min-w-0 flex-1">
          <a href={c.url} target="_blank" rel="noreferrer" className="font-medium hover:text-accent">
            {c.title}
          </a>
          <p className="text-xs text-zinc-400">
            {c.brand ? `${c.brand} · ` : ""}
            {c.marketplace} · ${c.cpm}/1k views · {Math.round(c.p_paid * 100)}% chance a clip gets paid · {c.evidence} data
            {c.runway_days != null ? ` · ${c.runway_days >= 90 ? "90+" : `~${Math.round(c.runway_days)}`} days of budget` : ""}
          </p>
        </div>
        <span className="tabular text-right text-sm">
          <span className="font-semibold text-accent">{fmtUsd(c.ev)}</span>
          <span className="block text-xs text-zinc-400">expected / clip</span>
        </span>
        <div className="flex items-center gap-1.5">
          <label className={`chip cursor-pointer ${c.joined ? "border-emerald-700/70 text-emerald-300" : ""}`}>
            <input
              type="checkbox"
              className="size-3.5 accent-emerald-400"
              checked={c.joined}
              onChange={(e) => act(() => post("/api/autopilot/joined", { ...ref, value: e.target.checked }))}
            />
            Joined
          </label>
          <button className="btn px-2 py-1 text-xs" title="Never use this campaign" onClick={() => act(() => post("/api/autopilot/skip", { ...ref, value: true }))}>
            <IconX className="size-3.5" /> Skip
          </button>
        </div>
      </div>
      <div className="mt-2 ml-9 flex flex-wrap items-center gap-1.5 text-xs">
        {c.links.length > 0 ? (
          c.links.map((l) => (
            <span key={l} className="chip border-emerald-800/60">
              <IconCheck className="size-3 text-emerald-400" />
              <a href={l} target="_blank" rel="noreferrer" className="max-w-56 truncate">
                {l.replace(/^https?:\/\/(www\.)?/, "")}
              </a>
              {c.saved_links.includes(l) && (
                <button aria-label="Remove source" onClick={() => act(() => post("/api/autopilot/source", { ...ref, link: l, value: false }))}>
                  <IconX className="size-3 text-zinc-500 hover:text-rose-300" />
                </button>
              )}
            </span>
          ))
        ) : (
          <span className="text-amber-200">No source yet</span>
        )}
        <form onSubmit={add} className="flex min-w-64 flex-1 items-center gap-1">
          <IconLink className="size-3.5 text-zinc-500" />
          <input
            className="field py-1 text-xs"
            value={link}
            onChange={(e) => setLink(e.target.value)}
            placeholder="Add the official source: YouTube/Twitch/Kick channel or video from the brief"
            aria-label={`Source link for ${c.title}`}
          />
          <button className="btn px-2 py-1 text-xs" disabled={!link.trim()}>
            Add
          </button>
        </form>
      </div>
    </li>
  );
}
