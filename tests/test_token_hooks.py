#!/usr/bin/env python3
"""Tests that IssueTokenTracker is hooked into orchestrators and the daemon."""

from __future__ import annotations

import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

PLUGIN_DIR = Path(__file__).resolve().parent.parent
REPO_ROOT = PLUGIN_DIR.parent.parent
for p in (PLUGIN_DIR, REPO_ROOT):
    if str(p) not in sys.path:
        sys.path.insert(0, str(p))

from sidecar.daemon import TodoIssuesDaemon
from todo_issues_core import models
from todo_issues_core.diagram_orchestrator import DiagramOrchestrator
from todo_issues_core.storage import IssueRepository
from todo_issues_core.workflow import WorkflowOrchestrator

SYNC = "todo_issues_core.tokens.IssueTokenTracker.sync_issue_tokens"


class TokenHookTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.brain = Path(self.tmp.name) / "brain"
        self.brain.mkdir()
        self.repo = IssueRepository(Path(self.tmp.name) / "i.db")
        self.wf = WorkflowOrchestrator(self.repo, brain_dirs=[self.brain], use_worktrees=False)
        self.issue = self.repo.create_issue(
            models.IssueCreateRequest(title="T", status=models.IssueStatus.READY),
            default_project="/repo/a",
        )

    def tearDown(self):
        self.tmp.cleanup()

    def test_tracker_receives_brain_dirs(self):
        self.assertEqual(self.wf._token_tracker.brain_dirs, [self.brain])

    def test_cancel_issue_syncs(self):
        with patch(SYNC, return_value=None) as m:
            res = self.wf.cancel_issue(self.issue.id)
        self.assertEqual(res.status, "ok")
        m.assert_called_with(self.issue.id, force=True)

    def test_sync_errors_do_not_break_cancel(self):
        with patch(SYNC, side_effect=RuntimeError("boom")):
            res = self.wf.cancel_issue(self.issue.id)
        self.assertEqual(res.status, "ok")

    def test_diagram_advance_swallows_sync_errors(self):
        diag = DiagramOrchestrator(self.repo, workflow_orchestrator=self.wf, diagrams_dir=Path(self.tmp.name) / "d")
        with patch(SYNC, side_effect=RuntimeError("boom")):
            self.assertEqual(diag.advance_diagram_jobs(), [])

    def test_complete_diagram_syncs(self):
        diag = DiagramOrchestrator(self.repo, workflow_orchestrator=self.wf, diagrams_dir=Path(self.tmp.name) / "d")
        with patch(SYNC, return_value=None) as m:
            out = diag.complete_diagram(
                self.issue.id,
                models.DiagramCompleteRequest(status=models.DiagramStatus.FAILED, error_message="x"),
            )
        self.assertIsNotNone(out)
        m.assert_called_with(self.issue.id, force=True)

    def test_daemon_tick_syncs_active(self):
        import asyncio

        d = TodoIssuesDaemon(
            repo=self.repo,
            orchestrator=self.wf,
            config_path=Path(self.tmp.name) / "c.json",
            state_path=Path(self.tmp.name) / "s.json",
        )
        with patch.object(d.token_tracker, "sync_active_issues", side_effect=RuntimeError("x")) as m:
            asyncio.run(d.tick())
        m.assert_called_once()
        self.assertEqual(d.token_tracker.brain_dirs, [self.brain])


if __name__ == "__main__":
    unittest.main()
