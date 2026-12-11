import { $, $$, api, fmt, cv, unit, setUnits, VIEW, withStation, initStationNav, cardinal, dayName, esc, connectStream, initTheme, initLive, renderAlerts, sunPosition, moonPosition, moonPhaseName, now } from "./common.js";
import { icon } from "./icons.js";
import { timeChart } from "./charts.js";
import { WeatherMap } from "./map.js";

const S = { current: null, rapid: null, forecast: null, places: [], airports: [], station: null, records: null, days: 7, hours: 24 };
// Which station this page shows: "home" or an added station's number (?station=123456).
const PEER = VIEW !== "home";
const q = (path) => withStation(path);
let scene = null;
let wmap = null;

// ---------- AI insight ----------
const AI_NAMES = { "claude-opus-5-5": "Claude Opus 5.5", "claude-sonnet-5-5": "Claude Sonnet 5.5", "claude-haiku-5-5": "Claude Haiku 5.5" };
let aiSeq = 0;
// Asking with view=1 tells the server someone is reading, which is the only time it makes a new
// insight (when "Only while someone is looking" is on). A hidden tab doesn't ask.
async function loadInsight(pushed) {
  const seq = ++aiSeq;
  let st = pushed;
  if (!st) {
    if (document.visibilityState === "hidden") return;
    try { st = await api(q("/api/insight?view=1")); } catch { return; }
    if (seq !== aiSeq) return;
  }
  renderInsight(st);
}
function renderInsight(st) {
  const card = $("#ai-card"), text = $("#ai-text"), meta = $("#ai-meta"), out = $("#ai-outlook");
  S.insight = st && st.text ? st : null;
  addTileNotes();
  addHistoryNotes();
  out.hidden = !(st?.today || st?.next_3_days);
  out.innerHTML = [["Today", st?.today], ["Next 3 days", st?.next_3_days]].filter(([, v]) => v)
    .map(([k, v]) => `<div><b>${k}</b><p>${esc(v)}</p></div>`).join("");
  if (!st || st.status === "off") { card.hidden = true; return; }
  card.hidden = false;
  text.classList.toggle("dim", !st.text);
  if (st.status === "no-key") {
    text.innerHTML = `Add a Claude or Gemini API key in <a href="${withStation("/settings")}#f-anthropic_api_key">⚙ Settings → AI insight</a> to get a meteorologist's read on what's changing.`;
    meta.textContent = "";
    return;
  }
  if (!st.text) {
    text.textContent = st.status === "limited" ? `Paused: ${st.limited}. You can change the limits in Settings → AI limits.`
      : st.status === "offline" ? "Waiting for fresh readings from the station before writing an insight."
      : st.status === "pending" || st.busy ? "Working on it: reading the station's trends and the forecast…"
      : `Couldn't get an insight right now (${st.error || "unknown error"}). It will try again in about 10 minutes.`;
    meta.textContent = "";
    return;
  }
  text.textContent = st.text;
  const who = AI_NAMES[st.model] || st.model || st.provider;
  meta.textContent = `· ${who} · ${fmt.time(st.ts)}${st.stale ? " · couldn't refresh, showing the last one" : st.offline ? " · station offline, not updating" : st.limited ? ` · paused: ${st.limited}` : ""}`;
  meta.title = st.error || "";
}

// ---------- hero ----------
function renderHero() {
  const c = S.current, f = S.forecast;
  $("#place-name").textContent = S.station?.name || "Home";
  if (!c) return;
  $("#temp").innerHTML = `${fmt.n(cv.t(c.temp_f), 0)}<sup>${unit.t}</sup>`;
  const now = f?.now;
  let cond = now?.text || "--";
  if (c.rain_rate_inhr > 0) cond = `${c.rain_intensity} ${c.precip_type === "hail" ? "hail" : "rain"}`;
  if (c.lightning?.last_ts && Date.now() / 1000 - c.lightning.last_ts < 900) cond += " · Lightning nearby";
  $("#cond").textContent = cond;
  $("#feels").textContent = fmt.t(c.feels_f);
  const today = f?.daily?.[0];
  $("#hi").textContent = fmt.t(Math.max(c.high_today_f ?? -999, today?.high_f ?? -999) > -999 ? Math.max(c.high_today_f ?? -999, today?.high_f ?? -999) : null);
  $("#lo").textContent = fmt.t(today?.low_f ?? c.low_today_f);
  $("#wind-short").textContent = c.wind_kt < 1 ? "Calm" : `${cardinal(c.wind_dir)} ${fmt.kt(c.wind_kt)} ${unit.wind}${c.gust_kt - c.wind_kt >= 5 ? `, gusts ${fmt.kt(c.gust_kt)}` : ""}`;
  $("#obs-time").textContent = `· ${fmt.time(c.ts)}`;
  $("#plain").innerHTML = (f?.plain || []).map((l) => `<p>${esc(l)}</p>`).join("");
}

