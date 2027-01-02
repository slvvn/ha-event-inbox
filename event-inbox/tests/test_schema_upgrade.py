"""Tests for legacy schema cleanup migrations."""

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
    group_key TEXT,
    webhook_id INTEGER
);
CREATE TABLE settings (
    key TEXT PRIMARY KEY,
    value TEXT NOT NULL
);
CREATE INDEX idx_events_group_key ON events(group_key);
"""

MIGRATION_MARKERS = {
    "webhooks_migrated": "1",
    "summary_rule_name_policy": "1",
    "summary_rule_network_alias_v1": "1",
    "payload_rule_forward_v2": "1",
    "network_rule_v1": "1",
    "network_rule_v2": "1",
}


class SchemaUpgradeTest(unittest.TestCase):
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

    def _snapshot(self) -> tuple[list[tuple], set[str], set[str]]:
        conn = sqlite3.connect(db.DB_PATH)
        try:
            rows = [
                tuple(row)
                for row in conn.execute(
                    """
                    SELECT id, received_at, source_ip, content_type, size_bytes,
                           body_text, body_json, body_original, summary, subtitle,
                           webhook_id
                    FROM events
                    ORDER BY id
                    """
                ).fetchall()
            ]
            columns = {
                row[1] for row in conn.execute("PRAGMA table_info(events)").fetchall()
            }
            indexes = {
                row[0]
                for row in conn.execute(
                    "SELECT name FROM sqlite_master "
                    "WHERE type = 'index' AND tbl_name = 'events'"
                ).fetchall()
            }
            return rows, columns, indexes
        finally:
            conn.close()

    def test_legacy_group_resolutions_table_dropped_without_touching_data(self) -> None:
        raw = json.dumps({"name": "Legacy Alarm", "message": "keep me"})
        conn = sqlite3.connect(db.DB_PATH)
        try:
            conn.executescript(LEGACY_SCHEMA)
            conn.executescript(
                """
                CREATE TABLE group_resolutions (
                    webhook_key INTEGER NOT NULL,
                    summary TEXT NOT NULL,
                    resolved_at TEXT NOT NULL,
                    resolved_upto INTEGER NOT NULL,
                    PRIMARY KEY (webhook_key, summary)
                );
                """
            )
            for key, value in MIGRATION_MARKERS.items():
                conn.execute(
                    "INSERT INTO settings(key, value) VALUES (?, ?)", (key, value)
                )
            conn.execute(
                """
                INSERT INTO events
                    (received_at, source_ip, content_type, size_bytes,
                     body_text, body_json, body_original, summary, subtitle,
                     group_key, webhook_id)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    "2027-01-01T00:00:00.000Z",
                    "10.0.0.1",
                    "application/json",
                    len(raw.encode("utf-8")),
                    raw,
                    raw,
                    raw,
                    "Legacy Alarm",
                    "keep me",
                    None,
                    None,
                ),
            )
            conn.execute(
                """
                INSERT INTO group_resolutions
                    (webhook_key, summary, resolved_at, resolved_upto)
                VALUES (?, ?, ?, ?)
                """,
                (-1, "Legacy Alarm", "2027-01-02T00:00:00.000Z", 1),
            )
            conn.commit()
        finally:
            conn.close()

        before_rows, _, _ = self._snapshot()

        def tables() -> set[str]:
            check = sqlite3.connect(db.DB_PATH)
            try:
                return {
                    row[0]
                    for row in check.execute(
                        "SELECT name FROM sqlite_master WHERE type = 'table'"
                    ).fetchall()
                }
            finally:
                check.close()

        self.assertIn("group_resolutions", tables())
        db.init_db()
        self.assertNotIn("group_resolutions", tables())
        after_rows, _, _ = self._snapshot()
        self.assertEqual(after_rows, before_rows)
        with db._db() as check:
            markers = {
                row["key"]: row["value"]
                for row in check.execute(
                    "SELECT key, value FROM settings"
                ).fetchall()
            }
        self.assertEqual(markers, MIGRATION_MARKERS)

        db.init_db()
        self.assertNotIn("group_resolutions", tables())
        again_rows, _, _ = self._snapshot()
        self.assertEqual(again_rows, before_rows)

    def test_legacy_group_key_column_and_index_removed_without_touching_data(self) -> None:
        raw = json.dumps(
            {
                "name": "Legacy Alarm",
                "message": "keep me",
                "parameters": {"zone": "door"},
            }
        )
        conn = sqlite3.connect(db.DB_PATH)
        try:
            conn.executescript(LEGACY_SCHEMA)
            for key, value in MIGRATION_MARKERS.items():
                conn.execute(
                    "INSERT INTO settings(key, value) VALUES (?, ?)", (key, value)
                )
            conn.execute(
                """
                INSERT INTO events
                    (received_at, source_ip, content_type, size_bytes,
                     body_text, body_json, body_original, summary, subtitle,
                     group_key, webhook_id)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    "2027-01-01T00:00:00.000Z",
                    "10.0.0.1",
                    "application/json",
                    len(raw.encode("utf-8")),
                    raw,
                    raw,
                    raw,
                    "Legacy Alarm",
                    "keep me",
                    "legacy-group-key",
                    None,
                ),
            )
            conn.commit()
        finally:
            conn.close()

        before_rows, before_columns, before_indexes = self._snapshot()
        self.assertIn("group_key", before_columns)
        self.assertIn("idx_events_group_key", before_indexes)

        db.init_db()

        after_rows, after_columns, after_indexes = self._snapshot()
        self.assertNotIn("group_key", after_columns)
        self.assertNotIn("idx_events_group_key", after_indexes)
        self.assertEqual(after_rows, before_rows)

        db.init_db()
        again_rows, again_columns, again_indexes = self._snapshot()
        self.assertEqual(again_rows, before_rows)
        self.assertEqual(again_columns, after_columns)
        self.assertEqual(again_indexes, after_indexes)


if __name__ == "__main__":
    unittest.main()
