import { type FormEvent, useCallback, useEffect, useState } from "react";
import { type VaultOverview, fmtBytes, fmtUsd, fmtViews, get, post } from "./api";
import { IconAlert, IconCheck, IconLink, IconRefresh, IconUpload } from "./icons";
import { Banner, PageHeader, Stat } from "./ui";

const plural = (n: number, word: string) => `${n} ${word}${n === 1 ? "" : "s"}`;
const ago = (iso: string | null) => {
  if (!iso) return "never";
  const s = Math.max(0, (Date.now() - Date.parse(iso)) / 1000);
  if (s < 45) return "just now";
  if (s < 3600) return `${Math.round(s / 60)} min ago`;
  if (s < 86400) return `${Math.round(s / 3600)} h ago`;
  return `${Math.round(s / 86400)} days ago`;
};

export default function Vault({ onChanged }: { onChanged: () => void }) {
  const [data, setData] = useState<VaultOverview | null>(null);
  const [error, setError] = useState("");
  const [busy, setBusy] = useState(false);
  const [url, setUrl] = useState("");
  const [key, setKey] = useState("");
  const [showKey, setShowKey] = useState(false);

  const load = useCallback(() => get<VaultOverview>("/api/vault").then(setData, (e: Error) => setError(e.message)), []);
  useEffect(() => {
    load();
  }, [load]);
  const phase = data?.status.phase;
  useEffect(() => {
    if (!data?.connected) return;
    const t = setInterval(load, phase === "syncing" ? 1500 : 5000);
    return () => clearInterval(t);
  }, [data?.connected, phase, load]);

  async function act(fn: () => Promise<unknown>) {
    setError("");
    setBusy(true);
    try {
      const r = await fn();
      if (r && typeof r === "object" && "connected" in r) setData(r as VaultOverview);
      else await load();
      onChanged();
    } catch (e) {
      setError((e as Error).message);
    } finally {
      setBusy(false);
    }
  }

  const connect = (e: FormEvent) => {
    e.preventDefault();
    act(async () => {
      const r = await post<VaultOverview>("/api/vault/connect", { url, key });
      setKey("");
      return r;
    });
  };

  if (!data) {
    return (
      <>
        <PageHeader title="Shared vault" />
        {error ? <Banner tone="red">{error}</Banner> : <p className="text-sm text-zinc-400">Loading…</p>}
      </>
    );
  }

  if (!data.connected) {
    return (
      <>
        <PageHeader
          title="Shared vault"
          sub="One library of finished clips for you and your friends. Each of you makes clips on your own computer with your own AI key; every finished clip uploads to the vault, where everyone can watch, save and post them from their phone."
        />
        {error && (
          <div className="mb-4">
            <Banner tone="red">{error}</Banner>
          </div>
        )}
        <div className="grid gap-4 lg:grid-cols-[minmax(0,1fr)_minmax(0,1fr)]">
          <form className="card space-y-3 p-5" onSubmit={connect}>
            <h2 className="font-semibold">Connect to your vault</h2>
            <div>
              <label className="label" htmlFor="vault-url">
                Vault address
              </label>
              <input id="vault-url" className="field" value={url} onChange={(e) => setUrl(e.target.value)} placeholder="https://clipforge-vault.onrender.com" autoComplete="url" required />
            </div>
            <div>
              <label className="label" htmlFor="vault-key">
                Your vault key
              </label>
              <div className="flex gap-2">
                <input
                  id="vault-key"
                  className="field"
                  type={showKey ? "text" : "password"}
                  value={key}
                  onChange={(e) => setKey(e.target.value)}
                  placeholder="Paste your key"
                  autoComplete="off"
                  spellCheck={false}
                  required
                />
                <button type="button" className="btn" onClick={() => setShowKey(!showKey)} aria-controls="vault-key">
                  {showKey ? "Hide" : "Show"}
                </button>
              </div>
              <p className="mt-1 text-xs text-zinc-400">
                The owner's key is VAULT_OWNER_KEY on the vault's Environment page in Render. Friends' keys come with the invite link the owner sends them.
              </p>
            </div>
            <button className="btn-primary w-full" disabled={busy}>
              {busy ? "Checking…" : "Connect"}
            </button>
            <p className="text-xs text-zinc-500">Your key is stored only on this computer. Your OpenAI key never leaves it.</p>
          </form>

          <div className="card space-y-3 p-5 text-sm">
            <h2 className="font-semibold">No vault yet?</h2>
            <ol className="list-decimal space-y-2 pl-5 text-zinc-300">
              <li>Put ClipForge in a private GitHub repository and invite your two friends to it, so they can install ClipForge too.</li>
              <li>
                On Render, choose <span className="font-medium text-zinc-100">New → Blueprint</span> and pick that repository. It reads <code className="text-xs">render.yaml</code> and creates the vault. It costs about $9.50 a month: the smallest paid plan ($7) plus a 10 GB disk ($2.50), enough for about 400 clips.
              </li>
              <li>Open the vault's address, sign in with VAULT_OWNER_KEY, and add your friends on its Team page. Each of them gets their own key.</li>
              <li>Everyone pastes the address and their key here.</li>
            </ol>
            <p className="text-zinc-400">
              Step-by-step guide: <code className="text-xs">docs/VAULT.md</code> in the ClipForge folder. To try it on this computer first, run <code className="text-xs">uv run clipforge vault serve</code>.
            </p>
          </div>
        </div>
      </>
    );
  }

  const st = data.status;
  const c = data.counts;
  const cur = st.current;
  const pct = cur && cur.total ? Math.round((cur.sent / cur.total) * 100) : 0;
  const host = data.url?.replace(/^https?:\/\//, "") ?? "";
  const team = data.team;

  return (
    <>
      <PageHeader
        title="Shared vault"
        sub={
          <>
            Connected to <span className="font-medium text-zinc-200">{host}</span>
            {data.member && (
              <>
                {" "}
                as <span className="font-medium text-zinc-200">{data.member.name}</span>
                {data.member.role === "owner" && " (owner)"}
              </>
            )}
            {data.from_env && " · set in .env"}
          </>
        }
      >
        {data.url && (
          <a className="btn-primary" href={data.url} target="_blank" rel="noreferrer">
            <IconLink className="size-4" /> Open vault
          </a>
        )}
        <button className="btn" disabled={busy} onClick={() => act(() => post("/api/vault/sync"))}>
          <IconRefresh className="size-4" /> Sync now
        </button>
        <button
          className="btn"
          disabled={busy || data.from_env}
          title={data.from_env ? "Remove CLIPFORGE_VAULT_URL from .env to disconnect" : undefined}
          onClick={() => {
            if (confirm("Disconnect this computer from the vault? Clips already there stay there.")) act(() => post("/api/vault/disconnect"));
          }}
        >
          Disconnect
        </button>
      </PageHeader>

      <div className="mb-4 space-y-2 empty:hidden">
        {error && <Banner tone="red">{error}</Banner>}
        {st.phase === "error" && st.last_error && <Banner tone="red">{st.last_error}</Banner>}
        {!data.auto_upload && <Banner tone="sky">Automatic upload is off (CLIPFORGE_VAULT_AUTO_UPLOAD). Use “Send to vault” on a clip in Review.</Banner>}
      </div>

      <div className="card mb-4 p-4" aria-live="polite">
        {cur ? (
          <div className="space-y-2">
            <p className="flex items-center gap-2 text-sm">
              <IconUpload className="size-4 text-accent" />
              Uploading “{cur.title}”: {pct}% ({fmtBytes(cur.sent)} of {fmtBytes(cur.total)})
            </p>
            <div className="h-1.5 overflow-hidden rounded-full bg-zinc-800" role="progressbar" aria-valuenow={pct} aria-valuemin={0} aria-valuemax={100} aria-label="Upload progress">
              <div className="h-full rounded-full bg-accent transition-[width]" style={{ width: `${pct}%` }} />
            </div>
          </div>
        ) : st.phase === "syncing" ? (
          <p className="flex items-center gap-2 text-sm text-zinc-300">
            <span className="size-2 animate-pulse rounded-full bg-amber-300" /> Checking what's new…
          </p>
        ) : st.phase === "error" ? (
          <p className="flex items-center gap-2 text-sm text-rose-200">
            <IconAlert className="size-4" /> Paused after a problem; it tries again by itself.
          </p>
        ) : (
          <p className="flex items-center gap-2 text-sm text-zinc-300">
            <IconCheck className="size-4 text-emerald-300" />
            {(c.waiting ?? 0) > 0 ? `${c.waiting} clip${c.waiting === 1 ? "" : "s"} waiting to upload` : "Up to date"} · last checked {ago(st.last_sync_at)}
          </p>
        )}
      </div>

      <div className="mb-6 grid grid-cols-2 gap-3 lg:grid-cols-4">
        <Stat label="In the vault" value={String(c.in_vault ?? 0)} tone="good" hint="from this computer" />
        <Stat label="Waiting" value={String((c.waiting ?? 0) + (c.uploading ?? 0))} hint="upload by themselves" />
        <Stat label="Problems" value={String(c.error ?? 0)} hint={(c.error ?? 0) > 0 ? "see below" : "none"} />
        <Stat label="Kept here" value={String((c.kept ?? 0) + (c.deleted ?? 0))} hint="rejected, or deleted there" />
      </div>

      {data.problems.length > 0 && (
        <section className="card mb-6 p-5">
          <h2 className="mb-2 font-semibold">Couldn't upload</h2>
          <ul className="space-y-2 text-sm">
            {data.problems.map((p) => (
              <li key={`${p.source_id}/${p.clip_id}`} className="flex flex-wrap items-start justify-between gap-2 rounded-lg bg-raised px-3 py-2">
                <div className="min-w-0">
                  <p className="font-medium">{p.title}</p>
                  <p className="text-xs text-rose-200">{p.error}</p>
                </div>
                <button className="btn text-xs" disabled={busy} onClick={() => act(() => post(`/api/vault/clips/${p.source_id}/${p.clip_id}`))}>
                  Try again
                </button>
              </li>
            ))}
          </ul>
        </section>
      )}

      {team && (
        <section className="card mb-6 p-5">
          <div className="mb-3 flex flex-wrap items-baseline justify-between gap-2">
            <h2 className="font-semibold">Team</h2>
            <p className="text-xs text-zinc-400">
              {fmtBytes(team.storage.used_bytes)} of clips · {fmtBytes(team.storage.free_bytes)} free on the vault's disk
            </p>
          </div>
          <ul className="divide-y divide-line text-sm">
            {team.members.map((m) => (
              <li key={m.id} className="flex flex-wrap items-center justify-between gap-2 py-2">
                <span className="font-medium">
                  {m.name}
                  {m.id === team.me.id && <span className="chip ml-2">you</span>}
                  {m.role === "owner" && <span className="chip ml-2">owner</span>}
                </span>
                <span className="tabular text-xs text-zinc-400">
                  {plural(m.clips, "clip")} · {m.ready} ready · {plural(m.posts, "post")} · {fmtViews(m.views)} views · {fmtUsd(m.payout_usd)} earned
                </span>
              </li>
            ))}
          </ul>
          {data.member?.role === "owner" && <p className="mt-3 text-xs text-zinc-400">Add or remove people on the vault's Team page.</p>}
        </section>
      )}

      <section className="card p-5 text-sm text-zinc-300">
        <h2 className="mb-2 font-semibold text-zinc-100">How it works</h2>
        <ul className="list-disc space-y-1.5 pl-5">
          <li>Every finished clip uploads by itself, best first. Clips you reject before they upload stay on this computer.</li>
          <li>Approving a clip, editing its post text or re-rendering it updates the vault within seconds. Approved clips show there as “Ready to post”.</li>
          <li>Posts you log in Analytics appear in the vault. Posts you log in the vault on your own clips come back here, so the coach learns from them.</li>
          <li>A clip deleted from the vault isn't uploaded again unless you press “Send to vault” on it in Review.</li>
          <li>Each person posts from their own accounts and must join each campaign themselves to get paid. Don't post the same clip from two accounts.</li>
        </ul>
      </section>
    </>
  );
}
