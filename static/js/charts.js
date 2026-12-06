// Small dependency-free SVG charts with a hover crosshair + tooltip.
import { esc } from "./common.js";

const NS = "http://www.w3.org/2000/svg";

function niceTicks(min, max, count = 5) {
  if (!Number.isFinite(min) || !Number.isFinite(max)) return [];
  if (min === max) { min -= 1; max += 1; }
  const span = max - min;
  const step0 = span / count;
  const mag = Math.pow(10, Math.floor(Math.log10(step0)));
  const norm = step0 / mag;
  const step = (norm >= 5 ? 10 : norm >= 2 ? 5 : norm >= 1 ? 2 : 1) * mag;
  const ticks = [];
  for (let v = Math.ceil(min / step) * step; v <= max + step * 1e-9; v += step) ticks.push(+v.toFixed(10));
  return ticks;
}

function timeTicks(t0, t1) {
  const span = t1 - t0;
  const steps = [3600, 3 * 3600, 6 * 3600, 12 * 3600, 86400, 2 * 86400, 7 * 86400, 14 * 86400, 30 * 86400, 91 * 86400];
  const step = steps.find((s) => span / s <= 7) || steps[steps.length - 1];
  const out = [];
  const tzOff = new Date().getTimezoneOffset() * 60;
  let t = Math.ceil((t0 - tzOff) / step) * step + tzOff;
  if (step >= 86400) { const d = new Date(t0 * 1000); d.setHours(0, 0, 0, 0); t = d.getTime() / 1000 + 86400; }
  for (; t <= t1; t += step) out.push(t);
  return { ticks: out, step };
}

function fmtTick(t, step) {
  const d = new Date(t * 1000);
  if (step >= 30 * 86400) return d.toLocaleDateString([], { month: "short" });
  if (step >= 86400) return d.toLocaleDateString([], { month: "short", day: "numeric" });
  return d.toLocaleTimeString([], { hour: "numeric" });
}

function el(tag, attrs = {}, parent) {
  const e = document.createElementNS(NS, tag);
  for (const [k, v] of Object.entries(attrs)) e.setAttribute(k, v);
  if (parent) parent.appendChild(e);
  return e;
}

/**
 * opts: { series: [{name, color, values: [[t, v], ...], type: "line"|"bar"|"area"}],
 *         height, yFormat(v), unit, yMin, yMax, zeroBased }
 */
