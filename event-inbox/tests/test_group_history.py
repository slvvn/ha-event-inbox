"""Tests for stable group history identity and soft-deleted webhook attribution."""

from __future__ import annotations

import os
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

os.environ.setdefault("DATA_DIR", tempfile.mkdtemp(prefix="event-inbox-test-"))

from app import db


class GroupHistoryTest(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self._saved_paths = (
            db.DATA_DIR,
            db.DB_PATH,
            db.LEGACY_TOKEN_PATH,
            db.MCP_TOKEN_PATH,
            db.OPTIONS_PATH,
        )
        self.addCleanup(self._restore_paths)
        db.DATA_DIR = self.tmp.name
        db.DB_PATH = os.path.join(self.tmp.name, "events.db")
        db.LEGACY_TOKEN_PATH = os.path.join(self.tmp.name, "webhook_token")
        db.MCP_TOKEN_PATH = os.path.join(self.tmp.name, "mcp_token")
        db.OPTIONS_PATH = os.path.join(self.tmp.name, "options.json")
        db.init_db()

    def _restore_paths(self) -> None:
        (
            db.DATA_DIR,
            db.DB_PATH,
            db.LEGACY_TOKEN_PATH,
            db.MCP_TOKEN_PATH,
            db.OPTIONS_PATH,
        ) = self._saved_paths

    def _insert(self, webhook_id: int | None, name: str = "Test") -> int:
        body = (
            '{"name":"%s","message":"hello"}' % name
        ).encode("utf-8")
        return db.insert_event(
            "10.0.0.1",
            "application/json",
            body,
            webhook_id=webhook_id,
            received_at="2027-01-01T00:00:00.000Z",
        )

    def test_same_name_webhooks_do_not_mix_group_history(self) -> None:
        first = db.create_webhook("Duplicate")
        second = db.create_webhook("Duplicate")
        first_id = int(first["id"])
        second_id = int(second["id"])
        first_event = self._insert(first_id)
        second_event = self._insert(second_id)

        first_events = db.list_events(
            webhook_id=first_id, summary="Test"
        )
        second_events = db.list_events(
            webhook_id=second_id, summary="Test"
        )

        self.assertEqual([item["id"] for item in first_events["items"]], [first_event])
        self.assertEqual([item["id"] for item in second_events["items"]], [second_event])
        self.assertEqual(first_events["items"][0]["webhook_name"], "Duplicate")
        self.assertEqual(second_events["items"][0]["webhook_name"], "Duplicate")

    def test_webhook_id_minus_one_filters_detached_legacy_events(self) -> None:
        webhook = db.create_webhook("Attributed")
        webhook_id = int(webhook["id"])
        attributed_event = self._insert(webhook_id)
        detached_event = self._insert(None)

        detached = db.list_events(webhook_id=-1, summary="Test")
        self.assertEqual([item["id"] for item in detached["items"]], [detached_event])
        self.assertIsNone(detached["items"][0]["webhook_id"])
        self.assertIsNone(detached["items"][0]["webhook_name"])

        attributed = db.list_events(webhook_id=webhook_id, summary="Test")
        self.assertEqual([item["id"] for item in attributed["items"]], [attributed_event])

        all_events = db.list_events(summary="Test")
        self.assertEqual(
            sorted(item["id"] for item in all_events["items"]),
            sorted([attributed_event, detached_event]),
        )

    def test_soft_deleted_webhook_group_history_resolves_by_id(self) -> None:
        deleted = db.create_webhook("Retired")
        deleted_id = int(deleted["id"])
        surviving = db.create_webhook("Retired")
        surviving_id = int(surviving["id"])
        deleted_event = self._insert(deleted_id)
        surviving_event = self._insert(surviving_id)

        self.assertEqual(db.delete_webhook(deleted_id), "deleted")

        history = db.list_events(webhook_id=deleted_id, summary="Test")
        self.assertEqual([item["id"] for item in history["items"]], [deleted_event])
        self.assertEqual(history["items"][0]["webhook_id"], deleted_id)
        self.assertEqual(history["items"][0]["webhook_name"], "Retired")

        event = db.get_event(deleted_event)
        self.assertEqual(event["webhook_id"], deleted_id)
        self.assertEqual(event["webhook_name"], "Retired")

        groups = db.list_groups(status="all")
        group_by_webhook = {
            item["webhook_id"]: item for item in groups["items"]
        }
        self.assertEqual(set(group_by_webhook), {deleted_id, surviving_id})
        self.assertEqual(group_by_webhook[deleted_id]["webhook_name"], "Retired")
        self.assertEqual(group_by_webhook[deleted_id]["event_count"], 1)
        self.assertEqual(group_by_webhook[deleted_id]["latest_event_id"], deleted_event)
        self.assertEqual(group_by_webhook[surviving_id]["latest_event_id"], surviving_event)


if __name__ == "__main__":
    unittest.main()
