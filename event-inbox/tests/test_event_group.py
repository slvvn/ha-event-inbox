"""Tests for the server-side event group history aggregate endpoint."""

from __future__ import annotations

import json
import logging
import os
import sys
import tempfile
import time
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

os.environ.setdefault("DATA_DIR", tempfile.mkdtemp(prefix="event-inbox-test-"))

from fastapi.testclient import TestClient

from app import db, main

logging.getLogger("httpx").setLevel(logging.WARNING)


def _iso_ago(**kwargs) -> str:
    dt = datetime.now(timezone.utc) - timedelta(**kwargs)
    return dt.isoformat(timespec="milliseconds").replace("+00:00", "Z")


class EventGroupEndpointTest(unittest.TestCase):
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

    def _insert(
        self,
        webhook_id: int | None,
        received_at: str,
        payload: dict | None = None,
        *,
        content_type: str = "application/json",
        body: bytes | None = None,
    ) -> int:
        if body is None:
            data = payload if payload is not None else {"name": "Test", "message": "hello"}
            body = json.dumps(data).encode("utf-8")
        return db.insert_event(
            "10.0.0.1",
            content_type,
            body,
            webhook_id=webhook_id,
            received_at=received_at,
        )

    def test_missing_event_returns_404(self) -> None:
        response = self.client.get("/api/events/999999/group")
        self.assertEqual(response.status_code, 404)
        self.assertEqual(response.json(), {"detail": "Event not found"})

    def test_total_first_last_and_ordering_with_ties(self) -> None:
        webhook = db.create_webhook("Ordered")
        webhook_id = int(webhook["id"])
        t1 = "2027-01-01T00:00:00.000Z"
        t2 = "2027-01-01T01:00:00.000Z"
        t3 = "2027-01-01T02:00:00.000Z"
        first = self._insert(webhook_id, t1)
        tied_low = self._insert(webhook_id, t2)
        tied_high = self._insert(webhook_id, t2)
        newest = self._insert(webhook_id, t3)

        def fetch(event_id: int) -> dict:
            response = self.client.get(f"/api/events/{event_id}/group")
            self.assertEqual(response.status_code, 200)
            return response.json()

        first_group = fetch(first)
        self.assertEqual(first_group["webhook_id"], webhook_id)
        self.assertEqual(first_group["summary"], "Test")
        self.assertEqual(first_group["total"], 4)
        self.assertEqual(first_group["first_seen"], t1)
        self.assertEqual(first_group["last_seen"], t3)
        self.assertEqual(first_group["older_event_id"], None)
        self.assertEqual(first_group["newer_event_id"], tied_low)

        low_group = fetch(tied_low)
        self.assertEqual(low_group["older_event_id"], first)
        self.assertEqual(low_group["newer_event_id"], tied_high)

        high_group = fetch(tied_high)
        self.assertEqual(high_group["older_event_id"], tied_low)
        self.assertEqual(high_group["newer_event_id"], newest)

        newest_group = fetch(newest)
        self.assertEqual(newest_group["older_event_id"], tied_high)
        self.assertEqual(newest_group["newer_event_id"], None)

    def test_single_event_group_has_no_occurrence_neighbors(self) -> None:
        webhook = db.create_webhook("Single")
        event_id = self._insert(int(webhook["id"]), _iso_ago(minutes=5))
        response = self.client.get(f"/api/events/{event_id}/group")
        self.assertEqual(response.status_code, 200)
        data = response.json()
        self.assertEqual(data["total"], 1)
        self.assertIsNone(data["older_event_id"])
        self.assertIsNone(data["newer_event_id"])
        self.assertEqual(data["distribution"], [])
        self.assertEqual(len(data["histogram"]["buckets"]), 24)
        self.assertEqual(
            sum(bucket["count"] for bucket in data["histogram"]["buckets"]), 1
        )

    def test_histogram_bounds_and_bucket_sums(self) -> None:
        webhook = db.create_webhook("Histogram")
        webhook_id = int(webhook["id"])
        t_old = _iso_ago(hours=3)
        t_mid = _iso_ago(hours=2)
        t_recent = _iso_ago(minutes=10)
        ids = [
            self._insert(webhook_id, t_old),
            self._insert(webhook_id, t_mid),
            self._insert(webhook_id, t_recent),
        ]
        before_req_ms = int(round(time.time() * 1000))
        response = self.client.get(f"/api/events/{ids[1]}/group")
        after_req_ms = int(round(time.time() * 1000))
        self.assertEqual(response.status_code, 200)
        histogram = response.json()["histogram"]
        self.assertEqual(len(histogram["buckets"]), 24)
        buckets = histogram["buckets"]
        self.assertEqual(sum(bucket["count"] for bucket in buckets), 3)
        self.assertEqual(buckets[0]["start"], histogram["start"])
        self.assertEqual(buckets[-1]["end"], histogram["end"])
        span = histogram["end"] - histogram["start"]
        step = span / 24
        for index, bucket in enumerate(buckets):
            self.assertAlmostEqual(bucket["start"], histogram["start"] + index * step)
            self.assertAlmostEqual(
                bucket["end"], histogram["start"] + (index + 1) * step
            )
        self.assertGreaterEqual(histogram["end"], before_req_ms)
        self.assertLessEqual(histogram["end"], after_req_ms)
        expected_times_ms = [
            datetime.fromisoformat(iso.replace("Z", "+00:00")).timestamp() * 1000
            for iso in (t_old, t_mid, t_recent)
        ]
        self.assertGreaterEqual(histogram["end"], max(expected_times_ms))
        self.assertAlmostEqual(histogram["start"], min(expected_times_ms), delta=1)
        self.assertAlmostEqual(
            histogram["end"] - histogram["start"],
            max(after_req_ms, max(expected_times_ms)) - min(expected_times_ms),
            delta=1,
        )
        # Each timestamp maps to exactly one bucket under the same formula as the UI.
        expected_counts = [0] * 24
        for t in expected_times_ms:
            idx = int((t - histogram["start"]) // step)
            idx = max(0, min(23, idx))
            expected_counts[idx] += 1
        self.assertEqual([bucket["count"] for bucket in buckets], expected_counts)

    def test_distribution_labels_order_counts_and_current_keys(self) -> None:
        webhook = db.create_webhook("Distribution")
        webhook_id = int(webhook["id"])
        older = self._insert(
            webhook_id,
            "2027-01-01T00:00:00.000Z",
            {
                "name": "Test",
                "network": {
                    "action": "blocked",
                    "source_port": 443,
                    "custom": "zeta",
                    "other": "ignored",
                },
            },
        )
        current = self._insert(
            webhook_id,
            "2027-01-01T01:00:00.000Z",
            {
                "name": "Test",
                "network": {
                    "action": "blocked",
                    "destination": "NAS",
                    "source_port": 443,
                    "custom": "beta",
                    "only_here": "p",
                },
            },
        )
        self._insert(
            webhook_id,
            "2027-01-01T02:00:00.000Z",
            {
                "name": "Test",
                "network": {
                    "action": "allowed",
                    "source_port": 443,
                    "custom": "beta",
                    "only_here": "q",
                    "other": "ignored",
                },
            },
        )
        response = self.client.get(f"/api/events/{current}/group")
        self.assertEqual(response.status_code, 200)
        distribution = response.json()["distribution"]
        self.assertEqual(
            [entry["key"] for entry in distribution],
            ["Action", "Source port", "Destination", "custom", "only_here"],
        )
        by_key = {entry["key"]: entry for entry in distribution}
        self.assertEqual(
            by_key["Action"],
            {
                "key": "Action",
                "total": 3,
                "values": [
                    {"value": "blocked", "count": 2},
                    {"value": "allowed", "count": 1},
                ],
            },
        )
        self.assertEqual(
            by_key["Source port"],
            {
                "key": "Source port",
                "total": 3,
                "values": [{"value": "443", "count": 3}],
            },
        )
        self.assertEqual(
            by_key["Destination"],
            {
                "key": "Destination",
                "total": 1,
                "values": [{"value": "NAS", "count": 1}],
            },
        )
        self.assertEqual(
            by_key["custom"],
            {
                "key": "custom",
                "total": 3,
                "values": [
                    {"value": "beta", "count": 2},
                    {"value": "zeta", "count": 1},
                ],
            },
        )
        self.assertEqual(
            by_key["only_here"],
            {
                "key": "only_here",
                "total": 2,
                "values": [
                    {"value": "p", "count": 1},
                    {"value": "q", "count": 1},
                ],
            },
        )
        self.assertNotIn("other", by_key)
        self.assertNotIn(
            "other",
            [value["value"] for entry in distribution for value in entry["values"]],
        )
        # Endpoint on an event without network fields returns no distribution keys.
        plain = self._insert(webhook_id, "2027-01-01T03:00:00.000Z")
        plain_response = self.client.get(f"/api/events/{plain}/group")
        self.assertEqual(plain_response.json()["distribution"], [])
        self.assertNotEqual(plain, older)

    def test_duplicate_name_webhooks_keep_separate_group_aggregates(self) -> None:
        first = db.create_webhook("Duplicate")
        second = db.create_webhook("Duplicate")
        first_id = int(first["id"])
        second_id = int(second["id"])
        first_a = self._insert(first_id, "2027-01-01T00:00:00.000Z")
        first_b = self._insert(first_id, "2027-01-01T01:00:00.000Z")
        second_a = self._insert(second_id, "2027-01-01T00:00:00.000Z")

        first_group = self.client.get(f"/api/events/{first_b}/group").json()
        self.assertEqual(first_group["webhook_id"], first_id)
        self.assertEqual(first_group["total"], 2)
        self.assertEqual(first_group["older_event_id"], first_a)
        self.assertIsNone(first_group["newer_event_id"])

        second_group = self.client.get(f"/api/events/{second_a}/group").json()
        self.assertEqual(second_group["webhook_id"], second_id)
        self.assertEqual(second_group["total"], 1)
        self.assertIsNone(second_group["older_event_id"])
        self.assertIsNone(second_group["newer_event_id"])

    def test_soft_deleted_webhook_history_is_preserved(self) -> None:
        retired = db.create_webhook("Retired")
        retired_id = int(retired["id"])
        surviving = db.create_webhook("Retired")
        surviving_id = int(surviving["id"])
        old_event = self._insert(retired_id, "2027-01-01T00:00:00.000Z")
        new_event = self._insert(retired_id, "2027-01-01T02:00:00.000Z")
        survivor_event = self._insert(
            surviving_id, "2027-01-01T01:00:00.000Z"
        )
        self.assertEqual(db.delete_webhook(retired_id), "deleted")

        response = self.client.get(f"/api/events/{old_event}/group")
        self.assertEqual(response.status_code, 200)
        group = response.json()
        self.assertEqual(group["webhook_id"], retired_id)
        self.assertEqual(group["total"], 2)
        self.assertEqual(group["older_event_id"], None)
        self.assertEqual(group["newer_event_id"], new_event)
        self.assertEqual(group["first_seen"], "2027-01-01T00:00:00.000Z")
        self.assertEqual(group["last_seen"], "2027-01-01T02:00:00.000Z")
        self.assertNotIn(survivor_event, [group["older_event_id"], group["newer_event_id"]])

    def test_response_does_not_include_payloads_or_event_lists(self) -> None:
        webhook = db.create_webhook("Payloads")
        webhook_id = int(webhook["id"])
        marker = "SECRET_PAYLOAD_MARKER_12345"
        first = self._insert(
            webhook_id,
            "2027-01-01T00:00:00.000Z",
            {
                "name": "Test",
                "message": marker,
                "body_marker": marker,
                "network": {"action": "blocked"},
            },
        )
        second = self._insert(
            webhook_id,
            "2027-01-01T01:00:00.000Z",
            {
                "name": "Test",
                "message": marker,
                "body_marker": marker,
                "network": {"action": "blocked"},
            },
        )
        response = self.client.get(f"/api/events/{second}/group")
        self.assertEqual(response.status_code, 200)
        data = response.json()
        self.assertEqual(
            set(data.keys()),
            {
                "webhook_id",
                "summary",
                "total",
                "first_seen",
                "last_seen",
                "older_event_id",
                "newer_event_id",
                "histogram",
                "distribution",
            },
        )
        self.assertNotIn(marker, response.text)
        self.assertNotIn("items", data)
        self.assertNotIn("body_json", data)
        self.assertNotIn("body_text", data)
        self.assertNotIn("body_original", data)
        self.assertEqual(data["older_event_id"], first)

    def test_plain_text_and_malformed_json_group_members_are_safe(self) -> None:
        webhook = db.create_webhook("Mixed")
        webhook_id = int(webhook["id"])
        json_event = self._insert(
            webhook_id,
            "2027-01-01T00:00:00.000Z",
            {"name": "Test", "network": {"action": "blocked"}},
        )
        # Plain text first line "Test" joins the same summary group.
        self._insert(
            webhook_id,
            "2027-01-01T01:00:00.000Z",
            content_type="text/plain",
            body=b"Test\nsecond line",
        )
        malformed = self._insert(
            webhook_id,
            "2027-01-01T02:00:00.000Z",
            {"name": "Test", "network": {"action": "allowed"}},
        )
        with db._db() as conn:
            conn.execute(
                "UPDATE events SET body_json = ? WHERE id = ?",
                ("{not valid json", malformed),
            )
        response = self.client.get(f"/api/events/{json_event}/group")
        self.assertEqual(response.status_code, 200)
        data = response.json()
        self.assertEqual(data["total"], 3)
        self.assertEqual(
            data["distribution"],
            [
                {
                    "key": "Action",
                    "total": 1,
                    "values": [{"value": "blocked", "count": 1}],
                }
            ],
        )


if __name__ == "__main__":
    unittest.main()
