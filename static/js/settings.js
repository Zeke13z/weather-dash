// Settings page: renders every editable setting from /api/settings, grouped,
// and saves only what changed. Validation happens on the server too.
import { $, $$, api, esc, initTheme, setUnits, unit, initStationNav } from "./common.js";

let fields = [];
let draft = {}; // key -> new value (null = reset to default)
let badInputs = {}; // key -> true while a number box holds an invalid value
let pendingAdds = []; // airport codes typed but not yet confirmed

const same = (a, b) => JSON.stringify(a) === JSON.stringify(b);
const JSON_HEADERS = { "Content-Type": "application/json" };
// POST JSON to the dashboard; throws with the server's message on failure.
async function post(path, data) {
  const r = await fetch(path, { method: "POST", headers: JSON_HEADERS, body: JSON.stringify(data ?? {}) });
  const body = await r.json().catch(() => ({}));
  if (!r.ok) throw new Error(typeof body.detail === "string" ? body.detail : `HTTP ${r.status}`);
  return body;
}

// Alert thresholds are stored in US units; show them in the units picked under "Units".
function shown(f, v) {
  if (!f.unit || typeof v !== "number") return v;
  if (f.unit === "t") return +(unit.t === "°C" ? (v - 32) * 5 / 9 : v).toFixed(1);
  const k = f.unit === "wind" ? { kt: 1, mph: 1.150779, "km/h": 1.852, "m/s": 0.514444 }[unit.wind]
    : { SM: 1, mi: 1, km: 1.609344, NM: 0.868976 }[unit.dist];
  return +(v * (k || 1)).toFixed(1);
}
function stored(f, v) {
  if (!f.unit) return v;
  if (f.unit === "t") return unit.t === "°C" ? v * 9 / 5 + 32 : v;
  const k = f.unit === "wind" ? { kt: 1, mph: 1.150779, "km/h": 1.852, "m/s": 0.514444 }[unit.wind]
    : { SM: 1, mi: 1, km: 1.609344, NM: 0.868976 }[unit.dist];
  return v / (k || 1);
}
const labelOf = (f) => (f.unit ? `${f.label.replace(/\s*\([^)]*\)$/, "")} (${unit[f.unit]})` : f.label);
function syncUnits() {
  const u = (k) => fields.find((f) => f.key === k)?.value;
  setUnits({ temp: u("units_temp"), wind: u("units_wind"), pressure: u("units_pressure"), rain: u("units_rain"),
    distance: u("units_distance"), altitude: u("units_altitude") });
}

function current(f) { return f.key in draft ? (draft[f.key] === null ? f.default : draft[f.key]) : f.value; }

function setDraft(f, value) {
  if (same(value, f.value)) delete draft[f.key];
  else draft[f.key] = value;
  if (f.key === "ai_limit_preset") applyPreset(value);
  else if (presetKeys().includes(f.key)) markCustom();
  updateBar();
}

// AI limits: a preset fills in the limit fields; changing one of them by hand makes it "Custom".
const presetField = () => fields.find((x) => x.key === "ai_limit_preset");
const presetKeys = () => Object.keys(Object.values(presetField()?.presets || {})[0] || {});
function applyPreset(name) {
  const vals = presetField()?.presets?.[name];
  if (!vals) return;
  for (const [k, v] of Object.entries(vals)) {
    const f = fields.find((x) => x.key === k);
    if (!f) continue;
    if (same(v, f.value)) delete draft[k]; else draft[k] = v;
    delete badInputs[k];
    // Update just these inputs, so anything half-typed elsewhere on the page stays as it is.
    const el = $(`#f-${k}`);
    if (!el) continue;
    if (f.type === "bool") el.checked = !!v; else { el.value = v; el.classList.remove("bad"); }
  }
}
function markCustom() {
  const pf = presetField();
  if (!pf || (pf.key in draft ? draft[pf.key] : pf.value) === "custom") return;
  if (pf.value === "custom") delete draft[pf.key]; else draft[pf.key] = "custom";
  const el = $(`#f-${pf.key}`);
  if (el) el.value = "custom";
}

