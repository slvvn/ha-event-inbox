"""Tests for group severity storage, API, and cleanup."""

from __future__ import annotations

import json
import logging
import os
import sqlite3
import sys
import tempfile
import time
import unittest
from datetime import datetime, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

os.environ.setdefault("DATA_DIR", tempfile.mkdtemp(prefix="event-inbox-test-"))

from fastapi.testclient import TestClient

from app import db, main

logging.getLogger("httpx").setLevel(logging.WARNING)

MIGRATION_MARKERS = {
    "webhooks_migrated": "1",
    "summary_rule_name_policy": "1",
    "summary_rule_network_alias_v1": "1",
    "payload_rule_forward_v2": "1",
    "network_rule_v1": "1",
    "network_rule_v2": "1",
}

LEGACY_SCHEMA = """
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
    webhook_id INTEGER
);
CREATE TABLE webhooks (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    name TEXT NOT NULL,
    token TEXT NOT NULL UNIQUE,
    created_at TEXT NOT NULL,
    deleted_at TEXT
);
CREATE TABLE settings (
    key TEXT PRIMARY KEY,
    value TEXT NOT NULL
);
"""


def _epoch(iso: str) -> float:
    return (
        datetime.fromisoformat(iso.replace("Z", "+00:00"))
        .astimezone(timezone.utc)
        .timestamp()
    )


