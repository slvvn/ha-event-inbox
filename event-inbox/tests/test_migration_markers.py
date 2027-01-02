"""Tests for migration marker initialization, ordering, and grouped index."""

from __future__ import annotations

import json
import os
import sqlite3
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

os.environ.setdefault("DATA_DIR", tempfile.mkdtemp(prefix="event-inbox-test-"))

from app import db


LEGACY_EVENTS_SCHEMA = """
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
CREATE TABLE settings (
    key TEXT PRIMARY KEY,
    value TEXT NOT NULL
);
"""

MARKERS = (
    "webhooks_migrated",
    "summary_rule_name_policy",
    "summary_rule_network_alias_v1",
    "payload_rule_forward_v2",
    "network_rule_v1",
    "network_rule_v2",
)


class MigrationMarkersTest(unittest.TestCase):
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

    def _restore_paths(self) -> None:
        (
            db.DATA_DIR,
            db.DB_PATH,
            db.LEGACY_TOKEN_PATH,
            db.MCP_TOKEN_PATH,
            db.OPTIONS_PATH,
        ) = self._saved_paths

    def _create_legacy_db(self, settings: dict[str, str] | None = None) -> sqlite3.Connection:
        conn = sqlite3.connect(db.DB_PATH)
        conn.row_factory = sqlite3.Row
        conn.executescript(LEGACY_EVENTS_SCHEMA)
        for key, value in (settings or {}).items():
            conn.execute(
                "INSERT INTO settings(key, value) VALUES (?, ?)", (key, value)
            )
        conn.commit()
        self.addCleanup(conn.close)
        return conn

    def _insert_row(
        self,
        conn: sqlite3.Connection,
        body_text: str,
        body_json: str | None,
        summary: str = "legacy",
    ) -> int:
        cur = conn.execute(
            """
            INSERT INTO events
                (received_at, source_ip, content_type, size_bytes,
                 body_text, body_json, summary, subtitle, webhook_id)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                "2027-01-01T00:00:00.000Z",
                "10.0.0.1",
                "application/json" if body_json is not None else "text/plain",
                len(body_text.encode("utf-8")),
                body_text,
                body_json,
                summary,
                None,
                None,
            ),
        )
        conn.commit()
        return int(cur.lastrowid)

    def _markers(self) -> dict[str, str | None]:
        with db._db() as conn:
            return {key: db._get_setting(conn, key) for key in MARKERS}

    def _assert_grouped_index(self) -> None:
        conn = sqlite3.connect(db.DB_PATH)
        try:
            indexes = {
                row[0]
                for row in conn.execute(
                    "SELECT name FROM sqlite_master "
                    "WHERE type = 'index' AND tbl_name = 'events'"
                ).fetchall()
            }
            self.assertIn("idx_events_webhook_summary", indexes)
            columns = [
                row[2]
                for row in conn.execute(
                    "PRAGMA index_info(idx_events_webhook_summary)"
                ).fetchall()
            ]
            self.assertEqual(columns, ["webhook_id", "summary"])
        finally:
            conn.close()

    def test_empty_db_sets_markers_without_running_table_scans(self) -> None:
        with (
            mock.patch.object(
                db, "_migrate_summaries", side_effect=AssertionError("summary scan")
            ),
            mock.patch.object(
                db, "_migrate_payloads", side_effect=AssertionError("payload scan")
            ),
            mock.patch.object(
                db,
                "_migrate_network_payloads",
                side_effect=AssertionError("network scan"),
            ),
            mock.patch.object(
                db,
                "_migrate_network_payloads_v2",
                side_effect=AssertionError("network v2 scan"),
            ),
            mock.patch.object(
                db,
                "_backfill_network_payloads",
                side_effect=AssertionError("network backfill scan"),
            ),
        ):
            db.init_db()

        self.assertEqual(self._markers(), {key: "1" for key in MARKERS})
        self.assertEqual([w["name"] for w in db.list_webhooks()], ["Default"])
        self._assert_grouped_index()

        # A second start remains scan-free.
        with mock.patch.object(
            db, "_decode_event_body", side_effect=AssertionError("body scan")
        ):
            db.init_db()
        self.assertEqual(self._markers(), {key: "1" for key in MARKERS})

    def test_payload_migration_runs_first_and_satisfies_summary_migration(self) -> None:
        raw = json.dumps(
            {
                "name": "Door Alarm",
                "message": "door opened",
                "severity": "high",
                "parameters": {"zone": "front"},
            }
        )
        conn = self._create_legacy_db()
        row_id = self._insert_row(conn, raw, raw)

        with mock.patch.object(
            db, "_migrate_summaries", side_effect=AssertionError("summary scan")
        ):
            db.init_db()

        self.assertEqual(self._markers(), {key: "1" for key in MARKERS})
        self._assert_grouped_index()
        event = db.get_event(row_id)
        self.assertEqual(event["body_original"], raw)
        self.assertEqual(
            event["body_json"],
            {
                "name": "Door Alarm",
                "message": "door opened",
                "parameters": {"severity": "high", "zone": "front"},
            },
        )
        self.assertEqual(event["summary"], "Door Alarm")
        self.assertEqual(event["subtitle"], "door opened")

        snapshot = db.get_event(row_id)
        with mock.patch.object(
            db, "_decode_event_body", side_effect=AssertionError("body scan")
        ):
            db.init_db()
        self.assertEqual(db.get_event(row_id), snapshot)

    def test_summary_migration_runs_when_only_summary_marker_missing(self) -> None:
        normalized = json.dumps(
            {
                "name": "Already Normalized",
                "message": "Open",
                "parameters": {"zone": "door"},
            }
        )
        conn = self._create_legacy_db(
            {
                "webhooks_migrated": "1",
                "summary_rule_name_policy": "1",
                "payload_rule_forward_v2": "1",
                "network_rule_v1": "1",
                "network_rule_v2": "1",
            }
        )
        row_id = self._insert_row(conn, normalized, normalized, summary="stale")

        db.init_db()

        self.assertEqual(self._markers(), {key: "1" for key in MARKERS})
        event = db.get_event(row_id)
        self.assertEqual(event["summary"], "Already Normalized")
        self.assertEqual(event["subtitle"], "Open")
        self.assertIsNone(event["body_original"])
        self.assertEqual(event["body_json"], json.loads(normalized))
        self._assert_grouped_index()

    def test_network_alias_migration_recomputes_old_marked_summaries(self) -> None:
        normalized = json.dumps(
            {
                "name": "Drift",
                "message": "",
                "parameters": {
                    "policy_name": "Legacy",
                    "policy": "Canon",
                    "severity": "high",
                },
            }
        )
        original = '{\n  "raw": "original payload"\n}'
        conn = self._create_legacy_db(
            {
                "webhooks_migrated": "1",
                "summary_rule_name_policy": "1",
                "payload_rule_forward_v2": "1",
                "network_rule_v1": "1",
                "network_rule_v2": "1",
            }
        )
        row_id = self._insert_row(
            conn, normalized, normalized, summary="Drift — Legacy"
        )
        conn.execute(
            "UPDATE events SET body_original = ?, subtitle = ? WHERE id = ?",
            (original, "old subtitle", row_id),
        )
        conn.commit()

        db.init_db()

        self.assertEqual(self._markers(), {key: "1" for key in MARKERS})
        event = db.get_event(row_id)
        self.assertEqual(event["summary"], "Drift — Canon")
        self.assertEqual(event["subtitle"], "Event · Canon")
        self.assertEqual(event["body_original"], original)
        self.assertEqual(event["body_text"], normalized)
        self.assertEqual(event["body_json"], json.loads(normalized))
        self.assertEqual(event["body_json"]["parameters"]["severity"], "high")


if __name__ == "__main__":
    unittest.main()
