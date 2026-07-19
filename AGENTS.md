# Repository Guidelines

## Project Structure & Module Organization

This repository is a small Python web tool for importing Codex CPA / sub2api accounts into CLIProxyAPI.

- `server.py` contains the HTTP server, API handlers, account parsing, token checks, and import logic.
- `public/index.html` defines the single-page UI.
- `public/app.js` contains browser-side state, upload handling, polling, and rendering.
- `public/styles.css` contains all UI styling.
- `pyproject.toml` defines the Python project metadata and `uv` configuration.
- `uv.lock` pins the current environment resolution.

There is no separate package directory yet; keep backend changes focused in `server.py`.

## Build, Test, and Development Commands

- `uv run python server.py` starts the local app on `http://127.0.0.1:4173`.
- `HOST=127.0.0.1 PORT=8000 uv run python server.py` runs on a custom port.
- `python3 -m py_compile server.py` performs a quick Python syntax check.

No install step is normally required; the project has no third-party runtime dependencies.

## Coding Style & Naming Conventions

Use Python 3.11+ syntax. Follow `server.py`: 4-space indentation, type hints for helpers, `snake_case` names, and uppercase constants for environment-backed configuration such as `HOST`, `PORT`, and `DEFAULT_AUTH_DIR`.

For frontend code, use plain JavaScript without a build step. Keep DOM references grouped in `els`, use concise helpers, and prefer `camelCase`. CSS class names should remain lowercase and hyphenated.

## Testing Guidelines

This repository does not currently include an automated test suite. For backend changes, at minimum run:

```bash
python3 -m py_compile server.py
uv run python server.py
```

Then manually verify the main flows: upload a JSON file, upload a ZIP, preview account rows, and test imports against a temporary folder set with `CLIPROXY_AUTH_DIR`.

## Commit & Pull Request Guidelines

Git history currently uses a short, imperative summary style, for example `Initial CPA accounts manager`. Keep commits concise and focused, such as `Add ZIP validation for account imports`.

Pull requests should include a short description, test steps performed, affected paths, and screenshots or screen recordings for visible UI changes. Link related issues when available and call out any behavior involving real account tokens or auth-directory writes.

## Security & Configuration Tips

Treat uploaded account files and tokens as sensitive. Do not commit sample credentials, generated auth files, or local output from `~/.cli-proxy-api`. Prefer environment variables for local overrides: `CLIPROXY_AUTH_DIR`, `MAX_BODY_MB`, `ROW_PREVIEW_LIMIT`, `ACCOUNT_PROCESS_LIMIT`, and `CODEX_CHECK_MODEL`.
