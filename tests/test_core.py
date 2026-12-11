"""Sanity checks for the meteorology and data shaping. Run: python -m pytest -q"""
import asyncio
import json
import os
import tempfile
import time

os.environ.setdefault("DB_PATH", os.path.join(tempfile.mkdtemp(), "t.db"))

from app import wx  # noqa: E402
from app.config import Settings  # noqa: E402
from app.external import decode_metar  # noqa: E402


def test_standard_atmosphere():
    # Sea level, 15 C, dry air -> pressure and density altitude ~0
    assert abs(wx.pressure_altitude_ft(1013.25)) < 1
    assert abs(wx.density_altitude_ft(1013.25, 15.0, None)) < 30


def test_altimeter_roundtrip():
    stn = wx.station_pressure_from_altimeter_mb(1013.25, 180)
    assert abs(wx.altimeter_setting_mb(stn, 180) - 1013.25) < 0.05
    # ~1 inHg per 1000 ft near the surface
    assert 29.2 < wx.mb_to_inhg(stn) < 29.4


def test_hot_day_density_altitude():
    # KDFW (607 ft), 100 F, dew point 70 F, altimeter 29.92 -> DA roughly 3,400-3,600 ft
    stn = wx.station_pressure_from_altimeter_mb(1013.2, 607 / 3.28084)
    da = wx.density_altitude_ft(stn, wx.f_to_c(100), wx.f_to_c(70))
    assert 3300 < da < 3700


def test_dewpoint_and_comfort():
    assert abs(wx.dew_point_c(20, 50) - 9.3) < 0.2
    assert abs(wx.heat_index_f(96, 65) - 121) < 3
    assert abs(wx.wind_chill_f(20, 20) - 4) < 1


def test_crosswind():
    head, cross = wx.wind_components(270, 20, 270)
    assert abs(head - 20) < 1e-6 and abs(cross) < 1e-6
    head, cross = wx.wind_components(360, 10, 270)
    assert abs(head) < 1e-6 and abs(cross - 10) < 1e-6  # from the right


def test_flight_category():
    assert wx.flight_category(None, 10) == "VFR"
    assert wx.flight_category(2500, 10) == "MVFR"
    assert wx.flight_category(800, 10) == "IFR"
    assert wx.flight_category(3000, 0.5) == "LIFR"


def test_decode_metar():
    m = {"icaoId": "KDAL", "rawOb": "KDAL ...", "temp": 21, "dewp": 10, "wdir": "VRB", "wspd": 4,
         "visib": "10+", "altim": 1016.9, "clouds": [{"cover": "FEW", "base": 5000}, {"cover": "BKN", "base": 2500}]}
    d = decode_metar(m, 487)
    assert d["wind_vrb"] and d["ceiling_ft"] == 2500 and d["flight_category"] == "MVFR"
    assert abs(d["altimeter_inhg"] - 30.03) < 0.01


def test_service_ingest_and_forecast_shaping():
    from app.service import Service
    s = Settings()
    s.tempest_token = "x"
    s.db_path = os.path.join(tempfile.mkdtemp(), "svc.db")
    svc = Service(s)
    now = int(time.time())
    # WebSocket obs_st carries extra trailing fields; they must be ignored.
    ob = [now, 1.0, 2.0, 3.5, 200, 3, 990.0, 18.0, 60, 30000, 3, 300, 0.2, 1, 12, 2, 2.6, 1, 0.5, 0, 0, 0]
    asyncio.run(svc.handle_message({"type": "obs_st", "obs": [ob], "_source": "websocket"}))
    asyncio.run(svc.handle_message({"type": "evt_strike", "evt": [now, 12, 3000], "_source": "websocket"}))
    c = svc.current()
    assert abs(c["temp_f"] - 64.4) < 0.1 and c["rain_rate_inhr"] > 0.4
    assert c["lightning"]["last_distance_sm"] > 7
    svc.tempest_forecast = {
        "current_conditions": {"conditions": "Clear", "icon": "clear-night"},
        "forecast": {"daily": [{"day_start_local": now, "conditions": "Rain Likely", "icon": "rainy",
                                "air_temp_high": 70, "air_temp_low": 50, "precip_probability": 80,
                                "sunrise": now, "sunset": now + 36000}],
                     "hourly": [{"time": now, "air_temperature": 60, "conditions": "Clear", "icon": "clear-night",
                                 "precip_probability": 0, "wind_avg": 5, "wind_direction": 180}]}}
    f = svc.forecast()
    assert f["source"] == "tempest" and f["daily"][0]["icon"] == "rain" and f["now"]["is_day"] == 0
    kinds = {a["kind"] for a in svc.alerts()}
    assert "lightning" in kinds


def test_rate_limiter_first_minute_stays_under_cap():
    from app.tempest import RateLimiter
    lim = RateLimiter(90)
    assert lim.tokens <= 5  # no full-bucket burst on top of the refill


def test_backfill_resumes_after_restart():
    from app.service import Service

    class FakeRest:
        def __init__(self):
            self.calls = []

        async def device_obs(self, device_id, day_offset=None):
            self.calls.append(day_offset)
            if day_offset == 3:
                raise RuntimeError("boom")
            return {"obs": []}

    s = Settings()
    s.tempest_token = "x"
    s.backfill_days = 5
    s.db_path = os.path.join(tempfile.mkdtemp(), "bf.db")
    svc = Service(s)
    svc.station.device_id = 1
    svc.rest = FakeRest()
    try:
        asyncio.run(svc.backfill())
    except RuntimeError:
        pass
    assert svc.rest.calls == [5, 4, 3, 2, 1, 0]
    svc.rest = FakeRest()
    try:
        asyncio.run(svc.backfill())
    except RuntimeError:
        pass
    # Completed days are skipped; the failed day and today/yesterday are retried.
    assert svc.rest.calls == [3, 1, 0]


def test_udp_from_other_device_ignored():
    from app.service import Service
    s = Settings()
    s.tempest_token = "x"
    s.db_path = os.path.join(tempfile.mkdtemp(), "udp.db")
    svc = Service(s)
    svc.station.serial = "ST-0001"
    ob = [int(time.time()), 1, 2, 3, 200, 3, 990, 18, 60, 0, 0, 0, 0, 0, 0, 0, 2.6, 1]
    asyncio.run(svc.handle_message({"type": "obs_st", "serial_number": "ST-9999", "obs": [ob], "_source": "udp"}))
    assert svc.last_obs is None
    asyncio.run(svc.handle_message({"type": "obs_st", "serial_number": "ST-0001", "obs": [ob], "_source": "udp"}))
    assert svc.last_obs is not None


