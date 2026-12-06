# Instructions for AI agents

Start with **[docs/PROJECT_GUIDE.md](docs/PROJECT_GUIDE.md)**. It's the master lookup for this project. Read its Quick index and open only the section you need. For the *why* (owner preferences, design decisions, traps), read **[docs/DESIGN_NOTES.md](docs/DESIGN_NOTES.md)** and add to it when you decide something new.

Rules (full wording at the end of the guide):
1. If a change affects what the user sees or does, or something the next agent needs to understand, update the matching section of `docs/PROJECT_GUIDE.md` in the same commit, and add a dated Change log entry. Small fixes with no user-facing or design impact don't need one.
2. Anything a user might want to change belongs on the ⚙ Settings page (`FIELDS` in `app/settings_store.py`), not only in `.env`. Secrets are the exception, except user-owned API keys, which use write-only `secret` fields.
3. Add useful related ideas to the guide's "Future ideas" section and suggest them to the owner.
4. Run `python -m pytest -q` before pushing.
5. Never commit or log the Tempest token. It lives only in `.env` (git-ignored) or the Unraid template.
6. On every update, double-check the AI model lists: the built-in `CLAUDE_MODELS` and `GEMINI_MODELS` in `app/insights.py` should name each provider's current models, with retired ones removed (check the Anthropic and Google model pages, then update the "Last checked" date there).
7. Never put Claude session or claude.ai project links in commits, PR descriptions or comments (no `Claude-Session:` trailers). The repo is public and those links are private to the owner.
