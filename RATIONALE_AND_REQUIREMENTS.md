# Event Monitor — Rationale and Requirements Specification

**System:** local webhook event monitor delivered as a Home Assistant app  
**Product name:** Event Monitor  
**Primary interfaces:** Home Assistant ingress UI, webhook intake HTTP endpoint, MCP HTTP endpoint

---

## 1. Rationale

### 1.1 Objective

Event Monitor shall be a generic, local webhook event sink and inspection UI for Home Assistant. It shall receive arbitrary HTTP webhook payloads from automations, network equipment, and local device add-ons, store them locally, and make them searchable, groupable, inspectable, and manageable without a cloud dependency.

The system shall:

- Accept any content type up to 64 KiB with no user-supplied schema.
- Support multiple named webhook endpoints, each with its own secret URL token.
- Group repeated events into stable, readable event groups while keeping every individual occurrence.
- Let the user search and filter groups by free text, time range, webhook, and structured network fields.
- Render best-effort structured views for UniFi-style network events and PetKit T4/local-add-on events, while preserving generic JSON/text payloads.
- Expose read and management capabilities through an authenticated local MCP server.
- Run entirely locally inside Home Assistant, with the UI available through Home Assistant ingress and no LAN exposure required for the UI/API port.

### 1.2 Architectural split

The app shall run as a single process with three HTTP listeners:

- **UI + API listener** (default `8098`, exposed only through Home Assistant ingress):
  - Serves the SolidJS single-page UI and its static assets.
  - Serves JSON API endpoints for the UI, MCP-independent local automation clients, and health checks.
  - Rewrites the SPA `<base href>` from Home Assistant's `X-Ingress-Path` header so relative assets and API calls resolve under ingress.
- **Webhook intake listener** (default `8099`, published to the LAN):
  - Accepts `POST /hook/<token>` for every configured webhook endpoint.
  - Provides `GET /healthz`.
  - Requires only the per-webhook secret token; payloads carry no authentication of their own.
- **MCP listener** (default `8100`, published to the LAN):
  - Serves a Streamable HTTP MCP endpoint at `/mcp/<mcp-token>` and `/mcp` with `Authorization: Bearer <mcp-token>`.
  - Exposes event inspection and webhook management tools.

Storage shall be local SQLite at `/data/events.db` (WAL mode), with the data directory configurable for local development/testing.

### 1.3 Scope

**Included:**

- Generic webhook intake, named webhook endpoints, URL token rotation, and deactivation/deletion.
- Local event storage with configurable retention.
- Event grouping by webhook identity and derived summary, with a persisted per-group severity level (Low/Medium/High) editable from the overview.
- Free-text, webhook, network-field, and time-range filtering.
- Structured recognition and display of UniFi-style network payloads and PetKit T4/local-add-on events.
- Event detail view with metadata, structured cards, payload table/raw views, occurrence navigation, single-event deletion, and network value distribution.
- Home Assistant sidebar panel/ingress UI with automatic light/dark theme following Home Assistant or system preference.
- MCP tools for listing/searching events, reading an event, and managing webhooks.
- A verification test suite for backend behavior and invariants.

**Deliberate exclusions / non-goals:**

- User accounts, RBAC, or app-local login for the UI/API listener; Home Assistant ingress provides UI access control.
- Cloud hosting, cloud forwarding, external alerting, email/push notifications, or incident escalation.
- Arbitrary payload transformation rules or user-defined schemas.
- Editing event payloads or bulk-deleting events through the UI.
- Per-webhook retention policies or storage quotas.
- Forwarding MCP/webhook credentials to third parties.
- Creating or modifying Home Assistant automations on behalf of the user.
- Supporting payloads larger than 64 KiB.

### 1.4 Operating constraints

- The product shall operate on a local network without internet access.
- Timestamps shall be stored and compared in UTC ISO-8601 format with millisecond precision and a `Z` suffix.
- The UI shall not ship its own theme switch; it shall follow the parent Home Assistant theme (light/dark), falling back to the operating-system color scheme.
- Secrets (webhook tokens, MCP token) shall not be logged. The MCP token file shall use owner-only permissions (`0600`).
- Data migrations shall be idempotent and shall preserve original raw payloads and sender fields.

---

## 2. Configuration and Deployment

### 2.1 App options

| Option | Default | Requirement |
|---|---|---|
| `retention_days` | `90` | Integer from 7 to 3650. Overridable at runtime in Settings; saved value takes precedence over environment/app options. |
| `webhook_host` | `""` | Optional host, IP, or complete `http(s)://…` base URL shown in generated webhook URLs. Empty means use the current browser hostname. |

### 2.2 Environment / runtime

| Variable | Default | Purpose |
|---|---|---|
| `DATA_DIR` | `/data` | Directory containing `events.db`, settings, and token files. |
| `RETENTION_DAYS` | unset | Optional explicit environment override for initial retention, taking precedence over the app option and `90` when no DB setting is stored. |
| `WEBHOOK_HOST` | app option / empty | Host/base URL override for displayed webhook and MCP URLs. |
| `TRUST_FORWARDED_FOR` | unset (false) | When truthy (`1`, `true`, or `yes`, case-insensitive), record intake `source_ip` from the first `X-Forwarded-For` entry; otherwise ignore forwarded headers and use the socket peer IP. |
| `UI_PORT` | `8098` | UI + API listener. |
| `HOOK_PORT` | `8099` | Webhook intake listener. |
| `MCP_PORT` | `8100` | MCP listener. |

### 2.3 Packaging

- The container shall be built in two stages: a Node frontend build stage producing static assets, and a Python runtime stage serving the backend with those assets copied into the app's static directory.
- The app shall expose ports `8098`, `8099`, and `8100` in its container definition; Home Assistant app metadata shall publish only `8099/tcp` and `8100/tcp`, with `ingress_port: 8098`.
- The app version shall be identical in `config.yaml` and `app/version.py` and shall be reported by the settings API and MCP `get_stats`.
- A startup script shall create `/data`, pass app options into environment variables, and start the Python module entrypoint.

### 2.4 Initial state

- On first initialization with no webhooks configured, the app shall create one starter webhook named `Default` so the user can copy a working URL immediately. If a legacy single-token file exists with at least 32 characters, it may be reused as that webhook's token; otherwise a new random token is generated.
- On first initialization, a random MCP token of at least 32 URL-safe characters shall be created if absent.

