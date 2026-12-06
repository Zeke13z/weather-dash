"""Software updates, app side. The container's launcher.py downloads new code from
GitHub on every start; this module reports which version is running, checks GitHub
for a newer one, marks a freshly started version "good", and restarts the
container on request (Docker's restart policy brings it back, and the launcher
then installs the update)."""
from __future__ import annotations

import asyncio
import json
import logging
import os
import shutil
import signal
from pathlib import Path
from typing import Optional

import httpx

log = logging.getLogger("updates")
RUN_DIR = Path(__file__).resolve().parent.parent
REPO = os.environ.get("UPDATE_REPO", "Zeke13z/weather-dash")
BRANCH = os.environ.get("UPDATE_BRANCH", "main")
GOOD_AFTER_S = 60


def _state_path() -> Optional[Path]:
    p = os.environ.get("WEATHER_DASH_STATE")
    return Path(p) if p else None


def _read(path: Optional[Path]) -> dict:
    try:
        return json.loads(path.read_text()) if path else {}
    except (OSError, ValueError):
        return {}


def _write(path: Path, data: dict) -> None:
    tmp = path.with_suffix(".tmp")
    tmp.write_text(json.dumps(data, indent=2))
    os.replace(tmp, path)


def running() -> dict:
    """The version this process is running."""
    v = _read(RUN_DIR / ".version.json")
    managed = _state_path() is not None
    return {"sha": v.get("sha"), "message": v.get("message"), "date": v.get("date"),
            "source": "github" if v.get("sha") else "built-in",
            "managed": managed, "in_docker": Path("/.dockerenv").exists(),
            "repo": REPO, "branch": BRANCH}


async def mark_good_later() -> None:
    """After a minute of running, record this version as the one to fall back to."""
    await asyncio.sleep(GOOD_AFTER_S)
    path = _state_path()
    sha = running()["sha"]
    if not path or not sha:
        return
    state = _read(path)
    if state.get("pending") == sha or state.get("good") != sha:
        if state.get("good") and state.get("good") != sha:
            state["previous"] = state["good"]
        state["good"], state["pending"] = sha, None
        _write(path, state)
        log.info("Version %s is running well; keeping it", sha[:7])
    # Keep the running version and the one before it; delete older downloads.
    keep = {state.get("good"), state.get("previous"), state.get("pending")}
    for d in path.parent.iterdir():
        if d.is_dir() and len(d.name) == 40 and d.name not in keep:
            shutil.rmtree(d, ignore_errors=True)


async def check(client: httpx.AsyncClient) -> dict:
    """Compare the running version with the newest commit on GitHub."""
    me = running()
    headers = {"Accept": "application/vnd.github+json", "User-Agent": "weather-dash"}
    r = await client.get(f"https://api.github.com/repos/{REPO}/commits/{BRANCH}", headers=headers, timeout=20)
    r.raise_for_status()
    c = r.json()
    latest = {"sha": c["sha"], "message": c["commit"]["message"].splitlines()[0][:200],
              "date": c["commit"]["committer"]["date"]}
    out = {"running": me, "latest": latest, "update_available": me["sha"] != latest["sha"], "changes": []}
    if me["sha"] and out["update_available"]:
        try:
            r = await client.get(f"https://api.github.com/repos/{REPO}/compare/{me['sha']}...{latest['sha']}",
                                 headers=headers, timeout=20)
            if r.status_code == 200:
                cmp = r.json()
                if cmp.get("status") == "behind":  # running something newer than main (e.g. a test branch)
                    out["update_available"] = False
                out["changes"] = [x["commit"]["message"].splitlines()[0][:200] for x in cmp.get("commits", [])][-15:]
        except (httpx.HTTPError, ValueError, KeyError):
            pass
    return out


def clean_exit() -> None:
    """A planned shutdown isn't a crash: don't let the launcher blame the new version."""
    path = _state_path()
    sha = running()["sha"]
    if not path or not sha:
        return
    state = _read(path)
    if state.get("pending") == sha:
        state["pending"] = None
        state["good"] = state.get("good") or sha
        if state["good"] != sha:
            state["previous"], state["good"] = state["good"], sha
        _write(path, state)


def allow_retry(sha: str) -> None:
    """The user asked for this version explicitly: let the launcher try it even if it failed before."""
    path = _state_path()
    if path:
        state = _read(path)
        state["force"] = sha
        _write(path, state)


def restart_soon(delay: float = 1.0) -> None:
    """Exit cleanly; Docker's restart policy starts the container again and the launcher updates."""
    loop = asyncio.get_running_loop()
    loop.call_later(delay, os.kill, os.getpid(), signal.SIGTERM)
