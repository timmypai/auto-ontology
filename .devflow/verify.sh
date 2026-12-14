#!/usr/bin/env bash
# devflow 驗收情境：EPIC 每條驗收（AC-n）的每個情境（Sm）都是可執行的 Given / When / Then，
# 對真的跑起來的系統執行；證據、報告 acceptance.json 與對照表 acceptance-matrix.md 寫到 $DEVFLOW_EVIDENCE。
# PR CI、base、整合驗證與 repro 在隔離環境執行這支腳本；絕不對正式服務執行。
# 跑完情境後 acceptance.py build 產生報告，gate 判定非空驗收是否全過。
# 證據上傳成 Actions artifact `devflow-evidence-*`。
# 環境：
#   DEVFLOW_BASE_URL   從執行機器連服務（curl 用）；DEVFLOW_SERVICE 空（沒有服務）時不需要
#   DEVFLOW_NET        服務所在的 Docker network（瀏覽器容器加入它）
#   DEVFLOW_INNER_URL  在該 network 內連服務（Playwright 用）
#   DEVFLOW_IMAGE      本次建出的映像（shell 情境可 docker run 它；up.sh 設定）
#   DEVFLOW_EVIDENCE   證據目錄（預設 .devflow/evidence）
#   DEVFLOW_KIND       報告種類 pr|base|integration|push|repro|local（預設 local）；base 只產報告不 gate
#   DEVFLOW_ONLY       只跑這些情境：完整 id（t_ab12/AC-1.S1）或整條 AC（t_ab12/AC-1），空白或逗號分隔；空 = 全部
#   DEVFLOW_TRACE      非空 = UI 情境全程錄 Playwright trace（預設只在失敗時保留）
#   PR_BODY            有值時 gate 另外要求 `Covers:` 列出的情境都在報告裡
# health 是前置條件，不是情境：失敗就不跑情境，報告記 health failed（gate 失敗）。
set -euo pipefail
cd "$(dirname "$0")/.."
. .devflow/config.env
export DEVFLOW_EVIDENCE="${DEVFLOW_EVIDENCE:-.devflow/evidence}"
E="$DEVFLOW_EVIDENCE"
export DEVFLOW_EVENTS="$E/scenario-events.jsonl"
kind=${DEVFLOW_KIND:-local}
ao_compose() {
  env -i PATH="$PATH" HOME="$HOME" DOCKER_HOST="${DOCKER_HOST:-unix:///var/run/docker.sock}" \
    AO_ROOT="$PWD" DEVFLOW_IMAGE="$DEVFLOW_IMAGE" DEVFLOW_SOURCE_SHA="$(git rev-parse HEAD)" \
    POSTGRES_USER=ao_local POSTGRES_DATABASE=ao_local POSTGRES_PORT=5432 \
    PGADMIN_EMAIL=disabled@example.invalid PGADMIN_PASSWORD=disabled \
    docker compose --env-file "$AO_ENV_FILE" -p "$AO_PROJECT" -f deploy/compose.yml "$@"
}
work=$(mktemp -d)
cleanup() {
  local status=$?
  if [[ ${GITHUB_ACTIONS:-} == true && ${AO_PROJECT:-} == ci-auto-ontology* && -s ${AO_ENV_FILE:-} ]]; then
    if (( status != 0 )) && [[ $kind =~ ^(pr|integration|push)$ ]]; then
      AO_VERIFY_EXIT=$status bash .devflow/capture.sh "$AO_PROJECT" ci || true
    fi
    ao_compose down --volumes >/dev/null 2>&1 || true
    docker rm -fv "${AO_PROJECT}-control" >/dev/null 2>&1 || true
    rm -f -- "$AO_ENV_FILE"
    if [[ -f $work/copied-env ]]; then rm -f deploy/.env; fi
  fi
  rm -rf "$work" 2>/dev/null || true
  return "$status"
}
trap cleanup EXIT
if [[ ${GITHUB_ACTIONS:-} == true && $kind =~ ^(pr|integration|push)$ ]]; then
  rm -rf -- "${DEVFLOW_DIAGNOSTICS:-.devflow/diagnostics}/ci"
