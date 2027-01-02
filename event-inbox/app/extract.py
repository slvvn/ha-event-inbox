"""Best-effort, sender-agnostic summary extraction for arbitrary webhook events.

Nothing here rejects a payload: unknown shapes fall back to text/JSON snippets.
UniFi Alarm Manager payloads get a clean "Name — Policy" title when present.
"""

from __future__ import annotations

import json
from dataclasses import dataclass
from typing import Any

MAX_SUMMARY = 120
MAX_SUBTITLE = 240


@dataclass(frozen=True)
class NetworkField:
    """Canonical metadata for one predefined structured network field."""

    key: str
    label: str
    aliases: tuple[str, ...]


# Single source of truth for network field order, display labels, and
# derivation aliases. Ordered exactly as specified in
# RATIONALE_AND_REQUIREMENTS.md section 5.2.
NETWORK_FIELDS: tuple[NetworkField, ...] = (
    NetworkField("action", "Action", ("act", "action")),
    NetworkField("direction", "Direction", ("UNIFIdirection", "direction")),
    NetworkField("protocol", "Protocol", ("proto", "protocol")),
    NetworkField(
        "source",
        "Source",
        ("UNIFIsrcClientAlias", "UNIFIsrcClientHostname", "source"),
    ),
    NetworkField("source_ip", "Source IP", ("UNIFIsrcClientIp", "source_ip")),
    NetworkField("source_port", "Source port", ("spt", "source_port")),
    NetworkField("source_mac", "Source MAC", ("UNIFIsrcClientMac", "source_mac")),
    NetworkField("source_zone", "Source zone", ("UNIFIsrcZone", "source_zone")),
    NetworkField(
        "destination",
        "Destination",
        ("UNIFIdstDeviceName", "UNIFIdstDeviceIp", "destination"),
    ),
    NetworkField(
        "destination_ip",
        "Destination IP",
        ("dst", "UNIFIdstDeviceIp", "destination_ip"),
    ),
    NetworkField(
        "destination_port", "Destination port", ("dpt", "destination_port")
    ),
    NetworkField(
        "destination_domain",
        "Destination domain",
        ("UNIFIdstDomain", "destination_domain"),
    ),
    NetworkField(
        "destination_zone", "Destination zone", ("UNIFIdstZone", "destination_zone")
    ),
    NetworkField(
        "policy",
        "Policy",
        ("UNIFIpolicyName", "UNIFIfirewallPolicy", "policy", "policy_name"),
    ),
    NetworkField("policy_type", "Policy type", ("UNIFIpolicyType", "policy_type")),
    NetworkField("category", "Category", ("UNIFIcategory", "category")),
    NetworkField("application", "Application", ("app", "application")),
    NetworkField("risk", "Risk", ("UNIFIrisk", "risk")),
    NetworkField("time", "Time", ("UNIFIutcTime", "UNIFItcTime", "time")),
)

NETWORK_FIELD_BY_KEY: dict[str, NetworkField] = {
    field.key: field for field in NETWORK_FIELDS
}
NETWORK_FIELD_KEYS: tuple[str, ...] = tuple(field.key for field in NETWORK_FIELDS)
NETWORK_FIELD_ALIASES: dict[str, tuple[str, ...]] = {
    field.key: field.aliases for field in NETWORK_FIELDS
}


def network_field_metadata() -> list[dict[str, str]]:
    """Return ordered key/label metadata served to the UI."""
    return [{"key": field.key, "label": field.label} for field in NETWORK_FIELDS]


def network_field_aliases(key: str) -> tuple[str, ...]:
    field = NETWORK_FIELD_BY_KEY.get(key)
    return field.aliases if field is not None else ()


def _source_summary_keys() -> list[str]:
    """Source/device summary keys derived from canonical source aliases.

    Legacy `client_alias`/`client_name` keys are checked just before the
    canonical `source` alias, matching the historical per-layer priority.
    """
    source = NETWORK_FIELD_BY_KEY["source"]
    keys: list[str] = []
    for alias in source.aliases:
        if alias == source.key:
            keys.extend(["client_alias", "client_name"])
        keys.append(alias)
    return keys


