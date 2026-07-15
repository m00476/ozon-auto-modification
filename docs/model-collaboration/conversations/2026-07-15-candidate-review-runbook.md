# 839 候选标题抽样审核运行手册

本手册只允许在本机为店铺 839 准备审核样本。首次真实执行的终点是把 11 个样本展示给用户；在用户明确批准前，禁止调用批准接口，也禁止改变任何任务状态。

## 固定路径与边界

- 功能工作树：`D:\ozon_zidongxiugai\.worktrees\candidate-batch-review`
- Python：`D:\ozon_zidongxiugai\.venv\Scripts\python.exe`
- 真实数据目录：`D:\ozon_zidongxiugai\data\live-pilot-2026-07-15-03`
- 主数据库：`data\live-pilot-2026-07-15-03\repair.sqlite3`
- 服务：仅 `127.0.0.1:8765`
- 允许的业务请求：exactly one `POST /api/candidate-reviews/prepare`，随后 exactly one `GET /api/candidate-reviews/{batch_id}`。

明确禁止以下行为：

- 首次运行禁止调用 `POST /api/candidate-reviews/{batch_id}/approve`；
- 禁止登录、扫描、生成候选、修复或提交商品；
- 禁止出现 Ozon 写接口 `item/update`、`draft_storage/complete`；
- 禁止启动或连接 Chrome、Playwright、翻译服务及 Ozon 网络；
- 禁止自动重试任何 POST 请求。

## 1. 代码门禁

在功能工作树执行，任一命令失败就停止：

```powershell
$worktree = 'D:\ozon_zidongxiugai\.worktrees\candidate-batch-review'
$python = 'D:\ozon_zidongxiugai\.venv\Scripts\python.exe'
Set-Location -LiteralPath $worktree
& $python -m pytest -q -p no:cacheprovider
& $python -m ruff check src tests
& $python -m compileall -q src tests
node --check src\ozon_repair\web\static\app.js
git diff --check
if((git status --porcelain).Count -ne 0){throw 'feature worktree is not clean'}
```

环境变量必须为空：

```powershell
function Assert-NoOzonTestEnvironment {
  $names = 'OZON_TEST_ACCOUNT_ID','OZON_TEST_COMPANY_ID','OZON_TEST_DATA_DIR'
  foreach($name in $names){
    if([Environment]::GetEnvironmentVariable($name)){throw "$name is set"}
  }
}
Assert-NoOzonTestEnvironment
```

## 2. 停服、只读预检与备份

开始前要求 8765 没有监听者，并且没有命令行指向本数据目录或功能工作树的 pilot Chrome/Python 进程。不能仅凭窗口是否可见判断。

只读查询必须同时满足：

| 项目 | 期望值 |
|---|---:|
| 店铺 839 对应的启用账号/店铺配对 | 1 |
| 已批准 vocabulary 翻译 | 9 |
| `awaiting_translation` | 64 |
| `ready` | 0 |
| `attempts > 0` | 0 |
| `submitted_at IS NOT NULL` | 0 |
| 非空 `vocabulary_version` | 1 个版本 |

在数据库连接全部关闭后检查 `repair.sqlite3-wal`：文件不存在或长度为 0 才能继续；非空 WAL 一律停止，不能直接复制主文件。

```powershell
$dataDir = 'D:\ozon_zidongxiugai\data\live-pilot-2026-07-15-03'
$database = Join-Path $dataDir 'repair.sqlite3'
$wal = Join-Path $dataDir 'repair.sqlite3-wal'
if(Test-Path -LiteralPath $wal){
  if((Get-Item -LiteralPath $wal).Length -gt 0){throw 'repair.sqlite3-wal is not empty'}
}
$stamp = Get-Date -Format 'yyyyMMdd-HHmmss'
$backup = Join-Path $dataDir "repair.before-review-$stamp.sqlite3"
Copy-Item -LiteralPath $database -Destination $backup
$sourceHash = (Get-FileHash -LiteralPath $database -Algorithm SHA256).Hash
$backupHash = (Get-FileHash -LiteralPath $backup -Algorithm SHA256).Hash
if($sourceHash -ne $backupHash){throw 'SHA256 backup mismatch'}
if((Get-Item $database).Length -ne (Get-Item $backup).Length){throw 'backup size mismatch'}
```

