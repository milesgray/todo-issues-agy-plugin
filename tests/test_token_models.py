#!/usr/bin/env python3
"""Unit tests for Pydantic v2 token-tracking models in plugins/todo-issues/sidecar/models.py."""

from __future__ import annotations

import json
import sys
import unittest
from pathlib import Path

from pydantic import ValidationError

PLUGIN_DIR = Path(__file__).resolve().parent.parent
REPO_ROOT = PLUGIN_DIR.parent.parent
for p in (PLUGIN_DIR, REPO_ROOT):
    if str(p) not in sys.path:
        sys.path.insert(0, str(p))

from todo_issues_core import models  # noqa: E402


class TestTokenModels(unittest.TestCase):
    def test_conversation_token_role_values(self) -> None:
        self.assertEqual(models.ConversationTokenRole.MAIN.value, "main")
        self.assertEqual(models.ConversationTokenRole.SUBAGENT.value, "subagent")
        self.assertEqual(models.ConversationTokenRole.SWARM_WORKER.value, "swarm_worker")
        self.assertEqual(models.ConversationTokenRole.DIAGRAM.value, "diagram")
        self.assertEqual(
            [r.value for r in models.ConversationTokenRole],
            ["main", "subagent", "swarm_worker", "diagram"],
        )

    def test_issue_token_usage_defaults_and_extra_ignore(self) -> None:
        usage = models.IssueTokenUsage.model_validate({"unknown_field": "ignored", "nested": {"a": 1}})
        self.assertEqual(usage.input_tokens, 0)
        self.assertEqual(usage.cache_read_tokens, 0)
        self.assertEqual(usage.output_tokens, 0)
        self.assertEqual(usage.total_tokens, 0)
        self.assertEqual(usage.non_cached_tokens, 0)
        self.assertEqual(usage.conversation_count, 0)
        self.assertEqual(usage.subagent_count, 0)
        self.assertEqual(usage.step_count, 0)
        self.assertIsNone(usage.last_synced_at)
        self.assertFalse(usage.is_live)
        self.assertNotIn("unknown_field", usage.model_dump())

    def test_issue_token_usage_non_negative_constraints(self) -> None:
        for field_name in (
            "input_tokens",
            "cache_read_tokens",
            "output_tokens",
            "total_tokens",
            "non_cached_tokens",
            "conversation_count",
            "subagent_count",
            "step_count",
        ):
            with self.subTest(field=field_name):
                with self.assertRaises(ValidationError):
                    models.IssueTokenUsage(**{field_name: -1})

    def test_conversation_token_record_defaults_constraints_and_extra_ignore(self) -> None:
        record = models.ConversationTokenRecord.model_validate(
            {
                "issue_id": "ISS-001",
                "conversation_id": "conv-123",
                "extra_key": 42,
            }
        )
        self.assertEqual(record.issue_id, "ISS-001")
        self.assertEqual(record.conversation_id, "conv-123")
        self.assertEqual(record.role, models.ConversationTokenRole.MAIN)
        self.assertIsNone(record.agent_name)
        self.assertIsNone(record.parent_conversation_id)
        self.assertIsNone(record.model)
        self.assertEqual(record.input_tokens, 0)
        self.assertEqual(record.cache_read_tokens, 0)
        self.assertEqual(record.output_tokens, 0)
        self.assertEqual(record.total_tokens, 0)
        self.assertEqual(record.step_count, 0)
        self.assertEqual(record.file_mtime, 0.0)
        self.assertEqual(record.file_size, 0)
        self.assertTrue(record.updated_at)
        self.assertNotIn("extra_key", record.model_dump())

        for field_name in (
            "input_tokens",
            "cache_read_tokens",
            "output_tokens",
            "total_tokens",
            "step_count",
            "file_size",
        ):
            with self.subTest(field=field_name):
                with self.assertRaises(ValidationError):
                    models.ConversationTokenRecord(
                        issue_id="ISS-001",
                        conversation_id="conv-123",
                        **{field_name: -1},
                    )

        with self.assertRaises(ValidationError):
            models.ConversationTokenRecord(
                issue_id="ISS-001",
                conversation_id="conv-123",
                file_mtime=-0.1,
            )

    def test_issue_backward_compatible_without_token_usage(self) -> None:
        legacy_payload = {
            "id": "ISS-099",
            "title": "Legacy issue without token_usage",
            "legacy_extra_column": "ignore-me",
        }
        issue = models.Issue.model_validate(legacy_payload)
        self.assertIsInstance(issue.token_usage, models.IssueTokenUsage)
        self.assertEqual(issue.token_usage.total_tokens, 0)
        self.assertFalse(issue.token_usage.is_live)
        self.assertIsNone(issue.token_usage.last_synced_at)

        raw_json = issue.model_dump_json()
        reloaded = models.Issue.model_validate_json(raw_json)
        self.assertEqual(reloaded, issue)

    def test_breakdown_and_live_responses_round_trip(self) -> None:
        usage = models.IssueTokenUsage(
            input_tokens=1000,
            cache_read_tokens=400,
            output_tokens=250,
            total_tokens=1250,
            non_cached_tokens=850,
            conversation_count=2,
            subagent_count=1,
            step_count=7,
            last_synced_at="2026-12-08T00:00:00+00:00",
            is_live=True,
        )
        record = models.ConversationTokenRecord(
            issue_id="ISS-100",
            conversation_id="conv-sub-1",
            role=models.ConversationTokenRole.SWARM_WORKER,
            agent_name="worker-t1",
            parent_conversation_id="conv-main-1",
            model="gemini-2.5-pro",
            input_tokens=600,
            cache_read_tokens=200,
            output_tokens=150,
            total_tokens=750,
            step_count=4,
            file_mtime=1733616000.5,
            file_size=4096,
            updated_at="2026-12-08T00:00:00+00:00",
        )
        breakdown = models.IssueTokenBreakdownResponse.model_validate(
            {
                "issue_id": "ISS-100",
                "token_usage": usage.model_dump(mode="json"),
                "conversations": [record.model_dump(mode="json")],
                "extra_envelope": True,
            }
        )
        breakdown_round_trip = models.IssueTokenBreakdownResponse.model_validate_json(
            breakdown.model_dump_json()
        )
        self.assertEqual(breakdown_round_trip, breakdown)
        self.assertEqual(
            breakdown_round_trip.conversations[0].role,
            models.ConversationTokenRole.SWARM_WORKER,
        )

        live_item = models.LiveIssueTokensItem.model_validate(
            {
                "issue_id": "ISS-100",
                "status": "implementing",
                "token_usage": usage.model_dump(mode="json"),
                "unexpected": "drop",
            }
        )
        self.assertEqual(live_item.diagram_status, models.DiagramStatus.NONE)
        live_response = models.LiveIssueTokensResponse(
            items=[live_item],
            synced_at="2026-12-08T00:00:01+00:00",
        )
        parsed_json = json.loads(live_response.model_dump_json())
        self.assertEqual(len(parsed_json["items"]), 1)
        self.assertEqual(parsed_json["items"][0]["status"], "implementing")
        self.assertEqual(parsed_json["items"][0]["diagram_status"], "none")
        live_round_trip = models.LiveIssueTokensResponse.model_validate_json(
            live_response.model_dump_json()
        )
        self.assertEqual(live_round_trip, live_response)

    def test_response_defaults(self) -> None:
        breakdown = models.IssueTokenBreakdownResponse(issue_id="ISS-200")
        self.assertEqual(breakdown.conversations, [])
        self.assertEqual(breakdown.token_usage.total_tokens, 0)

        live = models.LiveIssueTokensResponse()
        self.assertEqual(live.items, [])
        self.assertTrue(live.synced_at)


if __name__ == "__main__":
    unittest.main()
