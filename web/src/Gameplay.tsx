import { type FormEvent, useState } from "react";
import { type Config, upload } from "./api";

/** Gameplay library for the "Over gameplay" (stacked) layout. */
export default function Gameplay({ config, onChanged }: { config: Config; onChanged: () => void }) {
  const [file, setFile] = useState<File | null>(null);
  const [rights, setRights] = useState("owned");
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState("");

  async function submit(e: FormEvent<HTMLFormElement>) {
    e.preventDefault();
    if (!file) return;
    const form = e.currentTarget;
    setBusy(true);
    setError("");
    try {
      const data = new FormData();
      data.append("file", file);
      data.append("rights", rights);
      await upload("/api/gameplay", data);
      setFile(null);
      form.reset();
      onChanged();
    } catch (err) {
      setError((err as Error).message);
    } finally {
      setBusy(false);
    }
  }

  return (
    <details className="card p-4 text-sm">
      <summary className="eyebrow">Gameplay library ({config.gameplay.length})</summary>
      <p className="mt-2 text-xs text-zinc-400">
        Looping footage under the clip for the “Over gameplay” layout. Record your own (rights: owned) or use footage you're
        licensed to use.
      </p>
      <ul className="mt-2 space-y-1 text-xs">
        {config.gameplay.map((g) => (
          <li key={g.id} className="truncate">
            {g.title} · {Math.round(g.duration_s)}s
          </li>
        ))}
      </ul>
      <form onSubmit={submit} className="mt-2 space-y-2">
        <input type="file" accept="video/*,.mkv" className="block w-full text-xs text-zinc-400" onChange={(e) => setFile(e.target.files?.[0] ?? null)} />
        <select className="field py-1 text-xs" value={rights} onChange={(e) => setRights(e.target.value)} aria-label="Gameplay rights">
          {config.rights.map((r) => (
            <option key={r} value={r}>
              {r.replaceAll("_", " ")}
            </option>
          ))}
        </select>
        <button className="btn w-full" disabled={!file || busy}>
          {busy ? "Adding…" : "Add gameplay"}
        </button>
        {error && <p role="alert" className="text-xs text-red-400">{error}</p>}
      </form>
    </details>
  );
}
