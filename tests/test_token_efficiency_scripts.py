#!/usr/bin/env python3
"""
Unit & Integration Tests for Todo Issues Token Efficiency Upgrades:
1. Adaptive Stage 2 swarm gate (`should_use_swarm_for_stage2`, `count_compiled_plan_tasks`),
   single-agent Stage 1 `/new`, fresh Stage 2 conversation split, and Stage 1+2 token continuity.
2. Deterministic 0-token multi-factor candidate ranking (`blocks` leverage, category, size, `seen_count`).
3. All 5 Pydantic-typed CLI scripts (`ti_context.py`, `ti_ingest.py`, `ti_closeout_preflight.py`,
   `ti_merge_worktree.py`, `ti_wave_capsule.py`).
"""

from __future__ import annotations

import io
import json
import subprocess
import sys
import tempfile
import unittest
from contextlib import redirect_stdout
from pathlib import Path

PLUGIN_DIR = Path(__file__).resolve().parent.parent
SCRIPTS_DIR = PLUGIN_DIR / "scripts"
REPO_ROOT = PLUGIN_DIR.parent.parent
for _p in (SCRIPTS_DIR, PLUGIN_DIR, REPO_ROOT):
    if str(_p) not in sys.path:
        sys.path.insert(0, str(_p))

from scripts import (  # noqa: E402
    models as sm,
    ti_closeout_preflight,
    ti_context,
    ti_ingest,
    ti_merge_worktree,
    ti_wave_capsule,
)
from todo_issues_core import models, save_sidecar_config  # noqa: E402
from todo_issues_core.storage import IssueRepository  # noqa: E402
from todo_issues_core.tokens import IssueTokenTracker  # noqa: E402
from todo_issues_core.workflow import (  # noqa: E402
    CommandResult,
    WorkflowOrchestrator,
    build_full_flow_prompt,
    build_new_command_prompt,
    count_compiled_plan_tasks,
    should_use_swarm_for_stage2,
)


def _run_cli(main_fn, argv: list[str]) -> tuple[int, str]:
    buf = io.StringIO()
    with redirect_stdout(buf):
        rc = main_fn(argv)
    return rc, buf.getvalue()


