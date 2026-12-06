import { $, $$, api, fmt, cv, unit, setUnits, VIEW, withStation, initStationNav, cardinal, esc, connectStream, initTheme, initLive, renderAlerts } from "./common.js";
import { timeChart, windRose, skewT } from "./charts.js";

const S = { current: null, station: null, airports: [], sounding: null, model: null, roseHours: 24, trendHours: 24, uaIdx: 0 };

const ROSE_LIGHT = ["#9dc8f7", "#6aabf1", "#338ced", "#2370cd", "#1757ac", "#0e3d7e"];
const ROSE_DARK = ["#1757ac", "#2370cd", "#338ced", "#6aabf1", "#9dc8f7", "#cce3fd"];

const kv = (label, value, title = "") => `<div title="${esc(title)}"><span>${label}</span><b>${value}</b></div>`;

function renderStation() {
  const c = S.current;
  if (!c) return;
  const elev = S.station.elev_ft;
  const isa = 15 - 1.98 * (elev / 1000);
  const toC = (f) => (Number.isFinite(f) ? (f - 32) * 5 / 9 : null);
  const oatC = toC(c.temp_f);
  const gf = c.gust_kt && c.wind_kt ? c.gust_kt - c.wind_kt : null;
  const rhoStd = 1.225;
  $("#stn-title").textContent = `${S.station.name} · surface`;
  $("#stn-sub").textContent = `Field elevation ${fmt.ft(elev)} ${unit.alt} · observed ${fmt.time(c.ts)} · ${c.source}`;
  const wind = c.wind_kt < 1 ? "Calm" : `${fmt.dir(c.wind_dir)} @ ${fmt.kt(c.wind_kt)}${gf >= 10 ? ` G${fmt.kt(c.gust_kt)}` : ""} ${unit.wind}`;
  $("#stn-kv").innerHTML = [
    kv("Altimeter", `${fmt.inhg(c.altimeter_inhg)} ${unit.p}`, "NWS altimeter setting computed from station pressure and field elevation"),
    kv("Station pressure", `${fmt.inhg(c.station_inhg)} ${unit.p}`),
    kv("Pressure altitude", `${fmt.ft(c.pressure_alt_ft)} ${unit.alt}`),
    kv("Density altitude", `${fmt.ft(c.density_alt_ft)} ${unit.alt}`, "Moist-air density altitude (NWS formula)"),
    kv("DA above field", c.density_alt_ft == null ? "--" : `${fmt.signed(cv.alt(c.density_alt_ft - elev), 0)} ${unit.alt}`),
    kv("ISA deviation", oatC == null ? "--" : `${fmt.dt((oatC - isa) * 9 / 5, 1)}${unit.t.slice(1)}`),
    kv("Temp / dew", `${fmt.t1(c.temp_f)} / ${fmt.t1(c.dew_f)}${unit.t.slice(1)}`),
    kv("Spread", `${fmt.n(cv.dt(c.spread_f), 1)}${unit.t}`),
    kv("Est. cloud base", `${fmt.ft(c.cloud_base_ft)} ${unit.alt} AGL`, "Lifted condensation level from the temperature/dew point spread (~125 m per °C)"),
    kv("Wind", wind),
    kv("Gust factor", gf != null ? `${fmt.kt(gf)} ${unit.wind}` : "--"),
    kv("Lull", `${fmt.kt(c.wind_lull_kt)} ${unit.wind}`),
    kv("Rel. humidity", fmt.pct(c.rh)),
    kv("Air density", c.air_density ? `${c.air_density.toFixed(3)} kg/m³ (${Math.round(c.air_density / rhoStd * 100)}%)` : "--"),
    kv("Wet bulb", `${fmt.t(c.wet_bulb_f)}${unit.t.slice(1)}`),
    kv("Lightning", c.lightning?.last_ts ? `${fmt.dist(c.lightning.last_distance_sm)} ${unit.dist}, ${fmt.ago(c.lightning.last_ts)}` : "None"),
  ].join("");
  const t = c.pressure_trend || {};
  const row = (h) => {
    const v = t[`d${h}h_inhg`];
    // Second column: hPa, or inHg when hPa is already the chosen unit.
    const alt = unit.p === "hPa" ? fmt.signed(v, 2) + " inHg" : fmt.signed(v * 33.8639, 1) + " hPa";
    return `<tr><td>${h} h</td><td>${fmt.dp(v)} ${unit.p}</td><td>${v == null ? "--" : alt}</td></tr>`;
  };
  $("#tendency").innerHTML = `<thead><tr><th>Window</th><th>Change</th><th></th></tr></thead><tbody>${[1, 3, 6, 12, 24].map(row).join("")}</tbody>
    <tfoot><tr><td colspan="3" class="small muted" style="text-align:left">3-hour tendency: <b>${esc(t.label || "--")}</b></td></tr></tfoot>`;
}

