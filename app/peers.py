"""Other people's Tempest stations ("peers") and the Compare page.

What a personal Tempest token can do with a station you don't own (tested 2026-12-06):
- REST /stations/{id}: works for public stations (name, location, device ids).
- WebSocket listen_start on that station's device: works, live obs_st every minute.
- REST observations and better_forecast: refused (404 / 401).
So peers get live readings from a second WebSocket, and their forecast comes from
Open-Meteo at the station's coordinates.
"""
from __future__ import annotations

import math
import re
from typing import Any, Optional

from . import wx

MAX_PEERS = 8
_LINK = re.compile(r"(?:tempestwx\.com|weatherflow\.com)/(?:station|map)/(\d+)", re.I)
_ANY_ID = re.compile(r"(?<!\d)(\d{1,9})(?!\d)")


def parse_station_ref(text: str) -> Optional[int]:
    """'230220', 'https://tempestwx.com/station/230220/' or 'tempestwx.com/station/230220/grid' -> 230220."""
    text = (text or "").strip()
    if not text:
        return None
    m = _LINK.search(text)
    if m:
        return int(m.group(1))
    if text.isdigit():
        return int(text) or None
    ids = _ANY_ID.findall(text)
    return int(ids[0]) if len(ids) == 1 and int(ids[0]) else None


def shape_meta(station: dict) -> dict:
    """The parts of a /stations/{id} answer we keep in settings."""
    device_id = None
    for dev in station.get("devices") or []:
        if dev.get("device_type") == "ST":
            device_id = dev.get("device_id")
    return {
        "id": int(station["station_id"]),
        "name": (station.get("public_name") or station.get("name") or f"Station {station['station_id']}")[:60],
        "lat": station.get("latitude"), "lon": station.get("longitude"),
        "elev_m": (station.get("station_meta") or {}).get("elevation"),
        "device_id": device_id,
        "timezone": station.get("timezone") if isinstance(station.get("timezone"), str) else None,
    }


def clean_entry(raw: Any) -> dict:
    """Validate one saved station entry. Raises ValueError with a readable message."""
    if not isinstance(raw, dict):
        raise ValueError("Each Tempest station needs a station number")
    try:
        sid = int(raw.get("id"))
    except (TypeError, ValueError, OverflowError):
        raise ValueError("Each Tempest station needs a station number") from None
    if sid <= 0:
        raise ValueError("Station numbers are positive")

    def num(key, lo=None, hi=None):
        v = raw.get(key)
        if v is None or isinstance(v, bool):
            return None
        try:
            v = float(v)
        except (TypeError, ValueError):
            return None
        if not math.isfinite(v) or (lo is not None and not lo <= v <= hi):
            return None
        return v

    dev = num("device_id")
    name = raw.get("name")
    tz = raw.get("timezone")
    tz = tz if isinstance(tz, str) and re.fullmatch(r"[A-Za-z0-9_+\-]+(/[A-Za-z0-9_+\-]+){0,2}", tz) else None
    return {
        "id": sid,
        "name": (name.strip()[:60] if isinstance(name, str) and name.strip() else f"Station {sid}"),
        "lat": num("lat", -90, 90), "lon": num("lon", -180, 180),
        "elev_m": num("elev_m", -500, 9000),
        "device_id": int(dev) if dev and dev == int(dev) and dev > 0 else None,
        "timezone": tz,
    }


def distance_mi(lat1, lon1, lat2, lon2) -> Optional[float]:
    if None in (lat1, lon1, lat2, lon2):
        return None
    p1, p2 = math.radians(lat1), math.radians(lat2)
    dp, dl = p2 - p1, math.radians(lon2 - lon1)
    a = math.sin(dp / 2) ** 2 + math.cos(p1) * math.cos(p2) * math.sin(dl / 2) ** 2
    return 3958.8 * 2 * math.asin(math.sqrt(min(1.0, a)))


