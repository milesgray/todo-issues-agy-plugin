#!/usr/bin/env python3
"""
Comprehensive Automated Test Suite for the Todo Issues (todo-issues) Enriched Gravitron Plugin.
Verifies:
1. Pydantic v2 data models & defensive backward compatibility.
2. SQLite WAL repository CRUD, priority ordering, and project scoping.
3. Two-stage (/new -> /full-flow) sequential workflow chaining in a single conversation.
4. Fail-fast gate: Stage 1 (/new) error aborts Stage 2 (/full-flow).
5. Single-concurrency enforcement per project and sequential Auto-Queue pickup.
6. Live conversation steering, cancellation, retry, and FastAPI router endpoints.
"""

from __future__ import annotations

import json
import sys
import tempfile
import unittest
from pathlib import Path

from fastapi import FastAPI
from fastapi.testclient import TestClient

PLUGIN_DIR = Path(__file__).resolve().parent.parent
REPO_ROOT = PLUGIN_DIR.parent.parent
for p in (PLUGIN_DIR, REPO_ROOT):
    if str(p) not in sys.path:
        sys.path.insert(0, str(p))

from todo_issues_core import (
    load_models_module,
    load_sidecar_config,
    load_sidecar_state,
    models,
    save_sidecar_config,
    save_sidecar_state,
)
from todo_issues_core.storage import IssueRepository
from todo_issues_core.workflow import (
    NO_ARCHIFY_DIRECTIVE,
    SIGMAP_DISCOVERY_DIRECTIVE,
    CommandResult,
    WorkflowOrchestrator,
    build_full_flow_prompt,
    build_new_command_prompt,
    build_validity_check_prompt,
    infer_optimal_stop_phase,
    parse_validity_check_result,
    resolve_live_antigravity_env,
)
import api as todo_api
from sidecar.daemon import TodoIssuesDaemon


class TestTodoIssuesModels(unittest.TestCase):
    """Validates Pydantic v2 strictness and defensive extra='ignore' compatibility."""

    def test_models_extra_fields_ignored(self):
        raw = {
            "id": "ISS-042",
            "title": "Test defensive parsing",
            "status": "ready",
            "priority": "high",
            "unknown_future_field": {"nested": True},
        }
        iss = models.Issue.model_validate(raw)
        self.assertEqual(iss.id, "ISS-042")
        self.assertEqual(iss.status, models.IssueStatus.READY)
        self.assertEqual(iss.priority, models.IssuePriority.HIGH)

    def test_sidecar_config_and_state_round_trip(self):
        with tempfile.TemporaryDirectory() as tmp:
            cfg_path = Path(tmp) / "config.json"
            state_path = Path(tmp) / "state.json"

            cfg = models.SidecarConfig(
                enabled=True,
                active_project="/tmp/proj",
                poll_interval_seconds=10,
                auto_queue_enabled=True,
                default_model=models.ModelTierChoice.PRO,
                default_stop_phase=models.FlowStopPhase.PHASE_2,
            )
            self.assertTrue(models.SidecarConfig().use_swarm)
            self.assertTrue(cfg.use_swarm)
            self.assertTrue(save_sidecar_config(cfg, cfg_path))
            loaded_cfg = load_sidecar_config(cfg_path)
            self.assertEqual(loaded_cfg.active_project, "/tmp/proj")
            self.assertTrue(loaded_cfg.auto_queue_enabled)
            self.assertEqual(loaded_cfg.default_model, models.ModelTierChoice.PRO)
            self.assertTrue(loaded_cfg.use_swarm)

            st = models.SidecarState(status="RUNNING", active_project="/tmp/proj", cycle_count=7)
            self.assertTrue(save_sidecar_state(st, state_path))
            loaded_st = load_sidecar_state(state_path)
            self.assertEqual(loaded_st.status, "RUNNING")
            self.assertEqual(loaded_st.cycle_count, 7)


class TestIssueRepository(unittest.TestCase):
    """Validates SQLite WAL persistence, sequential IDs, filtering, and priority queue ordering."""

    def setUp(self):
        self.tmp_dir = tempfile.TemporaryDirectory()
        self.db_path = Path(self.tmp_dir.name) / "test_issues.db"
        self.repo = IssueRepository(self.db_path)

    def tearDown(self):
        self.tmp_dir.cleanup()

    def test_crud_and_priority_auto_queue_ordering(self):
        low = self.repo.create_issue(
            models.IssueCreateRequest(
                title="Low priority cleanup",
                priority=models.IssuePriority.LOW,
                status=models.IssueStatus.READY,
            ),
            default_project="/repo/a",
        )
        crit = self.repo.create_issue(
            models.IssueCreateRequest(
                title="Critical production fix",
                priority=models.IssuePriority.CRITICAL,
                status=models.IssueStatus.READY,
                acceptance_criteria=["Zero regressions", "Tests added"],
                labels=["urgent", "backend"],
            ),
            default_project="/repo/a",
        )
        other_proj = self.repo.create_issue(
            models.IssueCreateRequest(
                title="Other project task",
                priority=models.IssuePriority.CRITICAL,
                status=models.IssueStatus.READY,
            ),
            default_project="/repo/b",
        )

        self.assertEqual(low.id, "ISS-001")
        self.assertEqual(crit.id, "ISS-002")
        self.assertEqual(other_proj.id, "ISS-003")

        # Project-scoped query only returns /repo/a issues
        repo_a_issues = self.repo.list_issues(project_path="/repo/a")
        self.assertEqual([i.id for i in repo_a_issues], ["ISS-002", "ISS-001"])

        # Auto-queue picks critical issue first for /repo/a
        picked = self.repo.pick_next_ready_issue("/repo/a")
        self.assertIsNotNone(picked)
        self.assertEqual(picked.id, "ISS-002")

        # Update issue
        updated = self.repo.update_issue(
            low.id,
            models.IssueUpdateRequest(
                title="Updated title",
                status=models.IssueStatus.DONE,
            ),
        )
        self.assertEqual(updated.title, "Updated title")
        self.assertEqual(updated.status, models.IssueStatus.DONE)
        self.assertIsNotNone(updated.completed_at)

        events = self.repo.list_events(low.id)
        self.assertEqual(len(events), 2)
        self.assertEqual(events[0].event_type, "created")
        self.assertEqual(events[1].event_type, "status_changed")


