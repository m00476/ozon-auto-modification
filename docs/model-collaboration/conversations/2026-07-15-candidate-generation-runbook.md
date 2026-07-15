# Ozon-839 本地候选标题生成验收手册

## 1. 使用范围与硬边界

本手册只用于店铺 Ozon-839 已有的 64 个标题任务。它只把 9 条人工批准词条和 64 个候选标题写入本地 SQLite，并展示只读预览。

本次禁止启动或调用登录流程，禁止访问 Ozon、DeepL、Google 或其他外部服务，禁止把任务改为 `ready`，禁止修复、提交或送审商品，禁止推送远端 Git 仓库。任何闸门不满足都立即中止，不得猜测、修正计数后继续或重复发送请求。

路径关系固定如下：

- 更新后的代码：`D:\ozon_zidongxiugai\.worktrees\local-title-candidates`
- Python 解释器和依赖：`D:\ozon_zidongxiugai\.venv\Scripts\python.exe`
- 真实数据目录：`D:\ozon_zidongxiugai\data\live-pilot-2026-07-15-03`
- 真实数据库：`D:\ozon_zidongxiugai\data\live-pilot-2026-07-15-03\repair.sqlite3`

不要从仓库根目录的旧代码启动服务。启动时必须以工作树为当前目录，并通过 `PYTHONPATH` 明确加载工作树的 `src`；数据库仍然通过 `--data-dir` 指向根目录的真实数据目录。

以下命令均在 Windows PowerShell 中执行。先定义公共变量，并启用遇错停止：

```powershell
$ErrorActionPreference = 'Stop'
$Worktree = 'D:\ozon_zidongxiugai\.worktrees\local-title-candidates'
$Python = 'D:\ozon_zidongxiugai\.venv\Scripts\python.exe'
$DataDir = 'D:\ozon_zidongxiugai\data\live-pilot-2026-07-15-03'
$Database = Join-Path $DataDir 'repair.sqlite3'
$StdoutLog = Join-Path $DataDir 'candidate-generation.stdout.log'
$StderrLog = Join-Path $DataDir 'candidate-generation.stderr.log'

if (-not (Test-Path -LiteralPath $Worktree -PathType Container)) { throw 'worktree missing' }
if (-not (Test-Path -LiteralPath $Python -PathType Leaf)) { throw 'root venv python missing' }
if (-not (Test-Path -LiteralPath $Database -PathType Leaf)) { throw 'real database missing' }
Set-Location -LiteralPath $Worktree
```

## 2. 代码质量闸门

必须在工作树中运行全量验证：

```powershell
& $Python -m pytest -q -p no:cacheprovider
if ($LASTEXITCODE -ne 0) { throw 'pytest failed' }

& $Python -m ruff check src tests
if ($LASTEXITCODE -ne 0) { throw 'Ruff failed' }

& $Python -m compileall -q src tests
if ($LASTEXITCODE -ne 0) { throw 'compileall failed' }

git diff --check
if ($LASTEXITCODE -ne 0) { throw 'git diff --check failed' }

git status --porcelain=v1
if ($LASTEXITCODE -ne 0) { throw 'git status failed' }
```

真实运行前，`git status --porcelain=v1` 必须为空；运行手册已经提交，数据和日志不得进入 Git。

## 3. 服务和浏览器零进程闸门

先确认 `127.0.0.1:8765` 无监听者，且没有命令行指向 pilot profile 的 Chrome。这里的 Chrome 检查只按本项目数据目录精确过滤，不结束员工的其他 Chrome。

```powershell
$PortListeners = @(Get-NetTCPConnection -LocalPort 8765 -State Listen -ErrorAction SilentlyContinue)
if ($PortListeners.Count -ne 0) {
    $PortListeners | Format-Table -AutoSize
    throw 'port 8765 is still listening'
}

$PilotChromes = @(Get-CimInstance Win32_Process -Filter "Name = 'chrome.exe'" |
    Where-Object { $_.CommandLine -and $_.CommandLine -like '*live-pilot-2026-07-15-03*profiles*' })
if ($PilotChromes.Count -ne 0) {
    $PilotChromes | Select-Object ProcessId, Name, CommandLine | Format-List
    throw 'pilot Chrome is still running'
}
```

如果存在 8765 监听者或 pilot Chrome，先人工确认它确属本项目，再仅停止列出的精确 PID；停止后重新执行上述闸门。不要使用按名称结束全部 Chrome 的命令。

## 4. 真实数据库前置只读闸门

服务和 pilot Chrome 均停止后，以 SQLite 只读 URI 打开数据库，要求计数精确为：

