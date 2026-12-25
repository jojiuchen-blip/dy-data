#!/usr/bin/env bash
set -Eeuo pipefail

TARGET_SHA="${1:-origin/main}"
APP_DIR="${APP_DIR:-/opt/dy-dashboard/repo}"
ENV_FILE="${ENV_FILE:-/opt/dy-dashboard/env/production.env}"
COMPOSE_FILE="${COMPOSE_FILE:-deploy/compose.yaml}"
HEALTH_URL="${HEALTH_URL:-http://127.0.0.1:8080}"
START_WORKER="${TENCENT_START_WORKER:-false}"
LOG_DIR="${LOG_DIR:-/opt/dy-dashboard/logs}"
BACKUP_DIR="${BACKUP_DIR:-$LOG_DIR/backups}"
BACKUP_RETENTION_SCRIPT="${BACKUP_RETENTION_SCRIPT:-$APP_DIR/scripts/backup_retention.py}"
BACKUP_PG_RESTORE_BIN="${BACKUP_PG_RESTORE_BIN:-}"
BACKUP_MIN_FREE_BYTES="${BACKUP_MIN_FREE_BYTES:-10737418240}"
BACKUP_MIN_FREE_PERCENT="${BACKUP_MIN_FREE_PERCENT:-15}"
BACKUP_SIZE_SAFETY_PERCENT="${BACKUP_SIZE_SAFETY_PERCENT:-150}"
PUBLICATION_WARM_TIMEOUT_SECONDS="${PUBLICATION_WARM_TIMEOUT_SECONDS:-600}"
PYTHON_BIN="${PYTHON_BIN:-python3}"
SKIP_GIT_SYNC="${SKIP_GIT_SYNC:-false}"
DEPLOY_PRUNE_BUILD_CACHE_AFTER_BUILD="${DEPLOY_PRUNE_BUILD_CACHE_AFTER_BUILD-false}"
APT_MIRROR="${APT_MIRROR:-http://mirrors.tencentyun.com}"
DY_WEB_BASE_URL="${DY_WEB_BASE_URL:-}"
export APT_MIRROR DY_WEB_BASE_URL
previous_publication_image_id=""
previous_publication_image_ref=""
publication_worker_replaced=false
api_replaced=false

compose() {
  sudo APT_MIRROR="$APT_MIRROR" DY_WEB_BASE_URL="$DY_WEB_BASE_URL" docker compose --env-file "$ENV_FILE" -f "$COMPOSE_FILE" "$@"
}

log() {
  printf '%s %s\n' "$(date -u +%Y-%m-%dT%H:%M:%SZ)" "$*"
}

prune_build_cache_after_build() {
  case "$DEPLOY_PRUNE_BUILD_CACHE_AFTER_BUILD" in
    false) return 0 ;;
    true) ;;
    *) log "DEPLOY_PRUNE_BUILD_CACHE_AFTER_BUILD must be true or false"; return 1 ;;
  esac
  # Opt-in only: clear dangling build cache after images are complete. This
  # does not prune images, containers or volumes; the capacity gate still
  # decides whether enough disk space was actually recovered.
  log "pruning dangling build cache after successful image builds"
  sudo docker builder prune --force
  log "build cache cleanup complete; backup capacity gate remains required"
}

ensure_env_value() {
  local key="$1"
  local value="$2"
  if grep -q "^${key}=" "$ENV_FILE"; then
    sudo sed -i "s|^${key}=.*$|${key}=${value}|" "$ENV_FILE"
  else
    printf '%s=%s\n' "$key" "$value" | sudo tee -a "$ENV_FILE" >/dev/null
  fi
}

backup_environment_file() {
  local backup_stamp
  local backup_file
  backup_stamp="$(date -u +%Y%m%dT%H%M%SZ)"
  backup_file="$BACKUP_DIR/pre-production-cutover-$backup_stamp.env"
  mkdir -p "$BACKUP_DIR"
  sudo cp "$ENV_FILE" "$backup_file"
  sudo chmod 600 "$backup_file"
  log "environment backup complete path=$backup_file"
}

