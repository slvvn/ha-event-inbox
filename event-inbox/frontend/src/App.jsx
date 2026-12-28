import { createEffect, createSignal, For, onCleanup, onMount, Show } from "solid-js";
import { api } from "./api";
import {
  extractFields,
  fmtBytes,
  fmtDate,
  highlightJson,
  kindOf,
  prettyText,
  relTime,
} from "./utils";

const RANGES = ["all", "1", "7", "30"];
const BASE_PATH = (() => {
  try {
    const path = new URL(document.baseURI).pathname;
    return path.endsWith("/") ? path : path + "/";
  } catch {
    return "/";
  }
})();

function getLocalPath(pathname = window.location.pathname) {
  if (BASE_PATH === "/") {
    return pathname.startsWith("/") ? pathname : "/" + pathname;
  }
  const baseNoSlash = BASE_PATH.slice(0, -1);
  if (pathname === baseNoSlash) return "/";
  if (pathname.startsWith(BASE_PATH)) {
    return "/" + pathname.slice(BASE_PATH.length);
  }
  return "/";
}

function parseRoute() {
  const path = getLocalPath();
  const params = new URLSearchParams(window.location.search);
  const eventMatch = path.match(/^\/events\/(\d+)\/?$/);
  if (eventMatch) return { name: "event", id: Number(eventMatch[1]) };
  if (/^\/settings\/?$/.test(path)) return { name: "settings" };

  const rangeParam = params.get("range") || "all";
  const pageParam = Number.parseInt(params.get("page") || "1", 10);
  return {
    name: "events",
    query: params.get("q") || "",
    range: RANGES.includes(rangeParam) ? rangeParam : "all",
    page: Number.isFinite(pageParam) && pageParam > 0 ? pageParam : 1,
  };
}

function resolveUrl(relative) {
  const url = new URL(relative, document.baseURI);
  return url.pathname + url.search;
}

function App() {
  const [view, setView] = createSignal("events");
  const [selectedId, setSelectedId] = createSignal(null);

  const [query, setQuery] = createSignal("");
  const [range, setRange] = createSignal("all");
  const [page, setPage] = createSignal(1);
  const [refresh, setRefresh] = createSignal(0);

  const [toastMsg, setToastMsg] = createSignal("");
  let toastTimer;

  onCleanup(() => clearTimeout(toastTimer));

  function toast(message) {
    setToastMsg(message);
    clearTimeout(toastTimer);
    toastTimer = setTimeout(() => setToastMsg(""), 1900);
  }

  function listPath() {
    const params = new URLSearchParams();
    const q = query().trim();
    if (q) params.set("q", q);
    if (range() !== "all") params.set("range", range());
    if (page() > 1) params.set("page", String(page()));
    const qs = params.toString();
    return "./" + (qs ? "?" + qs : "");
  }

  function applyLocation() {
    const route = parseRoute();
    if (route.name === "event") {
      setSelectedId(route.id);
      setView("event");
    } else if (route.name === "settings") {
      setView("settings");
    } else {
      setQuery(route.query);
      setRange(route.range);
      setPage(route.page);
      setSelectedId(null);
      setView("events");
    }
  }

  function navigate(href, { replace = false } = {}) {
    const target = resolveUrl(href);
    const current = window.location.pathname + window.location.search;
    if (target !== current) {
      if (replace) window.history.replaceState({}, "", target);
      else window.history.pushState({}, "", target);
    }
    applyLocation();
    if (!replace) window.scrollTo({ top: 0 });
  }

  function handleLinkClick(event, href) {
    if (
      event.defaultPrevented ||
      event.button !== 0 ||
      event.metaKey ||
      event.ctrlKey ||
      event.shiftKey ||
      event.altKey
    ) {
      return;
    }
    event.preventDefault();
    navigate(href);
  }

  function onTestEvent() {
    setQuery("");
    setRange("all");
    setPage(1);
    setRefresh((n) => n + 1);
    navigate("./");
  }

  applyLocation();

  // Keep the list URL in sync with search/range/page without adding history entries.
  createEffect(() => {
    const currentView = view();
    const currentQuery = query();
    const currentRange = range();
    const currentPage = page();
    if (currentView !== "events") return;
    const target = resolveUrl(listPath());
    const current = window.location.pathname + window.location.search;
    if (target !== current) {
      window.history.replaceState({}, "", target);
    }
  });

  const onPopState = () => applyLocation();
  onMount(() => window.addEventListener("popstate", onPopState));
  onCleanup(() => window.removeEventListener("popstate", onPopState));

  return (
    <>
      <header class="topbar">
        <div class="brand">
          <span class="brand-mark" aria-hidden="true">
            <svg
              width="16"
              height="16"
              viewBox="0 0 24 24"
              fill="none"
              stroke="currentColor"
              stroke-width="2.1"
              stroke-linecap="round"
              stroke-linejoin="round"
            >
              <path d="M22 12h-6l-2 3h-4l-2-3H2" />
              <path d="M5.45 5.11 2 12v6a2 2 0 0 0 2 2h16a2 2 0 0 0 2-2v-6l-3.45-6.89A2 2 0 0 0 16.76 4H7.24a2 2 0 0 0-1.79 1.11z" />
            </svg>
          </span>
          Even Monitor
        </div>
        <nav class="tabs" aria-label="Primary">
          <a
            class="tab"
            classList={{ active: view() !== "settings" }}
            href={listPath()}
            onClick={(event) => handleLinkClick(event, listPath())}
          >
            Events
          </a>
          <a
            class="tab"
            classList={{ active: view() === "settings" }}
            href="settings"
            onClick={(event) => handleLinkClick(event, "settings")}
          >
            Settings
          </a>
        </nav>
      </header>

      <main class="wrap">
        <Show when={view() === "events"}>
          <EventsView
            query={query}
            setQuery={setQuery}
            range={range}
            setRange={setRange}
            page={page}
            setPage={setPage}
            refresh={refresh}
            setRefresh={setRefresh}
            toast={toast}
            onLinkClick={handleLinkClick}
          />
        </Show>

        <Show when={view() === "event" && selectedId() != null}>
          <EventDetail
            id={selectedId()}
            backHref={listPath()}
            onBack={(event) => handleLinkClick(event, listPath())}
            toast={toast}
          />
        </Show>

        <Show when={view() === "settings"}>
          <SettingsView toast={toast} onTestEvent={onTestEvent} />
        </Show>
      </main>

      <div class="toast" classList={{ show: !!toastMsg() }} role="status">
        {toastMsg()}
      </div>
    </>
  );
}

