# Design notes: why things are the way they are

The [Project Guide](PROJECT_GUIDE.md) says **what** is built and **where** it lives. This file keeps the **why**: the owner's preferences, the decisions behind the design, and the traps that cost time before. Read it before you change how something works, so you don't undo a choice on purpose that was made on purpose.

It's written for both people and AI agents. Keep entries short, plain and dated. Add a note when you make a decision the code alone can't explain, or when you hit a trap the next person would hit too. Delete a note when it stops being true.

---

## Quick index

| Topic | Section |
|---|---|
| What the owner cares about | [1. Owner preferences](#1-owner-preferences) |
| Why the code is shaped this way | [2. Design decisions](#2-design-decisions) |
| The AI forecaster | [3. AI insight decisions](#3-ai-insight-decisions) |
| Running on Unraid | [4. Deployment decisions](#4-deployment-decisions) |
| How to work on this repo | [5. Workflow for agents](#5-workflow-for-agents) |
| Things that bit us | [6. Traps and gotchas](#6-traps-and-gotchas) |
| Open questions | [7. Open questions](#7-open-questions) |

---

## 1. Owner preferences

- **Two audiences.** The owner flies and knows aviation weather and physical meteorology well (not numerical modeling). The other main user has basic weather knowledge. Pages should work for both: simple at a glance, deep when you look closer. The Aviation page is where the depth goes.
- **Units:** US aviation units (kt, inHg, ft, statute miles) with °F, the same units everywhere and for every station.
- **Everything editable in the app.** If a user might change it, it goes on the ⚙ Settings page, not only in `.env`. API keys are typed into Settings (write-only fields), never pasted into a chat or a file.
- **Looks matter.** Dark and light themes that follow the time of day, and an accurate 3D sky. "Stunning but true" beats "pretty but wrong."
- **Fresh data, polite use.** Refresh as often as the Tempest rate limit allows, staying just under it. History is kept forever (records and trends).
- **No surprise spending.** The AI is only called while the owner is looking at a page; visitors never trigger a call and only see an insight under 12 hours old (owner's rule, 2026-12-11). Cheaper models come first; roll-down never moves to a pricier tier.
- **Privacy, because the repo is public.** No LAN addresses or hostnames, no personal or family names, no tokens or keys, no home station number, and no Claude session or claude.ai links in commits, PRs or comments. Made-up examples: station `123456`, `<server-ip>`.
- **Plain writing.** Docs are written for a high school reader. Replies and docs lead with the result.
- **Ideas welcome.** Keep the guide's Future ideas list going and suggest related ideas.

## 2. Design decisions

- **No frontend build step.** Plain JavaScript files in `static/` so anyone can edit and reload. Don't add a bundler or framework without asking.
- **One Python backend, one SQLite file per station.** The home station's history is `weather.db`; each added station gets `peers/<number>.db`. Simple to back up (copy the data folder) and nothing extra to run.
- **`wx.py` has no I/O.** All weather math stays pure so it's easy to test. Network code lives in `tempest.py` and `external.py`.
- **Live updates by Server-Sent Events,** not polling from the browser: one open connection, the server pushes.
- **Other stations show altimeter setting,** not station pressure, so stations at different heights compare fairly.
- **Lightning is drawn as rings,** because the Tempest sensor gives distance only, not direction.
- **Key-free map tiles only.** Map backgrounds that need an API key (Google, CARTO keys) were left out on purpose.

## 3. AI insight decisions

- **One call, one JSON answer.** The main explanation, today and 3-day outlooks, the tile notes and the history-chart notes all come from a single request. Adding a block means adding a key to that answer, not a second call.
- **Persona:** a college professor teaching at the 100–200 course level. The level is a setting.
- **Providers:** Claude and Gemini, each with its own key and daily cap. The owner had Gemini credits and plans to go back to the free tier when they run out; the "Gemini free tier" preset is for that.
- **Model choice:** dropdowns are filled live from each provider. The built-in lists in `app/insights.py` are only a backup and must be re-checked on every update (CLAUDE.md rule 6).
- **Roll-down on rate limits:** when a model hits its limit, try the next cheaper model in the same provider, never a pricier one. Gemini 4 models are ranked by price (Argon, Carbon > Neon > Hydrogen) because Google gives no ranking. Hydrogen is the default: cheapest, and the only one reported to have a free tier.
- **Sentence counts are whole numbers** per block, so the owner can ask for more detail.

## 4. Deployment decisions

- **Unraid template, not a command-line container.** The owner wants to manage it from the Unraid Docker page ("3rd Party" containers were rejected). The template is `unraid/weather-dash.xml`; `unraid/install-template.sh` moves an old `.env` setup over.
- **Self-update on start.** `launcher.py` downloads the newest `main` from GitHub each time the container starts. Deploying = merge to `main`, then restart the container (or Settings > Software version > Install). Rebuilding the image is only needed when `Dockerfile` or `launcher.py` change; GitHub Actions does that on every push to `main`.
- **No timer for updates.** Updating only on restart was the owner's choice, so nothing changes under them unexpectedly.
- **Owner vs. visitors (2026-12-11).** The owner wants to share the dashboard with anyone they give the link to, with settings locked or hidden, enforced on the server. Home network = owner (so the family needs no password); everywhere else needs the admin password. Proxy headers always mean "not home", because a tunnel runs inside the LAN. Not on the internet yet: the owner plans a tunnel with HTTPS later (likely Cloudflare Tunnel), so the app assumes a proxy that adds `X-Forwarded-For`.

## 5. Workflow for agents

1. Read the guide's Quick index and this file's sections that apply.
2. Make the change on a branch, with tests, and update the guide plus a change log entry.
3. Run `python -m pytest -q`.
4. Get a code review from a second AI agent and fix what it finds. The owner liked this step.
5. Open a PR. Merge only when the owner says so.
6. After merge, the server picks it up on the next container restart.

## 6. Traps and gotchas

- **Python counts documentation IP ranges (203.0.113.x, 198.51.100.x) as private.** Use a real public address like 8.8.4.4 in tests of visitor behaviour.
- **uvicorn runs with `--proxy-headers`**, so behind a proxy on the same machine `request.client` is already the visitor's address. `security.from_home()` also refuses any request that has proxy headers, so this can't make a visitor look local.

- **`main`'s history was rewritten on 2026-12-06** to remove session links. A clone from before then won't fast-forward: fetch `main` again and start from it.
- **The Unraid "Apply" page prints the full `docker run` command, token included.** Never copy that output anywhere.
- **Unraid web terminal:** set `GIT_PAGER=cat` before `git log`, and a function definition after `&&` is a syntax error. For anything longer than one line, put it in a script.
- **Unraid caches container icons.** A changed icon needs the cached copy replaced and an Edit > Apply. Use a PNG; the SVG didn't show.
- **Gemini model ids:** only bare ids go in the roll-down chain (no dated snapshots), and some listed models can't answer text (they're shown as "not text" in Settings).
- **Gemini "thinking level":** requests ask for low thinking. If a model rejects that, the app remembers and retries without it.
- **Tempest only shares forecasts and past data with a station's owner.** Added stations use Open-Meteo forecasts, and their history starts when they're added.

## 7. Open questions

- Pitched and waiting for an answer: storm approach tracker, go/no-go card, kitchen/kiosk display, phone push alerts (see the guide's Future ideas).
