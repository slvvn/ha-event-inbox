function baseUrl() {
  const base = document.baseURI || window.location.href;
  return base.endsWith("/") ? base : base + "/";
}

async function request(path, options = {}) {
  const { headers = {}, ...rest } = options;
  const res = await fetch(new URL(path.replace(/^\//, ""), baseUrl()), {
    headers: { Accept: "application/json", ...headers },
    ...rest,
  });
  let data = null;
  try {
    data = await res.json();
  } catch {
    // Non-JSON response (e.g. proxy error page).
  }
  if (!res.ok) {
    let message =
      (data && (data.error || data.detail)) || `Request failed (${res.status})`;
    if (Array.isArray(message)) {
      message = message.map((item) => item?.msg || JSON.stringify(item)).join("; ");
    }
    throw new Error(typeof message === "string" ? message : JSON.stringify(message));
  }
  return data;
}

function eventParams({ q = "", range = "", webhook = "", webhook_id = null, summary = "", networkFilters = [], page = 1, pageSize = 0, includeBody = false } = {}) {
  const params = new URLSearchParams();
  if (q) params.set("q", q);
  if (range && range !== "all") params.set("range", range);
  if (webhook) params.set("webhook", webhook);
  if (webhook_id !== null && webhook_id !== undefined && webhook_id !== "") {
    params.set("webhook_id", String(webhook_id));
  }
  if (summary) params.set("summary", summary);
  if (networkFilters && networkFilters.length) {
    params.set("network_filters", JSON.stringify(networkFilters));
  }
  if (page > 1) params.set("page", String(page));
  if (pageSize) params.set("page_size", String(pageSize));
  if (includeBody) params.set("include_body", "1");
  return params.toString();
}

export const api = {
  events(options = {}) {
    const qs = eventParams(options);
    return request("api/events" + (qs ? "?" + qs : ""));
  },
  groups(options = {}) {
    const qs = eventParams(options);
    return request("api/groups" + (qs ? "?" + qs : ""));
  },
  networkFields() {
    return request("api/network/fields");
  },
  networkValues({ key = "", range = "", webhook = "" } = {}) {
    const params = new URLSearchParams();
    if (key) params.set("key", key);
    if (range && range !== "all") params.set("range", range);
    if (webhook) params.set("webhook", webhook);
    const qs = params.toString();
    return request("api/network/values" + (qs ? "?" + qs : ""));
  },
  event(id) {
    return request("api/events/" + encodeURIComponent(id));
  },
  eventGroup(id) {
    return request("api/events/" + encodeURIComponent(id) + "/group");
  },
  deleteEvent(id) {
    return request("api/events/" + encodeURIComponent(id), { method: "DELETE" });
  },
  setEventSeverity(id, severity) {
    return request("api/events/" + encodeURIComponent(id) + "/severity", {
      method: "PUT",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ severity }),
    });
  },
  settings() {
    return request("api/settings");
  },
  webhooks() {
    return request("api/webhooks");
  },
  saveSettings(retention_days) {
    return request("api/settings", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ retention_days }),
    });
  },
  createWebhook(name) {
    return request("api/webhooks", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ name }),
    });
  },
  rotateWebhook(id) {
    return request(`api/webhooks/${encodeURIComponent(id)}/rotate`, {
      method: "POST",
    });
  },
  deleteWebhook(id) {
    return request(`api/webhooks/${encodeURIComponent(id)}`, {
      method: "DELETE",
    });
  },
  rotateMcpToken() {
    return request("api/mcp/rotate-token", { method: "POST" });
  },
};
