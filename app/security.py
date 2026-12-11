"""Who is asking, and what they may do.

Two kinds of people use the dashboard:
- the owner (admin): may open Settings, change anything, install updates and ask the AI
  for a new insight;
- visitors: anyone else with the link. They get the read-only dashboard.

The owner counts as signed in when either
- the request comes straight from the home network (a private IP address, no proxy or
  tunnel in between, and a local-looking address in the browser) and "Trust my home
  network" is on, or
- the browser holds a valid sign-in cookie (made after typing the admin password).

Everything here is enforced on the server; the pages only hide what a visitor can't use.
"""
from __future__ import annotations

import base64
import hashlib
import hmac
import ipaddress
import json
import logging
import os
import re
import secrets
import time
from collections import deque
from pathlib import Path
from typing import Optional

log = logging.getLogger("security")

COOKIE = "wd_admin"
PBKDF2_ITER = 310_000
MIN_PASSWORD = 8
MAX_PASSWORD = 200

# Headers a reverse proxy or tunnel (Cloudflare Tunnel, nginx, Caddy, Tailscale Funnel...) adds.
# If any is present the request did NOT come straight from the home network, whatever the
# connecting address says. A visitor can add these to look *less* trusted, never more.
PROXY_HEADERS = ("x-forwarded-for", "x-real-ip", "forwarded", "cf-connecting-ip", "cf-ray",
                 "true-client-ip", "x-forwarded-host", "x-forwarded-proto", "cdn-loop", "via",
                 "tailscale-user-login")
LOCAL_SUFFIXES = (".local", ".lan", ".home", ".home.arpa", ".internal", ".localdomain")


def _ip(value: Optional[str]):
    try:
        ip = ipaddress.ip_address((value or "").strip().strip("[]"))
    except ValueError:
        return None
    mapped = getattr(ip, "ipv4_mapped", None)
    return mapped or ip


def is_private(ip) -> bool:
    return bool(ip) and (ip.is_private or ip.is_loopback or ip.is_link_local)


def peer_ip(request):
    return _ip(request.client.host if request.client else None)


# Addresses that have ever sent proxy headers: a proxy or tunnel lives there, so a request
# from them never counts as "home", even one that arrives without the headers.
_proxy_peers: set[str] = set()


def proxied(request) -> bool:
    h = request.headers
    ip = peer_ip(request)
    if any(name in h for name in PROXY_HEADERS):
        if ip is not None and len(_proxy_peers) < 1000:
            _proxy_peers.add(str(ip))
        return True
    return ip is not None and str(ip) in _proxy_peers


def local_host(host: str) -> bool:
    """Does the address in the browser look like a home-network one? (Stops a public website
    from pointing its own name at your server, "DNS rebinding", to get owner rights.)"""
    host = (host or "").strip().lower()
    if not host:
        return False
    if host.startswith("["):  # [IPv6]:port
        host = host[1:].split("]", 1)[0]
    elif host.count(":") == 1:
        host = host.split(":", 1)[0]
    if _ip(host):
        return is_private(_ip(host))
    host = host.rstrip(".")
    return host == "localhost" or "." not in host or host.endswith(LOCAL_SUFFIXES)


def from_home(request) -> bool:
    """Straight from the home network: private address, no proxy headers, local host name."""
    return is_private(peer_ip(request)) and not proxied(request) and local_host(request.headers.get("host", ""))


def _key(ip) -> str:
    """IPv6 users get a whole /64 each, so they can't dodge limits by changing addresses."""
    if ip is None:
        return "unknown"
    if ip.version == 6:
        return str(ipaddress.ip_network(f"{ip}/64", strict=False))
    return str(ip)


def client_key(request) -> str:
    """Who to count a request against for rate limits. Behind a proxy or tunnel on the home
    network, the visitor's address is the LAST X-Forwarded-For entry: the one our own proxy
    added. (Other headers such as CF-Connecting-IP can be typed by the visitor when the proxy
    isn't Cloudflare, so they're only a fallback.)"""
    ip = peer_ip(request)
    h = request.headers
    if is_private(ip) and any(name in h for name in PROXY_HEADERS):
        fwd = [x for x in (h.get("x-forwarded-for") or "").split(",") if x.strip()]
        if fwd:
            return _key(_ip(fwd[-1]))
        if _ip(h.get("cf-connecting-ip")):
            return _key(_ip(h.get("cf-connecting-ip")))
    return _key(ip)


def is_https(request) -> bool:
    if request.url.scheme == "https":
        return True
    return is_private(peer_ip(request)) and (request.headers.get("x-forwarded-proto") or "").lower() == "https"


# ---- the admin password and sign-in cookies -------------------------------------------------

def _hash(password: str, salt: bytes, iterations: int = PBKDF2_ITER) -> bytes:
    return hashlib.pbkdf2_hmac("sha256", password.encode(), salt, iterations)


