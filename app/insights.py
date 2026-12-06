"""AI weather insight: 1 to 3 sentences on what the data says is changing and
what that means for the next 6 to 72 hours.

The facts sent to the model are built here from the station's own readings,
its history and the forecast, already converted to the units chosen on the
Settings page so the model never has to convert. Claude (Anthropic API key) and
Gemini (Google API key) are both supported; whichever is tried first, the other
is the backup. Keys are entered on the Settings page and never leave the server
except in the request to that provider.

Calls are kept rare: one per station every `ai_refresh_minutes`, or sooner
(but not more than every 15 minutes) when the weather picture changes in a way
that matters, such as the pressure tendency flipping or the wind veering.
"""
from __future__ import annotations

import asyncio
import json
import logging
import math
import time
from datetime import datetime
from typing import Any, Optional

import httpx

from . import wx

log = logging.getLogger("insights")

MIN_GAP_S = 15 * 60  # fastest an early "something changed" refresh can happen
RETRY_AFTER_ERROR_S = 10 * 60
SETTLE_S = 10 * 60  # a changed picture must hold this long before it triggers an early refresh
MAX_EARLY_PER_DAY = 8  # cap on early refreshes, so a jumpy day can't run up the bill
STALE_OBS_S = 90 * 60  # don't pay for an insight on readings older than this (station offline)

CLAUDE_MODELS = [
    ["claude-opus-5-5", "Claude Opus 5.5 (best reasoning)"],
    ["claude-sonnet-5-5", "Claude Sonnet 5.5 (about half the cost)"],
    ["claude-haiku-5-5", "Claude Haiku 5.5 (cheapest)"],
]
PROVIDERS = [
    ["claude-first", "Claude first, Gemini as backup"],
    ["gemini-first", "Gemini first, Claude as backup"],
    ["claude", "Claude only"],
    ["gemini", "Gemini only"],
    ["off", "Off"],
]

SYSTEM = """You are the world's greatest weatherman: dual PhDs from Embry-Riddle in Meteorology \
and Meteorological Physics, decades of forecasting for pilots and for the public.

You get a JSON snapshot from one personal weather station: current readings, how they have \
changed over the last 24 hours (3-hour blocks: averages, peak gust and totals; the newest block may \
be partial), and the forecast for the next 72 hours. Write 1 to 3 sentences \
that explain WHY some of the data indicates a change (cite the specific readings: pressure \
tendency, wind shift, dew point trend, lightning, instability and so on) and what that likely \
means for the next 6 to 72 hours. Name the physical reason (for example a front, warm or cold \
advection, moisture return, a ridge building, radiational cooling).

Rules:
- 1 to 3 sentences, at most about 80 words. Plain text: no markdown, no lists, no greeting, no sign-off.
- Use only the numbers in the snapshot and write them in the units it gives. Don't invent data.
- Readers are a pilot with a meteorology background and a non-expert, so be precise but readable.
- If nothing meaningful is changing, say what is keeping the pattern steady and how long that should last.
- Times are local to the station."""


class InsightError(Exception):
    pass


# ---- units -----------------------------------------------------------------

def _num(v: Optional[float], nd: int = 0) -> Optional[float]:
    if v is None:
        return None
    return round(v, nd) if nd else round(v)