### 2.5 Retention lifecycle

- Effective retention shall resolve in precedence order: saved DB setting, `RETENTION_DAYS` environment override, app option `retention_days` from `/data/options.json`, then `90`.
- The startup script shall export `RETENTION_DAYS` from `/data/options.json` only when the `retention_days` key exists and no environment override is already set; the default of `90` shall be handled by the application.
- Retention cleanup shall run at startup, hourly while running, and immediately after retention is saved.
- Cleanup shall delete events older than the current retention cutoff.
- `GET /api/settings` shall expose the active retention, stats, tokens, host/ports, and version; `POST /api/settings` shall clamp/save retention to 7–3650.

---

## 3. Data Model and Persistence

### 3.1 SQLite schema

**`events`** shall store:

- `id` integer primary key autoincrement.
- `received_at` UTC ISO-8601 text.
- `source_ip` text.
- `content_type` text.
- `size_bytes` integer (raw body byte length).
- `body_text` text (stored payload representation used by legacy/non-JSON display).
- `body_json` nullable text containing compact JSON for valid JSON payloads.
- `body_original` nullable text containing the original decoded request body, never overwritten by migrations/normalization.
- `summary` text and `subtitle` text used for grouping/display.
- `webhook_id` nullable integer referencing the receiving webhook.

**`webhooks`** shall store `id`, `name`, unique secret `token`, `created_at`, and nullable `deleted_at`. Active webhooks are rows with `deleted_at IS NULL`; deletion sets `deleted_at` to a UTC ISO-8601 timestamp and retains the row so events keep their webhook attribution and display name. Webhook names need not be unique and may be reused after deletion; webhooks are identified by `id`.

**`settings`** shall be a key/value table for persisted settings and one-shot migration markers.

**`group_severities`** shall store per-group severity keyed by `(webhook_key, summary)`, where `webhook_key` is the group's `webhook_id` or `-1` for events without a webhook. Each row shall contain `webhook_key`, `summary`, `severity` (`low`, `medium`, or `high`), and `updated_at`, with `(webhook_key, summary)` as the primary key. Groups without a stored row shall default to `medium`. The table shall be created idempotently on startup for new and existing databases without altering existing data.

Indexes shall exist on `events(received_at DESC)`, `events(webhook_id, summary)` for grouped lookup, and `events(webhook_id)` for event webhook ownership. Missing indexes shall be created idempotently on startup for both new and existing databases.

### 3.2 Storage invariants

- A JSON object payload shall retain all sender fields. If it lacks a `network` object/null network and contains derivable UniFi-style fields in `parameters`, the app shall derive and attach a top-level `network` object before computing the summary.
- An existing non-null `network` value shall never be overwritten, including non-object values.
- New events shall store the decoded raw body in `body_original`.
- Legacy database upgrades shall be one-shot, guarded by persisted settings, and idempotent on repeated startup:
  - Decoding a stored event body for migration shall use valid `body_json` when present and otherwise parse `body_text` as JSON or text.
  - Initialization with an empty `events` table shall record all current one-shot event migration markers (including the current versioned summary marker) immediately and skip event payload/summary/network table scans; webhook migration/default webhook creation and schema/index upgrades shall still run.
  - Stored summary/subtitle extraction rules shall be versioned by a persisted summary migration marker. When the current summary marker is absent, startup shall recompute stored `summary` and `subtitle` once from each row's stored body even if earlier summary markers are already recorded, without changing `body_text`, `body_json`, `body_original`, or sender fields.
  - Payload normalization shall run before summary recomputation. When payload migration runs, it shall recompute summaries from the normalized payloads and record the payload marker plus all current summary migration markers so the standalone summary pass is skipped; the standalone summary migration shall run only when payloads are already migrated but the current summary marker is absent.
  - Upgrading legacy normalized payloads shall produce `name`, `message`, and merged `parameters` without dropping `severity` or other sender fields.
  - Before rewriting a pre-existing row's `body_text`/`body_json`, the pre-rewrite body text shall be captured in `body_original` when that column is empty.
  - Rows in databases that already passed a migration shall not have historical data fabricated.
  - Missing `network` objects shall be backfilled from `parameters` for legacy rows without overwriting existing values.
- Existing databases shall gain missing schema columns, including `webhooks.deleted_at`, through idempotent `ALTER TABLE` upgrades on startup, and shall drop obsolete schema elements such as a legacy `events.group_key` column and its index and a legacy `group_resolutions` table without altering stored event rows.
- Deleting a webhook shall only set `webhooks.deleted_at`; events shall retain their `webhook_id`, and event/group queries shall continue to resolve the deleted webhook's name for display and attribution.
- Deleting a single event by id shall remove only that event row; group membership, history aggregates, and event counts shall be derived from the remaining events, and deleting the last event in a group shall remove the group from group listings. Retention cleanup, pruning, and single-event deletion shall leave no orphaned group records or group severity rows; once a group has no remaining events its stored severity is removed so a later re-created group starts at the default `medium` severity.

---

## 4. Webhook Intake and Webhook Management

### 4.1 Intake contract

`POST /hook/<token>` on the intake listener shall:

1. Before reading the body, look up the webhook by exact token among active webhooks (`deleted_at IS NULL`) for fast rejection. Unknown/empty tokens and tokens belonging to deleted webhooks return HTTP `404` with JSON `{"ok": false, "error": "not found"}`.
2. Stream/read the body with a hard limit of 65,536 bytes inclusive. Exceeding the limit returns HTTP `413` with `{"ok": false, "error": "payload too large (max 64 KB)"}`.
3. Reject an empty body with HTTP `400` and `{"ok": false, "error": "empty body"}`.
4. Record `content_type` from the request header, defaulting to `application/octet-stream`.
5. Record `source_ip` from the first `X-Forwarded-For` entry only when `TRUST_FORWARDED_FOR` is truthy (`1`, `true`, or `yes`, case-insensitive); otherwise ignore forwarded headers and use the socket peer IP.
6. Decode body bytes as UTF-8 with replacement, detect JSON via JSON parsing, derive summary/subtitle and any network fields, store the event attributed to the webhook, and return HTTP `202` with `{"ok": true, "event_id": <id>}`.
7. Token validation and event insertion shall be atomic with respect to token rotation and webhook deletion: within a single SQLite write transaction (`BEGIN IMMEDIATE`), the request token shall be resolved to an active webhook and the event inserted with that webhook's `id` before commit. If the token is rotated or its webhook is deleted after the initial lookup (for example while the body is uploading), no event shall be stored and the request shall return HTTP `404` with `{"ok": false, "error": "not found"}`. No stored event shall reference a `webhook_id` that did not own an active token at insert commit time.
8. On storage failure, log the error and return HTTP `500` with `{"ok": false, "error": "storage error"}`.
9. Never require a particular content type or reject an unknown JSON shape; unknown payloads fall back safely.

