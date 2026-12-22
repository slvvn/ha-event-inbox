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

const THEMES = ["auto", "light", "dark"];
const THEME_LABELS = {
  auto: "Auto theme",
  light: "Light theme",
  dark: "Dark theme",
};

function loadStoredTheme() {
  try {
    const value = localStorage.getItem("event-inbox-theme");
    if (THEMES.includes(value)) return value;
  } catch {
    // localStorage unavailable
  }
  return "auto";
}

function App() {
  const [view, setView] = createSignal("events");
  const [selectedId, setSelectedId] = createSignal(null);

  const [query, setQuery] = createSignal("");
  const [range, setRange] = createSignal("all");
  const [page, setPage] = createSignal(1);
  const [refresh, setRefresh] = createSignal(0);

  const [theme, setTheme] = createSignal(loadStoredTheme());
  const [toastMsg, setToastMsg] = createSignal("");
  let toastTimer;

  createEffect(() => {
    const value = theme();
    if (value === "auto") {
      document.documentElement.removeAttribute("data-theme");
    } else {
      document.documentElement.setAttribute("data-theme", value);
    }
    try {
      localStorage.setItem("event-inbox-theme", value);
    } catch {
      // localStorage unavailable
    }
  });

  onCleanup(() => clearTimeout(toastTimer));

  function toast(message) {
    setToastMsg(message);
    clearTimeout(toastTimer);
    toastTimer = setTimeout(() => setToastMsg(""), 1900);
  }

  function cycleTheme() {
    const next = THEMES[(THEMES.indexOf(theme()) + 1) % THEMES.length];
    setTheme(next);
  }

  function openEvent(id) {
    setSelectedId(id);
    setView("event");
  }

  function goEvents() {
    setView("events");
  }

  function onTestEvent() {
    setQuery("");
    setRange("all");
    setPage(1);
    setRefresh((n) => n + 1);
    setView("events");
  }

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
          Event Inbox
        </div>
        <nav class="tabs" aria-label="Primary">
          <button
            class="tab"
            classList={{ active: view() !== "settings" }}
            type="button"
            onClick={goEvents}
          >
            Events
          </button>
          <button
            class="tab"
            classList={{ active: view() === "settings" }}
            type="button"
            onClick={() => setView("settings")}
          >
            Settings
          </button>
        </nav>
        <div class="topbar-right">
          <button
            class="icon-btn"
            type="button"
            title="Toggle theme"
            onClick={cycleTheme}
          >
            {THEME_LABELS[theme()]}
          </button>
        </div>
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
            onOpen={openEvent}
          />
        </Show>

        <Show when={view() === "event" && selectedId() != null}>
          <EventDetail id={selectedId()} onBack={goEvents} toast={toast} />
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

  function onRowKeyDown(event, id) {
    if (event.key === "Enter" || event.key === " ") {
      event.preventDefault();
      props.onOpen(id);
    }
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
          <Show when={data()} fallback={<div class="empty">Loading…</div>}>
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
                    <div
                      class="row"
                      role="button"
                      tabindex="0"
                      onClick={() => props.onOpen(ev.id)}
                      onKeyDown={(event) => onRowKeyDown(event, ev.id)}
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
                    </div>
                  );
                }}
              </For>
            </Show>
          </Show>
        </Show>
      </div>

      <div class="list-foot">
        <span>
          Showing {items().length} of {total()} events
        </span>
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
      <button class="back" type="button" onClick={props.onBack}>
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
      </button>

      <Show
        when={ev()}
        fallback={
          loading() ? (
            <div class="panel">
              <div class="empty">Loading…</div>
            </div>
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
        <h1 class="detail-title">{ev().summary}</h1>
        <div class="chips">
          <span class="chip">
            <b>ID</b> {ev().id}
          </span>
          <span class="chip">
            <b>Source</b> {ev().source_ip || "—"}
          </span>
          <span class="chip">
            <b>Type</b> {ev().content_type || "—"}
          </span>
          <span class="chip">
            <b>Size</b> {fmtBytes(ev().size_bytes)}
          </span>
          <span class="chip">
            <b>Received</b> {fmtDate(ev().received_at)}
          </span>
        </div>

        <Show when={fields().length > 0}>
          <div class="card">
            <div class="card-head">
              <h2>Best-effort fields</h2>
              <span class="note">derived automatically · display only</span>
            </div>
            <div class="card-body">
              <div class="fields">
                <For each={fields()}>
                  {([key, value]) => (
                    <div class="field">
                      <div class="k">{key}</div>
                      <div class="v">{String(value)}</div>
                    </div>
                  )}
                </For>
                <Show when={fields().length % 2 === 1}>
                  <div class="field" />
                </Show>
              </div>
            </div>
          </div>
        </Show>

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
            <div class="panel">
              <div class="empty">{loading() ? "Loading…" : "No settings available"}</div>
            </div>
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
                    Accepts any content type up to 64 KB. JSON is pretty-printed;
                    everything else is stored as text. The URL token is the only
                    credential — keep it private.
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
                  <p class="hint">
                    Adds an event through the intake path so you can verify the pipeline.
                  </p>
                </div>
              </div>

              <div class="card">
                <div class="card-head">
                  <h2>About</h2>
                </div>
                <div class="card-body note">
                  <div style="margin-bottom:6px">Event Inbox {settings().version}</div>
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
