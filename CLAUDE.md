# Instructions for AI agents

Start with **[docs/PROJECT_GUIDE.md](docs/PROJECT_GUIDE.md)**. It's the master lookup for this project. Read its Quick index and open only the section you need.

Rules (full wording at the end of the guide):
1. If a change affects what the user sees or does, or something the next agent needs to understand, update the matching section of `docs/PROJECT_GUIDE.md` in the same commit, and add a dated Change log entry. Small fixes with no user-facing or design impact don't need one.
2. Anything a user might want to change belongs on the ⚙ Settings page (`FIELDS` in `app/settings_store.py`), not only in `.env`. Secrets are the exception.
3. Add useful related ideas to the guide's "Future ideas" section and suggest them to Zeke.
4. Run `python -m pytest -q` before pushing.
5. Never commit or log the Tempest token. It lives only in `.env` (git-ignored) or the Unraid template.
