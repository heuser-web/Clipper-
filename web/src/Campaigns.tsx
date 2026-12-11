import { useCallback, useEffect, useState } from "react";
import { type ScoutCampaign, type ScoutState, get, post } from "./api";
import { PageHeader } from "./ui";

const money = (v: number | null) =>
  v == null ? "?" : v >= 1000 ? `$${(v / 1000).toFixed(v >= 10_000 ? 0 : 1)}k` : `$${v >= 10 ? v.toFixed(0) : v.toFixed(2)}`;
const views = (v: number) => (v >= 1e6 ? `${(v / 1e6).toFixed(1)}M` : v >= 1e3 ? `${(v / 1e3).toFixed(v >= 1e4 ? 0 : 1)}k` : `${Math.round(v)}`);
const pct = (p: number) => `${(p * 100).toFixed(p < 0.1 ? 1 : 0)}%`;
const runway = (d: number | null) => (d == null ? "–" : d >= 90 ? "90+ d" : `${d.toFixed(0)} d`);

function ago(iso: string) {
  const h = (Date.now() - new Date(iso).getTime()) / 3.6e6;
  return h < 1 ? "under an hour ago" : h < 48 ? `${Math.round(h)} h ago` : `${Math.round(h / 24)} days ago`;
}

export default function Campaigns({ onUse }: { onUse: (c: ScoutCampaign) => void }) {
  const [state, setState] = useState<ScoutState | null>(null);
  const [error, setError] = useState("");
  const [open, setOpen] = useState<string | null>(null);

  const load = useCallback(async () => {
    try {
      setState(await get<ScoutState>("/api/scout"));
    } catch (e) {
      setError((e as Error).message);
    }
  }, []);

  useEffect(() => {
    load();
    const t = setInterval(load, state?.running ? 3000 : 30000);
    return () => clearInterval(t);
  }, [load, state?.running]);

  async function refresh() {
    setError("");
    try {
      await post("/api/scout/run");
      await load();
    } catch (e) {
      setError((e as Error).message);
    }
  }

  const r = state?.report;
  return (
    <section className="space-y-4">
      <PageHeader
        title="Campaigns to clip for"
        sub="Brands and creators pay per 1,000 views. Ranked by what one clip is expected to earn, judged from each campaign's existing clips and adjusted to your measured reach."
      />
      <div className="flex flex-wrap items-center justify-between gap-2">
        <p className="text-sm text-zinc-400">
          {r ? (
            <>
              Updated {ago(r.generated_at)} from{" "}
              {Object.entries(r.marketplaces).map(([k, v]) => `${k} (${v})`).join(", ")}.{" "}
              {state?.schedule ? `Runs daily at ${state.schedule}.` : "Not scheduled: run `uv run clipforge scout-schedule`."}
            </>
          ) : (
            "No scout report yet."
          )}
        </p>
        <button className="btn" onClick={refresh} disabled={state?.running}>
          {state?.running ? "Scouting… (about 2 min)" : "Refresh now"}
        </button>
      </div>
      {(error || state?.error) && <p role="alert" className="text-sm text-red-400">{error || state?.error}</p>}
      {r?.errors.length ? (
        <p className="text-sm text-accent">Some pages failed this run: {r.errors.slice(0, 3).join(" · ")}</p>
      ) : null}

      {r && (
        <>
          <Table title="Best bets" items={r.ranked} open={open} setOpen={setOpen} onUse={onUse} />
          {r.unproven.length > 0 && (
            <Table
              title="New or unproven (estimates lean on the marketplace average)"
              items={r.unproven}
              open={open}
              setOpen={setOpen}
              onUse={onUse}
            />
          )}
          <p className="text-xs text-zinc-500">
            Expected $/clip is what one clip earns on average, judged from this campaign's existing clips. Those come from other
            clippers, often established accounts, so a new account will usually do worse. Read each brief before posting.
          </p>
        </>
      )}
    </section>
  );
}

