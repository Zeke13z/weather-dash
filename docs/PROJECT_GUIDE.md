# Weather Dash: Project Guide

This is the master lookup file for anyone, human or AI, who works on this project. It explains what is built, where everything lives, and how to change it safely.

**AI agents:** read the "Quick index" first, then open only the section you need. That saves time and tokens. You must keep this file up to date. See [Rules for every change](#rules-for-every-change).

---

## Quick index

| I need to... | Go to |
|---|---|
| Understand what the app is | [1. What this project is](#1-what-this-project-is) |
| Find which file does what | [2. Code](#2-code) |
| Know where the weather data comes from | [3. Data sources](#3-data-sources) |
| Understand the weather math | [4. Weather math](#4-weather-math) |
| Change how the pages look | [5. Pages and design](#5-pages-and-design) |
| Change a setting (cities, airports, alerts) | [6. Settings](#6-settings) |
| Run or deploy it | [7. Running and deploying](#7-running-and-deploying) |
| Test a change | [8. Testing](#8-testing) |
| Do a common task step by step | [9. How-to recipes](#9-how-to-recipes) |
| Know what's unfinished or risky | [10. Known gaps and decisions](#10-known-gaps-and-decisions) |
| See what changed and when | [11. Change log](#11-change-log) |

---

## 1. What this project is

**Weather Dash** is a website that runs on the owner's home server (Unraid, in Docker). It shows weather from the owner's **Tempest weather station**, plus forecasts and airport weather.

Who it's for:
- **Zeke** (the owner) has an aviation weather background and wants deep detail: pressure, density altitude, METARs, and soundings.
- **His wife** wants simple answers: is it cold, will it rain, what's the week like.

There are two pages:
- **Home (`/`)**: a 3D picture of the current sky, today's numbers, a 3/7/10-day outlook, other cities, a radar and lightning map, history charts, and records.
- **Aviation (`/aviation`)**: pilot-style numbers for the home station, an upper-air chart (Skew-T), and airport weather for KF46, KDAL and KDFW.

Units everywhere: °F, knots (kt), inches of mercury (inHg), feet (ft), statute miles (SM), and inches of rain.

---

## 2. Code

### 2.1 The big picture

```
Tempest station ──► backend (Python, app/) ──► SQLite history file
Open-Meteo, AWC, NWS ─┘        │
                               ▼
                 web pages (static/) in the browser
```

- The **backend** collects data, stores history, does the math, and serves the web pages and a JSON API.
- The **frontend** is plain JavaScript files. There is no build step: edit a file and reload the browser.
- Live updates reach the browser through **Server-Sent Events** (`/api/stream`), a connection that stays open so the server can push new data.

### 2.2 Backend files (`app/`)

| File | What it does | Change it when... |
|---|---|---|
| `config.py` | Reads every setting from environment variables or `.env`. Also lists the built-in airports and their runways. | Adding a setting or a built-in airport |
| `service.py` | The "brain." It holds the latest data, runs the background loops (polling, WebSocket, UDP), shapes the forecast, builds the plain-English summary, and decides alerts. | Changing behavior, alerts or the summary text |
| `tempest.py` | Talks to Tempest: the REST client with the rate limiter, the WebSocket loop, and the UDP listener. | Changing how Tempest is contacted |
| `external.py` | Talks to Open-Meteo, aviationweather.gov and the NWS, and decodes METARs. | Adding a new outside data source |
| `wx.py` | All weather formulas and unit conversions. It has no network or database code. | Fixing or adding a formula |
| `db.py` | The SQLite history: saving observations and lightning strikes, and queries for charts, daily totals and records. | Changing what's stored or queried |
| `mock.py` | Demo mode: a fake station, forecast and METARs, used when there's no token. | Improving the demo |
| `main.py` | The web server: page routes, the JSON API, and the live stream. | Adding an API endpoint |

Important functions in `service.py`:
- `start()` starts everything. `_tempest_boot()` finds the station, retrying until it can, then starts the feeds.
- `handle_message()` receives every WebSocket, UDP or demo message. `ingest_obs()` saves an observation and pushes it to browsers.
- `current()` builds the "right now" numbers. It's cached once per observation because many things call it.
- `forecast()` merges the Tempest forecast with Open-Meteo. `plain_summary()` writes the simple sentences for the home page.
- `alerts()` handles lightning, freeze, wind and NWS alerts.
- `backfill()` downloads past days, remembers which days are done, and resumes after a restart.

API endpoints (all in `main.py`; all return JSON):

| Endpoint | Returns |
|---|---|
| `/api/bootstrap` | Everything a page needs on first load |
| `/api/current` | Latest observation plus derived numbers |
| `/api/forecast` | 10-day and 48-hour forecast, plus the plain-English summary |
| `/api/history?hours=N` | Chart points, auto-averaged to about 400 points |
| `/api/daily?days=N` | Daily highs, lows, rain and gusts |
| `/api/records` | All-time records and "on this day" (cached 10 minutes) |
| `/api/windrose?hours=N` | Wind rose percentages |
| `/api/strikes?hours=N` | Recent lightning strikes |
| `/api/airports`, `/api/places`, `/api/sounding`, `/api/alerts`, `/api/status` | What the names say |
| `/api/stream` | The live push stream. Event names: `current`, `wind`, `strike`, `forecast`, `alerts`, `places`, `airports` |
| `/healthz` | Docker health check |

### 2.3 Frontend files (`static/`)

| File | What it does |
|---|---|
| `index.html`, `aviation.html` | The two pages: layout only |
| `css/app.css` | All styling. Colors are CSS variables at the top, light first, then `[data-theme="dark"]` |
| `js/common.js` | Shared helpers: fetching, number formatting, the live stream, theme switching, sun and moon position, the alert banner |
| `js/home.js` | Fills in the home page |
| `js/aviation.js` | Fills in the aviation page (also does the winds-aloft interpolation) |
| `js/scene.js` | The 3D sky (three.js). See [5.2](#52-the-3d-sky) |
| `js/charts.js` | Hand-made SVG charts: line/area/bar time charts with hover, the wind rose, and the Skew-T |
| `js/map.js` | The Leaflet map: radar, lightning rings, NWS warning shapes, place markers |
| `js/icons.js` | Hand-drawn weather icons (SVG) |
| `vendor/` | Third-party libraries copied into the repo (three.js 0.170.0, Leaflet 1.9.4). **Don't edit.** |

### 2.4 Code style rules

- Python: keep formulas in `wx.py`, network calls in `tempest.py`/`external.py`, and SQL in `db.py`. Store **SI units** (metric) in the database and convert to US units only when sending to the browser.
- JavaScript: plain ES modules, with no frameworks and no build step. Any text from outside sources must go through `esc()` (from `common.js`) or `textContent` before it's put on the page. This prevents code injection.
- Never log or display the Tempest token. Errors that might contain it go through a `.replace(token, "***")`.

---

## 3. Data sources

| Source | Used for | Limits |
|---|---|---|
| **Tempest WebSocket** (`wss://ws.weatherflow.com/swd/data`) | Live data: a full observation every minute, wind every 3 seconds, lightning instantly | 10 connections per user. We use 1. |
| **Tempest hub UDP** (port 50222, on the home network) | The same live data without the internet | Needs Docker "host" networking. Only packets from our own station's serial number are accepted. |
| **Tempest REST** (`https://swd.weatherflow.com/swd/rest`) | Finding the station, downloading history, the 10-day forecast (`better_forecast`), and a backup when live data stops | **About 100 calls per minute per user.** The app caps itself at 90 using one shared limiter. |
| **Open-Meteo** | Other cities, airport model weather, cloud layers, CAPE, and the upper-air sounding | Free, no key |
| **aviationweather.gov** | METARs and TAFs | Free, no key. Returns HTTP 204 when there's no data. |
| **api.weather.gov** (NWS) | Official watches and warnings | Free, needs a User-Agent header |
| **RainViewer** | Radar map tiles (loaded by the browser) | Free tier: color scheme 2, zoom 7 or less |

How often things refresh:
- Live station data is **pushed**, so it isn't polled. REST observations are polled only if nothing has arrived for 2.5 minutes.
- Forecast: every 5 minutes. Open-Meteo: every 15 minutes. METAR/TAF: every 5 minutes. NWS alerts: every 2 minutes.

Tempest observation format (`obs_st` array, by position):
`0` time · `1` wind lull · `2` wind avg · `3` wind gust (m/s) · `4` wind direction · `5` wind sample interval · `6` station pressure (mb) · `7` air temp (°C) · `8` humidity (%) · `9` lux · `10` UV · `11` solar (W/m²) · `12` rain in the last minute (mm) · `13` precip type · `14` lightning distance (km) · `15` lightning count · `16` battery (V) · `17` report interval (min). The WebSocket version adds more fields at the end, which are ignored.

---

## 4. Weather math

All of it lives in `app/wx.py`. Each formula follows an NWS or FAA reference:

| Number | Method |
|---|---|
| Dew point | Magnus formula |
| Altimeter setting | NWS ASOS formula, from station pressure and elevation |
| Sea-level pressure | Hypsometric reduction using the station temperature |
| Pressure altitude | 145366.45 × (1 − (p/1013.25)^0.190284) |
| Density altitude | NWS formula using moist-air density |
| Cloud base estimate | About 125 m (410 ft) per °C of temperature/dew point spread (LCL) |
| Heat index / wind chill | NWS formulas |
| Pressure tendency label | 3-hour change: ±0.02 inHg means "rising" or "falling", ±0.06 means "rapidly" |
| Runway winds | Headwind and crosswind from METAR wind (true) and runway heading (magnetic + `MAG_DECLINATION`) |
| Flight category | VFR / MVFR / IFR / LIFR from ceiling and visibility |

The tests in `tests/test_core.py` check these against known values. If you change a formula, run them.

---

## 5. Pages and design

### 5.1 Look and feel

- Themes: **Auto** (light while the sun is up, dark after dusk at the station), **Light** and **Dark**. The choice is saved in the browser.
- Colors come from CSS variables in `app.css`. In charts, temperature is orange and dew point is blue. This pair is safe for color-blind viewers; avoid red/green pairs.
- The layout works on phones. Below 720 px wide, grids collapse to 1 or 2 columns.

### 5.2 The 3D sky

`static/js/scene.js` draws the sky with three.js. Everything in it comes from real data:

| What you see | Driven by |
|---|---|
| Sun and moon position, moon phase | Station location and the current time |
| Sky color | A physical sky model (Preetham). Haze rises with humidity and clouds. |
| Amount of cloud | Daytime: the station's solar sensor compared with clear-sky sunlight. Night: the forecast model. |
| Cloud height | The cloud base estimate (LCL) |
| Windsock | The 3-second wind. Fully straight out at 15 kt, like a real FAA windsock. |
| Rain or snow | The measured rain rate. Snow at 34 °F or colder. |
| Lightning bolts | Real strike events, at the real distance, in a random direction (Tempest doesn't report direction) |
| Fog | Spread of 2 °F or less with humidity of 96% or more |

The camera faces south. Add `?at=17:15` to the page address to preview the sky at another time of day.

---

## 6. Settings

Settings are environment variables. Put them in a `.env` file, which is never committed, or in the Unraid template. The full list with comments is in `.env.example`. The most important:

| Setting | Default | Meaning |
|---|---|---|
| `TEMPEST_TOKEN` | (none) | **Required** for real data. Without it, the app runs in demo mode. |
| `CITIES` | `Coppell, TX:32.9546:-97.0150` | Extra places, written `Name:lat:lon;Name:lat:lon` |
| `AIRPORTS` | `KF46,KDAL,KDFW` | Airports for the aviation page |
| `BACKFILL_DAYS` | `365` | How many past days to download on first start |
| `ALERT_LIGHTNING_SM`, `ALERT_GUST_KT`, `ALERT_FREEZE_F` | 10, 30, 32 | Alert triggers |
| `TZ` | `America/Chicago` | Decides where "midnight" falls for daily totals |
| `DEMO_WEATHER` | `auto` | Demo only: `storm` or `clear` to force the weather |

The real token is also stored as a GitHub Actions secret named `Tempest_token`, but the home server can't read that. It needs its own copy in `.env`.

---

## 7. Running and deploying

**On Unraid (the normal way):**
1. `cd /mnt/user/appdata && git clone https://github.com/Zeke13z/weather-dash.git weather-dash-src`
2. `cd weather-dash-src && cp .env.example .env`, then put the token in `.env`.
3. Add the line `DATA_DIR=/mnt/user/appdata/weather-dash` to `.env`.
4. `docker compose up -d --build`
5. Open `http://<server-ip>:8080`.

**To update:** `git pull && docker compose up -d --build`

**Other options:**
- **Prebuilt image:** GitHub builds `ghcr.io/zeke13z/weather-dash:latest` on every push to `main` (`.github/workflows/docker.yml`). The Unraid template is `unraid/weather-dash.xml`.
- **Run locally:** `pip install -r requirements.txt`, then `uvicorn app.main:app --port 8080`.

History is saved to `/data/weather.db` inside the container, which is the `DATA_DIR` folder on the server. Demo mode uses a separate `weather.demo.db`.

---

## 8. Testing

- Run `python -m pytest -q`. The tests cover the formulas, METAR decoding, crosswinds, data shaping, alerts, backfill resume, the rate limiter and UDP filtering.
- To check the pages: run with no token (demo mode), open both pages, and look at the browser console for errors. `DEMO_WEATHER=storm` shows rain, gusts and lightning.
- When you add a formula or fix a bug, add a test for it in `tests/test_core.py`.

---

## 9. How-to recipes

**Add a city to the home page**
1. Look up its latitude and longitude.
2. Add `;Name, ST:lat:lon` to `CITIES` in `.env`.
3. Restart the container. No code change is needed.

**Add an airport**
1. Add the ICAO code to `AIRPORTS` in `.env`. Position and elevation come from its METAR automatically.
2. Optional, for runway crosswinds: add it to `KNOWN_AIRPORTS` in `app/config.py` with its runways.

**Change an alert threshold**
Edit the matching `ALERT_*` setting in `.env` and restart.

**Add a new number to the home page**
1. If it needs math, add a function to `app/wx.py` and a test for it.
2. Add the field to the dictionary returned by `_current()` in `app/service.py`.
3. Show it in `renderTiles()` in `static/js/home.js`.

**Add a new chart**
1. Make sure `/api/history` returns the value (see `_series_point()` in `app/main.py`).
2. Add a `<div>` in the HTML, then call `timeChart()` from `charts.js` in the page's JS file.

**Add a new outside data source**
1. Add a method to the `External` class in `app/external.py`.
2. Add a polling loop in `Service.start()` using `self._loop(...)`.
3. Keep the last good data if a fetch fails. Don't blank the screen.

---

## 10. Known gaps and decisions

- **Not yet run against the real APIs.** The first build happened in a sandbox that couldn't reach Tempest, Open-Meteo, AWC or NWS, or run Docker. Expect small fixes on the first real run.
- **Lightning has no direction.** The Tempest sensor reports distance only, so the map draws rings, not dots.
- **The GHCR image is private by default.** Make the package public or run `docker login ghcr.io` on Unraid before using the template.
- **No login on the website.** It's meant for the home network only. Don't expose it to the internet without adding authentication.
- **Time zones.** Pages use the browser's time zone, which is fine at home. Viewing from another time zone shifts the labels.
- **Ideas for later:** a lightning network feed with real strike locations, a phone home-screen app (PWA), and push notifications.

---

## 11. Change log

Newest first. **Add an entry for every push to `main`** (see the rules below).

### 2026-11-30 · Project guide added
- Added this guide (`docs/PROJECT_GUIDE.md`), plus `CLAUDE.md` and `AGENTS.md`, which point agents here.

### 2026-11-30 · First release (PR #1)
- Built the whole app: backend, both pages, 3D sky, map, history, alerts, demo mode, Docker, Unraid template and GHCR workflow.
- A code review found 10 bugs, all fixed before merge. They included: the token showing in logs, a history download that didn't resume, a burst in the rate limiter, METARs wiped by one failed request, unknown airports treated as sea level, a broken sleet icon, and slow full-history queries on every page load.

---

## Rules for every change

Every agent or person who pushes to this repo must follow these:

1. **Update this guide in the same commit or PR** if you add, remove or change a file, setting, endpoint, data source or behavior. Put it in the matching section; for example, code changes go under [2. Code](#2-code).
2. **Add a change log entry** in [section 11](#11-change-log): the date, a short title, and 1 to 3 plain-language bullets.
3. Write so a high school graduate can follow it: short sentences, define jargon the first time, and give steps as numbered lists.
4. Keep it short. Link to files instead of pasting code.
5. Never put secrets (tokens, passwords) in this file or anywhere in the repo.