class TestAdaptiveSwarmAndStage2Split(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)
        self.project_dir = self.root / "proj"
        self.project_dir.mkdir(parents=True, exist_ok=True)
        self.brain_dir = self.root / "brain"
        self.brain_dir.mkdir(parents=True, exist_ok=True)
        self.repo = IssueRepository(self.root / "issues.db")

        self.cid_seq = 0
        self.commands: list[tuple[list[str], str | None]] = []

        def runner(cmd, cwd, timeout):
            self.commands.append((cmd, cwd))
            if "new-conversation" in cmd:
                self.cid_seq += 1
                cid = f"00000000-0000-0000-0000-{self.cid_seq:012d}"
                return CommandResult(returncode=0, stdout=f"Created {cid}")
            return CommandResult(returncode=0, stdout="OK")

        self.orch = WorkflowOrchestrator(
            self.repo,
            command_runner=runner,
            binary_resolver=lambda: "/usr/local/bin/agentapi",
            brain_dirs=[self.brain_dir],
            idle_grace_seconds=0.0,
            validity_check_enabled=False,
        )

    def tearDown(self) -> None:
        self.tmp.cleanup()

    def _write_transcript(self, cid: str, steps: list[dict]) -> None:
        p = self.brain_dir / cid / ".system_generated" / "logs" / "transcript.jsonl"
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text("\n".join(json.dumps(s) for s in steps) + "\n", encoding="utf-8")

    def test_stage1_always_single_agent_new_and_stage2_fresh_conversation_tracks_both_tokens(self) -> None:
        iss = self.repo.create_issue(
            models.IssueCreateRequest(
                title="Multi-wave architecture feature",
                status=models.IssueStatus.READY,
                project_path=str(self.project_dir),
                stop_phase=models.FlowStopPhase.PHASE_2,
            )
        )
        # Stage 1 always emits /new (never /swarm during Stage 1 planning)
        p1 = build_new_command_prompt(iss, use_swarm=True)
        self.assertTrue(p1.startswith(f"/new {iss.id}:"))
        self.assertNotIn("/swarm", p1)

        # Write a 5-task compiled plan so adaptive swarm gate activates in Stage 2
        plan_dir = self.project_dir / ".agents" / "plans" / "arch-feat" / "compiled"
        plan_dir.mkdir(parents=True, exist_ok=True)
        (plan_dir / "waves.json").write_text(
            json.dumps({"waves": [[{"id": f"T{i}"} for i in range(1, 6)]]}),
            encoding="utf-8",
        )
        self.assertEqual(count_compiled_plan_tasks(str(self.project_dir)), 5)

        self.orch.start_issue(iss.id, use_swarm=True)
        stage1_cid = "00000000-0000-0000-0000-000000000001"
        self.assertEqual(self.repo.get_issue(iss.id).conversation_id, stage1_cid)

        self._write_transcript(
            stage1_cid,
            [
                {
                    "step_index": 1,
                    "created_at": "2026-12-13T01:00:00Z",
                    "source": "MODEL",
                    "type": "PLANNER_RESPONSE",
                    "status": "DONE",
                    "content": "Plan ready.",
                    "input_tokens": 1200,
                    "cache_read_tokens": 3000,
                    "output_tokens": 400,
                    "tool_calls": [],
                }
            ],
        )

        transitions = self.orch.advance_active_runs(use_swarm=True)
        self.assertEqual(len(transitions), 1)
        self.assertIn("Stage 2 (/swarm /full-flow-todo 2)", transitions[0])

        stage2_cid = "00000000-0000-0000-0000-000000000002"
        self.assertNotEqual(stage1_cid, stage2_cid)
        self.assertEqual(self.repo.get_issue(iss.id).conversation_id, stage2_cid)
        stage2_cmd = self.commands[-1][0]
        self.assertIn("new-conversation", stage2_cmd)
        self.assertIn("Requested Mode / Stop Phase: `2`", stage2_cmd[-1])
        self.assertIn("Do NOT spawn `monitor` by default", stage2_cmd[-1])

        # Write Stage 2 transcript tokens and verify BOTH Stage 1 + Stage 2 conversations are summed
        self._write_transcript(
            stage2_cid,
            [
                {
                    "step_index": 1,
                    "created_at": "2026-12-13T01:05:00Z",
                    "source": "MODEL",
                    "type": "PLANNER_RESPONSE",
                    "status": "DONE",
                    "content": "Phase 2 done.",
                    "input_tokens": 800,
                    "cache_read_tokens": 2000,
                    "output_tokens": 200,
                    "tool_calls": [],
                }
            ],
        )
        tracker = IssueTokenTracker(self.repo, brain_dirs=[self.brain_dir])
        usage = tracker.sync_issue_tokens(iss.id, force=True)
        self.assertIsNotNone(usage)
        self.assertEqual(usage.conversation_count, 2)
        self.assertEqual(usage.total_tokens, (1200 + 3000 + 400) + (800 + 2000 + 200))

    def test_adaptive_swarm_gate_bypasses_swarm_for_quick_and_small_plans(self) -> None:
        self.assertFalse(should_use_swarm_for_stage2(models.FlowStopPhase.QUICK, use_swarm=True, plan_task_count=8))
        self.assertFalse(should_use_swarm_for_stage2(models.FlowStopPhase.FULL, use_swarm=True, plan_task_count=2, min_swarm_tasks=4))
        self.assertTrue(should_use_swarm_for_stage2(models.FlowStopPhase.FULL, use_swarm=True, plan_task_count=4, min_swarm_tasks=4))
        self.assertEqual(build_full_flow_prompt(models.FlowStopPhase.QUICK, use_swarm=True), "/full-flow-todo quick")


