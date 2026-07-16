# Ozon 浏览器上下文请求重放运行手册

本手册只用于已批准的单商品金丝雀。默认停止在本地验证；没有新的明确批准时，不得启动提交模式、不得点击“提交 1 个金丝雀商品”，更不得点击“金丝雀正确，提交剩余商品”。

## 固定目标

- 数据目录：`D:\ozon_zidongxiugai\data\live-pilot-2026-07-15-03`
- 账号/店铺：account 1、shop 1（Ozon-839）
- company_id：`3510821`
- 商品：item `5481494754`、offer `CJB2731A3@#839`
- 候选标题：`Пеналы`
- 审核人：`马允杰`
- 金丝雀完成后必须有 63 条任务保持 `ready`、`attempts=0`、`submitted_at IS NULL`

任一值不一致，立即停止，不做写入。

## 1. 本地验证（不会访问 Ozon）

在工作树目录执行：

```powershell
Set-Location 'D:\ozon_zidongxiugai\.worktrees\controlled-title-submission'
..\..\.venv\Scripts\python.exe -m pytest tests\integration\test_repair_page.py -q -p no:cacheprovider --basetemp .pytest-runbook
..\..\.venv\Scripts\python.exe -m pytest -q -p no:cacheprovider --basetemp .pytest-browser-replay
..\..\.venv\Scripts\python.exe -m ruff check src tests
..\..\.venv\Scripts\python.exe -m compileall -q src tests
git diff --check
```

全部通过才可继续。

## 2. 备份数据库并校验

仅在获得“执行一个真实金丝雀”的新批准后执行：

```powershell
$DataDir = 'D:\ozon_zidongxiugai\data\live-pilot-2026-07-15-03'
$Source = Join-Path $DataDir 'repair.sqlite3'
$Stamp = Get-Date -Format 'yyyyMMdd-HHmmss'
$Backup = Join-Path $DataDir "repair.before-browser-replay-canary-$Stamp.sqlite3"
Copy-Item -LiteralPath $Source -Destination $Backup
$SourceInfo = Get-Item -LiteralPath $Source
$BackupInfo = Get-Item -LiteralPath $Backup
$SourceHash = Get-FileHash -Algorithm SHA256 -LiteralPath $Source
$BackupHash = Get-FileHash -Algorithm SHA256 -LiteralPath $Backup
$SourceInfo.Length
$BackupInfo.Length
$SourceHash.Hash
$BackupHash.Hash
```

两个长度和两个 SHA-256 必须分别完全一致，否则停止。

## 3. 启动提交模式

关闭所有使用该专属 Chrome 配置的旧进程，再运行：

```powershell
Set-Location 'D:\ozon_zidongxiugai\.worktrees\controlled-title-submission'
..\..\.venv\Scripts\python.exe -m ozon_repair.main --data-dir 'D:\ozon_zidongxiugai\data\live-pilot-2026-07-15-03' --enable-submission
```

打开 `http://127.0.0.1:8765/`，选择 account 1 / shop 1，并人工确认专属 Chrome 已登录 Ozon-839。页面上的 account、shop、company、item、offer、原标题和候选标题必须与“固定目标”一致。

## 4. 只执行一个金丝雀

1. 点击“提交 1 个金丝雀商品”一次，并确认弹窗。
2. 等待状态变为 `awaiting_canary_confirmation`。
3. 不得点击“金丝雀正确，提交剩余商品”。剩余 63 条需要另一次明确批准。
4. 在 Ozon 商品详情页人工核对标题为 `Пеналы`，价格、类目、尺寸、重量、图片、属性均未改变，并记录审核状态。

## 5. 查询阶段与证据

先停止本地服务，避免查询期间继续运行。然后使用只读连接检查数据库：

```powershell
$Db = 'D:\ozon_zidongxiugai\data\live-pilot-2026-07-15-03\repair.sqlite3'
@'
import sqlite3, sys
db = sqlite3.connect(f"file:{sys.argv[1]}?mode=ro", uri=True)
db.row_factory = sqlite3.Row
for row in db.execute("SELECT r.id, r.state, r.canary_task_id, count(i.task_id) AS total_count FROM submission_runs r JOIN submission_run_items i ON i.run_id=r.id GROUP BY r.id ORDER BY r.id DESC LIMIT 1"):
    print(dict(row))
for row in db.execute("SELECT i.task_id, i.phase, t.attempts, i.draft_saved_at, i.submission_started_at, t.submitted_at, i.evidence_json FROM submission_run_items i JOIN repair_tasks t ON t.id=i.task_id WHERE i.run_id=(SELECT max(id) FROM submission_runs) ORDER BY i.position"):
    print(dict(row))
'@ | ..\..\.venv\Scripts\python.exe - $Db
```

要求：运行状态是 `awaiting_canary_confirmation`；金丝雀阶段是 `submitted`；其余 63 条未尝试；`evidence_json` 不含 cookie、token、authorization、csrf、password 等凭据。

## 6. 停止与故障处理

- 请求路径、company_id、item_id、响应结构或页面复核任一不匹配：立即停止服务和专属 Chrome。
- `draft_saved_not_submitted`：只表示草稿成功、最终提交未开始，可以人工检查后再决定是否恢复原标题。
- `manual_review_required` 或 `stopped_uncertain`：可能已开始最终提交，禁止自动重试，先人工核对 Ozon。
- 只有明确证明最终提交尚未开始时，才允许从提交前备份恢复本地数据库：

```powershell
Stop-Process -Id <服务进程PID>
Copy-Item -LiteralPath '<已校验的提交前备份路径>' -Destination 'D:\ozon_zidongxiugai\data\live-pilot-2026-07-15-03\repair.sqlite3' -Force
Get-FileHash -Algorithm SHA256 -LiteralPath 'D:\ozon_zidongxiugai\data\live-pilot-2026-07-15-03\repair.sqlite3'
```

如果已经进入 `submitting`、`submitted`、`manual_review_required` 或远端结果不确定，禁止用数据库恢复来假装回滚 Ozon；只能人工核对并处理远端商品。
