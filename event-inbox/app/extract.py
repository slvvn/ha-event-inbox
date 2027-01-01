"""Best-effort, sender-agnostic summary extraction for arbitrary webhook events.

Nothing here rejects a payload: unknown shapes fall back to text/JSON snippets.
UniFi Alarm Manager payloads get a clean "Name — Policy" title when present.
"""

from __future__ import annotations

import json
from typing import Any

MAX_SUMMARY = 120
MAX_SUBTITLE = 240


def parse_json_text(text: str) -> tuple[bool, Any]:
    """Return (is_json, value). Valid JSON scalars/null count as JSON."""
    try:
        return True, json.loads(text)
    except Exception:
        return False, None


def _scalar(value: Any) -> str:
    if isinstance(value, bool):
        return "true" if value else "false"
    if isinstance(value, str):
        return " ".join(value.split())
    if isinstance(value, (int, float)):
        return str(value)
    return ""


def _truncate(text: str, limit: int) -> str:
    text = " ".join(str(text).split())
    if len(text) <= limit:
        return text
    return text[: limit - 1].rstrip() + "…"


def _lookup(mapping: Any, key: str) -> str:
    if not isinstance(mapping, dict):
        return ""
    if key in mapping:
        return _scalar(mapping[key])
    low = key.lower()
    for k, v in mapping.items():
        if isinstance(k, str) and k.lower() == low:
            return _scalar(v)
    return ""


def _first(maps: list[Any], keys: list[str]) -> str:
    for mapping in maps:
        for key in keys:
            found = _lookup(mapping, key)
            if found:
                return found
    return ""


def _lookup_matching(maps: list[Any], must_all: tuple[str, ...], any_of: tuple[str, ...]) -> str:
    """Find the first scalar whose key contains all `must_all` and one of `any_of`."""
    for mapping in maps:
        if not isinstance(mapping, dict):
            continue
        for k, v in mapping.items():
            if not isinstance(k, str):
                continue
            low = k.lower()
            if all(part in low for part in must_all) and any(part in low for part in any_of):
                found = _scalar(v)
                if found:
                    return found
    return ""


def _compact_json(value: Any) -> str:
    try:
        text = json.dumps(value, ensure_ascii=False, separators=(",", ":"))
    except Exception:
        text = str(value)
    return text


def build_summary(parsed: Any, raw_text: str, is_json: bool) -> tuple[str, str]:
    if is_json and isinstance(parsed, dict):
        raw_params = parsed.get("parameters")
        raw_network = parsed.get("network")
        params = raw_params if isinstance(raw_params, dict) else {}
        network = raw_network if isinstance(raw_network, dict) else {}
        maps = [network, params, parsed]

        name = _first(maps, ["name", "title", "event", "alert", "summary"])
        device = (
            _first(
                maps,
                [
                    "UNIFIsrcClientAlias",
                    "UNIFIsrcClientHostname",
                    "client_alias",
                    "client_name",
                    "source",
                ],
            )
            or _lookup_matching(maps, ("src",), ("alias", "host", "name"))
            or _first(maps, ["UNIFIsrcClientIp"])
            or _first(
                maps,
                ["device", "host", "hostname", "source_name", "device_name"],
            )
        )
        message = _first(maps, ["message", "msg", "description"])
        policy = _first(
            maps, ["UNIFIpolicyName", "UNIFIfirewallPolicy", "policy_name", "policy"]
        )
        destination = _first(
            maps,
            [
                "UNIFIdstDeviceName",
                "UNIFIdstDeviceIp",
                "destination",
                "destination_ip",
                "destination_name",
                "destination_domain",
            ],
        )

        if name and policy:
            summary = f"{name} — {policy}"
        elif name:
            summary = name
        elif device:
            summary = device
        elif message:
            summary = message
        else:
            summary = _compact_json(parsed)

        if message:
            subtitle = message
        elif policy:
            if destination:
                subtitle = f"{device or 'Event'} → {destination} · {policy}"
            else:
                subtitle = f"{device or 'Event'} · {policy}"
        else:
            subtitle = ""

        return _truncate(summary, MAX_SUMMARY), _truncate(subtitle, MAX_SUBTITLE)

    if is_json:
        # Valid JSON but not an object (array, string, number, null).
        compact = _compact_json(parsed)
        return _truncate(compact, MAX_SUMMARY), ""

    lines = [ln.strip() for ln in raw_text.splitlines() if ln.strip()]
    if not lines:
        return "(empty)", ""
    summary = lines[0]
    subtitle = lines[1] if len(lines) > 1 else ""
    return _truncate(summary, MAX_SUMMARY), _truncate(subtitle, MAX_SUBTITLE)
