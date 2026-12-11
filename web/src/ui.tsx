import { useState } from "react";
import { IconAlert, IconCheck, IconCopy, IconInfo } from "./icons";

export function Banner({ tone, children }: { tone: "red" | "amber" | "sky"; children: React.ReactNode }) {
  const cls = {
    red: "border-rose-800/70 bg-rose-950/40 text-rose-200",
    amber: "border-amber-800/60 bg-amber-950/30 text-amber-100",
    sky: "border-sky-800/60 bg-sky-950/30 text-sky-100",
  }[tone];
  const Icon = tone === "sky" ? IconInfo : IconAlert;
  return (
    <div role={tone === "red" ? "alert" : "status"} className={`flex items-start gap-2 rounded-lg border px-3 py-2 text-sm ${cls}`}>
      <Icon className="mt-0.5 size-4 shrink-0" />
      <div>{children}</div>
    </div>
  );
}

export function Stat({ label, value, hint, tone }: { label: string; value: string; hint?: string; tone?: "accent" | "good" }) {
  const color = tone === "accent" ? "text-accent" : tone === "good" ? "text-emerald-300" : "text-zinc-50";
  return (
    <div className="card p-4">
      <p className="eyebrow">{label}</p>
      <p className={`tabular mt-1 text-2xl font-semibold ${color}`}>{value}</p>
      {hint && <p className="mt-0.5 text-xs text-zinc-400">{hint}</p>}
    </div>
  );
}

/** Circular 0-100 score. Colour bands and the number together, never colour alone. */
export function ScoreRing({ score, size = 44, label = "Score" }: { score: number; size?: number; label?: string }) {
  const s = Math.max(0, Math.min(100, score));
  const r = (size - 6) / 2;
  const c = 2 * Math.PI * r;
  const color = s >= 70 ? "#34d399" : s >= 55 ? "#fbbf24" : "#fb7185";
  return (
    <div className="relative shrink-0" style={{ width: size, height: size }} role="img" aria-label={`${label} ${Math.round(s)} out of 100`}>
      <svg width={size} height={size} className="-rotate-90">
        <circle cx={size / 2} cy={size / 2} r={r} stroke="#26262f" strokeWidth={5} fill="none" />
        <circle
          cx={size / 2}
          cy={size / 2}
          r={r}
          stroke={color}
          strokeWidth={5}
          fill="none"
          strokeDasharray={c}
          strokeDashoffset={c * (1 - s / 100)}
          strokeLinecap="round"
        />
      </svg>
      <span className="tabular absolute inset-0 flex items-center justify-center text-sm font-bold">{Math.round(s)}</span>
    </div>
  );
}

/** One rubric dimension, 0-10, as a labelled bar. */
export function Meter({ label, value, max = 10 }: { label: string; value: number; max?: number }) {
  const pct = Math.max(0, Math.min(100, (value / max) * 100));
  const color = value >= 7 ? "bg-emerald-400" : value >= 5 ? "bg-amber-400" : "bg-rose-400";
  return (
    <div className="grid grid-cols-[7.5rem_1fr_1.75rem] items-center gap-2 text-xs">
      <span className="truncate text-zinc-400">{label}</span>
      <span className="h-1.5 overflow-hidden rounded-full bg-zinc-800">
        <span className={`block h-full rounded-full ${color}`} style={{ width: `${pct}%` }} />
      </span>
      <span className="tabular text-right text-zinc-300">{value}</span>
    </div>
  );
}

export function CopyButton({ text, label = "Copy", className = "" }: { text: string; label?: string; className?: string }) {
  const [done, setDone] = useState(false);
  return (
    <button
      type="button"
      className={`btn px-2 py-1 text-xs ${className}`}
      onClick={async () => {
        await navigator.clipboard.writeText(text);
        setDone(true);
        setTimeout(() => setDone(false), 1500);
      }}
    >
      {done ? <IconCheck className="size-3.5 text-emerald-300" /> : <IconCopy className="size-3.5" />}
      {done ? "Copied" : label}
    </button>
  );
}

export function Empty({ title, children }: { title: string; children?: React.ReactNode }) {
  return (
    <div className="rounded-xl border border-dashed border-line-strong p-10 text-center">
      <p className="font-medium text-zinc-200">{title}</p>
      {children && <div className="mt-1 text-sm text-zinc-400">{children}</div>}
    </div>
  );
}

export function PageHeader({ title, sub, children }: { title: string; sub?: React.ReactNode; children?: React.ReactNode }) {
  return (
    <div className="mb-5 flex flex-wrap items-end justify-between gap-3">
      <div>
        <h1 className="text-xl font-semibold tracking-tight">{title}</h1>
        {sub && <p className="mt-0.5 max-w-2xl text-sm text-zinc-400">{sub}</p>}
      </div>
      {children && <div className="flex flex-wrap items-center gap-2">{children}</div>}
    </div>
  );
}

export function Confidence({ level }: { level: "strong" | "medium" | "weak" }) {
  const cls = {
    strong: "border-emerald-700/70 text-emerald-300",
    medium: "border-amber-700/70 text-amber-200",
    weak: "border-line-strong text-zinc-400",
  }[level];
  return <span className={`chip ${cls}`}>{level} evidence</span>;
}
