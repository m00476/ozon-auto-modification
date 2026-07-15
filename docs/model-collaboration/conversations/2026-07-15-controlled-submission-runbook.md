# Ozon-839 单商品真实提交运行手册

本手册只允许把已批准候选审核批次 1 中的第一个任务提交为金丝雀。首次运行的强制终点是 `awaiting_canary_confirmation`：在员工进入 Ozon 后台核对并另行明确确认前，禁止调用确认接口，禁止提交第 2 个商品。

## 固定目标

- 功能工作树：`D:\ozon_zidongxiugai\.worktrees\controlled-title-submission`
- Python：`D:\ozon_zidongxiugai\.venv\Scripts\python.exe`
- 数据目录：`D:\ozon_zidongxiugai\data\live-pilot-2026-07-15-03`
- 数据库：`repair.sqlite3`
- 本地服务：`http://127.0.0.1:8765`
- 账号：数据库 ID `1`
- 店铺：数据库 ID `1`，显示名 `Ozon-839`
- 预期 Ozon company ID：`3510821`
- 候选审核批次：`1`
- 审核人：`马允杰`

不得在日志、命令行、文档或截图中保存 Cookie、访问令牌、刷新令牌或 CSRF Token。

## 1. 代码门禁

在功能工作树运行，任一命令失败都立即停止：

```powershell
$Worktree = 'D:\ozon_zidongxiugai\.worktrees\controlled-title-submission'
$Python = 'D:\ozon_zidongxiugai\.venv\Scripts\python.exe'
$DataDir = 'D:\ozon_zidongxiugai\data\live-pilot-2026-07-15-03'
Set-Location -LiteralPath $Worktree

if (git status --porcelain) { throw 'feature worktree is not clean' }
& $Python -m pytest -q -p no:cacheprovider --basetemp "$env:TEMP\ozon-controlled-submit-live-gate"
& $Python -m ruff check src tests
& $Python -m compileall -q src tests
node --check src\ozon_repair\web\static\app.js
git diff --check
```

三个测试环境变量必须不存在：

```powershell
foreach ($Name in 'OZON_TEST_ACCOUNT_ID','OZON_TEST_COMPANY_ID','OZON_TEST_DATA_DIR') {
  if (Test-Path "Env:$Name") { throw "$Name must not be present" }
}
```

## 2. 停止旧服务并确认数据库静止

先记录当前监听 `127.0.0.1:8765` 的精确 PID、命令行和工作目录。只停止确认属于本项目旧审核服务的 PID，禁止按进程名批量结束 Python 或 Chrome。

停止后必须确认：

- `127.0.0.1:8765` 没有监听者；
- 旧服务进程已经退出；
- 专属 Chrome 可以保留，但不能有另一个本项目服务同时控制账号 1；
- `repair.sqlite3-wal` 不存在或长度为 0。

非空 WAL 表示数据库仍有未合并内容，必须停止处理；不得自行复制主库、删除 WAL 或强制 checkpoint。

## 3. 迁移前只读预检

使用标准库 `sqlite3` 只读打开数据库，不调用项目 `migrate()`。必须同时满足：

| 检查项 | 期望值 |
|---|---:|
| 账号 1 启用 | 1 |
| 店铺 1 启用且属于账号 1 | 1 |
| 店铺 company ID | `3510821` |
| 候选审核批次 1 状态 | `approved` |
| 批次任务数 | 64 |
| 批次审核人 | `马允杰` |
| `ready` | 64 |
| `attempts > 0` | 0 |
| `submitted_at IS NOT NULL` | 0 |

还必须重新计算批次候选摘要，确认等于批次 1 的 `candidate_digest`。必须使用项目仓储的同一摘要算法，不得只比较任务数量。

如果数据库已经存在 `submission_runs`，必须确认不存在活动状态 `canary_running`、`awaiting_canary_confirmation`、`running` 或 `stop_requested`。发现历史运行时不得删除，先核对历史状态。

## 4. 创建迁移前备份

在所有数据库连接关闭且 WAL 检查通过后创建唯一备份：

