# 本機 NVIDIA Auto Ontology

此配接使用 NVIDIA Auto Ontology **v1.4.0**，固定上游 commit
`f6a21107b6da9522f470114262e692e54c0c796a` 與三個官方映像 digest。
保留 PostgreSQL、Alembic、Prisma、ingestion 及網頁，不啟用 pgAdmin。
僅前端公開在 `http://127.0.0.1:18101`；DB、backend、ingestion 沒有宿主連接埠。

## 需求與啟動

需要 Linux、Docker Engine、支援 Git include／`!override`／`!reset` 的
Docker Compose v2.24.4 以上、Git、Python 3、Bash 與 curl，並能連 GitHub 及官方映像倉庫。
此版本的匯入、重啟與讀回須以相同 commit 的 CI 結果確認。
這是手動本機安裝入口，不會合併 PR 或部署正式環境。

從乾淨 checkout 的根目錄執行：

```bash
AO_LOCAL_INSTALL=1 bash .devflow/up.sh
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
2. 選 `.devflow/fixtures/model.yaml`。這份資料只有合成識別碼
   `AO-P1-SYNTH-001` 及描述 `Synthetic persistence sample, no personal or production data.`。
   另含一組合成目錄／schema／table 中繼資料及 term 的代表關聯，因上游只列出有代表資料表的 term。
   這些是匯入的中繼資料，不會建立外部資料庫連線。
3. 關閉 **Replace Existing Data** 與 **Regenerate Embeddings**，按 **Import** 並確認。
4. 看見 **Import Summary** 後，到 `/terms` 查看該識別碼及描述。
5. 依下列命令重啟，再開啟全新無痕視窗登入，確認 `/terms` 的相同識別碼與內容仍存在。

```bash
AO_LOCAL_INSTALL=1 bash .devflow/up.sh restart
```

這一階段不設定模型金鑰，不驗證 Chat、向量、重排或外部資料庫。
上游 v1.4.0 已修復 certifi 與 thrift 的已知漏洞，但 filelock 仍有已知風險；不要對此版本提供真實模型憑證或外部倉庫連線。

## 停止與資料保存

```bash
AO_LOCAL_INSTALL=1 bash .devflow/up.sh status
AO_LOCAL_INSTALL=1 bash .devflow/up.sh down
```

`down` 不帶 `--volumes`，保留專用卷。再次執行啟動命令會使用相同 `.env` 與卷。
不要用 `docker system prune` 或刪卷作日常停止方式。

## 驗證與來源

原生離線檢查入口為 `.devflow/quality.sh` 及 `.devflow/test.sh`，僅在無憑證快照執行。
完整 `.devflow/up.sh`／`.devflow/verify.sh` 在 GitHub-hosted CI 使用獨立 project、隨機臨時憑證、
真 Chromium 登入匯入、重啟與全新會話讀回，另建合成哨兵 DB，檢查監聽埠、專用卷及建置內容。
瀏覽器容器不掛 Docker socket，沒有 OpenAI key。head/base 結果與截圖保存在 CI evidence，
離線契約測試不代表產品驗收通過。

上游：[NVIDIA/auto-ontology v1.4.0](https://github.com/NVIDIA/auto-ontology/tree/f6a21107b6da9522f470114262e692e54c0c796a)。
上游著作權屬 NVIDIA CORPORATION & AFFILIATES，採 Apache-2.0；
官方映像的 `/licenses/` 許可與第三方歸屬通知保持原樣。
本 repo 修改範圍為 Compose 本機隔離覆寫、前端映像 revision 標記及驗收入口，沒有修改上游應用程式。