backup_running_images() {
  # Record and tag the images the running containers actually use before any
  # build replaces them.  Local builds publish no RepoDigests, so the full
  # immutable .Image id from docker inspect is the rollback anchor: it is the
  # only identifier this repo can later reference with `docker image tag`.
  # A single stamp keeps the rollback tags and the manifest consistent.
  #
  # Rollback is a release gate, so identification is fail-closed for containers
  # that exist: if a running container's inspect or tag step fails, the deploy
  # stops before any build.  An absent container is not an error - first deploys,
  # recovery and the START_WORKER=false layout legitimately have none - and is
  # recorded as no-container so the manifest still describes what was seen.
  local stamp
  local manifest
  local tmp_manifest
  local service
  local container_id
  local configured_ref
  local image_id
  local tagged_id
  local state
  local recorded=0
  stamp="$(date -u +%Y%m%dT%H%M%SZ)"
  manifest="$BACKUP_DIR/images-$stamp.manifest"
  tmp_manifest="$manifest.partial"
  mkdir -p "$BACKUP_DIR"
  if sudo test -e "$manifest" || sudo test -e "$tmp_manifest"; then
    log "image backup manifest already exists; refusing to overwrite path=$manifest"
    return 1
  fi
  sudo tee "$tmp_manifest" >/dev/null <<EOF
# pre-deploy running images stamp=$stamp target_sha=${TARGET_SHA:-<unset>}
# service|configured_ref|full_image_id|rollback_tag|state
EOF
  for service in api migrate worker publication-worker web browser ops-agent proxy postgres; do
    if ! container_id="$(compose ps -q "$service" 2>/dev/null)"; then
      # A failed query is not the same as an absent container: the image the
      # running container uses cannot be identified, so the deploy must stop.
      log "cannot query the running container; refusing to deploy service=$service"
      sudo rm -f "$tmp_manifest"
      return 1
    fi
    if [ -z "$container_id" ]; then
      printf '%s|-|-|-|no-container\n' "$service" | sudo tee -a "$tmp_manifest" >/dev/null
      continue
    fi
    if ! image_id="$(sudo docker inspect -f '{{.Image}}' "$container_id" 2>/dev/null)"; then
      log "cannot read the immutable image id; refusing to deploy service=$service container=$container_id"
      sudo rm -f "$tmp_manifest"
      return 1
    fi
    if ! configured_ref="$(sudo docker inspect -f '{{.Config.Image}}' "$container_id" 2>/dev/null)"; then
      log "cannot read the configured image ref; refusing to deploy service=$service container=$container_id"
      sudo rm -f "$tmp_manifest"
      return 1
    fi
    if ! state="$(sudo docker inspect -f '{{if .State.Health}}{{.State.Health.Status}}{{else}}{{.State.Status}}{{end}}' "$container_id" 2>/dev/null)"; then
      log "cannot read the container state; refusing to deploy service=$service container=$container_id"
      sudo rm -f "$tmp_manifest"
      return 1
    fi
    if [ -z "$image_id" ]; then
      log "empty immutable image id; refusing to deploy service=$service container=$container_id"
      sudo rm -f "$tmp_manifest"
      return 1
    fi
    if [ "$service" = "publication-worker" ]; then
      previous_publication_image_id="$image_id"
      previous_publication_image_ref="$configured_ref"
    fi
    if ! sudo docker image tag "$image_id" "dy-dashboard-rollback:$stamp-$service" >/dev/null 2>&1; then
      log "cannot tag the running image for rollback; refusing to deploy service=$service image=$image_id"
      sudo rm -f "$tmp_manifest"
      return 1
    fi
    # Verify the alias really resolves to the same immutable id before it is
    # written down as a rollback path.
    if ! tagged_id="$(sudo docker image inspect -f '{{.Id}}' "dy-dashboard-rollback:$stamp-$service" 2>/dev/null)"; then
      log "cannot verify the rollback tag; refusing to deploy service=$service"
      sudo rm -f "$tmp_manifest"
      return 1
    fi
    if [ "$tagged_id" != "$image_id" ]; then
      log "rollback tag does not match the running image id; refusing to deploy service=$service"
      sudo rm -f "$tmp_manifest"
      return 1
    fi
    printf '%s|%s|%s|%s|%s\n' \
      "$service" \
      "$configured_ref" \
      "$image_id" \
      "dy-dashboard-rollback:$stamp-$service" \
      "$state" | sudo tee -a "$tmp_manifest" >/dev/null
    recorded=$((recorded + 1))
  done
  sudo chmod 600 "$tmp_manifest"
  sudo mv "$tmp_manifest" "$manifest"
  last_image_backup_stamp="$stamp"
  log "running image backup complete stamp=$stamp recorded=$recorded manifest=$manifest"
}

