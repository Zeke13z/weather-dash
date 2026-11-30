// Shared helpers: API, live stream, formatting, theme, astronomy.

export const $ = (sel, root = document) => root.querySelector(sel);
export const $$ = (sel, root = document) => [...root.querySelectorAll(sel)];

export async function api(path) {
  const r = await fetch(path, { cache: "no-store" });
  if (!r.ok) throw new Error(`${path}: ${r.status}`);
  return r.json();
}

// ---------- formatting (US aviation units, °F) ----------
const isNum = (v) => typeof v === "number" && Number.isFinite(v);
export const fmt = {
  n(v, d = 0) { return isNum(v) ? v.toFixed(d) : "--"; },
  t(v) { return isNum(v) ? `${Math.round(v)}°` : "--"; },
  kt(v) { return isNum(v) ? `${Math.round(v)}` : "--"; },
  inhg(v) { return isNum(v) ? v.toFixed(2) : "--"; },
  rain(v) { return isNum(v) ? (v > 0 && v < 0.01 ? "<0.01" : v.toFixed(2)) : "--"; },
  ft(v) { return isNum(v) ? Math.round(v).toLocaleString() : "--"; },
  signed(v, d = 2) { return isNum(v) ? (v > 0 ? "+" : v < 0 ? "−" : "±") + Math.abs(v).toFixed(d) : "--"; },
  pct(v) { return isNum(v) ? `${Math.round(v)}%` : "--"; },
  dir(v) { return isNum(v) ? String(Math.round(v) % 360 || 360).padStart(3, "0") + "°" : "--"; },
  time(ts, opts = { hour: "numeric", minute: "2-digit" }) {
    const d = typeof ts === "number" ? new Date(ts * 1000) : new Date(ts);
    return isNaN(d) ? "--" : d.toLocaleTimeString([], opts);
  },
  ago(ts) {
    if (!ts) return "--";
    const s = Math.max(0, Date.now() / 1000 - ts);
    if (s < 60) return `${Math.round(s)}s ago`;
    if (s < 3600) return `${Math.round(s / 60)} min ago`;
    if (s < 86400) return `${Math.round(s / 3600)} h ago`;
    return `${Math.round(s / 86400)} d ago`;
  },
};
export const cardinal = (deg) => {
  if (!isNum(deg)) return "--";
  const n = ["N","NNE","NE","ENE","E","ESE","SE","SSE","S","SSW","SW","WSW","W","WNW","NW","NNW"];
  return n[Math.round((deg % 360) / 22.5) % 16];
};
export const dayName = (iso, short = true) => {
  const d = new Date(iso + (iso.length === 10 ? "T12:00:00" : ""));
  const today = new Date(); today.setHours(12, 0, 0, 0);
  const diff = Math.round((d - today) / 86400000);
  if (diff === 0) return "Today";
  if (diff === 1 && !short) return "Tomorrow";
  return d.toLocaleDateString([], { weekday: short ? "short" : "long" });
};

// ---------- live stream ----------
export function connectStream(handlers) {
  let es;
  let lastEvent = Date.now();
  const open = () => {
    es = new EventSource("/api/stream");
    for (const [name, fn] of Object.entries(handlers)) {
      es.addEventListener(name, (e) => { lastEvent = Date.now(); try { fn(JSON.parse(e.data)); } catch (err) { console.error(err); } });
    }
    es.onopen = () => { lastEvent = Date.now(); };
    es.onerror = () => { /* EventSource retries on its own */ };
  };
  open();
  setInterval(() => { if (Date.now() - lastEvent > 90000) { es.close(); open(); lastEvent = Date.now(); } }, 30000);
}

// ---------- clock (supports ?at=HH:MM to preview the sky at another time of day) ----------
const AT = new URLSearchParams(location.search).get("at");
let offsetMs = 0;
if (AT && /^\d{1,2}:\d{2}$/.test(AT)) {
  const [h, m] = AT.split(":").map(Number);
  const t = new Date(); t.setHours(h, m, 0, 0);
  offsetMs = t - new Date();
}
export const now = () => new Date(Date.now() + offsetMs);

