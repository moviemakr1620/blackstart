# Blackstart

UPS-driven shutdown/restore controller ("playbook engine") for a homelab: Proxmox, Synology, Docker, k3s, SSH, Wake-on-LAN. PeaNUT/NUT is the UPS collector; Blackstart never claims the UPS USB port. **Live actions are off by default** (dry-run + simulator first). Global rules are in `~/.grok/AGENTS.md`; this file adds repo specifics.

## Stack
- Backend: Python 3.12, FastAPI + uvicorn, SQLite (`backend/app/`; routers, adapters, engine, store, security, tlsutil). Tests in `backend/tests/` (pytest, pytest-asyncio).
- Frontend: React 18 + TypeScript + Vite + Tailwind (`frontend/src/`). Built UI is copied into `backend/static/`.
- Port 8088. Data dir `/data` in Docker (`BLACKSTART_DATA_DIR`). Required env: `BLACKSTART_SECRET_KEY`, `BLACKSTART_ADMIN_PASSWORD` (see `.env.example`).

## Run / test / build
- Backend dev: `make backend` (uvicorn --reload on :8088). Frontend dev: `make frontend` (Vite on :5173).
- Tests: `cd backend && pip install -r requirements-dev.txt && PYTHONPATH=. pytest -q` (also `make test`). Run before every commit.
- UI build/typecheck: `cd frontend && npm ci && npm run build` (runs `tsc --noEmit` first). `make ui` copies `dist` into `backend/static/`.
- Docker: `docker compose up -d` (pulls `ghcr.io/moviemakr1620/blackstart:latest`); to build locally uncomment `build: .` or run `make build`.

## Version (keep in sync)
- Source of truth: `__version__` in `backend/app/__init__.py` (exposed at `/api/version`, baked into the image by CI).
- Also keep `frontend/package.json` `version` equal to it. Bump patch for fixes, minor for features, on every change.
- The UI footer (`frontend/src/components/VersionFooter.tsx`) currently shows `v<version> · <commit>`. Jason's rule is **version only, no SHA**; when you touch that component, remove the commit part (and keep the "Update available" notice only if it still makes sense without showing a SHA).

## Release flow
Push to `main` (or a `v*` tag) -> GitHub Actions `.github/workflows/docker-publish.yml` builds amd64+arm64 and pushes `ghcr.io/moviemakr1620/blackstart` tags `latest`, short SHA, and semver on tags -> Portainer/Dockhand pulls `:latest`. Verify with `gh run list --limit 3` / `gh run watch`. A docs-only push still publishes a new `:latest` with the same version number.

## Rules specific to this repo
- Never commit secrets. Saved secrets (host passwords, API tokens) are encrypted/redacted; keep `redact.py` behavior and never log or return secret values. Blank secret field = keep existing; explicit clear is separate; preserve this.
- Safety first: dry-run and simulator must keep working; never make live actions default to on; never add the Blackstart host itself to a shed playbook.
- Existing SQLite data must keep working: additive, re-runnable migrations only (`migrate.py`). Don't rename env vars (`BLACKSTART_*`) or API routes without a fallback.
- Compose uses `ports:` (`8088:8088`). Keep the container non-root (see `docker-entrypoint.sh`).
- UI is mobile-first and responsive (Tailwind: base styles for phones, `sm:`/`md:` up).
- Update `README.md` / `deploy/*.md` when env vars, ports or install steps change.
