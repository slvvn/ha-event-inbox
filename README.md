# Event Monitor for Home Assistant

Generic, local webhook event monitor that lives in the Home Assistant sidebar.
POST any payload (JSON or plain text) to a secret local URL and search/inspect
the history in a fast, Sentry-like UI.

- **Intake:** `POST http://<HA-host>:8099/hook/<token>` — any content type up
  to 64 KB, no schema required
- **Multiple webhooks:** create separate named URLs/tokens in Settings (e.g.
  UniFi alarms, backups, scripts); each event records which webhook received it
- **Grouping & resolution:** repeated events are grouped by webhook and summary;
  the list defaults to unresolved groups, and groups can be resolved or
  unresolved. A newer event in a resolved group reopens it automatically.
- **Search & filters:** filter by status, webhook, time range, and structured
  network fields; free text matches group summary and subtitle only. The search
  bar uses filter tags with autocomplete for webhook names, network keys, and
  observed network values.
- **Structured payloads:** UniFi-style network payloads get a `"Name — Policy"`
  summary (device/destination in the subtitle) plus network detail and network
  distribution cards. PetKit T4 local add-on events are recognized and shown
  with a dedicated PetKit detail card. Other JSON and plain-text payloads are
  preserved and displayed as-is.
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

On first start the app creates a starter webhook named `Default` so a working
URL is available immediately.

## Use with UniFi Alarm Manager

In the UniFi console create an Alarm Manager alarm and add a **Webhook**
action with the Event Monitor URL (`http://<HA-host>:8099/hook/<token>`, POST).
Existing Home Assistant alarm notifications can stay as a second action.

UniFi alarms get a `"Name — Policy"` summary; the device/destination appears in
the subtitle and best-effort policy/traffic fields in the event detail.

## Search syntax

The UI search bar accepts typed filter tokens and converts them to tags in the
browser; the backend and MCP never parse token syntax from `q`.

UI filter tokens (converted client-side into structured API parameters):

- `status:unresolved`, `status:resolved`, `status:all` — group status filter
  (default `unresolved`)
- `network:<key>` — events where the network field is present and non-empty
- `network:<key>=<value>` or `network:<key>="<quoted value>"` — case-insensitive
  substring match on the network field value
- Free text — case-insensitive AND terms matched against summary and subtitle
  only (not payload body, source IP, content type, or webhook name)

API and MCP:

- `q` is free text only (same summary/subtitle matching as above)
- `network_filters` on `GET /api/events` and `GET /api/groups` is a JSON array
  of objects: `[{"key": "action", "value": "blocked"}]` for substring matching
  or `[{"key": "action", "value": null}]` for existence. Unknown keys, invalid
  JSON, or invalid shapes return HTTP 400.
- MCP `list_events` takes `network_filters` as a list of strings: `"action"`
  (existence) or `"action=blocked"` (split on the first `=`; values may contain
  `=`). Invalid keys/items raise an error.
- `status` on `GET /api/groups` is `unresolved|resolved|all` (default
  `unresolved`).

Supported network keys: `action`, `direction`, `protocol`, `source`,
`source_ip`, `source_port`, `source_mac`, `source_zone`, `destination`,
`destination_ip`, `destination_port`, `destination_domain`,
`destination_zone`, `policy`, `policy_type`, `category`, `application`,
`risk`, `time`.

Time ranges: `all`, `1h` (also `hour`/`1hour`), `1`, `7`, `30` days.

## App options

| Option | Default | Description |
|---|---|---|
| `retention_days` | `90` | Days to keep events (7–3650). Editable in Settings; the saved value takes precedence over app options/environment. Cleanup runs at startup, hourly, and after saving. |
| `webhook_host` | `""` | Optional host/IP or complete `http(s)://` base URL used in displayed webhook and MCP URLs (empty = current browser hostname). |

## MCP server

Event Monitor exposes a **Streamable HTTP MCP server** on port `8100` with a
secret token in the URL:

```
http://<HA-host>:8100/mcp/<mcp-token>
```

Copy the endpoint from **Settings → MCP server** and add it as a remote MCP
server in your client. Rotating the token invalidates the old URL immediately.
Bearer auth (`Authorization: Bearer <mcp-token>` on `/mcp`) is also accepted.

Tools:

- `list_events(q, network_filters, range_days, range_hours, webhook, page,
  page_size)` — newest first; 1-based page, page size 1–100; `q` is free text
  matching summary/subtitle only; `network_filters` is a list of `"key"` or
  `"key=value"` strings; status filtering is group-level via `/api/groups`
- `get_event(event_id)`
- `list_webhooks()`
- `create_webhook(name)`
- `rotate_webhook(webhook_id)`
- `delete_webhook(webhook_id)` — deactivates the webhook while keeping event
  attribution; at least one active webhook must remain
- `get_stats()` — version, retention, event count, database size, oldest/newest
  event timestamps

## API

Served on the UI/API listener (port `8098`, ingress only). Payload intake is on
the intake listener (port `8099`).

- `POST /hook/<token>` — generic intake; returns `202` with `event_id`
- `GET /healthz` — health check (also on intake listener)
- `GET /api/events` — params `q` (free text only), `range`, `webhook`,
  `webhook_id` (positive id; `-1` for legacy events without a webhook),
  `summary`, `network_filters` (JSON array of `{"key", "value"}` filters; 400
  if invalid), `page`, `page_size`, `include_body` (adds
  `is_json`/`body_json` to items)
- `GET /api/groups` — params `q` (free text only), `range`, `webhook`,
  `status` (`unresolved|resolved|all`, default `unresolved`),
  `network_filters` (same JSON shape as `/api/events`; 400 if invalid), `page`,
  `page_size`; returns groups with counts, status counts, histogram, and
  resolution state
- `GET /api/network/fields` — ordered network field metadata
  `{fields:[{key,label}]}` (the UI loads field keys/labels from here)
- `GET /api/network/values` — params `key`, `range`, `webhook`; distinct values
  and counts for a network field (top 50)
- `GET /api/events/{id}` — event detail
- `GET /api/events/{id}/group` — server-side aggregate group history for the
  event's group: `total`, `first_seen`/`last_seen`, `older_event_id`/
  `newer_event_id`, 24-bucket all-time `histogram`, and network value
  `distribution` (no payloads or event lists)
- `POST /api/events/{id}/resolve` — resolve the event's group
- `DELETE /api/events/{id}/resolve` — unresolve the event's group
- `POST /api/events/prune/{older_than_days}` — delete events older than N days
  (`0..36500`)
- `POST /api/events/prune-range/{start_epoch}/{end_epoch}` — delete events in an
  epoch range
- `GET/POST /api/settings` — settings/stats/version; `POST` saves retention
  (7–3650)
- `GET/POST /api/webhooks`, `POST /api/webhooks/{id}/rotate`,
  `DELETE /api/webhooks/{id}`
- `POST /api/mcp/rotate-token` — rotate the MCP token

## Development / verification

Backend tests use stdlib `unittest` with isolated temporary data directories:

```sh
python -m unittest discover -s event-inbox/tests -v
```

Frontend production build:

```sh
cd event-inbox/frontend
npm ci
npm run build
```

CI (`.github/workflows/ci.yml`) runs the backend test suite and the frontend
production build on every push and pull request.
