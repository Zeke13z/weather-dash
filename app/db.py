"""SQLite history store. One row per station observation (normally 1 per minute),
plus a table of individual lightning strikes. Values are stored in SI units,
exactly as the Tempest reports them; conversion happens at the API edge."""
from __future__ import annotations

import sqlite3
import threading
from datetime import datetime
from pathlib import Path
from typing import Any, Iterable, Optional
from zoneinfo import ZoneInfo

from . import wx

SCHEMA = """
CREATE TABLE IF NOT EXISTS obs (
    ts INTEGER PRIMARY KEY,
    local_date TEXT NOT NULL,
    wind_lull REAL, wind_avg REAL, wind_gust REAL, wind_dir REAL,
    station_mb REAL, slp_mb REAL, temp_c REAL, rh REAL, dew_c REAL,
    lux REAL, uv REAL, solar REAL,
    rain_mm REAL, precip_type INTEGER,
    strike_dist_km REAL, strike_count INTEGER,
    battery REAL, interval_min REAL
);
CREATE INDEX IF NOT EXISTS obs_local_date ON obs(local_date);
CREATE INDEX IF NOT EXISTS obs_strikes ON obs(ts) WHERE strike_count > 0;
CREATE TABLE IF NOT EXISTS strikes (
    ts INTEGER NOT NULL,
    distance_km REAL,
    energy REAL,
    PRIMARY KEY (ts, distance_km)
);
CREATE TABLE IF NOT EXISTS meta (key TEXT PRIMARY KEY, value TEXT);
"""


