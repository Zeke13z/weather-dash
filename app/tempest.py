"""Tempest (WeatherFlow) data sources.

* REST  https://swd.weatherflow.com/swd/rest   (~100 requests/min per user)
* WebSocket wss://ws.weatherflow.com/swd/data  (10 connections per user; we use 1)
* UDP broadcast on port 50222 from the hub on the LAN (no limits, no internet)

All REST calls go through one shared token bucket so the whole app stays under
the documented limit even during a long history backfill.
"""
from __future__ import annotations

import asyncio
import json
import logging
import random
import time
from typing import Any, Awaitable, Callable, Optional

import httpx
import websockets

log = logging.getLogger("tempest")

REST = "https://swd.weatherflow.com/swd/rest"
WS_URL = "wss://ws.weatherflow.com/swd/data"


class RateLimiter:
    """Token bucket: `per_minute` tokens refilled continuously."""

    def __init__(self, per_minute: int):
        self.capacity = max(1, per_minute)
        # Start with a small burst, not a full bucket, so the first minute can't
        # exceed the per-minute cap (full bucket + refill would allow ~2x).
        self.tokens = float(min(5, self.capacity))
        self.rate = self.capacity / 60.0
        self.updated = time.monotonic()
        self.lock = asyncio.Lock()
        self.used: list[float] = []  # timestamps of recent calls, for the status page

    async def acquire(self) -> None:
        async with self.lock:
            while True:
                now = time.monotonic()
                self.tokens = min(self.capacity, self.tokens + (now - self.updated) * self.rate)
                self.updated = now
                if self.tokens >= 1:
                    self.tokens -= 1
                    self.used.append(time.time())
                    cutoff = time.time() - 60
                    self.used = [t for t in self.used if t > cutoff]
                    return
                await asyncio.sleep((1 - self.tokens) / self.rate)

    def set_rate(self, per_minute: int) -> None:
        self.capacity = max(1, per_minute)
        self.rate = self.capacity / 60.0
        self.tokens = min(self.tokens, self.capacity)

    def drain(self) -> None:
        """Called on a 429: spend the bucket so we back off as a whole."""
        self.tokens = 0.0
        self.updated = time.monotonic()

    def last_minute(self) -> int:
        cutoff = time.time() - 60
        return sum(1 for t in self.used if t > cutoff)


class TempestRest:
    def __init__(self, token: str, limiter: RateLimiter, client: httpx.AsyncClient):
        self.token = token
        self.limiter = limiter
        self.client = client

    async def get(self, path: str, **params: Any) -> dict:
        params["token"] = self.token
        backoff = 5.0
        for attempt in range(4):
            await self.limiter.acquire()
            try:
                r = await self.client.get(f"{REST}{path}", params=params, timeout=30)
            except httpx.HTTPError as exc:
                log.warning("Tempest REST %s failed: %s", path, type(exc).__name__)
            else:
                if r.status_code == 429 or (r.status_code == 401 and "rate" in r.text.lower()):
                    self.limiter.drain()
                    log.warning("Tempest rate limited on %s; backing off %.0fs", path, backoff)
                elif r.status_code >= 500:
                    log.warning("Tempest %s returned %s", path, r.status_code)
                elif r.status_code >= 400:
                    # Don't use raise_for_status(): its message includes the URL, which holds the token.
                    hint = " (check TEMPEST_TOKEN)" if r.status_code in (401, 403) else ""
                    raise RuntimeError(f"Tempest REST {path} returned HTTP {r.status_code}{hint}")
                else:
                    return r.json()
            await asyncio.sleep(backoff + random.random() * 2)
            backoff *= 2
        raise RuntimeError(f"Tempest REST {path} failed after retries")

    async def stations(self) -> dict:
        return await self.get("/stations")

    async def station_meta(self, station_id: int) -> dict:
        """Works for any public station, not only your own."""
        return await self.get(f"/stations/{station_id}")

    async def device_obs(self, device_id: int, **params: Any) -> dict:
        return await self.get(f"/observations/device/{device_id}", **params)

    async def station_obs(self, station_id: int) -> dict:
        return await self.get(f"/observations/station/{station_id}")

    async def better_forecast(self, station_id: int) -> dict:
        return await self.get(
            "/better_forecast", station_id=station_id,
            units_temp="f", units_wind="kts", units_pressure="inhg",
            units_precip="in", units_distance="mi")


Handler = Callable[[dict], Awaitable[None]]


async def websocket_loop(token: str, device_id: "int | list[int]", handler: Handler,
                         on_status: Callable[[str], None], rapid: bool = True,
                         label: str = "Tempest WebSocket") -> None:
    """Keep one WebSocket open forever, reconnecting with backoff.
    device_id can be a list to listen to several devices on one connection."""
    devices = device_id if isinstance(device_id, list) else [device_id]
    kinds = ("listen_start", "listen_rapid_start") if rapid else ("listen_start",)
    backoff = 1.0
    while True:
        started = time.monotonic()
        try:
            async with websockets.connect(f"{WS_URL}?token={token}", ping_interval=30,
                                          open_timeout=20, max_size=2 ** 20) as ws:
                on_status("connected")
                for dev in devices:
                    for msg_type in kinds:
                        await ws.send(json.dumps({"type": msg_type, "device_id": dev,
                                                  "id": f"weather-dash-{msg_type}-{dev}"}))
                async for raw in ws:
                    try:
                        msg = json.loads(raw)
                    except json.JSONDecodeError:
                        continue
                    msg["_source"] = "websocket"
                    await handler(msg)
        except asyncio.CancelledError:
            raise
        except Exception as exc:  # noqa: BLE001 - keep the loop alive
            log.warning("%s dropped: %s", label, exc)
        on_status("reconnecting")
        if time.monotonic() - started > 120:
            backoff = 1.0
        await asyncio.sleep(backoff + random.random())
        backoff = min(backoff * 2, 60)


class _UdpProtocol(asyncio.DatagramProtocol):
    def __init__(self, handler: Handler, loop: asyncio.AbstractEventLoop):
        self.handler = handler
        self.loop = loop

    def datagram_received(self, data: bytes, addr) -> None:  # noqa: ANN001
        try:
            msg = json.loads(data.decode("utf-8"))
        except (UnicodeDecodeError, json.JSONDecodeError):
            return
        msg["_source"] = "udp"
        self.loop.create_task(self.handler(msg))


async def udp_listener(port: int, handler: Handler) -> Optional[asyncio.DatagramTransport]:
    loop = asyncio.get_running_loop()
    try:
        transport, _ = await loop.create_datagram_endpoint(
            lambda: _UdpProtocol(handler, loop), local_addr=("0.0.0.0", port),
            allow_broadcast=True, reuse_port=True)
        log.info("Listening for Tempest hub UDP broadcasts on :%s", port)
        return transport
    except OSError as exc:
        log.warning("UDP listener unavailable on :%s (%s)", port, exc)
        return None
