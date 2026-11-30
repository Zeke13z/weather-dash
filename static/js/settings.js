// Settings page: renders every editable setting from /api/settings, grouped,
// and saves only what changed. Validation happens on the server too.
import { $, $$, api, esc, initTheme } from "./common.js";

let fields = [];
let draft = {}; // key -> new value (null = reset to default)

const same = (a, b) => JSON.stringify(a) === JSON.stringify(b);

function current(f) { return f.key in draft ? (draft[f.key] === null ? f.default : draft[f.key]) : f.value; }

function setDraft(f, value) {
  if (same(value, f.value)) delete draft[f.key];
  else draft[f.key] = value;
  updateBar();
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
    return `<input class="in" type="number" id="${id}" value="${esc(v)}" min="${f.min}" max="${f.max}" step="${f.step || 1}">`;
  }
  if (f.type === "text") return `<input class="in" type="text" id="${id}" value="${esc(v)}" maxlength="60">`;
  if (f.type === "airports") {
    return `<div class="chips" id="${id}">${v.map((a) => `<span class="chip on">${esc(a)}<button type="button" data-del="${esc(a)}" aria-label="Remove ${esc(a)}">×</button></span>`).join("")}
      <input class="in short" placeholder="Add (e.g. KADS)" maxlength="4" data-add></div>`;
  }
  if (f.type === "cities") {
    return `<div id="${id}" class="cities-edit">
      ${v.map((c, i) => `<div class="city-row"><b>${esc(c.name)}</b><span class="faint">${c.lat.toFixed(3)}, ${c.lon.toFixed(3)}</span><button type="button" class="btn small" data-rm="${i}">Remove</button></div>`).join("") || `<div class="faint small">No places yet.</div>`}
      <div class="city-search"><input class="in" placeholder="Search a city to add…" data-q><div class="results" data-results></div></div></div>`;
  }
  return "";
}

function render() {
  const groups = [...new Set(fields.map((f) => f.group))];
  $("#form").innerHTML = groups.map((g) => `
    <section><div class="section-head"><h2>${esc(g)}</h2></div>
      <div class="card setting-list">
        ${fields.filter((f) => f.group === g).map((f) => `
          <div class="setting" data-key="${f.key}">
            <div class="s-label"><label for="f-${f.key}">${esc(f.label)}</label>
              ${f.live ? "" : `<span class="tag">restart</span>`}${(f.key in draft ? draft[f.key] !== null : f.overridden) ? `<button type="button" class="link" data-reset="${f.key}">Reset to default</button>` : ""}
              <div class="faint small">${esc(f.help || "")}</div></div>
            <div class="s-input">${input(f)}</div>
          </div>`).join("")}
      </div></section>`).join("");
  wire();
}

function wire() {
  for (const f of fields) {
    const el = $(`#f-${f.key}`);
    if (!el) continue;
    if (f.type === "bool") el.addEventListener("change", () => setDraft(f, el.checked));
    else if (f.type === "int" || f.type === "float") el.addEventListener("change", () => setDraft(f, f.type === "int" ? parseInt(el.value, 10) : parseFloat(el.value)));
    else if (f.type === "text") el.addEventListener("input", () => setDraft(f, el.value));
    else if (f.type === "airports") {
      el.addEventListener("click", (e) => {
        const a = e.target.dataset.del;
        if (a) { setDraft(f, current(f).filter((x) => x !== a)); render(); }
      });
      const add = el.querySelector("[data-add]");
      add.addEventListener("keydown", (e) => {
        if (e.key !== "Enter") return;
        e.preventDefault();
        const code = add.value.trim().toUpperCase();
        if (!/^[A-Z0-9]{3,4}$/.test(code)) { add.classList.add("bad"); return; }
        if (!current(f).includes(code)) setDraft(f, [...current(f), code]);
        render();
        $(`#f-${f.key} [data-add]`).focus();
      });
    } else if (f.type === "cities") {
      el.addEventListener("click", (e) => {
        if (e.target.dataset.rm !== undefined) { const v = [...current(f)]; v.splice(+e.target.dataset.rm, 1); setDraft(f, v); render(); }
        const pick = e.target.closest("[data-pick]");
        if (pick) { const c = JSON.parse(pick.dataset.pick); setDraft(f, [...current(f), c]); render(); }
      });
      const q = el.querySelector("[data-q]"), res = el.querySelector("[data-results]");
      let t;
      q.addEventListener("input", () => {
        clearTimeout(t);
        if (q.value.trim().length < 2) { res.innerHTML = ""; return; }
        t = setTimeout(async () => {
          try {
            const list = await api(`/api/geocode?q=${encodeURIComponent(q.value.trim())}`);
            res.innerHTML = list.map((c) => `<button type="button" class="result" data-pick='${esc(JSON.stringify({ name: c.name, lat: c.lat, lon: c.lon }))}'><b>${esc(c.name)}</b> <span class="faint">${esc(c.detail)} · ${c.lat}, ${c.lon}</span></button>`).join("") || `<div class="faint small">No matches.</div>`;
          } catch { res.innerHTML = `<div class="faint small">City search is unavailable right now.</div>`; }
        }, 300);
      });
    }
  }
  $$("[data-reset]").forEach((b) => b.addEventListener("click", () => {
    const f = fields.find((x) => x.key === b.dataset.reset);
    draft[f.key] = null;
    updateBar();
    render();
  }));
}

async function save() {
  const btn = $("#save");
  btn.disabled = true;
  try {
    const headers = { "Content-Type": "application/json" };
    if (!$("#pw").hidden) headers["X-Settings-Password"] = $("#pw").value;
    const r = await fetch("/api/settings", { method: "PUT", headers, body: JSON.stringify(draft) });
    const body = await r.json().catch(() => ({}));
    if (!r.ok) throw new Error(body.detail || `HTTP ${r.status}`);
    fields = body.fields;
    draft = {};
    render();
    updateBar();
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

async function boot() {
  const s = await api("/api/settings");
  fields = s.fields;
  const i = s.info;
  $("#brand-name").textContent = i.station?.name || "Weather";
  initTheme(i.station);
  $("#pw").hidden = !s.password_required;
  $("#info").innerHTML = `
    <div class="kv">
      <div><span>Tempest token</span><b>${i.token_set ? "Set ✓" : "Not set (demo mode)"}</b></div>
      <div><span>Station</span><b>${esc(i.station?.name || "--")}${i.station?.station_id ? ` · #${i.station.station_id}` : ""}</b></div>
      <div><span>Time zone</span><b>${esc(i.timezone)}</b></div>
      <div><span>History file</span><b style="font-size:13px">${esc(i.db_path)}</b></div>
    </div>`;
  render();
  $("#save").addEventListener("click", save);
  $("#discard").addEventListener("click", () => { draft = {}; render(); updateBar(); });
  window.addEventListener("beforeunload", (e) => { if (Object.keys(draft).length) { e.preventDefault(); } });
}

boot().catch((e) => { $("#form").innerHTML = `<div class="card">Couldn't load settings: ${esc(e.message)}</div>`; });
