"""HTTP API + static dashboard."""
from __future__ import annotations

import asyncio
import logging
import time
from contextlib import asynccontextmanager
from datetime import datetime, timedelta
from pathlib import Path

import json
from urllib.parse import urlsplit

from fastapi import Body, Depends, FastAPI, HTTPException, Query, Request, Response
from fastapi.responses import FileResponse, JSONResponse, RedirectResponse, StreamingResponse
from fastapi.staticfiles import StaticFiles

from . import security, updates, wx
from .config import settings
from .service import Service

logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s")
# httpx logs every request URL at INFO, and Tempest REST URLs carry the token.
for _name in ("httpx", "httpcore", "httpx2", "websockets"):
    logging.getLogger(_name).setLevel(logging.WARNING)
STATIC = Path(__file__).resolve().parent.parent / "static"

svc = Service(settings)
auth = security.Auth(settings, settings.db_path)
visitor_limit = security.VisitorLimiter()
login_throttle = security.LoginThrottle()
stream_slots = security.StreamSlots()


@asynccontextmanager
async def lifespan(app: FastAPI):
    await svc.start()
    good = asyncio.create_task(updates.mark_good_later())
    yield
    good.cancel()
    updates.clean_exit()  # a planned restart, not a crash
    await svc.stop()


# No /docs, /redoc or /openapi.json: a public site shouldn't hand out a map of its API.
app = FastAPI(title="Weather Dash", lifespan=lifespan, docs_url=None, redoc_url=None, openapi_url=None)
app.mount("/static", StaticFiles(directory=STATIC), name="static")

PAGES = ("/", "/aviation", "/compare", "/settings", "/signin")
CSP = security.content_security_policy(STATIC)
SAFE_METHODS = ("GET", "HEAD", "OPTIONS")


def _cross_site(request: Request) -> "tuple[int, str] | None":
    """Changes must come from this dashboard's own pages, as JSON. That stops other websites
    (open in the same browser) from changing settings or restarting the server."""
    h = request.headers
    if not h.get("content-type", "").lower().startswith("application/json"):
        return 415, "Send JSON"
    site = h.get("sec-fetch-site")
    if site is not None:  # set by the browser itself; a web page can't fake it
        return None if site in ("same-origin", "none") else (403, "Changes must come from the dashboard's own pages")
    origin = h.get("origin")
    if origin is not None:
        hosts = {h.get("host", "").lower(), h.get("x-forwarded-host", "").split(",")[0].strip().lower()}
        if urlsplit(origin).netloc.lower() not in hosts - {""}:
            return 403, "Changes must come from the dashboard's own pages"
    return None


def is_admin(request: Request) -> bool:
    got = getattr(request.state, "admin", None)
    return auth.is_admin(request) if got is None else got


def admin_only(request: Request) -> None:
    if not is_admin(request):
        raise HTTPException(status_code=403, detail="Only the dashboard's owner can do that. Sign in at /signin.")


ADMIN = [Depends(admin_only)]


@app.middleware("http")
async def guard(request: Request, call_next):
    """Owner or visitor, cross-site checks, visitor rate limit, and safety headers."""
    path = request.url.path
    request.state.admin = auth.is_admin(request)
    if request.state.admin and path.startswith("/api/") and \
            request.headers.get("sec-fetch-site") in ("cross-site", "same-site"):
        request.state.admin = False  # another website using your browser: treat it as a visitor
    if not request.state.admin and svc.station.station_id is not None and \
            request.query_params.get("station") == str(svc.station.station_id):
        return JSONResponse({"detail": "That station isn't in your list"}, status_code=404)  # keep it private
    if path.startswith("/api/") and request.method not in SAFE_METHODS:
        bad = _cross_site(request)
        if bad:
            return JSONResponse({"detail": bad[1]}, status_code=bad[0])
    if not request.state.admin and path.startswith("/api/") and path != "/api/stream":
        if not visitor_limit.allow(security.client_key(request), settings.visitor_requests_per_min):
            return JSONResponse({"detail": "Too many requests. Try again in a minute."}, status_code=429,
                                headers={"Retry-After": "30"})
    resp = await call_next(request)
    h = resp.headers
    if path.startswith("/api/") or path in PAGES:
        h["Cache-Control"] = "no-store"
    h.setdefault("X-Content-Type-Options", "nosniff")
    h.setdefault("Referrer-Policy", "same-origin")
    h.setdefault("X-Frame-Options", "DENY")
    h.setdefault("Cross-Origin-Opener-Policy", "same-origin")
    h.setdefault("Permissions-Policy", "camera=(), microphone=(), geolocation=(), payment=(), usb=()")
    if h.get("content-type", "").startswith("text/html"):
        h["Content-Security-Policy"] = CSP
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
async def settings_page(request: Request):
    """Visitors get the sign-in page instead: Settings is the owner's only."""
    return FileResponse(STATIC / ("settings.html" if is_admin(request) else "signin.html"))


