"""Keyless public sources: Open-Meteo (models), aviationweather.gov (METAR/TAF)
and api.weather.gov (NWS alerts)."""
from __future__ import annotations

import logging
from typing import Any, Optional

import httpx

from . import wx

log = logging.getLogger("external")

OPEN_METEO = "https://api.open-meteo.com/v1/forecast"
AWC = "https://aviationweather.gov/api/data"
NWS = "https://api.weather.gov"

LEVELS = [1000, 975, 950, 925, 900, 850, 800, 750, 700, 650, 600, 550, 500, 450, 400, 350, 300, 250, 200]

SURFACE_HOURLY = [
    "temperature_2m", "dew_point_2m", "relative_humidity_2m", "precipitation_probability",
    "precipitation", "weather_code", "cloud_cover", "cloud_cover_low", "cloud_cover_mid",
    "cloud_cover_high", "visibility", "wind_speed_10m", "wind_direction_10m", "wind_gusts_10m",
    "pressure_msl", "surface_pressure", "cape", "lifted_index", "freezing_level_height",
    "is_day",
]
DAILY = [
    "weather_code", "temperature_2m_max", "temperature_2m_min", "precipitation_probability_max",
    "precipitation_sum", "sunrise", "sunset", "wind_speed_10m_max", "wind_gusts_10m_max",
    "wind_direction_10m_dominant", "uv_index_max", "apparent_temperature_max", "apparent_temperature_min",
]
CURRENT = [
    "temperature_2m", "relative_humidity_2m", "dew_point_2m", "apparent_temperature", "precipitation",
    "weather_code", "cloud_cover", "pressure_msl", "surface_pressure", "wind_speed_10m",
    "wind_direction_10m", "wind_gusts_10m", "is_day",
]

# WMO weather interpretation codes used by Open-Meteo.
WMO = {
    0: ("Clear", "clear"), 1: ("Mostly clear", "mostly-clear"), 2: ("Partly cloudy", "partly-cloudy"),
    3: ("Overcast", "cloudy"), 45: ("Fog", "fog"), 48: ("Freezing fog", "fog"),
    51: ("Light drizzle", "drizzle"), 53: ("Drizzle", "drizzle"), 55: ("Heavy drizzle", "drizzle"),
    56: ("Freezing drizzle", "sleet"), 57: ("Freezing drizzle", "sleet"),
    61: ("Light rain", "rain"), 63: ("Rain", "rain"), 65: ("Heavy rain", "rain"),
    66: ("Freezing rain", "sleet"), 67: ("Freezing rain", "sleet"),
    71: ("Light snow", "snow"), 73: ("Snow", "snow"), 75: ("Heavy snow", "snow"), 77: ("Snow grains", "snow"),
    80: ("Showers", "rain"), 81: ("Showers", "rain"), 82: ("Heavy showers", "rain"),
    85: ("Snow showers", "snow"), 86: ("Snow showers", "snow"),
    95: ("Thunderstorms", "thunderstorm"), 96: ("Thunderstorms, hail", "thunderstorm"),
    99: ("Severe thunderstorms, hail", "thunderstorm"),
}


def wmo(code: Optional[int]) -> dict:
    text, icon = WMO.get(int(code) if code is not None else -1, ("--", "cloudy"))
    return {"code": code, "text": text, "icon": icon}


def _to_ft(value: Optional[float], unit: str) -> Optional[float]:
    if value is None:
        return None
    return value if unit.startswith("ft") else value * 3.28084


def _imperial() -> dict:
    return {"temperature_unit": "fahrenheit", "wind_speed_unit": "kn",
            "precipitation_unit": "inch", "timezone": "auto"}


