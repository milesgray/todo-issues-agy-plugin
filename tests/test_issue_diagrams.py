#!/usr/bin/env python3
"""
Unit and FastAPI integration tests for automatic post-creation Archify diagram generation
in the Todo Issues plugin.
"""

from __future__ import annotations

import asyncio
import json
import sqlite3
import sys
import uuid
from pathlib import Path
from typing import List, Optional, Tuple

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

PLUGIN_DIR = Path(__file__).resolve().parent.parent
if str(PLUGIN_DIR) not in sys.path:
    sys.path.insert(0, str(PLUGIN_DIR))

from todo_issues_core import models, save_sidecar_config
from todo_issues_core.diagram_orchestrator import (
    DiagramOrchestrator,
    build_archify_diagram_prompt,
)
from todo_issues_core.storage import IssueRepository
from todo_issues_core.workflow import CommandResult, WorkflowOrchestrator


class StubRunner:
    """Deterministic stub for agentapi subprocess calls."""

    def __init__(self, *, fail_with: Optional[str] = None):
        self.calls: List[Tuple[List[str], Optional[str], int]] = []
        self.fail_with = fail_with
        self.generated_cids: List[str] = []

    def __call__(self, cmd: List[str], cwd: Optional[str], timeout: int) -> CommandResult:
        self.calls.append((cmd, cwd, timeout))
        if self.fail_with is not None:
            return CommandResult(returncode=1, stderr=self.fail_with)
        cid = str(uuid.uuid4())
        self.generated_cids.append(cid)
        return CommandResult(returncode=0, stdout=f"Created conversation {cid}")


def _write_transcript(brain_dir: Path, cid: str, steps: List[dict]) -> Path:
    log_dir = brain_dir / cid / ".system_generated" / "logs"
    log_dir.mkdir(parents=True, exist_ok=True)
    tpath = log_dir / "transcript.jsonl"
    tpath.write_text("\n".join(json.dumps(s) for s in steps) + "\n", encoding="utf-8")
    return tpath


def test_sqlite_migration_adds_diagram_columns_for_legacy_db(tmp_path: Path):
    """Existing issues.db without diagram columns migrates cleanly with diagram_status='none'."""
    db_path = tmp_path / "legacy_issues.db"
    conn = sqlite3.connect(str(db_path))
    conn.executescript(
        """
        CREATE TABLE meta (key TEXT PRIMARY KEY, value TEXT NOT NULL);
        INSERT INTO meta (key, value) VALUES ('next_issue_seq', '2');
        CREATE TABLE issues (
            id TEXT PRIMARY KEY,
            title TEXT NOT NULL,
            description TEXT NOT NULL DEFAULT '',
            acceptance_criteria_json TEXT NOT NULL DEFAULT '[]',
            status TEXT NOT NULL DEFAULT 'backlog',
            priority TEXT NOT NULL DEFAULT 'medium',
            priority_rank INTEGER NOT NULL DEFAULT 2,
            labels_json TEXT NOT NULL DEFAULT '[]',
            project_path TEXT NOT NULL DEFAULT '',
            model_tier TEXT NOT NULL DEFAULT 'flash',
            stop_phase TEXT NOT NULL DEFAULT 'full',
            auto_queue_eligible INTEGER NOT NULL DEFAULT 1,
            conversation_id TEXT,
            branch_name TEXT,
            current_stage TEXT,
            last_error TEXT,
            run_count INTEGER NOT NULL DEFAULT 0,
            created_at TEXT NOT NULL,
            updated_at TEXT NOT NULL,
            started_at TEXT,
            completed_at TEXT
        );
        INSERT INTO issues (id, title, created_at, updated_at)
        VALUES ('ISS-001', 'Legacy Issue', '2026-01-01T00:00:00Z', '2026-01-01T00:00:00Z');
        """
    )
    conn.commit()
    conn.close()

    repo = IssueRepository(db_path)
    legacy = repo.get_issue("ISS-001")
    assert legacy is not None
    assert legacy.diagram_status == models.DiagramStatus.NONE
    assert legacy.diagram_type is None

    created = repo.create_issue(
        models.IssueCreateRequest(title="New manual issue"),
    )
    assert created.diagram_status == models.DiagramStatus.NONE


