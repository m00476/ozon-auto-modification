# Ozon Seller API 影子扫描设计

## 目标

为账号 1、店铺 Ozon-839（数据库内部 `shop_id=1`）建立首个官方 Ozon Seller API 真实只读扫描路径。首轮最多读取 100 个 `VALIDATION_STATE_FAIL` 商品，保存规范化错误数据和脱敏原始响应快照，但不覆盖现有浏览器扫描数据，不生成修复候选，不修改或提交 Ozon 商品。

本阶段是后续替换浏览器内部接口的验证层。只有影子数据与业务页面核对通过后，才会另行设计主扫描切换和官方商品更新。

## 已验证事实

- Ozon-839（内部 `shop_id=1`）的 `Client-Id` 与 `Api-Key` 已保存到 Windows Credential Manager，service name 为 `ozon-title-repair`。
- 账号 1 使用的凭据名称为：
  - `ozon_seller_client_id_account_1`
  - `ozon_seller_api_key_account_1`
- 从凭据管理器回读后，`POST https://api-seller.ozon.ru/v3/product/list` 认证成功。
- 使用 `visibility=VALIDATION_STATE_FAIL`、`limit=100` 的真实只读请求返回 100 个商品并存在下一页。
- `POST https://api-seller.ozon.ru/v3/product/info/list` 对这 100 个 `offer_id` 返回 100 个详情。
- 其中 97 个商品具有非空 `errors`，共 114 个错误对象；3 个商品需要保留 `statuses` 作为兜底证据。
- 桌面明文凭据文件已经删除；删除后再次从 Credential Manager 调用官方 API 仍认证成功。

## 非目标

本阶段明确不做：

- 不调用 `/v3/product/import`、`/v1/product/attributes/update` 或任何 Ozon 更新接口；
- 不恢复或继续 run 16；
- 不启动 Playwright、Chrome 或浏览器 profile；
- 不读取、捕获或重放 `seller.ozon.ru`、`xapi.ozon.ru` 的内部请求；
- 不覆盖现有商品快照、错误任务、候选标题、审核批次或提交运行；
- 不为其他 200 多个账号批量创建凭据；
- 不自动定时执行影子扫描。

## 方案比较

### 方案 A：官方 API 适配器加独立影子服务（采用）

新增官方客户端、扫描器和影子仓储，通过项目现有 `ScanTarget` 选择账号与店铺。结果写入独立影子表，现有浏览器扫描和业务任务保持不变。

优点：可以真实验证官方字段而不影响现有生产数据，未来可在同一协议边界切换主数据源。缺点：短期内会同时保留旧扫描器和影子扫描器。

### 方案 B：直接替换现有 `ProductScanner`（不采用）

代码改动较少，但官方字段映射尚未经过完整业务核对。直接替换会让缺失或变化字段立即影响候选标题和任务状态。

### 方案 C：一次性独立脚本导出 JSON（不采用）

最容易快速查看结果，但会形成第二套不可复用的分页、错误处理、脱敏和账号隔离逻辑，后续仍需重新集成。

## 分支与现有代码边界

开发分支为 `codex/official-seller-api-shadow-scan`，基于 `master` 的 `87bf561` 创建。它不继承内部网页遥测修复 `076dc96`，因为官方 API 路径不需要该修复。

可复用：

- `ScanTarget(account_id, shop_id)`；
- 账号与店铺仓储及 enabled/归属校验；
- `KeyringSecretStore`；
- SQLite 连接与迁移约定；
- FastAPI 的 CSRF 门禁、脱敏器和本地页面；
- 现有运行历史的时间、状态和错误表达方式。

保持不变：

- `BrowserSessionManager`、`PageFetchTransport` 和现有 `ProductScanner`；
- 候选标题、人工审核和提交状态机；
- run 16 及其数据库记录；
- 浏览器登录和手工复核能力。

## 组件设计

### `SellerApiCredentialResolver`

输入 `account_id`，从 `KeyringSecretStore` 读取：

```text
ozon_seller_client_id_account_{account_id}
ozon_seller_api_key_account_{account_id}
```

输出仅存在于进程内存中的不可打印凭据对象。对象的 `repr` 不包含值。凭据不存在时返回明确的未配置错误。

