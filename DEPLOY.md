# Deployment Guide - EsprieAether Fullstack v3 (clean build)

Targets:
- GitHub repository: `007aether/esprieaether-fullstack`
- Hugging Face Space (static demo): `esprieaether/esprieaether-demo`
  (the Hugging Face account logged in on this machine is `esprieaether`; GitHub is `007aether`)

## 1. Prerequisites

- Python 3.11+ for local runs and tests
- Git with access to `github.com/007aether` (SSH key or HTTPS token)
- GitHub CLI (`gh`) for GitHub authentication if you use HTTPS
- Hugging Face CLI (`hf` from `huggingface_hub`, or legacy `huggingface-cli`)
  and a write token for the `007aether` account

Never put tokens inside repository files.

## 2. Verify locally

```bash
python -m unittest discover -s tests -v
python -m py_compile revenue_api_v3.py pirateface_integration.py
python revenue_api_v3.py
curl http://127.0.0.1:5005/health
curl http://127.0.0.1:5005/status
```

Set `ADMIN_TOKEN` before exposing `/stats` or `/metrics` beyond loopback.

## 3. Publish to GitHub

Option A - SSH (works on this machine):

```bash
git init -b main
git add .
git commit -m "EsprieAether Fullstack v3.0.1 clean build"
# create the repository on GitHub first (empty, public)
git remote add origin git@github.com:007aether/esprieaether-fullstack.git
git push -u origin main
```

Option B - GitHub CLI:

```bash
gh auth login
gh repo create 007aether/esprieaether-fullstack --public --source=. --remote=origin --push
```

The included workflow `.github/workflows/tests.yml` runs automatically on push.

## 4. Publish the Hugging Face Space

Create the Space first (public, SDK `static`) at
`https://huggingface.co/new-space?namespace=esprieaether&name=esprieaether-demo`
or with the CLI:

```bash
hf auth login
hf repo create esprieaether/esprieaether-demo --repo-type space --space_sdk static
hf upload esprieaether/esprieaether-demo space . --repo-type space
```

Then confirm the Space loads at
`https://huggingface.co/spaces/esprieaether/esprieaether-demo`.

The static demo needs no secrets and does not call any local service.

## 5. Deploy helpers

`scripts/deploy.sh`:

```bash
./scripts/deploy.sh check      # run the unittest suite + py_compile
./scripts/deploy.sh package    # build dist/esprieaether-v3-3.0.1.tar.gz (plus zip when available)
./scripts/deploy.sh github     # push the current clean branch to origin (after you commit)
HF_SPACE=esprieaether/esprieaether-demo ./scripts/deploy.sh hf   # upload space/ via hf CLI
```

## 6. Checklist after publishing

- [ ] GitHub repo returns HTTP 200 and shows the workflow run green
- [ ] Default branch is `main` and contains no `.env`, keys, or `data/` files
- [ ] HF Space status is Running/Build complete and the demo page opens
- [ ] `deployment_manifest.json` hashes match the committed files
- [ ] `/stats` returns `401` without a valid admin token when `ADMIN_TOKEN` is set