fi
# 清除上次的報告與逐情境檔案；即使在啟動前拒絕本次驗收，也不能上傳舊證據。
rm -f "$DEVFLOW_EVENTS" "$E/playwright-report.json" "$E/acceptance.json" "$E/acceptance-matrix.md"
rm -rf "$E/logs" "$E/shots" "$E/sources" "$E/playwright"
case $kind in
  pr|push|integration)
    [[ -z ${DEVFLOW_ONLY:-} ]] || { echo "$kind requires all acceptance scenarios; remove DEVFLOW_ONLY" >&2; exit 2; }
    checkout=$(git rev-parse --verify HEAD)
    [[ $checkout == "${DEVFLOW_HEAD_SHA:?expected checkout SHA required}" ]] ||
      { echo "acceptance checkout does not match DEVFLOW_HEAD_SHA" >&2; exit 2; } ;;
  local|base|repro) ;;
  *) echo "not an isolated acceptance run: DEVFLOW_KIND=$kind" >&2; exit 2 ;;
esac
mkdir -p "$E/logs" "$E/shots"
: >"$DEVFLOW_EVENTS"

DEVFLOW_ONLY=${DEVFLOW_ONLY:-}
read -ra only <<<"${DEVFLOW_ONLY//,/ }"
for x in "${only[@]}"; do
  if [[ ! $x =~ ^t_[0-9A-Za-z]+/AC-[0-9]+(\.S[0-9]+)?$ ]]; then
    echo "DEVFLOW_ONLY: '$x' 不是 t_xxx/AC-n 或 t_xxx/AC-n.Sm" >&2; exit 2
  fi
done
export DEVFLOW_ONLY="${only[*]}"
problems=()

# --- health（前置條件）---
health=none
if [[ -n ${DEVFLOW_SERVICE:-} ]]; then
  : "${DEVFLOW_HEALTH_PATH:?declare the service health endpoint in config.env}"
  hurl="${DEVFLOW_BASE_URL:-}${DEVFLOW_HEALTH_PATH}"
  health_log="$E/logs/health.txt"
  if [[ ${GITHUB_ACTIONS:-} == true && $kind =~ ^(pr|integration|push)$ ]]; then
    health_log="$work/health.txt"
  fi
  if [[ -n ${DEVFLOW_BASE_URL:-} ]] && { echo "\$ curl -fsS -i $hurl"; curl -fsS -i --max-time 10 "$hurl"; } >"$health_log" 2>&1; then
    health=passed; echo "PASS health"
  else
    health=failed; echo "FAIL health（隔離服務未啟動或無法存取，情境不跑）"
  fi
  if [[ $health_log != "$E/logs/health.txt" && -f $health_log &&
        ${AO_PROJECT:-} == ci-auto-ontology* && -f ${AO_ENV_FILE:-} ]]; then
    if cp -- "$AO_ENV_FILE" "$work/mask.env" && [[ -s $work/mask.env ]] &&
       python3 .devflow/redact.py "$work/mask.env" "$health_log" >/dev/null 2>&1; then
      mv -- "$health_log" "$E/logs/health.txt"
    fi
  fi
  if [[ $health == failed && -f $E/logs/health.txt ]]; then
    cat "$E/logs/health.txt"
  fi
fi

# ev <id> <phase> <title> <status> [error]：經 acceptance.py 記一筆事件。
ev() {
  python3 .devflow/acceptance.py event "--id=$1" --runner=shell "--phase=$2" "--title=$3" "--status=$4" \
    "--error=${5:-}"
}

