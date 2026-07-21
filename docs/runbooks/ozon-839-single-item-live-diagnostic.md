# Ozon-839 单商品真实诊断运行手册

本手册只适用于一次固定目标运行：account `1`、shop `1`、company `3510821`、review batch `1`，以及停机预览得到的唯一下一候选。首次获批目标必须为 task `4`、item `5481489522`。任何字段不一致立即停止。

生产数据目录：

```text
D:\ozon_zidongxiugai\data\live-pilot-2026-07-15-03
```

禁止输出或保存标题正文、Cookie、token、API key、请求头、请求体、浏览器凭据或 Ozon 原始响应。一次运行只能发送一个启动请求，任何结果都不得自动重试。

## 1. 离线完成门

使用待运行提交执行：

```powershell
& 'D:\ozon_zidongxiugai\.venv\Scripts\python.exe' -m pytest -q -p no:cacheprovider --basetemp .pytest-single-diagnostic-live-gate
& 'D:\ozon_zidongxiugai\.venv\Scripts\python.exe' -m ruff check src tests
& 'D:\ozon_zidongxiugai\.venv\Scripts\python.exe' -m compileall -q src tests
git diff --check
```

只允许已知的 Starlette/httpx 弃用警告。跟踪文件必须干净。确认端口 8765 没有监听者；若存在，只能在核对 PID 属于本项目后停止该 PID。

## 2. 停机只读预检

以 SQLite `mode=ro` 检查并只输出 ID、状态、数量、摘要和哈希：

- `PRAGMA quick_check` 为 `ok`，schema 为当前版本；
- account 1 / shop 1 已启用，company 为 `3510821`；
- review batch 1 为 `approved`；
- 没有 `canary_running` 或 `running` 的 submission run；
- `preview_single_diagnostic()` 返回 task `4`、item `5481489522`；
- 连续两次预览完全一致。

若候选变化，不得用旧 ID 启动，也不得改数据库恢复旧候选。

## 3. 停机备份

确认服务和 account 1 托管 Chrome 均已停止。若 `repair.sqlite3-wal` 存在且长度不为 0，拒绝操作。

使用 Asia/Shanghai 时间戳创建不覆盖旧文件的备份：

```text
backups\repair.before-single-diagnostic-<时间戳>.sqlite3
```

源和目标解析后的绝对路径必须都位于生产数据目录内。使用 `Copy-Item -LiteralPath`，随后要求源/备份字节数和 SHA-256 全部相等。

## 4. 启动双开关模式

从已验证代码根目录运行：

```powershell
& 'D:\ozon_zidongxiugai\.venv\Scripts\python.exe' -m ozon_repair.main `
  --data-dir 'D:\ozon_zidongxiugai\data\live-pilot-2026-07-15-03' `
  --enable-submission `
  --real-contract-diagnostic
```

确认 `http://127.0.0.1:8765/` 返回 HTTP 200。不得删除任一开关，不得启动十商品批次。

## 5. 登录与目标验证

只复用或打开 account 1 项目托管 Chrome。必须确认：

- 登录状态为 `authenticated`；
- Seller 商品页可正常访问；
- 页面请求观测 company 为 `3510821`；
- 同账号没有扫描、登录、发现、金丝雀或批次操作占用。

遇到登录页或验证码页时等待员工手工完成；不得读取邮箱或自动获取验证码。company 不一致时立即停止且不创建运行。

## 6. 一次预览与一次启动

通过本地 CSRF 保护接口调用 `single-diagnostic-preview`。不得打印 CSRF 值。返回必须与停机预览完全一致：account `1`、shop `1`、review batch `1`、task `4`、item `5481489522`、同一 selection digest。

仅使用刚返回的 task ID、item ID 和 digest 调用一次 `single-diagnostic`。响应必须为 HTTP 202 和唯一 run ID。不得发送第二次启动请求。

## 7. 运行与判定

只轮询本地 `GET /api/submission-runs/{run_id}`，直到运行离开活动状态。不得刷新受保护的 Ozon 编辑页或修改数据库。

分别判定：

- `submitted`：双回执和持久化证据完整；表示 Ozon 接受请求，不表示审核通过；
- `failed`：明确的提交前或业务失败；
- `uncertain`：可能已经开始远端提交，必须人工核对；
- `contract_failure`：记录固定 reason code、方法、路径、计数、字段路径和结构哈希，不包含值。

任何一种结果都结束本次运行，不允许重试或处理下一商品。

## 8. 证据与收尾

证据只记录代码提交、固定目标、备份文件名和 SHA-256、run ID、开始/结束时间、item 状态、phase、回执布尔值、脱敏错误类型和 `contract_failure` 结构。

通过应用生命周期关闭本次服务管理的 account 1 Chrome，并只停止本手册启动的服务 PID。不得关闭员工其他 Chrome。最后验证：

- 8765 无监听；
- 没有活动 submission run；
- WAL 不存在或为 0 字节；
- `PRAGMA quick_check` 为 `ok`；
- 数据库和证据文件不再变化。
