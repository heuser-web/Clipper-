import { useCallback, useEffect, useState } from "react";
import { type Earnings as E, fmtUsd, fmtViews, get } from "./api";
import { Empty, PageHeader, Stat } from "./ui";

export default function Earnings() {
  const [data, setData] = useState<E | null>(null);
  const [error, setError] = useState("");
  const load = useCallback(() => get<E>("/api/earnings").then(setData, (e: Error) => setError(e.message)), []);
  useEffect(() => {
    load();
  }, [load]);

  if (error) return <p role="alert" className="text-sm text-red-400">{error}</p>;
  if (!data) return <p className="text-sm text-zinc-400">Loading…</p>;
  const t = data.total;
  const vf = data.view_factor;

  return (
    <section className="space-y-5">
      <PageHeader title="Analytics" sub="Views and payouts you've logged, by campaign, month and platform, and how your reach compares with the average clipper." />
      <div className="grid grid-cols-2 gap-3 sm:grid-cols-4">
        <Stat label="Paid out" value={fmtUsd(t.payout_usd)} tone="good" />
        <Stat label="Views" value={fmtViews(t.views)} />
        <Stat label="Posts logged" value={String(t.posts)} />
        <Stat label="$ per 1k views" value={t.usd_per_1k_views == null ? "–" : `$${t.usd_per_1k_views.toFixed(2)}`} />
      </div>

      <div className="card p-4 text-sm">
        <h3 className="mb-1 font-semibold">Your reach vs. the average clipper</h3>
        {vf.measured?.factor ? (
          <p>
            <span className="text-2xl font-bold text-accent">{vf.measured.factor}×</span>{" "}
            <span className="text-zinc-400">
              from {vf.measured.posts} posts on {vf.measured.campaigns} campaigns (raw {vf.measured.raw}×, shrunk toward 1× while the sample is small).{" "}
              {vf.auto ? "The campaign scout uses this on its next run." : "Set CLIPFORGE_SCOUT_VIEW_FACTOR to use it."}
            </span>
          </p>
        ) : (
          <p className="text-zinc-400">
            Not measured yet: log {vf.measured?.needed ?? 3}+ posts on scouted campaigns, at least 3 days old, with view counts (
            {vf.measured?.posts ?? 0} so far). Until then the scout assumes {vf.setting}×.
          </p>
        )}
        {vf.used_by_last_scout != null && (
          <p className="mt-1 text-xs text-zinc-500">
            Last scout run used {vf.used_by_last_scout}× ({vf.source_of_last_scout}).
          </p>
        )}
      </div>

      {data.by_campaign.length > 0 && (
        <Table
          title="By campaign"
          head={["Campaign", "Posts", "Views", "Views/post", "Paid"]}
          rows={data.by_campaign.map((c) => [
            c.campaign_url ? (
              <a key="u" href={c.campaign_url} target="_blank" rel="noreferrer" className="underline">
                {c.title ?? c.campaign_url.replace(/^https?:\/\//, "").slice(0, 40)}
              </a>
            ) : (
              "No campaign"
            ),
            c.posts,
            fmtViews(c.views),
            c.views_per_post == null ? "–" : fmtViews(c.views_per_post),
            fmtUsd(c.payout_usd),
          ])}
        />
      )}
      {data.by_month.length > 0 && (
        <Table
          title="By month"
          head={["Month", "Posts", "Views", "Paid", "$/1k"]}
          rows={data.by_month.map((m) => [m.month, m.posts, fmtViews(m.views), fmtUsd(m.payout_usd), m.usd_per_1k_views ?? "–"])}
        />
      )}
      {data.by_platform.length > 0 && (
        <Table
          title="By platform"
          head={["Platform", "Posts", "Views", "Views/post", "Paid"]}
          rows={data.by_platform.map((p) => [p.platform, p.posts, fmtViews(p.views), p.views_per_post == null ? "–" : fmtViews(p.views_per_post), fmtUsd(p.payout_usd)])}
        />
      )}
      {data.posts.length > 0 ? (
        <Table
          title="Posts"
          head={["Clip", "Where", "Posted", "Views", "Paid"]}
          rows={data.posts.map((p) => [
            p.clip_title ?? p.clip_id,
            <a key="u" href={p.url} target="_blank" rel="noreferrer" className="underline">
              {p.platform}
              {p.variant ? ` · ${p.variant}` : ""}
            </a>,
            new Date(p.posted_at).toLocaleDateString(),
            p.views == null ? "–" : fmtViews(p.views),
            p.payout_usd == null ? "–" : fmtUsd(p.payout_usd),
          ])}
        />
      ) : (
        <Empty title="No posts logged yet">After you post a clip, open it in Review → Posted and paste the link. The coach learns from every post you log.</Empty>
      )}
    </section>
  );
}

function Table({ title, head, rows }: { title: string; head: string[]; rows: React.ReactNode[][] }) {
  return (
    <div>
      <h3 className="mb-2 text-sm font-semibold text-zinc-300">{title}</h3>
      <div className="card overflow-x-auto">
        <table className="w-full text-left text-sm">
          <thead className="bg-raised text-xs text-zinc-400">
            <tr>
              {head.map((h, i) => (
                <th key={h} className={`px-3 py-2 ${i ? "text-right" : ""}`}>
                  {h}
                </th>
              ))}
            </tr>
          </thead>
          <tbody>
            {rows.map((r, i) => (
              <tr key={i} className="border-t border-line">
                {r.map((cell, j) => (
                  <td key={j} className={`px-3 py-2 ${j ? "text-right" : ""}`}>
                    {cell}
                  </td>
                ))}
              </tr>
            ))}
          </tbody>
        </table>
      </div>
    </div>
  );
}