class Fmt:
    """Converts the dashboard's US units into the units chosen in Settings."""

    def __init__(self, units: dict):
        self.u = units

    def t(self, f):
        if f is None:
            return None
        return _num((f - 32) * 5 / 9 if self.u.get("temp") == "C" else f)

    def dt(self, df):
        if df is None:
            return None
        return _num(df * 5 / 9 if self.u.get("temp") == "C" else df, 1)

    def wind(self, kt):
        if kt is None:
            return None
        u = self.u.get("wind", "kt")
        return _num(kt * wx._WIND.get(u, 1.0), 1 if u == "m/s" else 0)

    def p(self, inhg, delta=False):
        if inhg is None:
            return None
        u = self.u.get("pressure", "inHg")
        if u == "hPa":
            return _num(inhg * 33.8639, 1)
        if u == "mmHg":
            return _num(inhg * 25.4, 1)
        return _num(inhg, 3 if delta else 2)

    def rain(self, inch):
        if inch is None:
            return None
        return _num(inch * 25.4, 1) if self.u.get("rain") == "mm" else _num(inch, 2)

    def dist(self, sm):
        if sm is None:
            return None
        v = sm * wx._DIST.get(self.u.get("distance", "SM"), 1.0)
        return round(v, 2) if v < 3 else round(v, 1) if v < 10 else round(v)

    def ht(self, ft):
        if ft is None:
            return None
        return _num(ft * 0.3048 if self.u.get("altitude") == "m" else ft)

    def labels(self) -> dict:
        u = self.u
        return {"temperature": "°" + u.get("temp", "F"), "wind": u.get("wind", "kt"),
                "pressure": u.get("pressure", "inHg"), "rain": u.get("rain", "in"),
                "distance": u.get("distance", "SM"), "height": u.get("altitude", "ft")}


# ---- the facts sent to the model -------------------------------------------