def test_batch_ingest_defaults_to_none_and_does_not_auto_queue_diagrams(tmp_path: Path):
    repo = IssueRepository(tmp_path / "issues.db")
    first = repo.create_issue(
        models.IssueCreateRequest(
            title="Add rate limiter to gateway",
            dedupe_key="gateway-rate-limiter",
            project_path=str(tmp_path),
        ),
    )
    assert first.diagram_status == models.DiagramStatus.NONE

    res = repo.ingest_batch(
        models.BatchIngestRequest(
            project_path=str(tmp_path),
            source_type="code-improve",
            items=[
                models.IssueCreateRequest(
                    title="Add rate limiter to gateway",
                    dedupe_key="gateway-rate-limiter",
                ),
                models.IssueCreateRequest(
                    title="Extract payment webhook verifier",
                    dedupe_key="payment-webhook-verifier",
                ),
            ],
        ),
    )
    assert res.created_count == 1
    assert res.deduped_count == 1

    # Deduped issue kept its existing diagram_status ('none')
    refreshed_first = repo.get_issue(first.id)
    assert refreshed_first is not None
    assert refreshed_first.diagram_status == models.DiagramStatus.NONE

    # Newly ingested issue also defaults to 'none' (diagrams are on-demand only)
    created_item = [r.issue for r in res.results if r.outcome == "created"][0]
    assert created_item.diagram_status == models.DiagramStatus.NONE


def test_build_prompt_targets_isolated_diagram_dir_and_archify_skill(tmp_path: Path):
    project_dir = tmp_path / "target_repo"
    project_dir.mkdir()
    out_dir = tmp_path / "diagrams" / "ISS-007"
    archify_dir = tmp_path / "skills" / "archify"

    issue = models.Issue(
        id="ISS-007",
        title="Add distributed lock lease renewal",
        description="Renew leases asynchronously before TTL expiry.",
        acceptance_criteria=["Lease renewed at 50% TTL"],
        project_path=str(project_dir),
        target_files=["src/locks.py"],
    )
    prompt = build_archify_diagram_prompt(issue, output_dir=out_dir, archify_dir=archify_dir)

    assert str(archify_dir / "SKILL.md") in prompt
    assert str(archify_dir / "bin" / "archify.mjs") in prompt
    assert str(out_dir / "candidate.json") in prompt
    assert str(out_dir / "diagram.html") in prompt
    assert f"--repo-root {project_dir}" in prompt
    assert "Do NOT write any files inside the target project repository" in prompt
    assert "/api/plugins/todo-issues/issues/ISS-007/diagram/complete" in prompt