// ---------- tiles ----------
function windDial(dir, kt, gust) {
  const ticks = Array.from({ length: 72 }, (_, i) => {
    const a = i * 5 * Math.PI / 180, r0 = i % 18 === 0 ? 62 : i % 2 ? 68 : 65;
    return `<line x1="${80 + Math.sin(a) * r0}" y1="${80 - Math.cos(a) * r0}" x2="${80 + Math.sin(a) * 72}" y2="${80 - Math.cos(a) * 72}" stroke="var(--text-tertiary)" stroke-width="${i % 18 ? 1 : 2}"/>`;
  }).join("");
  const lbl = ["N", "E", "S", "W"].map((t, i) => {
    const a = i * Math.PI / 2;
    return `<text x="${80 + Math.sin(a) * 50}" y="${80 - Math.cos(a) * 50 + 4}" text-anchor="middle" font-size="11" font-weight="700" fill="var(--text-secondary)">${t}</text>`;
  }).join("");
  const d = Number.isFinite(dir) ? dir : 0;
  return `<svg class="dial" viewBox="0 0 160 160" aria-label="Wind from ${cardinal(dir)} at ${fmt.kt(kt)} ${unit.wind}">
    <circle cx="80" cy="80" r="74" fill="none" stroke="var(--border)"/>${ticks}${lbl}
    <g id="needle" style="transform-origin:80px 80px;transform:rotate(${d}deg);transition:transform 2.5s cubic-bezier(.3,.7,.3,1)">
      <path d="M80 12 L88 34 L80 29 L72 34 Z" fill="var(--series-1)"/>
      <line x1="80" y1="30" x2="80" y2="140" stroke="var(--series-1)" stroke-width="2" stroke-opacity=".35"/>
    </g>
    <text x="80" y="84" text-anchor="middle" font-size="26" font-weight="650" fill="var(--text-primary)" id="dial-kt">${fmt.kt(kt)}</text>
    <text x="80" y="101" text-anchor="middle" font-size="11" fill="var(--text-secondary)">${unit.wind}${Number.isFinite(gust) ? ` · G${fmt.kt(gust)}` : ""}</text>
  </svg>`;
}

function uvLabel(uv) {
  if (!Number.isFinite(uv)) return "";
  return uv < 3 ? "Low" : uv < 6 ? "Moderate" : uv < 8 ? "High" : uv < 11 ? "Very high" : "Extreme";
}
function dewComfort(dp) { // dp in °F
  if (!Number.isFinite(dp)) return "";
  return dp < 50 ? "Dry & comfortable" : dp < 60 ? "Comfortable" : dp < 65 ? "Getting sticky" : dp < 70 ? "Muggy" : "Oppressive";
}

function renderTiles() {
  const c = S.current;
  if (!c) return;
  const today = S.forecast?.daily?.[0];
  const sunrise = today?.sunrise ? fmt.time(today.sunrise) : "--";
  const sunset = today?.sunset ? fmt.time(today.sunset) : "--";
  const moon = moonPosition(now(), S.station.lat, S.station.lon);
  const tr = c.pressure_trend || {};
  const trendCls = tr.d3h_inhg > 0.005 ? "trend-up" : tr.d3h_inhg < -0.005 ? "trend-down" : "";
  const L = c.lightning || {};
  const strikeRecent = L.last_ts && Date.now() / 1000 - L.last_ts < 3 * 3600;
  const rec = S.records || {};
  $("#tiles").innerHTML = `
    <div class="card tile"><h3>Wind</h3>${windDial(c.rapid?.wind_dir ?? c.wind_dir, c.rapid?.wind_kt ?? c.wind_kt, c.gust_kt)}
      <div class="detail"><div><span>${PEER ? "Latest" : "Now (3 s)"}</span><b id="wind-from">${cardinal(c.rapid?.wind_dir ?? c.wind_dir)} ${fmt.dir(c.rapid?.wind_dir ?? c.wind_dir)}</b></div>
      <div><span>1-min avg</span><b>${cardinal(c.wind_dir)} ${fmt.dir(c.wind_dir)} · ${fmt.kt(c.wind_kt)} ${unit.wind}</b></div>
      <div><span>${esc(c.beaufort_text)}</span><b>lull ${fmt.kt(c.wind_lull_kt)} · gust ${fmt.kt(c.gust_kt)}</b></div>
</div></div>
    <div class="card tile"><h3>Feels like</h3><div class="value">${fmt.t(c.feels_f)}</div>
      <div class="detail"><div><span>Actual</span><b>${fmt.n(cv.t(c.temp_f), 1)}${unit.t}</b></div>
      <div><span>Last hour</span><b class="${c.temp_trend_1h_f > 0.3 ? "trend-up" : c.temp_trend_1h_f < -0.3 ? "trend-down" : ""}">${fmt.dt(c.temp_trend_1h_f, 1)}</b></div>
      <div><span>Wet bulb</span><b>${fmt.t(c.wet_bulb_f)}</b></div></div></div>
    <div class="card tile"><h3>Humidity</h3><div class="value">${fmt.n(c.rh, 0)}<small>%</small></div>
      <div class="detail"><div><span>Dew point</span><b>${fmt.t(c.dew_f)}</b></div><div><span>${dewComfort(c.dew_f)}</span><b></b></div></div></div>
    <div class="card tile"><h3>Pressure</h3><div class="value">${fmt.inhg(c.slp_inhg)}<small>${unit.p}</small></div>
      <div class="detail"><div><span>${esc(tr.label || "")}</span><b class="${trendCls}">${fmt.dp(tr.d3h_inhg)} / 3h</b></div>
      <div><span>Station</span><b>${fmt.inhg(c.station_inhg)}</b></div></div></div>
    <div class="card tile"><h3>Rain</h3><div class="value">${fmt.rain(c.rain_today_in)}<small>${unit.rain} today</small></div>
      <div class="detail"><div><span>Rate</span><b>${c.rain_rate_inhr > 0 ? `${fmt.rain(c.rain_rate_inhr)} ${unit.rate}` : "Dry"}</b></div>
      <div><span>Yesterday</span><b>${fmt.rain(c.rain_yesterday_in)} ${unit.rain}</b></div>
      <div><span>Month / year</span><b>${fmt.rain(rec.mtd_rain_in)} / ${fmt.rain(rec.ytd_rain_in)}</b></div></div></div>
    <div class="card tile"><h3>Lightning</h3><div class="value">${strikeRecent ? `${fmt.dist(L.last_distance_sm)}<small>${unit.dist}</small>` : "None"}</div>
      <div class="detail"><div><span>Last strike</span><b>${L.last_ts ? fmt.ago(L.last_ts) : "--"}</b></div>
      <div><span>1 h / 3 h</span><b>${L.count_1h ?? 0} / ${L.count_3h ?? 0}</b></div></div></div>
    <div class="card tile"><h3>Sun &amp; UV</h3><div class="value">${fmt.n(c.uv, 0)}<small>UV ${uvLabel(c.uv)}</small></div>
      <div class="detail"><div><span>Solar</span><b>${fmt.n(c.solar_wm2, 0)} W/m²</b></div>
      <div><span>Sunrise / set</span><b>${sunrise} / ${sunset}</b></div></div></div>
    <div class="card tile"><h3>Moon</h3><div class="value" style="font-size:24px">${moonPhaseName(moon.phase)}</div>
      <div class="detail"><div><span>Illuminated</span><b>${Math.round(moon.illumination * 100)}%</b></div>
      <div><span>Position</span><b>${moon.elevation > 0 ? `${Math.round(moon.elevation)}° up, ${cardinal(moon.azimuth)}` : "Below horizon"}</b></div></div></div>`;
  addTileNotes();
}