def _destination_summary_keys() -> list[str]:
    """Destination preview keys derived from canonical destination metadata.

    Canonical destination aliases are followed by the canonical destination IP
    and domain field keys, preserving the legacy `destination_name` preview
    key between them.
    """
    destination = NETWORK_FIELD_BY_KEY["destination"]
    keys = list(destination.aliases)
    preview_field_keys = {
        f"{destination.key}_ip",
        f"{destination.key}_domain",
    }
    for field in NETWORK_FIELDS:
        if field.key in preview_field_keys:
            keys.append(field.key)
            if field.key.endswith("_ip"):
                keys.append(f"{destination.key}_name")
    return keys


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


PETKIT_EVENT_LABELS = {
    "1": "Error start",
    "2": "Error over",
    "3": "Work start",
    "4": "Mechanism step",
    "5": "Clean over",
    "6": "Dump over",
    "7": "Reset over",
    "8": "Deodorizing",
    "9": "Weight check (pet_in)",
    "10": "Toilet visit (pet_out)",
    "11": "Litter correction",
    "12": "Event 12",
    "13": "Stop step",
    "14": "Stop start",
    "15": "Stop pause",
    "16": "Stop continue",
    "17": "Light cycle",
    "18": "Litter calibration",
    "19": "Event 19",
    "20": "Pet appeared",
    "21": "Deodorant reset",
    "24": "Pet detection",
    "51": "BLE relay start",
    "53": "BLE relay data",
}

_PETKIT_MARKERS = (
    "event_type",
    "eventType",
    "event_uid",
    "eventUid",
    "catId",
    "catName",
    "wasteDetected",
    "wasteWeight",
    "pet_weight",
    "time_in",
    "time_out",
    "is_shit",
    "isShit",
    "clean_weight",
    "litter_weight",
    "dump_weight",
    "waste_weight",
)


def _mapping(value: Any) -> dict[str, Any]:
    if isinstance(value, dict):
        return value
    if isinstance(value, str) and value.strip().startswith("{"):
        try:
            parsed = json.loads(value)
            if isinstance(parsed, dict):
                return parsed
        except Exception:
            return {}
    return {}


def _petkit_maps(parsed: dict[str, Any]) -> tuple[list[Any], dict[str, Any]]:
    params = _mapping(parsed.get("parameters"))
    petkit = _mapping(parsed.get("petkit"))
    params_petkit = _mapping(params.get("petkit"))
    content = _mapping(
        parsed.get("content") or params.get("content") or petkit.get("content")
    )
    return [content, params_petkit, petkit, params, parsed], content


def _is_petkit_payload(parsed: dict[str, Any]) -> bool:
    if not isinstance(parsed, dict):
        return False
    params = _mapping(parsed.get("parameters"))
    petkit = _mapping(parsed.get("petkit"))
    maps = [petkit, params, parsed]
    source = _first(maps, ["source", "integration", "provider"])
    device = _first(maps, ["device", "device_name", "deviceName", "device_id", "deviceId"])
    if "petkit" in source.lower() or "petkit" in device.lower():
        return True
    for mapping in maps:
        for marker in _PETKIT_MARKERS:
            if _lookup(mapping, marker):
                return True
    return False


def _truthy(value: Any) -> bool | None:
    if isinstance(value, bool):
        return value
    if isinstance(value, (int, float)):
        return bool(value)
    if isinstance(value, str):
        low = value.strip().lower()
        if low in ("1", "true", "yes", "y"):
            return True
        if low in ("0", "false", "no", "n"):
            return False
    return None