```text
discovered_tasks=64
translations=0
proposed_names=0
attempts_gt_zero=0
submitted=0
```

执行：

```powershell
$PreflightCode = @'
import sqlite3, sys
from pathlib import Path

db = Path(sys.argv[1]).resolve()
uri = db.as_uri() + '?mode=ro'
expected = {
    'discovered_tasks': 64,
    'translations': 0,
    'proposed_names': 0,
    'attempts_gt_zero': 0,
    'submitted': 0,
}
queries = {
    'discovered_tasks': "SELECT count(*) FROM repair_tasks WHERE status='discovered'",
    'translations': 'SELECT count(*) FROM translations',
    'proposed_names': 'SELECT count(*) FROM repair_tasks WHERE proposed_name IS NOT NULL',
    'attempts_gt_zero': 'SELECT count(*) FROM repair_tasks WHERE attempts > 0',
    'submitted': 'SELECT count(*) FROM repair_tasks WHERE submitted_at IS NOT NULL',
}
with sqlite3.connect(uri, uri=True) as connection:
    actual = {name: connection.execute(sql).fetchone()[0] for name, sql in queries.items()}
print(actual)
if actual != expected:
    raise SystemExit(f'preflight mismatch: expected={expected}, actual={actual}')
'@
& $Python -c $PreflightCode $Database
if ($LASTEXITCODE -ne 0) { throw 'database preflight failed' }
```

## 5. 停机备份闸门

前置计数通过且服务仍处于停止状态后，生成一次时间戳备份，禁止覆盖已有文件。必须同时满足原库与备份字节数相同、SHA-256 相同。

```powershell
$Timestamp = Get-Date -Format 'yyyyMMdd-HHmmss'
$Backup = Join-Path $DataDir "repair.before-candidates-$Timestamp.sqlite3"
if (Test-Path -LiteralPath $Backup) { throw 'backup target already exists' }

Copy-Item -LiteralPath $Database -Destination $Backup
$SourceFile = Get-Item -LiteralPath $Database
$BackupFile = Get-Item -LiteralPath $Backup
$SourceHash = (Get-FileHash -LiteralPath $Database -Algorithm SHA256).Hash
$BackupHash = (Get-FileHash -LiteralPath $Backup -Algorithm SHA256).Hash

if ($SourceFile.Length -ne $BackupFile.Length) { throw 'backup byte count mismatch' }
if ($SourceHash -ne $BackupHash) { throw 'backup SHA-256 mismatch' }

[pscustomobject]@{
    SourceBytes = $SourceFile.Length
    BackupBytes = $BackupFile.Length
    SourceSHA256 = $SourceHash
    BackupSHA256 = $BackupHash
    BackupPath = $Backup
} | Format-List
```

保留备份，不加入 Git，不在后续失败时删除。

## 6. 启动更新后的本地服务

删除同名旧日志，确保日志只包含本次运行。子进程必须继承工作树 `src` 的 `PYTHONPATH`。启动本地服务不会启动 Chrome；本次禁止调用任何登录初始化、重新验证或扫描接口。

```powershell
Remove-Item -LiteralPath $StdoutLog, $StderrLog -Force -ErrorAction SilentlyContinue
$PreviousPythonPath = $env:PYTHONPATH
$env:PYTHONPATH = Join-Path $Worktree 'src'
try {
    $Server = Start-Process -FilePath $Python `
        -ArgumentList @('-m', 'ozon_repair.main', '--data-dir', $DataDir) `
        -WorkingDirectory $Worktree `
        -WindowStyle Hidden `
        -RedirectStandardOutput $StdoutLog `
        -RedirectStandardError $StderrLog `
        -PassThru
}
finally {
    $env:PYTHONPATH = $PreviousPythonPath
}

$Deadline = (Get-Date).AddSeconds(30)
do {
    if ($Server.HasExited) { throw "local service exited early with code $($Server.ExitCode)" }
    try {
        $Home = Invoke-WebRequest -Uri 'http://127.0.0.1:8765/' -UseBasicParsing -TimeoutSec 2
    }
    catch {
        $Home = $null
    }
    if ($Home -and $Home.StatusCode -eq 200) { break }
    Start-Sleep -Milliseconds 250
} while ((Get-Date) -lt $Deadline)
if (-not $Home -or $Home.StatusCode -ne 200) { throw 'localhost service did not become healthy' }
```

服务健康后再次检查 pilot Chrome 数量必须仍为 0：

```powershell
$PilotChromes = @(Get-CimInstance Win32_Process -Filter "Name = 'chrome.exe'" |
    Where-Object { $_.CommandLine -and $_.CommandLine -like '*live-pilot-2026-07-15-03*profiles*' })
if ($PilotChromes.Count -ne 0) { throw 'service startup created pilot Chrome unexpectedly' }
```