备份文件必须保留，不能覆盖之前的 `repair.before-review-*.sqlite3`。

## 3. 首次真实执行：prepare-only

整个启动、请求和关闭过程必须放在同一个 `try/catch/finally`。`finally` 只停止本次记录的精确 PID；清理失败不能覆盖原始业务错误。

```powershell
$server = $null
$primaryError = $null
try {
  Assert-NoOzonTestEnvironment
  $env:PYTHONPATH = 'D:\ozon_zidongxiugai\.worktrees\candidate-batch-review\src'
  $stdout = Join-Path $dataDir "candidate-review-$stamp.stdout.log"
  $stderr = Join-Path $dataDir "candidate-review-$stamp.stderr.log"
  $server = Start-Process -FilePath $python `
    -ArgumentList '-m','ozon_repair.main','--data-dir',$dataDir,'--database-only' `
    -WorkingDirectory $worktree -WindowStyle Hidden -PassThru `
    -RedirectStandardOutput $stdout -RedirectStandardError $stderr

  # --database-only 是强制门禁：lifespan 不得初始化 Playwright 或 Chrome。
  # 等待且只接受 127.0.0.1:8765。读取首页 meta[name=csrf-token]，不得把 token 写入日志。
  # 从只读预检得到 account_id/shop_id；不得凭“839”猜数据库主键。
  # 带 X-CSRF-Token 发送 exactly one POST /api/candidate-reviews/prepare。
  # 使用返回的 batch_id 发送 exactly one GET /api/candidate-reviews/{batch_id}。

  # 响应必须为 pending、task_count=64、samples=11、sample_order 连续 1..11；
  # 再次只读查询必须仍为 awaiting=64、ready=0、attempts=0、submitted=0。
  # 任一断言不满足立即 throw；不得补发 prepare。
}
catch {
  $primaryError = $_
}
finally {
  if($server -and -not $server.HasExited){
    try { Stop-Process -Id $server.Id -ErrorAction Stop }
    catch { if(-not $primaryError){$primaryError = $_} }
  }
  Remove-Item Env:PYTHONPATH -ErrorAction SilentlyContinue
}
if($primaryError){throw $primaryError}
```

停止服务后检查访问日志：prepare 必须 exactly one，目标批次 GET 必须 exactly one；批准、登录、扫描和候选生成请求均为 0。日志及进程命令行中不得含有 `seller.ozon.ru`、`item/update` 或 `draft_storage/complete`。

## 4. 人工批准门禁

把 11 个样本按页面顺序完整展示给用户，至少包含任务 ID、商品 ID、中文类目、当前标题和俄文候选标题。到此停止本轮执行。

只有用户在后续明确说出对本批次 11 个样本的批准意见，才允许通过本地页面勾选全部样本、填写审核人并执行二次确认。不能根据之前的“继续”“可以”或项目总体授权推断批准。

批准后仍只会把同一摘要下的 64 个本地任务从 `awaiting_translation` 原子改为 `ready`，不会提交 Ozon。批准前后都不得调用 Ozon 写接口。

## 5. 受控回滚（无 UI 入口）

不提供撤销按钮。只有同时满足以下条件，才可另行设计一次受控数据库回滚：服务已停止、存在匹配 SHA256 的备份、相关任务 `attempts=0`、没有 `submitted_at`、没有 repair attempt，并且没有任务进入 `processing` 或更晚状态。

若任一条件不满足，禁止恢复旧数据库或直接改状态。恢复前必须再次备份当前数据库，并由用户单独授权；本手册本身不授权回滚。