fetch_origin() {
  for attempt in 1 2 3 4 5; do
    if git -c http.version=HTTP/1.1 fetch --prune origin; then
      return 0
    fi
    log "git fetch failed on attempt=$attempt; retrying"
    sleep $((attempt * 5))
  done
  log "git fetch failed after retries"
  return 1
}

check_production_migration_lineage() {
  local has_version_table
  local current_revision

  has_version_table="$(
    compose exec -T postgres sh -c \
      'psql -v ON_ERROR_STOP=1 -U "$POSTGRES_USER" -d "$POSTGRES_DB" -Atc "SELECT to_regclass('\''public.alembic_version'\'')"'
  )"
  has_version_table="${has_version_table//$'\r'/}"
  if [ -z "$has_version_table" ]; then
    log "production database has no alembic_version table; allowing base migration"
    return 0
  fi

  current_revision="$(
    compose exec -T postgres sh -c \
      'psql -v ON_ERROR_STOP=1 -U "$POSTGRES_USER" -d "$POSTGRES_DB" -Atc "SELECT version_num FROM alembic_version"'
  )"
  current_revision="${current_revision//$'\r'/}"
  if [ -z "$current_revision" ]; then
    log "production alembic_version is empty"
    return 1
  fi
  case "$current_revision" in
    *[!A-Za-z0-9_]*)
      log "production alembic revision contains unexpected characters"
      return 1
      ;;
  esac

  log "production alembic revision=$current_revision"
  if compose run --rm --no-deps migrate alembic show "$current_revision" >/dev/null 2>&1; then
    log "target source contains production revision=$current_revision"
    return 0
  fi

  log "target source is missing production revision=$current_revision"
  log "attempting read-only recovery from the currently running API container"
  if compose exec -T api sh -c '
    set -eu
    revision="$1"
    files="$(grep -RIl --include="*.py" -- "$revision" /app/alembic/versions || true)"
    [ -n "$files" ] || exit 1
    for file in $files; do
      printf "migration-source-begin path=%s revision=%s\n" "$file" "$revision"
      cat "$file"
      printf "\nmigration-source-end path=%s revision=%s\n" "$file" "$revision"
    done
  ' sh "$current_revision"; then
    log "recovered migration source evidence for revision=$current_revision"
  else
    log "current API container does not contain revision=$current_revision"
  fi
  log "blocking deployment before alembic upgrade; restore the migration lineage first"
  return 1
}

validate_compose_config() {
  config_file="$(mktemp)"
  if ! compose config > "$config_file"; then
    rm -f "$config_file"
    return 1
  fi
  if grep -q "CHANGE_ME_" "$config_file"; then
    rm -f "$config_file"
    log "deployment configuration still contains CHANGE_ME placeholders"
    return 1
  fi
  rm -f "$config_file"
}

backup_validator_command() {
  printf 'sudo APT_MIRROR=%q DY_WEB_BASE_URL=%q docker compose --env-file %q -f %q exec -T postgres pg_restore' \
    "$APT_MIRROR" "$DY_WEB_BASE_URL" "$ENV_FILE" "$COMPOSE_FILE"
}

check_backup_validator() {
  if [ -n "$BACKUP_PG_RESTORE_BIN" ]; then
    if ! command -v "$BACKUP_PG_RESTORE_BIN" >/dev/null 2>&1; then
      log "database backup validator is unavailable: $BACKUP_PG_RESTORE_BIN"
      return 1
    fi
    if ! "$BACKUP_PG_RESTORE_BIN" --version >/dev/null; then
      log "database backup validator preflight failed: $BACKUP_PG_RESTORE_BIN"
      return 1
    fi
    log "database backup validator=explicit path=$BACKUP_PG_RESTORE_BIN"
    return 0
  fi

  if ! compose exec -T postgres pg_restore --version >/dev/null; then
    log "database backup validator preflight failed inside compose postgres service"
    return 1
  fi
  log "database backup validator=compose service=postgres"
}

