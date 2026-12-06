"""HTTP API + static dashboard."""
from __future__ import annotations

import asyncio
import logging
import time
from contextlib import asynccontextmanager
from datetime import datetime, timedelta
from pathlib import Path

import hmac

from fastapi import Body, FastAPI, HTTPException, Query, Request
from fastapi.responses import FileResponse, JSONResponse, StreamingResponse
from fastapi.staticfiles import StaticFiles

from . import updates, wx
from .config import settings
from .service import Service

logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s")
# httpx logs every request URL at INFO, and Tempest REST URLs carry the token.
for _name in ("httpx", "httpcore", "httpx2", "websockets"):
    logging.getLogger(_name).setLevel(logging.WARNING)
STATIC = Path(__file__).resolve().parent.parent / "static"

svc = Service(settings)


@asynccontextmanager
async def lifespan(app: FastAPI):
    await svc.start()
    good = asyncio.create_task(updates.mark_good_later())
    yield
    good.cancel()
    updates.clean_exit()  # a planned restart, not a crash
    await svc.stop()


app = FastAPI(title="Weather Dash", lifespan=lifespan)
app.mount("/static", StaticFiles(directory=STATIC), name="static")


@app.middleware("http")
async def no_cache_html(request: Request, call_next):
    resp = await call_next(request)
    if request.url.path.startswith("/api/") or request.url.path in ("/", "/aviation", "/compare", "/settings"):
        resp.headers["Cache-Control"] = "no-store"
    return resp


@app.get("/")
async def home():
    return FileResponse(STATIC / "index.html")


@app.get("/aviation")
async def aviation():
    return FileResponse(STATIC / "aviation.html")


@app.get("/compare")
async def compare_page():
    return FileResponse(STATIC / "compare.html")


@app.get("/settings")
async def settings_page():
    return FileResponse(STATIC / "settings.html")


@app.get("/api/settings")
async def get_settings():
    return {
        "fields": svc.settings_store.view(),
        "password_required": bool(settings.settings_password),
        "info": {
            "token_set": bool(settings.tempest_token), "demo": settings.is_demo,
            "station": svc.station.as_dict(), "timezone": settings.timezone,
            "db_path": svc.db.path, "settings_file": str(svc.settings_store.path),
        },
    }


def _check_password(request: Request) -> None:
    if settings.settings_password:
        given = request.headers.get("X-Settings-Password", "")
        if not hmac.compare_digest(given.encode(), settings.settings_password.encode()):
            raise HTTPException(status_code=401, detail="Wrong settings password")


@app.put("/api/settings")
async def put_settings(request: Request, changes: dict = Body(...)):
    _check_password(request)
    try:
        changed, restart = svc.settings_store.update(changes)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from None
    if changed:
        svc.apply_settings(changed)
    return {"changed": sorted(changed), "restart_needed": restart, "fields": svc.settings_store.view()}


@app.get("/api/geocode")
async def geocode(q: str = Query(..., min_length=2, max_length=80)):
    """City search for the Settings page (Open-Meteo geocoding, no key)."""
    try:
        return await svc.ext.geocode(q)
    except Exception as exc:  # noqa: BLE001
        logging.getLogger("geocode").warning("City search failed: %s", exc)
        raise HTTPException(status_code=502, detail="City search is unavailable right now") from None


@app.get("/api/tempest-station")
async def tempest_station(q: str = Query(..., min_length=1, max_length=200)):
    """Look up a public Tempest station by number or tempestwx.com link (Settings page)."""
    from .peers import parse_station_ref
    sid = parse_station_ref(q)
    if not sid:
        raise HTTPException(status_code=400, detail="Paste a station number like 123456 or a tempestwx.com/station/… link")
    if sid == svc.station.station_id:
        raise HTTPException(status_code=400, detail="That's your own station")
    try:
        return await svc.lookup_peer(sid)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from None


@app.get("/api/station-metar")
async def station_metar(station: str = Query("home", max_length=20), window: int = Query(10, ge=1, le=60)):
    """METAR-style report from Tempest readings: mean of the last 10 or 60 minutes."""
    return svc.station_metar(station, window)


