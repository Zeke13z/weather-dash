"""The app's live state and the background tasks that keep it fresh."""
from __future__ import annotations

import asyncio
import collections
import json
import logging
import os
import time
from datetime import datetime, timedelta
from typing import Any, Optional
from zoneinfo import ZoneInfo

import httpx

from . import wx
from .config import KNOWN_AIRPORTS, Airport, Settings
from .db import History
from .external import External, decode_metar
from . import peers as peerlib
from . import stationmetar
from .tempest import RateLimiter, TempestRest, udp_listener, websocket_loop

log = logging.getLogger("service")

# Tempest better_forecast icon names -> the dashboard's icon set.
TEMPEST_ICONS = {
    "clear-day": "clear", "clear-night": "clear", "cloudy": "cloudy", "foggy": "fog",
    "partly-cloudy-day": "partly-cloudy", "partly-cloudy-night": "partly-cloudy",
    "possibly-rainy-day": "rain", "possibly-rainy-night": "rain", "rainy": "rain",
    "possibly-sleet-day": "sleet", "possibly-sleet-night": "sleet", "sleet": "sleet",
    "possibly-snow-day": "snow", "possibly-snow-night": "snow", "snow": "snow",
    "possibly-thunderstorm-day": "thunderstorm", "possibly-thunderstorm-night": "thunderstorm",
    "thunderstorm": "thunderstorm", "windy": "windy",
}


class Station:
    def __init__(self, s: Settings):
        self.name = s.home_name
        self.station_id: Optional[int] = int(s.station_id) if s.station_id.isdigit() else None
        self.device_id: Optional[int] = None
        self.serial: Optional[str] = None
        self.lat = s.home_lat
        self.lon = s.home_lon
        self.elev_m = s.home_elev_m
        self.timezone = s.timezone

    def as_dict(self) -> dict:
        return {"name": self.name, "station_id": self.station_id, "device_id": self.device_id,
                "lat": self.lat, "lon": self.lon, "elev_m": self.elev_m,
                "elev_ft": wx.m_to_ft(self.elev_m), "timezone": self.timezone}


