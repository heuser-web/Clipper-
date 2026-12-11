import { useCallback, useEffect, useState } from "react";
import { type Clip, type Config, type Job, type Prefill, type ScoutCampaign, get } from "./api";
import Autopilot from "./Autopilot";
import Campaigns from "./Campaigns";
import Coach from "./Coach";
import Create from "./Create";
import Earnings from "./Earnings";
import Hashtags from "./Hashtags";
import { IconChart, IconCompass, IconFilm, IconHash, IconScissors, IconTarget, IconVault, IconZap } from "./icons";
import Review from "./Review";
import { Banner } from "./ui";
import Vault from "./Vault";

type View = "autopilot" | "create" | "review" | "coach" | "vault" | "campaigns" | "analytics" | "hashtags";
const NAV: { id: View; label: string; Icon: (p: { className?: string }) => React.ReactNode; hint: string }[] = [
  { id: "autopilot", label: "Autopilot", Icon: IconZap, hint: "One click: campaign clips, ready to review" },
  { id: "create", label: "Create", Icon: IconScissors, hint: "Turn a long video into clips" },
  { id: "review", label: "Review", Icon: IconFilm, hint: "Approve, fix or reject clips" },
  { id: "coach", label: "Coach", Icon: IconCompass, hint: "When and how to post" },
  { id: "vault", label: "Vault", Icon: IconVault, hint: "Clips shared with your team" },
  { id: "campaigns", label: "Campaigns", Icon: IconTarget, hint: "Paid campaigns to clip for" },
  { id: "analytics", label: "Analytics", Icon: IconChart, hint: "Views and earnings" },
  { id: "hashtags", label: "Niches & tags", Icon: IconHash, hint: "Hashtag lists per niche" },
];
const LEGACY: Record<string, View> = { clips: "review", earnings: "analytics" };
// hosts yt-dlp can usually download from; other campaign links (Drive folders, Discord) stay in the brief
const VIDEO_HOST = /^https?:\/\/([a-z0-9-]+\.)*(youtube\.com|youtu\.be|twitch\.tv|kick\.com|vimeo\.com|rumble\.com|x\.com|twitter\.com|tiktok\.com|instagram\.com)\//i;

function viewFromHash(): View {
  const h = location.hash.slice(1);
  if (LEGACY[h]) return LEGACY[h];
  return NAV.some((n) => n.id === h) ? (h as View) : "autopilot";
}

const PICKER_LABEL = { llm: "Cloud AI picker", local: "Local AI picker (free)", heuristic: "Offline picker" } as const;