validate_backup_path() {
  local backup_file="$1"
  if [ -n "$BACKUP_PG_RESTORE_BIN" ]; then
    "$BACKUP_PG_RESTORE_BIN" --list "$backup_file" >/dev/null
    return
  fi
  compose exec -T postgres pg_restore --list < "$backup_file" >/dev/null
}

latest_ordinary_backup_path() {
  local candidate
  local candidate_name
  local latest_path=""
  local latest_name=""
  for candidate in "$BACKUP_DIR"/pre-migrate-*.dump; do
    [ -e "$candidate" ] || continue
    [ -L "$candidate" ] && continue
    candidate_name="${candidate##*/}"
    if [[ "$candidate_name" =~ ^pre-migrate-[0-9]{8}T[0-9]{6}Z\.dump$ ]] \
      && { [ -z "$latest_name" ] || [[ "$candidate_name" > "$latest_name" ]]; }; then
      latest_path="$candidate"
      latest_name="$candidate_name"
    fi
  done
  printf '%s' "$latest_path"
}

file_size_bytes() {
  stat -c '%s' -- "$1" 2>/dev/null || stat -f '%z' -- "$1" 2>/dev/null
}

check_backup_capacity() {
  local total_kib
  local used_kib
  local available_kib
  local available_bytes
  local available_percent
  local latest_backup
  local latest_backup_size=0
  local estimated_backup_bytes
  local required_free_bytes

  mkdir -p "$BACKUP_DIR"

  case "$BACKUP_MIN_FREE_BYTES" in
    ''|*[!0-9]*)
      log "invalid BACKUP_MIN_FREE_BYTES=$BACKUP_MIN_FREE_BYTES"
      return 1
      ;;
  esac
  case "$BACKUP_MIN_FREE_PERCENT" in
    ''|*[!0-9]*)
      log "invalid BACKUP_MIN_FREE_PERCENT=$BACKUP_MIN_FREE_PERCENT"
      return 1
      ;;
  esac
  case "$BACKUP_SIZE_SAFETY_PERCENT" in
    ''|*[!0-9]*)
      log "invalid BACKUP_SIZE_SAFETY_PERCENT=$BACKUP_SIZE_SAFETY_PERCENT"
      return 1
      ;;
  esac

  read -r total_kib used_kib available_kib < <(
    df -Pk "$BACKUP_DIR" | awk 'NR == 2 { print $2, $3, $4 }'
  )
  case "${total_kib:-}:${used_kib:-}:${available_kib:-}" in
    ''|*[^0-9:]*|*:*:*:*)
      log "unable to read filesystem capacity for backup directory=$BACKUP_DIR"
      return 1
      ;;
  esac
  if [ "${total_kib:-0}" -le 0 ]; then
    log "filesystem capacity is invalid for backup directory=$BACKUP_DIR"
    return 1
  fi
  available_bytes=$((available_kib * 1024))
  available_percent=$((available_kib * 100 / total_kib))
  latest_backup="$(latest_ordinary_backup_path)"
  if [ -n "$latest_backup" ]; then
    if ! validate_backup_path "$latest_backup"; then
      log "backup capacity gate blocked: latest ordinary backup failed validation path=$latest_backup"
      return 1
    fi
    latest_backup_size="$(file_size_bytes "$latest_backup")"
    case "$latest_backup_size" in
      ''|*[!0-9]*)
        log "backup capacity gate blocked: unable to read latest backup size path=$latest_backup"
        return 1
        ;;
    esac
  fi
  estimated_backup_bytes=$((latest_backup_size * BACKUP_SIZE_SAFETY_PERCENT / 100))
  required_free_bytes=$((BACKUP_MIN_FREE_BYTES + estimated_backup_bytes))
  log "backup capacity available_bytes=$available_bytes available_percent=$available_percent estimated_next_backup_bytes=$estimated_backup_bytes required_free_bytes=$required_free_bytes"
  if [ "$available_bytes" -lt "$required_free_bytes" ]; then
    log "backup capacity gate blocked: available bytes below reserve plus estimated next backup"
    return 1
  fi
  if [ "$available_percent" -lt "$BACKUP_MIN_FREE_PERCENT" ]; then
    log "backup capacity gate blocked: available percent below BACKUP_MIN_FREE_PERCENT"
    return 1
  fi
}