class TestTwoStageWorkflowOrchestration(unittest.TestCase):
    """Validates two-stage (/new -> /full-flow) execution, fail-fast gating, steering, and auto-queue."""

    def setUp(self):
        self.tmp_dir = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp_dir.name)
        self.project_dir = self.root / "sample_repo"
        self.project_dir.mkdir(parents=True)
        self.brain_dir = self.root / "brain"
        self.brain_dir.mkdir(parents=True)

        self.db_path = self.root / "issues.db"
        self.repo = IssueRepository(self.db_path)
        self.recorded_commands = []
        self.next_cid = "11111111-2222-3333-4444-555555555555"
        self.next_returncode = 0

        def fake_runner(cmd, cwd, timeout):
            self.recorded_commands.append((cmd, cwd))
            if self.next_returncode != 0:
                return CommandResult(returncode=self.next_returncode, stderr="Simulated CLI failure")
            if "new-conversation" in cmd:
                return CommandResult(
                    returncode=0,
                    stdout=f"Created conversation {self.next_cid}",
                )
            return CommandResult(returncode=0, stdout="Message delivered")

        self.orchestrator = WorkflowOrchestrator(
            self.repo,
            command_runner=fake_runner,
            binary_resolver=lambda: "/usr/local/bin/agentapi",
            brain_dirs=[self.brain_dir],
            idle_grace_seconds=0.0,
            validity_check_enabled=False,
        )

    def tearDown(self):
        self.tmp_dir.cleanup()

    def _write_transcript(self, cid: str, steps: list[dict]) -> Path:
        log_dir = self.brain_dir / cid / ".system_generated" / "logs"
        log_dir.mkdir(parents=True, exist_ok=True)
        path = log_dir / "transcript.jsonl"
        path.write_text("\n".join(json.dumps(s) for s in steps) + "\n", encoding="utf-8")
        return path

    def test_happy_path_two_stage_new_then_full_flow(self):
        issue = self.repo.create_issue(
            models.IssueCreateRequest(
                title="Implement webhook signature verification",
                description="Verify HMAC-SHA256 header on incoming webhooks.",
                acceptance_criteria=["Reject invalid signatures with 401"],
                priority=models.IssuePriority.HIGH,
                status=models.IssueStatus.READY,
                project_path=str(self.project_dir),
                model_tier=models.ModelTierChoice.PRO,
                stop_phase=models.FlowStopPhase.PHASE_2,
            )
        )

        # 1. Start Stage 1 (/new)
        start_res = self.orchestrator.start_issue(issue.id)
        self.assertEqual(start_res.status, "ok")
        self.assertTrue(start_res.dispatched)
        self.assertEqual(len(self.recorded_commands), 1)
        cmd_stage1, cwd_stage1 = self.recorded_commands[0]
        self.assertIn("new-conversation", cmd_stage1)
        self.assertIn("--model=pro", cmd_stage1)
        self.assertTrue(any(arg.startswith("/new ISS-001:") for arg in cmd_stage1))
        self.assertEqual(cwd_stage1, str(self.project_dir))

        iss_planning = self.repo.get_issue(issue.id)
        self.assertEqual(iss_planning.status, models.IssueStatus.PLANNING)
        self.assertEqual(iss_planning.current_stage, models.RunStage.NEW)
        self.assertEqual(iss_planning.conversation_id, self.next_cid)

        # 2. Enforce 1 active issue per project
        second_issue = self.repo.create_issue(
            models.IssueCreateRequest(
                title="Second concurrent task",
                status=models.IssueStatus.READY,
                project_path=str(self.project_dir),
            )
        )
        blocked_res = self.orchestrator.start_issue(second_issue.id)
        self.assertEqual(blocked_res.status, "error")
        self.assertIn("Only 1 active issue per project", blocked_res.message)

        # 3. Write Stage 1 completion to transcript.jsonl -> advance_active_runs chains Stage 2 (/swarm /full-flow-todo 2)
        self._write_transcript(
            self.next_cid,
            [
                {
                    "step_index": 1,
                    "source": "USER_EXPLICIT",
                    "type": "USER_INPUT",
                    "status": "DONE",
                    "content": "/new ISS-001: Implement webhook signature verification",
                },
                {
                    "step_index": 2,
                    "source": "MODEL",
                    "type": "PLANNER_RESPONSE",
                    "status": "DONE",
                    "content": "Feature branch and .agents/plans/webhook-sig/handoff.md created.",
                    "tool_calls": [],
                },
            ],
        )

        transitions = self.orchestrator.advance_active_runs()
        self.assertEqual(len(transitions), 1)
        self.assertIn("Stage 2 (/swarm /full-flow-todo 2)", transitions[0])
        self.assertEqual(len(self.recorded_commands), 2)
        cmd_stage2, _ = self.recorded_commands[1]
        self.assertIn("new-conversation", cmd_stage2)
        self.assertIn("Requested Mode / Stop Phase: `2`", cmd_stage2[-1])
        self.assertIn("[proceed](slashCommand;proceed)", cmd_stage2[-1])
        self.assertIn("Handoff to Stage 3", cmd_stage2[-1])
        self.assertNotIn("[archify explainer: off]", cmd_stage2[-1])

        iss_impl = self.repo.get_issue(issue.id)
        self.assertEqual(iss_impl.status, models.IssueStatus.IMPLEMENTING)
        self.assertEqual(iss_impl.current_stage, models.RunStage.FULL_FLOW)

        # 4. Send live steering message during Stage 2
        steer_res = self.orchestrator.steer_issue(issue.id, "Also support X-Hub-Signature-256 header")
        self.assertEqual(steer_res.status, "ok")
        self.assertEqual(len(self.recorded_commands), 3)
        self.assertEqual(self.recorded_commands[2][0][-1], "Also support X-Hub-Signature-256 header")

        # 5. Write Stage 2 completion to transcript.jsonl -> advance_active_runs marks issue DONE
        self._write_transcript(
            self.next_cid,
            [
                {
                    "step_index": 1,
                    "source": "USER_EXPLICIT",
                    "type": "USER_INPUT",
                    "status": "DONE",
                    "content": "/new ISS-001",
                },
                {
                    "step_index": 2,
                    "source": "MODEL",
                    "type": "PLANNER_RESPONSE",
                    "status": "DONE",
                    "content": "Plan ready.",
                    "tool_calls": [],
                },
                {
                    "step_index": 3,
                    "source": "USER_EXPLICIT",
                    "type": "USER_INPUT",
                    "status": "DONE",
                    "content": "/swarm Execute Stage 2 (`/full-flow-todo 2`)",
                },
                {
                    "step_index": 4,
                    "source": "MODEL",
                    "type": "PLANNER_RESPONSE",
                    "status": "DONE",
                    "content": "Phase 2 implementation and code review completed.",
                    "tool_calls": [],
                },
            ],
        )

        transitions_done = self.orchestrator.advance_active_runs()
        self.assertEqual(transitions_done, [f"{issue.id}: completed"])
        iss_done = self.repo.get_issue(issue.id)
        self.assertEqual(iss_done.status, models.IssueStatus.DONE)
        self.assertIsNotNone(iss_done.completed_at)

    def test_stage1_error_aborts_stage2_full_flow(self):
        issue = self.repo.create_issue(
            models.IssueCreateRequest(
                title="Broken spec feature",
                status=models.IssueStatus.READY,
                project_path=str(self.project_dir),
            )
        )
        self.orchestrator.start_issue(issue.id)
        self.assertEqual(len(self.recorded_commands), 1)

        # Stage 1 encounters an ERROR step in transcript
        self._write_transcript(
            self.next_cid,
            [
                {
                    "step_index": 1,
                    "source": "MODEL",
                    "type": "PLANNER_RESPONSE",
                    "status": "ERROR",
                    "content": "Fatal conflict in specification review.",
                }
            ],
        )

        transitions = self.orchestrator.advance_active_runs()
        self.assertEqual(len(transitions), 1)
        self.assertIn("failed (Stage 1 (/new))", transitions[0])
        # Verify Stage 2 (/full-flow) was NEVER called
        self.assertEqual(len(self.recorded_commands), 1)

        failed_issue = self.repo.get_issue(issue.id)
        self.assertEqual(failed_issue.status, models.IssueStatus.FAILED)
        self.assertIn("aborted Stage 2 (/full-flow)", failed_issue.last_error)

        # Retry resets to READY
        retry_res = self.orchestrator.retry_issue(issue.id)
        self.assertEqual(retry_res.status, "ok")
        retried_issue = self.repo.get_issue(issue.id)
        self.assertEqual(retried_issue.status, models.IssueStatus.READY)
        self.assertIsNone(retried_issue.last_error)

    def test_stage1_to_stage2_chaining_use_swarm_true_and_false(self):
        # 1. Default use_swarm=True chains Stage 1 -> Stage 2 with /swarm + /full-flow-todo
        iss_swarm = self.repo.create_issue(
            models.IssueCreateRequest(
                title="Swarm Stage 2 chaining check",
                status=models.IssueStatus.READY,
                project_path=str(self.project_dir),
                stop_phase=models.FlowStopPhase.FULL,
            )
        )
        self.orchestrator.start_issue(iss_swarm.id)
        self._write_transcript(
            self.next_cid,
            [
                {
                    "step_index": 1,
                    "source": "MODEL",
                    "type": "PLANNER_RESPONSE",
                    "status": "DONE",
                    "content": "Stage 1 plan done.",
                    "tool_calls": [],
                }
            ],
        )
        transitions_swarm = self.orchestrator.advance_active_runs()
        self.assertEqual(len(transitions_swarm), 1)
        self.assertIn("Stage 2 (/swarm /full-flow-todo full)", transitions_swarm[0])
        stage2_prompt_swarm = self.recorded_commands[-1][0][-1]
        self.assertIn("[proceed](slashCommand;proceed)", stage2_prompt_swarm)
        self.assertIn("Handoff to Stage 3", stage2_prompt_swarm)
        self.assertNotIn("[archify explainer: off]", stage2_prompt_swarm)

        # Cancel first issue so the single-active-issue guard allows starting a second one
        self.orchestrator.cancel_issue(iss_swarm.id)

        # 2. Explicit use_swarm=False chains Stage 1 -> Stage 2 with legacy /full-flow
        iss_legacy = self.repo.create_issue(
            models.IssueCreateRequest(
                title="Legacy Stage 2 chaining check",
                status=models.IssueStatus.READY,
                project_path=str(self.project_dir),
                stop_phase=models.FlowStopPhase.QUICK,
            )
        )
        self.orchestrator.start_issue(iss_legacy.id)
        self._write_transcript(
            self.next_cid,
            [
                {
                    "step_index": 1,
                    "source": "MODEL",
                    "type": "PLANNER_RESPONSE",
                    "status": "DONE",
                    "content": "Stage 1 plan done.",
                    "tool_calls": [],
                }
            ],
        )
        transitions_legacy = self.orchestrator.advance_active_runs(use_swarm=False)
        self.assertEqual(len(transitions_legacy), 1)
        self.assertIn("Stage 2 (/full-flow-todo quick)", transitions_legacy[0])
        stage2_prompt_legacy = self.recorded_commands[-1][0][-1]
        self.assertTrue(stage2_prompt_legacy.startswith("/full-flow-todo quick"))
        self.assertNotIn("[archify explainer: off]", stage2_prompt_legacy)

    def test_use_swarm_false_uses_original_new_and_full_flow_prompts(self):
        """When use_swarm=False, Stage 1 emits /new and Stage 2 emits /full-flow-todo."""
        iss = self.repo.create_issue(
            models.IssueCreateRequest(
                title="Original non-swarm workflow check",
                description="Verify original /new -> /full-flow-todo path.",
                acceptance_criteria=["Uses /new in Stage 1", "Uses /full-flow-todo in Stage 2"],
                status=models.IssueStatus.READY,
                project_path=str(self.project_dir),
                stop_phase=models.FlowStopPhase.FULL,
            )
        )
        # Direct prompt builder check
        non_swarm_prompt = build_new_command_prompt(iss, use_swarm=False)
        self.assertTrue(non_swarm_prompt.startswith(f"/new {iss.id}: {iss.title}"))
        self.assertIn(f"Context: issue_id={iss.id}", non_swarm_prompt)
        self.assertNotIn("/swarm", non_swarm_prompt)

        # Stage 1 always stays single-agent /new even when use_swarm=True (Stage 2 activates /swarm)
        swarm_prompt = build_new_command_prompt(iss, use_swarm=True)
        self.assertTrue(swarm_prompt.startswith(f"/new {iss.id}: {iss.title}"))
        self.assertNotIn("/swarm", swarm_prompt)

        # End-to-end start_issue(use_swarm=False) -> advance_active_runs(use_swarm=False)
        self.orchestrator.start_issue(iss.id, use_swarm=False)
        stage1_prompt = self.recorded_commands[-1][0][-1]
        self.assertTrue(stage1_prompt.startswith(f"/new {iss.id}: {iss.title}"))
        self.assertNotIn("/swarm", stage1_prompt)

        self._write_transcript(
            self.next_cid,
            [
                {
                    "step_index": 1,
                    "source": "MODEL",
                    "type": "PLANNER_RESPONSE",
                    "status": "DONE",
                    "content": "Stage 1 /new plan done.",
                    "tool_calls": [],
                }
            ],
        )
        transitions = self.orchestrator.advance_active_runs(use_swarm=False)
        self.assertEqual(len(transitions), 1)
        stage2_prompt = self.recorded_commands[-1][0][-1]
        self.assertTrue(stage2_prompt.startswith("/full-flow-todo"))
        self.assertNotIn("/swarm", stage2_prompt)

    def test_build_full_flow_prompt_reads_skill_md_dynamically(self):
        """build_full_flow_prompt reads SKILL.md fresh on each call and strips YAML frontmatter."""
        skill_file = self.root / "custom-full-flow" / "SKILL.md"
        skill_file.parent.mkdir(parents=True, exist_ok=True)
        skill_file.write_text(
            "---\nname: full-flow-todo\nversion: 1.0.0\n---\n\n[verify](slashCommand;verify) -> [save-todo](slashCommand;save-todo)\n",
            encoding="utf-8",
        )
        first = build_full_flow_prompt(models.FlowStopPhase.FULL, skill_path=skill_file)
        self.assertEqual(first, "[verify](slashCommand;verify) -> [save-todo](slashCommand;save-todo)")

        # Mutate SKILL.md on disk without reloading/restarting; next call must reflect the change.
        skill_file.write_text(
            "---\nname: full-flow-todo\n---\n# Custom Pipeline\n[verify](slashCommand;verify) -> [merge-todo](slashCommand;merge-todo)\n",
            encoding="utf-8",
        )
        second = build_full_flow_prompt(models.FlowStopPhase.FULL, skill_path=skill_file)
        self.assertEqual(second, "# Custom Pipeline\n[verify](slashCommand;verify) -> [merge-todo](slashCommand;merge-todo)")

        # Missing file falls back cleanly without raising.
        missing = self.root / "nonexistent" / "SKILL.md"
        fallback = build_full_flow_prompt(models.FlowStopPhase.FULL, skill_path=missing)
        self.assertIn("[verify](slashCommand;verify)", fallback)

    def test_sigmap_discovery_directive_in_preflight_and_new_prompts(self):
        """Stage 0 pre-flight and Stage 1 (/new & /swarm) prompts include the sigmap discovery directive."""
        iss = self.repo.create_issue(
            models.IssueCreateRequest(
                title="Verify sigmap discovery integration",
                status=models.IssueStatus.READY,
                project_path=str(self.project_dir),
            )
        )
        validity_prompt = build_validity_check_prompt(iss, project_path=str(self.project_dir))
        self.assertIn(SIGMAP_DISCOVERY_DIRECTIVE, validity_prompt)

        swarm_prompt = build_new_command_prompt(iss, use_swarm=True)
        self.assertIn(SIGMAP_DISCOVERY_DIRECTIVE, swarm_prompt)

        legacy_prompt = build_new_command_prompt(iss, use_swarm=False)
        self.assertIn(SIGMAP_DISCOVERY_DIRECTIVE, legacy_prompt)

    def test_setup_issue_worktree_runs_sigmap_on_new_worktree(self):
        """setup_issue_worktree runs sigmap inside newly created worktrees (and skips if already present)."""
        from unittest.mock import patch
        import subprocess
        from todo_issues_core.workflow import setup_issue_worktree

        repo_dir = self.root / "git-repo-sigmap"
        repo_dir.mkdir(parents=True, exist_ok=True)
        subprocess.run(["git", "init", "-b", "main"], cwd=str(repo_dir), check=True, stdout=subprocess.PIPE, stderr=subprocess.PIPE)
        subprocess.run(["git", "config", "user.email", "test@example.com"], cwd=str(repo_dir), check=True, stdout=subprocess.PIPE, stderr=subprocess.PIPE)
        subprocess.run(["git", "config", "user.name", "Test"], cwd=str(repo_dir), check=True, stdout=subprocess.PIPE, stderr=subprocess.PIPE)
        (repo_dir / "README.md").write_text("# Test\n", encoding="utf-8")
        subprocess.run(["git", "add", "README.md"], cwd=str(repo_dir), check=True, stdout=subprocess.PIPE, stderr=subprocess.PIPE)
        subprocess.run(["git", "commit", "-m", "init"], cwd=str(repo_dir), check=True, stdout=subprocess.PIPE, stderr=subprocess.PIPE)

        iss = self.repo.create_issue(
            models.IssueCreateRequest(
                title="Run sigmap on new worktree",
                status=models.IssueStatus.READY,
                project_path=str(repo_dir),
            )
        )

        with patch("todo_issues_core.workflow._run_sigmap_in_worktree", return_value=True) as mock_sigmap:
            wt_path, branch = setup_issue_worktree(str(repo_dir), iss)
            self.assertIsNotNone(wt_path)
            self.assertIsNotNone(branch)
            mock_sigmap.assert_called_once_with(wt_path)

            # Calling again when worktree already exists should not re-run sigmap
            wt_path2, _ = setup_issue_worktree(str(repo_dir), iss)
            self.assertEqual(wt_path2, wt_path)
            self.assertEqual(mock_sigmap.call_count, 1)