async function renderRose() {
  const data = await api(withStation(`/api/windrose?hours=${S.roseHours}`));
  if (unit.wind !== "kt") { // relabel the knot bins in the chosen unit
    data.bins = data.bins.map((b) => b.replace(/\d+/g, (n) => String(Math.round(cv.wind(+n)))));
    data.unit = unit.wind;
  }
  const dark = document.documentElement.dataset.theme === "dark";
  windRose($("#rose"), data, dark ? ROSE_DARK : ROSE_LIGHT);
}

// ---------- upper air ----------
function interpProfile(levels, zft) {
  const L = levels.filter((l) => Number.isFinite(l.z_ft)).sort((a, b) => a.z_ft - b.z_ft);
  for (let i = 0; i < L.length - 1; i++) {
    const a = L[i], b = L[i + 1];
    if (zft >= a.z_ft && zft <= b.z_ft) {
      const f = (zft - a.z_ft) / (b.z_ft - a.z_ft);
      const uv = (l) => [-l.wspd_kt * Math.sin(l.wdir * Math.PI / 180), -l.wspd_kt * Math.cos(l.wdir * Math.PI / 180)];
      const [ua, va] = uv(a), [ub, vb] = uv(b);
      const u = ua + (ub - ua) * f, v = va + (vb - va) * f;
      return {
        wspd: Math.hypot(u, v), wdir: (Math.atan2(-u, -v) * 180 / Math.PI + 360) % 360,
        t: a.t_c + (b.t_c - a.t_c) * f, td: a.td_c + (b.td_c - a.td_c) * f,
      };
    }
  }
  return null;
}

