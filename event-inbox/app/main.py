"""Event Monitor server: HA-ingress UI/API on :8098 and generic intake on :8099."""

from __future__ import annotations

import asyncio
import contextlib
import html as html_lib
import logging
import os
import signal
from typing import Any

import uvicorn
from fastapi import FastAPI, HTTPException, Request
from fastapi.responses import HTMLResponse, JSONResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, Field

from . import db, extract
from .mcp_server import MCP_PORT, get_mcp_app
from .version import APP_VERSION

BASE_DIR = os.path.dirname(os.path.abspath(__file__))
STATIC_DIR = os.path.join(BASE_DIR, "static")
INDEX_FILE = os.path.join(STATIC_DIR, "index.html")

MAX_BODY_BYTES = 64 * 1024
UI_PORT = int(os.environ.get("UI_PORT", "8098"))
HOOK_PORT = int(os.environ.get("HOOK_PORT", "8099"))
WEBHOOK_HOST = os.environ.get("WEBHOOK_HOST", "").strip()

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s %(levelname)s %(name)s: %(message)s",
)
log = logging.getLogger("event_inbox")

# --- UI + internal API (ingress only) -------------------------------------

ui_app = FastAPI(title="Event Monitor", docs_url=None, redoc_url=None, openapi_url=None)
hook_app = FastAPI(title="Event Monitor Intake", docs_url=None, redoc_url=None, openapi_url=None)

assets_dir = os.path.join(STATIC_DIR, "assets")
if os.path.isdir(assets_dir):
    ui_app.mount("/assets", StaticFiles(directory=assets_dir), name="assets")


def _render_index(request: Request) -> HTMLResponse:
    try:
        with open(INDEX_FILE, encoding="utf-8") as fh:
            html = fh.read()
    except OSError:
        return HTMLResponse("Event Monitor UI is not built.", status_code=503)

    ingress = (request.headers.get("x-ingress-path") or "").strip().rstrip("/")
    base = f"{ingress}/" if ingress.startswith("/") else "/"
    base_attr = html_lib.escape(base, quote=True)
    # Relative Vite assets and relative API fetches resolve against the ingress base.
    html = html.replace("<head>", f'<head>\n<base href="{base_attr}">', 1)
    return HTMLResponse(html, headers={"Cache-Control": "no-store"})


@ui_app.get("/", response_class=HTMLResponse)
def ui_index(request: Request) -> HTMLResponse:
    return _render_index(request)


@ui_app.get("/healthz")
def healthz() -> dict[str, Any]:
    return {"ok": True}


class SettingsIn(BaseModel):
    retention_days: int = Field(ge=7, le=3650)


def _parse_range(value: str | None) -> tuple[int | None, int | None]:
    days: int | None = None
    hours: int | None = None
    if value:
        clean = value.strip().lower()
        if clean in ("1h", "hour", "1hour"):
            hours = 1
        elif clean.isdigit():
            days = int(clean)
    return days, hours


def _network_filters_param(raw: str | None) -> list[tuple[str, str | None]]:
    try:
        return db.parse_network_filters(raw)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


@ui_app.get("/api/events")
def api_events(
    q: str = "",
    range: str | None = None,
    webhook: str | None = None,
    webhook_id: int | None = None,
    summary: str | None = None,
    network_filters: str | None = None,
    page: int = 1,
    page_size: int = 50,
    include_body: bool = False,
) -> dict[str, Any]:
    days, hours = _parse_range(range)
    filters = _network_filters_param(network_filters)
    return db.list_events(
        q=q,
        days=days,
        hours=hours,
        webhook=webhook,
        summary=summary,
        webhook_id=webhook_id,
        network_filters=filters,
        page=max(1, page),
        page_size=max(1, min(100, page_size)),
        include_body=include_body,
    )


@ui_app.get("/api/groups")
def api_groups(
    q: str = "",
    range: str | None = None,
    webhook: str | None = None,
    status: str | None = None,
    network_filters: str | None = None,
    page: int = 1,
    page_size: int = 50,
) -> dict[str, Any]:
    status_value = (status or "unresolved").strip().lower()
    if status_value not in ("unresolved", "resolved", "all"):
        raise HTTPException(
            status_code=400, detail="status must be unresolved, resolved or all"
        )
    days, hours = _parse_range(range)
    filters = _network_filters_param(network_filters)
    return db.list_groups(
        q=q,
        days=days,
        hours=hours,
        webhook=webhook,
        status=status_value,
        network_filters=filters,
        page=max(1, page),
        page_size=max(1, min(100, page_size)),
    )


@ui_app.get("/api/network/fields")
def api_network_fields() -> dict[str, Any]:
    return {"fields": extract.network_field_metadata()}


@ui_app.get("/api/network/values")
def api_network_values(
    key: str = "",
    range: str | None = None,
    webhook: str | None = None,
) -> dict[str, Any]:
    days, hours = _parse_range(range)
    return {
        "key": key.strip().lower(),
        "values": db.network_values(key, days=days, hours=hours, webhook=webhook),
    }