### 4.2 Webhook management semantics

- Creating a webhook requires a trimmed non-empty name of 1–80 characters and generates a random token (`secrets.token_urlsafe(32)` or equivalent ≥32 URL-safe characters). Names may repeat and may be reused after deletion; each webhook is identified by `id`.
- Webhook list items shall include `id`, `name`, `token`, `created_at`, `event_count`, and `last_received_at` (null if none) and shall include only active webhooks.
- Rotating a webhook token shall replace the token immediately so the old URL stops working; rotating a missing or deleted id returns not found. Rotation and deletion apply immediately to intake, including requests already in flight: a request whose token is rotated or deleted before its atomic validation-and-insert transaction commits shall be rejected with HTTP `404` and never stored.
- Deleting a webhook shall atomically verify that the target is an active webhook, enforce that at least one active webhook remains, mark it deleted by setting `deleted_at` to the current UTC timestamp, and keep existing events attributed to its `webhook_id` in one SQLite write transaction. Deleted webhooks retain their row and name for event/group display, immediately stop accepting intake, and are excluded from active lists, counts, and token rotation. Outcomes map to:
  - missing or already deleted → HTTP `404` `"Webhook not found"` / MCP `ValueError("Webhook <id> not found")`
  - last active webhook → HTTP `400` `"Keep at least one webhook"` / MCP `ValueError("Keep at least one webhook")`
  - success → HTTP `{"ok": true}` / MCP `{"ok": true, "deleted_id": <id>}`
- Concurrent delete attempts shall never leave zero active webhooks.
- Rotating the MCP token shall write a new random token atomically to the token file with `0600` permissions; the old token shall immediately stop authenticating. Token creation and rotation shall be serialized so each returned token is the one persisted, using a unique temporary file in the token directory with owner-only permissions and atomic replacement.

---

## 5. Event Processing, Extraction, and Classification

### 5.1 Generic summary/subtitle rules

For valid JSON object events (after any network derivation), summary extraction shall inspect structured sources in priority order: network object, `parameters` object, then top-level object.

- `name` comes from `name`, `title`, `event`, `alert`, or `summary`.
- `policy` comes from UniFi policy keys in the canonical §5.2 alias order (`UNIFIpolicyName`, `UNIFIfirewallPolicy`, `policy`, `policy_name`).
- Source/device, policy, and destination lookups shall evaluate keys within each layer in priority order (network object, then `parameters`, then top-level) rather than across layers: within each layer source/device checks canonical `source` aliases with legacy `client_alias`/`client_name` before `source`, and destination preview checks canonical `destination` aliases followed by destination IP, legacy `destination_name`, and destination domain keys.
- Summary priority:
  1. `name` and `policy` → `"<name> — <policy>"`.
  2. `name` → `name`.
  3. PetKit-derived title (see §5.4).
  4. device/source fallback (UniFi alias/hostname/client key, source name, device, host, hostname).
  5. message.
  6. compact JSON representation.
- Subtitle priority:
  1. message/msg/description.
  2. PetKit detail string.
  3. policy detail with destination when available: `"<device> → <destination> · <policy>"`, else `"<device or Event> · <policy>"`.
  4. empty string.
- Summary shall be truncated to 120 characters and subtitle to 240 characters with an ellipsis when truncated.
- Valid non-object JSON (array/string/number/null) uses compact JSON as summary.
- Plain text uses the first non-empty line as summary and the second non-empty line as subtitle; empty body displays `(empty)`.

### 5.2 Structured `network` object

The top-level `network` object identifies a network event. Derivation from `parameters` shall populate only non-empty scalar fields using this ordered canonical field metadata table (field key, display label, and alias order):

| Field | Label | Source keys (first non-empty) |
|---|---|---|
| `action` | Action | `act`, `action` |
| `direction` | Direction | `UNIFIdirection`, `direction` |
| `protocol` | Protocol | `proto`, `protocol` |
| `source` | Source | `UNIFIsrcClientAlias`, `UNIFIsrcClientHostname`, `source` |
| `source_ip` | Source IP | `UNIFIsrcClientIp`, `source_ip` |
| `source_port` | Source port | `spt`, `source_port` |
| `source_mac` | Source MAC | `UNIFIsrcClientMac`, `source_mac` |
| `source_zone` | Source zone | `UNIFIsrcZone`, `source_zone` |
| `destination` | Destination | `UNIFIdstDeviceName`, `UNIFIdstDeviceIp`, `destination` |
| `destination_ip` | Destination IP | `dst`, `UNIFIdstDeviceIp`, `destination_ip` |
| `destination_port` | Destination port | `dpt`, `destination_port` |
| `destination_domain` | Destination domain | `UNIFIdstDomain`, `destination_domain` |
| `destination_zone` | Destination zone | `UNIFIdstZone`, `destination_zone` |
| `policy` | Policy | `UNIFIpolicyName`, `UNIFIfirewallPolicy`, `policy`, `policy_name` |
| `policy_type` | Policy type | `UNIFIpolicyType`, `policy_type` |
| `category` | Category | `UNIFIcategory`, `category` |
| `application` | Application | `app`, `application` (ignore literal `"network"` for derived app) |
| `risk` | Risk | `UNIFIrisk`, `risk` |
| `time` | Time | `UNIFIutcTime`, `UNIFItcTime`, `time` |

