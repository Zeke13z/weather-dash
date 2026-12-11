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
import hashlib
import json
import logging
import math
import re
import time
from datetime import datetime, timedelta, timezone
from typing import Any, Optional

import httpx

from . import wx

log = logging.getLogger("insights")

MIN_GAP_S = 15 * 60  # fastest an early "something changed" refresh can happen
MANUAL_GAP_S = 60  # the owner's "new insight now" button: at most once a minute
RETRY_AFTER_ERROR_S = 10 * 60
SETTLE_S = 10 * 60  # a changed picture must hold this long before it triggers an early refresh
MAX_EARLY_PER_DAY = 8  # default cap on early refreshes (Settings: ai_early_max)
STALE_OBS_S = 90 * 60  # don't pay for an insight on readings older than this (station offline)

MODEL_LIST_TTL_S = 24 * 3600  # model lists are re-checked once a day (and from the Settings page)

# Built-in model lists, used only until the live list from the provider has been fetched
# (or when it can't be). Agents: re-check these against the providers' model pages on every
# update to this feature, and drop retired ones (see docs/PROJECT_GUIDE.md section 5.7).
# Last checked 2026-12-11: Anthropic models overview; ai.google.dev/gemini-api/docs/models.
CLAUDE_MODELS = [
    ["claude-opus-5-5", "Claude Opus 5.5"],
    ["claude-sonnet-5-5", "Claude Sonnet 5.5"],
    ["claude-haiku-5-5", "Claude Haiku 5.5"],
    ["claude-fable-5-2", "Claude Fable 5.2"],
]
GEMINI_MODELS = [
    ["gemini-4-hydrogen", "Gemini 4 Hydrogen (cheapest Gemini 4)"],
    ["gemini-4-neon", "Gemini 4 Neon"],
    ["gemini-4-carbon", "Gemini 4 Carbon"],
    ["gemini-4-argon", "Gemini 4 Argon"],
    ["gemini-flash-latest", "Gemini Flash (always the newest)"],
    ["gemini-3.8-flash", "Gemini 3.8 Flash"],
    ["gemini-3.6-flash", "Gemini 3.6 Flash"],
    ["gemini-3.5-flash-lite", "Gemini 3.5 Flash-Lite"],
    ["gemini-3.1-flash-lite", "Gemini 3.1 Flash-Lite"],
]
PROVIDERS = [
    ["claude-first", "Claude first, Gemini as backup"],
    ["gemini-first", "Gemini first, Claude as backup"],
    ["claude", "Claude only"],
    ["gemini", "Gemini only"],
]
LEVELS = [
    ["100", "Intro (100-level): everyday words, every term explained"],
    ["100-200", "Intro to sophomore (100-200 level)"],
    ["200", "Sophomore (200-level): names the physics, short definitions"],
    ["pro", "Pilot / meteorologist: technical, no definitions"],
]

_LEVEL_TEXT = {
    "100": "Teach it like a 100-level intro course for non-majors: everyday words, and explain any weather "
           "term in a few plain words the first time you use it.",
    "100-200": "Teach it at a 100-200 college course level: name the real physics (fronts, advection, "
               "pressure gradients, stability) and give each a short plain-language explanation.",
    "200": "Teach it at a 200-level course for meteorology students: use the proper terms with only brief "
           "definitions.",
    "pro": "Write it as a briefing for a pilot or meteorologist: technical terms, no definitions needed.",
}


JSON_MARKER = "Answer with only a JSON object"
NOTE_TOPICS = {
    "wind": "Wind", "feels_like": "Feels like", "humidity": "Humidity", "pressure": "Pressure",
    "rain": "Rain", "lightning": "Lightning", "sun_uv": "Sun and UV", "moon": "Moon",
}
# The History charts on the home page, each with the professor's read on its trend.
HISTORY_TOPICS = {"temp_dew": "Temperature and dew point", "pressure": "Sea-level pressure", "wind": "Wind",
                  "rain": "Rain"}
HISTORY_DAYS = 7  # days of daily history (and forecast days) the model sees when history notes are on


def _count(n: Any, default: int, words: int) -> str:
    """'exactly 1 sentence (...)' or 'up to N sentences (at most about W words)'."""
    try:
        n = max(1, min(12, int(n)))
    except (TypeError, ValueError):
        n = default
    if n == 1:
        return f"exactly 1 sentence (at most about {words} words)"
    return f"up to {n} sentences (at most about {n * words} words)"


def system_prompt(level: str = "100-200", sentences: Any = 3, outlook: bool = False, notes: bool = False,
                  today_n: Any = 2, days_n: Any = 3, note_n: Any = 2, history: bool = False, history_n: Any = 3) -> str:
    n = _count(sentences, 3, 30)
    return f"""You are the world's greatest weatherman: dual PhDs from Embry-Riddle in Meteorology and \
Meteorological Physics, decades of forecasting, and now a college professor who loves explaining \
the weather. {_LEVEL_TEXT.get(level, _LEVEL_TEXT["100-200"])}

You get a JSON snapshot from one personal weather station: current readings, how they have \
changed over the last 24 hours (3-hour blocks: averages, peak gust and totals; the newest block may \
be partial), and the forecast for the next 72 hours. Write {n} that explain WHY some of the data \
indicates a change (cite the specific readings: pressure tendency, wind shift, dew point trend, \
lightning, instability and so on) and what that likely means for the next 6 to 72 hours. Name the \
physical reason (for example a front, warm or cold advection, moisture return, a ridge building, \
radiational cooling).

Rules:
- Plain text: no markdown, no lists, no greeting, no sign-off.
- Use only the numbers in the snapshot and write them in the units it gives. Don't invent data.
- If nothing meaningful is changing, say what is keeping the pattern steady and how long that should last.
- Times are local to the station.""" + _blocks_prompt(outlook, notes, today_n, days_n, note_n, history, history_n)


