"""SQLite storage, settings and token management for Even Monitor."""

from __future__ import annotations

import json
import os
import secrets
import sqlite3
from contextlib import contextmanager
from datetime import datetime, timedelta, timezone
from typing import Any, Iterator

from . import extract

DATA_DIR = os.environ.get("DATA_DIR", "/data")
DB_PATH = os.path.join(DATA_DIR, "events.db")
TOKEN_PATH = os.path.join(DATA_DIR, "webhook_token")
OPTIONS_PATH = os.path.join(DATA_DIR, "options.json")

DEFAULT_RETENTION_DAYS = 90
MIN_RETENTION_DAYS = 7
MAX_RETENTION_DAYS = 3650
PAGE_SIZE = 50


def now_utc() -> str:
    return (
        datetime.now(timezone.utc)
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
                summary TEXT NOT NULL,
                subtitle TEXT,
                group_key TEXT
            );
            CREATE INDEX IF NOT EXISTS idx_events_received_at
                ON events(received_at DESC);
            CREATE INDEX IF NOT EXISTS idx_events_group_key
                ON events(group_key);
            CREATE TABLE IF NOT EXISTS settings (
                key TEXT PRIMARY KEY,
                value TEXT NOT NULL
            );
            """
        )
        conn.commit()
    finally:
        conn.close()
    ensure_token()


# --- token ---------------------------------------------------------------


def new_token() -> str:
    return secrets.token_urlsafe(32)


def _write_token(token: str) -> None:
    ensure_data_dir()
    tmp = TOKEN_PATH + ".tmp"
    fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(fd, "w", encoding="utf-8") as fh:
        fh.write(token)
    os.replace(tmp, TOKEN_PATH)
    try:
        os.chmod(TOKEN_PATH, 0o600)
    except OSError:
        pass


def ensure_token() -> str:
    token = read_token()
    if len(token) < 32:
        token = new_token()
        _write_token(token)
    return token


def read_token() -> str:
    try:
        with open(TOKEN_PATH, encoding="utf-8") as fh:
            return fh.read().strip()
    except OSError:
        return ""


def rotate_token() -> str:
    token = new_token()
    _write_token(token)
    return token


# --- settings ------------------------------------------------------------


def _get_setting(conn: sqlite3.Connection, key: str) -> str | None:
    row = conn.execute("SELECT value FROM settings WHERE key = ?", (key,)).fetchone()
    return str(row["value"]) if row is not None else None


def _set_setting(conn: sqlite3.Connection, key: str, value: str) -> None:
    conn.execute(
        "INSERT INTO settings(key, value) VALUES (?, ?) "
        "ON CONFLICT(key) DO UPDATE SET value = excluded.value",
        (key, value),
    )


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


def insert_event(
    source_ip: str,
    content_type: str,
    body: bytes,
    received_at: str | None = None,
) -> int:
    received_at = received_at or now_utc()
    text = body.decode("utf-8", errors="replace")
    is_json, parsed = extract.parse_json_text(text)
    summary, subtitle = extract.build_summary(parsed, text, is_json)
    body_json = (
        json.dumps(parsed, ensure_ascii=False, separators=(",", ":")) if is_json else None
    )
    with _db() as conn:
        cur = conn.execute(
            """
            INSERT INTO events
                (received_at, source_ip, content_type, size_bytes,
                 body_text, body_json, summary, subtitle)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                received_at,
                source_ip or "",
                content_type or "",
                len(body),
                text,
                body_json,
                summary,
                subtitle,
            ),
        )
        return int(cur.lastrowid)


def _escape_like(value: str) -> str:
    return value.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")


def list_events(
    q: str = "",
    days: int | None = None,
    page: int = 1,
    page_size: int = PAGE_SIZE,
) -> dict[str, Any]:
    page = max(1, int(page or 1))
    page_size = max(1, min(100, int(page_size or PAGE_SIZE)))
    where: list[str] = []
    params: list[Any] = []

    if days and days > 0:
        cutoff = (
            datetime.now(timezone.utc) - timedelta(days=int(days))
        ).isoformat(timespec="milliseconds").replace("+00:00", "Z")
        where.append("received_at >= ?")
        params.append(cutoff)

    query = (q or "").strip().lower()
    if query:
        pattern = "%" + _escape_like(query) + "%"
        clause = (
            "(lower(summary) LIKE ? ESCAPE '\\' "
            "OR lower(coalesce(subtitle, '')) LIKE ? ESCAPE '\\' "
            "OR lower(body_text) LIKE ? ESCAPE '\\' "
            "OR lower(coalesce(source_ip, '')) LIKE ? ESCAPE '\\' "
            "OR lower(coalesce(content_type, '')) LIKE ? ESCAPE '\\')"
        )
        where.append(clause)
        params.extend([pattern] * 5)

    where_sql = ("WHERE " + " AND ".join(where)) if where else ""

    with _db() as conn:
        total = int(
            conn.execute(
                f"SELECT COUNT(*) AS c FROM events {where_sql}", params
            ).fetchone()["c"]
        )
        total_pages = max(1, (total + page_size - 1) // page_size)
        page = min(page, total_pages)
        rows = conn.execute(
            f"""
            SELECT id, received_at, source_ip, content_type, size_bytes,
                   summary, subtitle
            FROM events
            {where_sql}
            ORDER BY received_at DESC, id DESC
            LIMIT ? OFFSET ?
            """,
            params + [page_size, (page - 1) * page_size],
        ).fetchall()

    return {
        "items": [dict(row) for row in rows],
        "total": total,
        "page": page,
        "page_size": page_size,
        "total_pages": total_pages,
    }


def get_event(event_id: int) -> dict[str, Any] | None:
    with _db() as conn:
        row = conn.execute("SELECT * FROM events WHERE id = ?", (event_id,)).fetchone()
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


def cleanup_expired() -> int:
    days = get_retention_days()
    cutoff = (
        datetime.now(timezone.utc) - timedelta(days=days)
    ).isoformat(timespec="milliseconds").replace("+00:00", "Z")
    with _db() as conn:
        cur = conn.execute("DELETE FROM events WHERE received_at < ?", (cutoff,))
        deleted = int(cur.rowcount or 0)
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
