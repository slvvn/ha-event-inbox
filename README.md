# Event Monitor for Home Assistant

Generic, local webhook event monitor that lives in the Home Assistant sidebar.
POST any payload (JSON or plain text) to a secret local URL and search/inspect
the history in a fast, Sentry-like UI.

- **Intake:** `POST http://<HA-host>:8099/hook/<token>` — any content type up
  to 64 KB, no schema required
- **Multiple webhooks:** create separate named URLs/tokens in Settings (e.g.
  UniFi alarms, backups, scripts); each event records which webhook received it
- **UI:** HA ingress panel **Event Monitor** (authenticated by Home Assistant,
  UI port 8098 is not exposed on the LAN)
- **Storage:** SQLite at `/data/events.db`, 90-day retention by default
- **Stack:** SolidJS + Vite frontend, FastAPI + Uvicorn backend

## Install

1. Home Assistant → **Settings → Apps → App store → ⋮ → Repositories**
2. Add `https://github.com/slvvn/ha-event-inbox`
3. Install **Event Monitor** and start it
4. Open **Event Monitor** in the sidebar, go to **Settings**, and copy a
   webhook URL

## Use with UniFi Alarm Manager

In the UniFi console create an Alarm Manager alarm and add a **Webhook**
action with the Event Monitor URL (`http://<HA-host>:8099/hook/<token>`, POST).
Existing Home Assistant alarm notifications can stay as a second action.

The demo payloads work out of the box; UniFi alarms get a "Name — Device"
summary and best-effort device/policy/traffic fields in the event detail.

## App options

| Option | Default | Description |
|---|---|---|
| `retention_days` | `90` | Days to keep events (7–3650), editable in Settings |
| `webhook_host` | `""` | Host/IP shown in the webhook URL (empty = use current browser hostname) |

## MCP server

Event Monitor exposes a **Streamable HTTP MCP server** on port `8100` with a
secret token in the URL:

```
http://<HA-host>:8100/mcp/<mcp-token>
```

Copy the endpoint from **Settings → MCP server** and add it as a remote MCP
server in your client. Rotating the token invalidates the old URL immediately.
Bearer auth (`Authorization: Bearer <mcp-token>` on `/mcp`) is also accepted.

Tools: `list_events`, `get_event`, `list_webhooks`, `create_webhook`,
`rotate_webhook`, `delete_webhook`, `get_stats`.

## API

- `GET /api/events?q=&range=&webhook=&summary=&page=` — paged event list (UI port, ingress only)
- `GET /api/groups?q=&range=&webhook=&page=` — events grouped by webhook + title
- `GET /api/events/{id}` — event detail
- `GET/POST /api/settings`, `POST /api/mcp/rotate-token`
- `GET/POST /api/webhooks`, `POST /api/webhooks/{id}/rotate`,
  `DELETE /api/webhooks/{id}`
- `POST /hook/<token>` — generic intake on port 8099
- `GET /healthz`