- This table shall be the single canonical definition used by network derivation, summary extraction (source/device, policy, and destination preview), search key validation, network value filtering, event detail display, distribution labels, and the network field metadata endpoint; the UI shall load field keys and labels from `GET /api/network/fields` rather than duplicating them.
- Additional keys present in an incoming `network` object shall be preserved and displayed after the predefined fields.
- A group is classified as a network group when its latest matching event has a JSON object `body_json.network`.
- UI event rows shall show a network-node icon for network events.

### 5.3 PetKit integration

The app shall recognize PetKit data from the PetKit local add-on schema and render it as a first-class event type:

**Recognized shapes:**

- Raw add-on event: `event_uid`, `ts`, `device_id`/`deviceId`, `event_type`/`eventType`, `content` (object or JSON string), optional `state`.
- Derived visit record: `catId`, `catName`, `date`, `time`, `weight`, `duration`, `reason`, `wasteDetected`, `wasteWeight`, `interruptedReentry`.
- Normalized wrapper whose `parameters` contains PetKit device/source/event fields, or a top-level/nested `petkit` object.

PetKit detection applies when a payload has a PetKit source/device marker (source/device containing `petkit`) or PetKit-specific keys such as `event_type`, `eventType`, `event_uid`, `eventUid`, `catId`, `catName`, `wasteDetected`, `wasteWeight`, `pet_weight`, `time_in`, `time_out`, `is_shit`/`isShit`, `clean_weight`, `litter_weight`, `dump_weight`, or a `petkit` object.

**Event type labels:**

| Code | Label |
|---|---|
| 1 | Error start |
| 2 | Error over |
| 3 | Work start |
| 4 | Mechanism step |
| 5 | Clean over |
| 6 | Dump over |
| 7 | Reset over |
| 8 | Deodorizing |
| 9 | Weight check (pet_in) |
| 10 | Toilet visit (pet_out) |
| 11 | Litter correction |
| 12 | Event 12 |
| 13 | Stop step |
| 14 | Stop start |
| 15 | Stop pause |
| 16 | Stop continue |
| 17 | Light cycle |
| 18 | Litter calibration |
| 19 | Event 19 |
| 20 | Pet appeared |
| 21 | Deodorant reset |
| 24 | Pet detection |
| 51 | BLE relay start |
| 53 | BLE relay data |

**Title/subtitle rules:**

- If an explicit `name` exists, generic naming wins.
- Otherwise summary is `"<device> — <event label>"`, where device is `device`/`device_name`/`deviceName`, else `"PetKit <device_id>"`, else `"PetKit"`.
- If no event type but a `catName` exists: `"<device or PetKit> — <catName> visit"`.
- Otherwise `"<device or PetKit> — <petkit detail>"`.
- Subtitle detail combines available fields in this order: cat name, pet/pet weight in `g`, duration/time window in `s`, waste yes/no with optional weight, action, error, result, reason, liquid `%`, clean/litter/dump weights in `g`, joined by ` · ` and capped at 220 chars.
- PetKit groups shall show a paw-style icon in the event list and a **PetKit** detail card.
- PetKit detail card fields (when present) include: Event label, Event type code, Device, Device ID, Cat, Cat ID, Date, Time, Weight (g), Duration (s), Waste, Waste weight (g), Interrupted re-entry, Error, Action, Result, Reason, Liquid (%), Clean weight (g), Litter weight (g), Dump weight (g), Source, Event UID, Test, followed by any remaining scalar content fields.
- Existing normalized PetKit test payloads with `parameters.device`, `parameters.source`, and `parameters.test` shall classify as PetKit and display those fields.

### 5.4 Other type classification

Event list rows shall classify groups by latest matching event in this priority:

1. PetKit (`is_petkit`) → paw icon.
2. Network (`is_network`) → network-node icon.
3. JSON content type → `{ }` badge.
4. Text content type (`text/*`) → `TXT` badge.
5. Otherwise → `…` badge.

### 5.5 Payload storage and display

- Valid JSON events expose both structured `body_json` and raw/pretty views; non-JSON events expose `body_text`.
- The payload detail table shall flatten nested objects/arrays into dotted/indexed paths (`a.b[0].c`) and format primitive values as strings, `null`, and compact object/array literals for empty containers.
- Raw JSON display shall syntax-highlight keys, strings, numbers, booleans, and null while HTML-escaping all content.

---

## 6. Search, Filtering, and Grouping

### 6.1 Grouping

- Events shall be grouped by the pair `(webhook_key, summary)` where `webhook_key` is the event's `webhook_id` or `-1` for legacy events with no webhook attribution. Deleted webhooks retain their id, so their groups, names, and history remain intact and distinct from other webhooks that share a name.
- A group's displayed counts, first/last seen, latest matching event, type classification, and trend histogram shall be computed over the events matching the active query, filters, and time range.
- Groups shall be ordered by latest matching event time descending, then latest event id descending.
- Each group shall include a 24-bucket histogram over the active time range (or from the earliest matching event, clamped to at least a one-hour window when range is All time).
- Group severity shall be stored per stable group identity `(webhook_key, summary)` with allowed values `low`, `medium`, and `high` and default `medium` when no stored value exists. Setting severity through any event in a group updates that group; groups with the same summary on different webhooks (or legacy events with no webhook) have independent severities. Soft-deleted webhooks retain their group severity while their events remain.

### 6.2 Search and filtering

Free-text search and structured filters shall be separate backend inputs. The backend (`GET /api/events`, `GET /api/groups`, and MCP `list_events`) shall treat `q` as free text only and shall not parse `network:` or any other filter token syntax from it. Token syntax is UI input sugar parsed only by the frontend (§6.3).

- Free text `q`: whitespace-separated terms; each term must match (AND, case-insensitive substring, SQL LIKE with `%`/`_` escaped) either `summary` or `subtitle`. Free text shall not search payload body, source IP, content type, or webhook name.
- Structured network filters: `GET /api/events` and `GET /api/groups` accept an optional `network_filters` query parameter whose value is a JSON array of objects `{"key": "<canonical network key>", "value": <string|null>}`. An omitted, `null`, or empty `value` means existence. Each key shall be one of the 19 predefined keys from §5.2 (compared case-insensitively and normalized to lowercase). `value: null` matches events whose `body_json.network.<key>` is present and non-empty; a non-empty string performs a case-insensitive substring match of the stringified network field value. Multiple filters combine with AND. Invalid JSON, unknown keys, or invalid item shapes return HTTP `400`.
- MCP `list_events` accepts an optional `network_filters` list of strings where each item is `"key"` (existence) or `"key=value"` (split on the first `=`, so values may contain `=`; an empty value means existence). Keys are validated against the canonical §5.2 table; invalid keys or items raise `ValueError`.
- Webhook filtering is a separate exact case-insensitive name match; `summary` filtering is an exact match for internal group loading. Event-level listing also supports exact `webhook_id` filtering: a positive id selects events attributed to that webhook (including a deleted webhook), `-1` selects legacy events with no webhook (`webhook_id IS NULL`), and omission applies no webhook-id filter.