def build_facts(*, name: str, cur: Optional[dict], fc: dict, model_now: Optional[dict], db, tz,
                units: dict, alerts: list[dict], now: Optional[float] = None) -> Optional[dict]:
    """A compact JSON-able snapshot. None when there are no readings yet."""
    if not cur:
        return None
    f = Fmt(units)
    now = now or time.time()
    ts = cur["ts"]
    pt = cur.get("pressure_trend") or {}
    light = cur.get("lightning") or {}
    facts: dict[str, Any] = {
        "station": name,
        "local_time": datetime.fromtimestamp(ts, tz).strftime("%a %b %d, %I:%M %p %Z"),
        "units": f.labels(),
        "now": {
            "temperature": f.t(cur.get("temp_f")), "dew_point": f.t(cur.get("dew_f")),
            "humidity_pct": _num(cur.get("rh")), "temp_dew_spread": f.dt(cur.get("spread_f")),
            "feels_like": f.t(cur.get("feels_f")),
            "wind_from_deg": _num(cur.get("wind_dir")), "wind": f.wind(cur.get("wind_kt")),
            "gust": f.wind(cur.get("gust_kt")), "gust_today": f.wind(cur.get("gust_today_kt")),
            "sea_level_pressure": f.p(cur.get("slp_inhg")),
            "pressure_change": {k.replace("_inhg", "").replace("d", "last_", 1): f.p(v, True)
                                for k, v in pt.items() if k.endswith("_inhg")},
            "pressure_tendency": pt.get("label"),
            "temp_change_last_1h": f.dt(cur.get("temp_trend_1h_f")),
            "high_today": f.t(cur.get("high_today_f")), "low_today": f.t(cur.get("low_today_f")),
            "rain_rate_per_hr": f.rain(cur.get("rain_rate_inhr")), "rain_today": f.rain(cur.get("rain_today_in")),
            "rain_last_hr": f.rain(cur.get("rain_last_hr_in")),
            "lightning_strikes_1h": light.get("count_1h"), "lightning_strikes_3h": light.get("count_3h"),
            "last_strike_distance": f.dist(light.get("last_distance_sm")) if light.get("last_ts") else None,
            "last_strike_minutes_ago": _num((now - light["last_ts"]) / 60) if light.get("last_ts") else None,
            "uv": cur.get("uv"), "solar_w_m2": _num(cur.get("solar_wm2")),
            "cloud_base_agl": f.ht(cur.get("cloud_base_ft")),
        },
    }
    now_f = facts["now"]
    now_f["pressure_change"] = {k: v for k, v in now_f["pressure_change"].items() if v is not None}
    facts["now"] = {k: v for k, v in now_f.items() if v is not None and v != {}}
    # Last 24 h in 3-hour steps, oldest first, from the station's own history.
    hist = []
    for r in db.series(ts - 24 * 3600, ts, 3 * 3600):
        hist.append({
            "from": datetime.fromtimestamp(r["t"], tz).strftime("%a %I %p"),
            "temperature": f.t(wx.c_to_f(r["temp_c"])), "dew_point": f.t(wx.c_to_f(r["dew_c"])),
            "sea_level_pressure": f.p(wx.mb_to_inhg(r["slp_mb"])),
            "wind": f.wind(wx.ms_to_kt(r["wind_avg"])),
            "max_gust": f.wind(wx.ms_to_kt(r["wind_gust"])),
            "rain_total": f.rain(wx.mm_to_in(r["rain_mm"])) or 0, "strikes_total": r["strikes"] or 0,
        })
    if hist:
        facts["last_24h_3h_averages"] = hist
    # Wind direction 2-4 hours ago, as a vector mean so 350° and 10° average to 0°, not 180°.
    rows = db.conn.execute(
        "SELECT wind_dir d, wind_avg w FROM obs WHERE ts BETWEEN ? AND ? AND wind_avg > 0.5 AND wind_dir IS NOT NULL",
        (ts - 4 * 3600, ts - 2 * 3600)).fetchall()
    if rows:
        u = sum(r["w"] * math.sin(math.radians(r["d"])) for r in rows)
        v = sum(r["w"] * math.cos(math.radians(r["d"])) for r in rows)
        if abs(u) + abs(v) > 1e-6:
            facts["wind_from_deg_3h_ago"] = round(math.degrees(math.atan2(u, v)) % 360)
    if model_now:
        m = model_now
        facts["model_now"] = {k: v for k, v in {
            "sky": m.get("text"), "cloud_low_pct": m.get("cloud_low"), "cloud_mid_pct": m.get("cloud_mid"),
            "cloud_high_pct": m.get("cloud_high"), "cape_j_kg": _num(m.get("cape")),
            "lifted_index": m.get("lifted_index"), "freezing_level": f.ht(m.get("freezing_level_ft")),
            "visibility": f.dist(m.get("visibility_sm")),
        }.items() if v is not None}
    hours = []
    for h in (fc.get("hourly") or [])[:48:3]:
        try:
            label = datetime.fromisoformat(h["time"]).strftime("%a %I %p")
        except (KeyError, TypeError, ValueError):
            continue
        hours.append({k: v for k, v in {
            "time": label, "sky": h.get("text"), "temperature": f.t(h.get("temp_f")),
            "precip_chance_pct": h.get("precip_prob"), "wind": f.wind(h.get("wind_kt")),
            "gust": f.wind(h.get("gust_kt")), "wind_from_deg": _num(h.get("wind_dir")),
        }.items() if v is not None})
    if hours:
        facts["next_48h_every_3h"] = hours
    days = []
    for d in (fc.get("daily") or [])[:4]:
        days.append({k: v for k, v in {
            "date": d.get("date"), "sky": d.get("text"), "high": f.t(d.get("high_f")), "low": f.t(d.get("low_f")),
            "precip_chance_pct": d.get("precip_prob"), "precip": f.rain(d.get("precip_in")),
            "wind": f.wind(d.get("wind_kt")), "gust": f.wind(d.get("gust_kt")),
            "wind_from_deg": _num(d.get("wind_dir")),
        }.items() if v is not None})
    if days:
        facts["next_days"] = days
    warn = [a.get("event") for a in alerts if a.get("event")]
    if warn:
        facts["active_alerts"] = warn[:6]
    return facts