export function timeChart(container, opts) {
  container.innerHTML = "";
  container.classList.add("chart");
  const series = opts.series.filter((s) => s.values.some((p) => Number.isFinite(p[1])));
  if (opts.legend !== false && series.length > 1) {
    const lg = document.createElement("div");
    lg.className = "legend";
    lg.innerHTML = series.map((s) => `<span><i style="background:${s.color}"></i>${esc(s.name)}</span>`).join("");
    container.appendChild(lg);
  }
  const width = Math.max(280, container.clientWidth || 600);
  const height = opts.height || 220;
  const m = { l: 44, r: 44, t: 10, b: 24 };
  const svg = el("svg", { viewBox: `0 0 ${width} ${height}`, height, role: "img", "aria-label": opts.title || "chart" }, container);
  if (!series.length) {
    el("text", { x: width / 2, y: height / 2, "text-anchor": "middle", class: "label" }, svg).textContent = "No data yet";
    return;
  }
  const all = series.flatMap((s) => s.values.filter((p) => Number.isFinite(p[1])));
  const t0 = Math.min(...all.map((p) => p[0])), t1 = Math.max(...all.map((p) => p[0]));
  let yMin = opts.yMin ?? Math.min(...all.map((p) => p[1]));
  let yMax = opts.yMax ?? Math.max(...all.map((p) => p[1]));
  if (opts.zeroBased) yMin = Math.min(0, yMin);
  const pad = (yMax - yMin) * 0.08 || 1;
  if (opts.yMin === undefined && !opts.zeroBased) yMin -= pad;
  yMax += pad;
  const yt = niceTicks(yMin, yMax, 4);
  yMin = Math.min(yMin, yt[0]); yMax = Math.max(yMax, yt[yt.length - 1]);
  const X = (t) => m.l + ((t - t0) / (t1 - t0 || 1)) * (width - m.l - m.r);
  const Y = (v) => m.t + (1 - (v - yMin) / (yMax - yMin || 1)) * (height - m.t - m.b);
  const yf = opts.yFormat || ((v) => v.toFixed(0));

  const g = el("g", { class: "grid" }, svg);
  const ax = el("g", { class: "axis" }, svg);
  for (const v of yt) {
    el("line", { x1: m.l, x2: width - m.r, y1: Y(v), y2: Y(v) }, g);
    el("text", { x: m.l - 8, y: Y(v) + 4, "text-anchor": "end" }, ax).textContent = yf(v);
  }
  const { ticks, step } = timeTicks(t0, t1);
  for (const t of ticks) el("text", { x: X(t), y: height - 6, "text-anchor": "middle" }, ax).textContent = fmtTick(t, step);
  el("line", { x1: m.l, x2: width - m.r, y1: height - m.b, y2: height - m.b, class: "baseline" }, svg);

  const barW = Math.max(1.5, ((width - m.l - m.r) / Math.max(1, series[0].values.length)) - 1.5);
  for (const s of series) {
    const pts = s.values.filter((p) => Number.isFinite(p[1]));
    if (s.type === "bar") {
      for (const [t, v] of pts) {
        if (v <= 0) continue;
        const h = Math.max(1, Y(yMin) - Y(v));
        el("rect", { x: X(t) - barW / 2, y: Y(v), width: barW, height: h, rx: Math.min(2, barW / 2), fill: s.color }, svg);
      }
      continue;
    }
    // Break the line on gaps longer than 3 buckets.
    const gap = opts.gap || Infinity;
    let d = "";
    pts.forEach(([t, v], i) => { d += (i === 0 || t - pts[i - 1][0] > gap ? "M" : "L") + X(t).toFixed(1) + " " + Y(v).toFixed(1); });
    if (s.type === "area") {
      const area = d + `L${X(pts[pts.length - 1][0]).toFixed(1)} ${Y(yMin)}L${X(pts[0][0]).toFixed(1)} ${Y(yMin)}Z`;
      el("path", { d: area, fill: s.color, "fill-opacity": 0.14, stroke: "none" }, svg);
    }
    el("path", { d, fill: "none", stroke: s.color, "stroke-width": s.width || 2, "stroke-linejoin": "round", "stroke-linecap": "round", "stroke-dasharray": s.dash || "" }, svg);
    if (opts.directLabels !== false && series.length > 1) {
      const last = pts[pts.length - 1];
      el("text", { x: X(last[0]) + 6, y: Y(last[1]) + 4, class: "label" }, svg).textContent = yf(last[1]);
    }
  }

  // hover layer
  const tip = document.createElement("div");
  tip.className = "tooltip";
  container.appendChild(tip);
  const cross = el("line", { y1: m.t, y2: height - m.b, stroke: "currentColor", "stroke-opacity": 0, "stroke-width": 1, class: "baseline" }, svg);
  const dots = series.map((s) => el("circle", { r: 4.5, fill: s.color, stroke: "var(--surface-1)", "stroke-width": 2, opacity: 0 }, svg));
  const hit = el("rect", { x: m.l, y: 0, width: width - m.l - m.r, height, fill: "transparent" }, svg);
  const tf = opts.tFormat || ((t) => new Date(t * 1000).toLocaleString([], { weekday: "short", hour: "numeric", minute: "2-digit" }));
  const move = (ev) => {
    const rect = svg.getBoundingClientRect();
    const x = ((ev.clientX - rect.left) / rect.width) * width;
    const t = t0 + ((x - m.l) / (width - m.l - m.r)) * (t1 - t0);
    let rows = "";
    let cx = null;
    series.forEach((s, i) => {
      let best = null, bd = Infinity;
      for (const p of s.values) { const dd = Math.abs(p[0] - t); if (dd < bd && Number.isFinite(p[1])) { bd = dd; best = p; } }
      if (!best) return;
      cx = X(best[0]);
      if (s.type !== "bar") { dots[i].setAttribute("cx", X(best[0])); dots[i].setAttribute("cy", Y(best[1])); dots[i].setAttribute("opacity", 1); }
      rows += `<div class="tt-row"><span><i style="background:${s.color}"></i>${esc(s.name)}</span><b>${esc(yf(best[1]))}${opts.unit ? " " + esc(opts.unit) : ""}</b></div>`;
      if (i === 0) tip.dataset.t = best[0];
    });
    if (cx === null) return;
    cross.setAttribute("x1", cx); cross.setAttribute("x2", cx); cross.setAttribute("stroke-opacity", 0.6);
    tip.innerHTML = `<div class="tt-time">${esc(tf(+tip.dataset.t))}</div>${rows}`;
    tip.style.opacity = 1;
    const px = (cx / width) * rect.width;
    tip.style.left = `${Math.min(rect.width - tip.offsetWidth - 4, Math.max(0, px + 12))}px`;
    tip.style.top = `${opts.legend !== false && series.length > 1 ? 30 : 6}px`;
  };
  const leave = () => { tip.style.opacity = 0; cross.setAttribute("stroke-opacity", 0); dots.forEach((d) => d.setAttribute("opacity", 0)); };
  hit.addEventListener("pointermove", move);
  hit.addEventListener("pointerleave", leave);
}

