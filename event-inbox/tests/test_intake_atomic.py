"""Tests for atomic intake token validation and event insertion."""

from __future__ import annotations

import logging
import os
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

os.environ.setdefault("DATA_DIR", tempfile.mkdtemp(prefix="event-inbox-test-"))

from fastapi.testclient import TestClient

from app import db, main

# Don't let the test HTTP client log request URLs containing test tokens.
logging.getLogger("httpx").setLevel(logging.WARNING)


class IntakeAtomicTest(unittest.TestCase):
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

    def _restore_paths(self) -> None:
        (
            db.DATA_DIR,
            db.DB_PATH,
            db.LEGACY_TOKEN_PATH,
            db.MCP_TOKEN_PATH,
            db.OPTIONS_PATH,
        ) = self._saved_paths

    def _body(self, tag: str) -> bytes:
        return ('{"name":"Test","message":"%s"}' % tag).encode("utf-8")

    def _event_count(self) -> int:
        return db.get_stats()["events"]

    def test_valid_token_inserts_attributed_event(self) -> None:
        event_id = db.insert_event_for_token(
            self.default["token"],
            "10.0.0.5",
            "application/json",
            self._body("valid"),
        )
        self.assertIsNotNone(event_id)
        event = db.get_event(int(event_id))
        self.assertIsNotNone(event)
        self.assertEqual(event["webhook_id"], self.default["id"])
        self.assertEqual(event["webhook_name"], self.default["name"])
        self.assertEqual(event["source_ip"], "10.0.0.5")

    def test_rotated_token_old_value_returns_none_and_stores_nothing(self) -> None:
        old_token = self.default["token"]
        rotated = db.rotate_webhook_token(self.default["id"])
        self.assertIsNotNone(rotated)
        self.assertNotEqual(rotated["token"], old_token)

        result = db.insert_event_for_token(
            old_token,
            "10.0.0.5",
            "application/json",
            self._body("stale"),
        )
        self.assertIsNone(result)
        self.assertEqual(self._event_count(), 0)

    def test_deleted_webhook_token_returns_none_and_stores_nothing(self) -> None:
        second = db.create_webhook("Second")
        status = db.delete_webhook(int(second["id"]))
        self.assertEqual(status, "deleted")

        result = db.insert_event_for_token(
            second["token"],
            "10.0.0.5",
            "application/json",
            self._body("deleted"),
        )
        self.assertIsNone(result)
        self.assertEqual(self._event_count(), 0)

    def test_token_rotated_between_initial_lookup_and_insert_stores_nothing(self) -> None:
        # Deterministic simulation of intake's early lookup followed by a
        # rotation during body upload before the atomic insert lock.
        old_token = self.default["token"]
        looked_up = db.get_webhook_by_token(old_token)
        self.assertIsNotNone(looked_up)

        rotated = db.rotate_webhook_token(int(looked_up["id"]))
        self.assertIsNotNone(rotated)

        result = db.insert_event_for_token(
            old_token,
            "10.0.0.5",
            "application/json",
            self._body("race"),
        )
        self.assertIsNone(result)
        self.assertEqual(self._event_count(), 0)

    def test_token_deleted_between_initial_lookup_and_insert_stores_nothing(self) -> None:
        second = db.create_webhook("Second")
        looked_up = db.get_webhook_by_token(second["token"])
        self.assertIsNotNone(looked_up)

        self.assertEqual(db.delete_webhook(int(second["id"])), "deleted")

        result = db.insert_event_for_token(
            second["token"],
            "10.0.0.5",
            "application/json",
            self._body("race-delete"),
        )
        self.assertIsNone(result)
        self.assertEqual(self._event_count(), 0)

    def test_http_intake_rejects_token_rotated_after_initial_lookup(self) -> None:
        old_token = self.default["token"]
        real_lookup = db.get_webhook_by_token

        def lookup_then_rotate(token: str):
            found = real_lookup(token)
            if found is not None:
                db.rotate_webhook_token(int(found["id"]))
            return found

        client = TestClient(main.hook_app)
        with mock.patch.object(
            db, "get_webhook_by_token", side_effect=lookup_then_rotate
        ):
            response = client.post(
                f"/hook/{old_token}",
                content=self._body("rotated-in-flight"),
                headers={"content-type": "application/json"},
            )
        self.assertEqual(response.status_code, 404)
        self.assertEqual(response.json(), {"ok": False, "error": "not found"})
        self.assertEqual(self._event_count(), 0)

    def test_http_intake_stores_valid_event(self) -> None:
        client = TestClient(main.hook_app)
        with mock.patch.dict(
            os.environ, {"TRUST_FORWARDED_FOR": "1"}, clear=False
        ):
            response = client.post(
                f"/hook/{self.default['token']}",
                content=self._body("valid-http"),
                headers={
                    "content-type": "application/json",
                    "x-forwarded-for": "192.0.2.10, 10.0.0.1",
                },
            )
        self.assertEqual(response.status_code, 202)
        payload = response.json()
        self.assertTrue(payload["ok"])
        event = db.get_event(int(payload["event_id"]))
        self.assertIsNotNone(event)
        self.assertEqual(event["webhook_id"], self.default["id"])
        self.assertEqual(event["source_ip"], "192.0.2.10")

    def test_no_events_reference_missing_webhook(self) -> None:
        second = db.create_webhook("Second")
        self.assertIsNotNone(
            db.insert_event_for_token(
                self.default["token"],
                "10.0.0.1",
                "text/plain",
                b"first",
            )
        )
        self.assertIsNotNone(
            db.insert_event_for_token(
                second["token"],
                "10.0.0.2",
                "application/json",
                self._body("second"),
            )
        )
        db.delete_webhook(int(second["id"]))
        db.rotate_webhook_token(int(self.default["id"]))

        with db._db() as conn:
            dangling = conn.execute(
                """
                SELECT COUNT(*) AS c
                FROM events e
                LEFT JOIN webhooks w ON w.id = e.webhook_id
                WHERE e.webhook_id IS NOT NULL AND w.id IS NULL
                """
            ).fetchone()["c"]
        self.assertEqual(int(dangling), 0)


if __name__ == "__main__":
    unittest.main()
