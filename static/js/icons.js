// Hand-drawn SVG weather icons (64x64 viewBox). icon(name, isDay) -> svg string.
let uid = 0;

const sun = (cx = 32, cy = 32, r = 11, id) => `
  <g class="sun">
    <g stroke="#f6b21a" stroke-width="3" stroke-linecap="round">
      ${Array.from({ length: 8 }, (_, i) => {
        const a = (i * Math.PI) / 4;
        const x1 = cx + Math.cos(a) * (r + 5), y1 = cy + Math.sin(a) * (r + 5);
        const x2 = cx + Math.cos(a) * (r + 10), y2 = cy + Math.sin(a) * (r + 10);
        return `<line x1="${x1.toFixed(1)}" y1="${y1.toFixed(1)}" x2="${x2.toFixed(1)}" y2="${y2.toFixed(1)}"/>`;
      }).join("")}
    </g>
    <circle cx="${cx}" cy="${cy}" r="${r}" fill="url(#sg${id})"/>
  </g>`;

const moon = (cx = 32, cy = 30, r = 13, id) => `
  <mask id="mm${id}"><rect width="64" height="64" fill="#fff"/><circle cx="${cx + r * 0.55}" cy="${cy - r * 0.35}" r="${r * 0.9}" fill="#000"/></mask>
  <circle cx="${cx}" cy="${cy}" r="${r}" fill="#dfe6f3" mask="url(#mm${id})"/>`;

const cloud = (dx = 0, dy = 0, s = 1, id, dark = false) => `
  <path transform="translate(${dx} ${dy}) scale(${s})" fill="url(#cg${dark ? "d" : ""}${id})" stroke="${dark ? "#6b7689" : "#b9c3d3"}" stroke-width="1"
    d="M18 50h30a10 10 0 0 0 1-19.9A14 14 0 0 0 22 26.5 11.5 11.5 0 0 0 18 50z"/>`;

const defs = (id) => `
  <defs>
    <radialGradient id="sg${id}" cx="40%" cy="40%" r="70%"><stop offset="0" stop-color="#ffe17a"/><stop offset="1" stop-color="#f6a81a"/></radialGradient>
    <linearGradient id="cg${id}" x1="0" y1="0" x2="0" y2="1"><stop offset="0" stop-color="#ffffff"/><stop offset="1" stop-color="#dfe5ee"/></linearGradient>
    <linearGradient id="cgd${id}" x1="0" y1="0" x2="0" y2="1"><stop offset="0" stop-color="#9aa5b8"/><stop offset="1" stop-color="#6d778a"/></linearGradient>
  </defs>`;

const drops = (n = 3, color = "#3d8ef0") => Array.from({ length: n }, (_, i) =>
  `<line x1="${24 + i * 9}" y1="53" x2="${21 + i * 9}" y2="61" stroke="${color}" stroke-width="3" stroke-linecap="round"/>`).join("");
const flake = (x, y) => `<g transform="translate(${x} ${y})" stroke="#9cc6f5" stroke-width="2" stroke-linecap="round"><line x1="-3" y1="0" x2="3" y2="0"/><line x1="-1.5" y1="-2.6" x2="1.5" y2="2.6"/><line x1="-1.5" y1="2.6" x2="1.5" y2="-2.6"/></g>`;
const flakes = () => [24, 33, 42].map((x, i) =>
  `<g transform="translate(${x} ${56 + (i % 2) * 3})" stroke="#9cc6f5" stroke-width="2" stroke-linecap="round"><line x1="-3" y1="0" x2="3" y2="0"/><line x1="-1.5" y1="-2.6" x2="1.5" y2="2.6"/><line x1="-1.5" y1="2.6" x2="1.5" y2="-2.6"/></g>`).join("");
const bolt = () => `<path d="M34 46l-7 10h6l-3 8 10-12h-6l3-6z" fill="#ffd23c" stroke="#e0a800" stroke-width="1"/>`;

export function icon(name, isDay = true, label = "") {
  const id = ++uid;
  const celestial = isDay ? sun(24, 24, 9, id) : moon(24, 22, 11, id);
  let body;
  switch (name) {
    case "clear": body = isDay ? sun(32, 32, 12, id) : moon(32, 32, 15, id); break;
    case "mostly-clear": body = `${isDay ? sun(28, 28, 11, id) : moon(28, 28, 13, id)}${cloud(14, 8, 0.65, id)}`; break;
    case "partly-cloudy": body = `${celestial}${cloud(4, 0, 0.95, id)}`; break;
    case "cloudy": body = `${cloud(-8, -6, 0.8, id, true)}${cloud(2, 0, 1, id)}`; break;
    case "fog": body = `${cloud(0, -8, 1, id)}<g stroke="#9aa6ba" stroke-width="3" stroke-linecap="round"><line x1="14" y1="50" x2="50" y2="50"/><line x1="18" y1="57" x2="46" y2="57"/></g>`; break;
    case "drizzle": body = `${cloud(0, -6, 1, id)}${drops(2)}`; break;
    case "rain": body = `${cloud(0, -6, 1, id, true)}${drops(3)}`; break;
    case "sleet": body = `${cloud(0, -6, 1, id)}${drops(1)}${flake(42, 57)}`; break;
    case "snow": body = `${cloud(0, -6, 1, id)}${flakes()}`; break;
    case "thunderstorm": body = `${cloud(0, -8, 1, id, true)}${bolt()}${drops(1)}`; break;
    case "windy": body = `<g fill="none" stroke="#8fa0b8" stroke-width="3" stroke-linecap="round"><path d="M10 26h28a6 6 0 1 0-6-6"/><path d="M10 36h38a6 6 0 1 1-6 6"/><path d="M10 46h18"/></g>`; break;
    default: body = cloud(0, 0, 1, id);
  }
  const aria = String(label || name).replace(/[&<>"']/g, (c) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" }[c]));
  return `<svg class="wicon" viewBox="0 0 64 64" role="img" aria-label="${aria}">${defs(id)}${body}</svg>`;
}