## 7. 只发送一次明确候选请求

从首页 HTML 提取 CSRF token。只有 token 非空时，才能向明确目标 `account_id=1`、`shop_id=1` 发送一次且仅一次 POST：

```powershell
$Match = [regex]::Match(
    $Home.Content,
    '<meta\s+name=["'']csrf-token["'']\s+content=["'']([^"'']+)["'']'
)
if (-not $Match.Success) { throw 'CSRF token not found' }
$Csrf = $Match.Groups[1].Value
if ([string]::IsNullOrWhiteSpace($Csrf)) { throw 'CSRF token is empty' }

$Body = @{ mode = 'candidate'; account_id = 1; shop_id = 1 } | ConvertTo-Json -Compress
$Result = Invoke-RestMethod `
    -Uri 'http://127.0.0.1:8765/api/control/candidates' `
    -Method Post `
    -ContentType 'application/json' `
    -Headers @{ 'X-CSRF-Token' = $Csrf } `
    -Body $Body

$ExpectedResponse = @{ categories = 9; tasks = 64; created = 64; reused = 0 }
foreach ($Name in $ExpectedResponse.Keys) {
    if ([int]$Result.$Name -ne $ExpectedResponse[$Name]) {
        throw "candidate response mismatch for $Name"
    }
}
$Result | ConvertTo-Json -Compress
```

期望响应必须精确等价于：

```json
{"categories":9,"tasks":64,"created":64,"reused":0}
```

请求失败、超时或响应不一致时禁止重试；立即进入“停止运行”步骤并保留数据库、备份和日志。

## 8. 后置数据闸门

POST 成功后，以只读连接验证：

```text
approved_vocabulary=9
vocabulary_version=manual-2026-07-15-v1
tasks_with_candidate=64
awaiting_translation=64
ready=0
attempts_gt_zero=0
submitted=0
candidate_run_result=succeeded
```

同时要求 9 个候选分组逐项与人工批准词表一致，任务数依次为 `40, 6, 5, 4, 3, 3, 1, 1, 1`。

```powershell
$PostflightCode = @'
import sqlite3, sys
from pathlib import Path

db = Path(sys.argv[1]).resolve()
uri = db.as_uri() + '?mode=ro'
version = 'manual-2026-07-15-v1'
approved = {
    '圣诞装饰品': ('Рождественские украшения', 40),
    '汽车贴纸': ('Автомобильные наклейки', 6),
    '袖珍钥匙扣': ('Миниатюрные брелоки', 5),
    '汽车专用工具': ('Специальные автомобильные инструменты', 4),
    '钱包': ('Кошельки', 3),
    '铅笔盒': ('Пеналы', 3),
    '宠物玩具': ('Игрушки для домашних животных', 1),
    '工具箱': ('Ящики для инструментов', 1),
    '按摩配件': ('Аксессуары для массажа', 1),
}
with sqlite3.connect(uri, uri=True) as connection:
    counts = {
        'approved_vocabulary': connection.execute(
            "SELECT count(*) FROM translations WHERE source='vocabulary' AND approval_state='approved'"
        ).fetchone()[0],
        'tasks_with_candidate': connection.execute(
            'SELECT count(*) FROM repair_tasks WHERE proposed_name IS NOT NULL AND translation_id IS NOT NULL'
        ).fetchone()[0],
        'awaiting_translation': connection.execute(
            "SELECT count(*) FROM repair_tasks WHERE status='awaiting_translation'"
        ).fetchone()[0],
        'ready': connection.execute(
            "SELECT count(*) FROM repair_tasks WHERE status='ready'"
        ).fetchone()[0],
        'attempts_gt_zero': connection.execute(
            'SELECT count(*) FROM repair_tasks WHERE attempts > 0'
        ).fetchone()[0],
        'submitted': connection.execute(
            'SELECT count(*) FROM repair_tasks WHERE submitted_at IS NOT NULL'
        ).fetchone()[0],
    }
    expected_counts = {
        'approved_vocabulary': 9,
        'tasks_with_candidate': 64,
        'awaiting_translation': 64,
        'ready': 0,
        'attempts_gt_zero': 0,
        'submitted': 0,
    }
    if counts != expected_counts:
        raise SystemExit(f'postflight count mismatch: expected={expected_counts}, actual={counts}')

    versions = connection.execute(
        "SELECT DISTINCT vocabulary_version FROM translations WHERE source='vocabulary' AND approval_state='approved'"
    ).fetchall()
    if versions != [(version,)]:
        raise SystemExit(f'vocabulary version mismatch: {versions}')

    rows = connection.execute(
        """SELECT t.normalized_chinese, t.russian_text, count(task.id)
           FROM translations AS t
           JOIN repair_tasks AS task ON task.translation_id = t.id
           WHERE task.status='awaiting_translation'
           GROUP BY t.id, t.normalized_chinese, t.russian_text"""
    ).fetchall()
    actual_groups = {chinese: (russian, count) for chinese, russian, count in rows}
    if actual_groups != approved:
        raise SystemExit(f'candidate groups mismatch: expected={approved}, actual={actual_groups}')

    run = connection.execute(
        "SELECT result, ended_at FROM runs WHERE mode='candidate_generation' ORDER BY id DESC LIMIT 1"
    ).fetchone()
    if run is None or run[0] != 'succeeded' or not run[1]:
        raise SystemExit(f'candidate run mismatch: {run}')