// ---------- astronomy (NOAA solar position; simple lunar model) ----------
const rad = Math.PI / 180;
export function sunPosition(date, lat, lon) {
  const jd = date.getTime() / 86400000 + 2440587.5;
  const n = jd - 2451545.0;
  const L = (280.46 + 0.9856474 * n) % 360;
  const g = ((357.528 + 0.9856003 * n) % 360) * rad;
  const lambda = (L + 1.915 * Math.sin(g) + 0.02 * Math.sin(2 * g)) * rad;
  const eps = (23.439 - 0.0000004 * n) * rad;
  const ra = Math.atan2(Math.cos(eps) * Math.sin(lambda), Math.cos(lambda));
  const dec = Math.asin(Math.sin(eps) * Math.sin(lambda));
  return equatorialToHorizontal(ra, dec, jd, lat, lon);
}
function equatorialToHorizontal(ra, dec, jd, lat, lon) {
  const gmst = (280.46061837 + 360.98564736629 * (jd - 2451545.0)) % 360;
  const ha = (gmst + lon) * rad - ra;
  const phi = lat * rad;
  const el = Math.asin(Math.sin(phi) * Math.sin(dec) + Math.cos(phi) * Math.cos(dec) * Math.cos(ha));
  const az = Math.atan2(-Math.sin(ha), Math.tan(dec) * Math.cos(phi) - Math.sin(phi) * Math.cos(ha));
  return { elevation: el / rad, azimuth: ((az / rad) + 360) % 360 };
}
export function moonPosition(date, lat, lon) {
  const jd = date.getTime() / 86400000 + 2440587.5;
  const d = jd - 2451545.0;
  const L = (218.316 + 13.176396 * d) * rad;
  const M = (134.963 + 13.064993 * d) * rad;
  const F = (93.272 + 13.22935 * d) * rad;
  const lng = L + 6.289 * rad * Math.sin(M);
  const lat2 = 5.128 * rad * Math.sin(F);
  const eps = 23.4397 * rad;
  const ra = Math.atan2(Math.sin(lng) * Math.cos(eps) - Math.tan(lat2) * Math.sin(eps), Math.cos(lng));
  const dec = Math.asin(Math.sin(lat2) * Math.cos(eps) + Math.cos(lat2) * Math.sin(eps) * Math.sin(lng));
  const pos = equatorialToHorizontal(ra, dec, jd, lat, lon);
  // Phase: 0 new, 0.5 full.
  const synodic = 29.530588853;
  const phase = (((jd - 2451550.1) / synodic) % 1 + 1) % 1;
  return { ...pos, phase, illumination: (1 - Math.cos(phase * 2 * Math.PI)) / 2 };
}
export function moonPhaseName(p) {
  const names = ["New moon", "Waxing crescent", "First quarter", "Waxing gibbous", "Full moon", "Waning gibbous", "Last quarter", "Waning crescent"];
  return names[Math.round(p * 8) % 8];
}

// ---------- theme ----------
let station = { lat: 32.9, lon: -96.8 };
const THEME_KEY = "wd-theme";
function readPref() { try { return localStorage.getItem(THEME_KEY) || "auto"; } catch { return "auto"; } }
function writePref(v) { try { localStorage.setItem(THEME_KEY, v); } catch { /* private mode */ } }
export function applyTheme() {
  const pref = readPref();
  let theme = pref;
  if (pref === "auto") {
    const sun = sunPosition(now(), station.lat, station.lon);
    theme = sun.elevation > -4 ? "light" : "dark";
  }
  document.documentElement.dataset.theme = theme;
  document.querySelectorAll("[data-theme-btn]").forEach((b) => b.setAttribute("aria-pressed", String(b.dataset.themeBtn === pref)));
  window.dispatchEvent(new CustomEvent("themechange", { detail: theme }));
}
export function initTheme(st) {
  if (st) station = st;
  document.querySelectorAll("[data-theme-btn]").forEach((b) => b.addEventListener("click", () => { writePref(b.dataset.themeBtn); applyTheme(); }));
  applyTheme();
  setInterval(applyTheme, 60000);
}

// ---------- live indicator ----------
export function initLive(getTs) {
  const el = $("#live");
  const tick = () => {
    const ts = getTs();
    if (!el) return;
    const age = ts ? Date.now() / 1000 - ts : Infinity;
    el.classList.toggle("on", age < 180);
    el.classList.toggle("stale", age >= 180 && age < Infinity);
    el.querySelector(".txt").textContent = ts ? `Updated ${fmt.ago(ts)}` : "Waiting for data";
  };
  tick();
  setInterval(tick, 5000);
}

// ---------- alerts ----------
const ALERT_ICON = {
  lightning: '<svg viewBox="0 0 24 24" fill="currentColor"><path d="M13 2 4 14h6l-1 8 9-12h-6z"/></svg>',
  freeze: '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round"><path d="M12 2v20M4.9 4.9l14.2 14.2M2 12h20M4.9 19.1 19.1 4.9"/></svg>',
  wind: '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round"><path d="M3 8h11a3 3 0 1 0-3-3M3 12h16a3 3 0 1 1-3 3M3 16h8"/></svg>',
  nws: '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linejoin="round"><path d="M12 3 2 20h20z"/><path d="M12 10v4M12 17h.01"/></svg>',
};
const esc = (s) => String(s ?? "").replace(/[&<>"']/g, (c) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" }[c]));
export { esc };
let lastAlerts = "";
export function renderAlerts(list) {
  const el = $("#alerts");
  if (!el) return;
  // Re-rendering would collapse an open "Details"; skip when nothing changed.
  const key = JSON.stringify(list || []);
  if (key === lastAlerts) return;
  lastAlerts = key;
  el.innerHTML = (list || []).map((a) => `
    <div class="alert" data-sev="${esc(a.severity || "Unknown")}" role="alert">
      <span class="icon">${ALERT_ICON[a.kind] || ALERT_ICON.nws}</span>
      <div><strong>${esc(a.event)}</strong>
        <div class="small">${esc(a.headline || "")}${a.source ? ` · <span class="faint">${esc(a.source)}</span>` : ""}</div>
        ${a.description ? `<details><summary>Details</summary>${esc(a.description)}${a.instruction ? "\n\n" + esc(a.instruction) : ""}</details>` : ""}
      </div>
    </div>`).join("");
}
