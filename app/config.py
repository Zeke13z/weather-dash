"""Runtime settings, all read from environment variables (or a local .env file).

Nothing secret lives in the repo. Put TEMPEST_TOKEN in an uncommitted .env file
or pass it to the container with `-e TEMPEST_TOKEN=...`.
"""
from __future__ import annotations

import os
import re
from dataclasses import dataclass, field
from pathlib import Path


def _load_dotenv() -> None:
    """Minimal .env loader so local runs work without extra dependencies.

    Real environment variables always win over values in the file.
    """
    for candidate in (Path(os.getenv("ENV_FILE", ".env")), Path("/config/.env")):
        if not candidate.is_file():
            continue
        for raw in candidate.read_text().splitlines():
            line = raw.strip()
            if not line or line.startswith("#") or "=" not in line:
                continue
            key, _, value = line.partition("=")
            key = key.strip()
            value = value.strip().strip('"').strip("'")
            os.environ.setdefault(key, value)


_load_dotenv()


def _env(name: str, default: str = "") -> str:
    return os.getenv(name, default).strip()


def _float(name: str, default: float) -> float:
    try:
        return float(_env(name, str(default)))
    except ValueError:
        return default


def _int(name: str, default: int) -> int:
    try:
        return int(float(_env(name, str(default))))
    except ValueError:
        return default


def _bool(name: str, default: bool) -> bool:
    val = _env(name, "1" if default else "0").lower()
    return val in ("1", "true", "yes", "on")


UNIT_CHOICES = {
    "units_temp": ["F", "C"],
    "units_wind": ["kt", "mph", "km/h", "m/s"],
    "units_pressure": ["inHg", "hPa", "mmHg"],
    "units_rain": ["in", "mm"],
    "units_distance": ["SM", "mi", "km", "NM"],
    "units_altitude": ["ft", "m"],
    "map_base": ["auto", "osm", "satellite", "topo", "esri-gray", "esri-dark"],
    "ai_provider": ["claude-first", "gemini-first", "claude", "gemini"],
    "ai_level": ["100", "100-200", "200", "pro"],
    "ai_limit_preset": ["custom", "gemini-free", "gemini-paid", "claude-5", "claude-15", "frugal", "none"],
}


def _choice(name: str, default: str, choices: list[str]) -> str:
    v = _env(name, default).strip()
    for c in choices:
        if v.lower() == c.lower():
            return c
    return default


def _model_id(v: str, default: str) -> str:
    v = (v or "").strip()
    return v if re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9._-]{1,63}", v) else default


def _metar_ident(v: str) -> str:
    v = (v or "").strip().upper()
    return v if re.fullmatch(r"[A-Z0-9]{4}", v) else "TMPS"


@dataclass
class Place:
    name: str
    lat: float
    lon: float


@dataclass
class Airport:
    icao: str
    name: str
    lat: float
    lon: float
    elev_ft: float
    runways: list[str]  # runway designators, e.g. ["13L/31R", "17/35"]


def _parse_cities(raw: str) -> list[Place]:
    """CITIES="Coppell, TX:32.9546:-97.0150;Austin, TX:30.2672:-97.7431"."""
    places: list[Place] = []
    for chunk in raw.split(";"):
        parts = chunk.strip().rsplit(":", 2)
        if len(parts) != 3:
            continue
        try:
            places.append(Place(parts[0].strip(), float(parts[1]), float(parts[2])))
        except ValueError:
            continue
    return places


# Known airports. Coordinates/elevations from FAA airport data. Runway designators
# are magnetic; MAG_DECLINATION converts them to true for crosswind math because
# METAR winds are reported relative to true north.
KNOWN_AIRPORTS: dict[str, Airport] = {
    "KF46": Airport("KF46", "Rockwall Muni", 32.9306, -96.4356, 574, ["17/35"]),
    "KDAL": Airport("KDAL", "Dallas Love Field", 32.8471, -96.8518, 487, ["13L/31R", "13R/31L"]),
    "KDFW": Airport("KDFW", "Dallas/Fort Worth Intl", 32.8968, -97.0380, 607,
                    ["13L/31R", "13R/31L", "17C/35C", "17L/35R", "17R/35L", "18L/36R", "18R/36L"]),
}


