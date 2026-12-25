#!/usr/bin/env bash
# MONTA — PostgreSQL Backup & Restore Utility
# Usage:
#   ./scripts/backup_restore.sh backup [output_path]
#   ./scripts/backup_restore.sh restore <backup_path>
#   ./scripts/backup_restore.sh verify <backup_path>

set -euo pipefail

# Parse connection details from DATABASE_URL if provided, otherwise use PG* env vars / defaults
if [[ -n "${DATABASE_URL:-}" ]]; then
  CLEAN_URL="${DATABASE_URL/+asyncpg/}"
  CLEAN_URL="${CLEAN_URL/+psycopg/}"
  CLEAN_URL="${CLEAN_URL/+psycopg2/}"
  # Extract components using python3 if available, otherwise fall back to psql URI
  PG_CONN_URI="$CLEAN_URL"
else
  PGHOST="${PGHOST:-localhost}"
  PGPORT="${PGPORT:-5432}"
  PGUSER="${PGUSER:-monta_user}"
  if [[ "${APP_ENV:-development}" == "production" && -z "${PGPASSWORD:-}" ]]; then
    echo "ERROR: PGPASSWORD or DATABASE_URL must be set in production" >&2
    exit 1
  fi
  PGPASSWORD="${PGPASSWORD:-monta_pass}"
  PGDATABASE="${PGDATABASE:-monta}"
  export PGHOST PGPORT PGUSER PGPASSWORD PGDATABASE
  PG_CONN_URI=""
fi

sha256_file() {
  local target="$1"
  if command -v shasum >/dev/null 2>&1; then
    shasum -a 256 "$target" | awk '{print $1}'
  elif command -v sha256sum >/dev/null 2>&1; then
    sha256sum "$target" | awk '{print $1}'
  else
    echo "unavailable"
  fi
}

verify_backup() {
  local file="$1"
  if [[ ! -f "$file" ]]; then
    echo "ERROR: Backup file does not exist: $file" >&2
    return 1
  fi
  local size
  size=$(wc -c < "$file" | tr -d ' ')
  if [[ "$size" -eq 0 ]]; then
    echo "ERROR: Backup file is empty: $file" >&2
    return 1
  fi

  if [[ "$file" == *.dump || "$file" == *.bak || "$file" == *.pgdump ]]; then
    if ! pg_restore --list "$file" >/dev/null 2>&1; then
      echo "ERROR: pg_restore integrity check failed for custom dump: $file" >&2
      return 1
    fi
  else
    if ! grep -Eq "PostgreSQL database dump|CREATE TABLE|SET statement_timeout" "$file"; then
      echo "ERROR: SQL backup file does not contain expected PostgreSQL dump headers: $file" >&2
      return 1
    fi
  fi

  local digest
  digest=$(sha256_file "$file")
  echo "OK: Verified backup '$file' (${size} bytes, sha256=${digest})"
}

cmd_backup() {
  local timestamp
  timestamp=$(date -u +"%Y%m%dT%H%M%SZ")
  local output_file="${1:-./backups/monta_${timestamp}.sql}"
  mkdir -p "$(dirname "$output_file")"

  echo "Starting PostgreSQL backup to: $output_file"
  if [[ "$output_file" == *.dump || "$output_file" == *.bak || "$output_file" == *.pgdump ]]; then
    if [[ -n "$PG_CONN_URI" ]]; then
      pg_dump --format=custom --no-owner --no-acl --file="$output_file" "$PG_CONN_URI"
    else
      pg_dump --format=custom --no-owner --no-acl --file="$output_file" "$PGDATABASE"
    fi
  else
    if [[ -n "$PG_CONN_URI" ]]; then
      pg_dump --format=plain --no-owner --no-acl --file="$output_file" "$PG_CONN_URI"
    else
      pg_dump --format=plain --no-owner --no-acl --file="$output_file" "$PGDATABASE"
    fi
  fi

  verify_backup "$output_file"

  if [[ -n "${GCS_BACKUP_BUCKET:-}" ]]; then
    local gcs_dest="gs://${GCS_BACKUP_BUCKET#gs://}/postgres/$(basename "$output_file")"
    if command -v gcloud >/dev/null 2>&1; then
      echo "Uploading verified backup to ${gcs_dest}..."
      gcloud storage cp "$output_file" "$gcs_dest"
    elif command -v gsutil >/dev/null 2>&1; then
      echo "Uploading verified backup to ${gcs_dest}..."
      gsutil cp "$output_file" "$gcs_dest"
    else
      echo "WARNING: GCS_BACKUP_BUCKET is set but neither gcloud nor gsutil is installed." >&2
    fi
  fi
}