// The forecaster's short note under each tile (from the same AI answer as the card).
const NOTE_KEYS = { "Wind": "wind", "Feels like": "feels_like", "Humidity": "humidity", "Pressure": "pressure",
  "Rain": "rain", "Lightning": "lightning", "Sun & UV": "sun_uv", "Moon": "moon" };
// ...and under each History chart: the trend and what it means for the forecast.
const HISTORY_KEYS = { "ch-temp": "temp_dew", "ch-press": "pressure", "ch-wind": "wind", "ch-rain": "rain" };
function addHistoryNotes() {
  const notes = S.insight?.history || {};
  for (const [id, key] of Object.entries(HISTORY_KEYS)) {
    const card = $(`#${id}`)?.closest(".card");
    if (!card) continue;
    card.querySelector(".prof-note")?.remove();
    if (notes[key]) card.insertAdjacentHTML("beforeend", `<p class="prof-note"><span aria-hidden="true">🎓</span> ${esc(notes[key])}</p>`);
  }
}
function addTileNotes() {
  const notes = S.insight?.notes || {};
  for (const tile of $$("#tiles .tile")) {
    tile.querySelector(".prof-note")?.remove();
    const key = NOTE_KEYS[tile.querySelector("h3")?.textContent.trim()];
    if (key && notes[key]) tile.insertAdjacentHTML("beforeend", `<p class="prof-note"><span aria-hidden="true">🎓</span> ${esc(notes[key])}</p>`);
  }
}

function updateWindLive(r) {
  const needle = $("#needle");
  if (!needle || !r) return;
  // shortest-path rotation so the needle doesn't spin through 360
  const prev = +(needle.dataset.deg || r.wind_dir);
  let delta = ((r.wind_dir - (prev % 360) + 540) % 360) - 180;
  const next = prev + delta;
  needle.dataset.deg = next;
  needle.style.transform = `rotate(${next}deg)`;
  const kt = $("#dial-kt");
  if (kt) kt.textContent = fmt.kt(r.wind_kt);
  const from = $("#wind-from");
  if (from) from.textContent = `${cardinal(r.wind_dir)} ${fmt.dir(r.wind_dir)}`;
}

// ---------- wind trace (time hodograph) ----------
const WT = { minutes: 3, samples: [], source: "", latest: null, seq: 0, gotAt: 0 };
try { const m = +localStorage.getItem("wd-wtm"); if (m >= 1 && m <= 5) WT.minutes = m; } catch { /* private mode */ }

async function loadWindTrace() {
  const seq = ++WT.seq;
  let d = null;
  try { d = await api(q(`/api/wind-trace?minutes=${WT.minutes}`)); } catch { /* offline */ }
  if (seq !== WT.seq) return; // a newer request (other length) is on its way
  WT.samples = d?.samples || []; WT.source = d?.source || ""; WT.latest = d?.latest_ts ?? null;
  WT.gotAt = Date.now();
  renderWindTrace();
}

function addWindSample(r) {
  if (PEER) return;
  if (WT.source !== "3-second") { loadWindTrace(); return; } // live 3-second wind is back: switch over
  WT.gotAt = Date.now();
  WT.samples.push({ ts: r.ts, kt: r.wind_kt, dir: r.wind_dir });
  const cut = r.ts - WT.minutes * 60;
  WT.samples = WT.samples.filter((s) => s.ts > cut);
  renderWindTrace();
}
// If the 3-second feed goes quiet, fall back to 1-minute readings instead of freezing.
setInterval(() => { if (!PEER && WT.source === "3-second" && Date.now() - WT.gotAt > 20000) loadWindTrace(); }, 10000);

