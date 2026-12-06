# weather-dash

A locally hosted dashboard for a Tempest weather station. It shows a live 3D sky driven by the station's real readings, a forecast that's easy to read at a glance, long-term history and records, and a second page with aviation detail.

- **Home page** (`/`): current conditions over a 3D scene, a plain-English summary, 3/7/10-day outlook, next 24 hours, other cities (Coppell, TX by default), radar + lightning map, history charts (24 h to 1 yr), and station records.
- **Any station on the home page**: a dropdown switches the home page to any added Tempest station, shown the same way as yours. Units (°F/°C, kt/mph/km/h/m/s, inHg/hPa, in/mm, …) are set once on the Settings page and used for every station.
- **Compare page** (`/compare`): your station next to other public Tempest stations you add (by number or tempestwx.com link), with a "nicest weather right now" score and a side-by-side table.
- **Aviation page** (`/aviation`): altimeter, pressure and density altitude, dew point spread, estimated cloud base, 1/3/6/12/24 h pressure tendency, wind rose, model Skew-T and winds/temps aloft, plus METAR, TAF, flight category and runway crosswinds for KF46, KDAL and KDFW. A **Station METAR** coded from your own station's readings (or an added station's) over the last 10 or 60 minutes.
- **Units**: °F, knots, inHg, feet, statute miles.
- **Alerts**: lightning within 10 SM, freezing (now or forecast), high wind, and active NWS alerts for your location.
- **Themes**: Auto (light while the sun is up, dark after civil twilight), Light or Dark.
- **Settings page** (`/settings`, the ⚙ link): change places, airports, alert levels and refresh rates in the browser, with no file editing. Most changes apply right away; a few marked "restart" apply the next time the container starts.

## Where the data comes from

| Source | What it gives us | Limits / cost |
|---|---|---|
| Tempest WebSocket | 1-minute observations, 3-second wind, lightning strikes and rain-start events, pushed as they happen. Also live readings from the other stations on the Compare page. | 10 connections per user. We use 1, or 2 with Compare stations. |
| Tempest hub UDP (port 50222) | The same data straight from the hub on your LAN, with no internet needed | None. Needs host networking. |
| Tempest REST | Station discovery, history backfill, `better_forecast` (10-day forecast tuned to your station), and a fallback for observations | About 100 requests/min per user. The app caps itself at 90/min. |
| Open-Meteo | Other cities, airport model data, cloud layers, CAPE/LI, and a model sounding for the Skew-T | Free, no key |
| aviationweather.gov | METAR and TAF | Free, no key |
| api.weather.gov | NWS watches and warnings | Free, no key |
| RainViewer | Radar tiles (loaded by your browser) | Free, no key |

**How often it refreshes:** the Tempest sensor only produces one full observation per minute, so polling faster would just return the same data. Live data arrives by push instead (WebSocket and UDP), including wind every 3 seconds and lightning the moment it's detected. The REST API is only polled when push goes quiet, so normal running uses about 1 REST call every 5 minutes (for the forecast). That leaves almost all of the budget for the first-run history download, which the shared rate limiter paces under the cap.

### What's accurate in the 3D scene

- The sun and moon are placed for your station's latitude, longitude and the current time, and the moon shows its real phase. The sky color comes from the Preetham atmospheric scattering model.
- Daytime cloud cover is measured: the station's solar radiation is compared with a clear-sky model (Haurwitz), then inverted with Kasten–Czeplak. At night the model's cloud cover is used. Cloud base comes from the temperature/dew point spread (LCL).
- The windsock follows the 3-second rapid wind. It's FAA-style, fully extended at 15 kt. Clouds drift downwind.
- Rain density follows the measured rain rate, and it switches to snow at 34 °F or below. Lightning bolts appear on real strike events at the reported distance. Tempest doesn't report a bearing, so the bolt's direction is random.
- Fog appears when the spread is 2 °F or less with RH of 96% or more. Haze is based on visibility (Koschmieder).
- The camera looks south. Add `?at=17:15` to the URL to preview the sky at another time of day.

## Setup

### 1. Get a Tempest token

Go to tempestwx.com, then **Settings → Data Authorizations → Create Token**. Keep the token private.

> The token in this repo's GitHub Actions secret (`Tempest_token`) can't be read by a container on your server. Give the token to the container directly, as shown below. It is never committed.

### 2a. Unraid template (recommended)

On every push to `main`, `.github/workflows/docker.yml` publishes `ghcr.io/zeke13z/weather-dash:latest`. The package must be public (GitHub → Packages → weather-dash → Package settings → Change visibility) so Unraid can download it. Copy `unraid/weather-dash.xml` to `/boot/config/plugins/dockerMan/templates-user/my-weather-dash.xml`, then go to **Docker → Add Container**, choose the template, and paste your token into the masked *Tempest token* field. Set the web port if 8080 is taken. Unraid then shows the version, the autostart switch and **update ready** when a new image is built, and the container still pulls the newest app code from GitHub on every start.

### 2b. Unraid from the command line (`./update.sh`)

Unraid shows a container made this way as "3rd Party": no version, no autostart switch, no Edit. Prefer the template above.

From the Unraid terminal:

```bash
cd /mnt/user/appdata
git clone https://github.com/Zeke13z/weather-dash.git weather-dash-src
cd weather-dash-src
cp .env.example .env
nano .env                       # paste TEMPEST_TOKEN=..., adjust CITIES/AIRPORTS if you like
./update.sh                     # builds the image and starts the container
```