class TestDeterministicCandidateRanking(unittest.TestCase):
    def test_ranking_prefers_unblocking_leverage_and_harden_over_docs(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            repo = IssueRepository(Path(tmp) / "rank.db")
            proj = "/repo/tarot"

            doc_iss = repo.create_issue(
                models.IssueCreateRequest(
                    title="Document minor config note",
                    priority=models.IssuePriority.HIGH,
                    status=models.IssueStatus.READY,
                    labels=["document", "size:L"],
                    project_path=proj,
                )
            )
            anchor_iss = repo.create_issue(
                models.IssueCreateRequest(
                    title="Harden core schema validation",
                    priority=models.IssuePriority.HIGH,
                    status=models.IssueStatus.READY,
                    labels=["harden", "size:S"],
                    project_path=proj,
                )
            )
            downstream = repo.create_issue(
                models.IssueCreateRequest(
                    title="Wire UI to validated schema",
                    priority=models.IssuePriority.CRITICAL,
                    status=models.IssueStatus.BACKLOG,
                    depends_on=[anchor_iss.id],
                    project_path=proj,
                )
            )
            self.assertIn(anchor_iss.id, repo.get_issue(downstream.id).blocked_by)

            ranked = repo.list_open_feature_issues(proj)
            self.assertEqual([i.id for i in ranked], [anchor_iss.id, doc_iss.id])
            self.assertEqual(repo.pick_next_ready_issue(proj).id, anchor_iss.id)
            self.assertFalse(models.SidecarConfig().autonomous_use_selector_agent)


class TestCustomTokenEfficiencyScripts(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)
        self.db_path = self.root / "issues.db"
        self.cfg_path = self.root / "config.json"
        self.repo_dir = self.root / "sample-repo"
        self.repo_dir.mkdir(parents=True, exist_ok=True)

        subprocess.run(["git", "init", "-b", "main"], cwd=str(self.repo_dir), check=True, stdout=subprocess.PIPE, stderr=subprocess.PIPE)
        subprocess.run(["git", "config", "user.email", "test@example.com"], cwd=str(self.repo_dir), check=True)
        subprocess.run(["git", "config", "user.name", "Tester"], cwd=str(self.repo_dir), check=True)
        (self.repo_dir / "CONTEXT.md").write_text("# Domain Context\n\n## Core Terms\nInitial spec.\n", encoding="utf-8")
        (self.repo_dir / "docs").mkdir(exist_ok=True)
        (self.repo_dir / "docs" / "arch.md").write_text("# Architecture\n\n## Seams\nDeep module.\n", encoding="utf-8")
        subprocess.run(["git", "add", "-A"], cwd=str(self.repo_dir), check=True)
        subprocess.run(["git", "commit", "-m", "chore: initial commit"], cwd=str(self.repo_dir), check=True, stdout=subprocess.PIPE)

        save_sidecar_config(
            models.SidecarConfig(
                enabled=True,
                active_project=str(self.repo_dir),
                issue_creation_enabled=True,
                cartographer_enabled=True,
                code_improve_enabled=True,
            ),
            self.cfg_path,
        )

    def tearDown(self) -> None:
        self.tmp.cleanup()

    def test_ti_context_master_switch_gate_and_spec_delta_and_ti_ingest_dag(self) -> None:
        # 1. Master switch disabled -> exits 2 immediately
        save_sidecar_config(
            models.SidecarConfig(issue_creation_enabled=False),
            self.cfg_path,
        )
        rc_blocked, out_blocked = _run_cli(
            ti_context.main,
            ["post-pr", "--project", str(self.repo_dir), "--db", str(self.db_path), "--config", str(self.cfg_path), "--gate", "code-improve"],
        )
        self.assertEqual(rc_blocked, 2)
        self.assertIn("BLOCKED", out_blocked)

        # Re-enable switches
        save_sidecar_config(models.SidecarConfig(), self.cfg_path)

        # 2. ti_ingest create mode: topological split DAG (c2 listed BEFORE c1!) + depends_on => backlog
        split_file = self.root / "split.json"
        split_file.write_text(
            json.dumps(
                {
                    "mode": "create",
                    "feature": "order-pipeline",
                    "items": [
                        {
                            "client_ref": "c2",
                            "title": "Migrate callers to OrderPipeline",
                            "priority": "medium",
                            "status": "ready",
                            "depends_on": ["c1"],
                            "target_files": ["src/caller.py"],
                        },
                        {
                            "client_ref": "c1",
                            "title": "Create deep OrderPipeline module",
                            "priority": "high",
                            "status": "ready",
                            "depends_on": [],
                            "target_files": ["src/pipeline.py"],
                        },
                    ],
                }
            ),
            encoding="utf-8",
        )
        rc_create, out_create = _run_cli(
            ti_ingest.main,
            ["--project", str(self.repo_dir), "--file", str(split_file), "--db", str(self.db_path), "--config", str(self.cfg_path), "--direct-db", "--json"],
        )
        self.assertEqual(rc_create, 0)
        rec = sm.SubmissionReceipt.model_validate_json(out_create)
        self.assertEqual(rec.created_count, 2)
        self.assertEqual(rec.results[0].issue_id, "ISS-001")
        self.assertEqual(rec.results[0].status, "ready")
        self.assertEqual(rec.results[1].issue_id, "ISS-002")
        self.assertEqual(rec.results[1].status, "backlog")
        self.assertEqual(rec.results[1].depends_on, ["ISS-001"])

        # 3. Cycle detection rejects cyclic client_ref batch cleanly
        cycle_file = self.root / "cycle.json"
        cycle_file.write_text(
            json.dumps(
                {
                    "mode": "ingest",
                    "items": [
                        {"client_ref": "a", "title": "Task A", "depends_on": ["b"]},
                        {"client_ref": "b", "title": "Task B", "depends_on": ["a"]},
                    ],
                }
            ),
            encoding="utf-8",
        )
        rc_cyc, _ = _run_cli(
            ti_ingest.main,
            ["--project", str(self.repo_dir), "--file", str(cycle_file), "--db", str(self.db_path), "--config", str(self.cfg_path), "--direct-db", "--json"],
        )
        self.assertEqual(rc_cyc, 1)

        # 4. ti_context spec-sync tracks per-file hashes so unchanged docs are indexed by headings only
        rc_s1, out_s1 = _run_cli(
            ti_context.main,
            ["spec-sync", "--project", str(self.repo_dir), "--db", str(self.db_path), "--config", str(self.cfg_path), "--json"],
        )
        self.assertEqual(rc_s1, 0)
        d1 = sm.ContextDigest.model_validate_json(out_s1)
        self.assertEqual(len(d1.changed_specs), 2)

        # Modify only CONTEXT.md; docs/arch.md must move to unchanged_spec_headings
        (self.repo_dir / "CONTEXT.md").write_text("# Domain Context\n\n## Core Terms\nUpdated spec.\n", encoding="utf-8")
        rc_s2, out_s2 = _run_cli(
            ti_context.main,
            ["spec-sync", "--project", str(self.repo_dir), "--db", str(self.db_path), "--config", str(self.cfg_path), "--json"],
        )
        self.assertEqual(rc_s2, 0)
        d2 = sm.ContextDigest.model_validate_json(out_s2)
        self.assertEqual([s.path for s in d2.changed_specs], ["CONTEXT.md"])
        self.assertEqual([s.path for s in d2.unchanged_spec_headings], ["docs/arch.md"])

    def test_wave_capsule_closeout_preflight_and_local_worktree_merge(self) -> None:
        # Provision an issue worktree
        wt_dir = self.repo_dir / ".worktrees" / "iss-001-feat"
        subprocess.run(
            ["git", "worktree", "add", "-b", "feature/iss-001-feat", str(wt_dir), "main"],
            cwd=str(self.repo_dir),
            check=True,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
        )

        # 1. ti_wave_capsule brief + land (including transitive blocked propagation)
        plan_dir = wt_dir / ".agents" / "plans" / "feat"
        plan_dir.mkdir(parents=True, exist_ok=True)
        (plan_dir / "handoff.md").write_text(
            "# Handoff\n## Critical Constraints & Risks\n- Use Pydantic v2 models strictly\n",
            encoding="utf-8",
        )
        (plan_dir / "graph.json").write_text(
            json.dumps(
                {
                    "tasks": [
                        {"id": "T1", "title": "Add schema", "status": "not_started", "files": ["a.py"], "produces": ["ModelA"]},
                        {"id": "T2", "title": "Add service", "status": "planned", "files": ["b.py"], "depends_on": []},
                        {"id": "T3", "title": "Wire endpoint", "status": "todo", "files": ["c.py"], "depends_on": ["T2"]},
                    ]
                }
            ),
            encoding="utf-8",
        )
        rc_b, out_b = _run_cli(
            ti_wave_capsule.main,
            ["brief", "--cwd", str(wt_dir), "--init-status", "--json"],
        )
        self.assertEqual(rc_b, 0)
        bundle = sm.WaveBriefBundle.model_validate_json(out_b)
        self.assertEqual(len(bundle.capsules), 2)
        t1_cap = next(c for c in bundle.capsules if c.task_id == "T1")
        self.assertEqual(t1_cap.do_not_touch_files, ["b.py"])
        self.assertIn("Use Pydantic v2 models strictly", t1_cap.worker_brief)

        rc_l, out_l = _run_cli(
            ti_wave_capsule.main,
            ["land", "--cwd", str(wt_dir), "--done", "T1::ModelA landed", "--failed", "T2:boom", "--no-cherry-pick"],
        )
        self.assertEqual(rc_l, 0)
        land_rec = sm.WaveLandReceipt.model_validate_json(out_l)
        self.assertEqual(land_rec.updated_done, ["T1"])
        self.assertEqual(land_rec.updated_failed, ["T2"])
        self.assertEqual(land_rec.updated_blocked, ["T3"])

        # 2. ti_closeout_preflight inspect + ship (--no-push --no-pr)
        (wt_dir / "feature.py").write_text("VALUE = 42\n", encoding="utf-8")
        (wt_dir / ".env.secret").write_text("SECRET=1\n", encoding="utf-8")
        rc_ins, out_ins = _run_cli(
            ti_closeout_preflight.main,
            ["inspect", "--cwd", str(wt_dir), "--db", str(self.db_path), "--run-checks", "--test-cmd", "python3 -c 'assert 1 == 1'"],
        )
        self.assertEqual(rc_ins, 0)
        ins_rep = sm.CloseoutInspectReport.model_validate_json(out_ins)
        self.assertTrue(ins_rep.is_worktree)
        self.assertEqual(ins_rep.issue_id, "ISS-001")
        self.assertIn(".env.secret", ins_rep.forbidden_files)
        (wt_dir / ".env.secret").unlink()

        rc_ship, out_ship = _run_cli(
            ti_closeout_preflight.main,
            ["ship", "--cwd", str(wt_dir), "--message", "feat: add value module", "--no-push", "--no-pr"],
        )
        self.assertEqual(rc_ship, 0)
        ship_rec = sm.CloseoutShipReceipt.model_validate_json(out_ship)
        self.assertTrue(ship_rec.commit_sha)

        # 3. ti_merge_worktree --local-only --no-hook merges into MAIN_REPO and deletes worktree
        rc_m, out_m = _run_cli(
            ti_merge_worktree.main,
            ["--worktree", str(wt_dir), "--local-only", "--no-hook"],
        )
        self.assertEqual(rc_m, 0)
        merge_rec = sm.MergeWorktreeReceipt.model_validate_json(out_m)
        self.assertTrue(merge_rec.worktree_removed)
        self.assertFalse(wt_dir.exists())
        self.assertTrue((self.repo_dir / "feature.py").is_file())


if __name__ == "__main__":
    unittest.main()