backup_database() (
  local backup_stamp
  local backup_file
  local partial_file
  umask 077
  backup_stamp="$(date -u +%Y%m%dT%H%M%SZ)"
  backup_file="$BACKUP_DIR/pre-migrate-$backup_stamp.dump"
  partial_file="$backup_file.partial"
  mkdir -p "$BACKUP_DIR"
  if [ -e "$partial_file" ] || [ -e "$backup_file" ]; then
    log "refusing to overwrite existing backup path=$backup_file"
    return 1
  fi
  if ! compose exec -T postgres sh -c \
    'pg_dump --username "$POSTGRES_USER" --dbname "$POSTGRES_DB" --format=custom' \
    > "$partial_file"; then
    rm -f -- "$partial_file"
    return 1
  fi
  if ! test -s "$partial_file"; then
    rm -f -- "$partial_file"
    log "database backup is empty path=$partial_file"
    return 1
  fi
  if ! validate_backup_path "$partial_file"; then
    rm -f -- "$partial_file"
    log "database backup validation failed path=$partial_file"
    return 1
  fi
  mv -- "$partial_file" "$backup_file"
  test -s "$backup_file"
  chmod 600 "$backup_file"
  log "database backup complete path=$backup_file"
)

run_backup_retention() {
  local retention_report
  local validator_args=()
  retention_report="$BACKUP_DIR/backup-retention-$(date -u +%Y%m%dT%H%M%SZ).json"
  if [ ! -f "$BACKUP_RETENTION_SCRIPT" ]; then
    log "backup retention script is missing: $BACKUP_RETENTION_SCRIPT"
    return 1
  fi
  if [ -n "$BACKUP_PG_RESTORE_BIN" ]; then
    validator_args=(--pg-restore "$BACKUP_PG_RESTORE_BIN")
  else
    validator_args=(--validator-command "$(backup_validator_command)")
  fi
  "$PYTHON_BIN" "$BACKUP_RETENTION_SCRIPT" \
    --backup-dir "$BACKUP_DIR" \
    --apply \
    "${validator_args[@]}" \
    --report-file "$retention_report"
  log "database backup retention complete report=$retention_report"
}

wait_for_healthy_service() {
  local service="$1"
  local container_id
  local status

  for attempt in $(seq 1 30); do
    container_id="$(compose ps -q "$service")"
    if [ -n "$container_id" ]; then
      status="$(
        sudo docker inspect \
          --format '{{if .State.Health}}{{.State.Health.Status}}{{else}}{{.State.Status}}{{end}}' \
          "$container_id" 2>/dev/null || true
      )"
      if [ "$status" = "healthy" ]; then
        return 0
      fi
      if [ "$status" = "exited" ] || [ "$status" = "dead" ]; then
        break
      fi
    fi
    sleep 2
  done

  log "$service failed to become healthy status=${status:-missing}"
  compose logs --tail=80 "$service" || true
  return 1
}