function ListSkeleton() {
  const widths = [58, 74, 66, 52, 70, 45];
  return (
    <div class="skeleton-list" role="status" aria-label="Loading events">
      <For each={widths}>
        {(width) => (
          <div class="row skeleton-row">
            <div class="row-main">
              <span class="kind-dot skeleton" />
              <div class="row-title">
                <div class="skeleton skeleton-line" style={`width:${width}%`} />
                <div
                  class="skeleton skeleton-line skeleton-line-sub"
                  style={`width:${Math.min(92, width + 22)}%`}
                />
              </div>
            </div>
            <div class="row-cell">
              <div class="skeleton skeleton-line" style="width:82%" />
            </div>
            <div class="row-cell">
              <div class="skeleton skeleton-line" style="width:76%" />
            </div>
            <div class="row-cell">
              <div class="skeleton skeleton-line" style="width:60%" />
            </div>
            <div class="row-time">
              <div
                class="skeleton skeleton-line"
                style="width:62%;margin-left:auto"
              />
            </div>
          </div>
        )}
      </For>
    </div>
  );
}

function DetailSkeleton() {
  const codeWidths = [70, 44, 84, 60, 76, 50, 88, 42, 66, 54];
  const metaCounts = [5, 6];
  return (
    <div role="status" aria-label="Loading event">
      <div class="detail-head">
        <div class="skeleton skeleton-title" />
        <div class="skeleton skeleton-meta" />
      </div>
      <div class="detail-layout">
        <div class="detail-main">
          <div class="card">
            <div class="card-head">
              <div class="skeleton skeleton-heading" />
              <div class="skeleton skeleton-btn" />
            </div>
            <div class="card-body skeleton-code">
              <For each={codeWidths}>
                {(width) => (
                  <div
                    class="skeleton skeleton-line"
                    style={`width:${width}%`}
                  />
                )}
              </For>
            </div>
          </div>
        </div>
        <aside class="detail-sidebar">
          <For each={metaCounts}>
            {(count, blockIndex) => (
              <div class="side-block">
                <div class="skeleton skeleton-heading skeleton-side-title" />
                <div class="meta-list">
                  <For each={Array.from({ length: count })}>
                    {() => (
                      <div class="meta-row">
                        <div
                          class="skeleton skeleton-line"
                          style="width:62%"
                        />
                        <div
                          class="skeleton skeleton-line"
                          style={`width:${blockIndex() === 0 ? 78 : 84}%`}
                        />
                      </div>
                    )}
                  </For>
                </div>
              </div>
            )}
          </For>
        </aside>
      </div>
    </div>
  );
}

