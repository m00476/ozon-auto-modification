# 本地运维说明

固定三商品真实提交试运行请严格按照
[`docs/runbooks/ozon-839-three-item-live-pilot.md`](runbooks/ozon-839-three-item-live-pilot.md)
执行；必须先完成双预览一致性检查并重新取得当次授权。

## Ozon-839 页面错误契约发现

此功能只用于确认 Ozon Seller 页面中“名称/标题错误”的只读数据契约，不修改商品标题，也不授权提交或发送审核。

### 运行前提

- 员工已在账号 1 的专属 Chrome 中人工登录，登录状态有效；验证码仅在登录失效时人工处理。
- 目标固定为 `account_id=1`、`shop_id=1`（Ozon-839），不能改为其他账号或店铺。
- 本机页面语言必须为 `zh-Hans`，Seller 公司 ID 必须与店铺配置一致。
- 在本地控制台的“Ozon-839 页面错误契约发现”区域点击开始按钮，并确认严格采集 30 个样本。

开始请求只执行目标、会话和登录预检；通过后立即返回 HTTP 202 和本地运行 ID。实际只读发现作为受账号互斥锁保护的后台任务继续执行，控制台约每秒读取一次进度。生产进程启动时会先把上次异常退出遗留的 `running` 发现标记为 `failed/finished`，错误类型固定为 `interrupted_by_restart`，再启动浏览器服务；关闭本地服务时会先取消并等待本进程的发现任务安全落库，再关闭浏览器会话。

### 阶段与进度

SQLite schema v8 在 `error_contract_discovery_runs.stage` 保存严格阶段：`listening`（监听）、`filtering`（筛选）、`page_comparison`（页面对照）、`finalizing`（结束落库）、`finished`（终态）。界面中的“预检”只表示 POST 尚未创建运行，不写入数据库；预检失败不会产生 run。

运行中持久化观察响应数、去重后可比较候选数（最多 30）、有效样本 `n/30`、匹配、不匹配和缺失数。阶段和计数只能向前推进；进入 `finalizing` 前必须完成全部候选对照。任何 validated、rejected、insufficient_samples、failed 或取消终态都固定为 `finished`，终态不再接受进度更新。

### 结果状态

- `validated`：严格达到 30/30，30 条页面可见错误与接口错误完全匹配，契约路径一致，且没有安全违规。
- `rejected`：样本文本、方法、路径或字段路径不一致；不得把此状态人工改为通过。
- `insufficient_samples`：当前店铺可用样本不足 30 条。保留实际样本数并停止，不得从其他店铺补样。
- `failed`：登录、账号/店铺、公司、语言、来源、观察超时或安全守卫失败；排查原因后重新启动新任务。

上述四种终态会停止控制台轮询并恢复开始按钮。轮询网络错误也会安全停止，只影响本地进度显示，不会触发重试或任何 Ozon 写操作。账号或店铺切换会清除定时器和结果代次，旧请求不得回填到新目标。

### 数据边界

#### SQLite 本地证据

发现数据库会保留两层证据：

- 任务级：账号和店铺 ID、状态、请求/响应/候选/有效/匹配/不匹配/缺失计数、规范化的契约方法/路径/字段路径、契约指纹、开始/完成时间以及脱敏后的失败类型和消息。
- 样本级：样本顺序、`item_id`、`offer_id`、响应方法、精确响应路径、精确字段路径、规范化后的 `interface_error_text` 和 `page_error_text`、两者的 SHA-256、比较结果、是否包含标题关键词、可选的错误代码/属性 ID/错误字段以及观察/比较时间。

这些字段只进入隔离的 `error_contract_discovery_runs` 和 `error_contract_discovery_samples` 表，用于复核接口证据与页面可见证据是否一致。

#### GET API 安全投影

本地 GET API 返回任务级结果，以及样本的 ID、方法、路径、规范化后的 `interface_error_text` 和 `page_error_text`、哈希、比较结果、非秘密错误元数据和时间，供员工逐条人工复核。它不返回原始响应、请求体、请求头或任何登录秘密。控制台仅通过 `textContent` 显示文字，页面缺失使用“页面未显示对应错误”占位。

禁止保存或返回：Cookie、访问令牌、刷新令牌、Authorization/CSRF 请求头、完整请求头、请求体、原始响应、截图及其他登录秘密。发现流程不得写入 `product_errors`、`repair_tasks`、`translations`、候选审核、提交、通用 `runs` 或 Seller API shadow 表。

### 紧急停止

只读守卫在安装页面路由前，通过 Chromium CDP 临时绕过 Service Worker；无法启用该边界时不会进入页面操作。守卫只允许 Seller 同源的 `GET`、`HEAD`、`OPTIONS`，以及已有真实证据证明为发现链必需的两个精确只读 POST 路径：`/api/v1/products/list-by-filter` 和 `/api/v1/get-item-attribute-model`。路径判断以 Chromium 实际发出的最终规范化 URL 为边界，仍拒绝浏览器保留的百分号编码歧义和双斜杠路径。白名单 POST 使用禁止自动重定向的受控读取；任何 3xx 或读取失败都会阻断，不能继续到重定向目标。其他 Seller 同源 `POST` 以及全部 `PUT`、`PATCH`、`DELETE` 会在网络发送前阻断，并以 `write_request_blocked` 安全结束本次任务。出现此状态后立即停止重试，保留本地发现记录，检查页面或程序为何触发未授权请求；在原因明确并通过本地测试前，不得继续真实页面发现。

本阶段不修改商品标题、不点击“发送进行审核”，也不构成任何真实提交授权。真实 Ozon-839 只读验收必须作为独立任务再次明确批准。

商品详情页只接受规范 Seller origin 和精确商品路径。无 query 的 canonical URL 始终允许；query 仅允许一次性的 `__rr=<正整数>` 和/或 `draftId=<小写规范 UUID>`。未知、重复、空值、百分号编码混淆、显式端口、userinfo 或 fragment 一律失败关闭。
