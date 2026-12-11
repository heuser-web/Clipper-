import { useState } from "react";
import { type Clip, type Job, type Niche, type VaultState, clipUrl, get, post, variantUrl } from "./api";
import ClipCoach from "./ClipCoach";
import { IconAlert, IconCheck, IconDownload, IconX, IconZap } from "./icons";
import PostPanel from "./PostPanel";
import PostsPanel from "./PostsPanel";
import { Meter, ScoreRing } from "./ui";

type Word = { i: number; text: string };
type Props = { clip: Clip; presets: string[]; layouts: string[]; hasGameplay: boolean; niches: Niche[]; jobs: Job[]; onChanged: () => void };
type Tab = "why" | "coach" | "post" | "logged" | "edit";

const mmss = (s: number) => `${Math.floor(s / 60)}:${String(Math.floor(s % 60)).padStart(2, "0")}`;
const LAYOUT_LABEL: Record<string, string> = {
  auto: "Auto layout",
  face: "Follow face",
  center: "Centre crop",
  letterbox: "Whole frame",
  stacked: "Over gameplay",
};
// what the clip's shared-vault upload is doing (only shown when a vault is connected)
const VAULT_CHIP: Partial<Record<VaultState, [string, string]>> = {
  in_vault: ["in vault", "bg-sky-900/80 text-sky-100"],
  uploading: ["uploading", "animate-pulse bg-sky-500/90 text-zinc-950"],
  waiting: ["vault: queued", "bg-black/70 text-zinc-300 backdrop-blur"],
  error: ["vault problem", "bg-rose-900/85 text-rose-100"],
};
const RUBRIC: [string, string][] = [
  ["hook_strength", "Hook (first 3 s)"],
  ["payoff", "Payoff"],
  ["standalone_clarity", "Needs no context"],
  ["shareability", "Shareable"],
  ["emotional_intensity", "Emotion"],
  ["controversy_or_surprise", "Surprise / debate"],
  ["rewatch_value", "Rewatch value"],
];

