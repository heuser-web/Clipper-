import { useEffect, useState } from "react";
import { type Clip, type ClipCoach as CC, fmtSlot, fmtUsd, fmtViews, get, tzQuery } from "./api";
import { IconCheck, IconClock, IconSpark, IconX } from "./icons";

const pct = (lift: number) => {
  const d = Math.round((lift - 1) * 100);
  return d === 0 ? "average slot" : d > 0 ? `+${d}% vs. average slot` : `${d}% vs. average slot`;
};

export default function ClipCoach({ clip }: { clip: Clip }) {
  const [data, setData] = useState<CC | null>(null);
  const [error, setError] = useState("");
  useEffect(() => {
    get<CC>(`/api/clips/${clip.source_id}/${clip.clip_id}/coach?${tzQuery()}`).then(setData, (e: Error) => setError(e.message));
  }, [clip.source_id, clip.clip_id, clip.version, clip.posts.count]);

  if (error) return <p className="text-sm text-rose-300">{error}</p>;
  if (!data) return <p className="text-sm text-zinc-400">Working out the best times…</p>;

  return (
    <div className="space-y-3 text-sm">
      {data.platforms.map((p) => (
        <div key={p.platform} className="rounded-lg border border-line p-2.5">
          <div className="mb-1.5 flex items-center justify-between">
            <span className="font-medium">{p.label}</span>
            {p.posted ? (
              <span className="chip border-emerald-700/70 text-emerald-300">
                <IconCheck className="size-3" /> posted
              </span>
            ) : (
              p.variant && <span className="chip">post hook version {p.variant.replace("hook", "")}</span>
            )}
          </div>
          {!p.posted && (
            <ol className="space-y-1">
              {p.slots.map((s, i) => (
                <li key={s.at} className={`flex items-center justify-between gap-2 text-xs ${i === 0 ? "text-zinc-100" : "text-zinc-400"}`}>
                  <span className="flex items-center gap-1.5">
                    <IconClock className={`size-3.5 ${i === 0 ? "text-accent" : ""}`} />
                    <span className="font-medium">{fmtSlot(s.at)}</span>
                    <span className="text-zinc-500">{pct(s.lift)}</span>
                  </span>
                  <span className="tabular">
                    ~{fmtViews(s.predicted_views ?? 0)} views{s.payout ? ` · ${fmtUsd(s.payout.usd)}` : ""}
                  </span>
                </li>
              ))}
            </ol>
          )}
          {!p.posted && p.hashtags.length > 0 && (
            <p className="mt-1.5 flex flex-wrap gap-1 text-xs">
              {p.hashtags.map((t) => {
                const st = data.hashtag_stats[t];
                return (
                  <span
                    key={t}
                    className={`chip ${st?.verdict === "keep" ? "border-emerald-700/70 text-emerald-300" : st?.verdict === "drop" ? "border-rose-800/70 text-rose-300" : ""}`}
                    title={st ? `${st.lift.toFixed(2)}x your typical views on ${st.n} posts` : "No data on this tag yet"}
                  >
                    {t}
                    {st ? ` ${st.lift.toFixed(1)}x` : ""}
                  </span>
                );
              })}
            </p>
          )}
          <p className="mt-1 text-[11px] text-zinc-500">Timing from {p.confidence}</p>
        </div>
      ))}

      <p className="text-xs text-zinc-300">
        <span className="font-medium">Caption: </span>
        {data.caption_pick === "alt" ? "use the alternative. " : "use the main one. "}
        <span className="text-zinc-400">{data.caption_reason}</span>
      </p>

      <div>
        <p className="mb-1 text-xs font-medium text-zinc-300">
          Originality {data.originality.score}/{data.originality.of}{" "}
          <span className="font-normal text-zinc-400">(re-uploads without edits are kept off the For You feed)</span>
        </p>
        <ul className="grid gap-0.5 text-xs sm:grid-cols-2">
          {data.originality.checks.map((c) => (
            <li key={c.id} className={`flex items-center gap-1.5 ${c.ok ? "text-zinc-300" : "text-zinc-500"}`}>
              {c.ok ? <IconCheck className="size-3.5 text-emerald-400" /> : <IconX className="size-3.5 text-zinc-600" />}
              {c.label}
            </li>
          ))}
        </ul>
      </div>

      {data.tips.length > 0 && (
        <ul className="space-y-1 text-xs text-amber-100">
          {data.tips.map((t) => (
            <li key={t} className="flex gap-1.5">
              <IconSpark className="mt-0.5 size-3.5 shrink-0 text-accent" />
              {t}
            </li>
          ))}
        </ul>
      )}
    </div>
  );
}
