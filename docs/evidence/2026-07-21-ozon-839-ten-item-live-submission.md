# Ozon-839 十商品真实提交验收证据（2026-07-21）

## 固定范围

- 授权语句：已在本次运行前收到逐字一致的“开始 Ozon-839 十商品真实提交”。
- account：`1`
- shop：`1`
- company：`3510821`
- review batch：`1`
- limit：`10`
- 代码提交：`07dcfbee64fb26fbd321cea491e02c7b1eace473`
- 功能分支：`codex/ozon-839-ten-item-batch-submit`
- 启动模式：`--enable-submission`，未启用 `--real-contract-diagnostic`

## 实盘前完成门

- 全量测试：`963 passed, 1 skipped, 1 warning`
- Ruff：通过
- compileall：通过
- JavaScript 语法检查：通过
- Git 差异检查：通过
- 跟踪文件：干净
- 启动前 8765 监听：无
- 启动前 WAL：存在，长度 `0` 字节
- 数据库 schema：启动前 `8`，服务按既有迁移升级后 `9`
- 登录状态：`authenticated`
- 页面请求观测 company：`3510821`

## 停机备份

- 文件：`data/live-pilot-2026-07-15-03/backups/repair.before-ten-item-submit-20260721-115709.sqlite3`
- 源/备份字节数：`1351680` / `1351680`
- 源/备份 SHA-256：`d0f8f2393ed1d5977638a5dcc3e10c5572f279dd41ceb1a3107aa083140f2421`

## 固定预览

- 审核批次状态：`approved`
- 批次候选摘要：`704d0b46a86409f53c342287d4cabce241aaa5c43676cd933b3992b04c7fd21c`
- 十商品选择摘要：`3d45ad615a9aab38927375569ee392001c533fa59248bdee2d7514597dd2097c`
- 任务 ID（顺序）：`3, 4, 5, 6, 7, 8, 9, 10, 11, 12`
- 商品 ID（顺序）：`5481494436, 5481489522, 5481479794, 5481479593, 5481479589, 5481479523, 5481479513, 5481479346, 5481437479, 5481430025`
- 停机只读预览与在线本地预览：数量、顺序、标题长度/哈希和选择摘要一致

## 真实运行结果

- 本地启动请求：仅发送一次
- 启动响应：HTTP `202`
- run ID：`17`
- 开始：`2026-07-21T12:02:48+08:00`
- 结束：`2026-07-21T12:03:27+08:00`
- 运行状态：`stopped`
- stop requested：`true`
- 总项目：`10`
- `submitted`：`0`
- `failed`：`1`
- `uncertain`：`0`
- `pending`：`9`
- `processing`：`0`
- 重复尝试：`0`

第 1 项（task `3`、item `5481494436`）在 `preflight` 阶段失败：

- item state：`failed`
- phase：`failed_safe`
- error type：`SubmissionContractChanged`
- error summary：`captured submission template is invalid`
- update acknowledgement：无
- draft acknowledgement：无
- draft saved at：无
- submission started at：无
- submitted at：无
- attempts：`1`

后续 9 项保持 `pending` / `ready`、`attempts=0`、`submitted_at` 为空。程序将提交契约
变化视为致命条件，因此没有继续，也没有重试。

## 远端核对

本次 `submitted=0`，没有可核对的已提交标题或审核状态。页面 company 的只读核验在
启动前完成。由于第 1 项证据明确显示草稿保存和最终提交均未开始，本次不声明任何 Ozon
标题已被修改。

## 敏感信息边界

本证据未记录 Cookie、token、API key、请求头、请求体、原始响应、完整标题、浏览器
凭据或账号截图。

## 收尾验证

- SQLite `PRAGMA quick_check`：`ok`
- 活动 submission run：`0`
- post-run WAL：`0` 字节
- 8765 监听：`0`
- 本项目服务进程：已停止
- account 1 托管 Chrome：已停止
- 员工其他普通 Chrome：未处理