def peer_reading(ob: list, summary: dict, elev_m: Optional[float]) -> dict:
    """Turn a WebSocket obs_st record (+ its summary) into the Compare row fields."""
    def g(i):
        return ob[i] if len(ob) > i else None

    t_c, rh, stn = g(7), g(8), g(6)
    t_f = wx.c_to_f(t_c)
    wind_kt = wx.ms_to_kt(g(2))
    dew_c = summary.get("dew_point")
    if dew_c is None:
        dew_c = wx.dew_point_c(t_c, rh)
    rate_in_hr = (wx.mm_to_in(g(12) or 0) or 0) * 60 / max(1, g(17) or 1)
    last_dist_km = summary.get("strike_last_dist")
    last_epoch = summary.get("strike_last_epoch")
    altim = wx.altimeter_setting_mb(stn, elev_m) if stn is not None and elev_m is not None else None
    return {
        "ts": int(ob[0]) if ob else None,
        "temp_f": t_f, "rh": rh, "dew_f": wx.c_to_f(dew_c),
        "feels_f": wx.feels_like_f(t_f, rh, wind_kt),
        "wind_kt": wind_kt, "gust_kt": wx.ms_to_kt(g(3)), "wind_dir": g(4),
        "rain_today_in": wx.mm_to_in(g(18)), "rain_rate_inhr": rate_in_hr,
        "rain_last_hr_in": wx.mm_to_in(summary.get("precip_total_1h")),
        "pressure_inhg": wx.mb_to_inhg(altim),
        "pressure_trend": (summary.get("pressure_trend") or "").capitalize() or None,
        "uv": g(10), "solar_wm2": g(11),
        "lightning": {
            "count_1h": summary.get("strike_count_1h") or 0,
            "count_3h": summary.get("strike_count_3h") or 0,
            "last_ts": last_epoch,
            "last_distance_sm": wx.km_to_sm(last_dist_km) if last_dist_km is not None else None,
        },
    }


def comfort_score(r: dict, now_ts: float, units: Optional[dict] = None) -> tuple[Optional[int], list[str]]:
    """A simple 0-100 'nicest weather right now' score. Starts at 100 and takes
    points off for what most people dislike. Returns (score, reasons)."""
    U = units or {}
    feels = r.get("feels_f")
    if feels is None:
        feels = r.get("temp_f")
    if feels is None:
        return None, []
    hits: list[tuple[float, str]] = []
    if feels < 65:
        hits.append((min(50, (65 - feels) * 2), f"cool ({wx.show_temp(feels, U, False)} feels-like)" if feels >= 50 else f"cold ({wx.show_temp(feels, U, False)} feels-like)"))
    elif feels > 78:
        hits.append((min(50, (feels - 78) * 2), f"hot ({wx.show_temp(feels, U, False)} feels-like)"))
    dew = r.get("dew_f")
    if dew is not None and dew > 60:
        hits.append((min(25, (dew - 60) * 1.5), f"humid ({wx.show_temp(dew, U, False)} dew point)"))
    wind, gust = r.get("wind_kt") or 0, r.get("gust_kt") or 0
    if wind > 10 or gust > 20:
        hits.append((min(30, max(0, wind - 10) * 2 + max(0, gust - 20)), f"windy ({wx.show_wind(wind, U)}, gusts {wx.show_wind(gust, U)})"))
    if (r.get("rain_rate_inhr") or 0) > 0 or (r.get("rain_last_hr_in") or 0) > 0:
        hits.append((25, "rain in the last hour"))
    elif (r.get("rain_today_in") or 0) > 0:
        hits.append((5, "rain earlier today"))
    L = r.get("lightning") or {}
    recent = L.get("last_ts") and now_ts - L["last_ts"] < 3600
    dist = L.get("last_distance_sm")
    if recent and dist is not None and dist <= 10:
        hits.append((30, f"lightning {wx.show_dist(dist, U)} away"))
    elif (L.get("count_1h") or 0) > 0:
        hits.append((10, "lightning nearby"))
    if (r.get("uv") or 0) >= 8:
        hits.append((5, f"very high UV ({round(r['uv'])})"))
    score = max(0, min(100, round(100 - sum(h[0] for h in hits))))
    hits.sort(key=lambda h: -h[0])
    return score, [h[1] for h in hits]