function renderWindTrace() {
  $$("[data-wtm]").forEach((b) => b.setAttribute("aria-pressed", String(+b.dataset.wtm === WT.minutes)));
  const pts = WT.samples.filter((s) => Number.isFinite(s.kt) && Number.isFinite(s.dir));
  // u/v toward which the wind blows (meteorological "from" + 180°), in the chosen speed unit.
  const vec = pts.map((s) => { const sp = cv.wind(s.kt), a = (s.dir + 180) * Math.PI / 180; return { u: sp * Math.sin(a), v: sp * Math.cos(a), sp, s }; });
  const maxSp = Math.max(1, ...vec.map((p) => p.sp));
  const step = [1, 2, 5, 10, 20, 50].find((x) => maxSp / x <= 4) || 50;
  const R = Math.ceil(maxSp / step) * step;
  const S = 320, c = S / 2, k = (c - 22) / R;
  const X = (u) => c + u * k, Y = (v) => c - v * k;
  let svg = "";
  for (let r = step; r <= R; r += step) {
    svg += `<circle cx="${c}" cy="${c}" r="${r * k}" fill="none" stroke="var(--border)"/>` +
      `<text x="${c + 3}" y="${c - r * k - 3}" font-size="10" fill="var(--text-tertiary)">${r}</text>`;
  }
  svg += `<line x1="${c}" y1="12" x2="${c}" y2="${S - 12}" stroke="var(--border)"/><line x1="12" y1="${c}" x2="${S - 12}" y2="${c}" stroke="var(--border)"/>`;
  [["N", c, 10], ["S", c, S - 2], ["E", S - 6, c + 4], ["W", 6, c + 4]].forEach(([t, x, y]) => {
    svg += `<text x="${x}" y="${y}" text-anchor="middle" font-size="11" font-weight="700" fill="var(--text-secondary)">${t}</text>`;
  });
  const n = vec.length;
  for (let i = 1; i < n; i++) {
    const a = vec[i - 1], b = vec[i], op = 0.15 + 0.85 * (i / (n - 1));
    svg += `<line x1="${X(a.u)}" y1="${Y(a.v)}" x2="${X(b.u)}" y2="${Y(b.v)}" stroke="var(--series-1)" stroke-width="1.6" stroke-opacity="${op.toFixed(2)}"/>`;
  }
  vec.forEach((p, i) => {
    const last = i === n - 1, op = n > 1 ? 0.2 + 0.8 * (i / (n - 1)) : 1;
    svg += `<circle cx="${X(p.u)}" cy="${Y(p.v)}" r="${last ? 5 : 2.4}" fill="${last ? "var(--series-2)" : "var(--series-1)"}" fill-opacity="${op.toFixed(2)}"><title>${fmt.time(p.s.ts, { hour: "numeric", minute: "2-digit", second: "2-digit" })} · from ${fmt.dir(p.s.dir)} at ${fmt.kt(p.s.kt)} ${unit.wind}</title></circle>`;
  });
  let stats = "";
  if (n) {
    const mu = vec.reduce((t, p) => t + p.u, 0) / n, mv = vec.reduce((t, p) => t + p.v, 0) / n;
    const head = (a) => `<path d="M0 0 L-9 -4 L-9 4 Z" transform="translate(${X(mu)} ${Y(mv)}) rotate(${a})" fill="var(--text-primary)"/>`;
    const ang = Math.atan2(-mv, mu) * 180 / Math.PI;
    svg += `<line x1="${c}" y1="${c}" x2="${X(mu)}" y2="${Y(mv)}" stroke="var(--text-primary)" stroke-width="2.2"/>${head(ang)}`;
    const meanFrom = ((Math.atan2(mu, mv) * 180 / Math.PI) + 180 + 360) % 360;
    const meanSp = Math.hypot(mu, mv);
    const avgSp = vec.reduce((t, p) => t + p.sp, 0) / n;
    // Direction spread around the mean (circular), only from samples with real wind.
    const offs = pts.filter((s) => s.kt >= 1).map((s) => ((s.dir - meanFrom + 540) % 360) - 180);
    const lo = offs.length ? Math.min(...offs) : 0, hi = offs.length ? Math.max(...offs) : 0;
    const steadiness = avgSp > 0 ? meanSp / avgSp : 0; // 1 = every sample the same direction
    const spd = vec.map((p) => p.sp);
    const kvRow = (l, v) => `<div><span>${l}</span><b>${v}</b></div>`;
    stats = kvRow("Average (vector)", `${cardinal(meanFrom)} ${fmt.dir(meanFrom)} · ${fmt.n(meanSp, unit.wind === "m/s" ? 1 : 0)} ${unit.wind}`) +
      kvRow("Speed range", `${fmt.n(Math.min(...spd), unit.wind === "m/s" ? 1 : 0)}–${fmt.n(Math.max(...spd), unit.wind === "m/s" ? 1 : 0)} ${unit.wind}`) +
      kvRow("Direction range", offs.length ? `${fmt.dir(meanFrom + lo)} – ${fmt.dir(meanFrom + hi)} (${Math.round(hi - lo)}°)` : "Calm") +
      kvRow("Steadiness", `${Math.round(steadiness * 100)}%`) +
      kvRow("Samples", `${n} · ${WT.source === "3-second" ? "every 3 s" : "every minute"}`);
  }
  $("#wt-plot").innerHTML = `<svg viewBox="0 0 ${S} ${S}" role="img" aria-label="Wind trace hodograph">${svg}${n ? "" : `<text x="${c}" y="${c + 30}" text-anchor="middle" font-size="12" fill="var(--text-tertiary)">${WT.latest ? `No wind readings in the last ${WT.minutes} min (latest ${fmt.ago(WT.latest)})` : "Waiting for wind readings…"}</text>`}</svg>`;
  $("#wt-stats").innerHTML = stats;
  $("#wt-sub").textContent = `Last ${WT.minutes} min · rings in ${unit.wind}` +
    (WT.source === "1-minute" ? (PEER ? " · added stations send 1-minute readings, so the trace is coarser" : " · 1-minute readings (3-second wind not arriving)") : "");
}