function SettingsSkeleton() {
  return (
    <div class="settings-grid" role="status" aria-label="Loading settings">
      <div>
        <div class="card">
          <div class="card-head">
            <div class="skeleton skeleton-heading" />
          </div>
          <div class="card-body">
            <div class="skeleton skeleton-line skeleton-label" />
            <div class="skeleton skeleton-input" />
            <div class="skeleton skeleton-line skeleton-hint" />
          </div>
        </div>
        <div class="card">
          <div class="card-head">
            <div class="skeleton skeleton-heading" />
          </div>
          <div class="card-body">
            <div class="skeleton skeleton-line skeleton-label" />
            <div class="skeleton skeleton-input skeleton-input-narrow" />
          </div>
        </div>
      </div>
      <div>
        <div class="card">
          <div class="card-head">
            <div class="skeleton skeleton-heading" />
          </div>
          <div class="card-body">
            <div class="stats">
              <For each={[0, 1, 2, 3]}>
                {() => (
                  <div class="stat">
                    <div class="skeleton skeleton-stat" />
                    <div
                      class="skeleton skeleton-line"
                      style="width:58%"
                    />
                  </div>
                )}
              </For>
            </div>
            <div class="divider" />
            <div class="skeleton skeleton-btn" />
          </div>
        </div>
        <div class="card">
          <div class="card-head">
            <div class="skeleton skeleton-heading" />
          </div>
          <div class="card-body">
            <div class="skeleton skeleton-line" style="width:44%" />
            <div
              class="skeleton skeleton-line"
              style="width:78%;margin-top:9px"
            />
          </div>
        </div>
      </div>
    </div>
  );
}

