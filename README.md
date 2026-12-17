# EsprieAether Fullstack v3 (clean build)

Self-hosted OpenAI-compatible revenue/usage API for EsprieAether, plus a status
dashboard, a compact status widget, and an optional PirateFace metadata helper.

- GitHub: https://github.com/007aether/esprieaether-fullstack
- Hugging Face static demo: https://huggingface.co/spaces/esprieaether/esprieaether-demo
- Version: `3.0.1` (MIT license)

> Status: application-level usage accounting only. There is no real payment
> processor, no built-in cloud keys, and no bundled AI models.

## What is included

| File | Purpose |
| --- | --- |
| `revenue_api_v3.py` | Flask API: `/health`, `/status`, `/api/chat`, `/billing`, `/billing/invite`, `/usage`, `/pirateface`, admin `/stats` and `/metrics` |
| `production_dashboard.html` | Dashboard UI served at `/dashboard` (no external CDN) |
| `dashboard_widget.html` | Compact status widget served at `/widget` (no external CDN) |
| `pirateface_integration.py` | Optional metadata helper service (disabled unless configured) |
| `tests/` | Standard-library `unittest` suite |
| `space/` | Standalone static demo published as a Hugging Face Space |
| `scripts/deploy.sh` | Local packaging and deploy helpers |
| `.github/workflows/tests.yml` | CI: runs the test suite on Python 3.12 and 3.13 |

## Quick start (local)

```bash
python -m venv .venv
# Windows: .venv\Scripts\activate
# Linux/macOS: source .venv/bin/activate
pip install -r requirements.txt
cp .env.example .env
# edit .env: set ADMIN_TOKEN and point FREELLMAPI_URL to your gateway
python revenue_api_v3.py
```

Open `http://127.0.0.1:5005/dashboard`.

The service starts on loopback (`127.0.0.1:5005`) by default. It reads the
FreeLLMAPI key from `FREELLMAPI_API_KEY` or from the file at
`FREELLMAPI_KEY_FILE` (default `state/freellmapi.key`; both raw keys and an
`openAiApiKey: ...` line are accepted). Never commit key files or `.env`.

## Configuration

All settings are environment variables (see `.env.example`):

| Variable | Default | Notes |
| --- | --- | --- |
| `HOST` | `127.0.0.1` | Keep loopback locally; containers override to `0.0.0.0` |
| `PORT` | `5005` | API port |
| `FREELLMAPI_URL` | `http://127.0.0.1:31415/v1/chat/completions` | Upstream OpenAI-compatible endpoint (`FRELLMAPI_URL` is also accepted) |
| `FREELLMAPI_API_KEY` | empty | Inline key; preferred only for secrets managers |
| `FREELLMAPI_KEY_FILE` | `state/freellmapi.key` | Key file read lazily; never exposed in responses |
| `UPSTREAM_TIMEOUT` | `30` | Seconds |
| `REVENUE_DB` | `data/revenue_tracking.json` | Usage database |
| `FREE_TIER_ENABLED` | `1` | Set `0` to disable the free-tier cap |
| `ADMIN_TOKEN` | empty | When set, `/stats` and `/metrics` require `X-Admin-Token` or `Authorization: Bearer ...` |
| `TRUST_PROXY` | `0` | Only enable behind a trusted reverse proxy that sets `X-Forwarded-For` |
| `PUBLIC_BASE_URL` | empty | Base URL for `/billing/invite` links |
| `PIRATEFACE_TRACKER` | empty | Optional metadata; disabled when empty |
| `PIRATEFACE_TORRENT_HASH` | empty | Optional metadata; disabled when empty |
| `PIRATEFACE_API` | empty | Optional checksum verification API |

Admin endpoints: when `ADMIN_TOKEN` is set, a valid token is always required.
When it is empty, `/stats` and `/metrics` are reachable only from loopback
addresses; remote callers get `403`.

## API overview

- `GET /` - service metadata and endpoint list
- `GET /health` - liveness probe
- `GET /status` - public, non-sensitive configuration summary
- `GET /dashboard`, `GET /widget` - self-contained HTML pages
- `POST /api/chat` - `{"message": "...", "model": "auto"}`; enforces the free-tier cap and records estimated cost
- `GET /billing`, `GET /usage`, `GET /billing/invite?plan=pro&ref=...`
- `GET /pirateface`, `POST /pirateface/download` - metadata only; `not_configured` by default
- `GET /stats`, `GET /metrics` - admin protected aggregate usage and Prometheus metrics

Usage costs use the published table (`0.01` base + per-token rates, free tier
`1000` tokens/month) and prefer upstream `usage` counts when present.

## Security notes

- The API binds to `127.0.0.1` by default and never hardcodes personal paths,
  accounts, or tokens.
- `/stats` and `/metrics` require `ADMIN_TOKEN` off-loopback.
- Upstream keys are never returned by `/status` or error handlers.
- The PirateFace integration is opt-in, validates tracker/hash formats, returns
  metadata only by default, and restricts checksum paths to its models folder.
- The previous Hermes draft hardcoded a personal key path and local DB path,
  bound to `0.0.0.0` with unauthenticated admin endpoints, and advertised
  non-existent accounts. Those issues are removed in this build.

## Tests

```bash
python -m unittest discover -s tests -v
```

## Docker

```bash
cp .env.example .env
docker compose up --build -d
curl http://127.0.0.1:5005/health
```

The compose mapping publishes the container only on `127.0.0.1:5005`.

## Hugging Face Space

The `space/` folder is a static, self-contained interactive demo (pricing
calculator + API overview). To publish it manually:

```bash
hf upload esprieaether/esprieaether-demo space . --repo-type space
```

## License

MIT - see `LICENSE`.