warm_dashboard_publications() {
  local module
  local container_name
  local warm_stamp
  local warm_timeout="$PUBLICATION_WARM_TIMEOUT_SECONDS"
  case "$warm_timeout" in
    ''|*[!0-9]*) log "invalid publication warm timeout"; return 1 ;;
  esac
  if [ "$warm_timeout" -lt 30 ] || [ "$warm_timeout" -gt 900 ]; then
    log "publication warm timeout must be between 30 and 900 seconds"
    return 1
  fi
  if ! command -v timeout >/dev/null 2>&1; then
    log "publication warmup requires GNU timeout; existing API is retained"
    return 1
  fi
  warm_stamp="$(date -u +%Y%m%dT%H%M%SZ)-$$"
  for module in douyin-ranking sales clue-overview settlement finance; do
    container_name="dy-publication-warm-$warm_stamp-$module"
    log "warming complete dashboard publication module=$module timeout_seconds=$warm_timeout"
    if ! timeout --signal=TERM --kill-after=15s "$warm_timeout" \
      sudo APT_MIRROR="$APT_MIRROR" DY_WEB_BASE_URL="$DY_WEB_BASE_URL" \
      docker compose --env-file "$ENV_FILE" -f "$COMPOSE_FILE" \
      run --rm --no-deps --name "$container_name" publication-worker \
      python -m apps.worker.dashboard_publications --once --require-ready --module "$module" \
      --ready-wait-seconds "$warm_timeout"; then
      # Killing docker compose alone does not guarantee its one-off container
      # exits. Remove precisely this disposable build, releasing DB locks too.
      sudo docker rm -f "$container_name" >/dev/null 2>&1 || true
      log "publication warmup failed module=$module; existing API and business worker are retained"
      return 1
    fi
  done
  if ! timeout --signal=TERM --kill-after=15s "$warm_timeout" \
    sudo APT_MIRROR="$APT_MIRROR" DY_WEB_BASE_URL="$DY_WEB_BASE_URL" \
    docker compose --env-file "$ENV_FILE" -f "$COMPOSE_FILE" \
    run --rm --no-deps --name "dy-publication-ready-$warm_stamp" publication-worker \
    python -m apps.worker.dashboard_publications --check-ready; then
    sudo docker rm -f "dy-publication-ready-$warm_stamp" >/dev/null 2>&1 || true
    log "publication readiness gate failed; existing API and business worker are retained"
    return 1
  fi
}

restore_publication_worker_before_api() {
  # Warmup does not replace API containers. If starting the new publisher then
  # fails, restore its exact previous image (or stop a first-time publisher).
  # Database rollback is deliberately not automatic: completed/pinned facts
  # and the additive migration remain intact.
  if [ "${api_replaced:-false}" = "true" ] || [ "${publication_worker_replaced:-false}" != "true" ]; then
    return 0
  fi
  if [ -n "${previous_publication_image_id:-}" ]; then
    local restore_file
    local restored=false
    log "restoring previous publication-worker image before API cutover"
    if [[ ! "$previous_publication_image_id" =~ ^sha256:[0-9a-f]{64}$ ]]; then
      log "publication-worker rollback image id is invalid"
      return 1
    fi
    restore_file="$(mktemp)"
    printf 'services:\n  publication-worker:\n    image: "%s"\n' "$previous_publication_image_id" > "$restore_file"
    # Override only this service, without retagging the shared WORKER_IMAGE
    # reference used by the still-running business worker.
    if compose -f "$restore_file" up -d --no-deps --no-build --force-recreate publication-worker; then
      restored=true
    fi
    rm -f -- "$restore_file"
    [ "$restored" = "true" ]
  else
    log "stopping first-time publication-worker before API cutover"
    compose stop publication-worker
  fi
}

on_error() {
  status=$?
  trap - ERR
  log "deployment failed with status=$status"
  restore_publication_worker_before_api || log "publication-worker restore failed; use recorded immutable image manifest"
  compose ps -a || true
  compose logs --tail=80 api web proxy ops-agent worker publication-worker || true
  exit "$status"
}

trap on_error ERR

cd "$APP_DIR"
mkdir -p "$LOG_DIR"

if [ ! -f "$ENV_FILE" ]; then
  log "missing env file: $ENV_FILE"
  exit 1
fi

if [ "$START_WORKER" != "true" ]; then
  log "deployment blocked: TENCENT_START_WORKER must be exactly true"
  exit 1
fi

if [ "$SKIP_GIT_SYNC" != "true" ] && (! git diff --quiet || ! git diff --cached --quiet); then
  dirty_stamp="$(date -u +%Y%m%dT%H%M%SZ)"
  log "server worktree has local changes; saving diff before reset"
  git status --short > "$LOG_DIR/pre-deploy-dirty-$dirty_stamp.status"
  git diff > "$LOG_DIR/pre-deploy-dirty-$dirty_stamp.patch"
fi

if [ "$SKIP_GIT_SYNC" = "true" ]; then
  log "skipping git sync because SKIP_GIT_SYNC=true"
else
  log "fetching target $TARGET_SHA"
  fetch_origin
  git checkout main
  git reset --hard "$TARGET_SHA"
fi

log "pinning Agent runtime to production"
backup_environment_file
ensure_env_value "DY_AGENT_ENVIRONMENT" "production"

log "validating compose configuration"
log "using apt mirror $APT_MIRROR"
validate_compose_config