// ---------- outlook ----------
function renderDays() {
  const days = (S.forecast?.daily || []).slice(0, S.days);
  if (!days.length) { $("#days").innerHTML = `<div class="card muted">Forecast loading…</div>`; return; }
  const lo = Math.min(...days.map((d) => d.low_f ?? 999)), hi = Math.max(...days.map((d) => d.high_f ?? -999));
  const el = $("#days");
  el.style.setProperty("--n", days.length);
  el.style.setProperty("--n-sm", Math.min(days.length, 5));
  el.classList.toggle("compact", days.length > 7);
  el.innerHTML = days.map((d) => {
    const l = ((d.low_f - lo) / (hi - lo || 1)) * 100, w = ((d.high_f - d.low_f) / (hi - lo || 1)) * 100;
    const date = new Date(d.date + "T12:00:00");
    return `<div class="day">
      <div class="dname">${dayName(d.date)}</div>
      <div class="ddate">${date.toLocaleDateString([], { month: "short", day: "numeric" })}</div>
      ${icon(d.icon, true, d.text)}
      <div class="dtext">${esc(d.text || "")}</div>
      <div class="temps"><span>${fmt.t(d.high_f)}</span><span class="lo">${fmt.t(d.low_f)}</span></div>
      <div class="range"><span style="left:${l}%;width:${Math.max(4, w)}%"></span></div>
      <div class="pop">${(d.precip_prob ?? 0) >= 10 ? `💧 ${fmt.pct(d.precip_prob)}` : ""}</div>
      <div class="wind">${d.wind_kt != null ? `${cardinal(d.wind_dir)} ${fmt.kt(d.wind_kt)}${d.gust_kt ? `–${fmt.kt(d.gust_kt)}` : ""} ${unit.wind}` : ""}</div>
    </div>`;
  }).join("");
  $("#fc-source").textContent = S.forecast.source === "tempest" ? "Tempest forecast (station-tuned), extended with Open-Meteo" : "Open-Meteo forecast";
}

function renderHourly() {
  const hours = (S.forecast?.hourly || []).slice(0, 24);
  if (!hours.length) return;
  const colW = 62, w = colW * hours.length, h = 176;
  const temps = hours.map((x) => x.temp_f).filter(Number.isFinite);
  const tmin = Math.min(...temps), tmax = Math.max(...temps);
  const Y = (t) => 104 - ((t - tmin) / (tmax - tmin || 1)) * 34;
  const pts = hours.map((x, i) => `${i * colW + colW / 2},${Y(x.temp_f)}`).join(" ");
  const cols = hours.map((x, i) => {
    const d = new Date(x.time);
    const hr = i === 0 ? "Now" : d.toLocaleTimeString([], { hour: "numeric" });
    const cx = i * colW + colW / 2;
    const ic = icon(x.icon, x.is_day !== 0, x.text).replace('<svg class="wicon"', `<svg x="${cx - 14}" y="18" width="28" height="28"`);
    const pop = x.precip_prob ?? 0;
    return `<text x="${cx}" y="12" text-anchor="middle" font-size="11.5" fill="var(--text-secondary)">${hr}</text>${ic}
      <circle cx="${cx}" cy="${Y(x.temp_f)}" r="3" fill="var(--series-2)"/>
      <text x="${cx}" y="${Y(x.temp_f) - 8}" text-anchor="middle" font-size="12.5" font-weight="600" fill="var(--text-primary)">${fmt.t(x.temp_f)}</text>
      <rect x="${cx - 9}" y="${h - 22 - pop * 0.4}" width="18" height="${Math.max(0.5, pop * 0.4)}" rx="3" fill="var(--rain)" opacity="${pop ? 0.85 : 0.2}"/>
      <text x="${cx}" y="${h - 6}" text-anchor="middle" font-size="11" fill="var(--text-tertiary)">${pop >= 10 ? Math.round(pop) + "%" : ""}</text>
      <text x="${cx}" y="124" text-anchor="middle" font-size="10.5" fill="var(--text-tertiary)">${x.wind_kt != null ? `${cardinal(x.wind_dir)} ${fmt.kt(x.wind_kt)}` : ""}</text>`;
  }).join("");
  $("#hourly").innerHTML = `<svg width="${w}" height="${h}" viewBox="0 0 ${w} ${h}" role="img" aria-label="Hourly forecast">
    <polyline points="${pts}" fill="none" stroke="var(--series-2)" stroke-width="2" stroke-linejoin="round" opacity=".8"/>${cols}</svg>`;
}