function EventsView(props) {
  const [data, setData] = createSignal(null);
  const [loading, setLoading] = createSignal(true);
  const [error, setError] = createSignal("");
  let debounceTimer;
  let seq = 0;
  let firstRun = true;

  async function load() {
    const mySeq = ++seq;
    setLoading(true);
    setError("");
    try {
      const res = await api.events({
        q: props.query().trim(),
        range: props.range(),
        page: props.page(),
      });
      if (mySeq !== seq) return;
      setData(res);
      if (res.page !== props.page()) props.setPage(res.page);
    } catch (err) {
      if (mySeq === seq) setError(err?.message || "Failed to load events");
    } finally {
      if (mySeq === seq) setLoading(false);
    }
  }

  createEffect(() => {
    props.query();
    props.range();
    props.page();
    props.refresh();
    clearTimeout(debounceTimer);
    const delay = firstRun ? 0 : 150;
    firstRun = false;
    debounceTimer = setTimeout(load, delay);
  });

  onCleanup(() => {
    clearTimeout(debounceTimer);
    seq++;
  });

  const items = () => data()?.items || [];
  const total = () => data()?.total ?? 0;
  const totalPages = () => data()?.total_pages ?? 1;
  const currentPage = () => data()?.page ?? props.page();

  function onSearchInput(event) {
    props.setQuery(event.currentTarget.value);
    props.setPage(1);
  }

  function onRangeChange(event) {
    props.setRange(event.currentTarget.value);
    props.setPage(1);
  }

  return (
    <section>
      <div class="page-head">
        <div>
          <h1>Events</h1>
        </div>
      </div>

      <div class="toolbar">
        <label class="search">
          <svg
            width="15"
            height="15"
            viewBox="0 0 24 24"
            fill="none"
            stroke="currentColor"
            stroke-width="2"
            stroke-linecap="round"
          >
            <circle cx="11" cy="11" r="7" />
            <path d="m20 20-3.5-3.5" />
          </svg>
          <input
            type="search"
            placeholder="Search summary, payload, source IP…"
            autocomplete="off"
            spellcheck={false}
            value={props.query()}
            onInput={onSearchInput}
          />
        </label>
        <select
          class="control"
          aria-label="Time range"
          value={props.range()}
          onChange={onRangeChange}
        >
          <option value="all">All time</option>
          <option value="1">Last 24 hours</option>
          <option value="7">Last 7 days</option>
          <option value="30">Last 30 days</option>
        </select>
        <button
          class="btn"
          type="button"
          onClick={() => {
            props.setRefresh((n) => n + 1);
            props.toast("Refreshed");
          }}
        >
          Refresh
        </button>
      </div>

      <div class="panel">
        <div class="list-head">
          <span>Event</span>
          <span>Source</span>
          <span>Type</span>
          <span>Size</span>
          <span style="text-align:right">Received</span>
        </div>

        <Show
          when={!error()}
          fallback={
            <div class="empty error">
              <strong>Couldn't load events</strong>
              {error()}
              <div style="margin-top:10px">
                <button
                  class="btn sm"
                  type="button"
                  onClick={() => props.setRefresh((n) => n + 1)}
                >
                  Retry
                </button>
              </div>
            </div>
          }
        >
          <Show when={data()} fallback={<ListSkeleton />}>
            <Show
              when={items().length > 0}
              fallback={
                <div class="empty">
                  <strong>No events yet</strong>
                  POST to the webhook URL in Settings, or send a test event.
                </div>
              }
            >
              <For each={items()}>
                {(ev) => {
                  const kind = kindOf(ev.content_type);
                  const badge = kind === "json" ? "{ }" : kind === "text" ? "TXT" : "…";
                  return (
                    <a
                      class="row"
                      href={`events/${ev.id}`}
                      onClick={(event) =>
                        props.onLinkClick(event, `events/${ev.id}`)
                      }
                    >
                      <div class="row-main">
                        <span class="kind-dot" classList={{ text: kind === "text", other: kind === "other" }}>
                          {badge}
                        </span>
                        <div class="row-title">
                          <div class="row-summary">{ev.summary}</div>
                          <div class="row-sub">{ev.subtitle || ""}</div>
                        </div>
                      </div>
                      <div class="row-cell c-source mono">{ev.source_ip}</div>
                      <div class="row-cell c-type">
                        {String(ev.content_type || "").split(";")[0]}
                      </div>
                      <div class="row-cell c-size size">{fmtBytes(ev.size_bytes)}</div>
                      <div class="row-time" title={fmtDate(ev.received_at)}>
                        {relTime(ev.received_at)}
                      </div>
                    </a>
                  );
                }}
              </For>
            </Show>
          </Show>
        </Show>
      </div>

      <div class="list-foot">
        <Show when={data()}>
          <span>
            Showing {items().length} of {total()} events
          </span>
        </Show>
        <Show when={totalPages() > 1}>
          <div class="pager-inline">
            <button
              class="btn sm"
              type="button"
              disabled={currentPage() <= 1}
              onClick={() => props.setPage(currentPage() - 1)}
            >
              Previous
            </button>
            <span>
              Page {currentPage()} of {totalPages()}
            </span>
            <button
              class="btn sm"
              type="button"
              disabled={currentPage() >= totalPages()}
              onClick={() => props.setPage(currentPage() + 1)}
            >
              Next
            </button>
          </div>
        </Show>
      </div>
    </section>
  );
}