def test_settings_store_validate_persist_reset():
    from app.settings_store import SettingsStore
    s = Settings()
    db = os.path.join(tempfile.mkdtemp(), "set.db")
    store = SettingsStore(s, db)
    changed, restart = store.update({"alert_gust_kt": 35, "airports": "kdal, KDFW", "backfill_days": 10})
    assert changed == {"alert_gust_kt", "airports", "backfill_days"} and restart
    assert s.alert_gust_kt == 35 and s.airports == ["KDAL", "KDFW"]
    # Survives a restart (new Settings + store over the same DB)
    s2 = Settings()
    SettingsStore(s2, db)
    assert s2.alert_gust_kt == 35 and s2.airports == ["KDAL", "KDFW"]
    # Bad input is rejected and nothing changes
    import pytest
    with pytest.raises(ValueError):
        store.update({"alert_gust_kt": 500, "airports": ["KDAL"]})
    with pytest.raises(ValueError):
        store.update({"cities": [{"name": "X", "lat": 200, "lon": 0}]})
    assert s.airports == ["KDAL", "KDFW"]
    # Reset goes back to the environment default
    store.update({"alert_gust_kt": None})
    assert s.alert_gust_kt == Settings().alert_gust_kt and "alert_gust_kt" not in store.overrides


def test_settings_rejects_bad_numbers_and_types():
    import pytest
    from app.settings_store import validate
    for bad in (float("inf"), "Infinity", "nan", 90.9, True, None):
        with pytest.raises(ValueError):
            validate("backfill_days", bad)
    with pytest.raises(ValueError):
        validate("home_name", ["a"])
    with pytest.raises(ValueError):
        validate("cities", [{"name": "A", "lat": 1, "lon": 1}, {"name": "a", "lat": 2, "lon": 2}])
    assert validate("alert_gust_kt", "35") == 35.0


def test_parse_station_ref():
    from app.peers import parse_station_ref
    assert parse_station_ref("123456") == 123456
    assert parse_station_ref("https://tempestwx.com/station/123456/") == 123456
    assert parse_station_ref("tempestwx.com/station/123456/grid") == 123456
    assert parse_station_ref("  https://tempestwx.com/map/123456/40.0/-100.0/12 ") == 123456
    assert parse_station_ref("") is None and parse_station_ref("hello") is None and parse_station_ref("0") is None


def test_stations_setting_validation():
    import pytest
    from app.settings_store import validate
    v = validate("tempest_stations", [{"id": "123456", "name": " Lake ", "lat": 33, "lon": -96.5,
                                       "device_id": 7654321, "elev_m": 160}])
    assert v == [{"id": 123456, "name": "Lake", "lat": 33.0, "lon": -96.5, "elev_m": 160.0, "device_id": 7654321, "timezone": None}]
    assert validate("tempest_stations", [{"id": 5}])[0]["name"] == "Station 5"
    assert validate("tempest_stations", [{"id": 5, "lat": float("nan"), "device_id": True}])[0]["lat"] is None
    for bad in ([{"id": 1}, {"id": 1}], [{"id": "x"}], [{"id": -3}], "123456", [{"id": i} for i in range(1, 10)]):
        with pytest.raises(ValueError):
            validate("tempest_stations", bad)


def test_comfort_score():
    from app.peers import comfort_score
    now = time.time()
    nice = {"feels_f": 72, "dew_f": 50, "wind_kt": 5, "gust_kt": 8}
    assert comfort_score(nice, now) == (100, [])
    stormy = {"feels_f": 88, "dew_f": 72, "wind_kt": 18, "gust_kt": 35, "rain_rate_inhr": 0.3,
              "lightning": {"count_1h": 4, "last_ts": now - 60, "last_distance_sm": 4}}
    score, why = comfort_score(stormy, now)
    assert score == 0 and "rain in the last hour" in why and why[0].startswith(("lightning", "windy", "hot"))
    assert comfort_score({}, now) == (None, [])
    overhead = {**nice, "lightning": {"count_1h": 1, "last_ts": now - 30, "last_distance_sm": 0.0}}
    assert comfort_score(overhead, now)[0] == 70


def test_peer_feed_and_compare():
    from app.service import Service
    s = Settings()
    s.tempest_token = "x"
    s.db_path = os.path.join(tempfile.mkdtemp(), "peer.db")
    s.tempest_stations = [{"id": 123456, "name": "Lake", "lat": 33.0, "lon": -96.5, "elev_m": 160, "device_id": 777}]
    svc = Service(s)
    svc.station.station_id, svc.station.device_id = 1, 555
    now = int(time.time())
    mine = [now, 1, 2, 3, 200, 3, 990, 22, 50, 0, 0, 0, 0, 0, 0, 0, 2.6, 1]
    theirs = [now, 3.8, 5.8, 8.1, 198, 3, 988.6, 23.8, 79, 0, 0, 0, 0, 0, 0, 0, 2.62, 1, 1.0, 0, 0, 0]
    summary = {"dew_point": 19.9, "precip_total_1h": 0, "strike_count_1h": 0, "pressure_trend": "steady"}
    # The other station's obs must not leak into ours, even if it arrives on our socket.
    asyncio.run(svc.handle_message({"type": "obs_st", "device_id": 777, "obs": [theirs], "_source": "websocket"}))
    assert svc.last_obs is None
    asyncio.run(svc.handle_message({"type": "obs_st", "device_id": 555, "obs": [mine], "_source": "websocket"}))
    asyncio.run(svc.handle_peer_message({"type": "obs_st", "device_id": 777, "obs": [theirs], "summary": summary}))
    asyncio.run(svc.handle_peer_message({"type": "obs_st", "device_id": 999, "obs": [theirs], "summary": summary}))
    cmp = svc.compare()
    home, peer = cmp["rows"]
    assert home["kind"] == "home" and peer["name"] == "Lake" and not peer.get("waiting")
    assert abs(peer["temp_f"] - 74.8) < 0.1 and abs(peer["dew_f"] - 67.8) < 0.1
    assert abs(peer["rain_today_in"] - 0.039) < 0.001 and 29 < peer["pressure_inhg"] < 30.5
    assert 14 < peer["distance_mi"] < 17 and peer["score"] is not None
    assert cmp["best_ids"] and set(cmp["best_ids"]) <= {1, 123456}