function updateBar() {
  const n = Object.keys(draft).length;
  $("#savebar").hidden = n === 0;
  $("#save-msg").textContent = `${n} unsaved change${n === 1 ? "" : "s"}`;
}

function input(f) {
  const v = current(f);
  const id = `f-${f.key}`;
  if (f.type === "bool") {
    return `<label class="switch"><input type="checkbox" id="${id}" ${v ? "checked" : ""}><span></span></label>`;
  }
  if (f.type === "int" || f.type === "float") {
    const lo = shown(f, f.min), hi = shown(f, f.max);
    return `<input class="in" type="number" id="${id}" value="${esc(shown(f, v))}" min="${Math.min(lo, hi)}" max="${Math.max(lo, hi)}" step="${f.unit ? "any" : f.step || 1}">`;
  }
  if (f.type === "choice") {
    return `<select class="in" id="${id}">${f.choices.map(([val, label]) => `<option value="${esc(val)}" ${val === v ? "selected" : ""}>${esc(label)}</option>`).join("")}</select>`;
  }
  if (f.type === "text") return `<input class="in" type="text" id="${id}" value="${esc(v)}" maxlength="60">`;
  if (f.type === "model") {
    // Options come live from the provider (/api/ai-models); the saved model is always listed.
    const info = aiModels?.[f.provider];
    const opts = [...(info?.models || [])];
    if (!opts.some(([m]) => m === v)) opts.unshift([v, `${v}${info?.source === "live" ? " (no longer offered)" : ""}`]);
    const note = !info ? "Loading the model list…"
      : info.source === "live" ? `Live list from ${f.provider === "claude" ? "Anthropic" : "Google"}, checked ${new Date(info.checked * 1000).toLocaleString([], { month: "short", day: "numeric", hour: "numeric", minute: "2-digit" })}.`
      : `Built-in list${info.error ? ` (${info.error})` : " (save an API key to get the live list)"}.`;
    const warn = info && !info.chosen_offered ? ` <b>Your pick isn't offered anymore; using ${esc(info.using)} until you choose.</b>` : "";
    const chain = info?.chain?.length > 1 ? `<br>On rate limits it rolls down to: ${info.chain.slice(1).map(esc).join(", ")}.` : "";
    const other = info?.not_text?.length ? `<br>Also on your key, but not usable for text answers here: ${info.not_text.map(esc).join(", ")}.` : "";
    return `<select class="in" id="${id}">${opts.map(([m, label]) => `<option value="${esc(m)}" ${m === v ? "selected" : ""}>${esc(label)}${label !== m ? ` · ${esc(m)}` : ""}</option>`).join("")}</select>
      <div class="faint small" style="margin-top:4px">${esc(note)}${warn} <button type="button" class="link" data-models-refresh>Check for new models</button>${chain}${other}</div>`;
  }
  if (f.type === "secret") {
    // Write-only: the server never sends a saved key back, only whether one is saved.
    const typed = typeof draft[f.key] === "string" ? draft[f.key] : "";
    const removing = draft[f.key] === null;
    const ph = removing ? "Will be removed when you save"
      : f.is_set ? `Saved${f.hint ? ` (ends …${f.hint})` : ""}${f.from_env ? " from the server's environment" : ""}. Paste a new key to replace it.`
      : "Paste your API key";
    return `<input class="in" type="password" id="${id}" value="${esc(typed)}" placeholder="${esc(ph)}" autocomplete="off" spellcheck="false" style="min-width:min(100%,340px)">`;
  }
  if (f.type === "ident") return `<input class="in short" type="text" id="${id}" value="${esc(v)}" maxlength="4" style="text-transform:uppercase">`;
  if (f.type === "airports") {
    return `<div class="chips" id="${id}">${v.map((a) => `<span class="chip on">${esc(a)}<button type="button" data-del="${esc(a)}" aria-label="Remove ${esc(a)}">×</button></span>`).join("")}
      <input class="in short" placeholder="Add (e.g. KADS)" maxlength="4" data-add></div>`;
  }
  if (f.type === "cities") {
    return `<div id="${id}" class="cities-edit">
      ${v.map((c, i) => `<div class="city-row"><b>${esc(c.name)}</b><span class="faint">${c.lat.toFixed(3)}, ${c.lon.toFixed(3)}</span><button type="button" class="btn small" data-rm="${i}">Remove</button></div>`).join("") || `<div class="faint small">No places yet.</div>`}
      <div class="city-search"><input class="in" placeholder="Search a city to add…" data-q><div class="results" data-results></div></div></div>`;
  }
  if (f.type === "stations") {
    return `<div id="${id}" class="cities-edit">
      ${v.map((p, i) => `<div class="city-row"><input class="in name-in" data-name="${i}" value="${esc(p.name || `Station ${p.id}`)}" maxlength="60" aria-label="Name for station ${esc(p.id)}"><span class="faint">#${esc(p.id)}</span><a class="small" href="https://tempestwx.com/station/${encodeURIComponent(p.id)}/" target="_blank" rel="noopener">view</a><button type="button" class="btn small" data-rm="${i}">Remove</button></div>`).join("") || `<div class="faint small">No stations yet.</div>`}
      <div class="city-search station-add"><input class="in" placeholder="Station number or tempestwx.com/station/… link" data-sq><button type="button" class="btn small" data-sadd>Add</button></div>
      <div class="faint small" data-smsg></div></div>`;
  }
  return "";
}

function render() {
  pendingAdds = [];
  syncUnits();
  const groups = [...new Set(fields.map((f) => f.group))];
  $("#form").innerHTML = groups.map((g) => `
    <section><div class="section-head"><h2>${esc(g)}</h2></div>
      <div class="card setting-list">
        ${fields.filter((f) => f.group === g).map((f) => `
          <div class="setting" data-key="${f.key}">
            <div class="s-label"><label for="f-${f.key}">${esc(labelOf(f))}</label>
              ${f.live ? "" : `<span class="tag">restart</span>`}${(f.key in draft ? draft[f.key] !== null : f.overridden) ? `<button type="button" class="link" data-reset="${f.key}">${f.type === "secret" ? "Remove saved key" : "Reset to default"}</button>` : ""}
              <div class="faint small">${esc(f.help || "")}</div></div>
            <div class="s-input">${input(f)}</div>
          </div>`).join("")}
      </div></section>`).join("");
  wire();
  wireModelRefresh(document);
  showInsightStatus();
  showUsage();
  showSignIn();
}

// ---------- Visitors & sign-in: the admin password, signing out ----------
async function showSignIn() {
  const row = $('[data-key="trust_home_network"] .s-label');
  if (!row) return;
  let me;
  try { me = await api("/api/me"); } catch { return; }
  $("#signin-box")?.remove();
  const how = me.how === "password" ? "You're signed in with the admin password."
    : me.how === "home" ? "You're the owner here because you're on your home network." : "";
  const pw = !me.password_set ? "No admin password yet. Set one to sign in from outside your home network."
    : me.password_source === "env" ? "The admin password comes from SETTINGS_PASSWORD on the server. Setting one here replaces it."
    : "An admin password is set.";
  row.insertAdjacentHTML("beforeend", `<div id="signin-box" class="small" style="margin-top:8px">
    <div>${esc(how)} ${esc(pw)}</div>
    <div class="signin-row">
      <input class="in" type="password" id="new-pw" placeholder="${me.password_set ? "New admin password" : "Admin password"}" autocomplete="new-password" minlength="8" maxlength="200">
      <input class="in" type="password" id="new-pw2" placeholder="Type it again" autocomplete="new-password" maxlength="200">
      <button type="button" class="btn small" id="pw-save">${me.password_set ? "Change password" : "Set password"}</button>
      ${me.password_source === "settings" ? `<button type="button" class="link" id="pw-remove">Remove password</button>` : ""}
      ${me.how === "password" ? `<button type="button" class="link" id="sign-out">Sign out</button>` : ""}
    </div>
    <div class="faint">At least 8 characters. Changing it signs out every other browser. Visitors sign in at <code>/signin</code>.</div></div>`);
  $("#pw-save").addEventListener("click", async () => {
    const a = $("#new-pw").value, b = $("#new-pw2").value;
    if (a.length < 8) { toast("Use at least 8 characters", true); return; }
    if (a !== b) { toast("The two passwords don't match", true); return; }
    try { await post("/api/auth/password", { password: a }); toast("Admin password saved."); showSignIn(); }
    catch (e) { toast(e.message, true); }
  });
  $("#pw-remove")?.addEventListener("click", async () => {
    if (!confirm("Remove the admin password? Then only your home network can open Settings.")) return;
    try { await post("/api/auth/password", { password: null }); toast("Admin password removed."); showSignIn(); }
    catch (e) { toast(e.message, true); }
  });
  $("#sign-out")?.addEventListener("click", async () => {
    try { const r = await post("/api/auth/logout", {}); location.href = r.admin ? "/settings" : "/"; }
    catch (e) { toast(e.message, true); }
  });
}

// Under "Limits preset": what's been used today and this month, and any pause.
async function showUsage() {
  const row = $('[data-key="ai_limit_preset"] .s-label');
  if (!row) return;
  let u;
  try { u = await api("/api/ai-usage"); } catch { return; }
  $("#ai-usage")?.remove();
  const t = (ts) => new Date(ts * 1000).toLocaleString([], { weekday: "short", hour: "numeric", minute: "2-digit" });
  const parts = [
    `Today: Gemini ${u.gemini.calls_today}${u.limits.gemini_daily ? ` of ${u.limits.gemini_daily}` : ""}, Claude ${u.claude.calls_today}${u.limits.claude_daily ? ` of ${u.limits.claude_daily}` : ""} insights.`,
    `Claude this month: about $${u.claude.cost_month.toFixed(2)}${u.limits.claude_monthly_usd ? ` of $${u.limits.claude_monthly_usd}` : ""} (${u.claude.calls_month} insights).`,
  ];
  for (const p of ["gemini", "claude"]) {
    if (u[p].paused_until) parts.push(`${p === "gemini" ? "Gemini" : "Claude"} paused until ${t(u[p].paused_until)}: ${u[p].paused_why}.`);
    for (const m of u[p].paused_models || []) parts.push(`${m.model} paused until ${t(m.until)} (rate limit)${u.rolldown ? "; the next model down answers meanwhile" : ""}.`);
  }
  row.insertAdjacentHTML("beforeend", `<div id="ai-usage" class="small" style="margin-top:4px">${parts.map(esc).join("<br>")}</div>`);
}

let aiPoll;
let aiModels = null; // {claude: {models, source, checked, error, chosen_offered, using}, gemini: {...}}
async function loadModels(refresh = false) {
  try { aiModels = await api(`/api/ai-models${refresh ? "?refresh=true" : ""}`); } catch { return; }
  // Redraw only the two model rows, so nothing half-typed elsewhere on the page is lost.
  for (const f of fields.filter((x) => x.type === "model")) {
    const box = $(`[data-key="${f.key}"] .s-input`);
    if (!box) continue;
    box.innerHTML = input(f);
    $(`#f-${f.key}`).addEventListener("change", (e) => setDraft(f, e.target.value));
    wireModelRefresh(box);
  }
}
function wireModelRefresh(root) {
  root.querySelectorAll("[data-models-refresh]").forEach((b) => b.addEventListener("click", () => { b.textContent = "Checking…"; loadModels(true); }));
}
// Under the AI insight setting: is it working, and if not, why (e.g. a rejected key).
async function showInsightStatus() {
  const row = $('[data-key="ai_show"] .s-label');
  if (!row) return;
  let st;
  try { st = await api("/api/insight"); } catch { return; }
  const old = $("#ai-status");
  if (old) old.remove();
  const msg = st.status === "off" ? "Hidden, and no AI calls are made." : st.status === "no-key" ? "Not running: no API key saved yet."
    : st.busy ? "Asking the AI now…"
    : st.status === "offline" ? "Waiting: the station has no recent readings."
    : st.status === "limited" ? `Paused: ${st.limited}.`
    : st.status === "pending" ? "Ready. The first insight is made when a home page is opened."
    : st.error && !st.stale ? `Last try failed: ${st.error}`
    : `Working. Last insight ${new Date(st.ts * 1000).toLocaleTimeString([], { hour: "numeric", minute: "2-digit" })} from ${st.model || st.provider}${st.stale ? ` (latest refresh failed: ${st.error})` : ""}.`;
  const canAsk = !["off", "no-key"].includes(st.status) && !st.busy;
  row.insertAdjacentHTML("beforeend", `<div id="ai-status" class="small" style="margin-top:4px">${esc(msg)}
    ${canAsk ? ` <button type="button" class="link" id="ai-now">Make a new insight now</button>` : ""}</div>`);
  $("#ai-now")?.addEventListener("click", async (e) => {
    e.target.disabled = true;
    try { await post("/api/insight/refresh", { station: "home" }); toast("Asking the AI for a new insight…"); }
    catch (err) { toast(err.message, true); }
    showInsightStatus();
  });
  // Still working (e.g. just after saving a key): check again shortly, so the line shows the real result.
  if (st.busy) { clearTimeout(aiPoll); aiPoll = setTimeout(showInsightStatus, 5000); }
}

