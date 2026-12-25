# MONTA — Production Deployment Guide

This guide covers deploying MONTA across **AWS Amplify** (Next.js 15 frontend), **Google Compute Engine** (Ubuntu VM running Docker Compose, Nginx, FastAPI, Celery, PostgreSQL 16, Redis 7, Qdrant, FFmpeg), and a **MacBook Air M4** (private Ollama inference over **Tailscale**).

---

## 1. Target Architecture

```
[Browser (HTTPS)]
   ├──► AWS Amplify (Next.js 15 Frontend)
   └──► https://<API_DOMAIN> (GCE Ubuntu VM — Ports 80/443 ONLY)
           └──► Nginx 1.27 (TLS termination, HTTP→HTTPS, /api/, /ws/)
                  └──► FastAPI Backend (monta-backend, internal:8000)
                         ├──► PostgreSQL 16 (monta_internal:5432)
                         ├──► Redis 7 (monta_internal:6379, password-protected)
                         ├──► Qdrant v1.12.5 (monta_internal:6333)
                         ├──► Persistent Volumes (uploads, renders, media_tmp)
                         └──► Celery Worker (monta-worker + FFmpeg/FFprobe)
                                └──► [Private Tailscale VPN 100.x.y.z:11434]
                                       └──► MacBook Air M4 (Ollama Local Models)
```

**Strict boundaries:**
- The MacBook Air M4 is **inference-only**. It never hosts the public API, PostgreSQL, Redis, Qdrant, or permanent user media.
- Port `11434` (Ollama) is **never** exposed publicly — only over Tailscale.
- PostgreSQL (`5432`), Redis (`6379`), Qdrant (`6333`/`6334`), and FastAPI (`8000`) have **no public port bindings**.

---

## 2. GCE VM Requirements

Recommended starting profile (single-VM initial production):
- **OS:** Ubuntu 24.04 LTS (or 22.04 LTS)
- **Machine type:** `e2-standard-4` (4 vCPU, 16 GB RAM) — upgrade to `n2-standard-8` for higher concurrent FFmpeg renders
- **Boot disk:** 50 GB Balanced Persistent Disk (`pd-balanced`)
- **Media & DB storage:** Attach a dedicated 200+ GB Persistent Disk mounted at `/var/lib/docker` (or bind Docker volumes to `/mnt/monta-data`)
- **Static external IP:** Reserve a static regional IPv4 address and point `A` record `<API_DOMAIN>` to it

---

## 3. Firewall Rules (GCP VPC + UFW)

**GCP VPC Firewall:**
| Rule | Direction | Port / Protocol | Source | Purpose |
|---|---|---|---|---|
| `allow-http` | Ingress | `80/tcp` | `0.0.0.0/0` | ACME HTTP-01 + 301 HTTPS redirect |
| `allow-https` | Ingress | `443/tcp` | `0.0.0.0/0` | Public API + WebSocket ingress |
| `allow-ssh-iap` | Ingress | `22/tcp` | `35.235.240.0/20` (IAP) or admin IP | Admin SSH only |
| `allow-tailscale` | Ingress | `41641/udp` | `0.0.0.0/0` | Direct Tailscale WireGuard peer-to-peer |

**Explicitly deny publicly:** `5432`, `6379`, `6333`, `6334`, `8000`, `9090`, `3001`, `11434`.

**Host UFW (optional defense-in-depth):**
```bash
sudo ufw default deny incoming
sudo ufw default allow outgoing
sudo ufw allow 22/tcp
sudo ufw allow 80/tcp
sudo ufw allow 443/tcp
sudo ufw allow 41641/udp
sudo ufw enable
```

---

## 4. Docker Engine & Compose Installation (Ubuntu)

```bash
sudo apt-get update
sudo apt-get install -y ca-certificates curl gnupg
sudo install -m 0755 -d /etc/apt/keyrings
curl -fsSL https://download.docker.com/linux/ubuntu/gpg | sudo gpg --dearmor -o /etc/apt/keyrings/docker.gpg
sudo chmod a+r /etc/apt/keyrings/docker.gpg

echo \
  "deb [arch=$(dpkg --print-architecture) signed-by=/etc/apt/keyrings/docker.gpg] https://download.docker.com/linux/ubuntu \
  $(. /etc/os-release && echo "$VERSION_CODENAME") stable" | \
  sudo tee /etc/apt/sources.list.d/docker.list > /dev/null

sudo apt-get update
sudo apt-get install -y docker-ce docker-ce-cli containerd.io docker-buildx-plugin docker-compose-plugin
sudo usermod -aG docker "$USER"
sudo systemctl enable --now docker
```

---

## 5. Environment Configuration

See [PRODUCTION_ENVIRONMENT.md](./PRODUCTION_ENVIRONMENT.md) for the complete variable matrix.

```bash
git clone https://github.com/karthikeyakunnam/MONTA.git /opt/monta
cd /opt/monta
cp .env.production.example .env.production
chmod 600 .env.production
# Edit .env.production with strong generated secrets, real API_DOMAIN, Amplify CORS_ORIGINS,
# and the MacBook's Tailscale IP for OLLAMA_BASE_URL.
```

