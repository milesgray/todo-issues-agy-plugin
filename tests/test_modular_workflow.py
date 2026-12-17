#!/usr/bin/env python3
"""Tests for modular WorkflowSettings, external-plugin decoupling, and standalone sidecar server."""

from __future__ import annotations

from pathlib import Path
from typing import List, Optional

from fastapi.testclient import TestClient

import api as todo_api
from sidecar import models
from sidecar.server import create_app
from todo_issues_core.diagram_orchestrator import DiagramOrchestrator
from todo_issues_core.storage import IssueRepository
from todo_issues_core.workflow import (
    CommandResult,
    WorkflowOrchestrator,
    build_closeout_prompt,
    build_full_flow_prompt,
    build_new_command_prompt,
)


def test_workflow_settings_defaults_and_partial_config_patch(tmp_path: Path, monkeypatch):
    cfg_path = tmp_path / "config.json"
    state_path = tmp_path / "state.json"
    monkeypatch.setattr(todo_api, "CONFIG_FILE", cfg_path)
    monkeypatch.setattr(todo_api, "STATE_FILE", state_path)

    client = TestClient(create_app())
    res = client.patch(
        "/api/plugins/todo-issues/config",
        json={
            "workflow": {
                "stage1_enabled": False,
                "stage1_command": "/custom-plan",
                "stage2_command": "/custom-exec",
                "stage3_verify_command": "",
                "stage3_review_command": "",
                "discovery_tool": "none",
                "archify_enabled": False,
                "external_skill_overrides": {"proceed": "/my-proceed"},
            }
        },
    )
    assert res.status_code == 200
    wf = res.json()["workflow"]
    assert wf["stage1_enabled"] is False
    assert wf["stage1_command"] == "/custom-plan"
    assert wf["stage2_command"] == "/custom-exec"
    assert wf["stage3_verify_command"] is None
    assert wf["stage3_review_command"] is None
    assert wf["discovery_tool"] == "none"
    assert wf["archify_enabled"] is False
    assert wf["external_skill_overrides"] == {"proceed": "/my-proceed"}


def test_prompt_builders_honor_custom_workflows_and_omit_disabled_steps(tmp_path: Path):
    custom_s2 = tmp_path / "custom_stage2.md"
    custom_s2.write_text("---\nname: custom-s2\n---\n\nRun custom Stage 2 steps.", encoding="utf-8")

    wf = models.WorkflowSettings(
        stage1_command="/my-plan",
        stage2_skill_path=str(custom_s2),
        stage3_verify_command=None,
        stage3_review_command=None,
        stage3_address_command=None,
        discovery_tool=models.DiscoveryToolChoice.NONE,
        external_skill_overrides={"test": "/my-test"},
    )
    issue = models.Issue(id="ISS-001", title="Modular test", description="Test body")
    run = models.WorkflowRun(id="run-1", issue_id="ISS-001", project_path=str(tmp_path))

    p1 = build_new_command_prompt(issue, workflow=wf)
    assert p1.startswith("/my-plan ISS-001: Modular test")
    assert "Codebase Discovery:" not in p1
    assert "`test` -> `/my-test`" in p1

    p2 = build_full_flow_prompt(models.FlowStopPhase.FULL, use_swarm=False, issue=issue, workflow=wf)
    assert "Run custom Stage 2 steps." in p2
    assert "`test` -> `/my-test`" in p2

    p3 = build_closeout_prompt(issue, run, workflow=wf)
    assert "/verify" not in p3
    assert "/review" not in p3
    assert "/save-todo" in p3
    assert "/merge-todo" in p3
    assert "/home/miles/.gemini/config/plugins/" not in p3


def test_orchestrator_skips_stage1_when_disabled(tmp_path: Path):
    repo = IssueRepository(tmp_path / "issues.db")
    issue = repo.create_issue(
        models.IssueCreateRequest(title="Direct Stage 2", status=models.IssueStatus.READY),
        default_project=str(tmp_path),
    )
    recorded: List[List[str]] = []

    def fake_runner(cmd: List[str], cwd: Optional[str], timeout: int) -> CommandResult:
        recorded.append(list(cmd))
        return CommandResult(returncode=0, stdout="11111111-2222-3333-4444-555555555555", stderr="")

    wf = models.WorkflowSettings(stage1_enabled=False, stage2_command="/custom-flow")
    orch = WorkflowOrchestrator(
        repo,
        command_runner=fake_runner,
        binary_resolver=lambda: "/usr/bin/agentapi",
        brain_dirs=[tmp_path / "brain"],
        use_worktrees=False,
        validity_check_enabled=False,
        workflow_settings=wf,
    )
    res = orch.start_issue(issue.id, use_swarm=False)
    assert res.dispatched is True
    assert res.run is not None
    assert res.run.stage == models.RunStage.FULL_FLOW
    assert res.issue is not None
    assert res.issue.status == models.IssueStatus.IMPLEMENTING
    assert "/custom-flow" in recorded[0][-1]


def test_diagram_orchestrator_respects_archify_disabled(tmp_path: Path):
    repo = IssueRepository(tmp_path / "issues.db")
    issue = repo.create_issue(
        models.IssueCreateRequest(title="No diagram", status=models.IssueStatus.READY),
        default_project=str(tmp_path),
    )
    diag = DiagramOrchestrator(repo, diagrams_dir=tmp_path / "diagrams", binary_resolver=lambda: "/usr/bin/agentapi")
    res = diag.dispatch_diagram(issue.id, archify_enabled=False)
    assert res.status == "disabled"
    assert res.dispatched is False


def test_standalone_server_routes_and_sidecar_token_auth():
    app = create_app(require_sidecar_token="secret-tok")
    client = TestClient(app)

    r_root = client.get("/")
    assert r_root.status_code == 200
    assert "Todo Issues" in r_root.text

    r_preload = client.get("/preload.js")
    assert r_preload.status_code == 200

    r_proj = client.get("/api/plugins/todo-issues/projects")
    assert r_proj.status_code == 200
    assert "projects" in r_proj.json()

    r_rt = client.get("/api/plugins/todo-issues/runtime-info")
    assert r_rt.status_code == 200
    assert "web_url" in r_rt.json()

    r_unauth = client.post("/api/plugins/todo-issues/stop")
    assert r_unauth.status_code == 401

    r_auth = client.post("/api/plugins/todo-issues/stop", headers={"X-Sidecar-Token": "secret-tok"})
    assert r_auth.status_code == 200