class GroupSeverityTest(unittest.TestCase):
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
        self.default_id = int(self.default["id"])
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
        summary: str,
        *,
        webhook_id: int | None = None,
        received_at: str | None = None,
    ) -> int:
        body = json.dumps({"name": summary, "message": "hello"}).encode("utf-8")
        return db.insert_event(
            "10.0.0.1",
            "application/json",
            body,
            webhook_id=webhook_id if webhook_id is not None else self.default_id,
            received_at=received_at,
        )

    def _groups(self) -> dict[str, dict]:
        response = self.client.get("/api/groups?range=all")
        self.assertEqual(response.status_code, 200)
        return {
            (item["webhook_id"], item["summary"]): item
            for item in response.json()["items"]
        }

    def _severity_rows(self, summary: str | None = None) -> list[tuple]:
        conn = sqlite3.connect(db.DB_PATH)
        try:
            if summary is None:
                return conn.execute(
                    "SELECT webhook_key, summary, severity FROM group_severities"
                ).fetchall()
            return conn.execute(
                "SELECT webhook_key, summary, severity FROM group_severities "
                "WHERE summary = ?",
                (summary,),
            ).fetchall()
        finally:
            conn.close()

    def _put(self, event_id: int, severity):
        return self.client.put(
            f"/api/events/{event_id}/severity", json={"severity": severity}
        )

    def test_default_severity_is_medium_and_set_low_high_medium_persists(self) -> None:
        event_id = self._insert("Alpha")
        groups = self._groups()
        self.assertEqual(groups[(self.default_id, "Alpha")]["severity"], "medium")

        response = self._put(event_id, "high")
        self.assertEqual(response.status_code, 200)
        self.assertEqual(
            response.json(),
            {
                "ok": True,
                "webhook_id": self.default_id,
                "summary": "Alpha",
                "severity": "high",
            },
        )
        self.assertEqual(self._groups()[(self.default_id, "Alpha")]["severity"], "high")
        self.assertEqual(self._severity_rows("Alpha")[0][2], "high")

        # Input is trimmed/lowercased.
        self.assertEqual(self._put(event_id, " Low ").json()["severity"], "low")
        self.assertEqual(self._groups()[(self.default_id, "Alpha")]["severity"], "low")

        self.assertEqual(self._put(event_id, "MEDIUM").status_code, 200)
        self.assertEqual(
            self._groups()[(self.default_id, "Alpha")]["severity"], "medium"
        )
        self.assertEqual(self._severity_rows("Alpha")[0][2], "medium")

    def test_invalid_severity_returns_400_and_missing_event_returns_404(self) -> None:
        event_id = self._insert("Bravo")
        self.assertEqual(self._put(event_id, "high").status_code, 200)

        bad = self._put(event_id, "critical")
        self.assertEqual(bad.status_code, 400)
        self.assertEqual(
            bad.json(), {"detail": "severity must be low, medium or high"}
        )
        blank = self._put(event_id, "  ")
        self.assertEqual(blank.status_code, 400)
        self.assertEqual(
            blank.json(), {"detail": "severity must be low, medium or high"}
        )
        # Invalid updates leave the stored severity untouched.
        self.assertEqual(self._groups()[(self.default_id, "Bravo")]["severity"], "high")

        missing = self._put(999999, "low")
        self.assertEqual(missing.status_code, 404)
        self.assertEqual(missing.json(), {"detail": "Event not found"})

        with self.assertRaises(ValueError):
            db.set_group_severity(event_id, "urgent")
        self.assertIsNone(db.set_group_severity(999999, "low"))

    def test_malformed_or_missing_severity_body_returns_400(self) -> None:
        event_id = self._insert("Charlie")
        self.assertEqual(self._put(event_id, "high").status_code, 200)
        url = f"/api/events/{event_id}/severity"
        cases = [
            (b'{"severity": null}', "application/json"),
            (b'{"severity": 3}', "application/json"),
            (b'{"severity": true}', "application/json"),
            (b'{"severity": ["low"]}', "application/json"),
            (b'{"severity": {}}', "application/json"),
            (b"{}", "application/json"),
            (b"null", "application/json"),
            (b"[]", "application/json"),
            (b"{not json", "application/json"),
            (b"", None),
            (b'{"severity": ""}', "application/json"),
            (b'{"severity": "urgent"}', "application/json"),
        ]
        for content, content_type in cases:
            headers = {"Content-Type": content_type} if content_type else {}
            response = self.client.put(url, content=content, headers=headers)
            self.assertEqual(response.status_code, 400, content)
            self.assertEqual(
                response.json(),
                {"detail": "severity must be low, medium or high"},
                content,
            )
        self.assertEqual(self._groups()[(self.default_id, "Charlie")]["severity"], "high")

        missing = self.client.put(
            "/api/events/999999/severity",
            content=b'{"severity": "low"}',
            headers={"Content-Type": "application/json"},
        )
        self.assertEqual(missing.status_code, 404)
        self.assertEqual(missing.json(), {"detail": "Event not found"})

    def test_group_isolation_same_summary_and_different_or_missing_webhook(self) -> None:
        other = db.create_webhook("Other")
        other_id = int(other["id"])
        default_event = self._insert("Shared")
        other_event = self._insert("Shared", webhook_id=other_id)
        legacy_event = self._insert("Shared", webhook_id=None)
        # insert_event treats None as the default; use SQL to create a legacy row.
        conn = sqlite3.connect(db.DB_PATH)
        try:
            conn.execute("UPDATE events SET webhook_id = NULL WHERE id = ?", (legacy_event,))
            conn.commit()
        finally:
            conn.close()

        self.assertEqual(self._put(default_event, "high").status_code, 200)
        groups = self._groups()
        self.assertEqual(groups[(self.default_id, "Shared")]["severity"], "high")
        self.assertEqual(groups[(other_id, "Shared")]["severity"], "medium")
        self.assertEqual(groups[(None, "Shared")]["severity"], "medium")

        self.assertEqual(self._put(other_event, "low").status_code, 200)
        self.assertEqual(self._put(legacy_event, "high").status_code, 200)
        groups = self._groups()
        self.assertEqual(groups[(self.default_id, "Shared")]["severity"], "high")
        self.assertEqual(groups[(other_id, "Shared")]["severity"], "low")
        self.assertEqual(groups[(None, "Shared")]["severity"], "high")

    def test_severity_set_from_any_event_applies_to_group_row(self) -> None:
        first = self._insert("Multi", received_at="2027-01-01T00:00:00.000Z")
        second = self._insert("Multi", received_at="2027-01-01T01:00:00.000Z")
        response = self._put(first, "high")
        self.assertEqual(response.status_code, 200)
        item = self._groups()[(self.default_id, "Multi")]
        self.assertEqual(item["latest_event_id"], second)
        self.assertEqual(item["severity"], "high")

        self.assertEqual(self._put(second, "low").status_code, 200)
        item = self._groups()[(self.default_id, "Multi")]
        self.assertEqual(item["latest_event_id"], second)
        self.assertEqual(item["severity"], "low")

    def test_group_severities_table_fresh_and_existing_db(self) -> None:
        conn = sqlite3.connect(db.DB_PATH)
        try:
            exists = conn.execute(
                "SELECT name FROM sqlite_master WHERE type = 'table' "
                "AND name = 'group_severities'"
            ).fetchone()
            self.assertIsNotNone(exists)
            info = conn.execute("PRAGMA table_info(group_severities)").fetchall()
            columns = {row[1]: row for row in info}
            self.assertEqual(
                set(columns), {"webhook_key", "summary", "severity", "updated_at"}
            )
            self.assertEqual(
                sorted(
                    (row[1], row[5])
                    for row in info
                    if row[5] > 0
                ),
                [("summary", 2), ("webhook_key", 1)],
            )
            self.assertTrue(all(row[3] == 1 for row in info))
        finally:
            conn.close()

        # Existing database created before group_severities existed.
        legacy_path = os.path.join(self.tmp.name, "legacy.db")
        db.DB_PATH = legacy_path
        conn = sqlite3.connect(legacy_path)
        try:
            conn.executescript(LEGACY_SCHEMA)
            for key, value in MIGRATION_MARKERS.items():
                conn.execute(
                    "INSERT INTO settings(key, value) VALUES (?, ?)", (key, value)
                )
            conn.execute(
                "INSERT INTO webhooks(id, name, token, created_at) VALUES (1, 'Default', 'legacytoken', ?)",
                ("2027-01-01T00:00:00.000Z",),
            )
            body = json.dumps({"name": "Legacy"})
            conn.execute(
                """
                INSERT INTO events
                    (received_at, source_ip, content_type, size_bytes,
                     body_text, body_json, body_original, summary, subtitle,
                     webhook_id)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    "2027-01-01T00:00:00.000Z",
                    "10.0.0.1",
                    "application/json",
                    len(body.encode("utf-8")),
                    body,
                    body,
                    body,
                    "Legacy",
                    "",
                    1,
                ),
            )
            conn.commit()
        finally:
            conn.close()

        db.init_db()
        groups = self._groups()
        self.assertEqual(groups[(1, "Legacy")]["severity"], "medium")
        event_id = groups[(1, "Legacy")]["latest_event_id"]
        self.assertEqual(self._put(event_id, "high").status_code, 200)
        self.assertEqual(
            self._groups()[(1, "Legacy")]["severity"], "high"
        )

        # Re-running initialization is idempotent and preserves severity/data.
        db.init_db()
        self.assertEqual(
            self._groups()[(1, "Legacy")]["severity"], "high"
        )
        self.assertIsNotNone(db.get_event(event_id))

    def test_orphan_severity_cleanup_on_delete_paths(self) -> None:
        # Single-event delete: severity stays while a sibling remains, then
        # disappears with the last event so a recreated group defaults to medium.
        keep = self._insert("DeleteGroup", received_at="2027-01-01T00:00:00.000Z")
        drop = self._insert("DeleteGroup", received_at="2027-01-01T01:00:00.000Z")
        self.assertEqual(self._put(keep, "high").status_code, 200)
        self.assertEqual(
            self.client.delete(f"/api/events/{drop}").status_code, 200
        )
        self.assertEqual(
            self._severity_rows("DeleteGroup"), [(self.default_id, "DeleteGroup", "high")]
        )
        self.assertEqual(
            self.client.delete(f"/api/events/{keep}").status_code, 200
        )
        self.assertEqual(self._severity_rows("DeleteGroup"), [])
        self._insert("DeleteGroup")
        self.assertEqual(
            self._groups()[(self.default_id, "DeleteGroup")]["severity"], "medium"
        )

        # Prune by age.
        old_id = self._insert(
            "PruneAge", received_at="2020-01-01T00:00:00.000Z"
        )
        self.assertEqual(self._put(old_id, "high").status_code, 200)
        prune = self.client.post("/api/events/prune/30")
        self.assertEqual(prune.status_code, 200)
        self.assertGreaterEqual(prune.json()["deleted"], 1)
        self.assertEqual(self._severity_rows("PruneAge"), [])
        self._insert("PruneAge")
        self.assertEqual(
            self._groups()[(self.default_id, "PruneAge")]["severity"], "medium"
        )

        # Prune by epoch range.
        t = "2027-02-01T00:00:00.000Z"
        range_id = self._insert("PruneRange", received_at=t)
        self.assertEqual(self._put(range_id, "low").status_code, 200)
        pruned = self.client.post(
            f"/api/events/prune-range/{_epoch('2027-01-31T23:00:00.000Z')}/"
            f"{_epoch('2027-02-01T01:00:00.000Z')}"
        )
        self.assertEqual(pruned.status_code, 200)
        self.assertEqual(pruned.json()["deleted"], 1)
        self.assertEqual(self._severity_rows("PruneRange"), [])
        self._insert("PruneRange")
        self.assertEqual(
            self._groups()[(self.default_id, "PruneRange")]["severity"], "medium"
        )

        # Retention cleanup.
        expired_id = self._insert(
            "Retention", received_at=db.epoch_to_iso(time.time() - 400 * 86400)
        )
        self.assertEqual(self._put(expired_id, "high").status_code, 200)
        self.assertGreaterEqual(db.cleanup_expired(), 1)
        self.assertEqual(self._severity_rows("Retention"), [])
        self._insert("Retention")
        self.assertEqual(
            self._groups()[(self.default_id, "Retention")]["severity"], "medium"
        )

        # Legacy no-webhook group (webhook_key -1) cleanup.
        legacy_id = db.insert_event(
            "10.0.0.1",
            "application/json",
            json.dumps({"name": "LegacyOrphan"}).encode("utf-8"),
            webhook_id=None,
            received_at="2027-01-01T00:00:00.000Z",
        )
        self.assertEqual(self._put(legacy_id, "high").status_code, 200)
        self.assertEqual(
            self._severity_rows("LegacyOrphan"),
            [(-1, "LegacyOrphan", "high")],
        )
        self.assertEqual(
            self.client.delete(f"/api/events/{legacy_id}").status_code, 200
        )
        self.assertEqual(self._severity_rows("LegacyOrphan"), [])
        db.insert_event(
            "10.0.0.1",
            "application/json",
            json.dumps({"name": "LegacyOrphan"}).encode("utf-8"),
            webhook_id=None,
        )
        self.assertEqual(
            self._groups()[(None, "LegacyOrphan")]["severity"], "medium"
        )

    def test_soft_deleted_webhook_keeps_group_severity_while_events_remain(self) -> None:
        webhook = db.create_webhook("Retired")
        webhook_id = int(webhook["id"])
        event_id = self._insert("CamAlert", webhook_id=webhook_id)
        self.assertEqual(self._put(event_id, "high").status_code, 200)

        deleted = self.client.delete(f"/api/webhooks/{webhook_id}")
        self.assertEqual(deleted.status_code, 200)
        self.assertEqual(deleted.json(), {"ok": True})

        self.assertIsNotNone(db.get_event(event_id))
        groups = self._groups()
        item = groups[(webhook_id, "CamAlert")]
        self.assertEqual(item["webhook_name"], "Retired")
        self.assertEqual(item["severity"], "high")
        self.assertEqual(
            self._severity_rows("CamAlert"),
            [(webhook_id, "CamAlert", "high")],
        )


if __name__ == "__main__":
    unittest.main()
