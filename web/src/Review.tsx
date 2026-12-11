import { useState } from "react";
import { type Clip, type Config, type Job } from "./api";
import ClipCard from "./ClipCard";
import { IconScissors } from "./icons";
import { Empty, PageHeader } from "./ui";

const FILTERS = [
  ["pending_review", "To review"],
  ["approved", "Approved"],
  ["rejected", "Rejected"],
] as const;

export default function Review({
  clips,
  config,
  jobs,
  onChanged,
  onCreate,
}: {
  clips: Clip[];
  config: Config | null;
  jobs: Job[];
  onChanged: () => void;
  onCreate: () => void;
}) {
  const [filter, setFilter] = useState<Clip["status"]>("pending_review");
  const [sort, setSort] = useState<"score" | "source">("score");
  const shown = clips
    .filter((c) => c.status === filter)
    .sort((a, b) => (sort === "score" ? b.score - a.score : a.source_title.localeCompare(b.source_title) || a.rank - b.rank));

  return (
    <>
      <PageHeader
        title="Review"
        sub="Best clips first. Check that the hook reads in the first second and the clip ends on the payoff, then approve. Approved clips go to the Coach's posting plan."
      >
        <div className="seg" role="tablist" aria-label="Clip status">
          {FILTERS.map(([value, label]) => (
            <button key={value} role="tab" aria-selected={filter === value} onClick={() => setFilter(value)}>
              {label} <span className="tabular text-zinc-500">{clips.filter((c) => c.status === value).length}</span>
            </button>
          ))}
        </div>
        <select aria-label="Sort clips" className="field w-auto py-1.5" value={sort} onChange={(e) => setSort(e.target.value as "score" | "source")}>
          <option value="score">Best first</option>
          <option value="source">By video</option>
        </select>
      </PageHeader>
      {shown.length === 0 ? (
        <Empty title={clips.length === 0 ? "No clips yet" : "Nothing in this list"}>
          {clips.length === 0 ? (
            <button className="btn-primary mt-3" onClick={onCreate}>
              <IconScissors className="size-4" /> Create your first clips
            </button>
          ) : filter === "pending_review" ? (
            "You're all caught up."
          ) : null}
        </Empty>
      ) : (
        <div className="grid gap-5 sm:grid-cols-2 xl:grid-cols-3">
          {shown.map((c) => (
            <ClipCard
              key={`${c.source_id}/${c.clip_id}`}
              clip={c}
              presets={config?.presets ?? []}
              layouts={config?.layouts ?? ["auto"]}
              hasGameplay={(config?.gameplay.length ?? 0) > 0}
              niches={config?.niches ?? []}
              jobs={jobs}
              onChanged={onChanged}
            />
          ))}
        </div>
      )}
    </>
  );
}