function renderUpperAir() {
  const sd = S.sounding;
  const profiles = sd?.profiles || [];
  if (!profiles.length) { $("#skewt").innerHTML = `<p class="muted">Sounding unavailable.</p>`; return; }
  const idx = Math.min(S.uaIdx, profiles.length - 1);
  const prof = profiles[idx];
  $("#ua-hours").innerHTML = profiles.filter((_, i) => i % 3 === 0).map((p) => {
    const i = profiles.indexOf(p);
    const label = i === 0 ? "Now" : `+${i} h`;
    return `<button data-ua="${i}" aria-pressed="${i === idx}">${label}</button>`;
  }).join("");
  $$("[data-ua]").forEach((b) => b.addEventListener("click", () => { S.uaIdx = +b.dataset.ua; renderUpperAir(); }));
  const c = S.current;
  const stnMb = c?.station_inhg ? c.station_inhg * 33.8639 : null;
  skewT($("#skewt"), prof.levels.filter((l) => !stnMb || l.p <= stnMb + 5), stnMb ? { p: stnMb + 5 } : null);
  const elev = S.station.elev_ft;
  const alts = [3000, 6000, 9000, 12000, 18000, 24000, 30000, 34000];
  const rows = alts.map((a) => {
    if (a < elev + 1500) return `<tr><td>${fmt.ft(a)}</td><td colspan="3" class="faint">within ${fmt.ft(1500)} ${unit.alt} of field</td></tr>`;
    const w = interpProfile(prof.levels, a);
    if (!w) return "";
    const lt = w.wspd < 5 ? "Light & variable" : `${fmt.dir(w.wdir)} @ ${fmt.kt(w.wspd)} ${unit.wind}`;
    const tU = (c) => (unit.t === "°C" ? c : c * 9 / 5 + 32);
    return `<tr><td>${fmt.ft(a)}</td><td>${lt}</td><td>${fmt.signed(tU(w.t), 0)}${unit.t}</td><td>${a >= 24000 ? "" : fmt.n((w.t - w.td) * (unit.t === "°C" ? 1 : 9 / 5), 0) + "°"}</td></tr>`;
  }).join("");
  $("#aloft").innerHTML = `<thead><tr><th>${unit.alt} MSL</th><th>Wind</th><th>Temp</th><th>Spread</th></tr></thead><tbody>${rows}</tbody>`;
  // freezing level from the profile itself
  let frz = null;
  const L = prof.levels.filter((l) => Number.isFinite(l.z_ft)).sort((a, b) => a.z_ft - b.z_ft);
  for (let i = 0; i < L.length - 1; i++) {
    if (L[i].t_c > 0 && L[i + 1].t_c <= 0) { frz = L[i].z_ft + (L[i + 1].z_ft - L[i].z_ft) * (L[i].t_c / (L[i].t_c - L[i + 1].t_c)); break; }
  }
  const m = S.model || {};
  $("#ua-kv").innerHTML = [
    kv("Freezing level", frz ? `${fmt.ft(frz)} ${unit.alt} MSL` : (m.freezing_level_ft ? `${fmt.ft(m.freezing_level_ft)} ${unit.alt}` : "--")),
    kv("CAPE", m.cape != null ? `${Math.round(m.cape)} J/kg` : "--"),
    kv("Lifted index", m.lifted_index != null ? fmt.n(m.lifted_index, 1) : "--"),
    kv("Cloud low / mid / high", `${fmt.pct(m.cloud_low)} / ${fmt.pct(m.cloud_mid)} / ${fmt.pct(m.cloud_high)}`),
    kv("Model visibility", m.visibility_sm != null ? `${fmt.dist(Math.min(m.visibility_sm, 10))}${m.visibility_sm >= 10 ? "+" : ""} ${unit.dist}` : "--"),
  ].join("");
  $("#ua-sub").textContent = `Model sounding over your home station · valid ${new Date(prof.time).toLocaleString([], { weekday: "short", hour: "numeric" })}${sd.demo ? " (demo)" : ""}`;
}

