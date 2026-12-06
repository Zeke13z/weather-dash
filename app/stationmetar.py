"""Build a METAR-style report from Tempest readings (Aviation page).

It follows METAR coding rules where the station can measure the element:
wind (mean of the window, gusts when the peak beats the mean by 10 kt, variable
direction when it swings 60° or more), present weather from the rain gauge and
lightning detector, temperature/dew point, altimeter, and common remarks.
A Tempest has no visibility sensor or ceilometer, so those groups are left out
(and the remarks say so). It is NOT an official observation.

Input rows use the database's SI units:
  ts, wind_avg / wind_gust (m/s), wind_dir (deg), station_mb, temp_c, rh,
  rain_mm (that minute), precip_type (0 none, 1 rain, 2 hail, 3 rain+hail),
  strike_count, strike_dist_km
"""
from __future__ import annotations

import math
import time
from typing import Any, Optional

from . import wx

OBS_FIELDS = ["ts", "wind_lull", "wind_avg", "wind_gust", "wind_dir", None, "station_mb", "temp_c", "rh",
              None, "uv", "solar", "rain_mm", "precip_type", "strike_dist_km", "strike_count",
              None, "interval_min"]


def row_from_obs(ob: list) -> dict:
    """A Tempest obs_st array -> the row dict used here."""
    return {k: (ob[i] if i < len(ob) else None) for i, k in enumerate(OBS_FIELDS) if k}


def _tenths_int(c: float) -> int:
    return int(math.floor(c * 10 + 0.5))


def _temp_group(c: Optional[float]) -> str:
    """Whole degrees from the rounded tenths (like ASOS), .5 rounding toward the warmer degree.
    Any temperature below zero gets M, so -0.4 °C is M00."""
    if c is None:
        return "//"
    r = int(math.floor(_tenths_int(c) / 10 + 0.5))
    return f"{'M' if c < 0 and _tenths_int(c) < 0 else ''}{abs(r):02d}"


def _tenths(c: float) -> str:
    t = _tenths_int(c)
    return f"{1 if t < 0 else 0}{abs(t):03d}"


def _kt_int(kt: float) -> int:
    return int(math.floor(kt + 0.5))


def _vector_mean(rows: list[dict]) -> tuple[Optional[float], Optional[float]]:
    """Mean wind (speed m/s, direction deg) as a vector average, so 350° and 010° average to 360°."""
    u = v = 0.0
    n = 0
    speeds = []
    for r in rows:
        s, d = r.get("wind_avg"), r.get("wind_dir")
        if s is None:
            continue
        speeds.append(s)
        if d is not None and s > 0:
            u += s * math.sin(math.radians(d))
            v += s * math.cos(math.radians(d))
            n += 1
    if not speeds:
        return None, None
    speed = sum(speeds) / len(speeds)
    direction = (math.degrees(math.atan2(u, v)) + 360) % 360 if n and (u or v) else None
    return speed, direction


def _dir_range(rows: list[dict], mean_dir: float) -> tuple[float, float]:
    """Smallest and largest direction around the mean, as offsets (deg) from it."""
    offs = [((r["wind_dir"] - mean_dir + 540) % 360) - 180
            for r in rows if r.get("wind_dir") is not None and (r.get("wind_avg") or 0) > 0]
    return (min(offs), max(offs)) if offs else (0.0, 0.0)


def _round_dir(d: float) -> int:
    x = int(round(d / 10.0)) * 10 % 360
    return 360 if x == 0 else x


