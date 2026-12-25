"""Automated validation for MONTA production deployment hardening."""

from pathlib import Path
from unittest.mock import AsyncMock

import httpx
import pytest
import yaml

from app.config import Settings
from services.media_gateway.storage import GCSMediaStorage, LocalMediaStorage, MediaStorage, create_storage_backend
from shared.local_runtime.adapters.ollama import OllamaRuntime
from shared.providers.base import Message
from shared.providers.errors import ProviderUnavailableError

REPO_ROOT = Path(__file__).resolve().parents[1]


def test_alembic_ini_has_no_hardcoded_credentials():
    ini_text = (REPO_ROOT / "backend" / "alembic.ini").read_text(encoding="utf-8")
    assert "monta_pass" not in ini_text
    assert "monta_user" not in ini_text
    assert "postgresql+asyncpg://" not in ini_text


def test_production_compose_security_and_structure():
    compose = yaml.safe_load((REPO_ROOT / "docker-compose.prod.yml").read_text(encoding="utf-8"))
    services = compose["services"]

    # Required services exist
    for svc in ("postgres", "redis", "qdrant", "migrate", "backend", "worker", "nginx"):
        assert svc in services, f"missing service {svc}"

    # No :latest image tags anywhere in production Compose
    for name, cfg in services.items():
        image = cfg.get("image", "")
        assert ":latest" not in image, f"service {name} uses unpinned :latest image"

    # Internal databases, queues, and backend must have NO public port mappings
    for internal_svc in ("postgres", "redis", "qdrant", "backend", "worker", "migrate"):
        assert "ports" not in services[internal_svc], f"{internal_svc} must not expose host ports"

    # Only nginx exposes 80 and 443 publicly
    assert set(services["nginx"]["ports"]) == {"80:80", "443:443"}

    # Monitoring is optional (profile-gated) and bound to 127.0.0.1 only
    for mon_svc in ("prometheus", "grafana"):
        assert "monitoring" in services[mon_svc].get("profiles", [])
        for port in services[mon_svc].get("ports", []):
            assert str(port).startswith("127.0.0.1:"), f"{mon_svc} port {port} must bind to 127.0.0.1 only"

    # No source-code bind mounts into backend or worker
    for app_svc in ("backend", "worker"):
        for vol in services[app_svc].get("volumes", []):
            assert not str(vol).startswith("./"), f"{app_svc} must not bind-mount source code: {vol}"

    # Private internal network is marked internal: true
    assert compose["networks"]["monta_internal"]["internal"] is True

    # Persistent volumes exist (uploads, renders, separate media_tmp, postgres, redis, qdrant)
    for vol in ("postgres_data", "redis_data", "qdrant_data", "upload_storage", "render_storage", "media_tmp"):
        assert vol in compose["volumes"]


def test_dev_compose_preserved_and_valid_yaml():
    dev = yaml.safe_load((REPO_ROOT / "docker-compose.yml").read_text(encoding="utf-8"))
    assert "backend" in dev["services"]
    assert "worker" in dev["services"]
    assert "frontend" in dev["services"]


def test_nginx_prod_template_https_websockets_and_no_frontend():
    conf = (REPO_ROOT / "infra" / "nginx" / "nginx.prod.conf.template").read_text(encoding="utf-8")
    assert "upstream frontend" not in conf
    assert "server_name ${API_DOMAIN};" in conf
    assert "return 301 https://$host$request_uri;" in conf
    assert "listen 443 ssl;" in conf
    assert "location /api/" in conf
    assert "location /ws/" in conf
    assert "proxy_set_header Upgrade $http_upgrade;" in conf
    assert "proxy_set_header X-Forwarded-Proto $scheme;" in conf
    assert "client_max_body_size 512m;" in conf
    assert "proxy_request_buffering off;" in conf


def test_dockerfiles_hardened_and_duplicates_removed():
    assert not (REPO_ROOT / "backend" / "Dockerfile").exists()
    assert not (REPO_ROOT / "workers" / "Dockerfile").exists()
    assert (REPO_ROOT / ".dockerignore").is_file()

    for df in ("infra/docker/Dockerfile.backend", "infra/docker/Dockerfile.worker"):
        text = (REPO_ROOT / df).read_text(encoding="utf-8")
        assert "USER monta" in text
        assert "libgl1-mesa-glx" not in text
        assert "HEALTHCHECK" in text


def test_production_config_guard_rejects_insecure_defaults():
    insecure = Settings(
        APP_ENV="production",
        DEBUG=True,
        SECRET_KEY="change-me-in-production",
        DATABASE_URL="postgresql+asyncpg://monta_user:monta_pass@localhost:5432/monta",
        CORS_ORIGINS=["*"],
    )
    with pytest.raises(RuntimeError, match="Invalid production configuration"):
        insecure.validate_production_config()

    valid = Settings(
        APP_ENV="production",
        DEBUG=False,
        SECRET_KEY="a" * 48,
        DATABASE_URL="postgresql+asyncpg://monta_prod:strongsecret@postgres:5432/monta",
        CORS_ORIGINS=["https://main.d123.amplifyapp.com"],
    )
    valid.validate_production_config()


@pytest.mark.asyncio
async def test_ollama_offline_graceful_failure_and_retry():
    mock_client = AsyncMock(spec=httpx.AsyncClient)
    mock_client.get.side_effect = httpx.ConnectError("Tailscale peer offline")
    mock_client.post.side_effect = httpx.ConnectError("Tailscale peer offline")

    runtime = OllamaRuntime(base_url="http://100.64.0.10:11434", client=mock_client, max_retries=1)
    assert await runtime.is_available() is False

    with pytest.raises(ProviderUnavailableError, match="Ollama unreachable"):
        await runtime.generate_chat([Message.user("hello")], model="qwen2.5:0.5b")
    assert mock_client.post.call_count == 2  # initial attempt + 1 retry


def test_storage_abstraction_supports_local_and_gcs_factory(tmp_path: Path):
    local = create_storage_backend(tmp_path, backend="local")
    assert isinstance(local, LocalMediaStorage)
    assert isinstance(local, MediaStorage)

    gcs = create_storage_backend(tmp_path, backend="gcs", gcs_bucket="monta-prod-media")
    assert isinstance(gcs, GCSMediaStorage)
    assert gcs.bucket_name == "monta-prod-media"

    with pytest.raises(ValueError, match="Unsupported STORAGE_BACKEND"):
        create_storage_backend(tmp_path, backend="unknown")


def test_deployment_docs_exist_without_real_secrets():
    deploy_doc = (REPO_ROOT / "docs" / "deployment" / "PRODUCTION_DEPLOYMENT.md").read_text(encoding="utf-8")
    env_doc = (REPO_ROOT / "docs" / "deployment" / "PRODUCTION_ENVIRONMENT.md").read_text(encoding="utf-8")
    assert "Tailscale" in deploy_doc and "AWS Amplify" in deploy_doc and "GCS" in deploy_doc
    assert "NEXT_PUBLIC_API_BASE" in env_doc and "OLLAMA_BASE_URL" in env_doc
    assert "sk-" not in deploy_doc and "sk-" not in env_doc