class TestFastAPIRouterAndDaemonIPC(unittest.TestCase):
    """Validates FastAPI router endpoints and daemon tick/IPC handlers."""

    def setUp(self):
        self.tmp_dir = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp_dir.name)
        self.project_dir = self.root / "repo"
        self.project_dir.mkdir(parents=True)

        self.db_path = self.root / "api_issues.db"
        self.cfg_path = self.root / "config.json"
        self.state_path = self.root / "state.json"

        save_sidecar_config(
            models.SidecarConfig(
                enabled=True,
                active_project=str(self.project_dir),
                auto_queue_enabled=False,
            ),
            self.cfg_path,
        )

        self.repo = IssueRepository(self.db_path)
        self.orchestrator = WorkflowOrchestrator(
            self.repo,
            command_runner=lambda cmd, cwd, timeout: CommandResult(
                returncode=0,
                stdout="Started 99999999-8888-7777-6666-555555555555",
            ),
            binary_resolver=lambda: "/usr/local/bin/agentapi",
            brain_dirs=[self.root / "brain"],
            idle_grace_seconds=0.0,
        )

        # Point api module globals to isolated test files
        todo_api.CONFIG_FILE = self.cfg_path
        todo_api.STATE_FILE = self.state_path
        todo_api.repo = self.repo
        todo_api.orchestrator = self.orchestrator

        app = FastAPI()
        app.include_router(todo_api.router, prefix="/api/plugins/todo-issues")
        self.client = TestClient(app)

    def tearDown(self):
        self.tmp_dir.cleanup()

    def test_rest_api_lifecycle(self):
        # 1. Create issue
        res = self.client.post(
            "/api/plugins/todo-issues/issues",
            json={
                "title": "Add telemetry export endpoint",
                "description": "Expose Prometheus metrics.",
                "acceptance_criteria": ["Returns 200 OK"],
                "priority": "high",
                "status": "ready",
                "labels": ["telemetry"],
            },
        )
        self.assertEqual(res.status_code, 201)
        created = res.json()
        self.assertEqual(created["id"], "ISS-001")
        self.assertEqual(created["project_path"], str(self.project_dir))

        # 2. List issues
        list_res = self.client.get("/api/plugins/todo-issues/issues")
        self.assertEqual(list_res.status_code, 200)
        self.assertEqual(list_res.json()["total"], 1)

        # 3. Start workflow manually
        start_res = self.client.post("/api/plugins/todo-issues/issues/ISS-001/start", json={})
        self.assertEqual(start_res.status_code, 200)
        self.assertTrue(start_res.json()["dispatched"])

        # 4. Detail endpoint includes events & runs
        det_res = self.client.get("/api/plugins/todo-issues/issues/ISS-001")
        self.assertEqual(det_res.status_code, 200)
        det = det_res.json()
        self.assertEqual(det["issue"]["status"], "planning")
        self.assertEqual(len(det["runs"]), 1)
        self.assertGreaterEqual(len(det["events"]), 2)

        # 5. Cancel workflow
        cancel_res = self.client.post("/api/plugins/todo-issues/issues/ISS-001/cancel")
        self.assertEqual(cancel_res.status_code, 200)
        self.assertEqual(cancel_res.json()["issue"]["status"], "cancelled")

    def test_batch_ingest_four_layer_deduplication(self):
        # First batch: 2 distinct suggestions (one from code-improve, one from cartographer)
        r1 = self.client.post(
            "/api/plugins/todo-issues/issues/ingest",
            json={
                "project_path": str(self.project_dir),
                "source_type": "code-improve",
                "source_ref": "PR #10 (aaa1111)",
                "items": [
                    {
                        "title": "Collapse shallow Order intake wrappers into OrderPipeline",
                        "description": "Order intake bounces across pipeline.py and validator.py.",
                        "priority": "high",
                        "status": "ready",
                        "labels": ["code-improve", "architecture"],
                        "target_files": ["./src/orders/pipeline.py", "src/orders/validator.py"],
                        "dedupe_key": "code-improve:src/orders/pipeline.py,src/orders/validator.py:collapse-order-intake",
                    },
                    {
                        "title": "Add webhook HMAC signature verification tests",
                        "description": "Spec requires 401 on invalid signatures.",
                        "priority": "medium",
                        "status": "ready",
                        "source_type": "next-steps-cartographer",
                        "source_citation": "docs/api.md#webhooks",
                        "target_files": ["tests/test_webhooks.py"],
                    },
                ],
            },
        )
        self.assertEqual(r1.status_code, 200)
        d1 = r1.json()
        self.assertEqual(d1["created_count"], 2)
        self.assertEqual(d1["deduped_count"], 0)

        # Second batch: 4 rephrased / repeated suggestions hitting all dedupe layers + 1 genuinely new item
        r2 = self.client.post(
            "/api/plugins/todo-issues/issues/ingest",
            json={
                "project_path": str(self.project_dir),
                "source_type": "code-improve",
                "source_ref": "PR #11 (bbb2222)",
                "items": [
                    # Layer 1: Exact dedupe_key match
                    {
                        "title": "Completely reworded title for order intake",
                        "dedupe_key": "code-improve:src/orders/pipeline.py,src/orders/validator.py:collapse-order-intake",
                        "labels": ["strong"],
                    },
                    # Layer 3a: Same source_citation + overlapping topic
                    {
                        "title": "Verify webhook HMAC signature tests",
                        "source_type": "next-steps-cartographer",
                        "source_citation": "docs/api.md#webhooks",
                    },
                    # Layer 3b: Same target_files + overlapping topic (no dedupe_key)
                    {
                        "title": "Consolidate Order intake wrappers in OrderPipeline",
                        "target_files": ["src/orders/validator.py", "src/orders/pipeline.py"],
                    },
                    # Layer 4a: Fuzzy title similarity (no files, no key)
                    {
                        "title": "Collapse shallow Order intake wrapper into OrderPipeline",
                    },
                    # Genuinely distinct suggestion -> should be created
                    {
                        "title": "Document Redis cache eviction policy in architecture guide",
                        "source_type": "next-steps-cartographer",
                        "source_citation": "docs/architecture.md#caching",
                        "target_files": ["docs/architecture.md"],
                    },
                ],
            },
        )
        self.assertEqual(r2.status_code, 200)
        d2 = r2.json()
        self.assertEqual(d2["created_count"], 1)
        self.assertEqual(d2["deduped_count"], 4)
        reasons = [r["match_reason"] for r in d2["results"] if r["outcome"] == "deduped"]
        self.assertIn("exact_dedupe_key", reasons)
        self.assertIn("same_citation_and_topic", reasons)

        # Verify seen_count incremented and labels merged on ISS-001
        iss1 = self.repo.get_issue("ISS-001")
        self.assertGreaterEqual(iss1.seen_count, 3)
        self.assertIn("strong", iss1.labels)

        # Verify deduping also suppresses suggestions matching DONE issues
        self.repo.update_issue("ISS-001", models.IssueUpdateRequest(status=models.IssueStatus.DONE))
        r3 = self.client.post(
            "/api/plugins/todo-issues/issues/ingest",
            json={
                "project_path": str(self.project_dir),
                "source_type": "code-improve",
                "source_ref": "PR #12 (ccc3333)",
                "dedupe_against_done": True,
                "items": [
                    {
                        "title": "Collapse shallow Order intake wrappers into OrderPipeline",
                        "target_files": ["src/orders/pipeline.py", "src/orders/validator.py"],
                    }
                ],
            },
        )
        self.assertEqual(r3.status_code, 200)
        self.assertEqual(r3.json()["created_count"], 0)
        self.assertEqual(r3.json()["deduped_count"], 1)

    def test_post_pr_completed_hook_idempotency(self):
        # First trigger for merge_sha -> dispatches both code-improve-issues and next-steps-cartographer-todo
        r1 = self.client.post(
            "/api/plugins/todo-issues/hooks/pr-completed",
            json={
                "project_path": str(self.project_dir),
                "merge_sha": "deadbeef1234567890",
                "pr_number": 99,
                "pr_title": "Add dedupe engine",
            },
        )
        self.assertEqual(r1.status_code, 200)
        body1 = r1.json()
        self.assertFalse(body1["skipped"])
        self.assertEqual(body1["record"]["merge_sha"], "deadbeef1234567890")
        self.assertEqual(body1["record"]["pr_number"], 99)
        self.assertIsNotNone(body1["record"]["code_improve_cid"])
        self.assertIsNotNone(body1["record"]["cartographer_cid"])

        # Second trigger for same merge_sha without force -> idempotently skipped
        r2 = self.client.post(
            "/api/plugins/todo-issues/hooks/pr-completed",
            json={
                "project_path": str(self.project_dir),
                "merge_sha": "deadbeef1234567890",
                "pr_number": 99,
            },
        )
        self.assertEqual(r2.status_code, 200)
        self.assertTrue(r2.json()["skipped"])

        # Processed PRs endpoint lists the record
        r_list = self.client.get("/api/plugins/todo-issues/hooks/processed-prs")
        self.assertEqual(r_list.status_code, 200)
        self.assertEqual(len(r_list.json()), 1)

    def _record_commands(self):
        calls = []

        def recorder(cmd, cwd, timeout):
            calls.append(list(cmd))
            return CommandResult(returncode=0, stdout="Started 99999999-8888-7777-6666-555555555555")

        self.orchestrator._runner = recorder
        return calls

    def _patch_config(self, **kwargs):
        r = self.client.patch("/api/plugins/todo-issues/config", json=kwargs)
        self.assertEqual(r.status_code, 200)
        return r.json()

    def test_cartographer_master_toggle_blocks_all_dispatch(self):
        calls = self._record_commands()
        cfg = self._patch_config(cartographer_enabled=False)
        self.assertFalse(cfg["cartographer_enabled"])

        r = self.client.post(
            "/api/plugins/todo-issues/hooks/pr-completed",
            json={"project_path": str(self.project_dir), "merge_sha": "cafe0001", "run_cartographer": True},
        )
        self.assertEqual(r.status_code, 200)
        self.assertIsNone(r.json()["record"]["cartographer_cid"])
        self.assertIsNotNone(r.json()["record"]["code_improve_cid"])

        s = self.client.post(
            "/api/plugins/todo-issues/hooks/spec-changed",
            json={"project_path": str(self.project_dir), "force": True},
        )
        self.assertEqual(s.status_code, 200)
        self.assertFalse(s.json()["changed"])
        self.assertIn("cartographer disabled", s.json()["message"])

        docs = self.project_dir / "docs"
        docs.mkdir(parents=True, exist_ok=True)
        (docs / "spec.md").write_text("# v1\n", encoding="utf-8")
        c = self.client.post(
            "/api/plugins/todo-issues/autonomous/cycle",
            json={"project_path": str(self.project_dir), "use_selector_agent": False, "force_spec_check": True},
        )
        self.assertEqual(c.status_code, 200)
        self.assertNotEqual(c.json()["action_taken"], "triggered_spec_sync")

        joined = "\n".join(" ".join(cmd) for cmd in calls)
        self.assertNotIn("cartographer", joined.lower())

    def test_issue_creation_master_toggle_blocks_creation_and_generators(self):
        calls = self._record_commands()
        self._patch_config(issue_creation_enabled=False)

        r_create = self.client.post("/api/plugins/todo-issues/issues", json={"title": "Should be rejected"})
        self.assertEqual(r_create.status_code, 403)
        r_ingest = self.client.post(
            "/api/plugins/todo-issues/issues/ingest",
            json={"source_type": "code-improve", "items": [{"title": "Rejected too"}]},
        )
        self.assertEqual(r_ingest.status_code, 403)
        self.assertEqual(self.repo.list_issues(project_path=str(self.project_dir)), [])

        r_pr = self.client.post(
            "/api/plugins/todo-issues/hooks/pr-completed",
            json={"project_path": str(self.project_dir), "merge_sha": "cafe0002"},
        )
        self.assertEqual(r_pr.status_code, 200)
        self.assertTrue(r_pr.json()["skipped"])
        self.assertIn("issue creation disabled", r_pr.json()["message"])

        c = self.client.post(
            "/api/plugins/todo-issues/autonomous/cycle",
            json={"project_path": str(self.project_dir), "use_selector_agent": False},
        )
        self.assertEqual(c.status_code, 200)
        self.assertEqual(c.json()["action_taken"], "noop")
        self.assertEqual(calls, [])

        # Re-enabling restores creation
        self._patch_config(issue_creation_enabled=True)
        self.assertEqual(
            self.client.post("/api/plugins/todo-issues/issues", json={"title": "Allowed again"}).status_code, 201
        )

    def test_code_improve_master_toggle_blocks_pr_merge_and_autonomous_scans(self):
        calls = self._record_commands()
        cfg = self._patch_config(code_improve_enabled=False, cartographer_enabled=False)
        self.assertFalse(cfg["code_improve_enabled"])

        r = self.client.post(
            "/api/plugins/todo-issues/hooks/pr-completed",
            json={"project_path": str(self.project_dir), "merge_sha": "cafe0004", "run_code_improve": True},
        )
        self.assertEqual(r.status_code, 200)
        self.assertTrue(r.json()["skipped"])
        self.assertIn("code-improve disabled", r.json()["message"])

        c = self.client.post(
            "/api/plugins/todo-issues/autonomous/cycle",
            json={"project_path": str(self.project_dir), "use_selector_agent": False},
        )
        self.assertEqual(c.status_code, 200)
        self.assertEqual(c.json()["action_taken"], "noop")
        self.assertIn("code-improve disabled", c.json()["message"])
        self.assertEqual(calls, [])

        # Cartographer alone still runs when only code-improve is off
        self._patch_config(cartographer_enabled=True)
        r2 = self.client.post(
            "/api/plugins/todo-issues/hooks/pr-completed",
            json={"project_path": str(self.project_dir), "merge_sha": "cafe0005"},
        )
        self.assertIsNone(r2.json()["record"]["code_improve_cid"])
        self.assertIsNotNone(r2.json()["record"]["cartographer_cid"])
        self.assertFalse(any("code-improve" in " ".join(cmd).lower() for cmd in calls))

    def test_explicit_model_id_flows_through_config_issue_and_dispatch(self):
        calls = self._record_commands()
        cfg = self._patch_config(default_model="gemini-3.8-flash-high")
        self.assertEqual(cfg["default_model"], "gemini-3.8-flash-high")

        issue = self.client.post(
            "/api/plugins/todo-issues/issues",
            json={"title": "Use exact model ID", "model_tier": "claude-sonnet-4-6"},
        ).json()
        self.assertEqual(issue["model_tier"], "claude-sonnet-4-6")

        self.orchestrator.start_issue(issue["id"], default_project=str(self.project_dir), use_worktrees=False)
        self.assertEqual(len(calls), 1)
        self.assertIn("--model=claude-sonnet-4-6", calls[0])

    def test_issue_creation_dispatches_carry_no_archify_directive_only(self):
        calls = self._record_commands()
        self.client.post(
            "/api/plugins/todo-issues/hooks/pr-completed",
            json={"project_path": str(self.project_dir), "merge_sha": "cafe0003"},
        )
        docs_dir = self.project_dir / "docs"
        docs_dir.mkdir(parents=True, exist_ok=True)
        (docs_dir / "spec.md").write_text("# Spec\nAdd feature X.\n", encoding="utf-8")
        self.client.post(
            "/api/plugins/todo-issues/hooks/spec-changed",
            json={"project_path": str(self.project_dir), "force": True},
        )
        creation_calls = list(calls)
        self.assertGreaterEqual(len(creation_calls), 3)
        for cmd in creation_calls:
            self.assertIn(NO_ARCHIFY_DIRECTIVE, cmd[-1])

        calls.clear()
        issue = self.client.post("/api/plugins/todo-issues/issues", json={"title": "Dispatch me"}).json()
        self.orchestrator.start_issue(issue["id"], default_project=str(self.project_dir), use_worktrees=False)
        self.assertEqual(len(calls), 1)
        self.assertNotIn("[archify explainer: off]", calls[0][-1])

    def test_autonomous_spec_feature_and_code_improve_loop(self):
        # Create a spec document in the isolated project
        docs_dir = self.project_dir / "docs"
        docs_dir.mkdir(parents=True, exist_ok=True)
        spec_file = docs_dir / "architecture.md"
        spec_file.write_text("# Spec v1\n- Feature A\n", encoding="utf-8")

        # 1. Baseline spec observation (no trigger on first sight)
        s0 = self.client.post(
            "/api/plugins/todo-issues/hooks/spec-changed",
            json={"project_path": str(self.project_dir), "force": False},
        )
        self.assertEqual(s0.status_code, 200)
        self.assertFalse(s0.json()["changed"])

        # 2. Modify spec -> autonomous cycle detects spec change and dispatches next-steps-cartographer-todo
        spec_file.write_text("# Spec v2\n- Feature A\n- Feature B (New)\n", encoding="utf-8")
        c_spec = self.client.post(
            "/api/plugins/todo-issues/autonomous/cycle",
            json={"project_path": str(self.project_dir), "use_selector_agent": False},
        )
        self.assertEqual(c_spec.status_code, 200)
        self.assertEqual(c_spec.json()["mode"], "spec_sync")
        self.assertEqual(c_spec.json()["action_taken"], "triggered_spec_sync")
        self.assertIsNotNone(c_spec.json()["conversation_id"])

        # 3. Add a medium feature issue AND a critical code-improve issue -> Feature MUST outrank code-improve
        feat = self.repo.create_issue(
            models.IssueCreateRequest(
                title="Implement Feature B from updated spec",
                priority=models.IssuePriority.MEDIUM,
                status=models.IssueStatus.READY,
                source_type="next-steps-cartographer",
                project_path=str(self.project_dir),
            )
        )
        imp = self.repo.create_issue(
            models.IssueCreateRequest(
                title="Deepen shallow parser wrapper",
                priority=models.IssuePriority.CRITICAL,
                status=models.IssueStatus.READY,
                source_type="code-improve",
                project_path=str(self.project_dir),
            )
        )

        c_feat = self.client.post(
            "/api/plugins/todo-issues/autonomous/cycle",
            json={"project_path": str(self.project_dir), "use_selector_agent": False},
        )
        self.assertEqual(c_feat.status_code, 200)
        self.assertEqual(c_feat.json()["mode"], "feature_work")
        self.assertEqual(c_feat.json()["selected_issue_id"], feat.id)

        # Complete the feature issue (mark done + close run)
        self.orchestrator.cancel_issue(feat.id, reason="Simulated completion")
        self.repo.update_issue(feat.id, models.IssueUpdateRequest(status=models.IssueStatus.DONE))

        # 4. Now spec is unchanged & all features are DONE -> shifts to Codebase Improvement Mode!
        c_imp = self.client.post(
            "/api/plugins/todo-issues/autonomous/cycle",
            json={"project_path": str(self.project_dir), "use_selector_agent": False},
        )
        self.assertEqual(c_imp.status_code, 200)
        self.assertEqual(c_imp.json()["mode"], "code_improve")
        self.assertEqual(c_imp.json()["selected_issue_id"], imp.id)

        # Complete the code-improve issue too -> queue completely empty while spec stable
        self.orchestrator.cancel_issue(imp.id, reason="Simulated completion")
        self.repo.update_issue(imp.id, models.IssueUpdateRequest(status=models.IssueStatus.DONE))

        # 5. Empty queue + stable spec -> triggers fresh code-improve-issues scan
        c_scan = self.client.post(
            "/api/plugins/todo-issues/autonomous/cycle",
            json={"project_path": str(self.project_dir), "use_selector_agent": False},
        )
        self.assertEqual(c_scan.status_code, 200)
        self.assertEqual(c_scan.json()["mode"], "code_improve")
        self.assertEqual(c_scan.json()["action_taken"], "triggered_code_improve_scan")

        # 6. Immediate second cycle respects improve scan cooldown (does not spam)
        c_cool = self.client.post(
            "/api/plugins/todo-issues/autonomous/cycle",
            json={"project_path": str(self.project_dir), "use_selector_agent": False},
        )
        self.assertEqual(c_cool.status_code, 200)
        self.assertEqual(c_cool.json()["action_taken"], "improve_scan_cooldown")

        # 7. Decision audit log recorded all transitions
        dec_res = self.client.get("/api/plugins/todo-issues/autonomous/decisions")
        self.assertEqual(dec_res.status_code, 200)
        self.assertGreaterEqual(len(dec_res.json()), 4)

    def test_autonomous_cycle_dispatches_issue_selector_agent_for_multiple_candidates(self):
        # Create 2 open feature candidates -> use_selector_agent=True dispatches issue-selector
        self.repo.create_issue(
            models.IssueCreateRequest(
                title="Feature candidate 1",
                priority=models.IssuePriority.HIGH,
                status=models.IssueStatus.READY,
                source_type="next-steps-cartographer",
                project_path=str(self.project_dir),
            )
        )
        self.repo.create_issue(
            models.IssueCreateRequest(
                title="Feature candidate 2",
                priority=models.IssuePriority.HIGH,
                status=models.IssueStatus.READY,
                source_type="next-steps-cartographer",
                project_path=str(self.project_dir),
            )
        )
        res = self.client.post(
            "/api/plugins/todo-issues/autonomous/cycle",
            json={"project_path": str(self.project_dir), "use_selector_agent": True},
        )
        self.assertEqual(res.status_code, 200)
        self.assertEqual(res.json()["mode"], "agent_selecting")
        self.assertEqual(res.json()["action_taken"], "dispatched_issue_selector_agent")
        self.assertIsNotNone(res.json()["conversation_id"])

    def test_resolve_live_antigravity_env_refreshes_stale_port(self):
        import os
        import socket

        # Bind a temporary local TCP listener to simulate the restarted Antigravity LS
        srv = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        srv.bind(("127.0.0.1", 0))
        srv.listen(1)
        live_port = srv.getsockname()[1]

        try:
            daemon_dir = self.root / "daemon"
            daemon_dir.mkdir(parents=True, exist_ok=True)
            hub_file = daemon_dir / f"hub_{live_port}.json"
            hub_file.write_text(
                json.dumps(
                    {
                        "pid": os.getpid(),
                        "httpPort": live_port,
                        "csrfToken": "fresh-csrf-token-123",
                    }
                ),
                encoding="utf-8",
            )

            stale_env = {
                "ANTIGRAVITY_LS_ADDRESS": "localhost:1",
                "ANTIGRAVITY_CSRF_TOKEN": "stale-token",
                "ANTIGRAVITY_CONVERSATION_ID": "should-be-removed",
            }
            refreshed = resolve_live_antigravity_env(stale_env, daemon_dirs=[daemon_dir])
            self.assertEqual(refreshed["ANTIGRAVITY_LS_ADDRESS"], f"localhost:{live_port}")
            self.assertEqual(refreshed["ANTIGRAVITY_CSRF_TOKEN"], "fresh-csrf-token-123")
            self.assertNotIn("ANTIGRAVITY_CONVERSATION_ID", refreshed)
        finally:
            srv.close()

    def test_quota_exhaustion_halts_execution_notifies_and_resumes(self):
        notifications = []
        quota_orch = WorkflowOrchestrator(
            self.repo,
            command_runner=lambda cmd, cwd, timeout: CommandResult(
                returncode=1,
                stderr="rpc error: code = ResourceExhausted desc = Daily quota exceeded. Resets in 2h",
            ),
            binary_resolver=lambda: "/usr/local/bin/agentapi",
            brain_dirs=[self.root / "brain"],
            notifier=lambda title, body: (notifications.append((title, body)) or True),
            idle_grace_seconds=0.0,
        )
        todo_api.orchestrator = quota_orch

        iss = self.repo.create_issue(
            models.IssueCreateRequest(
                title="Feature blocked by quota",
                status=models.IssueStatus.READY,
                project_path=str(self.project_dir),
            )
        )

        # 1. Start hits RESOURCE_EXHAUSTED -> HTTP 429, trips circuit-breaker, notifies user, preserves issue in READY
        r_start = self.client.post(f"/api/plugins/todo-issues/issues/{iss.id}/start", json={})
        self.assertEqual(r_start.status_code, 429)
        self.assertEqual(len(notifications), 1)
        self.assertIn("Quota Exhausted", notifications[0][0])

        preserved = self.repo.get_issue(iss.id)
        self.assertEqual(preserved.status, models.IssueStatus.READY)
        self.assertIn("Paused (quota exhausted)", preserved.last_error)

        q_status = self.client.get("/api/plugins/todo-issues/quota/status").json()
        self.assertTrue(q_status["paused"])
        self.assertEqual(q_status["reset_hint"], "Resets in 2h")
        self.assertEqual(q_status["affected_issue_id"], iss.id)

        # 2. Autonomous cycle refuses to dispatch while quota paused
        r_cycle = self.client.post(
            "/api/plugins/todo-issues/autonomous/cycle",
            json={"project_path": str(self.project_dir), "use_selector_agent": False},
        )
        self.assertEqual(r_cycle.status_code, 200)
        self.assertEqual(r_cycle.json()["mode"], "quota_paused")
        self.assertEqual(r_cycle.json()["action_taken"], "quota_paused")

        # 3. Plugin status reflects PAUSED
        st = self.client.get("/api/plugins/todo-issues/status").json()
        self.assertEqual(st["state"]["status"], "PAUSED")
        self.assertTrue(st["state"]["quota_pause"]["paused"])

        # 4. Resume clears circuit-breaker
        r_resume = self.client.post("/api/plugins/todo-issues/quota/resume")
        self.assertEqual(r_resume.status_code, 200)
        self.assertFalse(r_resume.json()["paused"])

    def test_advance_active_runs_respects_startup_grace_for_pending_conversation_id(self):
        iss = self.repo.create_issue(
            models.IssueCreateRequest(
                title="In-flight Stage 1 dispatch",
                status=models.IssueStatus.READY,
                project_path=str(self.project_dir),
            )
        )
        # Simulate start_issue having just inserted a run before agentapi returns a UUID
        run = self.repo.create_run(iss, conversation_id=None)
        transitions = self.orchestrator.advance_active_runs()
        self.assertEqual(transitions, [])
        still_running = self.repo.get_run(run.id)
        self.assertEqual(still_running.status, models.WorkflowRunStatus.RUNNING)

    def test_done_issue_cannot_be_started_cancelled_or_retried_until_status_changed(self):
        iss = self.repo.create_issue(
            models.IssueCreateRequest(
                title="Completed feature issue",
                status=models.IssueStatus.DONE,
                project_path=str(self.project_dir),
            )
        )
        self.assertEqual(iss.status, models.IssueStatus.DONE)

        # 1. Start is rejected with 409 while status is DONE
        r_start = self.client.post(f"/api/plugins/todo-issues/issues/{iss.id}/start", json={})
        self.assertEqual(r_start.status_code, 409)
        self.assertIn("done", r_start.json()["detail"].lower())

        # 2. Cancel is rejected with 409 while status is DONE
        r_cancel = self.client.post(f"/api/plugins/todo-issues/issues/{iss.id}/cancel")
        self.assertEqual(r_cancel.status_code, 409)
        self.assertIn("done", r_cancel.json()["detail"].lower())

        # 3. Retry is rejected with 400 while status is DONE
        r_retry = self.client.post(f"/api/plugins/todo-issues/issues/{iss.id}/retry", json={"auto_start": False})
        self.assertEqual(r_retry.status_code, 400)
        self.assertIn("done", r_retry.json()["detail"].lower())

        # 4. Generic /action endpoint also rejects start_issue and cancel_issue on DONE issue
        act_start = self.client.post(
            "/api/plugins/todo-issues/action",
            json={"action": "start_issue", "payload": {"issue_id": iss.id}},
        )
        self.assertEqual(act_start.status_code, 200)
        self.assertEqual(act_start.json()["status"], "error")
        self.assertFalse(act_start.json()["dispatched"])

        act_cancel = self.client.post(
            "/api/plugins/todo-issues/action",
            json={"action": "cancel_issue", "payload": {"issue_id": iss.id}},
        )
        self.assertEqual(act_cancel.status_code, 200)
        self.assertEqual(act_cancel.json()["status"], "error")
        self.assertFalse(act_cancel.json()["dispatched"])

        # Confirm status remained DONE throughout
        self.assertEqual(self.repo.get_issue(iss.id).status, models.IssueStatus.DONE)

        # 5. Manually changing status via PATCH /issues/{id} to 'ready' unlocks the issue
        r_patch = self.client.patch(
            f"/api/plugins/todo-issues/issues/{iss.id}",
            json={"status": "ready"},
        )
        self.assertEqual(r_patch.status_code, 200)
        self.assertEqual(r_patch.json()["status"], "ready")

        # 6. Now start succeeds and cancel succeeds
        r_start_ok = self.client.post(f"/api/plugins/todo-issues/issues/{iss.id}/start", json={})
        self.assertEqual(r_start_ok.status_code, 200)
        self.assertTrue(r_start_ok.json()["dispatched"])
        self.assertEqual(r_start_ok.json()["issue"]["status"], "planning")

        r_cancel_ok = self.client.post(f"/api/plugins/todo-issues/issues/{iss.id}/cancel")
        self.assertEqual(r_cancel_ok.status_code, 200)
        self.assertEqual(r_cancel_ok.json()["issue"]["status"], "cancelled")

    def test_quick_flow_stop_phase_and_intelligent_scheduler_selection(self):
        # 1a. Verify legacy build_full_flow_prompt formatting when use_swarm=False
        self.assertEqual(build_full_flow_prompt(models.FlowStopPhase.QUICK, use_swarm=False), "/full-flow-todo quick")
        self.assertEqual(build_full_flow_prompt(models.FlowStopPhase.FULL, use_swarm=False), "/full-flow-todo")
        self.assertEqual(build_full_flow_prompt(models.FlowStopPhase.PHASE_1, use_swarm=False), "/full-flow-todo 1")
        self.assertEqual(build_full_flow_prompt(models.FlowStopPhase.PHASE_2, use_swarm=False), "/full-flow-todo 2")

        # 1b. Verify Stage 1 stays single-agent /new and Stage 2 passes explicit stop_phase (bypassing /swarm for QUICK)
        sample_issue = models.Issue(
            id="ISS-777",
            title="Coordinate Stage 2 via /swarm",
            priority=models.IssuePriority.HIGH,
            description="Full issue description here.",
            acceptance_criteria=["Criterion A", "Criterion B"],
            labels=["backend", "workflow"],
            status=models.IssueStatus.IMPLEMENTING,
            project_path="/tmp/sample-repo",
            worktree_path="/tmp/sample-repo/.worktrees/iss-777",
            branch_name="feature/iss-777-swarm",
        )
        turn2_prompt = build_new_command_prompt(
            sample_issue,
            worktree_path=sample_issue.worktree_path,
            branch_name=sample_issue.branch_name,
        )
        self.assertTrue(turn2_prompt.startswith("/new ISS-777: Coordinate Stage 2 via /swarm"))
        self.assertIn("issue_id=ISS-777", turn2_prompt)
        self.assertIn("priority=high", turn2_prompt)
        self.assertIn("labels=backend,workflow", turn2_prompt)
        self.assertIn("Full issue description here.", turn2_prompt)
        self.assertIn("- Criterion A", turn2_prompt)
        self.assertIn("- Criterion B", turn2_prompt)

        self.assertEqual(
            build_full_flow_prompt(models.FlowStopPhase.QUICK, issue=sample_issue),
            "/full-flow-todo quick",
        )
        for phase in (
            models.FlowStopPhase.PHASE_1,
            models.FlowStopPhase.PHASE_2,
            models.FlowStopPhase.FULL,
        ):
            prompt_text = build_full_flow_prompt(phase, issue=sample_issue)
            self.assertIn(f"Requested Mode / Stop Phase: `{phase.value}`", prompt_text)
            self.assertIn("[proceed](slashCommand;proceed)", prompt_text)
            self.assertIn("Handoff to Stage 3", prompt_text)
            self.assertNotIn("name: full-flow-todo-swarm", prompt_text)

        # 2. Verify infer_optimal_stop_phase classification across task types
        doc_issue = self.repo.create_issue(
            models.IssueCreateRequest(
                title="Update README and architecture documentation for quick flow",
                description="Document the quick parameter in docs/architecture.md.",
                priority=models.IssuePriority.MEDIUM,
                status=models.IssueStatus.READY,
                labels=["docs", "size:S"],
                target_files=["docs/architecture.md", "README.md"],
                project_path=str(self.project_dir),
            )
        )
        self.assertEqual(infer_optimal_stop_phase(doc_issue), models.FlowStopPhase.QUICK)

        typo_issue = self.repo.create_issue(
            models.IssueCreateRequest(
                title="Minor fix for typo in status banner label",
                description="Fix spelling of cancelled in header.",
                priority=models.IssuePriority.LOW,
                status=models.IssueStatus.READY,
                target_files=["plugins/todo-issues/web/index.html"],
                project_path=str(self.project_dir),
            )
        )
        self.assertEqual(infer_optimal_stop_phase(typo_issue), models.FlowStopPhase.QUICK)

        complex_issue = self.repo.create_issue(
            models.IssueCreateRequest(
                title="Implement multi-agent database schema migration and OAuth authentication",
                description="Overhaul persistence layer and security tokens.",
                priority=models.IssuePriority.HIGH,
                status=models.IssueStatus.READY,
                labels=["feature", "security", "size:L"],
                target_files=[
                    "src/auth/oauth.py",
                    "src/db/migrations.py",
                    "src/api/router.py",
                    "tests/test_auth.py",
                ],
                project_path=str(self.project_dir),
            )
        )
        self.assertEqual(infer_optimal_stop_phase(complex_issue), models.FlowStopPhase.FULL)

        # 3. Verify automatic scheduler (dispatch_next_auto_queue) auto-selects QUICK for doc_issue
        # Temporarily mark complex_issue as backlog so doc_issue is picked first
        self.repo.update_issue(complex_issue.id, models.IssueUpdateRequest(status=models.IssueStatus.BACKLOG))
        auto_res = self.orchestrator.dispatch_next_auto_queue(str(self.project_dir))
        self.assertIsNotNone(auto_res)
        self.assertTrue(auto_res.dispatched)
        self.assertEqual(auto_res.issue.id, doc_issue.id)
        self.assertEqual(auto_res.issue.stop_phase, models.FlowStopPhase.QUICK)
        self.assertEqual(auto_res.run.stop_phase, models.FlowStopPhase.QUICK)

    def test_validity_check_config_and_skip_override_via_fastapi(self):
        # 1. Default config has validity_check_enabled=True
        cfg_resp = self.client.get("/api/plugins/todo-issues/config")
        self.assertEqual(cfg_resp.status_code, 200)
        self.assertTrue(cfg_resp.json()["validity_check_enabled"])

        # 2. PATCH /config updates validity_check_enabled & validity_check_model
        patch_resp = self.client.patch(
            "/api/plugins/todo-issues/config",
            json={"validity_check_enabled": True, "validity_check_model": "flash_lite"},
        )
        self.assertEqual(patch_resp.status_code, 200)
        self.assertEqual(patch_resp.json()["validity_check_model"], "flash_lite")

        # 3. Starting an issue normally starts Stage 0 (validating)
        iss1 = self.client.post(
            "/api/plugins/todo-issues/issues",
            json={"title": "Check validity via API", "status": "ready"},
        ).json()
        start1 = self.client.post(f"/api/plugins/todo-issues/issues/{iss1['id']}/start", json={})
        self.assertEqual(start1.status_code, 200)
        self.assertEqual(start1.json()["issue"]["current_stage"], "validating")
        self.assertEqual(start1.json()["run"]["stage"], "validating")
        self.client.post(f"/api/plugins/todo-issues/issues/{iss1['id']}/cancel")

        # 4. Starting with skip_validity_check=True goes straight to Stage 1 (/new)
        iss2 = self.client.post(
            "/api/plugins/todo-issues/issues",
            json={"title": "Skip validity via API", "status": "ready"},
        ).json()
        start2 = self.client.post(
            f"/api/plugins/todo-issues/issues/{iss2['id']}/start",
            json={"skip_validity_check": True},
        )
        self.assertEqual(start2.status_code, 200)
        self.assertEqual(start2.json()["issue"]["current_stage"], "new")
        self.assertEqual(start2.json()["run"]["stage"], "new")

    def test_feature_grouping_dependency_enforcement_and_shared_peers(self):
        # 1. Create prerequisite and two dependent issues linked to a feature
        base = self.client.post(
            "/api/plugins/todo-issues/issues",
            json={"title": "Base schema migration", "status": "ready", "feature": "billing-economy"},
        ).json()
        dep_a = self.client.post(
            "/api/plugins/todo-issues/issues",
            json={"title": "Add billing endpoint A", "status": "ready", "feature": "billing-economy"},
        ).json()
        dep_b = self.client.post(
            "/api/plugins/todo-issues/issues",
            json={"title": "Add billing endpoint B", "status": "ready", "feature": "billing-economy"},
        ).json()
        self.assertEqual(base["feature"], "billing-economy")

        # 2. Link dep_a -> base and dep_b -> base via REST API
        r1 = self.client.post(
            f"/api/plugins/todo-issues/issues/{dep_a['id']}/dependencies",
            json={"depends_on_id": base["id"], "source": "inferred", "rationale": "Needs base schema"},
        )
        self.assertEqual(r1.status_code, 201)
        r2 = self.client.post(
            f"/api/plugins/todo-issues/issues/{dep_b['id']}/dependencies",
            json={"depends_on_id": base["id"], "source": "inferred", "rationale": "Needs base schema"},
        )
        self.assertEqual(r2.status_code, 201)

        # 3. Cycle detection rejects base -> dep_a with 409
        r_cyc = self.client.post(
            f"/api/plugins/todo-issues/issues/{base['id']}/dependencies",
            json={"depends_on_id": dep_a["id"]},
        )
        self.assertEqual(r_cyc.status_code, 409)

        # 4. Hydration shows blocks on base and shared_dependency_peers on dep_a & dep_b
        base_detail = self.client.get(f"/api/plugins/todo-issues/issues/{base['id']}").json()["issue"]
        self.assertEqual(sorted(base_detail["blocks"]), sorted([dep_a["id"], dep_b["id"]]))
        dep_a_detail = self.client.get(f"/api/plugins/todo-issues/issues/{dep_a['id']}").json()["issue"]
        self.assertEqual(dep_a_detail["blocked_by"], [base["id"]])
        self.assertEqual(dep_a_detail["shared_dependency_peers"].get(base["id"]), [dep_b["id"]])

        # 5. Hard dependency enforcement blocks starting dep_a while base is not done
        start_blocked = self.client.post(f"/api/plugins/todo-issues/issues/{dep_a['id']}/start", json={})
        self.assertEqual(start_blocked.status_code, 409)
        self.assertIn("blocked by incomplete dependencies", start_blocked.json()["detail"].lower())

        # Auto-queue pick_ready_issues only returns unblocked base
        picked = self.repo.pick_ready_issues(str(self.project_dir), limit=10)
        self.assertEqual([i.id for i in picked], [base["id"]])

        # 6. Feature filter returns all 3 issues
        feat_list = self.client.get(
            "/api/plugins/todo-issues/issues",
            params={"feature": "billing-economy"},
        ).json()
        self.assertEqual(feat_list["total"], 3)

        # 7. Marking base done unblocks dep_a
        self.client.patch(f"/api/plugins/todo-issues/issues/{base['id']}", json={"status": "done"})
        start_ok = self.client.post(f"/api/plugins/todo-issues/issues/{dep_a['id']}/start", json={})
        self.assertEqual(start_ok.status_code, 200)
        self.assertTrue(start_ok.json()["dispatched"])

    def test_auto_enrichment_links_feature_and_dependencies_on_create(self):
        # 1. Create a foundational issue with a production target file (no explicit feature passed)
        anchor = self.client.post(
            "/api/plugins/todo-issues/issues",
            json={
                "title": "Consolidate billing offering gate into single service",
                "status": "ready",
                "priority": "high",
                "target_files": ["src/billing/offeringGate.ts"],
            },
        ).json()
        self.assertEqual(anchor["feature"], "billing-and-offerings")

        # 2. Create a second issue touching the same production file -> auto-inherits feature & depends_on anchor
        follow_up = self.client.post(
            "/api/plugins/todo-issues/issues",
            json={
                "title": "Harden error logging in offering gate",
                "status": "ready",
                "target_files": ["src/billing/offeringGate.ts"],
            },
        ).json()
        self.assertEqual(follow_up["feature"], "billing-and-offerings")
        self.assertIn(anchor["id"], follow_up["depends_on"])
        self.assertIn(anchor["id"], follow_up["blocked_by"])

        # 3. Create a third issue with explicit Depends on: <anchor> -> also links & exposes shared_dependency_peers
        explicit = self.client.post(
            "/api/plugins/todo-issues/issues",
            json={
                "title": "Document offering gate retry behavior",
                "description": f"**Depends on / Unblocks:** {anchor['id']}; unblocks release notes.",
                "status": "ready",
            },
        ).json()
        self.assertIn(anchor["id"], explicit["depends_on"])
        self.assertEqual(explicit["shared_dependency_peers"].get(anchor["id"]), [follow_up["id"]])

    def test_use_swarm_config_patch_persistence_and_daemon_tick_forwarding(self):
        import asyncio

        # 1. SidecarConfig defaults use_swarm=True and GET /config returns True
        self.assertTrue(models.SidecarConfig().use_swarm)
        cfg_resp = self.client.get("/api/plugins/todo-issues/config")
        self.assertEqual(cfg_resp.status_code, 200)
        self.assertTrue(cfg_resp.json()["use_swarm"])

        recorded_kwargs = {}

        class SpyOrchestrator(WorkflowOrchestrator):
            def advance_active_runs(self, *args, **kwargs):
                recorded_kwargs.update(kwargs)
                return []

        spy_orch = SpyOrchestrator(self.repo, validity_check_enabled=False)
        daemon = TodoIssuesDaemon(
            repo=self.repo,
            orchestrator=spy_orch,
            config_path=self.cfg_path,
            state_path=self.state_path,
        )

        # 2. PATCH use_swarm=false persists to disk and forwards False via TodoIssuesDaemon.tick()
        patch_false = self.client.patch(
            "/api/plugins/todo-issues/config",
            json={"use_swarm": False},
        )
        self.assertEqual(patch_false.status_code, 200)
        self.assertFalse(patch_false.json()["use_swarm"])
        self.assertFalse(load_sidecar_config(self.cfg_path).use_swarm)

        asyncio.run(daemon.tick())
        self.assertIs(recorded_kwargs.get("use_swarm"), False)

        # 3. PATCH use_swarm=true persists to disk and forwards True via TodoIssuesDaemon.tick()
        recorded_kwargs.clear()
        patch_true = self.client.patch(
            "/api/plugins/todo-issues/config",
            json={"use_swarm": True},
        )
        self.assertEqual(patch_true.status_code, 200)
        self.assertTrue(patch_true.json()["use_swarm"])
        self.assertTrue(load_sidecar_config(self.cfg_path).use_swarm)

        asyncio.run(daemon.tick())
        self.assertIs(recorded_kwargs.get("use_swarm"), True)