Generate strong secrets:
```bash
openssl rand -hex 32   # SECRET_KEY
openssl rand -base64 24 # POSTGRES_PASSWORD / REDIS_PASSWORD / QDRANT_API_KEY
```

---

## 6. Database Migration (Inside Docker)

Never run migrations against `localhost` or with hardcoded credentials. Use the one-shot `migrate` service in `docker-compose.prod.yml`:

```bash
# Start PostgreSQL first
docker compose -f docker-compose.prod.yml --env-file .env.production up -d postgres

# Build backend image & run Alembic upgrade head inside Docker
docker compose -f docker-compose.prod.yml --env-file .env.production build backend
docker compose -f docker-compose.prod.yml --env-file .env.production --profile migrate run --rm migrate
```

To check migration revision:
```bash
docker compose -f docker-compose.prod.yml --env-file .env.production --profile migrate run --rm migrate alembic current
```

---

## 7. Deployment Commands

```bash
# 1. Build immutable backend & worker images
docker compose -f docker-compose.prod.yml --env-file .env.production build

# 2. Run migrations
docker compose -f docker-compose.prod.yml --env-file .env.production --profile migrate run --rm migrate

# 3. Start core services (postgres, redis, qdrant, backend, worker, nginx)
docker compose -f docker-compose.prod.yml --env-file .env.production up -d

# 4. Verify health
docker compose -f docker-compose.prod.yml --env-file .env.production ps
curl -fsS https://<API_DOMAIN>/health
```

All core services use `restart: unless-stopped` and recover automatically after a GCE VM reboot.

---

## 8. AWS Amplify Configuration (Frontend)

1. Connect the GitHub repository in **AWS Amplify Console**.
2. Set monorepo app root to `frontend/web` (Amplify reads `frontend/web/amplify.yml`).
3. Configure **only** safe public environment variables in Amplify:
   - `NEXT_PUBLIC_API_BASE=https://<API_DOMAIN>/api/v1`
   - `NEXT_PUBLIC_MONTA_USER=local` (or omit when JWT login is used)
   - `BACKEND_ORIGIN=https://<API_DOMAIN>` (server-side Next.js rewrite fallback only)
4. **Never** put `SECRET_KEY`, `DATABASE_URL`, `REDIS_PASSWORD`, or API keys in Amplify `NEXT_PUBLIC_*` variables.
5. Add the exact Amplify HTTPS origin (e.g., `https://main.<app-id>.amplifyapp.com` and custom domain `https://app.monta.example.com`) to `CORS_ORIGINS` in `.env.production` on GCE, then restart `backend`.

---

## 9. Nginx & HTTPS Setup (Let's Encrypt / Certbot)

`infra/nginx/nginx.prod.conf.template` uses `${API_DOMAIN}` via `envsubst` and proxies `/api/` and `/ws/` to `backend:8000` (with `client_max_body_size 512m`, streaming uploads, and 600s/3600s timeouts).

**Initial certificate issuance:**
```bash
# 1. Temporarily issue cert via standalone HTTP-01 (before nginx binds port 80)
docker compose -f docker-compose.prod.yml --env-file .env.production --profile certbot run --rm \
  -p 80:80 certbot certonly --standalone \
  -d "<API_DOMAIN>" --email "<ADMIN_EMAIL>" --agree-tos --no-eff-email

# 2. Start Nginx with TLS active
docker compose -f docker-compose.prod.yml --env-file .env.production up -d nginx
```

**Automated renewal (host cron):**
```bash
0 3 * * * cd /opt/monta && docker compose -f docker-compose.prod.yml --env-file .env.production --profile certbot run --rm certbot renew --webroot -w /var/www/certbot && docker compose -f docker-compose.prod.yml --env-file .env.production exec -T nginx nginx -s reload
```

---

## 10. Tailscale & MacBook Air M4 Ollama Setup

**On MacBook Air M4 (inference host):**
1. Install Tailscale and sign in to your private tailnet. Note the MacBook's Tailscale IP (`100.x.y.z`).
2. Bind Ollama **only** to the Tailscale interface (never `0.0.0.0` on a public network):
   ```bash
   launchctl setenv OLLAMA_HOST "100.x.y.z:11434"
   # Restart Ollama app/service
   ```
3. Verify required models are pulled:
   ```bash
   ollama pull moondream:latest
   ollama pull qwen2.5:0.5b
   ollama pull qwen3:14b
   ```

**On GCE Ubuntu VM:**
```bash
curl -fsSL https://tailscale.com/install.sh | sh
sudo tailscale up
# Verify private connectivity to MacBook Ollama
curl -fsS http://100.x.y.z:11434/api/version
```
Set `OLLAMA_BASE_URL=http://100.x.y.z:11434` in `.env.production`.

**Graceful behavior when MacBook is offline:**
- `OllamaRuntime` enforces bounded connect/read timeouts (`OLLAMA_CONNECT_TIMEOUT_S=5`, `OLLAMA_READ_TIMEOUT_S=120`) and retries transient drops.
- When unreachable, `is_available()` returns `false` and `tasks.run_pipeline` retries transient `ProviderUnavailableError`/`ProviderTimeoutError` with exponential backoff via Celery (`acks_late=True`), avoiding permanent job loss.

