# 本地运维说明

## Ozon-839 页面错误契约发现

此功能只用于确认 Ozon Seller 页面中“名称/标题错误”的只读数据契约，不修改商品标题，也不授权提交或发送审核。

### 运行前提

- 员工已在账号 1 的专属 Chrome 中人工登录，登录状态有效；验证码仅在登录失效时人工处理。
- 目标固定为 `account_id=1`、`shop_id=1`（Ozon-839），不能改为其他账号或店铺。
- 本机页面语言必须为 `zh-Hans`，Seller 公司 ID 必须与店铺配置一致。
- 在本地控制台的“Ozon-839 页面错误契约发现”区域点击开始按钮，并确认严格采集 30 个样本。

### 结果状态

- `validated`：严格达到 30/30，30 条页面可见错误与接口错误完全匹配，契约路径一致，且没有安全违规。
- `rejected`：样本文本、方法、路径或字段路径不一致；不得把此状态人工改为通过。
- `insufficient_samples`：当前店铺可用样本不足 30 条。保留实际样本数并停止，不得从其他店铺补样。
- `failed`：登录、账号/店铺、公司、语言、来源、观察超时或安全守卫失败；排查原因后重新启动新任务。

### 数据边界

#### SQLite 本地证据

发现数据库会保留两层证据：

- 任务级：账号和店铺 ID、状态、请求/响应/候选/有效/匹配/不匹配/缺失计数、规范化的契约方法/路径/字段路径、契约指纹、开始/完成时间以及脱敏后的失败类型和消息。
- 样本级：样本顺序、`item_id`、`offer_id`、响应方法、精确响应路径、精确字段路径、规范化后的 `interface_error_text` 和 `page_error_text`、两者的 SHA-256、比较结果、是否包含标题关键词、可选的错误代码/属性 ID/错误字段以及观察/比较时间。

这些字段只进入隔离的 `error_contract_discovery_runs` 和 `error_contract_discovery_samples` 表，用于复核接口证据与页面可见证据是否一致。

#### GET API 安全投影

本地 GET API 返回任务级结果，以及样本的 ID、方法、路径、哈希、比较结果、非秘密错误元数据和时间。GET API 不返回完整错误文本，即不返回 SQLite 中的 `interface_error_text` 或 `page_error_text`，也不返回原始响应或请求内容。

禁止保存或返回：Cookie、访问令牌、刷新令牌、Authorization/CSRF 请求头、完整请求头、请求体、原始响应、截图及其他登录秘密。发现流程不得写入 `product_errors`、`repair_tasks`、`translations`、候选审核、提交、通用 `runs` 或 Seller API shadow 表。

### 紧急停止

只读守卫只允许 Seller 同源的 `GET`、`HEAD`、`OPTIONS`，以及已有真实证据证明为发现链必需的两个精确只读 POST 路径：`/api/v1/products/list-by-filter` 和 `/api/v1/get-item-attribute-model`。其他 Seller 同源 `POST` 以及全部 `PUT`、`PATCH`、`DELETE` 会在网络发送前阻断，并以 `write_request_blocked` 安全结束本次任务。出现此状态后立即停止重试，保留本地发现记录，检查页面或程序为何触发未授权请求；在原因明确并通过本地测试前，不得继续真实页面发现。

本阶段不修改商品标题、不点击“发送进行审核”，也不构成任何真实提交授权。真实 Ozon-839 只读验收必须作为独立任务再次明确批准。
