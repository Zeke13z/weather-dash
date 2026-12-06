// Compare page: your station next to other Tempest stations, with a comfort score.
import { $, api, fmt, cv, unit, setUnits, initStationNav, cardinal, esc, connectStream, initTheme } from "./common.js";
import { icon } from "./icons.js";

let data = null;

const isNum = (v) => typeof v === "number" && Number.isFinite(v);

// Rows of the side-by-side table. best: how to pick the nicest value (null = no pick).
const ROWS = [
  { label: "Temperature", get: (r) => r.temp_f, show: (v) => fmt.t(v) },
  { label: "Feels like", get: (r) => r.feels_f, show: (v) => fmt.t(v), best: (v) => -Math.abs(v - 72) },
  { label: "Dew point", get: (r) => r.dew_f, show: (v) => fmt.t(v), best: (v) => -Math.max(v, 50) },
  { label: "Humidity", get: (r) => r.rh, show: (v) => fmt.pct(v) },
  { label: "Wind", get: (r) => r.wind_kt, show: (v, r) => (v < 1 ? "Calm" : `${cardinal(r.wind_dir)} ${fmt.kt(v)} ${unit.wind}`), best: (v) => -v },
  { label: "Gusts", get: (r) => r.gust_kt, show: (v) => `${fmt.kt(v)} ${unit.wind}`, best: (v) => -v },
  { label: "Rain today", get: (r) => r.rain_today_in, show: (v) => `${fmt.rain(v)} ${unit.rain}`, best: (v) => -v },
  { label: "Pressure", get: (r) => r.pressure_inhg, show: (v, r) => `${fmt.inhg(v)} ${unit.p}${r.pressure_trend ? ` <span class="faint">${esc(r.pressure_trend)}</span>` : ""}` },
  { label: "UV index", get: (r) => r.uv, show: (v) => fmt.n(v, 0) },
  { label: "Lightning (1 h)", get: (r) => r.lightning?.count_1h, show: (v, r) => (v ? `${v} strike${v === 1 ? "" : "s"}${isNum(r.lightning?.last_distance_sm) ? `, ${fmt.dist(r.lightning.last_distance_sm)} ${unit.dist}` : ""}` : "None"), best: (v) => -v },
  { label: "Today high / low", get: (r) => r.today?.high_f, show: (v, r) => `${fmt.t(v)} / ${fmt.t(r.today?.low_f)}` },
  { label: "Rain chance today", get: (r) => r.today?.precip_prob, show: (v) => fmt.pct(v), best: (v) => -v },
  { label: "Distance", get: (r) => r.distance_mi, show: (v) => (v === 0 ? "Home" : `${fmt.dist(v)} ${unit.dist}`) },
];

function scoreClass(s) { return !isNum(s) ? "" : s >= 80 ? "good" : s >= 55 ? "ok" : "poor"; }

function freshness(r) {
  if (r.waiting) return `<span class="faint">Waiting for its first reading…</span>`;
  if (!r.ts) return `<span class="faint">No reading yet</span>`;
  return `<span class="${r.stale ? "warn-text" : "faint"}">Updated ${fmt.ago(r.ts)}${r.stale ? " (stale)" : ""}</span>`;
}

