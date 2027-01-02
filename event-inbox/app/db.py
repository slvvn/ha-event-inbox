"""SQLite storage, settings and webhook management for Event Monitor."""

from __future__ import annotations

import json
import os
import re
import secrets
import sqlite3
import tempfile
import threading
import time
from contextlib import contextmanager
from datetime import datetime, timedelta, timezone
from typing import Any, Iterator

from . import extract

DATA_DIR = os.environ.get("DATA_DIR", "/data")
DB_PATH = os.path.join(DATA_DIR, "events.db")
LEGACY_TOKEN_PATH = os.path.join(DATA_DIR, "webhook_token")
MCP_TOKEN_PATH = os.path.join(DATA_DIR, "mcp_token")
OPTIONS_PATH = os.path.join(DATA_DIR, "options.json")

DEFAULT_RETENTION_DAYS = 90
MIN_RETENTION_DAYS = 7
MAX_RETENTION_DAYS = 3650
PAGE_SIZE = 50


def now_utc() -> str:
    return _epoch_to_iso(datetime.now(timezone.utc).timestamp())


def _epoch_to_iso(epoch: float) -> str:
    return (
        datetime.fromtimestamp(epoch, timezone.utc)
        .isoformat(timespec="milliseconds")
        .replace("+00:00", "Z")
    )


def _clamp_days(value: Any, fallback: int = DEFAULT_RETENTION_DAYS) -> int:
    try:
        days = int(value)
    except (TypeError, ValueError):
        return fallback
    return max(MIN_RETENTION_DAYS, min(MAX_RETENTION_DAYS, days))


def _connect() -> sqlite3.Connection:
    conn = sqlite3.connect(DB_PATH, timeout=15.0)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA busy_timeout = 5000")
    return conn


@contextmanager
def _db() -> Iterator[sqlite3.Connection]:
    conn = _connect()
    try:
        yield conn
        conn.commit()
    finally:
        conn.close()


def ensure_data_dir() -> None:
    os.makedirs(DATA_DIR, exist_ok=True)


def _get_setting(conn: sqlite3.Connection, key: str) -> str | None:
    row = conn.execute("SELECT value FROM settings WHERE key = ?", (key,)).fetchone()
    return str(row["value"]) if row is not None else None


def _set_setting(conn: sqlite3.Connection, key: str, value: str) -> None:
    conn.execute(
        "INSERT INTO settings(key, value) VALUES (?, ?) "
        "ON CONFLICT(key) DO UPDATE SET value = excluded.value",
        (key, value),
    )


def new_token() -> str:
    return secrets.token_urlsafe(32)


def _read_legacy_token() -> str:
    try:
        with open(LEGACY_TOKEN_PATH, encoding="utf-8") as fh:
            return fh.read().strip()
    except OSError:
        return ""


def _migrate_webhooks(conn: sqlite3.Connection) -> None:
    """Create a Default webhook from the old single token and link old events."""
    if _get_setting(conn, "webhooks_migrated") == "1":
        return

    count = int(
        conn.execute(
            "SELECT COUNT(*) AS c FROM webhooks WHERE deleted_at IS NULL"
        ).fetchone()["c"]
    )
    if count == 0:
        legacy = _read_legacy_token()
        token = legacy if len(legacy) >= 32 else new_token()
        cur = conn.execute(
            "INSERT INTO webhooks(name, token, created_at) VALUES (?, ?, ?)",
            ("Default", token, now_utc()),
        )
        default_id = int(cur.lastrowid)
    else:
        row = conn.execute(
            "SELECT id FROM webhooks WHERE deleted_at IS NULL ORDER BY id LIMIT 1"
        ).fetchone()
        default_id = int(row["id"]) if row is not None else None

    if default_id is not None:
        conn.execute(
            "UPDATE events SET webhook_id = ? WHERE webhook_id IS NULL",
            (default_id,),
        )
    _set_setting(conn, "webhooks_migrated", "1")


def _migrate_summaries(conn: sqlite3.Connection) -> None:
    """Recompute stored summaries once after the title extraction rule changes."""
    if _get_setting(conn, "summary_rule_name_policy") == "1":
        return
    rows = conn.execute("SELECT id, body_text, body_json FROM events").fetchall()
    for row in rows:
        body_text = row["body_text"] or ""
        body_json = row["body_json"]
        if body_json is not None:
            try:
                parsed = json.loads(body_json)
                is_json = True
            except Exception:
                is_json, parsed = extract.parse_json_text(body_text)
        else:
            is_json, parsed = extract.parse_json_text(body_text)
        summary, subtitle = extract.build_summary(parsed, body_text, is_json)
        conn.execute(
            "UPDATE events SET summary = ?, subtitle = ? WHERE id = ?",
            (summary, subtitle, row["id"]),
        )
    _set_setting(conn, "summary_rule_name_policy", "1")


def _normalize_payload(parsed: Any, is_json: bool, body_text: str) -> dict[str, Any]:
    if is_json and isinstance(parsed, dict):
        raw_params = parsed.get("parameters")
        merged: dict[str, Any] = {}
        if isinstance(raw_params, dict):
            for key, value in raw_params.items():
                merged[key] = value
        elif raw_params is not None:
            merged["parameters"] = raw_params
        for key, value in parsed.items():
            if key not in ("name", "message", "parameters") and key not in merged:
                merged[key] = value
        return {
            "name": parsed.get("name", ""),
            "message": parsed.get("message", ""),
            "parameters": merged,
        }
    if is_json:
        name = json.dumps(parsed, ensure_ascii=False)
    else:
        name = json.dumps(body_text, ensure_ascii=False)
    return {"name": name, "message": "", "parameters": {}}