def _petkit_detail(
    maps: list[Any], content: dict[str, Any], event_type: str
) -> str:
    parts: list[str] = []
    cat_name = _first(maps, ["catName", "cat_name", "cat"])
    if cat_name:
        parts.append(cat_name)
    pet_weight = _first(maps, ["pet_weight"])
    if pet_weight:
        parts.append(f"{pet_weight} g")
    weight = _first(maps, ["weight"])
    if weight and not pet_weight:
        parts.append(f"{weight} g")
    duration = _first(maps, ["duration"])
    if duration:
        parts.append(f"{duration}s")
    elif event_type == "10":
        try:
            time_in = int(_first(maps, ["time_in"]))
            time_out = int(_first(maps, ["time_out"]))
            if time_out > time_in >= 0:
                parts.append(f"{time_out - time_in}s")
        except (TypeError, ValueError):
            pass

    for waste_key, weight_key in (
        ("is_shit", "shit_weight"),
        ("isShit", "shitWeight"),
        ("wasteDetected", "wasteWeight"),
    ):
        waste_raw = _first(maps, [waste_key])
        if not waste_raw:
            continue
        waste = _truthy(waste_raw)
        if waste is not None:
            text = "waste yes" if waste else "waste no"
            raw_weight = _first(maps, [weight_key])
            if waste and raw_weight:
                try:
                    number = float(raw_weight)
                    if number:
                        text += f" {number:g} g"
                except (TypeError, ValueError):
                    pass
            parts.append(text)
        break

    for key, label in (
        ("action", "action"),
        ("err", "error"),
        ("error", "error"),
        ("result", "result"),
        ("startReason", "reason"),
        ("reason", "reason"),
        ("liquid", "liquid"),
        ("clean_weight", "clean weight"),
        ("litter_weight", "litter weight"),
        ("dump_weight", "dump weight"),
    ):
        value = _first(maps, [key])
        if not value:
            continue
        if label in ("error", "reason") and any(
            p.startswith(label + " ") for p in parts
        ):
            continue
        if key in ("clean_weight", "litter_weight", "dump_weight"):
            parts.append(f"{label} {value} g")
        elif key == "liquid":
            parts.append(f"liquid {value}%")
        else:
            parts.append(f"{label} {value}")
    return " · ".join(parts)[:220]


def build_summary(parsed: Any, raw_text: str, is_json: bool) -> tuple[str, str]:
    if is_json and isinstance(parsed, dict):
        raw_params = parsed.get("parameters")
        raw_network = parsed.get("network")
        params = raw_params if isinstance(raw_params, dict) else {}
        network = raw_network if isinstance(raw_network, dict) else {}
        maps = [network, params, parsed]
        is_petkit = _is_petkit_payload(parsed)

        name = _first(maps, ["name", "title", "event", "alert", "summary"])
        event_type = (
            _first(maps, ["event_type", "eventType"])
            if is_petkit
            else ""
        )
        petkit_label = PETKIT_EVENT_LABELS.get(event_type, "") if is_petkit else ""
        petkit_maps: list[Any] = []
        petkit_content: dict[str, Any] = {}
        if is_petkit:
            petkit_maps, petkit_content = _petkit_maps(parsed)
        device = (
            _first(maps, _source_summary_keys())
            or _lookup_matching(maps, ("src",), ("alias", "host", "name"))
            or _first(maps, list(network_field_aliases("source_ip")))
            or _first(
                maps,
                ["device", "host", "hostname", "source_name", "device_name"],
            )
        )
        message = _first(maps, ["message", "msg", "description"])
        policy = _first(maps, list(network_field_aliases("policy")))
        destination = _first(maps, _destination_summary_keys())

        petkit_detail = (
            _petkit_detail(petkit_maps, petkit_content, event_type)
            if is_petkit
            else ""
        )
        if name and policy:
            summary = f"{name} — {policy}"
        elif name:
            summary = name
        elif is_petkit and (petkit_label or petkit_detail):
            petkit_device = _first(
                petkit_maps, ["device", "device_name", "deviceName"]
            )
            if not petkit_device:
                petkit_id = _first(petkit_maps, ["device_id", "deviceId"])
                petkit_device = f"PetKit {petkit_id}" if petkit_id else ""
            prefix = petkit_device or "PetKit"
            if petkit_label:
                summary = f"{prefix} — {petkit_label}"
            else:
                cat_name = _first(petkit_maps, ["catName", "cat_name"])
                summary = (
                    f"{prefix} — {cat_name} visit"
                    if cat_name
                    else f"{prefix} — {petkit_detail}"
                )
        elif device:
            summary = device
        elif message:
            summary = message
        else:
            summary = _compact_json(parsed)

        if message:
            subtitle = message
        elif is_petkit and petkit_detail:
            subtitle = petkit_detail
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
