#!/usr/bin/env bash
# Local adapter for the standard exact-revision CI startup contract.
# Product execution in CI is secretless; local installation is an explicit user action.
set -euo pipefail
cd "$(dirname "$0")/.."
set -a; . .devflow/config.env; set +a
export DEVFLOW_SOURCE_SHA
DEVFLOW_SOURCE_SHA=$(git rev-parse --verify HEAD)
export DEVFLOW_IMAGE="${DEVFLOW_IMAGE:-devflow-ci/${DEVFLOW_APP}:${DEVFLOW_SOURCE_SHA}}"
project=${AO_PROJECT:-${DEVFLOW_PROJECT:-ci-${DEVFLOW_APP}}}
if [[ ${AO_LOCAL_INSTALL:-} == 1 ]]; then
  project=auto-ontology-local
  env_file=$PWD/deploy/.env
  port=$DEVFLOW_PORT
else
  [[ ${GITHUB_ACTIONS:-} == true ]] || { echo 'Product acceptance runs only on the isolated CI runner.' >&2; exit 2; }
  env_file=${AO_ENV_FILE:-}
  port=${DEVFLOW_UP_PORT:-0}
  if [[ $port == 0 ]]; then
    port=$(python3 -c 'import socket; s=socket.socket(); s.bind(("127.0.0.1",0)); print(s.getsockname()[1]); s.close()')
  fi
fi
[[ $project != "devflow-${DEVFLOW_APP}" && $project =~ ^[a-z0-9][a-z0-9_-]+$ ]] || { echo 'refusing deployment/invalid project' >&2; exit 2; }
if [[ -z $env_file ]]; then env_file=$(mktemp); fi
if [[ ! -s $env_file ]]; then
  umask 077
  python3 - "$env_file" "$port" <<'PY'
import os, secrets, sys
path, port = sys.argv[1:]
values = {
    'POSTGRES_PASSWORD': secrets.token_hex(24),
    'AUTO_ONTOLOGY_ADMIN_EMAIL': 'local-admin@example.invalid',
    'AUTO_ONTOLOGY_ADMIN_PASSWORD': secrets.token_hex(24),
    'AUTH_SECRET': secrets.token_hex(32),
    'DEVFLOW_PORT': port,
}
with open(path, 'w') as output:
    os.chmod(path, 0o600)
    output.writelines(f'{key}={value}\n' for key, value in values.items())
PY
fi
# This file contains only generated local values. Never load the upstream .env.
set -a; . "$env_file"; set +a
: "${POSTGRES_PASSWORD:?}" "${AUTO_ONTOLOGY_ADMIN_PASSWORD:?}" "${AUTH_SECRET:?}"
[[ $DEVFLOW_PORT =~ ^[0-9]+$ && $DEVFLOW_PORT != 0 ]] || exit 2
export AO_ENV_FILE=$env_file AO_PROJECT=$project
compose() {
  env -i PATH="$PATH" HOME="$HOME" DOCKER_HOST="${DOCKER_HOST:-unix:///var/run/docker.sock}" \
    AO_ROOT="$PWD" DEVFLOW_IMAGE="$DEVFLOW_IMAGE" DEVFLOW_SOURCE_SHA="$DEVFLOW_SOURCE_SHA" \
    POSTGRES_USER=ao_local POSTGRES_DATABASE=ao_local POSTGRES_PORT=5432 \
    PGADMIN_EMAIL=disabled@example.invalid PGADMIN_PASSWORD=disabled \
    docker compose --env-file "$env_file" -p "$project" -f deploy/compose.yml "$@"
}
case ${1:-up} in
  up) compose up -d --build >&2 ;;
  restart) compose restart postgres auto-ontology ingestion-service auto-ontology-frontend >&2 ;;
  down) compose down >&2; exit 0 ;;
  status) compose ps; exit 0 ;;
  *) echo 'Usage: up.sh [up|restart|down|status]' >&2; exit 2 ;;
esac
cid=$(compose ps --status running -q "$DEVFLOW_SERVICE")
[[ -n $cid && $cid != *$'\n'* ]] || { echo 'expected one running acceptance service' >&2; exit 1; }
image_id=$(docker inspect --type container --format '{{.Image}}' "$cid")
built_image=$(docker image inspect "$DEVFLOW_IMAGE" --format '{{.Id}}')
revision=$(docker image inspect "$image_id" --format '{{index .Config.Labels "org.opencontainers.image.revision"}}')
[[ $image_id == "$built_image" && $revision == "$DEVFLOW_SOURCE_SHA" ]] || { echo 'service image/revision mismatch' >&2; exit 1; }
bound=$(compose port "$DEVFLOW_SERVICE" "$DEVFLOW_APP_PORT")
[[ $bound =~ ^127\.0\.0\.1:[0-9]+$ ]] || { echo "expected loopback binding, got '$bound'" >&2; exit 1; }
url="http://$bound"
for ((i=1; i<=90; i++)); do
  if status=$(curl --noproxy '*' -sS -o /dev/null --max-time 5 -w '%{http_code}' "$url$DEVFLOW_HEALTH_PATH") && [[ $status == 200 ]]; then
    {
      echo "DEVFLOW_IMAGE=$DEVFLOW_IMAGE"
      echo "DEVFLOW_BASE_URL=$url"
      echo "DEVFLOW_NET=${project}_default"
      echo "DEVFLOW_INNER_URL=http://${project}-${DEVFLOW_SERVICE}-1:${DEVFLOW_APP_PORT}"
      echo "AO_ENV_FILE=$env_file"
      echo "AO_PROJECT=$project"
    } >>"${GITHUB_ENV:-/dev/stdout}"
    echo "Ready: $url; local credentials file: $env_file" >&2
    exit 0
  fi
  sleep 2
done
# Never stream raw service logs. Publish diagnostics only after redaction succeeds.
umask 077
diagnostic_dir=$(mktemp -d)
trap 'rm -f -- "$diagnostic_dir/health.log"; rmdir -- "$diagnostic_dir"' EXIT
diagnostic_log=$diagnostic_dir/health.log
if ! compose logs --tail 80 >"$diagnostic_log" 2>&1; then
  echo 'devflow: service log collection failed; partial logs withheld' >"$diagnostic_log"
fi
echo "::error::devflow: ${DEVFLOW_SERVICE} failed its health check at $url$DEVFLOW_HEALTH_PATH" >>"$diagnostic_log"
if python3 .devflow/redact.py "$env_file" "$diagnostic_log" >/dev/null 2>&1; then
  cat "$diagnostic_log" >&2
else
  echo '::error::devflow: health check failed; diagnostics withheld because redaction failed' >&2
fi
exit 1
