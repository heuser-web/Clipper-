import { useCallback, useEffect, useState } from "react";
import { type CampaignBrief, type Clip, type PostText, get, post, put } from "./api";
import { CopyButton } from "./ui";

const LABEL: Record<string, string> = { tiktok: "TikTok", instagram: "Instagram", youtube: "YouTube" };
const CHECK_TONE = { block: "text-red-300", warn: "text-amber-300", info: "text-zinc-400" } as const;

export default function PostPanel({ clip, onChanged }: { clip: Clip; onChanged: () => void }) {
  const base = `/api/clips/${clip.source_id}/${clip.clip_id}`;
  const [data, setData] = useState<PostText | null>(null);
  const [tab, setTab] = useState<string>("");
  const [editing, setEditing] = useState(false);
  const [draft, setDraft] = useState({ caption: "", title: "", hashtags: "" });
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState("");

  const load = useCallback(async () => {
    try {
      const d = await get<PostText>(`${base}/post`);
      setData(d);
      setTab((t) => (d.kit && (t === "" || !(t in d.kit.posts)) ? Object.keys(d.kit.posts)[0] : t));
    } catch (e) {
      setError((e as Error).message);
    }
  }, [base]);

  useEffect(() => {
    load();
  }, [load, clip.version]);

  async function act(fn: () => Promise<unknown>) {
    setBusy(true);
    setError("");
    try {
      await fn();
      await load();
      onChanged();
    } catch (e) {
      setError((e as Error).message);
    } finally {
      setBusy(false);
    }
  }

  const p = data?.kit?.posts[tab];

  function startEdit() {
    if (!p) return;
    setDraft({ caption: p.caption, title: p.title, hashtags: p.hashtags.join(" ") });
    setEditing(true);
  }

  return (
    <div className="space-y-2 text-xs">
      {data?.checks.length ? (
        <ul className="space-y-0.5" aria-label="Checks before approving">
          {data.checks.map((c) => (
            <li key={c.id} className={c.ok ? "text-emerald-300" : CHECK_TONE[c.level]}>
              {c.ok ? "✓" : c.level === "info" ? "•" : "✗"} {c.message}
            </li>
          ))}
        </ul>
      ) : null}

      {!data?.kit ? (
        <button className="btn w-full" disabled={busy} onClick={() => act(() => post(`${base}/post/regenerate`))}>
          {busy ? "Writing…" : "Write captions and hashtags"}
        </button>
      ) : (
        <>
          <div className="flex flex-wrap items-center gap-1" role="tablist" aria-label="Platform">
            {Object.keys(data.kit.posts).map((k) => (
              <button
                key={k}
                role="tab"
                aria-selected={tab === k}
                onClick={() => {
                  setTab(k);
                  setEditing(false);
                }}
                className={`btn px-2 py-1 text-xs ${tab === k ? "border-accent text-accent" : ""}`}
              >
                {LABEL[k] ?? k}
              </button>
            ))}
            <span className="ml-auto text-zinc-500">
              {data.kit.generated_by === "edited" ? "edited" : data.kit.generated_by === "llm" ? "AI-written" : "template"}
            </span>
          </div>
          {p && !editing && (
            <div className="space-y-1">
              {p.title && (
                <div className="flex items-start justify-between gap-2 rounded-lg bg-raised p-2">
                  <p>
                    <span className="text-zinc-500">Title </span>
                    {p.title}
                  </p>
                  <CopyButton text={p.title} />
                </div>
              )}
              <pre className="max-h-48 overflow-auto rounded-lg bg-raised p-2 font-sans whitespace-pre-wrap">{p.text}</pre>
              {p.alternatives?.length > 0 && (
                <div className="space-y-1 rounded-lg border border-dashed border-line-strong p-2">
                  <p className="text-zinc-400">Alternative caption (A/B test it on another account or platform)</p>
                  {p.alternatives.map((a) => (
                    <div key={a} className="flex items-start justify-between gap-2">
                      <p className="text-zinc-200">{a}</p>
                      <CopyButton text={p.text.replace(p.caption, a)} label="Copy" />
                    </div>
                  ))}
                </div>
              )}
              <div className="flex flex-wrap gap-1">
                <CopyButton text={p.text} label={p.title ? "Copy description" : "Copy caption"} />
                <button className="btn px-2 py-1 text-xs" onClick={startEdit}>
                  Edit
                </button>
                <button
                  className="btn px-2 py-1 text-xs"
                  disabled={busy}
                  title="Rewrite captions and tags for every platform; discards edits"
                  onClick={() => act(() => post(`${base}/post/regenerate`))}
                >
                  {busy ? "Writing…" : "Rewrite"}
                </button>
              </div>
            </div>
          )}
          {p && editing && (
            <div className="space-y-1">
              {p.title !== "" && (
                <label className="block text-zinc-400">
                  Title
                  <input className="field mt-1 py-1 text-xs" maxLength={100} value={draft.title} onChange={(e) => setDraft({ ...draft, title: e.target.value })} />
                </label>
              )}
              <label className="block text-zinc-400">
                Caption (disclosure, mentions, credit and tags are added around it)
                <textarea className="field mt-1 py-1 text-xs" rows={3} value={draft.caption} onChange={(e) => setDraft({ ...draft, caption: e.target.value })} />
              </label>
              <label className="block text-zinc-400">
                Hashtags
                <input className="field mt-1 py-1 text-xs" value={draft.hashtags} onChange={(e) => setDraft({ ...draft, hashtags: e.target.value })} />
              </label>
              <div className="flex gap-1">
                <button
                  className="btn px-2 py-1 text-xs"
                  disabled={busy}
                  onClick={() =>
                    act(() =>
                      put(`${base}/post`, {
                        posts: { [tab]: { caption: draft.caption, title: draft.title, hashtags: draft.hashtags.split(/[\s,]+/).filter(Boolean) } },
                      }),
                    ).then(() => setEditing(false))
                  }
                >
                  Save
                </button>
                <button className="btn px-2 py-1 text-xs" onClick={() => setEditing(false)}>
                  Cancel
                </button>
              </div>
            </div>
          )}
        </>
      )}

      {data && <CampaignRules sourceId={clip.source_id} brief={data.campaign} onSaved={() => act(async () => {})} />}
      {error && <p role="alert" className="text-red-400">{error}</p>}
    </div>
  );
}

