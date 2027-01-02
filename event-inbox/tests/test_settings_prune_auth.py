"""Tests for settings/retention, pruning endpoints and MCP authentication."""

from __future__ import annotations

import asyncio
import json
import logging
import os
import stat
import sys
import tempfile
import threading
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

os.environ.setdefault("DATA_DIR", tempfile.mkdtemp(prefix="event-inbox-test-"))

from fastapi.testclient import TestClient

from app import db, main
from app.mcp_server import MCPAuthApp

logging.getLogger("httpx").setLevel(logging.WARNING)


def _iso_ago(**kwargs) -> str:
    dt = datetime.now(timezone.utc) - timedelta(**kwargs)
    return dt.isoformat(timespec="milliseconds").replace("+00:00", "Z")


class _FakeInner:
    def __init__(self) -> None:
        self.scopes: list[dict] = []

    async def __call__(self, scope, receive, send) -> None:
        self.scopes.append(scope)
        await send(
            {
                "type": "http.response.start",
                "status": 200,
                "headers": [(b"content-type", b"application/json")],
            }
        )
        await send(
            {"type": "http.response.body", "body": b'{"inner": true}'}
        )


class SettingsPruneAuthTest(unittest.TestCase):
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
        self._saved_retention_env = os.environ.pop("RETENTION_DAYS", None)
        self.addCleanup(self._restore_retention_env)
        db.init_db()
        self.default = db.list_webhooks()[0]
        self.client = TestClient(main.ui_app)

    def _restore_retention_env(self) -> None:
        if self._saved_retention_env is None:
            os.environ.pop("RETENTION_DAYS", None)
        else:
            os.environ["RETENTION_DAYS"] = self._saved_retention_env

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
        name: str,
        *,
        received_at: str | None = None,
    ) -> int:
        body = json.dumps({"name": name}).encode("utf-8")
        return db.insert_event(
            "10.0.0.1",
            "application/json",
            body,
            webhook_id=int(self.default["id"]),
            received_at=received_at,
        )

    # --- retention -------------------------------------------------------

    def test_retention_clamps_to_bounds(self) -> None:
        self.assertEqual(db.get_retention_days(), 90)
        self.assertEqual(db.set_retention_days(1), 7)
        self.assertEqual(db.set_retention_days(-50), 7)
        self.assertEqual(db.set_retention_days(7), 7)
        self.assertEqual(db.set_retention_days(3650), 3650)
        self.assertEqual(db.set_retention_days(3651), 3650)
        self.assertEqual(db.set_retention_days(99999), 3650)
        self.assertEqual(db.get_retention_days(), 3650)

    def test_retention_saved_value_precedence(self) -> None:
        with open(db.OPTIONS_PATH, "w", encoding="utf-8") as fh:
            json.dump({"retention_days": 30}, fh)
        self.assertEqual(db.get_retention_days(), 30)

        with mock.patch.dict(os.environ, {"RETENTION_DAYS": "60"}):
            self.assertEqual(db.get_retention_days(), 60)
            self.assertEqual(db.set_retention_days(20), 20)
            self.assertEqual(db.get_retention_days(), 20)

        with open(db.OPTIONS_PATH, "w", encoding="utf-8") as fh:
            json.dump({"retention_days": 5000}, fh)
        with db._db() as conn:
            conn.execute(
                "DELETE FROM settings WHERE key = 'retention_days'"
            )
        with mock.patch.dict(
            os.environ, {"RETENTION_DAYS": "1"}, clear=False
        ):
            self.assertEqual(db.get_retention_days(), 7)
        self.assertEqual(db.get_retention_days(), 3650)

    def test_retention_default_precedence_and_options_fallback(self) -> None:
        self.assertEqual(db.get_retention_days(), 90)

        with open(db.OPTIONS_PATH, "w", encoding="utf-8") as fh:
            json.dump({"retention_days": 45}, fh)
        self.assertEqual(db.get_retention_days(), 45)

        with mock.patch.dict(os.environ, {"RETENTION_DAYS": "20"}, clear=False):
            self.assertEqual(db.get_retention_days(), 20)
            self.assertEqual(db.set_retention_days(30), 30)
            self.assertEqual(db.get_retention_days(), 30)
            with db._db() as conn:
                conn.execute(
                    "DELETE FROM settings WHERE key = 'retention_days'"
                )
            self.assertEqual(db.get_retention_days(), 20)

        # Missing option key and malformed options both fall back to 90.
        with open(db.OPTIONS_PATH, "w", encoding="utf-8") as fh:
            json.dump({"webhook_host": "http://example.invalid"}, fh)
        self.assertEqual(db.get_retention_days(), 90)
        with open(db.OPTIONS_PATH, "w", encoding="utf-8") as fh:
            fh.write("not json")
        self.assertEqual(db.get_retention_days(), 90)

    def test_settings_post_validates_saves_and_cleans_up(self) -> None:
        old = self._insert("OldEvent", received_at=_iso_ago(days=10))
        recent = self._insert("RecentEvent", received_at=_iso_ago(days=1))

        for invalid in (6, 3651):
            response = self.client.post(
                "/api/settings", json={"retention_days": invalid}
            )
            self.assertEqual(response.status_code, 422)

        saved = self.client.post("/api/settings", json={"retention_days": 7})
        self.assertEqual(saved.status_code, 200)
        self.assertEqual(saved.json(), {"ok": True, "retention_days": 7})

        settings = self.client.get("/api/settings")
        self.assertEqual(settings.status_code, 200)
        data = settings.json()
        self.assertEqual(data["retention_days"], 7)
        self.assertEqual(data["stats"]["events"], 1)
        self.assertIsNone(db.get_event(old))
        self.assertIsNotNone(db.get_event(recent))

    # --- pruning ---------------------------------------------------------

    def test_prune_days_validation_and_deletion_counts(self) -> None:
        too_small = self.client.post("/api/events/prune/-1")
        self.assertEqual(too_small.status_code, 400)
        too_large = self.client.post("/api/events/prune/36501")
        self.assertEqual(too_large.status_code, 400)

        old = self._insert("OldEvent", received_at=_iso_ago(days=10))
        recent = self._insert("RecentEvent", received_at=_iso_ago(days=1))
        response = self.client.post("/api/events/prune/5")
        self.assertEqual(response.status_code, 200)
        self.assertEqual(
            response.json(),
            {"ok": True, "deleted": 1, "older_than_days": 5},
        )
        self.assertIsNone(db.get_event(old))
        self.assertIsNotNone(db.get_event(recent))

        none_old = self.client.post("/api/events/prune/36500")
        self.assertEqual(none_old.status_code, 200)
        self.assertEqual(none_old.json()["deleted"], 0)

    def _resolution_keys(self) -> set[tuple[int, str]]:
        with db._db() as conn:
            return {
                (int(row["webhook_key"]), str(row["summary"]))
                for row in conn.execute(
                    "SELECT webhook_key, summary FROM group_resolutions"
                ).fetchall()
            }

    def test_prune_days_removes_orphaned_group_resolutions(self) -> None:
        webhook_key = int(self.default["id"])
        old = self._insert("OldResolved", received_at=_iso_ago(days=10))
        keep = self._insert("KeepResolved", received_at=_iso_ago(days=1))
        for event_id in (old, keep):
            response = self.client.post(f"/api/events/{event_id}/resolve")
            self.assertEqual(response.status_code, 200)
        self.assertEqual(
            self._resolution_keys(),
            {
                (webhook_key, "OldResolved"),
                (webhook_key, "KeepResolved"),
            },
        )

        pruned = self.client.post("/api/events/prune/5")
        self.assertEqual(pruned.status_code, 200)
        self.assertEqual(pruned.json()["deleted"], 1)
        self.assertEqual(
            self._resolution_keys(), {(webhook_key, "KeepResolved")}
        )

    def test_prune_range_removes_orphaned_group_resolutions(self) -> None:
        webhook_key = int(self.default["id"])
        t1 = "2026-01-01T00:00:00.000Z"
        t2 = "2026-01-01T01:00:00.000Z"
        t3 = "2026-06-01T00:00:00.000Z"
        removed = self._insert("RangeResolved", received_at=t1)
        keep = self._insert("RangeKept", received_at=t3)
        for event_id in (removed, keep):
            response = self.client.post(f"/api/events/{event_id}/resolve")
            self.assertEqual(response.status_code, 200)

        def epoch(iso: str) -> float:
            return datetime.fromisoformat(iso.replace("Z", "+00:00")).timestamp()

        pruned = self.client.post(
            f"/api/events/prune-range/{epoch(t1)}/{epoch(t2)}"
        )
        self.assertEqual(pruned.status_code, 200)
        self.assertEqual(pruned.json()["deleted"], 1)
        self.assertEqual(self._resolution_keys(), {(webhook_key, "RangeKept")})

    def test_retention_cleanup_removes_orphaned_group_resolutions(self) -> None:
        webhook_key = int(self.default["id"])
        db.set_retention_days(7)
        old = self._insert("ExpiredResolved", received_at=_iso_ago(days=10))
        keep = self._insert("RecentResolved", received_at=_iso_ago(days=1))
        for event_id in (old, keep):
            response = self.client.post(f"/api/events/{event_id}/resolve")
            self.assertEqual(response.status_code, 200)

        deleted = db.cleanup_expired()
        self.assertEqual(deleted, 1)
        self.assertEqual(
            self._resolution_keys(), {(webhook_key, "RecentResolved")}
        )

    def test_prune_range_validation_and_deletion_counts(self) -> None:
        t1 = "2027-01-01T00:00:00.000Z"
        t2 = "2027-01-01T01:00:00.000Z"
        t3 = "2027-01-01T02:00:00.000Z"
        e1 = self._insert("RangeOne", received_at=t1)
        e2 = self._insert("RangeTwo", received_at=t2)
        e3 = self._insert("RangeThree", received_at=t3)

        def epoch(iso: str) -> float:
            return datetime.fromisoformat(iso.replace("Z", "+00:00")).timestamp()

        equal = self.client.post(
            f"/api/events/prune-range/{epoch(t1)}/{epoch(t1)}"
        )
        self.assertEqual(equal.status_code, 400)
        inverted = self.client.post(
            f"/api/events/prune-range/{epoch(t2)}/{epoch(t1)}"
        )
        self.assertEqual(inverted.status_code, 400)
        self.assertEqual(db.get_stats()["events"], 3)

        response = self.client.post(
            f"/api/events/prune-range/{epoch(t1)}/{epoch(t2)}"
        )
        self.assertEqual(response.status_code, 200)
        self.assertEqual(
            response.json(),
            {"ok": True, "deleted": 2, "start": t1, "end": t2},
        )
        self.assertIsNone(db.get_event(e1))
        self.assertIsNone(db.get_event(e2))
        self.assertIsNotNone(db.get_event(e3))

    # --- MCP auth wrapper ------------------------------------------------

    def _asgi_call(
        self,
        app,
        path: str,
        headers: dict[str, str] | None = None,
    ) -> tuple[int, bytes]:
        result: dict = {}

        async def run() -> None:
            async def receive():
                return {"type": "http.request", "body": b"", "more_body": False}

            async def send(message):
                if message["type"] == "http.response.start":
                    result["status"] = int(message["status"])
                elif message["type"] == "http.response.body":
                    result["body"] = message.get("body", b"")

            scope = {
                "type": "http",
                "method": "POST",
                "path": path,
                "raw_path": path.encode(),
                "query_string": b"",
                "headers": [
                    (key.encode(), value.encode())
                    for key, value in (headers or {}).items()
                ],
            }
            await app(scope, receive, send)

        asyncio.run(run())
        return result["status"], result["body"]

    def _auth_app(self) -> tuple[MCPAuthApp, _FakeInner]:
        inner = _FakeInner()
        return MCPAuthApp(inner), inner

    def test_mcp_auth_path_token_and_bearer_succeed(self) -> None:
        token = db.read_mcp_token()
        self.assertGreaterEqual(len(token), 32)
        app, inner = self._auth_app()

        for path in (f"/mcp/{token}", f"/mcp/{token}/"):
            status, body = self._asgi_call(app, path)
            self.assertEqual(status, 200, path)
            self.assertEqual(body, b'{"inner": true}')
            self.assertEqual(inner.scopes[-1]["path"], "/mcp")

        for path in ("/mcp", "/mcp/"):
            status, body = self._asgi_call(
                app, path, {"authorization": f"Bearer {token}"}
            )
            self.assertEqual(status, 200, path)
            self.assertEqual(body, b'{"inner": true}')
            self.assertEqual(inner.scopes[-1]["path"], "/mcp")

    def test_mcp_auth_missing_or_wrong_credentials_401(self) -> None:
        token = db.read_mcp_token()
        app, inner = self._auth_app()
        cases = [
            ("/mcp", {}),
            ("/mcp/", {}),
            ("/mcp", {"authorization": "Bearer wrong-token"}),
            ("/mcp", {"authorization": f"Basic {token}"}),
            (f"/mcp/{token}x", {}),
            ("/mcp/other-token", {}),
        ]
        for path, headers in cases:
            status, body = self._asgi_call(app, path, headers)
            self.assertEqual(status, 401, (path, headers))
            self.assertEqual(
                json.loads(body),
                {"ok": False, "error": "unauthorized"},
            )
        self.assertEqual(inner.scopes, [])

    def test_mcp_token_rotation_invalidates_old_token(self) -> None:
        old_token = db.read_mcp_token()
        new_token = db.rotate_mcp_token()
        self.assertNotEqual(new_token, old_token)
        self.assertGreaterEqual(len(new_token), 32)
        mode = stat.S_IMODE(os.stat(db.MCP_TOKEN_PATH).st_mode)
        self.assertEqual(mode, 0o600)
        self.assertEqual(db.read_mcp_token(), new_token)

        app, inner = self._auth_app()
        status, _ = self._asgi_call(app, f"/mcp/{old_token}")
        self.assertEqual(status, 401)
        status, _ = self._asgi_call(
            app, "/mcp", {"authorization": f"Bearer {old_token}"}
        )
        self.assertEqual(status, 401)
        self.assertEqual(inner.scopes, [])

        status, _ = self._asgi_call(app, f"/mcp/{new_token}")
        self.assertEqual(status, 200)
        status, _ = self._asgi_call(
            app, "/mcp", {"authorization": f"Bearer {new_token}"}
        )
        self.assertEqual(status, 200)
        self.assertEqual(len(inner.scopes), 2)

    def test_mcp_token_concurrent_rotation_is_race_safe(self) -> None:
        returned: list[str] = []
        errors: list[BaseException] = []
        results_lock = threading.Lock()

        def worker(index: int) -> None:
            try:
                if index % 2 == 0:
                    token = db.rotate_mcp_token()
                else:
                    token = db.ensure_mcp_token()
                with results_lock:
                    returned.append(token)
            except BaseException as exc:
                with results_lock:
                    errors.append(exc)

        threads = [
            threading.Thread(target=worker, args=(index,))
            for index in range(32)
        ]
        for thread in threads:
            thread.start()
        for thread in threads:
            thread.join()

        self.assertEqual(errors, [])
        self.assertEqual(len(returned), 32)
        for token in returned:
            self.assertGreaterEqual(len(token), 32)
        final = db.read_mcp_token()
        self.assertGreaterEqual(len(final), 32)
        self.assertIn(final, returned)
        mode = stat.S_IMODE(os.stat(db.MCP_TOKEN_PATH).st_mode)
        self.assertEqual(mode, 0o600)
        leftovers = [
            name
            for name in os.listdir(self.tmp.name)
            if name != "mcp_token" and "mcp_token" in name
        ]
        self.assertEqual(leftovers, [])

    def test_mcp_auth_fails_closed_without_token_file(self) -> None:
        token = db.read_mcp_token()
        os.remove(db.MCP_TOKEN_PATH)
        app, inner = self._auth_app()
        status, body = self._asgi_call(app, f"/mcp/{token}")
        self.assertEqual(status, 401)
        self.assertEqual(
            json.loads(body), {"ok": False, "error": "unauthorized"}
        )
        status, _ = self._asgi_call(
            app, "/mcp", {"authorization": f"Bearer {token}"}
        )
        self.assertEqual(status, 401)
        self.assertEqual(inner.scopes, [])


if __name__ == "__main__":
    unittest.main()