function EventDetail(props) {
  const [ev, setEv] = createSignal(null);
  const [loading, setLoading] = createSignal(true);
  const [error, setError] = createSignal("");
  const [raw, setRaw] = createSignal(false);
  let seq = 0;

  async function load(id) {
    const mySeq = ++seq;
    setLoading(true);
    setError("");
    setEv(null);
    setRaw(false);
    try {
      const data = await api.event(id);
      if (mySeq === seq) setEv(data);
    } catch (err) {
      if (mySeq === seq) setError(err?.message || "Failed to load event");
    } finally {
      if (mySeq === seq) setLoading(false);
    }
  }

  createEffect(() => {
    const id = props.id;
    if (id != null) load(id);
  });

  onCleanup(() => {
    seq++;
  });

  const fields = () => (ev() ? extractFields(ev().body_json) : []);
  const showPretty = () => !!ev() && ev().is_json && !raw();

  function copyPayload() {
    const event = ev();
    if (!event) return;
    const text = showPretty() ? prettyText(event.body_json) : event.body_text;
    if (navigator.clipboard?.writeText) {
      navigator.clipboard
        .writeText(text)
        .then(() => props.toast("Copied payload"))
        .catch(() => props.toast("Copy failed — select and copy manually"));
    } else {
      props.toast("Copy failed — select and copy manually");
    }
  }

  return (
    <section>
      <a class="back" href={props.backHref} onClick={props.onBack}>
        <svg
          width="14"
          height="14"
          viewBox="0 0 24 24"
          fill="none"
          stroke="currentColor"
          stroke-width="2.2"
          stroke-linecap="round"
          stroke-linejoin="round"
        >
          <path d="m15 18-6-6 6-6" />
        </svg>
        Events
      </a>

      <Show
        when={ev()}
        fallback={
          loading() ? (
            <DetailSkeleton />
          ) : (
            <div class="panel">
              <div class="empty error">
                <strong>Couldn't load event</strong>
                {error()}
              </div>
            </div>
          )
        }
      >
        <div class="detail-head">
          <h1 class="detail-title">{ev().summary}</h1>
          <div class="detail-meta-line">
            Event #{ev().id} · {fmtDate(ev().received_at)}
          </div>
        </div>

        <div class="detail-layout">
          <div class="detail-main">
            <div class="card">
              <div class="card-head">
                <h2>Payload</h2>
                <div class="copy-row">
                  <button class="btn sm" type="button" onClick={copyPayload}>
                    Copy body
                  </button>
                  <Show when={ev().is_json}>
                    <button
                      class="btn sm"
                      type="button"
                      onClick={() => setRaw((value) => !value)}
                    >
                      {raw() ? "Pretty" : "Raw"}
                    </button>
                  </Show>
                </div>
              </div>
              <Show
                when={showPretty()}
                fallback={<pre class="code">{ev().body_text}</pre>}
              >
                <pre class="code" innerHTML={highlightJson(ev().body_json)} />
              </Show>
            </div>
          </div>

          <aside class="detail-sidebar">
            <div class="side-block">
              <h2 class="side-title">Details</h2>
              <dl class="meta-list">
                <div class="meta-row">
                  <dt>Event ID</dt>
                  <dd>{ev().id}</dd>
                </div>
                <div class="meta-row">
                  <dt>Received</dt>
                  <dd>{fmtDate(ev().received_at)}</dd>
                </div>
                <div class="meta-row">
                  <dt>Source</dt>
                  <dd class="mono">{ev().source_ip || "—"}</dd>
                </div>
                <div class="meta-row">
                  <dt>Type</dt>
                  <dd>{ev().content_type || "—"}</dd>
                </div>
                <div class="meta-row">
                  <dt>Size</dt>
                  <dd>{fmtBytes(ev().size_bytes)}</dd>
                </div>
              </dl>
            </div>

            <Show when={fields().length > 0}>
              <div class="side-block">
                <h2 class="side-title">Fields</h2>
                <dl class="meta-list">
                  <For each={fields()}>
                    {([key, value]) => (
                      <div class="meta-row">
                        <dt>{key}</dt>
                        <dd>{String(value)}</dd>
                      </div>
                    )}
                  </For>
                </dl>
              </div>
            </Show>
          </aside>
        </div>
      </Show>
    </section>
  );
}

