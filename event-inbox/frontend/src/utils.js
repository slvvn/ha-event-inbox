const WEBHOOK_COLORS = [
  "#03a9f4",
  "#10b981",
  "#f59e0b",
  "#ef4444",
  "#8b5cf6",
  "#ec4899",
  "#14b8a6",
  "#f97316",
  "#6366f1",
  "#84cc16",
];

function hashString(value) {
  let hash = 2166136261;
  for (let i = 0; i < value.length; i++) {
    hash ^= value.charCodeAt(i);
    hash = Math.imul(hash, 16777619);
  }
  return hash >>> 0;
}

function seededRandom(seed) {
  let t = (seed + 0x6d2b79f5) >>> 0;
  t = Math.imul(t ^ (t >>> 15), t | 1);
  t ^= t + Math.imul(t ^ (t >>> 7), t | 61);
  return ((t ^ (t >>> 14)) >>> 0) / 4294967296;
}

export function webhookColor(name, id) {
  const seed = hashString(`${id ?? ""}:${name ?? ""}`);
  return WEBHOOK_COLORS[Math.floor(seededRandom(seed) * WEBHOOK_COLORS.length)];
}

export function fmtShortDate(value) {
  if (value === null || value === undefined) return "—";
  const d = new Date(value);
  if (Number.isNaN(d.getTime())) return String(value);
  return d.toLocaleString(undefined, {
    month: "short",
    day: "numeric",
    hour: "2-digit",
    minute: "2-digit",
  });
}

export function buildEventHistogram(events, range, now = Date.now(), bucketCount = 24) {
  const rangeMs = {
    "1h": 60 * 60 * 1000,
    "1": 24 * 60 * 60 * 1000,
    "7": 7 * 24 * 60 * 60 * 1000,
    "30": 30 * 24 * 60 * 60 * 1000,
  };
  const times = (events || [])
    .map((ev) => Date.parse(ev.received_at))
    .filter((t) => Number.isFinite(t));

  let start;
  let end;
  if (rangeMs[range]) {
    end = now;
    start = end - rangeMs[range];
  } else {
    const minT = times.length ? Math.min(...times) : now - 3600 * 1000;
    const maxT = times.length ? Math.max(...times) : now;
    end = Math.max(now, maxT);
    start = Math.min(minT, end - 3600 * 1000);
  }

  const span = Math.max(1, end - start);
  const step = span / bucketCount;
  const counts = new Array(bucketCount).fill(0);
  for (const t of times) {
    if (t < start || t > end + 1) continue;
    let index = Math.floor((t - start) / step);
    if (index >= bucketCount) index = bucketCount - 1;
    if (index < 0) index = 0;
    counts[index] += 1;
  }

  return {
    start,
    end,
    max: Math.max(1, ...counts),
    buckets: counts.map((count, index) => ({
      count,
      start: start + index * step,
      end: start + (index + 1) * step,
    })),
  };
}

export function fmtBytes(n) {
  const value = Number(n) || 0;
  if (value < 1024) return value + " B";
  if (value < 1024 * 1024) return (value / 1024).toFixed(1) + " KB";
  return (value / (1024 * 1024)).toFixed(1) + " MB";
}

export function relTime(iso) {
  if (!iso) return "—";
  const t = Date.parse(iso);
  if (Number.isNaN(t)) return iso;
  const s = Math.max(0, Math.round((Date.now() - t) / 1000));
  if (s < 45) return "just now";
  if (s < 3600) return Math.round(s / 60) + "m ago";
  if (s < 86400) return Math.round(s / 3600) + "h ago";
  return Math.round(s / 86400) + "d ago";
}

export function fmtDate(iso) {
  if (!iso) return "—";
  const d = new Date(iso);
  if (Number.isNaN(d.getTime())) return iso;
  return d.toLocaleString(undefined, {
    year: "numeric",
    month: "short",
    day: "2-digit",
    hour: "2-digit",
    minute: "2-digit",
    second: "2-digit",
  });
}

export function kindOf(contentType) {
  const ct = String(contentType || "").toLowerCase();
  if (ct.includes("json")) return "json";
  if (ct.startsWith("text/")) return "text";
  return "other";
}

function escapeHtml(s) {
  return String(s).replace(/[&<>"']/g, (c) => ({
    "&": "&amp;",
    "<": "&lt;",
    ">": "&gt;",
    '"': "&quot;",
    "'": "&#39;",
  })[c]);
}