function card(r) {
  const best = (data.best_ids || []).includes(r.id);
  const reasons = r.reasons?.length ? `Docked for: ${r.reasons.map(esc).join(", ")}` : isNum(r.score) ? "Nothing to complain about" : "";
  return `<div class="card cmp-card${best ? " best" : ""}">
    <div class="cmp-top">
      <div><div class="name">${esc(r.name)}${r.kind === "home" ? ` <span class="pill">Yours</span>` : ""}${best ? ` <span class="pill win">Nicest now</span>` : ""}</div>
        <div class="small faint">${r.kind === "home" ? "Your station" : `${isNum(r.distance_mi) ? `${fmt.dist(r.distance_mi)} ${unit.dist} away · ` : ""}<a href="${esc(r.url)}" target="_blank" rel="noopener">#${esc(r.id)}</a>`}</div></div>
      ${r.icon ? icon(r.icon, r.is_day !== 0, r.text || "") : ""}
    </div>
    <div class="cmp-mid">
      <div class="now">${fmt.t(r.temp_f)}</div>
      <div class="score ${scoreClass(r.score)}" title="Comfort score out of 100"><b>${isNum(r.score) ? r.score : "--"}</b><span>score</span></div>
    </div>
    <div class="muted">${[r.text ? esc(r.text) : "", isNum(r.feels_f) ? `feels ${fmt.t(r.feels_f)}` : ""].filter(Boolean).join(" · ")}</div>
    <div class="small faint cmp-why">${reasons}</div>
    <div class="small">${freshness(r)} · <a href="${r.kind === "home" ? "/" : `/?station=${encodeURIComponent(r.id)}`}">Open dashboard</a></div>
  </div>`;
}

function render() {
  const rows = data.rows || [];
  const peers = rows.filter((r) => r.kind === "station");
  if (!peers.length) {
    $("#winner").innerHTML = `<div class="card">No other stations yet. Add one on the <a href="/settings">⚙ Settings</a> page under <b>Other Tempest stations</b>. Paste a station number or a tempestwx.com/station/… link.</div>`;
  } else {
    const winners = rows.filter((r) => (data.best_ids || []).includes(r.id));
    const names = winners.map((r) => esc(r.name)).join(" and ");
    const waitMsg = data.feed === "demo" ? "The demo can't reach other stations. Add a Tempest token to see them."
      : data.feed === "off" ? "Live readings for other stations need the Tempest WebSocket, which is turned off on the Settings page."
      : "Waiting for live readings from the other stations. They arrive about once a minute.";
    $("#winner").innerHTML = winners.length
      ? `<div class="card cmp-winner"><span class="small faint">Nicest weather right now</span><div><b>${winners.length > 1 ? `Tie: ${names}` : names}</b> <span class="muted">scores ${winners[0].score} out of 100</span></div></div>`
      : `<div class="card muted">${waitMsg}</div>`;
  }
  if (data.error) $("#winner").innerHTML += `<div class="card small warn-text" style="margin-top:10px">${esc(data.error)}</div>`;
  $("#cards").innerHTML = rows.map(card).join("") || `<div class="card muted">Waiting for your station…</div>`;

  const head = `<tr><th></th>${rows.map((r) => `<th>${esc(r.name)}</th>`).join("")}</tr>`;
  const body = ROWS.map((row) => {
    const vals = rows.map((r) => row.get(r));
    let bestIdx = new Set();
    const nums = vals.map((v, i) => (isNum(v) && !rows[i].stale ? row.best?.(v) : undefined));
    const valid = nums.filter(isNum);
    if (row.best && valid.length > 1 && new Set(valid).size > 1) {
      const top = Math.max(...valid);
      nums.forEach((n, i) => { if (n === top) bestIdx.add(i); });
    }
    return `<tr><th>${row.label}</th>${vals.map((v, i) => `<td class="${bestIdx.has(i) ? "hi" : ""}">${isNum(v) ? row.show(v, rows[i]) : "--"}</td>`).join("")}</tr>`;
  }).join("");
  $("#table").innerHTML = `<thead>${head}</thead><tbody>${body}</tbody>`;
}

const HOWTO = () => `<b>How the score works.</b> Every station starts at 100 and loses points for things most people don't enjoy:
  feeling colder than ${fmt.t(65)} or hotter than ${fmt.t(78)} (points for each degree past them), a dew point above ${fmt.t(60)} (muggy),
  wind over ${fmt.kt(10)} ${unit.wind} or gusts over ${fmt.kt(20)} ${unit.wind}, rain in the last hour (−25) or earlier today (−5),
  lightning within ${fmt.dist(10)} ${unit.dist} in the last hour (−30), and very high UV (−5). Readings older than 20 minutes aren't scored.
  The highlighted cells in the table use the same ideas: feels-like closest to ${fmt.t(72)}, lowest dew point (anything under ${fmt.t(50)} counts as equally nice),
  calmest wind, least rain and lightning. Every station is shown in the units picked on the Settings page.`;

let pending = null;
async function refresh() {
  try { data = await api("/api/compare"); render(); } catch (e) { console.error(e); }
}
function soon() { if (!pending) pending = setTimeout(() => { pending = null; refresh(); }, 1500); }

async function boot() {
  const s = await api("/api/status");
  $("#brand-name").textContent = s.station?.name || "Weather";
  initTheme(s.station);
  setUnits(s.units);
  initStationNav(s.stations);
  $("#howto").innerHTML = HOWTO();
  await refresh();
  connectStream({ compare: (d) => { data = d; render(); }, current: soon });
  setInterval(refresh, 60000); // keeps "updated … ago" honest
}

boot().catch((e) => { $("#cards").innerHTML = `<div class="card">Couldn't load: ${esc(e.message)}</div>`; });
