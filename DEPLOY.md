# Deploying CDC Student Portal

## Pre-Configured Production Features
- Single-worker FastAPI + Uvicorn server (`--workers 1 --proxy-headers`)
- Automatic seeding of `cdc_cache.json` from `data_seed/` into `CDC_DATA_DIR` on first startup
- Auto-resolved Chromium executable via `CHROMIUM_PATH` or system PATH (falls back to Playwright-bundled Chromium)
- GZip response compression + security headers (`X-Content-Type-Options`, `Referrer-Policy`)
- Per-IP sliding-window rate limiter on live refresh endpoints (`LIVE_RATE_LIMIT_PER_MIN`, default `15`)
- EDITH AI mentor & on-demand report generator (`GEMINI_API_KEY`, `GEMINI_MODEL`)
- `/api/health` endpoint and container `HEALTHCHECK`

## Option 1: Docker Compose (VPS / Cloud VM)
```bash
cd cdc_portal
docker compose up -d --build
```
Check health:
```bash
curl http://127.0.0.1:8080/api/health
```
For automatic HTTPS with Caddy:
1. Point your domain's DNS `A` record to the server IP and open ports `80` and `443`.
2. Update `cdc.yourdomain.com` in `Caddyfile`.
3. Run `caddy run --config Caddyfile` (or install Caddy as a systemd service).

## Option 2: Render / Railway (Container PaaS)
- **Render:** Push this directory to a Git repo and connect it as a Blueprint using `render.yaml` (mounts persistent disk at `/data` and runs `Dockerfile`).
- **Railway:** Create a service from this repo using `Dockerfile`, attach a persistent volume mounted at `/data`, and set `CDC_DATA_DIR=/data`.

## Option 3: Local / Direct Run
```bash
./run.sh
```
Or expose temporarily via Cloudflare Tunnel:
```bash
cloudflared tunnel --url http://127.0.0.1:8080
```

