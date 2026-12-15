# 本機 NVIDIA Auto Ontology

此配接使用 NVIDIA Auto Ontology **v1.3.0**，固定上游 commit
`25318762ed36b717b4d87a6826e09ea42fccef3f` 與三個官方映像 digest。
保留 PostgreSQL、Alembic、Prisma、ingestion 及網頁，不啟用 pgAdmin。
僅前端公開在 `http://127.0.0.1:18101`；DB、backend、ingestion 沒有宿主連接埠。

## 需求與啟動

需要 Linux、Docker Engine、支援 Git include／`!override`／`!reset` 的
Docker Compose v2.24.4 以上、Git、Python 3.10 以上 與 curl，並能連 GitHub 及官方映像倉庫。
請使用本機 Docker 預設通訊端 `/var/run/docker.sock`。
這是手動本機安裝入口，不會合併 PR 或部署正式環境。

從乾淨 checkout 的根目錄執行：

```bash
python3 -B scripts/ao.py up
curl --noproxy '*' --fail http://127.0.0.1:18101/api/health
```

首次啟動會在已忽略的 `deploy/.env` 產生隨機 DB 密碼、管理員密碼與驗證秘密，權限為 0600。
在本機編輯器開啟該檔取得 `AUTO_ONTOLOGY_ADMIN_EMAIL` 與
`AUTO_ONTOLOGY_ADMIN_PASSWORD`，到上述網址登入。不要貼出或提交此檔。
`deploy/.env.example` 僅說明欄位，不可直接當成登入設定。
不要刪除已使用的 `.env`，重建密碼會與持久卷中的 DB 密碼不符。

入口清除 ambient DB／模型設定，只將本安裝產生的設定傳給 Compose。
資料庫固定為專用容器內的 `ao_local`，卷為
`auto-ontology-local_postgres_data`，不是 external volume，也沒有宿主資料目錄掛載。
不要把既有資料庫、卷或 API key 接到這份安裝。

## 匯入與讀回

1. 以本機管理員登入，開啟 **Settings → Import / Export**，或 `/settings/import-export`。
2. 選 `scripts/model.yaml`。這份資料只有合成識別碼
   `AO-P1-SYNTH-001` 及描述 `Synthetic persistence sample, no personal or production data.`。
   另含一組合成目錄／schema／table 中繼資料及 term 的代表關聯，因上游只列出有代表資料表的 term。
   這些是匯入的中繼資料，不會建立外部資料庫連線。
3. 關閉 **Replace Existing Data** 與 **Regenerate Embeddings**，按 **Import** 並確認。
4. 看見 **Import Summary** 後，到 `/terms` 查看該識別碼及描述。
5. 依下列命令重啟，再開啟全新無痕視窗登入，確認 `/terms` 的相同識別碼與內容仍存在。

```bash
python3 -B scripts/ao.py restart
```

這一階段不設定模型金鑰，不驗證 Chat、向量、重排或外部資料庫。
上游 v1.3.0 的已知 certifi／thrift 風險未在此配接修復；不要對此版本提供真實模型憑證或外部倉庫連線。

## 停止與資料保存

```bash
python3 -B scripts/ao.py status
python3 -B scripts/ao.py down
```

`down` 不帶 `--volumes`，保留專用卷。再次執行啟動命令會使用相同 `.env` 與卷。
不要用 `docker system prune` 或刪卷作日常停止方式。

## 驗證與來源

`up` 建立或啟動 `auto-ontology-local`。`status` 核對映像、版本、連接埠及健康端點 HTTP 200。
`restart` 重啟資料庫與應用服務。健康檢查失敗時，命令回傳非零並顯示服務與網址。
診斷只顯示時間及固定事件名稱。收集或遮蔽失敗時不顯示日誌。

從專案根目錄執行 `python3 -B scripts/offline.py` 或 `python3 -B -m unittest discover -s tests -v`。
離線測試使用合成資料，不能證明實際服務可用。