def _migrate_payloads(conn: sqlite3.Connection) -> None:
    """Normalize stored payloads to name/message/parameters once."""
    if _get_setting(conn, "payload_rule_forward_v2") == "1":
        return
    rows = conn.execute(
        "SELECT id, body_text, body_json, body_original FROM events"
    ).fetchall()
    for row in rows:
        body_text = row["body_text"] or ""
        body_json = row["body_json"]
        original = (
            row["body_original"] if row["body_original"] is not None else body_text
        )
        if body_json is not None:
            try:
                parsed = json.loads(body_json)
                is_json = True
            except Exception:
                is_json, parsed = extract.parse_json_text(body_text)
        else:
            is_json, parsed = extract.parse_json_text(body_text)
        normalized = _normalize_payload(parsed, is_json, body_text)
        encoded = json.dumps(normalized, ensure_ascii=False, separators=(",", ":"))
        summary, subtitle = extract.build_summary(normalized, encoded, True)
        conn.execute(
            """
            UPDATE events
            SET body_text = ?, body_json = ?, body_original = ?,
                summary = ?, subtitle = ?
            WHERE id = ?
            """,
            (encoded, encoded, original, summary, subtitle, row["id"]),
        )
    _set_setting(conn, "payload_rule_forward_v2", "1")


_NETWORK_FIELD_SOURCES = [
    ("action", ("act", "action")),
    ("direction", ("UNIFIdirection", "direction")),
    ("protocol", ("proto", "protocol")),
    (
        "source",
        ("UNIFIsrcClientAlias", "UNIFIsrcClientHostname", "source"),
    ),
    ("source_ip", ("UNIFIsrcClientIp", "source_ip")),
    ("source_port", ("spt", "source_port")),
    ("source_mac", ("UNIFIsrcClientMac", "source_mac")),
    ("source_zone", ("UNIFIsrcZone", "source_zone")),
    (
        "destination",
        ("UNIFIdstDeviceName", "UNIFIdstDeviceIp", "destination"),
    ),
    ("destination_ip", ("dst", "UNIFIdstDeviceIp", "destination_ip")),
    ("destination_port", ("dpt", "destination_port")),
    ("destination_domain", ("UNIFIdstDomain", "destination_domain")),
    ("destination_zone", ("UNIFIdstZone", "destination_zone")),
    (
        "policy",
        ("UNIFIpolicyName", "UNIFIfirewallPolicy", "policy", "policy_name"),
    ),
    ("policy_type", ("UNIFIpolicyType", "policy_type")),
    ("category", ("UNIFIcategory", "category")),
    ("application", ("app", "application")),
    ("risk", ("UNIFIrisk", "risk")),
    ("time", ("UNIFIutcTime", "UNIFItcTime", "time")),
]


def _derive_network(params: Any) -> dict[str, Any]:
    if not isinstance(params, dict):
        return {}
    network: dict[str, Any] = {}
    for field, keys in _NETWORK_FIELD_SOURCES:
        for key in keys:
            value = params.get(key)
            if (
                value is not None
                and value != ""
                and not isinstance(value, (dict, list))
                and not (field == "application" and value == "network")
            ):
                network[field] = value
                break
    return network


def _derive_payload_network(parsed: Any) -> dict[str, Any]:
    """Derive network fields from parameters when network is absent or null."""
    if not isinstance(parsed, dict):
        return {}
    if parsed.get("network") is not None:
        return {}
    return _derive_network(parsed.get("parameters"))


def _backfill_network_payloads(conn: sqlite3.Connection, setting_key: str) -> None:
    if _get_setting(conn, setting_key) == "1":
        return
    rows = conn.execute(
        "SELECT id, body_text, body_json, body_original FROM events"
    ).fetchall()
    for row in rows:
        raw_json = row["body_json"]
        if not raw_json:
            continue
        try:
            parsed = json.loads(raw_json)
        except Exception:
            continue
        network = _derive_payload_network(parsed)
        if not network:
            continue
        original = (
            row["body_original"]
            if row["body_original"] is not None
            else (row["body_text"] or "")
        )
        parsed["network"] = network
        encoded = json.dumps(parsed, ensure_ascii=False, separators=(",", ":"))
        summary, subtitle = extract.build_summary(parsed, encoded, True)
        conn.execute(
            """
            UPDATE events
            SET body_text = ?, body_json = ?, body_original = ?,
                summary = ?, subtitle = ?
            WHERE id = ?
            """,
            (encoded, encoded, original, summary, subtitle, row["id"]),
        )
    _set_setting(conn, setting_key, "1")


def _migrate_network_payloads(conn: sqlite3.Connection) -> None:
    """Add a structured network object to existing payloads when derivable."""
    _backfill_network_payloads(conn, "network_rule_v1")


def _migrate_network_payloads_v2(conn: sqlite3.Connection) -> None:
    """Backfill network objects for rows that missed the v1 migration."""
    _backfill_network_payloads(conn, "network_rule_v2")


def init_db() -> None:
    ensure_data_dir()
    conn = _connect()
    try:
        conn.execute("PRAGMA journal_mode = WAL")
        conn.execute("PRAGMA synchronous = NORMAL")
        conn.executescript(
            """
            CREATE TABLE IF NOT EXISTS events (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                received_at TEXT NOT NULL,
                source_ip TEXT,
                content_type TEXT,
                size_bytes INTEGER NOT NULL,
                body_text TEXT NOT NULL,
                body_json TEXT,
                body_original TEXT,
                summary TEXT NOT NULL,
                subtitle TEXT
            );
            CREATE TABLE IF NOT EXISTS webhooks (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                name TEXT NOT NULL,
                token TEXT NOT NULL UNIQUE,
                created_at TEXT NOT NULL,
                deleted_at TEXT
            );
            CREATE TABLE IF NOT EXISTS settings (
                key TEXT PRIMARY KEY,
                value TEXT NOT NULL
            );
            CREATE TABLE IF NOT EXISTS group_resolutions (
                webhook_key INTEGER NOT NULL,
                summary TEXT NOT NULL,
                resolved_at TEXT NOT NULL,
                resolved_upto INTEGER NOT NULL,
                PRIMARY KEY (webhook_key, summary)
            );
            CREATE INDEX IF NOT EXISTS idx_events_received_at
                ON events(received_at DESC);
            """
        )
        columns = {
            row["name"] for row in conn.execute("PRAGMA table_info(events)").fetchall()
        }
        if "group_key" in columns:
            conn.execute("DROP INDEX IF EXISTS idx_events_group_key")
            conn.execute("ALTER TABLE events DROP COLUMN group_key")
        if "webhook_id" not in columns:
            conn.execute("ALTER TABLE events ADD COLUMN webhook_id INTEGER")
        if "body_original" not in columns:
            conn.execute("ALTER TABLE events ADD COLUMN body_original TEXT")
        webhook_columns = {
            row["name"]
            for row in conn.execute("PRAGMA table_info(webhooks)").fetchall()
        }
        if "deleted_at" not in webhook_columns:
            conn.execute("ALTER TABLE webhooks ADD COLUMN deleted_at TEXT")
        conn.execute(
            "CREATE INDEX IF NOT EXISTS idx_events_webhook_id ON events(webhook_id)"
        )
        _migrate_webhooks(conn)
        _migrate_summaries(conn)
        _migrate_payloads(conn)
        _migrate_network_payloads(conn)
        _migrate_network_payloads_v2(conn)
        conn.commit()
    finally:
        conn.close()
    ensure_mcp_token()