def test_station_metar_build():
    from app import stationmetar as sm
    now = 1796538000
    rows = [{"ts": now - 540 + i * 60, "wind_avg": 5.0, "wind_gust": 14.0 if i == 5 else 7.0,
             "wind_dir": 350 if i % 2 else 10, "station_mb": 990.0, "temp_c": 21.6, "rh": 60,
             "rain_mm": 0.3, "precip_type": 1, "strike_count": 1 if i == 9 else 0, "strike_dist_km": 7}
            for i in range(10)]
    r = sm.build(rows, ident="TMPS", elev_m=180, window_min=10, now=now, rain_last_hr_mm=3.0, pressure_3h_mb=991.2)
    m = r["metar"]
    assert m.startswith("METAR TMPS 060620Z AUTO 36010G27KT +TSRA 22/14 A2985 RMK")
    assert "PK WND 35027/0616" in m and "T02160135" in m and "P0012" in m and "57012" in m
    calm = sm.build([{"ts": now, "wind_avg": 0.2, "wind_dir": 100, "temp_c": -0.4, "rh": 90, "station_mb": 1000}],
                    ident="TMPS", elev_m=100, window_min=10, now=now)["metar"]
    assert "00000KT" in calm and " M00/M02 " in calm and "+TS" not in calm
    # Light and variable: VRB. Strong and swinging 60+: ddd + dddVddd.
    swing = [{"ts": now - 60 * i, "wind_avg": 2.0, "wind_dir": d} for i, d in enumerate([90, 160, 120, 100])]
    assert " VRB04KT " in sm.build(sorted(swing, key=lambda r: r["ts"]), ident="TMPS", elev_m=0, window_min=10, now=now)["metar"]
    strong = [{"ts": now - 60 * i, "wind_avg": 6.0, "wind_dir": d} for i, d in enumerate([90, 160, 120, 100])]
    assert " 12012KT 090V160 " in sm.build(sorted(strong, key=lambda r: r["ts"]), ident="TMPS", elev_m=0, window_min=10, now=now)["metar"]
    assert sm.build([], ident="TMPS", elev_m=0, window_min=10)["metar"] is None
    # Review fixes: exactly 25 kt peak gets no PK WND; -2.5 C is M02; -0.04 C is T0000; P rounds, not ceil.
    base = {"wind_avg": 5.0, "wind_dir": 180, "station_mb": 1000, "rh": 90}
    m = sm.build([{**base, "ts": now, "wind_gust": 12.861, "temp_c": -2.5}], ident="TMPS", elev_m=0, window_min=10,
                 now=now, rain_last_hr_mm=0.26)["metar"]
    assert "PK WND" not in m and " M02/" in m and "P0001" in m
    assert "T0000" in sm.build([{**base, "ts": now, "temp_c": -0.04}], ident="TMPS", elev_m=0, window_min=10, now=now)["metar"]
    # Lightning older than 15 minutes is not a thunderstorm now; distances are in NM (8.5 km = 4.6 NM is TS).
    hour = [{**base, "ts": now - 3540 + 60 * i, "temp_c": 20, "strike_count": 1 if i == 0 else 0, "strike_dist_km": 3}
            for i in range(60)]
    assert "TS" not in sm.build(hour, ident="TMPS", elev_m=0, window_min=60, now=now)["metar"].split(" RMK")[0]
    assert " TS " in sm.build([{**base, "ts": now, "temp_c": 20}], ident="TMPS", elev_m=0, window_min=10, now=now,
                              strikes=[{"ts": now, "distance_km": 8.5}])["metar"]
    # Wind from every direction is VRB even when strong.
    box = [{"ts": now - 60 * (4 - i), "wind_avg": 6.0, "wind_dir": d} for i, d in enumerate([0, 90, 180, 270, 45])]
    assert " VRB" in sm.build(box, ident="TMPS", elev_m=0, window_min=10, now=now)["metar"]
    # Rain in 5-minute power-save rows: 0.5 mm per 5 min is 0.24 in/hr, moderate (no + or -).
    rain = [{**base, "ts": now - 300 * (1 - i), "temp_c": 20, "rain_mm": 0.5, "precip_type": 1, "interval_min": 5}
            for i in range(2)]
    assert " RA " in sm.build(rain, ident="TMPS", elev_m=0, window_min=10, now=now)["metar"]


def test_station_metar_service_home_and_peer():
    from app.service import Service
    s = Settings()
    s.tempest_token = "x"
    s.db_path = os.path.join(tempfile.mkdtemp(), "sm.db")
    s.tempest_stations = [{"id": 123456, "name": "Lake", "lat": 33.0, "lon": -96.5, "elev_m": 160, "device_id": 777}]
    svc = Service(s)
    svc.station.station_id, svc.station.device_id = 1, 555
    now = int(time.time())
    for i in range(70):
        ob = [now - 60 * (69 - i), 1, 3, 5, 180, 3, 990, 20 + i / 70, 50, 0, 0, 0, 0, 0, 0, 0, 2.6, 1]
        asyncio.run(svc.handle_message({"type": "obs_st", "device_id": 555, "obs": [ob], "_source": "websocket"}))
    h10, h60 = svc.station_metar("home", 10), svc.station_metar("home", 60)
    assert h10["count"] == 10 and h60["count"] == 60 and h10["metar"].startswith("METAR TMPS ")
    assert svc.station_metar("123456", 10)["metar"] is None  # no readings yet
    ob = [now, 1, 3, 5, 180, 3, 990, 21, 50, 0, 0, 0, 0, 0, 0, 0, 2.6, 1, 0, 0, 0, 0]
    asyncio.run(svc.handle_peer_message({"type": "obs_st", "device_id": 777, "obs": [ob], "summary": {}}))
    p = svc.station_metar("123456", 60)
    assert p["metar"].startswith("METAR T456 ") and p["note"] and [c["id"] for c in p["choices"]] == ["home", "123456"]
    # The same station on the home page: live numbers, its own history file, renamed name.
    asyncio.run(svc.handle_peer_message({"type": "evt_strike", "device_id": 777, "evt": [now, 12, 100]}))
    v = svc.station_view(svc.peer("123456"))
    assert v["station"]["name"] == "Lake" and abs(v["current"]["temp_f"] - 69.8) < 0.1
    assert v["history_rows"] == 1 and v["current"]["lightning"]["last_ts"] == now
    assert os.path.exists(os.path.join(os.path.dirname(s.db_path), "peers", "123456.db"))
    assert "plain" in v["forecast"] and svc.peer("1") is None and svc.peer("999") is None


def test_wind_trace():
    from app.service import Service
    s = Settings()
    s.tempest_token = "x"
    s.db_path = os.path.join(tempfile.mkdtemp(), "wt.db")
    s.tempest_stations = [{"id": 123456, "name": "Lake", "lat": 33.0, "lon": -96.5, "elev_m": 160, "device_id": 777}]
    svc = Service(s)
    svc.station.station_id, svc.station.device_id = 1, 555
    now = int(time.time())
    assert svc.wind_trace(None, 3)["samples"] == []
    for i in range(120):  # 6 minutes of 3-second wind
        asyncio.run(svc.handle_message({"type": "rapid_wind", "device_id": 555, "ob": [now - 357 + 3 * i, 4.0, 200]}))
    t1, t5 = svc.wind_trace(None, 1), svc.wind_trace(None, 9)
    assert t1["source"] == "3-second" and 19 <= len(t1["samples"]) <= 21 and t5["minutes"] == 5 and len(t5["samples"]) >= 99
    ob = [now, 1, 3, 5, 180, 3, 990, 21, 50, 0, 0, 0, 0, 0, 0, 0, 2.6, 1, 0, 0, 0, 0]
    asyncio.run(svc.handle_peer_message({"type": "obs_st", "device_id": 777, "obs": [ob], "summary": {}}))
    p = svc.wind_trace(svc.peer("123456"), 3)
    assert p["source"] == "1-minute" and len(p["samples"]) == 1 and p["samples"][0]["dir"] == 180