// ---------- cities ----------
function renderCities() {
  const el = $("#cities");
  if (!S.places?.length) { el.innerHTML = `<div class="card muted">Add places on the <a href="/settings">⚙ Settings</a> page.</div>`; return; }
  el.innerHTML = S.places.map((p) => {
    const c = p.current || {};
    const next = (p.daily || []).slice(0, 3);
    return `<div class="card city">
      <div><div class="name">${esc(p.name)}</div><div class="muted small">${esc(c.text || "")}</div>
        <div class="now">${fmt.t(c.temp_f)}</div>
        <div class="small muted">Feels ${fmt.t(c.feels_f)} · ${c.wind_kt != null ? `${cardinal(c.wind_dir)} ${fmt.kt(c.wind_kt)} ${unit.wind}` : ""} · RH ${fmt.pct(c.rh)}</div></div>
      ${icon(c.icon, c.is_day !== 0, c.text)}
      <div class="mini">${next.map((d) => `<div><div class="faint">${dayName(d.date)}</div>${icon(d.icon, true, d.text)}<b>${fmt.t(d.high_f)}</b> <span class="muted">${fmt.t(d.low_f)}</span>${(d.precip_prob ?? 0) >= 20 ? `<div style="color:var(--rain)">${fmt.pct(d.precip_prob)}</div>` : ""}</div>`).join("")}</div>
    </div>`;
  }).join("");
}

// ---------- history ----------
const rainFmt = (v) => v.toFixed(unit.rain === "mm" ? 1 : 2);

async function renderHistory() {
  const hours = S.hours;
  const [hist, daily] = await Promise.all([api(q(`/api/history?hours=${hours}`)), hours > 720 ? api(q(`/api/daily?days=${Math.ceil(hours / 24)}`)) : null]);
  const pts = hist.points;
  const gap = hist.bucket_s * 4;
  const tfmt = hours > 48 ? (t) => new Date(t * 1000).toLocaleString([], { month: "short", day: "numeric", hour: "numeric" }) : undefined;
  if (daily) {
    const T = (d) => new Date(d.date + "T12:00:00").getTime() / 1000;
    timeChart($("#ch-temp"), { series: [
      { name: "High", color: "var(--series-2)", values: daily.map((d) => [T(d), cv.t(d.high_f)]) },
      { name: "Low", color: "var(--series-1)", values: daily.map((d) => [T(d), cv.t(d.low_f)]) }], unit: unit.t, tFormat: (t) => new Date(t * 1000).toLocaleDateString() });
    timeChart($("#ch-rain"), { series: [{ name: "Daily rain", color: "var(--rain)", type: "bar", values: daily.map((d) => [T(d), cv.rain(d.rain_in)]) }], zeroBased: true, yFormat: rainFmt, unit: unit.rain, tFormat: (t) => new Date(t * 1000).toLocaleDateString() });
  } else {
    timeChart($("#ch-temp"), { gap, tFormat: tfmt, unit: unit.t, series: [
      { name: "Temperature", color: "var(--series-2)", values: pts.map((p) => [p.t, cv.t(p.temp_f)]) },
      { name: "Dew point", color: "var(--series-1)", values: pts.map((p) => [p.t, cv.t(p.dew_f)]) }] });
    // Rain: bucket into hours (24 h) or days.
    const step = hours <= 24 ? 3600 : hours <= 168 ? 6 * 3600 : 86400;
    const m = new Map();
    for (const p of pts) { const k = Math.floor(p.t / step) * step; m.set(k, (m.get(k) || 0) + (cv.rain(p.rain_in) || 0)); }
    timeChart($("#ch-rain"), { tFormat: tfmt, zeroBased: true, unit: unit.rain, yFormat: rainFmt, series: [{ name: step === 3600 ? "Hourly rain" : step === 86400 ? "Daily rain" : "6-hour rain", color: "var(--rain)", type: "bar", values: [...m.entries()].map(([k, v]) => [k + step / 2, v]) }] });
  }
  timeChart($("#ch-press"), { gap, tFormat: tfmt, unit: unit.p, yFormat: (v) => v.toFixed(unit.p === "inHg" ? 2 : 0), series: [{ name: "SLP", color: "var(--series-3)", type: "area", values: pts.map((p) => [p.t, cv.p(p.slp_inhg)]) }] });
  timeChart($("#ch-wind"), { gap, tFormat: tfmt, unit: unit.wind, zeroBased: true, series: [
    { name: "Average", color: "var(--series-1)", type: "area", values: pts.map((p) => [p.t, cv.wind(p.wind_kt)]) },
    { name: "Gust", color: "var(--series-2)", width: 1.5, values: pts.map((p) => [p.t, cv.wind(p.gust_kt)]) }] });
  const since = PEER && S.peer?.history_since ? ` · this station's history starts ${new Date(S.peer.history_since * 1000).toLocaleDateString()} (when it was added)` : "";
  $("#hist-sub").textContent = (pts.length ? `${pts.length} points · ${Math.round(hist.bucket_s / 60)}-min averages` : "Collecting data…") + since;
}

