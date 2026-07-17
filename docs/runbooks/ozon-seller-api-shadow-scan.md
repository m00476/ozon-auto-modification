# Ozon Seller API 影子扫描运行手册

本功能只读取 Ozon 官方 Seller API，用于独立保存和观察商品错误数据。它不修改 Ozon 商品，不生成标题候选，不进入审核或提交链路，也不能替代 Seller 页面上的错误原因判断。

## 固定边界

- 目标：account 1、internal shop 1、Ozon-839。
- 凭据：Windows 凭据管理器，service `ozon-title-repair`。
- 只允许：`POST https://api-seller.ozon.ru/v3/product/list` 和 `POST https://api-seller.ozon.ru/v3/product/info/list`。
- 单次上限：100 个商品。
- 结果只写入：`seller_api_shadow_runs`、`seller_api_shadow_products`、`seller_api_shadow_errors`。
- 本地 GET API 不返回原始响应快照。
- 不得调用 `seller.ozon.ru`、`xapi.ozon.ru` 或任何 import、update、attribute-update 接口。
- 不得由该扫描启动 Chrome、Playwright、浏览器登录、候选生成、审核或提交。

账号、店铺、启用状态、归属关系、Client-Id、响应结构、数量、分页游标、超时或 HTTP 状态存在任何歧义时，扫描必须失败关闭。失败运行只能用于诊断；修正配置后新建运行，禁止把失败运行直接改成 completed。

## 2026-07-17 Ozon-839 真实只读验收

- 数据库：`data/live-pilot-2026-07-15-03/repair.sqlite3`。
- 一致性备份：`data/live-pilot-2026-07-15-03/backups/repair-before-seller-api-shadow-20260717-181132.sqlite3`。
- 影子运行：run 1，状态 completed，请求上限 100。
- list/info：100 / 100，集合完全对齐，`has_next_page=true`。
- 明确 errors 商品：97；statuses 回退商品：3。
- 明确 errors 对象：114；持久化归一化错误/状态记录：117。
- 原始快照 SHA-256 复算：通过。
- SQLite `integrity_check`：ok；外键违规：0。
- API key 未出现在快照中。Client-Id 不是密钥，且可能作为业务标识出现在官方响应中。

扫描前后旧业务表计数完全一致：

| 表 | 扫描前 | 扫描后 |
| --- | ---: | ---: |
| `product_errors` | 100 | 100 |
| `repair_tasks` | 64 | 64 |
| `translations` | 9 | 9 |
| `candidate_review_batches` | 1 | 1 |
| `candidate_review_samples` | 11 | 11 |
| `submission_runs` | 16 | 16 |
| `submission_run_items` | 1024 | 1024 |

submission run 16 扫描前后均为 `stopped`。

## 五个样本的 Seller 页面核对

| offer_id | 官方 API 归一化结果 | Seller 页面结果 | 结论 |
| --- | --- | --- | --- |
| `CDHB3239GYlot100` | `statuses`，validation success | 商品详情无“商品中的错误”标记 | 回退状态不是标题错误 |
| `CDHB3239WTlot100` | `statuses`，validation success | 商品详情无“商品中的错误”标记 | 回退状态不是标题错误 |
| `CDHB3239BLlot100` | `statuses`，validation success | 商品详情无“商品中的错误”标记 | 回退状态不是标题错误 |
| `KDHG7095P20@#839` | `errors`：`DESCRIPTION_DECLINE` / `description` | 严重错误为“图像—主图没有显示商品，或者商品照片与名称不符” | API 错误码不能等同页面错误含义 |
| `KDHG7095P10@#839` | `errors`：`DESCRIPTION_DECLINE` / `description` | 严重错误为“图像—主图没有显示商品，或者商品照片与名称不符” | API 错误码不能等同页面错误含义 |

本次技术验收证明只读采集、隔离存储、脱敏和失败关闭有效；同时否定了“官方 API 错误对象可直接代替 Seller 页面错误提示”的业务假设。除非后续取得并验证能返回 Seller 页面同源错误含义的官方字段或接口，否则影子数据不得自动判定标题错误，也不得生成修复任务。

## 操作与恢复

1. 在本地页面选择 account 1 和 Ozon-839。
2. 点击“官方 API 影子扫描（只读，最多 100 个）”并确认。
3. 只查看影子运行摘要和归一化记录，不把它们合并进现有修复表。
4. 失败时查看该失败运行的脱敏错误类型和错误摘要。
5. 修正凭据或配置后发起新运行；不得编辑历史运行状态，不得通过浏览器提交商品来“验证”影子扫描。
