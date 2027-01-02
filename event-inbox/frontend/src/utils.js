// Identity palette: cool hues + violet/pink/coral only, so webhook tags don't
// read as success/warning/danger status badges.
const WEBHOOK_COLORS = [
  "#03a9f4",
  "#0ea5e9",
  "#06b6d4",
  "#14b8a6",
  "#6366f1",
  "#8b5cf6",
  "#a855f7",
  "#d946ef",
  "#ec4899",
  "#f472b6",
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

export function fmtClock(value) {
  if (value === null || value === undefined) return "—";
  const d = new Date(value);
  if (Number.isNaN(d.getTime())) return String(value);
  return d.toLocaleTimeString(undefined, {
    hour: "2-digit",
    minute: "2-digit",
  });
}

export function fmtBucketRange(start, end) {
  const a = new Date(start);
  const b = new Date(end);
  if (Number.isNaN(a.getTime()) || Number.isNaN(b.getTime())) return "—";
  if (a.toDateString() === b.toDateString()) {
    return `${fmtClock(start)} – ${fmtClock(end)}`;
  }
  return `${fmtShortDate(start)} – ${fmtShortDate(end)}`;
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

function cssColorLuminance(value) {
  const text = String(value || "").trim();
  let rgb = null;
  const hex = text.match(/^#([0-9a-f]{3}|[0-9a-f]{6})$/i);
  if (hex) {
    const h =
      hex[1].length === 3
        ? hex[1].split("").map((c) => c + c).join("")
        : hex[1];
    rgb = [0, 2, 4].map((i) => parseInt(h.slice(i, i + 2), 16));
  } else {
    const match = text.match(/rgba?\(([^)]+)\)/i);
    if (match) {
      const parts = match[1].split(/[,\s/]+/).map(Number).filter(Number.isFinite);
      if (parts.length >= 3) rgb = parts.slice(0, 3);
    }
  }
  if (!rgb) return null;
  const [r, g, b] = rgb.map((c) => {
    const value = Math.max(0, Math.min(255, c)) / 255;
    return value <= 0.04045 ? value / 12.92 : ((value + 0.055) / 1.055) ** 2.4;
  });
  return 0.2126 * r + 0.7152 * g + 0.0722 * b;
}

export function detectHostTheme() {
  try {
    if (!window.parent || window.parent === window) return null;
    const doc = window.parent.document;
    if (!doc || !doc.documentElement) return null;
    const style = window.parent.getComputedStyle(doc.documentElement);
    const scheme = String(
      style.colorScheme || style.getPropertyValue("color-scheme") || ""
    ).toLowerCase();
    if (scheme.includes("dark") && !scheme.includes("light")) return "dark";
    if (scheme.includes("light") && !scheme.includes("dark")) return "light";
    let bg =
      style.getPropertyValue("--primary-background-color") ||
      style.getPropertyValue("--card-background-color");
    if (!bg && doc.body) {
      bg = window.parent.getComputedStyle(doc.body).backgroundColor;
    }
    const luminance = cssColorLuminance(bg);
    if (luminance !== null) return luminance < 0.35 ? "dark" : "light";
  } catch {
    // Cross-origin or unavailable parent document.
  }
  return null;
}

export function watchThemeChanges(callback) {
  const cleanups = [];
  try {
    if (window.parent && window.parent !== window) {
      const doc = window.parent.document;
      if (doc && doc.documentElement) {
        const observer = new MutationObserver(callback);
        observer.observe(doc.documentElement, { attributes: true });
        if (doc.head) {
          observer.observe(doc.head, {
            childList: true,
            subtree: true,
            characterData: true,
            attributes: true,
          });
        }
        cleanups.push(() => observer.disconnect());
      }
    }
  } catch {
    // Parent not accessible.
  }
  try {
    const media = window.matchMedia?.("(prefers-color-scheme: dark)");
    if (media?.addEventListener) {
      media.addEventListener("change", callback);
      cleanups.push(() => media.removeEventListener("change", callback));
    }
  } catch {
    // matchMedia unavailable.
  }
  return () => {
    for (const cleanup of cleanups) {
      try {
        cleanup();
      } catch {
        // ignore
      }
    }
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

export const NETWORK_FIELD_DEFS = [
  ["action", "Action"],
  ["direction", "Direction"],
  ["protocol", "Protocol"],
  ["source", "Source"],
  ["source_ip", "Source IP"],
  ["source_port", "Source port"],
  ["source_mac", "Source MAC"],
  ["source_zone", "Source zone"],
  ["destination", "Destination"],
  ["destination_ip", "Destination IP"],
  ["destination_port", "Destination port"],
  ["destination_domain", "Destination domain"],
  ["destination_zone", "Destination zone"],
  ["policy", "Policy"],
  ["policy_type", "Policy type"],
  ["category", "Category"],
  ["application", "Application"],
  ["risk", "Risk"],
  ["time", "Time"],
];

export function extractNetworkFields(body) {
  if (!body || typeof body !== "object" || Array.isArray(body)) return [];
  const network = body.network;
  if (!network || typeof network !== "object" || Array.isArray(network)) {
    return [];
  }
  const rows = [];
  const seen = new Set();
  const add = (key, label) => {
    const value = network[key];
    if (value === undefined || value === null || value === "") return;
    seen.add(key);
    rows.push([
      label || key,
      typeof value === "object" ? JSON.stringify(value) : String(value),
    ]);
  };
  for (const [key, label] of NETWORK_FIELD_DEFS) {
    add(key, label);
  }
  for (const key of Object.keys(network)) {
    if (!seen.has(key)) add(key, key);
  }
  return rows;
}

export function extractMessage(body) {
  if (!body || typeof body !== "object" || Array.isArray(body)) return "";
  for (const key of ["message", "msg", "description"]) {
    const value = body[key];
    if (
      value !== undefined &&
      value !== null &&
      value !== "" &&
      typeof value !== "object"
    ) {
      return String(value);
    }
  }
  return "";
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
  const network =
    body.network &&
    typeof body.network === "object" &&
    !Array.isArray(body.network)
      ? body.network
      : {};
  const maps = [network, params, body];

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
      "source",
    ])
  );
  add("Source IP", get(["UNIFIsrcClientIp", "source_ip", "ip"]));
  add("Zone", get(["UNIFIsrcZone", "source_zone", "zone"]));
  add("Policy", get(["UNIFIpolicyName", "UNIFIfirewallPolicy", "policy_name", "policy"]));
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
      "destination_ip",
      "destination_name",
      "destination_domain",
      "dst_ip",
    ])
  );
  add("Alarm time", get(["UNIFItcTime", "UNIFIutcTime", "time", "timestamp"]));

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
