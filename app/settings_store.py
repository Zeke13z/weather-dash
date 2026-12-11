"""Settings that can be changed from the in-app Settings page.

Values start from environment variables / .env (see config.py). Edits made on
the Settings page are saved to settings.json next to the history database
(e.g. /data/settings.json) and win over the environment until reset. The file is
shared by demo and real mode, so settings made while trying the demo carry over.
The Tempest token is deliberately NOT editable here. The AI keys are the one
exception: "secret" fields are write-only. They're saved in secrets.json (owner
read/write only) next to settings.json, and the API never sends them back; the
page only learns whether a key is saved and its last 4 characters.
"""
from __future__ import annotations

import copy
import json
import logging
import math
import os
import re
from pathlib import Path
from typing import Any

from .config import UNIT_CHOICES, Place, Settings
from .insights import LEVELS, LIMIT_PRESET_CHOICES, LIMIT_PRESETS, PROVIDERS
from .peers import MAX_PEERS, clean_entry

# key, label, group, type, extra
#   type: text | int | float | bool | cities | airports | stations | choice | ident | model | secret
#   live: True = applies immediately; False = needs a container restart
FIELDS: list[dict[str, Any]] = [
    {"key": "trust_home_network", "label": "Trust my home network", "group": "Visitors & sign-in", "type": "bool", "live": True,
     "help": "On: anyone using the dashboard from your home Wi-Fi counts as the owner, with no password. Everyone else (a shared link, a tunnel) is a visitor and sees a read-only dashboard. Off: the owner must sign in with the admin password everywhere. Set a password before turning this off."},
    {"key": "admin_session_days", "label": "Stay signed in (days)", "group": "Visitors & sign-in", "type": "int",
     "min": 1, "max": 365, "live": True, "help": "After signing in with the admin password, a browser stays signed in this long."},
    {"key": "visitor_ai_hours", "label": "Visitors see insights up to (hours old)", "group": "Visitors & sign-in", "type": "int",
     "min": 0, "max": 72, "live": True,
     "help": "Visitors see the forecaster's take only while it's newer than this; older, the card is hidden. Visitors never cause a new AI call. 0 = never show it to visitors."},
    {"key": "visitor_requests_per_min", "label": "Visitor request limit (per minute)", "group": "Visitors & sign-in", "type": "int",
     "min": 30, "max": 2000, "live": True,
     "help": "Most data requests one visitor's address may make per minute. A normal page uses well under 100. Stops one visitor from slowing the dashboard for everyone. Doesn't apply to you."},
    {"key": "home_name", "label": "Station name", "group": "Places", "type": "text", "live": True,
     "help": "Shown in the header. Leave as 'Home' to use the name from your Tempest account."},
    {"key": "cities", "label": "Other places", "group": "Places", "type": "cities", "live": True,
     "help": "Cities shown on the home page."},
    {"key": "tempest_stations", "label": "Other Tempest stations", "group": "Places", "type": "stations", "live": True,
     "help": "Public Tempest stations to compare with yours and view on the home page. Paste a station number or a tempestwx.com/station/… link. Click a name to rename it."},
    {"key": "units_temp", "label": "Temperature", "group": "Units", "type": "choice", "live": True,
     "choices": [["F", "°F"], ["C", "°C"]], "help": "Every station is shown in these units, whatever it reports in."},
    {"key": "units_wind", "label": "Wind speed", "group": "Units", "type": "choice", "live": True,
     "choices": [["kt", "knots"], ["mph", "mph"], ["km/h", "km/h"], ["m/s", "m/s"]]},
    {"key": "units_pressure", "label": "Pressure", "group": "Units", "type": "choice", "live": True,
     "choices": [["inHg", "inHg"], ["hPa", "hPa (same as mb)"], ["mmHg", "mmHg"]]},
    {"key": "units_rain", "label": "Rain", "group": "Units", "type": "choice", "live": True,
     "choices": [["in", "inches"], ["mm", "millimeters"]]},
    {"key": "units_distance", "label": "Distance (lightning, visibility)", "group": "Units", "type": "choice", "live": True,
     "choices": [["SM", "statute miles (SM)"], ["mi", "miles"], ["km", "kilometers"], ["NM", "nautical miles"]]},
    {"key": "units_altitude", "label": "Heights (cloud base, density altitude)", "group": "Units", "type": "choice", "live": True,
     "choices": [["ft", "feet"], ["m", "meters"]]},
    {"key": "map_base", "label": "Map background", "group": "Map", "type": "choice", "live": True,
     "choices": [["auto", "Auto: CARTO light/dark (follows the theme)"], ["osm", "OpenStreetMap"],
                 ["satellite", "Satellite (Esri World Imagery)"], ["topo", "Topographic (OpenTopoMap)"],
                 ["esri-gray", "Esri light gray"], ["esri-dark", "Esri dark gray"]],
     "help": "None of these need an API key. Radar, lightning and alerts are drawn on top of whichever you pick."},
    {"key": "ai_show", "label": "Show the AI forecaster", "group": "AI insight", "type": "bool", "live": True,
     "help": "A \"Forecaster's take\" card under the 3D sky: a meteorology professor explains what the data says is changing and what it means for the next 6 to 72 hours. Turning it off also stops all AI calls."},
    {"key": "ai_provider", "label": "Which AI", "group": "AI insight", "type": "choice", "live": True,
     "choices": PROVIDERS, "help": "Needs an API key below. With both keys, the other one is the backup."},
    {"key": "anthropic_api_key", "label": "Anthropic (Claude) API key", "group": "AI insight", "type": "secret", "live": True,
     "help": "From console.anthropic.com > API keys (starts with sk-ant-). A claude.ai subscription can't be used here. Saved on this server only and never shown again."},
    {"key": "gemini_api_key", "label": "Google Gemini API key", "group": "AI insight", "type": "secret", "live": True,
     "help": "From aistudio.google.com > Get API key. Saved on this server only and never shown again."},
    {"key": "ai_claude_model", "label": "Claude model", "group": "AI insight", "type": "model", "provider": "claude", "live": True,
     "help": "The list comes live from Anthropic, so new models show up and retired ones drop off. Rough cost at the hourly default: Opus about 1-2 cents per insight ($5-15 a month), Sonnet about half, Haiku well under $1 a month."},
    {"key": "ai_gemini_model", "label": "Gemini model", "group": "AI insight", "type": "model", "provider": "gemini", "live": True,
     "help": "The list comes live from Google. Gemini 4 Hydrogen (the default) is the cheapest Gemini 4 and the only one with a free tier; Neon costs about twice as much, Carbon and Argon about 2.7 times. gemini-flash-latest always points at Google's newest Flash model."},
    {"key": "ai_model_rolldown", "label": "Roll down on rate limits", "group": "AI insight", "type": "bool", "live": True,
     "help": "Use the model picked above first. When it hits a rate limit or its daily quota, try the next lower model of the same AI (never a pricier one), and go back to the top one once its quota resets. Gemini's free quota is per model, so this gets more insights a day. Off: only the picked model."},
    {"key": "ai_level", "label": "Explanation level", "group": "AI insight", "type": "choice", "live": True,
     "choices": LEVELS, "help": "How the professor explains it, like a college course level."},
    {"key": "ai_sentences", "label": "Sentences: main explanation", "group": "AI insight", "type": "int",
     "min": 1, "max": 10, "live": True, "help": "At most this many sentences for the professor's overall look at the weather."},
    {"key": "ai_today_sentences", "label": "Sentences: today's outlook", "group": "AI insight", "type": "int",
     "min": 1, "max": 6, "live": True, "help": "For the Today part of the outlook."},
    {"key": "ai_3day_sentences", "label": "Sentences: 3-day outlook", "group": "AI insight", "type": "int",
     "min": 1, "max": 8, "live": True, "help": "For the Next 3 days part of the outlook."},
    {"key": "ai_note_sentences", "label": "Sentences: each tile note", "group": "AI insight", "type": "int",
     "min": 1, "max": 5, "live": True, "help": "For each professor's note on the weather tiles. Longer answers cost a little more per call."},
    {"key": "ai_history_notes", "label": "Professor's notes on the history charts", "group": "AI insight", "type": "bool", "live": True,
     "help": "Under the Temperature & dew point, Sea-level pressure, Wind and Rain charts: how the last 7 days and last 24 hours are trending, and what that means for today, the next 3 days and the week ahead. Same AI call; the model also sees the last 7 days and a 7-day forecast, so each call is a bit bigger."},
    {"key": "ai_history_sentences", "label": "Sentences: each history note", "group": "AI insight", "type": "int",
     "min": 1, "max": 6, "live": True, "help": "For each note under the history charts."},
    {"key": "ai_outlook", "label": "Today and 3-day outlook", "group": "AI insight", "type": "bool", "live": True,
     "help": "Adds a short outlook for today and the next 3 days to the forecaster's card."},
    {"key": "ai_tile_notes", "label": "Professor's notes on the tiles", "group": "AI insight", "type": "bool", "live": True,
     "help": "A short note on the Wind, Feels like, Humidity, Pressure, Rain, Lightning, Sun & UV and Moon tiles: what the reading means for the forecast, or a fun fact when nothing much is happening. Comes in the same AI call, so it doesn't add calls (each answer is a bit longer)."},
    {"key": "ai_limit_preset", "label": "Limits preset", "group": "AI limits", "type": "choice", "live": True,
     "choices": LIMIT_PRESET_CHOICES, "presets": {k: v["values"] for k, v in LIMIT_PRESETS.items()},
     "help": "Picking one fills in the limits below; change any of them to make your own. Gemini's free tier allows only about 20 requests a day per model (Google changes it; see aistudio.google.com > Usage). If Google or Anthropic says a quota is used up, the app pauses that provider until it resets and uses the other one."},
    {"key": "ai_viewers_only", "label": "Only while someone is looking", "group": "AI limits", "type": "bool", "live": True,
     "help": "On: a new insight is made only while a home page is open and visible on some screen, so nothing is spent when nobody's reading. Off: your station's insight stays fresh around the clock."},
    {"key": "ai_refresh_minutes", "label": "Insight refresh (min)", "group": "AI limits", "type": "int",
     "min": 30, "max": 360, "live": True,
     "help": "A new insight at least this often (each station being viewed)."},
    {"key": "ai_early_max", "label": "Early refreshes per day", "group": "AI limits", "type": "int",
     "min": 0, "max": 24, "live": True,
     "help": "Extra insights when the pressure trend, wind, rain, lightning or rain chances change and stay changed for 10 minutes (at most every 15 min). 0 = only on the schedule."},
    {"key": "ai_peers", "label": "Insights for added stations", "group": "AI limits", "type": "bool", "live": True,
     "help": "When you view another station on the home page, it gets its own insight (more calls)."},
    {"key": "ai_gemini_daily_max", "label": "Gemini: most insights per day", "group": "AI limits", "type": "int",
     "min": 0, "max": 10000, "live": True,
     "help": "0 = no limit. The day ends at midnight Pacific, when Google resets its quota. When reached, Claude is used if it has a key."},
    {"key": "ai_claude_daily_max", "label": "Claude: most insights per day", "group": "AI limits", "type": "int",
     "min": 0, "max": 10000, "live": True, "help": "0 = no limit."},
    {"key": "ai_claude_monthly_usd", "label": "Claude: monthly budget (US$)", "group": "AI limits", "type": "float",
     "min": 0, "max": 1000, "step": 0.5, "live": True,
     "help": "0 = no budget. Estimated from the tokens each answer used and Anthropic's list prices; the month starts on the 1st (UTC). Set a hard limit in console.anthropic.com too."},
    {"key": "airports", "label": "Airports", "group": "Aviation", "type": "airports", "live": True,
     "help": "ICAO codes for the aviation page, e.g. KDAL."},
    {"key": "metar_ident", "label": "Station METAR identifier", "group": "Aviation", "type": "ident", "live": True,
     "help": "4 letters or numbers printed at the start of your station's METAR on the Aviation page. Made up, so it can't be mistaken for a real airport."},
    {"key": "mag_declination", "label": "Magnetic declination (°E)", "group": "Aviation", "type": "float",
     "min": -30, "max": 30, "step": 0.1, "live": True,
     "help": "Converts magnetic runway headings to true for crosswinds. About 2.7°E around Dallas."},
    {"key": "alert_lightning_sm", "unit": "dist", "label": "Lightning alert distance (SM)", "group": "Alerts", "type": "float",
     "min": 1, "max": 25, "step": 1, "live": True, "help": "Alert when a strike is this close. Tempest detects to ~25 mi."},
    {"key": "alert_lightning_minutes", "label": "Lightning alert window (min)", "group": "Alerts", "type": "int",
     "min": 5, "max": 120, "live": True, "help": "How long the alert stays up after the last close strike."},
    {"key": "alert_freeze_f", "unit": "t", "label": "Freeze alert (°F)", "group": "Alerts", "type": "float",
     "min": 0, "max": 40, "step": 1, "live": True, "help": "Alert at or below this temperature, now or in the 2-day forecast."},
    {"key": "alert_gust_kt", "unit": "wind", "label": "Gust alert (kt)", "group": "Alerts", "type": "float",
     "min": 10, "max": 80, "step": 1, "live": True, "help": "Alert when gusts in the last 15 minutes reach this."},
    {"key": "alert_sustained_kt", "unit": "wind", "label": "Sustained wind alert (kt)", "group": "Alerts", "type": "float",
     "min": 5, "max": 60, "step": 1, "live": True, "help": "Alert when the average wind reaches this."},
    {"key": "forecast_poll_seconds", "label": "Forecast refresh (s)", "group": "Refresh rates", "type": "int",
     "min": 60, "max": 3600, "live": True, "help": "Tempest forecast. Uses 1 REST call each time."},
    {"key": "obs_poll_seconds", "label": "Backup observation poll (s)", "group": "Refresh rates", "type": "int",
     "min": 30, "max": 600, "live": True, "help": "Only used when live data (WebSocket/UDP) goes quiet."},
    {"key": "openmeteo_poll_seconds", "label": "Cities & model refresh (s)", "group": "Refresh rates", "type": "int",
     "min": 300, "max": 7200, "live": True, "help": "Open-Meteo updates its models hourly."},
    {"key": "metar_poll_seconds", "label": "METAR/TAF refresh (s)", "group": "Refresh rates", "type": "int",
     "min": 60, "max": 3600, "live": True, "help": "aviationweather.gov."},
    {"key": "nws_alerts_poll_seconds", "label": "NWS alerts refresh (s)", "group": "Refresh rates", "type": "int",
     "min": 60, "max": 1800, "live": True, "help": "api.weather.gov watches and warnings."},
    {"key": "rest_budget_per_min", "label": "Tempest REST budget (calls/min)", "group": "Refresh rates", "type": "int",
     "min": 10, "max": 95, "live": True, "help": "Tempest allows about 100 per minute. Keep some headroom."},
    {"key": "backfill_days", "label": "History download (days)", "group": "Data", "type": "int",
     "min": 0, "max": 3650, "live": False, "help": "Past days fetched at startup (1 call per day). Takes effect on restart."},
    {"key": "use_websocket", "label": "Tempest WebSocket", "group": "Data", "type": "bool", "live": False,
     "help": "Live push from Tempest's servers. Takes effect on restart."},
    {"key": "update_on_start", "label": "Update when the container starts", "group": "Software updates", "type": "bool",
     "live": False, "help": "Each start or restart downloads the newest version from GitHub. Use \"Check for updates\" below to update now."},
    {"key": "use_udp", "label": "Hub UDP broadcast", "group": "Data", "type": "bool", "live": False,
     "help": "Live data straight from your hub on the LAN (needs host networking). Takes effect on restart."},
]
BY_KEY = {f["key"]: f for f in FIELDS}
ICAO = re.compile(r"^[A-Z0-9]{3,4}$")
log = logging.getLogger("settings")


