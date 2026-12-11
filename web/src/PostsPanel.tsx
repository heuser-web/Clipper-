import { type FormEvent, useCallback, useEffect, useState } from "react";
import { type Clip, type Post, PLATFORM_LABEL, del, fmtUsd, fmtViews, get, patch, post } from "./api";
import { IconRefresh, IconX } from "./icons";

const ENGAGEMENT: [keyof Post, string, number][] = [
  ["likes", "Likes", 1],
  ["comments", "Comments", 1],
  ["shares", "Shares", 1],
  ["saves", "Saves", 1],
  ["avg_watch_s", "Avg watch (s)", 0.1],
  ["completion_pct", "Watched to end (%)", 0.1],
];

export default function PostsPanel({ clip, onChanged }: { clip: Clip; onChanged: () => void }) {
  const base = `/api/clips/${clip.source_id}/${clip.clip_id}`;
  const [posts, setPosts] = useState<Post[]>([]);
  const [url, setUrl] = useState("");
  const [variant, setVariant] = useState("");
  const [captionVariant, setCaptionVariant] = useState<"" | "alt">("");
  const [account, setAccount] = useState("");
  const [error, setError] = useState("");

  const load = useCallback(() => get<Post[]>(`${base}/posts`).then(setPosts, (e: Error) => setError(e.message)), [base]);
  useEffect(() => {
    load();
  }, [load]);

  async function act(fn: () => Promise<unknown>) {
    setError("");
    try {
      await fn();
      await load();
      onChanged();
    } catch (e) {
      setError((e as Error).message);
    }
  }

  function add(e: FormEvent) {
    e.preventDefault();
    act(() => post(`${base}/posts`, { url, variant, account, caption_variant: captionVariant })).then(() => setUrl(""));
  }

  const num = (v: string) => (v === "" ? null : +v);

  return (
    <div className="space-y-2 text-xs">
      {posts.length > 0 && (
        <ul className="space-y-2">
          {posts.map((p) => (
            <li key={p.id} className="rounded-lg border border-line bg-raised/40 p-2">
              <div className="flex items-center justify-between gap-2">
                <a href={p.url} target="_blank" rel="noreferrer" className="truncate text-accent underline">
                  {PLATFORM_LABEL[p.platform] ?? p.platform}
                  {p.account ? ` · ${p.account}` : ""}
                  {p.variant ? ` · ${p.variant}` : ""}
                  {p.caption_variant === "alt" ? " · alt caption" : ""}
                </a>
                <span className="text-zinc-500">{new Date(p.posted_at).toLocaleDateString()}</span>
                <button className="text-zinc-500 hover:text-rose-300" aria-label="Remove post" onClick={() => act(() => del(`/api/posts/${p.id}`))}>
                  <IconX className="size-3.5" />
                </button>
              </div>
              <div className="mt-1.5 grid grid-cols-[1fr_1fr_auto] items-end gap-1">
                <label className="text-zinc-400">
                  Views
                  <input
                    type="number"
                    min={0}
                    className="field tabular mt-0.5 px-2 py-1 text-xs"
                    defaultValue={p.views ?? ""}
                    key={`v${p.views}`}
                    onBlur={(e) => e.target.value !== String(p.views ?? "") && act(() => patch(`/api/posts/${p.id}`, { views: num(e.target.value) }))}
                  />
                </label>
                <label className="text-zinc-400">
                  Paid $
                  <input
                    type="number"
                    min={0}
                    step="0.01"
                    className="field tabular mt-0.5 px-2 py-1 text-xs"
                    defaultValue={p.payout_usd ?? ""}
                    key={`p${p.payout_usd}`}
                    onBlur={(e) => e.target.value !== String(p.payout_usd ?? "") && act(() => patch(`/api/posts/${p.id}`, { payout_usd: num(e.target.value) }))}
                  />
                </label>
                <button className="btn px-2 py-1 text-xs" title="Read the current view count from the public post" onClick={() => act(() => post(`/api/posts/${p.id}/refresh`))}>
                  <IconRefresh className="size-3.5" /> views
                </button>
              </div>
              <details className="mt-1.5">
                <summary className="text-zinc-400">Engagement from the app's analytics (optional, makes the coach smarter)</summary>
                <div className="mt-1.5 grid grid-cols-3 gap-1">
                  {ENGAGEMENT.map(([k, label, step]) => (
                    <label key={k} className="text-zinc-400">
                      {label}
                      <input
                        type="number"
                        min={0}
                        step={step}
                        className="field tabular mt-0.5 px-2 py-1 text-xs"
                        defaultValue={(p[k] as number | null) ?? ""}
                        key={`${k}${p[k]}`}
                        onBlur={(e) => e.target.value !== String(p[k] ?? "") && act(() => patch(`/api/posts/${p.id}`, { [k]: num(e.target.value) }))}
                      />
                    </label>
                  ))}
                </div>
              </details>
            </li>
          ))}
        </ul>
      )}
      <form onSubmit={add} className="space-y-1.5 rounded-lg border border-dashed border-line-strong p-2">
        <p className="font-medium text-zinc-300">Log a post</p>
        <input className="field py-1 text-xs" type="url" required value={url} onChange={(e) => setUrl(e.target.value)} placeholder="Link to the post (TikTok, Instagram, YouTube…)" aria-label="Post link" />
        <div className="grid grid-cols-3 gap-1">
          <input className="field py-1 text-xs" value={account} onChange={(e) => setAccount(e.target.value)} placeholder="Account" aria-label="Account" />
          <select className="field py-1 text-xs" value={variant} onChange={(e) => setVariant(e.target.value)} aria-label="Which hook version">
            <option value="">Main hook</option>
            {clip.variants.map((v) => (
              <option key={v.n} value={`hook${v.n}`}>
                Hook {v.n}
              </option>
            ))}
          </select>
          <select className="field py-1 text-xs" value={captionVariant} onChange={(e) => setCaptionVariant(e.target.value as "" | "alt")} aria-label="Which caption">
            <option value="">Main caption</option>
            <option value="alt">Alt caption</option>
          </select>
        </div>
        <button className="btn w-full py-1 text-xs">Log this post</button>
      </form>
      {clip.posts.count > 0 && (
        <p className="tabular text-zinc-400">
          {clip.posts.count} post{clip.posts.count === 1 ? "" : "s"} · {fmtViews(clip.posts.views)} views · {fmtUsd(clip.posts.payout_usd)}
        </p>
      )}
      {error && (
        <p role="alert" className="text-rose-300">
          {error}
        </p>
      )}
    </div>
  );
}