# --- MCP token -----------------------------------------------------------


_MCP_TOKEN_LOCK = threading.Lock()


def _write_token_file(path: str, token: str) -> None:
    ensure_data_dir()
    directory = os.path.dirname(path) or "."
    fd, tmp = tempfile.mkstemp(
        prefix=os.path.basename(path) + ".", suffix=".tmp", dir=directory
    )
    try:
        os.fchmod(fd, 0o600)
        with os.fdopen(fd, "w", encoding="utf-8") as fh:
            fd = -1
            fh.write(token)
            fh.flush()
            os.fsync(fh.fileno())
        os.replace(tmp, path)
    except BaseException:
        if fd >= 0:
            try:
                os.close(fd)
            except OSError:
                pass
        try:
            os.unlink(tmp)
        except OSError:
            pass
        raise
    try:
        os.chmod(path, 0o600)
    except OSError:
        pass


def read_mcp_token() -> str:
    try:
        with open(MCP_TOKEN_PATH, encoding="utf-8") as fh:
            return fh.read().strip()
    except OSError:
        return ""


def ensure_mcp_token() -> str:
    with _MCP_TOKEN_LOCK:
        token = read_mcp_token()
        if len(token) < 32:
            token = new_token()
            _write_token_file(MCP_TOKEN_PATH, token)
        return token


def rotate_mcp_token() -> str:
    with _MCP_TOKEN_LOCK:
        token = new_token()
        _write_token_file(MCP_TOKEN_PATH, token)
        return token


# --- webhooks ------------------------------------------------------------


def list_webhooks() -> list[dict[str, Any]]:
    with _db() as conn:
        rows = conn.execute(
            """
            SELECT w.id, w.name, w.token, w.created_at,
                   COUNT(e.id) AS event_count,
                   MAX(e.received_at) AS last_received_at
            FROM webhooks w
            LEFT JOIN events e ON e.webhook_id = w.id
            WHERE w.deleted_at IS NULL
            GROUP BY w.id
            ORDER BY w.id
            """
        ).fetchall()
    return [dict(row) for row in rows]


def get_webhook(webhook_id: int) -> dict[str, Any] | None:
    with _db() as conn:
        row = conn.execute(
            """
            SELECT w.id, w.name, w.token, w.created_at,
                   COUNT(e.id) AS event_count,
                   MAX(e.received_at) AS last_received_at
            FROM webhooks w
            LEFT JOIN events e ON e.webhook_id = w.id
            WHERE w.id = ? AND w.deleted_at IS NULL
            GROUP BY w.id
            """,
            (webhook_id,),
        ).fetchone()
    return dict(row) if row is not None else None


def get_webhook_by_token(token: str) -> dict[str, Any] | None:
    if not token:
        return None
    with _db() as conn:
        row = conn.execute(
            "SELECT id, name, token, created_at FROM webhooks "
            "WHERE token = ? AND deleted_at IS NULL",
            (token,),
        ).fetchone()
    return dict(row) if row is not None else None


def create_webhook(name: str) -> dict[str, Any]:
    token = new_token()
    with _db() as conn:
        cur = conn.execute(
            "INSERT INTO webhooks(name, token, created_at) VALUES (?, ?, ?)",
            (name, token, now_utc()),
        )
        webhook_id = int(cur.lastrowid)
    webhook = get_webhook(webhook_id)
    assert webhook is not None
    return webhook


def rotate_webhook_token(webhook_id: int) -> dict[str, Any] | None:
    token = new_token()
    with _db() as conn:
        cur = conn.execute(
            "UPDATE webhooks SET token = ? WHERE id = ? AND deleted_at IS NULL",
            (token, webhook_id),
        )
        if cur.rowcount == 0:
            return None
    return get_webhook(webhook_id)


def delete_webhook(webhook_id: int) -> str:
    """Atomically deactivate a webhook, keeping at least one active webhook.

    Events keep their webhook_id and resolved webhook name. Returns "deleted",
    "not_found", or "last_webhook".
    """
    conn = _connect()
    try:
        conn.execute("BEGIN IMMEDIATE")
        exists = conn.execute(
            "SELECT 1 FROM webhooks WHERE id = ? AND deleted_at IS NULL",
            (webhook_id,),
        ).fetchone()
        if exists is None:
            conn.rollback()
            return "not_found"
        count = conn.execute(
            "SELECT COUNT(*) AS c FROM webhooks WHERE deleted_at IS NULL"
        ).fetchone()["c"]
        if int(count) <= 1:
            conn.rollback()
            return "last_webhook"
        conn.execute(
            "UPDATE webhooks SET deleted_at = ? WHERE id = ? AND deleted_at IS NULL",
            (now_utc(), webhook_id),
        )
        conn.commit()
    except BaseException:
        conn.rollback()
        raise
    finally:
        conn.close()
    return "deleted"


def count_webhooks() -> int:
    with _db() as conn:
        row = conn.execute(
            "SELECT COUNT(*) AS c FROM webhooks WHERE deleted_at IS NULL"
        ).fetchone()
    return int(row["c"])


# --- settings ------------------------------------------------------------


