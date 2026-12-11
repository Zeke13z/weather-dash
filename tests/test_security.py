"""Visitor mode, owner sign-in and the other internet-facing protections."""
import time

import pytest
from fastapi.testclient import TestClient

from app import main, security
from app.config import settings
from app.insights import for_visitor

HOME_IP = "192.168.1.20"
PUBLIC_IP = "8.8.4.4"  # (documentation ranges count as private in Python)


def _from(ip):
    """The app, as if every request came from this address."""
    async def app(scope, receive, send):
        if scope["type"] in ("http", "websocket"):
            scope = {**scope, "client": (ip, 50000)}
        await main.app(scope, receive, send)
    return app


@pytest.fixture
def fresh(tmp_path, monkeypatch):
    monkeypatch.setattr(main, "auth", security.Auth(settings, str(tmp_path / "w.db")))
    monkeypatch.setattr(main, "login_throttle", security.LoginThrottle())
    monkeypatch.setattr(main, "visitor_limit", security.VisitorLimiter())
    monkeypatch.setattr(settings, "settings_password", "")
    monkeypatch.setattr(settings, "trust_home_network", True)
    monkeypatch.setattr(settings, "visitor_requests_per_min", 2000)
    monkeypatch.setattr(security, "_proxy_peers", set())
    return main.auth


def home():
    return TestClient(_from(HOME_IP))


def visitor():
    return TestClient(_from(PUBLIC_IP))


OWNER_ONLY = [("get", "/api/settings"), ("get", "/api/update"), ("get", "/api/ai-usage"), ("get", "/api/ai-models"),
              ("get", "/api/geocode?q=Dallas"), ("get", "/api/tempest-station?q=123456"),
              ("put", "/api/settings"), ("post", "/api/update/check"), ("post", "/api/update/apply"),
              ("post", "/api/insight/refresh"), ("post", "/api/auth/password")]


@pytest.mark.parametrize("method,path", OWNER_ONLY)
def test_visitors_cant_reach_owner_endpoints(fresh, method, path):
    kw = {"json": {}} if method in ("put", "post") else {}
    r = getattr(visitor(), method)(path, **kw)
    assert r.status_code == 403, (path, r.status_code)


def test_home_network_is_the_owner_unless_proxied_or_renamed(fresh):
    assert home().get("/api/settings").status_code == 200
    assert home().get("/api/me").json()["how"] == "home"
    # DNS rebinding: a public site's name pointed at the server
    assert home().get("/api/settings", headers={"Host": "evil.example.com"}).status_code == 403
    assert home().get("/api/settings", headers={"Host": "tower.local:8765"}).status_code == 200
    assert home().get("/api/settings", headers={"Host": "192.168.1.5:8765"}).status_code == 200
    # Another website using a home browser is a visitor
    assert home().get("/api/settings", headers={"Sec-Fetch-Site": "cross-site"}).status_code == 403
    # A tunnel or reverse proxy on the LAN adds these headers: that's the internet, not home
    for h in ({"X-Forwarded-For": PUBLIC_IP}, {"CF-Connecting-IP": PUBLIC_IP}, {"Forwarded": "for=1.2.3.4"}):
        assert home().get("/api/settings", headers=h).status_code == 403
    # ...and once an address has acted as a proxy, it never counts as home again
    assert home().get("/api/settings").status_code == 403


def test_trust_off_needs_a_password(fresh, monkeypatch):
    monkeypatch.setattr(main.svc.settings_store, "_save", lambda: None)
    r = home().put("/api/settings", json={"trust_home_network": False})
    assert r.status_code == 400 and "password" in r.json()["detail"]
    settings.trust_home_network = False  # (monkeypatched, restored after)
    assert home().get("/api/settings").status_code == 403


def test_settings_page_is_hidden_from_visitors(fresh):
    assert "Owner sign-in" in visitor().get("/settings").text
    assert "Owner sign-in" not in home().get("/settings").text
    assert home().get("/signin", follow_redirects=False).status_code == 303


def test_sign_in_with_password(fresh):
    v = visitor()
    assert v.post("/api/auth/login", json={"password": "whatever1"}).status_code == 400  # none set yet
    h = home()
    assert h.post("/api/auth/password", json={"password": "short"}).status_code == 400
    assert h.post("/api/auth/password", json={"password": "correct horse"}).status_code == 200
    assert fresh.saved and "correct horse" not in str(fresh.saved)  # only a salted hash is kept
    assert v.post("/api/auth/login", json={"password": "wrong pass"}).status_code == 401
    r = v.post("/api/auth/login", json={"password": "correct horse"})
    assert r.status_code == 200 and r.json()["admin"]
    assert "httponly" in r.headers["set-cookie"].lower()
    assert v.get("/api/settings").status_code == 200
    assert v.get("/api/me").json()["how"] == "password"
    # Changing the password signs out every other browser
    old = v.cookies.get(security.COOKIE)
    assert h.post("/api/auth/password", json={"password": "a new password"}).status_code == 200
    v2 = visitor()
    v2.cookies.set(security.COOKIE, old)
    assert v2.get("/api/settings").status_code == 403
    # Signing out
    v.post("/api/auth/logout", json={})
    v.cookies.clear()
    assert v.get("/api/settings").status_code == 403


def test_password_guessing_is_slowed(fresh):
    fresh.set_password("correct horse")
    v = visitor()
    for _ in range(5):
        assert v.post("/api/auth/login", json={"password": "nope nope"}).status_code == 401
    assert v.post("/api/auth/login", json={"password": "correct horse"}).status_code == 429