cmd_backup_qdrant() {
  local qdrant_url="${QDRANT_URL:-http://127.0.0.1:6333}"
  local collection="${QDRANT_COLLECTION:-monta_memory}"
  local headers=()
  if [[ -n "${QDRANT_API_KEY:-}" ]]; then
    headers+=(-H "api-key: ${QDRANT_API_KEY}")
  fi
  echo "Triggering Qdrant snapshot for collection '${collection}' at ${qdrant_url}..."
  curl -fsS -X POST "${headers[@]}" "${qdrant_url}/collections/${collection}/snapshots"
  echo ""
}

cmd_restore() {
  local input_file="${1:-}"
  if [[ -z "$input_file" ]]; then
    echo "ERROR: restore requires a backup file path" >&2
    exit 1
  fi

  verify_backup "$input_file"
  echo "Starting PostgreSQL restore from: $input_file"

  if [[ "$input_file" == *.dump || "$input_file" == *.bak || "$input_file" == *.pgdump ]]; then
    if [[ -n "$PG_CONN_URI" ]]; then
      pg_restore --clean --if-exists --no-owner --no-acl --dbname="$PG_CONN_URI" "$input_file"
    else
      pg_restore --clean --if-exists --no-owner --no-acl --dbname="$PGDATABASE" "$input_file"
    fi
  else
    if [[ -n "$PG_CONN_URI" ]]; then
      psql --set ON_ERROR_STOP=1 --dbname="$PG_CONN_URI" --file="$input_file"
    else
      psql --set ON_ERROR_STOP=1 --dbname="$PGDATABASE" --file="$input_file"
    fi
  fi

  # Post-restore sanity check
  local table_count
  if [[ -n "$PG_CONN_URI" ]]; then
    table_count=$(psql --tuples-only --no-align --dbname="$PG_CONN_URI" \
      -c "SELECT count(*) FROM information_schema.tables WHERE table_schema = 'public';")
  else
    table_count=$(psql --tuples-only --no-align --dbname="$PGDATABASE" \
      -c "SELECT count(*) FROM information_schema.tables WHERE table_schema = 'public';")
  fi
  echo "OK: Restore completed. Public tables present: ${table_count}"
}

usage() {
  cat <<EOF
Usage: $0 <command> [file]

Commands:
  backup [output_file]   Dump the MONTA PostgreSQL database (.sql or .dump) and verify integrity.
  backup-qdrant          Trigger a Qdrant collection snapshot via REST API.
  restore <input_file>   Verify and restore a MONTA PostgreSQL backup (.sql or .dump).
  verify <backup_file>   Verify a backup file is non-empty and structurally valid.
EOF
}

main() {
  local cmd="${1:-}"
  case "$cmd" in
    backup)
      shift
      cmd_backup "${1:-}"
      ;;
    backup-qdrant)
      shift
      cmd_backup_qdrant
      ;;
    restore)
      shift
      cmd_restore "${1:-}"
      ;;
    verify)
      shift
      verify_backup "${1:-}"
      ;;
    -h|--help|help|"")
      usage
      [[ -n "$cmd" ]] || exit 1
      ;;
    *)
      echo "ERROR: Unknown command '$cmd'" >&2
      usage
      exit 1
      ;;
  esac
}

main "$@"