Open `http://<unraid-ip>:8080` (or the `PORT` you set in `.env` if 8080 is taken). To update later:

```bash
cd /mnt/user/appdata/weather-dash-src && ./update.sh
```

After that, the container **updates itself**: every start or restart pulls the newest version from GitHub. From a phone, open ⚙ Settings → **Check for updates** → **Install update and restart**, or restart the container on the Unraid Docker page. `./update.sh` is only needed when the `Dockerfile` or `launcher.py` change. Turn self-updates off with `AUTO_UPDATE=false` or the setting on the Settings page.

`update.sh` uses plain `docker`, because stock Unraid doesn't include Compose. History goes to `/mnt/user/appdata/weather-dash` (set `DATA_DIR` in `.env` to change it). If you have the *Docker Compose Manager* plugin, `docker compose up -d --build` works too.

### 2c. Anywhere else

```bash
docker run -d --name weather-dash --network host \
  -e TEMPEST_TOKEN=your-token -v weather-dash-data:/data weather-dash:local
# or without Docker:
pip install -r requirements.txt
cp .env.example .env   # add your token
uvicorn app.main:app --host 0.0.0.0 --port 8080
```

### Demo mode

With no token, the app runs on a simulated station so you can see everything working. Set `DEMO_WEATHER=storm` to watch rain, gusts and lightning.

## Settings

Everyday settings can be changed on the ⚙ **Settings page** in the browser. Those edits are saved and survive restarts. The values below are the starting defaults, set as environment variables in `.env` or the Unraid template. The token and a few startup-only items (`TZ`, `PORT`) can only be set there. See `.env.example` for the full list. The main ones:

| Variable | Default | |
|---|---|---|
| `TEMPEST_TOKEN` | (none) | Required for real data |
| `TEMPEST_STATION_ID` | first station | If your token sees more than one |
| `CITIES` | `Coppell, TX:32.9546:-97.0150` | `Name:lat:lon;Name:lat:lon` |
| `TEMPEST_STATIONS` | (none) | Other public Tempest stations to compare, e.g. `230220,12345` (or add them on the Settings page) |
| `AIRPORTS` | `KF46,KDAL,KDFW` | Known runways are built in for these three |
| `UNITS_TEMP` / `UNITS_WIND` / `UNITS_PRESSURE` / `UNITS_RAIN` / `UNITS_DISTANCE` / `UNITS_ALTITUDE` | `F` / `kt` / `inHg` / `in` / `SM` / `ft` | Display units (also on the Settings page). Options: `C`; `mph`, `km/h`, `m/s`; `hPa`, `mmHg`; `mm`; `mi`, `km`, `NM`; `m` |
| `MAP_BASE` | `auto` | Map background: `auto` (CARTO), `osm`, `satellite`, `topo`, `esri-gray`, `esri-dark`. None need an API key. |
| `METAR_IDENT` | `TMPS` | 4-character ident used in the Station METAR |
| `AI_PROVIDER` | `claude-first` | AI insight: `claude-first`, `gemini-first`, `claude` or `gemini`. `AI_SHOW=false` hides the card and stops calls |
| `ANTHROPIC_API_KEY`, `GEMINI_API_KEY` | (blank) | Optional. Easier: paste them on the ⚙ Settings page (write-only, kept in `secrets.json`) |
| `AI_GEMINI_DAILY_MAX`, `AI_CLAUDE_DAILY_MAX`, `AI_CLAUDE_MONTHLY_USD`, `AI_EARLY_MAX`, `AI_PEERS` | `0`, `0`, `0`, `8`, `true` | AI limits (0 = none). Settings > AI limits has presets, including the Gemini free tier |
| `AI_CLAUDE_MODEL`, `AI_GEMINI_MODEL`, `AI_REFRESH_MINUTES` | `claude-opus-5-5`, `gemini-4-hydrogen`, `60` | AI insight model and refresh |
| `BACKFILL_DAYS` | `365` | History downloaded on first start, 1 call per day |
| `ALERT_LIGHTNING_SM` / `ALERT_GUST_KT` / `ALERT_FREEZE_F` | 10 / 30 / 32 | Alert thresholds |
| `TEMPEST_USE_UDP` | `true` | Needs `network_mode: host` |
| `AUTO_UPDATE` | `true` | Download the newest version from GitHub when the container starts |

## History

Every observation (1 per minute) is stored in SQLite at `/data/weather.db`, about 30 MB per year. Daily highs and lows, rain totals and all-time records are computed from it. "On this day" fills in once you have more than a year of data. Back up `/mnt/user/appdata/weather-dash` with the rest of your appdata.

## Development

Working on the code (human or AI)? Start with [docs/PROJECT_GUIDE.md](docs/PROJECT_GUIDE.md), the master guide to every part of the project, and keep it updated with each change.

```bash
pip install -r requirements.txt pytest
python -m pytest -q          # meteorology + data shaping tests
uvicorn app.main:app --reload --port 8080
```

The backend is `app/` (FastAPI). `service.py` holds the live state and the polling loops, `tempest.py` the Tempest clients, `external.py` Open-Meteo/AWC/NWS, `wx.py` the formulas, and `db.py` the history. The frontend is plain ES modules in `static/js` with no build step. three.js and Leaflet are vendored in `static/vendor`, so the page doesn't depend on a CDN.

For situational awareness only. Use official sources for flight planning.