def build(rows: list[dict], *, ident: str, elev_m: Optional[float], window_min: int,
          now: Optional[float] = None, strikes: Optional[list[dict]] = None,
          rain_last_hr_mm: Optional[float] = None, pressure_3h_mb: Optional[float] = None) -> dict:
    """rows: observations inside the window (oldest first). strikes: [{ts, distance_km}] events.
    pressure_3h_mb: station pressure about 3 hours ago, for the 5appp tendency group."""
    now = now or time.time()
    rows = [r for r in rows if r.get("ts")]
    if not rows:
        return {"metar": None, "reason": "No readings in this window yet", "count": 0}
    last = rows[-1]
    end = last["ts"]
    t = time.gmtime(end)
    parts = ["METAR", ident, f"{t.tm_mday:02d}{t.tm_hour:02d}{t.tm_min:02d}Z", "AUTO"]
    decoded: dict[str, Any] = {"window_min": window_min, "count": len(rows), "from_ts": rows[0]["ts"], "to_ts": end}

    # ---- wind ----
    spd, mdir = _vector_mean(rows)
    gusts = [r["wind_gust"] for r in rows if r.get("wind_gust") is not None]
    kt = wx.ms_to_kt(spd) if spd is not None else None
    peak_kt = wx.ms_to_kt(max(gusts)) if gusts else None
    # Gusts (FMH-1): peak vs lull over the last 10 minutes differ by 10 kt or more; report the 10-minute peak.
    last10 = [r for r in rows if r["ts"] > end - 600]
    g10 = [r["wind_gust"] for r in last10 if r.get("wind_gust") is not None]
    l10 = [r["wind_lull"] if r.get("wind_lull") is not None else r.get("wind_avg") for r in last10]
    l10 = [x for x in l10 if x is not None]
    gust10_kt = wx.ms_to_kt(max(g10)) if g10 else None
    lull10_kt = wx.ms_to_kt(min(l10)) if l10 else None
    if kt is None:
        parts.append("/////KT")
    elif _kt_int(kt) < 1:
        parts.append("00000KT")
        decoded["wind"] = "Calm"
    else:
        lo, hi = _dir_range(rows, mdir) if mdir is not None else (0, 0)
        swing = hi - lo
        k = _kt_int(kt)
        g = (_kt_int(gust10_kt) if gust10_kt is not None and lull10_kt is not None
             and gust10_kt - lull10_kt >= 10 and _kt_int(gust10_kt) > k else None)
        dir_txt = "VRB" if (mdir is None or swing >= 180 or (swing >= 60 and k <= 6)) else f"{_round_dir(mdir):03d}"
        parts.append(f"{dir_txt}{k:02d}{f'G{g:02d}' if g else ''}KT")
        if dir_txt != "VRB" and swing >= 60 and k > 6:
            parts.append(f"{_round_dir(mdir + lo):03d}V{_round_dir(mdir + hi):03d}")
        decoded["wind"] = (f"{'Variable' if dir_txt == 'VRB' else f'{_round_dir(mdir):03d}°'} at {k} kt"
                           + (f", gusting {g} kt" if g else "")
                           + (f", varying {_round_dir(mdir + lo):03d}°–{_round_dir(mdir + hi):03d}°" if dir_txt != "VRB" and swing >= 60 and k > 6 else ""))

    # ---- present weather ----
    wx_groups = []
    minutes = max(1.0, (end - rows[0]["ts"]) / 60 + 1)
    rain_mm = sum(r.get("rain_mm") or 0 for r in rows)
    # Intensity from the recent rate: the last 10 minutes even in 60-minute mode, so "RA" means now.
    # Divide by the minutes the rows cover (a Tempest reports every 5 min in power-save mode).
    recent = [r for r in rows if r["ts"] > end - 600]
    step = recent[0].get("interval_min") or 1
    span_min = max(1.0, (recent[-1]["ts"] - recent[0]["ts"]) / 60 + step)
    rate_in_hr = (wx.mm_to_in(sum(r.get("rain_mm") or 0 for r in recent)) or 0) * 60 / span_min
    hail = any((r.get("precip_type") or 0) in (2, 3) for r in recent)
    raining = rate_in_hr > 0
    # Lightning (FAA automated rules): only the last 15 minutes, distances in nautical miles.
    # TS within 5 NM, VCTS 5-10 NM, LTG DSNT 10-30 NM.
    near_km = []
    for s in strikes or []:
        if s.get("distance_km") is not None and (s.get("ts") or end) > end - 900:
            near_km.append(s["distance_km"])
    for r in rows:
        if r["ts"] > end - 900 and (r.get("strike_count") or 0) > 0 and r.get("strike_dist_km") is not None:
            near_km.append(r["strike_dist_km"])
    near = [k / 1.852 for k in near_km]  # NM
    closest_nm = min(near) if near else None
    ts_here = closest_nm is not None and closest_nm <= 5
    ts_vc = closest_nm is not None and 5 < closest_nm <= 10
    if raining or hail:
        inten = "+" if rate_in_hr > 0.30 else "-" if rate_in_hr <= 0.10 else ""
        wx_groups.append(f"{inten}{'TS' if ts_here else ''}{'RA' if raining else ''}{'GR' if hail else ''}")
    elif ts_here:
        wx_groups.append("TS")
    if ts_vc:
        wx_groups.append("VCTS")
    parts += wx_groups
    decoded["weather"] = ", ".join(_describe(w) for w in wx_groups) or "None detected"

    # ---- temperature / dew point (means over the window) ----
    temps = [r["temp_c"] for r in rows if r.get("temp_c") is not None]
    rhs = [r["rh"] for r in rows if r.get("rh") is not None]
    t_c = sum(temps) / len(temps) if temps else None
    rh = sum(rhs) / len(rhs) if rhs else None
    td_c = wx.dew_point_c(t_c, rh) if t_c is not None and rh is not None else None
    parts.append(f"{_temp_group(t_c)}/{_temp_group(td_c)}")
    decoded["temp_f"], decoded["dew_f"] = wx.c_to_f(t_c), wx.c_to_f(td_c)

    # ---- altimeter ----
    pres = [r["station_mb"] for r in rows if r.get("station_mb") is not None]
    stn = sum(pres) / len(pres) if pres else None
    altim = wx.altimeter_setting_mb(stn, elev_m) if stn is not None and elev_m is not None else None
    parts.append(f"A{int(math.floor(wx.mb_to_inhg(altim) * 100)):04d}" if altim else "A////")
    decoded["altimeter_inhg"] = wx.mb_to_inhg(altim)

    # ---- remarks ----
    rmk = ["RMK", "TEMPEST", "NO VIS OR SKY SENSOR"]
    if peak_kt is not None and _kt_int(peak_kt) > 25:
        pk = max(rows, key=lambda r: r.get("wind_gust") or 0)
        pt = time.gmtime(pk["ts"])
        d = pk.get("wind_dir")
        if d is not None:
            rmk.append(f"PK WND {_round_dir(d):03d}{_kt_int(peak_kt):02d}/{pt.tm_hour:02d}{pt.tm_min:02d}")
    dist = [x for x in near if 10 < x <= 30]
    if dist and not ts_here and not ts_vc:
        rmk.append("LTG DSNT")
    if stn is not None and t_c is not None and elev_m is not None:
        slp = wx.sea_level_pressure_mb(stn, elev_m, t_c)
        if slp:
            rmk.append(f"SLP{int(round(slp * 10)) % 1000:03d}")
            decoded["slp_mb"] = slp
    hr_mm = rain_last_hr_mm if rain_last_hr_mm is not None else (rain_mm if window_min >= 60 else None)
    if hr_mm is not None and hr_mm > 0:
        hund = int(math.floor((wx.mm_to_in(hr_mm) or 0) * 100 + 0.5))
        rmk.append(f"P{hund:04d}")  # P0000 is a trace (under 0.005 in)
    if t_c is not None and td_c is not None:
        rmk.append(f"T{_tenths(t_c)}{_tenths(td_c)}")
    last_p = next((r["station_mb"] for r in reversed(rows) if r.get("station_mb") is not None), None)
    if pressure_3h_mb is not None and last_p is not None:
        ch = last_p - pressure_3h_mb
        a = 2 if ch > 0.05 else 7 if ch < -0.05 else 4
        rmk.append(f"5{a}{int(round(abs(ch) * 10)):03d}")
        decoded["tendency_3h_mb"] = ch
    parts += rmk
    decoded["rain_window_in"] = wx.mm_to_in(rain_mm)
    decoded["rain_rate_inhr"] = rate_in_hr
    decoded["closest_lightning_sm"] = closest_nm * 1.852 / 1.609344 if closest_nm is not None else None
    decoded["peak_gust_kt"] = peak_kt
    decoded["age_s"] = int(now - end)
    decoded["minutes_covered"] = round(minutes)
    return {"metar": " ".join(parts), "decoded": decoded, "count": len(rows)}


_WX = {"TS": "thunderstorm", "VCTS": "thunderstorm in the vicinity", "RA": "rain", "GR": "hail"}


def _describe(group: str) -> str:
    g = group
    lead = "Light " if g.startswith("-") else "Heavy " if g.startswith("+") else ""
    g = g.lstrip("+-")
    if g == "VCTS":
        return "Thunderstorm in the vicinity (5–10 NM)"
    words = []
    if g.startswith("TS"):
        words.append("thunderstorm with" if len(g) > 2 else "thunderstorm")
        g = g[2:]
    for code in ("RA", "GR"):
        if code in g:
            words.append(_WX[code])
    text = " ".join(words).replace("with rain hail", "with rain and hail").replace("rain hail", "rain and hail")
    return (lead + text).strip().capitalize() if not lead else lead + text