def test_diagram_orchestrator_full_lifecycle_and_slot_independence(tmp_path: Path):
    repo = IssueRepository(tmp_path / "issues.db")
    brain_dir = tmp_path / "brain"
    diagrams_dir = tmp_path / "diagrams"
    project_dir = tmp_path / "repo"
    project_dir.mkdir()
    runner = StubRunner()

    wf = WorkflowOrchestrator(
        repo,
        command_runner=runner,
        binary_resolver=lambda: "/usr/local/bin/agentapi",
        brain_dirs=[brain_dir],
        idle_grace_seconds=0.0,
    )
    diag = DiagramOrchestrator(
        repo,
        workflow_orchestrator=wf,
        diagrams_dir=diagrams_dir,
        command_runner=runner,
        binary_resolver=lambda: "/usr/local/bin/agentapi",
    )

    issue = repo.create_issue(
        models.IssueCreateRequest(
            title="Implement event bus dead-letter queue",
            project_path=str(project_dir),
            status=models.IssueStatus.READY,
        ),
        auto_diagram=True,
    )

    # Dispatch pending diagram
    notes = diag.dispatch_pending_diagrams(max_concurrent=1)
    assert len(notes) == 1
    refreshed = repo.get_issue(issue.id)
    assert refreshed is not None
    assert refreshed.diagram_status == models.DiagramStatus.GENERATING
    assert refreshed.diagram_conversation_id == runner.generated_cids[0]

    # Verify diagram generation does NOT block the workflow slot
    start_res = wf.start_issue(issue.id, default_project=str(project_dir))
    assert start_res.dispatched is True
    assert start_res.status == "ok"

    # Simulate Archify completing and writing candidate.json + diagram.html
    issue_dir = diagrams_dir / issue.id
    (issue_dir / "candidate.json").write_text(json.dumps({"meta": {"type": "workflow"}}), encoding="utf-8")
    (issue_dir / "diagram.html").write_text("<html><body>Archify SVG</body></html>", encoding="utf-8")
    _write_transcript(
        brain_dir,
        refreshed.diagram_conversation_id,
        [
            {
                "step_index": 1,
                "source": "MODEL",
                "type": "PLANNER_RESPONSE",
                "status": "DONE",
                "content": "Diagram finalized.",
                "tool_calls": [],
            }
        ],
    )

    transitions = diag.advance_diagram_jobs(timeout_minutes=15)
    assert any("diagram ready" in t for t in transitions)
    done_issue = repo.get_issue(issue.id)
    assert done_issue is not None
    assert done_issue.diagram_status == models.DiagramStatus.READY
    assert done_issue.diagram_type == "workflow"
    assert diag.resolve_diagram_file(done_issue) == (issue_dir / "diagram.html").resolve()

    # Cleanup removes artifact directory
    assert diag.cleanup_issue_diagram(issue.id) is True
    assert not issue_dir.exists()


def test_diagram_orchestrator_respects_quota_pause(tmp_path: Path):
    repo = IssueRepository(tmp_path / "issues.db")
    runner = StubRunner(fail_with="429 Too Many Requests: quota exceeded")
    wf = WorkflowOrchestrator(
        repo,
        command_runner=runner,
        binary_resolver=lambda: "/usr/local/bin/agentapi",
        notifier=lambda *_: False,
    )
    diag = DiagramOrchestrator(
        repo,
        workflow_orchestrator=wf,
        diagrams_dir=tmp_path / "diagrams",
        command_runner=runner,
        binary_resolver=lambda: "/usr/local/bin/agentapi",
    )
    issue = repo.create_issue(
        models.IssueCreateRequest(title="Quota test issue"),
        auto_diagram=True,
    )
    res = diag.dispatch_diagram(issue.id)
    assert res.status == "quota_paused"
    assert wf.get_quota_pause_state().paused is True
    # Issue stays pending so it will run once quota is resumed
    reloaded = repo.get_issue(issue.id)
    assert reloaded is not None
    assert reloaded.diagram_status == models.DiagramStatus.PENDING