function wire() {
  for (const f of fields) {
    const el = $(`#f-${f.key}`);
    if (!el) continue;
    if (f.type === "bool") el.addEventListener("change", () => setDraft(f, el.checked));
    else if (f.type === "int" || f.type === "float") {
      el.addEventListener("input", () => {
        let n = Number(el.value);
        if (f.unit && Number.isFinite(n)) n = +stored(f, n).toFixed(2);
        // Empty or invalid: flag it and keep the last good value (don't silently reset).
        const ok = el.value.trim() !== "" && Number.isFinite(n) && n >= f.min - 0.05 && n <= f.max + 0.05 && (f.type === "float" || Number.isInteger(n));
        if (ok) n = Math.min(f.max, Math.max(f.min, n));
        el.classList.toggle("bad", !ok);
        if (ok) setDraft(f, n); else delete draft[f.key];
        badInputs[f.key] = !ok;
        updateBar();
      });
    } else if (f.type === "choice") el.addEventListener("change", () => setDraft(f, el.value));
    else if (f.type === "text") el.addEventListener("input", () => setDraft(f, el.value.trim() || "Home"));
    else if (f.type === "model") el.addEventListener("change", () => setDraft(f, el.value));
    else if (f.type === "secret") {
      el.addEventListener("input", () => {
        const v = el.value.trim();
        el.classList.remove("bad");
        badInputs[f.key] = false;
        if (!v) delete draft[f.key];
        else if (v.length < 20 || /\s/.test(v)) { el.classList.add("bad"); badInputs[f.key] = true; delete draft[f.key]; }
        else draft[f.key] = v;
        updateBar();
      });
    }
    else if (f.type === "ident") {
      el.addEventListener("input", () => {
        const v = el.value.trim().toUpperCase();
        const ok = /^[A-Z0-9]{4}$/.test(v);
        el.classList.toggle("bad", !ok);
        if (ok) setDraft(f, v); else delete draft[f.key];
        badInputs[f.key] = !ok;
        updateBar();
      });
    }
    else if (f.type === "airports") {
      el.addEventListener("click", (e) => {
        const a = e.target.dataset.del;
        if (a) { setDraft(f, current(f).filter((x) => x !== a)); render(); }
      });
      const add = el.querySelector("[data-add]");
      const commit = (refocus) => {
        const code = add.value.trim().toUpperCase();
        if (!code) return true;
        if (!/^[A-Z0-9]{3,4}$/.test(code)) { add.classList.add("bad"); return false; }
        if (!current(f).includes(code)) setDraft(f, [...current(f), code]);
        render();
        if (refocus) $(`#f-${f.key} [data-add]`).focus();
        return true;
      };
      pendingAdds.push(() => commit(false));
      add.addEventListener("input", () => add.classList.remove("bad"));
      add.addEventListener("keydown", (e) => { if (e.key === "Enter" || e.key === ",") { e.preventDefault(); commit(true); } });
      add.addEventListener("blur", () => commit(false));
    } else if (f.type === "stations") {
      const q = el.querySelector("[data-sq]"), msg = el.querySelector("[data-smsg]"), addBtn = el.querySelector("[data-sadd]");
      el.addEventListener("click", (e) => {
        if (e.target.dataset.rm !== undefined) { const v = [...current(f)]; v.splice(+e.target.dataset.rm, 1); setDraft(f, v); render(); }
      });
      // Rename a station: the name is yours to choose (blank becomes "Station <number>").
      el.querySelectorAll("[data-name]").forEach((inp) => inp.addEventListener("input", () => {
        const v = current(f).map((p) => ({ ...p }));
        v[+inp.dataset.name].name = inp.value.trim() || `Station ${v[+inp.dataset.name].id}`;
        setDraft(f, v);
      }));
      const add = async () => {
        const text = q.value.trim();
        if (!text) return;
        if (current(f).length >= 8) { msg.textContent = "8 stations max"; return; }
        addBtn.disabled = true;
        msg.textContent = "Looking it up…";
        try {
          const r = await fetch(`/api/tempest-station?q=${encodeURIComponent(text)}`, { cache: "no-store" });
          const body = await r.json().catch(() => ({}));
          if (!r.ok) throw new Error(body.detail || `HTTP ${r.status}`);
          if (current(f).some((x) => x.id === body.id)) { msg.textContent = `${body.name} is already in the list`; return; }
          setDraft(f, [...current(f), body]);
          render();
          $(`#f-${f.key} [data-smsg]`).textContent = `Added ${body.name}. Save to keep it.`;
        } catch (e) {
          msg.textContent = e.message;
          q.classList.add("bad");
        } finally {
          addBtn.disabled = false;
        }
      };
      addBtn.addEventListener("click", add);
      q.addEventListener("input", () => { q.classList.remove("bad"); msg.textContent = ""; });
      q.addEventListener("keydown", (e) => { if (e.key === "Enter") { e.preventDefault(); add(); } });
    } else if (f.type === "cities") {
      el.addEventListener("click", (e) => {
        if (e.target.dataset.rm !== undefined) { const v = [...current(f)]; v.splice(+e.target.dataset.rm, 1); setDraft(f, v); render(); }
        const pick = e.target.closest("[data-pick]");
        if (pick) {
          const c = JSON.parse(pick.dataset.pick);
          if (current(f).some((x) => x.name.toLowerCase() === c.name.toLowerCase())) { toast(`${c.name} is already in the list`, true); return; }
          if (current(f).length >= 12) { toast("12 places max", true); return; }
          setDraft(f, [...current(f), c]); render();
        }
      });
      const q = el.querySelector("[data-q]"), res = el.querySelector("[data-results]");
      let t, seq = 0;
      q.addEventListener("input", () => {
        clearTimeout(t);
        const mine = ++seq;
        if (q.value.trim().length < 2) { res.innerHTML = ""; return; }
        t = setTimeout(async () => {
          try {
            const list = await api(`/api/geocode?q=${encodeURIComponent(q.value.trim())}`);
            if (mine !== seq) return; // a newer search is on its way
            res.innerHTML = list.map((c) => `<button type="button" class="result" data-pick='${esc(JSON.stringify({ name: c.name, lat: c.lat, lon: c.lon }))}'><b>${esc(c.name)}</b> <span class="faint">${esc(c.detail)} · ${c.lat}, ${c.lon}</span></button>`).join("") || `<div class="faint small">No matches.</div>`;
          } catch { res.innerHTML = `<div class="faint small">City search is unavailable right now.</div>`; }
        }, 300);
      });
    }
  }
  $$("[data-reset]").forEach((b) => b.addEventListener("click", () => {
    const f = fields.find((x) => x.key === b.dataset.reset);
    draft[f.key] = null;
    if (presetKeys().includes(f.key)) markCustom();
    updateBar();
    render();
  }));
}

