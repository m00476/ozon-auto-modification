# Ozon-839 十商品正式批次安全停止证据

## 授权与固定范围

- 日期：2026-07-22（Asia/Shanghai）。
- 授权语句：`开始 Ozon-839 十商品真实提交`。
- 固定目标：account `1`、shop `1`、company `3510821`、review batch `1`。
- 固定数量：`10`，禁止自动补位或自动重试。
- 审核人：马允杰。
- 启动模式：`--enable-submission`；正式批次模式没有启用 `--real-contract-diagnostic`。
- 运行代码：`master`，commit `fb1fd9e`。

## 离线完成门

- pytest：`1060 passed, 1 skipped, 1 warning`。
- Ruff：通过。
- compileall：通过。
- JavaScript `node --check`：通过。
- `git diff --check`：通过。
- 本地 `master` 与 Gitee `origin/master` 一致。

## 停机预检、备份与两次一致预览

- 启动前端口 8765：无监听。
- SQLite schema：`9`；`PRAGMA quick_check`：`ok`；WAL：`0` 字节。
- account/shop：启用且关联一致；review batch：`1` / `approved`。
- 启动前活动 submission run：`0`；安全候选数：`53`。
- 备份：`repair.before-ten-item-submit-20260722-143557.sqlite3`。
- 备份字节数：`1982464`。
- 备份 SHA-256：`7E633E67F14D87976E86A8849A4C57A951E96B74A6A17E85356EEAD3EC5EEB46`。
- 两次离线预览及在线预览的顺序、task、item、offer 与 digest 完全一致。
- selection digest：`50fdc0a7addc16d3b905a6f14cf67002ef9d73337e904cfaee73bd4f9d4b0de5`。
- 固定目标顺序：
  1. task `12`、item `5481430025`、offer `CJB3750A3@#839`。
  2. task `13`、item `5481429429`、offer `CJB2414A5@#839`。
  3. task `14`、item `5481429425`、offer `CJB2414A4@#839`。
  4. task `15`、item `5481425572`、offer `CJA6658A3@#839`。
  5. task `16`、item `5481425551`、offer `CJA6658A27@#839`。
  6. task `17`、item `5481425331`、offer `CJA6658A23@#839`。
  7. task `18`、item `5481425232`、offer `CJA6658A19@#839`。
  8. task `19`、item `5481425217`、offer `CJA6658A9@#839`。
  9. task `20`、item `5481425196`、offer `CJA6658A29@#839`。
  10. task `21`、item `5481425195`、offer `CJA6658A31@#839`。
- 真实启动请求仅发送一次；创建 run `22`。

## 运行结果

- run state：`stopped`；stop requested：`true`。
- run error type：`SubmissionContractChanged`。
- 第 1 项 task `12` / item `5481430025`：`failed` / `failed_safe`。
- 第 1 项 repair task：`page_changed`；attempts：`1`。
- 第 1 项 `submission_started_at`：不存在；`submitted_at`：不存在。
- 第 2 至第 10 项：仍为 `pending`，没有继续执行。
- 自动重试：`0`；启动请求重发：`0`。

## 已确认根因与远程写入边界

- 安全证据为 `reason_code=unexpected_write`、method `POST`、path `/api/logs-gateway/input`。
- 正式批次通过旧 `RepairWorker` + `BrowserRequestTransport` 捕获/重放路径运行；已经在单件和三件试运行中成功的 `RealTitleSubmitter` 条件回读路径只在 `real_contract_diagnostic=true` 时启用。
- `reserve_batch` 又明确拒绝 diagnostic 模式，因此当前正式十商品批次实际上不能复用条件回读路径。
- 捕获器将所有浏览器 POST 在本地 `route.fulfill(...)`，不向 Ozon 传输；发现 `/api/logs-gateway/input` 后返回本地 409 并抛出 `UnexpectedWriteRequest`。
- `RepairWorker` 在捕获与校验全部成功后才执行 `replay_draft` / `replay_final`；本次异常发生在该边界之前，且数据库未记录 submission started 或 submitted 时间。
- 结论：本次十商品批次没有向 Ozon 重放标题更新，也没有发送审核提交；10 个目标均未完成远程写入。

## 收尾

- 本轮服务与 account 1 项目专属 Chrome 进程树：已结束。
- 端口 8765：无监听。
- 活动 submission run：`0`。
- WAL：`0` 字节。
- `PRAGMA quick_check`：`ok`。
- 未记录标题正文、Cookie、token、API key、CSRF 值、认证请求头、请求体或原始响应。
