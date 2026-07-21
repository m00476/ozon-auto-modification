# Ozon-839 单商品真实诊断验收证据（2026-07-21）

## 授权与固定范围

- 用户已明确批准实现并执行一次 Ozon-839 单商品真实诊断。
- account：`1`
- shop：`1`
- company：`3510821`
- review batch：`1`
- task：`4`
- item：`5481489522`
- 最大商品数：`1`
- 最大尝试次数：`1`
- 自动重试：禁用
- 代码提交：`83f892428bb483943e2a11ee6f2a1a97f0c3295a`
- 启动模式：`--enable-submission --real-contract-diagnostic`

## 离线完成门

- 修改前基线：`971 passed, 1 skipped, 1 warning`
- 聚焦验收：`120 passed, 1 warning`
- 功能分支全量：`995 passed, 1 skipped, 1 warning`
- 合并后 master 全量：`995 passed, 1 skipped, 1 warning`
- Ruff：通过
- compileall：通过
- `git diff --check`：通过
- 已知警告：Starlette/httpx 弃用警告

## 只读预检

- SQLite schema：`9`
- `PRAGMA quick_check`：`ok`
- account/shop：已启用且关联一致
- company：`3510821`
- review batch：`approved`
- 活动 submission run：`0`
- WAL：存在，`0` 字节
- 8765 监听：无
- 连续两次预览：一致
- 预览 task/item：`4` / `5481489522`
- selection digest：`ed6f3fce46fb6d34b3940cbf84eedf89d9f1b080fa94a1092cc7b0b4a3f072aa`

## 停机备份

- 文件：`data/live-pilot-2026-07-15-03/backups/repair.before-single-diagnostic-20260721-150055.sqlite3`
- 字节数：`1363968`
- SHA-256：`296a76acb7377cd20c5066d570f69f5c88418c067f1d6230f2c4a9f4a6f18c25`
- 源/备份大小与 SHA-256：一致

## 登录与目标门

- account 1 专属 Chrome：已激活
- 登录状态：`authenticated`
- company gate：通过；服务在 Worker 执行前完成 company `3510821` 校验
- 本地预览与停机预览：task、item、digest 全部一致
- 启动请求：仅发送一次
- 启动响应：HTTP `202`

## 真实运行结果

- run ID：`18`
- run state：`stopped`
- stop requested：`true`
- run 创建：`2026-07-21T07:03:14.933085+00:00`
- item 开始：`2026-07-21T07:03:18.955402+00:00`
- submission started：`2026-07-21T07:03:29.558857+00:00`
- item 完成：`2026-07-21T07:03:35.690313+00:00`
- run 完成：`2026-07-21T07:03:35.902510+00:00`
- run item 数：`1`
- item state：`submitted`
- phase：`submitted`
- update acknowledgement：`true`
- draft acknowledgement：`true`
- error type：无
- contract failure：无
- repair task status：`submitted`
- attempts：`1`
- 第二商品：未创建、未领取、未尝试
- 重试：`0`

双回执表示 Ozon 接受了标题更新请求，不表示平台审核已经通过。

## 敏感信息边界

本证据没有记录标题正文、Cookie、token、API key、CSRF 值、请求头、请求体、原始响应或浏览器凭据。

## 收尾

- 本轮服务 PID：已结束
- 本轮服务子进程树：已结束
- account 1 本轮专属 Chrome：已结束
- 员工其他 Chrome：未按名称处理
- 8765 监听：无
- 活动 submission run：`0`
- WAL：`0` 字节
- `PRAGMA quick_check`：`ok`
- run 18 item 数：`1`
- run 18 submitted 数：`1`

隔离开发工作树已从 Git 注销，已合并分支已删除。Windows ACL 阻止删除其残留只读目录；该目录不再受 Git 管理，不参与本次或后续运行。
