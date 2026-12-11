// `npm run dev`: API on :8000 + Vite on :5173. Ctrl-C stops both.
import { spawn, spawnSync } from "node:child_process";
import { existsSync } from "node:fs";
import { dirname, join } from "node:path";
import { fileURLToPath } from "node:url";

const root = join(dirname(fileURLToPath(import.meta.url)), "..");
if (!existsSync(join(root, "web", "node_modules"))) {
  const r = spawnSync("npm", ["--prefix", "web", "install"], { cwd: root, stdio: "inherit" });
  if (r.status !== 0) process.exit(r.status ?? 1);
}

const children = [
  spawn("uv", ["run", "clipforge", "serve"], { cwd: root, stdio: "inherit", detached: true }),
  spawn("npm", ["--prefix", "web", "run", "dev"], { cwd: root, stdio: "inherit", detached: true }),
];

let stopping = false;
function stop(code = 0) {
  if (stopping) return;
  stopping = true;
  for (const c of children) {
    try {
      process.kill(-c.pid, "SIGTERM"); // the whole group: uv/npm have their own children
    } catch {}
  }
  process.exitCode = code;
}
for (const c of children) {
  c.on("exit", (code) => stop(code ?? 1));
  c.on("error", (e) => {
    console.error(e.message);
    stop(1);
  });
}
process.on("SIGINT", () => stop(0));
process.on("SIGTERM", () => stop(0));