@app.get("/signin")
async def signin_page(request: Request):
    if is_admin(request):
        return RedirectResponse("/settings", status_code=303)
    return FileResponse(STATIC / "signin.html")


# ---- signing in ---------------------------------------------------------------------------

def _me(request: Request) -> dict:
    if not is_admin(request):
        return {"admin": False, "how": None, "password_set": auth.password_set()}
    return {"admin": True, "how": auth.how(request), "password_set": auth.password_set(),
            "password_source": auth.source(), "trust_home_network": settings.trust_home_network}


def _sign_in(response: Response, request: Request) -> None:
    value, max_age = auth.make_cookie()
    response.set_cookie(security.COOKIE, value, max_age=max_age, httponly=True, samesite="lax",
                        secure=security.is_https(request), path="/")


@app.get("/api/me")
async def me(request: Request):
    """Is this browser the owner (and why), or a visitor?"""
    return _me(request)


@app.post("/api/auth/login")
async def login(request: Request, response: Response, body: dict = Body(...)):
    key = security.client_key(request)
    if login_throttle.blocked(key):
        raise HTTPException(status_code=429, detail="Too many wrong passwords. Wait 15 minutes and try again.")
    if login_throttle.busy():
        await asyncio.sleep(3)  # many wrong tries from many places: slow everyone down, block no one
    if not auth.password_set():
        raise HTTPException(status_code=400, detail="No admin password is set yet. Set one on the Settings page "
                                                    "from a device on your home network.")
    pw = body.get("password") if isinstance(body, dict) else None
    if not auth.check(pw):
        login_throttle.failed(key)
        logging.getLogger("security").warning("Wrong admin password from %s", key)
        raise HTTPException(status_code=401, detail="Wrong password")
    login_throttle.succeeded(key)
    _sign_in(response, request)
    request.state.admin = True
    return {**_me(request), "admin": True, "how": "password"}


@app.post("/api/auth/logout")
async def logout(request: Request, response: Response):
    response.delete_cookie(security.COOKIE, path="/")
    request.state.admin = settings.trust_home_network and security.from_home(request)
    return {**_me(request), **({"how": "home"} if request.state.admin else {})}


@app.post("/api/auth/password", dependencies=ADMIN)
async def set_password(request: Request, response: Response, body: dict = Body(...)):
    """Set or change the admin password ({"password": "..."}), or remove it ({"password": null})."""
    pw = body.get("password") if isinstance(body, dict) else None
    if pw is None:
        if not settings.trust_home_network and not settings.settings_password:
            raise HTTPException(status_code=400, detail="Turn \"Trust my home network\" back on first, "
                                                        "or nobody could sign in.")
        auth.set_password(None)
    else:
        try:
            auth.set_password(security.validate_password(pw))
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from None
    # A new password signs out every other browser; keep this one signed in.
    if auth.password_set():
        _sign_in(response, request)
    else:
        response.delete_cookie(security.COOKIE, path="/")
    return _me(request)


@app.get("/api/settings", dependencies=ADMIN)
async def get_settings():
    return {
        "fields": svc.settings_store.view(),
        "password_required": False,
        "info": {
            "token_set": bool(settings.tempest_token), "demo": settings.is_demo,
            "station": svc.station.as_dict(), "timezone": settings.timezone,
            "db_path": svc.db.path, "settings_file": str(svc.settings_store.path),
        },
    }


@app.put("/api/settings", dependencies=ADMIN)
async def put_settings(request: Request, response: Response, changes: dict = Body(...)):
    if "trust_home_network" in changes:
        turning_off = changes["trust_home_network"] is False or (
            changes["trust_home_network"] is None and not svc.settings_store.defaults["trust_home_network"])
        if turning_off and not auth.password_set():
            raise HTTPException(status_code=400, detail="Set an admin password first (Visitors & sign-in), "
                                                        "or nobody could open Settings.")
    try:
        changed, restart = svc.settings_store.update(changes)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from None
    if changed:
        svc.apply_settings(changed)
    if "trust_home_network" in changed and not settings.trust_home_network and auth.password_set() \
            and not auth.valid_cookie(request.cookies.get(security.COOKIE)):
        _sign_in(response, request)  # you were in because of the home network: stay signed in
    return {"changed": sorted(changed), "restart_needed": restart, "fields": svc.settings_store.view()}