class History:
    def __init__(self, path: str, tz: str, elev_m: float):
        Path(path).parent.mkdir(parents=True, exist_ok=True)
        self.path = path
        self.conn = sqlite3.connect(path, check_same_thread=False)
        self.conn.row_factory = sqlite3.Row
        self.conn.execute("PRAGMA journal_mode=WAL")
        self.conn.executescript(SCHEMA)
        self.lock = threading.Lock()
        self.tz = ZoneInfo(tz)
        self.elev_m = elev_m

    def set_location(self, tz: str, elev_m: float) -> None:
        self.tz = ZoneInfo(tz)
        self.elev_m = elev_m

    # ---- writes -------------------------------------------------------------

    def _row(self, ob: list[Any]) -> tuple:
        def g(i):
            return ob[i] if len(ob) > i else None
        ts = int(ob[0])
        temp, rh, stn = g(7), g(8), g(6)
        dew = wx.dew_point_c(temp, rh)
        slp = wx.sea_level_pressure_mb(stn, self.elev_m, temp)
        local_date = datetime.fromtimestamp(ts, self.tz).strftime("%Y-%m-%d")
        return (ts, local_date, g(1), g(2), g(3), g(4), stn, slp, temp, rh, dew,
                g(9), g(10), g(11), g(12), g(13), g(14), g(15), g(16), g(17))

    def add_obs(self, obs: Iterable[list[Any]]) -> int:
        rows = [self._row(o) for o in obs if o and o[0]]
        if not rows:
            return 0
        with self.lock:
            cur = self.conn.executemany(
                "INSERT OR IGNORE INTO obs VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)", rows)
            self.conn.commit()
            return cur.rowcount

    def add_strike(self, ts: int, distance_km: float, energy: float) -> None:
        with self.lock:
            self.conn.execute("INSERT OR IGNORE INTO strikes VALUES (?,?,?)", (ts, distance_km, energy))
            self.conn.commit()

    def set_meta(self, key: str, value: str) -> None:
        with self.lock:
            self.conn.execute("INSERT OR REPLACE INTO meta VALUES (?,?)", (key, value))
            self.conn.commit()

    def get_meta(self, key: str) -> Optional[str]:
        row = self.conn.execute("SELECT value FROM meta WHERE key=?", (key,)).fetchone()
        return row["value"] if row else None

    # ---- reads --------------------------------------------------------------

    def latest(self) -> Optional[sqlite3.Row]:
        return self.conn.execute("SELECT * FROM obs ORDER BY ts DESC LIMIT 1").fetchone()

    def latest_ts(self) -> Optional[int]:
        row = self.conn.execute("SELECT MAX(ts) AS t FROM obs").fetchone()
        return row["t"] if row and row["t"] else None

    def count(self) -> int:
        return self.conn.execute("SELECT COUNT(*) AS n FROM obs").fetchone()["n"]

    def first_ts(self) -> Optional[int]:
        row = self.conn.execute("SELECT MIN(ts) AS t FROM obs").fetchone()
        return row["t"] if row else None

    def value_near(self, column: str, ts: int, window: int = 600) -> Optional[float]:
        """Value of `column` from the observation closest to ts (within window s)."""
        assert column.isidentifier()
        row = self.conn.execute(
            f"SELECT {column} AS v FROM obs WHERE ts BETWEEN ? AND ? AND {column} IS NOT NULL "
            f"ORDER BY ABS(ts - ?) LIMIT 1", (ts - window, ts + window, ts)).fetchone()
        return row["v"] if row else None

    def series(self, start: int, end: int, bucket: int) -> list[dict]:
        rows = self.conn.execute(
            """SELECT (ts / :b) * :b AS t,
                      AVG(temp_c) AS temp_c, AVG(dew_c) AS dew_c, AVG(rh) AS rh,
                      AVG(slp_mb) AS slp_mb, AVG(station_mb) AS station_mb,
                      AVG(wind_avg) AS wind_avg, MAX(wind_gust) AS wind_gust,
                      SUM(rain_mm) AS rain_mm, AVG(solar) AS solar, MAX(uv) AS uv,
                      SUM(strike_count) AS strikes
               FROM obs WHERE ts BETWEEN :s AND :e GROUP BY t ORDER BY t""",
            {"b": bucket, "s": start, "e": end}).fetchall()
        return [dict(r) for r in rows]

    def winds(self, start: int, end: int) -> list[tuple[float, float]]:
        rows = self.conn.execute(
            "SELECT wind_dir, wind_avg FROM obs WHERE ts BETWEEN ? AND ? AND wind_avg IS NOT NULL",
            (start, end)).fetchall()
        return [(r["wind_dir"], r["wind_avg"]) for r in rows]

    def rain_since(self, start: int) -> float:
        row = self.conn.execute("SELECT COALESCE(SUM(rain_mm),0) AS r FROM obs WHERE ts >= ?", (start,)).fetchone()
        return row["r"]

    def rain_for_date(self, local_date: str) -> float:
        row = self.conn.execute("SELECT COALESCE(SUM(rain_mm),0) AS r FROM obs WHERE local_date=?",
                                (local_date,)).fetchone()
        return row["r"]

    def strikes_since(self, start: int) -> list[dict]:
        rows = self.conn.execute("SELECT * FROM strikes WHERE ts >= ? ORDER BY ts", (start,)).fetchall()
        return [dict(r) for r in rows]

    def daily(self, start_date: str | None = None, end_date: str | None = None) -> list[dict]:
        q = """SELECT local_date,
                      MIN(temp_c) AS tmin, MAX(temp_c) AS tmax, AVG(temp_c) AS tavg,
                      MIN(dew_c) AS dmin, MAX(dew_c) AS dmax,
                      MAX(wind_gust) AS gust_max, AVG(wind_avg) AS wind_avg,
                      COALESCE(SUM(rain_mm),0) AS rain_mm,
                      COALESCE(SUM(strike_count),0) AS strikes,
                      MIN(slp_mb) AS pmin, MAX(slp_mb) AS pmax,
                      MAX(uv) AS uv_max, MAX(solar) AS solar_max,
                      COUNT(*) AS n
               FROM obs"""
        args: list[Any] = []
        where = []
        if start_date:
            where.append("local_date >= ?")
            args.append(start_date)
        if end_date:
            where.append("local_date <= ?")
            args.append(end_date)
        if where:
            q += " WHERE " + " AND ".join(where)
        q += " GROUP BY local_date ORDER BY local_date"
        return [dict(r) for r in self.conn.execute(q, args).fetchall()]

    def records(self) -> dict:
        """All-time and per-month extremes computed from daily summaries."""
        days = [d for d in self.daily() if d["n"] >= 60]  # skip days with too little data
        if not days:
            return {"days": 0}

        def best(key, fn):
            vals = [d for d in days if d[key] is not None]
            if not vals:
                return None
            d = fn(vals, key=lambda x: x[key])
            return {"value": d[key], "date": d["local_date"]}

        out = {
            "days": len(days),
            "since": days[0]["local_date"],
            "high": best("tmax", max),
            "low": best("tmin", min),
            "gust": best("gust_max", max),
            "rain_day": best("rain_mm", max),
            "strikes_day": best("strikes", max),
            "pressure_high": best("pmax", max),
            "pressure_low": best("pmin", min),
            "uv": best("uv_max", max),
            "total_rain_mm": sum(d["rain_mm"] or 0 for d in days),
        }
        # Year-to-date rain.
        year = datetime.now(self.tz).strftime("%Y")
        out["ytd_rain_mm"] = sum(d["rain_mm"] or 0 for d in days if d["local_date"].startswith(year))
        month = datetime.now(self.tz).strftime("%Y-%m")
        out["mtd_rain_mm"] = sum(d["rain_mm"] or 0 for d in days if d["local_date"].startswith(month))
        return out

    def on_this_day(self, month_day: str) -> list[dict]:
        """Daily summaries for this calendar date in prior years (MM-DD)."""
        return [d for d in self.daily() if d["local_date"][5:] == month_day]