def test_display_units_and_choices():
    from app import wx as w
    from app.settings_store import validate
    assert w.show_temp(32, {"temp": "C"}) == "0°C" and w.show_temp(72.4, {}) == "72°F"
    assert w.show_wind(10, {"wind": "mph"}) == "12 mph" and w.show_wind(10, {"wind": "m/s"}) == "5.1 m/s"
    assert w.show_dist(10, {"distance": "km"}) == "16 km"
    assert validate("units_pressure", "hPa") == "hPa" and validate("map_base", "satellite") == "satellite"
    for bad in ("Pa", None, 3):
        try:
            validate("units_pressure", bad)
            raise AssertionError("accepted a bad unit")
        except ValueError:
            pass
    from app import peers as pl
    score, why = pl.comfort_score({"feels_f": 50, "wind_kt": 20, "gust_kt": 30}, 0, {"temp": "C", "wind": "km/h"})
    assert any("10° feels-like" in x for x in why) and any("km/h" in x for x in why)


def test_launcher_update_and_rollback(monkeypatch, tmp_path):
    import importlib
    import json as _json
    monkeypatch.setenv("DB_PATH", str(tmp_path / "weather.db"))
    monkeypatch.delenv("AUTO_UPDATE", raising=False)
    import launcher
    importlib.reload(launcher)
    latest = {"sha": "a" * 40, "message": "new", "date": "2026-12-06T00:00:00Z"}
    calls = []

    def fake_download(commit):
        calls.append(commit["sha"])
        d = launcher.CODE / commit["sha"]
        (d / "app").mkdir(parents=True, exist_ok=True)
        (d / "app" / "main.py").write_text("")
        (d / "requirements.txt").write_bytes((launcher.BAKED / "requirements.txt").read_bytes())
        return d

    monkeypatch.setattr(launcher, "latest_commit", lambda: latest)
    monkeypatch.setattr(launcher, "download", fake_download)
    state = lambda: _json.loads(launcher.STATE.read_text())  # noqa: E731

    # First start: downloads the newest version and runs it as "pending".
    assert launcher.choose() == launcher.CODE / latest["sha"] and state()["pending"] == latest["sha"]
    # It crashed before being marked good: next start rolls back to the built-in copy and won't retry it.
    assert launcher.choose() == launcher.BAKED and latest["sha"] in state()["bad"]
    assert launcher.choose() == launcher.BAKED and len(calls) == 1
    # The user presses "Install update": force lets it try again.
    s = state(); s["force"] = latest["sha"]; launcher.STATE.write_text(_json.dumps(s))
    assert launcher.choose() == launcher.CODE / latest["sha"]
    # Marked good by the app: later starts run it without downloading again.
    s = state(); s.update(good=latest["sha"], pending=None); launcher.STATE.write_text(_json.dumps(s))
    assert launcher.choose() == launcher.CODE / latest["sha"] and len(calls) == 2
    # Turned off on the Settings page: no GitHub check at all.
    (tmp_path / "settings.json").write_text(_json.dumps({"update_on_start": False}))
    monkeypatch.setattr(launcher, "latest_commit", lambda: (_ for _ in ()).throw(AssertionError("checked")))
    assert launcher.choose() == launcher.CODE / latest["sha"]
    # No internet: starts what's already here.
    (tmp_path / "settings.json").write_text("{}")
    monkeypatch.setattr(launcher, "latest_commit", lambda: (_ for _ in ()).throw(OSError("offline")))
    assert launcher.choose() == launcher.CODE / latest["sha"]


def test_mark_good_later(monkeypatch, tmp_path):
    import json as _json
    from app import updates
    sha = "b" * 40
    state_file = tmp_path / "state.json"
    state_file.write_text(_json.dumps({"good": "c" * 40, "pending": sha}))
    for old in ("c" * 40, "d" * 40, sha):
        (tmp_path / old).mkdir()
    monkeypatch.setenv("WEATHER_DASH_STATE", str(state_file))
    monkeypatch.setattr(updates, "GOOD_AFTER_S", 0)
    monkeypatch.setattr(updates, "running", lambda: {"sha": sha})
    asyncio.run(updates.mark_good_later())
    st = _json.loads(state_file.read_text())
    assert st["good"] == sha and st["pending"] is None and st["previous"] == "c" * 40
    assert not (tmp_path / ("d" * 40)).exists() and (tmp_path / ("c" * 40)).exists()


def test_clean_exit_is_not_a_crash(monkeypatch, tmp_path):
    import json as _json
    from app import updates
    sha = "e" * 40
    state_file = tmp_path / "state.json"
    state_file.write_text(_json.dumps({"good": "c" * 40, "pending": sha, "bad": []}))
    monkeypatch.setenv("WEATHER_DASH_STATE", str(state_file))
    monkeypatch.setattr(updates, "running", lambda: {"sha": sha})
    updates.clean_exit()
    st = _json.loads(state_file.read_text())
    assert st["pending"] is None and st["good"] == sha and st["previous"] == "c" * 40


def test_update_apply_needs_json():
    from fastapi.testclient import TestClient
    from app import main
    r = TestClient(main.app).post("/api/update/apply")
    assert r.status_code in (415, 422)


def test_secret_settings_are_write_only(tmp_path):
    import json as _json
    import stat
    import pytest
    from app.settings_store import SettingsStore
    s = Settings()
    s.anthropic_api_key = s.gemini_api_key = ""
    store = SettingsStore(s, str(tmp_path / "w.db"))
    key = "sk-ant-api03-" + "A" * 30 + "wxyz"
    store.update({"anthropic_api_key": key, "ai_gemini_model": "gemini-3.8-flash"})
    assert s.anthropic_api_key == key
    view = {f["key"]: f for f in store.view()}
    assert view["anthropic_api_key"]["value"] == "" and view["anthropic_api_key"]["is_set"]
    assert view["anthropic_api_key"]["hint"] == "wxyz" and key not in _json.dumps(store.view())
    # Kept out of settings.json, in an owner-only secrets.json
    assert key not in (tmp_path / "settings.json").read_text()
    assert _json.loads((tmp_path / "secrets.json").read_text())["anthropic_api_key"] == key
    assert stat.S_IMODE((tmp_path / "secrets.json").stat().st_mode) == 0o600
    s2 = Settings()
    s2.anthropic_api_key = ""
    SettingsStore(s2, str(tmp_path / "w.db"))
    assert s2.anthropic_api_key == key and s2.ai_gemini_model == "gemini-3.8-flash"
    # Bad keys are rejected without echoing what was typed
    with pytest.raises(ValueError) as e:
        store.update({"gemini_api_key": "short secret"})
    assert "short" not in str(e.value)
    with pytest.raises(ValueError):
        store.update({"ai_gemini_model": "bad model/../x"})
    store.update({"anthropic_api_key": None})
    assert s.anthropic_api_key == "" and "anthropic_api_key" not in _json.loads((tmp_path / "secrets.json").read_text())


