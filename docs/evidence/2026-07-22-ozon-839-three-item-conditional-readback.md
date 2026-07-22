# Ozon-839 三商品条件回读真实试运行证据

## 授权与固定范围

- 日期：2026-07-22（Asia/Shanghai）。
- 授权语句：`批准对 Ozon-839 按当前 selection_digest 执行固定三商品真实提交`。
- 固定目标：account `1`、shop `1`、company `3510821`、review batch `1`。
- 固定数量：`3`，不补充第四个商品。
- 每件最大尝试次数：`1`，禁止自动重试。
- 审核人：马允杰。
- 启动模式：`--enable-submission --real-contract-diagnostic`。
- 运行代码：`master`，commit `5c76caf468517b646029a1b984cbcd8791091d2a`。

## 离线完成门

- pytest：`1060 passed, 1 skipped, 1 warning`。
- Ruff：通过。
- compileall：通过。
- JavaScript `node --check`：通过。
- `git diff --check`：通过。
- 本地 `master` 与 Gitee `origin/master` 一致。
- 已知警告：Starlette/httpx 弃用警告。

## 停机预检与备份

- 端口 8765：无监听。
- account 1 项目专属 Chrome：无占用。
- SQLite schema：`9`。
- `PRAGMA quick_check`：`ok`。
- WAL：`0` 字节。
- account/shop：启用且关联一致。
- company：`3510821`。
- review batch：`1` / `approved`。
- 启动前活动 submission run：`0`。
- 启动前安全候选数：`56`。
- 备份：`repair.before-three-item-conditional-readback-20260722-141621.sqlite3`。
- 备份字节数：`1777664`。
- 备份 SHA-256：`CA5CD322AA9C169C55BC995EA2EFC41EEF2D93F24861D53D8322A7DBB936AA8D`。
- 源文件与备份的字节数、SHA-256 一致。

## 两次一致预览

- 两次在线预览数量均为 `3`。
- selection digest：`0f0ed0821de237ff4cc5f994e33ebb489f4f2f0a24929296f56a3e09a07a7e19`。
- position 1：task `9`、item `5481479513`、offer `CJB2901A1@#839`。
- position 2：task `10`、item `5481479346`、offer `CJB2901A6@#839`。
- position 3：task `11`、item `5481437479`、offer `CJB3022A1@#839`。
- 两次预览的顺序、task/item/offer 和 digest 完全一致。
- 真实启动请求仅发送一次，响应 HTTP `202`，run `21`。

## 真实运行结果

- run state：`completed`。
- stop requested：`false`。
- run error type：无。
- run item 数量：`3`。
- 状态统计：`submitted=3`、`failed=0`、`uncertain=0`、`pending=0`。
- 快照外商品：未领取；运行结束后仍有 `53` 个 ready 候选。

### position 1

- task/item：`9` / `5481479513`。
- item state / phase：`submitted` / `submitted`。
- update acknowledgement：`true`。
- complete/draft acknowledgement：`true`。
- repair task status：`submitted`；attempts：`1`。
- 提交按钮点击次数：`1`。
- readback attempt count：`1`；read failure count：`0`。
- elapsed：`3921 ms`；terminal reason：`verified`。
- changed fields：仅 `title`。
- contract event count：`56`；敏感字段键计数：`0`。

### position 2

- task/item：`10` / `5481479346`。
- item state / phase：`submitted` / `submitted`。
- update acknowledgement：`true`。
- complete/draft acknowledgement：`true`。
- repair task status：`submitted`；attempts：`1`。
- 提交按钮点击次数：`1`。
- readback attempt count：`1`；read failure count：`0`。
- elapsed：`3265 ms`；terminal reason：`verified`。
- changed fields：仅 `title`。
- contract event count：`53`；敏感字段键计数：`0`。

### position 3

- task/item：`11` / `5481437479`。
- item state / phase：`submitted` / `submitted`。
- update acknowledgement：`true`。
- complete/draft acknowledgement：`true`。
- repair task status：`submitted`；attempts：`1`。
- 提交按钮点击次数：`1`。
- readback attempt count：`1`；read failure count：`0`。
- elapsed：`3203 ms`；terminal reason：`verified`。
- changed fields：仅 `title`。
- contract event count：`45`；敏感字段键计数：`0`。

三件商品均在 15 秒上限内满足远端标题、受保护字段及双回执条件并提前结束。结果表示 Ozon 已接受标题更新，不表示平台审核已经通过。

## 收尾

- 本轮服务与 account 1 项目专属 Chrome 进程：已结束。
- 端口 8765：无监听。
- 活动 submission run：`0`。
- WAL：`0` 字节。
- `PRAGMA quick_check`：`ok`。
- 未记录标题正文、Cookie、token、API key、CSRF 值、认证请求头、请求体或原始响应。
