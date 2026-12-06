// Radar + lightning map (Leaflet). Layers:
//   Radar      – RainViewer composite, last ~2 h animated (free, no key)
//   Lightning  – Tempest strikes as range rings (the sensor reports distance, not bearing)
//   Alerts     – NWS warning polygons
//   Places     – home, cities, airports (coloured by flight category)
import { api, esc, fmt, unit } from "./common.js";

const L = window.L;
// Background maps. None of these need an API key. "auto" follows the light/dark theme.
const OSM = '&copy; <a href="https://www.openstreetmap.org/copyright">OpenStreetMap</a> contributors';
const ESRI = 'Tiles &copy; <a href="https://www.esri.com/">Esri</a>';
const RADAR = ' · Radar <a href="https://www.rainviewer.com/">RainViewer</a>';
const BASES = {
  auto: { name: "Auto (CARTO light/dark)", url: (theme) => `https://{s}.basemaps.cartocdn.com/${theme === "light" ? "light_all" : "dark_all"}/{z}/{x}/{y}{r}.png`,
    opts: { subdomains: "abcd", maxZoom: 19, attribution: `${OSM} &copy; <a href="https://carto.com/attributions">CARTO</a>` } },
  osm: { name: "OpenStreetMap", url: () => "https://tile.openstreetmap.org/{z}/{x}/{y}.png", opts: { maxZoom: 19, attribution: OSM } },
  satellite: { name: "Satellite", url: () => "https://server.arcgisonline.com/ArcGIS/rest/services/World_Imagery/MapServer/tile/{z}/{y}/{x}",
    opts: { maxZoom: 19, attribution: `${ESRI} — Esri, Maxar, Earthstar Geographics` } },
  topo: { name: "Topographic", url: () => "https://{s}.tile.opentopomap.org/{z}/{x}/{y}.png",
    opts: { subdomains: "abc", maxZoom: 17, attribution: `${OSM}, SRTM · Style &copy; <a href="https://opentopomap.org">OpenTopoMap</a>` } },
  "esri-gray": { name: "Light gray", url: () => "https://server.arcgisonline.com/ArcGIS/rest/services/Canvas/World_Light_Gray_Base/MapServer/tile/{z}/{y}/{x}",
    opts: { maxZoom: 16, attribution: `${ESRI} — Esri, HERE, Garmin` } },
  "esri-dark": { name: "Dark gray", url: () => "https://server.arcgisonline.com/ArcGIS/rest/services/Canvas/World_Dark_Gray_Base/MapServer/tile/{z}/{y}/{x}",
    opts: { maxZoom: 16, attribution: `${ESRI} — Esri, HERE, Garmin` } },
};

export class WeatherMap {
  constructor(el, station, baseKey = "auto", view = "home") {
    this.station = station;
    this.view = view; // "home" or an added station's number: whose lightning to draw
    this.map = L.map(el, { zoomControl: true, attributionControl: true, worldCopyJump: true })
      .setView([station.lat, station.lon], 8);
    const theme = () => document.documentElement.dataset.theme;
    const layers = {};
    for (const [k, b] of Object.entries(BASES)) {
      layers[b.name] = L.tileLayer(b.url(theme()), { ...b.opts, attribution: b.opts.attribution + RADAR });
      if (k === "auto") this.autoLayer = layers[b.name];
    }
    this.base = layers[(BASES[baseKey] || BASES.auto).name].addTo(this.map);
    // A small switcher in the map corner; the Settings page picks the default.
    L.control.layers(layers, null, { position: "topright", collapsed: true }).addTo(this.map);
    window.addEventListener("themechange", (e) => this.autoLayer.setUrl(BASES.auto.url(e.detail)));
    this.lightning = L.layerGroup().addTo(this.map);
    this.alerts = L.layerGroup().addTo(this.map);
    this.places = L.layerGroup().addTo(this.map);
    this.radarFrames = [];
    this.radarLayers = [];
    this.radarIdx = 0;
    this.radarOn = true;
    L.circleMarker([station.lat, station.lon], { radius: 7, color: "#fff", weight: 2, fillColor: "#257de0", fillOpacity: 1 })
      .bindTooltip(esc(station.name || "Home")).addTo(this.places);
    this._legend();
    this.loadRadar();
    setInterval(() => this.loadRadar(), 5 * 60 * 1000);
    this.loadStrikes();
    setInterval(() => this.loadStrikes(), 60 * 1000);
  }

  _legend() {
    const legend = L.control({ position: "bottomright" });
    legend.onAdd = () => {
      const d = L.DomUtil.create("div", "map-legend");
      d.innerHTML = `<div><b>Lightning</b> (Tempest range rings)</div>
        <div><i style="background:#ffd23c"></i>&lt; 10 min</div>
        <div><i style="background:#f47230"></i>10–30 min</div>
        <div><i style="background:#9aa6ba"></i>30 min – 3 h</div>
        <div class="faint" id="radar-time"></div>`;
      return d;
    };
    legend.addTo(this.map);
  }