print({'counts': counts, 'vocabulary_version': version, 'groups': actual_groups, 'run': run})
'@
& $Python -c $PostflightCode $Database
if ($LASTEXITCODE -ne 0) { throw 'database postflight failed' }
```

## 9. 零外部副作用闸门

再次确认没有 pilot Chrome，并检查本次新日志中不包含以下禁词：

```text
deepl
googleapis
item/update
draft_storage/complete
/repair
/submit
```

```powershell
$PilotChromes = @(Get-CimInstance Win32_Process -Filter "Name = 'chrome.exe'" |
    Where-Object { $_.CommandLine -and $_.CommandLine -like '*live-pilot-2026-07-15-03*profiles*' })
if ($PilotChromes.Count -ne 0) { throw 'pilot Chrome was created unexpectedly' }

$Forbidden = '(?i)deepl|googleapis|item/update|draft_storage/complete|/repair|/submit'
$LogHits = @(Select-String -LiteralPath $StdoutLog, $StderrLog -Pattern $Forbidden -ErrorAction SilentlyContinue)
if ($LogHits.Count -ne 0) {
    $LogHits | Select-Object Path, LineNumber, Line | Format-Table -AutoSize
    throw 'forbidden external or mutation marker found in logs'
}
```

这项检查是本地运行证据，不替代代码中的零调用集成测试；两者都必须通过。

## 10. 停止运行与最终闸门

无论成功或失败，都只停止本手册启动的 `$Server` PID：

```powershell
if ($Server -and -not $Server.HasExited) {
    Stop-Process -Id $Server.Id
    Wait-Process -Id $Server.Id -Timeout 15 -ErrorAction SilentlyContinue
}

$PortListeners = @(Get-NetTCPConnection -LocalPort 8765 -State Listen -ErrorAction SilentlyContinue)
if ($PortListeners.Count -ne 0) { throw 'port 8765 still listening after shutdown' }

$PilotChromes = @(Get-CimInstance Win32_Process -Filter "Name = 'chrome.exe'" |
    Where-Object { $_.CommandLine -and $_.CommandLine -like '*live-pilot-2026-07-15-03*profiles*' })
if ($PilotChromes.Count -ne 0) { throw 'pilot Chrome exists after shutdown' }
```

服务停止后重新运行完整代码验证：

```powershell
Set-Location -LiteralPath $Worktree
& $Python -m pytest -q -p no:cacheprovider
if ($LASTEXITCODE -ne 0) { throw 'final pytest failed' }
& $Python -m ruff check src tests
if ($LASTEXITCODE -ne 0) { throw 'final Ruff failed' }
& $Python -m compileall -q src tests
if ($LASTEXITCODE -ne 0) { throw 'final compileall failed' }
git diff --check
if ($LASTEXITCODE -ne 0) { throw 'final git diff --check failed' }
git status --porcelain=v1
if ($LASTEXITCODE -ne 0) { throw 'final git status failed' }
```

最终 `git status --porcelain=v1` 必须为空。保留真实数据库、时间戳备份和本次日志，不提交运行数据，不执行 `git push`。

## 11. 验收记录

只记录以下不敏感证据：

- 全量 pytest 通过数量，以及 Ruff、compileall、diff check 结果；
- 前置五项计数；
- 备份文件名、相同字节数和相同 SHA-256；
- 唯一一次 POST 的四项响应计数；
- 后置七项计数、词表版本和 9 组任务数量；
- 禁词命中数为 0；
- 停止后 8765 监听数和 pilot Chrome 数均为 0；
- Git 工作树干净且未推送。

不要记录 Cookie、Authorization、`__Secure-*` token、CSRF token、验证码、邮箱全名或浏览器调试地址。
