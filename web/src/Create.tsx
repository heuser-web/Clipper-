import { type FormEvent, useEffect, useRef, useState } from "react";
import { type Config, type Job, type Prefill, post, upload } from "./api";
import Gameplay from "./Gameplay";
import { IconCheck, IconChevron, IconLink, IconSpark, IconUpload } from "./icons";
import Jobs from "./Jobs";
import { PageHeader } from "./ui";

const RIGHTS_HELP: Record<string, string> = {
  owned: "You made it",
  licensed: "You have a licence",
  creator_campaign: "A paid clipping campaign (link the campaign page)",
  permission_granted: "The creator said yes (link or note the permission)",
};

export default function Create({
  config,
  prefill,
  jobs,
  onSubmitted,
  onConfigChanged,
  onReview,
}: {
  config: Config;
  prefill: Prefill | null;
  jobs: Job[];
  onSubmitted: () => void;
  onConfigChanged: () => void;
  onReview: () => void;
}) {
  const [urls, setUrls] = useState("");
  const [file, setFile] = useState<File | null>(null);
  const [rights, setRights] = useState("");
  const [proof, setProof] = useState("");
  const [creator, setCreator] = useState("");
  const [niche, setNiche] = useState("auto");
  const [count, setCount] = useState(6);
  const [minS, setMinS] = useState(config.defaults.min_s);
  const [maxS, setMaxS] = useState(config.defaults.max_s);
  const [preset, setPreset] = useState(config.presets[0]);
  const [scorer, setScorer] = useState<string>(config.picker_default);
  const [layout, setLayout] = useState("auto");
  const [gameplayId, setGameplayId] = useState("");
  const [tighten, setTighten] = useState(true);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState("");
  const [sent, setSent] = useState("");
  const urlsRef = useRef<HTMLTextAreaElement>(null);

  // "Clip for this campaign": the campaign page is the proof of permission.
  useEffect(() => {
    if (!prefill) return;
    setRights(prefill.rights);
    setProof(prefill.proof);
    if (prefill.urls?.length) setUrls(prefill.urls.join("\n"));
    urlsRef.current?.focus();
  }, [prefill]);

  function pickNiche(id: string) {
    setNiche(id);
    const n = config.niches.find((x) => x.id === id);
    if (n) {
      setMinS(Math.max(10, n.ideal_s[0] - 5));
      setMaxS(Math.min(90, n.ideal_s[1] + 5));
      if (config.presets.includes(n.preset)) setPreset(n.preset);
    } else {
      setMinS(config.defaults.min_s);
      setMaxS(config.defaults.max_s);
    }
  }

  const list = urls.split("\n").map((u) => u.trim()).filter(Boolean);
  const ready = rights && (file || list.length > 0);
  const chosen = config.niches.find((n) => n.id === niche);

  async function submit(e: FormEvent<HTMLFormElement>) {
    e.preventDefault();
    const form = e.currentTarget;
    setBusy(true);
    setError("");
    setSent("");
    const options = {
      rights, proof: proof || null, creator: creator || null, count, min_s: minS, max_s: maxS, preset, scorer,
      layout, tighten, gameplay_id: layout === "stacked" && gameplayId ? gameplayId : null, niche,
    };
    try {
      if (file) {
        const data = new FormData();
        data.append("file", file);
        data.append("options", JSON.stringify(options));
        await upload("/api/sources/upload", data);
      }
      if (list.length) await post("/api/sources", { ...options, urls: list });
      const n = list.length + (file ? 1 : 0);
      setSent(`Started ${n} video${n > 1 ? "s" : ""}. Clips land in Review when they're ready.`);
      setUrls("");
      setFile(null);
      form.reset();
      onSubmitted();
    } catch (err) {
      setError((err as Error).message);
    } finally {
      setBusy(false);
    }
  }

  return (
    <>
      <PageHeader
        title="Create clips"
        sub="Paste a long video. ClipForge finds the moments your niche stops scrolling for, edits them for the For You feed, and writes the post text. Weak moments are dropped, not padded."
      />
      <div className="grid grid-cols-1 gap-6 xl:grid-cols-[minmax(0,1fr)_22rem]">
        <form onSubmit={submit} className="card min-w-0 space-y-6 p-5">
          <section className="space-y-3">
            <h2 className="flex items-center gap-2 font-semibold">
              <span className="flex size-6 items-center justify-center rounded-full bg-raised text-xs text-accent ring-1 ring-line-strong">1</span>
              Source video
            </h2>
            <div>
              <label htmlFor="urls" className="label">
                Video links, one per line (YouTube, Twitch, Kick, Rumble, X…)
              </label>
              <div className="relative">
                <IconLink className="pointer-events-none absolute top-2.5 left-3 size-4 text-zinc-500" />
                <textarea
                  id="urls"
                  ref={urlsRef}
                  className="field pl-9"
                  rows={2}
                  value={urls}
                  onChange={(e) => setUrls(e.target.value)}
                  placeholder="https://www.youtube.com/watch?v=…"
                />
              </div>
            </div>
            <label className="flex cursor-pointer items-center gap-3 rounded-lg border border-dashed border-line-strong px-3 py-2.5 text-sm text-zinc-300 hover:border-zinc-500">
              <IconUpload className="size-4 text-zinc-400" />
              <span className="truncate">{file ? file.name : "…or upload a video file"}</span>
              <input type="file" accept="video/*,.mkv" className="sr-only" onChange={(e) => setFile(e.target.files?.[0] ?? null)} />
            </label>
            <div className="grid gap-3 sm:grid-cols-2">
              <div>
                <label htmlFor="rights" className="label">
                  Your right to clip it <span className="text-rose-300">*</span>
                </label>
                <select id="rights" className="field" value={rights} onChange={(e) => setRights(e.target.value)} required>
                  <option value="">Choose…</option>
                  {config.rights.map((r) => (
                    <option key={r} value={r}>
                      {r.replaceAll("_", " ")}: {RIGHTS_HELP[r] ?? ""}
                    </option>
                  ))}
                </select>
              </div>
              <div>
                <label htmlFor="proof" className="label">
                  Proof link or note
                </label>
                <input id="proof" className="field" value={proof} onChange={(e) => setProof(e.target.value)} placeholder="Campaign page, licence, email…" />
              </div>
            </div>
          </section>

          <section className="space-y-3">
            <h2 className="flex items-center gap-2 font-semibold">
              <span className="flex size-6 items-center justify-center rounded-full bg-raised text-xs text-accent ring-1 ring-line-strong">2</span>
              Who is it for?
            </h2>
            <p className="-mt-1 text-sm text-zinc-400">
              The niche sets what the AI looks for, the clip length, caption style, zoom strength and the posting times the coach suggests.
            </p>
            <div className="grid grid-cols-2 gap-2 sm:grid-cols-3 lg:grid-cols-4" role="radiogroup" aria-label="Niche">
              <NicheButton on={niche === "auto"} onClick={() => pickNiche("auto")} title="Auto-detect" sub="From the title and transcript" />
              {config.niches.map((n) => (
                <NicheButton key={n.id} on={niche === n.id} onClick={() => pickNiche(n.id)} title={n.label} sub={`${n.ideal_s[0]}–${n.ideal_s[1]} s sweet spot`} />
              ))}
            </div>
            {chosen && (
              <p className="rounded-lg bg-raised px-3 py-2 text-sm text-zinc-300">
                <IconSpark className="mr-1.5 inline size-4 text-accent" />
                {chosen.hook_playbook}
              </p>
            )}
          </section>

          <section className="space-y-3">
            <h2 className="flex items-center gap-2 font-semibold">
              <span className="flex size-6 items-center justify-center rounded-full bg-raised text-xs text-accent ring-1 ring-line-strong">3</span>
              Edit
            </h2>
            <div className="grid gap-3 sm:grid-cols-4">
              <div>
                <label htmlFor="count" className="label">
                  Clips (at most)
                </label>
                <input id="count" type="number" className="field tabular" min={1} max={50} value={count} onChange={(e) => setCount(+e.target.value)} />
              </div>
              <div>
                <label htmlFor="mins" className="label">
                  Min length (s)
                </label>
                <input id="mins" type="number" className="field tabular" min={5} value={minS} onChange={(e) => setMinS(+e.target.value)} />
              </div>
              <div>
                <label htmlFor="maxs" className="label">
                  Max length (s)
                </label>
                <input id="maxs" type="number" className="field tabular" max={200} value={maxS} onChange={(e) => setMaxS(+e.target.value)} />
              </div>
              <div>
                <label htmlFor="preset" className="label">
                  Caption style
                </label>
                <select id="preset" className="field" value={preset} onChange={(e) => setPreset(e.target.value)}>
                  {config.presets.map((p) => (
                    <option key={p}>{p}</option>
                  ))}
                </select>
              </div>
            </div>
            <details className="group rounded-lg border border-line">
              <summary className="flex items-center justify-between px-3 py-2 text-sm text-zinc-300">
                More options
                <IconChevron className="size-4 transition-transform group-open:rotate-180" />
              </summary>
              <div className="grid gap-3 border-t border-line p-3 sm:grid-cols-3">
                <div>
                  <label htmlFor="scorer" className="label">
                    Clip picker
                  </label>
                  <select id="scorer" className="field" value={scorer} onChange={(e) => setScorer(e.target.value)}>
                    <option value="llm" disabled={!config.has_llm_key}>
                      Cloud AI{config.has_llm_key ? "" : " (no valid key)"}
                    </option>
                    <option value="local" disabled={!config.local_llm.ready}>
                      Local AI, free{config.local_llm.ready ? "" : " (Ollama not ready)"}
                    </option>
                    <option value="heuristic">Offline (audio signals only)</option>
                  </select>
                </div>
                <div>
                  <label htmlFor="layout" className="label">
                    Layout
                  </label>
                  <select id="layout" className="field" value={layout} onChange={(e) => setLayout(e.target.value)}>
                    <option value="auto">Auto (follow the face)</option>
                    <option value="face">Follow face</option>
                    <option value="center">Centre crop</option>
                    <option value="letterbox">Whole frame</option>
                    <option value="stacked" disabled={config.gameplay.length === 0}>
                      Over gameplay{config.gameplay.length === 0 ? " (add some first)" : ""}
                    </option>
                  </select>
                </div>
                {layout === "stacked" ? (
                  <div>
                    <label htmlFor="gp" className="label">
                      Gameplay
                    </label>
                    <select id="gp" className="field" value={gameplayId} onChange={(e) => setGameplayId(e.target.value)}>
                      <option value="">Mix (one per clip)</option>
                      {config.gameplay.map((g) => (
                        <option key={g.id} value={g.id}>
                          {g.title}
                        </option>
                      ))}
                    </select>
                  </div>
                ) : (
                  <label className="flex items-center gap-2 self-end pb-2 text-sm text-zinc-300">
                    <input type="checkbox" className="size-4 accent-amber-400" checked={tighten} onChange={(e) => setTighten(e.target.checked)} />
                    Cut pauses and “um”s
                  </label>
                )}
                <div className="sm:col-span-3">
                  <label htmlFor="creator" className="label">
                    Creator credit (blank = channel name)
                  </label>
                  <input id="creator" className="field" value={creator} onChange={(e) => setCreator(e.target.value)} />
                </div>
              </div>
            </details>
          </section>

          {error && (
            <p role="alert" className="text-sm text-rose-300">
              {error}
            </p>
          )}
          {sent && (
            <p role="status" className="flex items-center gap-2 text-sm text-emerald-300">
              <IconCheck className="size-4" /> {sent}
            </p>
          )}
          <button className="btn-primary w-full py-3 text-base" disabled={!ready || busy}>
            {busy ? "Starting…" : "Find the best clips"}
          </button>
          {!rights && (file || list.length > 0) && <p className="-mt-3 text-center text-xs text-zinc-400">Choose your right to clip it first.</p>}
        </form>

        <aside className="space-y-4">
          <Jobs jobs={jobs} onChanged={onSubmitted} onReview={onReview} />
          <WhatYouGet />
          <Gameplay config={config} onChanged={onConfigChanged} />
        </aside>
      </div>
    </>
  );
}