export default function App() {
  const [config, setConfig] = useState<Config | null>(null);
  const [jobs, setJobs] = useState<Job[]>([]);
  const [clips, setClips] = useState<Clip[]>([]);
  const [offline, setOffline] = useState(false);
  const [view, setViewState] = useState<View>(viewFromHash);
  const [prefill, setPrefill] = useState<Prefill | null>(null);

  const setView = (v: View) => {
    setViewState(v);
    history.replaceState(null, "", `#${v}`);
    document.getElementById("main")?.focus();
  };
  useEffect(() => {
    const on = () => setViewState(viewFromHash());
    window.addEventListener("hashchange", on);
    return () => window.removeEventListener("hashchange", on);
  }, []);

  const clipForCampaign = (c: ScoutCampaign) => {
    setPrefill({ rights: "creator_campaign", proof: c.url, urls: c.source_links.filter((u) => VIDEO_HOST.test(u)), nonce: Date.now() });
    setView("create");
  };
  const reloadConfig = useCallback(() => get<Config>("/api/config").then(setConfig, () => {}), []);

  const refresh = useCallback(async () => {
    try {
      const [j, c] = await Promise.all([get<Job[]>("/api/jobs"), get<Clip[]>("/api/clips")]);
      setJobs(j);
      setClips(c);
      setOffline(false);
    } catch {
      setOffline(true);
    }
  }, []);

  useEffect(() => {
    reloadConfig();
  }, [reloadConfig]);

  const active = jobs.filter((j) => j.status === "queued" || j.status === "running");
  useEffect(() => {
    refresh();
    const t = setInterval(refresh, active.length ? 2000 : 8000);
    return () => clearInterval(t);
  }, [refresh, active.length]);

  const pending = clips.filter((c) => c.status === "pending_review").length;
  const approvedUnposted = clips.filter((c) => c.status === "approved" && c.posts.count === 0).length;
  const vaultProblems = clips.filter((c) => c.vault?.state === "error").length;

  return (
    <div className="min-h-dvh lg:grid lg:grid-cols-[15rem_1fr]">
      <aside className="border-b border-line bg-surface/60 lg:sticky lg:top-0 lg:flex lg:h-dvh lg:flex-col lg:border-r lg:border-b-0">
        <div className="flex items-center justify-between px-4 py-3 lg:px-5 lg:py-5">
          <a href="#create" className="text-lg font-bold tracking-tight" onClick={() => setView("create")}>
            Clip<span className="text-accent">Forge</span>
          </a>
          {active.length > 0 && (
            <span className="chip border-amber-700/60 text-amber-200 lg:hidden">
              <span className="size-1.5 animate-pulse rounded-full bg-amber-300" /> {active.length} processing
            </span>
          )}
        </div>
        <nav aria-label="Main" className="flex gap-1 overflow-x-auto px-2 pb-2 lg:flex-col lg:px-3 lg:pb-0">
          {NAV.map(({ id, label, Icon, hint }) => {
            const badge = id === "review" ? pending : id === "coach" ? approvedUnposted : id === "vault" ? vaultProblems : 0;
            const on = view === id;
            return (
              <a
                key={id}
                href={`#${id}`}
                onClick={(e) => {
                  e.preventDefault();
                  setView(id);
                }}
                aria-current={on ? "page" : undefined}
                title={hint}
                className={`flex shrink-0 items-center gap-2.5 rounded-lg px-3 py-2 text-sm font-medium transition-colors ${
                  on ? "bg-raised text-zinc-50 ring-1 ring-line-strong" : "text-zinc-400 hover:bg-raised/60 hover:text-zinc-100"
                }`}
              >
                <Icon className={`size-4 ${on ? "text-accent" : ""}`} />
                {label}
                {badge > 0 && <span className="tabular ml-auto rounded-full bg-accent px-1.5 text-xs font-bold text-accent-ink">{badge}</span>}
              </a>
            );
          })}
        </nav>
        <div className="mt-auto hidden space-y-2 p-4 text-xs text-zinc-400 lg:block">
          {active.length > 0 && (
            <a href="#create" onClick={() => setView("create")} className="flex items-center gap-2 rounded-lg border border-amber-800/50 bg-amber-950/20 px-3 py-2 text-amber-100">
              <span className="size-2 animate-pulse rounded-full bg-amber-300" />
              {active.length} video{active.length > 1 ? "s" : ""} processing
            </a>
          )}
          {config && (
            <p className="flex items-center gap-2">
              <span className={`size-2 rounded-full ${config.picker_default === "heuristic" ? "bg-rose-400" : "bg-emerald-400"}`} />
              {PICKER_LABEL[config.picker_default]}
            </p>
          )}
          <p>Nothing posts without your approval.</p>
        </div>
      </aside>

      <main id="main" tabIndex={-1} className="min-w-0 px-4 py-6 outline-none sm:px-6 lg:px-8 lg:py-8">
        <div className="mx-auto max-w-7xl">
          <div className="mb-4 space-y-2 empty:hidden">
            {offline && <Banner tone="red">Can't reach the ClipForge server. Is `npm run dev` still running?</Banner>}
            {config?.problems.map((p) => (
              <Banner key={p} tone="amber">
                {p}
              </Banner>
            ))}
          </div>
          {view === "autopilot" && <Autopilot jobs={jobs} onChanged={refresh} onReview={() => setView("review")} />}
          {view === "create" && config && (
            <Create config={config} prefill={prefill} jobs={jobs} onSubmitted={refresh} onConfigChanged={reloadConfig} onReview={() => setView("review")} />
          )}
          {view === "review" && <Review clips={clips} config={config} jobs={jobs} onChanged={refresh} onCreate={() => setView("create")} />}
          {view === "coach" && <Coach clips={clips} config={config} onReview={() => setView("review")} onChanged={refresh} />}
          {view === "vault" && <Vault onChanged={refresh} />}
          {view === "campaigns" && <Campaigns onUse={clipForCampaign} />}
          {view === "analytics" && <Earnings />}
          {view === "hashtags" && <Hashtags niches={config?.niches ?? []} />}
        </div>
      </main>
    </div>
  );
}