class TestPreNewValidityCheck(unittest.TestCase):
    """Validates Stage 0 pre-/new validity check verdicts, deferred worktrees, fail-safe fallback, and API wiring."""

    def setUp(self):
        self.tmp_dir = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp_dir.name)
        self.project_dir = self.root / "sample_repo"
        self.project_dir.mkdir(parents=True)
        self.brain_dir = self.root / "brain"
        self.brain_dir.mkdir(parents=True)
        self.db_path = self.root / "issues.db"
        self.repo = IssueRepository(self.db_path)
        self.recorded_commands: list[tuple[list[str], str | None]] = []
        self.next_cid = "aaaaaaaa-bbbb-cccc-dddd-eeeeeeeeeeee"

        def fake_runner(cmd, cwd, timeout):
            self.recorded_commands.append((cmd, cwd))
            if "new-conversation" in cmd:
                return CommandResult(returncode=0, stdout=f"Created conversation {self.next_cid}")
            return CommandResult(returncode=0, stdout="Message delivered")

        self.orchestrator = WorkflowOrchestrator(
            self.repo,
            command_runner=fake_runner,
            binary_resolver=lambda: "/usr/local/bin/agentapi",
            brain_dirs=[self.brain_dir],
            idle_grace_seconds=0.0,
            validity_check_enabled=True,
        )

    def tearDown(self):
        self.tmp_dir.cleanup()

    def _write_transcript(self, cid: str, steps: list[dict]) -> Path:
        log_dir = self.brain_dir / cid / ".system_generated" / "logs"
        log_dir.mkdir(parents=True, exist_ok=True)
        path = log_dir / "transcript.jsonl"
        path.write_text("\n".join(json.dumps(s) for s in steps) + "\n", encoding="utf-8")
        return path

    def _create_ready_issue(self, title: str = "Add retry backoff to webhook client") -> models.Issue:
        return self.repo.create_issue(
            models.IssueCreateRequest(
                title=title,
                description="Add exponential backoff when webhook POST fails with 5xx.",
                acceptance_criteria=["Retries up to 3 times with backoff"],
                priority=models.IssuePriority.HIGH,
                status=models.IssueStatus.READY,
                target_files=["src/webhooks/client.py"],
                project_path=str(self.project_dir),
            )
        )

    def test_parse_validity_check_result_formats_and_fallback(self):
        fenced = [
            models.TranscriptRecord(
                step_index=1,
                source="MODEL",
                type="PLANNER_RESPONSE",
                status="DONE",
                content=(
                    "Checked git log and src/webhooks/client.py.\n"
                    "```json\n"
                    '{"verdict": "ALREADY-DONE", "rationale": "Implemented in commit abc123", '
                    '"evidence": ["abc123", "src/webhooks/client.py"], "related_changes": []}\n'
                    "```"
                ),
            )
        ]
        res = parse_validity_check_result(fenced)
        self.assertIsNotNone(res)
        self.assertEqual(res.verdict, models.ValidityVerdict.ALREADY_DONE)
        self.assertIn("abc123", res.evidence)

        inline = [
            models.TranscriptRecord(
                step_index=2,
                source="MODEL",
                type="PLANNER_RESPONSE",
                status="DONE",
                content='Summary: {"verdict": "needs_update", "rationale": "File moved", "related_changes": ["renamed client.py"]}',
            )
        ]
        res_inline = parse_validity_check_result(inline)
        self.assertIsNotNone(res_inline)
        self.assertEqual(res_inline.verdict, models.ValidityVerdict.NEEDS_UPDATE)

        malformed = [
            models.TranscriptRecord(
                step_index=3,
                source="MODEL",
                type="PLANNER_RESPONSE",
                status="DONE",
                content="Looks fine to me, go ahead.",
            )
        ]
        self.assertIsNone(parse_validity_check_result(malformed))

    def test_three_stage_valid_and_needs_update_injects_notes_into_new(self):
        issue = self._create_ready_issue()
        start_res = self.orchestrator.start_issue(issue.id)
        self.assertEqual(start_res.status, "ok")
        self.assertTrue(start_res.dispatched)
        self.assertEqual(start_res.issue.status, models.IssueStatus.PLANNING)
        self.assertEqual(start_res.issue.current_stage, models.RunStage.VALIDATING)
        self.assertEqual(start_res.run.stage, models.RunStage.VALIDATING)
        self.assertEqual(len(self.recorded_commands), 1)
        cmd0, _ = self.recorded_commands[0]
        self.assertIn("new-conversation", cmd0)
        self.assertIn("Pre-Flight Validity Check (Stage 0)", cmd0[-1])
        self.assertNotIn("[archify explainer: off]", cmd0[-1])

        # Stage 0 completes with needs_update verdict
        verdict_json = json.dumps(
            {
                "verdict": "needs_update",
                "rationale": "Webhook client was moved to src/webhooks/http_client.py",
                "evidence": ["commit def456"],
                "related_changes": ["Renamed src/webhooks/client.py -> src/webhooks/http_client.py"],
                "updated_context": "Apply retry backoff in src/webhooks/http_client.py instead.",
            }
        )
        self._write_transcript(
            self.next_cid,
            [
                {
                    "step_index": 1,
                    "source": "MODEL",
                    "type": "PLANNER_RESPONSE",
                    "status": "DONE",
                    "content": f"Inspection complete.\n```json\n{verdict_json}\n```",
                    "tool_calls": [],
                }
            ],
        )

        transitions = self.orchestrator.advance_active_runs()
        self.assertEqual(len(transitions), 1)
        self.assertIn("Stage 1 (/new)", transitions[0])
        self.assertEqual(len(self.recorded_commands), 2)
        cmd1, _ = self.recorded_commands[1]
        self.assertIn("send-message", cmd1)
        self.assertIn(self.next_cid, cmd1)
        self.assertTrue(cmd1[-1].startswith(f"/new {issue.id}:"))
        self.assertIn("Pre-Flight Validity Check Notes", cmd1[-1])
        self.assertIn("src/webhooks/http_client.py", cmd1[-1])

        mid_issue = self.repo.get_issue(issue.id)
        self.assertEqual(mid_issue.status, models.IssueStatus.PLANNING)
        self.assertEqual(mid_issue.current_stage, models.RunStage.NEW)

        # Stage 1 (/new) completes -> Stage 2 (/full-flow)
        self._write_transcript(
            self.next_cid,
            [
                {
                    "step_index": 1,
                    "source": "MODEL",
                    "type": "PLANNER_RESPONSE",
                    "status": "DONE",
                    "content": f"```json\n{verdict_json}\n```",
                    "tool_calls": [],
                },
                {
                    "step_index": 2,
                    "source": "MODEL",
                    "type": "PLANNER_RESPONSE",
                    "status": "DONE",
                    "content": "Plan created.",
                    "tool_calls": [],
                },
            ],
        )
        t2 = self.orchestrator.advance_active_runs()
        self.assertEqual(len(t2), 1)
        self.assertEqual(len(self.recorded_commands), 3)
        self.assertEqual(self.repo.get_issue(issue.id).status, models.IssueStatus.IMPLEMENTING)

        # Stage 2 (/full-flow) completes -> DONE
        self._write_transcript(
            self.next_cid,
            [
                {
                    "step_index": 3,
                    "source": "MODEL",
                    "type": "PLANNER_RESPONSE",
                    "status": "DONE",
                    "content": "Implemented and merged.",
                    "tool_calls": [],
                }
            ],
        )
        t3 = self.orchestrator.advance_active_runs()
        self.assertEqual(len(t3), 1)
        self.assertEqual(self.repo.get_issue(issue.id).status, models.IssueStatus.DONE)

    def test_already_done_short_circuits_to_done_without_new_or_full_flow(self):
        issue = self._create_ready_issue("Already completed feature")
        self.orchestrator.start_issue(issue.id)
        self.assertEqual(len(self.recorded_commands), 1)

        verdict_json = json.dumps(
            {
                "verdict": "already_done",
                "rationale": "Backoff retries already shipped in PR #42",
                "evidence": ["commit 99aa11", "src/webhooks/client.py:retry_post"],
                "related_changes": [],
                "updated_context": None,
            }
        )
        self._write_transcript(
            self.next_cid,
            [
                {
                    "step_index": 1,
                    "source": "MODEL",
                    "type": "PLANNER_RESPONSE",
                    "status": "DONE",
                    "content": f"```json\n{verdict_json}\n```",
                    "tool_calls": [],
                }
            ],
        )

        transitions = self.orchestrator.advance_active_runs()
        self.assertEqual(len(transitions), 1)
        self.assertIn("already_done", transitions[0])
        # Never called send-message for /new or /full-flow
        self.assertEqual(len(self.recorded_commands), 1)

        done_issue = self.repo.get_issue(issue.id)
        self.assertEqual(done_issue.status, models.IssueStatus.DONE)
        self.assertEqual(done_issue.current_stage, models.RunStage.COMPLETED)
        runs = self.repo.list_runs(issue.id)
        self.assertEqual(runs[0].status, models.WorkflowRunStatus.COMPLETED)
        events = [e.event_type for e in self.repo.list_events(issue.id)]
        self.assertIn("validity_already_done", events)

    def test_obsolete_short_circuits_to_cancelled_with_rationale(self):
        issue = self._create_ready_issue("Update removed legacy webhook client")
        self.orchestrator.start_issue(issue.id)
        self.assertEqual(len(self.recorded_commands), 1)

        verdict_json = json.dumps(
            {
                "verdict": "obsolete",
                "rationale": "Legacy webhook client was removed in favor of event bus",
                "evidence": ["commit 77bb22"],
                "related_changes": ["Deleted src/webhooks/client.py"],
                "updated_context": None,
            }
        )
        self._write_transcript(
            self.next_cid,
            [
                {
                    "step_index": 1,
                    "source": "MODEL",
                    "type": "PLANNER_RESPONSE",
                    "status": "DONE",
                    "content": f"```json\n{verdict_json}\n```",
                    "tool_calls": [],
                }
            ],
        )

        transitions = self.orchestrator.advance_active_runs()
        self.assertEqual(len(transitions), 1)
        self.assertIn("obsolete", transitions[0])
        self.assertEqual(len(self.recorded_commands), 1)

        cancelled_issue = self.repo.get_issue(issue.id)
        self.assertEqual(cancelled_issue.status, models.IssueStatus.CANCELLED)
        self.assertEqual(cancelled_issue.current_stage, models.RunStage.CANCELLED)
        self.assertIn("Legacy webhook client was removed", cancelled_issue.last_error or "")
        runs = self.repo.list_runs(issue.id)
        self.assertEqual(runs[0].status, models.WorkflowRunStatus.CANCELLED)
        events = [e.event_type for e in self.repo.list_events(issue.id)]
        self.assertIn("validity_obsolete", events)

    def test_unparseable_verdict_fails_safe_to_new(self):
        issue = self._create_ready_issue("Unstructured response fallback test")
        self.orchestrator.start_issue(issue.id)

        self._write_transcript(
            self.next_cid,
            [
                {
                    "step_index": 1,
                    "source": "MODEL",
                    "type": "PLANNER_RESPONSE",
                    "status": "DONE",
                    "content": "Everything looks valid, ready to plan.",
                    "tool_calls": [],
                }
            ],
        )

        transitions = self.orchestrator.advance_active_runs()
        self.assertEqual(len(transitions), 1)
        self.assertEqual(len(self.recorded_commands), 2)
        self.assertTrue(self.recorded_commands[1][0][-1].startswith(f"/new {issue.id}:"))
        events = [e.event_type for e in self.repo.list_events(issue.id)]
        self.assertIn("validity_parse_fallback", events)

    def test_skip_validity_check_bypasses_stage_0(self):
        issue = self._create_ready_issue("Bypass Stage 0 test")
        res = self.orchestrator.start_issue(issue.id, skip_validity_check=True)
        self.assertTrue(res.dispatched)
        self.assertEqual(res.issue.current_stage, models.RunStage.NEW)
        self.assertEqual(res.run.stage, models.RunStage.NEW)
        self.assertTrue(self.recorded_commands[0][0][-1].startswith(f"/new {issue.id}:"))

    def test_truncated_compact_transcript_reads_full_verdict_from_transcript_full(self):
        issue = self._create_ready_issue("Truncated compact transcript regression")
        self.orchestrator.start_issue(issue.id)

        log_dir = self.brain_dir / self.next_cid / ".system_generated" / "logs"
        log_dir.mkdir(parents=True, exist_ok=True)
        # Compact transcript.jsonl truncates the opening ```json and verdict key
        (log_dir / "transcript.jsonl").write_text(
            json.dumps(
                {
                    "step_index": 1,
                    "source": "MODEL",
                    "type": "PLANNER_RESPONSE",
                    "status": "DONE",
                    "truncated_fields": ["content"],
                    "content": '..."updated_context": "Use refactored client v2"}\n```',
                    "tool_calls": [],
                }
            )
            + "\n",
            encoding="utf-8",
        )
        # Full transcript_full.jsonl retains the complete JSON payload
        full_verdict = json.dumps(
            {
                "verdict": "needs_update",
                "rationale": "Client was refactored to v2",
                "evidence": ["src/webhooks/client_v2.py"],
                "related_changes": ["Migrated client.py -> client_v2.py"],
                "updated_context": "Use refactored client v2",
            }
        )
        (log_dir / "transcript_full.jsonl").write_text(
            json.dumps(
                {
                    "step_index": 1,
                    "source": "MODEL",
                    "type": "PLANNER_RESPONSE",
                    "status": "DONE",
                    "content": f"Full analysis...\n```json\n{full_verdict}\n```",
                    "tool_calls": [],
                }
            )
            + "\n",
            encoding="utf-8",
        )

        transitions = self.orchestrator.advance_active_runs()
        self.assertEqual(len(transitions), 1)
        self.assertEqual(len(self.recorded_commands), 2)
        cmd_new = self.recorded_commands[1][0][-1]
        self.assertIn("Pre-Flight Validity Check Notes", cmd_new)
        self.assertIn("Use refactored client v2", cmd_new)
        events = [e.event_type for e in self.repo.list_events(issue.id)]
        self.assertIn("validity_needs_update", events)
        self.assertNotIn("validity_parse_fallback", events)