def test_api_on_demand_only_diagram_generation_and_disk_reconciliation(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    import importlib
    import api as todo_api

    importlib.reload(todo_api)
    repo = IssueRepository(tmp_path / "issues.db")
    diagrams_dir = tmp_path / "diagrams"
    cfg_file = tmp_path / "config.json"
    state_file = tmp_path / "state.json"
    runner = StubRunner()

    save_sidecar_config(
        models.SidecarConfig(
            active_project=str(tmp_path),
            max_concurrent_diagrams=1,
        ),
        cfg_file,
    )

    wf = WorkflowOrchestrator(
        repo,
        command_runner=runner,
        binary_resolver=lambda: "/usr/local/bin/agentapi",
    )
    diag = DiagramOrchestrator(
        repo,
        workflow_orchestrator=wf,
        diagrams_dir=diagrams_dir,
        command_runner=runner,
        binary_resolver=lambda: "/usr/local/bin/agentapi",
    )

    monkeypatch.setattr(todo_api, "repo", repo)
    monkeypatch.setattr(todo_api, "orchestrator", wf)
    monkeypatch.setattr(todo_api, "diagram_orchestrator", diag)
    monkeypatch.setattr(todo_api, "CONFIG_FILE", cfg_file)
    monkeypatch.setattr(todo_api, "STATE_FILE", state_file)
    monkeypatch.setattr(todo_api, "send_ipc_command", lambda *a, **kw: False)

    app = FastAPI()
    app.include_router(todo_api.router, prefix="/api/plugins/todo-issues")
    client = TestClient(app)

    # 1. Manual creation via POST /issues does NOT trigger diagram generation automatically
    r_create = client.post(
        "/api/plugins/todo-issues/issues",
        json={"title": "Manual UI issue needing on-demand diagram", "description": "Check on-demand archify"},
    )
    assert r_create.status_code == 201
    created = r_create.json()
    issue_id = created["id"]
    assert created["diagram_status"] == "none"
    assert len(runner.calls) == 0

    # 2. Clicking the user button calls POST /issues/{id}/diagram/generate on demand
    r_gen = client.post(
        f"/api/plugins/todo-issues/issues/{issue_id}/diagram/generate",
        json={"force": True, "diagram_type": "architecture", "model_tier": "pro"},
    )
    assert r_gen.status_code == 200
    assert r_gen.json()["dispatched"] is True
    assert r_gen.json()["issue"]["diagram_status"] == "generating"
    assert len(runner.calls) == 1

    # 3. Write diagram HTML and call completion callback
    html_file = diagrams_dir / issue_id / "diagram.html"
    html_file.parent.mkdir(parents=True, exist_ok=True)
    html_file.write_text("<!doctype html><html><body>Archify OK</body></html>", encoding="utf-8")

    r_comp = client.post(
        f"/api/plugins/todo-issues/issues/{issue_id}/diagram/complete",
        json={"status": "ready", "diagram_type": "architecture", "diagram_path": str(html_file)},
    )
    assert r_comp.status_code == 200
    assert r_comp.json()["diagram_status"] == "ready"
    assert r_comp.json()["diagram_type"] == "architecture"

    # 4. Pre-existing diagram on disk in sidecar/diagrams/<issue_id>/ is auto-reconciled & linked
    r_create2 = client.post(
        "/api/plugins/todo-issues/issues",
        json={"title": "Issue with pre-existing diagram folder on disk"},
    )
    assert r_create2.status_code == 201
    issue2_id = r_create2.json()["id"]
    assert r_create2.json()["diagram_status"] == "none"

    preexisting_dir = diagrams_dir / issue2_id
    preexisting_dir.mkdir(parents=True, exist_ok=True)
    (preexisting_dir / "candidate.json").write_text(
        json.dumps({"meta": {"type": "sequence"}}), encoding="utf-8"
    )
    (preexisting_dir / "diagram.html").write_text(
        "<!doctype html><html><body>Preexisting Diagram</body></html>", encoding="utf-8"
    )

    r_detail2 = client.get(f"/api/plugins/todo-issues/issues/{issue2_id}")
    assert r_detail2.status_code == 200
    det2 = r_detail2.json()["issue"]
    assert det2["diagram_status"] == "ready"
    assert det2["diagram_type"] == "sequence"

    # Fetch diagram status & HTML
    r_status = client.get(f"/api/plugins/todo-issues/issues/{issue_id}/diagram/status")
    assert r_status.status_code == 200
    assert r_status.json()["diagram_url"] == f"/api/plugins/todo-issues/issues/{issue_id}/diagram"

    r_html = client.get(f"/api/plugins/todo-issues/issues/{issue_id}/diagram")
    assert r_html.status_code == 200
    assert "Archify OK" in r_html.text

    # Path traversal attempt in callback is rejected (marked failed)
    evil_file = tmp_path / "secret.html"
    evil_file.write_text("SECRET", encoding="utf-8")
    r_evil = client.post(
        f"/api/plugins/todo-issues/issues/{issue_id}/diagram/complete",
        json={"status": "ready", "diagram_path": str(evil_file)},
    )
    assert r_evil.status_code == 200
    assert r_evil.json()["diagram_status"] == "failed"

    # Deleting the issue cleans up its diagram directory
    r_del = client.delete(f"/api/plugins/todo-issues/issues/{issue_id}")
    assert r_del.status_code == 200
    assert not (diagrams_dir / issue_id).exists()


def test_daemon_tick_does_not_auto_dispatch_diagrams_and_ipc_handles_on_demand(tmp_path: Path):
    from sidecar.daemon import TodoIssuesDaemon

    repo = IssueRepository(tmp_path / "issues.db")
    cfg_file = tmp_path / "config.json"
    state_file = tmp_path / "state.json"
    save_sidecar_config(
        models.SidecarConfig(
            active_project=str(tmp_path),
            max_concurrent_diagrams=1,
            post_pr_hooks_enabled=False,
            spec_watch_enabled=False,
        ),
        cfg_file,
    )
    runner = StubRunner()
    wf = WorkflowOrchestrator(
        repo,
        command_runner=runner,
        binary_resolver=lambda: "/usr/local/bin/agentapi",
    )
    diag = DiagramOrchestrator(
        repo,
        workflow_orchestrator=wf,
        diagrams_dir=tmp_path / "diagrams",
        command_runner=runner,
        binary_resolver=lambda: "/usr/local/bin/agentapi",
    )
    daemon = TodoIssuesDaemon(
        repo=repo,
        orchestrator=wf,
        diagram_orchestrator=diag,
        config_path=cfg_file,
        state_path=state_file,
    )

    iss1 = repo.create_issue(models.IssueCreateRequest(title="First issue"))
    iss2 = repo.create_issue(models.IssueCreateRequest(title="Second issue"))

    # Tick never automatically dispatches diagrams
    asyncio.run(daemon.tick())
    assert repo.count_generating_diagrams() == 0
    assert len(runner.calls) == 0

    # IPC generate_diagram with explicit issue_id dispatches on demand
    ipc_res = asyncio.run(
        daemon.handle_ipc({"action": "generate_diagram", "payload": {"issue_id": iss1.id, "force": True}})
    )
    assert ipc_res.dispatched is True
    assert repo.get_issue(iss1.id).diagram_status == models.DiagramStatus.GENERATING
    assert repo.get_issue(iss2.id).diagram_status == models.DiagramStatus.NONE


def test_redesigned_drawer_top_deck_and_inline_diagram_dom_elements():
    html_path = PLUGIN_DIR / "web" / "index.html"
    css_path = PLUGIN_DIR / "web" / "style.css"
    js_path = PLUGIN_DIR / "web" / "app.js"

    html = html_path.read_text(encoding="utf-8")
    css = css_path.read_text(encoding="utf-8")
    js = js_path.read_text(encoding="utf-8")

    for expected_id in (
        'id="actionDrawer"',
        'id="drawerModelSelect"',
        'id="drawerStopPhaseSelect"',
        'id="drawerStatusSelect"',
        'id="drawerPrioritySelect"',
        'id="drawerAutoQueueCheck"',
        'id="drawerDiagramCard"',
        'id="drawerDiagramTypeSelect"',
        'id="btnRegenerateDiagram"',
        'id="btnViewDiagram"',
        'id="linkOpenDiagram"',
        'id="drawerInlineDiagramBox"',
        'id="drawerInlineDiagramIframe"',
        'id="linkInlineDiagramFull"',
    ):
        assert expected_id in html, f"Missing {expected_id} in web/index.html"

    assert "Explain with Archify" in html
    assert "Explain with Archify" in js
    assert ".ti-inline-diagram-box" in css
    assert ".ti-btn-archify" in css


def test_full_height_board_and_issue_detail_modal_dom_contract():
    html_path = PLUGIN_DIR / "web" / "index.html"
    css_path = PLUGIN_DIR / "web" / "style.css"
    js_path = PLUGIN_DIR / "web" / "app.js"

    html = html_path.read_text(encoding="utf-8")
    css = css_path.read_text(encoding="utf-8")
    js = js_path.read_text(encoding="utf-8")

    # Issue details live inside a full-screen modal rather than an inline rightmost column
    assert 'id="issueDetailModal"' in html
    assert 'id="btnCloseDetailModal"' in html
    assert '<aside class="ti-detail-drawer"' not in html
    assert ".ti-modal-card.ti-detail-modal-card" in css
    assert "width: min(95vw, 1680px);" in css
    assert ".ti-drawer-body.ti-detail-modal-body" in css
    assert "flex: 1 1 0;" in css

    # Full-height viewport board layout & collapsed dock height default (48px)
    assert "--ti-dock-height: 48px;" in css
    assert "dockEl.classList.contains('collapsed') ? 48 : lastExpandedHeight" in js

    # Card & List item Details trigger buttons
    assert js.count('data-card-action="details"') >= 2
    assert "function openIssueDetailModal(" in js
    assert "function closeIssueDetailModal()" in js

    # Rich markdown card description snippet with 4-line clamp & compact font
    assert "function renderCardSnippet(" in js
    assert "renderCardSnippet(iss.description)" in js
    assert "-webkit-line-clamp: 4;" in css
    assert "font-size: 10.5px;" in css


def test_is_runnable_agentapi_skips_stale_wrapper(tmp_path: Path):
    from todo_issues_core.workflow import is_runnable_agentapi

    stale = tmp_path / "stale_agentapi"
    stale.write_text('#!/bin/sh\nexec "/nonexistent/path/language_server_linux_x64" agentapi "$@"\n', encoding="utf-8")
    stale.chmod(0o755)
    assert is_runnable_agentapi(stale) is False

    real_target = tmp_path / "agy"
    real_target.write_text("#!/bin/sh\nexit 0\n", encoding="utf-8")
    real_target.chmod(0o755)

    valid = tmp_path / "valid_agentapi"
    valid.write_text(f'#!/bin/sh\nexec "{real_target}" agentapi "$@"\n', encoding="utf-8")
    valid.chmod(0o755)
    assert is_runnable_agentapi(valid) is True


def test_status_reports_stopped_when_ipc_socket_is_stale(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    import importlib
    import api as todo_api

    importlib.reload(todo_api)
    repo = IssueRepository(tmp_path / "issues.db")
    cfg_file = tmp_path / "config.json"
    state_file = tmp_path / "state.json"
    stale_sock = tmp_path / "ipc.sock"
    stale_sock.write_text("", encoding="utf-8")  # Stale file with no listening daemon
    missing_pid = tmp_path / "todo-issues.pid"

    save_sidecar_config(models.SidecarConfig(active_project=str(tmp_path)), cfg_file)
    # Simulate stale state.json that previously recorded RUNNING
    state_file.write_text(models.SidecarState(status="RUNNING").model_dump_json(), encoding="utf-8")

    monkeypatch.setattr(todo_api, "repo", repo)
    monkeypatch.setattr(todo_api, "orchestrator", WorkflowOrchestrator(repo))
    monkeypatch.setattr(todo_api, "CONFIG_FILE", cfg_file)
    monkeypatch.setattr(todo_api, "STATE_FILE", state_file)
    monkeypatch.setattr(todo_api, "IPC_SOCKET", stale_sock)
    monkeypatch.setattr(todo_api, "PID_FILE", missing_pid)

    app = FastAPI()
    app.include_router(todo_api.router, prefix="/api/plugins/todo-issues")
    client = TestClient(app)

    res = client.get("/api/plugins/todo-issues/status")
    assert res.status_code == 200
    body = res.json()
    assert body["daemon_running"] is False
    assert body["ipc_socket_exists"] is False
    assert body["state"]["status"] == "STOPPED"


def test_inspect_stage_state_ignores_recoverable_generic_tool_error(tmp_path: Path):
    repo = IssueRepository(tmp_path / "issues.db")
    brain_dir = tmp_path / "brain"
    wf = WorkflowOrchestrator(
        repo,
        brain_dirs=[brain_dir],
        idle_grace_seconds=0.0,
    )
    cid = str(uuid.uuid4())
    _write_transcript(
        brain_dir,
        cid,
        [
            {
                "step_index": 35,
                "source": "MODEL",
                "type": "GENERIC",
                "status": "ERROR",
                "content": "Encountered error in step execution: file does not exist",
            }
        ],
    )
    state, step, detail = wf._inspect_stage_state(cid, -1)
    assert state == "running"
    assert step == 35
    assert detail is None


def _init_git_repo(repo_dir: Path) -> Path:
    import subprocess

    repo_dir.mkdir(parents=True, exist_ok=True)
    subprocess.run(["git", "init"], cwd=str(repo_dir), check=True, capture_output=True)
    subprocess.run(["git", "config", "user.name", "Test User"], cwd=str(repo_dir), check=True)
    subprocess.run(["git", "config", "user.email", "test@example.com"], cwd=str(repo_dir), check=True)
    (repo_dir / "README.md").write_text("# Test Repo\n", encoding="utf-8")
    subprocess.run(["git", "add", "README.md"], cwd=str(repo_dir), check=True)
    subprocess.run(["git", "commit", "-m", "initial commit"], cwd=str(repo_dir), check=True)
    return repo_dir


def test_concurrent_issues_provision_isolated_git_worktrees_by_default(tmp_path: Path):
    repo_dir = _init_git_repo(tmp_path / "git_project")
    repo = IssueRepository(tmp_path / "issues.db")
    runner = StubRunner()
    wf = WorkflowOrchestrator(
        repo,
        command_runner=runner,
        binary_resolver=lambda: "/usr/local/bin/agentapi",
        max_concurrent_per_project=3,
        use_worktrees=True,
        validity_check_enabled=False,
    )

    iss1 = repo.create_issue(
        models.IssueCreateRequest(
            title="Build billing adapter",
            project_path=str(repo_dir),
            status=models.IssueStatus.READY,
        )
    )
    iss2 = repo.create_issue(
        models.IssueCreateRequest(
            title="Build notification service",
            project_path=str(repo_dir),
            status=models.IssueStatus.READY,
        )
    )

    # Start both issues concurrently in the same git project
    res1 = wf.start_issue(iss1.id)
    res2 = wf.start_issue(iss2.id)

    assert res1.dispatched is True
    assert res2.dispatched is True
    assert len(runner.calls) == 2

    reloaded1 = repo.get_issue(iss1.id)
    reloaded2 = repo.get_issue(iss2.id)
    assert reloaded1.worktree_path is not None
    assert reloaded2.worktree_path is not None
    assert reloaded1.worktree_path != reloaded2.worktree_path
    assert Path(reloaded1.worktree_path).is_dir()
    assert Path(reloaded2.worktree_path).is_dir()
    assert reloaded1.branch_name.startswith("feature/iss-001-")
    assert reloaded2.branch_name.startswith("feature/iss-002-")

    # Each agentapi conversation was launched with cwd set to its own isolated worktree
    _, cwd1, _ = runner.calls[0]
    _, cwd2, _ = runner.calls[1]
    assert cwd1 == reloaded1.worktree_path
    assert cwd2 == reloaded2.worktree_path

    # .git/info/exclude in main repo excludes .worktrees/
    exclude_text = (repo_dir / ".git" / "info" / "exclude").read_text(encoding="utf-8")
    assert ".worktrees/" in exclude_text

    # Cleanup removes worktree directory
    assert wf.cleanup_issue_worktree(str(repo_dir), reloaded1.worktree_path) is True
    assert not Path(reloaded1.worktree_path).exists()


def test_deferred_worktree_provisioned_only_after_validity_passes(tmp_path: Path):
    repo_dir = _init_git_repo(tmp_path / "git_project_val")
    brain_dir = tmp_path / "brain"
    brain_dir.mkdir(parents=True)
    repo = IssueRepository(tmp_path / "issues.db")
    runner = StubRunner()
    wf = WorkflowOrchestrator(
        repo,
        command_runner=runner,
        binary_resolver=lambda: "/usr/local/bin/agentapi",
        brain_dirs=[brain_dir],
        idle_grace_seconds=0.0,
        max_concurrent_per_project=3,
        use_worktrees=True,
        validity_check_enabled=True,
    )

    iss = repo.create_issue(
        models.IssueCreateRequest(
            title="Deferred worktree feature",
            project_path=str(repo_dir),
            status=models.IssueStatus.READY,
        )
    )

    # Stage 0 (validity check) runs read-only in repo_dir without creating a worktree
    res = wf.start_issue(iss.id)
    assert res.dispatched is True
    reloaded = repo.get_issue(iss.id)
    assert reloaded.current_stage == models.RunStage.VALIDATING
    assert reloaded.worktree_path is None
    assert runner.calls[0][1] == str(repo_dir)

    # Once Stage 0 returns valid, Stage 1 (/new) provisions the isolated worktree
    cid = reloaded.conversation_id
    log_dir = brain_dir / cid / ".system_generated" / "logs"
    log_dir.mkdir(parents=True, exist_ok=True)
    (log_dir / "transcript.jsonl").write_text(
        json.dumps(
            {
                "step_index": 1,
                "source": "MODEL",
                "type": "PLANNER_RESPONSE",
                "status": "DONE",
                "content": '```json\n{"verdict": "valid", "rationale": "Still needed", "evidence": ["README.md"]}\n```',
                "tool_calls": [],
            }
        )
        + "\n",
        encoding="utf-8",
    )

    transitions = wf.advance_active_runs()
    assert len(transitions) == 1
    reloaded_after = repo.get_issue(iss.id)
    assert reloaded_after.current_stage == models.RunStage.NEW
    assert reloaded_after.worktree_path is not None
    assert Path(reloaded_after.worktree_path).is_dir()
    assert runner.calls[1][1] == reloaded_after.worktree_path
    assert wf.cleanup_issue_worktree(str(repo_dir), reloaded_after.worktree_path) is True


def test_modal_close_backdrop_and_iframe_escape_contract():
    js = (PLUGIN_DIR / "web" / "app.js").read_text(encoding="utf-8")
    css = (PLUGIN_DIR / "web" / "style.css").read_text(encoding="utf-8")

    # All four modals share backdrop-click dismissal
    for modal_id, close_fn in [
        ("issueDetailModal", "closeIssueDetailModal"),
        ("diagramModal", "closeDiagramModal"),
        ("issueModal", "closeIssueModal"),
        ("configModal", "closeConfigModal"),
    ]:
        assert f"bindBackdropClose('{modal_id}', {close_fn})" in js

    # Both same-origin Archify iframes forward Escape to the parent modal stack
    assert "bindIframeEscapeForwarding('drawerInlineDiagramIframe')" in js
    assert "bindIframeEscapeForwarding('diagramIframe')" in js

    # UI event bindings run before GravitronUI TopBar/LiveTranscript initialization
    bind_idx = js.index("bindUiEvents();")
    topbar_idx = js.index("initTopBar();")
    assert bind_idx < topbar_idx

    # Close button has explicit stacking and hit-area sizing
    assert ".ti-modal-close" in css
    assert ".ti-modal-close:hover" in css