// ---------- airports ----------
function renderAirports() {
  const el = $("#airports");
  el.innerHTML = (S.airports || []).map((a) => {
    const m = a.metar;
    const cat = m?.flight_category;
    let body;
    if (m) {
      const wind = m.wind_kt == null ? "--" : m.wind_kt < 1 ? "Calm" : `${m.wind_vrb ? "VRB" : fmt.dir(m.wind_dir)} @ ${fmt.kt(m.wind_kt)}${m.gust_kt ? ` G${fmt.kt(m.gust_kt)}` : ""} ${unit.wind}`;
      const sky = (m.clouds || []).map((c) => `${c.cover}${c.base_ft != null ? ` ${fmt.ft(c.base_ft)} ${unit.alt}` : ""}`).join(", ") || "Clear";
      body = `
        <div class="raw">${esc(m.raw || "")}</div>
        <div class="kv" style="margin-top:12px">
          ${kv("Wind", wind)}${kv("Visibility", unit.dist === "SM" || !Number.isFinite(m.visibility_sm) ? `${esc(m.visibility_raw ?? "--")} SM` : `${fmt.dist(m.visibility_sm, 1)}${m.visibility_sm >= 10 ? "+" : ""} ${unit.dist}`)}
          ${kv("Ceiling", m.ceiling_ft != null ? `${fmt.ft(m.ceiling_ft)} ${unit.alt}` : "None")}${kv("Sky", esc(sky))}
          ${kv("Temp / dew", `${fmt.t(m.temp_f)} / ${fmt.t(m.dew_f)}`)}${kv("Spread", `${fmt.n(cv.dt(m.spread_f), 0)}${unit.t}`)}
          ${kv("Altimeter", `${fmt.inhg(m.altimeter_inhg)} ${unit.p}`)}${kv("Density alt", `${fmt.ft(m.density_alt_ft)} ${unit.alt}`)}
          ${kv("Pressure alt", `${fmt.ft(m.pressure_alt_ft)} ${unit.alt}`)}${kv("Weather", esc(m.wx || "—"))}
        </div>
        ${a.runways?.length ? `<h3 style="margin-top:14px">Runway winds <span class="faint" style="text-transform:none;letter-spacing:0">(into-wind ends, ${unit.wind})</span></h3>
        <table class="rwy"><thead><tr><th>Rwy</th><th>Head</th><th>Cross</th><th>Gust X</th></tr></thead><tbody>
          ${a.runways.filter((r) => r.headwind_kt >= -0.5).map((r, i) => `<tr class="${i === 0 ? "best" : ""}"><td>${esc(r.runway)}${i === 0 ? " ✓" : ""}</td>
            <td>${r.headwind_kt >= 0 ? `${fmt.kt(r.headwind_kt)} head` : `${fmt.kt(-r.headwind_kt)} tail`}</td>
            <td>${fmt.kt(Math.abs(r.crosswind_kt))} ${r.crosswind_kt >= 0 ? "R" : "L"}</td>
            <td>${r.gust_crosswind_kt != null ? fmt.kt(Math.abs(r.gust_crosswind_kt)) : "--"}</td></tr>`).join("")}
        </tbody></table>` : ""}`;
    } else {
      const mc = a.model || {};
      body = `<p class="muted small">No METAR from ${esc(a.icao)} in the last 6 hours (field may not report). Model estimate:</p>
        <div class="kv">${kv("Temp / dew", `${fmt.t(mc.temp_f)} / ${fmt.t(mc.dew_f)}`)}${kv("Wind", mc.wind_kt != null ? `${fmt.dir(mc.wind_dir)} @ ${fmt.kt(mc.wind_kt)} G${fmt.kt(mc.gust_kt)} ${unit.wind}` : "--")}
        ${kv("Cloud", fmt.pct(mc.cloud))}${kv("Visibility", mc.visibility_sm != null ? `${fmt.dist(Math.min(10, mc.visibility_sm))} ${unit.dist}` : "--")}</div>`;
    }
    return `<div class="card">
      <div class="apt-head"><span class="icao">${esc(a.icao)}</span>${cat ? `<span class="cat ${esc(cat)}">${esc(cat)}</span>` : ""}
        <span class="aname">${esc(a.name || "")} · ${fmt.ft(a.elev_ft)} ${unit.alt}</span>
        <span class="spacer"></span><span class="small faint">${m?.time ? fmt.ago(m.time) : ""}</span></div>
      ${body}
      ${a.taf ? `<h3 style="margin-top:14px">TAF</h3><div class="raw">${esc(a.taf).replace(/\s+(FM\d{6}|TEMPO|BECMG|PROB\d{2})/g, "\n  $1")}</div>` : ""}
      ${a.metar_history?.length > 1 ? `<details style="margin-top:10px"><summary class="small muted">Previous METARs</summary><div class="raw" style="margin-top:6px">${a.metar_history.slice(1).map(esc).join("\n")}</div></details>` : ""}
    </div>`;
  }).join("") || `<div class="card muted">Loading airports…</div>`;
}