@app.get("/api/geocode", dependencies=ADMIN)
async def geocode(q: str = Query(..., min_length=2, max_length=80)):
    """City search for the Settings page (Open-Meteo geocoding, no key)."""
    try:
        return await svc.ext.geocode(q)
    except Exception as exc:  # noqa: BLE001
        logging.getLogger("geocode").warning("City search failed: %s", exc)
        raise HTTPException(status_code=502, detail="City search is unavailable right now") from None


@app.get("/api/tempest-station", dependencies=ADMIN)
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
async def compare(request: Request):
    out = svc.compare()
    return out if is_admin(request) else security.scrub_compare(out, svc.station.station_id)


@app.get("/api/update", dependencies=ADMIN)
async def update_info():
    return updates.running()


@app.post("/api/update/check", dependencies=ADMIN)
async def update_check():
    try:
        return await updates.check(svc.client)
    except Exception as exc:  # noqa: BLE001
        logging.getLogger("updates").warning("Update check failed: %s", exc)
        raise HTTPException(status_code=502, detail="Couldn't reach GitHub to check for updates") from None


@app.post("/api/update/apply", dependencies=ADMIN)
async def update_apply(request: Request, body: dict = Body(...)):
    """Restart the container so the launcher installs the newest version (owner only; JSON from
    this site only, see guard())."""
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
async def status(request: Request):
    st = svc.status()
    return st if is_admin(request) else security.scrub_status(st)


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
async def bootstrap(request: Request, station: str = STATION_Q):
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
    if not is_admin(request):
        out["status"] = security.scrub_status(out["status"])
        if not pick.peer:
            out["station"] = security.scrub_station(out["station"])
    return out


@app.get("/api/insight")
async def insight(request: Request, station: str = STATION_Q, view: bool = False):
    """The AI weather insight for a station (cached). view=true means the owner is looking at it
    (an open, visible home page): only then is a new one made when due. Visitors never cause an
    AI call, and only see an insight newer than "Visitors see insights up to (hours)"."""
    from .insights import for_visitor, public
    pick = _Pick(station)
    if not is_admin(request):
        return {"station": pick.key, **for_visitor(public(svc.insights.state(pick.key)), settings.visitor_ai_hours)}
    if view:
        svc.insights.kick(pick.key)
    return {"station": pick.key, **public(svc.insights.state(pick.key))}


@app.post("/api/insight/refresh", dependencies=ADMIN)
async def insight_refresh(body: dict = Body(...)):
    """The owner's "Make a new insight now" button (Settings > AI insight). Limits still apply."""
    from .insights import public
    station = body.get("station", "home") if isinstance(body, dict) else "home"
    pick = _Pick(str(station)[:20])
    try:
        svc.insights.refresh_now(pick.key)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from None
    return {"station": pick.key, **public(svc.insights.state(pick.key))}


@app.get("/api/ai-models", dependencies=ADMIN)
async def ai_models(refresh: bool = False):
    """Claude and Gemini models the saved keys can use (live from each provider, cached a day).
    refresh=true re-checks now (at most once a minute)."""
    if refresh and settings.ai_show:  # hidden means no calls to the AI providers at all
        return await svc.insights.check_models(force=True)
    return svc.insights.model_lists()


@app.get("/api/ai-usage", dependencies=ADMIN)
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
    admin = is_admin(request)
    key = security.client_key(request)
    if not admin and not stream_slots.take(key):
        raise HTTPException(status_code=429, detail="Too many open dashboards from here")
    q = svc.subscribe()

    async def gen():
        try:
            yield "retry: 5000\n\n"
            while True:
                if await request.is_disconnected():
                    break
                try:
                    event, payload = await asyncio.wait_for(q.get(), timeout=20)
                    if not admin:
                        payload = _visitor_event(event, payload)
                    yield f"event: {event}\ndata: {payload}\n\n"
                except asyncio.TimeoutError:
                    yield ": keepalive\n\n"
        finally:
            svc.unsubscribe(q)
            if not admin:
                stream_slots.give_back(key)

    return StreamingResponse(gen(), media_type="text/event-stream",
                             headers={"Cache-Control": "no-store", "X-Accel-Buffering": "no"})


def _visitor_event(event: str, payload: str) -> str:
    """The live feed, as a visitor may see it."""
    if event == "insight":
        from .insights import for_visitor
        d = json.loads(payload)
        if d.get("station") == "*":
            return payload
        return json.dumps({"station": d.get("station"), **for_visitor(d, settings.visitor_ai_hours)}, default=str)
    if event == "compare":
        return json.dumps(security.scrub_compare(json.loads(payload), svc.station.station_id), default=str)
    return payload


@app.get("/healthz")
async def healthz():
    return JSONResponse({"ok": True, "demo": settings.is_demo})