def test_forged_or_expired_cookies_fail(fresh):
    fresh.set_password("correct horse")
    good, _ = fresh.make_cookie()
    assert fresh.valid_cookie(good)
    exp, mac = good.split(".")
    assert not fresh.valid_cookie(f"{int(exp) + 1}.{mac}")
    assert not fresh.valid_cookie(f"{exp}.{'0' * 64}")
    old, _ = fresh.make_cookie(now=time.time() - 400 * 86400)
    assert not fresh.valid_cookie(old)
    assert not fresh.valid_cookie("garbage")


def test_changes_must_be_same_site_json(fresh):
    h = home()
    assert h.put("/api/settings", content="{}", headers={"Content-Type": "text/plain"}).status_code == 415
    assert h.put("/api/settings", json={}, headers={"Origin": "https://evil.example.com"}).status_code == 403
    assert h.put("/api/settings", json={}, headers={"Sec-Fetch-Site": "cross-site"}).status_code == 403
    assert h.put("/api/settings", json={}, headers={"Origin": "http://testserver"}).status_code == 200


def test_visitors_dont_see_station_numbers_or_errors(fresh, monkeypatch):
    monkeypatch.setattr(main.svc.station, "station_id", 123456)
    monkeypatch.setattr(main.svc.station, "device_id", 654321)
    monkeypatch.setattr(main.svc, "errors", {"metar": "boom"})
    assert visitor().get("/api/records?station=123456").status_code == 404  # can't probe for it
    st = visitor().get("/api/status").json()
    assert "station_id" not in st["station"] and "device_id" not in st["station"] and "errors" not in st
    assert "123456" not in visitor().get("/api/status").text
    assert home().get("/api/status").json()["station"]["station_id"] == 123456
    rows = security.scrub_compare({"rows": [{"kind": "home", "id": 123456}], "best_ids": [123456], "error": "x"}, 123456)
    assert rows == {"rows": [{"kind": "home", "id": "home"}], "best_ids": ["home"]}


def test_visitor_insight_rules():
    now = time.time()
    ok = {"status": "ok", "text": "Fronts.", "ts": now - 3600, "error": "x", "limited": "y", "busy": True}
    shown = for_visitor(ok, 12, now)
    assert shown["text"] == "Fronts." and not {"error", "limited", "busy"} & set(shown)
    assert for_visitor({**ok, "ts": now - 13 * 3600}, 12, now) == {"status": "off"}
    assert for_visitor(ok, 0, now) == {"status": "off"}
    assert for_visitor({"status": "no-key"}, 12, now) == {"status": "off"}
    assert for_visitor({"status": "pending", "busy": True}, 12, now) == {"status": "off"}


def test_visitor_rate_limit(fresh):
    settings.visitor_requests_per_min = 30
    v = visitor()
    codes = [v.get("/api/me").status_code for _ in range(35)]
    assert codes[:30] == [200] * 30 and codes[-1] == 429
    assert all(home().get("/api/me").status_code == 200 for _ in range(35))  # never the owner


def test_safety_headers_and_no_api_docs(fresh):
    r = visitor().get("/")
    csp = r.headers["content-security-policy"]
    assert "sha256-" in csp and "frame-ancestors 'none'" in csp
    assert "'unsafe-inline'" not in csp.split("script-src")[1].split(";")[0]
    assert r.headers["x-content-type-options"] == "nosniff"
    for path in ("/docs", "/redoc", "/openapi.json"):
        assert visitor().get(path).status_code == 404


def test_helpers():
    assert security.local_host("192.168.1.5:8765") and security.local_host("localhost")
    assert security.local_host("tower") and security.local_host("[::1]:8765")
    assert not security.local_host("weather.example.com") and not security.local_host("8.8.8.8")
    t = security.LoginThrottle(per_key=2, total=3)
    t.failed("a"), t.failed("a")
    assert t.blocked("a") and not t.blocked("b") and not t.busy()
    t.failed("b")
    assert t.busy() and not t.blocked("c")  # many in total: slowed, never locked out
    s = security.StreamSlots(per_key=1, total=2)
    assert s.take("a") and not s.take("a") and s.take("b") and not s.take("c")
    s.give_back("a")
    assert s.take("c")


def test_rate_limit_key_uses_our_proxys_hop():
    from types import SimpleNamespace
    from starlette.datastructures import Headers

    def req(ip, **h):
        return SimpleNamespace(client=SimpleNamespace(host=ip),
                               headers=Headers({k.replace("_", "-"): v for k, v in h.items()}))
    # A visitor can't pick their own key by sending a made-up CF-Connecting-IP through nginx
    r = req("192.168.1.2", x_forwarded_for="1.1.1.1, 9.9.9.9", cf_connecting_ip="5.5.5.5")
    assert security.client_key(r) == "9.9.9.9"
    assert security.client_key(req("8.8.8.8", cf_connecting_ip="5.5.5.5")) == "8.8.8.8"
    assert security.client_key(req("2001:db8::1")) == security.client_key(req("2001:db8::ffff"))


def test_odd_cookies_dont_crash(fresh):
    fresh.set_password("correct horse")
    for bad in ("²³.abc", "9" * 5000 + ".x", ".", "1.2.3"):
        assert not fresh.valid_cookie(bad)


def test_owner_behind_a_host_rewriting_proxy_can_save(fresh):
    fresh.set_password("correct horse")
    v = visitor()
    h = {"Origin": "https://wx.example.com", "X-Forwarded-Host": "wx.example.com", "Host": "127.0.0.1:8765"}
    assert v.post("/api/auth/login", json={"password": "correct horse"}, headers=h).status_code == 200
    assert v.post("/api/auth/logout", json={}, headers={"Sec-Fetch-Site": "same-origin", "Origin": "https://x"}).status_code == 200