def _blocks_prompt(outlook: bool, notes: bool, today_n: Any = 2, days_n: Any = 3, note_n: Any = 2,
                   history: bool = False, history_n: Any = 3) -> str:
    if not (outlook or notes or history):
        return ""
    keys = ['"insight": the explanation described above']
    if outlook:
        keys += [f'"today": a basic outlook for the rest of today and tonight, {_count(today_n, 2, 30)}',
                 f'"next_3_days": a basic outlook for the next 3 days, {_count(days_n, 3, 30)}, naming the days']
    if notes:
        topics = ", ".join(f'"{k}" ({v})' for k, v in NOTE_TOPICS.items())
        keys.append(f'"notes": an object with one short note ({_count(note_n, 2, 25)}) for each of '
                    f'these dashboard tiles: {topics}. Explain what the current reading means and how it ties into '
                    "the current or coming forecast. When a tile has nothing interesting going on (for example UV "
                    "0 at night, no rain, no lightning, calm wind), give a fun, true fact about that topic instead, "
                    "at the same course level. Don't repeat the same idea in two notes")
    if history:
        topics = ", ".join(f'"{k}" ({v})' for k, v in HISTORY_TOPICS.items())
        keys.append(f'"history": an object with one note ({_count(history_n, 3, 30)}) for each of these history '
                    f"charts: {topics}. Read the trend in the station's own history (the last "
                    f"{HISTORY_DAYS} full days plus today so far in last_{HISTORY_DAYS}_days, where a partial day isn't a real trend and the last 24 hours in 3-hour blocks): rising, "
                    "falling, steady or cycling, and by how much. Then explain what that trend means as it carries "
                    "into the forecast for today, the next 3 days and the coming week (next_days), and whether the "
                    "forecast agrees with it. For example: a dew point climbing for days means moisture return, "
                    "pressure falling day after day ahead of a system, a daily wind cycle, or a dry spell ending")
    return ("\n\n" + JSON_MARKER + " (no code fence, no other text) with these keys:\n- "
            + "\n- ".join(keys) + "\nEvery value is plain text following the rules above.")


SYSTEM = system_prompt()


def moon_info(ts: float) -> dict:
    """Moon phase from the mean synodic month (good to well under a day)."""
    synodic = 29.530588853
    age = ((ts - 947182440) / 86400) % synodic  # days since the new moon of 2000-01-06 18:14 UTC
    f = age / synodic
    illum = (1 - math.cos(2 * math.pi * f)) / 2
    names = ["new moon", "waxing crescent", "first quarter", "waxing gibbous", "full moon",
             "waning gibbous", "last quarter", "waning crescent"]
    name = names[int((f * 8 + 0.5) % 8)]
    to_full = ((0.5 - f) % 1) * synodic
    to_new = ((1 - f) % 1) * synodic
    return {"phase": name, "illuminated_pct": round(illum * 100), "age_days": round(age, 1),
            "days_to_full": round(to_full), "days_to_new": round(to_new), "note": "approximate (mean lunar month)"}


def _soft(v: Any, limit: int) -> Optional[str]:
    """Cleaned text, or None when it isn't usable text (never raises)."""
    if not isinstance(v, str):
        return None
    v = " ".join(v.replace("**", "").split())
    return v[:limit] or None


def parse_answer(raw: str, want_json: bool = False) -> dict:
    """The model's answer as {"text", "today", "next_3_days", "notes"}.
    A plain-text answer (no JSON at all) becomes just the main text. When the answer is JSON but
    can't be read (for example it was cut off), raise, so the backup provider or a retry takes over
    rather than showing raw JSON on the card."""
    raw = (raw or "").strip()
    start = raw.find("{")
    data = None
    if start >= 0:
        try:
            data, _ = json.JSONDecoder().raw_decode(raw, start)
        except ValueError:
            data = None
    if not isinstance(data, dict):
        if raw.startswith("{") or raw.startswith("```") or (want_json and start >= 0):
            m = re.search(r'"insight"\s*:\s*("(?:[^"\\]|\\.)*")', raw)
            text = _soft(json.loads(m.group(1)), 2000) if m else None
            if text:
                return {"text": text}  # salvage the main text from a cut-off answer
            raise InsightError("couldn't read the model's answer")
        return {"text": _clean(raw)}
    out: dict[str, Any] = {}
    for k in ("today", "next_3_days"):
        v = _soft(data.get(k), 1600)
        if v:
            out[k] = v
    notes = data.get("notes")
    if isinstance(notes, dict):
        out["notes"] = {k: t for k, t in ((k, _soft(v, 900)) for k, v in notes.items() if k in NOTE_TOPICS) if t}
    hist = data.get("history")
    if isinstance(hist, dict):
        out["history"] = {k: t for k, t in ((k, _soft(v, 1400)) for k, v in hist.items() if k in HISTORY_TOPICS) if t}
    text = _soft(data.get("insight"), 2000)
    if not text:
        if not out:
            raise InsightError("the model sent back an empty answer")
        text = out.get("today") or "Here's the forecaster's outlook."
    out["text"] = text
    return out


class InsightError(Exception):
    pass


def _model_error(msg: str) -> InsightError:
    """An error about one model only (not offered, or not for this key): roll-down may try another."""
    err = InsightError(msg)
    err.model_specific = True
    return err


class QuotaError(InsightError):
    """The provider said a quota or spend limit is used up; `until` is when to try it again."""
    def __init__(self, msg: str, until: float, per_model: bool = False):
        super().__init__(msg)
        self.until = until
        self.per_model = per_model  # a rate limit or quota for this model only (another model may work)


# Claude prices in US$ per million tokens (input, output), for the monthly budget.
# Thinking counts as output. Unknown models use the highest price, to stay on the safe side.
# Agents: re-check with the model lists (rule 8). Last checked 2026-12-11.
CLAUDE_PRICES = {
    "claude-fable-5-2": (8.0, 40.0), "claude-opus-5-5": (4.0, 20.0), "claude-sonnet-5-5": (2.0, 10.0),
    "claude-haiku-5-5": (0.10, 0.50),
}
_PRICE_FALLBACK = (8.0, 40.0)


def claude_cost(model: str, in_tokens: int, out_tokens: int) -> float:
    pin, pout = next((v for k, v in CLAUDE_PRICES.items() if model.startswith(k)), _PRICE_FALLBACK)
    return (in_tokens * pin + out_tokens * pout) / 1e6


# Limit presets for the Settings page. Picking one fills in the limit fields; changing any of
# them afterwards makes the preset "Custom". Gemini's free tier is per Google Cloud project and
# per model and changes often (December 2025: about 20 requests a day for Flash models, 5 a
# minute); Google only shows the current numbers in AI Studio. The app also learns from Google's
# "quota used up" answer and pauses Gemini until the quota resets (midnight Pacific).
LIMIT_FIELDS = ("ai_viewers_only", "ai_gemini_daily_max", "ai_claude_daily_max", "ai_claude_monthly_usd", "ai_refresh_minutes",
                "ai_early_max", "ai_peers")