function renderRecords() {
  const r = S.records;
  if (!r || !r.days) { $("#records").innerHTML = `<div class="card muted">Records appear after the first full day of data.</div>`; return; }
  const item = (label, v, fn) => v ? `<div class="card record"><h3>${label}</h3><div class="rv">${fn(v.value)}</div><div class="rd">${new Date(v.date + "T12:00:00").toLocaleDateString([], { year: "numeric", month: "short", day: "numeric" })}</div></div>` : "";
  $("#records").innerHTML = [
    item("Highest temp", r.high_f, (v) => `${fmt.n(cv.t(v), 1)}${unit.t}`),
    item("Lowest temp", r.low_f, (v) => `${fmt.n(cv.t(v), 1)}${unit.t}`),
    item("Peak gust", r.gust_kt, (v) => `${fmt.kt(v)} ${unit.wind}`),
    item("Wettest day", r.rain_day_in, (v) => `${fmt.rain(v)} ${unit.rain}`),
    item("Most lightning", r.strikes_day, (v) => `${v} strikes`),
    item("Highest pressure", r.pressure_high_inhg, (v) => `${fmt.inhg(v)} ${unit.p}`),
    item("Lowest pressure", r.pressure_low_inhg, (v) => `${fmt.inhg(v)} ${unit.p}`),
  ].join("");
  $("#rec-sub").textContent = `${r.days} days of history since ${new Date(r.since + "T12:00:00").toLocaleDateString()}`;
  const otd = (r.on_this_day || []).filter((d) => d.date.slice(0, 4) !== String(new Date().getFullYear()));
  $("#onthisday-card").hidden = !otd.length;
  $("#onthisday").innerHTML = otd.map((d) => `<div>${d.date.slice(0, 4)}: high ${fmt.t(d.high_f)}, low ${fmt.t(d.low_f)}, rain ${fmt.rain(d.rain_in)} ${unit.rain}, peak gust ${fmt.kt(d.gust_kt)} ${unit.wind}</div>`).join("");
}

function renderFooter(status) {
  const st = status || {};
  const src = st.demo ? "Demo (simulated station)"
    : PEER ? `Tempest station ${S.station?.station_id ?? ""} (added station) · live via WebSocket · Forecast: Open-Meteo at its location`
    : `Tempest station${st.station?.station_id ? ` ${st.station.station_id}` : ""} · live via ${st.websocket === "connected" ? "WebSocket" : st.udp === "receiving" ? "LAN UDP" : "REST polling"}`;
  $("#footer").innerHTML = PEER
    ? `${esc(src)} · ${(S.peer?.history_rows || 0).toLocaleString()} observations stored for this station`
    : `${esc(src)} · REST ${st.rest_calls_last_min ?? 0}/${st.rest_budget_per_min ?? 90} calls this minute · ${(st.history_rows || 0).toLocaleString()} observations stored · Forecast: Tempest + Open-Meteo · Aviation: aviationweather.gov · Alerts: NWS`;
  $("#demo").hidden = !st.demo;
}

// ---------- 3D ----------
async function initScene() {
  const hero = $("#hero");
  try {
    const { WeatherScene } = await import("./scene.js");
    scene = new WeatherScene(hero, { lat: S.station.lat, lon: S.station.lon });
    pushScene();
  } catch (e) {
    console.error("3D scene unavailable", e);
    hero.insertAdjacentHTML("afterbegin", `<div class="fallback">3D view needs WebGL</div>`);
  }
}

async function pushScene() {
  if (!scene || !S.current) return;
  const { cloudFromSolar } = await import("./scene.js");
  const c = S.current, m = S.forecast?.model_now || {};
  const sun = sunPosition(now(), S.station.lat, S.station.lon);
  const measured = location.search.includes("at=") ? null : cloudFromSolar(c.solar_wm2, sun.elevation);
  const iconCover = { clear: 0.05, "mostly-clear": 0.2, "partly-cloudy": 0.45, cloudy: 0.95, fog: 1, rain: 0.9, drizzle: 0.9, thunderstorm: 0.85, snow: 0.95, sleet: 0.95, windy: 0.3 };
  const model = Number.isFinite(m.cloud) ? m.cloud / 100 : iconCover[S.forecast?.now?.icon] ?? 0.3;
  const cloud = measured != null ? measured * 0.7 + model * 0.3 : model;
  const recentStrike = c.lightning?.last_ts && Date.now() / 1000 - c.lightning.last_ts < 900;
  const fog = (c.spread_f ?? 10) <= 2 && (c.rh ?? 0) >= 96 && (c.wind_kt ?? 0) < 6 && !(c.rain_rate_inhr > 0);
  const state = {
    cloud: c.rain_rate_inhr > 0 ? Math.max(cloud, 0.85) : cloud,
    cloudHigh: m.cloud_high,
    cloudBaseM: (c.cloud_base_ft ?? 4000) * 0.3048,
    windMs: (c.wind_kt ?? 0) / 1.943844, gustMs: (c.gust_kt ?? 0) / 1.943844,
    rainRate: c.rain_rate_inhr || 0, snow: (c.temp_f ?? 50) <= 34,
    recentRain: (c.rain_last_hr_in || 0) > 0,
    visM: m.visibility_sm ? m.visibility_sm * 1609 : 16000, fog, storm: !!recentStrike || S.forecast?.now?.icon === "thunderstorm",
    humidity: c.rh,
  };
  scene.update(state);
  const r = S.rapid || c.rapid;
  scene.setWind((r?.wind_kt ?? c.wind_kt ?? 0) / 1.943844, r?.wind_dir ?? c.wind_dir);
  $("#legend3d").innerHTML = `Looking south · sun ${Math.round(sun.elevation)}° el, ${Math.round(sun.azimuth)}° az<br>` +
    `Clouds ~${Math.round(state.cloud * 100)}%${measured != null ? " (from your solar sensor)" : " (model)"} · base ~${fmt.ft(c.cloud_base_ft)} ${unit.alt} AGL<br>` +
    (PEER ? `Windsock follows the 1-minute wind` : `Windsock follows the live 3-second wind (full at ${fmt.kt(15)} ${unit.wind})`);
}