@app.get("/api/compare")
async def compare():
    return svc.compare()


@app.get("/api/update")
async def update_info():
    return updates.running()


@app.post("/api/update/check")
async def update_check():
    try:
        return await updates.check(svc.client)
    except Exception as exc:  # noqa: BLE001
        logging.getLogger("updates").warning("Update check failed: %s", exc)
        raise HTTPException(status_code=502, detail="Couldn't reach GitHub to check for updates") from None


@app.post("/api/update/apply")
async def update_apply(request: Request, body: dict = Body(...)):
    """Restart the container so the launcher installs the newest version.
    The JSON body is required so another web page can't trigger it with a plain form/no-cors post."""
    if not request.headers.get("content-type", "").startswith("application/json"):
        raise HTTPException(status_code=415, detail="Send JSON")
    _check_password(request)
    info = updates.running()
    if not (info["managed"] and info["in_docker"]):
        raise HTTPException(status_code=400, detail="This copy isn't running in the self-updating container. "
                                                    "Update it with ./update.sh instead.")
    sha = body.get("sha") if isinstance(body, dict) else None
    if isinstance(sha, str) and len(sha) == 40 and all(ch in "0123456789abcdef" for ch in sha):
        updates.allow_retry(sha)
    updates.restart_soon()
    return {"restarting": True}


@app.get("/api/status")
async def status():
    return svc.status()


class _Pick:
    """Which station a request is about: yours ("home") or an added one."""
    def __init__(self, station: str):
        self.peer = None
        if station not in ("", "home", str(svc.station.station_id)):
            self.peer = svc.peer(station)
            if not self.peer:
                raise HTTPException(status_code=404, detail="That station isn't in your list")
        self.db = svc.peer_db(self.peer) if self.peer else svc.db
        self.elev_m = (self.peer.get("elev_m") or 0) if self.peer else svc.station.elev_m
        self.tz = svc._tz_named(self.peer.get("timezone")) if self.peer else svc._tz()
        self.key = str(self.peer["id"]) if self.peer else "home"


STATION_Q = Query("home", max_length=20)


@app.get("/api/bootstrap")
async def bootstrap(station: str = STATION_Q):
    """Everything a page needs on first load, in one request. ?station=<number> shows an added station."""
    pick = _Pick(station)
    out = {
        "status": svc.status(), "station": svc.station.as_dict(), "current": svc.current(),
        "rapid": svc.rapid, "forecast": svc.forecast(), "alerts": svc.alerts(),
        "places": svc.places, "airports": svc.airports, "records": records_view(pick),
        "units": settings.units(), "stations": svc.stations_list(), "view": "home",
        "thresholds": {"lightning_sm": settings.alert_lightning_sm, "gust_kt": settings.alert_gust_kt,
                       "freeze_f": settings.alert_freeze_f},
    }
    if pick.peer:
        v = svc.station_view(pick.peer)
        out.update({"view": pick.key, "station": v["station"], "current": v["current"], "rapid": None,
                    "forecast": v["forecast"], "peer": {k: v[k] for k in ("history_since", "history_rows", "feed")}})
    return out


@app.get("/api/insight")
async def insight(station: str = STATION_Q, view: bool = False):
    """The AI weather insight for a station (cached). view=true means someone is looking at it
    (an open, visible home page): only then is a new one made when due."""
    from .insights import public
    pick = _Pick(station)
    if view:
        svc.insights.kick(pick.key)
    return {"station": pick.key, **public(svc.insights.state(pick.key))}


@app.get("/api/ai-models")
async def ai_models(refresh: bool = False):
    """Claude and Gemini models the saved keys can use (live from each provider, cached a day).
    refresh=true re-checks now (at most once a minute)."""
    if refresh and settings.ai_show:  # hidden means no calls to the AI providers at all
        return await svc.insights.check_models(force=True)
    return svc.insights.model_lists()