@dataclass
class Settings:
    tempest_token: str = field(default_factory=lambda: _env("TEMPEST_TOKEN") or _env("Tempest_token"))
    station_id: str = field(default_factory=lambda: _env("TEMPEST_STATION_ID"))
    demo: bool = field(default_factory=lambda: _bool("DEMO_MODE", False))

    # Live data sources. The WebSocket gives one full observation per minute plus
    # 3-second rapid wind and instant lightning events. The UDP broadcast is the
    # same data straight from the hub on your LAN (needs host networking).
    use_websocket: bool = field(default_factory=lambda: _bool("TEMPEST_USE_WEBSOCKET", True))
    use_udp: bool = field(default_factory=lambda: _bool("TEMPEST_USE_UDP", True))
    # Read by launcher.py at container start (it also reads the Settings page value).
    update_on_start: bool = field(default_factory=lambda: _bool("AUTO_UPDATE", True))
    udp_port: int = field(default_factory=lambda: _int("TEMPEST_UDP_PORT", 50222))

    # REST budget. Tempest allows ~100 REST requests per minute per user; we cap
    # ourselves below that, shared across everything this app does.
    rest_budget_per_min: int = field(default_factory=lambda: _int("TEMPEST_REST_BUDGET_PER_MIN", 90))
    obs_poll_seconds: int = field(default_factory=lambda: _int("TEMPEST_OBS_POLL_SECONDS", 60))
    forecast_poll_seconds: int = field(default_factory=lambda: _int("TEMPEST_FORECAST_POLL_SECONDS", 300))
    backfill_days: int = field(default_factory=lambda: _int("BACKFILL_DAYS", 365))

    # Third party, keyless sources.
    openmeteo_poll_seconds: int = field(default_factory=lambda: _int("OPENMETEO_POLL_SECONDS", 900))
    metar_poll_seconds: int = field(default_factory=lambda: _int("METAR_POLL_SECONDS", 300))
    nws_alerts_poll_seconds: int = field(default_factory=lambda: _int("NWS_ALERTS_POLL_SECONDS", 120))
    user_agent: str = field(default_factory=lambda: _env("HTTP_USER_AGENT", "weather-dash (home dashboard)"))

    cities: list[Place] = field(default_factory=lambda: _parse_cities(
        _env("CITIES", "Coppell, TX:32.9546:-97.0150")))
    # Other people's public Tempest stations for the Compare page, e.g. "123456,12345".
    # Names and locations are looked up from Tempest at startup.
    tempest_stations: list[dict] = field(default_factory=lambda: [
        {"id": int(x)} for x in _env("TEMPEST_STATIONS").replace(";", ",").split(",") if x.strip().isdigit()][:8])
    airports: list[str] = field(default_factory=lambda: [
        a.strip().upper() for a in _env("AIRPORTS", "KF46,KDAL,KDFW").split(",") if a.strip()])
    # Identifier printed in the Station METAR (a made-up one: the station isn't an airport).
    metar_ident: str = field(default_factory=lambda: _metar_ident(_env("METAR_IDENT", "TMPS")))
    mag_declination: float = field(default_factory=lambda: _float("MAG_DECLINATION", 2.7))

    # Fallback location (used in demo mode or if the station has no coordinates).
    home_lat: float = field(default_factory=lambda: _float("HOME_LAT", 32.93))
    home_lon: float = field(default_factory=lambda: _float("HOME_LON", -96.75))
    home_elev_m: float = field(default_factory=lambda: _float("HOME_ELEV_M", 180.0))
    home_name: str = field(default_factory=lambda: _env("HOME_NAME", "Home"))
    timezone: str = field(default_factory=lambda: _env("TZ", "America/Chicago"))

    # Local alert thresholds (US units).
    alert_lightning_sm: float = field(default_factory=lambda: _float("ALERT_LIGHTNING_SM", 10))
    alert_lightning_minutes: int = field(default_factory=lambda: _int("ALERT_LIGHTNING_MINUTES", 30))
    alert_freeze_f: float = field(default_factory=lambda: _float("ALERT_FREEZE_F", 32))
    alert_gust_kt: float = field(default_factory=lambda: _float("ALERT_GUST_KT", 30))
    alert_sustained_kt: float = field(default_factory=lambda: _float("ALERT_SUSTAINED_KT", 20))

    # Owner (admin) sign-in. Visitors get a read-only dashboard; only the owner can open
    # Settings, change anything or ask the AI for a new insight. SETTINGS_PASSWORD is the
    # starting admin password (one typed on the Settings page wins over it).
    settings_password: str = field(default_factory=lambda: _env("SETTINGS_PASSWORD"))
    trust_home_network: bool = field(default_factory=lambda: _bool("TRUST_HOME_NETWORK", True))
    admin_session_days: int = field(default_factory=lambda: min(365, max(1, _int("ADMIN_SESSION_DAYS", 30))))
    visitor_ai_hours: int = field(default_factory=lambda: min(72, max(0, _int("VISITOR_AI_HOURS", 12))))
    visitor_requests_per_min: int = field(default_factory=lambda: min(2000, max(30, _int("VISITOR_REQUESTS_PER_MIN", 240))))

    db_path: str = field(default_factory=lambda: _env("DB_PATH", "data/weather.db"))
    port: int = field(default_factory=lambda: _int("PORT", 8080))

    # Display units (every page). Data is stored in SI; the browser converts.
    units_temp: str = field(default_factory=lambda: _choice("UNITS_TEMP", "F", UNIT_CHOICES["units_temp"]))
    units_wind: str = field(default_factory=lambda: _choice("UNITS_WIND", "kt", UNIT_CHOICES["units_wind"]))
    units_pressure: str = field(default_factory=lambda: _choice("UNITS_PRESSURE", "inHg", UNIT_CHOICES["units_pressure"]))
    units_rain: str = field(default_factory=lambda: _choice("UNITS_RAIN", "in", UNIT_CHOICES["units_rain"]))
    units_distance: str = field(default_factory=lambda: _choice("UNITS_DISTANCE", "SM", UNIT_CHOICES["units_distance"]))
    units_altitude: str = field(default_factory=lambda: _choice("UNITS_ALTITUDE", "ft", UNIT_CHOICES["units_altitude"]))

    map_base: str = field(default_factory=lambda: _choice("MAP_BASE", "auto", UNIT_CHOICES["map_base"]))

    # AI weather insight. Keys are normally typed on the Settings page (saved in
    # secrets.json next to the database, never shown again); env vars also work.
    ai_show: bool = field(default_factory=lambda: _bool("AI_SHOW", _env("AI_PROVIDER").lower() != "off"))
    ai_provider: str = field(default_factory=lambda: _choice("AI_PROVIDER", "claude-first", UNIT_CHOICES["ai_provider"]))
    ai_level: str = field(default_factory=lambda: _choice("AI_LEVEL", "100-200", UNIT_CHOICES["ai_level"]))
    ai_outlook: bool = field(default_factory=lambda: _bool("AI_OUTLOOK", True))
    ai_tile_notes: bool = field(default_factory=lambda: _bool("AI_TILE_NOTES", True))
    # How many sentences (at most) for each part of the answer.
    ai_sentences: int = field(default_factory=lambda: min(10, max(1, _int("AI_SENTENCES", 3))))
    ai_today_sentences: int = field(default_factory=lambda: min(6, max(1, _int("AI_TODAY_SENTENCES", 2))))
    ai_3day_sentences: int = field(default_factory=lambda: min(8, max(1, _int("AI_3DAY_SENTENCES", 3))))
    ai_note_sentences: int = field(default_factory=lambda: min(5, max(1, _int("AI_NOTE_SENTENCES", 2))))
    ai_history_notes: bool = field(default_factory=lambda: _bool("AI_HISTORY_NOTES", True))
    ai_history_sentences: int = field(default_factory=lambda: min(6, max(1, _int("AI_HISTORY_SENTENCES", 3))))
    ai_model_rolldown: bool = field(default_factory=lambda: _bool("AI_MODEL_ROLLDOWN", True))
    ai_refresh_minutes: int = field(default_factory=lambda: min(360, max(30, _int("AI_REFRESH_MINUTES", 60))))
    # Limits (Settings > AI limits). 0 = no limit.
    ai_limit_preset: str = field(default_factory=lambda: _choice("AI_LIMIT_PRESET", "custom", UNIT_CHOICES["ai_limit_preset"]))
    ai_viewers_only: bool = field(default_factory=lambda: _bool("AI_VIEWERS_ONLY", True))
    ai_gemini_daily_max: int = field(default_factory=lambda: min(10000, max(0, _int("AI_GEMINI_DAILY_MAX", 0))))
    ai_claude_daily_max: int = field(default_factory=lambda: min(10000, max(0, _int("AI_CLAUDE_DAILY_MAX", 0))))
    ai_claude_monthly_usd: float = field(default_factory=lambda: min(1000.0, max(0.0, _float("AI_CLAUDE_MONTHLY_USD", 0))))
    ai_early_max: int = field(default_factory=lambda: min(24, max(0, _int("AI_EARLY_MAX", 8))))
    ai_peers: bool = field(default_factory=lambda: _bool("AI_PEERS", True))
    ai_claude_model: str = field(default_factory=lambda: _model_id(_env("AI_CLAUDE_MODEL"), "claude-opus-5-5"))
    ai_gemini_model: str = field(default_factory=lambda: _model_id(_env("AI_GEMINI_MODEL"), "gemini-4-hydrogen"))
    anthropic_api_key: str = field(default_factory=lambda: _env("ANTHROPIC_API_KEY"))
    gemini_api_key: str = field(default_factory=lambda: _env("GEMINI_API_KEY"))

    def units(self) -> dict:
        return {"temp": self.units_temp, "wind": self.units_wind, "pressure": self.units_pressure,
                "rain": self.units_rain, "distance": self.units_distance, "altitude": self.units_altitude}

    @property
    def is_demo(self) -> bool:
        return self.demo or not self.tempest_token


settings = Settings()
if settings.settings_password and len(settings.settings_password) < 8:
    import logging as _logging
    _logging.getLogger("security").warning("SETTINGS_PASSWORD is shorter than 8 characters; "
                                           "set a longer admin password on the Settings page")