def _insight_service(tmp):
    from app.service import Service
    s = Settings()
    s.tempest_token = "x"
    s.db_path = os.path.join(tmp, "ai.db")
    s.anthropic_api_key = s.gemini_api_key = ""
    s.ai_provider = "claude-first"
    s.units_temp, s.units_pressure = "C", "hPa"
    svc = Service(s)
    now = int(time.time())
    for i in range(0, 6 * 3600, 600):  # 6 hours of falling pressure and veering wind
        ob = [now - 6 * 3600 + i, 1, 3, 6, 150 + i / 360, 3, 995 - i / 1800, 22, 70, 0, 0, 0, 0, 0, 0, 0, 2.6, 10]
        asyncio.run(svc.handle_message({"type": "obs_st", "obs": [ob], "_source": "websocket"}))
    return svc


def test_insight_facts_units_and_fallback(tmp_path, monkeypatch):
    from app import insights
    svc = _insight_service(str(tmp_path))
    ins = svc.insights
    assert ins.state("home")["status"] == "no-key" and not ins.due("home")
    inp = ins._inputs("home")
    facts = insights.build_facts(**inp, units=svc.s.units())
    assert facts["units"]["temperature"] == "°C" and facts["units"]["pressure"] == "hPa"
    assert abs(facts["now"]["temperature"] - 22) < 0.6  # Celsius, as chosen
    assert facts["now"]["pressure_change"]["last_3h"] < -1  # hPa, falling
    assert facts["last_24h_3h_averages"]

    calls = []

    async def bad_claude(key, model, f, system=None):
        calls.append(("claude", key))
        raise insights.InsightError("Claude rejected the API key")

    async def good_gemini(client, key, model, f, system=None):
        assert "college professor" in system and "100-200" in system
        calls.append(("gemini", key))
        return "Pressure is falling **steadily** as the wind backs; expect showers within 24 hours."

    monkeypatch.setattr(insights, "ask_claude", bad_claude)
    monkeypatch.setattr(insights, "ask_gemini", good_gemini)
    svc.s.anthropic_api_key, svc.s.gemini_api_key = "a" * 30, "g" * 30
    assert ins.plan() == ["claude", "gemini"] and ins.due("home")
    st = asyncio.run(ins.refresh("home"))
    assert [c[0] for c in calls] == ["claude", "gemini"]
    assert st["status"] == "ok" and st["provider"] == "gemini" and "**" not in st["text"]
    assert not ins.due("home")  # cached until the refresh interval or a real change
    pub = insights.public(st)
    assert "sig" not in pub and "fallback_errors" not in pub and not pub["stale"]

    # Both fail: the last good text stays up, marked stale
    async def bad_gemini(client, key, model, f, system=None):
        raise insights.InsightError("Gemini rate limit or quota reached")
    monkeypatch.setattr(insights, "ask_gemini", bad_gemini)
    ins.invalidate()
    st2 = insights.public(asyncio.run(ins.refresh("home")))
    assert st2["text"] == st["text"] and st2["stale"] and "quota" in st2["error"]
    svc.s.ai_show = False
    assert ins.state("home")["status"] == "off" and not ins.due("home")


def test_insight_signature_triggers_early_refresh(tmp_path):
    from app import insights
    svc = _insight_service(str(tmp_path))
    svc.s.gemini_api_key = "g" * 30
    ins = svc.insights
    inp = ins._inputs("home")
    sig = insights.signature(inp["cur"], inp["fc"])
    now = time.time()
    ins.cache["home"] = {"text": "x", "ts": now, "tried": now - 20 * 60, "sig": sig}
    assert not ins.due("home")  # same picture, not yet an hour old
    ins.cache["home"]["sig"] = ("different",)
    assert not ins.due("home", now)  # changed: first sighting, wait to see it hold
    assert not ins.due("home", now + 5 * 60)
    assert ins.due("home", now + 11 * 60)  # held 10+ minutes, last try 15+ minutes ago
    ins._early["home"] = [now] * insights.MAX_EARLY_PER_DAY
    assert not ins.due("home", now + 11 * 60)  # daily cap on early refreshes
    ins.cache["home"]["tried"] = now - 61 * 60
    assert ins.due("home", now)  # the regular interval always applies
    ins.cache["home"]["error"] = "Gemini rate limit"
    ins.cache["home"]["tried"] = now - 11 * 60
    assert ins.due("home", now)  # a failed refresh retries after 10 minutes
    # Station offline: no paid call on old readings
    svc.last_obs = [now - 3 * 3600] + svc.last_obs[1:]
    svc._cache.clear()
    assert not ins.due("home") and ins.state("home")["offline"]


def test_model_lists_and_retired_model(tmp_path, monkeypatch):
    from app import insights
    svc = _insight_service(str(tmp_path))
    ins = svc.insights
    svc.s.anthropic_api_key, svc.s.gemini_api_key = "a" * 30, "g" * 30
    svc.s.ai_claude_model, svc.s.ai_gemini_model = "claude-opus-4-8", "gemini-flash-latest"
    lists = ins.model_lists()
    assert lists["claude"]["source"] == "built-in" and lists["claude"]["using"] == "claude-opus-4-8"

    async def claude_list(key):
        return [["claude-opus-5-5", "Claude Opus 5.5"], ["claude-haiku-5-5", "Claude Haiku 5.5"]]

    async def gemini_list(client, key, skipped=None):
        raise insights.InsightError("Gemini rejected the API key")

    monkeypatch.setattr(insights, "list_claude_models", claude_list)
    monkeypatch.setattr(insights, "list_gemini_models", gemini_list)
    lists = asyncio.run(ins.check_models())
    # The saved Claude model is gone from Anthropic's list: flagged, and the newest Opus is used instead
    assert lists["claude"]["source"] == "live" and not lists["claude"]["chosen_offered"]
    assert lists["claude"]["using"] == "claude-opus-5-5" and ins.model_for("claude") == "claude-opus-5-5"
    # Gemini failed: built-in list, the error shown, the chosen model kept
    assert lists["gemini"]["source"] == "built-in" and "rejected" in lists["gemini"]["error"]
    assert ins.model_for("gemini") == "gemini-flash-latest"
    assert "a" * 30 not in json.dumps(lists) and "key_id" not in json.dumps(lists)
    assert insights.replacement("gemini-3.6-flash", ["gemini-flash-latest", "gemini-3.8-flash-lite", "gemini-3.8-flash"]) == "gemini-flash-latest"
    # Prompt follows the level and length settings
    p = insights.system_prompt("pro", "1")
    assert "exactly 1 sentence" in p and "no definitions" in p