def _to_json(key: str, value: Any) -> Any:
    if key == "cities":
        return [{"name": p.name, "lat": p.lat, "lon": p.lon} for p in value]
    return value


def validate(key: str, raw: Any) -> Any:
    """Return the cleaned value or raise ValueError with a readable message."""
    f = BY_KEY.get(key)
    if not f:
        raise ValueError(f"{key} can't be changed here")
    t = f["type"]
    if t == "bool":
        if not isinstance(raw, bool):
            raise ValueError(f"{f['label']}: expected on/off")
        return raw
    if t in ("int", "float"):
        if isinstance(raw, bool):
            raise ValueError(f"{f['label']}: must be a number")
        try:
            num = float(raw)
        except (TypeError, ValueError, OverflowError):
            raise ValueError(f"{f['label']}: must be a number") from None
        if not math.isfinite(num):
            raise ValueError(f"{f['label']}: must be a number")
        if t == "int" and num != int(num):
            raise ValueError(f"{f['label']}: must be a whole number")
        v = int(num) if t == "int" else num
        if not (f["min"] <= v <= f["max"]):
            raise ValueError(f"{f['label']}: must be between {f['min']} and {f['max']}")
        return v
    if t == "text":
        if raw is not None and not isinstance(raw, str):
            raise ValueError(f"{f['label']}: must be text")
        v = (raw or "").strip()
        if len(v) > 60:
            raise ValueError(f"{f['label']}: 60 characters max")
        return v or "Home"
    if t == "choice":
        allowed = [c[0] for c in f["choices"]]
        if raw not in allowed:
            raise ValueError(f"{f['label']}: pick one of {', '.join(allowed)}")
        return raw
    if t == "model":
        v = str(raw or "").strip()
        if not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9._-]{1,63}", v):
            raise ValueError(f"{f['label']}: a model name like gemini-flash-latest")
        return v
    if t == "secret":
        if not isinstance(raw, str):
            raise ValueError(f"{f['label']}: must be text")
        v = raw.strip()
        # Never echo the value in an error: it may be a real key typed in the wrong box.
        if not (20 <= len(v) <= 300) or not re.fullmatch(r"[A-Za-z0-9_\-.~+/=:]+", v):
            raise ValueError(f"{f['label']}: that doesn't look like an API key")
        return v
    if t == "ident":
        v = str(raw or "").strip().upper()
        if not re.fullmatch(r"[A-Z0-9]{4}", v):
            raise ValueError(f"{f['label']}: exactly 4 letters or numbers")
        return v
    if t == "airports":
        items = raw if isinstance(raw, list) else str(raw).replace(" ", ",").split(",")
        out = []
        for a in items:
            a = str(a).strip().upper()
            if not a:
                continue
            if not ICAO.match(a):
                raise ValueError(f"'{a}' doesn't look like an airport code")
            if a not in out:
                out.append(a)
        if len(out) > 12:
            raise ValueError("12 airports max")
        return out
    if t == "cities":
        if not isinstance(raw, list) or len(raw) > 12:
            raise ValueError("Other places: up to 12 entries")
        out = []
        seen = set()
        for c in raw:
            try:
                name = str(c["name"]).strip()[:60]
                lat, lon = float(c["lat"]), float(c["lon"])
            except (KeyError, TypeError, ValueError):
                raise ValueError("Each place needs a name, latitude and longitude") from None
            if not name or not (-90 <= lat <= 90) or not (-180 <= lon <= 180):
                raise ValueError(f"'{name or '?'}': check the name and coordinates")
            if name.lower() in seen:
                raise ValueError(f"'{name}' is listed twice")
            seen.add(name.lower())
            out.append(Place(name, lat, lon))
        return out
    if t == "stations":
        if not isinstance(raw, list) or len(raw) > MAX_PEERS:
            raise ValueError(f"Other Tempest stations: up to {MAX_PEERS}")
        out, seen = [], set()
        for item in raw:
            e = clean_entry(item)
            if e["id"] in seen:
                raise ValueError(f"Station {e['id']} is listed twice")
            seen.add(e["id"])
            out.append(e)
        return out
    raise ValueError(f"unsupported type {t}")