function NicheButton({ on, onClick, title, sub }: { on: boolean; onClick: () => void; title: string; sub: string }) {
  return (
    <button
      type="button"
      role="radio"
      aria-checked={on}
      onClick={onClick}
      className={`rounded-lg border px-3 py-2 text-left transition-colors ${
        on ? "border-accent bg-amber-950/20 ring-1 ring-accent/40" : "border-line bg-raised/40 hover:border-zinc-500"
      }`}
    >
      <span className="block text-sm font-medium text-zinc-100">{title}</span>
      <span className="block text-xs text-zinc-400">{sub}</span>
    </button>
  );
}

function WhatYouGet() {
  const items = [
    ["Hook-first picks", "Each clip opens on a line that stands alone and ends on the payoff. Clips that fail clarity or payoff are dropped."],
    ["Edited to hold attention", "Face-tracked 9:16, punch-in zooms at sentence breaks, pauses and “um”s cut, coloured power words."],
    ["2 extra hooks per clip", "Post different hooks on different platforms. The coach learns which style wins."],
    ["Post text + timing", "Captions, search keywords, a few accurate hashtags, and the best time to post on each app."],
  ];
  return (
    <div className="card p-4">
      <p className="eyebrow mb-3">What you get</p>
      <ul className="space-y-3">
        {items.map(([t, d]) => (
          <li key={t} className="flex gap-2.5 text-sm">
            <IconCheck className="mt-0.5 size-4 shrink-0 text-emerald-400" />
            <span>
              <span className="font-medium text-zinc-100">{t}.</span> <span className="text-zinc-400">{d}</span>
            </span>
          </li>
        ))}
      </ul>
    </div>
  );
}
