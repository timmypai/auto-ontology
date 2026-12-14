#!/usr/bin/env bash
# devflow 診斷採集（唯讀：不 exec、不重啟、不改狀態）：compose 專案的容器清單、退出狀態、
# 限時 log、健康探測與主機資源，遮罩秘密後寫到 $DEVFLOW_DIAGNOSTICS/<label>/（預設 .devflow/diagnostics）。
# deploy.sh 在回滾前呼叫；CI verify 與 repro workflow 失敗時也呼叫。採集出錯不影響呼叫端（一律 exit 0）。
# 用法：capture.sh <compose 專案名> <label> [since]
#   since：docker logs --since 的值（RFC3339 時間或 30m 這類相對時間）；省略 = 容器全部 log
# 不輸出 docker inspect 的 Config.Env（含部署秘密），只取 State / 映像 / 重啟次數。
set -uo pipefail
cd "$(dirname "$0")/.." || exit 0
project=${1:-} label=${2:-} since=${3:-}
if [[ ! $project =~ ^[a-z0-9][a-z0-9_.-]*$ || ! $label =~ ^[A-Za-z0-9._-]+$ || ! $since =~ ^[0-9A-Za-z:.+-]*$ ]]; then
  echo "capture: usage: capture.sh <compose project> <label> [since]" >&2
  exit 0
fi
[[ $label != . && $label != .. ]] || exit 0
set -a; . .devflow/config.env; set +a
root=${DEVFLOW_DIAGNOSTICS:-.devflow/diagnostics}
destination="$root/$label"
source_env=deploy/.env
health_url="http://127.0.0.1:${DEVFLOW_PORT}${DEVFLOW_HEALTH_PATH}"
verify_exit=null
identity=
strict_ci=false
if [[ $label == ci && ${GITHUB_ACTIONS:-} == true ]]; then
  strict_ci=true
  # The workflow calls again with the default project after verify removed the env.
  # Bind the receipt to startup's env path, project, and this Actions attempt.
  if [[ -n ${AO_ENV_FILE:-} && ${AO_PROJECT:-} == ci-auto-ontology* &&
        -n ${GITHUB_RUN_ID:-} && -n ${GITHUB_RUN_ATTEMPT:-} ]]; then
    identity=$(printf '%s\0' "$GITHUB_RUN_ID" "$GITHUB_RUN_ATTEMPT" "$AO_PROJECT" "$AO_ENV_FILE" | sha256sum) || exit 0
  fi
  if [[ -z ${AO_VERIFY_EXIT:-} && $project == "ci-$DEVFLOW_APP" && -n $identity &&
        -f $destination/.attempt && $(<"$destination/.attempt") == "$identity" ]]; then
    exit 0
  fi
  rm -rf -- "$destination" || exit 0
  [[ ${AO_PROJECT:-} == ci-auto-ontology* && $project == "$AO_PROJECT" &&
     -f ${AO_ENV_FILE:-} && -s $AO_ENV_FILE && -r $AO_ENV_FILE ]] || exit 0
  source_env=$AO_ENV_FILE
  [[ ${DEVFLOW_BASE_URL:-} =~ ^http://127\.0\.0\.1:[0-9]+$ ]] || exit 0
  health_url="$DEVFLOW_BASE_URL$DEVFLOW_HEALTH_PATH"
  if [[ ${AO_VERIFY_EXIT:-} =~ ^[1-9][0-9]*$ ]]; then verify_exit=$AO_VERIFY_EXIT; fi
else
  rm -rf -- "$destination" || exit 0
fi
# Stage beside the artifact directory, so publication is a same-filesystem rename.
mkdir -p -- "$root" || exit 0
stage=$(mktemp -d -- "$(dirname -- "$root")/.capture.XXXXXXXX") || exit 0
trap 'rm -rf -- "$stage"' EXIT
out="$stage/report"
mkdir -p "$out/logs" || exit 0
[[ -f $source_env && -r $source_env ]] || exit 0
cp -- "$source_env" "$stage/mask.env" && [[ -s $stage/mask.env ]] || exit 0
source_env="$stage/mask.env"
err="$out/errors.txt"
lines=${DEVFLOW_DIAG_LOG_LINES:-2000}
filter=(--filter "label=com.docker.compose.project=$project")

if ! docker ps -a "${filter[@]}" --format '{{json .}}' >"$out/ps.jsonl" 2>>"$err"; then
  $strict_ci && exit 0
  rm -f "$out/ps.jsonl" || exit 0
fi
ids=()
if listing=$(docker ps -aq "${filter[@]}" 2>>"$err"); then
  if [[ -n $listing ]]; then mapfile -t ids <<<"$listing"; fi
  count=${#ids[@]}
else
  $strict_ci && exit 0
  count=null
fi
fmt='{"name":{{json .Name}},"service":{{json (index .Config.Labels "com.docker.compose.service")}},"image":{{json .Config.Image}},"image_id":{{json .Image}},"restart_count":{{.RestartCount}},"state":{{json .State}}}'
for id in "${ids[@]}"; do
  if state=$(docker inspect --format "$fmt" "$id" 2>>"$err"); then
    printf '%s\n' "$state" >>"$out/state.jsonl" || exit 0
  elif $strict_ci; then
    exit 0
  fi
  svc=$(docker inspect --format '{{index .Config.Labels "com.docker.compose.service"}}' "$id" 2>/dev/null) || svc=container
  [[ $svc =~ ^[A-Za-z0-9._-]+$ ]] || svc=container
  log="$out/logs/$svc-${id:0:12}.log"
  if ! docker logs --timestamps ${since:+--since "$since"} "$id" 2>&1 | tail -n "$lines" >"$log"; then
    $strict_ci && exit 0
    rm -f "$log" || exit 0
  fi
done

if [[ -n ${DEVFLOW_HEALTH_PATH:-} && -n ${DEVFLOW_PORT:-} ]]; then
  curl -sS --max-time 5 -o "$out/health-body.txt" \
    -w '{"http_code":"%{http_code}","time_total":%{time_total}}\n' \
    "$health_url" >"$out/health.json" 2>>"$err" || rm -f "$out/health-body.txt"
  if [[ -f $out/health-body.txt ]]; then
    head -c 4096 "$out/health-body.txt" >"$out/health-body.tmp" && mv "$out/health-body.tmp" "$out/health-body.txt"
  fi
fi

{ echo "# disk (repo filesystem)"; df -hP .; echo "# memory"; grep -E '^(MemTotal|MemAvailable|SwapFree):' /proc/meminfo; } \
  >"$out/host.txt" 2>>"$err"

sha=${GITHUB_SHA:-$(git rev-parse HEAD 2>/dev/null || true)}
[[ $sha =~ ^[0-9a-f]*$ ]] || sha=
printf '{"label":"%s","project":"%s","since":"%s","captured_at":"%s","git_sha":"%s","containers":%s,"verify_exit":%s}\n' \
  "$label" "$project" "$since" "$(date -u +%Y-%m-%dT%H:%M:%SZ)" "$sha" "$count" "$verify_exit" >"$out/manifest.json"

if ! python3 .devflow/redact.py "$source_env" "$out" >/dev/null 2>&1; then
  echo 'capture: diagnostics withheld because redaction failed' >&2
  exit 0
fi
[[ -s $err ]] || rm -f "$err"
if [[ -n $identity && $verify_exit != null ]]; then
  printf '%s\n' "$identity" >"$out/.attempt" || exit 0
fi
mv -T -- "$out" "$destination" || exit 0

echo "capture: $label -> $destination ($count containers)"
exit 0
