# MONTA — Production Environment Reference

All environment variables required for production deployment, grouped by hosting location.
**Never store real secret values in Git or expose server-side secrets through `NEXT_PUBLIC_*` variables.**

---

## 1. AWS Amplify (Frontend — `frontend/web`)

| Variable | Required | Secret | Purpose | Example |
|---|---|---|---|---|
| `NEXT_PUBLIC_API_BASE` | Yes | No | Public HTTPS API base URL used by browser REST & WebSocket clients | `https://api.monta.example.com/api/v1` |
| `NEXT_PUBLIC_MONTA_USER` | Optional | No | Fallback user header only when auth is disabled (omit when JWT auth is enabled) | `local` |
| `BACKEND_ORIGIN` | Optional | No | Server-side Next.js rewrite fallback target (`next.config.js`) | `https://api.monta.example.com` |

---

## 2. Google Compute Engine VM (`.env.production` — Backend, Worker, Nginx, DB)

### Core & Security
| Variable | Required | Secret | Purpose |
|---|---|---|---|
| `APP_ENV` | Yes | No | Must be `production` (enables strict startup security checks) |
| `DEBUG` | Yes | No | Must be `false` in production |
| `SECRET_KEY` | Yes | **Yes** | HMAC-SHA256 signing key for JWT access/refresh tokens (min 32 chars, `openssl rand -hex 32`) |
| `MONTA_IMAGE_TAG` | Optional | No | Immutable Docker image tag for deployments/rollbacks (e.g., git SHA) |
| `API_DOMAIN` | Yes | No | Public API hostname used by Nginx TLS & `server_name` (never `localhost`) |
| `CORS_ORIGINS` | Yes | No | JSON array of exact Amplify HTTPS origin(s); wildcard `*` is rejected |
| `MONTA_AUTH_ENABLED` | Yes | No | Set `true` in production to enforce JWT/API-key auth + CSRF + WebSocket auth |
| `MONTA_RATE_LIMIT_ENABLED` | Yes | No | Set `true` in production to enforce per-user sliding-window rate limits |
| `MONTA_API_KEYS` | Yes (if using API keys) | **Yes** | Comma-separated API keys for service/token issuance |
| `MONTA_JWT_ACCESS_TTL_S` | Optional | No | Access JWT lifetime in seconds (default `3600`) |
| `MONTA_JWT_REFRESH_TTL_S` | Optional | No | Refresh JWT lifetime in seconds (default `604800`) |

### Database, Queue & Vector Store (Internal Compose Hostnames)
| Variable | Required | Secret | Purpose |
|---|---|---|---|
| `POSTGRES_DB` | Yes | No | PostgreSQL database name (default `monta`) |
| `POSTGRES_USER` | Yes | No | PostgreSQL username (do not reuse dev `monta_user`) |
| `POSTGRES_PASSWORD` | Yes | **Yes** | Strong PostgreSQL password (required by `docker-compose.prod.yml`) |
| `DATABASE_URL` | Computed in Compose | **Yes** | `postgresql+asyncpg://<user>:<pass>@postgres:5432/<db>` (used by FastAPI, Celery, Alembic) |
| `MONTA_MEMORY_DSN` | Computed in Compose | **Yes** | Same internal PostgreSQL DSN for Layer 14 narrative memory |
| `REDIS_PASSWORD` | Yes | **Yes** | Password for Redis 7 (`--requirepass`) |
| `REDIS_URL` | Computed in Compose | **Yes** | `redis://:<pass>@redis:6379/0` (checkpoints, rate limits, progress pub/sub) |
| `CELERY_BROKER_URL` | Computed in Compose | **Yes** | `redis://:<pass>@redis:6379/1` |
| `CELERY_RESULT_BACKEND` | Computed in Compose | **Yes** | `redis://:<pass>@redis:6379/2` |
| `QDRANT_HOST` | Set in Compose | No | Internal hostname `qdrant` |
| `QDRANT_PORT` | Set in Compose | No | Internal port `6333` |
| `QDRANT_COLLECTION` | Optional | No | Vector collection name (default `monta_memory`) |
| `QDRANT_API_KEY` | Recommended | **Yes** | Qdrant API key for internal vector store auth |

### AI Inference (Tailscale Ollama & Optional Cloud Fallbacks)
| Variable | Required | Secret | Purpose |
|---|---|---|---|
| `OLLAMA_BASE_URL` | Yes | No | Private Tailscale URL to MacBook Air M4 (`http://100.x.y.z:11434`) |
| `OLLAMA_CONNECT_TIMEOUT_S` | Optional | No | Connect timeout to Ollama in seconds (default `5`) |
| `OLLAMA_READ_TIMEOUT_S` | Optional | No | Generation read timeout in seconds (default `120`) |
| `OLLAMA_MAX_RETRIES` | Optional | No | Bounded retries on transient Tailscale/network errors (default `2`) |
| `MONTA_LOCAL_VISION` | Optional | No | `true` to enable local-first Ollama vision pipeline |
| `MONTA_TEXT_PROVIDERS` | Optional | No | Optional cloud fallback chain (`gemini`, `qwen`, `openai_compatible`) |
| `MONTA_VISION_PROVIDERS` | Optional | No | Optional cloud vision fallback chain |
| `GEMINI_API_KEY` | Optional | **Yes** | Google Gemini API key (only if cloud fallback enabled) |
| `QWEN_API_KEY` | Optional | **Yes** | DashScope Qwen API key (only if cloud fallback enabled) |

### Media Storage, Speech & Backups
| Variable | Required | Secret | Purpose |
|---|---|---|---|
| `STORAGE_BACKEND` | Optional | No | `local` (default persistent GCE volume) or `gcs` (future GCS adapter) |
| `STORAGE_ROOT` | Set in Compose | No | `/app/storage` (uploads + `.incoming`) |
| `RENDER_DIR` | Set in Compose | No | `/app/storage/renders` |
| `MEDIA_TMP_DIR` | Set in Compose | No | `/tmp/monta` (isolated scratch volume) |
| `MONTA_MEDIA_ROOTS` | Set in Compose | No | `/app/storage/uploads,/app/storage/renders` (FFmpeg path sandbox) |
| `MAX_UPLOAD_SIZE_MB` | Optional | No | Per-file upload cap (default `500`, aligned with Nginx `512m`) |
| `WHISPER_MODEL_SIZE` | Optional | No | Installed local Whisper checkpoint (`base` or `large-v3`) |
| `GCS_BACKUP_BUCKET` | Recommended | No | GCS bucket name for off-VM PostgreSQL backups |
| `GCS_MEDIA_BUCKET` | Optional | No | GCS bucket name when `STORAGE_BACKEND=gcs` is enabled |

### Optional Monitoring Profile (`--profile monitoring`)
| Variable | Required (when enabled) | Secret | Purpose |
|---|---|---|---|
| `GRAFANA_ADMIN_USER` | Yes | No | Grafana admin username |
| `GRAFANA_ADMIN_PASSWORD` | Yes | **Yes** | Strong Grafana admin password |

---

## 3. MacBook Air M4 (Inference Machine Only)

| Variable | Required | Secret | Purpose |
|---|---|---|---|
| `OLLAMA_HOST` | Yes | No | Bind Ollama strictly to Tailscale IP (`100.x.y.z:11434`), never public `0.0.0.0` |
