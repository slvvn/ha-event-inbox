"""Tests for structured network derivation on ingestion and backfill."""

from __future__ import annotations

import json
import os
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

os.environ.setdefault("DATA_DIR", tempfile.mkdtemp(prefix="event-inbox-test-"))

from app import db


UNIFI_PARAMETERS = {
    "act": "blocked",
    "UNIFIdirection": "in",
    "proto": "TCP",
    "UNIFIsrcClientAlias": "Laptop",
    "UNIFIsrcClientIp": "192.168.1.10",
    "spt": 51234,
    "UNIFIsrcClientMac": "aa:bb:cc:dd:ee:ff",
    "UNIFIsrcZone": "LAN",
    "UNIFIdstDeviceName": "NAS",
    "dst": "192.168.1.20",
    "dpt": 443,
    "UNIFIdstDomain": "example.com",
    "UNIFIdstZone": "WAN",
    "UNIFIpolicyName": "Block Policy",
    "UNIFIpolicyType": "BLOCK",
    "UNIFIcategory": "Security",
    "app": "Network",
    "UNIFIrisk": "high",
    "UNIFIutcTime": "2027-01-01T00:00:00Z",
}

EXPECTED_NETWORK = {
    "action": "blocked",
    "direction": "in",
    "protocol": "TCP",
    "source": "Laptop",
    "source_ip": "192.168.1.10",
    "source_port": 51234,
    "source_mac": "aa:bb:cc:dd:ee:ff",
    "source_zone": "LAN",
    "destination": "NAS",
    "destination_ip": "192.168.1.20",
    "destination_port": 443,
    "destination_domain": "example.com",
    "destination_zone": "WAN",
    "policy": "Block Policy",
    "policy_type": "BLOCK",
    "category": "Security",
    "application": "Network",
    "risk": "high",
    "time": "2027-01-01T00:00:00Z",
}