def _default_retention_days() -> int:
    env = os.environ.get("RETENTION_DAYS")
    if env:
        return _clamp_days(env)
    try:
        with open(OPTIONS_PATH, encoding="utf-8") as fh:
            options = json.load(fh)
        return _clamp_days(options.get("retention_days"))
    except Exception:
        return DEFAULT_RETENTION_DAYS


def get_retention_days() -> int:
    try:
        with _db() as conn:
            stored = _get_setting(conn, "retention_days")
        if stored is not None:
            return _clamp_days(stored)
    except sqlite3.Error:
        pass
    return _default_retention_days()


def set_retention_days(days: int) -> int:
    value = _clamp_days(days)
    with _db() as conn:
        _set_setting(conn, "retention_days", str(value))
    return value


# --- events --------------------------------------------------------------


_INSERT_EVENT_SQL = """
    INSERT INTO events
        (received_at, source_ip, content_type, size_bytes,
         body_text, body_json, body_original, summary, subtitle,
         webhook_id)
    VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
"""


def _prepare_event(
    body: bytes, received_at: str | None = None
) -> tuple[str, str, str | None, str, str]:
    received_at = received_at or now_utc()
    text = body.decode("utf-8", errors="replace")
    is_json, parsed = extract.parse_json_text(text)
    if is_json and isinstance(parsed, dict):
        network = _derive_payload_network(parsed)
        if network:
            parsed["network"] = network
    summary, subtitle = extract.build_summary(parsed, text, is_json)
    body_json = (
        json.dumps(parsed, ensure_ascii=False, separators=(",", ":")) if is_json else None
    )
    return received_at, text, body_json, summary, subtitle


def insert_event(
    source_ip: str,
    content_type: str,
    body: bytes,
    webhook_id: int | None = None,
    received_at: str | None = None,
) -> int:
    received_at, text, body_json, summary, subtitle = _prepare_event(
        body, received_at
    )
    with _db() as conn:
        cur = conn.execute(
            _INSERT_EVENT_SQL,
            (
                received_at,
                source_ip or "",
                content_type or "",
                len(body),
                text,
                body_json,
                text,
                summary,
                subtitle,
                webhook_id,
            ),
        )
        return int(cur.lastrowid)


def insert_event_for_token(
    token: str,
    source_ip: str,
    content_type: str,
    body: bytes,
    received_at: str | None = None,
) -> int | None:
    """Atomically validate an active webhook token and insert its event.

    Returns None without storing anything when the token is unknown, rotated,
    or belongs to a deleted webhook.
    """
    if not token:
        return None
    received_at, text, body_json, summary, subtitle = _prepare_event(
        body, received_at
    )
    conn = _connect()
    try:
        conn.execute("BEGIN IMMEDIATE")
        row = conn.execute(
            "SELECT id FROM webhooks WHERE token = ? AND deleted_at IS NULL",
            (token,),
        ).fetchone()
        if row is None:
            conn.rollback()
            return None
        cur = conn.execute(
            _INSERT_EVENT_SQL,
            (
                received_at,
                source_ip or "",
                content_type or "",
                len(body),
                text,
                body_json,
                text,
                summary,
                subtitle,
                int(row["id"]),
            ),
        )
        event_id = int(cur.lastrowid)
        conn.commit()
        return event_id
    except BaseException:
        conn.rollback()
        raise
    finally:
        conn.close()


def _escape_like(value: str) -> str:
    return value.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")


_NETWORK_FILTER_KEYS = {field for field, _ in _NETWORK_FIELD_SOURCES}
_NETWORK_TOKEN_RE = re.compile(
    r'(?<!\S)network:([A-Za-z0-9_]+)(?:=(?:"([^"]*)"|(\S*)))?(?=\s|$)',
    re.IGNORECASE,
)


def _extract_network_filters(q: str) -> tuple[list[tuple[str, str | None]], str]:
    """Pull `network:key=value` tokens out of free-text search."""
    text = q or ""
    filters: list[tuple[str, str | None]] = []
    kept: list[str] = []
    last = 0
    for match in _NETWORK_TOKEN_RE.finditer(text):
        key = match.group(1).lower()
        if key not in _NETWORK_FILTER_KEYS:
            continue
        has_eq = "=" in match.group(0)
        value = match.group(2) if match.group(2) is not None else match.group(3)
        if not has_eq or not value:
            value = None
        filters.append((key, value))
        kept.append(text[last : match.start()])
        last = match.end()
    if not filters:
        return [], text.strip()
    kept.append(text[last:])
    return filters, " ".join("".join(kept).split())


def _network_expr(key: str) -> str:
    return (
        "CASE WHEN json_valid(e.body_json) "
        f"THEN json_extract(e.body_json, '$.network.{key}') END"
    )


def _event_filters(
    q: str = "",
    days: int | None = None,
    hours: int | None = None,
    webhook: str | None = None,
    summary: str | None = None,
    webhook_id: int | None = None,
) -> tuple[str, list[Any]]:
    where: list[str] = []
    params: list[Any] = []

    delta = None
    if hours and hours > 0:
        delta = timedelta(hours=int(hours))
    elif days and days > 0:
        delta = timedelta(days=int(days))
    if delta is not None:
        cutoff = (
            datetime.now(timezone.utc) - delta
        ).isoformat(timespec="milliseconds").replace("+00:00", "Z")
        where.append("e.received_at >= ?")
        params.append(cutoff)

    webhook_name = (webhook or "").strip()
    if webhook_name:
        where.append("lower(coalesce(w.name, '')) = lower(?)")
        params.append(webhook_name)

    if webhook_id is not None:
        if int(webhook_id) == -1:
            where.append("e.webhook_id IS NULL")
        elif int(webhook_id) > 0:
            where.append("e.webhook_id = ?")
            params.append(int(webhook_id))

    title = (summary or "").strip()
    if title:
        where.append("e.summary = ?")
        params.append(title)

    network_filters, query_text = _extract_network_filters((q or "").strip())
    for key, value in network_filters:
        expr = _network_expr(key)
        if value is None:
            where.append(f"({expr} IS NOT NULL AND CAST({expr} AS TEXT) != '')")
        else:
            where.append(
                f"lower(CAST({expr} AS TEXT)) LIKE ? ESCAPE '\\'"
            )
            params.append("%" + _escape_like(value.lower()) + "%")

    query = query_text.lower()
    if query:
        clause = (
            "(lower(e.summary) LIKE ? ESCAPE '\\' "
            "OR lower(coalesce(e.subtitle, '')) LIKE ? ESCAPE '\\')"
        )
        for term in query.split():
            where.append(clause)
            params.extend(["%" + _escape_like(term) + "%"] * 2)

    where_sql = ("WHERE " + " AND ".join(where)) if where else ""
    return where_sql, params