class Service:
    def __init__(self, settings: Settings):
        self.s = settings
        self.station = Station(settings)
        db_path = settings.db_path
        if settings.is_demo and db_path.endswith(".db"):
            db_path = db_path[:-3] + ".demo.db"
        self.db = History(db_path, settings.timezone, settings.home_elev_m)
        self._cache: dict[str, tuple[Any, Any]] = {}
        # Saved edits from the Settings page override env defaults.
        from .settings_store import SettingsStore
        self.account_name = "Home"  # name from the Tempest account (or "Demo Station")
        self.settings_store = SettingsStore(settings, settings.db_path)
        if settings.home_name and settings.home_name != "Home":
            self.station.name = settings.home_name
        self.client = httpx.AsyncClient(follow_redirects=True)
        self.limiter = RateLimiter(self.s.rest_budget_per_min)
        self.rest = TempestRest(settings.tempest_token, self.limiter, self.client) if settings.tempest_token else None
        self.ext = External(self.client, settings.user_agent)

        self.last_obs: Optional[list] = None
        self.last_obs_source = ""
        self.last_obs_at = 0.0
        self.rapid: Optional[dict] = None
        # Last ~5 minutes of 3-second wind (about 100 samples) for the Wind trace.
        self.rapid_hist: collections.deque = collections.deque(maxlen=150)
        self.ws_status = "off"
        self.udp_active = False
        self.last_udp_at = 0.0
        self.tempest_forecast: Optional[dict] = None
        self.home_model: Optional[dict] = None
        self.places: list[dict] = []
        self.airports: list[dict] = []
        self.sounding: Optional[dict] = None
        self.nws_alerts: list[dict] = []
        self.errors: dict[str, str] = {}
        self.updated: dict[str, float] = {}
        self.subscribers: set[asyncio.Queue] = set()
        self._wakes: dict[str, asyncio.Event] = {}
        self._models_lock = asyncio.Lock()
        self._airport_models: dict[str, dict] = {}
        # Other people's stations (Compare page): latest obs per station id, model per id.
        self.peer_obs: dict[int, dict] = {}
        self._peer_dbs: dict[int, History] = {}  # each added station's own history, from when it was added
        self._peer_models: dict[int, dict] = {}
        self.peer_ws_status = "off"
        self._peer_task: Optional[asyncio.Task] = None
        self._peers_lock = asyncio.Lock()
        self._peer_retry_at = 0.0
        self.tasks: list[asyncio.Task] = []
        from .insights import Insights
        self.insights = Insights(self)

    # ---- pub/sub for Server-Sent Events -------------------------------------

    def subscribe(self) -> asyncio.Queue:
        q: asyncio.Queue = asyncio.Queue(maxsize=200)
        self.subscribers.add(q)
        return q

    def unsubscribe(self, q: asyncio.Queue) -> None:
        self.subscribers.discard(q)

    def publish(self, event: str, data: Any) -> None:
        payload = json.dumps(data, default=str)
        for q in list(self.subscribers):
            try:
                q.put_nowait((event, payload))
            except asyncio.QueueFull:
                pass

    # ---- lifecycle ----------------------------------------------------------

    async def start(self) -> None:
        if self.s.is_demo:
            from .mock import MockStation
            log.warning("No TEMPEST_TOKEN set: running in DEMO mode with simulated station data.")
            self.mock = MockStation(self)
            await self.mock.seed_history(days=min(self.s.backfill_days, 30))
            self.tasks.append(asyncio.create_task(self.mock.run()))
        else:
            self.tasks.append(asyncio.create_task(self._tempest_boot()))
        self.udp = None
        if self.s.use_udp and not self.s.is_demo:
            self.udp = await udp_listener(self.s.udp_port, self.handle_message)
        self.tasks.append(asyncio.create_task(self._loop(self.poll_models, "openmeteo_poll_seconds", "open-meteo")))
        self.tasks.append(asyncio.create_task(self._loop(self.poll_aviation, "metar_poll_seconds", "aviation")))
        self.tasks.append(asyncio.create_task(self._loop(self.poll_nws, "nws_alerts_poll_seconds", "nws")))
        self.tasks.append(asyncio.create_task(self._loop(self.tick, 30, "tick")))
        self.tasks.append(asyncio.create_task(self._loop(self.insights.tick, 60, "insight")))

    async def _tempest_boot(self) -> None:
        """Find the station (retrying until the API is reachable), then start feeds."""
        delay = 10
        while True:
            try:
                await self.discover()
                self.errors.pop("discover", None)
                break
            except asyncio.CancelledError:
                raise
            except Exception as exc:  # noqa: BLE001
                msg = str(exc).replace(self.s.tempest_token, "***")
                self.errors["discover"] = msg
                log.warning("Could not reach Tempest to find the station (%s); retrying in %ss", msg, delay)
                await asyncio.sleep(delay)
                delay = min(delay * 2, 300)
        if self.s.use_websocket and self.station.device_id:
            self.ws_status = "connecting"
            self.tasks.append(asyncio.create_task(websocket_loop(
                self.s.tempest_token, self.station.device_id, self.handle_message, self._ws_status)))
        self.tasks.append(asyncio.create_task(self._loop(self.poll_obs, "obs_poll_seconds", "obs")))
        self.tasks.append(asyncio.create_task(self._loop(self.poll_forecast, "forecast_poll_seconds", "forecast")))
        self.tasks.append(asyncio.create_task(self._safe(self.backfill(), "backfill")))
        self.tasks.append(asyncio.create_task(self._safe(self.peers_changed(refresh_models=True), "peers")))
        # Station coordinates may have changed from the defaults; refresh models now.
        await self._safe(self.poll_models(), "open-meteo")
        await self._safe(self.poll_nws(), "nws")

    async def stop(self) -> None:
        if self._peer_task:
            self.tasks.append(self._peer_task)
        for t in self.tasks:
            t.cancel()
        await asyncio.gather(*self.tasks, return_exceptions=True)
        if self.udp:
            self.udp.close()
        await self.client.aclose()
        self.db.conn.close()
        for pdb in self._peer_dbs.values():
            pdb.conn.close()

    def _ws_status(self, status: str) -> None:
        self.ws_status = status

    async def _safe(self, coro, name: str) -> bool:
        try:
            await coro
            self.errors.pop(name, None)
            return True
        except asyncio.CancelledError:
            raise
        except Exception as exc:  # noqa: BLE001
            msg = str(exc).replace(self.s.tempest_token, "***") if self.s.tempest_token else str(exc)
            self.errors[name] = msg
            log.warning("%s failed: %s", name, msg)
            return False

    async def _loop(self, fn, every, name: str) -> None:
        """Run fn forever. `every` is seconds, or the name of a Settings field.
        When that setting changes, apply_settings() wakes the loop so the new
        interval counts from the last run instead of after the old sleep ends."""
        wake = self._wakes.setdefault(name, asyncio.Event())
        while True:
            last = time.monotonic()
            if await self._safe(fn(), name):
                self.updated[name] = time.time()
            while True:
                interval = getattr(self.s, every) if isinstance(every, str) else every
                remaining = last + max(5, int(interval)) - time.monotonic()
                if remaining <= 0:
                    break
                try:
                    await asyncio.wait_for(wake.wait(), remaining)
                    wake.clear()  # interval changed: recompute the remaining time
                except asyncio.TimeoutError:
                    break

    def apply_settings(self, changed: set[str]) -> None:
        """React to edits from the Settings page without a restart."""
        if "home_name" in changed:
            self.station.name = (self.s.home_name if self.s.home_name and self.s.home_name != "Home"
                                 else self.account_name)
        if "rest_budget_per_min" in changed:
            self.limiter.set_rate(self.s.rest_budget_per_min)
        if any(k.endswith("_poll_seconds") for k in changed):
            for ev in self._wakes.values():
                ev.set()
        if changed & {"cities", "airports", "mag_declination"}:
            self.tasks = [t for t in self.tasks if not t.done()]
            self.tasks.append(asyncio.create_task(self._refresh_places()))
        if "tempest_stations" in changed:
            self.tasks = [t for t in self.tasks if not t.done()]
            self.tasks.append(asyncio.create_task(self._safe(self.peers_changed(refresh_models=True), "peers")))
        self._cache.pop("current", None)
        if any((k.startswith("ai_") and k != "ai_refresh_minutes") or k.endswith("_api_key")
               or k.startswith("units_") for k in changed):
            self.insights.invalidate()  # picked up by the next minute's check
            self.publish("insight", {"station": "*"})
        if any(k.startswith("units_") for k in changed) or "map_base" in changed:
            self.publish("display", {"units": self.s.units(), "map_base": self.s.map_base})
        self.publish("alerts", self.alerts())

    async def _refresh_places(self) -> None:
        models_ok = await self._safe(self.poll_models(), "open-meteo")
        if self.s.is_demo:
            if not models_ok:
                self.places = []
            self.airports = []
            self.mock.install_synthetic_externals()
            self.publish("places", self.places)
            self.publish("airports", self.airports)
        else:
            await self._safe(self.poll_aviation(), "aviation")

    # ---- Tempest ------------------------------------------------------------

    async def discover(self) -> None:
        data = await self.rest.stations()
        stations = data.get("stations") or []
        if not stations:
            raise RuntimeError("Token is valid but no stations were returned")
        chosen = next((st for st in stations if st.get("station_id") == self.station.station_id), stations[0])
        st = self.station
        st.station_id = chosen["station_id"]
        self.account_name = chosen.get("public_name") or chosen.get("name") or "Home"
        st.name = self.s.home_name if self.s.home_name != "Home" else self.account_name
        st.lat = chosen.get("latitude", st.lat)
        st.lon = chosen.get("longitude", st.lon)
        st.timezone = chosen.get("timezone") or st.timezone
        st.elev_m = (chosen.get("station_meta") or {}).get("elevation", st.elev_m)
        for dev in chosen.get("devices", []):
            if dev.get("device_type") == "ST":
                st.device_id = dev["device_id"]
                st.serial = dev.get("serial_number")
        if not st.device_id:
            log.warning("Station %s has no Tempest (ST) device; only the forecast will work", st.station_id)
        self.db.set_location(st.timezone, st.elev_m)
        log.info("Using station %s (%s), device %s", st.station_id, st.name, st.device_id)

    async def backfill(self) -> None:
        """Fill history: the last BACKFILL_DAYS on first run, then any gap since
        the app last ran. One REST call per day, paced by the shared limiter."""
        if not self.station.device_id:
            return
        # Days already fetched completely are remembered, so a restart (or a day
        # that failed) resumes where it left off instead of being skipped forever.
        done = set(json.loads(self.db.get_meta("backfill_done") or "[]"))
        tz = self._tz()
        today = datetime.now(tz).date()
        failed = 0
        for offset in range(self.s.backfill_days, -1, -1):
            day = (today - timedelta(days=offset)).isoformat()
            # Today and yesterday are always refetched to close gaps from downtime.
            if day in done and offset > 1:
                continue
            try:
                data = await self.rest.device_obs(self.station.device_id, day_offset=offset)
            except Exception as exc:  # noqa: BLE001
                failed += 1
                log.warning("Backfill %s failed: %s", day, str(exc).replace(self.s.tempest_token, "***"))
                continue
            added = self.db.add_obs(data.get("obs") or [])
            if added:
                log.info("Backfilled %s observations for %s", added, day)
            if offset > 1:
                done.add(day)
                self.db.set_meta("backfill_done", json.dumps(sorted(done)))
        self._cache.pop("records-home", None)
        if failed:
            raise RuntimeError(f"{failed} day(s) failed to backfill; they will be retried on next start")

    async def poll_obs(self) -> None:
        """REST fallback. Tempest makes one full observation per minute, so polling
        faster than that returns the same record; when the WebSocket or UDP feed
        is live we skip the call entirely and save the budget."""
        if not self.station.device_id:
            return
        if self.last_obs and time.time() - self.last_obs[0] < 150:
            return
        data = await self.rest.device_obs(self.station.device_id)
        obs = data.get("obs") or []
        if obs:
            await self.ingest_obs(obs[-1], "rest")

    async def poll_forecast(self) -> None:
        self.tempest_forecast = await self.rest.better_forecast(self.station.station_id)
        self.publish("forecast", self.forecast())

    async def handle_message(self, msg: dict) -> None:
        kind = msg.get("type")
        source = msg.get("_source", "")
        if source == "udp":
            # Only trust packets from our own device (other hubs may share the LAN),
            # and only once discovery has set the station's time zone and elevation.
            sn = msg.get("serial_number")
            if not self.station.serial or (sn and sn != self.station.serial):
                return
            self.udp_active = True
            self.last_udp_at = time.time()
        elif msg.get("device_id") and self.station.device_id and msg["device_id"] != self.station.device_id:
            return  # not our device
        if kind == "obs_st":
            for ob in msg.get("obs") or []:
                await self.ingest_obs(ob, source)
        elif kind == "rapid_wind":
            ob = msg.get("ob") or []
            if len(ob) >= 3:
                self.rapid = {"ts": ob[0], "wind_kt": wx.ms_to_kt(ob[1]), "wind_dir": ob[2], "source": source}
                if not self.rapid_hist or ob[0] > self.rapid_hist[-1]["ts"]:
                    self.rapid_hist.append({"ts": ob[0], "kt": self.rapid["wind_kt"], "dir": ob[2]})
                self.publish("wind", self.rapid)
        elif kind == "evt_strike":
            evt = msg.get("evt") or []
            if len(evt) >= 3:
                self.db.add_strike(int(evt[0]), evt[1], evt[2])
                self.publish("strike", {"ts": evt[0], "distance_sm": wx.km_to_sm(evt[1]), "energy": evt[2]})
        elif kind == "evt_precip":
            self.publish("precip_start", {"ts": (msg.get("evt") or [time.time()])[0]})

    async def ingest_obs(self, ob: list, source: str) -> None:
        if not ob:
            return
        self.db.add_obs([ob])
        if self.last_obs is None or ob[0] > self.last_obs[0]:
            self.last_obs = list(ob)
            self.last_obs_source = source
            self.last_obs_at = time.time()
            self.publish("current", self.current())

    async def tick(self) -> None:
        """Periodic housekeeping: re-evaluate alerts so they expire on time."""
        self.publish("alerts", self.alerts())
        if self._peer_retry_at and time.time() > self._peer_retry_at and not self._peers_lock.locked():
            self._peer_retry_at = 0.0
            self.tasks = [t for t in self.tasks if not t.done()]
            self.tasks.append(asyncio.create_task(self._safe(self.peers_changed(refresh_models=True), "peers")))

    # ---- other people's stations (Compare page) ------------------------------

    async def lookup_peer(self, station_id: int, timeout: float = 15) -> dict:
        """Name, location and device of any public Tempest station (1 REST call)."""
        if not self.rest:
            raise ValueError("Adding Tempest stations needs a Tempest token (the demo can't look them up)")
        try:
            data = await asyncio.wait_for(self.rest.station_meta(station_id), timeout)
        except asyncio.TimeoutError:
            raise ValueError("Tempest didn't answer. Try again in a minute.") from None
        except RuntimeError as exc:
            if any(f"HTTP {code}" in str(exc) for code in (401, 403, 404)):
                raise ValueError(f"Station {station_id} wasn't found, or it isn't public") from None
            raise ValueError("Tempest didn't answer. Try again in a minute.") from None
        stations = data.get("stations") or []
        if not stations:
            raise ValueError(f"Station {station_id} wasn't found, or it isn't public")
        meta = peerlib.shape_meta(stations[0])
        if not meta["device_id"]:
            raise ValueError(f"{meta['name']} has no Tempest sensor, so there's nothing to compare")
        return meta

    async def peers_changed(self, refresh_models: bool = False) -> None:
        """Fill in missing names/locations, restart the peers' live feed, refresh models."""
        if self.s.is_demo:
            return
        async with self._peers_lock:  # a save during a slow lookup waits its turn
            missing = []
            for p in self.s.tempest_stations:
                if p.get("device_id") and p.get("lat") is not None and p.get("timezone"):
                    continue
                try:
                    meta = await self.lookup_peer(int(p["id"]), timeout=60)
                except ValueError as exc:
                    missing.append(str(exc))
                    continue
                if p.get("name") and p["name"] != f"Station {p['id']}":
                    meta.pop("name", None)  # keep a name the user chose
                p.update(meta)
                if p["id"] in self._peer_dbs:
                    self._peer_dbs[p["id"]].set_location(self._tz_named(p.get("timezone")).key, p.get("elev_m") or 0)
            if missing:
                self.errors["peers"] = "; ".join(missing)
                self._peer_retry_at = time.time() + 600  # tick() tries again in 10 min
            else:
                self.errors.pop("peers", None)
                self._peer_retry_at = 0.0
            keep = {p["id"] for p in self.s.tempest_stations}
            self.peer_obs = {k: v for k, v in self.peer_obs.items() if k in keep}
            for pid in [k for k in self._peer_dbs if k not in keep]:
                self._peer_dbs.pop(pid).conn.close()  # the file stays, so re-adding keeps its history
            self._restart_peer_feed()
        if refresh_models and self.s.tempest_stations:
            await self._safe(self.poll_models(), "open-meteo")
        self.publish("compare", self.compare())

    def _restart_peer_feed(self) -> None:
        if self._peer_task:
            self._peer_task.cancel()
            self._peer_task = None
        devices = sorted({int(p["device_id"]) for p in self.s.tempest_stations
                          if p.get("device_id") and p["id"] != self.station.station_id})
        if not devices or not self.s.use_websocket or not self.s.tempest_token:
            self.peer_ws_status = "off"
            return
        self.peer_ws_status = "connecting"
        self._peer_task = asyncio.create_task(websocket_loop(
            self.s.tempest_token, devices, self.handle_peer_message, self._peer_ws_state,
            rapid=False, label="Tempest WebSocket (other stations)"))

    def _peer_ws_state(self, status: str) -> None:
        self.peer_ws_status = status

    def peer(self, station_id: Any) -> Optional[dict]:
        """An added station's saved entry, by number (int or str)."""
        return next((p for p in self.s.tempest_stations
                     if str(p["id"]) == str(station_id) and p["id"] != self.station.station_id), None)

    def peer_db(self, peer: dict) -> History:
        """Each added station keeps its own history file next to ours: <data>/peers/<id>.db.
        Tempest won't share their past readings with our token, so it starts when they're added."""
        pid = peer["id"]
        db = self._peer_dbs.get(pid)
        if db is None:
            folder = os.path.join(os.path.dirname(os.path.abspath(self.db.path)), "peers")
            os.makedirs(folder, exist_ok=True)
            tz = self._tz_named(peer.get("timezone")).key
            db = History(os.path.join(folder, f"{int(pid)}.db"), tz, peer.get("elev_m") or 0)
            self._peer_dbs[pid] = db
        return db

    async def handle_peer_message(self, msg: dict) -> None:
        kind = msg.get("type")
        dev = msg.get("device_id")
        peer = next((p for p in self.s.tempest_stations if p.get("device_id") == dev), None)
        if not peer or peer["id"] == self.station.station_id:
            return
        if kind == "evt_strike":
            evt = msg.get("evt") or []
            if len(evt) >= 3:
                self.peer_db(peer).add_strike(int(evt[0]), evt[1], evt[2])
            return
        if kind != "obs_st":
            return
        obs = [o for o in (msg.get("obs") or []) if o]
        if not obs:
            return
        self.peer_db(peer).add_obs(obs)
        ob = obs[-1]
        old = self.peer_obs.get(peer["id"])
        if old and old["ob"][0] >= ob[0]:
            return
        self.peer_obs[peer["id"]] = {"ob": list(ob), "summary": msg.get("summary") or {}, "at": time.time()}
        self.publish("compare", self.compare())
        self.publish("station", {"id": peer["id"], "ts": ob[0]})

    def compare(self) -> dict:
        """Your station next to each added station, with a comfort score each."""
        now_ts = time.time()
        st = self.station
        rows = []
        c = self.current()
        if c:
            fc = self.forecast()
            today = (fc.get("daily") or [{}])[0]
            home = {
                "ts": c["ts"], "temp_f": c["temp_f"], "rh": c["rh"], "dew_f": c["dew_f"],
                "feels_f": c["feels_f"], "wind_kt": c["wind_kt"], "gust_kt": c["gust_kt"],
                "wind_dir": c["wind_dir"], "rain_today_in": c["rain_today_in"],
                "rain_rate_inhr": c["rain_rate_inhr"], "rain_last_hr_in": c["rain_last_hr_in"],
                "pressure_inhg": c["altimeter_inhg"], "pressure_trend": c["pressure_trend"].get("label"),
                "uv": c["uv"], "solar_wm2": c["solar_wm2"], "lightning": c["lightning"],
            }
            now = fc.get("now") or {}
            rows.append({"kind": "home", "id": st.station_id, "name": st.name, "lat": st.lat, "lon": st.lon,
                         "distance_mi": 0, **home, "text": now.get("text"), "icon": now.get("icon"),
                         "is_day": now.get("is_day"), "today": {k: today.get(k) for k in ("high_f", "low_f", "precip_prob")}})
        for p in self.s.tempest_stations:
            if p["id"] == st.station_id:
                continue
            row = {"kind": "station", "id": p["id"], "name": p.get("name") or f"Station {p['id']}",
                   "lat": p.get("lat"), "lon": p.get("lon"),
                   "distance_mi": peerlib.distance_mi(st.lat, st.lon, p.get("lat"), p.get("lon")),
                   "url": f"https://tempestwx.com/station/{p['id']}/"}
            got = self.peer_obs.get(p["id"])
            if got:
                row.update(peerlib.peer_reading(got["ob"], got["summary"], p.get("elev_m")))
            model = self._peer_models.get(p["id"]) or {}
            mc = model.get("current") or {}
            day = (model.get("daily") or [{}])[0]
            row.update({"text": mc.get("text"), "icon": mc.get("icon"), "is_day": mc.get("is_day"),
                        "today": {k: day.get(k) for k in ("high_f", "low_f", "precip_prob")}})
            if not got:
                row["waiting"] = True
            rows.append(row)
        for r in rows:
            fresh = r.get("ts") and now_ts - r["ts"] < 20 * 60
            r["stale"] = bool(r.get("ts")) and not fresh
            r["score"], r["reasons"] = peerlib.comfort_score(r, now_ts, self.s.units()) if fresh else (None, [])
        scored = [r for r in rows if r["score"] is not None]
        top = max((r["score"] for r in scored), default=None)
        best_ids = [r["id"] for r in scored if r["score"] == top] if len(scored) > 1 else []
        return {"rows": rows, "best_ids": best_ids,
                "feed": self.peer_ws_status if not self.s.is_demo else "demo",
                "error": self.errors.get("peers")}

    def station_metar(self, station: str = "home", window_min: int = 10) -> dict:
        """A METAR-style report built from your station's (or an added station's) readings."""
        window = 60 if window_min >= 60 else 10
        choices = [{"id": "home", "name": self.station.name}] + [
            {"id": str(p["id"]), "name": p.get("name") or f"Station {p['id']}"}
            for p in self.s.tempest_stations if p["id"] != self.station.station_id]
        base = {"window_min": window, "station": station, "choices": choices}
        if station in ("home", "", str(self.station.station_id)):
            db, elev, ident, name, note = self.db, self.station.elev_m, self.s.metar_ident, self.station.name, None
        else:
            p = self.peer(station)
            if not p:
                return {**base, "metar": None, "reason": "That station isn't in your list"}
            db, elev, name = self.peer_db(p), p.get("elev_m"), p.get("name")
            ident = f"T{str(p['id'])[-3:]:0>3}"
            note = None
        latest = db.latest_ts()
        if not latest:
            return {**base, "metar": None, "name": name,
                    "reason": "No readings yet" if db is self.db else "Waiting for this station's readings (about one a minute)"}
        start = latest - window * 60 + 1
        rows = [dict(r) for r in db.conn.execute(
            "SELECT * FROM obs WHERE ts BETWEEN ? AND ? ORDER BY ts", (start, latest)).fetchall()]
        if db is not self.db:
            covered = (latest - (db.first_ts() or latest)) / 60 + 1
            if covered < window:
                note = f"Only {round(covered)} min of readings so far (this station's history starts when it was added)"
        out = stationmetar.build(
            rows, ident=ident, elev_m=elev, window_min=window,
            strikes=db.strikes_since(latest - 900), rain_last_hr_mm=db.rain_since(latest - 3599),
            pressure_3h_mb=db.value_near("station_mb", latest - 10800))
        return {**base, **out, "name": name, "note": note}

    # ---- third party --------------------------------------------------------

    def airport_defs(self) -> list[Airport]:
        out = []
        for icao in self.s.airports:
            out.append(KNOWN_AIRPORTS.get(icao) or Airport(icao, icao, 0, 0, 0, []))
        return out

    async def poll_models(self) -> None:
        # Snapshot the lists and serialise calls: a Settings save can change them
        # while a request is in flight, which would pair names with wrong results.
        async with self._models_lock:
            cities = list(self.s.cities)
            apts = [a for a in self.airport_defs() if a.lat]
            peers = [p for p in self.s.tempest_stations if p.get("lat") is not None and p.get("lon") is not None]
            coords = [(self.station.lat, self.station.lon)]
            coords += [(c.lat, c.lon) for c in cities]
            coords += [(a.lat, a.lon) for a in apts]
            coords += [(p["lat"], p["lon"]) for p in peers]
            results = await self.ext.places(coords)
            if results:
                self.home_model = results[0]
                n, na = len(cities), len(apts)
                self.places = [{"name": c.name, **r} for c, r in zip(cities, results[1:1 + n])]
                self._airport_models = {a.icao: r for a, r in zip(apts, results[1 + n:1 + n + na])}
                self._peer_models = {p["id"]: r for p, r in zip(peers, results[1 + n + na:])}
        try:
            self.sounding = await self.ext.sounding(self.station.lat, self.station.lon)
            self.errors.pop("sounding", None)
        except Exception as exc:  # noqa: BLE001
            self.errors["sounding"] = str(exc)
        self.publish("places", self.places)

    async def poll_aviation(self) -> None:
        ids = self.s.airports
        try:
            metars = await self.ext.metars(ids)
            self.errors.pop("metar", None)
        except Exception as exc:  # noqa: BLE001
            self.errors["metar"] = str(exc)
            return  # keep the last good METARs rather than blanking every airport
        try:
            tafs = await self.ext.tafs(ids)
            self.errors.pop("taf", None)
            self._tafs = tafs
        except Exception as exc:  # noqa: BLE001
            self.errors["taf"] = str(exc)
            tafs = getattr(self, "_tafs", {})
        if not metars and self.s.is_demo and self.airports:
            return  # keep the simulated METARs when offline in demo mode
        models = getattr(self, "_airport_models", {})
        out = []
        for a in self.airport_defs():
            history = metars.get(a.icao, [])
            if history and not a.lat:
                # Airport not in the built-in list: take position/elevation from the METAR.
                m0 = history[0]
                try:
                    a = Airport(a.icao, m0.get("name") or a.icao, float(m0.get("lat") or 0),
                                float(m0.get("lon") or 0), float(m0.get("elev") or 0) * 3.28084, [])
                except (TypeError, ValueError):
                    pass
            decoded = decode_metar(history[0], a.elev_ft) if history else None
            runways = []
            if decoded and decoded["wind_dir"] is not None and decoded["wind_kt"] is not None:
                runways = self._runway_winds(a, decoded)
            taf = tafs.get(a.icao)
            out.append({
                "icao": a.icao, "name": (decoded or {}).get("name") or a.name, "lat": a.lat, "lon": a.lon,
                "elev_ft": a.elev_ft, "metar": decoded,
                "metar_history": [m.get("rawOb") for m in history[:6]],
                "taf": taf.get("rawTAF") if taf else None,
                "runways": runways,
                "model": (models.get(a.icao) or {}).get("current"),
                "model_hourly": (models.get(a.icao) or {}).get("hourly", [])[:12],
            })
        self.airports = out
        self.publish("airports", out)

    def _runway_winds(self, a: Airport, m: dict) -> list[dict]:
        rows = []
        for pair in a.runways:
            for end in pair.split("/"):
                mag = wx.runway_heading(end)
                true = (mag + self.s.mag_declination) % 360
                head, cross = wx.wind_components(m["wind_dir"], m["wind_kt"], true)
                gust_cross = None
                if m.get("gust_kt"):
                    _, gust_cross = wx.wind_components(m["wind_dir"], m["gust_kt"], true)
                rows.append({"runway": end, "heading_mag": mag, "headwind_kt": head,
                             "crosswind_kt": cross, "gust_crosswind_kt": gust_cross})
        rows.sort(key=lambda r: -r["headwind_kt"])
        return rows

    async def poll_nws(self) -> None:
        self.nws_alerts = await self.ext.nws_alerts(self.station.lat, self.station.lon)
        self.publish("alerts", self.alerts())

    # ---- views --------------------------------------------------------------

    def _tz(self) -> ZoneInfo:
        return ZoneInfo(self.station.timezone)

    def current(self) -> Optional[dict]:
        """Memoized per observation (and per 30 s so 'age' fields stay fresh);
        it's called by forecast(), alerts() and every API request."""
        if not self.last_obs:
            return None
        key = (self.last_obs[0], int(time.time() // 30), self.rapid and self.rapid.get("ts"))
        hit = self._cache.get("current")
        if hit and hit[0] == key:
            return hit[1]
        rapid = self.rapid if self.rapid and time.time() - self.rapid["ts"] < 60 else None
        val = self._build_current(self.last_obs, self.db, self.station.elev_m, self._tz(), rapid, self.last_obs_source)
        self._cache["current"] = (key, val)
        return val

    def peer_current(self, p: dict) -> Optional[dict]:
        """The same "right now" numbers as current(), for an added station."""
        got = self.peer_obs.get(p["id"])
        if not got:
            return None
        key = (got["ob"][0], int(time.time() // 30))
        hit = self._cache.get(f"current-{p['id']}")
        if hit and hit[0] == key:
            return hit[1]
        tz = self._tz_named(p.get("timezone"))
        val = self._build_current(got["ob"], self.peer_db(p), p.get("elev_m") or 0, tz, None, "websocket")
        self._cache[f"current-{p['id']}"] = (key, val)
        return val

    def _tz_named(self, name: Optional[str]) -> ZoneInfo:
        try:
            return ZoneInfo(name) if name else self._tz()
        except Exception:  # noqa: BLE001
            return self._tz()

    def records(self, compute, key: str = "home") -> Any:
        """Records scan all history, so cache them for 10 minutes (per station)."""
        hit = self._cache.get(f"records-{key}")
        if hit and time.time() - hit[0] < 600:
            return hit[1]
        val = compute()
        self._cache[f"records-{key}"] = (time.time(), val)
        return val

    def _build_current(self, ob: list, db: History, elev: Optional[float], tz: ZoneInfo,
                       rapid: Optional[dict], source: str) -> dict:

        def g(i):
            return ob[i] if len(ob) > i else None

        ts = int(ob[0])
        t_c, rh, stn = g(7), g(8), g(6)
        td_c = wx.dew_point_c(t_c, rh)
        t_f, td_f = wx.c_to_f(t_c), wx.c_to_f(td_c)
        wind_kt, gust_kt, lull_kt = wx.ms_to_kt(g(2)), wx.ms_to_kt(g(3)), wx.ms_to_kt(g(1))
        altim = wx.altimeter_setting_mb(stn, elev)
        slp = wx.sea_level_pressure_mb(stn, elev, t_c)
        interval = g(17) or 1
        rain_rate = (wx.mm_to_in(g(12) or 0) or 0) * 60 / max(1, interval)
        now_local = datetime.fromtimestamp(ts, tz)
        today = now_local.strftime("%Y-%m-%d")
        yesterday = (now_local - timedelta(days=1)).strftime("%Y-%m-%d")
        hi = lo = gust_today = None
        stats = db.conn.execute(
            "SELECT MAX(temp_c) hi, MIN(temp_c) lo, MAX(wind_gust) g FROM obs WHERE local_date=?",
            (today,)).fetchone()
        if stats:
            hi, lo, gust_today = wx.c_to_f(stats["hi"]), wx.c_to_f(stats["lo"]), wx.ms_to_kt(stats["g"])

        trend = {}
        for hours in (1, 3, 6, 12, 24):
            past = db.value_near("station_mb", ts - hours * 3600)
            trend[f"d{hours}h_inhg"] = None if past is None or stn is None else wx.mb_to_inhg(stn - past)
        temp_trend_1h = None
        past_t = db.value_near("temp_c", ts - 3600)
        if past_t is not None and t_c is not None:
            temp_trend_1h = (t_c - past_t) * 9 / 5

        strikes_3h = db.strikes_since(ts - 3 * 3600)
        last_strike = strikes_3h[-1] if strikes_3h else None
        strike_1h = sum(1 for s in strikes_3h if s["ts"] >= ts - 3600)
        # Counts from obs records too (covers REST-only operation where events are not seen).
        cnt = db.conn.execute(
            "SELECT COALESCE(SUM(strike_count),0) c FROM obs WHERE ts >= ?", (ts - 3600,)).fetchone()["c"]
        cnt3 = db.conn.execute(
            "SELECT COALESCE(SUM(strike_count),0) c FROM obs WHERE ts >= ?", (ts - 10800,)).fetchone()["c"]
        last_obs_strike = db.conn.execute(
            "SELECT ts, strike_dist_km FROM obs WHERE strike_count > 0 ORDER BY ts DESC LIMIT 1").fetchone()
        if not last_strike and last_obs_strike:
            last_strike = {"ts": last_obs_strike["ts"], "distance_km": last_obs_strike["strike_dist_km"]}

        bf = wx.beaufort(wind_kt)
        return {
            "ts": ts, "source": source,
            "temp_f": t_f, "dew_f": td_f, "rh": rh,
            "spread_f": None if t_f is None or td_f is None else t_f - td_f,
            "feels_f": wx.feels_like_f(t_f, rh, wind_kt),
            "heat_index_f": wx.heat_index_f(t_f, rh),
            "wind_chill_f": wx.wind_chill_f(t_f, (wind_kt or 0) * 1.150779),
            "wet_bulb_f": wx.c_to_f(wx.wet_bulb_c(t_c, rh)),
            "temp_trend_1h_f": temp_trend_1h,
            "high_today_f": hi, "low_today_f": lo, "gust_today_kt": gust_today,
            "wind_kt": wind_kt, "wind_lull_kt": lull_kt, "gust_kt": gust_kt,
            "wind_dir": g(4), "wind_cardinal": wx.cardinal(g(4)),
            "beaufort": bf[0], "beaufort_text": bf[1], "rapid": rapid,
            "station_inhg": wx.mb_to_inhg(stn), "altimeter_inhg": wx.mb_to_inhg(altim),
            "slp_inhg": wx.mb_to_inhg(slp), "slp_mb": slp,
            "pressure_trend": {**trend, "label": wx.pressure_tendency_label(trend.get("d3h_inhg"))},
            "pressure_alt_ft": wx.pressure_altitude_ft(stn),
            "density_alt_ft": wx.density_altitude_ft(stn, t_c, td_c),
            "cloud_base_ft": wx.lcl_ft_agl(t_c, td_c),
            "air_density": wx.air_density(stn, t_c) if stn and t_c is not None else None,
            "rain_rate_inhr": rain_rate, "rain_intensity": wx.rain_intensity(rain_rate),
            "precip_type": wx.precip_type_name(g(13)),
            "rain_today_in": wx.mm_to_in(db.rain_for_date(today)),
            "rain_yesterday_in": wx.mm_to_in(db.rain_for_date(yesterday)),
            "rain_last_hr_in": wx.mm_to_in(db.rain_since(ts - 3600)),
            "uv": g(10), "solar_wm2": g(11), "lux": g(9),
            "lightning": {
                "count_1h": max(cnt, strike_1h), "count_3h": max(cnt3, len(strikes_3h)),
                "last_ts": last_strike["ts"] if last_strike else None,
                "last_distance_sm": wx.km_to_sm(last_strike["distance_km"]) if last_strike else None,
            },
            "battery_v": g(16),
        }

    def forecast(self) -> dict:
        """10-day daily + hourly, Tempest's own forecast first, Open-Meteo filling gaps."""
        return self._build_forecast(self.home_model or {}, self.tempest_forecast, self.current())

    def peer_forecast(self, p: dict) -> dict:
        """Added stations: Open-Meteo at their location (Tempest won't share their forecast with our token)."""
        return self._build_forecast(self._peer_models.get(p["id"]) or {}, None, self.peer_current(p))

    def _build_forecast(self, model: dict, tf: Optional[dict], cur: Optional[dict]) -> dict:
        model_days = {d["date"]: d for d in model.get("daily", [])}
        days: list[dict] = []
        hours: list[dict] = []
        summary_now = None
        source = "open-meteo"
        if tf and tf.get("forecast"):
            source = "tempest"
            tz = self._tz()
            for d in tf["forecast"].get("daily", []):
                date = datetime.fromtimestamp(d["day_start_local"], tz).strftime("%Y-%m-%d")
                m = model_days.get(date, {})
                days.append({
                    "date": date, "text": d.get("conditions"),
                    "icon": TEMPEST_ICONS.get(d.get("icon", ""), "cloudy"),
                    "high_f": d.get("air_temp_high"), "low_f": d.get("air_temp_low"),
                    "precip_prob": d.get("precip_probability"), "precip_type": d.get("precip_type"),
                    "precip_in": m.get("precip_in"),
                    "wind_kt": m.get("wind_kt"), "gust_kt": m.get("gust_kt"), "wind_dir": m.get("wind_dir"),
                    "uv": m.get("uv"),
                    "sunrise": datetime.fromtimestamp(d["sunrise"], tz).isoformat() if d.get("sunrise") else m.get("sunrise"),
                    "sunset": datetime.fromtimestamp(d["sunset"], tz).isoformat() if d.get("sunset") else m.get("sunset"),
                    "source": "tempest",
                })
            for h in tf["forecast"].get("hourly", [])[:48]:
                hours.append({
                    "time": datetime.fromtimestamp(h["time"], tz).isoformat(),
                    "temp_f": h.get("air_temperature"), "feels_f": h.get("feels_like"),
                    "precip_prob": h.get("precip_probability"), "precip_in": h.get("precip"),
                    "text": h.get("conditions"), "icon": TEMPEST_ICONS.get(h.get("icon", ""), "cloudy"),
                    "wind_kt": h.get("wind_avg"), "gust_kt": h.get("wind_gust"),
                    "wind_dir": h.get("wind_direction"), "rh": h.get("relative_humidity"),
                    "is_day": 0 if "night" in (h.get("icon") or "") else 1,
                })
            cc = tf.get("current_conditions") or {}
            summary_now = {"text": cc.get("conditions"), "icon": TEMPEST_ICONS.get(cc.get("icon", ""), "cloudy"),
                           "is_day": 0 if "night" in (cc.get("icon") or "") else 1}
        have = {d["date"] for d in days}
        for d in model.get("daily", []):
            if d["date"] not in have and len(days) < 10:
                days.append({**d, "source": "open-meteo"})
        days.sort(key=lambda d: d["date"])
        if not hours:
            hours = model.get("hourly", [])
        if summary_now is None and model.get("current"):
            c = model["current"]
            summary_now = {"text": c.get("text"), "icon": c.get("icon"), "is_day": c.get("is_day")}
        return {"source": source, "now": summary_now, "daily": days[:10], "hourly": hours[:48],
                "model_now": model.get("current"), "plain": self.plain_summary(days, hours, cur)}

    def plain_summary(self, days: list[dict], hours: list[dict], cur: Optional[dict] = None) -> list[str]:
        """A few sentences in everyday language for the front page."""
        lines: list[str] = []
        U = self.s.units()
        if cur and cur.get("temp_f") is not None:
            t = cur["temp_f"]
            feel = ("hot" if t >= 90 else "warm" if t >= 78 else "pleasant" if t >= 62
                    else "cool" if t >= 48 else "cold" if t >= 32 else "freezing")
            wind = cur.get("wind_kt") or 0
            windy = " and windy" if wind >= 17 else " and breezy" if wind >= 10 else ""
            lines.append(f"It's {feel}{windy} outside right now.")
        if days:
            today = days[0]
            if today.get("high_f") is not None and today.get("low_f") is not None:
                lines.append(f"Today: {today.get('text') or ''}, high {wx.show_temp(today['high_f'], U, False)}, low {wx.show_temp(today['low_f'], U, False)}.".replace(": ,", ":"))
        wet = [d for d in days[1:4] if (d.get("precip_prob") or 0) >= 50]
        if wet:
            d = wet[0]
            name = datetime.fromisoformat(d["date"]).strftime("%A")
            lines.append(f"Rain likely {name} ({round(d['precip_prob'])}% chance).")
        cold = [d for d in days[:3] if d.get("low_f") is not None and d["low_f"] <= 34]
        if cold:
            name = datetime.fromisoformat(cold[0]["date"]).strftime("%A")
            lines.append(f"Near or below freezing {name} night. Cover plants and bring pets in.")
        hot = [d for d in days[:3] if d.get("high_f") is not None and d["high_f"] >= 100]
        if hot:
            lines.append("Triple-digit heat ahead. Stay hydrated.")
        if days and len(days) >= 7:
            highs = [d["high_f"] for d in days[:7] if d.get("high_f") is not None]
            if highs:
                lines.append(f"This week ranges from {wx.show_temp(min(highs), U, False)} to {wx.show_temp(max(highs), U, False)} for highs.")
        return lines

    def alerts(self) -> list[dict]:
        s = self.s
        U = s.units()
        out: list[dict] = []
        now = time.time()
        cur = self.current()
        # Lightning: any strike within range during the window.
        window_start = int(now - s.alert_lightning_minutes * 60)
        def near(km):
            return km is not None and wx.km_to_sm(km) <= s.alert_lightning_sm

        strikes = [{**x, "n": 1} for x in self.db.strikes_since(window_start) if near(x["distance_km"])]
        if not strikes:
            rows = self.db.conn.execute(
                "SELECT ts, strike_dist_km, strike_count FROM obs WHERE ts >= ? AND strike_count > 0",
                (window_start,)).fetchall()
            strikes = [{"ts": r["ts"], "distance_km": r["strike_dist_km"], "n": r["strike_count"]} for r in rows
                       if near(r["strike_dist_km"])]
        if strikes:
            closest = min(wx.km_to_sm(x["distance_km"]) for x in strikes)
            total = sum(x["n"] for x in strikes)
            out.append({"id": "lightning", "event": "Lightning nearby", "severity": "Severe", "kind": "lightning",
                        "headline": f"{total} strike(s) within {wx.show_dist(s.alert_lightning_sm, U)} in the last "
                                    f"{s.alert_lightning_minutes} min. Closest {wx.show_dist(closest, U)}.",
                        "source": "Tempest"})
        if cur and cur.get("temp_f") is not None and cur["temp_f"] <= s.alert_freeze_f:
            out.append({"id": "freeze-now", "event": "Freezing now", "severity": "Moderate", "kind": "freeze",
                        "headline": f"It's {wx.show_temp(cur['temp_f'], U)} at the station.", "source": "Tempest"})
        else:
            fc = self.forecast()
            cold = [d for d in fc["daily"][:2] if d.get("low_f") is not None and d["low_f"] <= s.alert_freeze_f]
            if cold:
                d = cold[0]
                day = datetime.fromisoformat(d["date"]).strftime("%A")
                out.append({"id": "freeze-fc", "event": "Freeze expected", "severity": "Moderate", "kind": "freeze",
                            "headline": f"Low near {wx.show_temp(d['low_f'], U)} forecast {day}.", "source": "Forecast"})
        recent_gust = self.db.conn.execute(
            "SELECT MAX(wind_gust) g, MAX(wind_avg) w FROM obs WHERE ts >= ?", (int(now - 900),)).fetchone()
        g_kt = wx.ms_to_kt(recent_gust["g"]) if recent_gust and recent_gust["g"] is not None else 0
        w_kt = wx.ms_to_kt(recent_gust["w"]) if recent_gust and recent_gust["w"] is not None else 0
        if g_kt >= s.alert_gust_kt or w_kt >= s.alert_sustained_kt:
            out.append({"id": "wind", "event": "High wind", "severity": "Moderate", "kind": "wind",
                        "headline": f"Gusts to {wx.show_wind(g_kt, U)}, sustained {wx.show_wind(w_kt, U)} in the last 15 min.",
                        "source": "Tempest"})
        for a in self.nws_alerts:
            out.append({**{k: v for k, v in a.items() if k != "geometry"}, "kind": "nws"})
        return out

    def wind_trace(self, peer: Optional[dict], minutes: int) -> dict:
        """Wind samples for the hodograph-style Wind trace: 3-second wind for your station,
        1-minute readings for an added station (Tempest only sends those for other people's stations)."""
        minutes = max(1, min(5, int(minutes)))
        now = time.time()
        if peer is None:
            # Use the 3-second buffer only while it's live; window it on the newest sample's
            # own clock so a hub/server clock difference can't empty it.
            if self.rapid_hist and now - self.rapid_hist[-1]["ts"] < 60:
                end = self.rapid_hist[-1]["ts"]
                recent = [r for r in self.rapid_hist if r["ts"] > end - minutes * 60]
                return {"minutes": minutes, "source": "3-second", "samples": recent, "latest_ts": end}
            db = self.db
        else:
            db = self.peer_db(peer)
        latest = db.latest_ts()
        # 1-minute readings in the window ending now (plus a minute of slack for the next one to arrive).
        rows = db.conn.execute(
            "SELECT ts, wind_avg, wind_dir FROM obs WHERE ts > ? ORDER BY ts",
            (int(now) - minutes * 60 - 60,)).fetchall()
        return {"minutes": minutes, "source": "1-minute", "latest_ts": latest,
                "samples": [{"ts": r["ts"], "kt": wx.ms_to_kt(r["wind_avg"]), "dir": r["wind_dir"]}
                            for r in rows if r["wind_avg"] is not None]}

    def station_view(self, p: dict) -> dict:
        """What the home page needs to show an added station the same way as yours."""
        db = self.peer_db(p)
        return {
            "kind": "peer", "id": p["id"],
            # Until Tempest answers the lookup, borrow your location so the sky and map still draw.
            "station": {"name": p.get("name") or f"Station {p['id']}", "station_id": p["id"],
                        "lat": p["lat"] if p.get("lat") is not None else self.station.lat,
                        "lon": p["lon"] if p.get("lon") is not None else self.station.lon,
                        "elev_m": p.get("elev_m"), "elev_ft": wx.m_to_ft(p.get("elev_m")),
                        "timezone": self._tz_named(p.get("timezone")).key,
                        "url": f"https://tempestwx.com/station/{p['id']}/"},
            "current": self.peer_current(p), "forecast": self.peer_forecast(p),
            "history_since": db.first_ts(), "history_rows": db.count(),
            "feed": self.peer_ws_status if not self.s.is_demo else "demo",
        }

    def stations_list(self) -> list[dict]:
        """Home first, then each added station: for the station switcher."""
        return [{"id": "home", "name": self.station.name}] + [
            {"id": str(p["id"]), "name": p.get("name") or f"Station {p['id']}"}
            for p in self.s.tempest_stations if p["id"] != self.station.station_id]

    def status(self) -> dict:
        return {
            "demo": self.s.is_demo,
            "station": self.station.as_dict(),
            "websocket": self.ws_status if not self.s.is_demo else "demo",
            "udp": "receiving" if time.time() - self.last_udp_at < 120 else ("listening" if self.s.use_udp else "off"),
            "last_obs_source": self.last_obs_source,
            "last_obs_age_s": int(time.time() - self.last_obs_at) if self.last_obs_at else None,
            "rest_calls_last_min": self.limiter.last_minute(),
            "rest_budget_per_min": self.s.rest_budget_per_min,
            "history_rows": self.db.count(),
            "history_since": self.db.first_ts(),
            "errors": self.errors,
            "updated": self.updated,
            "units": self.s.units(), "map_base": self.s.map_base,
            "stations": self.stations_list(),
        }
