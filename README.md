# CPA Accounts Manager

Codex CPA / sub2api account batch import tool for CLIProxyAPI.

## Run

```bash
uv run python server.py
```

Open `http://127.0.0.1:4173`.

## Supported Inputs

- Single `.json` CPA auth file
- sub2api JSON file with `accounts`
- `.zip` archive containing JSON files
- Browser local directory selection

Valid Codex accounts can be written directly into the CLIProxyAPI auth directory, defaulting to `~/.cli-proxy-api`.