def test_model_matching_and_off_migration(tmp_path):
    from app import insights
    from app.settings_store import SettingsStore
    # No same-family model: keep the chosen one rather than jump to a pricier kind
    assert insights.replacement("claude-haiku-4-5", ["claude-opus-5-5", "claude-sonnet-5-5"]) is None
    # Dated snapshots count as the same model
    assert insights.is_offered("claude-opus-4-5", ["claude-opus-5-5-20261101", "claude-opus-4-5-20251101"])
    (tmp_path / "settings.json").write_text('{"ai_provider": "off"}')
    s = Settings()
    s.ai_show = True
    SettingsStore(s, str(tmp_path / "m.db"))
    assert s.ai_show is False and s.ai_provider in ("claude-first", "gemini-first", "claude", "gemini")
    assert json.loads((tmp_path / "settings.json").read_text()) == {"ai_show": False}


def test_ai_limits_presets_and_quota(tmp_path, monkeypatch):
    from app import insights
    from app.settings_store import validate
    # Every preset value passes the Settings validation, and each preset sets every limit field
    for name, p in insights.LIMIT_PRESETS.items():
        assert set(p["values"]) == set(insights.LIMIT_FIELDS), name
        for k, v in p["values"].items():
            assert validate(k, v) == v
    svc = _insight_service(str(tmp_path))
    ins = svc.insights
    svc.s.anthropic_api_key, svc.s.gemini_api_key = "a" * 30, "g" * 30
    svc.s.ai_provider = "gemini-first"
    svc.s.ai_gemini_daily_max = 2
    calls = []

    async def gemini(client, key, model, f, system=None):
        calls.append("gemini")
        return "Gemini says pressure is falling."

    async def claude(key, model, f, system=None):
        calls.append("claude")
        return "Claude says pressure is falling.", model, 0.02

    monkeypatch.setattr(insights, "ask_gemini", gemini)
    monkeypatch.setattr(insights, "ask_claude", claude)
    for _ in range(3):
        ins.invalidate()
        asyncio.run(ins.refresh("home"))
    # Two Gemini insights, then its daily cap hands over to Claude
    assert calls == ["gemini", "gemini", "claude"]
    u = ins.usage.summary()
    assert u["gemini"]["calls_today"] == 2 and u["claude"]["calls_today"] == 1 and u["claude"]["cost_month"] == 0.02
    # Counts survive a restart (kept in the history database)
    assert insights.Usage(svc.db, lambda: "America/Chicago").calls_today("gemini") == 2
    # Claude monthly budget
    svc.s.ai_claude_monthly_usd = 0.02
    assert "budget" in ins.limit_reason("claude") and ins.allowed() == []
    assert ins.state("home")["limited"] and not ins.due("home")
    svc.s.ai_claude_monthly_usd = 0
    svc.s.ai_gemini_daily_max = 0

    # Google says the daily quota is used up: Gemini pauses until midnight Pacific, Claude takes over
    body = {"error": {"code": 429, "details": [
        {"@type": "type.googleapis.com/google.rpc.QuotaFailure",
         "violations": [{"quotaMetric": "generativelanguage.googleapis.com/generate_content_free_tier_requests",
                         "quotaId": "GenerateRequestsPerDayPerProjectPerModel-FreeTier"}]},
        {"@type": "type.googleapis.com/google.rpc.RetryInfo", "retryDelay": "41s"}]}}
    now = time.time()
    until, daily = insights._gemini_quota_until(body, now)
    assert daily and 0 < until - now <= 86400 + 10

    async def gemini_quota(client, key, model, f, system=None):
        raise insights.QuotaError("Gemini's daily quota is used up", until)

    monkeypatch.setattr(insights, "ask_gemini", gemini_quota)
    calls.clear()
    ins.invalidate()
    asyncio.run(ins.refresh("home"))
    assert calls == ["claude"] and ins.usage.blocked("gemini")
    assert ins.allowed() == ["claude"]
    # Added stations can be switched off
    svc.s.ai_peers = False
    assert not ins.due("123456")
    assert insights.claude_cost("claude-haiku-5-5", 1_000_000, 0) == 0.10
    assert insights.claude_cost("claude-unknown-9", 0, 1_000_000) == 40.0  # unknown: priced high, to be safe


def test_ai_limits_review_fixes(tmp_path, monkeypatch):
    from types import SimpleNamespace
    from app import insights
    from app.settings_store import SettingsStore
    svc = _insight_service(str(tmp_path))
    ins = svc.insights
    svc.s.anthropic_api_key, svc.s.gemini_api_key = "a" * 30, ""
    svc.s.ai_provider = "claude"

    async def broken(key, model, f, system=None):
        raise insights.InsightError("Claude rejected the API key")

    monkeypatch.setattr(insights, "ask_claude", broken)
    asyncio.run(ins.refresh("home"))
    assert ins.usage.calls_today("claude") == 0  # a failed call doesn't use up the daily cap

    # A pause is lifted by a new key; limit settings don't buy a new insight
    ins.usage.block("claude", time.time() + 3600, "Claude credit balance is too low")
    ins.cache["home"] = {"text": "x", "ts": time.time(), "tried": time.time(), "sig": ()}
    ins.settings_changed({"ai_claude_daily_max", "ai_limit_preset"})
    assert ins.usage.blocked("claude") and ins.cache["home"]["tried"] > 0
    ins.settings_changed({"anthropic_api_key"})
    assert not ins.usage.blocked("claude") and ins.cache["home"]["tried"] == 0

    # Billing problems are recognised from the error body, not just any 429
    exc = SimpleNamespace(body={"error": {"type": "invalid_request_error",
                                          "message": "Your credit balance is too low to access the Anthropic API."}})
    assert insights._claude_billing_problem(exc)
    assert not insights._claude_billing_problem(SimpleNamespace(body={"error": {"type": "rate_limit_error",
                                                                                "message": "Number of request tokens has exceeded your per-minute rate limit"}}))

    # Saving just a preset fills in its limits on the server too
    st = Settings()
    store = SettingsStore(st, str(tmp_path / "p.db"))
    store.update({"ai_limit_preset": "gemini-free"})
    assert st.ai_gemini_daily_max == 18 and st.ai_refresh_minutes == 90 and st.ai_peers is False


