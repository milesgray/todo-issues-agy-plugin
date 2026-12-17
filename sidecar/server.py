#!/usr/bin/env python3
"""
Unified Standalone & Antigravity-Native Sidecar Server for Todo Issues.

Hosts:
  1. The FastAPI REST & WebSocket backend (`api.py`)
  2. The built React SPA (`web/index.html`) at `/` and `/plugins/todo-issues/`
  3. `/preload.js` (Antigravity sidecar_sdk preload or standalone browser shim)
  4. The background `TodoIssuesDaemon` tick loop + `ipc.sock` UDS server
  5. Dual loopback listeners:
     - `ANTIGRAVITY_SIDECAR_WEB_PORT` (for Antigravity's aux pane, enforcing X-Sidecar-Token)
     - `TODO_ISSUES_PORT` (default 54124, for standalone browser web app & CLI scripts)
"""

from __future__ import annotations

import asyncio
import logging
import os
import signal
import socket
import sys
from pathlib import Path
from typing import Any, Optional, Set

import uvicorn
from fastapi import FastAPI, Request, WebSocket, WebSocketDisconnect
from fastapi.responses import FileResponse, HTMLResponse, JSONResponse, Response

SIDECAR_DIR = Path(__file__).resolve().parent
PLUGIN_DIR = SIDECAR_DIR.parent
if str(PLUGIN_DIR) not in sys.path:
    sys.path.insert(0, str(PLUGIN_DIR))

import api as todo_api  # noqa: E402
from sidecar.daemon import (  # noqa: E402
    PID_FILE,
    TodoIssuesDaemon,
    build_gravitron_agent,
)
from todo_issues_core import (  # noqa: E402
    DEFAULT_WEB_PORT,
    IPC_SOCKET,
    PORT_FILE,
    migrate_legacy_data_if_needed,
    models,
    save_sidecar_state,
    write_runtime_info,
)
from todo_issues_core.transcript import OpenFileRequest  # noqa: E402

logger = logging.getLogger("todo_issues.server")

WEB_INDEX = PLUGIN_DIR / "web" / "index.html"
LOGO_SVG = PLUGIN_DIR / "assets" / "logo.svg"


def _find_sidecar_preload_js() -> Optional[Path]:
    candidates = []
    app_data = (os.environ.get("ANTIGRAVITY_APP_DATA_DIR") or "").strip()
    if app_data:
        candidates.append(Path(app_data).expanduser() / "lib" / "node_modules" / "sidecar_sdk" / "preload.js")
    candidates.append(Path.home() / ".gemini" / "antigravity" / "lib" / "node_modules" / "sidecar_sdk" / "preload.js")
    for cand in candidates:
        if cand.is_file():
            return cand
    return None


class TelemetryConnectionManager:
    """Broadcasts lightweight refresh events to connected WebSocket clients."""

    def __init__(self) -> None:
        self._clients: Set[WebSocket] = set()

    async def connect(self, ws: WebSocket) -> None:
        await ws.accept()
        self._clients.add(ws)

    def disconnect(self, ws: WebSocket) -> None:
        self._clients.discard(ws)

    async def broadcast(self, payload: dict[str, Any]) -> None:
        dead: list[WebSocket] = []
        for ws in list(self._clients):
            try:
                await ws.send_json(payload)
            except Exception:
                dead.append(ws)
        for ws in dead:
            self._clients.discard(ws)


def create_app(*, require_sidecar_token: Optional[str] = None) -> FastAPI:
    """Creates the standalone FastAPI application for Todo Issues."""
    app = FastAPI(title="Todo Issues", version="0.4.0")
    ws_manager = TelemetryConnectionManager()
    app.state.ws_manager = ws_manager

    if require_sidecar_token:
        @app.middleware("http")
        async def _enforce_sidecar_token(request: Request, call_next: Any) -> Response:
            if request.method != "GET" and request.url.path != "/preload.js":
                provided = (
                    request.headers.get("x-sidecar-token")
                    or request.query_params.get("token")
                    or ""
                )
                if provided != require_sidecar_token:
                    return JSONResponse({"error": "unauthorized"}, status_code=401)
            return await call_next(request)

    app.include_router(todo_api.router, prefix="/api/plugins/todo-issues", tags=["todo-issues"])

    @app.get("/preload.js")
    async def serve_preload() -> Response:
        preload_path = _find_sidecar_preload_js()
        if preload_path is not None:
            return Response(
                content=preload_path.read_text(encoding="utf-8", errors="replace"),
                media_type="application/javascript",
                headers={"Cache-Control": "no-cache"},
            )
        return Response(
            content="/* standalone browser mode */\nwindow.sidecar = window.sidecar || null;\n",
            media_type="application/javascript",
            headers={"Cache-Control": "no-cache"},
        )

    @app.post("/api/open-file")
    async def legacy_open_file(req: OpenFileRequest) -> Any:
        return await todo_api.open_file_in_ide(req)

    @app.get("/api/projects")
    async def legacy_projects() -> dict:
        return await todo_api.list_projects()

    @app.get("/api/plugins/todo-issues")
    async def legacy_plugin_meta() -> dict:
        return {
            "slug": "todo-issues",
            "name": "Todo Issues",
            "running": todo_api.is_daemon_alive(),
            "pid": os.getpid(),
        }

    @app.get("/assets/logo.svg")
    async def serve_logo() -> Response:
        if LOGO_SVG.is_file():
            return FileResponse(LOGO_SVG, media_type="image/svg+xml")
        return Response(status_code=404)

    @app.websocket("/ws/telemetry/todo-issues")
    async def ws_telemetry(ws: WebSocket) -> None:
        await ws_manager.connect(ws)
        try:
            while True:
                await ws.receive_text()
        except WebSocketDisconnect:
            ws_manager.disconnect(ws)
        except Exception:
            ws_manager.disconnect(ws)

    @app.websocket("/ws/live-reload")
    async def ws_live_reload(ws: WebSocket) -> None:
        await ws.accept()
        try:
            while True:
                await ws.receive_text()
        except Exception:
            pass

    def _serve_spa() -> Response:
        if WEB_INDEX.is_file():
            return HTMLResponse(
                content=WEB_INDEX.read_text(encoding="utf-8", errors="replace"),
                headers={"Cache-Control": "no-cache, no-store, must-revalidate"},
            )
        return HTMLResponse(
            content="<h3>Todo Issues Web UI not built</h3><p>Run <code>cd web && npm run build</code>.</p>",
            status_code=503,
        )

    @app.get("/")
    @app.get("/index.html")
    @app.get("/plugins/todo-issues")
    @app.get("/plugins/todo-issues/")
    async def serve_index() -> Response:
        return _serve_spa()

    return app