---

## 11. Media Storage, Capacity & Backup / Restore

**Persistent volumes (never treat Docker volumes as backups):**
- `upload_storage` (`/app/storage/uploads`) — permanent user uploads
- `render_storage` (`/app/storage/renders`) — permanent rendered MP4s
- `media_tmp` (`/tmp/monta`) — isolated temporary FFmpeg/ASR scratch files
- `postgres_data`, `redis_data`, `qdrant_data` — stateful service data

**Storage capacity & cleanup:**
- Celery Beat runs `tasks.sweep_incoming` hourly to remove abandoned upload temp files.
- Monitor disk usage (`df -h`) and set alerts at 75% / 85%.
- When scaling beyond single-VM disk capacity, switch `STORAGE_BACKEND=gcs` and set `GCS_MEDIA_BUCKET` (supported by `GCSMediaStorage` in `services/media_gateway/storage.py`).

**Daily PostgreSQL & Qdrant backup to GCS (host cron):**
```bash
# Create a dedicated GCS bucket with versioning and lifecycle retention
# Example cron (daily at 02:00 UTC):
0 2 * * * cd /opt/monta && set -a && source .env.production && set +a && \
  docker compose -f docker-compose.prod.yml exec -T postgres \
  pg_dump -U "$POSTGRES_USER" -Fc "$POSTGRES_DB" > /opt/monta/backups/monta_$(date -u +\%Y\%m\%dT\%H\%M\%SZ).dump && \
  gcloud storage cp /opt/monta/backups/monta_*.dump "gs://${GCS_BACKUP_BUCKET}/postgres/"
```
You can also run `./scripts/backup_restore.sh backup` (with `GCS_BACKUP_BUCKET` set) and `./scripts/backup_restore.sh backup-qdrant` for Qdrant collection snapshots.

**Full VM disaster restore:**
1. Provision replacement Ubuntu GCE VM, install Docker + Tailscale, clone repo, restore `.env.production` from Secret Manager.
2. Start `postgres` and `qdrant` via `docker-compose.prod.yml`.
3. Download latest `.dump` from `gs://<GCS_BACKUP_BUCKET>/postgres/` and restore:
   ```bash
   docker compose -f docker-compose.prod.yml --env-file .env.production exec -T postgres \
     pg_restore -U "$POSTGRES_USER" -d "$POSTGRES_DB" --clean --if-exists < monta_latest.dump
   ```
4. Restore Qdrant snapshot via `PUT /collections/monta_memory/snapshots/recover`.
5. Run `migrate`, issue/restore TLS certs, and start `backend`, `worker`, `nginx`.

---

## 12. Monitoring & Log Rotation

- **Log rotation:** Every service in `docker-compose.prod.yml` configures Docker `json-file` rotation (`max-size: 50m`, `max-file: 5`).
- **Optional Prometheus + Grafana:** Disabled by default for lean deployments. Enable with:
  ```bash
  docker compose -f docker-compose.prod.yml --env-file .env.production --profile monitoring up -d
  ```
  Both bind to `127.0.0.1` only (`9090` / `3001`). Access securely via SSH tunnel:
  ```bash
  ssh -L 3001:127.0.0.1:3001 -L 9090:127.0.0.1:9090 <user>@<GCE_IP>
  ```
- `/api/v1/metrics` is restricted in Nginx to private CIDRs (`127.0.0.1`, RFC1918, Tailscale `100.64.0.0/10`).

---

## 13. Troubleshooting

- **Backend refuses to start in production:** Check `docker compose -f docker-compose.prod.yml logs backend` — `validate_production_config()` blocks weak `SECRET_KEY`, default DB passwords, `DEBUG=true`, or wildcard `*` CORS.
- **502 Bad Gateway from Nginx:** Verify `monta-backend` health (`docker ps`) and internal network membership (`monta_edge`).
- **WebSocket disconnects or 403:** Ensure `CORS_ORIGINS` includes the exact Amplify `https://` origin and clients pass `?token=<jwt>` when `MONTA_AUTH_ENABLED=true`.
- **Uploads fail with 413:** Nginx allows up to `512m`; ensure `MAX_UPLOAD_SIZE_MB` matches.
- **AI tasks retrying:** Check Tailscale status (`tailscale status`) and `curl http://<macbook-tailscale-ip>:11434/api/version`.

---

## 14. Rollback Procedures

1. **Application image rollback:** Tag releases with git SHA (`MONTA_IMAGE_TAG=<prev-sha>`) and re-run `docker compose -f docker-compose.prod.yml --env-file .env.production up -d backend worker`.
2. **Database migration rollback (only if needed):**
   ```bash
   docker compose -f docker-compose.prod.yml --env-file .env.production --profile migrate run --rm migrate alembic downgrade -1
   ```
3. **Full data rollback:** Restore the pre-deploy `.dump` from GCS using `pg_restore` (Section 11).