class External:
    def __init__(self, client: httpx.AsyncClient, user_agent: str):
        self.client = client
        self.headers = {"User-Agent": user_agent, "Accept": "application/geo+json, application/json"}

    async def _get(self, url: str, params: dict) -> Any:
        r = await self.client.get(url, params=params, headers=self.headers, timeout=30)
        r.raise_for_status()
        if r.status_code == 204 or not r.content.strip():
            return []  # aviationweather.gov answers 204 when nothing matches
        return r.json()

    # ---- Open-Meteo ---------------------------------------------------------

    async def places(self, coords: list[tuple[float, float]]) -> list[dict]:
        """Current + 10-day daily + next 48 h hourly for several points in one call."""
        if not coords:
            return []
        params = {
            "latitude": ",".join(f"{c[0]:.4f}" for c in coords),
            "longitude": ",".join(f"{c[1]:.4f}" for c in coords),
            "current": ",".join(CURRENT),
            "hourly": ",".join(SURFACE_HOURLY),
            "daily": ",".join(DAILY),
            "forecast_days": 10,
            **_imperial(),
        }
        data = await self._get(OPEN_METEO, params)
        items = data if isinstance(data, list) else [data]
        return [self._shape_place(d) for d in items]

    def _shape_place(self, d: dict) -> dict:
        cur = d.get("current", {})
        hourly = d.get("hourly", {})
        hu = d.get("hourly_units", {})
        daily = d.get("daily", {})
        now_idx = 0
        times = hourly.get("time", [])
        cur_time = cur.get("time")
        if cur_time and times:
            prefix = cur_time[:13]
            for i, t in enumerate(times):
                if t[:13] == prefix:
                    now_idx = i
                    break

        def h(key, i=now_idx):
            arr = hourly.get(key) or []
            return arr[i] if i < len(arr) else None

        vis_ft = _to_ft(h("visibility"), hu.get("visibility", "m"))
        frz_ft = _to_ft(h("freezing_level_height"), hu.get("freezing_level_height", "m"))
        days = []
        for i, date in enumerate(daily.get("time", [])):
            def dv(k):
                arr = daily.get(k) or []
                return arr[i] if i < len(arr) else None
            days.append({
                "date": date, **wmo(dv("weather_code")),
                "high_f": dv("temperature_2m_max"), "low_f": dv("temperature_2m_min"),
                "feels_high_f": dv("apparent_temperature_max"), "feels_low_f": dv("apparent_temperature_min"),
                "precip_prob": dv("precipitation_probability_max"), "precip_in": dv("precipitation_sum"),
                "wind_kt": dv("wind_speed_10m_max"), "gust_kt": dv("wind_gusts_10m_max"),
                "wind_dir": dv("wind_direction_10m_dominant"), "uv": dv("uv_index_max"),
                "sunrise": dv("sunrise"), "sunset": dv("sunset"),
            })
        hours = []
        for i in range(now_idx, min(now_idx + 48, len(times))):
            hours.append({
                "time": times[i], "temp_f": h("temperature_2m", i), "dew_f": h("dew_point_2m", i),
                "precip_prob": h("precipitation_probability", i), "precip_in": h("precipitation", i),
                **wmo(h("weather_code", i)), "cloud": h("cloud_cover", i),
                "wind_kt": h("wind_speed_10m", i), "wind_dir": h("wind_direction_10m", i),
                "gust_kt": h("wind_gusts_10m", i), "is_day": h("is_day", i),
            })
        return {
            "lat": d.get("latitude"), "lon": d.get("longitude"), "elev_m": d.get("elevation"),
            "timezone": d.get("timezone"), "utc_offset_s": d.get("utc_offset_seconds"),
            "current": {
                "time": cur_time, **wmo(cur.get("weather_code")),
                "temp_f": cur.get("temperature_2m"), "rh": cur.get("relative_humidity_2m"),
                "dew_f": cur.get("dew_point_2m"), "feels_f": cur.get("apparent_temperature"),
                "precip_in": cur.get("precipitation"), "cloud": cur.get("cloud_cover"),
                "slp_inhg": wx.mb_to_inhg(cur.get("pressure_msl")),
                "wind_kt": cur.get("wind_speed_10m"), "wind_dir": cur.get("wind_direction_10m"),
                "gust_kt": cur.get("wind_gusts_10m"), "is_day": cur.get("is_day"),
                "cloud_low": h("cloud_cover_low"), "cloud_mid": h("cloud_cover_mid"),
                "cloud_high": h("cloud_cover_high"), "visibility_sm": None if vis_ft is None else vis_ft / 5280,
                "cape": h("cape"), "lifted_index": h("lifted_index"), "freezing_level_ft": frz_ft,
            },
            "daily": days,
            "hourly": hours,
        }

    async def sounding(self, lat: float, lon: float) -> dict:
        """Model profile (GFS/HRRR blend) for a Skew-T and winds aloft, now + next 12 h."""
        hourly = []
        for p in LEVELS:
            hourly += [f"temperature_{p}hPa", f"dew_point_{p}hPa", f"wind_speed_{p}hPa",
                       f"wind_direction_{p}hPa", f"geopotential_height_{p}hPa"]
        params = {"latitude": lat, "longitude": lon, "hourly": ",".join(hourly),
                  "forecast_hours": 13, "past_hours": 0, "temperature_unit": "celsius",
                  "wind_speed_unit": "kn", "timezone": "auto"}
        d = await self._get(OPEN_METEO, params)
        hr = d.get("hourly", {})
        hu = d.get("hourly_units", {})
        times = hr.get("time", [])
        profiles = []
        for i, t in enumerate(times):
            levels = []
            for p in LEVELS:
                def v(k):
                    arr = hr.get(f"{k}_{p}hPa") or []
                    return arr[i] if i < len(arr) else None
                z = _to_ft(v("geopotential_height"), hu.get(f"geopotential_height_{p}hPa", "m"))
                levels.append({"p": p, "t_c": v("temperature"), "td_c": v("dew_point"),
                               "wspd_kt": v("wind_speed"), "wdir": v("wind_direction"), "z_ft": z})
            profiles.append({"time": t, "levels": levels})
        return {"profiles": profiles, "elev_m": d.get("elevation")}

    async def geocode(self, q: str) -> list[dict]:
        data = await self._get("https://geocoding-api.open-meteo.com/v1/search",
                               {"name": q, "count": 8, "language": "en", "format": "json"})
        out = []
        for r in (data or {}).get("results", []) if isinstance(data, dict) else []:
            if r.get("latitude") is None or r.get("longitude") is None:
                continue
            region = r.get("admin1") or ""
            country = r.get("country_code") or ""
            label = ", ".join(x for x in (r.get("name"), region if country == "US" else country) if x)
            out.append({"name": label, "detail": ", ".join(x for x in (region, r.get("country")) if x),
                        "lat": round(r["latitude"], 4), "lon": round(r["longitude"], 4)})
        return out

    # ---- aviationweather.gov ------------------------------------------------

    async def metars(self, ids: list[str]) -> dict[str, list[dict]]:
        if not ids:
            return {}
        data = await self._get(f"{AWC}/metar", {"ids": ",".join(ids), "format": "json", "hours": 6})
        out: dict[str, list[dict]] = {}
        for m in data or []:
            out.setdefault(m.get("icaoId", "").upper(), []).append(m)
        for k in out:
            out[k].sort(key=lambda m: m.get("obsTime") or 0, reverse=True)
        return out

    async def tafs(self, ids: list[str]) -> dict[str, dict]:
        if not ids:
            return {}
        data = await self._get(f"{AWC}/taf", {"ids": ",".join(ids), "format": "json"})
        return {t.get("icaoId", "").upper(): t for t in (data or [])}

    # ---- NWS ----------------------------------------------------------------

    async def nws_alerts(self, lat: float, lon: float) -> list[dict]:
        data = await self._get(f"{NWS}/alerts/active", {"point": f"{lat:.4f},{lon:.4f}", "status": "actual"})
        alerts = []
        for f in (data or {}).get("features", []) if isinstance(data, dict) else []:
            p = f.get("properties", {})
            alerts.append({
                "id": p.get("id"), "event": p.get("event"), "headline": p.get("headline"),
                "severity": p.get("severity"), "urgency": p.get("urgency"),
                "description": p.get("description"), "instruction": p.get("instruction"),
                "effective": p.get("effective"), "expires": p.get("ends") or p.get("expires"),
                "area": p.get("areaDesc"), "source": "NWS", "geometry": f.get("geometry"),
            })
        return alerts