export function prettyText(value) {
  return JSON.stringify(value, null, 2);
}

export function highlightJson(value) {
  const text = prettyText(value);
  const tokenRe =
    /("(?:\u005cu[\da-fA-F]{4}|\u005c[^u]|[^\u005c"])*"(?:\s*:)?|\b(?:true|false|null)\b|-?\d+(?:\.\d+)?(?:[eE][+-]?\d+)?)/g;
  let out = "";
  let lastIndex = 0;
  let match;
  while ((match = tokenRe.exec(text)) !== null) {
    out += escapeHtml(text.slice(lastIndex, match.index));
    const token = match[0];
    let cls = "j-number";
    if (/^"/.test(token)) cls = /:\s*$/.test(token) ? "j-key" : "j-string";
    else if (/true|false/.test(token)) cls = "j-bool";
    else if (/null/.test(token)) cls = "j-null";
    out += `<span class="${cls}">${escapeHtml(token)}</span>`;
    lastIndex = tokenRe.lastIndex;
  }
  out += escapeHtml(text.slice(lastIndex));
  return out;
}

function formatPayloadValue(value) {
  if (typeof value === "string") return value;
  if (value === null) return "null";
  if (typeof value === "object") return JSON.stringify(value);
  return String(value);
}

export function flattenPayload(value) {
  const rows = [];
  const walk = (node, path) => {
    if (Array.isArray(node)) {
      if (node.length === 0) {
        rows.push([path || "[]", "[]"]);
        return;
      }
      node.forEach((item, index) => walk(item, `${path}[${index}]`));
      return;
    }
    if (node && typeof node === "object") {
      const entries = Object.entries(node);
      if (entries.length === 0) {
        rows.push([path || "{}", "{}"]);
        return;
      }
      for (const [key, child] of entries) {
        walk(child, path ? `${path}.${key}` : key);
      }
      return;
    }
    rows.push([path || "Value", formatPayloadValue(node)]);
  };
  walk(value, "");
  return rows;
}

export function extractFields(body) {
  const out = [];
  if (!body || typeof body !== "object" || Array.isArray(body)) return out;

  const params =
    body.parameters &&
    typeof body.parameters === "object" &&
    !Array.isArray(body.parameters)
      ? body.parameters
      : {};
  const maps = [params, body];

  const get = (keys) => {
    for (const map of maps) {
      for (const key of keys) {
        const value = map?.[key];
        if (
          value !== undefined &&
          value !== null &&
          value !== "" &&
          typeof value !== "object"
        ) {
          return value;
        }
      }
    }
    return undefined;
  };

  const add = (label, value) => {
    if (
      value !== undefined &&
      value !== null &&
      value !== "" &&
      typeof value !== "object"
    ) {
      out.push([label, value]);
    }
  };

  add("Name", get(["name", "title", "event", "alert"]));
  add("Message", get(["message", "msg", "description"]));
  add("Severity", get(["severity", "level"]));
  add(
    "Device",
    get([
      "UNIFIsrcClientAlias",
      "UNIFIsrcClientHostname",
      "device",
      "host",
      "hostname",
      "client_name",
      "source_name",
    ])
  );
  add("Source IP", get(["UNIFIsrcClientIp", "source_ip", "ip"]));
  add("Zone", get(["UNIFIsrcZone", "zone"]));
  add("Policy", get(["UNIFIpolicyName", "policy_name", "policy"]));
  add("Risk", get(["UNIFIrisk", "risk"]));

  const proto = get(["proto", "protocol"]);
  if (proto) {
    const spt = get(["spt", "source_port"]);
    const dpt = get(["dpt", "destination_port"]);
    add("Traffic", `${proto} ${spt ?? "?"} → ${dpt ?? "?"}`);
  }

  add(
    "Destination",
    get([
      "UNIFIdstDeviceName",
      "UNIFIdstDeviceIp",
      "destination",
      "destination_name",
      "dst_ip",
    ])
  );
  add("Alarm time", get(["UNIFItcTime", "time", "timestamp"]));

  if (!out.length) {
    for (const key of Object.keys(body)) {
      if (out.length >= 12) break;
      const value = body[key];
      if (
        value !== undefined &&
        value !== null &&
        typeof value !== "object"
      ) {
        out.push([key, value]);
      }
    }
  }

  return out.slice(0, 12);
}
