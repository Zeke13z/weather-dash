"""Demo mode: a simulated Tempest so the dashboard can run (and be developed)
without a token or internet. Data is shaped exactly like real obs_st /
rapid_wind / evt_strike messages and flows through the same code paths.

The simulation is a deterministic function of time plus a little noise:
a seasonal North Texas diurnal cycle, a slow pressure wave with a frontal
passage every few days, and a short thunderstorm cell every 6 hours so rain,
gusts and lightning show up on screen."""
from __future__ import annotations

import asyncio
import math
import os
import random
import time
from datetime import datetime, timedelta
from typing import TYPE_CHECKING

from . import wx

if TYPE_CHECKING:
    from .service import Service

STORM_PERIOD = 6 * 3600


FORCED = os.getenv("DEMO_WEATHER", "auto").strip().lower()  # auto | storm | clear


def _storm(ts: float) -> float:
    """0..1 storm intensity; brief peaks every STORM_PERIOD seconds, and only
    one cell in three actually produces weather."""
    if FORCED == "storm" and ts > time.time() - 120:
        return 0.75
    if FORCED == "clear" and ts > time.time() - 120:
        return 0.0
    if int(ts // STORM_PERIOD) % 3:
        return 0.0
    phase = (ts % STORM_PERIOD) / STORM_PERIOD
    return max(0.0, math.sin(math.pi * phase / 0.09)) if phase < 0.09 else 0.0


def simulate(ts: float, elev_m: float, rnd: random.Random) -> list:
    local = datetime.fromtimestamp(ts)
    doy = local.timetuple().tm_yday
    hour = local.hour + local.minute / 60
    seasonal_mean = 66 - 19 * math.cos(2 * math.pi * (doy - 20) / 365)  # deg F
    amp = 11
    diurnal = -math.cos(2 * math.pi * (hour - 3) / 24)  # min near 03-06, max mid-afternoon
    front = math.sin(2 * math.pi * ts / (4.3 * 86400))
    storm = _storm(ts)
    t_f = seasonal_mean + amp * diurnal + 7 * front - 12 * storm + rnd.gauss(0, 0.3)
    td_f = min(t_f - 1, seasonal_mean - 17 + 7 * front + 4 * diurnal + 6 * storm + rnd.gauss(0, 0.3))
    t_c = wx.f_to_c(t_f)
    td_c = wx.f_to_c(td_f)
    rh = max(5.0, min(100.0, 100 * wx.sat_vapor_pressure_mb(td_c) / wx.sat_vapor_pressure_mb(t_c)))
    slp = 1016 - 9 * front + 2.2 * math.sin(2 * math.pi * hour / 12) - 3 * storm + rnd.gauss(0, 0.05)
    station = slp * math.exp(-9.80665 * elev_m / (287.05 * (t_c + 273.15 + 0.0065 * elev_m / 2)))
    wind_dir = (190 + 140 * max(0.0, -front) + 25 * math.sin(ts / 5000) + 60 * storm) % 360
    wind_avg = max(0.0, 3.2 + 2.2 * math.sin(2 * math.pi * (hour - 9) / 24) + 2.5 * abs(front) + 5 * storm
                   + rnd.gauss(0, 0.4))
    wind_gust = wind_avg * (1.3 + 0.35 * rnd.random()) + 3 * storm
    wind_lull = wind_avg * 0.5
    sun = max(0.0, math.sin(math.pi * (hour - 7) / 10.3)) if 7 <= hour <= 17.3 else 0.0
    cloud = 0.25 + 0.2 * front + 0.6 * storm
    solar = 620 * sun * (1 - 0.75 * max(0, min(1, cloud)))
    lux = solar * 120
    uv = solar / 100
    rain_mm = 0.0
    precip_type = 0
    if storm > 0.15:
        rain_mm = round(0.5 * storm ** 1.6 * (0.6 + 0.8 * rnd.random()), 2)
        precip_type = 1
    strikes = 0
    dist = 0.0
    if storm > 0.35 and rnd.random() < storm:
        strikes = rnd.randint(1, 4)
        dist = max(1.0, 28 * (1 - storm) + rnd.gauss(0, 2))
    return [int(ts), round(wind_lull, 2), round(wind_avg, 2), round(wind_gust, 2), round(wind_dir),
            3, round(station, 2), round(t_c, 2), round(rh, 1), round(lux), round(uv, 1), round(solar),
            rain_mm, precip_type, round(dist), strikes, 2.65, 1]


class MockStation:
    def __init__(self, svc: "Service"):
        self.svc = svc
        self.rnd = random.Random(42)
        st = svc.station
        svc.account_name = "Demo Station"
        st.name = svc.s.home_name if svc.s.home_name != "Home" else svc.account_name
        st.station_id = 0
        st.device_id = 0

    async def seed_history(self, days: int) -> None:
        now = int(time.time()) // 60 * 60
        latest = self.svc.db.latest_ts() or 0
        start = max(latest + 60, now - days * 86400)
        batch = []
        for ts in range(start, now, 60):
            batch.append(simulate(ts, self.svc.station.elev_m, self.rnd))
            if len(batch) >= 5000:
                self.svc.db.add_obs(batch)
                batch = []
        self.svc.db.add_obs(batch)
        for ts in range(start, now, 60):
            if _storm(ts) > 0.4 and self.rnd.random() < 0.3:
                self.svc.db.add_strike(ts + self.rnd.randint(0, 59), max(1, 25 * (1 - _storm(ts))), 1000)

    async def run(self) -> None:
        self.install_synthetic_externals()
        next_obs = time.time()
        while True:
            now = time.time()
            if now >= next_obs:
                ob = simulate(int(now), self.svc.station.elev_m, self.rnd)
                await self.svc.handle_message({"type": "obs_st", "obs": [ob], "_source": "demo"})
                next_obs = now + 60
            storm = _storm(now)
            ob = self.svc.last_obs
            base = (ob[2] if ob else 3.0)
            spd = max(0.0, base + self.rnd.gauss(0, 0.6 + 1.5 * storm))
            direction = ((ob[4] if ob else 180) + self.rnd.gauss(0, 12)) % 360
            await self.svc.handle_message({"type": "rapid_wind", "ob": [int(now), round(spd, 2), round(direction)],
                                           "_source": "demo"})
            if storm > 0.35 and self.rnd.random() < 0.25 * storm:
                await self.svc.handle_message({"type": "evt_strike", "_source": "demo", "evt": [
                    int(now), max(1, round(28 * (1 - storm) + self.rnd.gauss(0, 2))), self.rnd.randint(500, 9000)]})
            if not self.svc.home_model:
                self.install_synthetic_externals()
            await asyncio.sleep(3)

    # ---- synthetic forecast / cities / METARs when the internet is unreachable

    def install_synthetic_externals(self) -> None:
        svc = self.svc
        if svc.home_model is None:
            svc.home_model = self._place(svc.station.lat, svc.station.lon, 0)
        if not svc.places:
            svc.places = [{"name": c.name, **self._place(c.lat, c.lon, i + 1)} for i, c in enumerate(svc.s.cities)]
        if not svc.airports:
            from .external import decode_metar
            out = []
            for i, a in enumerate(svc.airport_defs()):
                m = self._metar(a.icao, a.lat, a.lon, a.elev_ft, i)
                decoded = decode_metar(m, a.elev_ft)
                out.append({"icao": a.icao, "name": a.name, "lat": a.lat, "lon": a.lon, "elev_ft": a.elev_ft,
                            "metar": decoded, "metar_history": [m["rawOb"]],
                            "taf": self._taf(a.icao),
                            "runways": svc._runway_winds(a, decoded) if decoded["wind_dir"] is not None else [],
                            "model": self._place(a.lat, a.lon, i + 5)["current"], "model_hourly": [],
                            "demo": True})
            svc.airports = out
        if svc.sounding is None:
            svc.sounding = self._sounding()

    def _place(self, lat: float, lon: float, seed: int) -> dict:
        rnd = random.Random(seed + int(time.time() // 3600))
        now = datetime.now()
        icons = [("Clear", "clear"), ("Partly cloudy", "partly-cloudy"), ("Overcast", "cloudy"),
                 ("Rain", "rain"), ("Thunderstorms", "thunderstorm"), ("Mostly clear", "mostly-clear")]
        days = []
        for i in range(10):
            d = now + timedelta(days=i)
            base = 58 + 9 * math.sin(i / 1.7 + seed) + rnd.gauss(0, 2)
            text, icon = icons[(i * 3 + seed) % len(icons)]
            pp = {"rain": 70, "thunderstorm": 80}.get(icon, rnd.randint(0, 20))
            days.append({"date": d.strftime("%Y-%m-%d"), "code": None, "text": text, "icon": icon,
                         "high_f": round(base + 10), "low_f": round(base - 9 + (i == 2) * -16),
                         "precip_prob": pp, "precip_in": round(pp / 120, 2) if pp > 40 else 0,
                         "wind_kt": rnd.randint(6, 18), "gust_kt": rnd.randint(14, 28), "wind_dir": rnd.randint(0, 359),
                         "uv": rnd.randint(2, 5),
                         "sunrise": d.replace(hour=7, minute=12).isoformat(timespec="minutes"),
                         "sunset": d.replace(hour=17, minute=22).isoformat(timespec="minutes")})
        hours = []
        for i in range(48):
            t = now.replace(minute=0, second=0, microsecond=0) + timedelta(hours=i)
            ob = simulate(t.timestamp(), 180, rnd)
            hours.append({"time": t.isoformat(timespec="minutes"), "temp_f": wx.c_to_f(ob[7]) + seed,
                          "precip_prob": int(90 * _storm(t.timestamp()) + rnd.randint(0, 10)),
                          "text": "Partly cloudy", "icon": "partly-cloudy" if 7 <= t.hour <= 17 else "clear",
                          "wind_kt": wx.ms_to_kt(ob[2]), "wind_dir": ob[4], "gust_kt": wx.ms_to_kt(ob[3]),
                          "is_day": 1 if 7 <= t.hour <= 17 else 0})
        ob = simulate(time.time(), 180, rnd)
        t_f = wx.c_to_f(ob[7]) + seed * 0.7
        return {"lat": lat, "lon": lon, "current": {
            "text": "Partly cloudy", "icon": "partly-cloudy", "temp_f": t_f, "rh": ob[8],
            "dew_f": wx.c_to_f(wx.dew_point_c(ob[7], ob[8])), "feels_f": t_f - 2,
            "wind_kt": wx.ms_to_kt(ob[2]), "wind_dir": ob[4], "gust_kt": wx.ms_to_kt(ob[3]),
            "slp_inhg": 30.02, "cloud": 40, "cloud_low": 25, "cloud_mid": 15, "cloud_high": 30,
            "visibility_sm": 10, "cape": 420, "lifted_index": -1.5, "freezing_level_ft": 9800,
            "is_day": 1 if 7 <= datetime.now().hour <= 17 else 0},
            "daily": days, "hourly": hours, "demo": True}

    def _metar(self, icao: str, lat: float, lon: float, elev_ft: float, i: int) -> dict:
        ob = simulate(time.time() - i * 400, elev_ft / 3.28084, self.rnd)
        t, td = round(ob[7]), round(wx.dew_point_c(ob[7], ob[8]))
        wdir = int(round(ob[4] / 10) * 10) or 360
        wspd = round(wx.ms_to_kt(ob[2]) + 2)
        gust = round(wx.ms_to_kt(ob[3]) + 4)
        altim_inhg = wx.mb_to_inhg(wx.altimeter_setting_mb(ob[6], elev_ft / 3.28084))
        clouds = [("FEW", 4500), ("BKN", 2800 + 600 * i), ("OVC", 9000)][: 1 + i % 3]
        z = datetime.utcnow().strftime("%d%H%MZ")
        sky = " ".join(f"{c}{b // 100:03d}" for c, b in clouds)
        g = f"G{gust:02d}" if gust - wspd >= 10 else ""
        tt = lambda v: f"M{abs(v):02d}" if v < 0 else f"{v:02d}"  # noqa: E731
        raw = f"{icao} {z} {wdir:03d}{wspd:02d}{g}KT 10SM {sky} {tt(t)}/{tt(td)} A{round(altim_inhg * 100):04d} RMK AO2 (DEMO)"
        return {"icaoId": icao, "rawOb": raw, "obsTime": int(time.time()), "temp": t, "dewp": td,
                "wdir": wdir, "wspd": wspd, "wgst": gust if g else None, "visib": "10+",
                "altim": altim_inhg / 0.0295299830714, "clouds": [{"cover": c, "base": b} for c, b in clouds],
                "name": icao, "lat": lat, "lon": lon}

    def _taf(self, icao: str) -> str:
        z = datetime.utcnow()
        d = z.strftime("%d")
        return (f"TAF {icao} {d}{z.strftime('%H')}20Z {d}{z.strftime('%H')}/{(z + timedelta(days=1)).strftime('%d%H')} "
                f"18012G20KT P6SM SCT040 BKN250\n  FM{d}2200 20008KT P6SM BKN035\n"
                f"  TEMPO {d}23/{d}02 4SM TSRA BKN025CB\n  FM{(z + timedelta(days=1)).strftime('%d')}0400 34015G25KT P6SM SKC (DEMO)")

    def _sounding(self) -> dict:
        from .external import LEVELS
        levels = []
        for p in LEVELS:
            z_m = 44330.8 * (1 - (p / 1013.25) ** 0.190263)
            t = 18 - 6.5 * z_m / 1000 + (2.5 if 850 <= p <= 900 else 0)
            t = max(t, -56)
            td = t - (2 + (1000 - p) / 18) if p > 700 else t - 22
            levels.append({"p": p, "t_c": round(t, 1), "td_c": round(td, 1),
                           "wspd_kt": round(8 + (1000 - p) / 9), "wdir": (200 + (1000 - p) / 10) % 360,
                           "z_ft": z_m * 3.28084})
        return {"profiles": [{"time": datetime.now().strftime("%Y-%m-%dT%H:00"), "levels": levels}], "demo": True}
