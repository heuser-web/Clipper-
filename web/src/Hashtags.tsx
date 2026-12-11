import { useEffect, useState } from "react";
import { type Hashtags as H, type Niche, get, put } from "./api";
import { PageHeader } from "./ui";

const toText = (pools: Record<string, string[]>) =>
  Object.entries(pools)
    .map(([k, v]) => `${k}: ${v.join(" ")}`)
    .join("\n");

function fromText(text: string): Record<string, string[]> {
  const out: Record<string, string[]> = {};
  for (const line of text.split("\n")) {
    const i = line.indexOf(":");
    if (i < 1) continue;
    out[line.slice(0, i).trim()] = line
      .slice(i + 1)
      .split(/[\s,]+/)
      .filter(Boolean);
  }
  return out;
}

export default function Hashtags({ niches }: { niches: Niche[] }) {
  const [data, setData] = useState<H | null>(null);
  const [text, setText] = useState("");
  const [saved, setSaved] = useState("");
  const [error, setError] = useState("");

  useEffect(() => {
    get<H>("/api/hashtags").then(
      (d) => {
        setData(d);
        setText(toText(d.pools));
      },
      (e: Error) => setError(e.message),
    );
  }, []);

  async function save() {
    setError("");
    try {
      const d = await put<H>("/api/hashtags", { pools: fromText(text) });
      setData(d);
      setText(toText(d.pools));
      setSaved("Saved. New post text uses these; press Rewrite on a clip to refresh it.");
    } catch (e) {
      setError((e as Error).message);
    }
  }

  return (
    <section className="space-y-6 text-sm">
      <PageHeader
        title="Niches & hashtags"
        sub="Each niche has a playbook the clip picker, editor, caption writer and coach follow. Your hashtag lists feed the post text."
      />
      <div className="grid gap-3 md:grid-cols-2 xl:grid-cols-3">
        {niches.map((n) => (
          <details key={n.id} className="card group p-4">
            <summary className="flex items-start justify-between gap-2">
              <span>
                <span className="block font-semibold text-zinc-100">{n.label}</span>
                <span className="block text-xs text-zinc-400">
                  {n.ideal_s[0]}–{n.ideal_s[1]} s · {n.preset} captions · zoom {n.zoom.toFixed(2)}x
                </span>
              </span>
            </summary>
            <div className="mt-3 space-y-2 text-xs text-zinc-300">
              <p>
                <span className="eyebrow mr-1">Hooks</span>
                {n.hook_playbook}
              </p>
              <p>
                <span className="eyebrow mr-1">Avoid</span>
                {n.avoid}
              </p>
              <p>
                <span className="eyebrow mr-1">Caption voice</span>
                {n.caption_voice}
              </p>
              <p className="flex flex-wrap gap-1">
                {n.hashtags.map((t) => (
                  <span key={t} className="chip">
                    {t}
                  </span>
                ))}
              </p>
            </div>
          </details>
        ))}
      </div>
      <div className="card space-y-3 p-5">
      <h2 className="font-semibold">Your hashtag lists</h2>
      <div className="space-y-1 text-zinc-300">
        <p>
          Hashtag lists per niche, one niche per line as <code className="text-accent">niche: #tag #tag</code>. The post-text
          writer picks 1–3 topic tags from these (plus the campaign's required tags and one broad tag).
        </p>
        <p className="text-zinc-400">
          Reach on TikTok, Reels and Shorts depends mostly on watch time; tags mainly tell the platform what a clip is about, so
          a few accurate ones beat a long list. Refresh these weekly from what's trending in your niche: TikTok's Creative
          Center (Trends) or each app's search bar. ClipForge doesn't scrape the platforms; their terms restrict it.
        </p>
        {data?.starter && <p className="text-accent">These are the starter lists. Replace them with tags from your niche.</p>}
        {data?.updated_at && <p className="text-xs text-zinc-500">Last saved {new Date(data.updated_at).toLocaleString()}</p>}
      </div>
      <textarea aria-label="Hashtag lists" className="field font-mono text-xs" rows={14} value={text} onChange={(e) => setText(e.target.value)} />
      <button className="btn-primary" onClick={save}>
        Save lists
      </button>
      {saved && <p className="text-emerald-300">{saved}</p>}
      {error && <p role="alert" className="text-rose-300">{error}</p>}
      </div>
    </section>
  );
}
