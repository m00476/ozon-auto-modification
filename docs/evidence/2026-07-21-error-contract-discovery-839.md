# Ozon-839 页面错误契约只读验收证据

## 结论

- 验收结果：`failed`（安全停止）
- 失败类型：`write_request_blocked`
- 安全结果：一个未在已证实只读白名单中的 Seller POST 在网络发送前被守卫阻断，系统按潜在写请求处理；未修改商品、未发送审核、未创建候选或提交运行。
- 处理决定：依照运行手册立即停止，不重试、不扩大 POST 白名单、不放宽页面或身份校验。

## 运行范围

- 运行日期：2026-07-21（Asia/Shanghai）
- 固定目标：`account_id=1`、`shop_id=1`、Ozon-839
- 预期公司 ID：`3510821`
- 请求样本数：30
- 实际运行次数：1
- 提交开关：关闭
- 登录预检：`authenticated`
- 一致性备份：运行前已完成，备份未纳入 Git

本地控制台已选择固定账号和店铺。控制台浏览器的确认框自动化通道超时后，数据库和服务日志确认没有创建运行；随后仅调用一次该按钮对应的本地 POST 接口，请求体仍固定为账号 1、店铺 1、30 个样本和显式确认。没有调用扫描、候选、审核、金丝雀或提交接口。

## 运行结果

| 字段 | 结果 |
| --- | --- |
| 本地运行 ID | 1 |
| 最终状态 | `failed` |
| 最终阶段 | `finished` |
| 观察响应数 | 0 |
| 去重候选数 | 0 |
| 有效样本数 | 0/30 |
| 匹配 / 不匹配 / 页面缺失 | 0 / 0 / 0 |
| 契约方法、路径、字段路径 | 未形成 |
| 契约指纹 | 未形成 |
| 安全错误 | `write_request_blocked` |
| 被阻断 POST 是否传输 | 否；守卫在发送前中止 |

因此，本次运行不能判定为 `validated`、`rejected` 或 `insufficient_samples`；它是在采样开始前按安全策略失败。

## 旧业务数据隔离核对

运行前后下列旧业务表的总数和状态分布完全一致：

| 表 | 运行前 | 运行后 | 状态摘要 |
| --- | ---: | ---: | --- |
| `product_errors` | 100 | 100 | — |
| `repair_tasks` | 64 | 64 | ready 62；page_changed 1；submitted 1 |
| `translations` | 9 | 9 | — |
| `candidate_review_batches` | 1 | 1 | approved 1 |
| `candidate_review_samples` | 11 | 11 | — |
| `submission_runs` | 16 | 16 | stopped 14；stopped_uncertain 2 |
| `submission_run_items` | 1024 | 1024 | pending 1007；failed 14；uncertain 2；submitted 1 |
| `runs` | 4 | 4 | — |
| `seller_api_shadow_runs` | 1 | 1 | completed 1 |
| `seller_api_shadow_products` | 100 | 100 | — |
| `seller_api_shadow_errors` | 117 | 117 | new 3；其余 114 |

只有隔离的错误契约发现表新增了 1 条失败运行；样本表新增 0 条。

## 后续门槛

当前证据不能判定被阻断 POST 一定是商品写接口；它也可能是页面辅助型只读 POST。由于规范化路径按安全设计未写入持久化结果，在再次进行真实页面发现前，必须先通过独立诊断确认该路径及其只读/写入语义。不得根据本次失败猜测接口或直接加入白名单。任何新的真实运行仍需单独授权。

本报告不包含 Cookie、令牌、邮箱、请求头、请求体、原始响应、完整商品错误文字、商品/货号清单、截图、浏览器配置或数据库路径。
