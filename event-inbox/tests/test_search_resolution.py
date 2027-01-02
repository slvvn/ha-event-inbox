"""Tests for grouping, search language, status filters, resolution and ranges."""

from __future__ import annotations

import json
import logging
import os
import sys
import tempfile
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


class SearchResolutionTest(unittest.TestCase):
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
        payload: dict | None = None,
        *,
        webhook_id: int | None = None,
        body: bytes | None = None,
        content_type: str = "application/json",
        source_ip: str = "10.0.0.1",
        received_at: str | None = None,
    ) -> int:
        if body is None:
            data = payload if payload is not None else {"name": "Test"}
            body = json.dumps(data).encode("utf-8")
        return db.insert_event(
            source_ip,
            content_type,
            body,
            webhook_id=(
                webhook_id
                if webhook_id is not None
                else int(self.default["id"])
            ),
            received_at=received_at,
        )

    def test_groups_split_by_webhook_id_and_summary(self) -> None:
        first = db.create_webhook("First")
        second = db.create_webhook("Second")
        self._insert({"name": "Alarm"}, webhook_id=int(first["id"]))
        self._insert({"name": "Alarm"}, webhook_id=int(first["id"]))
        self._insert({"name": "Alarm"}, webhook_id=int(second["id"]))
        self._insert({"name": "Other"}, webhook_id=int(first["id"]))

        response = self.client.get("/api/groups", params={"status": "all"})
        self.assertEqual(response.status_code, 200)
        data = response.json()
        self.assertEqual(data["total"], 3)
        counts = {
            (item["webhook_id"], item["summary"]): item["event_count"]
            for item in data["items"]
        }
        self.assertEqual(
            counts,
            {
                (int(first["id"]), "Alarm"): 2,
                (int(second["id"]), "Alarm"): 1,
                (int(first["id"]), "Other"): 1,
            },
        )

    def test_free_text_matches_summary_and_subtitle_only(self) -> None:
        webhook = db.create_webhook("UniqueHookName")
        self._insert(
            body=b"Alpha summary\nBeta subtitle\nhiddenmarker payload line",
            content_type="text/x-customtype",
            source_ip="10.9.8.7",
            webhook_id=int(webhook["id"]),
        )

        def ids(q: str) -> list[int]:
            response = self.client.get("/api/events", params={"q": q})
            self.assertEqual(response.status_code, 200)
            return [item["id"] for item in response.json()["items"]]

        self.assertEqual(len(ids("alpha")), 1)
        self.assertEqual(len(ids("beta")), 1)
        self.assertEqual(len(ids("alpha beta")), 1)
        self.assertEqual(ids("alpha missingterm"), [])
        for non_match in (
            "hiddenmarker",
            "payload",
            "10.9.8.7",
            "customtype",
            "UniqueHookName",
        ):
            self.assertEqual(ids(non_match), [], non_match)
        groups = self.client.get(
            "/api/groups", params={"q": "hiddenmarker", "status": "all"}
        ).json()
        self.assertEqual(groups["total"], 0)

    def test_network_tokens_existence_value_and_quotes(self) -> None:
        first = self._insert(
            {
                "name": "NetA",
                "network": {
                    "action": "blocked",
                    "source": "Living Room TV",
                    "protocol": "TCP",
                },
            }
        )
        second = self._insert(
            {
                "name": "NetB",
                "network": {"action": "allowed", "source": "Office PC"},
            }
        )
        self._insert({"name": "Plain"})
        literal = self._insert(
            {"name": "network:bogus", "message": "literal free text"}
        )

        def ids(q: str) -> list[int]:
            response = self.client.get("/api/events", params={"q": q})
            self.assertEqual(response.status_code, 200)
            return [item["id"] for item in response.json()["items"]]

        self.assertEqual(ids("network:action"), [second, first])
        self.assertEqual(ids("network:action=block"), [first])
        self.assertEqual(ids("network:action=ALLOWED"), [second])
        self.assertEqual(ids("network:source=\"living room\""), [first])
        self.assertEqual(ids("network:protocol=TCP"), [first])
        # Unknown network keys are ignored and remain free text.
        self.assertEqual(ids("network:bogus"), [literal])
        # Valid network keys filter on payload fields, not free text.
        self.assertEqual(ids("network:destination"), [])
        self.assertEqual(ids("network:destination_domain"), [])
        self.assertEqual(
            ids("network:destination_domain=example.com"), []
        )

        groups = self.client.get(
            "/api/groups", params={"q": "network:action=blocked"}
        )
        self.assertEqual(groups.status_code, 200)
        items = groups.json()["items"]
        self.assertEqual([item["summary"] for item in items], ["NetA"])

    def test_status_tokens_default_resolved_all_and_validation(self) -> None:
        group_a = self._insert({"name": "GroupA"})
        self._insert({"name": "GroupA"})
        self._insert({"name": "GroupB"})

        resolved = self.client.post(f"/api/events/{group_a}/resolve")
        self.assertEqual(resolved.status_code, 200)

        default = self.client.get("/api/groups")
        self.assertEqual(default.status_code, 200)
        data = default.json()
        self.assertEqual(data["status"], "unresolved")
        self.assertEqual(
            [item["summary"] for item in data["items"]], ["GroupB"]
        )
        self.assertEqual(data["status_counts"], {"unresolved": 1, "resolved": 1})

        resolved_resp = self.client.get(
            "/api/groups", params={"status": "resolved"}
        ).json()
        self.assertEqual(resolved_resp["status"], "resolved")
        self.assertEqual(
            [item["summary"] for item in resolved_resp["items"]], ["GroupA"]
        )
        self.assertTrue(resolved_resp["items"][0]["is_resolved"])
        self.assertIsNotNone(resolved_resp["items"][0]["resolved_at"])
        self.assertEqual(
            resolved_resp["status_counts"], {"unresolved": 1, "resolved": 1}
        )

        all_resp = self.client.get("/api/groups", params={"status": "all"}).json()
        self.assertEqual(all_resp["status"], "all")
        self.assertEqual(
            sorted(item["summary"] for item in all_resp["items"]),
            ["GroupA", "GroupB"],
        )
        self.assertEqual(
            all_resp["status_counts"], {"unresolved": 1, "resolved": 1}
        )

        token_resp = self.client.get(
            "/api/groups", params={"q": "status:resolved"}
        ).json()
        self.assertEqual(token_resp["status"], "resolved")
        self.assertEqual(
            [item["summary"] for item in token_resp["items"]], ["GroupA"]
        )

        # Last valid status token wins.
        last_wins = self.client.get(
            "/api/groups", params={"q": "status:resolved status:all"}
        ).json()
        self.assertEqual(last_wins["status"], "all")
        self.assertEqual(
            sorted(item["summary"] for item in last_wins["items"]),
            ["GroupA", "GroupB"],
        )

        invalid = self.client.get("/api/groups", params={"status": "bogus"})
        self.assertEqual(invalid.status_code, 400)
        self.assertEqual(
            invalid.json(),
            {"detail": "status must be unresolved, resolved or all"},
        )

    def test_resolve_upto_reopen_and_unresolve(self) -> None:
        first = self._insert({"name": "Lifecycle"})
        second = self._insert({"name": "Lifecycle"})
        webhook_id = int(self.default["id"])

        response = self.client.post(f"/api/events/{first}/resolve")
        self.assertEqual(response.status_code, 200)
        self.assertEqual(
            response.json(),
            {
                "ok": True,
                "webhook_id": webhook_id,
                "summary": "Lifecycle",
                "is_resolved": True,
                "resolved_upto": second,
            },
        )
        self.assertEqual(
            self.client.get("/api/groups").json()["total"], 0
        )
        self.assertEqual(
            self.client.get("/api/groups", params={"status": "resolved"}).json()[
                "total"
            ],
            1,
        )

        third = self._insert({"name": "Lifecycle"})
        self.assertGreater(third, second)
        reopened = self.client.get("/api/groups").json()
        self.assertEqual(reopened["total"], 1)
        self.assertEqual(reopened["items"][0]["event_count"], 3)
        self.assertFalse(reopened["items"][0]["is_resolved"])
        self.assertIsNone(reopened["items"][0]["resolved_at"])

        unresolve = self.client.delete(f"/api/events/{third}/resolve")
        self.assertEqual(unresolve.status_code, 200)
        self.assertEqual(
            unresolve.json(),
            {
                "ok": True,
                "webhook_id": webhook_id,
                "summary": "Lifecycle",
                "is_resolved": False,
                "resolved_upto": None,
            },
        )
        self.assertEqual(
            self.client.get("/api/groups").json()["total"], 1
        )
        self.assertEqual(
            self.client.get("/api/groups", params={"status": "resolved"}).json()[
                "total"
            ],
            0,
        )

        missing = self.client.post("/api/events/999999/resolve")
        self.assertEqual(missing.status_code, 404)

    def test_resolution_uses_unfiltered_latest_event_under_filters(self) -> None:
        older = self._insert(
            {
                "name": "FilteredGroup",
                "network": {"action": "allowed", "source": "Old"},
            }
        )
        resolved = self.client.post(f"/api/events/{older}/resolve")
        self.assertEqual(resolved.status_code, 200)
        self.assertEqual(resolved.json()["resolved_upto"], older)

        before = self.client.get(
            "/api/groups",
            params={"q": "network:action=allowed", "status": "all"},
        )
        self.assertEqual(before.status_code, 200)
        before_data = before.json()
        self.assertEqual(len(before_data["items"]), 1)
        self.assertTrue(before_data["items"][0]["is_resolved"])
        self.assertEqual(
            before_data["status_counts"], {"unresolved": 0, "resolved": 1}
        )

        newer = self._insert(
            {
                "name": "FilteredGroup",
                "network": {"action": "blocked", "source": "New"},
            }
        )
        self.assertGreater(newer, older)

        filtered_all = self.client.get(
            "/api/groups",
            params={"q": "network:action=allowed", "status": "all"},
        )
        self.assertEqual(filtered_all.status_code, 200)
        all_data = filtered_all.json()
        self.assertEqual(len(all_data["items"]), 1)
        item = all_data["items"][0]
        self.assertEqual(item["summary"], "FilteredGroup")
        self.assertEqual(item["event_count"], 1)
        self.assertEqual(item["latest_event_id"], older)
        self.assertFalse(item["is_resolved"])
        self.assertIsNone(item["resolved_at"])
        self.assertEqual(
            all_data["status_counts"], {"unresolved": 1, "resolved": 0}
        )

        filtered_unresolved = self.client.get(
            "/api/groups", params={"q": "network:action=allowed"}
        )
        self.assertEqual(filtered_unresolved.status_code, 200)
        unresolved_data = filtered_unresolved.json()
        self.assertEqual(unresolved_data["total"], 1)
        self.assertEqual(
            [entry["summary"] for entry in unresolved_data["items"]],
            ["FilteredGroup"],
        )
        self.assertFalse(unresolved_data["items"][0]["is_resolved"])
        self.assertEqual(
            unresolved_data["status_counts"], {"unresolved": 1, "resolved": 0}
        )

        filtered_resolved = self.client.get(
            "/api/groups",
            params={"q": "network:action=allowed", "status": "resolved"},
        )
        self.assertEqual(filtered_resolved.status_code, 200)
        self.assertEqual(filtered_resolved.json()["total"], 0)
        self.assertEqual(
            filtered_resolved.json()["status_counts"],
            {"unresolved": 1, "resolved": 0},
        )

        unfiltered = self.client.get(
            "/api/groups", params={"status": "all"}
        ).json()
        self.assertEqual(len(unfiltered["items"]), 1)
        self.assertEqual(unfiltered["items"][0]["event_count"], 2)
        self.assertFalse(unfiltered["items"][0]["is_resolved"])

    def test_time_ranges_and_legacy_hour_aliases(self) -> None:
        old = self._insert(
            {"name": "OldEvent"}, received_at=_iso_ago(days=10)
        )
        mid = self._insert(
            {"name": "MidEvent"}, received_at=_iso_ago(hours=3)
        )
        recent = self._insert(
            {"name": "RecentEvent"}, received_at=_iso_ago(minutes=5)
        )

        def ids(range_value: str) -> list[int]:
            response = self.client.get(
                "/api/events", params={"range": range_value}
            )
            self.assertEqual(response.status_code, 200)
            return [item["id"] for item in response.json()["items"]]

        self.assertEqual(ids("all"), [recent, mid, old])
        self.assertEqual(ids("7"), [recent, mid])
        self.assertEqual(ids("1"), [recent, mid])
        hour_ids = ids("1h")
        self.assertEqual(hour_ids, [recent])
        self.assertEqual(ids("hour"), hour_ids)
        self.assertEqual(ids("1hour"), hour_ids)
        self.assertNotIn(old, hour_ids)


if __name__ == "__main__":
    unittest.main()