在联网前，服务读取所选店铺的 `company_id`，要求它与 Credential Manager 中的 `Client-Id` 完全一致。账号/店铺未启用、归属不一致或 Client-Id 不一致时，禁止发出网络请求。

### `SellerApiClient`

使用注入的 `httpx.AsyncClient`，固定 base URL 为：

```text
https://api-seller.ozon.ru
```

首版路径白名单只有：

```text
POST /v3/product/list
POST /v3/product/info/list
```

调用者不能传入完整 URL，也不能选择任意 path。请求头由客户端内部构造，日志只记录脱敏后的路径、状态码、耗时和响应数量，不记录请求头或凭据。

### `OfficialProductScanner`

职责：

1. 调用商品列表，固定 `visibility=VALIDATION_STATE_FAIL`；
2. 使用 `last_id` 分页，检测重复游标；
3. 以 `offer_id + product_id` 去重；
4. 达到 100 个立即停止，即使仍有下一页；
5. 将 `offer_id` 每 100 个分组调用详情接口；
6. 要求详情数量、offer_id 集合与列表结果完全对应；
7. 将响应交给影子服务，不调用现有任务仓储。

首版 `limit` 只能是 1 至 100，页面固定发送 100。扫描器接口保留更小上限，便于单元测试和故障诊断。

### `ApiShadowScanService`

职责：

- 校验 `ScanTarget` 和凭据绑定；
- 创建影子运行；
- 调用 `OfficialProductScanner`；
- 规范化商品与错误；
- 对原始响应进行脱敏并计算 SHA-256；
- 以单一事务保存完整结果；
- 成功或失败均结束运行并记录脱敏摘要。

它不实现候选生成、审核或提交接口，也不依赖 Playwright。

## 数据模型

### `seller_api_shadow_runs`

每次请求一行，包含：

- `id`、`account_id`、`shop_id`；
- `state`: `running`、`completed`、`failed`；
- `requested_limit`；
- `list_item_count`、`info_item_count`；
- `explicit_error_item_count`；
- `status_fallback_item_count`；
- `total_error_count`；
- `has_next_page`；
- `raw_snapshot_json`、`raw_snapshot_sha256`；
- `started_at`、`completed_at`；
- `error_type`、`error_message`。

`raw_snapshot_json` 只保存 Ozon 响应体的脱敏副本，不保存 URL 查询参数、请求头或凭据。

### `seller_api_shadow_products`

每个扫描商品一行，主键为 `(run_id, product_id)`，包含：

- `offer_id`、`name`、`sku`；
- `description_category_id`、`type_id`；
- `error_source`: `errors` 或 `statuses`；
- 与运行的外键关系。

同一运行内 `offer_id` 也必须唯一。缺失 product_id 或 offer_id 时整次运行失败，不保存半批结果。

### `seller_api_shadow_errors`

保存规范化错误或状态兜底证据：

- `run_id`、`product_id`、`position`；
- `source`: `errors` 或 `statuses`；
- `code`、`field`、`attribute_id`；
- `message`、`short_description`；
- `status`、`status_failed`、`moderate_status`、`validation_status`；
- `status_name`、`status_description`、`status_tooltip`。

当 `errors` 非空时，每个 error 对象生成一行；当 `errors` 为空时，只生成一行 `statuses` 兜底记录，不把它自动分类为标题错误。

## 数据流

1. 员工在本地页面明确选择账号 1 和店铺 Ozon-839；前端提交其数据库内部主键 `shop_id=1`，不提交显示名称中的“839”。
2. 点击“官方 API 影子扫描”，确认提示中明确写明“只读、最多 100 个、不修改 Ozon”。
3. 前端发送带 CSRF 的：

```json
{
  "account_id": 1,
  "shop_id": 1,
  "limit": 100,
  "confirmed": true
}
```

4. 后端验证账号/店铺、company_id、凭据和运行互斥门禁。
5. 写入 `running` 运行行。
6. 读取列表与详情，内存中完成去重、对应关系校验、规范化和脱敏。
7. 成功时在一个事务中插入商品、错误和快照，并把运行改为 `completed`。
8. 失败时不插入商品或错误，只把运行改为 `failed` 并记录脱敏错误。
9. 页面显示运行摘要和错误类型统计；原始快照不直接渲染到页面。

## API 与页面

