"""Tests for grouping, structured search filters, status filters, resolution and ranges."""

from __future__ import annotations

import asyncio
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

from app import db, main, mcp_server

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

    def test_structured_network_filters_and_free_text_only(self) -> None:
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

        def ids(filters, q: str = "") -> list[int]:
            params = {}
            if q:
                params["q"] = q
            if filters is not None:
                params["network_filters"] = json.dumps(filters)
            response = self.client.get("/api/events", params=params)
            self.assertEqual(response.status_code, 200)
            return [item["id"] for item in response.json()["items"]]

        self.assertEqual(ids([{"key": "action", "value": None}]), [second, first])
        self.assertEqual(ids([{"key": "action"}]), [second, first])
        self.assertEqual(ids([{"key": "action", "value": ""}]), [second, first])
        self.assertEqual(ids([{"key": "action", "value": "block"}]), [first])
        self.assertEqual(ids([{"key": "action", "value": "ALLOWED"}]), [second])
        self.assertEqual(ids([{"key": "source", "value": "living room"}]), [first])
        self.assertEqual(ids([{"key": "protocol", "value": "TCP"}]), [first])
        self.assertEqual(
            ids([
                {"key": "action", "value": "blocked"},
                {"key": "protocol", "value": "TCP"},
            ]),
            [first],
        )
        # Free text q is not tokenized by the backend; network: syntax stays text.
        self.assertEqual(ids(None, q="network:action=block"), [])
        self.assertEqual(ids(None, q="network:bogus"), [literal])
        # Valid network keys filter on payload fields, not free text.
        self.assertEqual(ids([{"key": "destination", "value": None}]), [])
        self.assertEqual(ids([{"key": "destination_domain", "value": None}]), [])
        self.assertEqual(
            ids([{"key": "destination_domain", "value": "example.com"}]), []
        )

        groups = self.client.get(
            "/api/groups",
            params={
                "network_filters": json.dumps(
                    [{"key": "action", "value": "blocked"}]
                )
            },
        )
        self.assertEqual(groups.status_code, 200)
        items = groups.json()["items"]
        self.assertEqual([item["summary"] for item in items], ["NetA"])
        self.assertEqual(items[0]["latest_event_id"], first)
        self.assertNotEqual(items[0]["latest_event_id"], second)

    def test_invalid_network_filters_return_400(self) -> None:
        valid_key = json.dumps([{"key": "action", "value": "blocked"}])
        for path in ("/api/events", "/api/groups"):
            self.assertEqual(
                self.client.get(path, params={"network_filters": valid_key}).status_code,
                200,
            )
            self.assertEqual(self.client.get(path).status_code, 200)
            self.assertEqual(
                self.client.get(
                    path, params={"network_filters": "[]"}
                ).status_code,
                200,
            )
        invalid_values = (
            "not json",
            "",
            "null",
            "{}",
            "[]extra",
            json.dumps("action=blocked"),
            json.dumps(["action=blocked"]),
            json.dumps([{"key": "bogus", "value": None}]),
            json.dumps([{"key": "ACTION_BOGUS"}]),
            json.dumps([{"key": "action", "value": 5}]),
            json.dumps([{"key": "action", "value": None, "extra": 1}]),
            json.dumps([{"value": "blocked"}]),
            json.dumps([{"key": ""}]),
        )
        for raw in invalid_values:
            for path in ("/api/events", "/api/groups"):
                response = self.client.get(path, params={"network_filters": raw})
                self.assertEqual(
                    response.status_code, 400, f"{path} {raw}: {response.text}"
                )
        self.assertEqual(
            self.client.get(
                "/api/groups",
                params={
                    "network_filters": json.dumps([{"key": "bogus"}]),
                    "status": "all",
                },
            ).status_code,
            400,
        )

    def test_mcp_structured_network_filters_and_validation(self) -> None:
        webhook_id = int(self.default["id"])
        blocked = self._insert(
            {
                "name": "McpNetA",
                "network": {"action": "blocked", "source": "A=B"},
            },
            webhook_id=webhook_id,
        )
        allowed = self._insert(
            {
                "name": "McpNetB",
                "network": {"action": "allowed", "source": "Office PC"},
            },
            webhook_id=webhook_id,
        )

        def run(filters=None, q: str = "") -> list[int]:
            result = asyncio.run(
                mcp_server.list_events(q=q, network_filters=filters)
            )
            return [item["id"] for item in result["items"]]

        self.assertEqual(run(["action=blocked"]), [blocked])
        self.assertEqual(run(["action"]), [allowed, blocked])
        self.assertEqual(run(["source=A=B"]), [blocked])
        self.assertEqual(run(["action=blocked", "source=a=b"]), [blocked])
        # q is free text only for MCP as well.
        self.assertEqual(run(q="network:action=blocked"), [])
        self.assertEqual(run(["action=blocked"], q="McpNetA"), [blocked])
        self.assertEqual(run(["action=blocked"], q="McpNetB"), [])
        for bad_filters in (
            ["bogus"],
            ["action=blocked", "nope=x"],
            ["=blocked"],
            [""],
            [123],
            "action=blocked",
        ):
            with self.assertRaises(ValueError):
                run(bad_filters)

    def test_status_filter_default_resolved_all_and_validation(self) -> None:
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

        # status: syntax in q is free text, not a backend status token.
        token_text = self.client.get(
            "/api/groups", params={"q": "status:resolved"}
        ).json()
        self.assertEqual(token_text["status"], "unresolved")
        self.assertEqual(token_text["total"], 0)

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

        allowed_filter = json.dumps([{"key": "action", "value": "allowed"}])
        before = self.client.get(
            "/api/groups",
            params={"network_filters": allowed_filter, "status": "all"},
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
            params={"network_filters": allowed_filter, "status": "all"},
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
            "/api/groups", params={"network_filters": allowed_filter}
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
            params={"network_filters": allowed_filter, "status": "resolved"},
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
