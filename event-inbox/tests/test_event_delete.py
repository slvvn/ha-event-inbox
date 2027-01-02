"""Tests for deleting a single event from the detail endpoint."""

from __future__ import annotations

import json
import logging
import os
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

os.environ.setdefault("DATA_DIR", tempfile.mkdtemp(prefix="event-inbox-test-"))

from fastapi.testclient import TestClient

from app import db, main

logging.getLogger("httpx").setLevel(logging.WARNING)


class EventDeleteTest(unittest.TestCase):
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
        self.default = db.list_webhooks()[0]
        self.client = TestClient(main.ui_app)

    def _restore_paths(self) -> None:
        (
            db.DATA_DIR,
            db.DB_PATH,
            db.LEGACY_TOKEN_PATH,
            db.MCP_TOKEN_PATH,
            db.OPTIONS_PATH,
        ) = self._saved_paths

    def _insert(
        self,
        payload: dict,
        *,
        webhook_id: int | None = None,
        received_at: str | None = None,
    ) -> int:
        return db.insert_event(
            "10.0.0.1",
            "application/json",
            json.dumps(payload).encode("utf-8"),
            webhook_id=(
                webhook_id
                if webhook_id is not None
                else int(self.default["id"])
            ),
            received_at=received_at,
        )

    def test_delete_single_event_returns_deleted_id_and_removes_only_it(self) -> None:
        t1 = "2027-01-01T00:00:00.000Z"
        t2 = "2027-01-01T01:00:00.000Z"
        t3 = "2027-01-01T02:00:00.000Z"
        first = self._insert({"name": "Same"}, received_at=t1)
        second = self._insert({"name": "Same"}, received_at=t2)
        third = self._insert({"name": "Same"}, received_at=t3)

        response = self.client.delete(f"/api/events/{second}")
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.json(), {"ok": True, "deleted_id": second})
        self.assertIsNone(db.get_event(second))
        self.assertEqual(
            self.client.get(f"/api/events/{second}").status_code, 404
        )
        self.assertEqual(
            self.client.get(f"/api/events/{second}/group").status_code, 404
        )
        self.assertIsNotNone(db.get_event(first))
        self.assertIsNotNone(db.get_event(third))

        # Group history stays consistent after removing the middle occurrence.
        older_group = self.client.get(f"/api/events/{first}/group").json()
        self.assertEqual(older_group["total"], 2)
        self.assertEqual(older_group["older_event_id"], None)
        self.assertEqual(older_group["newer_event_id"], third)
        newer_group = self.client.get(f"/api/events/{third}/group").json()
        self.assertEqual(newer_group["total"], 2)
        self.assertEqual(newer_group["older_event_id"], first)
        self.assertEqual(newer_group["newer_event_id"], None)
        self.assertEqual(
            sum(bucket["count"] for bucket in newer_group["histogram"]["buckets"]),
            2,
        )

        groups = self.client.get("/api/groups").json()
        self.assertEqual(groups["total"], 1)
        item = groups["items"][0]
        self.assertEqual(item["event_count"], 2)
        self.assertEqual(item["latest_event_id"], third)
        self.assertEqual(item["first_seen"], t1)
        self.assertEqual(item["last_seen"], t3)

        # Deleting the latest occurrence moves the group's latest event back.
        latest_response = self.client.delete(f"/api/events/{third}")
        self.assertEqual(latest_response.status_code, 200)
        groups = self.client.get("/api/groups").json()
        self.assertEqual(groups["items"][0]["latest_event_id"], first)
        self.assertEqual(groups["items"][0]["event_count"], 1)

    def test_deleting_last_event_removes_group_from_groups_list(self) -> None:
        only = self._insert({"name": "OnlyOne"})
        other = self._insert({"name": "OtherGroup"})
        response = self.client.delete(f"/api/events/{only}")
        self.assertEqual(response.status_code, 200)
        groups = self.client.get("/api/groups").json()
        self.assertEqual(groups["total"], 1)
        self.assertEqual(
            [item["summary"] for item in groups["items"]], ["OtherGroup"]
        )
        self.assertEqual(groups["items"][0]["latest_event_id"], other)

    def test_delete_event_keeps_other_webhook_group_with_same_summary(self) -> None:
        other_webhook = db.create_webhook("Other")
        other_event = self._insert(
            {"name": "Shared"}, webhook_id=int(other_webhook["id"])
        )
        deleted = self._insert({"name": "Shared"})
        response = self.client.delete(f"/api/events/{deleted}")
        self.assertEqual(response.status_code, 200)
        self.assertIsNone(db.get_event(deleted))
        self.assertIsNotNone(db.get_event(other_event))
        groups = self.client.get("/api/groups").json()
        self.assertEqual(groups["total"], 1)
        self.assertEqual(groups["items"][0]["webhook_id"], int(other_webhook["id"]))
        self.assertEqual(groups["items"][0]["latest_event_id"], other_event)

    def test_delete_missing_event_returns_404(self) -> None:
        existing = self._insert({"name": "Existing"})
        response = self.client.delete("/api/events/999999")
        self.assertEqual(response.status_code, 404)
        self.assertEqual(response.json(), {"detail": "Event not found"})
        self.assertFalse(db.delete_event(999999))
        self.assertIsNotNone(db.get_event(existing))

        response = self.client.delete(f"/api/events/{existing}")
        self.assertEqual(response.status_code, 200)
        again = self.client.delete(f"/api/events/{existing}")
        self.assertEqual(again.status_code, 404)
        self.assertEqual(again.json(), {"detail": "Event not found"})

    def test_resolve_endpoints_are_removed(self) -> None:
        event_id = self._insert({"name": "NoResolve"})
        self.assertEqual(db.get_stats()["events"], 1)
        post = self.client.post(f"/api/events/{event_id}/resolve")
        delete = self.client.delete(f"/api/events/{event_id}/resolve")
        self.assertIn(post.status_code, (404, 405))
        self.assertIn(delete.status_code, (404, 405))
        self.assertIsNotNone(db.get_event(event_id))


if __name__ == "__main__":
    unittest.main()
