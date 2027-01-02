"""Tests for canonical network field metadata and its API endpoint."""

from __future__ import annotations

import json
import logging
import os
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

os.environ.setdefault("DATA_DIR", tempfile.mkdtemp(prefix="event-inbox-test-"))

from fastapi.testclient import TestClient

from app import db, extract, main

logging.getLogger("httpx").setLevel(logging.WARNING)

EXPECTED_FIELDS = [
    {"key": "action", "label": "Action"},
    {"key": "direction", "label": "Direction"},
    {"key": "protocol", "label": "Protocol"},
    {"key": "source", "label": "Source"},
    {"key": "source_ip", "label": "Source IP"},
    {"key": "source_port", "label": "Source port"},
    {"key": "source_mac", "label": "Source MAC"},
    {"key": "source_zone", "label": "Source zone"},
    {"key": "destination", "label": "Destination"},
    {"key": "destination_ip", "label": "Destination IP"},
    {"key": "destination_port", "label": "Destination port"},
    {"key": "destination_domain", "label": "Destination domain"},
    {"key": "destination_zone", "label": "Destination zone"},
    {"key": "policy", "label": "Policy"},
    {"key": "policy_type", "label": "Policy type"},
    {"key": "category", "label": "Category"},
    {"key": "application", "label": "Application"},
    {"key": "risk", "label": "Risk"},
    {"key": "time", "label": "Time"},
]


class NetworkFieldsApiTest(unittest.TestCase):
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
        self.client = TestClient(main.ui_app)

    def _restore_paths(self) -> None:
        (
            db.DATA_DIR,
            db.DB_PATH,
            db.LEGACY_TOKEN_PATH,
            db.MCP_TOKEN_PATH,
            db.OPTIONS_PATH,
        ) = self._saved_paths

    def test_fields_endpoint_returns_canonical_keys_and_labels_in_order(self) -> None:
        response = self.client.get("/api/network/fields")
        self.assertEqual(response.status_code, 200)
        data = response.json()
        self.assertEqual(data, {"fields": EXPECTED_FIELDS})

        canonical = [
            {"key": field.key, "label": field.label}
            for field in extract.NETWORK_FIELDS
        ]
        self.assertEqual(data["fields"], canonical)
        keys = [field["key"] for field in data["fields"]]
        self.assertEqual(len(keys), 19)
        self.assertEqual(len(set(keys)), 19)
        # Aliases are an internal derivation detail, not part of the API payload.
        for field in data["fields"]:
            self.assertEqual(set(field.keys()), {"key", "label"})
            self.assertTrue(field["label"])
        self.assertEqual(list(extract.NETWORK_FIELD_ALIASES), keys)

    def test_unknown_network_key_values_are_empty(self) -> None:
        unknown_response = self.client.get(
            "/api/network/values", params={"key": "bogus"}
        )
        self.assertEqual(unknown_response.status_code, 200)
        self.assertEqual(unknown_response.json(), {"key": "bogus", "values": []})
        self.assertEqual(db.network_values("bogus"), [])
        self.assertEqual(db.network_values("action=blocked"), [])

        body = json.dumps(
            {"name": "Net", "network": {"action": "blocked"}}
        ).encode("utf-8")
        db.insert_event("10.0.0.1", "application/json", body)
        valid_response = self.client.get(
            "/api/network/values", params={"key": "ACTION"}
        )
        self.assertEqual(valid_response.status_code, 200)
        self.assertEqual(
            valid_response.json(),
            {"key": "action", "values": [{"value": "blocked", "count": 1}]},
        )

    def test_policy_alias_order_matches_canonical_in_derivation_and_summary(self) -> None:
        payload = {
            "name": "Drift Check",
            "network": "opaque",
            "parameters": {
                "policy_name": "Legacy Policy",
                "policy": "Canonical Policy",
            },
        }
        body = json.dumps(payload).encode("utf-8")
        event_id = db.insert_event("10.0.0.1", "application/json", body)
        event = db.get_event(event_id)
        self.assertEqual(event["summary"], "Drift Check — Canonical Policy")

        derived_payload = {
            "name": "Derived Policy",
            "parameters": {
                "policy_name": "Legacy Policy",
                "policy": "Canonical Policy",
            },
        }
        event_id = db.insert_event(
            "10.0.0.1", "application/json", json.dumps(derived_payload).encode("utf-8")
        )
        event = db.get_event(event_id)
        self.assertEqual(event["body_json"]["network"]["policy"], "Canonical Policy")
        self.assertEqual(event["summary"], "Derived Policy — Canonical Policy")

    def test_summary_lookup_keeps_layer_priority_for_client_and_destination(self) -> None:
        payload = {
            "parameters": {
                "client_alias": "Params Client",
                "source": "Params Source",
            },
            "source": "Top Source",
        }
        raw = json.dumps(payload)
        summary, subtitle = extract.build_summary(payload, raw, True)
        self.assertEqual(summary, "Params Client")
        self.assertEqual(subtitle, "")

        payload = {
            "name": "Net",
            "network": {"destination_domain": "network.example"},
            "parameters": {
                "destination": "Param Destination",
                "UNIFIpolicyName": "Block Policy",
            },
        }
        raw = json.dumps(payload)
        summary, subtitle = extract.build_summary(payload, raw, True)
        self.assertEqual(summary, "Net — Block Policy")
        self.assertEqual(subtitle, "Event → network.example · Block Policy")

        device = {"source": "Top Source"}
        raw = json.dumps(device)
        summary, _ = extract.build_summary(device, raw, True)
        self.assertEqual(summary, "Top Source")

    def test_destination_preview_uses_canonical_network_keys(self) -> None:
        domain_only = {
            "name": "Domain Event",
            "parameters": {
                "UNIFIdstDomain": "example.com",
                "UNIFIpolicyName": "Block Policy",
            },
        }
        event_id = db.insert_event(
            "10.0.0.1", "application/json", json.dumps(domain_only).encode("utf-8")
        )
        event = db.get_event(event_id)
        self.assertEqual(
            event["body_json"]["network"]["destination_domain"], "example.com"
        )
        self.assertEqual(event["subtitle"], "Event → example.com · Block Policy")

        device = {
            "name": "Device Event",
            "parameters": {
                "UNIFIdstDeviceName": "NAS",
                "UNIFIdstDomain": "example.com",
                "UNIFIpolicyName": "Block Policy",
            },
        }
        event_id = db.insert_event(
            "10.0.0.1", "application/json", json.dumps(device).encode("utf-8")
        )
        event = db.get_event(event_id)
        self.assertEqual(event["body_json"]["network"]["destination"], "NAS")
        self.assertEqual(event["subtitle"], "Event → NAS · Block Policy")


if __name__ == "__main__":
    unittest.main()
