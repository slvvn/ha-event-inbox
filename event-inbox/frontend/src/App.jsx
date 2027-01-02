import {
  createEffect,
  createMemo,
  createSignal,
  For,
  onCleanup,
  onMount,
  Show,
} from "solid-js";
import { api } from "./api";
import { createQuery, useQueryClient } from "@tanstack/solid-query";
import {
  buildEventHistogram,
  detectHostTheme,
  extractMessage,
  extractNetworkFields,
  extractPetkitFields,
  flattenPayload,
  fmtBytes,
  fmtBucketRange,
  fmtDate,
  fmtShortDate,
  highlightJson,
  kindOf,
  NETWORK_FIELD_DEFS,
  prettyText,
  relTime,
  watchThemeChanges,
  webhookColor,
} from "./utils";

const RANGES = ["all", "1h", "1", "7", "30"];
const DEFAULT_RANGE = "7";
const STATUSES = ["unresolved", "resolved", "all"];
const DEFAULT_STATUS = "unresolved";
const RANGE_LABELS = {
  all: "All time",
  "1h": "Last hour",
  "1": "Last 24 hours",
  "7": "Last 7 days",
  "30": "Last 30 days",
};
const RECENT_SEARCH_KEY = "event-monitor:recent-searches";
const NETWORK_KEYS = new Set(NETWORK_FIELD_DEFS.map(([key]) => key));

function networkTokenKey(token) {
  const match = String(token || "").match(/^network:([a-z0-9_]+)/i);
  return match ? match[1].toLowerCase() : "";
}

