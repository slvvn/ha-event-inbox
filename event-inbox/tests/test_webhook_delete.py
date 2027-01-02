"""Tests for atomic webhook deletion and last-webhook guard."""

from __future__ import annotations

import os
import sys
import tempfile
import threading
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

os.environ.setdefault("DATA_DIR", tempfile.mkdtemp(prefix="event-inbox-test-"))

from app import db


class WebhookDeleteTest(unittest.TestCase):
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

    def _event_for(self, webhook_id: int) -> int:
        return db.insert_event(
            "10.0.0.1",
            "application/json",
            b'{"name":"Test","message":"hello"}',
            webhook_id=webhook_id,
            received_at="2027-01-01T00:00:00.000Z",
        )

    def test_missing_webhook_returns_not_found(self) -> None:
        status = db.delete_webhook(999999)
        self.assertEqual(status, "not_found")
        self.assertEqual(db.count_webhooks(), 1)

    def test_deleting_only_webhook_refused_and_remains(self) -> None:
        default_id = db.default_webhook_id()
        self.assertIsNotNone(default_id)
        status = db.delete_webhook(default_id)
        self.assertEqual(status, "last_webhook")
        self.assertIsNotNone(db.get_webhook(default_id))
        self.assertEqual(db.count_webhooks(), 1)

    def test_deleting_one_of_two_detaches_events(self) -> None:
        second = db.create_webhook("Second")
        second_id = int(second["id"])
        event_id = self._event_for(second_id)

        status = db.delete_webhook(second_id)
        self.assertEqual(status, "deleted")
        self.assertIsNone(db.get_webhook(second_id))
        self.assertEqual(db.count_webhooks(), 1)

        event = db.get_event(event_id)
        self.assertIsNotNone(event)
        self.assertIsNone(event["webhook_id"])

    def test_concurrent_delete_leaves_exactly_one_webhook(self) -> None:
        second = db.create_webhook("Second")
        first_id = int(db.default_webhook_id())
        second_id = int(second["id"])

        barrier = threading.Barrier(2)
        results: list[str] = []
        errors: list[BaseException] = []
        lock = threading.Lock()

        def worker(webhook_id: int) -> None:
            try:
                barrier.wait(timeout=5)
                status = db.delete_webhook(webhook_id)
                with lock:
                    results.append(status)
            except BaseException as exc:  # pragma: no cover - surfaced via assertion
                with lock:
                    errors.append(exc)

        threads = [
            threading.Thread(target=worker, args=(first_id,)),
            threading.Thread(target=worker, args=(second_id,)),
        ]
        for thread in threads:
            thread.start()
        for thread in threads:
            thread.join(timeout=15)

        self.assertEqual(errors, [])
        self.assertEqual(sorted(results), ["deleted", "last_webhook"])
        self.assertEqual(db.count_webhooks(), 1)
        remaining = db.list_webhooks()
        self.assertEqual(len(remaining), 1)
        self.assertIn(int(remaining[0]["id"]), {first_id, second_id})


if __name__ == "__main__":
    unittest.main()
