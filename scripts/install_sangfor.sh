#!/usr/bin/env bash
set -Eeuo pipefail

SCRIPT_DIR="$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")" >/dev/null 2>&1 && pwd)"
REPO_ROOT="$(cd -- "${SCRIPT_DIR}/.." >/dev/null 2>&1 && pwd)"

COMPOSE_FILE="${REPO_ROOT}/docker-compose-sangfor.yml"
DOCKERFILE="${REPO_ROOT}/Dockerfile_sangfor.yaml"
PROJECT_NAME="${HERMES_SANGFOR_PROJECT:-hermes-sangfor}"
AUTH_ENV_FILE="${HERMES_SANGFOR_DASHBOARD_ENV_FILE:-${HOME}/.hermes/sangfor-dashboard.env}"

usage() {
  cat <<'EOF'
Usage:
  scripts/install_sangfor.sh [deploy|build|up|restart|down|logs|ps|config]

Default:
  deploy    Build the Sangfor image from the current checkout, then recreate
            and start the local gateway + dashboard containers.

Environment overrides:
  HERMES_BUILD_PROXY      Build-time proxy. Defaults come from docker-compose-sangfor.yml.
  HERMES_RUNTIME_PROXY    Runtime proxy. Defaults come from docker-compose-sangfor.yml.
  HERMES_NO_PROXY         no_proxy/NO_PROXY override.
  HERMES_SANGFOR_PROJECT  Docker Compose project name. Default: hermes-sangfor.
  HERMES_SANGFOR_DASHBOARD_ENV_FILE
                          Dashboard auth env file. Default: ~/.hermes/sangfor-dashboard.env.

Examples:
  scripts/install_sangfor.sh
  HERMES_RUNTIME_PROXY=http://192.168.65.254:7890 scripts/install_sangfor.sh deploy
  scripts/install_sangfor.sh logs
EOF
}

die() {
  printf 'error: %s\n' "$*" >&2
  exit 1
}

compose() {
  if docker compose version >/dev/null 2>&1; then
    docker compose "$@"
  elif command -v docker-compose >/dev/null 2>&1; then
    docker-compose "$@"
  else
    die "Docker Compose is not available. Install Docker Desktop or docker compose."
  fi
}

require_files() {
  [[ -f "${DOCKERFILE}" ]] || die "missing ${DOCKERFILE}"
  [[ -f "${COMPOSE_FILE}" ]] || die "missing ${COMPOSE_FILE}"
}

compose_env_escape() {
  local value="$1"
  value="${value//\$/\$\$}"
  printf '%s' "${value}"
}

generate_token() {
  python3 - <<'PY'
import secrets
print(secrets.token_urlsafe(32))
PY
}

hash_dashboard_password() {
  local password="$1"
  PYTHONPATH="${REPO_ROOT}${PYTHONPATH:+:${PYTHONPATH}}" python3 - "${password}" <<'PY'
import sys
from plugins.dashboard_auth.basic import hash_password

print(hash_password(sys.argv[1]))
PY
}