Time ranges: `all`, `1h`, `1`, `7` (default in UI), `30`; API also tolerates legacy aliases `hour`/`1hour` for one hour. Range filters on `received_at >= cutoff`.

### 6.3 UI search interaction

- The search bar shall contain filter tags/pills plus a free-text input:
- The UI shall be the sole parser of typed filter tokens. It shall derive API request state from the parsed query: free-text `q` (without tags) and structured `network_filters` as `{key, value|null}` objects from network tags. The URL `q` parameter may serialize network tags plus free text.
  - One removable tag per network key, rendered as key/value.
  - Webhook filter tag with deterministic identity color and webhook name; clicking opens the webhook picker.
- Structured tokens typed in the input shall auto-convert to tags:
  - `network:key="quoted"` converts when the closing quote is typed.
  - `network:key=value` / `network:key` convert on space, Enter, blur, or value suggestion selection.
  - `webhook:<name>` converts using webhook-name resolution (exact or unique prefix).
- Duplicate network keys replace the prior tag for that key.
- Backspace on an empty input removes the rightmost filter: webhook tag, then last network tag. No individual × remove buttons on network tags.
- Invalid/dangling tokens show inline errors and do not become literal searches; invalid drafts revert on blur/leave.
- Empty-focus menu shall show only the available filter prefixes (`network:`, `webhook:`). No recent searches, no webhook value list, no `All webhooks` pseudo-entry, and no group headings shall be shown there.
- Typing `webhook:` autocompletes configured webhooks, ranked exact → prefix → substring then event count; only real webhooks are listed. Typing `network:` lists the field keys from `GET /api/network/fields` (prefix/substring ranking), selecting a key inserts `network:<key>=`.
- Typing `network:<key>=` fetches distinct values from `/api/network/values` for the active range/webhook, filtered by partial typed value (prefix prioritized then frequency), showing event counts and quoting values containing spaces on selection; selection adds the tag directly.
- Keyboard: ArrowUp/Down moves active suggestion only on user action; Enter commits active option or free text; Tab accepts active option; Escape closes menus/clears text/removes webhook in order; search input is a combobox with listbox options, stable option IDs, `aria-controls` only when open, `aria-activedescendant` only when active.
- Empty states shall distinguish: contextual “No matching events” with clear options; “No events in <range>” with Search all time; “No events yet” only with All time and no filters.
- Search state shall sync to the URL (`q`, `range`, `webhook`, `page`) using replaceState. The search bar shall not include a Reset button; the inline clear-text control clears only the input text while retaining active filter tags. Empty states may offer Clear filters to restore defaults.

### 6.4 API list shapes

- `/api/groups` returns `items`, `total`, `page`, `page_size`, `total_pages`, `histogram_start`, `histogram_end`; each group item includes summary, webhook id/name, `severity` (`low`, `medium`, or `high`; default `medium`), event_count, first_seen, last_seen, latest_event_id, latest subtitle/content_type/source_ip, `is_network`, `is_petkit`, and 24-element histogram.
- `/api/events` returns `items`, `total`, `page`, `page_size`, `total_pages`; items include event metadata plus `webhook_name`, optional `is_json`/`body_json` when `include_body=1`. Pagination is 1-based; page size is clamped 1–100. Event detail group history is aggregated server-side via `GET /api/events/<id>/group` using the event's exact `webhook_id` (or `-1` when null) plus exact `summary`, not by webhook name; the response contains only aggregate metadata, neighbor ids, histogram buckets, and network value counts, never event lists or payload bodies.

---

## 7. HTTP API

All UI/API endpoints shall be served on the UI listener and require Home Assistant ingress in deployment; the app shall not add its own login.

| Method | Path | Behavior |
|---|---|---|
| GET | `/` and SPA routes (`/events/<id>`, `/settings`, etc.) | Serve the SPA with base href from `X-Ingress-Path`; API/assets paths are never SPA fallbacks. Unknown `/api/...` and `/assets/...` return 404. |
| GET | `/healthz` | `{"ok": true}` (also on intake listener). |
| GET | `/api/events` | Params `q` (free text only; no token parsing), `range`, `webhook`, `webhook_id` (positive id, `-1` = events with null `webhook_id`, omitted = all), `summary`, `network_filters` (JSON array of `{"key": str, "value": str|null}`; invalid JSON/key/shape returns 400), `page`, `page_size`, `include_body`; see §6.2 and §6.4. |
| GET | `/api/groups` | Params `q` (free text only; no token parsing), `range`, `webhook`, `network_filters` (same JSON shape as `/api/events`; invalid returns 400), `page`, `page_size`; see §6.2 and §6.4. |
| GET | `/api/network/fields` | Returns `{"fields":[{"key": <key>, "label": <label>}, ...]}` for the 19 predefined network fields in canonical §5.2 order. |
| GET | `/api/network/values` | Params `key`, `range`, `webhook`; returns `{key, values:[{value,count}]}` for valid network keys, sorted count desc then value, capped at 50. |
| GET | `/api/events/<id>` | Full event metadata plus `body_json`, `body_text`, `webhook_name`; 404 if missing. |
| DELETE | `/api/events/<id>` | Delete only the event with that id; 404 if missing; returns `{ok: true, deleted_id: <id>}`. |
| PUT | `/api/events/<id>/severity` | Body `{severity}`; trims/lowercases `low`, `medium`, or `high`; any invalid, missing, non-string, or malformed body returns HTTP 400 `severity must be low, medium or high`; missing event with a valid body returns 404 `Event not found`; sets the severity for the event's group `(webhook_key, summary)` and returns `{"ok": true, "webhook_id": ..., "summary": ..., "severity": ...}`. |
| GET | `/api/events/<id>/group` | Server-side aggregate history for the event's full unfiltered group `(webhook_id or -1, summary)`; 404 if the event is missing. Returns `webhook_id`, `summary`, `total`, `first_seen`, `last_seen`, `older_event_id`/`newer_event_id` (nullable immediate neighbor ids in `received_at DESC, id DESC` list order), `histogram` as `{start, end, buckets: [{start, end, count}]}` (24 equal all-time buckets in epoch milliseconds), and `distribution` as `[{key: <display label>, total, values: [{value, count}]}]` for network keys present on the current event, with values sorted count descending then value ascending. Excludes event lists and payload bodies. |
| POST | `/api/events/prune/<older_than_days>` | Delete events older than N days (`0..36500`); returns `{ok, deleted, older_than_days}`; 400 if out of range. |
| POST | `/api/events/prune-range/<start_epoch>/<end_epoch>` | Delete events in `[start,end]` epoch range; 400 if end <= start; returns `{ok, deleted, start, end}`. |
| GET | `/api/settings` | Returns `retention_days`, `webhooks`, `webhook_host`, `webhook_port`, `mcp_port`, `mcp_token`, `version`, `stats`. |
| POST | `/api/settings` | Body `{retention_days}` validated 7–3650; saves, runs cleanup, returns `{ok, retention_days}`. |
| GET | `/api/webhooks` | Returns `{webhooks:[...]}`. |
| POST | `/api/webhooks` | Body `{name}` 1–80 chars trimmed non-empty; returns `{ok, webhook}`; 400 if blank. |
| POST | `/api/webhooks/<id>/rotate` | Rotates token; 404 if missing; returns `{ok, webhook}`. |
| DELETE | `/api/webhooks/<id>` | Atomic soft-delete guard (`deleted_at`), preserving event attribution; 404/400/`{"ok":true}` per §4.2. |
| POST | `/api/mcp/rotate-token` | Rotates MCP token; returns `{ok, token}`. |