def test_ai_only_while_someone_is_looking(tmp_path, monkeypatch):
    from app import insights, main
    svc = _insight_service(str(tmp_path))
    svc.s.gemini_api_key, svc.s.ai_provider = "g" * 30, "gemini"
    calls = []

    async def gemini(client, key, model, f, system=None):
        calls.append(1)
        return "Falling pressure."

    monkeypatch.setattr(insights, "ask_gemini", gemini)
    monkeypatch.setattr(insights.Insights, "check_models", lambda self, force=False: asyncio.sleep(0))
    # The background minute check makes nothing while "Only while someone is looking" is on
    assert svc.s.ai_viewers_only
    asyncio.run(svc.insights.tick())
    assert calls == []
    svc.s.ai_viewers_only = False
    asyncio.run(svc.insights.tick())
    assert calls == [1]
    # /api/insight only starts one when a page says someone is viewing (view=1)
    svc.s.ai_viewers_only = True
    svc.insights.invalidate()
    monkeypatch.setattr(main, "svc", svc)
    kicked = []
    monkeypatch.setattr(svc.insights, "kick", lambda key: kicked.append(key))
    from fastapi.routing import APIRoute
    route = next(r for r in main.app.routes if isinstance(r, APIRoute) and r.path == "/api/insight")
    from types import SimpleNamespace
    owner = SimpleNamespace(state=SimpleNamespace(admin=True))
    visitor = SimpleNamespace(state=SimpleNamespace(admin=False))
    asyncio.run(route.endpoint(owner, station="home", view=False))
    assert kicked == []
    asyncio.run(route.endpoint(owner, station="home", view=True))
    assert kicked == ["home"]
    # A visitor's page view never starts an AI call
    asyncio.run(route.endpoint(visitor, station="home", view=True))
    assert kicked == ["home"]


def test_ai_outlook_and_tile_notes(tmp_path, monkeypatch):
    from app import insights
    # The prompt asks for JSON blocks only when they're switched on
    assert "JSON object" not in insights.system_prompt("100-200", "3", False, False)
    p = insights.system_prompt("100-200", "3", True, True)
    assert '"next_3_days"' in p and '"sun_uv"' in p and "fun, true fact" in p
    # Answers: JSON with blocks, JSON in a code fence, and plain text all work
    a = insights.parse_answer('```json\n{"insight": "A **front** nears.", "today": "Clouds.", '
                              '"next_3_days": "Rain Mon.", "notes": {"wind": "Calm.", "made_up": "x", "moon": 5}}\n```')
    assert a == {"text": "A front nears.", "today": "Clouds.", "next_3_days": "Rain Mon.", "notes": {"wind": "Calm."}}
    assert insights.parse_answer("Just a sentence.") == {"text": "Just a sentence."}
    m = insights.moon_info(1796544000)  # 2026-12-06 (a waning crescent, new moon on the 9th)
    assert m["phase"] == "waning crescent" and 5 <= m["illuminated_pct"] <= 20 and m["days_to_new"] < 4

    svc = _insight_service(str(tmp_path))
    svc.s.gemini_api_key, svc.s.ai_provider = "g" * 30, "gemini"
    facts = insights.build_facts(**svc.insights._inputs("home"), units=svc.s.units())
    assert "phase" in facts["sun_and_moon"]

    async def gemini(client, key, model, f, system=None):
        assert '"notes"' in system
        return '{"insight": "Falling pressure.", "today": "Breezy.", "notes": {"pressure": "Falling fast."}}'

    monkeypatch.setattr(insights, "ask_gemini", gemini)
    st = insights.public(asyncio.run(svc.insights.refresh("home")))
    assert st["text"] == "Falling pressure." and st["today"] == "Breezy." and st["notes"] == {"pressure": "Falling fast."}


def test_parse_answer_edge_cases():
    import pytest
    from app import insights
    # Cut-off JSON: salvage the main text; nothing usable: raise so the backup takes over
    assert insights.parse_answer('{"insight": "Front coming \\"soon\\".", "today": "Cl', True) == {"text": 'Front coming "soon".'}
    with pytest.raises(insights.InsightError):
        insights.parse_answer('{"today": "Cl', True)
    # Trailing prose with a brace after the object doesn't break it
    assert insights.parse_answer('{"insight": "A."} trailing } text', True)["text"] == "A."
    # Empty insight but good blocks: keep the blocks
    a = insights.parse_answer('{"insight": "", "today": "Sunny.", "notes": {"wind": 3, "rain": "**"}}', True)
    assert a["text"] == "Sunny." and a["today"] == "Sunny." and a["notes"] == {}
    assert insights.parse_answer('{"insight": {"a": 1}, "today": "x"}', True)["text"] == "x"


def test_model_rolldown_and_sentence_counts(tmp_path, monkeypatch):
    import time as _t
    from app import insights
    # Roll-down order: never a pricier model, no previews or aliases, best first
    offered = ["gemini-flash-latest", "gemini-4-argon", "gemini-3.8-flash", "gemini-3.6-flash", "gemini-3.5-flash-lite",
               "gemini-3.1-pro-preview", "gemini-3.1-flash-lite"]
    assert insights.rolldown_chain("gemini", "gemini-4-argon", offered) == [
        "gemini-4-argon", "gemini-3.8-flash", "gemini-3.6-flash", "gemini-3.5-flash-lite", "gemini-3.1-flash-lite"]
    assert insights.rolldown_chain("gemini", "gemini-flash-latest", offered)[:2] == ["gemini-flash-latest", "gemini-3.8-flash"]
    assert insights.rolldown_chain("gemini", "gemini-3.6-flash", offered) == ["gemini-3.6-flash", "gemini-3.5-flash-lite", "gemini-3.1-flash-lite"]
    claude = [m[0] for m in insights.CLAUDE_MODELS]
    assert insights.rolldown_chain("claude", "claude-opus-5-5", claude) == ["claude-opus-5-5", "claude-sonnet-5-5", "claude-haiku-5-5"]
    assert insights.rolldown_chain("claude", "claude-haiku-5-5", claude) == ["claude-haiku-5-5"]

    # Sentence counts reach the prompt
    p = insights.system_prompt("100-200", 6, True, True, 1, 4, 3)
    assert "up to 6 sentences" in p and "exactly 1 sentence" in p and "up to 4 sentences" in p and "up to 3 sentences" in p

    svc = _insight_service(str(tmp_path))
    svc.s.gemini_api_key, svc.s.ai_provider, svc.s.ai_gemini_model = "g" * 30, "gemini", "gemini-4-argon"
    svc.s.ai_sentences = 5
    calls = []

    async def gemini(client, key, model, f, system=None):
        calls.append(model)
        assert "up to 5 sentences" in system
        if model == "gemini-4-argon":
            raise insights.QuotaError("Gemini's daily quota for gemini-4-argon is used up", _t.time() + 3600, per_model=True)
        return '{"insight": "From the backup model."}'

    monkeypatch.setattr(insights, "ask_gemini", gemini)
    st = asyncio.run(svc.insights.refresh("home"))
    assert calls == ["gemini-4-argon", "gemini-4-carbon"] and st["model"] == "gemini-4-carbon"
    assert st["text"] == "From the backup model."
    # Next time the paused model is skipped without a call
    calls.clear()
    svc.insights.invalidate()
    asyncio.run(svc.insights.refresh("home"))
    assert calls == ["gemini-4-carbon"]
    assert svc.insights.usage.summary()["gemini"]["paused_models"][0]["model"] == "gemini-4-argon"
    # Roll-down off: only the picked model, so Gemini counts as limited while it's paused
    svc.s.ai_model_rolldown = False
    assert svc.insights.limit_reason("gemini") and svc.insights.allowed() == []
    svc.s.ai_model_rolldown = True
    assert svc.insights.allowed() == ["gemini"]
    # A new key has its own quotas
    svc.insights.settings_changed({"gemini_api_key"})
    assert svc.insights.usage.model_blocked("gemini", "gemini-4-argon") is None