class NetworkIngestionTest(unittest.TestCase):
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

    def _insert(self, payload: dict) -> int:
        body = json.dumps(payload).encode("utf-8")
        return db.insert_event(
            "10.0.0.1", "application/json", body, received_at="2027-01-01T00:00:00.000Z"
        )

    def test_insert_event_derives_network_fields(self) -> None:
        payload = {
            "name": "UniFi Blocked",
            "message": "blocked by policy",
            "parameters": UNIFI_PARAMETERS,
        }
        event_id = self._insert(payload)

        event = db.get_event(event_id)
        self.assertIsNotNone(event)
        body = event["body_json"]
        self.assertEqual(body["network"], EXPECTED_NETWORK)
        self.assertEqual(body["name"], payload["name"])
        self.assertEqual(body["message"], payload["message"])
        self.assertEqual(body["parameters"], UNIFI_PARAMETERS)

        groups = db.list_groups()
        self.assertEqual(groups["total"], 1)
        self.assertEqual(groups["items"][0]["is_network"], 1)
        summary = groups["items"][0]["summary"]
        self.assertEqual(summary, "UniFi Blocked — Block Policy")

        matches = db.list_events(network_filters=[("action", "blocked")])
        self.assertEqual([item["id"] for item in matches["items"]], [event_id])
        misses = db.list_events(network_filters=[("action", "allowed")])
        self.assertEqual(misses["items"], [])

        group_matches = db.list_groups(
            network_filters=[("policy", "Block Policy")]
        )
        self.assertEqual(group_matches["total"], 1)
        self.assertEqual(group_matches["items"][0]["summary"], summary)
        with self.assertRaises(ValueError):
            db.list_events(network_filters=[("bogus", None)])

        self.assertEqual(
            db.network_values("source_zone"), [{"value": "LAN", "count": 1}]
        )
        self.assertEqual(
            db.network_values("action"), [{"value": "blocked", "count": 1}]
        )

    def test_existing_network_object_is_preserved(self) -> None:
        existing = {"action": "custom", "source": "Preserved"}
        payload = {
            "name": "Already Networked",
            "message": "keep me",
            "parameters": UNIFI_PARAMETERS,
            "network": existing,
        }
        event_id = self._insert(payload)

        body = db.get_event(event_id)["body_json"]
        self.assertEqual(body["network"], existing)

    def test_existing_non_dict_network_is_preserved(self) -> None:
        for existing in ("keep-me", ["a", "b"], 42):
            with self.subTest(network=existing):
                payload = {
                    "name": "Non-dict Network",
                    "parameters": UNIFI_PARAMETERS,
                    "network": existing,
                }
                event_id = self._insert(payload)
                body = db.get_event(event_id)["body_json"]
                self.assertEqual(body["network"], existing)

    def test_null_network_is_derived(self) -> None:
        payload = {
            "name": "Null Network",
            "parameters": {"UNIFIdstDomain": "example.com"},
            "network": None,
        }
        event_id = self._insert(payload)
        body = db.get_event(event_id)["body_json"]
        self.assertEqual(body["network"], {"destination_domain": "example.com"})

    def test_unrelated_top_level_fields_do_not_derive_network(self) -> None:
        payload = {
            "name": "Some Alert",
            "message": "hello",
            "action": "created",
            "source": "sensor",
            "time": "now",
        }
        event_id = self._insert(payload)

        body = db.get_event(event_id)["body_json"]
        self.assertNotIn("network", body)
        self.assertEqual(body, payload)
        groups = db.list_groups()
        self.assertEqual(groups["items"][0]["is_network"], 0)
        self.assertEqual(db.network_values("source"), [])

    def test_fresh_summary_matches_backfill_for_domain_only_payload(self) -> None:
        payload = {
            "name": "Domain Event",
            "parameters": {
                "UNIFIdstDomain": "example.com",
                "UNIFIpolicyName": "Block Policy",
            },
        }
        event_id = self._insert(payload)
        fresh = db.get_event(event_id)

        raw = json.dumps(payload, separators=(",", ":"))
        with db._db() as conn:
            conn.execute("DELETE FROM settings WHERE key = 'network_rule_v2'")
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
                    "application/json",
                    len(raw),
                    raw,
                    raw,
                    "placeholder",
                    None,
                    None,
                ),
            )
            legacy_id = int(cur.lastrowid)

        db.init_db()
        backfilled = db.get_event(legacy_id)

        expected_network = {
            "destination_domain": "example.com",
            "policy": "Block Policy",
        }
        self.assertEqual(fresh["body_json"]["network"], expected_network)
        self.assertEqual(backfilled["body_json"]["network"], expected_network)
        self.assertEqual(fresh["subtitle"], backfilled["subtitle"])
        self.assertTrue(fresh["subtitle"])
        self.assertIn("example.com", fresh["subtitle"])
        self.assertEqual(fresh["summary"], backfilled["summary"])

    def test_v2_backfill_covers_rows_after_v1(self) -> None:
        payload = {
            "name": "Legacy Row",
            "message": "old event",
            "parameters": UNIFI_PARAMETERS,
        }
        raw = json.dumps(payload, separators=(",", ":"))
        unrelated = {
            "name": "Some Alert",
            "message": "hello",
            "action": "created",
            "source": "sensor",
            "time": "now",
        }
        unrelated_raw = json.dumps(unrelated, separators=(",", ":"))
        with db._db() as conn:
            # Simulate an already-v1-upgraded DB that has a row missing network.
            self.assertEqual(db._get_setting(conn, "network_rule_v1"), "1")
            conn.execute("DELETE FROM settings WHERE key = 'network_rule_v2'")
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
                    "application/json",
                    len(raw),
                    raw,
                    raw,
                    "Legacy Row",
                    None,
                    None,
                ),
            )
            legacy_id = int(cur.lastrowid)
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
                    "application/json",
                    len(unrelated_raw),
                    unrelated_raw,
                    unrelated_raw,
                    "Some Alert",
                    None,
                    None,
                ),
            )
            unrelated_id = int(cur.lastrowid)
            self.assertNotIn("network", json.loads(raw))

        db.init_db()

        body = db.get_event(legacy_id)["body_json"]
        self.assertEqual(body["network"], EXPECTED_NETWORK)
        self.assertEqual(body["name"], payload["name"])
        self.assertEqual(body["parameters"], UNIFI_PARAMETERS)
        unrelated_body = db.get_event(unrelated_id)["body_json"]
        self.assertNotIn("network", unrelated_body)
        with db._db() as conn:
            self.assertEqual(db._get_setting(conn, "network_rule_v1"), "1")
            self.assertEqual(db._get_setting(conn, "network_rule_v2"), "1")

        # Running init_db again is a no-op and derives nothing new.
        db.init_db()
        self.assertEqual(db.get_event(legacy_id)["body_json"], body)
        self.assertEqual(db.get_event(unrelated_id)["body_json"], unrelated_body)


if __name__ == "__main__":
    unittest.main()