新增本地接口：

```text
POST /api/seller-api-shadow-scans
GET  /api/seller-api-shadow-scans/{run_id}
```

POST 必须通过 CSRF、`confirmed=true`、明确 target 和 1 至 100 的 limit。GET 返回运行摘要、规范化商品和错误，不返回 `raw_snapshot_json`。

页面增加独立按钮与结果区域，显示：

- 运行 ID 和状态；
- 列表/详情数量；
- 明确错误商品数量；
- 状态兜底商品数量；
- 错误 code/field/attribute_id 统计；
- 脱敏失败原因。

按钮不复用现有浏览器扫描 POST，也不显示、编辑或提交候选标题。

## 错误处理与重试

- 400、401、403、404：不重试，运行失败；
- 429、502、503、504：最多重试一次；优先遵循 `Retry-After`，等待上限 5 秒；
- 连接和读取超时：最多重试一次；
- 其他状态码或非 JSON 响应：不重试；
- 响应结构、分页游标、数量或标识集合不一致：fail closed；
- 重试只适用于这两个业务只读 POST，永远不会扩展到写接口。

任何失败都保留上一次 completed 影子运行，不覆盖旧数据，也不影响现有业务表。

## 安全与脱敏

- 凭据只保存在 Windows Credential Manager；
- 凭据对象不可打印，日志过滤器登记 Api-Key 为 known secret；
- 原始快照在写库前递归移除 `api-key`、`authorization`、`cookie`、`token`、`password`、`secret`、`email` 等敏感键和值；
- HTTP 客户端不接受调用方提供认证头；
- 官方 host 和两个 path 均为常量；
- 单账号同一时间只允许一个影子扫描；
- 页面使用 `textContent` 渲染 Ozon 返回文本；
- 数据库、日志和 API 响应均不暴露 Credential Manager 的字段值。

## 测试设计

实现必须测试先行，覆盖：

1. 凭据缺失时不联网；
2. Client-Id 与 shop company_id 不一致时不联网；
3. 客户端只能调用固定 host 和两个固定 path；
4. 请求头正确注入但不会出现在异常、repr 或日志；
5. 100 个上限、分页停止、重复游标和重复商品；
6. 列表与详情 offer_id 集合不一致时整次失败；
7. 97/3 不是代码常量，任意 `errors`/`statuses` 组合都能正确映射；
8. `errors=[]` 时只保存 statuses 兜底，不分类为标题错误；
9. 401/403 不重试，429/临时 5xx/超时最多重试一次；
10. 原始快照递归脱敏且 SHA-256 可复算；
11. 数据库成功事务完整，失败事务不留下半批商品；
12. POST 的 CSRF、confirmed、target、limit 和并发门禁；
13. 页面安全渲染和旧按钮请求路径不变；
14. 生产依赖构建影子服务时不创建 Playwright 或 Chrome。

完成聚焦测试后运行完整 pytest、Ruff、compileall 和 `git diff --check`。

## 真实验收

本地门禁全部通过后，仅对账号 1/店铺 Ozon-839（内部 `shop_id=1`）执行一次真实扫描：

- limit 必须为 100；
- 扫描前记录现有商品快照、任务、候选、审核和提交表的行数；
- 扫描后这些行数与状态完全不变；
- 影子运行为 completed，列表数和详情数一致且不超过 100；
- 脱敏快照 SHA-256 可复算；
- 至少抽样核对 5 个 offer_id 的错误文本与 Ozon 后台含义；
- 没有 Playwright/Chrome 进程由本次扫描启动；
- 网络调用仅限 `api-seller.ozon.ru` 的两个已批准 path；
- 不调用任何 import、update、attributes update 或内部接口。

真实验收完成后仍不自动切换主数据源。切换现有候选生成和后续官方提交需要新的设计与批准。

## 验收标准

- Ozon-839（内部 `shop_id=1`）可以在不登录 Chrome 的情况下获取最多 100 个错误商品和详情；
- 影子数据与现有业务数据完全隔离；
- 凭据不出现在文件、数据库、日志、页面或测试产物中；
- 明确错误与 status 兜底不会混淆；
- 任一边界异常 fail closed，且没有半批影子商品；
- 真实运行前后没有任何 Ozon 商品写入和现有提交状态变化。