class Auth:
    """Admin password (stored only as a salted hash in auth.json) and signed sign-in cookies."""

    def __init__(self, settings, db_path: str):
        self.s = settings
        self.path = Path(db_path).with_name("auth.json")
        data = {}
        try:
            data = json.loads(self.path.read_text()) if self.path.is_file() else {}
        except (OSError, ValueError) as exc:
            log.warning("Ignoring unreadable %s: %s", self.path, type(exc).__name__)
        self.secret = bytes.fromhex(data["secret"]) if isinstance(data.get("secret"), str) \
            and re.fullmatch(r"[0-9a-f]{64}", data["secret"]) else secrets.token_bytes(32)
        pw = data.get("password")
        self.saved = pw if isinstance(pw, dict) and {"salt", "hash", "iter"} <= set(pw) else None
        if not data.get("secret"):
            self._save()

    def _save(self) -> None:
        try:
            self.path.parent.mkdir(parents=True, exist_ok=True)
            tmp = self.path.with_suffix(".tmp")
            fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
            with os.fdopen(fd, "w") as fh:
                json.dump({"secret": self.secret.hex(), "password": self.saved}, fh)
            os.chmod(tmp, 0o600)
            os.replace(tmp, self.path)
        except OSError as exc:
            log.warning("Couldn't save %s: %s", self.path, type(exc).__name__)

    # which password is in force: one saved from the Settings page, else SETTINGS_PASSWORD
    def source(self) -> Optional[str]:
        return "settings" if self.saved else "env" if self.s.settings_password else None

    def password_set(self) -> bool:
        return self.source() is not None

    def check(self, password: str) -> bool:
        if not isinstance(password, str) or not password or len(password) > MAX_PASSWORD:
            return False
        if self.saved:
            got = _hash(password, base64.b64decode(self.saved["salt"]), int(self.saved["iter"]))
            return hmac.compare_digest(got, base64.b64decode(self.saved["hash"]))
        if self.s.settings_password:
            return hmac.compare_digest(password.encode(), self.s.settings_password.encode())
        return False

    def set_password(self, password: Optional[str]) -> None:
        """New admin password, or None to remove the saved one (SETTINGS_PASSWORD, if any, applies again)."""
        if password is None:
            self.saved = None
        else:
            salt = secrets.token_bytes(16)
            self.saved = {"salt": base64.b64encode(salt).decode(), "iter": PBKDF2_ITER,
                          "hash": base64.b64encode(_hash(password, salt)).decode()}
        self._save()

    def _fingerprint(self) -> bytes:
        """Changes whenever the password changes, so old sign-ins stop working."""
        if self.saved:
            return self.saved["hash"].encode()
        if self.s.settings_password:
            return hashlib.sha256(b"env:" + self.s.settings_password.encode()).digest()
        return b"none"

    def _mac(self, expires: int) -> str:
        return hmac.new(self.secret, str(expires).encode() + b"|" + self._fingerprint(), hashlib.sha256).hexdigest()

    def make_cookie(self, now: Optional[float] = None) -> tuple[str, int]:
        max_age = int(self.s.admin_session_days) * 86400
        expires = int((now or time.time()) + max_age)
        return f"{expires}.{self._mac(expires)}", max_age

    def valid_cookie(self, value: Optional[str], now: Optional[float] = None) -> bool:
        if not value or not self.password_set():
            return False
        exp, _, mac = value.partition(".")
        if not re.fullmatch(r"[0-9]{1,12}", exp) or int(exp) < (now or time.time()):
            return False
        # Also honour a shorter "stay signed in" set after the cookie was made.
        if int(exp) > (now or time.time()) + int(self.s.admin_session_days) * 86400 + 60:
            return False
        return hmac.compare_digest(mac, self._mac(int(exp)))

    def is_admin(self, request) -> bool:
        if self.s.trust_home_network and from_home(request):
            return True
        return self.valid_cookie(request.cookies.get(COOKIE))

    def how(self, request) -> Optional[str]:
        if self.valid_cookie(request.cookies.get(COOKIE)):
            return "password"
        if self.s.trust_home_network and from_home(request):
            return "home"
        return None


def validate_password(password) -> str:
    if not isinstance(password, str):
        raise ValueError("The password must be text")
    if len(password) < MIN_PASSWORD:
        raise ValueError(f"Use at least {MIN_PASSWORD} characters")
    if len(password) > MAX_PASSWORD:
        raise ValueError(f"{MAX_PASSWORD} characters at most")
    return password


# ---- limits ---------------------------------------------------------------------------------