def test_sentence_setting_migrates_from_old_choice(tmp_path):
    import json as _json
    from app.config import Settings
    from app.settings_store import SettingsStore
    (tmp_path / "settings.json").write_text(_json.dumps({"ai_sentences": "2"}))
    s = Settings()
    SettingsStore(s, str(tmp_path / "settings.json"))
    assert s.ai_sentences == 2


def test_rolldown_review_cases():
    from app import insights
    rc = insights.rolldown_chain
    offered = ["gemini-3.8-flash", "gemini-3.8-flash-001", "gemini-3.8-flash-002", "gemini-3.8-flash-8b",
               "gemini-3.8-flash-lite", "gemini-3.6-pro", "gemini-3.6-flash"]
    # never an older but pricier Pro, no snapshots of the same model
    assert rc("gemini", "gemini-3.8-flash", offered) == ["gemini-3.8-flash", "gemini-3.8-flash-lite", "gemini-3.6-flash"]
    assert rc("gemini", "gemini-3.8-flash-lite", offered) == ["gemini-3.8-flash-lite"]
    assert "gemini-3.6-pro" not in rc("gemini", "gemini-flash-latest", offered)
    assert rc("gemini", "gemini-4-argon", ["gemini-4-argon"] + offered)[1:3] == ["gemini-3.8-flash", "gemini-3.8-flash-lite"]


def test_rolldown_skips_model_the_key_cant_use(tmp_path, monkeypatch):
    from app import insights
    svc = _insight_service(str(tmp_path))
    svc.s.gemini_api_key, svc.s.ai_provider, svc.s.ai_gemini_model = "g" * 30, "gemini", "gemini-4-argon"
    calls = []

    async def gemini(client, key, model, f, system=None):
        calls.append(model)
        if model == "gemini-4-argon":
            raise insights._model_error("Gemini doesn't offer the model 'gemini-4-argon' anymore")
        return '{"insight": "Fine."}'

    monkeypatch.setattr(insights, "ask_gemini", gemini)
    st = asyncio.run(svc.insights.refresh("home"))
    assert calls == ["gemini-4-argon", "gemini-4-carbon"] and st["text"] == "Fine."


def test_gemini4_price_order_and_low_thinking():
    import httpx
    from app import insights
    g4 = ["gemini-4-argon", "gemini-4-carbon", "gemini-4-hydrogen", "gemini-4-neon", "gemini-3.8-flash", "gemini-3.5-flash-lite"]
    # Hydrogen never rolls up to the pricier Neon; Argon goes down by price
    assert insights.rolldown_chain("gemini", "gemini-4-hydrogen", g4) == ["gemini-4-hydrogen", "gemini-3.8-flash", "gemini-3.5-flash-lite"]
    assert insights.rolldown_chain("gemini", "gemini-4-argon", g4) == [
        "gemini-4-argon", "gemini-4-carbon", "gemini-4-neon", "gemini-4-hydrogen", "gemini-3.8-flash"]
    # Low thinking is asked for; a model that refuses it is asked again without
    seen = []

    def handler(req):
        body = json.loads(req.content)
        seen.append(body["generationConfig"].get("thinkingConfig"))
        if body["generationConfig"].get("thinkingConfig"):
            return httpx.Response(400, json={"error": {"message": "Thinking level is not supported for this model."}})
        return httpx.Response(200, json={"candidates": [{"content": {"parts": [{"text": "Ok."}]}}]})

    async def run():
        async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as c:
            return await insights.ask_gemini(c, "k" * 30, "gemini-9-test", {"a": 1})

    assert asyncio.run(run()) == "Ok." and seen == [{"thinkingLevel": "low"}, None]
    assert not insights._gemini_low_thinking("gemini-2.5-flash")


def test_hydrogen_variants_and_missing_default():
    from app import insights
    offered = ["gemini-flash-latest", "gemini-4-argon", "gemini-4-hydrogen-001", "gemini-3.8-flash", "gemini-3.6-flash",
               "gemini-3.5-flash-lite"]
    # a Hydrogen snapshot never rolls up to Argon
    assert "gemini-4-argon" not in insights.rolldown_chain("gemini", "gemini-4-hydrogen-001", offered)
    # a key without Hydrogen: the default is swapped for the newest Flash, and roll-down keeps the Flashes
    assert insights.replacement("gemini-4-hydrogen", ["gemini-flash-latest", "gemini-4-argon", "gemini-3.8-flash"]) == "gemini-flash-latest"
    assert insights.rolldown_chain("gemini", "gemini-4-hydrogen", offered[:2] + offered[3:]) == [
        "gemini-4-hydrogen", "gemini-3.8-flash", "gemini-3.6-flash", "gemini-3.5-flash-lite"]
    assert insights.replacement("claude-opus-4-8", ["claude-opus-5-5"]) == "claude-opus-5-5"


def test_history_chart_notes(tmp_path, monkeypatch):
    from app import insights
    p = insights.system_prompt("100-200", 3, False, False, history=True, history_n=4)
    assert '"history"' in p and '"temp_dew"' in p and "last_7_days" in p and "up to 4 sentences" in p
    assert '"history"' not in insights.system_prompt("100-200", 3, True, True)
    a = insights.parse_answer('{"insight": "A.", "history": {"pressure": "Falling 3 days.", "made_up": "x", "wind": 2}}', True)
    assert a["history"] == {"pressure": "Falling 3 days."}

    svc = _insight_service(str(tmp_path))
    svc.s.gemini_api_key, svc.s.ai_provider = "g" * 30, "gemini"
    seen = {}

    async def gemini(client, key, model, f, system=None):
        seen["facts"], seen["system"] = f, system
        return '{"insight": "Steady.", "history": {"temp_dew": "Dew points up 10 degrees this week."}}'

    monkeypatch.setattr(insights, "ask_gemini", gemini)
    st = insights.public(asyncio.run(svc.insights.refresh("home")))
    assert st["history"] == {"temp_dew": "Dew points up 10 degrees this week."}
    assert "last_7_days" in seen["facts"] and '"history"' in seen["system"]
    svc.s.ai_history_notes = False
    assert "history" not in svc.insights.state("home")