class TestOpenFileEndpoint(unittest.TestCase):
    def test_parse_file_uri_with_line_anchor(self):
        import tempfile
        from fastapi import HTTPException
        import api as todo_api

        with tempfile.NamedTemporaryFile(suffix=".py") as tmp:
            target, line = todo_api._parse_file_target(f"file://{tmp.name}#L42-L50")
            self.assertEqual(str(target), tmp.name)
            self.assertEqual(line, 42)

        with self.assertRaises(HTTPException) as ctx:
            todo_api._parse_file_target("relative/path.py")
        self.assertEqual(ctx.exception.status_code, 400)

        with self.assertRaises(HTTPException) as ctx:
            todo_api._parse_file_target("/nonexistent/file_12345.py")
        self.assertEqual(ctx.exception.status_code, 404)

    def test_open_file_launches_agy(self):
        import asyncio
        import tempfile
        from unittest.mock import patch
        import api as todo_api

        with tempfile.NamedTemporaryFile(suffix=".md") as tmp:
            req = todo_api.OpenFileRequest(path=f"file://{tmp.name}#L10")
            with patch.object(todo_api.shutil, "which", side_effect=lambda name: "/usr/bin/agy" if name == "agy" else None), \
                 patch.object(todo_api.subprocess, "Popen") as mock_popen:
                res = asyncio.run(todo_api.open_file_in_ide(req))
                self.assertTrue(res.ok)
                self.assertEqual(res.editor, "agy")
                self.assertEqual(res.path, tmp.name)
                mock_popen.assert_called_once()
                cmd = mock_popen.call_args[0][0]
                self.assertEqual(cmd, ["/usr/bin/agy", "--goto", f"{tmp.name}:10"])