ensure_dashboard_auth_env() {
  export HERMES_SANGFOR_DASHBOARD_ENV_FILE="${AUTH_ENV_FILE}"

  if [[ -f "${AUTH_ENV_FILE}" ]]; then
    grep -Eq '^HERMES_DASHBOARD_BASIC_AUTH_USERNAME=' "${AUTH_ENV_FILE}" \
      || die "${AUTH_ENV_FILE} exists but does not set HERMES_DASHBOARD_BASIC_AUTH_USERNAME"
    if ! grep -Eq '^HERMES_DASHBOARD_BASIC_AUTH_PASSWORD(_HASH)?=' "${AUTH_ENV_FILE}"; then
      die "${AUTH_ENV_FILE} exists but does not set HERMES_DASHBOARD_BASIC_AUTH_PASSWORD_HASH or HERMES_DASHBOARD_BASIC_AUTH_PASSWORD"
    fi
    return
  fi

  local username="${HERMES_DASHBOARD_BASIC_AUTH_USERNAME:-admin}"
  local password="${HERMES_DASHBOARD_BASIC_AUTH_PASSWORD:-}"
  local password_hash="${HERMES_DASHBOARD_BASIC_AUTH_PASSWORD_HASH:-}"
  local secret="${HERMES_DASHBOARD_BASIC_AUTH_SECRET:-}"
  local generated_password=0

  if [[ -z "${password}" && -z "${password_hash}" ]]; then
    password="$(generate_token)"
    generated_password=1
  fi
  if [[ -z "${password_hash}" ]]; then
    password_hash="$(hash_dashboard_password "${password}")"
  fi
  if [[ -z "${secret}" ]]; then
    secret="$(generate_token)"
  fi

  local tmp="${AUTH_ENV_FILE}.tmp.$$"
  umask 077
  {
    printf 'HERMES_DASHBOARD_BASIC_AUTH_USERNAME=%s\n' "$(compose_env_escape "${username}")"
    printf 'HERMES_DASHBOARD_BASIC_AUTH_PASSWORD_HASH=%s\n' "$(compose_env_escape "${password_hash}")"
    printf 'HERMES_DASHBOARD_BASIC_AUTH_SECRET=%s\n' "$(compose_env_escape "${secret}")"
    printf 'HERMES_DASHBOARD_BASIC_AUTH_TTL_SECONDS=%s\n' "${HERMES_DASHBOARD_BASIC_AUTH_TTL_SECONDS:-43200}"
  } > "${tmp}"
  mv "${tmp}" "${AUTH_ENV_FILE}"
  chmod 600 "${AUTH_ENV_FILE}"

  printf 'Created dashboard auth env: %s\n' "${AUTH_ENV_FILE}"
  printf 'Dashboard username: %s\n' "${username}"
  if [[ "${generated_password}" == "1" ]]; then
    printf 'Dashboard initial password: %s\n' "${password}"
    printf 'Save this password now; only its hash was written to the env file.\n'
  fi
}

prepare_env() {
  export HERMES_UID="${HERMES_UID:-$(id -u)}"
  export HERMES_GID="${HERMES_GID:-$(id -g)}"
  mkdir -p "${HOME}/.hermes"
  ensure_dashboard_auth_env
}

run_compose() {
  compose --project-name "${PROJECT_NAME}" --file "${COMPOSE_FILE}" "$@"
}

deploy() {
  require_files
  prepare_env
  cd "${REPO_ROOT}"

  printf 'Using Dockerfile: %s\n' "${DOCKERFILE}"
  printf 'Using compose:    %s\n' "${COMPOSE_FILE}"
  printf 'Compose project:  %s\n' "${PROJECT_NAME}"
  printf 'Hermes home:      %s\n' "${HOME}/.hermes"
  printf 'Dashboard auth:   %s\n' "${AUTH_ENV_FILE}"

  run_compose build
  run_compose up -d --force-recreate --remove-orphans

  printf '\nSangfor Hermes stack is starting.\n'
  printf 'Dashboard: http://127.0.0.1:9119\n'
  printf 'Status:    scripts/install_sangfor.sh ps\n'
  printf 'Logs:      scripts/install_sangfor.sh logs\n'
}

cmd="${1:-deploy}"
case "${cmd}" in
  deploy|install)
    deploy
    ;;
  build)
    require_files
    prepare_env
    cd "${REPO_ROOT}"
    run_compose build
    ;;
  up)
    require_files
    prepare_env
    cd "${REPO_ROOT}"
    run_compose up -d --force-recreate --remove-orphans
    ;;
  restart)
    require_files
    prepare_env
    cd "${REPO_ROOT}"
    run_compose up -d --build --force-recreate --remove-orphans
    ;;
  down)
    require_files
    prepare_env
    cd "${REPO_ROOT}"
    run_compose down --remove-orphans
    ;;
  logs)
    require_files
    prepare_env
    cd "${REPO_ROOT}"
    run_compose logs -f --tail=200
    ;;
  ps|status)
    require_files
    prepare_env
    cd "${REPO_ROOT}"
    run_compose ps
    ;;
  config)
    require_files
    prepare_env
    cd "${REPO_ROOT}"
    run_compose config
    ;;
  help|-h|--help)
    usage
    ;;
  *)
    usage >&2
    die "unknown command: ${cmd}"
    ;;
esac