@app.get("/api/ai-usage")
async def ai_usage():
    """AI insights used today / this month per provider, the limits, and any pause (quota used up)."""
    return {**svc.insights.usage.summary(),
            "limits": {"gemini_daily": settings.ai_gemini_daily_max, "claude_daily": settings.ai_claude_daily_max,
                       "claude_monthly_usd": settings.ai_claude_monthly_usd},
            "rolldown": settings.ai_model_rolldown}


@app.get("/api/wind-trace")
async def wind_trace(minutes: int = Query(3, ge=1, le=5), station: str = STATION_Q):
    """Recent wind samples (kt, direction from) for the Wind trace on the home page."""
    return svc.wind_trace(_Pick(station).peer, minutes)


@app.get("/api/station-view")
async def station_view(station: str = STATION_Q):
    """The live parts of the home page for one added station (refreshed when its readings arrive)."""
    pick = _Pick(station)
    if not pick.peer:
        return {"current": svc.current(), "forecast": svc.forecast()}
    return svc.station_view(pick.peer)


@app.get("/api/current")
async def current():
    return {"current": svc.current(), "rapid": svc.rapid}


@app.get("/api/forecast")
async def forecast():
    return svc.forecast()


@app.get("/api/places")
async def places():
    return svc.places


@app.get("/api/airports")
async def airports():
    return svc.airports


@app.get("/api/sounding")
async def sounding():
    return svc.sounding or {"profiles": []}


@app.get("/api/alerts")
async def alerts():
    return svc.alerts()


def _series_point(r: dict, elev_m: float) -> dict:
    return {
        "t": r["t"], "temp_f": wx.c_to_f(r["temp_c"]), "dew_f": wx.c_to_f(r["dew_c"]), "rh": r["rh"],
        "slp_inhg": wx.mb_to_inhg(r["slp_mb"]), "station_inhg": wx.mb_to_inhg(r["station_mb"]),
        "wind_kt": wx.ms_to_kt(r["wind_avg"]), "gust_kt": wx.ms_to_kt(r["wind_gust"]),
        "rain_in": wx.mm_to_in(r["rain_mm"]), "solar": r["solar"], "uv": r["uv"], "strikes": r["strikes"],
        "density_alt_ft": wx.density_altitude_ft(r["station_mb"], r["temp_c"], r["dew_c"]),
        "altimeter_inhg": wx.mb_to_inhg(wx.altimeter_setting_mb(r["station_mb"], elev_m)),
        "spread_f": None if r["temp_c"] is None or r["dew_c"] is None else (r["temp_c"] - r["dew_c"]) * 9 / 5,
    }