@ui_app.post("/api/events/{event_id}/resolve")
def api_resolve_event_group(event_id: int) -> dict[str, Any]:
    result = db.set_group_resolved(event_id, True)
    if result is None:
        raise HTTPException(status_code=404, detail="Event not found")
    return {"ok": True, **result}


@ui_app.delete("/api/events/{event_id}/resolve")
def api_unresolve_event_group(event_id: int) -> dict[str, Any]:
    result = db.set_group_resolved(event_id, False)
    if result is None:
        raise HTTPException(status_code=404, detail="Event not found")
    return {"ok": True, **result}


@ui_app.post("/api/events/prune/{older_than_days}")
def api_prune_events(older_than_days: float) -> dict[str, Any]:
    if older_than_days < 0 or older_than_days > 36500:
        raise HTTPException(
            status_code=400,
            detail="older_than_days must be between 0 and 36500",
        )
    deleted = db.delete_events_older_than(older_than_days)
    return {
        "ok": True,
        "deleted": deleted,
        "older_than_days": older_than_days,
    }


@ui_app.post("/api/events/prune-range/{start_epoch}/{end_epoch}")
def api_prune_range(start_epoch: float, end_epoch: float) -> dict[str, Any]:
    if end_epoch <= start_epoch:
        raise HTTPException(
            status_code=400,
            detail="end_epoch must be greater than start_epoch",
        )
    deleted = db.delete_events_between(start_epoch, end_epoch)
    return {
        "ok": True,
        "deleted": deleted,
        "start": db._epoch_to_iso(start_epoch),
        "end": db._epoch_to_iso(end_epoch),
    }


@ui_app.get("/api/events/{event_id}")
def api_event(event_id: int) -> dict[str, Any]:
    event = db.get_event(event_id)
    if event is None:
        raise HTTPException(status_code=404, detail="Event not found")
    return event


@ui_app.get("/api/events/{event_id}/group")
def api_event_group(event_id: int) -> dict[str, Any]:
    group = db.get_event_group(event_id)
    if group is None:
        raise HTTPException(status_code=404, detail="Event not found")
    return group


@ui_app.get("/api/settings")
def api_settings() -> dict[str, Any]:
    return {
        "retention_days": db.get_retention_days(),
        "webhooks": db.list_webhooks(),
        "webhook_host": WEBHOOK_HOST,
        "webhook_port": HOOK_PORT,
        "mcp_port": MCP_PORT,
        "mcp_token": db.read_mcp_token(),
        "version": APP_VERSION,
        "stats": db.get_stats(),
    }


@ui_app.post("/api/settings")
def api_save_settings(payload: SettingsIn) -> dict[str, Any]:
    value = db.set_retention_days(payload.retention_days)
    try:
        db.cleanup_expired()
    except Exception:
        log.exception("retention cleanup after settings save failed")
    return {"ok": True, "retention_days": value}


class WebhookIn(BaseModel):
    name: str = Field(min_length=1, max_length=80)


@ui_app.get("/api/webhooks")
def api_webhooks() -> dict[str, Any]:
    return {"webhooks": db.list_webhooks()}


@ui_app.post("/api/webhooks")
def api_create_webhook(payload: WebhookIn) -> dict[str, Any]:
    name = payload.name.strip()
    if not name:
        raise HTTPException(status_code=400, detail="Webhook name is required")
    return {"ok": True, "webhook": db.create_webhook(name)}


@ui_app.post("/api/webhooks/{webhook_id}/rotate")
def api_rotate_webhook(webhook_id: int) -> dict[str, Any]:
    webhook = db.rotate_webhook_token(webhook_id)
    if webhook is None:
        raise HTTPException(status_code=404, detail="Webhook not found")
    return {"ok": True, "webhook": webhook}


@ui_app.delete("/api/webhooks/{webhook_id}")
def api_delete_webhook(webhook_id: int) -> dict[str, Any]:
    status = db.delete_webhook(webhook_id)
    if status == "not_found":
        raise HTTPException(status_code=404, detail="Webhook not found")
    if status == "last_webhook":
        raise HTTPException(status_code=400, detail="Keep at least one webhook")
    return {"ok": True}


@ui_app.post("/api/mcp/rotate-token")
def api_rotate_mcp_token() -> dict[str, Any]:
    return {"ok": True, "token": db.rotate_mcp_token()}


@ui_app.get("/{full_path:path}", response_class=HTMLResponse)
def ui_spa_fallback(full_path: str, request: Request) -> HTMLResponse:
    """Serve the SolidJS app for client-side routes (/events/1, /settings, ...)."""
    if full_path.startswith("api/") or full_path.startswith("assets/"):
        raise HTTPException(status_code=404, detail="Not found")
    return _render_index(request)


