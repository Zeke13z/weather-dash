# Instructions for AI agents

Start with **[docs/PROJECT_GUIDE.md](docs/PROJECT_GUIDE.md)**. It's the master lookup for this project. Read its Quick index and open only the section you need.

Rules (details at the end of the guide):
1. Every change that adds or changes a file, setting, endpoint, data source or behavior must update the matching section of `docs/PROJECT_GUIDE.md` in the same commit.
2. Every push to `main` adds a dated entry to the guide's Change log.
3. Run `python -m pytest -q` before pushing.
4. Never commit or log the Tempest token. It lives only in `.env` (git-ignored) or the Unraid template.