  async loadRadar() {
    try {
      const r = await fetch("https://api.rainviewer.com/public/weather-maps.json");
      const data = await r.json();
      // Free tier: past frames, colour scheme 2, tiles up to zoom 7 (Leaflet upscales beyond).
      const frames = [...(data.radar?.past || []), ...(data.radar?.nowcast || [])];
      this.radarLayers.forEach((l) => this.map.removeLayer(l));
      this.radarFrames = frames;
      this.radarLayers = frames.map((f) => L.tileLayer(`${data.host}${f.path}/256/{z}/{x}/{y}/2/1_1.png`, {
        opacity: 0, zIndex: 5, maxNativeZoom: 7, maxZoom: 18 }));
      this.radarLayers.forEach((l) => l.addTo(this.map));
      this.radarIdx = Math.max(0, (data.radar?.past || []).length - 1);
      this._showRadar();
      if (!this._anim) this._anim = setInterval(() => { if (this.playing) { this.radarIdx = (this.radarIdx + 1) % this.radarLayers.length; this._showRadar(); } }, 700);
    } catch (e) {
      const el = document.getElementById("radar-time");
      if (el) el.textContent = "Radar unavailable";
    }
  }

  _showRadar() {
    this.radarLayers.forEach((l, i) => l.setOpacity(this.radarOn && i === this.radarIdx ? 0.7 : 0));
    const f = this.radarFrames[this.radarIdx];
    const el = document.getElementById("radar-time");
    if (f && el) el.textContent = `Radar ${fmt.time(f.time)}${f.time > Date.now() / 1000 ? " (forecast)" : ""}`;
  }

  setRadar(on) { this.radarOn = on; this._showRadar(); }
  setPlaying(on) { this.playing = on; if (!on && this.radarFrames.length) { this.radarIdx = this.radarFrames.findIndex((f) => f.time > Date.now() / 1000) - 1; if (this.radarIdx < 0) this.radarIdx = this.radarFrames.length - 1; this._showRadar(); } }
  setLayer(name, on) {
    const layer = this[name];
    if (!layer) return;
    if (on) layer.addTo(this.map); else this.map.removeLayer(layer);
  }

  async loadStrikes() {
    try {
      const strikes = await api(`/api/strikes?hours=3${this.view !== "home" ? `&station=${encodeURIComponent(this.view)}` : ""}`);
      this.drawStrikes(strikes);
    } catch { /* ignore */ }
  }

  drawStrikes(strikes) {
    this.lightning.clearLayers();
    const now = Date.now() / 1000;
    // Bucket by distance + age so a busy storm doesn't draw hundreds of rings.
    const buckets = new Map();
    for (const s of strikes) {
      const age = now - s.ts;
      const ageK = age < 600 ? 0 : age < 1800 ? 1 : 2;
      const k = `${ageK}:${Math.round(s.distance_sm)}`;
      const b = buckets.get(k) || { ageK, d: s.distance_sm, n: 0, last: 0 };
      b.n += s.count || 1; b.last = Math.max(b.last, s.ts);
      buckets.set(k, b);
    }
    const colors = ["#ffd23c", "#f47230", "#9aa6ba"];
    [...buckets.values()].sort((a, b) => b.ageK - a.ageK).forEach((b) => {
      const meters = Math.max(400, b.d * 1609.34);
      L.circle([this.station.lat, this.station.lon], {
        radius: meters, color: colors[b.ageK], weight: b.ageK === 0 ? 3 : 2, opacity: b.ageK === 2 ? 0.5 : 0.9,
        fill: false, dashArray: b.ageK === 2 ? "4 6" : null,
      }).bindTooltip(`${b.n} strike${b.n > 1 ? "s" : ""} ~${fmt.dist(b.d)} ${unit.dist} · last ${fmt.ago(b.last)}`).addTo(this.lightning);
    });
  }

  pulseStrike(distanceSm) {
    const ring = L.circle([this.station.lat, this.station.lon], { radius: Math.max(400, distanceSm * 1609.34), color: "#fff6c2", weight: 5, fill: false, opacity: 1 }).addTo(this.lightning);
    let o = 1;
    const iv = setInterval(() => { o -= 0.08; ring.setStyle({ opacity: Math.max(0, o) }); if (o <= 0) { clearInterval(iv); this.loadStrikes(); } }, 80);
  }

  drawAlerts(alerts) {
    this.alerts.clearLayers();
    for (const a of alerts || []) {
      if (!a.geometry) continue;
      L.geoJSON(a.geometry, { style: { color: "#f0596b", weight: 2, fillOpacity: 0.12 } })
        .bindTooltip(esc(a.event)).addTo(this.alerts);
    }
  }

  drawPlaces(places, airports) {
    // keep home marker (first layer)
    const keep = this.places.getLayers()[0];
    this.places.clearLayers();
    if (keep) keep.addTo(this.places);
    for (const p of places || []) {
      if (p.lat == null) continue;
      L.circleMarker([p.lat, p.lon], { radius: 6, color: "#fff", weight: 2, fillColor: "#00b894", fillOpacity: 1 })
        .bindTooltip(`${esc(p.name)} · ${fmt.t(p.current?.temp_f)}`).addTo(this.places);
    }
    const cat = { VFR: "#2fbf62", MVFR: "#4d8ff0", IFR: "#f0596b", LIFR: "#d070e6" };
    for (const a of airports || []) {
      if (!a.lat) continue;
      const fc = a.metar?.flight_category;
      L.circleMarker([a.lat, a.lon], { radius: 6, color: "#fff", weight: 2, fillColor: cat[fc] || "#9aa6ba", fillOpacity: 1 })
        .bindTooltip(`${esc(a.icao)} ${fc ? "· " + esc(fc) : ""}`).addTo(this.places);
    }
  }
}