def _pick_free_port(preferred: int) -> int:
    for candidate in range(preferred, preferred + 20):
        with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
            try:
                s.bind(("127.0.0.1", candidate))
                return candidate
            except OSError:
                continue
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
        s.bind(("127.0.0.1", 0))
        return int(s.getsockname()[1])


async def _run_server() -> None:
    migrate_legacy_data_if_needed()
    PID_FILE.parent.mkdir(parents=True, exist_ok=True)
    PID_FILE.write_text(str(os.getpid()), encoding="utf-8")

    daemon = TodoIssuesDaemon()
    daemon.sync_state(last_event="Todo Issues standalone server started")
    todo_api.set_in_process_daemon_state(active=True, paused=False)

    sidecar_port_raw = (os.environ.get("ANTIGRAVITY_SIDECAR_WEB_PORT") or "").strip()
    sidecar_port = int(sidecar_port_raw) if sidecar_port_raw.isdigit() and int(sidecar_port_raw) > 0 else None
    sidecar_token = (os.environ.get("ANTIGRAVITY_SIDECAR_UI_TOKEN") or "").strip() or None

    preferred_web_port = int(os.environ.get("TODO_ISSUES_PORT") or DEFAULT_WEB_PORT)
    web_port = _pick_free_port(preferred_web_port) if preferred_web_port != sidecar_port else sidecar_port

    stop_event = asyncio.Event()
    loop = asyncio.get_running_loop()
    for sig in (signal.SIGINT, signal.SIGTERM):
        try:
            loop.add_signal_handler(sig, stop_event.set)
        except NotImplementedError:
            pass

    servers: list[uvicorn.Server] = []
    tasks: list[asyncio.Task[Any]] = []

    web_app = create_app(require_sidecar_token=None)
    if web_port is not None and web_port != sidecar_port:
        cfg_web = uvicorn.Config(web_app, host="127.0.0.1", port=web_port, log_level="warning")
        srv_web = uvicorn.Server(cfg_web)
        srv_web.install_signal_handlers = lambda: None  # type: ignore[assignment]
        servers.append(srv_web)
        tasks.append(asyncio.create_task(srv_web.serve()))

    if sidecar_port is not None:
        sidecar_app = create_app(require_sidecar_token=sidecar_token)
        cfg_sidecar = uvicorn.Config(sidecar_app, host="127.0.0.1", port=sidecar_port, log_level="warning")
        srv_sidecar = uvicorn.Server(cfg_sidecar)
        srv_sidecar.install_signal_handlers = lambda: None  # type: ignore[assignment]
        servers.append(srv_sidecar)
        tasks.append(asyncio.create_task(srv_sidecar.serve()))

    active_web_port = web_port or sidecar_port or preferred_web_port
    web_url = f"http://127.0.0.1:{active_web_port}"
    write_runtime_info(
        {
            "web_url": web_url,
            "api_base": f"{web_url}/api/plugins/todo-issues",
            "port": active_web_port,
            "sidecar_port": sidecar_port,
            "pid": os.getpid(),
            "started_at": models.utc_now_iso(),
        }
    )
    logger.info("Todo Issues web app listening on %s (sidecar_port=%s)", web_url, sidecar_port)

    async def _broadcast_tick() -> None:
        await web_app.state.ws_manager.broadcast({"type": "tick"})

    agent = build_gravitron_agent(
        daemon,
        is_paused_fn=todo_api.is_scheduler_paused,
        on_tick_complete=_broadcast_tick,
        socket_path=IPC_SOCKET,
    )

    try:
        async with agent:
            await stop_event.wait()
    finally:
        todo_api.set_in_process_daemon_state(active=False, paused=False)
        for srv in servers:
            srv.should_exit = True
        for t in tasks:
            t.cancel()
        daemon.state.status = "STOPPED"
        daemon.state.last_event = "Server stopped"
        save_sidecar_state(daemon.state, daemon.state_path)
        PID_FILE.unlink(missing_ok=True)
        IPC_SOCKET.unlink(missing_ok=True)
        PORT_FILE.unlink(missing_ok=True)


def main() -> None:
    try:
        asyncio.run(_run_server())
    except KeyboardInterrupt:
        pass


if __name__ == "__main__":
    main()
