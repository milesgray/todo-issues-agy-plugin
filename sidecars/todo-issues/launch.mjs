/**
 * Antigravity Sidecar Launcher for Todo Issues.
 *
 * Locates a Python 3 interpreter with fastapi + uvicorn + pydantic installed
 * (or shows a clean setup/retry page on ANTIGRAVITY_SIDECAR_WEB_PORT if missing)
 * and spawns `sidecar/server.py`, forwarding signals and stdio cleanly.
 */
import { spawn, spawnSync } from "node:child_process";
import { existsSync } from "node:fs";
import { createServer } from "node:http";
import { homedir } from "node:os";
import { dirname, join, resolve } from "node:path";
import { fileURLToPath } from "node:url";

const __dirname = dirname(fileURLToPath(import.meta.url));
const PLUGIN_DIR = resolve(__dirname, "..", "..");
const SERVER_PY = join(PLUGIN_DIR, "sidecar", "server.py");
const REQUIREMENTS_TXT = join(PLUGIN_DIR, "requirements.txt");

let child = null;
let stopping = false;

for (const sig of ["SIGINT", "SIGTERM", "SIGHUP"]) {
  process.on(sig, () => {
    stopping = true;
    if (child) {
      child.kill(sig);
    } else {
      process.exit(0);
    }
  });
}

function hasDeps(pythonBin) {
  const res = spawnSync(pythonBin, ["-c", "import fastapi, uvicorn, pydantic, gravitron_sdk"], {
    stdio: "ignore",
    timeout: 5000,
    windowsHide: true,
  });
  return res.status === 0;
}

function findPython() {
  const candidates = [];
  if (process.env.TODO_ISSUES_PYTHON) candidates.push(process.env.TODO_ISSUES_PYTHON);
  const dataDir =
    process.env.TODO_ISSUES_DATA_DIR ||
    process.env.ANTIGRAVITY_SIDECAR_DATA_DIR ||
    join(homedir(), ".gemini", "antigravity", "sidecar_data", "todo-issues");
  candidates.push(join(PLUGIN_DIR, ".venv", "bin", "python3"));
  candidates.push(join(dataDir, ".venv", "bin", "python3"));
  candidates.push(join(homedir(), ".gemini", "config", ".venv", "bin", "python3"));
  candidates.push("python3", "python");

  for (const cand of candidates) {
    if ((cand.includes("/") || cand.includes("\\")) && !existsSync(cand)) continue;
    if (hasDeps(cand)) return cand;
  }
  return null;
}

function showSetupPage(port) {
  return new Promise((resolvePage) => {
    const html = `<!doctype html>
<html><head><meta charset="utf-8"><title>Todo Issues Setup</title>
<style>
  :root { color-scheme: light dark; font-family: system-ui, sans-serif; font-size: 14px; }
  body { margin: 0; padding: 24px; max-width: 680px; line-height: 1.5; }
  pre { padding: 10px 12px; border-radius: 6px; background: rgba(127,127,127,0.15); overflow-x: auto; }
  button { font: inherit; padding: 6px 16px; border-radius: 6px; cursor: pointer; }
</style></head>
<body>
  <h2>Todo Issues — Python Dependencies Required</h2>
  <p>Could not find Python 3 with <code>fastapi</code>, <code>uvicorn</code>, <code>pydantic</code>, and <code>gravitron-sdk</code>.</p>
  <p>Install them in your environment or plugin virtualenv, then click Retry:</p>
  <pre>pip install -r "${REQUIREMENTS_TXT}"</pre>
  <button id="retry">Retry</button>
  <script>
    document.getElementById("retry").addEventListener("click", async () => {
      await fetch("/__launcher/retry", { method: "POST" }).catch(() => {});
      setTimeout(() => location.reload(), 600);
    });
  </script>
</body></html>`;
    const srv = createServer((req, res) => {
      if (req.method === "POST" && req.url === "/__launcher/retry") {
        res.writeHead(204).end();
        srv.close(() => resolvePage());
        srv.closeAllConnections?.();
        return;
      }
      res.writeHead(200, { "Content-Type": "text/html; charset=utf-8", "Cache-Control": "no-store" }).end(html);
    });
    srv.listen(port, "127.0.0.1");
  });
}

async function main() {
  for (;;) {
    const py = findPython();
    if (!py) {
      const port = Number(process.env.ANTIGRAVITY_SIDECAR_WEB_PORT || 0);
      if (port > 0) {
        await showSetupPage(port);
        continue;
      }
      console.error("Missing Python dependencies (fastapi, uvicorn, pydantic).");
      process.exit(1);
    }

    const exitCode = await new Promise((resolveRun) => {
      const proc = spawn(py, [SERVER_PY], {
        cwd: PLUGIN_DIR,
        stdio: "inherit",
        env: { ...process.env },
        windowsHide: true,
      });
      child = proc;
      proc.on("close", (code) => {
        child = null;
        resolveRun(code ?? 1);
      });
      proc.on("error", () => {
        child = null;
        resolveRun(1);
      });
    });

    if (stopping || exitCode === 0) {
      process.exit(exitCode);
    }
    await new Promise((r) => setTimeout(r, 1500));
  }
}

main();