async function save() {
  if (!pendingAdds.every((fn) => fn())) { toast("Fix the highlighted airport code first", true); return; }
  if (Object.values(badInputs).some(Boolean)) { toast("Fix the highlighted number first", true); return; }
  const btn = $("#save");
  btn.disabled = true;
  try {
    const r = await fetch("/api/settings", { method: "PUT", headers: JSON_HEADERS, body: JSON.stringify(draft) });
    const body = await r.json().catch(() => ({}));
    if (!r.ok) {
      const d = body.detail;
      throw new Error(Array.isArray(d) ? d.map((x) => x.msg || JSON.stringify(x)).join("; ") : d || `HTTP ${r.status}`);
    }
    fields = body.fields;
    if (body.changed.some((k) => k.endsWith("_api_key"))) loadModels(true);
    draft = {};
    badInputs = {};
    render();
    updateBar();
    loadInfo().catch(() => {});
    toast(body.restart_needed ? "Saved. Some changes take effect after the container restarts." : "Saved and applied.");
  } catch (e) {
    toast(e.message, true);
  } finally {
    btn.disabled = false;
  }
}

function toast(msg, bad = false) {
  const el = document.createElement("div");
  el.className = `toast${bad ? " bad" : ""}`;
  el.textContent = msg;
  document.body.appendChild(el);
  setTimeout(() => el.remove(), 5000);
}