```powershell
$Database = Join-Path $DataDir 'repair.sqlite3'
$Stamp = Get-Date -Format 'yyyyMMdd-HHmmss'
$Backup = Join-Path $DataDir "repair.before-submit-$Stamp.sqlite3"
if (Test-Path -LiteralPath $Backup) { throw 'backup target already exists' }
Copy-Item -LiteralPath $Database -Destination $Backup

$SourceFile = Get-Item -LiteralPath $Database
$BackupFile = Get-Item -LiteralPath $Backup
$SourceHash = (Get-FileHash -LiteralPath $Database -Algorithm SHA256).Hash
$BackupHash = (Get-FileHash -LiteralPath $Backup -Algorithm SHA256).Hash
if ($SourceFile.Length -ne $BackupFile.Length) { throw 'backup size mismatch' }
if ($SourceHash -ne $BackupHash) { throw 'backup SHA256 mismatch' }
```

保留备份路径、字节数和 SHA-256；不得覆盖或删除已有备份。

## 5. 显式启动提交模式

```powershell
$Stdout = Join-Path $DataDir "controlled-submit-$Stamp.stdout.log"
$Stderr = Join-Path $DataDir "controlled-submit-$Stamp.stderr.log"
$Server = Start-Process -FilePath $Python `
  -ArgumentList @('-m','ozon_repair.main','--data-dir',$DataDir,'--enable-submission') `
  -WorkingDirectory $Worktree -WindowStyle Hidden -PassThru `
  -RedirectStandardOutput $Stdout -RedirectStandardError $Stderr
```

只接受该精确 PID 监听 `127.0.0.1:8765`。页面必须显示受控标题提交区域，且不能显示“提交模式未启用”。

## 6. 登录和店铺门禁

选择账号 1、店铺 1。系统必须复用账号 1 的专属 Chrome profile，并依次证明：

1. 页面属于 `seller.ozon.ru`；
2. 页面存在已登录商品列表标记；
3. 页面自身发出的 `POST /api/v1/products/list-by-filter` 请求中包含 `company_id=3510821`；
4. 数据库店铺 1 的 company ID 同样为 `3510821`。

任一证明失败都必须在创建提交运行或点击商品提交按钮前停止。验证码需要员工人工输入，不得读取邮箱或绕过验证。

## 7. 提交唯一金丝雀

在本地页面重新载入批次 1 的审核状态。点击“提交 1 个金丝雀商品”，阅读二次确认内容后确认一次。

允许的本地业务请求只有：

- exactly one `POST /api/submission-runs/canary`；
- 随后的只读 `GET /api/submission-runs/{run_id}`。

禁止调用 `POST /api/submission-runs/{run_id}/confirm-canary`。系统内部只允许一个商品页面点击，并要求同时得到：

- `/api/v1/item/update` 成功且响应包含金丝雀商品 ID；
- `/api/draft_storage/complete` 成功且响应为 `{}`。

## 8. 金丝雀后强制验收

使用新的 SQLite 只读连接核对：

| 检查项 | 期望值 |
|---|---:|
| 提交运行数 | 1 |
| 运行状态 | `awaiting_canary_confirmation` |
| `submitted` | 1 |
| `ready` | 63 |
| `processing` | 0 |
| `attempts=1` | 1 |
| `attempts>1` | 0 |
| `submitted_at IS NOT NULL` | 1 |
| 已开始的提交明细 | 1 |
| 明细 `update_ack=1 AND draft_ack=1` | 1 |

其余 63 条明细必须仍为 `pending`，对应任务必须为 `ready`、`attempts=0`、`submitted_at IS NULL`。

记录运行 ID、任务 ID、商品 ID、货号、旧标题、新标题、提交时间和两个回执布尔值。不要记录响应头或 Cookie。

## 9. 人工核对停点

把金丝雀商品链接展示给员工，由员工在 Ozon 后台确认：

- 名称已变为候选俄文标题；
- 价格、尺寸、重量、图片、类目和其他属性未改变；
- 商品已进入 Ozon 审核，而不是出现页面错误。

到此必须停止本轮执行。只有员工在后续消息中明确确认该金丝雀正确，才允许调用批量确认接口。含糊的“继续”“可以”或项目总体授权不能替代这次金丝雀确认。

## 10. 异常处理

- 点击前失败：运行停止，记录确定失败；不得自动重试。
- 点击后超时、只收到一个回执或连接中断：状态为 `stopped_uncertain`；员工必须先在 Ozon 后台核对，不得再次点击同一商品。
- 登录失效或 company ID 不匹配：立即停止，不得创建下一条提交。
- 需要停止时只使用页面“停止提交”或该运行的 stop API；不要直接杀死正在等待回执的进程。
- 若服务异常退出，重启恢复会把遗留 `processing` 标记为结果不确定，不会自动续传该项。
