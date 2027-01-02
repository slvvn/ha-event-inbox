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

const PETKIT_EVENT_LABELS = {
  "1": "Error start",
  "2": "Error over",
  "3": "Work start",
  "4": "Mechanism step",
  "5": "Clean over",
  "6": "Dump over",
  "7": "Reset over",
  "8": "Deodorizing",
  "9": "Weight check (pet_in)",
  "10": "Toilet visit (pet_out)",
  "11": "Litter correction",
  "12": "Event 12",
  "13": "Stop step",
  "14": "Stop start",
  "15": "Stop pause",
  "16": "Stop continue",
  "17": "Light cycle",
  "18": "Litter calibration",
  "19": "Event 19",
  "20": "Pet appeared",
  "21": "Deodorant reset",
  "24": "Pet detection",
  "51": "BLE relay start",
  "53": "BLE relay data",
};

function petkitContent(value) {
  if (value && typeof value === "object" && !Array.isArray(value)) return value;
  if (typeof value === "string" && value.trim().startsWith("{")) {
    try {
      const parsed = JSON.parse(value);
      if (parsed && typeof parsed === "object" && !Array.isArray(parsed)) {
        return parsed;
      }
    } catch {
      return {};
    }
  }
  return {};
}

function petkitScalar(value) {
  if (typeof value === "boolean") return value ? "yes" : "no";
  if (value === null || value === undefined) return "";
  if (typeof value === "object") return JSON.stringify(value);
  return String(value);
}

function petkitBool(value) {
  if (typeof value === "boolean") return value;
  if (typeof value === "number") return value !== 0;
  if (typeof value === "string") {
    const low = value.trim().toLowerCase();
    if (["1", "true", "yes", "y"].includes(low)) return true;
    if (["0", "false", "no", "n"].includes(low)) return false;
  }
  return null;
}

export function extractPetkitFields(body) {
  if (!body || typeof body !== "object" || Array.isArray(body)) return [];
  const params =
    body.parameters &&
    typeof body.parameters === "object" &&
    !Array.isArray(body.parameters)
      ? body.parameters
      : {};
  const petkit =
    body.petkit && typeof body.petkit === "object" && !Array.isArray(body.petkit)
      ? body.petkit
      : {};
  const paramsPetkit =
    params.petkit &&
    typeof params.petkit === "object" &&
    !Array.isArray(params.petkit)
      ? params.petkit
      : {};
  const content = petkitContent(
    body.content ?? params.content ?? petkit.content
  );
  const maps = [content, paramsPetkit, petkit, params, body];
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
  const source = String(get(["source", "integration", "provider"]) || "");
  const device = String(
    get(["device", "device_name", "deviceName", "device_id", "deviceId"]) || ""
  );
  if (
    !source.toLowerCase().includes("petkit") &&
    !device.toLowerCase().includes("petkit") &&
    !body.petkit &&
    !paramsPetkit &&
    body.event_type === undefined &&
    body.eventType === undefined &&
    body.event_uid === undefined &&
    body.eventUid === undefined &&
    body.catId === undefined &&
    body.catName === undefined &&
    body.wasteDetected === undefined &&
    params.event_type === undefined &&
    params.eventType === undefined
  ) {
    return [];
  }
  const rows = [];
  const seen = new Set();
  const add = (label, value) => {
    if (value === undefined || value === null || value === "") return;
    const text = petkitScalar(value);
    if (!text) return;
    if (seen.has(label)) return;
    seen.add(label);
    rows.push([label, text]);
  };
  const eventType = get(["event_type", "eventType"]);
  if (eventType !== undefined) {
    const code = String(eventType);
    add("Event", PETKIT_EVENT_LABELS[code] || `Event ${code}`);
    if (PETKIT_EVENT_LABELS[code]) add("Event type", code);
  }
  const deviceLabel = get(["device", "device_name", "deviceName"]);
  if (deviceLabel) add("Device", deviceLabel);
  const deviceId = get(["device_id", "deviceId"]);
  if (deviceId && String(deviceId) !== String(deviceLabel || "")) {
    add("Device ID", deviceId);
  }
  const catName = get(["catName", "cat_name", "cat"]);
  const catId = get(["catId", "cat_id"]);
  if (catName) add("Cat", catName);
  if (catId && String(catId) !== "unknown") add("Cat ID", catId);
  add("Date", get(["date"]));
  add("Time", get(["time"]));
  const petWeight = content.pet_weight;
  const weight =
    petWeight !== undefined && petWeight !== null && petWeight !== ""
      ? petWeight
      : get(["weight"]);
  if (weight !== undefined) add("Weight (g)", weight);
  const duration = get(["duration"]);
  if (duration !== undefined && duration !== null && duration !== "") {
    add("Duration (s)", duration);
  } else if (content.time_in !== undefined && content.time_out !== undefined) {
    const tIn = Number(content.time_in);
    const tOut = Number(content.time_out);
    if (Number.isFinite(tIn) && Number.isFinite(tOut) && tOut >= tIn) {
      add("Duration (s)", tOut - tIn);
    }
  }
  for (const [wasteKey, weightKey] of [
    ["is_shit", "shit_weight"],
    ["isShit", "shitWeight"],
    ["wasteDetected", "wasteWeight"],
  ]) {
    if (content[wasteKey] !== undefined) {
      const waste = petkitBool(content[wasteKey]);
      if (waste !== null) add("Waste", waste ? "yes" : "no");
      const wasteWeight = content[weightKey];
      if (waste && wasteWeight !== undefined && wasteWeight !== null) {
        add("Waste weight (g)", wasteWeight);
      }
      break;
    }
  }
  if (content.interruptedReentry !== undefined) {
    const interrupted = petkitBool(content.interruptedReentry);
    if (interrupted !== null) add("Interrupted re-entry", interrupted ? "yes" : "no");
  }
  add("Error", get(["err", "error"]));
  add("Action", get(["action"]));
  add("Result", get(["result"]));
  add("Reason", get(["startReason", "reason"]));
  const liquid = get(["liquid"]);
  if (liquid !== undefined) add("Liquid (%)", liquid);
  for (const key of ["clean_weight", "litter_weight", "dump_weight"]) {
    if (content[key] !== undefined && content[key] !== null && content[key] !== "") {
      const label = key.replace("_", " ").replace(/\b\w/g, (c) => c.toUpperCase());
      add(`${label} (g)`, content[key]);
    }
  }
  if (source) add("Source", source);
  add("Event UID", get(["event_uid", "eventUid"]));
  const test = get(["test"]);
  if (test !== undefined) {
    const bool = petkitBool(test);
    add("Test", bool === null ? test : bool ? "yes" : "no");
  }
  for (const [key, value] of Object.entries(content)) {
    if (
      value === undefined ||
      value === null ||
      value === "" ||
      typeof value === "object"
    ) {
      continue;
    }
    if (
      [
        "pet_weight",
        "weight",
        "duration",
        "time_in",
        "time_out",
        "is_shit",
        "isShit",
        "shit_weight",
        "shitWeight",
        "wasteDetected",
        "wasteWeight",
        "interruptedReentry",
        "action",
        "err",
        "error",
        "result",
        "startReason",
        "reason",
        "liquid",
        "clean_weight",
        "litter_weight",
        "dump_weight",
        "date",
        "time",
        "catName",
        "catId",
      ].includes(key)
    ) {
      continue;
    }
    add(key, value);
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