function renderInfo(s) {
  const i = s.info;
  $("#brand-name").textContent = i.station?.name || "Weather";
  $("#info").innerHTML = `
    <div class="kv">
      <div><span>Tempest token</span><b>${i.token_set ? "Set ✓" : "Not set (demo mode)"}</b></div>
      <div><span>Station</span><b>${esc(i.station?.name || "--")}${i.station?.station_id ? ` · #${i.station.station_id}` : ""}</b></div>
      <div><span>Time zone</span><b>${esc(i.timezone)}</b></div>
      <div><span>History file</span><b style="font-size:13px">${esc(i.db_path)}</b></div>
      <div><span>Saved settings</span><b style="font-size:13px">${esc(i.settings_file)}</b></div>
    </div>`;
}

// ---------- software updates ----------
const shortSha = (sha) => (sha ? sha.slice(0, 7) : "");
const when = (iso) => { const d = new Date(iso); return isNaN(d) ? "" : d.toLocaleString([], { dateStyle: "medium", timeStyle: "short" }); };

async function renderUpdates(extra = "") {
  const el = $("#updates");
  let v;
  try { v = await api("/api/update"); } catch { el.innerHTML = `<div class="faint">Version info unavailable.</div>`; return; }
  const ver = v.sha ? `<b>${esc(shortSha(v.sha))}</b> · ${esc(v.message || "")} <span class="faint">(${esc(when(v.date))})</span>` : "<b>Built-in copy</b> <span class=\"faint\">(not yet updated from GitHub)</span>";
  const canApply = v.managed && v.in_docker;
  el.innerHTML = `<div class="small muted">Running</div><div>${ver}</div>
    <div class="upd-actions"><button type="button" class="btn" id="upd-check">Check for updates</button>
    ${canApply ? `<button type="button" class="btn" id="upd-restart">Restart now</button>` : ""}</div>
    <div id="upd-result">${extra}</div>
    ${canApply ? "" : `<div class="small faint">This copy isn't running in the self-updating container, so update it on the server with <code>./update.sh</code>.</div>`}`;
  $("#upd-check").addEventListener("click", checkUpdates);
  $("#upd-restart")?.addEventListener("click", () => applyUpdate(null, "Restarting"));
}

async function checkUpdates() {
  const out = $("#upd-result");
  out.innerHTML = `<div class="faint small">Asking GitHub…</div>`;
  try {
    const r = await fetch("/api/update/check", { method: "POST", headers: JSON_HEADERS, body: "{}" });
    const body = await r.json().catch(() => ({}));
    if (!r.ok) throw new Error(body.detail || `HTTP ${r.status}`);
    if (!body.update_available) { out.innerHTML = `<div class="small good-text">You're up to date.</div>`; return; }
    const canApply = body.running.managed && body.running.in_docker;
    out.innerHTML = `<div class="upd-new"><b>New version ${esc(shortSha(body.latest.sha))}</b> <span class="faint">(${esc(when(body.latest.date))})</span>
      <ul class="small">${(body.changes.length ? body.changes : [body.latest.message]).map((m) => `<li>${esc(m)}</li>`).join("")}</ul>
      ${canApply ? `<button type="button" class="btn primary" id="upd-apply">Install update and restart</button>
      <span class="small faint">Takes about a minute. The page reloads by itself.</span>` : ""}</div>`;
    $("#upd-apply")?.addEventListener("click", () => applyUpdate(body.latest.sha, "Installing the update"));
  } catch (e) {
    out.innerHTML = `<div class="small warn-text">${esc(e.message)}</div>`;
  }
}