class SettingsStore:
    def __init__(self, settings: Settings, db_path: str):
        self.s = settings
        self.path = Path(db_path).with_name("settings.json")
        self.secrets_path = self.path.with_name("secrets.json")
        # What the environment / .env said, so "reset" can go back to it.
        self.defaults = {k: copy.deepcopy(getattr(settings, k)) for k in BY_KEY}
        self.overrides: dict[str, Any] = {}
        saved: dict[str, Any] = {}
        for path in (self.path, self.secrets_path):
            try:
                got = json.loads(path.read_text()) if path.is_file() else {}
            except (OSError, json.JSONDecodeError) as exc:
                log.warning("Ignoring unreadable %s: %s", path, type(exc).__name__)
                got = {}
            if isinstance(got, dict):
                # Secrets only count from secrets.json, everything else only from settings.json.
                want_secret = path == self.secrets_path
                saved.update({k: v for k, v in got.items()
                              if k in BY_KEY and (BY_KEY[k]["type"] == "secret") == want_secret})
        migrate = saved.get("ai_provider") == "off"  # before "Show the AI forecaster" existed
        if migrate:
            saved.pop("ai_provider")
            saved.setdefault("ai_show", False)
        for k, v in saved.items():
            if k in BY_KEY:
                try:
                    val = validate(k, v)
                except ValueError:
                    continue
                self.overrides[k] = val
                setattr(settings, k, val)
        if migrate:
            try:
                self._save()
            except OSError as exc:
                log.warning("Couldn't update %s: %s", self.path, type(exc).__name__)

    def view(self) -> list[dict]:
        out = []
        for f in FIELDS:
            k = f["key"]
            if f["type"] == "secret":
                cur = getattr(self.s, k) or ""
                out.append({**f, "value": "", "default": "", "overridden": k in self.overrides,
                            "is_set": bool(cur), "hint": cur[-4:] if len(cur) >= 20 else "",
                            "from_env": bool(self.defaults[k]) and k not in self.overrides})
                continue
            out.append({**f, "value": _to_json(k, getattr(self.s, k)),
                        "default": _to_json(k, self.defaults[k]), "overridden": k in self.overrides})
        return out

    def update(self, changes: dict[str, Any]) -> tuple[set[str], bool]:
        """Apply {key: value}; value None resets to the default. All-or-nothing.
        Returns (changed keys, restart_needed)."""
        cleaned: dict[str, Any] = {}
        preset = changes.get("ai_limit_preset")
        if isinstance(preset, str) and preset in LIMIT_PRESETS:
            # A preset fills in any limit the same save doesn't set itself.
            changes = {**LIMIT_PRESETS[preset]["values"], **changes}
        for k, raw in changes.items():
            cleaned[k] = None if raw is None else validate(k, raw)
        changed: set[str] = set()
        restart = False
        for k, v in cleaned.items():
            new = copy.deepcopy(self.defaults[k]) if v is None else v
            if _to_json(k, new) == _to_json(k, getattr(self.s, k)) and (v is None) == (k not in self.overrides):
                continue
            setattr(self.s, k, new)
            if v is None:
                self.overrides.pop(k, None)
            else:
                self.overrides[k] = v
            changed.add(k)
            restart = restart or not BY_KEY[k]["live"]
        self._save()
        return changed, restart

    def _save(self) -> None:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        plain = {k: _to_json(k, v) for k, v in self.overrides.items() if BY_KEY[k]["type"] != "secret"}
        secret = {k: v for k, v in self.overrides.items() if BY_KEY[k]["type"] == "secret"}
        tmp = self.path.with_suffix(".tmp")
        tmp.write_text(json.dumps(plain, indent=2))
        os.replace(tmp, self.path)  # atomic, so a crash can't leave a half-written file
        if secret or self.secrets_path.exists():
            stmp = self.secrets_path.with_suffix(".tmp")
            fd = os.open(stmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
            with os.fdopen(fd, "w") as fh:
                json.dump(secret, fh)
            os.chmod(stmp, 0o600)
            os.replace(stmp, self.secrets_path)