上游：[NVIDIA/auto-ontology v1.3.0](https://github.com/NVIDIA/auto-ontology/tree/25318762ed36b717b4d87a6826e09ea42fccef3f)。
上游著作權屬 NVIDIA CORPORATION & AFFILIATES，採 Apache-2.0；
官方映像的 `/licenses/` 許可與第三方歸屬通知保持原樣。
本 repo 修改範圍為 Compose 本機隔離覆寫、前端映像 revision 標記及驗收入口，沒有修改上游應用程式。

## 原生 CI

`.github/workflows/ao-ci.yml` 在 GitHub-hosted Linux 執行離線測試及 `python3 -B scripts/ao_ci.py`。
驗收需要 Node、npm、Docker Compose、Chromium 和網路。不要在既有安裝執行。
PR 的 `ao-pr` 與一般 push 的 `ao-push` 使用獨立專案、暫時密碼與對照資料庫。
瀏覽器匯入後，驗收會重啟服務，再停止並重新啟動專案。每次都用新會話讀回原資料。
只有 push 到 `refs/heads/ao-native-v1-negative` 的 `ao-negative` 會在匯入後觸發 `AO_EXPECT_EMPTY_AFTER_IMPORT`，預期退出碼為 47。
報告核對實際 HEAD、事件、run、attempt、情境、服務狀態、時間與事件後才上傳 `report.json`。
不公開截圖、原始日誌或環境檔。

## 在獨立主機驗收兩個版本

請在可信任的乾淨候選版 Git 根目錄執行。使用 Python 3.10 以上版本。兩個提交都必須已在本機。
工具只讀取 `git archive` 內通過 SHA256 白名單的七個檔案。A1 限用本版的 Compose、Dockerfile、建置排除規則、`ao.py`、瀏覽器腳本和模型。更新這些輸入時必須另行審查指紋。

實機驗收需要授權、專用 Linux Docker daemon、Compose Git include、網路、Node、npm 和 Chromium 系統函式庫。使用乾淨的 shell 和可信的 PATH。不要設定 Docker、Compose、AO、Postgres 或應用程式環境變數。請勿在既有安裝或其他人共用的 daemon 執行。檢查名稱及埠號不能鎖住其他程序。

```sh
rev=$(git rev-parse HEAD)
python3 -B scripts/ao_verify.py --revision 897efab8e2a26101ea2edded3e81117c302cb7fa
python3 -B scripts/ao_verify.py --revision "$rev"
```

預設在暫存目錄安裝 Playwright 1.58.2 和 Chromium。若已安裝，可在兩個命令都加上 `--node-modules /opt/ao/node_modules --browsers /opt/ao/ms-playwright`。只可指定可信任的絕對路徑。前者須含同版的 `playwright` 和 `playwright-core`。後者是相符的瀏覽器快取目錄。Compose 仍可能下載上游檔案和映像。

每次使用隨機 `ao-test-` 專案、暫時登入資料和空閒的 loopback 埠。新瀏覽器工作階段先確認資料不存在，再匯入。服務重啟及保留資料卷停機再啟動後，各以新工作階段比對畫面與資料庫中的同一筆 ID 和內容。成功時 JSON 的 `passed` 和 `cleanup` 皆為 `true`。啟動失敗也會嘗試清理該測試專案、卷和映像標籤。強制中斷或 Docker 故障可能留下資源。請依報告的專案名稱查核。共用的下載及建置快取不會清除。

## 離線封裝與比對

在同一個 Git 根目錄執行。指定新的 `.tar` 檔名，不可含路徑。封裝不含工作目錄修改、`.env` 或上游映像。

```sh
rev=$(git rev-parse HEAD)
python3 -B scripts/ao_release.py package --revision "$rev" --artifact candidate.tar
```

從可信任的封裝紀錄取得 `sha256`，將它設為 `digest`。雜湊不是簽章。驗證會以本機 Git 重新產生封裝，逐位元組核對。

```sh
python3 -B scripts/ao_release.py verify --revision "$rev" --artifact candidate.tar --sha256 "$digest"
```

## 另行授權後建立全新本機目標

以下命令只適用於獨立測試主機，不可用於正式環境或升級。專案名稱須符合 `ao-release-[a-z][a-z0-9]{0,23}`。選用 1024 至 65535 的空閒埠，排除 18101。只綁定 `127.0.0.1`。家目錄必須在儲存庫外。`deploy` 會建立私有的 `~/.ao-release-demo.login`，請勿分享或提交。即使失敗也不回滾或刪除持久資源。請先查核殘留狀態，不要直接重試。

```sh
python3 -B scripts/ao_release.py deploy --revision "$rev" --artifact candidate.tar --sha256 "$digest" --project ao-release-demo --port 19234
python3 -B scripts/ao_release.py status --revision "$rev" --artifact candidate.tar --sha256 "$digest" --project ao-release-demo --port 19234
```

建置時工具只在暫存 Dockerfile 加上封裝 SHA256 標籤。`status` 核對執行中的前端映像 ID、提交與封裝標籤、實際埠、資料庫卷和健康端點。它不讀取登入檔，也不會啟動服務。這些檢查信任本機 Docker 和 Git，不能證明遠端部署或上游來源的真實性。