async function renderTrends() {
  const h = await api(withStation(`/api/history?hours=${S.trendHours}`));
  const pts = h.points, gap = h.bucket_s * 4;
  timeChart($("#ch-alt"), { gap, unit: unit.p, yFormat: (v) => v.toFixed(unit.p === "inHg" ? 2 : 0), series: [{ name: "Altimeter", color: "var(--series-3)", type: "area", values: pts.map((p) => [p.t, cv.p(p.altimeter_inhg)]) }] });
  timeChart($("#ch-da"), { gap, unit: unit.alt, yFormat: (v) => Math.round(v).toLocaleString(), series: [{ name: "Density altitude", color: "var(--series-4)", values: pts.map((p) => [p.t, cv.alt(p.density_alt_ft)]) }] });
  timeChart($("#ch-spread"), { gap, unit: unit.t, zeroBased: true, yFormat: (v) => v.toFixed(0), series: [{ name: "Spread", color: "var(--series-1)", type: "area", values: pts.map((p) => [p.t, cv.dt(p.spread_f)]) }] });
  timeChart($("#ch-gust"), { gap, unit: unit.wind, zeroBased: true, series: [
    { name: "Average", color: "var(--series-1)", type: "area", values: pts.map((p) => [p.t, cv.wind(p.wind_kt)]) },
    { name: "Gust", color: "var(--series-2)", width: 1.5, values: pts.map((p) => [p.t, cv.wind(p.gust_kt)]) }] });
}

// ---------- station METAR ----------
const SM = { station: "home", window: 10 };
try { SM.window = +(localStorage.getItem("wd-smw") || 10) === 60 ? 60 : 10; } catch { /* private mode */ }
SM.station = VIEW; // follows the station picked in the top bar

let smSeq = 0, smChoices = "";
async function renderStationMetar() {
  const seq = ++smSeq;
  let d;
  try { d = await api(`/api/station-metar?station=${encodeURIComponent(SM.station)}&window=${SM.window}`); }
  catch { if (seq === smSeq) $("#sm-card").innerHTML = `<div class="muted">Station METAR unavailable.</div>`; return; }
  if (seq !== smSeq) return; // a newer request (other station or window) is on its way
  const sel = $("#sm-station");
  if (!d.choices.some((c) => c.id === SM.station)) { SM.station = "home"; return renderStationMetar(); }
  const key = JSON.stringify(d.choices);
  if (key !== smChoices) { // rebuild only when the list changes, so an open dropdown isn't closed
    smChoices = key;
    sel.innerHTML = d.choices.map((c) => `<option value="${esc(c.id)}">${esc(c.name)}</option>`).join("");
  }
  sel.value = SM.station;
  sel.hidden = d.choices.length < 2;
  $$("[data-smw]").forEach((b) => b.setAttribute("aria-pressed", String(+b.dataset.smw === SM.window)));
  if (!d.metar) { $("#sm-card").innerHTML = `<div class="muted">${esc(d.reason || "No readings yet")}</div>`; return; }
  const x = d.decoded;
  const age = x.age_s > 1200 ? ` <span class="warn-text">(latest reading ${Math.round(x.age_s / 60)} min old)</span>` : "";
  $("#sm-card").innerHTML = `
    <div class="raw">${esc(d.metar)}</div>
    <div class="kv" style="margin-top:12px">
      ${kv("Wind", esc((x.wind || "--").replace(/(\d+) kt/g, (_, n) => `${fmt.kt(+n)} ${unit.wind}`)))}${kv("Weather", esc(x.weather))}
      ${kv("Temp / dew", `${fmt.t(x.temp_f)} / ${fmt.t(x.dew_f)}`)}${kv("Altimeter", `${fmt.inhg(x.altimeter_inhg)} ${unit.p}`)}
      ${kv("Peak gust", Number.isFinite(x.peak_gust_kt) ? `${fmt.kt(x.peak_gust_kt)} ${unit.wind}` : "--")}${kv("Rain in window", `${fmt.rain(x.rain_window_in)} ${unit.rain}`)}
      ${kv("Nearest lightning", Number.isFinite(x.closest_lightning_sm) ? `${fmt.dist(x.closest_lightning_sm)} ${unit.dist}` : "None")}${kv("3 h tendency", Number.isFinite(x.tendency_3h_mb) ? `${fmt.dp(x.tendency_3h_mb / 33.8639)} ${unit.p}` : "--")}
    </div>
    <p class="small faint" style="margin:10px 0 0">${SM.window === 60 ? "Averages of the last 60 minutes" : "Averages of the last 10 minutes"} (${x.count} readings, ending ${fmt.time(x.to_ts)})${age}.
      Wind is the vector mean; gusts show when peak and lull in the last 10 minutes differ by 10 kt (${fmt.kt(10)} ${unit.wind}). Rain intensity uses the last 10 minutes, lightning the last 15 (TS within 5 NM, VCTS 5–10 NM).
      No visibility or cloud groups: a Tempest has no sensors for them.${d.note ? ` ${esc(d.note)}.` : ""}</p>`;
}

