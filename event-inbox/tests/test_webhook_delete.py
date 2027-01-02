"""Tests for atomic webhook deletion and last-webhook guard."""

from __future__ import annotations

import os
import sqlite3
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
        webhooks = db.list_webhooks()
        self.assertEqual(len(webhooks), 1)
        default_id = int(webhooks[0]["id"])
        status = db.delete_webhook(default_id)
        self.assertEqual(status, "last_webhook")
        self.assertIsNotNone(db.get_webhook(default_id))
        self.assertEqual(db.count_webhooks(), 1)

    def test_deleting_one_of_two_preserves_event_attribution(self) -> None:
        second = db.create_webhook("Second")
        second_id = int(second["id"])
        second_token = second["token"]
        event_id = self._event_for(second_id)

        status = db.delete_webhook(second_id)
        self.assertEqual(status, "deleted")
        self.assertIsNone(db.get_webhook(second_id))
        self.assertEqual(db.count_webhooks(), 1)
        self.assertEqual(db.delete_webhook(second_id), "not_found")
        self.assertIsNone(db.rotate_webhook_token(second_id))
        self.assertIsNone(db.get_webhook_by_token(second_token))
        self.assertNotIn(second_id, [int(item["id"]) for item in db.list_webhooks()])

        event = db.get_event(event_id)
        self.assertIsNotNone(event)
        self.assertEqual(event["webhook_id"], second_id)
        self.assertEqual(event["webhook_name"], "Second")

        listed = db.list_events(webhook_id=second_id, summary=event["summary"])
        self.assertEqual([item["id"] for item in listed["items"]], [event_id])
        self.assertEqual(listed["items"][0]["webhook_name"], "Second")

        groups = db.list_groups(status="all")
        self.assertEqual(groups["total"], 1)
        self.assertEqual(groups["items"][0]["webhook_id"], second_id)
        self.assertEqual(groups["items"][0]["webhook_name"], "Second")

    def test_existing_webhooks_table_gains_deleted_at_column(self) -> None:
        legacy_dir = tempfile.TemporaryDirectory()
        self.addCleanup(legacy_dir.cleanup)
        db.DATA_DIR = legacy_dir.name
        db.DB_PATH = os.path.join(legacy_dir.name, "events.db")
        db.LEGACY_TOKEN_PATH = os.path.join(legacy_dir.name, "webhook_token")
        db.MCP_TOKEN_PATH = os.path.join(legacy_dir.name, "mcp_token")
        db.OPTIONS_PATH = os.path.join(legacy_dir.name, "options.json")
        conn = sqlite3.connect(db.DB_PATH)
        try:
            conn.executescript(
                """
                CREATE TABLE events (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    received_at TEXT NOT NULL,
                    source_ip TEXT,
                    content_type TEXT,
                    size_bytes INTEGER NOT NULL,
                    body_text TEXT NOT NULL,
                    body_json TEXT,
                    body_original TEXT,
                    summary TEXT NOT NULL,
                    subtitle TEXT,
                    group_key TEXT,
                    webhook_id INTEGER
                );
                CREATE TABLE webhooks (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    name TEXT NOT NULL,
                    token TEXT NOT NULL UNIQUE,
                    created_at TEXT NOT NULL
                );
                CREATE TABLE settings (
                    key TEXT PRIMARY KEY,
                    value TEXT NOT NULL
                );
                CREATE TABLE group_resolutions (
                    webhook_key INTEGER NOT NULL,
                    summary TEXT NOT NULL,
                    resolved_at TEXT NOT NULL,
                    resolved_upto INTEGER NOT NULL,
                    PRIMARY KEY (webhook_key, summary)
                );
                INSERT INTO webhooks(name, token, created_at)
                VALUES ('Existing', 'legacy-token-value', '2027-01-01T00:00:00.000Z');
                """
            )
            conn.commit()
        finally:
            conn.close()

        db.init_db()
        with db._db() as conn:
            columns = {
                row["name"]
                for row in conn.execute("PRAGMA table_info(webhooks)").fetchall()
            }
        self.assertIn("deleted_at", columns)
        self.assertEqual([item["name"] for item in db.list_webhooks()], ["Existing"])

    def test_concurrent_delete_leaves_exactly_one_webhook(self) -> None:
        first_id = int(db.list_webhooks()[0]["id"])
        second = db.create_webhook("Second")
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