/** Wind rose: sectors[16][bins] as % of time. */
export function windRose(container, data, colors) {
  container.innerHTML = "";
  const size = 340, c = size / 2, R = c - 34;
  const svg = el("svg", { viewBox: `0 0 ${size} ${size + 40}`, role: "img", "aria-label": "Wind rose" }, container);
  const totals = data.sectors.map((row) => row.reduce((a, b) => a + b, 0));
  const maxT = Math.max(5, ...totals);
  const ringStep = maxT > 30 ? 10 : maxT > 12 ? 5 : 2;
  const ringMax = Math.ceil(maxT / ringStep) * ringStep;
  const r = (pct) => (pct / ringMax) * R;
  for (let p = ringStep; p <= ringMax; p += ringStep) {
    el("circle", { cx: c, cy: c, r: r(p), fill: "none", stroke: "var(--grid)" }, svg);
    el("text", { x: c + 3, y: c - r(p) - 2, "font-size": 10, fill: "var(--text-tertiary)" }, svg).textContent = `${p}%`;
  }
  ["N", "E", "S", "W"].forEach((lbl, i) => {
    const a = (i * 90 - 90) * Math.PI / 180;
    el("text", { x: c + Math.cos(a) * (R + 16), y: c + Math.sin(a) * (R + 16) + 4, "text-anchor": "middle", "font-size": 12, "font-weight": 700, fill: "var(--text-secondary)" }, svg).textContent = lbl;
  });
  const tip = document.createElement("div");
  tip.className = "tooltip";
  container.style.position = "relative";
  container.appendChild(tip);
  const names = ["N","NNE","NE","ENE","E","ESE","SE","SSE","S","SSW","SW","WSW","W","WNW","NW","NNW"];
  data.sectors.forEach((row, si) => {
    const a0 = (si * 22.5 - 11.25 + 1.2 - 90) * Math.PI / 180;
    const a1 = (si * 22.5 + 11.25 - 1.2 - 90) * Math.PI / 180;
    let acc = 0;
    const grp = el("g", {}, svg);
    row.forEach((pct, bi) => {
      if (pct <= 0) return;
      const ri = r(acc), ro = r(acc + pct);
      acc += pct;
      const d = `M${c + Math.cos(a0) * ri} ${c + Math.sin(a0) * ri}L${c + Math.cos(a0) * ro} ${c + Math.sin(a0) * ro}` +
        `A${ro} ${ro} 0 0 1 ${c + Math.cos(a1) * ro} ${c + Math.sin(a1) * ro}L${c + Math.cos(a1) * ri} ${c + Math.sin(a1) * ri}` +
        `A${ri} ${ri} 0 0 0 ${c + Math.cos(a0) * ri} ${c + Math.sin(a0) * ri}Z`;
      el("path", { d, fill: colors[bi], stroke: "var(--surface-1)", "stroke-width": 1 }, grp);
    });
    grp.addEventListener("pointermove", (ev) => {
      const rect = container.getBoundingClientRect();
      tip.innerHTML = `<div class="tt-time">From ${names[si]}</div>` + row.map((p, bi) => p > 0 ? `<div class="tt-row"><span><i style="background:${colors[bi]}"></i>${data.bins[bi]} ${data.unit || "kt"}</span><b>${p.toFixed(1)}%</b></div>` : "").join("") +
        `<div class="tt-row"><span>Total</span><b>${totals[si].toFixed(1)}%</b></div>`;
      tip.style.opacity = 1;
      tip.style.left = `${Math.min(rect.width - 150, ev.clientX - rect.left + 12)}px`;
      tip.style.top = `${ev.clientY - rect.top + 12}px`;
    });
    grp.addEventListener("pointerleave", () => { tip.style.opacity = 0; });
  });
  el("text", { x: c, y: c + 4, "text-anchor": "middle", "font-size": 11, fill: "var(--text-tertiary)" }, svg).textContent = `calm ${data.calm_pct.toFixed(0)}%`;
  // legend
  const lg = el("g", {}, svg);
  const w = size / data.bins.length;
  data.bins.forEach((b, i) => {
    el("rect", { x: i * w + 6, y: size + 8, width: 12, height: 12, rx: 3, fill: colors[i] }, lg);
    el("text", { x: i * w + 22, y: size + 18, "font-size": 11, fill: "var(--text-secondary)" }, lg).textContent = b;
  });
}