# --- generic webhook intake (:8099) ---------------------------------------


async def _read_limited(request: Request, limit: int) -> bytes | None:
    chunks: list[bytes] = []
    total = 0
    async for chunk in request.stream():
        total += len(chunk)
        if total > limit:
            return None
        chunks.append(chunk)
    return b"".join(chunks)


def _trust_forwarded_for() -> bool:
    return os.environ.get("TRUST_FORWARDED_FOR", "").strip().lower() in {
        "1",
        "true",
        "yes",
    }


def _source_ip(request: Request) -> str:
    if _trust_forwarded_for():
        forwarded = request.headers.get("x-forwarded-for")
        if forwarded:
            first = forwarded.split(",", 1)[0].strip()
            if first:
                return first
    return request.client.host if request.client else ""


@hook_app.get("/healthz")
def hook_healthz() -> dict[str, Any]:
    return {"ok": True}


@hook_app.post("/hook/{token}")
async def hook_intake(token: str, request: Request) -> JSONResponse:
    webhook = db.get_webhook_by_token(token)
    if webhook is None:
        return JSONResponse({"ok": False, "error": "not found"}, status_code=404)

    body = await _read_limited(request, MAX_BODY_BYTES)
    if body is None:
        return JSONResponse(
            {"ok": False, "error": "payload too large (max 64 KB)"},
            status_code=413,
        )
    if not body:
        return JSONResponse({"ok": False, "error": "empty body"}, status_code=400)

    content_type = request.headers.get("content-type") or "application/octet-stream"
    source_ip = _source_ip(request)

    try:
        event_id = await asyncio.to_thread(
            db.insert_event_for_token,
            token,
            source_ip,
            content_type,
            body,
        )
    except Exception:
        log.exception("failed to store event")
        return JSONResponse({"ok": False, "error": "storage error"}, status_code=500)

    if event_id is None:
        return JSONResponse({"ok": False, "error": "not found"}, status_code=404)

    log.info(
        "event %s received via %s from %s (%s, %d bytes)",
        event_id,
        webhook["name"],
        source_ip or "?",
        content_type,
        len(body),
    )
    return JSONResponse({"ok": True, "event_id": event_id}, status_code=202)


# --- lifecycle -------------------------------------------------------------


async def _retention_worker() -> None:
    while True:
        await asyncio.sleep(3600)
        try:
            deleted = await asyncio.to_thread(db.cleanup_expired)
            if deleted:
                log.info("retention cleanup removed %d event(s)", deleted)
        except Exception:
            log.exception("retention cleanup failed")


@contextlib.contextmanager
def _no_signals(_server: uvicorn.Server):
    yield


def _use_own_signals(server: uvicorn.Server) -> None:
    """Stop uvicorn from replacing our signal handlers (two servers, one loop)."""
    server.install_signal_handlers = lambda: None  # type: ignore[method-assign]
    server.capture_signals = lambda: _no_signals(server)  # type: ignore[method-assign]


async def _serve() -> None:
    db.init_db()
    try:
        deleted = await asyncio.to_thread(db.cleanup_expired)
        if deleted:
            log.info("startup retention cleanup removed %d event(s)", deleted)
    except Exception:
        log.exception("startup retention cleanup failed")

    ui_server = uvicorn.Server(
        uvicorn.Config(
            ui_app,
            host="0.0.0.0",
            port=UI_PORT,
            log_level="info",
            access_log=False,
            proxy_headers=True,
            forwarded_allow_ips="*",
        )
    )
    hook_server = uvicorn.Server(
        uvicorn.Config(
            hook_app,
            host="0.0.0.0",
            port=HOOK_PORT,
            log_level="info",
            access_log=False,
        )
    )
    mcp_server = uvicorn.Server(
        uvicorn.Config(
            get_mcp_app(),
            host="0.0.0.0",
            port=MCP_PORT,
            log_level="info",
            access_log=False,
        )
    )
    _use_own_signals(ui_server)
    _use_own_signals(hook_server)
    _use_own_signals(mcp_server)

    loop = asyncio.get_running_loop()

    def request_stop() -> None:
        ui_server.should_exit = True
        hook_server.should_exit = True
        mcp_server.should_exit = True

    for sig in (signal.SIGTERM, signal.SIGINT):
        try:
            loop.add_signal_handler(sig, request_stop)
        except NotImplementedError:
            pass

    tasks = [
        asyncio.create_task(ui_server.serve()),
        asyncio.create_task(hook_server.serve()),
        asyncio.create_task(mcp_server.serve()),
        asyncio.create_task(_retention_worker()),
    ]

    await asyncio.gather(tasks[0], tasks[1], tasks[2])
    for task in tasks[3:]:
        task.cancel()
    await asyncio.gather(*tasks[3:], return_exceptions=True)
    log.info("Event Monitor stopped")


def main() -> None:
    asyncio.run(_serve())


if __name__ == "__main__":
    main()