async function applyUpdate(sha, label) {
  const out = $("#upd-result");
  try {
    await post("/api/update/apply", sha ? { sha } : {});
  } catch (e) {
    out.innerHTML = `<div class="small warn-text">${esc(e.message)}</div>`;
    return;
  }
  const started = Date.now();
  out.innerHTML = `<div class="small">${esc(label)}… <span id="upd-wait"></span></div>`;
  const ok = async () => { try { return (await fetch("/healthz", { cache: "no-store" })).ok; } catch { return false; } };
  const sleep = (ms) => new Promise((res) => setTimeout(res, ms));
  let wentDown = false;
  for (;;) {
    await sleep(2000);
    const secs = Math.round((Date.now() - started) / 1000);
    $("#upd-wait").textContent = `${secs} s`;
    const up = await ok();
    if (!up) wentDown = true;
    if (up && (wentDown || secs > 40)) break; // back up (or never noticed it go down)
    if (secs > 300) { out.innerHTML = `<div class="small warn-text">It's taking longer than expected. Check the container on the Unraid Docker page.</div>`; return; }
  }
  location.reload();
}

async function loadInfo() { renderInfo(await api("/api/settings")); }

async function boot() {
  const s = await api("/api/settings");
  fields = s.fields;
  renderInfo(s);
  initTheme(s.info.station);
  initStationNav([]); // keeps the chosen station on the nav links
  render();
  loadModels();
  renderUpdates();
  // Links like /settings#f-ai_provider jump to that setting once the form exists.
  if (location.hash.startsWith("#f-")) document.getElementById(location.hash.slice(1))?.scrollIntoView({ block: "center" });
  $("#save").addEventListener("click", save);
  $("#discard").addEventListener("click", () => { draft = {}; render(); updateBar(); });
  window.addEventListener("beforeunload", (e) => { if (Object.keys(draft).length) e.preventDefault(); });
}

boot().catch((e) => { $("#form").innerHTML = `<div class="card">Couldn't load settings: ${esc(e.message)}</div>`; });