function parseSearchState(query) {
  let status = DEFAULT_STATUS;
  const tags = [];
  let text = String(query || "");
  text = text.replace(
    /(?:^|\s)status:([a-z]+)(?=\s|$)/gi,
    (match, value) => {
      const lower = value.toLowerCase();
      if (!STATUSES.includes(lower)) return match;
      status = lower;
      return " ";
    }
  );
  text = text.replace(
    /(?:^|\s)(network:[a-z0-9_]+(?:=(?:"[^"]*"|\S*))?)(?=\s|$)/gi,
    (match, token) => {
      if (!NETWORK_KEYS.has(networkTokenKey(token))) return match;
      tags.push(token.trim());
      return " ";
    }
  );
  return { status, tags, text: text.replace(/\s+/g, " ").trim() };
}

function serializeSearchState(status, tags, text) {
  const parts = [];
  if (status !== DEFAULT_STATUS) parts.push(`status:${status}`);
  for (const tag of tags || []) parts.push(tag);
  const free = String(text || "").trim();
  if (free) parts.push(free);
  return parts.join(" ");
}

function absorbSearchTokens(text, status, tags, allowTrailing) {
  let nextStatus = status;
  let nextTags = [...(tags || [])];
  let changed = false;
  let out = String(text || "");
  out = out.replace(
    /(^|\s)(status:([a-z]+))(?=\s|$)/gi,
    (match, lead, token, value) => {
      const lower = value.toLowerCase();
      if (!STATUSES.includes(lower)) return match;
      nextStatus = lower;
      changed = true;
      return lead;
    }
  );
  out = out.replace(
    /(^|\s)(network:([a-z0-9_]+)(?:=(?:"([^"]*)"|(\S*))?)?)(?=\s|$)/gi,
    (match, lead, token, key, quoted, unquoted, offset, full) => {
      const lower = key.toLowerCase();
      if (!NETWORK_KEYS.has(lower)) return match;
      const atEnd = offset + match.length === full.length;
      const quotedComplete = token.includes('="') && token.endsWith('"');
      if (atEnd && !allowTrailing && !quotedComplete) return match;
      nextTags = nextTags.filter((tag) => networkTokenKey(tag) !== lower);
      nextTags.push(token.trim());
      changed = true;
      return lead;
    }
  );
  return {
    text: out.replace(/\s+/g, " ").trimStart(),
    status: nextStatus,
    tags: nextTags,
    changed,
  };
}

function validateStatusTokens(value) {
  const re = /(?:^|\s)status:/gi;
  let match;
  while ((match = re.exec(value))) {
    const rest = value.slice(match.index + match[0].length);
    const token = (rest.match(/^[^\s]*/) || [""])[0];
    if (!token) return "Choose a status after status: (unresolved, resolved or all)";
    if (!STATUSES.includes(token.toLowerCase())) {
      return `Unknown status "${token}". Use unresolved, resolved or all`;
    }
  }
  return "";
}

function validateNetworkTokens(value) {
  const re = /(?:^|\s)network:/gi;
  let match;
  while ((match = re.exec(value))) {
    const start = match.index + match[0].length;
    const rest = value.slice(start);
    const keyMatch = rest.match(/^([A-Za-z0-9_]*)/);
    const key = keyMatch ? keyMatch[1] : "";
    if (!key) return 'Choose a network field after "network:"';
    if (!NETWORK_KEYS.has(key.toLowerCase())) {
      return `Unknown network field "${key}"`;
    }
    const afterKey = rest.slice(key.length);
    if (afterKey.startsWith("=")) {
      const raw = afterKey.slice(1);
      if (raw.startsWith('"')) {
        const close = raw.indexOf('"', 1);
        if (close < 0) return "Close the network value with a quote";
      }
    } else if (afterKey && !/^\s/.test(afterKey)) {
      return `Unknown network field "${key}${afterKey.slice(0, 1)}"`;
    }
  }
  return "";
}

function rangeLabel(value) {
  return RANGE_LABELS[value] || value;
}

function loadRecentSearches() {
  try {
    const parsed = JSON.parse(localStorage.getItem(RECENT_SEARCH_KEY) || "[]");
    return Array.isArray(parsed)
      ? parsed.filter((item) => typeof item === "string").slice(0, 5)
      : [];
  } catch {
    return [];
  }
}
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

  const rangeParam = params.get("range") || DEFAULT_RANGE;
  const pageParam = Number.parseInt(params.get("page") || "1", 10);
  return {
    name: "events",
    query: params.get("q") || "",
    range: RANGES.includes(rangeParam) ? rangeParam : DEFAULT_RANGE,
    webhook: params.get("webhook") || "",
    page: Number.isFinite(pageParam) && pageParam > 0 ? pageParam : 1,
  };
}

function resolveUrl(relative) {
  const url = new URL(relative, document.baseURI);
  return url.pathname + url.search;
}

function parseWebhookFilter(text, allowAtEnd = false) {
  const trailing = allowAtEnd ? "(?=\\s|$)" : "(?=\\s)";
  const re = new RegExp(`(?:^|\\s)webhook:(?:"([^"]+)"|(\\S+))${trailing}`, "i");
  const match = text.match(re);
  if (!match) return null;
  const webhook = (match[1] || match[2] || "").trim();
  if (!webhook) return null;
  const rest = (text.slice(0, match.index) + " " + text.slice(match.index + match[0].length))
    .replace(/\s+/g, " ")
    .trim();
  return { webhook, query: rest };
}

function optionIdFor(kind, value) {
  const slug = String(value || "all")
    .replace(/[^a-z0-9]+/gi, "-")
    .replace(/^-+|-+$/g, "")
    .toLowerCase();
  return `suggest-${kind}-${slug || "all"}`;
}

function webhookOptionHint(webhook, currentWebhook) {
  if (currentWebhook && webhook.name === currentWebhook) return "✓ current";
  if (Number.isFinite(webhook.count)) {
    return `${webhook.count} ${webhook.count === 1 ? "event" : "events"}`;
  }
  return "Webhook";
}

function webhookPickerItems(webhookNames, currentWebhook) {
  const items = [];
  for (const webhook of webhookNames || []) {
    items.push({
      kind: "webhook",
      webhook: webhook.name,
      label: webhook.name,
      hint: webhookOptionHint(webhook, currentWebhook),
      group: "Filter by webhook",
      optionId: optionIdFor("webhook", webhook.name),
    });
  }
  return items;
}

function sortWebhooksForQuery(webhookNames, query) {
  const q = query.toLowerCase();
  const score = (name) => {
    const lower = name.toLowerCase();
    if (lower === q) return 0;
    if (lower.startsWith(q)) return 1;
    return 2;
  };
  return (webhookNames || [])
    .filter((webhook) => !q || webhook.name.toLowerCase().includes(q))
    .sort(
      (a, b) =>
        score(a.name) - score(b.name) ||
        (b.count || 0) - (a.count || 0) ||
        a.name.localeCompare(b.name)
    );
}

function buildSearchAutocomplete(
  value,
  webhookNames,
  webhookState,
  currentWebhook,
  recentSearches,
  networkValueState
) {
  if (!value.trim()) {
    const items = [
      {
        kind: "filter",
        prefix: "network:",
        label: "network:",
        hint: "Filter by network field",
        group: "Filters",
        optionId: optionIdFor("filter", "network"),
      },
      {
        kind: "filter",
        prefix: "webhook:",
        label: "webhook:",
        hint: "Filter by webhook",
        group: "Filters",
        optionId: optionIdFor("filter", "webhook"),
      },
      {
        kind: "filter",
        prefix: "status:",
        label: "status:",
        hint: "unresolved · resolved · all",
        group: "Filters",
        optionId: optionIdFor("filter", "status"),
      },
    ];

    for (const query of recentSearches || []) {
      items.push({
        kind: "recent",
        query,
        label: query,
        hint: "Recent",
        group: "Recent searches",
        optionId: optionIdFor("recent", query),
      });
    }
    return { open: true, items, emptyText: "" };
  }
  const match = value.match(/(?:^|\s)([^\s]*)$/);
  const fragment = match ? match[1] : "";
  if (!fragment || !fragment.includes(":")) {
    return { open: false, items: [] };
  }
  const colon = fragment.indexOf(":");
  const key = fragment.slice(0, colon).toLowerCase();
  if (key === "network") {
    const val = fragment.slice(colon + 1);
    if (val.includes("=")) {
      const eq = val.indexOf("=");
      const fieldKey = val.slice(0, eq).toLowerCase();
      if (!NETWORK_KEYS.has(fieldKey)) {
        return { open: false, items: [] };
      }
      const rawPartial = val.slice(eq + 1);
      if (rawPartial.startsWith('"')) {
        if (rawPartial.length > 1 && rawPartial.endsWith('"')) {
          return { open: false, items: [] };
        }
        if (rawPartial.includes('"', 1)) {
          return { open: false, items: [] };
        }
      } else if (rawPartial.includes('"')) {
        return { open: false, items: [] };
      }
      const partial = (
        rawPartial.startsWith('"') ? rawPartial.slice(1) : rawPartial
      ).toLowerCase();
      const state = networkValueState;
      if (!state || state.key !== fieldKey) {
        return { open: true, items: [], emptyText: "Loading values…" };
      }
      if (state.error) {
        return { open: true, items: [], emptyText: state.error };
      }
      if (state.loading && state.values.length === 0) {
        return { open: true, items: [], emptyText: "Loading values…" };
      }
      const matches = state.values
        .filter(
          (entry) =>
            !String(entry.value).includes('"') &&
            String(entry.value).toLowerCase().includes(partial)
        )
        .map((entry, index) => ({
          entry,
          index,
          score: String(entry.value).toLowerCase().startsWith(partial) ? 0 : 1,
        }))
        .sort(
          (a, b) =>
            a.score - b.score ||
            (b.entry.count || 0) - (a.entry.count || 0) ||
            a.index - b.index
        );
      const items = matches.map(({ entry }) => ({
        kind: "network-value",
        key: fieldKey,
        value: String(entry.value),
        label: String(entry.value),
        hint: `${entry.count} ${entry.count === 1 ? "event" : "events"}`,
        group: `Values for ${fieldKey}`,
        optionId: optionIdFor("network-value", `${fieldKey}-${entry.value}`),
      }));
      return {
        open: true,
        items,
        emptyText: items.length
          ? ""
          : partial
            ? `No values matching "${partial}"`
            : "No values available",
      };
    }
    const q = val.toLowerCase();
    const score = (name) => {
      if (!q) return 2;
      if (name.startsWith(q)) return 0;
      return name.includes(q) ? 1 : -1;
    };
    const list = NETWORK_FIELD_DEFS.map(([name, label]) => ({
      name,
      label,
      score: score(name),
    }))
      .filter((field) => field.score >= 0)
      .sort((a, b) => a.score - b.score);
    const items = list.map((field) => ({
      kind: "network",
      key: field.name,
      label: `network:${field.name}`,
      hint: field.label,
      group: "Network fields",
      optionId: optionIdFor("network", field.name),
    }));
    return {
      open: true,
      items,
      emptyText: items.length
        ? ""
        : `No network fields matching "${val}"`,
    };
  }
  if (key !== "webhook") {
    return { open: false, items: [] };
  }
  const val = fragment.slice(colon + 1);
  const list =
    webhookState === "ready"
      ? sortWebhooksForQuery(webhookNames, val)
      : [];
  const items = list.map((webhook) => ({
    kind: "webhook",
    webhook: webhook.name,
    label: `webhook:${webhook.name}`,
    hint: webhookOptionHint(webhook, currentWebhook),
    group: "Webhooks",
    optionId: optionIdFor("webhook", webhook.name),
  }));
  let emptyText = "";
  if (webhookState === "loading") {
    emptyText = "Loading webhooks…";
  } else if (webhookState === "error") {
    emptyText =
      "Couldn't load webhooks — press Enter to use the typed webhook name";
  } else if (!items.length) {
    emptyText = val
      ? `No webhooks matching "${val}"`
      : "No webhooks configured";
  }
  return { open: true, items, emptyText };
}

function App() {
  const [view, setView] = createSignal("events");
  const [selectedId, setSelectedId] = createSignal(null);

  const [query, setQuery] = createSignal("");
  const [range, setRange] = createSignal(DEFAULT_RANGE);
  const [webhook, setWebhook] = createSignal("");
  const [page, setPage] = createSignal(1);

  const [toastMsg, setToastMsg] = createSignal("");
  const [toastKind, setToastKind] = createSignal("info");
  let toastTimer;
  let appMounted = false;
  let savedListScroll = 0;

  onCleanup(() => clearTimeout(toastTimer));

  function toast(message, kind = "info") {
    setToastKind(kind);
    setToastMsg(message);
    clearTimeout(toastTimer);
    toastTimer = setTimeout(() => setToastMsg(""), kind === "error" ? 5000 : 1900);
  }

  function focusView() {
    if (!appMounted) return;
    requestAnimationFrame(() => {
      const heading = document.querySelector("main h1");
      if (heading) {
        heading.setAttribute("tabindex", "-1");
        heading.focus({ preventScroll: true });
      }
    });
  }

  createEffect(() => {
    const currentView = view();
    if (currentView === "settings") {
      document.title = "Settings · Event Monitor";
    } else if (currentView === "event" && selectedId() != null) {
      document.title = `Event #${selectedId()} · Event Monitor`;
    } else {
      document.title = "Events · Event Monitor";
    }
  });

  function listPath() {
    const params = new URLSearchParams();
    const q = query().trim();
    if (q) params.set("q", q);
    if (range() !== DEFAULT_RANGE) params.set("range", range());
    if (webhook()) params.set("webhook", webhook());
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
      setWebhook(route.webhook);
      setPage(route.page);
      setSelectedId(null);
      setView("events");
    }
    focusView();
  }

  function navigate(href, { replace = false } = {}) {
    const wasView = view();
    const target = resolveUrl(href);
    const current = window.location.pathname + window.location.search;
    if (target !== current) {
      if (replace) window.history.replaceState({}, "", target);
      else window.history.pushState({}, "", target);
    }
    applyLocation();
    if (!replace) {
      if (view() === "events" && wasView === "event" && savedListScroll > 0) {
        const y = savedListScroll;
        requestAnimationFrame(() => window.scrollTo({ top: y }));
      } else if (view() !== "events" || wasView !== "events") {
        window.scrollTo({ top: 0 });
      }
    }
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
    if (view() === "events" && href.startsWith("events/")) {
      savedListScroll = window.scrollY;
    }
    event.preventDefault();
    navigate(href);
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

  function applyTheme() {
    const host = detectHostTheme();
    const system = window.matchMedia?.("(prefers-color-scheme: dark)").matches
      ? "dark"
      : "light";
    document.documentElement.setAttribute("data-theme", host || system);
  }

  const onPopState = () => applyLocation();
  let stopThemeWatch = () => {};
  const onFocus = () => applyTheme();
  onMount(() => {
    appMounted = true;
    applyTheme();
    stopThemeWatch = watchThemeChanges(applyTheme);
    window.addEventListener("popstate", onPopState);
    window.addEventListener("focus", onFocus);
  });
  onCleanup(() => {
    stopThemeWatch();
    window.removeEventListener("popstate", onPopState);
    window.removeEventListener("focus", onFocus);
  });

  return (
    <>
      <header class="topbar">
        <div class="brand">Event Monitor</div>
        <nav class="tabs" aria-label="Primary">
          <a
            class="tab"
            classList={{ active: view() !== "settings" }}
            href={listPath()}
            aria-current={view() !== "settings" ? "page" : undefined}
            onClick={(event) => handleLinkClick(event, listPath())}
          >
            Events
          </a>
          <a
            class="tab"
            classList={{ active: view() === "settings" }}
            href="settings"
            aria-current={view() === "settings" ? "page" : undefined}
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
            webhook={webhook}
            setWebhook={setWebhook}
            page={page}
            setPage={setPage}
            toast={toast}
            onLinkClick={handleLinkClick}
          />
        </Show>

        <Show when={view() === "event" && selectedId() != null}>
          <EventDetail
            id={selectedId()}
            onBack={(event) => handleLinkClick(event, listPath())}
            onLinkClick={handleLinkClick}
            toast={toast}
          />
        </Show>

        <Show when={view() === "settings"}>
          <SettingsView toast={toast} />
        </Show>
      </main>

      <div
        class="toast"
        classList={{ show: !!toastMsg(), error: toastKind() === "error" }}
        role="status"
      >
        {toastMsg()}
      </div>
    </>
  );
}

function RefreshIcon() {
  return (
    <svg width="15" height="15" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true">
      <path d="M21 12a9 9 0 0 1-15.5 6.3L3 16" />
      <path d="M3 21v-5h5" />
      <path d="M3 12a9 9 0 0 1 15.5-6.3L21 8" />
      <path d="M21 3v5h-5" />
    </svg>
  );
}

function TrashIcon() {
  return (
    <svg width="15" height="15" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true">
      <path d="M3 6h18" />
      <path d="M8 6V4a2 2 0 0 1 2-2h4a2 2 0 0 1 2 2v2" />
      <path d="M19 6l-1 14a2 2 0 0 1-2 2H8a2 2 0 0 1-2-2L5 6" />
      <path d="M10 11v6" />
      <path d="M14 11v6" />
    </svg>
  );
}

function PlusIcon() {
  return (
    <svg width="15" height="15" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true">
      <path d="M12 5v14" />
      <path d="M5 12h14" />
    </svg>
  );
}

function CheckIcon() {
  return (
    <svg width="15" height="15" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true">
      <path d="M20 6 9 17l-5-5" />
    </svg>
  );
}

function UndoIcon() {
  return (
    <svg width="15" height="15" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true">
      <path d="M9 14 4 9l5-5" />
      <path d="M4 9h10a6 6 0 0 1 0 12h-3" />
    </svg>
  );
}

function ChevronLeftIcon() {
  return (
    <svg width="15" height="15" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true">
      <path d="m15 18-6-6 6-6" />
    </svg>
  );
}

function ChevronRightIcon() {
  return (
    <svg width="15" height="15" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true">
      <path d="m9 18 6-6-6-6" />
    </svg>
  );
}

function PetKitIcon() {
  return (
    <svg width="15" height="15" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true">
      <circle cx="6" cy="9" r="2" />
      <circle cx="10" cy="5" r="2" />
      <circle cx="14" cy="5" r="2" />
      <circle cx="18" cy="9" r="2" />
      <path d="M12 12c-3 0-5 2.5-5 5 0 1.7 1.2 3 3 3 1 0 1.4-.5 2-.5s1 .5 2 .5c1.8 0 3-1.3 3-3 0-2.5-2-5-5-5Z" />
    </svg>
  );
}

function NetworkIcon() {
  return (
    <svg width="15" height="15" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true">
      <rect x="9" y="3" width="6" height="6" rx="1.2" />
      <rect x="3" y="15" width="6" height="6" rx="1.2" />
      <rect x="15" y="15" width="6" height="6" rx="1.2" />
      <path d="M12 9v3M6 15v-1.5h12V15" />
    </svg>
  );
}

function CodeIcon() {
  return (
    <svg width="15" height="15" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true">
      <path d="m16 18 6-6-6-6" />
      <path d="m8 6-6 6 6 6" />
    </svg>
  );
}

function TableIcon() {
  return (
    <svg width="15" height="15" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true">
      <rect x="3" y="4" width="18" height="16" rx="2" />
      <path d="M3 10h18" />
      <path d="M9 4v16" />
    </svg>
  );
}

function CopyIcon() {
  return (
    <svg
      width="15"
      height="15"
      viewBox="0 0 24 24"
      fill="none"
      stroke="currentColor"
      stroke-width="2"
      stroke-linecap="round"
      stroke-linejoin="round"
      aria-hidden="true"
    >
      <rect x="9" y="9" width="11" height="11" rx="2" />
      <path d="M5 15H4a2 2 0 0 1-2-2V4a2 2 0 0 1 2-2h9a2 2 0 0 1 2 2v1" />
    </svg>
  );
}

function ListSkeleton() {
  const widths = [58, 74, 66, 52, 70, 45];
  return (
    <div class="skeleton-list" role="status" aria-label="Loading events">
      <For each={widths}>
        {(width) => (
          <div class="row group-row skeleton-row">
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
            <div class="group-chart-cell">
              <div class="skeleton skeleton-chart" />
            </div>
            <div class="group-count-cell">
              <div class="skeleton skeleton-count" />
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
  const codeWidths = [70, 44, 84, 60, 76, 50, 88, 42];
  const fieldWidths = [52, 68, 40, 74];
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
            </div>
            <div class="card-body skeleton-table">
              <For each={fieldWidths}>
                {(width) => (
                  <div class="skeleton-table-row">
                    <div
                      class="skeleton skeleton-line"
                      style="width:48%"
                    />
                    <div
                      class="skeleton skeleton-line"
                      style={`width:${width}%`}
                    />
                  </div>
                )}
              </For>
            </div>
          </div>
          <div class="card">
            <div class="card-head">
              <div class="skeleton skeleton-heading" />
              <div class="skeleton skeleton-btn" />
            </div>
            <div class="card-body skeleton-table">
              <For each={codeWidths}>
                {(width) => (
                  <div class="skeleton-table-row">
                    <div
                      class="skeleton skeleton-line"
                      style="width:58%"
                    />
                    <div
                      class="skeleton skeleton-line"
                      style={`width:${Math.min(92, width + 8)}%`}
                    />
                  </div>
                )}
              </For>
            </div>
          </div>
        </div>
        <aside class="detail-sidebar">
          <div class="card sidebar-card">
            <div class="side-block">
              <div class="skeleton skeleton-heading skeleton-side-title" />
              <div class="meta-list">
                <For each={[0, 1, 2, 3, 4, 5]}>
                  {() => (
                    <div class="meta-row">
                      <div
                        class="skeleton skeleton-line"
                        style="width:62%"
                      />
                      <div
                        class="skeleton skeleton-line"
                        style="width:78%"
                      />
                    </div>
                  )}
                </For>
              </div>
            </div>
          </div>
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
            <div class="skeleton skeleton-input" />
            <div class="skeleton skeleton-input" style="margin-top:14px" />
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
  const [busy, setBusy] = createSignal(false);
  const [webhookNames, setWebhookNames] = createSignal(null);
  const [webhookState, setWebhookState] = createSignal("loading");
  const [recentSearches, setRecentSearches] = createSignal(loadRecentSearches());
  const initialSearch = parseSearchState(props.query());
  const [inputValue, setInputValue] = createSignal(initialSearch.text);
  const [statusFilter, setStatusFilter] = createSignal(initialSearch.status);
  const [networkTags, setNetworkTags] = createSignal(initialSearch.tags);
  const [suggestOpen, setSuggestOpen] = createSignal(false);
  const [suggestIndex, setSuggestIndex] = createSignal(-1);
  const [pickerKind, setPickerKind] = createSignal("");
  const pickerOpen = () => pickerKind() !== "";
  const [tokenError, setTokenError] = createSignal("");
  const [announcement, setAnnouncement] = createSignal("");
  const [resolving, setResolving] = createSignal(new Set());
  const [networkValues, setNetworkValues] = createSignal({
    key: "",
    loading: false,
    error: "",
    values: [],
  });
  const queryClient = useQueryClient();
  const [debounced, setDebounced] = createSignal({
    q: props.query().trim(),
    range: props.range(),
    webhook: props.webhook(),
    page: props.page(),
  });
  let debounceTimer;
  let busyTimer;
  let valueTimer;
  let valueRequestId = 0;
  let firstRun = true;
  let flushNext = false;
  let suppressFocusMenu = false;
  let pointerDownInsideAt = 0;
  let searchEl;
  const inputAuto = createMemo(() =>
    buildSearchAutocomplete(
      inputValue(),
      webhookNames(),
      webhookState(),
      props.webhook(),
      recentSearches(),
      networkValues()
    )
  );
  const pickerAuto = createMemo(() => {
    const state = webhookState();
    return {
      items:
        state === "ready"
          ? webhookPickerItems(webhookNames(), props.webhook())
          : [],
      emptyText:
        state === "error"
          ? "Couldn't load webhooks — type webhook:name and press Enter"
          : state === "ready"
            ? "No webhooks configured"
            : "Loading webhooks…",
    };
  });
  const suggestions = () =>
    pickerOpen() ? pickerAuto().items : inputAuto().items;
  const menuOpen = () =>
    pickerOpen() || (suggestOpen() && (inputAuto().open || !!tokenError()));
  const menuEmptyText = () =>
    pickerOpen() ? pickerAuto().emptyText : inputAuto().emptyText || "";
  const activeIndex = () => {
    const index = suggestIndex();
    return index >= 0 && index < suggestions().length ? index : -1;
  };
  const currentWebhookMeta = () =>
    (webhookNames() || []).find((webhook) => webhook.name === props.webhook()) ||
    null;
  createEffect(() => {
    menuOpen();
    suggestions();
    setSuggestIndex(-1);
  });
  let lastSyncedQuery = props.query();
  function commitState(overrides = {}) {
    const text =
      overrides.text !== undefined ? overrides.text : inputValue();
    const tags =
      overrides.tags !== undefined ? overrides.tags : networkTags();
    const status =
      overrides.status !== undefined ? overrides.status : statusFilter();
    const q = serializeSearchState(status, tags, text);
    lastSyncedQuery = q;
    props.setQuery(q);
  }
  createEffect(() => {
    const q = props.query();
    if (q !== lastSyncedQuery) {
      lastSyncedQuery = q;
      const parsed = parseSearchState(q);
      setStatusFilter(parsed.status);
      setNetworkTags(parsed.tags);
      setInputValue(parsed.text);
    }
  });
  createEffect(() => {
    if (!menuOpen()) return;
    const active = activeIndex();
    if (active < 0) return;
    const item = suggestions()[active];
    requestAnimationFrame(() => {
      if (item?.optionId) {
        document
          .getElementById(item.optionId)
          ?.scrollIntoView({ block: "nearest" });
      }
    });
  });

  createEffect(() => {
    const text = inputValue();
    const fragment = currentFragment(text);
    const match = fragment.match(/^network:([A-Za-z0-9_]+)=/i);
    const key = match ? match[1].toLowerCase() : "";
    clearTimeout(valueTimer);
    if (!key || !NETWORK_KEYS.has(key)) {
      valueRequestId += 1;
      setNetworkValues({ key: "", loading: false, error: "", values: [] });
      return;
    }
    const range = props.range();
    const webhook = props.webhook();
    const requestId = ++valueRequestId;
    setNetworkValues((prev) => ({
      key,
      loading: true,
      error: "",
      values: prev.key === key ? prev.values : [],
    }));
    valueTimer = setTimeout(() => {
      api
        .networkValues({ key, range, webhook })
        .then((res) => {
          if (requestId !== valueRequestId) return;
          setNetworkValues({
            key,
            loading: false,
            error: "",
            values: res?.values || [],
          });
        })
        .catch(() => {
          if (requestId !== valueRequestId) return;
          setNetworkValues({
            key,
            loading: false,
            error: "Couldn't load values",
            values: [],
          });
        });
    }, 150);
  });

  createEffect(() => {
    const next = {
      q: props.query().trim(),
      range: props.range(),
      webhook: props.webhook(),
      page: props.page(),
    };
    clearTimeout(debounceTimer);
    if (firstRun || flushNext) {
      flushNext = false;
      firstRun = false;
      setDebounced(next);
      return;
    }
    debounceTimer = setTimeout(() => setDebounced(next), 200);
  });

  const groupsQuery = createQuery(() => {
    const params = debounced();
    return {
      queryKey: [
        "groups",
        params.q,
        params.range,
        params.webhook,
        params.page,
      ],
      queryFn: () =>
        api.groups({
          q: params.q,
          range: params.range,
          webhook: params.webhook,
          page: params.page,
        }),
      placeholderData: (previousData) => previousData,
    };
  });

  const data = () => groupsQuery.data;
  const loadError = () =>
    !groupsQuery.data && groupsQuery.error
      ? groupsQuery.error.message || "Failed to load events"
      : "";
  let lastError = "";
  createEffect(() => {
    const message = groupsQuery.error?.message || "";
    if (message && message !== lastError) {
      lastError = message;
      props.toast(message, "error");
    } else if (!message) {
      lastError = "";
    }
  });
  createEffect(() => {
    const current = groupsQuery.data;
    if (current && current.page !== props.page()) {
      props.setPage(current.page);
    }
  });
  createEffect(() => {
    const fetching = groupsQuery.isFetching;
    const hasData = !!groupsQuery.data;
    clearTimeout(busyTimer);
    if (fetching && hasData) {
      busyTimer = setTimeout(() => setBusy(true), 180);
    } else {
      setBusy(false);
    }
  });

  createEffect(() => {
    const current = data();
    if (!current || groupsQuery.isFetching) return;
    const query = debounced();
    const count = current.items?.length || 0;
    const total = current.total ?? count;
    const parts = [];
    const searchText = parseSearchState(query.q).text;
    if (searchText) parts.push(`"${searchText}"`);
    if (query.webhook) parts.push(`webhook ${query.webhook}`);
    if (current.status === "resolved") parts.push("resolved");
    else if (current.status === "all") parts.push("all statuses");
    parts.push(rangeLabel(query.range));
    const context = parts.join(" · ");
    setAnnouncement(
      count === 0
        ? `No matching events for ${context}`
        : `Showing ${count} of ${total} groups for ${context}`
    );
  });

  let panelEl;

  function loadWebhooks() {
    setWebhookState("loading");
    api.webhooks()
      .then((res) => {
        const list = (res?.webhooks || [])
          .map((webhook) => ({
            id: webhook.id,
            name: webhook.name,
            count: Number.isFinite(webhook.event_count)
              ? webhook.event_count
              : 0,
          }))
          .filter((webhook) => webhook.name);
        setWebhookNames(list);
        setWebhookState("ready");
      })
      .catch(() => {
        setWebhookNames(null);
        setWebhookState("error");
      });
  }

  function closeTrends(except) {
    panelEl
      ?.querySelectorAll(".trend-details[open]")
      .forEach((el) => {
        if (el !== except) el.open = false;
      });
  }

  function onDocumentClick(event) {
    const inside = event.target?.closest?.(".trend-details") || null;
    closeTrends(inside);
  }

  function onDocumentKeyDown(event) {
    if (event.key !== "Escape" || event.defaultPrevented) return;
    if (event.target?.closest?.(".search")) return;
    const open = panelEl?.querySelector(".trend-details[open]");
    if (!open) return;
    closeTrends(null);
    open.querySelector(".trend-summary")?.focus();
  }

  function onDocumentPointerDown(event) {
    if (event.target?.closest?.(".search")) return;
    commitOnLeave();
  }

  onMount(() => {
    loadWebhooks();
    document.addEventListener("click", onDocumentClick);
    document.addEventListener("keydown", onDocumentKeyDown);
    document.addEventListener("pointerdown", onDocumentPointerDown);
  });

  onCleanup(() => {
    clearTimeout(debounceTimer);
    clearTimeout(busyTimer);
    clearTimeout(valueTimer);
    document.removeEventListener("click", onDocumentClick);
    document.removeEventListener("keydown", onDocumentKeyDown);
    document.removeEventListener("pointerdown", onDocumentPointerDown);
  });

  const items = () => data()?.items || [];
  const total = () => data()?.total ?? 0;
  const totalPages = () => data()?.total_pages ?? 1;
  const currentPage = () => data()?.page ?? props.page();
  const histogramWindow = () => {
    const current = data();
    const start = Date.parse(current?.histogram_start || "");
    const end = Date.parse(current?.histogram_end || "");
    if (!Number.isFinite(start) || !Number.isFinite(end) || end <= start) {
      return null;
    }
    return { start, end, step: (end - start) / 24 };
  };

  function bucketRange(index) {
    const win = histogramWindow();
    if (!win) return null;
    return {
      start: win.start + index * win.step,
      end: win.start + (index + 1) * win.step,
    };
  }

  const committedSearch = () => parseSearchState(props.query());
  const hasTextOrWebhook = () => {
    const current = committedSearch();
    return !!(current.text || current.tags.length || props.webhook());
  };
  const activeStatus = () => data()?.status || statusFilter();
  const statusCounts = () =>
    data()?.status_counts || { unresolved: 0, resolved: 0 };
  const noUnresolvedMatches = () =>
    activeStatus() === "unresolved" &&
    !hasTextOrWebhook() &&
    statusCounts().resolved > 0;
  const noResolvedMatches = () =>
    activeStatus() === "resolved" &&
    !hasTextOrWebhook() &&
    statusCounts().unresolved > 0;

  const emptyDescription = () => {
    const parts = [];
    const current = committedSearch();
    if (current.text) parts.push(`"${current.text}"`);
    for (const tag of current.tags) parts.push(tag);
    if (props.webhook()) parts.push(`in ${props.webhook()}`);
    return parts.join(" ");
  };

  let searchInput;

  function filterWebhook(name) {
    props.setWebhook(props.webhook() === name ? "" : name);
    props.setPage(1);
  }

  function focusInput() {
    suppressFocusMenu = true;
    searchInput?.focus();
    suppressFocusMenu = false;
  }

  function rememberSearch(text) {
    const q = text.trim();
    if (!q) return;
    setRecentSearches((prev) => {
      const next = [q, ...prev.filter((item) => item !== q)].slice(0, 5);
      try {
        localStorage.setItem(RECENT_SEARCH_KEY, JSON.stringify(next));
      } catch {
        // Storage unavailable.
      }
      return next;
    });
  }

  function closeMenus() {
    setSuggestOpen(false);
    setPickerKind("");
  }

  function removeWebhook() {
    flushNext = true;
    props.setWebhook("");
    props.setPage(1);
    setTokenError("");
    closeMenus();
    focusInput();
  }

  function removeNetworkTag() {
    const tags = networkTags();
    if (!tags.length) return;
    flushNext = true;
    const next = tags.slice(0, -1);
    setNetworkTags(next);
    commitState({ tags: next });
    props.setPage(1);
    setTokenError("");
    closeMenus();
    focusInput();
  }

  function removeStatusTag() {
    flushNext = true;
    setStatusFilter("all");
    commitState({ status: "all" });
    props.setPage(1);
    setTokenError("");
    closeMenus();
    focusInput();
  }

  function clearSearch() {
    flushNext = true;
    setInputValue("");
    commitState({ text: "" });
    props.setPage(1);
    setTokenError("");
    closeMenus();
    focusInput();
  }

  function clearFilters() {
    flushNext = true;
    setInputValue("");
    setStatusFilter(DEFAULT_STATUS);
    setNetworkTags([]);
    commitState({ text: "", tags: [], status: DEFAULT_STATUS });
    props.setWebhook("");
    props.setRange(DEFAULT_RANGE);
    props.setPage(1);
    setTokenError("");
    closeMenus();
    focusInput();
  }

  function showAllTime() {
    flushNext = true;
    props.setRange("all");
    props.setPage(1);
  }

  function setStatusQuery(value) {
    flushNext = true;
    setStatusFilter(value);
    commitState({ status: value });
    props.setPage(1);
    setTokenError("");
    closeMenus();
    focusInput();
  }

  async function toggleResolved(group) {
    const key = `${group.webhook_id ?? -1}:${group.summary}`;
    if (resolving().has(key)) return;
    setResolving((prev) => new Set(prev).add(key));
    try {
      await api.resolveEvent(group.latest_event_id, !group.is_resolved);
      props.toast(group.is_resolved ? "Reopened" : "Resolved");
      await queryClient.invalidateQueries({ queryKey: ["groups"] });
    } catch (err) {
      props.toast(err?.message || "Couldn't update status", "error");
    } finally {
      setResolving((prev) => {
        const next = new Set(prev);
        next.delete(key);
        return next;
      });
    }
  }

  function resolveWebhookName(raw) {
    const value = String(raw || "").trim();
    if (!value) return null;
    if (webhookState() !== "ready") return value;
    const list = webhookNames() || [];
    const lower = value.toLowerCase();
    const exact = list.find((webhook) => webhook.name.toLowerCase() === lower);
    if (exact) return exact.name;
    const matches = list.filter((webhook) =>
      webhook.name.toLowerCase().startsWith(lower)
    );
    return matches.length === 1 ? matches[0].name : null;
  }

  function hasDanglingWebhook(value) {
    return /(?:^|\s)webhook:\s*$/i.test(value);
  }

  function applyFilterTokens(value, allowAtEnd) {
    let next = value;
    let changed = false;
    let selectedWebhook = null;
    let error = "";
    for (let i = 0; i < 100; i++) {
      const parsed = parseWebhookFilter(next, allowAtEnd);
      if (!parsed) break;
      const resolved = resolveWebhookName(parsed.webhook);
      if (!resolved) {
        error = `No webhook named "${parsed.webhook}"`;
        break;
      }
      selectedWebhook = resolved;
      next = parsed.query;
      changed = true;
    }
    if (error) {
      setTokenError(error);
      return { ok: false, changed: false, query: value };
    }
    setTokenError("");
    if (changed) {
      return {
        ok: true,
        changed: true,
        query: next,
        webhook: selectedWebhook,
      };
    }
    return { ok: true, changed: false, query: value };
  }

  function currentFragment(value) {
    const match = value.match(/(?:^|\s)([^\s]*)$/);
    return match ? match[1] : "";
  }

  function replaceFragment(value, replacement) {
    const fragment = currentFragment(value);
    return value.slice(0, value.length - fragment.length) + replacement;
  }

  function commitFreeText(text) {
    flushNext = true;
    const parsed = parseSearchState(text);
    setInputValue(parsed.text);
    setStatusFilter(parsed.status);
    setNetworkTags(parsed.tags);
    commitState({ text: parsed.text, tags: parsed.tags, status: parsed.status });
    props.setPage(1);
    if (text.trim()) rememberSearch(text.trim());
  }

  function commitValue(text) {
    const web = applyFilterTokens(text, true);
    if (!web.ok) return false;
    if (web.changed && web.webhook) props.setWebhook(web.webhook);
    const absorbed = absorbSearchTokens(
      web.query,
      statusFilter(),
      networkTags(),
      true
    );
    const next = absorbed.text;
    const statusError = validateStatusTokens(next);
    if (statusError) {
      setTokenError(statusError);
      return false;
    }
    const networkError = validateNetworkTokens(next);
    if (networkError) {
      setTokenError(networkError);
      return false;
    }
    if (hasDanglingWebhook(next)) {
      setTokenError('Choose a webhook after "webhook:"');
      return false;
    }
    flushNext = true;
    setStatusFilter(absorbed.status);
    setNetworkTags(absorbed.tags);
    setInputValue(next);
    commitState({ text: next, tags: absorbed.tags, status: absorbed.status });
    props.setPage(1);
    const remembered = serializeSearchState(absorbed.status, absorbed.tags, next);
    if (remembered) rememberSearch(remembered);
    return true;
  }

  function resetDraftFromQuery() {
    const parsed = parseSearchState(props.query());
    setStatusFilter(parsed.status);
    setNetworkTags(parsed.tags);
    setInputValue(parsed.text);
  }

  function commitOnLeave() {
    if (pickerOpen()) {
      closeMenus();
      return;
    }
    const value = inputValue();
    const web = applyFilterTokens(value, true);
    if (!web.ok) {
      resetDraftFromQuery();
      setTokenError("");
      closeMenus();
      return;
    }
    if (web.changed && web.webhook) props.setWebhook(web.webhook);
    const absorbed = absorbSearchTokens(
      web.query,
      statusFilter(),
      networkTags(),
      true
    );
    const text = absorbed.text;
    const error =
      validateStatusTokens(text) ||
      validateNetworkTokens(text) ||
      (hasDanglingWebhook(text)
        ? 'Choose a webhook after "webhook:"'
        : "");
    if (error) {
      resetDraftFromQuery();
    } else {
      const nextQ = serializeSearchState(
        absorbed.status,
        absorbed.tags,
        text
      );
      if (nextQ !== props.query() || web.changed) {
        flushNext = true;
        setStatusFilter(absorbed.status);
        setNetworkTags(absorbed.tags);
        setInputValue(text);
        commitState({
          text,
          tags: absorbed.tags,
          status: absorbed.status,
        });
        if (web.changed) props.setPage(1);
        if (nextQ) rememberSearch(nextQ);
      }
    }
    closeMenus();
    setTokenError("");
  }

  function onSearchFocus() {
    if (suppressFocusMenu) {
      suppressFocusMenu = false;
      return;
    }
    if (pickerOpen()) return;
    if (webhookState() === "error") loadWebhooks();
    setSuggestIndex(-1);
    setSuggestOpen(true);
  }

  function onSearchFocusOut(event) {
    if (Date.now() - pointerDownInsideAt < 250) return;
    if (searchEl && event.relatedTarget && searchEl.contains(event.relatedTarget)) {
      return;
    }
    setTimeout(() => {
      if (searchEl?.contains(document.activeElement)) return;
      if (Date.now() - pointerDownInsideAt < 250) return;
      commitOnLeave();
    }, 0);
  }

  function openWebhookPicker() {
    if (webhookState() === "error") loadWebhooks();
    setPickerKind("webhook");
    setSuggestOpen(true);
    setSuggestIndex(-1);
    setTokenError("");
    focusInput();
  }

  function chooseSuggestion(item) {
    if (item.kind === "recent") {
      commitFreeText(item.query);
      closeMenus();
      focusInput();
      return;
    }
    if (item.kind === "filter") {
      setTokenError("");
      const next = replaceFragment(inputValue(), item.prefix);
      setInputValue(next);
      setSuggestIndex(-1);
      setSuggestOpen(true);
      searchInput?.focus();
      return;
    }
    if (item.kind === "network-value") {
      setTokenError("");
      const tokenValue = /\s/.test(item.value)
        ? `"${item.value}"`
        : item.value;
      const token = `network:${item.key}=${tokenValue}`;
      const fragment = currentFragment(inputValue());
      const base = inputValue().slice(0, inputValue().length - fragment.length).trim();
      const tags = [
        ...networkTags().filter((tag) => networkTokenKey(tag) !== item.key),
        token,
      ];
      flushNext = true;
      setInputValue(base);
      setNetworkTags(tags);
      commitState({ text: base, tags });
      props.setPage(1);
      closeMenus();
      setSuggestIndex(-1);
      focusInput();
      return;
    }
    if (item.kind === "network") {
      setTokenError("");
      const fragment = currentFragment(inputValue());
      const base = inputValue().slice(0, inputValue().length - fragment.length).trim();
      setInputValue(`${base ? base + " " : ""}network:${item.key}=`);
      commitState({ text: base });
      setSuggestIndex(-1);
      setSuggestOpen(true);
      searchInput?.focus();
      return;
    }
    if (item.kind === "webhook") {
      setTokenError("");
      const wasPicker = pickerKind() === "webhook";
      flushNext = true;
      if (!item.webhook) {
        props.setWebhook("");
        props.setPage(1);
      } else if (wasPicker || !inputValue().trim()) {
        props.setWebhook(item.webhook);
        props.setPage(1);
      } else {
        const quoted = /\s/.test(item.webhook)
          ? `"${item.webhook.replace(/"/g, "")}"`
          : item.webhook;
        const next = replaceFragment(inputValue(), `webhook:${quoted} `);
        const parsed = applyFilterTokens(next, true);
        if (!parsed.ok || !parsed.changed) return;
        if (parsed.webhook) props.setWebhook(parsed.webhook);
        setInputValue(parsed.query);
        commitState({ text: parsed.query });
        props.setPage(1);
      }
      closeMenus();
      setSuggestIndex(-1);
      focusInput();
    }
  }

  function onSearchInput(event) {
    const raw = event.currentTarget.value;
    setPickerKind("");
    setTokenError("");
    setSuggestOpen(true);
    const web = applyFilterTokens(raw, false);
    if (!web.ok) {
      setInputValue(raw);
      return;
    }
    let text = web.query;
    if (web.changed && web.webhook) props.setWebhook(web.webhook);
    const absorbed = absorbSearchTokens(
      text,
      statusFilter(),
      networkTags(),
      false
    );
    text = absorbed.text;
    if (absorbed.changed) {
      setStatusFilter(absorbed.status);
      setNetworkTags(absorbed.tags);
      flushNext = true;
      if (!text.trim()) setSuggestOpen(false);
    }
    if (web.changed) flushNext = true;
    setInputValue(text);
    if (text !== raw) event.currentTarget.value = text;
    const invalid = validateStatusTokens(text) || validateNetworkTokens(text);
    if (invalid) {
      if (absorbed.changed) {
        const fragment = currentFragment(text);
        const base = text.slice(0, text.length - fragment.length).trim();
        commitState({ text: base, tags: absorbed.tags, status: absorbed.status });
      }
      return;
    }
    if (inputAuto().open) {
      const fragment = currentFragment(text);
      const base = text.slice(0, text.length - fragment.length).trim();
      commitState({ text: base, tags: absorbed.tags, status: absorbed.status });
      props.setPage(1);
      return;
    }
    commitState({ text, tags: absorbed.tags, status: absorbed.status });
    props.setPage(1);
  }

  function onSearchKeyDown(event) {
    const menuIsOpen = menuOpen();
    if (menuIsOpen) {
      if (event.key === "ArrowDown" || event.key === "ArrowUp") {
        if (suggestions().length > 0) {
          event.preventDefault();
          const delta = event.key === "ArrowDown" ? 1 : -1;
          const count = suggestions().length;
          const current = activeIndex();
          const nextIndex =
            current < 0
              ? event.key === "ArrowDown"
                ? 0
                : count - 1
              : (current + delta + count) % count;
          setSuggestOpen(true);
          setSuggestIndex(nextIndex);
          return;
        }
      }
      if (event.key === "Tab" && activeIndex() >= 0) {
        event.preventDefault();
        chooseSuggestion(suggestions()[activeIndex()]);
        return;
      }
      if (event.key === "Escape") {
        event.preventDefault();
        setSuggestOpen(false);
        setPickerKind("");
        return;
      }
    }
    if (event.key === "Escape") {
      if (inputValue()) {
        event.preventDefault();
        clearSearch();
        return;
      }
      if (props.webhook()) {
        event.preventDefault();
        removeWebhook();
        return;
      }
    }
    if (event.key === "Enter") {
      event.preventDefault();
      if (menuIsOpen && activeIndex() >= 0) {
        chooseSuggestion(suggestions()[activeIndex()]);
        return;
      }
      const ok = commitValue(inputValue());
      if (ok) {
        closeMenus();
      } else {
        setSuggestOpen(true);
        setPickerKind("");
      }
      return;
    }
    if (event.key === "Backspace" && !event.currentTarget.value) {
      if (props.webhook()) {
        event.preventDefault();
        removeWebhook();
      } else if (networkTags().length) {
        event.preventDefault();
        removeNetworkTag();
      } else if (statusFilter() !== "all") {
        event.preventDefault();
        removeStatusTag();
      }
    }
  }

  function focusSearch(event) {
    if (
      event.target.closest(
        ".search-token, .search-suggest, .search-clear, .search-reset"
      )
    ) {
      return;
    }
    searchInput?.focus();
    if (!suggestOpen() && !pickerOpen()) {
      setSuggestIndex(-1);
      setSuggestOpen(true);
    }
  }

  return (
    <section>
      <div class="sr-only" role="status" aria-live="polite" aria-atomic="true">
        {announcement()}
      </div>
      <div class="page-head">
        <div>
          <h1>Events</h1>
        </div>
      </div>

      <div class="toolbar">
        <div
          class="search"
          onClick={focusSearch}
          ref={searchEl}
          onPointerDown={() => {
            pointerDownInsideAt = Date.now();
          }}
        >
          <input
            ref={searchInput}
            type="search"
            role="combobox"
            aria-label="Search events"
            aria-autocomplete="list"
            aria-expanded={menuOpen() && suggestions().length > 0}
            aria-controls={
              menuOpen() && suggestions().length > 0
                ? "search-suggestions"
                : undefined
            }
            aria-activedescendant={
              menuOpen() && activeIndex() >= 0
                ? suggestions()[activeIndex()]?.optionId
                : undefined
            }
            placeholder={
              props.webhook()
                ? `Search in ${props.webhook()}…`
                : statusFilter() === "resolved"
                  ? "Search resolved events…"
                  : statusFilter() === "all"
                    ? "Search all events…"
                    : "Search unresolved events…"
            }
            autocomplete="off"
            autocapitalize="off"
            autocorrect="off"
            enterkeyhint="search"
            spellcheck={false}
            value={inputValue()}
            onInput={onSearchInput}
            onKeyDown={onSearchKeyDown}
            onFocus={onSearchFocus}
            onFocusOut={onSearchFocusOut}
          />
          <Show when={statusFilter() !== "all"}>
            <span
              class="search-token filter-tag status-tag"
              title={`Status: ${statusFilter()}`}
            >
              <span class="search-token-key">status:</span>
              <span class="search-token-value">{statusFilter()}</span>
            </span>
          </Show>
          <For each={networkTags()}>
            {(tag) => {
              const eq = tag.indexOf("=");
              return (
                <span class="search-token filter-tag" title={tag}>
                  <Show
                    when={eq >= 0}
                    fallback={<span class="search-token-value">{tag}</span>}
                  >
                    <span class="search-token-key">{tag.slice(0, eq + 1)}</span>
                    <span class="search-token-value">
                      {tag.slice(eq + 1)}
                    </span>
                  </Show>
                </span>
              );
            }}
          </For>
          <Show when={props.webhook()}>
            <span
              class="search-token webhook-pill"
              title={`Webhook: ${props.webhook()}`}
            >
              <button
                type="button"
                class="search-pill-btn"
                aria-haspopup="listbox"
                aria-expanded={pickerKind() === "webhook"}
                aria-label={`Change webhook filter, currently ${props.webhook()}`}
                onClick={openWebhookPicker}
              >
                <span
                  class="search-pill-dot"
                  style={`--tag-color:${webhookColor(props.webhook(), currentWebhookMeta()?.id)}`}
                  aria-hidden="true"
                />
                <span class="search-token-value">{props.webhook()}</span>
                <svg
                  width="10"
                  height="10"
                  viewBox="0 0 24 24"
                  fill="none"
                  stroke="currentColor"
                  stroke-width="2.4"
                  stroke-linecap="round"
                  stroke-linejoin="round"
                  aria-hidden="true"
                >
                  <path d="m6 9 6 6 6-6" />
                </svg>
              </button>
            </span>
          </Show>
          <Show when={inputValue()}>
            <button
              type="button"
              class="search-clear"
              aria-label="Clear search text"
              title="Clear text"
              onClick={clearSearch}
            >
              <svg
                width="13"
                height="13"
                viewBox="0 0 24 24"
                fill="none"
                stroke="currentColor"
                stroke-width="2.2"
                stroke-linecap="round"
                aria-hidden="true"
              >
                <path d="M18 6 6 18" />
                <path d="m6 6 12 12" />
              </svg>
            </button>
          </Show>
          <Show
            when={
              props.webhook() ||
              props.range() !== DEFAULT_RANGE ||
              statusFilter() !== DEFAULT_STATUS ||
              networkTags().length > 0 ||
              !!inputValue().trim()
            }
          >
            <button
              type="button"
              class="search-reset"
              title="Reset search, webhook and time range"
              onClick={clearFilters}
            >
              Reset
            </button>
          </Show>
          <Show when={menuOpen()}>
            <div class="search-suggest">
              <Show when={tokenError() && suggestions().length > 0}>
                <div class="search-suggest-error" role="alert">
                  {tokenError()}
                </div>
              </Show>
              <Show
                when={suggestions().length > 0}
                fallback={
                  <div class="search-suggest-empty" role="status">
                    {tokenError() || menuEmptyText()}
                  </div>
                }
              >
                <div
                  id="search-suggestions"
                  class="search-suggest-list"
                  role="listbox"
                  aria-label="Search suggestions"
                >
                  <For each={suggestions()}>
                    {(item, index) => (
                      <div
                        id={item.optionId}
                        role="option"
                        aria-selected={index() === activeIndex()}
                        class="search-suggest-item"
                        classList={{ active: index() === activeIndex() }}
                        onMouseDown={(event) => event.preventDefault()}
                        onMouseEnter={() => setSuggestIndex(index())}
                        onClick={() => chooseSuggestion(item)}
                      >
                        <div class="search-suggest-row">
                          <span
                            class="search-suggest-main"
                            title={item.label}
                          >
                            {item.label}
                          </span>
                          <span class="search-suggest-hint">{item.hint}</span>
                        </div>
                      </div>
                    )}
                  </For>
                </div>
              </Show>
            </div>
          </Show>
        </div>
        <select
          class="control toolbar-range"
          aria-label="Time range"
          value={props.range()}
          onChange={(event) => {
            props.setRange(event.currentTarget.value);
            props.setPage(1);
          }}
        >
          <option value="all">All time</option>
          <option value="1h">Last hour</option>
          <option value="1">Last 24 hours</option>
          <option value="7">Last 7 days</option>
          <option value="30">Last 30 days</option>
        </select>
      </div>

      <div
        class="panel"
        classList={{ busy: busy() }}
        aria-busy={groupsQuery.isFetching || busy()}
        ref={panelEl}
      >
        <div class="list-head group-head">
          <span>Event</span>
          <span>Trend</span>
          <span style="text-align:right">Events</span>
          <span style="text-align:right">Last seen</span>
        </div>

        <Show
          when={!loadError()}
          fallback={
            <div class="empty error" role="alert">
              <strong>Couldn't load events</strong>
              {loadError()}
              <div class="empty-actions">
                <button
                  class="btn sm"
                  type="button"
                  onClick={() => groupsQuery.refetch()}
                >
                  <RefreshIcon /> Retry
                </button>
              </div>
            </div>
          }
        >
          <Show when={data()} fallback={<ListSkeleton />}>
            <Show
              when={items().length > 0}
              fallback={
                noUnresolvedMatches() ? (
                  <div class="empty">
                    <strong>No unresolved events</strong>
                    All {statusCounts().resolved} matching{" "}
                    {statusCounts().resolved === 1 ? "group is" : "groups are"}{" "}
                    resolved.
                    <div class="empty-actions">
                      <button
                        class="btn sm primary"
                        type="button"
                        onClick={() => setStatusQuery("resolved")}
                      >
                        Show resolved
                      </button>
                    </div>
                  </div>
                ) : noResolvedMatches() ? (
                  <div class="empty">
                    <strong>No resolved events</strong>
                    {statusCounts().unresolved} unresolved{" "}
                    {statusCounts().unresolved === 1 ? "group" : "groups"}{" "}
                    still open.
                    <div class="empty-actions">
                      <button
                        class="btn sm primary"
                        type="button"
                        onClick={() => setStatusQuery("unresolved")}
                      >
                        Show unresolved
                      </button>
                    </div>
                  </div>
                ) : hasTextOrWebhook() ? (
                  <div class="empty">
                    <strong>No matching events</strong>
                    <Show when={emptyDescription()}>
                      <span>No results for {emptyDescription()}</span>
                    </Show>
                    <div class="empty-actions">
                      <Show when={activeStatus() === "unresolved" && statusCounts().resolved > 0}>
                        <button
                          class="btn sm"
                          type="button"
                          onClick={() => setStatusQuery("resolved")}
                        >
                          Show resolved
                        </button>
                      </Show>
                      <Show when={props.range() !== "all"}>
                        <button
                          class="btn sm primary"
                          type="button"
                          onClick={showAllTime}
                        >
                          Search all time
                        </button>
                      </Show>
                      <button
                        class="btn sm"
                        type="button"
                        onClick={clearFilters}
                      >
                        Clear filters
                      </button>
                    </div>
                  </div>
                ) : props.range() !== "all" ? (
                  <div class="empty">
                    <strong>No events in {rangeLabel(props.range())}</strong>
                    Try a wider time range.
                    <div class="empty-actions">
                      <button
                        class="btn sm primary"
                        type="button"
                        onClick={showAllTime}
                      >
                        Search all time
                      </button>
                      <a
                        class="btn sm"
                        href="settings"
                        onClick={(event) =>
                          props.onLinkClick(event, "settings")
                        }
                      >
                        Open Settings
                      </a>
                    </div>
                  </div>
                ) : (
                  <div class="empty">
                    <strong>No events yet</strong>
                    POST to a webhook URL in Settings.
                    <div class="empty-actions">
                      <a
                        class="btn sm"
                        href="settings"
                        onClick={(event) =>
                          props.onLinkClick(event, "settings")
                        }
                      >
                        Open Settings
                      </a>
                    </div>
                  </div>
                )
              }
            >
              <For each={items()}>
                {(group) => {
                  const kind = group.is_petkit
                    ? "petkit"
                    : group.is_network
                      ? "network"
                      : kindOf(group.content_type);
                  const badge = kind === "json" ? "{ }" : kind === "text" ? "TXT" : "…";
                  const href = `events/${group.latest_event_id}`;
                  const histogram = group.histogram || [];
                  const maxCount = Math.max(1, ...histogram);
                  const nonZeroBuckets = histogram
                    .map((count, index) => ({ count, index }))
                    .filter((bucket) => bucket.count > 0);
                  const rowKey = `${group.webhook_id ?? -1}:${group.summary}`;
                  return (
                    <div
                      class="row group-row"
                      classList={{ resolved: group.is_resolved }}
                    >
                      <a
                        class="row-link"
                        href={href}
                        aria-label={`Open ${group.summary}${group.webhook_name ? ` (${group.webhook_name})` : ""}, ${group.event_count} ${group.event_count === 1 ? "event" : "events"}`}
                        onClick={(event) => props.onLinkClick(event, href)}
                      />
                      <div class="row-main">
                        <span
                          class="kind-dot"
                          classList={{
                            petkit: kind === "petkit",
                            network: kind === "network",
                            text: kind === "text",
                            other: kind === "other",
                          }}
                          aria-hidden="true"
                          title={
                            kind === "petkit"
                              ? "PetKit event"
                              : kind === "network"
                                ? "Network event"
                                : undefined
                          }
                        >
                          <Show
                            when={kind === "network"}
                            fallback={
                              <Show
                                when={kind === "petkit"}
                                fallback={badge}
                              >
                                <PetKitIcon />
                              </Show>
                            }
                          >
                            <NetworkIcon />
                          </Show>
                        </span>
                        <div class="row-title">
                          <div class="row-summary-line">
                            <span class="row-summary">{group.summary}</span>
                            <Show when={group.webhook_name}>
                              <button
                                type="button"
                                class="webhook-tag"
                                classList={{
                                  active: props.webhook() === group.webhook_name,
                                }}
                                style={`--tag-color:${webhookColor(group.webhook_name, group.webhook_id)}`}
                                title={`Filter by ${group.webhook_name}`}
                                aria-pressed={props.webhook() === group.webhook_name}
                                onClick={() => filterWebhook(group.webhook_name)}
                              >
                                {group.webhook_name}
                              </button>
                            </Show>
                            <Show when={group.is_resolved}>
                              <span
                                class="resolved-tag"
                                title={
                                  group.resolved_at
                                    ? `Resolved ${fmtDate(group.resolved_at)}`
                                    : "Resolved"
                                }
                              >
                                Resolved
                              </span>
                            </Show>
                          </div>
                          <div class="row-sub">{group.subtitle || ""}</div>
                        </div>
                      </div>
                      <div class="group-chart-cell">
                        <details class="trend-details">
                          <summary
                            class="trend-summary"
                            aria-label={`${group.event_count} occurrences over the selected time range; peak ${maxCount} per bucket. Show breakdown`}
                          >
                            <span class="group-mini-bars" aria-hidden="true">
                              <For each={histogram}>
                                {(count) => (
                                  <span
                                    class="mini-bar"
                                    classList={{ zero: count === 0 }}
                                    style={`height:${
                                      count
                                        ? Math.max(
                                            8,
                                            Math.round(
                                              (count / maxCount) * 100
                                            )
                                          )
                                        : 2
                                    }%`}
                                    title={`${count} ${
                                      count === 1 ? "event" : "events"
                                    }`}
                                  />
                                )}
                              </For>
                            </span>
                          </summary>
                          <div class="trend-popover">
                            <div class="trend-popover-title">
                              Occurrences over time
                            </div>
                            <div class="trend-popover-meta">
                              {group.event_count} total · peak {maxCount}
                              <Show when={histogramWindow()}>
                                {(win) => (
                                  <span class="trend-popover-range">
                                    {" "}
                                    · {fmtShortDate(win().start)} –{" "}
                                    {fmtShortDate(win().end)}
                                  </span>
                                )}
                              </Show>
                            </div>
                            <ul class="trend-buckets">
                              <For each={nonZeroBuckets}>
                                {({ count, index }) => {
                                  const range = bucketRange(index);
                                  return (
                                    <li>
                                      <span>
                                        {range
                                          ? fmtBucketRange(range.start, range.end)
                                          : `Bucket ${index + 1}`}
                                      </span>
                                      <b>{count}</b>
                                    </li>
                                  );
                                }}
                              </For>
                            </ul>
                          </div>
                        </details>
                      </div>
                      <div class="group-count-cell">
                        <span
                          class="group-count-badge"
                          title={`${group.event_count} ${group.event_count === 1 ? "event" : "events"}`}
                        >
                          {group.event_count}
                        </span>
                      </div>
                      <div class="row-time" title={fmtDate(group.last_seen)}>
                        {relTime(group.last_seen)}
                      </div>
                      <div class="group-resolve-cell">
                        <button
                          type="button"
                          class="resolve-btn"
                          classList={{ resolved: group.is_resolved }}
                          disabled={resolving().has(rowKey)}
                          title={
                            group.is_resolved
                              ? "Move back to unresolved"
                              : "Mark this group as resolved"
                          }
                          aria-label={
                            group.is_resolved
                              ? `Unresolve ${group.summary}`
                              : `Resolve ${group.summary}`
                          }
                          onClick={(event) => {
                            event.preventDefault();
                            event.stopPropagation();
                            toggleResolved(group);
                          }}
                        >
                          <Show
                            when={group.is_resolved}
                            fallback={
                              <>
                                <CheckIcon /> Resolve
                              </>
                            }
                          >
                            <UndoIcon /> Unresolve
                          </Show>
                        </button>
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
        <Show when={data()}>
          <span>
            Showing {items().length} of {total()} groups
            <Show when={busy()}>
              <span class="updating-label">
                {" "}
                · Updating…
              </span>
            </Show>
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
              <ChevronLeftIcon /> Previous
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
              Next <ChevronRightIcon />
            </button>
          </div>
        </Show>
      </div>
    </section>
  );
}

function distributionPctLabel(count, total, multiple) {
  if (!total) return "0%";
  const rounded = Math.round((count / total) * 100);
  if (rounded < 1) return "<1%";
  if (multiple && rounded >= 100) return ">99%";
  return `${rounded}%`;
}

function DistributionValue(props) {
  const rawPct = () => (props.total ? (props.count / props.total) * 100 : 0);
  return (
    <li class="dist-row">
      <span class="dist-val" title={props.value}>
        {props.value}
      </span>
      <span
        class="dist-pct"
        title={`${props.count} of ${props.total} occurrences`}
      >
        {distributionPctLabel(props.count, props.total, props.multiple)}
      </span>
      <span class="dist-bar" aria-hidden="true">
        <span style={`width:${Math.max(rawPct(), 2)}%`} />
      </span>
    </li>
  );
}

function DistributionValues(props) {
  return (
    <For each={props.values}>
      {(value) => (
        <DistributionValue
          value={value.value}
          count={value.count}
          total={props.total}
          multiple={props.multiple}
        />
      )}
    </For>
  );
}

function EventDetail(props) {
  const [raw, setRaw] = createSignal(false);
  const [payloadOpen, setPayloadOpen] = createSignal(false);

  async function loadGroupEvents(data) {
    const all = [];
    let total = 0;
    for (let page = 1; page <= 1000; page++) {
      const res = await api.events({
        webhook: data.webhook_name || "",
        summary: data.summary,
        page,
        pageSize: 100,
        includeBody: true,
      });
      const items = res.items || [];
      all.push(...items);
      total = res.total ?? all.length;
      if (!items.length || all.length >= total) break;
    }
    return { items: all, total: total || all.length };
  }

  const eventQuery = createQuery(() => ({
    queryKey: ["event", props.id],
    queryFn: () => api.event(props.id),
    enabled: props.id != null,
  }));

  const groupQuery = createQuery(() => {
    const data = eventQuery.data;
    return {
      queryKey: [
        "event-group",
        data?.webhook_name || "",
        data?.summary || "",
      ],
      queryFn: () => loadGroupEvents(data),
      enabled: !!data,
    };
  });

  createEffect(() => {
    props.id;
    setRaw(false);
    setPayloadOpen(false);
  });

  const ev = () => eventQuery.data || null;
  const loading = () => eventQuery.isPending;
  const error = () => eventQuery.error?.message || "";
  const groupEvents = () => {
    const data = groupQuery.data;
    if (data?.items?.length) return data.items;
    return ev() ? [ev()] : [];
  };
  const groupTotal = () => {
    const data = groupQuery.data;
    if (data?.total) return data.total;
    return ev() ? 1 : 0;
  };
  const groupLoading = () =>
    eventQuery.isPending || (!!eventQuery.data && groupQuery.isPending);

  createEffect(() => {
    const data = eventQuery.data;
    if (data) {
      document.title = `${data.summary} · Event Monitor`;
    } else if (eventQuery.isError) {
      document.title = "Event · Event Monitor";
    }
  });

  const groupIndex = createMemo(() =>
    groupEvents().findIndex((item) => item.id === props.id)
  );
  const groupHistogram = createMemo(() =>
    buildEventHistogram(groupEvents(), "all")
  );
  const currentBucketIndex = createMemo(() => {
    const event = ev();
    if (!event) return -1;
    const time = Date.parse(event.received_at);
    if (!Number.isFinite(time)) return -1;
    return groupHistogram().buckets.findIndex(
      (bucket) => time >= bucket.start && time <= bucket.end + 1
    );
  });
  const visibleHistogram = createMemo(() => {
    const hist = groupHistogram();
    const all = hist.buckets;
    let lastNonEmpty = -1;
    all.forEach((bucket, index) => {
      if (bucket.count > 0) lastNonEmpty = index;
    });
    const endLimit = lastNonEmpty >= 0 ? lastNonEmpty + 1 : all.length;
    const size = Math.min(10, endLimit);
    const current = currentBucketIndex();
    let startIndex =
      current >= 0 ? current - Math.floor(size / 2) : endLimit - size;
    startIndex = Math.max(0, Math.min(startIndex, endLimit - size));
    const buckets = all.slice(startIndex, startIndex + size);
    const event = ev();
    const time = event ? Date.parse(event.received_at) : NaN;
    const currentIndex = Number.isFinite(time)
      ? buckets.findIndex(
          (bucket) => time >= bucket.start && time <= bucket.end + 1
        )
      : -1;
    return {
      buckets,
      start: buckets.length ? buckets[0].start : hist.start,
      end: buckets.length ? buckets[buckets.length - 1].end : hist.end,
      max: Math.max(1, ...buckets.map((bucket) => bucket.count)),
      total: buckets.reduce((sum, bucket) => sum + bucket.count, 0),
      currentIndex,
    };
  });
  const olderEvent = () => {
    const index = groupIndex();
    return index >= 0 ? groupEvents()[index + 1] || null : null;
  };
  const newerEvent = () => {
    const index = groupIndex();
    return index > 0 ? groupEvents()[index - 1] || null : null;
  };

  const detailMessage = () => (ev() ? extractMessage(ev().body_json) : "");
  const petkitFields = () =>
    ev() ? extractPetkitFields(ev().body_json) : [];
  const networkFields = () =>
    ev() ? extractNetworkFields(ev().body_json) : [];
  const summaryDistribution = createMemo(() => {
    const current = ev();
    if (!current || !current.is_json || !current.body_json) return [];
    const keys = extractNetworkFields(current.body_json).map(([key]) => key);
    if (!keys.length) return [];
    const events = groupEvents();
    if (events.length <= 1) return [];
    const countsByKey = new Map(keys.map((key) => [key, new Map()]));
    for (const item of events) {
      if (!item.body_json) continue;
      for (const [key, raw] of extractNetworkFields(item.body_json)) {
        const counts = countsByKey.get(key);
        if (!counts) continue;
        const text = String(raw);
        counts.set(text, (counts.get(text) || 0) + 1);
      }
    }
    return keys
      .map((key) => {
        const counts = countsByKey.get(key);
        const sorted = [...counts.entries()].sort(
          (a, b) => b[1] - a[1] || a[0].localeCompare(b[0])
        );
        const total = sorted.reduce((sum, [, count]) => sum + count, 0);
        return {
          key,
          total,
          values: sorted.map(([value, count]) => ({ value, count })),
        };
      })
      .filter((entry) => entry.total > 0);
  });
  const showTable = () => !!ev() && ev().is_json && !raw();
  const payloadRows = () =>
    ev() && ev().is_json ? flattenPayload(ev().body_json) : [];
  const lastSeenInGroup = () => {
    const list = groupEvents();
    return list.length ? list[0].received_at : ev()?.received_at;
  };
  const firstSeenInGroup = () => {
    const list = groupEvents();
    return list.length ? list[list.length - 1].received_at : ev()?.received_at;
  };

  function copyPayload() {
    const event = ev();
    if (!event) return;
    const text = event.is_json ? prettyText(event.body_json) : event.body_text;
    if (navigator.clipboard?.writeText) {
      navigator.clipboard
        .writeText(text)
        .then(() => props.toast("Copied payload"))
        .catch(() => props.toast("Copy failed — select and copy manually", "error"));
    } else {
      props.toast("Copy failed — select and copy manually", "error");
    }
  }

  return (
    <section>
      <div class="detail-nav">
        <button class="btn sm" type="button" onClick={props.onBack}>
          <ChevronLeftIcon /> Events
        </button>
        <Show
          when={
            ev() &&
            !groupLoading() &&
            groupEvents().length > 1 &&
            groupIndex() >= 0
          }
        >
          <div class="occurrence-nav">
            <Show
              when={olderEvent()}
              fallback={
                <span class="btn sm disabled">
                  <ChevronLeftIcon /> Previous
                </span>
              }
            >
              <a
                class="btn sm"
                href={`events/${olderEvent().id}`}
                title="Older occurrence"
                onClick={(event) =>
                  props.onLinkClick(event, `events/${olderEvent().id}`)
                }
              >
                <ChevronLeftIcon /> Previous
              </a>
            </Show>
            <Show
              when={newerEvent()}
              fallback={
                <span class="btn sm disabled">
                  Next <ChevronRightIcon />
                </span>
              }
            >
              <a
                class="btn sm"
                href={`events/${newerEvent().id}`}
                title="Newer occurrence"
                onClick={(event) =>
                  props.onLinkClick(event, `events/${newerEvent().id}`)
                }
              >
                Next <ChevronRightIcon />
              </a>
            </Show>
          </div>
        </Show>
      </div>

      <Show
        when={ev()}
        fallback={
          loading() ? (
            <DetailSkeleton />
          ) : (
            <div class="panel">
              <div class="empty error" role="alert">
                <strong>Couldn't load event</strong>
                {error()}
                <div class="empty-actions">
                  <button
                    class="btn sm"
                    type="button"
                    onClick={() => eventQuery.refetch()}
                  >
                    <RefreshIcon /> Retry
                  </button>
                </div>
              </div>
            </div>
          )
        }
      >
        <div class="detail-head">
          <div class="detail-head-main">
            <h1 class="detail-title">{ev().summary}</h1>
            <Show when={detailMessage()}>
              <p class="detail-message">{detailMessage()}</p>
            </Show>
            <div class="detail-meta">
              <Show when={ev().webhook_name}>
                <div class="detail-meta-primary">
                  <span class="detail-webhook">
                    <span
                      class="webhook-swatch"
                      style={`--tag-color:${webhookColor(ev().webhook_name, ev().webhook_id)}`}
                      aria-hidden="true"
                    />
                    {ev().webhook_name}
                  </span>
                </div>
              </Show>
              <div class="detail-meta-line">
                <span>Event #{ev().id}</span>
                <span class="meta-sep" aria-hidden="true">·</span>
                <span>{ev().content_type || "—"}</span>
                <span class="meta-sep" aria-hidden="true">·</span>
                <span>{fmtDate(ev().received_at)}</span>
              </div>
            </div>
          </div>
          <Show
            when={
              !groupLoading() &&
              groupTotal() > 1 &&
              groupEvents().length > 0
            }
          >
            <div class="detail-head-chart">
              <div
                class="occ-spark"
                role="img"
                aria-label={`${groupTotal()} occurrences in group; showing last ${visibleHistogram().buckets.length} cycles from ${fmtShortDate(visibleHistogram().start)} to ${fmtShortDate(visibleHistogram().end)}; ${visibleHistogram().total} events in view; peak ${visibleHistogram().max} per bucket`}
              >
                <For each={visibleHistogram().buckets}>
                  {(bucket, index) => {
                    const max = () => visibleHistogram().max || 1;
                    const intensity = () =>
                      bucket.count
                        ? Math.round(20 + 80 * (bucket.count / max()))
                        : 0;
                    return (
                      <span
                        class="mini-bar"
                        classList={{
                          zero: bucket.count === 0,
                          current: index() === visibleHistogram().currentIndex,
                        }}
                        style={`--intensity:${intensity()}%`}
                        title={`${bucket.count} ${
                          bucket.count === 1 ? "event" : "events"
                        }${
                          index() === visibleHistogram().currentIndex
                            ? " (current event)"
                            : ""
                        }`}
                      />
                    );
                  }}
                </For>
              </div>
            </div>
          </Show>
        </div>

        <div class="detail-layout">
          <aside class="detail-sidebar">
            <div class="card sidebar-card">
              <div class="side-block">
                <h2 class="side-title">Details</h2>
                <dl class="meta-list">
                  <div class="meta-row">
                    <dt>Source</dt>
                    <dd class="mono">{ev().source_ip || "—"}</dd>
                  </div>
                  <div class="meta-row">
                    <dt>Size</dt>
                    <dd>{fmtBytes(ev().size_bytes)}</dd>
                  </div>
                  <Show when={!groupLoading() && groupTotal() > 1}>
                    <div class="meta-row">
                      <dt>First seen</dt>
                      <dd>{fmtDate(firstSeenInGroup())}</dd>
                    </div>
                    <div class="meta-row">
                      <dt>Last seen</dt>
                      <dd>{fmtDate(lastSeenInGroup())}</dd>
                    </div>
                  </Show>
                </dl>
              </div>
            </div>
            <Show
              when={!groupLoading() && summaryDistribution().length > 0}
            >
              <div class="card sidebar-card">
                <div class="side-block">
                  <h2 class="side-title">Network distribution</h2>
                  <div class="dist-list">
                    <For each={summaryDistribution()}>
                      {(entry) => {
                        const topValues = entry.values.slice(0, 3);
                        const otherValues = entry.values.slice(3);
                        const otherCount = otherValues.reduce(
                          (sum, item) => sum + item.count,
                          0
                        );
                        const otherRawPct = entry.total
                          ? (otherCount / entry.total) * 100
                          : 0;
                        return (
                          <div class="dist-key">
                            <div class="dist-key-head">
                              <span class="dist-key-name" title={entry.key}>
                                {entry.key}
                              </span>
                            </div>
                            <ul class="dist-rows">
                              <DistributionValues
                                values={topValues}
                                total={entry.total}
                                multiple={entry.values.length > 1}
                              />
                            </ul>
                            <Show when={otherValues.length > 0}>
                              <details class="dist-other">
                                <summary
                                  title={`${otherCount} of ${entry.total} occurrences across ${otherValues.length} other values`}
                                >
                                  <span class="dist-val">Other</span>
                                  <span class="dist-pct">
                                    {distributionPctLabel(
                                      otherCount,
                                      entry.total,
                                      true
                                    )}
                                  </span>
                                  <span class="dist-bar" aria-hidden="true">
                                    <span
                                      style={`width:${Math.max(otherRawPct, 2)}%`}
                                    />
                                  </span>
                                </summary>
                                <ul class="dist-rows dist-other-rows">
                                  <DistributionValues
                                    values={otherValues}
                                    total={entry.total}
                                    multiple={true}
                                  />
                                </ul>
                              </details>
                            </Show>
                          </div>
                        );
                      }}
                    </For>
                  </div>
                </div>
              </div>
            </Show>
          </aside>

          <div class="detail-main">
            <Show when={petkitFields().length > 0}>
              <div class="card petkit-card">
                <div class="card-head">
                  <h2>PetKit</h2>
                </div>
                <table class="payload-table fields-table petkit-table">
                  <tbody>
                    <For each={petkitFields()}>
                      {([key, value]) => (
                        <tr>
                          <th scope="row" title={key}>
                            {key}
                          </th>
                          <td title={String(value)}>{String(value)}</td>
                        </tr>
                      )}
                    </For>
                  </tbody>
                </table>
              </div>
            </Show>

            <Show when={networkFields().length > 0}>
              <div class="card network-card">
                <div class="card-head">
                  <h2>Network</h2>
                </div>
                <table class="payload-table fields-table network-table">
                  <tbody>
                    <For each={networkFields()}>
                      {([key, value]) => (
                        <tr>
                          <th scope="row" title={key}>
                            {key}
                          </th>
                          <td title={String(value)}>{String(value)}</td>
                        </tr>
                      )}
                    </For>
                  </tbody>
                </table>
              </div>
            </Show>

            <div class="card">
              <div class="card-head">
                <button
                  class="payload-toggle"
                  type="button"
                  aria-expanded={payloadOpen()}
                  aria-controls="payload-body"
                  onClick={() => setPayloadOpen((value) => !value)}
                >
                  <span
                    class="payload-chevron"
                    classList={{ open: payloadOpen() }}
                    aria-hidden="true"
                  >
                    <ChevronRightIcon />
                  </span>
                  <h2>Payload</h2>
                </button>
                <Show when={payloadOpen()}>
                  <div class="copy-row">
                    <Show when={!showTable()}>
                      <button
                        class="btn sm"
                        type="button"
                        onClick={copyPayload}
                      >
                        <CopyIcon /> Copy body
                      </button>
                    </Show>
                    <Show when={ev().is_json}>
                      <button
                        class="btn sm"
                        type="button"
                        onClick={() => setRaw((value) => !value)}
                      >
                        {raw() ? (
                          <>
                            <TableIcon /> Table
                          </>
                        ) : (
                          <>
                            <CodeIcon /> Raw payload
                          </>
                        )}
                      </button>
                    </Show>
                  </div>
                </Show>
              </div>
              <Show when={payloadOpen()}>
                <div id="payload-body">
                  <Show
                    when={showTable()}
                    fallback={
                      <Show
                        when={ev().is_json}
                        fallback={<pre class="code">{ev().body_text}</pre>}
                      >
                        <pre
                          class="code"
                          innerHTML={highlightJson(ev().body_json)}
                        />
                      </Show>
                    }
                  >
                    <div class="payload-table-wrap">
                      <table class="payload-table">
                        <tbody>
                          <For each={payloadRows()}>
                            {([key, value]) => (
                              <tr>
                                <th scope="row" title={key}>
                                  {key}
                                </th>
                                <td title={String(value)}>{value}</td>
                              </tr>
                            )}
                          </For>
                        </tbody>
                      </table>
                    </div>
                  </Show>
                </div>
              </Show>
            </div>
          </div>
        </div>
      </Show>
    </section>
  );
}

function SettingsView(props) {
  const queryClient = useQueryClient();
  const settingsQuery = createQuery(() => ({
    queryKey: ["settings"],
    queryFn: () => api.settings(),
  }));
  const settings = () => settingsQuery.data || null;
  const loading = () => settingsQuery.isPending;
  const error = () => settingsQuery.error?.message || "";
  const [retention, setRetention] = createSignal("90");
  const [saving, setSaving] = createSignal(false);
  const [creatingWebhook, setCreatingWebhook] = createSignal(false);
  const [busyWebhookId, setBusyWebhookId] = createSignal(null);
  const [newWebhookName, setNewWebhookName] = createSignal("");
  const [rotatingMcp, setRotatingMcp] = createSignal(false);
  let retentionInitialized = false;

  createEffect(() => {
    const data = settingsQuery.data;
    if (data && !retentionInitialized) {
      retentionInitialized = true;
      setRetention(String(data.retention_days));
    }
  });

  async function invalidateSettings() {
    await Promise.all([
      queryClient.invalidateQueries({ queryKey: ["settings"] }),
      queryClient.invalidateQueries({ queryKey: ["groups"] }),
    ]);
  }

  function urlBase(port) {
    const current = settings();
    if (!current) return "";
    const configured = (current.webhook_host || "").trim();
    if (/^https?:\/\//i.test(configured)) return configured.replace(/\/+$/, "");
    return `http://${configured || window.location.hostname}:${port}`;
  }

  const webhookUrl = (token) => `${urlBase(settings().webhook_port)}/hook/${token}`;
  const mcpUrl = () => `${urlBase(settings().mcp_port)}/mcp/${settings().mcp_token}`;

  async function copyText(text, label, input) {
    try {
      await navigator.clipboard.writeText(text);
      props.toast(`Copied ${label}`);
    } catch {
      input?.select();
      props.toast("Press ⌘C / Ctrl+C to copy");
    }
  }

  async function copyWebhook(webhook, event) {
    const input = event.currentTarget
      .closest(".webhook-item")
      ?.querySelector("input");
    await copyText(webhookUrl(webhook.token), `${webhook.name} URL`, input);
  }

  async function copyMcp(event) {
    const input = event.currentTarget.closest(".url-box")?.querySelector("input");
    await copyText(mcpUrl(), "MCP URL", input);
  }

  async function rotateMcp() {
    if (
      !confirm("Rotate the MCP token? The old MCP URL stops working immediately.")
    ) {
      return;
    }
    setRotatingMcp(true);
    try {
      await api.rotateMcpToken();
      await invalidateSettings();
      props.toast("MCP token rotated");
    } catch (err) {
      props.toast(err?.message || "Token rotation failed", "error");
    } finally {
      setRotatingMcp(false);
    }
  }

  async function createWebhook() {
    if (creatingWebhook()) return;
    const name = newWebhookName().trim();
    if (!name) {
      props.toast("Enter a webhook name", "error");
      return;
    }
    setCreatingWebhook(true);
    try {
      const res = await api.createWebhook(name);
      setNewWebhookName("");
      await invalidateSettings();
      props.toast(`Webhook "${res.webhook.name}" created`);
    } catch (err) {
      props.toast(err?.message || "Couldn't create webhook", "error");
    } finally {
      setCreatingWebhook(false);
    }
  }

  async function rotateWebhook(webhook) {
    if (
      !confirm(
        `Rotate "${webhook.name}"? Its old URL stops working immediately.`
      )
    ) {
      return;
    }
    setBusyWebhookId(webhook.id);
    try {
      await api.rotateWebhook(webhook.id);
      await invalidateSettings();
      props.toast(`Rotated ${webhook.name} URL`);
    } catch (err) {
      props.toast(err?.message || "Token rotation failed", "error");
    } finally {
      setBusyWebhookId(null);
    }
  }

  async function deleteWebhook(webhook) {
    if (!confirm(`Delete "${webhook.name}"? Existing events are kept.`)) return;
    setBusyWebhookId(webhook.id);
    try {
      await api.deleteWebhook(webhook.id);
      await invalidateSettings();
      props.toast(`Webhook "${webhook.name}" deleted`);
    } catch (err) {
      props.toast(err?.message || "Couldn't delete webhook", "error");
    } finally {
      setBusyWebhookId(null);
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
      await invalidateSettings();
      props.toast(`Retention saved (${res.retention_days} days)`);
    } catch (err) {
      props.toast(err?.message || "Couldn't save retention", "error");
    } finally {
      setSaving(false);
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
            <div class="empty error" role="alert">
              <strong>Couldn't load settings</strong>
              {error()}
              <div class="empty-actions">
                <button
                  class="btn sm"
                  type="button"
                  onClick={() => settingsQuery.refetch()}
                >
                  <RefreshIcon /> Retry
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
                  <h2>Webhooks</h2>
                </div>
                <div class="card-body">
                  <div class="webhook-list">
                    <For each={settings().webhooks}>
                      {(webhook) => (
                        <div class="webhook-item">
                          <div class="webhook-item-head">
                            <div class="webhook-item-title">
                              <span
                                class="webhook-swatch"
                                style={`--tag-color:${webhookColor(webhook.name, webhook.id)}`}
                                aria-hidden="true"
                              />
                              <span class="webhook-name">{webhook.name}</span>
                              <span class="webhook-count">
                                {webhook.event_count}{" "}
                                {webhook.event_count === 1 ? "event" : "events"}
                              </span>
                            </div>
                            <div class="webhook-actions">
                              <button
                                class="btn sm"
                                type="button"
                                disabled={busyWebhookId() === webhook.id}
                                onClick={() => rotateWebhook(webhook)}
                              >
                                <RefreshIcon /> Rotate
                              </button>
                              <button
                                class="btn sm danger"
                                type="button"
                                disabled={
                                  busyWebhookId() === webhook.id ||
                                  settings().webhooks.length <= 1
                                }
                                title={
                                  settings().webhooks.length <= 1
                                    ? "Keep at least one webhook"
                                    : ""
                                }
                                onClick={() => deleteWebhook(webhook)}
                              >
                                <TrashIcon /> Delete
                              </button>
                            </div>
                          </div>
                          <div class="copy-input">
                            <input
                              class="control"
                              readonly
                              aria-label={`${webhook.name} webhook URL`}
                              value={webhookUrl(webhook.token)}
                            />
                            <button
                              class="copy-icon-btn"
                              type="button"
                              title="Copy webhook URL"
                              aria-label={`Copy ${webhook.name} URL`}
                              onClick={(event) => copyWebhook(webhook, event)}
                            >
                              <CopyIcon />
                            </button>
                          </div>
                        </div>
                      )}
                    </For>
                  </div>
                  <Show when={settings().webhooks.length <= 1}>
                    <p class="hint">
                      At least one webhook is required; the last one can’t be deleted.
                    </p>
                  </Show>
                  <div class="webhook-create">
                    <label class="field-label" for="newWebhookName">
                      New webhook
                    </label>
                    <div class="url-box">
                      <input
                        class="control"
                        id="newWebhookName"
                        type="text"
                        maxlength="80"
                        disabled={creatingWebhook()}
                        placeholder="Name (e.g. UniFi alarms)"
                        value={newWebhookName()}
                        onInput={(event) =>
                          setNewWebhookName(event.currentTarget.value)
                        }
                        onKeyDown={(event) => {
                          if (event.key === "Enter") {
                            event.preventDefault();
                            createWebhook();
                          }
                        }}
                      />
                      <button
                        class="btn primary"
                        type="button"
                        disabled={creatingWebhook()}
                        onClick={createWebhook}
                      >
                        <PlusIcon /> Create
                      </button>
                    </div>
                  </div>
                  <p class="hint">
                    Any content type up to 64 KB. Keep webhook URLs private.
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
                      <CheckIcon /> Save
                    </button>
                    <span class="note">Cleanup runs hourly; older events are deleted.</span>
                  </div>
                </div>
              </div>

              <div class="card">
                <div class="card-head">
                  <h2>MCP server</h2>
                </div>
                <div class="card-body">
                  <label class="field-label" for="mcpUrl">
                    Streamable HTTP endpoint
                  </label>
                  <div class="url-box">
                    <div class="copy-input">
                      <input
                        class="control"
                        id="mcpUrl"
                        readonly
                        value={mcpUrl()}
                      />
                      <button
                        class="copy-icon-btn"
                        type="button"
                        title="Copy MCP URL"
                        aria-label="Copy MCP URL"
                        onClick={copyMcp}
                      >
                        <CopyIcon />
                      </button>
                    </div>
                    <button
                      class="btn"
                      type="button"
                      disabled={rotatingMcp()}
                      onClick={rotateMcp}
                    >
                      <RefreshIcon /> Rotate
                    </button>
                  </div>
                  <p class="hint">
                    Add as a remote MCP server URL. The token in the URL is the
                    credential — keep it private.
                  </p>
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
                </div>
              </div>

              <div class="card">
                <div class="card-head">
                  <h2>About</h2>
                </div>
                <div class="card-body about-body">
                  <table class="about-table">
                    <tbody>
                      <tr>
                        <th scope="row">App</th>
                        <td>Event Monitor</td>
                      </tr>
                      <tr>
                        <th scope="row">Version</th>
                        <td>{settings().version}</td>
                      </tr>
                      <tr>
                        <th scope="row">UI</th>
                        <td>HA ingress panel</td>
                      </tr>
                      <tr>
                        <th scope="row">Storage</th>
                        <td>
                          <span class="kbd">/data/events.db</span>
                        </td>
                      </tr>
                      <tr>
                        <th scope="row">Webhook port</th>
                        <td class="mono">{settings().webhook_port}</td>
                      </tr>
                      <tr>
                        <th scope="row">MCP port</th>
                        <td class="mono">{settings().mcp_port}</td>
                      </tr>
                    </tbody>
                  </table>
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
