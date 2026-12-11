import { useState } from "react";
import { type Job, post } from "./api";
import { IconCheck, IconRefresh, IconX } from "./icons";

const STAGES = [
  ["ingest", "Download"],
  ["transcribe", "Transcribe"],
  ["signals", "Analyse"],
  ["highlights", "Pick moments"],
  ["render", "Edit"],
  ["metadata", "Write posts"],
] as const;

export default function Jobs({ jobs, onChanged, onReview }: { jobs: Job[]; onChanged: () => void; onReview?: () => void }) {
  const [error, setError] = useState("");
  if (jobs.length === 0) return null;
  return (
    <section className="card p-4" aria-label="Jobs">
      <p className="eyebrow mb-3">Jobs</p>
      {error && (
        <p role="alert" className="mb-2 text-sm text-rose-300">
          {error}
        </p>
      )}
      <ul className="space-y-2.5">
        {jobs.slice(0, 8).map((j) => {
          const idx = STAGES.findIndex(([s]) => s === j.stage);
          const live = j.status === "running" || j.status === "queued";
          return (
            <li key={j.id} className="rounded-lg border border-line bg-raised/40 p-3 text-sm">
              <div className="flex items-start justify-between gap-2">
                <p className="truncate font-medium" title={j.label}>
                  {j.label}
                </p>
                {j.status === "done" && <IconCheck className="size-4 shrink-0 text-emerald-400" title="Done" />}
                {j.status === "failed" && <IconX className="size-4 shrink-0 text-rose-400" title="Failed" />}
              </div>
              {j.kind === "process" && live && (
                <div className="mt-2" aria-label={`Stage: ${j.stage ?? "queued"}`}>
                  <div className="flex gap-1">
                    {STAGES.map(([s], i) => (
                      <span
                        key={s}
                        className={`h-1 flex-1 rounded-full ${
                          i < idx ? "bg-emerald-400" : i === idx && j.status === "running" ? "animate-pulse bg-amber-300" : "bg-zinc-700"
                        }`}
                      />
                    ))}
                  </div>
                  <p className="mt-1 text-xs text-amber-200">{j.status === "queued" ? "Waiting…" : `${STAGES[idx]?.[1] ?? j.stage}…`}</p>
                </div>
              )}
              {j.kind !== "process" && live && <p className="mt-1 text-xs text-amber-200">{j.kind === "variants" ? "Rendering hook versions…" : "Re-rendering…"}</p>}
              {j.status === "done" && j.economics && j.kind === "process" && (
                <p className="mt-1 flex items-center justify-between text-xs text-zinc-400">
                  <span className="tabular">
                    {j.economics.clips} clips · ${j.economics.llm_cost_usd.toFixed(3)} · {Math.round(j.economics.processing_seconds)} s
                  </span>
                  {onReview && j.economics.clips > 0 && (
                    <button className="text-accent underline-offset-2 hover:underline" onClick={onReview}>
                      Review
                    </button>
                  )}
                </p>
              )}
              {j.error && (
                <details className="mt-1 text-xs text-zinc-400">
                  <summary className="text-rose-300">{j.error.split("\n")[0].slice(0, 140)}</summary>
                  <pre className="mt-1 max-h-40 overflow-auto whitespace-pre-wrap">{j.error}</pre>
                </details>
              )}
              {j.status === "failed" && (
                <button className="btn mt-2 text-xs" onClick={() => post(`/api/jobs/${j.id}/retry`).then(onChanged, (e: Error) => setError(e.message))}>
                  <IconRefresh className="size-3.5" /> Retry
                </button>
              )}
            </li>
          );
        })}
      </ul>
    </section>
  );
}
