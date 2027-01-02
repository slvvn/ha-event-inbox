"""Tests for preserving original payloads and sender fields across migrations."""

from __future__ import annotations

import json
import os
import sqlite3
import sys
import tempfile
import unittest
from pathlib import Path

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
    summary TEXT NOT NULL,
    subtitle TEXT,
    group_key TEXT,
    webhook_id INTEGER
);
CREATE TABLE settings (
    key TEXT PRIMARY KEY,
    value TEXT NOT NULL
);
"""


class PayloadPreservationTest(unittest.TestCase):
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

    def _insert_legacy_row(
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

    def test_payload_migration_preserves_severity_all_fields_and_original(self) -> None:
        conn = self._create_legacy_db()
        payloads = [
            {
                "name": "Door Alarm",
                "message": "door opened",
                "severity": "high",
                "extra_top": {"nested": [1, 2]},
                "parameters": {"zone": "front"},
            },
            {
                "name": "Motion Alarm",
                "message": "motion detected",
                "extra_top": "keep",
                "parameters": {
                    "severity": "critical",
                    "zone": "hall",
                    "count": 3,
                },
            },
        ]
        rows: list[tuple[int, str, dict]] = []
        for payload in payloads:
            raw = json.dumps(payload)
            row_id = self._insert_legacy_row(conn, raw, raw)
            rows.append((row_id, raw, payload))

        db.init_db()

        expected_by_name = {
            "Door Alarm": {
                "severity": "high",
                "extra_top": {"nested": [1, 2]},
                "zone": "front",
            },
            "Motion Alarm": {
                "severity": "critical",
                "extra_top": "keep",
                "zone": "hall",
                "count": 3,
            },
        }
        for row_id, raw, payload in rows:
            event = db.get_event(row_id)
            self.assertIsNotNone(event)
            self.assertEqual(event["body_original"], raw)
            body = event["body_json"]
            self.assertEqual(set(body.keys()), {"name", "message", "parameters"})
            self.assertEqual(body["name"], payload["name"])
            self.assertEqual(body["message"], payload["message"])
            self.assertEqual(
                body["parameters"], expected_by_name[payload["name"]]
            )

    def test_legacy_plain_text_and_non_object_json_keep_original(self) -> None:
        conn = self._create_legacy_db()
        plain_text = "Door opened\nSensor at front"
        array_raw = '["a", 1, {"x": true}]'
        scalar_raw = '"hello"'
        plain_id = self._insert_legacy_row(conn, plain_text, None)
        array_id = self._insert_legacy_row(conn, array_raw, array_raw)
        scalar_id = self._insert_legacy_row(conn, scalar_raw, scalar_raw)

        db.init_db()

        plain = db.get_event(plain_id)
        self.assertEqual(plain["body_original"], plain_text)
        self.assertEqual(
            plain["body_json"],
            {
                "name": json.dumps(plain_text, ensure_ascii=False),
                "message": "",
                "parameters": {},
            },
        )

        array_event = db.get_event(array_id)
        self.assertEqual(array_event["body_original"], array_raw)
        self.assertEqual(
            array_event["body_json"],
            {
                "name": json.dumps(json.loads(array_raw), ensure_ascii=False),
                "message": "",
                "parameters": {},
            },
        )

        scalar_event = db.get_event(scalar_id)
        self.assertEqual(scalar_event["body_original"], scalar_raw)
        self.assertEqual(
            scalar_event["body_json"],
            {
                "name": json.dumps(json.loads(scalar_raw), ensure_ascii=False),
                "message": "",
                "parameters": {},
            },
        )

    def test_new_insert_stores_body_original(self) -> None:
        db.init_db()
        raw = json.dumps(
            {
                "name": "Fresh Alarm",
                "message": "new event",
                "severity": "low",
                "parameters": {"zone": "garage"},
            },
            indent=2,
        )
        event_id = db.insert_event(
            "10.0.0.2",
            "application/json",
            raw.encode("utf-8"),
            received_at="2027-01-02T00:00:00.000Z",
        )

        event = db.get_event(event_id)
        self.assertEqual(event["body_original"], raw)
        self.assertEqual(event["body_text"], raw)

        db.init_db()
        self.assertEqual(db.get_event(event_id)["body_original"], raw)

    def test_repeated_init_db_is_idempotent(self) -> None:
        conn = self._create_legacy_db()
        raw = json.dumps(
            {
                "name": "Alarm",
                "message": "repeat",
                "severity": "high",
                "parameters": {"zone": "door"},
            }
        )
        row_id = self._insert_legacy_row(conn, raw, raw)
        plain_id = self._insert_legacy_row(conn, "plain body", None)

        db.init_db()
        snapshot = (db.get_event(row_id), db.get_event(plain_id))
        self.assertEqual(snapshot[0]["body_original"], raw)
        self.assertEqual(snapshot[1]["body_original"], "plain body")

        for _ in range(2):
            db.init_db()
            self.assertEqual(
                (db.get_event(row_id), db.get_event(plain_id)), snapshot
            )

    def test_already_migrated_db_does_not_fabricate_body_original(self) -> None:
        raw = json.dumps(
            {
                "name": "Already Migrated",
                "message": "keep",
                "severity": "high",
                "parameters": {"zone": "door"},
            }
        )
        conn = self._create_legacy_db(
            {
                "webhooks_migrated": "1",
                "summary_rule_name_policy": "1",
                "summary_rule_network_alias_v1": "1",
                "payload_rule_forward_v2": "1",
                "network_rule_v1": "1",
                "network_rule_v2": "1",
            }
        )
        row_id = self._insert_legacy_row(conn, raw, raw, summary="Already Migrated")

        db.init_db()

        event = db.get_event(row_id)
        self.assertIsNone(event["body_original"])
        self.assertEqual(event["body_text"], raw)
        self.assertEqual(event["body_json"], json.loads(raw))
        self.assertEqual(event["summary"], "Already Migrated")
        with db._db() as check:
            columns = {
                row["name"]
                for row in check.execute("PRAGMA table_info(events)").fetchall()
            }
        self.assertIn("body_original", columns)

    def test_network_backfill_captures_original_before_rewriting(self) -> None:
        raw = json.dumps(
            {
                "name": "Blocked",
                "parameters": {
                    "UNIFIdstDomain": "example.com",
                    "UNIFIpolicyName": "Block Policy",
                },
            },
            separators=(",", ":"),
        )
        conn = self._create_legacy_db(
            {
                "webhooks_migrated": "1",
                "summary_rule_name_policy": "1",
                "summary_rule_network_alias_v1": "1",
                "payload_rule_forward_v2": "1",
                "network_rule_v1": "1",
            }
        )
        row_id = self._insert_legacy_row(conn, raw, raw)

        db.init_db()

        event = db.get_event(row_id)
        self.assertEqual(event["body_original"], raw)
        self.assertEqual(
            event["body_json"]["network"],
            {"destination_domain": "example.com", "policy": "Block Policy"},
        )

        db.init_db()
        self.assertEqual(db.get_event(row_id)["body_original"], raw)


if __name__ == "__main__":
    unittest.main()