OpenAPI/redoc/OpenAPI schema routes shall be disabled on UI and intake apps. Error validation responses use FastAPI's JSON `detail`; no secrets are logged by handlers.

---

## 8. MCP Server

The MCP listener shall expose a Streamable HTTP MCP server named “Event Monitor” with stateless HTTP and JSON responses at `/mcp`.

Authentication:

- `/mcp/<token>` or `/mcp/<token>/` with the current token succeeds and internally rewrites to `/mcp`.
- `/mcp` or `/mcp/` with `Authorization: Bearer <token>` using constant-time comparison succeeds.
- Any other request/header returns HTTP `401` with JSON `{"ok": false, "error": "unauthorized"}` before reaching MCP handling.
- Empty/unreadable token file fails closed.

Tools:

- `list_events(q="", network_filters=None, range_days=None, range_hours=None, webhook=None, page=1, page_size=50)` — newest first, 1-based page, page_size clamped 1–100, range_hours takes precedence, webhook exact name filter; `q` is free text searching summary and subtitle only per §6.2 (no token parsing); `network_filters` is an optional list of `"key"` (existence) or `"key=value"` (split once, value may contain `=`) strings validated against canonical network keys, with invalid items raising `ValueError`.
- `get_event(event_id)` — returns full event or raises `ValueError("Event <id> not found")`.
- `list_webhooks()` — returns `{webhooks: [...]}`.
- `create_webhook(name)` — trims; raises for empty or >80 chars.
- `rotate_webhook(webhook_id)` — returns rotated webhook or raises not found.
- `delete_webhook(webhook_id)` — atomic guard with existing error messages; returns `{"ok": true, "deleted_id": id}`.
- `get_stats()` — returns version, retention days, event count, database byte size (including WAL/SHM if present), oldest/newest event timestamps.

---

## 9. User Interface

### 9.1 Global layout and theme

- Single-page app with top bar: brand “Event Monitor” and primary tabs **Events** / **Settings**.
- Routes: events list (`./` with query params), event detail (`events/<id>`), settings (`settings`); navigation updates history/back button correctly.
- Layout max width 1400px; flat cards with subtle borders; compact, fast, Home Assistant palette.
- Light/dark theme follows the parent Home Assistant theme when embedded. The app runtime shall be the sole parent theme detector (color-scheme/computed background luminance and design-token probing), observing parent theme mutations and falling back to `prefers-color-scheme`; an inline pre-paint script shall only set the initial `data-theme` attribute from `prefers-color-scheme` to avoid a flash before the runtime detector runs and shall not duplicate parent-theme probing. No in-app theme switch.
- Accessibility: semantic headings/labels, visible focus styles, `aria-live` result announcements, combobox/listbox/search semantics, live-region and alert roles for errors, reduced-motion support, forced-colors focus outlines, touch targets ≥44px on coarse pointers, 16px search input on coarse pointers to avoid iOS zoom.
- Mobile layout shall reflow without horizontal overflow at ~390px, wrapping search tags/input and restructuring row columns; group severity occupies its own row above the trend bars on narrow layouts.
- Data fetching uses TanStack Solid Query with 30s stale time, refetch on focus (window focus + visibility change) and reconnect, retry disabled; busy indicator after ~180ms when refetching with existing data; errors surfaced via toast and retry controls where available.

### 9.2 Events list view

- Header “Events”; toolbar with search bar and time range select (All time, Last hour, Last 24 hours, Last 7 days, Last 30 days; default Last 7 days). The search bar parses typed tokens client-side into tags and requests the API with free-text `q` and structured `network_filters` per §6.2–§6.3. No Refresh button; Retry appears only on load errors.
- Group rows show, with header order Event | Severity | Trend | Events | Last seen:
  - type icon/badge (§5.4),
  - summary (overview rows do not show webhook badges; webhook filtering is available through the search bar `webhook:` token and filter picker),
  - subtitle (single line, ellipsis, title tooltip),
  - severity dropdown between the event identity and trend columns, displaying the current group severity as a compact colored pill with labels Low/Medium/High and values `low`/`medium`/`high` (default `medium`; low green/ok, medium amber/warn, high red/danger). Pill text shall meet WCAG AA contrast of at least 4.5:1 against its background in both light and dark themes at rest and on row hover (`--panel-2`). The control shall be clearly interactive on row hover/focus-within, always usable including touch pointers, have `aria-label` `Severity for <summary>`, not trigger row navigation (stopping click/mousedown propagation and sitting above the row link), and be disabled while a save is pending. Changing it shall call the severity endpoint, show a `Severity set to Low|Medium|High` toast, invalidate/refetch the `groups` queries, and on error show an error toast while keeping the previous value,
  - 24-bucket trend mini-bars with expandable/popover legend showing occurrence buckets and counts,
  - event count badge,
  - relative last-seen time with full timestamp tooltip.