function Table({
  title,
  items,
  open,
  setOpen,
  onUse,
}: {
  title: string;
  items: ScoutCampaign[];
  open: string | null;
  setOpen: (k: string | null) => void;
  onUse: (c: ScoutCampaign) => void;
}) {
  return (
    <div>
      <h3 className="mb-2 text-sm font-semibold text-zinc-300">{title}</h3>
      <div className="card overflow-x-auto">
        <table className="w-full text-left text-sm">
          <thead className="bg-raised text-xs text-zinc-400">
            <tr>
              <th className="px-3 py-2">#</th>
              <th className="px-3 py-2">Campaign</th>
              <th className="px-3 py-2 text-right">$/1k</th>
              <th className="px-3 py-2 text-right">Exp. $/clip</th>
              <th className="px-3 py-2 text-right">Typical clip</th>
              <th className="px-3 py-2 text-right">P(paid)</th>
              <th className="px-3 py-2 text-right">P(100k+)</th>
              <th className="px-3 py-2 text-right">Budget left</th>
              <th className="px-3 py-2 text-right">Runway</th>
            </tr>
          </thead>
          <tbody>
            {items.map((c) => {
              const key = `${c.marketplace}:${c.id}`;
              const expanded = open === key;
              return (
                <Row key={key} c={c} expanded={expanded} onToggle={() => setOpen(expanded ? null : key)} onUse={onUse} />
              );
            })}
          </tbody>
        </table>
      </div>
    </div>
  );
}

function Row({ c, expanded, onToggle, onUse }: { c: ScoutCampaign; expanded: boolean; onToggle: () => void; onUse: (c: ScoutCampaign) => void }) {
  return (
    <>
      <tr className="border-t border-line hover:bg-raised/60">
        <td className="px-3 py-2 text-zinc-500">{c.rank}</td>
        <td className="px-3 py-2">
          <button className="text-left hover:text-accent" onClick={onToggle} aria-expanded={expanded}>
            {c.is_new && <span className="mr-1 rounded bg-emerald-900 px-1 text-xs text-emerald-200">new</span>}
            {c.title}
          </button>
          <div className="text-xs text-zinc-500">
            {c.brand} · {c.marketplace}
            {c.flags.length > 0 && <span className="text-accent"> · {c.flags.join(" · ")}</span>}
          </div>
        </td>
        <td className="px-3 py-2 text-right">
          ${c.cpm_min != null && c.cpm_min < c.cpm ? `${c.cpm_min}–${c.cpm}` : c.cpm}
        </td>
        <td className="px-3 py-2 text-right font-semibold text-accent">{money(c.ev)}</td>
        <td className="px-3 py-2 text-right">{views(c.median_views)}</td>
        <td className="px-3 py-2 text-right">{pct(c.p_paid)}</td>
        <td className="px-3 py-2 text-right">{pct(c.p_100k)}</td>
        <td className="px-3 py-2 text-right">{money(c.budget_remaining)}</td>
        <td className="px-3 py-2 text-right">{runway(c.runway_days)}</td>
      </tr>
      {expanded && (
        <tr className="bg-zinc-900/40">
          <td />
          <td colSpan={8} className="space-y-2 px-3 py-3 text-sm text-zinc-300">
            <p>
              {c.creators ?? "?"} clippers · {c.approved_clips ?? "?"} approved clips · pays from {views(c.threshold_views)} views
              {c.max_payout ? ` · cap ${money(c.max_payout)}/clip` : ""} · posts to {c.platforms.join(", ")}
            </p>
            {c.notes.length > 0 && <ul className="list-disc pl-5 text-zinc-400">{c.notes.map((n) => <li key={n}>{n}</li>)}</ul>}
            {c.top_clips.length > 0 && (
              <p>
                What's working:{" "}
                {c.top_clips.map((t) => (
                  <a key={t.url} href={t.url} target="_blank" rel="noreferrer" className="mr-3 text-accent underline">
                    {views(t.views)} {t.platform ?? ""}
                  </a>
                ))}
              </p>
            )}
            {c.source_links.length > 0 && (
              <p className="break-all">
                Source content:{" "}
                {c.source_links.map((u) => (
                  <a key={u} href={u} target="_blank" rel="noreferrer" className="mr-3 text-zinc-200 underline">
                    {u.replace(/^https?:\/\/(www\.)?/, "").slice(0, 48)}
                  </a>
                ))}
              </p>
            )}
            <div className="flex gap-2">
              <a href={c.url} target="_blank" rel="noreferrer" className="btn">
                Open brief{c.requires_application ? " (apply first)" : ""}
              </a>
              <button className="btn-primary" onClick={() => onUse(c)}>
                Clip for this campaign
              </button>
            </div>
          </td>
        </tr>
      )}
    </>
  );
}