function SettingsView(props) {
  const [settings, setSettings] = createSignal(null);
  const [retention, setRetention] = createSignal("90");
  const [loading, setLoading] = createSignal(true);
  const [error, setError] = createSignal("");
  const [saving, setSaving] = createSignal(false);
  const [rotating, setRotating] = createSignal(false);
  const [testing, setTesting] = createSignal(false);
  let hookInput;

  async function load() {
    setLoading(true);
    setError("");
    try {
      const data = await api.settings();
      setSettings(data);
      setRetention(String(data.retention_days));
    } catch (err) {
      setError(err?.message || "Failed to load settings");
    } finally {
      setLoading(false);
    }
  }

  onMount(load);

  const webhookUrl = () => {
    const current = settings();
    if (!current) return "";
    const configured = (current.webhook_host || "").trim();
    let base;
    if (/^https?:\/\//i.test(configured)) {
      base = configured.replace(/\/+$/, "");
    } else {
      base = `http://${configured || window.location.hostname}:${current.webhook_port}`;
    }
    return `${base}/hook/${current.token}`;
  };

  async function copyHook() {
    const url = webhookUrl();
    try {
      await navigator.clipboard.writeText(url);
      props.toast("Copied webhook URL");
    } catch {
      hookInput?.select();
      props.toast("Press ⌘C / Ctrl+C to copy");
    }
  }

  async function rotateToken() {
    if (!confirm("Rotate the webhook token? The old URL stops working immediately.")) {
      return;
    }
    setRotating(true);
    try {
      const res = await api.rotateToken();
      setSettings((current) => (current ? { ...current, token: res.token } : current));
      props.toast("Token rotated — update your sender URL");
    } catch (err) {
      props.toast(err?.message || "Token rotation failed");
    } finally {
      setRotating(false);
    }
  }

  async function saveRetention() {
    const value = Math.max(
      7,
      Math.min(3650, Math.round(Number(retention()) || 90))
    );
    setRetention(String(value));
    setSaving(true);
    try {
      const res = await api.saveSettings(value);
      setRetention(String(res.retention_days));
      const fresh = await api.settings();
      setSettings(fresh);
      props.toast(`Retention saved (${res.retention_days} days)`);
    } catch (err) {
      props.toast(err?.message || "Couldn't save retention");
    } finally {
      setSaving(false);
    }
  }

  async function sendTest() {
    setTesting(true);
    try {
      await api.testEvent();
      props.toast("Test event created");
      props.onTestEvent();
    } catch (err) {
      props.toast(err?.message || "Test event failed");
    } finally {
      setTesting(false);
    }
  }

  return (
    <section>
      <div class="page-head">
        <div>
          <h1>Settings</h1>
        </div>
      </div>

      <Show
        when={!error()}
        fallback={
          <div class="panel">
            <div class="empty error">
              <strong>Couldn't load settings</strong>
              {error()}
              <div style="margin-top:10px">
                <button class="btn sm" type="button" onClick={load}>
                  Retry
                </button>
              </div>
            </div>
          </div>
        }
      >
        <Show
          when={settings()}
          fallback={
            loading() ? (
              <SettingsSkeleton />
            ) : (
              <div class="panel">
                <div class="empty">No settings available</div>
              </div>
            )
          }
        >
          <div class="settings-grid">
            <div>
              <div class="card">
                <div class="card-head">
                  <h2>Webhook intake</h2>
                </div>
                <div class="card-body">
                  <label class="field-label" for="hookUrl">
                    POST anything to this URL
                  </label>
                  <div class="url-box">
                    <input
                      class="control"
                      id="hookUrl"
                      ref={hookInput}
                      readonly
                      value={webhookUrl()}
                    />
                    <button class="btn" type="button" onClick={copyHook}>
                      Copy
                    </button>
                    <button
                      class="btn danger"
                      type="button"
                      disabled={rotating()}
                      onClick={rotateToken}
                    >
                      Rotate
                    </button>
                  </div>
                  <p class="hint">
                    Any content type up to 64 KB. Keep this URL private.
                  </p>
                </div>
              </div>

              <div class="card">
                <div class="card-head">
                  <h2>Retention</h2>
                </div>
                <div class="card-body">
                  <div class="setting-row">
                    <div>
                      <label class="field-label" for="retention">
                        Keep events for (days)
                      </label>
                      <input
                        class="control"
                        id="retention"
                        type="number"
                        min="7"
                        max="3650"
                        style="width:110px"
                        value={retention()}
                        onInput={(event) => setRetention(event.currentTarget.value)}
                      />
                    </div>
                    <button
                      class="btn primary"
                      type="button"
                      disabled={saving()}
                      onClick={saveRetention}
                    >
                      Save
                    </button>
                    <span class="note">Cleanup runs hourly; older events are deleted.</span>
                  </div>
                </div>
              </div>
            </div>

            <div>
              <div class="card">
                <div class="card-head">
                  <h2>Storage</h2>
                </div>
                <div class="card-body">
                  <div class="stats">
                    <div class="stat">
                      <div class="num">{settings().stats.events}</div>
                      <div class="lbl">Events stored</div>
                    </div>
                    <div class="stat">
                      <div class="num">{fmtBytes(settings().stats.db_bytes)}</div>
                      <div class="lbl">Database size</div>
                    </div>
                    <div class="stat">
                      <div class="num">{relTime(settings().stats.oldest)}</div>
                      <div class="lbl">Oldest event</div>
                    </div>
                    <div class="stat">
                      <div class="num">{relTime(settings().stats.newest)}</div>
                      <div class="lbl">Newest event</div>
                    </div>
                  </div>
                  <div class="divider"></div>
                  <button
                    class="btn"
                    type="button"
                    disabled={testing()}
                    onClick={sendTest}
                  >
                    Send test event
                  </button>
                </div>
              </div>

              <div class="card">
                <div class="card-head">
                  <h2>About</h2>
                </div>
                <div class="card-body note">
                  <div style="margin-bottom:6px">Even Monitor {settings().version}</div>
                  <div>
                    HA ingress panel · SQLite at <span class="kbd">/data/events.db</span>
                  </div>
                </div>
              </div>
            </div>
          </div>
        </Show>
      </Show>
    </section>
  );
}

export default App;