class TestAnalyzerRunTracking(unittest.TestCase):
    def setUp(self):
        self.tmpdir = tempfile.TemporaryDirectory()
        self.root = Path(self.tmpdir.name)
        self.repo = IssueRepository(self.root / "issues.db")
        self.brain = self.root / "brain"
        self.brain.mkdir()
        self.proj = self.root / "proj"
        self.proj.mkdir()
        (self.proj / "CONTEXT.md").write_text("# Spec\n", encoding="utf-8")
        self.cids = iter(
            [
                "11111111-1111-4111-8111-111111111111",
                "22222222-2222-4222-8222-222222222222",
                "33333333-3333-4333-8333-333333333333",
            ]
        )

        def fake_runner(cmd, cwd, timeout):
            return CommandResult(returncode=0, stdout=next(self.cids), stderr="")

        self.orchestrator = WorkflowOrchestrator(
            self.repo,
            command_runner=fake_runner,
            binary_resolver=lambda: "/usr/local/bin/agentapi",
            brain_dirs=[self.brain],
            idle_grace_seconds=0,
        )

    def tearDown(self):
        self.tmpdir.cleanup()

    def _write_transcript(self, cid: str, records: list):
        log_dir = self.brain / cid / ".system_generated" / "logs"
        log_dir.mkdir(parents=True, exist_ok=True)
        path = log_dir / "transcript.jsonl"
        path.write_text("\n".join(json.dumps(r) for r in records) + "\n", encoding="utf-8")

    def test_post_pr_and_spec_sync_create_and_advance_analyzer_runs(self):
        res = self.orchestrator.trigger_post_pr_analyzers(
            str(self.proj),
            merge_sha="abcdef1234567890",
            pr_number=42,
            pr_title="Add feature",
            run_code_improve=True,
            run_cartographer=True,
            trigger_source="manual_pr_scan",
        )
        self.assertEqual(res.status, "ok")
        active = self.repo.get_active_analyzer_runs(str(self.proj))
        self.assertEqual(len(active), 2)
        kinds = {a.kind for a in active}
        self.assertEqual(kinds, {models.AnalyzerKind.CODE_IMPROVE, models.AnalyzerKind.CARTOGRAPHER})
        for a in active:
            self.assertEqual(a.trigger_source, "manual_pr_scan")
            self.assertEqual(a.label, "PR #42")

        ci_run = next(a for a in active if a.kind == models.AnalyzerKind.CODE_IMPROVE)
        cart_run = next(a for a in active if a.kind == models.AnalyzerKind.CARTOGRAPHER)

        # In-progress step updates last_step_index while staying active
        self._write_transcript(
            ci_run.conversation_id,
            [
                {
                    "step_index": 2,
                    "source": "MODEL",
                    "type": "PLANNER_RESPONSE",
                    "status": "RUNNING",
                    "content": "Inspecting diff...",
                    "tool_calls": [{"name": "read_file"}],
                }
            ],
        )
        transitions = self.orchestrator.advance_active_analyzers()
        self.assertEqual(transitions, [])
        refreshed_ci = next(
            a for a in self.repo.get_active_analyzer_runs(str(self.proj)) if a.id == ci_run.id
        )
        self.assertEqual(refreshed_ci.last_step_index, 2)

        # Code-improve completes, cartographer errors
        self._write_transcript(
            ci_run.conversation_id,
            [
                {
                    "step_index": 3,
                    "source": "MODEL",
                    "type": "PLANNER_RESPONSE",
                    "status": "DONE",
                    "content": "Ingested 2 candidates.",
                    "tool_calls": [],
                }
            ],
        )
        self._write_transcript(
            cart_run.conversation_id,
            [
                {
                    "step_index": 1,
                    "source": "MODEL",
                    "type": "PLANNER_RESPONSE",
                    "status": "ERROR",
                    "content": "Fatal error",
                    "tool_calls": [],
                }
            ],
        )
        transitions2 = self.orchestrator.advance_active_analyzers()
        self.assertEqual(len(transitions2), 2)
        self.assertEqual(self.repo.get_active_analyzer_runs(str(self.proj)), [])

        history = {r.id: r for r in self.repo.list_analyzer_runs(str(self.proj))}
        self.assertEqual(history[ci_run.id].status, models.AnalyzerRunStatus.COMPLETED)
        self.assertEqual(history[cart_run.id].status, models.AnalyzerRunStatus.FAILED)

        # Spec-change also registers a running cartographer analyzer
        spec_res = self.orchestrator.poll_spec_changes(str(self.proj), force=True)
        self.assertEqual(spec_res.status, "ok")
        spec_active = self.repo.get_active_analyzer_runs(str(self.proj))
        self.assertEqual(len(spec_active), 1)
        self.assertEqual(spec_active[0].kind, models.AnalyzerKind.CARTOGRAPHER)
        self.assertEqual(spec_active[0].trigger_source, "manual_spec_sync")


if __name__ == "__main__":
    unittest.main()