def list_events(
    q: str = "",
    days: int | None = None,
    hours: int | None = None,
    page: int = 1,
    page_size: int = PAGE_SIZE,
    webhook: str | None = None,
    summary: str | None = None,
    webhook_id: int | None = None,
    include_body: bool = False,
) -> dict[str, Any]:
    page = max(1, int(page or 1))
    page_size = max(1, min(100, int(page_size or PAGE_SIZE)))
    where_sql, params = _event_filters(
        q, days, hours, webhook, summary, webhook_id
    )
    from_sql = (
        "FROM events e LEFT JOIN webhooks w ON w.id = e.webhook_id"
    )

    with _db() as conn:
        total = int(
            conn.execute(
                f"SELECT COUNT(*) AS c {from_sql} {where_sql}", params
            ).fetchone()["c"]
        )
        total_pages = max(1, (total + page_size - 1) // page_size)
        page = min(page, total_pages)
        body_select = ", e.body_json" if include_body else ""
        rows = conn.execute(
            f"""
            SELECT e.id, e.received_at, e.source_ip, e.content_type,
                   e.size_bytes, e.summary, e.subtitle, e.webhook_id,
                   w.name AS webhook_name{body_select}
            {from_sql}
            {where_sql}
            ORDER BY e.received_at DESC, e.id DESC
            LIMIT ? OFFSET ?
            """,
            params + [page_size, (page - 1) * page_size],
        ).fetchall()

    items: list[dict[str, Any]] = []
    for row in rows:
        item = dict(row)
        if include_body:
            raw_json = item.pop("body_json", None)
            item["is_json"] = raw_json is not None
            if raw_json is not None:
                try:
                    item["body_json"] = json.loads(raw_json)
                except Exception:
                    item["is_json"] = False
                    item["body_json"] = None
            else:
                item["body_json"] = None
        items.append(item)

    return {
        "items": items,
        "total": total,
        "page": page,
        "page_size": page_size,
        "total_pages": total_pages,
    }


def set_group_resolved(event_id: int, resolved: bool = True) -> dict[str, Any] | None:
    with _db() as conn:
        row = conn.execute(
            "SELECT webhook_id, summary FROM events WHERE id = ?", (event_id,)
        ).fetchone()
        if row is None:
            return None
        webhook_key = int(row["webhook_id"]) if row["webhook_id"] is not None else -1
        summary = str(row["summary"])
        resolved_upto = None
        if resolved:
            latest = conn.execute(
                """
                SELECT MAX(id) AS latest FROM events
                WHERE COALESCE(webhook_id, -1) = ? AND summary = ?
                """,
                (webhook_key, summary),
            ).fetchone()
            resolved_upto = int(latest["latest"])
            conn.execute(
                """
                INSERT INTO group_resolutions
                    (webhook_key, summary, resolved_at, resolved_upto)
                VALUES (?, ?, ?, ?)
                ON CONFLICT(webhook_key, summary) DO UPDATE SET
                    resolved_at = excluded.resolved_at,
                    resolved_upto = excluded.resolved_upto
                """,
                (webhook_key, summary, now_utc(), resolved_upto),
            )
        else:
            conn.execute(
                """
                DELETE FROM group_resolutions
                WHERE webhook_key = ? AND summary = ?
                """,
                (webhook_key, summary),
            )
    return {
        "webhook_id": row["webhook_id"],
        "summary": summary,
        "is_resolved": bool(resolved),
        "resolved_upto": resolved_upto,
    }


_STATUS_TOKEN_RE = re.compile(r"(?<!\S)status:([a-z]+)(?=\s|$)", re.IGNORECASE)
_STATUS_VALUES = {"unresolved", "resolved", "all"}


def _extract_status_filter(
    q: str, fallback: str | None = None
) -> tuple[str, str]:
    text = q or ""
    status_value = (fallback or "unresolved").strip().lower()
    if status_value not in _STATUS_VALUES:
        status_value = "unresolved"
    matched = False
    kept: list[str] = []
    last = 0
    for match in _STATUS_TOKEN_RE.finditer(text):
        value = match.group(1).lower()
        if value not in _STATUS_VALUES:
            continue
        matched = True
        status_value = value
        kept.append(text[last : match.start()])
        last = match.end()
    if not matched:
        return status_value, text.strip()
    kept.append(text[last:])
    return status_value, " ".join("".join(kept).split())


def list_groups(
    q: str = "",
    days: int | None = None,
    hours: int | None = None,
    page: int = 1,
    page_size: int = PAGE_SIZE,
    webhook: str | None = None,
    status: str | None = None,
) -> dict[str, Any]:
    page = max(1, int(page or 1))
    page_size = max(1, min(100, int(page_size or PAGE_SIZE)))
    status_value, query_text = _extract_status_filter(q, status)
    where_sql, params = _event_filters(query_text, days, hours, webhook)
    from_sql = (
        "FROM events e LEFT JOIN webhooks w ON w.id = e.webhook_id"
    )
    group_sql = f"""
        SELECT e.summary AS summary,
               COALESCE(e.webhook_id, -1) AS webhook_key,
               e.webhook_id AS webhook_id,
               MAX(w.name) AS webhook_name,
               COUNT(*) AS event_count,
               MIN(e.received_at) AS first_seen,
               MAX(e.received_at) AS last_seen,
               MAX(e.id) AS latest_event_id
        {from_sql}
        {where_sql}
        GROUP BY COALESCE(e.webhook_id, -1), e.summary
    """
    global_latest_sql = """
        SELECT COALESCE(webhook_id, -1) AS webhook_key,
               summary AS summary,
               MAX(id) AS latest_event_id
        FROM events
        GROUP BY COALESCE(webhook_id, -1), summary
    """
    outer_from = f"""
        FROM ({group_sql}) g
        LEFT JOIN group_resolutions r
          ON r.webhook_key = g.webhook_key AND r.summary = g.summary
        LEFT JOIN ({global_latest_sql}) gl
          ON gl.webhook_key = g.webhook_key AND gl.summary = g.summary
    """
    resolved_expr = (
        "(r.resolved_upto IS NOT NULL "
        "AND COALESCE(gl.latest_event_id, g.latest_event_id) <= r.resolved_upto)"
    )
    if status_value == "resolved":
        status_where = f"WHERE {resolved_expr}"
    elif status_value == "unresolved":
        status_where = f"WHERE NOT ({resolved_expr})"
    else:
        status_where = ""

    with _db() as conn:
        counts_row = conn.execute(
            f"""
            SELECT
                COALESCE(SUM(CASE WHEN {resolved_expr} THEN 1 ELSE 0 END), 0)
                    AS resolved,
                COALESCE(SUM(CASE WHEN NOT ({resolved_expr}) THEN 1 ELSE 0 END), 0)
                    AS unresolved
            {outer_from}
            """,
            params,
        ).fetchone()
        status_counts = {
            "unresolved": int(counts_row["unresolved"]),
            "resolved": int(counts_row["resolved"]),
        }
        total = int(
            conn.execute(
                f"SELECT COUNT(*) AS c {outer_from} {status_where}",
                params,
            ).fetchone()["c"]
        )
        total_pages = max(1, (total + page_size - 1) // page_size)
        page = min(page, total_pages)
        rows = conn.execute(
            f"""
            SELECT g.summary, g.webhook_id, g.webhook_name, g.event_count,
                   g.first_seen, g.last_seen, g.latest_event_id,
                   e.subtitle, e.content_type, e.source_ip,
                   CASE WHEN json_valid(e.body_json) THEN
                        CASE WHEN json_type(e.body_json, '$.network') = 'object'
                             THEN 1 ELSE 0 END
                        ELSE 0 END AS is_network,
                   CASE WHEN json_valid(e.body_json) THEN
                        CASE WHEN json_extract(e.body_json, '$.petkit') IS NOT NULL
                             OR json_extract(e.body_json, '$.event_type') IS NOT NULL
                             OR json_extract(e.body_json, '$.eventType') IS NOT NULL
                             OR json_extract(e.body_json, '$.event_uid') IS NOT NULL
                             OR json_extract(e.body_json, '$.eventUid') IS NOT NULL
                             OR json_extract(e.body_json, '$.catId') IS NOT NULL
                             OR json_extract(e.body_json, '$.wasteDetected') IS NOT NULL
                             OR json_extract(e.body_json, '$.parameters.source') LIKE 'petkit%'
                             OR lower(CAST(json_extract(e.body_json, '$.parameters.device') AS TEXT)) LIKE '%petkit%'
                             OR json_extract(e.body_json, '$.parameters.event_type') IS NOT NULL
                             THEN 1 ELSE 0 END
                        ELSE 0 END AS is_petkit,
                   CASE WHEN {resolved_expr} THEN 1 ELSE 0 END AS is_resolved,
                   CASE WHEN {resolved_expr} THEN r.resolved_at END AS resolved_at
            {outer_from}
            JOIN events e ON e.id = g.latest_event_id
            {status_where}
            ORDER BY g.last_seen DESC, g.latest_event_id DESC
            LIMIT ? OFFSET ?
            """,
            params + [page_size, (page - 1) * page_size],
        ).fetchall()

        now_epoch = time.time()
        bucket_count = 24
        if hours and hours > 0:
            start_epoch = now_epoch - hours * 3600
        elif days and days > 0:
            start_epoch = now_epoch - days * 86400
        else:
            min_row = conn.execute(
                f"SELECT MIN(e.received_at) AS min_at {from_sql} {where_sql}",
                params,
            ).fetchone()
            start_epoch = None
            if min_row is not None and min_row["min_at"]:
                try:
                    start_epoch = (
                        datetime.fromisoformat(
                            str(min_row["min_at"]).replace("Z", "+00:00")
                        ).timestamp()
                    )
                except ValueError:
                    start_epoch = None
            if start_epoch is None:
                start_epoch = now_epoch - 3600
            start_epoch = min(start_epoch, now_epoch - 3600)
        end_epoch = now_epoch
        step = max(1.0, (end_epoch - start_epoch) / bucket_count)
        hist_rows = conn.execute(
            f"""
            SELECT x.webhook_id AS webhook_id, x.summary AS summary,
                   x.bucket AS bucket, COUNT(*) AS c
            FROM (
                SELECT COALESCE(e.webhook_id, -1) AS webhook_id,
                       e.summary AS summary,
                       CASE
                         WHEN ((CAST(strftime('%s', e.received_at) AS INTEGER) - ?) / ?) < 0 THEN 0
                         WHEN ((CAST(strftime('%s', e.received_at) AS INTEGER) - ?) / ?) > 23 THEN 23
                         ELSE CAST((CAST(strftime('%s', e.received_at) AS INTEGER) - ?) / ? AS INTEGER)
                       END AS bucket
                {from_sql}
                {where_sql}
            ) x
            GROUP BY x.webhook_id, x.summary, x.bucket
            """,
            [start_epoch, step, start_epoch, step, start_epoch, step] + params,
        ).fetchall()
        histograms: dict[tuple[int, str], list[int]] = {}
        for row in hist_rows:
            key = (int(row["webhook_id"]), str(row["summary"]))
            buckets = histograms.setdefault(key, [0] * bucket_count)
            bucket = int(row["bucket"])
            if 0 <= bucket < bucket_count:
                buckets[bucket] += int(row["c"])

        items = []
        for row in rows:
            item = dict(row)
            wid = item.get("webhook_id")
            key = (int(wid) if wid is not None else -1, str(item["summary"]))
            item["histogram"] = histograms.get(key, [0] * bucket_count)
            items.append(item)

    return {
        "items": items,
        "total": total,
        "page": page,
        "page_size": page_size,
        "total_pages": total_pages,
        "histogram_start": _epoch_to_iso(start_epoch),
        "histogram_end": _epoch_to_iso(end_epoch),
        "status": status_value,
        "status_counts": status_counts,
    }


def network_values(
    key: str,
    days: int | None = None,
    hours: int | None = None,
    webhook: str | None = None,
) -> list[dict[str, Any]]:
    field = (key or "").strip().lower()
    if field not in _NETWORK_FILTER_KEYS:
        return []
    where_sql, params = _event_filters("", days, hours, webhook)
    from_sql = "FROM events e LEFT JOIN webhooks w ON w.id = e.webhook_id"
    conditions = ["json_valid(e.body_json) = 1"]
    if where_sql:
        conditions.append(where_sql[len("WHERE ") :])
    extra_where = "WHERE " + " AND ".join(conditions)
    value_expr = (
        "CAST(CASE WHEN json_valid(e.body_json) THEN "
        f"json_extract(e.body_json, '$.network.{field}') END AS TEXT)"
    )
    with _db() as conn:
        rows = conn.execute(
            f"""
            SELECT x.value AS value, COUNT(*) AS count
            FROM (
                SELECT {value_expr} AS value
                {from_sql}
                {extra_where}
            ) x
            WHERE x.value IS NOT NULL AND x.value != ''
            GROUP BY x.value
            ORDER BY count DESC, lower(x.value) ASC
            LIMIT 50
            """,
            params,
        ).fetchall()
    return [{"value": str(row["value"]), "count": int(row["count"])} for row in rows]


def get_event(event_id: int) -> dict[str, Any] | None:
    with _db() as conn:
        row = conn.execute(
            """
            SELECT e.*, w.name AS webhook_name
            FROM events e
            LEFT JOIN webhooks w ON w.id = e.webhook_id
            WHERE e.id = ?
            """,
            (event_id,),
        ).fetchone()
    if row is None:
        return None
    item = dict(row)
    raw_json = item.pop("body_json", None)
    item["is_json"] = raw_json is not None
    if raw_json is not None:
        try:
            item["body_json"] = json.loads(raw_json)
        except Exception:
            item["is_json"] = False
            item["body_json"] = None
    else:
        item["body_json"] = None
    return item


_NETWORK_DISPLAY_LABELS = [
    ("action", "Action"),
    ("direction", "Direction"),
    ("protocol", "Protocol"),
    ("source", "Source"),
    ("source_ip", "Source IP"),
    ("source_port", "Source port"),
    ("source_mac", "Source MAC"),
    ("source_zone", "Source zone"),
    ("destination", "Destination"),
    ("destination_ip", "Destination IP"),
    ("destination_port", "Destination port"),
    ("destination_domain", "Destination domain"),
    ("destination_zone", "Destination zone"),
    ("policy", "Policy"),
    ("policy_type", "Policy type"),
    ("category", "Category"),
    ("application", "Application"),
    ("risk", "Risk"),
    ("time", "Time"),
]


def _network_labels_for_current(raw_json: str | None) -> list[tuple[str, str]]:
    """Return the current event's network keys/labels in extractNetworkFields order."""
    if not raw_json:
        return []
    try:
        parsed = json.loads(raw_json)
    except Exception:
        return []
    if not isinstance(parsed, dict):
        return []
    network = parsed.get("network")
    if not isinstance(network, dict):
        return []
    labels: list[tuple[str, str]] = []
    seen: set[str] = set()
    for key, label in _NETWORK_DISPLAY_LABELS:
        value = network.get(key)
        if value is None or value == "":
            continue
        seen.add(key)
        labels.append((key, label))
    for key in network:
        if key in seen:
            continue
        value = network.get(key)
        if value is None or value == "":
            continue
        labels.append((key, key))
    return labels


def _js_value_string(value: Any, value_type: str | None = None) -> str:
    if value_type == "true":
        return "true"
    if value_type == "false":
        return "false"
    if value_type in ("object", "array"):
        if isinstance(value, (dict, list)):
            return json.dumps(value, ensure_ascii=False, separators=(",", ":"))
        try:
            return json.dumps(json.loads(str(value)), ensure_ascii=False, separators=(",", ":"))
        except Exception:
            return str(value)
    if isinstance(value, bool):
        return "true" if value else "false"
    if isinstance(value, float) and value.is_integer():
        return str(int(value))
    if isinstance(value, (dict, list)):
        return json.dumps(value, ensure_ascii=False, separators=(",", ":"))
    return str(value)


def _group_histogram(times_ms: list[float]) -> dict[str, Any]:
    now_ms = int(round(time.time() * 1000))
    bucket_count = 24
    if times_ms:
        min_t = min(times_ms)
        max_t = max(times_ms)
    else:
        min_t = now_ms - 3600 * 1000
        max_t = now_ms
    end = max(now_ms, max_t)
    start = min(min_t, end - 3600 * 1000)
    span = max(1, end - start)
    step = span / bucket_count
    counts = [0] * bucket_count
    for t in times_ms:
        if t < start or t > end + 1:
            continue
        index = int((t - start) // step)
        if index >= bucket_count:
            index = bucket_count - 1
        if index < 0:
            index = 0
        counts[index] += 1
    return {
        "start": start,
        "end": end,
        "buckets": [
            {
                "start": start + index * step,
                "end": start + (index + 1) * step,
                "count": counts[index],
            }
            for index in range(bucket_count)
        ],
    }


def get_event_group(event_id: int) -> dict[str, Any] | None:
    """Aggregate group history for an event without returning event payloads."""
    with _db() as conn:
        row = conn.execute(
            "SELECT id, received_at, webhook_id, summary, body_json "
            "FROM events WHERE id = ?",
            (event_id,),
        ).fetchone()
        if row is None:
            return None
        webhook_id = row["webhook_id"]
        webhook_key = int(webhook_id) if webhook_id is not None else -1
        summary = str(row["summary"])
        received_at = str(row["received_at"])

        aggregate = conn.execute(
            """
            SELECT COUNT(*) AS total,
                   MIN(received_at) AS first_seen,
                   MAX(received_at) AS last_seen
            FROM events
            WHERE COALESCE(webhook_id, -1) = ? AND summary = ?
            """,
            (webhook_key, summary),
        ).fetchone()
        total = int(aggregate["total"])
        first_seen = aggregate["first_seen"]
        last_seen = aggregate["last_seen"]

        newer = conn.execute(
            """
            SELECT id FROM events
            WHERE COALESCE(webhook_id, -1) = ? AND summary = ?
              AND (received_at > ? OR (received_at = ? AND id > ?))
            ORDER BY received_at ASC, id ASC
            LIMIT 1
            """,
            (webhook_key, summary, received_at, received_at, event_id),
        ).fetchone()
        older = conn.execute(
            """
            SELECT id FROM events
            WHERE COALESCE(webhook_id, -1) = ? AND summary = ?
              AND (received_at < ? OR (received_at = ? AND id < ?))
            ORDER BY received_at DESC, id DESC
            LIMIT 1
            """,
            (webhook_key, summary, received_at, received_at, event_id),
        ).fetchone()

        time_rows = conn.execute(
            """
            SELECT received_at FROM events
            WHERE COALESCE(webhook_id, -1) = ? AND summary = ?
            """,
            (webhook_key, summary),
        ).fetchall()

        distribution: list[dict[str, Any]] = []
        labels = _network_labels_for_current(row["body_json"])
        if total > 1 and labels:
            wanted = {key for key, _ in labels}
            value_rows = conn.execute(
                """
                SELECT je.key AS key, je.type AS value_type,
                       je.value AS value, COUNT(*) AS count
                FROM (
                    SELECT body_json AS bj FROM events
                    WHERE COALESCE(webhook_id, -1) = ? AND summary = ?
                      AND body_json IS NOT NULL AND json_valid(body_json)
                      AND json_type(body_json, '$.network') = 'object'
                ) e, json_each(e.bj, '$.network') je
                GROUP BY je.key, je.type, je.value
                """,
                (webhook_key, summary),
            ).fetchall()
            counts_by_key: dict[str, dict[str, int]] = {key: {} for key in wanted}
            for item in value_rows:
                key = str(item["key"])
                if key not in counts_by_key:
                    continue
                value_type = str(item["value_type"])
                if value_type == "null":
                    continue
                value = _js_value_string(item["value"], value_type)
                if value == "":
                    continue
                counts = counts_by_key[key]
                counts[value] = counts.get(value, 0) + int(item["count"])
            for key, label in labels:
                counts = counts_by_key.get(key, {})
                total_values = sum(counts.values())
                if total_values <= 0:
                    continue
                values = [
                    {"value": value, "count": count}
                    for value, count in sorted(
                        counts.items(), key=lambda item: (-item[1], item[0])
                    )
                ]
                distribution.append(
                    {"key": label, "total": total_values, "values": values}
                )

    times_ms: list[float] = []
    for item in time_rows:
        try:
            parsed_time = datetime.fromisoformat(
                str(item["received_at"]).replace("Z", "+00:00")
            )
            epoch_ms = round(parsed_time.timestamp() * 1000)
            times_ms.append(epoch_ms)
        except (TypeError, ValueError):
            continue

    return {
        "webhook_id": webhook_id,
        "summary": summary,
        "total": total,
        "first_seen": first_seen,
        "last_seen": last_seen,
        "older_event_id": int(older["id"]) if older is not None else None,
        "newer_event_id": int(newer["id"]) if newer is not None else None,
        "histogram": _group_histogram(times_ms),
        "distribution": distribution,
    }


def _prune_orphaned_group_resolutions(conn: sqlite3.Connection) -> int:
    cur = conn.execute(
        """
        DELETE FROM group_resolutions
        WHERE NOT EXISTS (
            SELECT 1 FROM events e
            WHERE COALESCE(e.webhook_id, -1) = group_resolutions.webhook_key
              AND e.summary = group_resolutions.summary
        )
        """
    )
    return int(cur.rowcount or 0)


def delete_events_older_than(days: float) -> int:
    cutoff = _epoch_to_iso(
        (datetime.now(timezone.utc) - timedelta(days=days)).timestamp()
    )
    with _db() as conn:
        cur = conn.execute("DELETE FROM events WHERE received_at < ?", (cutoff,))
        deleted = int(cur.rowcount or 0)
        _prune_orphaned_group_resolutions(conn)
        return deleted


def delete_events_between(start_epoch: float, end_epoch: float) -> int:
    start = _epoch_to_iso(start_epoch)
    end = _epoch_to_iso(end_epoch)
    with _db() as conn:
        cur = conn.execute(
            "DELETE FROM events WHERE received_at >= ? AND received_at <= ?",
            (start, end),
        )
        deleted = int(cur.rowcount or 0)
        _prune_orphaned_group_resolutions(conn)
        return deleted


def cleanup_expired() -> int:
    days = get_retention_days()
    cutoff = (
        datetime.now(timezone.utc) - timedelta(days=days)
    ).isoformat(timespec="milliseconds").replace("+00:00", "Z")
    with _db() as conn:
        cur = conn.execute("DELETE FROM events WHERE received_at < ?", (cutoff,))
        deleted = int(cur.rowcount or 0)
        _prune_orphaned_group_resolutions(conn)
    return deleted


def get_stats() -> dict[str, Any]:
    with _db() as conn:
        row = conn.execute(
            "SELECT COUNT(*) AS c, MIN(received_at) AS oldest, MAX(received_at) AS newest FROM events"
        ).fetchone()
    db_bytes = 0
    for suffix in ("", "-wal", "-shm"):
        try:
            db_bytes += os.path.getsize(DB_PATH + suffix)
        except OSError:
            pass
    return {
        "events": int(row["c"]),
        "db_bytes": db_bytes,
        "oldest": row["oldest"],
        "newest": row["newest"],
    }