- Clicking a row navigates to its latest event detail; list preserves scroll position when returning.
- Panels show table header, loading skeleton, error state with Retry, contextual empty states (§6.3), footer showing `Showing N of M groups` and updating indicator, pagination controls when needed.
- List updates via server refetch and shows network/JSON/text/PetKit type icons as specified. The loading skeleton includes a severity cell aligned with the severity column.

### 9.3 Event detail view

- Top navigation: back to Events, Previous/Next occurrence controls when the event's group has multiple occurrences (ordered oldest→newest; disabled at ends), and a danger-styled Delete action for the currently viewed event. Delete requires confirmation (`Delete event #N? This cannot be undone.`), is disabled while the request is pending, and on success shows an `Event deleted` toast, invalidates/removes the affected group and event caches, and navigates to the group's `older_event_id` when present, else `newer_event_id`, else back to the Events list. On failure it shows an error toast and remains on the detail page; the action must not trigger row navigation. Delete removes only the single event occurrence and never other events in the group. Group history is fetched from the server-side aggregate endpoint `GET /api/events/<id>/group` by the event's stable `webhook_id` (or `-1` when null) plus exact `summary`, so duplicate webhook names do not mix groups and deleted webhooks still resolve their history. The UI shall not page through or download every sibling event payload to compute group history. Previous/Next links use the returned `older_event_id`/`newer_event_id`; group `total`, `first_seen`/`last_seen`, histogram, and network distribution come from the aggregate response.
- Group history error state: while group history loads, the occurrence navigation, First/Last seen rows, and distribution card remain hidden or in their loading state. If the group history request fails, the view shall show a visible group-history error banner/card with a Retry button that refetches the aggregate while keeping the current event detail usable; it shall not fabricate a single-event total, first/last seen values, or navigation links.
- Heading: full summary; below it the event message (when present); meta line with webhook swatch/name, Event #id, content type, formatted received timestamp.
- Sidebar:
  - **Details** card: Source IP, Size, and (multi-event groups) First seen / Last seen.
  - **Network distribution** card when the group has multiple events and distribution data exists: per network field present on the current event, top 3 values + expandable “Other” with count/percentage bars; compact Sentry-style.
- Main column:
  - **PetKit** card when PetKit fields exist (ordered rows from §5.3).
  - **Network** card when network fields exist (ordered rows from §5.2 plus any extra keys).
  - **Payload** card collapsed by default; header toggles open/closed with chevron and `aria-expanded`; controls appear only when open:
    - JSON events: Table view (flattened two-column key/value, fixed layout, 34% key column, single-line ellipsis with title) or Raw payload view with syntax highlighting; toggle button Raw payload/Table.
    - Non-JSON events: raw preformatted body.
    - Copy body button available when not in table/raw view appropriate; copies pretty JSON or raw text.
  - Payload collapsed resets when navigating to another event.
- Error states show retry; document title includes event summary.

### 9.4 Settings view

- **Webhooks** card: each active webhook shows identity color dot/name/event count, Rotate and Delete buttons, read-only URL input with Copy button. Delete is disabled for the last active webhook with tooltip/hint explaining at least one must remain; delete requires confirmation noting existing events are kept. Create form with name input (maxlength 80) and Create button (Enter submits); hints state any content type up to 64 KB and URLs must remain private.
- **Retention** card: days input min 7 max 3650, Save button; note cleanup runs hourly and older events are deleted; saves update stats.
- **MCP server** card: read-only Streamable HTTP endpoint URL with Copy and Rotate buttons; hint that token is the credential.
- **Storage** card: Events stored, Database size, Oldest event, Newest event.
- **About** card: App, Version, UI (“HA ingress panel”), Storage path `/data/events.db`, Webhook port, MCP port.
- Actions show success/error toasts; destructive actions require confirmation; errors render inline with Retry.

### 9.5 URL generation and display

- Generated webhook URL: `<base>/hook/<token>` where base is derived from `webhook_host` option or browser location. If `webhook_host` starts with `http://`/`https://` it is used as a complete base (trailing slashes removed) for both webhook and MCP URLs; otherwise the base is `http://<webhook_host or current hostname>:<port>`.
- Generated MCP URL: `<base>/mcp/<mcp_token>`, using the same base rule with the MCP port 8100 when no complete base URL is configured.
- Copying URLs uses Clipboard API with toast “Copied”; failure toast asks for manual copy.

---

## 10. Reliability, Security, and Data Integrity Invariants

- Streaming intake shall enforce the 64 KiB limit before buffering beyond the limit; empty body and unknown token are rejected before insert. Intake token validation and event insertion shall be atomic (`BEGIN IMMEDIATE` on one connection, rollback when the token is no longer active), so token rotation or webhook deletion immediately applies and cannot leave orphan events with a stale or deleted `webhook_id`. Intake shall trust `X-Forwarded-For` only when `TRUST_FORWARDED_FOR` is explicitly truthy; by default `source_ip` shall be the socket peer IP.
- All SQL values shall be parameterized; dynamic network field names shall come only from the fixed allowlist; LIKE patterns escape `%`, `_`, and `\\`.
- `network`/`petkit` JSON access shall guard invalid JSON before calling JSON functions.
- Deleting a webhook and enforcing the last-active-webhook invariant shall be atomic (`BEGIN IMMEDIATE`), with rollback on error and connection closure in `finally`; deletion shall soft-delete via `deleted_at` and preserve event `webhook_id`/name attribution. Deleted webhook tokens shall be rejected by intake and token rotation, and deleted webhooks shall be excluded from active lists and counts.
- MCP auth shall fail closed and use constant-time token comparison; MCP token creation and rotation shall be serialized and write owner-only files atomically using a unique temporary file in the same directory and replace, so concurrent requests cannot race on a shared temporary path and each returned token is the one persisted.
- Event payload rendering shall escape untrusted HTML in JSON highlighting and text; no `eval`/raw HTML injection of payload content.
- Migrations shall never fabricate `body_original`, never overwrite non-null `body_original`, and remain idempotent across restarts.
- Retention cleanup shall run on startup, hourly, and after saving retention; failures are logged without crashing the server. Event deletion via retention cleanup, pruning, or the single-event delete endpoint shall not leave orphaned group records or group severity rows; group data is derived from remaining events and stored group severity is removed once no events remain in that group, using indexed event lookups by exact `(webhook_id, summary)` (and `webhook_id IS NULL` for legacy `-1` groups) rather than unindexed expressions.
- Graceful shutdown shall stop all three HTTP servers and the retention worker on SIGTERM/SIGINT.
- Event group history aggregates shall be computed server-side with SQL aggregation over the group's events (unfiltered by search/time range); responses shall contain aggregates only, never event lists or payload bodies, and event detail loading shall not fetch unbounded sibling payload pages.