export default function ClipCard({ clip, presets, layouts, hasGameplay, niches, jobs, onChanged }: Props) {
  const [tab, setTab] = useState<Tab>(clip.status === "approved" ? "coach" : "why");
  const [words, setWords] = useState<Word[]>([]);
  const [changed, setChanged] = useState<Record<number, string>>({});
  const [hook, setHook] = useState(clip.hook_line);
  const [error, setError] = useState("");
  const [canForce, setCanForce] = useState(false);

  const rendering = jobs.some(
    (j) => j.source_id === clip.source_id && j.clip_id === clip.clip_id && (j.status === "queued" || j.status === "running"),
  );
  const base = `/api/clips/${clip.source_id}/${clip.clip_id}`;
  const niche = niches.find((n) => n.id === clip.niche);

  async function run(action: () => Promise<unknown>) {
    setError("");
    setCanForce(false);
    try {
      await action();
      onChanged();
    } catch (e) {
      setError((e as Error).message);
    }
  }
  const rerender = (body: object) => run(() => post(`${base}/edit`, body));

  async function approve(force = false) {
    setError("");
    try {
      await post(`${base}/review`, { status: "approved", force });
      setCanForce(false);
      onChanged();
    } catch (e) {
      const msg = (e as Error).message;
      setError(msg);
      setCanForce(msg.startsWith("Can't approve yet"));
    }
  }

  async function openTab(t: Tab) {
    if (t === "edit" && tab !== "edit") {
      setHook(clip.hook_line);
      setChanged({});
      await run(async () => setWords(await get<Word[]>(`${base}/words`)));
    }
    setTab(t);
  }

  const otherHooks = clip.hook_variants.filter((h) => h.trim() !== clip.hook_line.trim());
  const dur = Math.round(clip.output_duration ?? clip.duration);
  const TABS: [Tab, string][] = [
    ["why", "Quality"],
    ["coach", "Coach"],
    ["post", clip.has_post_text ? "Post text" : "Post text ✱"],
    ["logged", clip.posts.count ? `Posted (${clip.posts.count})` : "Posted"],
    ["edit", "Edit"],
  ];

  return (
    <article className="card flex flex-col overflow-hidden" aria-label={clip.title}>
      <div className="relative bg-black">
        {clip.has_video ? (
          <video className="aspect-[9/16] w-full bg-black" controls preload="none" poster={clipUrl(clip, "cover")} src={clipUrl(clip, "video")} />
        ) : (
          <div className="flex aspect-[9/16] items-center justify-center text-sm text-zinc-500">Not rendered</div>
        )}
        <div className="pointer-events-none absolute top-2 left-2 flex flex-wrap gap-1">
          <span className="chip border-transparent bg-black/70 text-zinc-100 backdrop-blur">#{clip.rank}</span>
          <span className="chip tabular border-transparent bg-black/70 text-zinc-100 backdrop-blur">{dur}s</span>
          {clip.campaign && <span className="chip border-transparent bg-emerald-900/80 text-emerald-100">campaign</span>}
          {rendering && <span className="chip animate-pulse border-transparent bg-amber-500/90 text-zinc-950">rendering</span>}
          {clip.vault && VAULT_CHIP[clip.vault.state] && (
            <span className={`chip border-transparent ${VAULT_CHIP[clip.vault.state]![1]}`}>{VAULT_CHIP[clip.vault.state]![0]}</span>
          )}
        </div>
      </div>

      <div className="flex flex-1 flex-col gap-3 p-4">
        <div className="flex items-start gap-3">
          <div className="min-w-0 flex-1">
            <h3 className="leading-snug font-semibold">{clip.title}</h3>
            <p className="mt-0.5 truncate text-xs text-zinc-400" title={clip.source_title}>
              {clip.source_title} · at {mmss(clip.start)}
              {niche ? ` · ${niche.label}` : ""}
            </p>
          </div>
          <ScoreRing score={clip.score} label="Clip score" />
        </div>
        <p className="rounded-lg bg-raised px-3 py-2 text-sm">
          <span className="eyebrow mr-1.5">Hook</span>“{clip.hook_line}”
        </p>
        {clip.keywords.length > 0 && (
          <div className="flex flex-wrap gap-1" aria-label="Search keywords">
            {clip.keywords.map((k) => (
              <span key={k} className="chip">
                {k}
              </span>
            ))}
          </div>
        )}

        {clip.campaign && !clip.campaign.joined && (
          <p className="flex flex-wrap items-center gap-1.5 rounded-lg border border-amber-800/60 bg-amber-950/20 px-2 py-1.5 text-xs text-amber-100">
            Join “{clip.campaign.title}” before posting, or the views won't pay.
            {clip.campaign.url && (
              <a href={clip.campaign.url} target="_blank" rel="noreferrer" className="font-medium text-accent underline">
                Open campaign
              </a>
            )}
          </p>
        )}
        {clip.blocking.length > 0 && clip.status !== "approved" && (
          <ul className="space-y-1 rounded-lg border border-rose-900/60 bg-rose-950/20 p-2 text-xs text-rose-200" aria-label="Needs fixing before approval">
            {clip.blocking.map((b) => (
              <li key={b} className="flex gap-1.5">
                <IconX className="mt-0.5 size-3.5 shrink-0" />
                {b}
              </li>
            ))}
          </ul>
        )}

        <div className="flex gap-1 overflow-x-auto border-b border-line text-sm" role="tablist" aria-label="Clip details">
          {TABS.map(([t, label]) => (
            <button
              key={t}
              role="tab"
              aria-selected={tab === t}
              onClick={() => openTab(t)}
              className={`-mb-px shrink-0 border-b-2 px-2.5 py-1.5 font-medium transition-colors ${
                tab === t ? "border-accent text-zinc-50" : "border-transparent text-zinc-400 hover:text-zinc-200"
              }`}
            >
              {label}
            </button>
          ))}
        </div>

        <div className="min-h-[8rem]" role="tabpanel">
          {tab === "why" && (
            <div className="space-y-3 text-sm">
              <div className="space-y-1.5">
                {RUBRIC.filter(([k]) => k in clip.breakdown).map(([k, label]) => (
                  <Meter key={k} label={label} value={clip.breakdown[k]} />
                ))}
              </div>
              {clip.reason && <p className="text-zinc-300">{clip.reason}</p>}
              <p className="flex flex-wrap gap-1.5 text-xs">
                <span className={`chip ${clip.originality >= 5 ? "border-emerald-700/70 text-emerald-300" : "border-amber-700/70 text-amber-200"}`}>
                  <IconZap className="size-3" /> originality {clip.originality}/6
                </span>
                {clip.zooms > 0 && <span className="chip">{clip.zooms} punch-ins</span>}
                {clip.tightened_s > 0.3 && <span className="chip">−{clip.tightened_s.toFixed(1)} s dead air</span>}
                <span className="chip">{LAYOUT_LABEL[clip.layout] ?? clip.layout}</span>
                {clip.scorer === "heuristic" && <span className="chip border-amber-700/70 text-amber-200">offline pick</span>}
              </p>
              <p className="text-xs break-all text-zinc-500">{clip.credit}</p>
            </div>
          )}
          {tab === "coach" && <ClipCoach clip={clip} />}
          {tab === "post" && <PostPanel clip={clip} onChanged={onChanged} />}
          {tab === "logged" && <PostsPanel clip={clip} onChanged={onChanged} />}
          {tab === "edit" && (
            <div className="space-y-3 text-sm">
              <div className="grid grid-cols-4 gap-1 text-xs">
                <button className="btn px-1" disabled={rendering} onClick={() => rerender({ nudge_start: -1 })}>
                  Start −1s
                </button>
                <button className="btn px-1" disabled={rendering} onClick={() => rerender({ nudge_start: 1 })}>
                  Start +1s
                </button>
                <button className="btn px-1" disabled={rendering} onClick={() => rerender({ nudge_end: -1 })}>
                  End −1s
                </button>
                <button className="btn px-1" disabled={rendering} onClick={() => rerender({ nudge_end: 1 })}>
                  End +1s
                </button>
              </div>
              <div className="grid grid-cols-2 gap-2">
                <label className="text-xs text-zinc-400">
                  Caption style
                  <select className="field mt-1 py-1" value={clip.preset} disabled={rendering} onChange={(e) => rerender({ preset: e.target.value })}>
                    {presets.map((p) => (
                      <option key={p}>{p}</option>
                    ))}
                  </select>
                </label>
                <label className="text-xs text-zinc-400">
                  Layout
                  <select className="field mt-1 py-1" value={clip.requested_layout} disabled={rendering} onChange={(e) => rerender({ layout: e.target.value })}>
                    {layouts.map((l) => (
                      <option key={l} value={l} disabled={l === "stacked" && !hasGameplay}>
                        {LAYOUT_LABEL[l] ?? l}
                        {l === "auto" && clip.requested_layout === "auto" ? ` (${LAYOUT_LABEL[clip.layout] ?? clip.layout})` : ""}
                      </option>
                    ))}
                  </select>
                </label>
              </div>
              <label className="flex items-center gap-2 text-xs text-zinc-300">
                <input type="checkbox" className="size-4 accent-amber-400" checked={clip.tighten} disabled={rendering} onChange={(e) => rerender({ tighten: e.target.checked })} />
                Cut pauses and “um”s
              </label>
              {otherHooks.length > 0 && (
                <div className="space-y-1.5 rounded-lg border border-line p-2 text-xs">
                  <p className="text-zinc-400">Other hooks: post a different one on each platform</p>
                  {otherHooks.map((h) => (
                    <div key={h} className="flex items-center justify-between gap-2">
                      <span>“{h}”</span>
                      <button className="btn shrink-0 px-2 py-0.5 text-xs" disabled={rendering} onClick={() => rerender({ hook_line: h })}>
                        Use
                      </button>
                    </div>
                  ))}
                  <div className="flex flex-wrap items-center gap-1 pt-1">
                    <button className="btn px-2 py-1 text-xs" disabled={rendering || !clip.has_video} onClick={() => run(() => post(`${base}/variants`))}>
                      Render a version per hook
                    </button>
                    {clip.variants.map((v) => (
                      <a key={v.n} className="btn px-2 py-1 text-xs" href={variantUrl(clip, v.n, true)} title={v.hook}>
                        <IconDownload className="size-3.5" /> Hook {v.n}
                      </a>
                    ))}
                  </div>
                </div>
              )}
              <label className="block text-xs text-zinc-400">
                Hook text
                <input className="field mt-1" value={hook} maxLength={120} onChange={(e) => setHook(e.target.value)} />
              </label>
              <p className="text-xs text-zinc-400">Caption words (fix a misheard word; clear one to hide it)</p>
              <div className="flex max-h-40 flex-wrap gap-1 overflow-auto">
                {words.map((w) => {
                  const text = changed[w.i] ?? w.text;
                  return (
                    <input
                      key={w.i}
                      aria-label={`Caption word ${w.text}`}
                      className={`rounded border bg-raised px-1 text-xs ${w.i in changed ? "border-accent" : "border-line-strong"}`}
                      size={Math.max(2, text.length)}
                      value={text}
                      onChange={(e) => setChanged({ ...changed, [w.i]: e.target.value })}
                    />
                  );
                })}
              </div>
              <button className="btn w-full" disabled={rendering} onClick={() => rerender({ hook_line: hook, words: changed }).then(() => setTab("why"))}>
                Save and re-render
              </button>
            </div>
          )}
        </div>

        <div className="mt-auto space-y-2 border-t border-line pt-3">
          <div className="flex gap-2">
            <button className="btn-good flex-1" disabled={rendering || !clip.has_video || clip.status === "approved"} onClick={() => approve()}>
              <IconCheck className="size-4" /> {clip.status === "approved" ? "Approved" : "Approve"}
            </button>
            <button className="btn-bad flex-1" disabled={clip.status === "rejected"} onClick={() => run(() => post(`${base}/review`, { status: "rejected" }))}>
              <IconX className="size-4" /> Reject
            </button>
            {clip.has_video && (
              <a className="btn" href={clipUrl(clip, "video", true)} aria-label="Download MP4" title="Download MP4">
                <IconDownload className="size-4" />
              </a>
            )}
          </div>
          {error && (
            <p role="alert" className="flex gap-1.5 text-xs text-rose-300">
              <IconAlert className="mt-0.5 size-3.5 shrink-0" />
              {error}
            </p>
          )}
          {canForce && (
            <button className="btn w-full text-xs" onClick={() => approve(true)}>
              Approve anyway (I've checked the brief)
            </button>
          )}
          {clip.vault && clip.has_video && ["error", "deleted", "off"].includes(clip.vault.state) && (
            <div className="flex flex-wrap items-center justify-between gap-2 rounded-lg border border-line bg-raised px-2.5 py-1.5 text-xs text-zinc-300">
              <span className="min-w-0">
                {clip.vault.state === "error"
                  ? `Vault upload failed: ${clip.vault.error ?? "unknown error"}`
                  : clip.vault.state === "deleted"
                    ? "Deleted from the shared vault."
                    : "Not in the shared vault."}
              </span>
              <button className="btn px-2 py-1 text-xs" onClick={() => run(() => post(`/api/vault/clips/${clip.source_id}/${clip.clip_id}`))}>
                {clip.vault.state === "error" ? "Try again" : clip.vault.state === "deleted" ? "Put it back" : "Send to vault"}
              </button>
            </div>
          )}
        </div>
      </div>
    </article>
  );
}
