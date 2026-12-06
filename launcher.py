"""Container entry point: fetch the latest code from GitHub, then start the app.

Runs every time the container starts (including a restart from the Unraid Docker
page or the "Install update" button on the Settings page). Steps:

1. If the last start of a new version never became healthy, mark that version bad
   and go back to the last good one.
2. If updates are on, ask GitHub for the newest commit on the branch. If it's new
   (and not marked bad), download it into <data>/code/<sha>/ and run that.
3. Start uvicorn from the chosen folder. Without any downloaded code (first start
   with no internet, or updates off and nothing downloaded) it runs the copy baked
   into the image at /app.

The app marks a version "good" after it has run for a minute (app/updates.py).
This file is baked into the image and is NOT replaced by updates; changing it
needs an image rebuild (./update.sh).
Standard library only, so it can't be broken by a dependency change.
"""
from __future__ import annotations

import hashlib
import json
import os
import shutil
import subprocess
import sys
import tarfile
import tempfile
import time
import urllib.request
from pathlib import Path

BAKED = Path(__file__).resolve().parent
DATA = Path(os.environ.get("DB_PATH", "/data/weather.db")).parent
CODE = DATA / "code"
STATE = CODE / "state.json"
REPO = os.environ.get("UPDATE_REPO", "Zeke13z/weather-dash")
BRANCH = os.environ.get("UPDATE_BRANCH", "main")


def log(msg: str) -> None:
    print(f"{time.strftime('%Y-%m-%d %H:%M:%S')} INFO launcher: {msg}", flush=True)


def read_json(path: Path, default):
    try:
        return json.loads(path.read_text())
    except (OSError, ValueError):
        return default


def write_json(path: Path, data) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(".tmp")
    tmp.write_text(json.dumps(data, indent=2))
    os.replace(tmp, path)


def updates_enabled() -> bool:
    # The Settings page saves "update_on_start" to settings.json; it wins over the env var.
    saved = read_json(DATA / "settings.json", {})
    if isinstance(saved.get("update_on_start"), bool):
        return saved["update_on_start"]
    return os.environ.get("AUTO_UPDATE", "true").strip().lower() not in ("0", "false", "no", "off")


def latest_commit() -> dict:
    req = urllib.request.Request(f"https://api.github.com/repos/{REPO}/commits/{BRANCH}",
                                 headers={"Accept": "application/vnd.github+json", "User-Agent": "weather-dash"})
    with urllib.request.urlopen(req, timeout=20) as r:
        c = json.load(r)
    return {"sha": c["sha"], "message": c["commit"]["message"].splitlines()[0][:200],
            "date": c["commit"]["committer"]["date"]}


def download(commit: dict) -> Path:
    sha = commit["sha"]
    dest = CODE / sha
    if (dest / "app" / "main.py").is_file():
        return dest
    url = f"https://codeload.github.com/{REPO}/tar.gz/{sha}"
    with tempfile.TemporaryDirectory(dir=CODE) as tmp:
        tgz = Path(tmp) / "src.tgz"
        req = urllib.request.Request(url, headers={"User-Agent": "weather-dash"})
        with urllib.request.urlopen(req, timeout=120) as r, open(tgz, "wb") as f:
            shutil.copyfileobj(r, f)
        with tarfile.open(tgz) as tf:
            tf.extractall(Path(tmp) / "x", filter="data")  # refuses absolute paths, links out, etc.
        top = next((Path(tmp) / "x").iterdir())
        if not (top / "app" / "main.py").is_file() or not (top / "static").is_dir():
            raise RuntimeError("download doesn't look like weather-dash")
        write_json(top / ".version.json", commit)
        shutil.rmtree(dest, ignore_errors=True)
        shutil.move(str(top), dest)
    return dest


def ensure_requirements(code: Path) -> None:
    """Install Python packages only if this version needs different ones than the image."""
    want = (code / "requirements.txt").read_bytes() if (code / "requirements.txt").is_file() else b""
    have = (BAKED / "requirements.txt").read_bytes() if (BAKED / "requirements.txt").is_file() else b""
    if hashlib.sha256(want).digest() == hashlib.sha256(have).digest():
        return
    log("This version needs different Python packages; installing them")
    subprocess.run([sys.executable, "-m", "pip", "install", "--no-cache-dir", "-q", "-r",
                    str(code / "requirements.txt")], check=True, timeout=600)


def choose() -> Path:
    CODE.mkdir(parents=True, exist_ok=True)
    state = read_json(STATE, {})
    bad = state.get("bad", [])
    if state.get("pending"):
        log(f"Version {state['pending'][:7]} didn't start cleanly last time; going back to the last good one")
        bad = (bad + [state["pending"]])[-20:]
        state["pending"] = None
    state["bad"] = bad
    run_sha = state.get("good")
    if updates_enabled():
        try:
            commit = latest_commit()
            sha = commit["sha"]
            if sha in bad and state.get("force") != sha:
                log(f"Newest version {sha[:7]} failed before; staying on the current one")
            elif sha != state.get("good"):
                log(f"Downloading update {sha[:7]}: {commit['message']}")
                code = download(commit)
                ensure_requirements(code)
                state["pending"] = sha
                run_sha = sha
            else:
                log(f"Up to date ({sha[:7]})")
        except Exception as exc:  # noqa: BLE001 - never block startup on an update problem
            log(f"Update check failed ({exc}); starting the version already here")
    else:
        log("Updates on start are off")
    state.pop("force", None)
    write_json(STATE, state)
    if run_sha and (CODE / run_sha / "app" / "main.py").is_file():
        try:
            ensure_requirements(CODE / run_sha)
            return CODE / run_sha
        except Exception as exc:  # noqa: BLE001
            log(f"Couldn't install packages for {run_sha[:7]} ({exc}); using the built-in copy")
            if state.get("pending") == run_sha:
                state["pending"] = None
                state["bad"] = (state["bad"] + [run_sha])[-20:]
                write_json(STATE, state)
    return BAKED


def main() -> None:
    try:
        run_dir = choose()
    except Exception as exc:  # noqa: BLE001
        log(f"Launcher problem ({exc}); using the built-in copy")
        run_dir = BAKED
    log(f"Starting from {run_dir}")
    os.chdir(run_dir)
    os.environ["WEATHER_DASH_STATE"] = str(STATE)
    port = os.environ.get("PORT", "8080")
    os.execvp(sys.executable, [sys.executable, "-m", "uvicorn", "app.main:app", "--app-dir", str(run_dir),
                               "--host", "0.0.0.0", "--port", port, "--proxy-headers", "--log-level", "warning",
                               # Open live-stream pages would otherwise hold a restart forever.
                               "--timeout-graceful-shutdown", "5"])


if __name__ == "__main__":
    main()