const tags = (xs: string[]) => xs.join(" ");
const list = (s: string) => s.split(/[\s,]+/).filter(Boolean);

function CampaignRules({ sourceId, brief, onSaved }: { sourceId: string; brief: CampaignBrief | null; onSaved: () => void }) {
  const [open, setOpen] = useState(false);
  const [f, setF] = useState({ title: "", req: "", disc: "", ment: "", min: "", max: "", focus: "" });
  const [error, setError] = useState("");

  useEffect(() => {
    setF({
      title: brief?.title ?? "",
      req: tags(brief?.required_hashtags ?? []),
      disc: tags(brief?.disclosure_hashtags ?? []),
      ment: tags(brief?.required_mentions ?? []),
      min: brief?.min_length_s?.toString() ?? "",
      max: brief?.max_length_s?.toString() ?? "",
      focus: brief?.focus ?? "",
    });
  }, [brief, open]);

  async function save() {
    setError("");
    try {
      await put(`/api/sources/${sourceId}/campaign`, {
        title: f.title || null,
        required_hashtags: list(f.req),
        disclosure_hashtags: list(f.disc),
        required_mentions: list(f.ment),
        min_length_s: f.min ? +f.min : null,
        max_length_s: f.max ? +f.max : null,
        focus: f.focus,
      });
      setOpen(false);
      onSaved();
    } catch (e) {
      setError((e as Error).message);
    }
  }

  return (
    <details className="rounded-lg border border-line p-2" open={open} onToggle={(e) => setOpen((e.target as HTMLDetailsElement).open)}>
      <summary className="cursor-pointer text-zinc-300">
        {brief ? `Campaign rules: ${brief.title}` : "Campaign rules (none: add them if this is for a paid campaign)"}
      </summary>
      <div className="mt-2 space-y-1">
        {brief?.url && (
          <a href={brief.url} target="_blank" rel="noreferrer" className="text-accent underline">
            Open the brief
          </a>
        )}
        {!brief && (
          <label className="block text-zinc-400">
            Campaign name
            <input className="field mt-1 py-1 text-xs" value={f.title} onChange={(e) => setF({ ...f, title: e.target.value })} />
          </label>
        )}
        <label className="block text-zinc-400">
          Required hashtags
          <input className="field mt-1 py-1 text-xs" value={f.req} onChange={(e) => setF({ ...f, req: e.target.value })} placeholder="#BrandTag" />
        </label>
        <label className="block text-zinc-400">
          Disclosure tag (blank = #ad)
          <input className="field mt-1 py-1 text-xs" value={f.disc} onChange={(e) => setF({ ...f, disc: e.target.value })} placeholder="#ad" />
        </label>
        <label className="block text-zinc-400">
          Required @mentions
          <input className="field mt-1 py-1 text-xs" value={f.ment} onChange={(e) => setF({ ...f, ment: e.target.value })} placeholder="@brand" />
        </label>
        <div className="grid grid-cols-2 gap-1">
          <label className="text-zinc-400">
            Min length (s)
            <input type="number" min={1} className="field mt-1 py-1 text-xs" value={f.min} onChange={(e) => setF({ ...f, min: e.target.value })} />
          </label>
          <label className="text-zinc-400">
            Max length (s)
            <input type="number" min={1} className="field mt-1 py-1 text-xs" value={f.max} onChange={(e) => setF({ ...f, max: e.target.value })} />
          </label>
        </div>
        <label className="block text-zinc-400">
          What the brand wants (used when picking clips on the next run)
          <textarea className="field mt-1 py-1 text-xs" rows={2} value={f.focus} onChange={(e) => setF({ ...f, focus: e.target.value })} />
        </label>
        <p className="text-zinc-500">
          Rules from the marketplace page can be incomplete. Check the brief and fix them here; post text updates at once.
        </p>
        <button className="btn px-2 py-1 text-xs" onClick={save}>
          Save rules
        </button>
        {error && <p role="alert" className="text-red-400">{error}</p>}
      </div>
    </details>
  );
}