class LoginThrottle:
    """Slows password guessing: 5 wrong tries per address per 15 minutes blocks that address.
    Past 30 wrong tries in all, every try is slowed down (not blocked, so a stranger can't
    lock the owner out)."""

    def __init__(self, per_key: int = 5, total: int = 30, window: float = 900):
        self.per_key, self.total, self.window = per_key, total, window
        self.fails: dict[str, deque] = {}
        self.all: deque = deque()

    def _trim(self, q: deque, now: float) -> None:
        while q and now - q[0] > self.window:
            q.popleft()

    def blocked(self, key: str, now: Optional[float] = None) -> bool:
        now = now or time.time()
        q = self.fails.get(key)
        if q is not None:
            self._trim(q, now)
        return q is not None and len(q) >= self.per_key

    def busy(self, now: Optional[float] = None) -> bool:
        """Many wrong tries from many addresses: slow every try down."""
        self._trim(self.all, now or time.time())
        return len(self.all) >= self.total

    def failed(self, key: str, now: Optional[float] = None) -> None:
        now = now or time.time()
        if len(self.fails) > 5000:
            self.fails = {k: q for k, q in self.fails.items() if q and now - q[-1] < self.window}
        self.fails.setdefault(key, deque()).append(now)
        self.all.append(now)

    def succeeded(self, key: str) -> None:
        self.fails.pop(key, None)


class VisitorLimiter:
    """A simple per-address token bucket for visitors' API requests."""

    def __init__(self):
        self.buckets: dict[str, tuple[float, float]] = {}
        self.pruned = time.time()

    def allow(self, key: str, per_min: int, now: Optional[float] = None) -> bool:
        now = now or time.time()
        cap = float(per_min)
        tokens, last = self.buckets.get(key, (cap, now))
        tokens = min(cap, tokens + (now - last) * cap / 60.0)
        if tokens < 1:
            self.buckets[key] = (tokens, now)
            return False
        if now - self.pruned > 60:  # forget addresses idle long enough to have a full bucket again
            self.pruned = now
            self.buckets = {k: v for k, v in self.buckets.items() if now - v[1] < 60}
        self.buckets[key] = (tokens - 1, now)
        return True


class StreamSlots:
    """Caps visitors' live-update connections: a few per address and a total."""

    def __init__(self, per_key: int = 4, total: int = 100):
        self.per_key, self.total = per_key, total
        self.open: dict[str, int] = {}

    def take(self, key: str) -> bool:
        if sum(self.open.values()) >= self.total or self.open.get(key, 0) >= self.per_key:
            return False
        self.open[key] = self.open.get(key, 0) + 1
        return True

    def give_back(self, key: str) -> None:
        n = self.open.get(key, 0) - 1
        if n > 0:
            self.open[key] = n
        else:
            self.open.pop(key, None)


# ---- what a visitor sees -------------------------------------------------------------------

def scrub_station(st: Optional[dict]) -> Optional[dict]:
    """Your station and device numbers stay private."""
    if not isinstance(st, dict):
        return st
    return {k: v for k, v in st.items() if k not in ("station_id", "device_id")}


def scrub_status(status: dict) -> dict:
    out = {k: v for k, v in status.items() if k not in ("errors",)}
    out["station"] = scrub_station(status.get("station"))
    return out


def scrub_compare(data: dict, home_id) -> dict:
    if not isinstance(data, dict):
        return data
    out = {k: v for k, v in data.items() if k != "error"}
    rows = []
    for r in data.get("rows") or []:
        if isinstance(r, dict) and r.get("kind") == "home":
            r = {**r, "id": "home"}
        rows.append(r)
    if "rows" in data:
        out["rows"] = rows
    if home_id is not None and isinstance(data.get("best_ids"), list):
        out["best_ids"] = ["home" if x == home_id else x for x in data["best_ids"]]
    return out


# ---- Content Security Policy -----------------------------------------------------------------

_INLINE = re.compile(r"<script(?![^>]*\bsrc=)[^>]*>(.*?)</script>", re.S | re.I)


def inline_script_hashes(static_dir: Path) -> list[str]:
    """sha256 hashes of the small inline scripts in our HTML pages, so the browser runs those
    and nothing else that's inline (an injected <script> would be blocked)."""
    out = set()
    for page in static_dir.glob("*.html"):
        for body in _INLINE.findall(page.read_text(encoding="utf-8")):
            digest = base64.b64encode(hashlib.sha256(body.encode("utf-8")).digest()).decode()
            out.add(f"'sha256-{digest}'")
    return sorted(out)


def content_security_policy(static_dir: Path) -> str:
    scripts = " ".join(["'self'", *inline_script_hashes(static_dir)])
    return "; ".join([
        "default-src 'self'",
        f"script-src {scripts}",
        "style-src 'self' 'unsafe-inline'",
        "img-src 'self' data: blob: https:",
        "connect-src 'self' https://api.rainviewer.com",
        "font-src 'self' data:",
        "worker-src 'self' blob:",
        "object-src 'none'",
        "base-uri 'none'",
        "form-action 'self'",
        "frame-ancestors 'none'",
    ])
