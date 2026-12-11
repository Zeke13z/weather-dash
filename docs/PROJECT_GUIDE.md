# Weather Dash: Project Guide

This is the master lookup file for anyone, human or AI, who works on this project. It explains what is built, where everything lives, and how to change it safely.

**Why things are the way they are** (the owner's preferences, design decisions and known traps) is in [DESIGN_NOTES.md](DESIGN_NOTES.md). Read it before changing how something works.

**AI agents:** read the "Quick index" first, then open only the section you need. That saves time and tokens. You must keep this file up to date. See [Rules for every change](#rules-for-every-change).

---

## Quick index

| I need to... | Go to |
|---|---|
| Know why something was built this way, or what the owner prefers | [DESIGN_NOTES.md](DESIGN_NOTES.md) |
| Look up a technical word | [Glossary](#glossary) |
| Understand what the app is | [1. What this project is](#1-what-this-project-is) |
| Find which file does what | [2. Code](#2-code) |
| Know where the weather data comes from | [3. Data sources](#3-data-sources) |
| Understand the weather math | [4. Weather math](#4-weather-math) |
| Change how the pages look | [5. Pages and design](#5-pages-and-design) |
| Compare with other people's Tempest stations | [5.3 Compare page](#53-compare-page) |
| Read the Wind trace (time hodograph) | [5.6 Wind trace](#56-wind-trace-home-page) |
| Show an added station on the home page, or change units / map background | [5.5 Station switcher, units and map](#55-station-switcher-units-and-map) |
| Set up or change the AI weather insight (Claude / Gemini keys) | [5.7 AI insight](#57-ai-insight-home-page) |
| Understand the Station METAR on the Aviation page | [5.4 Station METAR](#54-station-metar-aviation-page) |
| Change a setting (cities, airports, alerts) | [6. Settings](#6-settings): use the ⚙ Settings page |
| Share the dashboard with visitors, sign in as the owner, or understand the security rules | [6.1 Visitors and sign-in](#61-visitors-and-sign-in) |
| Put it on the internet (tunnel, domain, HTTPS) | [7.1 Before putting it on the internet](#71-before-putting-it-on-the-internet) |
| Run or deploy it | [7. Running and deploying](#7-running-and-deploying) |
| Test a change | [8. Testing](#8-testing) |
| Do a common task step by step | [9. How-to recipes](#9-how-to-recipes) |
| Know what's unfinished or risky | [10. Known gaps and decisions](#10-known-gaps-and-decisions) |
| See ideas for what to build next | [11. Future ideas](#11-future-ideas) |
| See what changed and when | [12. Change log](#12-change-log) |

---

## Glossary

Short definitions of words used in this guide:

- **API**: a way for programs to ask another service for data. **REST** is the common "ask with a web address, get data back" style.
- **WebSocket**: a connection that stays open so a server can push new data the moment it has it.
- **UDP broadcast**: a message the Tempest hub sends to every device on the home network every few seconds. No internet is needed.
- **Endpoint**: one web address of our API, like `/api/current`.
- **ICAO code**: a 4-letter airport ID, like KDFW.
- **METAR / TAF**: official airport weather reports (METAR, right now) and airport forecasts (TAF).
- **Flight category (VFR/MVFR/IFR/LIFR)**: how good flying conditions are, based on cloud height and visibility.
- **Density altitude**: how "high" the air feels to an airplane. Hot, humid air makes it higher, so planes perform worse.
- **Skew-T**: a chart of temperature and moisture going up through the atmosphere.
- **CAPE / lifted index**: measures of how much energy is available for thunderstorms.
- **LCL**: the height where rising air forms cloud. We use it as the cloud-base estimate.
- **SI units**: metric units (°C, m/s, mm, hPa). The database stores these.
- **Docker / container**: a packaged copy of the app that runs the same way on any server.
- **GHCR**: GitHub's storage for Docker images.
- **PWA**: a website you can install on a phone like an app.
- **PR (pull request)**: a proposed change on GitHub, reviewed before it's merged into `main`.

---

## 1. What this project is

**Weather Dash** is a website that runs on the owner's home server (Unraid, in Docker). It shows weather from the owner's **Tempest weather station**, plus forecasts and airport weather.

Who it's for:
- **The owner** has an aviation weather background and wants deep detail: pressure, density altitude, METARs, and soundings.
- **Everyone else at home** wants simple answers: is it cold, will it rain, what's the week like.

There are three pages:
- **Home (`/`)**: a 3D picture of the current sky, today's numbers, a 3/7/10-day outlook, other cities, a radar and lightning map, history charts, and records.
- **Aviation (`/aviation`)**: pilot-style numbers for the home station, an upper-air chart (Skew-T), and airport weather for KF46, KDAL and KDFW.
- **Settings (`/settings`, the ⚙ link)**: change the station name, cities, airports, alert levels and refresh rates without touching files.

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
| `config.py` | Reads every setting from environment variables or `.env` (the starting values). Also lists the built-in airports and their runways. | Adding a setting or a built-in airport |
| `settings_store.py` | The list of settings shown on the Settings page (`FIELDS`), how each is checked, and saving edits to `settings.json` so they survive restarts. | Making a setting editable on the Settings page |
| `service.py` | The "brain." It holds the latest data, runs the background loops (polling, WebSocket, UDP), shapes the forecast, builds the plain-English summary, and decides alerts. | Changing behavior, alerts or the summary text |
| `tempest.py` | Talks to Tempest: the REST client with the rate limiter, the WebSocket loop, and the UDP listener. | Changing how Tempest is contacted |
| `external.py` | Talks to Open-Meteo, aviationweather.gov and the NWS, and decodes METARs. | Adding a new outside data source |
| `wx.py` | All weather formulas and unit conversions. It has no network or database code. | Fixing or adding a formula |
| `db.py` | The SQLite history: saving observations and lightning strikes, and queries for charts, daily totals and records. | Changing what's stored or queried |
| `peers.py` | Other people's Tempest stations for the Compare page: reading a station number or link, turning their live readings into compare rows, and the comfort score. No network code. | Changing the Compare page numbers or the score |
| `stationmetar.py` | Builds the "Station METAR" on the Aviation page from your station's (or an added station's) readings over the last 10 or 60 minutes, following METAR coding rules. No network code. | Changing how the station METAR is coded |
| `updates.py` | Software updates, app side: which version is running, "Check for updates" against GitHub, marking a new version good after a minute, and restarting on request. | Changing the update button or checks |
| `insights.py` | The AI weather insight: builds a compact snapshot of the station's trends and forecast (in the chosen units), asks Claude or Gemini (rolling down to a lower model on rate limits), falls back to the other one, and caches the answer. | Changing the prompt, the providers or how often it refreshes |
| `mock.py` | Demo mode: a fake station, forecast and METARs, used when there's no token. | Improving the demo |
| `../launcher.py` | **Not in `app/`.** The container's start command: downloads the newest code from GitHub and rolls back a version that crashes. Baked into the image, standard library only. | Changing how updates are fetched (needs `./update.sh` to take effect) |
| `security.py` | Who is asking: the owner (home network or admin password) or a visitor. The admin password hash and sign-in cookies (`auth.json`), the password-guess and visitor rate limits, what visitors may see, and the Content Security Policy. | Changing sign-in or what visitors see |
| `main.py` | The web server: page routes, the JSON API, the live stream, and `guard()`, which checks every request (owner or visitor, cross-site changes, rate limit, safety headers). | Adding an API endpoint (mark owner-only ones with `dependencies=ADMIN`) |

Important functions in `service.py`:
- `start()` starts everything. `_tempest_boot()` finds the station, retrying until it can, then starts the feeds.
- `handle_message()` receives every WebSocket, UDP or demo message. `ingest_obs()` saves an observation and pushes it to browsers.
- `current()` builds the "right now" numbers. It's cached once per observation because many things call it.
- `forecast()` merges the Tempest forecast with Open-Meteo. `plain_summary()` writes the simple sentences for the home page.
- `alerts()` handles lightning, freeze, wind and NWS alerts.
- `backfill()` downloads past days, remembers which days are done, and resumes after a restart.
- `peers_changed()` fills in names and locations for added stations, then restarts their live feed. `handle_peer_message()` stores their readings. `compare()` builds the Compare page.
- `station_metar()` gathers the readings for the Station METAR (home: the history database; added stations: the last 3.5 hours kept in memory from their live feed) and calls `stationmetar.build()`.

API endpoints (all in `main.py`; all return JSON). **Owner only** means a visitor gets `403`; see [6.1](#61-visitors-and-sign-in).

| Endpoint | Returns |
|---|---|
| `/api/bootstrap?station=home` | Everything a page needs on first load. `station` can be an added station's number to show it on the home page. Also returns `units` and the `stations` list. |
| `/api/wind-trace?minutes=3&station=home` | Recent wind samples (3-second for yours, 1-minute for added stations) for the Wind trace |
| `/api/station-view?station=N` | The live parts of the home page for an added station (fetched when its readings arrive) |
| `/api/current` | Latest observation plus derived numbers |
| `/api/forecast` | 10-day and 48-hour forecast, plus the plain-English summary |
| `/api/history?hours=N` | Chart points, auto-averaged to about 400 points. All three of these take `&station=N` too. |
| `/api/daily?days=N` | Daily highs, lows, rain and gusts |
| `/api/records` | All-time records and "on this day" (cached 10 minutes per station) |
| `/api/windrose?hours=N` | Wind rose percentages |
| `/api/strikes?hours=N` | Recent lightning strikes |
| `/api/airports`, `/api/places`, `/api/sounding`, `/api/alerts`, `/api/status` | What the names say |
| `/api/me` | Is this browser the owner (`admin`, and `how`: `home` or `password`) or a visitor; is an admin password set |
| `/api/auth/login`, `/api/auth/logout` | `POST`: sign in with `{"password": ...}` (sets the sign-in cookie; 5 wrong tries per 15 min, then `429`) / sign out |
| `/api/auth/password` | **Owner only.** `POST {"password": "..."}` sets or changes the admin password; `{"password": null}` removes the saved one |
| `/api/settings` | **Owner only.** `GET`: every editable setting with its value and default. `PUT`: save changes (sending `null` resets one to its default). |
| `/api/geocode?q=` | **Owner only.** City search for the Settings page (Open-Meteo geocoding) |
| `/api/tempest-station?q=` | **Owner only.** Looks up a public Tempest station by number or tempestwx.com link (1 REST call) |
| `/api/update` | **Owner only.** The running version (commit, message, date) |
| `/api/update/check` | **Owner only.** `POST`: newest commit on GitHub and the list of changes since the running one |
| `/api/update/apply` | **Owner only.** `POST`: restart so the launcher installs the newest version |
| `/api/compare` | Your station and each added station, with comfort scores (visitors see `home` instead of your station number) |
| `/api/station-metar?station=home&window=10` | A METAR-style report built from a station's own readings. `station` is `home` or an added station's number; `window` is 10 or 60 minutes. |
| `/api/ai-models?refresh=false` | **Owner only.** Claude and Gemini models the saved keys can use, live from each provider (cached a day; `refresh=true` re-checks) |
| `/api/ai-usage` | **Owner only.** AI insights used today and this month per provider, Claude's estimated cost, the limits, and any pause |
| `/api/insight?station=home` | The AI insight for a station: `status` (`ok`, `pending`, `no-key`, `off`, `error`), `text`, `provider`, `model`, `ts`, `stale`, `error`. Starts a background refresh when one is due, but only for the owner. Visitors get only `status: ok` insights newer than "Visitors see insights up to (hours old)", without errors or limits, else `status: off`. |
| `/api/insight/refresh` | **Owner only.** `POST {"station": "home"}`: the "Make a new insight now" button. Skips the schedule, not the limits; once a minute at most. |
| `/api/stream` | The live push stream. Event names: `current`, `wind`, `strike`, `precip_start`, `forecast`, `alerts`, `places`, `airports`, `compare`, `station` (an added station got a new reading), `display` (units or map changed: open pages reload), `insight` (a new AI insight; `station` is `*` after a settings change) |
| `/healthz` | Docker health check |

### 2.3 Frontend files (`static/`)

| File | What it does |
|---|---|
| `index.html`, `aviation.html`, `compare.html`, `settings.html` | The four pages: layout only |
| `signin.html`, `js/signin.js` | The owner sign-in page. Visitors who open `/settings` get this page instead. |
| `css/app.css` | All styling. Colors are CSS variables at the top, light first, then `[data-theme="dark"]` |
| `js/common.js` | Shared helpers: fetching, number formatting, the live stream, theme switching, sun and moon position, the alert banner |
| `js/home.js` | Fills in the home page |
| `js/aviation.js` | Fills in the aviation page (also does the winds-aloft interpolation) |
| `js/compare.js` | Fills in the Compare page (cards, score, side-by-side table) |
| `js/settings.js` | Builds the Settings page from `/api/settings`, so new settings appear without HTML changes |
| `js/scene.js` | The 3D sky (three.js). See [5.2](#52-the-3d-sky) |
| `js/charts.js` | Hand-made SVG charts: line/area/bar time charts with hover, the wind rose, and the Skew-T |
| `js/map.js` | The Leaflet map: radar, lightning rings, NWS warning shapes, place markers |
| `js/icons.js` | Hand-drawn weather icons (SVG) |
| `vendor/` | Third-party libraries copied into the repo (three.js 0.170.0, Leaflet 1.9.4). **Don't edit.** |

### 2.4 Code style rules

- Python: keep formulas in `wx.py`, network calls in `tempest.py`/`external.py`, and SQL in `db.py`. Store **SI units** (metric) in the database and convert to US units only when sending to the browser.
- JavaScript: plain ES modules, with no frameworks and no build step. Any text from outside sources must go through `esc()` (from `common.js`) or `textContent` before it's put on the page. This prevents code injection.
- **No inline event handlers** (`onclick="..."`) and no new inline `<script>` blocks without a reason: the Content Security Policy only allows the inline scripts that are in the HTML files when the server starts (their hashes are worked out at startup, so editing them is fine).
- Any `POST`/`PUT` from a page must send JSON (`Content-Type: application/json`); the server refuses anything else.
- Never log or display the Tempest token. Errors that might contain it go through a `.replace(token, "***")`.

---

## 3. Data sources

| Source | Used for | Limits |
|---|---|---|
| **Tempest WebSocket** (`wss://ws.weatherflow.com/swd/data`) | Live data: a full observation every minute, wind every 3 seconds, lightning instantly. A second connection listens to the other stations added for the Compare page. | 10 connections per user. We use 1, or 2 with Compare stations. |
| **Tempest hub UDP** (port 50222, on the home network) | The same live data without the internet | Needs Docker "host" networking. Only packets from our own station's serial number are accepted. |
| **Tempest REST** (`https://swd.weatherflow.com/swd/rest`) | Finding the station, downloading history, the 10-day forecast (`better_forecast`), and a backup when live data stops | **About 100 calls per minute per user.** The app caps itself at 90 using one shared limiter. |
| **Open-Meteo** | Other cities, airport model weather, cloud layers, CAPE, and the upper-air sounding | Free, no key |
| **aviationweather.gov** | METARs and TAFs | Free, no key. Returns HTTP 204 when there's no data. |
| **api.weather.gov** (NWS) | Official watches and warnings | Free, needs a User-Agent header |
| **RainViewer** | Radar map tiles (loaded by the browser) | Free tier: color scheme 2, zoom 7 or less |

**Other people's stations (tested 2026-12-06):** a personal token can read any public station's details (`/stations/{id}`: name, location, device) and can `listen_start` on its device over the WebSocket for live readings. It **can't** get their REST observations (404) or their Tempest forecast (401). So the Compare page uses live WebSocket readings, plus Open-Meteo at the station's location for today's high, low and rain chance. There's no history for other stations.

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

### 5.3 Compare page

`/compare` puts your station next to the public Tempest stations added on the Settings page ("Other Tempest stations", up to 8; paste a number like `123456` or a `tempestwx.com/station/123456/` link). It shows a card per station with temperature, conditions and a **comfort score**, a "Nicest weather right now" banner, and a side-by-side table where the best value in each row is highlighted.

The score (in `peers.py`, `comfort_score`) starts at 100 and takes off points for: feels-like below 65° or above 78° (2 per degree, up to 50), dew point above 60° (up to 25), wind over 10 kt or gusts over 20 kt (up to 30), rain in the last hour (25) or earlier today (5), lightning within 10 SM in the last hour (30) or any in the last hour (10), and UV of 8 or more (5). Readings older than 20 minutes aren't scored. The page explains this in plain words at the bottom, so keep both in sync.

### 5.5 Station switcher, units and map

**Station switcher.** When you've added other Tempest stations, the top bar on Home, Aviation and Compare shows a station dropdown (`initStationNav` in `common.js`). Picking one reloads the page with `?station=<number>`, and the Home/Aviation/Compare links carry it, so you can flip between pages and stations. Home shows that station the same way as yours: the 3D sky, tiles, wind trace, outlook, history charts and records. Aviation follows it too (surface numbers, wind rose, trends, Station METAR); airports and the model sounding stay at your home. Differences:
- Its readings come live from Tempest about once a minute (no 3-second wind), and its forecast is Open-Meteo's at its location.
- Its history starts the day you added it, because Tempest won't share another person's past readings with our token. Each added station keeps its own file at `<data folder>/peers/<number>.db`. Removing a station keeps the file, so adding it back keeps its history.
- Alerts (lightning, freeze, wind, NWS) are about your home, so they're hidden on another station's view.
- The Compare page cards have an "Open dashboard" link to each station.

**Names.** On the Settings page, each added station's name is a text box. Type a new name and save.

**Units.** The ⚙ Settings page has a **Units** group: temperature (°F/°C), wind (kt, mph, km/h, m/s), pressure (inHg, hPa, mmHg), rain (in, mm), distance (SM, mi, km, NM) and heights (ft, m). Tempest always reports in metric, whatever its owner picked in their app, so every station is shown the same way.
- How: the server keeps sending US aviation units (`temp_f`, `wind_kt`, `…_inhg`). The browser converts them with `cv`, `fmt` and `unit` in `static/js/common.js`. Use those for any new number, never a hard-coded "kt" or "°F". Static labels use `<span data-unit="t">`.
- Text the server writes (alerts, the plain-English summary, Compare reasons) uses `wx.show_temp/show_wind/show_dist`.
- Alert thresholds stay stored in US units; the Settings page shows and accepts them in the chosen units.
- Raw METAR/TAF text stays as published.

**Map background.** "Map background" on the Settings page picks the default base map, and a switcher in the map's corner changes it on the spot. All are free and need no API key: CARTO light/dark (Auto), OpenStreetMap, Esri satellite, OpenTopoMap, and Esri light/dark gray. Google Maps isn't offered because its tiles need a paid API key. Radar, lightning rings, alerts and places draw on top of any of them.

### 5.6 Wind trace (home page)

A hodograph like a weather balloon's wind plot, but through time instead of height. Each dot is a wind vector (where the air is blowing toward, the standard hodograph convention), joined in time order from faint (oldest) to bright (newest); the arrow is the vector average. Buttons pick the last 1–5 minutes (remembered in the browser).
- Your station: the 3-second wind. The server keeps the last ~5 minutes in memory (`rapid_hist` in `service.py`), and new samples arrive over the live stream. After a restart it fills up again within minutes.
- Added stations: Tempest only sends their 1-minute readings, so their trace has 1–5 points.
- Stats: vector average, speed range, direction range, and steadiness (vector average ÷ average speed; 100% = every sample from the same direction).
- API: `/api/wind-trace?minutes=1..5&station=…`.

### 5.7 AI insight (home page)

A "Forecaster's take" card under the 3D sky: a short explanation from an AI playing "the world's greatest weatherman" (dual PhDs from Embry-Riddle) who is now a college professor. It says **why** the data points to a change and what it means for the next 6–72 hours. It works for your station and for added stations.

**Settings (⚙ Settings → AI insight), all editable:**
- **Show the AI forecaster:** shows or hides the card. Off also stops every AI call.
- **Which AI:** Claude first with Gemini as backup (default), Gemini first, Claude only, or Gemini only.
- **API keys:** an Anthropic key (console.anthropic.com; a claude.ai subscription can't be used) and/or a Google Gemini key (aistudio.google.com). Typed only in the app, never into a chat.
- **Claude model / Gemini model:** dropdowns filled **live** from each provider with the saved key (`/api/ai-models`), so new models appear and retired ones drop off. The list is re-checked once a day and by the "Check for new models" link. If the saved model has been retired, the page says so and the app uses the newest model of the same family (Opus → newest Opus, Flash → newest Flash) until you pick one. Without a key, a built-in list is shown (see rule 8 at the end of this guide).
- **Roll down on rate limits** (on by default): the picked model is the top one. When it hits a rate limit or its daily quota (HTTP 429), the app pauses just that model and tries the next lower model of the same AI, best first (`rolldown_chain()`): Gemini by version, then Pro → Flash → Flash-Lite, skipping previews and `-latest` aliases. Gemini 4 uses names, ranked by price in `_GEMINI_NAMED`: Argon and Carbon (top, $4/$20 per million tokens), Neon ($3/$15), Hydrogen ($1.50/$7.50, like a Flash); Claude Fable → Opus → Sonnet → Haiku, newest of each. It never moves up to a pricier model, tries at most 5, and goes back to the top model once its pause ends (a daily quota at midnight Pacific). Gemini's free quota is per model, so this gives more insights a day on the free tier. Off: only the picked model. The Settings page lists the roll-down order under each model dropdown and any paused models under the limits.
- **Gemini models that don't show in the dropdown:** the live list keeps only models that answer normal text requests (`generateContent`) and skips speech, image, live-audio, robotics and similar models. Gemini models on the key that are left out for not supporting `generateContent` are named under the dropdown ("Also on your key, but not usable for text answers here").
- **Explanation level:** like a college course: Intro (100-level), Intro to sophomore (100-200, the default), Sophomore (200-level), or Pilot / meteorologist.
- **Sentences** (whole numbers, the most the AI may write): main explanation (1–10, default 3), today's outlook (1–6, default 2), 3-day outlook (1–8, default 3), each tile note (1–5, default 2), and each history note (1–6, default 3). An old saved "Length" choice carries over as the main number.
- **Today and 3-day outlook** (on by default): two short outlooks under the main explanation on the card.
- **Professor's notes on the tiles** (on by default): a 🎓 note at the bottom of the Wind, Feels like, Humidity, Pressure, Rain, Lightning, Sun & UV and Moon tiles. Each says what the reading means for the current or coming forecast, or gives a fun, true fact about that topic when nothing much is happening (UV 0 at night, no rain, calm wind).
- **Professor's notes on the history charts** (on by default, the owner's request): a 🎓 note under the Temperature & dew point, Sea-level pressure, Wind and Rain charts. Each reads the trend in the station's own history (the last 7 days, day by day, plus the last 24 hours in 3-hour blocks) and explains what it means as it carries into today, the next 3 days and the week, and whether the forecast agrees. With this on, the model also gets `last_7_days` (daily high/low, dew point range, sea-level pressure range, average wind, peak gust, rain) and a 7-day forecast instead of 4 days. The note stays the same when you switch the chart's range.
- All of it comes from **one AI call**: with outlook or notes on, the model answers with a JSON object (`insight`, `today`, `next_3_days`, `notes`, `history`), parsed by `parse_answer()`. A plain-text answer still works and becomes just the main text. Gemini is asked for JSON output directly. Answers are longer, so each call costs a bit more (roughly double the output for Claude), but there are no extra calls.

**Limits (⚙ Settings → AI limits):**
- **Limits preset:** picking one fills in the fields below; changing any of them makes it "Custom".
  - *Gemini free tier:* at most 18 Gemini insights a day, a refresh every 90 minutes, 2 early refreshes, and no insights for added stations. That's 16 + 2 = 18 a day, under the free tier's limit of about 20 requests a day per model.
  - *Gemini paid tier:* for a Google Cloud project with billing or credits linked (Tier 1 and up): 150 a day, a refresh every 30 minutes, 8 early refreshes, added stations on. Going back to free later: pick *Gemini free tier* again.
  - *Claude, about $5 a month* / *about $15 a month:* a monthly budget.
  - *Frugal:* 8 a day per provider, a refresh every 3 hours, $2 a month.
  - *No extra limits.*
- **Only while someone is looking** (on by default, the owner's request): a new insight is made only while a home page is open and visible. The page asks `/api/insight?view=1` on load, every 5 minutes, and when its tab becomes visible again; a hidden tab doesn't ask, and the Settings page asks without `view`. So with nobody reading, nothing is spent. Turned off, the server keeps your station's insight fresh around the clock.
- **Fields:** insight refresh (30–360 min), early refreshes per day (0–24), insights for added stations (on/off), Gemini most per day, Claude most per day, and Claude monthly budget in US$ (0 = no limit).
- **Counting:** `Usage` in `insights.py` counts calls per day and Claude's estimated spend per month (tokens × the list prices in `CLAUDE_PRICES`; unknown models are priced high). The counts live in the history database (`meta` key `ai_usage`), so a restart doesn't reset them. Gemini's day ends at midnight Pacific, when Google resets its quota. Claude's day ends at the station's midnight, and its month starts on the 1st (UTC).
- **Provider limits:** when Google answers "quota used up" (HTTP 429 with a per-day quota) the app pauses that Gemini model until midnight Pacific; a per-minute limit pauses it for the retry delay. Anthropic's rate limit pauses that Claude model for its retry time (about 2 minutes). Either way the next model down is tried (see "Roll down on rate limits"); the provider counts as limited only when every model in its roll-down is paused. Model pauses are kept in `Usage` (`block_model`), and a new key clears them; a spend limit or empty credit balance pauses it for 6 hours, then it tries again. Saving a new key, model or provider order lifts a pause right away. Only answered calls count toward the caps, and saving limit settings never triggers a new (paid) insight. While one provider is paused or over its limit, the other one is used. If neither can be used, the card says why.
- **Facts behind the presets (checked 2026-12-06):** Google no longer lists free-tier numbers on its rate-limits page; they're only shown in AI Studio. Limits are per Google Cloud project and per model, and daily quotas reset at midnight Pacific. Since a December 2025 cut, users report about 20 requests a day for Flash models. Anthropic has no free tier. Its lowest regular tier (Start) has a $500 monthly cap and thousands of requests a minute, far above what this app uses, so for Claude, cost is the only real limit.
- `/api/ai-usage` shows today's and this month's counts, the limits, and any pause. The Settings page shows them under "Limits preset".

**How keys are kept:** they are the one exception to "no secrets on the Settings page." The fields are write-only: saved in `secrets.json` next to `settings.json` (owner read/write only, never in `settings.json`), never sent back to the browser (the page only sees "saved, ends …abcd"), and never logged. "Remove saved key" deletes it. `ANTHROPIC_API_KEY` / `GEMINI_API_KEY` in `.env` also work.

**What the model sees** (`build_facts` in `insights.py`): current readings, 1/3/6/12/24-hour pressure change, temperature and wind trend, rain and lightning, the last 24 hours in 3-hour blocks, the model's cloud layers/CAPE/freezing level, the next 48 hours in 3-hour steps, the next 4 days, today's sunrise, sunset and peak UV, the moon phase (`moon_info()`: phase, % lit, days to full and new), and active alerts. Numbers are already in the chosen units so the AI never converts. The persona, level and length are in `system_prompt()`.

**Calls:** Claude through the `anthropic` package at low effort, with Anthropic's server-side fallback if a request is declined (not on Haiku). Gemini over plain HTTPS with the key in a header, never in the URL.

**How often:** while someone is looking (see the limits below), once per station every "Insight refresh" minutes. It refreshes early when the picture changes and the change holds for 10 minutes: the 3-hour pressure tendency band, the wind's compass octant (8 kt or more), lightning, rain, a 50%+ rain chance in the next 12 hours, or 25 kt+ gusts (`signature()`). Early refreshes are at least 15 minutes apart, at most "Early refreshes per day" (default 8). After a failure it retries in 10 minutes and keeps showing the last good text, marked as not refreshed. No calls while the station's newest reading is over 90 minutes old. Added stations only get an insight while someone is viewing them, and only if "Insights for added stations" is on.

**Cost:** see "Limits" above. About 1–2 cents per Opus insight, roughly $5–15 a month at the default; Haiku is well under $1 a month. Billed to the user's own API account. The Settings page shows whether it's working and the last error.

### 5.4 Station METAR (Aviation page)

The Aviation page has a **Station METAR** card that writes a METAR from the Tempest readings. A dropdown picks your station or any added station, and a toggle picks **Last 10 min** or **Last 60 min** (both choices are remembered in the browser).

How it's coded (`app/stationmetar.py`):
- **Ident** is the ⚙ setting "Station METAR ident" (default `TMPS`, any 4 letters/digits). Added stations use `T` plus the last 3 digits of their number.
- **Wind** is the vector average over the window. A gust (the 10-minute peak) is shown when the peak and lull in the last 10 minutes differ by 10 kt or more. If the direction swings 60° or more: `VRB` at 6 kt or less, otherwise a `dddVddd` group. A swing of 180° or more is always `VRB`.
- **Weather**: rain intensity from the last 10 minutes even in 60-minute mode (0.10 in/hr or less is light, over 0.30 heavy; the rate uses the minutes covered, so 5-minute power-save readings work), `GR` for hail. Lightning uses only the last 15 minutes and nautical miles, like FAA automated stations: `TS` within 5 NM, `VCTS` 5–10 NM, `LTG DSNT` (remarks) 10–30 NM.
- **Temperature/dew point** and the **altimeter** are averages over the window.
- **Remarks**: `TEMPEST NO VIS OR SKY SENSOR`, peak wind (over 25 kt), `SLP`, hourly rain `P`, the exact `T` group, and the 3-hour pressure tendency `5appp` (home only).
- **Not included**: visibility and sky cover, because a Tempest has no visibility sensor or ceilometer. It is not an official observation.

Added stations only have readings since the app last started (their past data can't be downloaded with our token), so the card says when it covers less time than asked.

---

## 6. Settings

There are two places to change settings:

**1. The ⚙ Settings page (`/settings`): use this for everyday changes.**
It covers the station name, other places (with a city search), airports, magnetic declination, alert levels, refresh rates, the REST budget, the history download length, and the live-feed switches.
- Changes apply right away. A new refresh rate counts from the last refresh. Items tagged **restart** take effect the next time the container starts.
- Edits are saved to `settings.json` next to the history database (on Unraid: `/mnt/user/appdata/weather-dash/settings.json`). They survive restarts and updates, and demo mode and real mode share them.
- **A saved edit keeps winning over `.env`.** If you later change the same item in `.env`, nothing happens until you click "Reset to default" on the Settings page. Reset goes back to the `.env` value.
- Only the **owner** can open the Settings page. See [6.1](#61-visitors-and-sign-in).

**2. The `.env` file (or the Unraid template): for secrets and startup-only items.**
This sets the starting value for everything above, plus these items, which are **not** on the Settings page on purpose:

| Setting | Why it's only in `.env` |
|---|---|
| `TEMPEST_TOKEN` | It's a secret. It must never appear on a web page. |
| `ANTHROPIC_API_KEY`, `GEMINI_API_KEY` | Optional. Usually typed on the Settings page instead (write-only fields, see [5.7](#57-ai-insight-home-page)). |
| `TEMPEST_STATION_ID` | Picks the station at startup |
| `TZ` | Decides where "midnight" falls for daily totals. Changing it mid-history would mix days. |
| `DB_PATH`, `PORT` | Where files live and which port to use; Docker needs these before the app starts |
| `SETTINGS_PASSWORD` | Optional starting admin password. A password set on the Settings page replaces it. |
| `DEMO_MODE`, `DEMO_WEATHER` | Testing only |

The full list with comments is in `.env.example`. The real token is also stored as a GitHub Actions secret named `Tempest_token`, but the home server can't read that, so it needs its own copy in `.env`.

**Rule:** any new setting a user might want to change must be added to `FIELDS` in `app/settings_store.py` so it shows on the Settings page (see the how-to below).

### 6.1 Visitors and sign-in

The dashboard can be shared with anyone who has the link. There are two kinds of people:

- **The owner.** Can open ⚙ Settings, change anything, install updates, and ask the AI for a new insight. You are the owner when **either**
  - you're on the **home network** and "Trust my home network" is on (the default), **or**
  - you **signed in** with the admin password at `/signin`. The browser then stays signed in for "Stay signed in (days)" (30 by default).
- **Visitors** (everyone else). They see Home, Aviation and Compare, read-only. The ⚙ link is hidden, and `/settings` shows the sign-in page.

What visitors **can't** do (the server refuses it, it isn't just hidden): see or change settings, check or install updates, search cities or stations, see AI usage or model lists, make a new AI insight, or see your station and device numbers or the server's error messages.

**The AI and visitors.** A visitor's page view never makes a new AI call. Visitors see the forecaster's take only while it is newer than "Visitors see insights up to (hours old)" (12 by default); after that the card is hidden for them. So with "Only while someone is looking" on, the card stays fresh for visitors only while you (the owner) have a home page open. The owner's **Make a new insight now** button is on the Settings page next to "Show the AI forecaster".

**The admin password.** Set it on the Settings page under **Visitors & sign-in** (8 to 200 characters). Only a salted hash (PBKDF2) is saved, in `auth.json` next to the history database, with the key that signs sign-in cookies. Changing the password signs out every other browser. Five wrong tries from one address lock that address out for 15 minutes; past 30 wrong tries in all, every try is slowed down (never blocked, so a stranger can't lock you out). `SETTINGS_PASSWORD` in `.env` still works as a starting password. Forgot it? Remove `auth.json` from the data folder (and, if "Trust my home network" is off, its line in `settings.json`), restart, and set a new one from home.

**How "home network" is decided** (`security.from_home()`): all three must be true:
1. the request comes from a private address (`192.168.x.x`, `10.x`, `172.16–31.x`, or the server itself);
2. it has **no** proxy or tunnel headers (`X-Forwarded-For`, `CF-Connecting-IP`, `Forwarded`, `X-Real-IP` and similar), and it doesn't come from an address that has **ever** sent them since the app started. A tunnel like Cloudflare Tunnel runs inside your network, so its requests come from a private address, but it always adds these headers, so its visitors stay visitors;
3. the address in the browser looks local (an IP address, `localhost`, a one-word name like `tower`, or a name ending in `.local`, `.lan`, `.home`, `.home.arpa`, `.internal`, `.localdomain`). This blocks "DNS rebinding", where a website points its own name at your server.

Also, a request that the browser marks as coming from **another website** (`Sec-Fetch-Site: cross-site`) is always treated as a visitor, so a web page you open at home can't use your owner rights.

**If you're at home but the dashboard calls you a visitor,** you're probably reaching it through a reverse proxy (Nginx Proxy Manager, Traefik), a dotted name like `wx.mydomain.com`, or an IPv6 address. Open it by the server's own address, `http://<server-ip>:<port>`, or sign in with the password.

Turning "Trust my home network" off makes everyone, even at home, sign in with the password. You must set a password first.

**Other protections** (all in `guard()` in `main.py`):
- Every change (`POST`/`PUT` to `/api/...`) must be JSON from the dashboard's own pages: other websites open in the same browser can't change settings or restart the server.
- Visitors get at most "Visitor request limit (per minute)" API requests per address (240 by default) and 4 live-update connections per address (100 in all).
- Every page has safety headers: a Content Security Policy (only our own scripts run), no framing by other sites, no content sniffing.
- The automatic API docs (`/docs`, `/openapi.json`) are turned off.

---

## 7. Running and deploying

**On Unraid (the normal way): an Unraid template.** Since 2026-12-06 the owner's container is managed by Unraid's Docker page (not the command line), so it shows a version, has an autostart switch, and every setting can be changed with **Edit**.
1. The image is `ghcr.io/zeke13z/weather-dash:latest`, built by GitHub on every push to `main`. The package must be **public** (GitHub → Packages → weather-dash → Package settings → Change visibility) so Unraid can download it without a login. It holds no secrets.
2. Copy `unraid/weather-dash.xml` to `/boot/config/plugins/dockerMan/templates-user/my-weather-dash.xml`, then **Docker → Add Container → Template: weather-dash**. Fill in the Tempest token (a masked field), the web port (use another, such as `8765`, if 8080 is taken) and the time zone. Data = `/mnt/user/appdata/weather-dash`. Network is host (needed for the hub's UDP broadcasts).
3. Less common options can go in `/mnt/user/appdata/weather-dash/.env` (the "Extra settings file", `ENV_FILE=/data/.env`); template values win over it. Almost everything else is on the app's own ⚙ Settings page.
4. Open `http://<server-ip>:<PORT>` or click **WebUI** on the Docker page.
5. Moving an existing command-line setup: `unraid/install-template.sh` writes the template from `weather-dash-src/.env` (token, port, time zone, cities, airports; the token is never printed) and copies the other `.env` lines to `/data/.env`. Then stop and remove the old container and **Add Container → weather-dash → Apply**. Turn **Autostart** on. The owner's server was moved this way on 2026-12-06; the history and settings in `/mnt/user/appdata/weather-dash` were kept.

**The old way (command line):** `/mnt/user/appdata/weather-dash-src` + `./update.sh` builds a local image and runs it with plain `docker`. Unraid shows such a container as "3rd Party" and can't edit it, so don't mix the two: if you switch, stop and remove the old container first (the data folder stays).

**To update (the easy way, works from a phone):** the container updates itself. Every time it **starts or restarts**, `launcher.py` asks GitHub for the newest commit on `main`, downloads it to `/data/code/<commit>/` and runs it. So after a change is merged, either:
- press **⚙ Settings → Software version → Check for updates → Install update and restart** (the page reloads in about a minute), or
- restart the `weather-dash` container from the Unraid Docker page.

It does **not** check on a timer; the owner asked for updates only when they trigger them. Turn it off with the "Update when the container starts" setting (or `AUTO_UPDATE=false`).

Safety net: a new version is "pending" until it has run for 60 seconds or shuts down cleanly (`app/updates.py` then marks it "good"). If the container starts again while a version is still pending (it crashed), the launcher marks that commit "bad", goes back to the last good version, and won't try it again unless someone presses "Install update" for it. State lives in `/data/code/state.json`. The two newest good versions are kept.

**When the image itself must change:** only when `Dockerfile`, `launcher.py` or the base image change, because those are baked into the image. With the template, GitHub rebuilds the image and the Docker page shows **update ready**: click it. (With the old command-line setup, run `./update.sh`.) Changed Python packages (`requirements.txt`) are installed by the launcher at start (and put back on a rollback). The launcher only accepts versions that contain `app/updates.py`, so it can never update itself into a copy that can't update. The container needs a restart policy (`--restart unless-stopped`; `update.sh`, Compose and the Unraid template all set it) or the update button leaves it stopped. `./update.sh` = `git pull` + rebuild + recreate: `cd /mnt/user/appdata/weather-dash-src && ./update.sh`.

### 7.1 Before putting it on the internet

Nothing in the app opens it to the internet; that's a separate step. What the app expects:
- **Use a tunnel or reverse proxy that adds HTTPS**, such as Cloudflare Tunnel. Don't forward a router port straight to the app: there's no HTTPS, so the admin password would cross the internet unencrypted.
- **The proxy must add `X-Forwarded-For`.** Cloudflare Tunnel, Caddy, Traefik and Nginx Proxy Manager do by default. **Plain nginx does not**: add `proxy_set_header X-Forwarded-For $proxy_add_x_forwarded_for;` and `proxy_set_header X-Forwarded-Proto $scheme;`. Without it, every visitor would look like they're on your home network and get owner rights. Raw TCP tunnels (`ssh -R`, frp, ngrok tcp) and a router port-forward through Docker's bridge network can't add it: with those, turn "Trust my home network" **off**. (The Unraid template uses host networking, so a plain port-forward keeps the visitor's real address, but use a tunnel with HTTPS anyway.)
- Rate limits count a visitor by the **last** `X-Forwarded-For` entry, the one your own proxy added. IPv6 visitors are counted per /64 block.
- **Set an admin password first**, then check from a phone on mobile data (not Wi-Fi) that the ⚙ link is gone and `/settings` asks for the password.
- The sign-in cookie is marked `Secure` when the proxy says the page is HTTPS (`X-Forwarded-Proto: https`).
- Tailscale addresses (`100.x.x.x`) count as visitors; sign in with the password there.

**With Docker Compose** (if installed): `docker compose up -d --build` does the same thing using `docker-compose.yml`.

**Other options:**
- **Prebuilt image:** GitHub builds `ghcr.io/zeke13z/weather-dash:latest` on every push to `main` (`.github/workflows/docker.yml`). The Unraid template is `unraid/weather-dash.xml`.
- **Run locally:** `pip install -r requirements.txt`, then `uvicorn app.main:app --port 8080`.

History is saved to `/data/weather.db` inside the container, which is the `DATA_DIR` folder on the server. Demo mode uses a separate `weather.demo.db`.

---

## 8. Testing

- Run `python -m pytest -q`. `tests/test_security.py` covers visitor mode, sign-in, the cross-site and rate limits, and the safety headers. The other tests cover the formulas, METAR decoding, crosswinds, data shaping, alerts, backfill resume, the rate limiter, UDP filtering, and settings checks/saving/reset.
- To check the pages: run with no token (demo mode), open all three pages (Home, Aviation, Settings), and look at the browser console for errors. `DEMO_WEATHER=storm` shows rain, gusts and lightning.
- When you add a formula or fix a bug, add a test for it in `tests/test_core.py`.

---

## 9. How-to recipes

**Add a city to the home page**
1. Open ⚙ Settings, go to "Other places", type the city name, and pick it from the list.
2. Click "Save changes." It shows up within a few seconds.

**Add an airport**
1. Open ⚙ Settings, go to "Airports", type the ICAO code (like `KADS`), and press Enter. Then save.
2. Position and elevation come from its METAR automatically.
3. Optional, for runway crosswinds (code change): add it to `KNOWN_AIRPORTS` in `app/config.py` with its runways.

**Change an alert threshold**
Open ⚙ Settings, go to "Alerts", change the number, and save.

**Add a new user-changeable setting (code)**
1. Add the field to the `Settings` class in `app/config.py`, with an environment variable for its default.
2. Add an entry to `FIELDS` in `app/settings_store.py` with a label, group, type, limits, help text, and `live`.
3. If it can apply without a restart, handle it in `Service.apply_settings()` (`app/service.py`). Anything read on every loop already updates on its own.
4. Add it to `.env.example` and to [section 6](#6-settings). The Settings page shows it automatically.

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

- **Lightning has no direction.** The Tempest sensor reports distance only, so the map draws rings, not dots.
- **The GHCR image must stay public.** The Unraid template pulls `ghcr.io/zeke13z/weather-dash` without logging in. If the package is ever made private, run `docker login ghcr.io` on the server first.
- **Visitors can read everything on the three dashboard pages,** including history and the map at your station's (Tempest-obfuscated) location. Only Settings and the actions in [6.1](#61-visitors-and-sign-in) are locked.
- **No HTTPS in the app itself.** Put a tunnel or proxy that adds HTTPS in front before sharing it outside the home ([7.1](#71-before-putting-it-on-the-internet)).
- **Self-update trusts GitHub `main`.** Whatever is merged to `main` runs on the server at the next restart. Only merge reviewed code. Checking and installing updates are owner only. A planned restart (the buttons, the Unraid Docker page, `docker restart`) marks the running version good; only a start that never shut down cleanly counts as a crash.
- **Added stations' history starts when they're added.** Their readings are saved from then on (in `peers/<number>.db`), but Tempest won't share their past. Their forecast is Open-Meteo's, not Tempest's, because Tempest only shares forecasts with a station's owner. Pressure is shown as altimeter setting so stations at different heights compare fairly.
- **Time zones.** Pages use the browser's time zone, which is fine at home. Viewing from another time zone shifts the labels.

---

## 11. Future ideas

Ideas that fit this project. Agents: add new ones here, and suggest them to the owner when they're relevant. Mark one **(proposed)** once suggested, and move it to the change log once built.

| Idea | What it gives | Effort |
|---|---|---|
| **Easy link with HTTPS** (proposed) | A Cloudflare Tunnel (free) to a short name on the owner's domain, with HTTPS. The app is ready for it ([7.1](#71-before-putting-it-on-the-internet)). | Small |
| **Visitor page choices** (proposed) | Settings switches for what visitors see: hide Aviation or Compare, hide the map, or a simpler "visitor" home page. | Small |
| Sign-in alerts | A note on the Settings page (or a notification) after repeated wrong passwords, with the addresses. | Small |
| **Storm approach tracker** (proposed) | Uses the trend in Tempest's lightning distances to say "storm approaching at ~15 mph, about 20 min out" or "moving away." Uses only data we already have. | Small |
| **Go/no-go card** (proposed) | Personal minimums (max crosswind, min ceiling, max density altitude) compared with each airport's METAR and TAF, shown as a green/yellow/red card. | Small–medium |
| **Wall display / kiosk mode** (proposed) | A `/kiosk` page for a tablet or TV: big text, auto-cycling panels, dims at night. Good for the kitchen. | Medium |
| **Phone app + push alerts** (proposed) | Install to the phone's home screen (PWA) and get lightning, freeze and wind alerts as notifications. Needs HTTPS (e.g. Tailscale). | Medium |
| Ask the forecaster | A question box under the AI insight ("Will it rain on the drive home?") answered from the same snapshot. | Small |
| AI aviation brief | The same AI, on the Aviation page, reading the METARs and TAFs for KF46/KDAL/KDFW plus the station trends: a two-line pilot brief. | Small |
| Daily morning brief | One-line "what to wear / need an umbrella?" for the day, on the home page, plus an optional notification. | Small |
| Forecast scorecard | Compares past forecasts with what the station actually recorded, to show how much to trust them. | Medium |
| Garden & yard | Frost risk, rain this week vs. normal, evapotranspiration, and a "water the lawn?" hint. | Medium |
| Sensor health | Battery voltage trend, "station offline" alert, and temperature/pressure checks against KDAL/KDFW to spot sensor drift. | Small |
| Home Assistant / MQTT | Publish station data so smart-home automations can use it. | Small |
| Real lightning map | A lightning network feed with actual strike locations (most need an API key or license). | Medium |
| Compare history | Save the other stations' readings too, so the Compare page can say "warmer than you 8 of the last 10 days" and chart them together. | Medium |
| Yearly climate report and CSV export | A one-page year summary, plus a download of the history. | Small |

---

## 12. Change log

Newest first. **Add an entry for every push to `main`** (see the rules below).

### 2026-12-11 · Visitors and owner sign-in
- **Visitor mode:** anyone with the link gets a read-only dashboard. Settings, updates, AI usage and every change are owner only, checked on the server. See [6.1](#61-visitors-and-sign-in).
- **Owner sign-in:** the home network counts as the owner ("Trust my home network"); elsewhere, sign in at `/signin` with an admin password set on the Settings page (hashed in `auth.json`). Replaces the old "settings password" box on the save bar.
- **AI for visitors:** shown only when newer than 12 hours (a setting); a visitor never makes a new AI call. New owner button: **Make a new insight now**.
- **Security review fixes:** cross-site change protection (JSON + same-origin), visitor rate limit and live-connection cap, password-guess limit, Content Security Policy and other safety headers, API docs turned off, station/device numbers and server errors hidden from visitors, DNS-rebinding check. New settings group **Visitors & sign-in**. Notes for a future tunnel: [7.1](#71-before-putting-it-on-the-internet).

### 2026-12-06 · Design notes
- Added [DESIGN_NOTES.md](DESIGN_NOTES.md): the owner's preferences, why the code and deployment are shaped this way, and traps to avoid. Keep it current like this guide (rule 10).
- Removed two stale entries from Known gaps (the app now runs against the real APIs, and the image is public).

### 2026-12-06 · Claude session links removed
- Every commit message on `main` was rewritten to drop `Claude-Session:` links, and PR descriptions were cleaned. New rule: never add them again (rule 9).

### 2026-12-06 · Privacy sweep
- Removed personal details from the repo: the home server's LAN address, the owner's and family members' names in the guide, and a real nearby station number in tests and examples (now `123456`). No tokens, keys or emails were ever committed. Keep it that way: examples use made-up station numbers and `<server-ip>`.

### 2026-12-06 · Unraid template
- weather-dash now runs from an **Unraid template** (`unraid/weather-dash.xml`) instead of the command line, so the Docker page shows its version and autostart and can edit it. The template gained "Auto update" and "Extra settings file" (`/data/.env`) fields. See [7](#7-running-and-deploying).

### 2026-12-06 · Gemini 4 Hydrogen by default
- **Professor's notes on the history charts:** under Temperature & dew point, Sea-level pressure, Wind and Rain, the forecaster reads the last 7 days and 24 hours and explains what the trend means for today, the next 3 days and the week. Same AI call; on/off and sentence count in Settings.
- The default Gemini model is now **Gemini 4 Hydrogen**, the cheapest Gemini 4 and the only one with a free tier (about 1 cent an insight on the paid tier). All four Gemini 4 models are in the built-in list.
- Roll-down ranks Gemini 4 by price (Argon/Carbon, then Neon, then Hydrogen), so picking Hydrogen never rolls up to a pricier Neon.
- Gemini is asked to think at a **low** level (`thinkingConfig.thinkingLevel`), like Claude's low effort, since thinking is billed as output. A model that refuses the setting is asked again without it.

### 2026-12-06 · AI limits and presets
- **Roll down on rate limits:** the picked model is tried first; when it hits a rate limit or daily quota, the next lower model of the same AI answers, and the top one comes back when its quota resets. Gemini 4 Argon added to the built-in Gemini list (model lists re-checked). The Settings page now names Gemini models on the key that can't be used for text answers.
- The forecaster's length is now **whole-number sentence counts**: main explanation, today's outlook, 3-day outlook, and each tile note. New **Gemini paid tier** limits preset.
- The forecaster's card adds a **Today** and **Next 3 days** outlook, and a short "professor's note" appears on each weather tile (what the reading means, or a fun fact when nothing's happening). Both are settings, and both come in the same AI call.
- New ⚙ Settings → **AI limits** group: per-day caps for Gemini and Claude, a Claude monthly budget, early refreshes per day, and on/off for added stations' insights. Presets fill them in, including **Gemini free tier**. See [5.7](#57-ai-insight-home-page).
- "Only while someone is looking" (on by default): the AI is asked only while a home page is open and visible, so nothing is spent when nobody's reading.
- When Google or Anthropic says a quota is used up, the app pauses that provider until it resets and uses the other one. Usage shows on the Settings page.

### 2026-12-06 · AI weather insight
- New "Forecaster's take" card on the home page: a meteorology professor (Claude or Gemini) explains what's changing and what it means for the next 6–72 hours. Keys are entered on the Settings page (write-only, stored in `secrets.json`). See [5.7](#57-ai-insight-home-page).
- Every part is a setting: show/hide, which AI, model dropdowns filled live from Anthropic and Google (a retired model is flagged and replaced), explanation level (100 to 200-level and others), length and refresh. New rule 8: re-check the built-in model lists on every update.
- Adds the `anthropic` Python package; the container installs it on its next start.

### 2026-12-06 · Station picker in the top bar, Wind trace
- The station dropdown moved from the home page hero to the top bar of Home, Aviation and Compare, and the page links keep the chosen station. Aviation now follows it (surface, wind rose, trends, Station METAR). See [5.5](#55-station-switcher-units-and-map).
- New **Wind trace** on the home page: a hodograph of the last 1–5 minutes of wind. See [5.6](#56-wind-trace-home-page).

### 2026-12-06 · Every station on the home page, units and map background
- Home page station switcher: any added station can be shown the same way as yours (`/?station=<number>`). Each added station now keeps its own history from the day it was added. See [5.5](#55-station-switcher-units-and-map).
- Added stations can be renamed on the Settings page.
- New **Units** settings (temperature, wind, pressure, rain, distance, heights), used on every page, in alerts and in the summary. Env vars `UNITS_TEMP`, `UNITS_WIND`, `UNITS_PRESSURE`, `UNITS_RAIN`, `UNITS_DISTANCE`, `UNITS_ALTITUDE`.
- New **Map background** setting (`MAP_BASE`) with key-free maps, plus a switcher on the map.

### 2026-12-06 · Station METAR on the Aviation page
- New **Station METAR** card: a METAR coded from your station's readings, or any added station's, over the last 10 or 60 minutes. See [5.4](#54-station-metar-aviation-page).
- New ⚙ setting "Station METAR ident" (`METAR_IDENT`, default `TMPS`).
- New endpoint `/api/station-metar`.

### 2026-12-06 · Self-updating container
- The container now starts through `launcher.py`, which downloads the newest `main` from GitHub on every start or restart and rolls back a version that crashes before it has run for a minute.
- ⚙ Settings has a new **Software version** panel: shows the running version, **Check for updates** lists what's new, **Install update and restart** applies it. Also a "Update when the container starts" setting (`AUTO_UPDATE`).
- No timer: updates happen only on a restart or the button, as the owner asked. `./update.sh` is only needed when the `Dockerfile` or `launcher.py` change.

### 2026-12-06 · Compare weather with other Tempest stations
- New ⚙ setting "Other Tempest stations": add public stations by number or tempestwx.com link. The lookup fills in the name and location.
- New **Compare** page (`/compare`, in the top nav): cards, a comfort score, a "nicest weather right now" pick, and a side-by-side table. See [5.3](#53-compare-page).
- Live readings come from a second Tempest WebSocket that listens to the other stations' devices. Our own WebSocket now ignores messages from any device but ours.
- `TEMPEST_STATIONS` env var (comma-separated numbers) sets the starting list.

### 2026-12-06 · First real deploy on Unraid
- Added `update.sh`: pull, rebuild and restart with plain `docker` (Unraid has no Compose). Deploy docs now use it.
- Wind tile: the big dial and "Now (3 s)" follow the live 3-second wind, and a separate "1-min avg" row matches the headline. Before, the headline (1-minute average) and the tile (3-second wind) could show opposite directions in light air with no labels saying why.

### 2026-11-30 · Settings page and guide rules
- Added the ⚙ **Settings page** (`/settings`): edit the station name, places (with city search), airports, alerts, refresh rates and feeds in the browser. Edits are saved to `settings.json` and survive restarts. Optional `SETTINGS_PASSWORD`.
- New code: `app/settings_store.py`, `static/settings.html`, `static/js/settings.js`, and the `/api/settings` and `/api/geocode` endpoints. Refresh loops wake up when their interval changes.
- Guide: added the Glossary and the Future ideas list. Documentation is now required for changes that matter to users or future agents, rather than every push. A Fable 5.2 review found 8 bugs in the first version; all were fixed before merge.

### 2026-11-30 · Project guide added
- Added this guide (`docs/PROJECT_GUIDE.md`), plus `CLAUDE.md` and `AGENTS.md`, which point agents here.

### 2026-11-30 · First release (PR #1)
- Built the whole app: backend, both pages, 3D sky, map, history, alerts, demo mode, Docker, Unraid template and GHCR workflow.
- A code review found 10 bugs, all fixed before merge. They included: the token showing in logs, a history download that didn't resume, a burst in the rate limiter, METARs wiped by one failed request, unknown airports treated as sea level, a broken sleet icon, and slow full-history queries on every page load.

---

## Rules for every change

Every agent or person who changes this repo must follow these:

1. **Document anything that matters.** If a change affects what the user sees or does, or something the next agent needs to understand (a new file, setting, endpoint, data source, design decision or behavior), update the matching section of this guide **in the same commit or PR**. For example, code design goes under [2. Code](#2-code). Small fixes that change nothing for the user or the next agent (typos, tweaks, refactors with the same behavior) don't need an entry.
2. **Log it.** For every documented change, add a change log entry in [section 12](#12-change-log): the date, a short title, and 1 to 3 plain-language bullets.
3. **Settings belong on the Settings page.** Anything a user might want to change must be editable on the ⚙ Settings page (see [section 6](#6-settings)), not only in `.env`. Secrets are the exception, except user-owned API keys, which go in write-only `secret` fields (see [5.7](#57-ai-insight-home-page)).
4. **Keep the idea list going.** When you spot a useful related idea, add it to [11. Future ideas](#11-future-ideas) and suggest it to the owner.
5. **Write plainly.** Assume a high school graduate is reading: short sentences, explain jargon the first time, and give steps as numbered lists.
6. **Keep it short.** Link to files instead of pasting code.
7. **No secrets.** Never put tokens or passwords in this file or anywhere in the repo.
8. **Check the AI model lists on every update.** The Settings page gets its model lists live from Anthropic and Google, but `CLAUDE_MODELS` and `GEMINI_MODELS` in `app/insights.py` are the built-in backup. On every update, compare them with the providers' current model pages, add new models, remove retired ones, and update the "Last checked" date in that file (the owner's request, 2026-12-06).
9. **No Claude session links.** Commits, PR descriptions and comments must not contain `Claude-Session:` trailers or claude.ai session/project links. The repo is public and those links are private. (Removed from all history on 2026-12-06 at the owner's request.)
10. **Keep the design notes.** When you make a decision the code can't explain, learn an owner preference, or hit a trap the next person would hit, add a short dated note to [DESIGN_NOTES.md](DESIGN_NOTES.md). Remove notes that stop being true.