# scenario <id> <說明> <函式前綴> --given 文字 --when 文字 --then 文字
# 依序執行 <前綴>_given / _when / _then（各在自己的 subshell、set -e），輸出存到 $E/logs/<id>.<phase>.txt。
# 第一個失敗的 phase 之後的 phase 記 not-run；缺函式或缺文字 = structure。失敗不中斷 verify.sh，最後由 gate 判定。
# $W 是這個情境專用的暫存目錄（phase 之間用檔案傳資料）。
scenario() {
  local id=${1-} what=${2-} fn=${3-} g='' w='' t='' bad=''
  shift "$(($# < 3 ? $# : 3))"
  while (($#)); do
    case $1 in
      --given | --when | --then) ;;
      *) bad+="不認得的參數 '$1'; "; shift; continue ;;
    esac
    if (($# < 2)); then bad+="$1 缺少文字; "; break; fi
    case $1 in
      --given) g=$2 ;;
      --when) w=$2 ;;
      *) t=$2 ;;
    esac
    shift 2
  done
  if [[ ! $id =~ ^t_[0-9A-Za-z]+/AC-[0-9]+\.S[0-9]+$ ]]; then
    problems+=("scenario '$id': id 要像 t_ab12/AC-1.S1")
    echo "FAIL $id $what（id 格式錯）"; return 0
  fi
  if ((${#only[@]})); then
    local x hit=false
    for x in "${only[@]}"; do
      if [[ $id == "$x" || $id == "$x".* ]]; then hit=true; fi
    done
    if ! $hit; then return 0; fi
  fi
  if [[ $health == failed ]]; then echo "SKIP $id $what（health 失敗）"; return 0; fi

  local safe=${id//\//__} phase title missing=() why=$bad
  for phase in given when 'then'; do
    if ! declare -F "${fn}_$phase" >/dev/null; then missing+=("${fn}_$phase"); fi
  done
  if ((${#missing[@]})); then why+="缺少函式 ${missing[*]}; "; fi
  if [[ -z $g || -z $w || -z $t ]]; then why+="--given / --when / --then 都要有文字; "; fi
  if [[ -n $why ]]; then
    ev "$id" given "$g" not-run "structure: $why"
    ev "$id" when "$w" not-run
    ev "$id" 'then' "$t" not-run
    echo "FAIL $id $what（結構錯：$why）"; return 0
  fi

  local failed=false rc log
  W="$work/$safe"; export W
  mkdir -p "$W"
  for phase in given when 'then'; do
    case $phase in
      given) title=$g ;;
      when) title=$w ;;
      *) title=$t ;;
    esac
    if $failed; then ev "$id" "$phase" "$title" not-run; continue; fi
    log="$E/logs/$safe.$phase.txt"
    set +e
    (set -e; "${fn}_$phase") >"$log" 2>&1 </dev/null
    rc=$?
    set -e
    if ((rc == 0)); then
      ev "$id" "$phase" "$title" passed
    else
      failed=true
      ev "$id" "$phase" "$title" failed "exit $rc: $(tail -c 1500 "$log")"
      echo "FAIL $id $what（$phase: $title）"
      tail -n 20 "$log" | sed 's/^/    /'
    fi
  done
  if ! $failed; then echo "PASS $id $what"; fi
}

# --- 依 EPIC 驗收新增情境（cli / lib 驗收；每個 Sm 一組三個函式 + 一行 scenario）---
# ui / api 驗收寫在 .devflow/ui/ac.spec.ts（helper：.devflow/ui/ac.ts）。這裡的範例：
#   ac3_s1_given() { seed 2; [[ $(count) == 2 ]]; }   # Given 以前置狀態的斷言結束
#   ac3_s1_when()  { docker run --rm "$DEVFLOW_IMAGE" export --csv >"$W/out.csv"; }
#   ac3_s1_then()  { [[ $(head -1 "$W/out.csv") == id,amount ]]; }
#   scenario t_ab12/AC-3.S1 "匯出 CSV" ac3_s1 --given "資料庫有 2 筆訂單" --when "執行 export --csv" --then "第一列是 id,amount"
# --given / --when / --then 的文字要與 EPIC 的 Given / When / Then 完全相同。

# P1: actual product scenarios, orchestrated here so the browser has no daemon access.
# The UI driver is deliberately the architecture's .mjs seam, not an API substitute.
ao_guard() {
  [[ ${GITHUB_ACTIONS:-} == true && ${AO_PROJECT:-} == ci-auto-ontology* ]]
  [[ -s ${AO_ENV_FILE:-} && $(stat -c %a "$AO_ENV_FILE") == 600 ]]
  [[ $DEVFLOW_BASE_URL =~ ^http://127\.0\.0\.1:[0-9]+$ ]]
}
ao_sql() { ao_compose exec -T postgres psql -U ao_local -d ao_local -At -v ON_ERROR_STOP=1 -c "$1"; }
ao_browser() {
  local mode=$1 target=$2
  mkdir -p "$target"
  # Only generated, disposable test credentials are passed. No auth files or socket mounts.
  set -a; . "$AO_ENV_FILE"; set +a
  docker run --rm --network host --ipc=host --user "$(id -u):$(id -g)" \
    --env HOME=/tmp --env DEVFLOW_BASE_URL --env AUTO_ONTOLOGY_ADMIN_EMAIL --env AUTO_ONTOLOGY_ADMIN_PASSWORD \
    --mount "type=bind,src=$PWD/.devflow/ui-persistence.mjs,dst=/driver.mjs,readonly" \
    --mount "type=bind,src=$PWD/.devflow/fixtures,dst=/fixture,readonly" \
    --mount "type=bind,src=$(realpath "$target"),dst=/evidence" \
    mcr.microsoft.com/playwright:v1.58.2-noble \
    bash -euc 'npm install --prefix /tmp/pw --no-audit --no-fund playwright@1.58.2 >/dev/null; node /driver.mjs "$1"' browser "$mode" || {
      mkdir -p "$E/shots/$(basename "$W")"
      for shot in "$target"/*-failure.png; do
        [[ ! -f $shot ]] || cp "$shot" "$E/shots/$(basename "$W")/"
      done
      return 1
    }
}
ao_roundtrip() {
  ao_guard
  ao_browser import "$W"
  ao_sql "SELECT id || '|' || imported_id || '|' || name || '|' || description FROM term WHERE imported_id='AO-P1-SYNTH-001';" >"$W/db.before"
  ao_compose ps -a --format json >"$W/services.jsonl"
  db=$(ao_compose ps -q postgres)
  docker inspect --format '{{range .Mounts}}{{if eq .Destination "/var/lib/postgresql/data"}}{{.Name}}{{end}}{{end}}' "$db" >"$W/volume.before"
  bash .devflow/up.sh restart
  ao_browser read "$W"
  ao_sql "SELECT id || '|' || imported_id || '|' || name || '|' || description FROM term WHERE imported_id='AO-P1-SYNTH-001';" >"$W/db.after"
  db=$(ao_compose ps -q postgres)
  docker inspect --format '{{range .Mounts}}{{if eq .Destination "/var/lib/postgresql/data"}}{{.Name}}{{end}}{{end}}' "$db" >"$W/volume.after"
}
ao_compare() {
  python3 - "$W" <<'PY'
import json, pathlib, sys
p = pathlib.Path(sys.argv[1])
before, after = [json.loads((p / f'{name}.json').read_text()) for name in ('import', 'read')]
assert before == after, (before, after)
assert after['identifier'] == 'AO-P1-SYNTH-001'
assert after['description'] == 'Synthetic persistence sample, no personal or production data.'
assert after['fresh_context'] is True
expected = '|'.join([after['live_id'], after['identifier'], after['identifier'], after['description']])
assert (p / 'db.before').read_text().strip() == expected
assert (p / 'db.after').read_text().strip() == expected
assert (p / 'volume.before').read_text() == (p / 'volume.after').read_text()
assert (p / 'import.png').stat().st_size > 0 and (p / 'read.png').stat().st_size > 0
print('PASS new browser sessions and dedicated DB retain identical live ID, portable ID, and content')
PY
  mkdir -p "$E/shots/$(basename "$W")" "$E/logs/$(basename "$W")"
  cp "$W/import.png" "$W/read.png" "$E/shots/$(basename "$W")/"
  cp "$W/import.json" "$W/read.json" "$W/db.before" "$W/db.after" "$W/volume.after" "$E/logs/$(basename "$W")/"
}
ac1_given() {
  ao_guard
  [[ -f .devflow/fixtures/model.yaml ]]
  [[ $(ao_sql "SELECT count(*) FROM term WHERE imported_id='AO-P1-SYNTH-001';") == 0 ]]
  ao_browser given "$W"
}
ac1_when() { ao_roundtrip; }
ac1_then() { ao_compare; }

ac2_given() {
  ao_guard
  git diff --exit-code --quiet
  [[ -z $(git ls-files --others --exclude-standard) ]]
  [[ $(ao_compose ps -q postgres | wc -l) == 1 ]]
}
ac2_when() {
  # Same startup entry as README, with the CI-only project/env/port instead of the local installation.
  bash .devflow/up.sh
  curl --noproxy '*' --fail --max-time 10 -sS -o "$W/health.json" -w '%{http_code}' \
    "$DEVFLOW_BASE_URL/api/health" >"$W/status"
  address=$(hostname -I | awk '{print $1}')
  [[ -n $address && $address != 127.* ]]
  printf '%s\n' "$address" >"$W/nonloopback"
  if curl --noproxy '*' --max-time 5 -sS -o /dev/null "http://$address:${DEVFLOW_BASE_URL##*:}/api/health"; then
    echo 'non-loopback connection unexpectedly succeeded' >&2; return 1
  fi
  : >"$W/ports.jsonl"
  for cid in $(ao_compose ps -q); do
    docker inspect --format '{"service":{{json (index .Config.Labels "com.docker.compose.service")}},"ports":{{json .NetworkSettings.Ports}}}' "$cid" >>"$W/ports.jsonl"
  done
  for service in auto-ontology-migrate frontend-migrate; do
    cid=$(ao_compose ps -a -q "$service")
    [[ $(docker inspect --format '{{.State.ExitCode}}' "$cid") == 0 ]]
  done
  ao_compose exec -T auto-ontology python -c "import urllib.request; assert urllib.request.urlopen('http://127.0.0.1:3001/api/health').status == 200"
  ao_compose exec -T ingestion-service python -c "import urllib.request; assert urllib.request.urlopen('http://127.0.0.1:3002/health').status == 200"
}
ac2_then() {
  [[ $(cat "$W/status") == 200 ]]
  python3 - "$W/ports.jsonl" <<'PY'
import json, sys
rows = [json.loads(line) for line in open(sys.argv[1])]
published = [(row['service'], port, binding) for row in rows for port, bindings in row['ports'].items() for binding in (bindings or [])]
assert len(published) == 1, published
service, port, binding = published[0]
assert (service, port, binding['HostIp']) == ('auto-ontology-frontend', '3000/tcp', '127.0.0.1'), published
assert any(row['service'] == 'postgres' for row in rows)
assert not any(row['service'] == 'pgadmin' for row in rows)
print('PASS only frontend loopback port published; no DB/backend/ingestion host ports; both migrations exited 0')
print(json.dumps(published))
PY
  cp "$W/ports.jsonl" "$W/health.json" "$W/nonloopback" "$E/logs/"
}

ac3_given() {
  ao_guard
  control=${AO_PROJECT}-control
  set -a; . "$AO_ENV_FILE"; set +a
  docker run -d --name "$control" --network none \
    -e POSTGRES_USER=control -e POSTGRES_DB=control -e POSTGRES_PASSWORD \
    docker.io/pgvector/pgvector:pg17@sha256:b513c48566e4777cd3370451400000c78eda6a08131d68f4c31d4a76f27bd8fd >/dev/null
  for ((i=1; i<=60; i++)); do
    if docker exec "$control" pg_isready -U control -d control; then break; fi
    sleep 1
  done
  docker exec "$control" psql -U control -d control -v ON_ERROR_STOP=1 -c \
    "CREATE TABLE sentinel (id text PRIMARY KEY, content text NOT NULL); INSERT INTO sentinel VALUES ('control-001','synthetic unchanged sentinel');" >/dev/null
  docker exec "$control" psql -U control -d control -At -c 'TABLE sentinel;' >"$W/control.before"
  [[ $(cat "$W/control.before") == 'control-001|synthetic unchanged sentinel' ]]
}
ac3_when() {
  ao_roundtrip
  docker exec "${AO_PROJECT}-control" psql -U control -d control -At -c 'TABLE sentinel;' >"$W/control.after"
  volume=$(cat "$W/volume.after")
  [[ $volume == "${AO_PROJECT}_postgres_data" ]]
  [[ $(docker volume inspect --format '{{index .Labels "com.docker.compose.project"}}' "$volume") == "$AO_PROJECT" ]]
  # Exercise Docker's actual build-context filter with disposable canary credentials.
  [[ ! -e deploy/.env ]]
  : >"$work/copied-env"
  cp "$AO_ENV_FILE" deploy/.env
  docker build --no-cache --output "type=local,dest=$W/context" -f - . <<'DOCKERFILE'
FROM scratch
COPY . /context/
DOCKERFILE
  rm deploy/.env "$work/copied-env"
  python3 - "$AO_ENV_FILE" "$W/context/context" <<'PY'
import pathlib, re, subprocess, sys
secrets = [line.split('=', 1)[1].encode() for line in pathlib.Path(sys.argv[1]).read_text().splitlines() if line.startswith(('POSTGRES_PASSWORD=', 'AUTO_ONTOLOGY_ADMIN_PASSWORD=', 'AUTH_SECRET='))]
context = pathlib.Path(sys.argv[2])
assert sorted(str(p.relative_to(context)) for p in context.rglob('*') if p.is_file()) == ['.dockerignore', 'Dockerfile']
tracked = [pathlib.Path(name) for name in subprocess.check_output(['git', 'ls-files', '-z']).decode().split('\0') if name]
patterns = [rb'-----BEGIN [A-Z ]*PRIVATE KEY-----', rb'(?:sk-proj-|nvapi-)[A-Za-z0-9_-]{32,}']
for path in tracked + [p for p in context.rglob('*') if p.is_file()]:
    data = path.read_bytes()
    assert all(secret not in data for secret in secrets), f'generated secret in {path}'
    assert not any(re.search(pattern, data) for pattern in patterns), f'key material in {path}'
print(f'PASS {len(tracked)} tracked files and real filtered build context; no generated credentials/key material')
PY
}
ac3_then() {
  ao_compare
  cmp "$W/control.before" "$W/control.after"
  [[ $(cat "$W/volume.after") == "${AO_PROJECT}_postgres_data" ]]
  cp "$W/control.before" "$W/control.after" "$E/logs/"
  echo 'PASS dedicated physical volume and DB; independent control DB sentinel unchanged'
}

scenario t_e386dd29/AC-1.S1 "本機匯入與重啟持久化" ac1 \
  --given "新隔離資料庫、臨時本機測試帳號與含固定合成識別碼的合成資料。" \
  --when "實際以瀏覽器登入網頁匯入合成資料（不啟用向量功能），顯示成功後依說明重啟服務並以新會話重新登入。" \
  --then "重啟前後網頁畫面皆能看到相同合成識別碼與內容。"
scenario t_e386dd29/AC-2.S1 "僅本機監聽與健康檢查" ac2 \
  --given "乾淨 checkout 與獨立 Compose 專案。" \
  --when "依 README 啟動服務，實測 loopback 與非 loopback 位址連線並讀回對外監聽埠設定。" \
  --then "本機健康檢查回傳 HTTP 200、非 loopback 位址連線失敗，且僅前端綁定本機，沒有公開的資料庫連接埠。"
scenario t_e386dd29/AC-3.S1 "專用資料庫與無秘密檢查" ac3 \
  --given "已記錄獨立對照資料庫的哨兵記錄，且僅使用臨時測試憑證（不需 OpenAI 金鑰）。" \
  --when "執行匯入與重啟，檢查本次安裝專用資料庫／持久卷、獨立對照資料庫及待公開追蹤檔與建置內容。" \
  --then "專用資料庫與持久卷可讀回同一筆合成資料、獨立對照資料庫哨兵記錄不變，且追蹤與建置內容只含空白或合成設定範例，無任何實際金鑰、密碼或真實敏感資料。"

# devflow: end of scenarios（以下勿改）

# ui / api 情境：有 .devflow/ui（devflow contract --ui）就在 Playwright 官方映像內跑。
pw=()
if [[ -f .devflow/ui/package.json ]]; then
  if [[ $health == failed ]]; then
    echo "SKIP Playwright 情境（health 失敗）"
  else
    set +e
    bash .devflow/playwright.sh
    prc=$?
    set -e
    pw=(--playwright-exit "$prc")
  fi
fi

args=(build "--kind=$kind" "--health=$health" "${pw[@]}")
for p in "${problems[@]}"; do args+=("--problem=$p"); done
python3 .devflow/acceptance.py "${args[@]}"
if [[ $kind == base ]]; then
  echo "base run：只產報告，判定交給 acceptance.py classify-base"; exit 0
fi
python3 .devflow/acceptance.py gate