@app.get("/api/history")
async def history(hours: float = Query(24, gt=0, le=24 * 400), station: str = STATION_Q):
    pick = _Pick(station)
    end = int(time.time())
    start = end - int(hours * 3600)
    # Aim for ~300-600 points regardless of range.
    bucket = max(60, int(hours * 3600 / 400) // 60 * 60)
    rows = pick.db.series(start, end, bucket)
    return {"bucket_s": bucket, "points": [_series_point(r, pick.elev_m) for r in rows]}


@app.get("/api/daily")
async def daily(days: int = Query(30, gt=0, le=3660), station: str = STATION_Q):
    pick = _Pick(station)
    start = (datetime.now(pick.tz) - timedelta(days=days)).strftime("%Y-%m-%d")
    return [_daily_view(d) for d in pick.db.daily(start_date=start)]


def _daily_view(d: dict) -> dict:
    return {
        "date": d["local_date"], "high_f": wx.c_to_f(d["tmax"]), "low_f": wx.c_to_f(d["tmin"]),
        "avg_f": wx.c_to_f(d["tavg"]), "gust_kt": wx.ms_to_kt(d["gust_max"]),
        "wind_kt": wx.ms_to_kt(d["wind_avg"]), "rain_in": wx.mm_to_in(d["rain_mm"]),
        "strikes": d["strikes"], "p_min_inhg": wx.mb_to_inhg(d["pmin"]), "p_max_inhg": wx.mb_to_inhg(d["pmax"]),
        "uv_max": d["uv_max"], "samples": d["n"],
    }


def records_view(pick: "_Pick | None" = None) -> dict:
    pick = pick or _Pick("home")
    return svc.records(lambda: _records_view(pick), pick.key)


def _records_view(pick: "_Pick") -> dict:
    r = pick.db.records()
    if not r.get("days"):
        return r

    def conv(key, fn):
        v = r.get(key)
        return None if not v else {"value": fn(v["value"]), "date": v["date"]}

    month_day = datetime.now(pick.tz).strftime("%m-%d")
    this_day = [_daily_view(d) for d in pick.db.on_this_day(month_day)]
    return {
        "days": r["days"], "since": r["since"],
        "high_f": conv("high", wx.c_to_f), "low_f": conv("low", wx.c_to_f),
        "gust_kt": conv("gust", wx.ms_to_kt), "rain_day_in": conv("rain_day", wx.mm_to_in),
        "strikes_day": conv("strikes_day", lambda v: v),
        "pressure_high_inhg": conv("pressure_high", wx.mb_to_inhg),
        "pressure_low_inhg": conv("pressure_low", wx.mb_to_inhg),
        "uv": conv("uv", lambda v: v),
        "ytd_rain_in": wx.mm_to_in(r["ytd_rain_mm"]), "mtd_rain_in": wx.mm_to_in(r["mtd_rain_mm"]),
        "total_rain_in": wx.mm_to_in(r["total_rain_mm"]),
        "on_this_day": this_day,
    }


@app.get("/api/records")
async def records(station: str = STATION_Q):
    return records_view(_Pick(station))


@app.get("/api/windrose")
async def windrose(hours: float = Query(24, gt=0, le=24 * 400), station: str = STATION_Q):
    """16 direction sectors x speed bins (kt), as % of observations."""
    end = int(time.time())
    winds = _Pick(station).db.winds(end - int(hours * 3600), end)
    bins = [0, 3, 7, 11, 17, 22, 28]
    labels = ["Calm <3", "3-7", "7-11", "11-17", "17-22", "22-28", "28+"]
    grid = [[0] * (len(bins)) for _ in range(16)]
    calm = 0
    for d, s in winds:
        kt = wx.ms_to_kt(s) or 0
        if kt < 3 or d is None:
            calm += 1
            continue
        sector = int(((d % 360) + 11.25) // 22.5) % 16
        b = max(i for i, lo in enumerate(bins) if kt >= lo)
        grid[sector][b] += 1
    n = max(1, len(winds))
    return {"n": len(winds), "calm_pct": 100 * calm / n, "bins": labels[1:],
            "sectors": [[100 * c / n for c in row[1:]] for row in grid]}


@app.get("/api/strikes")
async def strikes(hours: float = Query(3, gt=0, le=72), station: str = STATION_Q):
    db = _Pick(station).db
    start = int(time.time() - hours * 3600)
    rows = db.strikes_since(start)
    if not rows:
        obs = db.conn.execute(
            "SELECT ts, strike_dist_km, strike_count FROM obs WHERE ts >= ? AND strike_count > 0", (start,)).fetchall()
        rows = [{"ts": o["ts"], "distance_km": o["strike_dist_km"], "count": o["strike_count"]} for o in obs]
    return [{"ts": r["ts"], "distance_sm": wx.km_to_sm(r["distance_km"]), "count": r.get("count", 1)} for r in rows]


@app.get("/api/stream")
async def stream(request: Request):
    """Server-Sent Events: current, wind (3 s), strike, forecast, alerts, places, airports."""
    q = svc.subscribe()

    async def gen():
        try:
            yield "retry: 5000\n\n"
            while True:
                if await request.is_disconnected():
                    break
                try:
                    event, payload = await asyncio.wait_for(q.get(), timeout=20)
                    yield f"event: {event}\ndata: {payload}\n\n"
                except asyncio.TimeoutError:
                    yield ": keepalive\n\n"
        finally:
            svc.unsubscribe(q)

    return StreamingResponse(gen(), media_type="text/event-stream",
                             headers={"Cache-Control": "no-store", "X-Accel-Buffering": "no"})


@app.get("/healthz")
async def healthz():
    return JSONResponse({"ok": True, "demo": settings.is_demo})