// ---------- boot ----------
async function boot() {
  let b;
  try { b = await api(q("/api/bootstrap")); }
  catch (e) { if (PEER && e.status === 404) { location.replace("/"); return; } throw e; } // station removed: back to home
  if (PEER && b.view === "home") { location.replace("/"); return; } // that's your own station
  setUnits(b.units);
  Object.assign(S, { current: b.current, rapid: b.rapid, forecast: b.forecast, places: b.places, airports: b.airports, station: b.station, records: b.records, peer: b.peer });
  $("#brand-name").textContent = b.status.station?.name || "Weather";
  initStationNav(b.stations || []);
  initTheme(b.station);
  initLive(() => S.current?.ts);
  renderAlerts(PEER ? [] : b.alerts);
  renderHero(); renderTiles(); renderDays(); renderHourly(); renderCities(); renderRecords(); renderFooter(b.status);
  renderHistory().catch(console.error);
  loadWindTrace();
  $$("[data-wtm]").forEach((btn) => btn.addEventListener("click", () => {
    WT.minutes = +btn.dataset.wtm;
    try { localStorage.setItem("wd-wtm", String(WT.minutes)); } catch { /* ignore */ }
    loadWindTrace();
  }));
  initScene();
  wmap = new WeatherMap($("#map"), b.station, b.status.map_base, VIEW);
  wmap.drawPlaces(b.places, b.airports);
  if (!PEER) wmap.drawAlerts(b.alerts);

  $$("[data-days]").forEach((btn) => btn.addEventListener("click", () => {
    S.days = +btn.dataset.days;
    $$("[data-days]").forEach((x) => x.setAttribute("aria-pressed", String(x === btn)));
    renderDays();
  }));
  $$("[data-hours]").forEach((btn) => btn.addEventListener("click", () => {
    S.hours = +btn.dataset.hours;
    $$("[data-hours]").forEach((x) => x.setAttribute("aria-pressed", String(x === btn)));
    renderHistory().catch(console.error);
  }));
  $$("[data-layer]").forEach((btn) => btn.addEventListener("click", () => {
    const on = btn.getAttribute("aria-pressed") !== "true";
    btn.setAttribute("aria-pressed", String(on));
    const k = btn.dataset.layer;
    if (k === "radar") wmap.setRadar(on);
    else if (k === "play") wmap.setPlaying(on);
    else wmap.setLayer(k, on);
  }));

  const refreshPeer = async () => {
    try {
      const v = await api(q("/api/station-view"));
      Object.assign(S, { current: v.current, forecast: v.forecast, station: v.station, peer: v });
      renderHero(); renderTiles(); renderDays(); renderHourly(); pushScene();
    } catch { /* offline, or the station was removed */ }
  };
  const common = {
    insight: (e) => { if (e.station === "*" || e.station === VIEW) loadInsight(e.station === "*" ? null : e); },
    places: (p) => { S.places = p; renderCities(); wmap?.drawPlaces(p, S.airports); },
    airports: (a) => { S.airports = a; wmap?.drawPlaces(S.places, a); },
  };
  loadInsight();
  setInterval(() => loadInsight(), 5 * 60 * 1000);
  document.addEventListener("visibilitychange", () => { if (document.visibilityState === "visible") loadInsight(); });
  connectStream(PEER ? {
    ...common,
    station: (e) => { if (String(e.id) === VIEW) { refreshPeer(); loadWindTrace(); } },
    current: () => {}, alerts: () => {}, // home's minute-by-minute events keep the stream watchdog happy
  } : {
    ...common,
    wind: (r) => { S.rapid = r; updateWindLive(r); scene?.setWind(r.wind_kt / 1.943844, r.wind_dir); addWindSample(r); },
    current: (c) => { S.current = c; renderHero(); renderTiles(); pushScene(); if (WT.source !== "3-second") loadWindTrace(); },
    strike: (s) => { scene?.strike(s.distance_sm); wmap?.pulseStrike(s.distance_sm); },
    forecast: (f) => { S.forecast = f; renderDays(); renderHourly(); renderHero(); },
    alerts: (a) => { renderAlerts(a); wmap?.drawAlerts(a); },
  });
  setInterval(async () => { try { const b2 = await api(q("/api/bootstrap")); S.records = b2.records; S.forecast = b2.forecast; renderRecords(); renderFooter(b2.status); renderDays(); } catch { /* offline */ } }, 5 * 60 * 1000);
  setInterval(() => renderHistory().catch(() => {}), 5 * 60 * 1000);
  let resizeT;
  window.addEventListener("resize", () => { clearTimeout(resizeT); resizeT = setTimeout(() => renderHistory().catch(() => {}), 300); });
  window.addEventListener("themechange", () => renderTiles());
}

boot().catch((e) => { console.error(e); document.querySelector("main").insertAdjacentHTML("afterbegin", `<div class="card">Could not reach the dashboard API: ${esc(e.message)}</div>`); });