LIMIT_PRESETS = {
    "gemini-free": {"label": "Gemini free tier (about 20 requests a day per model)",
                    "values": {"ai_viewers_only": True, "ai_gemini_daily_max": 18, "ai_claude_daily_max": 0, "ai_claude_monthly_usd": 0,
                               "ai_refresh_minutes": 90, "ai_early_max": 2, "ai_peers": False}},
    "gemini-paid": {"label": "Gemini paid tier (billing or credits linked)",
                    "values": {"ai_viewers_only": True, "ai_gemini_daily_max": 150, "ai_claude_daily_max": 0, "ai_claude_monthly_usd": 0,
                               "ai_refresh_minutes": 30, "ai_early_max": 8, "ai_peers": True}},
    "claude-5": {"label": "Claude, about $5 a month",
                 "values": {"ai_viewers_only": True, "ai_gemini_daily_max": 0, "ai_claude_daily_max": 0, "ai_claude_monthly_usd": 5,
                            "ai_refresh_minutes": 60, "ai_early_max": 8, "ai_peers": True}},
    "claude-15": {"label": "Claude, about $15 a month",
                  "values": {"ai_viewers_only": True, "ai_gemini_daily_max": 0, "ai_claude_daily_max": 0, "ai_claude_monthly_usd": 15,
                             "ai_refresh_minutes": 60, "ai_early_max": 8, "ai_peers": True}},
    "frugal": {"label": "Frugal: a few insights a day on any provider",
               "values": {"ai_viewers_only": True, "ai_gemini_daily_max": 8, "ai_claude_daily_max": 8, "ai_claude_monthly_usd": 2,
                          "ai_refresh_minutes": 180, "ai_early_max": 2, "ai_peers": False}},
    "none": {"label": "No extra limits (just the refresh interval)",
             "values": {"ai_viewers_only": False, "ai_gemini_daily_max": 0, "ai_claude_daily_max": 0, "ai_claude_monthly_usd": 0,
                        "ai_refresh_minutes": 60, "ai_early_max": 8, "ai_peers": True}},
}
LIMIT_PRESET_CHOICES = [["custom", "Custom (set the limits below)"]] + [[k, v["label"]] for k, v in LIMIT_PRESETS.items()]


def _next_pacific_midnight(now: float) -> float:
    from zoneinfo import ZoneInfo
    pt = datetime.fromtimestamp(now, ZoneInfo("America/Los_Angeles"))
    nxt = (pt + timedelta(days=1)).replace(hour=0, minute=0, second=5, microsecond=0)
    return nxt.timestamp()


def _gemini_quota_until(body: dict, now: float) -> tuple[float, bool]:
    """From Google's 429 answer: (when to try again, whether it was a per-day quota)."""
    delay = 60.0
    daily = False
    for d in (body.get("error") or {}).get("details") or []:
        t = d.get("@type", "")
        if t.endswith("RetryInfo"):
            try:
                delay = max(delay, float(str(d.get("retryDelay", "60s")).rstrip("s")))
            except ValueError:
                pass
        if t.endswith("QuotaFailure"):
            for v in d.get("violations") or []:
                if "PerDay" in (v.get("quotaId") or "") or "per_day" in (v.get("quotaMetric") or ""):
                    daily = True
    return (_next_pacific_midnight(now) if daily else now + delay), daily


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
                units: dict, alerts: list[dict], now: Optional[float] = None, history_days: int = 0) -> Optional[dict]:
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
    if history_days:
        start = (datetime.fromtimestamp(ts, tz) - timedelta(days=history_days)).strftime("%Y-%m-%d")
        today_s = datetime.fromtimestamp(ts, tz).strftime("%Y-%m-%d")
        past = []
        rows = db.daily(start_date=start)
        counts = sorted((d.get("n") or 0) for d in rows if d["local_date"] != today_s)
        full = counts[len(counts) // 2] if counts else 0  # a typical day's number of readings
        for d in rows:
            past.append({k: v for k, v in {
                "date": d["local_date"] + (" (today so far)" if d["local_date"] == today_s
                                           else " (partial day: readings missing)" if (d.get("n") or 0) < 0.6 * full else ""),
                "high": f.t(wx.c_to_f(d["tmax"])), "low": f.t(wx.c_to_f(d["tmin"])),
                "dew_point_low": f.t(wx.c_to_f(d["dmin"])), "dew_point_high": f.t(wx.c_to_f(d["dmax"])),
                "sea_level_pressure_low": f.p(wx.mb_to_inhg(d["pmin"])),
                "sea_level_pressure_high": f.p(wx.mb_to_inhg(d["pmax"])),
                "wind_average": f.wind(wx.ms_to_kt(d["wind_avg"])), "max_gust": f.wind(wx.ms_to_kt(d["gust_max"])),
                "rain_total": f.rain(wx.mm_to_in(d["rain_mm"])) or 0,
            }.items() if v is not None})
        if past:
            facts[f"last_{history_days}_days"] = past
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
    for d in (fc.get("daily") or [])[:max(4, history_days)]:
        days.append({k: v for k, v in {
            "date": d.get("date"), "sky": d.get("text"), "high": f.t(d.get("high_f")), "low": f.t(d.get("low_f")),
            "precip_chance_pct": d.get("precip_prob"), "precip": f.rain(d.get("precip_in")),
            "wind": f.wind(d.get("wind_kt")), "gust": f.wind(d.get("gust_kt")),
            "wind_from_deg": _num(d.get("wind_dir")),
        }.items() if v is not None})
    if days:
        facts["next_days"] = days
    today = (fc.get("daily") or [{}])[0]
    facts["sun_and_moon"] = {k: v for k, v in {
        "sunrise": _clock(today.get("sunrise")), "sunset": _clock(today.get("sunset")),
        "uv_max_today": today.get("uv"), **moon_info(ts),
    }.items() if v is not None}
    warn = [a.get("event") for a in alerts if a.get("event")]
    if warn:
        facts["active_alerts"] = warn[:6]
    return facts


def _clock(iso: Optional[str]) -> Optional[str]:
    try:
        return datetime.fromisoformat(iso).strftime("%I:%M %p").lstrip("0") if iso else None
    except (TypeError, ValueError):
        return None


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
            + "\n\nWrite your answer now.")