# Inspect the resolved services, never log Compose secrets. Do this before migrations.
desktop_enabled="$(compose config --format json | "$PYTHON_BIN" scripts/ops/verify_laike_access.py)"
if grep -Fxq 'DY_DESKTOP_ACCESS=1' "$ENV_FILE" && [ "$desktop_enabled" != "1" ]; then
  log "deployment blocked: enabled desktop missing from Compose"
  exit 1
fi

log "recording running images before any build"
backup_running_images

log "building images"
compose build --progress=plain api web browser worker ops-agent publication-worker

prune_build_cache_after_build

log "starting postgres"
compose up -d postgres
wait_for_healthy_service postgres

log "preparing read-only PostgreSQL filesystem capacity probe"
postgres_container_id="$(compose ps -q postgres)"
probe_source="$(sudo "$PYTHON_BIN" "$APP_DIR/scripts/prepare_postgres_capacity_probe.py" --container-id "$postgres_container_id")"
ensure_env_value "SETTLEMENT_COMPACTION_DISK_PROBE_SOURCE" "$probe_source"
validate_compose_config

log "checking production migration lineage"
check_production_migration_lineage

log "backing up postgres before migrations"
check_backup_validator
check_backup_capacity
backup_database
run_backup_retention

log "running migrations"
compose run --rm migrate

log "checking unresolved statement snapshot migration exceptions"
unresolved_snapshot_exceptions="$(
  compose exec -T postgres sh -c \
    'psql --username "$POSTGRES_USER" --dbname "$POSTGRES_DB" --tuples-only --no-align --command="SELECT (SELECT COUNT(*) FROM settlement_statement_snapshot_migration_exception WHERE resolved_at IS NULL) + (SELECT COUNT(*) FROM settlement_statement_entry_snapshot_migration_exception WHERE resolved_at IS NULL);"' \
    | tr -d '[:space:]'
)"
case "$unresolved_snapshot_exceptions" in
  ''|*[!0-9]*)
    log "deployment blocked because snapshot exception gate returned an invalid count"
    exit 1
    ;;
esac
if [ "$unresolved_snapshot_exceptions" -ne 0 ]; then
  log "deployment blocked by unresolved statement snapshot migration exceptions count=$unresolved_snapshot_exceptions"
  exit 1
fi

# Do not replace the old API until every new analytical read model is usable.
# Active legacy work may defer a first publication; fail safely, never bypass
# writer locks or force-publish a partially materialized source.
# Exclude the old publisher while candidate heads are prepared. Its old
# contract fingerprint would otherwise allow it to replace a freshly warmed
# head. On a warmup failure the existing error trap restores its exact image.
if [ -n "$previous_publication_image_id" ]; then
  publication_worker_replaced=true
  log "stopping previous publication worker before candidate warmup"
  compose stop --timeout 25 publication-worker
fi
log "warming dashboard publications before API replacement"
warm_dashboard_publications

log "starting independent publication worker before API replacement"
publication_worker_replaced=true
compose up -d --no-deps --force-recreate publication-worker
wait_for_healthy_service publication-worker
if ! timeout --signal=TERM --kill-after=15s "$PUBLICATION_WARM_TIMEOUT_SECONDS" \
  sudo APT_MIRROR="$APT_MIRROR" DY_WEB_BASE_URL="$DY_WEB_BASE_URL" \
  docker compose --env-file "$ENV_FILE" -f "$COMPOSE_FILE" \
  exec -T publication-worker python -m apps.worker.dashboard_publications --check-ready; then
  log "running publication worker failed its read-only readiness check"
  false
fi

log "restarting API before worker claim recovery"
api_replaced=true
compose up -d --no-deps --force-recreate api
wait_for_healthy_service api

log "starting runtime support services"
compose up -d --no-deps web browser ops-agent

log "waiting for ops-agent health"
wait_for_healthy_service ops-agent

log "starting required worker"
compose up -d --no-deps --force-recreate worker
if ! compose ps --status running --services | grep -qx "worker"; then
  log "worker failed to reach running state"
  exit 1
fi
if ! compose exec -T worker sh -c 'tr "\000" " " </proc/1/cmdline | grep -Fq "apps.worker.scheduler"'; then
  log "worker scheduler process check failed"
  exit 1