async function boot() {
  let b;
  try { b = await api(withStation("/api/bootstrap")); }
  catch (e) { if (VIEW !== "home" && e.status === 404) { location.replace("/aviation"); return; } throw e; }
  const sd = await api("/api/sounding");
  // The sounding panel is about your home, so its model numbers come from home's forecast too.
  if (VIEW !== "home" && b.view !== "home") { try { b.forecast = await api("/api/forecast"); } catch { b.forecast = null; } }
  setUnits(b.units);
  initStationNav(b.stations || []);
  Object.assign(S, { current: b.current, station: b.station, airports: b.airports, sounding: sd, model: b.forecast?.model_now });
  $("#brand-name").textContent = b.status.station?.name || "Weather";
  $("#demo").hidden = !b.status.demo;
  initTheme(b.station);
  initLive(() => S.current?.ts);
  renderAlerts(VIEW !== "home" && b.view !== "home" ? [] : b.alerts); // alerts are about your home
  renderStation(); renderAirports(); renderUpperAir();
  renderRose().catch(console.error);
  renderTrends().catch(console.error);
  renderStationMetar().catch(console.error);
  $$("[data-smw]").forEach((btn) => btn.addEventListener("click", () => {
    SM.window = +btn.dataset.smw;
    try { localStorage.setItem("wd-smw", String(SM.window)); } catch { /* ignore */ }
    renderStationMetar();
  }));
  $("#sm-station").addEventListener("change", (e) => {
    SM.station = e.target.value;
    location.href = withStation("/aviation", SM.station); // the whole page follows, like the top-bar picker
  });
  $("#footer").textContent = "Station data: Tempest · METAR/TAF: aviationweather.gov · Sounding & model: Open-Meteo. For situational awareness only; use official sources for flight planning.";
  $$("[data-rose]").forEach((btn) => btn.addEventListener("click", () => {
    S.roseHours = +btn.dataset.rose;
    $$("[data-rose]").forEach((x) => x.setAttribute("aria-pressed", String(x === btn)));
    renderRose();
  }));
  $$("[data-th]").forEach((btn) => btn.addEventListener("click", () => {
    S.trendHours = +btn.dataset.th;
    $$("[data-th]").forEach((x) => x.setAttribute("aria-pressed", String(x === btn)));
    renderTrends();
  }));
  window.addEventListener("themechange", () => renderRose().catch(() => {}));
  const peer = VIEW !== "home" && b.view !== "home";
  connectStream({
    current: (c) => { if (!peer) { S.current = c; renderStation(); renderStationMetar().catch(() => {}); } },
    station: async (e) => {
      if (!peer || String(e.id) !== VIEW) return;
      try { const v = await api(withStation("/api/station-view")); S.current = v.current; renderStation(); } catch { /* ignore */ }
      renderStationMetar().catch(() => {});
    },
    airports: (a) => { S.airports = a; renderAirports(); },
    alerts: (a) => { if (!peer) renderAlerts(a); },
    places: async () => { try { S.sounding = await api("/api/sounding"); const f = await api("/api/forecast"); S.model = f.model_now; renderUpperAir(); } catch { /* ignore */ } },
  });
  setInterval(() => { renderRose().catch(() => {}); renderTrends().catch(() => {}); renderAirports(); }, 5 * 60 * 1000);
}

boot().catch((e) => { console.error(e); document.querySelector("main").insertAdjacentHTML("afterbegin", `<div class="card">Could not reach the dashboard API: ${esc(e.message)}</div>`); });
