# Ozon-839 条件回读单商品真实金丝雀证据

## 授权与边界

- 日期：2026-07-22（Asia/Shanghai）
- 用户已明确确认执行 Ozon-839 单商品真实金丝雀。
- 固定目标：account `1`、shop `1`、company `3510821`、review batch `1`。
- 最大商品数：`1`。
- 最大尝试次数：`1`，禁止自动重试。
- 启动模式：`--enable-submission --real-contract-diagnostic`。
- 运行代码：`master`，commit `926fff1e8d5d2ff42ddb236ee85ed7f2ae0be176`。

## 停机预检与备份

- SQLite schema：`9`。
- `PRAGMA quick_check`：`ok`。
- account/shop：启用且关联一致。
- company：`3510821`。
- review batch：`1` / `approved`。
- 启动前活动 submission run：`0`。
- 启动前安全候选数：`57`。
- 固定候选：task `8`、item `5481479523`、offer `CJB2901A5@#839`。
- selection digest：`becc193f668b7a3791b2bb6e3e19749d45c79c5a6f1e2210305514e1483ae46e`。
- 备份：`repair.before-conditional-readback-canary-20260722-135830.sqlite3`。
- 备份字节数：`1712128`。
- 备份 SHA-256：`3F53B276089A78CBB0C9ADA199ED95BAAD92A6F1605B7C0EC0735F0B864321E9`。
- 备份与源文件大小、SHA-256 一致。

## 登录与启动

- account 1 项目专属 Chrome 登录状态：`authenticated`。
- 停机预览与在线预览的 task、item、selection digest 完全一致。
- 真实启动请求仅发送一次。
- 启动响应：HTTP `202`，run `20`。
- 未发送第二次启动请求，未处理第二个商品。

## 真实运行结果

- run state：`stopped`（单商品诊断完成后终止，不继续批次）。
- stop requested：`true`。
- run error type：无。
- item state / phase：`submitted` / `submitted`。
- update acknowledgement：`true`。
- complete/draft acknowledgement：`true`。
- item error type：无。
- repair task status：`submitted`。
- attempts：`1`。
- submitted_at：已写入。

## 条件回读证据

- 提交按钮点击次数：`1`。
- verification page：单一页面。
- readback attempt count：`1`。
- read failure count：`0`。
- elapsed：`3532 ms`。
- terminal reason：`verified`。
- changed fields：仅 `title`。
- contract event count：`47`。
- 敏感字段键计数：`0`。

本次在 15 秒上限内于 3.532 秒满足远端标题、受保护字段及双回执条件并提前结束；结果表示 Ozon 已接受本次标题更新，不表示平台审核已经通过。

## 收尾

- 本轮服务与 account 1 项目专属 Chrome 进程：已结束。
- 端口 8765：无监听。
- 活动 submission run：`0`。
- WAL：`0` 字节。
- `PRAGMA quick_check`：`ok`。
- 未记录标题正文、Cookie、token、API key、CSRF 值、请求头、请求体或原始响应。