---

## 11. Verification Requirements

The repository shall include a runnable stdlib test suite covering at minimum:

- Fresh initialization creates storage and default webhook/MCP token.
- Intake validation and defaults: unknown token returns `404`, empty body returns `400`, bodies over 65,536 bytes return `413` without storage, exactly 65,536 bytes are accepted with `202` and the `{"ok": true, "event_id": <id>}` response shape, content type defaults to `application/octet-stream`, `source_ip` ignores `X-Forwarded-For` by default using the socket peer, and `source_ip` uses the first `X-Forwarded-For` entry when `TRUST_FORWARDED_FOR` is truthy. Also valid JSON/text event storage; atomic intake token validation/insertion covering valid attribution, stale tokens after rotation, soft-deleted webhook tokens, and tokens rotated or deleted between initial lookup and insert storing no event and no dangling `webhook_id`.
- Network derivation at ingest, summary parity with backfilled rows, preservation of existing/non-dict network values, unrelated payloads not becoming network events, and network filtering/value listing.
- Payload preservation during migration: original body in `body_original`, severity and all sender fields retained, legacy plain-text/non-object handling, idempotent repeated initialization, no fabrication on already-migrated databases, immediate migration marker initialization and scan skipping on an empty `events` table, payload-before-summary migration ordering with standalone summary migration when the current versioned summary marker is missing (including databases with older summary markers already set), and grouped lookup `events(webhook_id, summary)` index creation on fresh and existing databases. Summary-layer priority tests shall cover source/client and destination fallbacks within the network, parameters, and top-level layers.
- Schema cleanup migration: a legacy `events.group_key` column/index and a legacy `group_resolutions` table are removed on startup without altering stored event rows or other stored data, and the upgrade remains idempotent across restarts.
- Atomic webhook soft deletion: not-found (including already deleted), last-webhook refusal, deletion preserving event `webhook_id` and display name, deleted webhook exclusion from active lists/counts and token lookup/rotation, schema upgrade adding `deleted_at`, and concurrent deletion leaving exactly one active webhook.
- Event grouping by `(webhook_id, summary)`, structured network filters (`network_filters` existence/value/case-insensitive substring/multiple filters, invalid JSON/key/shape 400 responses, MCP `"key"`/`"key=value"` parsing including values containing `=` and `ValueError` on invalid keys/items), free-text `q` remaining free text without token parsing, summary/subtitle-only matching with multi-term AND and non-matching of payload body, source IP, content type, and webhook name, event `webhook_id` filtering (positive id, `-1` for null legacy events, omitted for all), group list responses returning all groups with only current group fields, event time-range filtering including `hour`/`1hour` aliases, group history isolation for duplicate webhook names and soft-deleted webhooks, and API/MCP auth.
- Single-event deletion: `DELETE /api/events/<id>` deletes only that event and returns `{ok: true, deleted_id}`, 404 for a missing event, group history neighbors/totals/histogram stay consistent for remaining occurrences, deleting the latest occurrence updates the group's latest event, deleting the last event removes the group from `/api/groups`, events in other webhook groups with the same summary are untouched, removal is idempotent with a subsequent delete returning 404, and resolve endpoints are absent (404/405).
- Group severity: `/api/groups` items default to `medium`; `PUT /api/events/<id>/severity` persists `low`/`medium`/`high` (trimmed/lowercased) and returns it in `/api/groups`; invalid, missing, non-string, or malformed bodies (including null, numeric, missing field, missing body, and malformed JSON) return 400 `severity must be low, medium or high` without changing stored severity; missing event returns 404 `Event not found`; severity is isolated across groups sharing a summary on different webhooks or legacy no-webhook events; setting severity through any event in a group applies to the group row; the `group_severities` table is created on fresh and existing databases without data loss and repeated initialization preserves stored severities; orphan severity rows for webhook and legacy `-1` groups are cleaned up on single-event delete, prune by age, prune range, and retention cleanup so a re-created group starts at `medium`; soft-deleted webhooks retain group severity while their events remain.
- Settings, retention, pruning, and MCP authentication: retention clamping to 7–3650 days, saved-value precedence over app options and environment, validation/save/cleanup behavior of `POST /api/settings`, validation (`400`) and deletion counts for `/api/events/prune/{days}` and `/api/events/prune-range/{start}/{end}`, MCP auth wrapper accepting path-token and Bearer credentials, rejecting missing/wrong credentials with `401`, failing closed when the token file is missing, and invalidating the old token after rotation with owner-only token file permissions.
- Event group history aggregate endpoint: 404 for missing events, unfiltered total/first/last seen, ordering and neighbor ids including timestamp ties, duplicate-name webhook isolation, soft-deleted webhook attribution, histogram bucket bounds/sums, network distribution labels/order/counts, plain-text/malformed group members, and responses excluding payload bodies and event lists.

Frontend production build shall succeed (`npm run build` in `frontend/`), and Python modules shall compile cleanly. Behavior changes shall be verified before deployment; the specification shall remain synchronized with the implementation.

Continuous integration shall run on every push and pull request as a required verification gate: a Python job shall install backend dependencies and execute the stdlib test suite, and a frontend job shall install locked dependencies with `npm ci` and run the production build. CI shall not require deploy steps or secrets.
