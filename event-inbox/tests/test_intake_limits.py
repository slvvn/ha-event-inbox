"""Tests for webhook intake validation, limits, defaults and response shape."""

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


class IntakeLimitsTest(unittest.TestCase):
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
        self._saved_trust_forwarded = os.environ.pop("TRUST_FORWARDED_FOR", None)
        self.addCleanup(self._restore_trust_forwarded)
        db.init_db()
        self.default = db.list_webhooks()[0]
        self.client = TestClient(main.hook_app)

    def _restore_paths(self) -> None:
        (
            db.DATA_DIR,
            db.DB_PATH,
            db.LEGACY_TOKEN_PATH,
            db.MCP_TOKEN_PATH,
            db.OPTIONS_PATH,
        ) = self._saved_paths

    def _restore_trust_forwarded(self) -> None:
        if self._saved_trust_forwarded is None:
            os.environ.pop("TRUST_FORWARDED_FOR", None)
        else:
            os.environ["TRUST_FORWARDED_FOR"] = self._saved_trust_forwarded

    def _event_count(self) -> int:
        return db.get_stats()["events"]

    def test_unknown_token_returns_404(self) -> None:
        response = self.client.post(
            "/hook/not-a-real-token",
            content=b'{"name":"Unknown"}',
            headers={"content-type": "application/json"},
        )
        self.assertEqual(response.status_code, 404)
        self.assertEqual(response.json(), {"ok": False, "error": "not found"})
        self.assertEqual(self._event_count(), 0)

    def test_empty_body_returns_400(self) -> None:
        response = self.client.post(
            f"/hook/{self.default['token']}",
            content=b"",
            headers={"content-type": "application/json"},
        )
        self.assertEqual(response.status_code, 400)
        self.assertEqual(response.json(), {"ok": False, "error": "empty body"})
        self.assertEqual(self._event_count(), 0)

    def test_exceeding_64kb_returns_413_and_stores_nothing(self) -> None:
        prefix = b'{"name":"TooBig"}'
        body = prefix + b" " * (65537 - len(prefix))
        self.assertEqual(len(body), 65537)
        response = self.client.post(
            f"/hook/{self.default['token']}",
            content=body,
            headers={"content-type": "application/json"},
        )
        self.assertEqual(response.status_code, 413)
        self.assertEqual(
            response.json(),
            {"ok": False, "error": "payload too large (max 64 KB)"},
        )
        self.assertEqual(self._event_count(), 0)

    def test_exactly_64kb_is_accepted(self) -> None:
        prefix = b'{"name":"ExactlyLimit"}'
        body = prefix + b" " * (65536 - len(prefix))
        self.assertEqual(len(body), 65536)
        response = self.client.post(
            f"/hook/{self.default['token']}",
            content=body,
            headers={"content-type": "application/json"},
        )
        self.assertEqual(response.status_code, 202)
        data = response.json()
        self.assertEqual(set(data.keys()), {"ok", "event_id"})
        self.assertTrue(data["ok"])
        event = db.get_event(int(data["event_id"]))
        self.assertIsNotNone(event)
        self.assertEqual(event["size_bytes"], 65536)
        self.assertEqual(event["summary"], "ExactlyLimit")
        self.assertEqual(event["webhook_id"], self.default["id"])

    def test_default_content_type_and_socket_source_ip(self) -> None:
        body = b'plain text body\nsecond line'
        response = self.client.post(
            f"/hook/{self.default['token']}", content=body
        )
        self.assertEqual(response.status_code, 202)
        event = db.get_event(int(response.json()["event_id"]))
        self.assertIsNotNone(event)
        self.assertEqual(event["content_type"], "application/octet-stream")
        self.assertEqual(event["source_ip"], "testclient")
        self.assertEqual(event["summary"], "plain text body")
        self.assertEqual(event["subtitle"], "second line")

    def test_success_response_shape_and_stored_metadata(self) -> None:
        body = b'{"name":"ShapeCheck","message":"hello"}'
        response = self.client.post(
            f"/hook/{self.default['token']}",
            content=body,
            headers={
                "content-type": "application/json; charset=utf-8",
                "x-forwarded-for": "203.0.113.7, 10.0.0.1",
            },
        )
        self.assertEqual(response.status_code, 202)
        data = response.json()
        self.assertEqual(set(data.keys()), {"ok", "event_id"})
        self.assertIs(data["ok"], True)
        event_id = data["event_id"]
        self.assertIsInstance(event_id, int)
        event = db.get_event(event_id)
        self.assertIsNotNone(event)
        self.assertEqual(
            event["content_type"], "application/json; charset=utf-8"
        )
        self.assertEqual(event["source_ip"], "testclient")
        self.assertEqual(event["webhook_id"], self.default["id"])
        self.assertEqual(event["webhook_name"], self.default["name"])

    def test_default_ignores_spoofed_forwarded_for(self) -> None:
        response = self.client.post(
            f"/hook/{self.default['token']}",
            content=b'{"name":"Spoofed"}',
            headers={
                "content-type": "application/json",
                "x-forwarded-for": "203.0.113.7, 10.0.0.1",
            },
        )
        self.assertEqual(response.status_code, 202)
        event = db.get_event(int(response.json()["event_id"]))
        self.assertIsNotNone(event)
        self.assertEqual(event["source_ip"], "testclient")

    def test_trust_forwarded_for_uses_first_entry_when_enabled(self) -> None:
        for value in ("1", "true", "TRUE", "yes", "Yes"):
            with self.subTest(value=value):
                with mock.patch.dict(
                    os.environ, {"TRUST_FORWARDED_FOR": value}, clear=False
                ):
                    response = self.client.post(
                        f"/hook/{self.default['token']}",
                        content=b'{"name":"Forwarded"}',
                        headers={
                            "content-type": "application/json",
                            "x-forwarded-for": "203.0.113.7, 10.0.0.1",
                        },
                    )
                self.assertEqual(response.status_code, 202)
                event = db.get_event(int(response.json()["event_id"]))
                self.assertIsNotNone(event)
                self.assertEqual(event["source_ip"], "203.0.113.7")

    def test_falsey_trust_forwarded_for_ignores_header(self) -> None:
        for value in ("", "0", "false", "no"):
            with self.subTest(value=value):
                with mock.patch.dict(
                    os.environ, {"TRUST_FORWARDED_FOR": value}, clear=False
                ):
                    response = self.client.post(
                        f"/hook/{self.default['token']}",
                        content=b'{"name":"NotForwarded"}',
                        headers={
                            "content-type": "application/json",
                            "x-forwarded-for": "203.0.113.7, 10.0.0.1",
                        },
                    )
                self.assertEqual(response.status_code, 202)
                event = db.get_event(int(response.json()["event_id"]))
                self.assertIsNotNone(event)
                self.assertEqual(event["source_ip"], "testclient")


if __name__ == "__main__":
    unittest.main()