def signature(cur: Optional[dict], fc: dict) -> tuple:
    """Coarse picture of the weather. When it changes, the insight is refreshed
    early (but not more often than every 15 minutes)."""
    if not cur:
        return ()
    d3 = (cur.get("pressure_trend") or {}).get("d3h_inhg")
    p_band = None if d3 is None else (-2 if d3 <= -0.06 else -1 if d3 <= -0.02 else 1 if d3 >= 0.02 else 0)
    wd, w = cur.get("wind_dir"), cur.get("wind_kt") or 0
    octant = None if wd is None or w < 8 else int(((wd + 22.5) % 360) // 45)  # light wind wanders
    light = (cur.get("lightning") or {}).get("count_1h") or 0
    raining = (cur.get("rain_rate_inhr") or 0) > 0.01
    pp = max([h.get("precip_prob") or 0 for h in (fc.get("hourly") or [])[:12]] or [0])
    return (p_band, octant, light > 0, raining, pp >= 50, (cur.get("gust_kt") or 0) >= 25)


# ---- providers -------------------------------------------------------------

def _prompt(facts: dict) -> str:
    return ("Station snapshot (JSON):\n" + json.dumps(facts, separators=(",", ":"), default=str)
            + "\n\nWrite the insight now: 1 to 3 sentences.")


def _clean(text: str) -> str:
    text = " ".join((text or "").replace("**", "").split())
    if not text:
        raise InsightError("the model sent back an empty answer")
    return text[:900]


async def ask_claude(key: str, model: str, facts: dict) -> tuple[str, str]:
    """Returns (text, model that actually answered: a declined request may be served by a fallback)."""
    try:
        import anthropic
    except ImportError:
        raise InsightError("the anthropic package isn't installed yet (restart the container to install it)") from None
    client = anthropic.AsyncAnthropic(api_key=key, max_retries=1, timeout=90.0)
    args: dict[str, Any] = {
        "model": model, "max_tokens": 4000, "system": SYSTEM,
        "messages": [{"role": "user", "content": _prompt(facts)}],
        "output_config": {"effort": "low"},
    }
    try:
        if model.startswith("claude-haiku"):  # Haiku has no server-side fallback
            resp = await client.messages.create(**args)
        else:
            resp = await client.beta.messages.create(**args, betas=["server-side-fallback-2026-07-01"],
                                                     fallbacks="default")
    except anthropic.AuthenticationError:
        raise InsightError("Claude rejected the API key") from None
    except anthropic.PermissionDeniedError:
        raise InsightError("this Claude API key can't use that model") from None
    except anthropic.RateLimitError:
        raise InsightError("Claude rate limit or credit limit reached") from None
    except anthropic.APIStatusError as exc:
        raise InsightError(f"Claude API error {exc.status_code}") from None
    except anthropic.APIConnectionError:
        raise InsightError("couldn't reach the Claude API") from None
    finally:
        await client.close()
    if resp.stop_reason == "refusal":
        raise InsightError("Claude declined this request")
    return _clean("".join(b.text for b in resp.content if b.type == "text")), getattr(resp, "model", None) or model


GEMINI_URL = "https://generativelanguage.googleapis.com/v1beta/models/{model}:generateContent"


async def ask_gemini(client: httpx.AsyncClient, key: str, model: str, facts: dict) -> str:
    body = {
        "systemInstruction": {"parts": [{"text": SYSTEM}]},
        "contents": [{"role": "user", "parts": [{"text": _prompt(facts)}]}],
        "generationConfig": {"maxOutputTokens": 4000},
    }
    try:
        # The key goes in a header, never in the URL, so it can't end up in a log line.
        r = await client.post(GEMINI_URL.format(model=model), json=body, timeout=90.0,
                              headers={"x-goog-api-key": key, "content-type": "application/json"},
                              follow_redirects=False)  # never carry the key header to another host
    except httpx.HTTPError:
        raise InsightError("couldn't reach the Gemini API") from None
    if r.status_code in (400, 401, 403):
        try:
            msg = (r.json().get("error") or {}).get("message", "")
        except ValueError:
            msg = ""
        if "API key" in msg or r.status_code in (401, 403):
            raise InsightError("Gemini rejected the API key")
        raise InsightError(f"Gemini said: {msg[:160] or 'bad request'}")
    if r.status_code == 404:
        raise InsightError(f"Gemini doesn't know the model '{model}'")
    if r.status_code == 429:
        raise InsightError("Gemini rate limit or quota reached")
    if r.status_code >= 400:
        raise InsightError(f"Gemini API error {r.status_code}")
    data = r.json()
    cands = data.get("candidates") or []
    if not cands:
        reason = (data.get("promptFeedback") or {}).get("blockReason")
        raise InsightError(f"Gemini returned no answer{f' ({reason})' if reason else ''}")
    parts = (cands[0].get("content") or {}).get("parts") or []
    return _clean("".join(p.get("text", "") for p in parts if not p.get("thought")))


# ---- the engine ------------------------------------------------------------

class Insights:
    """Caches one insight per station and refreshes it rarely."""

    def __init__(self, svc):
        self.svc = svc
        self.cache: dict[str, dict] = {}
        self._busy: set[str] = set()
        self._gen = 0  # bumped by invalidate(); a refresh started before that doesn't count as fresh
        self._new_sig: dict[str, tuple] = {}  # key -> (changed signature, first seen)
        self._early: dict[str, list[float]] = {}

    # Which providers to try, in order, given the setting and the keys present.
    def plan(self) -> list[str]:
        s = self.svc.s
        order = {"claude-first": ["claude", "gemini"], "gemini-first": ["gemini", "claude"],
                 "claude": ["claude"], "gemini": ["gemini"]}.get(s.ai_provider, [])
        have = {"claude": bool(s.anthropic_api_key), "gemini": bool(s.gemini_api_key)}
        return [p for p in order if have[p]]

    def state(self, key: str) -> dict:
        s = self.svc.s
        if s.ai_provider == "off":
            return {"status": "off"}
        if not self.plan():
            return {"status": "no-key"}
        hit = self.cache.get(key)
        offline = self._offline(key)
        if not hit:
            return {"status": "offline" if offline else "pending", "busy": key in self._busy}
        return {"status": "ok" if hit.get("text") else "error", **hit, "busy": key in self._busy,
                "offline": offline}

    def _offline(self, key: str) -> bool:
        inp = self._inputs(key)
        cur = inp and inp["cur"]
        return bool(cur) and time.time() - cur["ts"] > STALE_OBS_S

    def _inputs(self, key: str):
        svc = self.svc
        if key == "home":
            return dict(name=svc.station.name, cur=svc.current(), fc=svc.forecast(),
                        model_now=(svc.home_model or {}).get("current"), db=svc.db, tz=svc._tz(),
                        alerts=svc.alerts())
        p = svc.peer(key)
        if not p:
            return None
        return dict(name=p.get("name") or f"Station {p['id']}", cur=svc.peer_current(p), fc=svc.peer_forecast(p),
                    model_now=(svc._peer_models.get(p["id"]) or {}).get("current"), db=svc.peer_db(p),
                    tz=svc._tz_named(p.get("timezone")), alerts=[])

    def due(self, key: str, now: Optional[float] = None) -> bool:
        if self.svc.s.ai_provider == "off" or not self.plan() or key in self._busy:
            return False
        now = now or time.time()
        inp = self._inputs(key)
        if not inp or not inp["cur"] or now - inp["cur"]["ts"] > STALE_OBS_S:
            return False  # no readings yet, or the station is offline: don't pay for old news
        hit = self.cache.get(key)
        if not hit:
            return True
        age = now - hit["tried"]
        if hit.get("error"):
            return age >= RETRY_AFTER_ERROR_S
        if age >= self.svc.s.ai_refresh_minutes * 60:
            return True
        sig = signature(inp["cur"], inp["fc"])
        if sig == hit.get("sig"):
            self._new_sig.pop(key, None)
            return False
        seen = self._new_sig.get(key)
        if not seen or seen[0] != sig:
            self._new_sig[key] = (sig, now)  # wait and see that the change holds
            return False
        early = [t for t in self._early.get(key, []) if now - t < 86400]
        self._early[key] = early
        return age >= MIN_GAP_S and now - seen[1] >= SETTLE_S and len(early) < MAX_EARLY_PER_DAY

    def invalidate(self) -> None:
        """Settings changed (keys, provider, units): make the next check refresh."""
        self._gen += 1
        for v in self.cache.values():
            v["tried"] = 0
            v.pop("error", None)

    async def refresh(self, key: str) -> dict:
        if key in self._busy:
            return self.state(key)
        inp = self._inputs(key)
        if inp is None:
            return {"status": "error", "error": "unknown station"}
        facts = build_facts(**inp, units=self.svc.s.units())
        if facts is None:
            return {"status": "pending"}
        self._busy.add(key)
        gen = self._gen
        hit = self.cache.get(key)
        if hit and hit.get("text") and not hit.get("error") and hit.get("sig") is not None \
                and time.time() - hit["tried"] < self.svc.s.ai_refresh_minutes * 60:
            self._early.setdefault(key, []).append(time.time())
        self._new_sig.pop(key, None)
        s = self.svc.s
        errors = []
        try:
            for prov in self.plan():
                try:
                    if prov == "claude":
                        text, model = await ask_claude(s.anthropic_api_key, s.ai_claude_model, facts)
                    else:
                        text = await ask_gemini(self.svc.client, s.gemini_api_key, s.ai_gemini_model, facts)
                        model = s.ai_gemini_model
                    text = _clean(text)
                except InsightError as exc:
                    name, msg = ("Claude" if prov == "claude" else "Gemini"), str(exc)
                    errors.append(msg if msg.startswith(name) else f"{name}: {msg}")
                    log.warning("AI insight for %s via %s failed: %s", key, prov, exc)
                    continue
                except Exception as exc:  # noqa: BLE001 - never let one provider's bug kill the loop
                    errors.append(f"{'Claude' if prov == 'claude' else 'Gemini'}: unexpected error")
                    log.warning("AI insight for %s via %s failed: %s", key, prov, type(exc).__name__)
                    continue
                now = time.time()
                # Settings changed while we waited: show this answer but refresh again right away.
                tried = now if gen == self._gen else 0
                self.cache[key] = {"text": text, "provider": prov, "model": model, "ts": now, "tried": tried,
                                   "obs_ts": inp["cur"]["ts"], "sig": signature(inp["cur"], inp["fc"]),
                                   "notes": errors}
                break
            else:
                prev = self.cache.get(key) or {}
                # Keep showing the last good insight (marked old) when a refresh fails.
                self.cache[key] = {**prev, "tried": time.time() if gen == self._gen else 0,
                                   "error": "; ".join(errors) or "no provider"}
                if not prev.get("text"):
                    self.cache[key].pop("text", None)
        finally:
            self._busy.discard(key)
        out = self.state(key)
        self.svc.publish("insight", {"station": key, **public(out)})
        return out

    def kick(self, key: str) -> None:
        """Refresh in the background if due (used when someone opens a station's page)."""
        if self.due(key):
            self.svc.tasks = [t for t in self.svc.tasks if not t.done()]
            self.svc.tasks.append(asyncio.create_task(self._kicked(key)))
            self._busy.add(key)  # so the response that kicked it already says "busy"

    async def _kicked(self, key: str) -> None:
        self._busy.discard(key)
        await self.refresh(key)

    async def tick(self) -> None:
        """Runs every minute: keeps your own station's insight fresh."""
        if self.due("home"):
            await self.refresh("home")


def public(st: dict) -> dict:
    """What the browser gets (no internal bookkeeping)."""
    keep = ("status", "text", "provider", "model", "ts", "error", "busy", "offline")
    out = {k: st[k] for k in keep if k in st}
    if "sig" in st or "tried" in st:
        out["stale"] = bool(st.get("error")) and bool(st.get("text"))
    return out