fi
if ! compose exec -T worker python -c 'from sqlalchemy import text; from apps.api.dy_api.db import get_session_factory; from apps.worker.queued_jobs import process_queued_finance_dispute_detections, process_queued_settlement_rebuilds; factory = get_session_factory(); assert factory is not None; session = factory(); assert session.execute(text("SELECT 1")).scalar_one() == 1; session.close(); assert callable(process_queued_finance_dispute_detections); assert callable(process_queued_settlement_rebuilds)'; then
  log "worker queue runtime or database connectivity check failed"
  exit 1
fi
log "worker queue runtime smoke passed"

log "recreating proxy so nginx resolves fresh upstream container addresses"
compose up -d --no-deps --force-recreate proxy

log "running smoke checks"
expected_mcp_url="${DY_WEB_BASE_URL%/}/mcp"
for attempt in $(seq 1 30); do
  if curl --fail --silent --show-error "$HEALTH_URL/" >/dev/null; then
    auth_status="$(curl --silent --show-error --output /dev/null --write-out "%{http_code}" "$HEALTH_URL/api/v1/auth/me")"
    cli_start_status="$(curl --silent --show-error --output /dev/null --write-out "%{http_code}" --request POST "$HEALTH_URL/api/v1/auth/cli/device/start")"
    oauth_status="$(curl --silent --show-error --output /dev/null --write-out "%{http_code}" "$HEALTH_URL/.well-known/oauth-authorization-server")"
    protected_resource_status="$(curl --silent --show-error --output /dev/null --write-out "%{http_code}" "$HEALTH_URL/.well-known/oauth-protected-resource/mcp")"
    agent_doc_status="$(curl --silent --show-error --output /dev/null --write-out "%{http_code}" "$HEALTH_URL/agent.md")"
    mcp_status="$(curl --silent --show-error --output /dev/null --write-out "%{http_code}" --request POST --header "Content-Type: application/json" --data '{"jsonrpc":"2.0","id":1,"method":"initialize","params":{}}' "$HEALTH_URL/mcp")"
    if agent_manifest="$(curl --fail --silent --show-error "$HEALTH_URL/.well-known/dydata-agent.json")" \
      && [ "$auth_status" = "401" ] \
      && [ "$cli_start_status" = "200" ] \
      && [ "$oauth_status" = "200" ] \
      && [ "$protected_resource_status" = "200" ] \
      && [ "$agent_doc_status" = "200" ] \
      && [ "$mcp_status" = "401" ] \
      && printf '%s' "$agent_manifest" | grep -Fq '"environment":"production"' \
      && printf '%s' "$agent_manifest" | grep -Fq "\"url\":\"$expected_mcp_url\""; then
      break
    fi
  fi
  if [ "$attempt" = "30" ]; then
    log "smoke checks failed after $attempt attempts"
    exit 1
  fi
  sleep 2
done

log "checking login monitor dependencies"
compose exec -T worker python -B -c 'from apps.worker.browser_exports.active_marker import LOGIN_PROBE_TARGET, login_probe_target; from apps.worker.browser_exports.login_probe import check_login; from apps.worker.browser_exports.backend_aweme import _can_reuse_page'
compose exec -T publication-worker python -B -c 'from apps.worker.priority_scheduler import priority_day_states'
if [ "$desktop_enabled" = "1" ]; then
  log "checking private desktop channel and dashboard entry"
  wait_for_healthy_service browser
  compose exec -T api sh -ec 'test "$DY_DESKTOP_ACCESS" = 1 && test -S /run/dy-desktop/view.sock'
  "$PYTHON_BIN" scripts/ops/verify_laike_access.py --url "$HEALTH_URL"
fi

if [ "$SKIP_GIT_SYNC" = "true" ]; then
  deployed_sha="$TARGET_SHA"
else
  deployed_sha="$(git rev-parse HEAD)"
fi
sudo tee "$LOG_DIR/last-deploy.json" >/dev/null <<JSON
{"ts":"$(date -u +%Y-%m-%dT%H:%M:%SZ)","sha":"$deployed_sha","environment":"production","worker_started":true}
JSON

log "deployment complete sha=$deployed_sha"
compose ps -a