def _raw(text: str) -> str:
    text = (text or "").strip()
    if not text:
        raise InsightError("the model sent back an empty answer")
    return text


def _clean(text: str) -> str:
    text = " ".join((text or "").replace("**", "").split())
    if not text:
        raise InsightError("the model sent back an empty answer")
    return text[:900]


SPEND_PAUSE_S = 6 * 3600


def _claude_billing_problem(exc) -> bool:
    body = getattr(exc, "body", None)
    err = body.get("error") if isinstance(body, dict) else None
    text = (str(err.get("message", "")) if isinstance(err, dict) else str(getattr(exc, "message", ""))).lower()
    etype = str(err.get("type", "")) if isinstance(err, dict) else ""
    return etype == "billing_error" or "credit balance" in text or "spend limit" in text or "usage limit" in text


def _retry_after(exc, default: float) -> float:
    try:
        return max(5.0, min(3600.0, float(exc.response.headers.get("retry-after"))))
    except (AttributeError, TypeError, ValueError):
        return default


async def ask_claude(key: str, model: str, facts: dict, system: str = SYSTEM) -> tuple[str, str, float]:
    """Returns (text, model that actually answered: a declined request may be served by a fallback,
    estimated cost in US$)."""
    try:
        import anthropic
    except ImportError:
        raise InsightError("the anthropic package isn't installed yet (restart the container to install it)") from None
    client = anthropic.AsyncAnthropic(api_key=key, max_retries=1, timeout=90.0)
    args: dict[str, Any] = {
        "model": model, "max_tokens": 8000, "system": system,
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
        raise _model_error(f"this Claude API key can't use {model}") from None
    except anthropic.RateLimitError as exc:
        # A spend cap or empty credit balance: pause a few hours, then try again (topping up
        # or changing the key in Settings lifts the pause right away). Otherwise a short pause.
        if _claude_billing_problem(exc):
            raise QuotaError("Claude spend limit or credit balance reached", time.time() + SPEND_PAUSE_S) from None
        raise QuotaError("Claude rate limit reached", time.time() + _retry_after(exc, 120), per_model=True) from None
    except anthropic.NotFoundError:
        raise _model_error(f"Claude doesn't offer the model '{model}' anymore; pick another in Settings") from None
    except anthropic.APIStatusError as exc:
        if _claude_billing_problem(exc):  # "credit balance is too low" comes back as a 400
            raise QuotaError("Claude credit balance is too low", time.time() + SPEND_PAUSE_S) from None
        raise InsightError(f"Claude API error {exc.status_code}") from None
    except anthropic.APIConnectionError:
        raise InsightError("couldn't reach the Claude API") from None
    finally:
        await client.close()
    used = getattr(resp, "model", None) or model
    u = getattr(resp, "usage", None)
    tokens_in = sum(getattr(u, k, 0) or 0 for k in ("input_tokens", "cache_creation_input_tokens", "cache_read_input_tokens"))
    cost = claude_cost(used, tokens_in, getattr(u, "output_tokens", 0) or 0)
    if resp.stop_reason in ("refusal", "max_tokens"):
        err = InsightError("Claude declined this request" if resp.stop_reason == "refusal"
                           else "Claude's answer was cut off")
        err.cost = cost  # billed all the same
        raise err
    return _raw("".join(b.text for b in resp.content if b.type == "text")), used, cost


GEMINI_URL = "https://generativelanguage.googleapis.com/v1beta/models/{model}:generateContent"


_NO_THINKING_LEVEL: set[str] = set()


def _gemini_low_thinking(model: str) -> bool:
    """Gemini 3 and later take thinkingLevel; 2.x models use a token budget instead."""
    return not model.startswith("gemini-2") and model not in _NO_THINKING_LEVEL


async def ask_gemini(client: httpx.AsyncClient, key: str, model: str, facts: dict, system: str = SYSTEM) -> str:
    body = {
        "systemInstruction": {"parts": [{"text": system}]},
        "contents": [{"role": "user", "parts": [{"text": _prompt(facts)}]}],
        "generationConfig": {"maxOutputTokens": 12000,
                             **({"responseMimeType": "application/json"} if JSON_MARKER in system else {}),
                             # Like Claude's low effort: a short, cheap think (thinking is billed as output).
                             **({"thinkingConfig": {"thinkingLevel": "low"}} if _gemini_low_thinking(model) else {})},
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
        if r.status_code == 400 and "thinking" in msg.lower() and "thinkingConfig" in body["generationConfig"]:
            _NO_THINKING_LEVEL.add(model)  # this model doesn't take a thinking level: ask without one
            return await ask_gemini(client, key, model, facts, system)
        if "API key" in msg or r.status_code in (401, 403):
            raise InsightError("Gemini rejected the API key")
        raise InsightError(f"Gemini said: {msg[:160] or 'bad request'}")
    if r.status_code == 404:
        raise _model_error(f"Gemini doesn't offer the model '{model}' anymore; pick another in Settings")
    if r.status_code == 429:
        try:
            body = r.json()
        except ValueError:
            body = {}
        until, daily = _gemini_quota_until(body if isinstance(body, dict) else {}, time.time())
        raise QuotaError(f"Gemini's daily quota for {model} is used up (it resets at midnight Pacific)" if daily
                         else f"Gemini rate limit reached for {model}", until, per_model=True)
    if r.status_code >= 400:
        raise InsightError(f"Gemini API error {r.status_code}")
    data = r.json()
    cands = data.get("candidates") or []
    if not cands:
        reason = (data.get("promptFeedback") or {}).get("blockReason")
        raise InsightError(f"Gemini returned no answer{f' ({reason})' if reason else ''}")
    if cands[0].get("finishReason") == "MAX_TOKENS":
        raise InsightError("Gemini's answer was cut off")
    parts = (cands[0].get("content") or {}).get("parts") or []
    return _raw("".join(p.get("text", "") for p in parts if not p.get("thought")))


# ---- live model lists --------------------------------------------------------

_GEMINI_SKIP = ("tts", "image", "live", "embedding", "audio", "robotics", "computer-use", "transcribe",
                "translate", "aqa", "learnlm", "gemma", "nano", "omni", "deep-research", "antigravity")


async def list_claude_models(key: str) -> list[list[str]]:
    """[[id, label], ...] of Claude models this key can use, newest first. Free to call."""
    try:
        import anthropic
    except ImportError:
        raise InsightError("the anthropic package isn't installed yet") from None
    client = anthropic.AsyncAnthropic(api_key=key, max_retries=1, timeout=30.0)
    out = []
    try:
        async for m in client.models.list(limit=100):
            life = getattr(m, "lifecycle", None)
            if life == "retired" or not m.id.startswith("claude-"):
                continue
            label = m.display_name or m.id
            if life == "deprecated" or getattr(m, "deprecated_at", None):
                label += " (being retired)"
            out.append([m.id, label])
    except anthropic.AuthenticationError:
        raise InsightError("Claude rejected the API key") from None
    except anthropic.APIError:
        raise InsightError("couldn't get the model list from Anthropic") from None
    finally:
        await client.close()
    return out


async def list_gemini_models(client: httpx.AsyncClient, key: str, skipped: Optional[list] = None) -> list[list[str]]:
    """[[id, label], ...] of Gemini text models this key can use. Free to call. Gemini models the key
    lists that can't answer a normal text request (generateContent) are added to `skipped`."""
    out: list[list[str]] = []
    token = None
    for _ in range(5):
        params = {"pageSize": 1000, **({"pageToken": token} if token else {})}
        try:
            r = await client.get("https://generativelanguage.googleapis.com/v1beta/models", params=params,
                                 headers={"x-goog-api-key": key}, timeout=30.0, follow_redirects=False)
        except httpx.HTTPError:
            raise InsightError("couldn't reach the Gemini API") from None
        if r.status_code in (400, 401, 403):
            raise InsightError("Gemini rejected the API key")
        if r.status_code >= 400:
            raise InsightError(f"Gemini API error {r.status_code}")
        data = r.json()
        for m in data.get("models", []):
            mid = (m.get("name") or "").removeprefix("models/")
            if not mid.startswith("gemini") or any(x in mid for x in _GEMINI_SKIP):
                continue
            if "generateContent" not in (m.get("supportedGenerationMethods") or []):
                if skipped is not None:
                    skipped.append(mid)
                continue
            label = m.get("displayName") or mid
            out.append([mid, label if label != mid else mid])
        token = data.get("nextPageToken")
        if not token:
            break
    # The "latest" aliases first, then stable before preview, newest version first.
    def rank(item):
        mid = item[0]
        ver = [int(x) if x.isdigit() else 0 for x in mid.replace("gemini-", "").split("-")[0].split(".")]
        major, minor = (ver + [0, 0])[:2]
        return (0 if mid.endswith("-latest") else 1, 1 if ("preview" in mid or "exp" in mid) else 0, -major, -minor)
    out.sort(key=rank)
    return out


def _key_id(key: str) -> str:
    """Tells keys apart (so a new key re-checks the list) without keeping a copy of it."""
    return hashlib.sha256(key.encode()).hexdigest()[:12]


_FAMILIES = ("opus", "sonnet", "haiku", "fable", "flash-lite", "flash", "pro")


def is_offered(model: str, offered: list[str]) -> bool:
    """True when the list has this id, or a dated snapshot of it (or it is a snapshot of a listed alias)."""
    return any(m == model or m.startswith(model + "-") or model.startswith(m + "-") for m in offered)


def replacement(model: str, offered: list[str]) -> Optional[str]:
    """The newest offered model of the same family (opus, flash...). None when there is no
    same-family model: then the chosen one is kept, never swapped for a pricier kind."""
    fam = _family(model)
    if not fam:
        return None
    for mid in offered:
        if _family(mid) == fam:
            return mid
    return None


_CLAUDE_RANK = {"fable": 0, "opus": 1, "sonnet": 2, "haiku": 3}
_GEMINI_RANK = {"pro": 0, "flash": 1, "flash-lite": 2}  # unknown names count as top tier
# Gemini 4 uses names instead of Pro/Flash. By price (December 2026, per million tokens in/out):
# Argon and Carbon $4/$20, Neon $3/$15, Hydrogen $1.50/$7.50 (the only one with a free tier).
# Agents: re-check with the model lists (CLAUDE.md rule 6).
_GEMINI_NAMED = {"argon": 0, "carbon": 0, "neon": 0.5, "hydrogen": 1}
MAX_CHAIN = 5  # most models tried for one insight
_GEMINI_BARE = re.compile(r"^gemini-\d+(\.\d+)?-(pro|flash|flash-lite|[a-z]+)$")


# Gemini 4 names stand in for the old kinds: Argon, Carbon and Neon are Pro-class, Hydrogen Flash-class.
_NAMED_FAMILY = {"argon": "pro", "carbon": "pro", "neon": "pro", "hydrogen": "flash"}


def _family(model: str) -> Optional[str]:
    named = next((_NAMED_FAMILY[p] for p in model.split("-") if p in _NAMED_FAMILY), None)
    return named or next((f for f in _FAMILIES if f in model), None)


def _gemini_tier(mid: str) -> float:
    """0 = priciest tier (Pro, Argon, Carbon); higher = cheaper."""
    named = next((_GEMINI_NAMED[p] for p in mid.split("-") if p in _GEMINI_NAMED), None)
    if named is not None:  # also for snapshots and previews such as gemini-4-hydrogen-001
        return named
    return _GEMINI_RANK.get(_family(mid) or "", 0)


def _gemini_order(mid: str) -> tuple:
    ver = [int(x) if x.isdigit() else 0 for x in mid.replace("gemini-", "").split("-")[0].split(".")]
    major, minor = (ver + [0, 0])[:2]
    return (-major, -minor, _gemini_tier(mid), mid)


def rolldown_chain(provider: str, chosen: str, offered: list[str]) -> list[str]:
    """The chosen model, then the next lower models to fall back on when it hits a rate limit or
    quota: never a more capable (pricier) one, no previews, no "-latest" aliases, best first."""
    if provider == "gemini":
        # Only plain stable ids (gemini-3.8-flash, gemini-4-argon): dated snapshots (-001), previews,
        # "-latest" aliases and variants share a model's quota or have tiny limits of their own.
        cands = sorted(dict.fromkeys(m for m in offered if _GEMINI_BARE.match(m)), key=_gemini_order)
        tier = _gemini_tier(chosen)
        # Never a pricier tier (an older Pro after a newer Flash), never a newer model than the chosen one.
        start = cands.index(chosen) + 1 if chosen in cands else 0
        tail = [m for m in cands[start:] if _gemini_tier(m) >= tier
                and (chosen in cands or _family(m) in (_family(chosen), "flash-lite"))]
    else:
        best: dict[str, str] = {}
        for m in offered:  # the list is newest first: keep the newest of each family
            fam = _family(m)
            if fam in _CLAUDE_RANK and fam not in best:
                best[fam] = m
        r = _CLAUDE_RANK.get(_family(chosen) or "")
        tail = [] if r is None else [best[f] for f in sorted(best, key=_CLAUDE_RANK.get) if _CLAUDE_RANK[f] > r]
    out = [chosen]
    for m in tail:
        if m not in out:
            out.append(m)
    return out[:MAX_CHAIN]


# ---- usage and limits ----------------------------------------------------------

class Usage:
    """Calls per day and Claude spend per month, per provider, kept in the history database so
    a restart doesn't reset them. Gemini's day ends at midnight Pacific (when Google resets its
    quota); Claude's day ends at the station's midnight and its month on the 1st (UTC, like Anthropic)."""

    def __init__(self, db, tz_name):
        self.db = db
        self.tz_name = tz_name
        try:
            self.data = json.loads(db.get_meta("ai_usage") or "{}")
        except (ValueError, TypeError):
            self.data = {}
        if not isinstance(self.data, dict):
            self.data = {}

    def _day(self, prov: str, now: float) -> str:
        from zoneinfo import ZoneInfo
        tz = ZoneInfo("America/Los_Angeles") if prov == "gemini" else ZoneInfo(self.tz_name())
        return datetime.fromtimestamp(now, tz).strftime("%Y-%m-%d")

    @staticmethod
    def _month(now: float) -> str:
        return datetime.fromtimestamp(now, timezone.utc).strftime("%Y-%m")

    def _p(self, prov: str, now: float) -> dict:
        d = self.data.setdefault(prov, {})
        if d.get("day") != self._day(prov, now):
            d.update(day=self._day(prov, now), calls=0)
        if d.get("month") != self._month(now):
            d.update(month=self._month(now), cost=0.0, month_calls=0)
        return d

    def calls_today(self, prov: str, now: Optional[float] = None) -> int:
        return self._p(prov, now or time.time()).get("calls", 0)

    def cost_month(self, prov: str, now: Optional[float] = None) -> float:
        return self._p(prov, now or time.time()).get("cost", 0.0)

    def record(self, prov: str, cost: float = 0.0, now: Optional[float] = None) -> None:
        d = self._p(prov, now or time.time())
        d["calls"] = d.get("calls", 0) + 1
        d["month_calls"] = d.get("month_calls", 0) + 1
        d["cost"] = round(d.get("cost", 0.0) + cost, 6)
        self._save()

    def record_cost(self, prov: str, cost: float, now: Optional[float] = None) -> None:
        d = self._p(prov, now or time.time())
        d["cost"] = round(d.get("cost", 0.0) + cost, 6)
        self._save()

    def block(self, prov: str, until: float, why: str) -> None:
        self.data.setdefault(prov, {}).update(blocked_until=until, blocked_why=why)
        self._save()

    def unblock(self, prov: str) -> None:
        d = self.data.get(prov) or {}
        if d.pop("blocked_until", None) is not None:
            d.pop("blocked_why", None)
            self._save()

    def block_model(self, prov: str, model: str, until: float, why: str) -> None:
        models = self.data.setdefault(prov, {}).setdefault("models", {})
        now = time.time()
        for k in [k for k, v in models.items() if (v.get("until") or 0) <= now]:
            del models[k]  # drop pauses that have ended
        models[model] = {"until": until, "why": why}
        self._save()

    def unblock_models(self, prov: str) -> None:
        d = self.data.get(prov) or {}
        if d.pop("models", None):
            self._save()

    def model_blocked(self, prov: str, model: str, now: Optional[float] = None) -> Optional[str]:
        m = ((self.data.get(prov) or {}).get("models") or {}).get(model) or {}
        if (m.get("until") or 0) > (now or time.time()):
            return m.get("why") or "paused"
        return None

    def paused_models(self, prov: str, now: Optional[float] = None) -> list[dict]:
        now = now or time.time()
        models = (self.data.get(prov) or {}).get("models") or {}
        return [{"model": k, "until": v.get("until"), "why": v.get("why")}
                for k, v in models.items() if (v.get("until") or 0) > now]

    def blocked(self, prov: str, now: Optional[float] = None) -> Optional[str]:
        d = self.data.get(prov) or {}
        if (d.get("blocked_until") or 0) > (now or time.time()):
            return d.get("blocked_why") or "paused"
        return None

    def summary(self, now: Optional[float] = None) -> dict:
        now = now or time.time()
        out = {}
        for prov in ("claude", "gemini"):
            d = self._p(prov, now)
            out[prov] = {"calls_today": d.get("calls", 0), "calls_month": d.get("month_calls", 0),
                         "cost_month": round(d.get("cost", 0.0), 4) if prov == "claude" else None,
                         "paused_until": d.get("blocked_until") if self.blocked(prov, now) else None,
                         "paused_why": self.blocked(prov, now), "paused_models": self.paused_models(prov, now)}
        return out

    def _save(self) -> None:
        try:
            self.db.set_meta("ai_usage", json.dumps(self.data))
        except Exception as exc:  # noqa: BLE001 - counting must never break an insight
            log.warning("Couldn't save AI usage: %s", type(exc).__name__)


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
        self._manual: dict[str, float] = {}
        # provider -> {"models": [[id, label]], "checked": ts, "error": str, "source": "live"|"built-in"}
        self.models: dict[str, dict] = {}
        self.usage = Usage(svc.db, lambda: svc.station.timezone)
        self._models_lock = asyncio.Lock()

    # Which providers to try, in order, given the setting and the keys present.
    def plan(self) -> list[str]:
        s = self.svc.s
        order = {"claude-first": ["claude", "gemini"], "gemini-first": ["gemini", "claude"],
                 "claude": ["claude"], "gemini": ["gemini"]}.get(s.ai_provider, [])
        have = {"claude": bool(s.anthropic_api_key), "gemini": bool(s.gemini_api_key)}
        return [p for p in order if have[p]]

    def limit_reason(self, prov: str, now: Optional[float] = None) -> Optional[str]:
        """Why this provider can't be used right now (a limit from Settings or the provider), or None."""
        s = self.svc.s
        now = now or time.time()
        why = self.usage.blocked(prov, now)
        if why:
            return why
        name = "Claude" if prov == "claude" else "Gemini"
        chain = self.model_chain(prov)
        if all(self.usage.model_blocked(prov, m, now) for m in chain):
            return self.usage.model_blocked(prov, chain[-1], now) if len(chain) == 1 \
                else f"{name}: all {len(chain)} models in the roll-down are paused by rate limits"
        cap = s.ai_claude_daily_max if prov == "claude" else s.ai_gemini_daily_max
        if cap and self.usage.calls_today(prov, now) >= cap:
            return f"{name} reached your limit of {cap} insights today"
        if prov == "claude" and s.ai_claude_monthly_usd and \
                self.usage.cost_month("claude", now) >= s.ai_claude_monthly_usd:
            return f"Claude reached your ${s.ai_claude_monthly_usd:g} budget for this month"
        return None

    def allowed(self, now: Optional[float] = None) -> list[str]:
        return [p for p in self.plan() if not self.limit_reason(p, now)]

    def state(self, key: str) -> dict:
        s = self.svc.s
        if not s.ai_show:
            return {"status": "off"}
        if not self.plan():
            return {"status": "no-key"}
        hit = self.cache.get(key)
        offline = self._offline(key)
        limited = None
        if not self.allowed():
            limited = "; ".join(r for r in (self.limit_reason(p) for p in self.plan()) if r)
        if key != "home" and not s.ai_peers:
            limited = "insights for added stations are turned off in Settings"
        if not hit:
            st = "offline" if offline else "limited" if limited else "pending"
            return {"status": st, "busy": key in self._busy, "limited": limited}
        hit = dict(hit)
        if not s.ai_outlook:  # switched off since this answer: don't keep showing it
            hit.pop("today", None)
            hit.pop("next_3_days", None)
        if not s.ai_tile_notes:
            hit.pop("notes", None)
        if not s.ai_history_notes:
            hit.pop("history", None)
        return {"status": "ok" if hit.get("text") else "error", **hit, "busy": key in self._busy,
                "offline": offline, "limited": limited}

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
        if not self.svc.s.ai_show or not self.allowed(now) or key in self._busy:
            return False
        if key != "home" and not self.svc.s.ai_peers:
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
        return age >= MIN_GAP_S and now - seen[1] >= SETTLE_S and len(early) < self.svc.s.ai_early_max

    def settings_changed(self, changed: set) -> None:
        """React to a Settings save. A new key, model or provider order lifts a provider pause.
        Limit settings only change what's allowed, so they don't buy a new insight."""
        for prov in ("claude", "gemini"):
            keys = {"anthropic_api_key", "ai_claude_model"} if prov == "claude" else {"gemini_api_key", "ai_gemini_model"}
            if changed & (keys | {"ai_provider"}):
                self.usage.unblock(prov)
            if (("anthropic_api_key" if prov == "claude" else "gemini_api_key") in changed):
                self.usage.unblock_models(prov)  # a new key (or project) has its own quotas
        quiet = set(LIMIT_FIELDS) | {"ai_limit_preset", "ai_model_rolldown"}
        content = {k for k in changed if (k.startswith("ai_") and k not in quiet)
                   or k.endswith("_api_key") or k.startswith("units_")}
        if content:
            self.invalidate()
        self.svc.publish("insight", {"station": "*"})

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
        facts = build_facts(**inp, units=self.svc.s.units(),
                            history_days=HISTORY_DAYS if self.svc.s.ai_history_notes else 0)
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
        system = system_prompt(s.ai_level, s.ai_sentences, s.ai_outlook, s.ai_tile_notes,
                               s.ai_today_sentences, s.ai_3day_sentences, s.ai_note_sentences,
                               s.ai_history_notes, s.ai_history_sentences)
        errors = []
        try:
            for prov in self.allowed():
                got = await self._ask(prov, key, facts, system, errors)
                if not got:
                    continue
                answer, model = got
                now = time.time()
                # Settings changed while we waited: show this answer but refresh again right away.
                tried = now if gen == self._gen else 0
                self.cache[key] = {**answer, "provider": prov, "model": model, "ts": now, "tried": tried,
                                   "obs_ts": inp["cur"]["ts"], "sig": signature(inp["cur"], inp["fc"]),
                                   "fallback_errors": errors}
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

    async def _ask(self, prov: str, key: str, facts: dict, system: str, errors: list):
        """Try this provider's models, best first, rolling down on rate limits. (answer, model) or None."""
        s = self.svc.s
        name = "Claude" if prov == "claude" else "Gemini"

        def note(msg: str) -> None:
            errors.append(msg if msg.startswith(name) else f"{name}: {msg}")

        for want in self.model_chain(prov):
            if self.usage.model_blocked(prov, want):
                continue
            try:
                if prov == "claude":
                    text, model, cost = await ask_claude(s.anthropic_api_key, want, facts, system)
                    self.usage.record("claude", cost)  # counted only when an answer came back
                else:
                    model = want
                    text = await ask_gemini(self.svc.client, s.gemini_api_key, want, facts, system)
                    self.usage.record("gemini")
                return parse_answer(text, want_json=JSON_MARKER in system), model
            except QuotaError as exc:
                log.warning("AI insight for %s via %s (%s): %s", key, prov, want, exc)
                note(str(exc))
                if exc.per_model:
                    self.usage.block_model(prov, want, exc.until, str(exc))
                    continue  # roll down to the next model
                self.usage.block(prov, exc.until, str(exc))
                return None
            except InsightError as exc:
                if getattr(exc, "cost", 0):
                    self.usage.record_cost(prov, exc.cost)
                note(str(exc))
                log.warning("AI insight for %s via %s failed: %s", key, prov, exc)
                if getattr(exc, "model_specific", False):
                    continue  # this key can't use that model: try the next one down
                return None
            except Exception as exc:  # noqa: BLE001 - never let one provider's bug kill the loop
                note("unexpected error")
                log.warning("AI insight for %s via %s failed: %s", key, prov, type(exc).__name__)
                return None
        return None

    def kick(self, key: str) -> None:
        """Refresh in the background if due (used when someone opens a station's page)."""
        if self.due(key):
            self.svc.tasks = [t for t in self.svc.tasks if not t.done()]
            self.svc.tasks.append(asyncio.create_task(self._kicked(key)))
            self._busy.add(key)  # so the response that kicked it already says "busy"

    def refresh_now(self, key: str) -> None:
        """The owner asked for a new insight right now (Settings button). Skips the schedule,
        but never the limits. Raises ValueError with a readable reason when it can't."""
        s = self.svc.s
        if not s.ai_show:
            raise ValueError("The AI forecaster is turned off")
        if not self.plan():
            raise ValueError("Add a Claude or Gemini API key first")
        if key != "home" and not s.ai_peers:
            raise ValueError("Insights for added stations are turned off")
        if not self.allowed():
            raise ValueError("Paused: " + "; ".join(r for r in (self.limit_reason(p) for p in self.plan()) if r))
        if key in self._busy:
            return
        inp = self._inputs(key)
        if not inp or not inp["cur"]:
            raise ValueError("The station has no readings yet")
        last = self._manual.get(key, 0)
        if time.time() - last < MANUAL_GAP_S:
            raise ValueError("A new insight was asked for less than a minute ago")
        self._manual[key] = time.time()
        self.svc.tasks = [t for t in self.svc.tasks if not t.done()]
        self.svc.tasks.append(asyncio.create_task(self._kicked(key)))
        self._busy.add(key)

    async def _kicked(self, key: str) -> None:
        self._busy.discard(key)
        await self.refresh(key)

    # ---- which models exist ----

    def model_for(self, provider: str) -> str:
        """The model from Settings, unless the provider's live list says it's gone:
        then the newest of the same family (so a retired model can't silently stop the card)."""
        s = self.svc.s
        chosen = s.ai_claude_model if provider == "claude" else s.ai_gemini_model
        info = self.models.get(provider) or {}
        offered = [m[0] for m in info.get("models") or []]
        if info.get("source") != "live" or not offered or is_offered(chosen, offered):
            return chosen
        return replacement(chosen, offered) or chosen

    def model_chain(self, provider: str) -> list[str]:
        """Models to try for this provider, in order (just the chosen one when roll-down is off)."""
        top = self.model_for(provider)
        if not self.svc.s.ai_model_rolldown:
            return [top]
        info = self.models.get(provider) or {}
        live = info.get("source") == "live" and info.get("models")
        offered = [m[0] for m in (info["models"] if live else CLAUDE_MODELS if provider == "claude" else GEMINI_MODELS)]
        return rolldown_chain(provider, top, offered)

    def model_lists(self) -> dict:
        s = self.svc.s
        out = {}
        for prov, builtin, chosen in (("claude", CLAUDE_MODELS, s.ai_claude_model),
                                      ("gemini", GEMINI_MODELS, s.ai_gemini_model)):
            info = self.models.get(prov) or {}
            live = info.get("source") == "live" and info.get("models")
            models = info["models"] if live else builtin
            ids = [m[0] for m in models]
            out[prov] = {"models": models, "source": "live" if live else "built-in",
                         "checked": info.get("checked"), "error": info.get("error"),
                         "chosen": chosen, "chosen_offered": not live or is_offered(chosen, ids),
                         "using": self.model_for(prov), "chain": self.model_chain(prov),
                         "not_text": (info.get("not_text") or [])[:8] if live else []}
        return out

    async def check_models(self, force: bool = False) -> dict:
        """Ask each provider (with its saved key) which models it offers. Free; cached a day."""
        s = self.svc.s
        async with self._models_lock:
            now = time.time()
            for prov, key in (("claude", s.anthropic_api_key), ("gemini", s.gemini_api_key)):
                info = self.models.get(prov) or {}
                if not key:
                    self.models[prov] = {"source": "built-in", "error": None, "checked": None}
                    continue
                ttl = 60 if force else RETRY_AFTER_ERROR_S if info.get("error") else MODEL_LIST_TTL_S
                if info.get("key_id") == _key_id(key) and info.get("checked") and now - info["checked"] < ttl:
                    continue
                try:
                    skipped: list[str] = []
                    models = (await list_claude_models(key) if prov == "claude"
                              else await list_gemini_models(self.svc.client, key, skipped))
                    self.models[prov] = {"models": models, "source": "live" if models else "built-in",
                                         "checked": now, "error": None, "key_id": _key_id(key),
                                         "not_text": skipped}
                except InsightError as exc:
                    self.models[prov] = {**info, "checked": now, "error": str(exc), "key_id": _key_id(key)}
                except Exception as exc:  # noqa: BLE001
                    log.warning("Model list for %s failed: %s", prov, type(exc).__name__)
                    self.models[prov] = {**info, "checked": now, "error": "couldn't get the model list",
                                         "key_id": _key_id(key)}
        return self.model_lists()

    async def tick(self) -> None:
        """Runs every minute: keeps the model lists fresh (daily, free). Your own station's insight
        is refreshed here only when "Only while someone is looking" is off; otherwise only an open,
        visible home page asks for one (kick() from /api/insight?view=1)."""
        if self.svc.s.ai_show and self.plan():
            await self.check_models()
        if not self.svc.s.ai_viewers_only and self.due("home"):
            await self.refresh("home")


def for_visitor(st: dict, max_hours: float, now: Optional[float] = None) -> dict:
    """What a visitor (not the owner) sees: a working insight newer than max_hours, without the
    bookkeeping (errors, limits, busy), or nothing at all ("off" hides the card)."""
    now = now or time.time()
    ts = st.get("ts")
    if max_hours <= 0 or st.get("status") != "ok" or not st.get("text") or not isinstance(ts, (int, float)) \
            or now - ts > max_hours * 3600:
        return {"status": "off"}
    keep = ("status", "text", "today", "next_3_days", "notes", "history", "provider", "model", "ts")
    return {k: st[k] for k in keep if k in st}


def public(st: dict) -> dict:
    """What the browser gets (no internal bookkeeping)."""
    keep = ("status", "text", "today", "next_3_days", "notes", "history", "provider", "model", "ts", "error", "busy",
            "offline", "limited")
    out = {k: st[k] for k in keep if k in st}
    if "sig" in st or "tried" in st:
        out["stale"] = bool(st.get("error")) and bool(st.get("text"))
    return out