def decode_metar(m: dict, elev_ft: float) -> dict:
    """Normalize an aviationweather.gov METAR JSON record and add derived values."""
    def num(v):
        try:
            return float(str(v).replace("+", ""))
        except (TypeError, ValueError):
            return None

    temp_c, dew_c = num(m.get("temp")), num(m.get("dewp"))
    altim_mb = num(m.get("altim"))
    altim_inhg = None
    if altim_mb is not None:
        altim_inhg = altim_mb if altim_mb < 40 else wx.mb_to_inhg(altim_mb)
    vis = m.get("visib")
    vis_sm = num(vis)
    clouds = []
    ceiling = None
    for c in m.get("clouds") or []:
        cover, base = c.get("cover"), num(c.get("base"))
        clouds.append({"cover": cover, "base_ft": base})
        if cover in ("BKN", "OVC", "OVX") and base is not None and (ceiling is None or base < ceiling):
            ceiling = base
    if m.get("vertVis") is not None and ceiling is None:
        ceiling = num(m.get("vertVis"))
    wdir = m.get("wdir")
    wdir_num = num(wdir)
    pa = da = None
    if altim_inhg is not None:
        pa = wx.pressure_altitude_from_altimeter_ft(altim_inhg, elev_ft)
        stn_mb = wx.station_pressure_from_altimeter_mb(altim_inhg / 0.0295299830714, elev_ft / 3.28084)
        da = wx.density_altitude_ft(stn_mb, temp_c, dew_c)
    cat = m.get("fltCat") or wx.flight_category(ceiling, vis_sm)
    return {
        "raw": m.get("rawOb"), "time": m.get("obsTime"), "report_time": m.get("reportTime"),
        "temp_f": wx.c_to_f(temp_c), "dew_f": wx.c_to_f(dew_c),
        "spread_f": None if temp_c is None or dew_c is None else (temp_c - dew_c) * 9 / 5,
        "wind_dir": wdir_num, "wind_vrb": str(wdir).upper() == "VRB",
        "wind_kt": num(m.get("wspd")), "gust_kt": num(m.get("wgst")),
        "visibility_sm": vis_sm, "visibility_raw": vis,
        "altimeter_inhg": altim_inhg, "slp_mb": num(m.get("slp")),
        "wx": m.get("wxString"), "clouds": clouds, "ceiling_ft": ceiling,
        "flight_category": cat, "pressure_alt_ft": pa, "density_alt_ft": da,
        "cloud_base_est_ft": wx.lcl_ft_agl(temp_c, dew_c),
        "name": m.get("name"), "lat": m.get("lat"), "lon": m.get("lon"),
    }