/** Skew-T log-P diagram from model levels [{p, t_c, td_c, wspd_kt, wdir}]. */
export function skewT(container, levels, surface) {
  container.innerHTML = "";
  const W = 520, H = 520, m = { l: 40, r: 56, t: 10, b: 26 };
  const pTop = 200, pBot = 1050;
  const svg = el("svg", { viewBox: `0 0 ${W} ${H}`, role: "img", "aria-label": "Skew-T log-P diagram" }, container);
  const plotW = W - m.l - m.r, plotH = H - m.t - m.b;
  const Y = (p) => m.t + (Math.log(p / pTop) / Math.log(pBot / pTop)) * plotH;
  const skew = 0.95; // px of x per px of height, 45°-ish
  const tMin = -40, tMax = 50;
  const X = (t, p) => m.l + ((t - tMin) / (tMax - tMin)) * plotW + (plotH - (Y(p) - m.t)) * skew;
  const defsClip = el("clipPath", { id: "skc" }, el("defs", {}, svg));
  el("rect", { x: m.l, y: m.t, width: plotW, height: plotH }, defsClip);
  const body = el("g", { "clip-path": "url(#skc)" }, svg);
  // isobars
  for (const p of [1000, 925, 850, 700, 500, 400, 300, 250, 200]) {
    el("line", { x1: m.l, x2: m.l + plotW, y1: Y(p), y2: Y(p), stroke: "var(--grid)" }, svg);
    el("text", { x: m.l - 6, y: Y(p) + 4, "text-anchor": "end", "font-size": 10, fill: "var(--text-tertiary)" }, svg).textContent = p;
  }
  // isotherms
  for (let t = -100; t <= 50; t += 10) {
    el("line", { x1: X(t, pBot), y1: Y(pBot), x2: X(t, pTop), y2: Y(pTop), stroke: t === 0 ? "var(--series-1)" : "var(--grid)", "stroke-opacity": t === 0 ? 0.5 : 1, "stroke-dasharray": t === 0 ? "4 3" : "" }, body);
  }
  // dry adiabats (theta)
  for (let th = 250; th <= 450; th += 10) {
    let d = "";
    for (let p = pBot; p >= pTop; p -= 10) {
      const t = th * Math.pow(p / 1000, 0.2857) - 273.15;
      d += (p === pBot ? "M" : "L") + X(t, p).toFixed(1) + " " + Y(p).toFixed(1);
    }
    el("path", { d, fill: "none", stroke: "var(--series-2)", "stroke-opacity": 0.18 }, body);
  }
  // moist adiabats (pseudo, integrated)
  const es = (t) => 6.112 * Math.exp((17.67 * t) / (t + 243.5));
  const moistLapse = (t, p) => {
    const Rd = 287.04, Cp = 1005.7, L = 2.501e6, eps = 0.622;
    const T = t + 273.15, rs = (eps * es(t)) / (p - es(t));
    return ((Rd * T + L * rs) / (Cp + (L * L * rs * eps) / (Rd * T * T))) / p; // K per hPa
  };
  for (let t0 = -10; t0 <= 36; t0 += 6) {
    let t = t0, d = "";
    for (let p = 1000; p >= pTop; p -= 5) {
      d += (p === 1000 ? "M" : "L") + X(t, p).toFixed(1) + " " + Y(p).toFixed(1);
      t -= moistLapse(t, p) * 5;
    }
    el("path", { d, fill: "none", stroke: "var(--series-3)", "stroke-opacity": 0.22, "stroke-dasharray": "3 3" }, body);
  }
  const valid = levels.filter((l) => Number.isFinite(l.t_c) && l.p <= (surface?.p || 1100)).sort((a, b) => b.p - a.p);
  const path = (key) => valid.filter((l) => Number.isFinite(l[key])).map((l, i) => (i ? "L" : "M") + X(l[key], l.p).toFixed(1) + " " + Y(l.p).toFixed(1)).join("");
  el("path", { d: path("td_c"), fill: "none", stroke: "var(--series-1)", "stroke-width": 2.5, "stroke-linejoin": "round" }, body);
  el("path", { d: path("t_c"), fill: "none", stroke: "var(--series-2)", "stroke-width": 2.5, "stroke-linejoin": "round" }, body);
  if (valid.length) {
    const top = valid[valid.length - 1];
    el("text", { x: X(valid[0].t_c, valid[0].p) + 6, y: Y(valid[0].p) - 6, class: "label", fill: "var(--series-2)" }, svg).textContent = "Temp";
    el("text", { x: X(valid[0].td_c, valid[0].p) - 52, y: Y(valid[0].p) - 6, class: "label", fill: "var(--series-1)" }, svg).textContent = "Dew pt";
    void top;
  }
  // wind barbs on the right
  const bx = W - m.r + 26;
  for (const l of valid) {
    if (!Number.isFinite(l.wspd_kt) || !Number.isFinite(l.wdir)) continue;
    barb(svg, bx, Y(l.p), l.wdir, l.wspd_kt);
  }
  el("rect", { x: m.l, y: m.t, width: plotW, height: plotH, fill: "none", stroke: "var(--border)" }, svg);
  for (let t = -30; t <= 40; t += 10) {
    const x = X(t, pBot) - (plotH - (Y(pBot) - m.t)) * 0; // bottom axis
    if (x > m.l && x < m.l + plotW) el("text", { x, y: H - 8, "text-anchor": "middle", "font-size": 10, fill: "var(--text-tertiary)" }, svg).textContent = `${t}°C`;
  }
}

/** Standard station-model wind barb pointing into the wind. */
export function barb(svg, x, y, dir, kt) {
  const g = el("g", { transform: `translate(${x} ${y}) rotate(${dir})`, stroke: "var(--text-secondary)", "stroke-width": 1.5, fill: "var(--text-secondary)" }, svg);
  if (kt < 2.5) { el("circle", { r: 4, fill: "none" }, g); return; }
  const len = 26;
  el("line", { x1: 0, y1: 0, x2: 0, y2: -len }, g);
  let rem = Math.round(kt / 5) * 5, pos = -len;
  while (rem >= 50) { el("path", { d: `M0 ${pos}L10 ${pos + 3}L0 ${pos + 6}Z` }, g); pos += 8; rem -= 50; }
  while (rem >= 10) { el("line", { x1: 0, y1: pos, x2: 11, y2: pos - 4 }, g); pos += 4.5; rem -= 10; }
  if (rem >= 5) { if (pos === -len) pos += 4.5; el("line", { x1: 0, y1: pos, x2: 6, y2: pos - 2 }, g); }
}
