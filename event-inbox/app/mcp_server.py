"""Streamable HTTP MCP server for Event Monitor."""

from __future__ import annotations

import asyncio
import os
import secrets
from typing import Any

from mcp.server.fastmcp import FastMCP

from . import db, extract
from .version import APP_VERSION

MCP_PORT = int(os.environ.get("MCP_PORT", "8100"))

mcp = FastMCP(
    "Event Monitor",
    instructions=(
        "Local webhook event monitor. Use list_events/get_event to inspect "
        "received events and webhooks tools to manage intake endpoints."
    ),
    host="0.0.0.0",
    port=MCP_PORT,
    streamable_http_path="/mcp",
    stateless_http=True,
    json_response=True,
)


def _parse_network_filter_items(
    items: list[str] | None,
) -> list[tuple[str, str | None]]:
    """Parse structured MCP network filters: "key" or "key=value" strings.

    Values are split on the first "=" and may contain further "=" characters.
    Raises ValueError for invalid shape or unknown keys.
    """
    if items is None:
        return []
    if not isinstance(items, list):
        raise ValueError("network_filters must be a list of strings")
    filters: list[tuple[str, str | None]] = []
    for item in items:
        if not isinstance(item, str):
            raise ValueError("network_filters must be a list of strings")
        text = item.strip()
        if not text:
            raise ValueError("network_filters items must not be empty")
        if "=" in text:
            raw_key, value = text.split("=", 1)
            if value == "":
                value = None
        else:
            raw_key, value = text, None
        key = raw_key.strip().lower()
        if not key:
            raise ValueError("network_filters items need a field key")
        if key not in extract.NETWORK_FIELD_BY_KEY:
            raise ValueError(f"Unknown network filter key: {key}")
        filters.append((key, value))
    return filters


@mcp.tool()
async def list_events(
    q: str = "",
    network_filters: list[str] | None = None,
    range_days: int | None = None,
    range_hours: int | None = None,
    webhook: str | None = None,
    page: int = 1,
    page_size: int = 50,
) -> dict[str, Any]:
    """List stored events, newest first.

    q is free text only: its whitespace-separated terms match summary and
    subtitle (case-insensitive, AND, never payload body, source IP, content
    type or webhook name); token syntax such as network: or status: is not
    parsed from q. network_filters is an optional list of structured filters:
    "key" matches events whose network field is present and non-empty;
    "key=value" performs a case-insensitive substring match on the field value
    (value is split on the first "=" and may contain "="). Supported keys are
    the canonical network fields; invalid keys or items raise ValueError.
    status is group-level via /api/groups.
    range_days limits results to the last N days (optional).
    range_hours limits results to the last N hours (optional, takes precedence over range_days).
    webhook filters to events received by that webhook name.
    page is 1-based; page_size is clamped to 1-100.
    """
    filters = _parse_network_filter_items(network_filters)
    hours = int(range_hours) if range_hours and int(range_hours) > 0 else None
    days = (
        int(range_days)
        if not hours and range_days and int(range_days) > 0
        else None
    )
    return await asyncio.to_thread(
        lambda: db.list_events(
            q=q or "",
            days=days,
            hours=hours,
            webhook=webhook,
            network_filters=filters,
            page=max(1, int(page or 1)),
            page_size=max(1, min(100, int(page_size or 50))),
        )
    )


@mcp.tool()
async def get_event(event_id: int) -> dict[str, Any]:
    """Get one event by ID, including metadata, webhook name and payload."""
    event = await asyncio.to_thread(db.get_event, int(event_id))
    if event is None:
        raise ValueError(f"Event {event_id} not found")
    return event


@mcp.tool()
async def list_webhooks() -> dict[str, Any]:
    """List webhook endpoints with IDs, names, tokens, event counts and last activity."""
    webhooks = await asyncio.to_thread(db.list_webhooks)
    return {"webhooks": webhooks}


@mcp.tool()
async def create_webhook(name: str) -> dict[str, Any]:
    """Create a new webhook endpoint with its own secret URL."""
    clean = (name or "").strip()
    if not clean:
        raise ValueError("Webhook name is required")
    if len(clean) > 80:
        raise ValueError("Webhook name must be 80 characters or fewer")
    return await asyncio.to_thread(db.create_webhook, clean)


@mcp.tool()
async def rotate_webhook(webhook_id: int) -> dict[str, Any]:
    """Rotate a webhook's secret token. The old URL stops working immediately."""
    webhook = await asyncio.to_thread(db.rotate_webhook_token, int(webhook_id))
    if webhook is None:
        raise ValueError(f"Webhook {webhook_id} not found")
    return webhook


@mcp.tool()
async def delete_webhook(webhook_id: int) -> dict[str, Any]:
    """Delete a webhook endpoint. Existing events are kept; at least one webhook must remain."""
    status = await asyncio.to_thread(db.delete_webhook, int(webhook_id))
    if status == "not_found":
        raise ValueError(f"Webhook {webhook_id} not found")
    if status == "last_webhook":
        raise ValueError("Keep at least one webhook")
    return {"ok": True, "deleted_id": int(webhook_id)}


@mcp.tool()
async def get_stats() -> dict[str, Any]:
    """Get app version, event count, database size and retention settings."""
    stats = await asyncio.to_thread(db.get_stats)
    retention = await asyncio.to_thread(db.get_retention_days)
    return {
        "version": APP_VERSION,
        "retention_days": retention,
        **stats,
    }


class MCPAuthApp:
    """ASGI wrapper: require /mcp/<token> or Bearer <token>, then rewrite to /mcp."""

    def __init__(self, inner):
        self.inner = inner

    async def __call__(self, scope, receive, send):
        if scope["type"] != "http":
            await self.inner(scope, receive, send)
            return

        token = db.read_mcp_token()
        path = scope.get("path", "")
        headers = dict(scope.get("headers") or [])
        auth = headers.get(b"authorization", b"").decode("latin-1")

        new_path = None
        if token:
            token_path = f"/mcp/{token}"
            if path in (token_path, token_path + "/"):
                new_path = "/mcp"
            elif path in ("/mcp", "/mcp/") and secrets.compare_digest(
                auth, f"Bearer {token}"
            ):
                new_path = "/mcp"

        if new_path is None:
            body = b'{"ok":false,"error":"unauthorized"}'
            await send(
                {
                    "type": "http.response.start",
                    "status": 401,
                    "headers": [
                        (b"content-type", b"application/json"),
                        (b"content-length", str(len(body)).encode()),
                    ],
                }
            )
            await send({"type": "http.response.body", "body": body})
            return

        scope = dict(scope)
        scope["path"] = new_path
        scope["raw_path"] = new_path.encode()
        await self.inner(scope, receive, send)


_app = None


def get_mcp_app():
    global _app
    if _app is None:
        _app = MCPAuthApp(mcp.streamable_http_app())
    return _app
