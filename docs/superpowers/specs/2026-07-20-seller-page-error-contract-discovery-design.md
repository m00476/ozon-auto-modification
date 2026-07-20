# Ozon Seller 页面标题错误契约发现设计

## 目标

为 account 1、internal shop 1（Ozon-839）建立一条只读的 Seller 页面同源错误契约发现链路。系统复用员工已经登录的专属 Chrome，被动监听 Seller 错误商品页自身产生的网络响应，从中定位页面错误弹窗所使用的完整错误文字，并用最多 30 个疑似标题错误逐项对照页面显示。

本阶段只回答一个问题：能否找到一个稳定、可重复、与页面错误文字完全一致的数据契约，用于后续识别标题错误。它不修改商品，不生成标题候选，不提交审核，也不扩展到其他店铺。

## 已验证事实

- Ozon-839 已有可复用的专属 Chrome 登录配置、账号/店铺绑定校验和 company_id 观察能力。
- 现有浏览器扫描、候选生成、人工审核和提交状态机相互分层，能够继续保持不变。
- 官方 Seller API 只读影子扫描已经通过技术验收，但其错误语义不能替代 Seller 页面：两个 `DESCRIPTION_DECLINE / description` 样本在页面实际显示“图像—主图没有显示商品，或者商品照片与名称不符”。
- 因此错误码、`attribute_id`、字段名或官方 API 状态只能作为辅助证据，不能单独触发标题错误分类。
- 用户确认标题错误的业务门槛是：页面同源接口必须返回完整错误文字，且文字包含“名称”或“标题”。
- 首轮只使用 Ozon-839；若不足 30 个样本，报告样本不足，不跨店铺补齐。

## 非目标

本阶段明确不做：

- 不调用或重放任何商品写接口；
- 不修改商品名称、类目、图片、描述、属性、价格或库存；
- 不点击保存、更正、发送审核或批量提交；
- 不将发现结果写入 `product_errors`、`repair_tasks`、候选、审核或提交表；
- 不用官方 Seller API 错误对象替代页面错误文字；
- 不为其他店铺创建账号、浏览器或凭据；
- 不启用定时任务或无人值守运行；
- 不把 Cookie、Token、Authorization、CSRF、完整请求头、原始数据库或卖家截图提交到 Git。

## 方案比较

### 方案 A：在已登录浏览器会话内监听网络响应（采用）

在页面导航前安装只读观察器，被动接收 Seller 页面自身发出的请求和响应。必要时只执行导航、翻页、滚动、搜索、悬停或展开错误提示等只读页面动作。观察器定位包含完整错误文字的响应，再与页面弹窗逐项核对。

优点：数据与员工实际页面同源，不依赖坐标或 DOM 结构作为正式数据源，也不需要导出 Cookie。缺点：发现阶段仍依赖浏览器登录状态，且必须对未知响应结构保持失败关闭。

### 方案 B：直接从 DOM 或弹窗批量提取（不采用）

页面文字与人工观察一致，但属于纯 UI 抓取，易受组件、语言、滚动和渲染时机变化影响。DOM 只作为方案 A 的验收基准，不作为正式契约来源。

### 方案 C：官方 API 初筛后逐项打开页面（不采用）

可以减少页面遍历，但官方 API 已出现语义错位。将其加入主判定链会增加双源协调、错配和重试复杂度，不能解决本阶段的核心问题。

## 现有架构边界

复用：

- `ScanTarget(account_id, shop_id)`；
- `AccountRepository` 的账号、店铺、enabled 和归属校验；
- `BrowserSessionManager` 的专属 Chrome 会话；
- 登录状态检测、Seller origin 校验和 company_id 观察；
- SQLite 连接、迁移、运行状态和脱敏约定；
- FastAPI 的本地 CSRF 门禁和现有控制台目标选择器。

保持不变：

- 现有 `ProductScanner` 和浏览器扫描结果；
- 官方 Seller API 影子扫描三张表；
- 候选翻译、抽样审核和提交状态机；
- 现有提交接口、金丝雀记录和历史运行；
- 员工人工登录流程。

新增链路必须通过独立服务和独立表实现，不能让发现结果自动流入现有生产业务链路。

## 组件设计

### `SellerErrorNetworkObserver`

职责：

1. 在目标页面导航前注册请求和响应观察；
2. 只接受 `https://seller.ozon.ru` 的页面同源业务响应；
3. 记录方法、路径、HTTP 状态、响应媒体类型和 JSON 结构，不记录请求头、Cookie 或 Token；
4. 对 JSON 响应递归寻找包含完整错误文字的候选字段；
5. 将候选响应交给提取器，不主动重放任何请求。

观察器可以看见页面正常加载产生的资源和遥测，但只把满足业务 JSON 条件的响应交给后续模块。静态资源、聊天、通知、广告、分析和遥测响应不进入证据库。

### `ReadOnlyDiscoveryGuard`

职责：

- 要求目标是 account 1 / shop 1 / Ozon-839，且账号与店铺启用、归属一致；
- 要求当前页面语言为 `zh-Hans`；
- 要求登录有效且页面 company_id 与 shop.company_id 完全一致；
- 限制自动页面动作只能是导航、翻页、滚动、搜索、悬停和展开错误提示；
- 在请求发出前拦截目标标签页中的商品写路径，包括但不限于 `item/update`、`draft_storage/update`、`draft_storage/complete`、import、attribute-update；
- 命中商品写路径时必须中止该请求、停止运行，并记录 `write_request_blocked` 安全违规；不能先放行再记录。

发现服务本身不得暴露任意 URL、任意 path、任意 JavaScript 或请求重放入口。

### `TitleErrorEvidenceExtractor`

输入为脱敏 JSON 响应和已确认的响应元数据。输出候选证据必须包含：

- item_id 或 product_id；
- offer_id；
- 完整错误文字；
- 错误文字所在的 JSON 字段路径；
- 响应方法和路径；
- 可选的错误码、attribute_id 和字段名辅助证据。

候选文字在 Unicode 规范化、去除首尾空格和合并连续空白后，必须仍然包含“名称”或“标题”。错误码、attribute_id 或字段名不能弥补错误文字缺失。

### `SellerPageEvidenceReader`

该组件只用于验证网络契约，不作为正式数据源。它打开候选商品详情，展开“商品中的错误”，读取页面展示的完整错误文字，并返回 item/offer、页面文字和可见错误数量。

它不能修改输入框，不能点击保存、下一步、发送审核或更正。页面错误不存在、商品不匹配、弹窗无法读取或语言变化时，该样本不能计为有效匹配。商品 URL 必须保持 Seller 同源和精确商品路径；无 query 的 canonical URL 可用，query 只允许一次性的 `__rr=<正整数>` 和/或 `draftId=<小写规范 UUID>`，任何未知、重复、空值、编码混淆、显式端口、userinfo 或 fragment 都失败关闭。

### `ErrorContractDiscoveryService`

职责：

1. 执行账号、店铺、登录、语言和 company_id 预检；
2. 创建独立发现运行；
3. 安装观察器后进入错误商品列表；
4. 收集包含“名称”或“标题”的候选，按 `shop_id + item_id + normalized_error_text` 去重；
5. 对每个候选调用页面证据读取器；
6. 比较接口文字和页面文字；
7. 达到 30 个有效样本后立即停止；
8. 生成契约指纹、统计与最终状态；
9. 无论成功或失败，都结束运行并保存脱敏摘要。

该服务不依赖候选、审核和提交仓储。

## 数据模型

### `error_contract_discovery_runs`

每次运行一行：

- `id`、`account_id`、`shop_id`；
- `state`: `running`、`validated`、`rejected`、`insufficient_samples`、`failed`；
- `stage`: schema v8 严格限定为 `listening`、`filtering`、`page_comparison`、`finalizing`、`finished`；预检发生在创建运行前，仅由界面本地显示；
- `requested_samples`，首版固定为 30；
- `observed_response_count`、`candidate_count`、`valid_sample_count`；其中 `candidate_count` 是跨页去重后、实际进入页面对照的候选数，首版最多 30；
- `matched_count`、`mismatch_count`、`missing_count`；
- `contract_method`、`contract_path`、`response_field_path`；
- `contract_fingerprint_sha256`；
- `started_at`、`completed_at`；
- `error_type`、`error_message`。

同一账号同一时间只允许一个 running 发现运行。

### `error_contract_discovery_samples`

每个去重样本一行：

- `run_id`、`sample_order`；
- `item_id`、`offer_id`；
- `response_method`、`response_path`、`response_field_path`；
- `interface_error_text`、`page_error_text`；
- 两段规范化文字各自的 SHA-256；
- `comparison_result`: `matched`、`mismatch`、`page_missing`、`response_missing`；
- `contains_title_keyword`；
- 可选辅助字段：`error_code`、`attribute_id`、`error_field`；
- `observed_at`、`compared_at`。

不保存请求头、Cookie、Token、完整原始响应或截图。若排障确实需要响应结构，只保存递归脱敏后的最小字段投影和哈希，并且不通过本地 GET API返回原始投影。

## 数据流

1. 生产进程启动时原子恢复上次异常退出遗留的 `running` 发现：仅将其标记为 `failed/finished` 和固定安全错误 `interrupted_by_restart`，不改动既有终态或样本；随后员工在本地控制台选择 account 1 和 Ozon-839。
2. 点击“页面错误契约发现（只读）”，确认提示明确写明“不会修改或提交商品”。
3. 服务取得同一 `BrowserSessionManager` 下的目标浏览器上下文并执行预检。
4. 在导航前安装 `SellerErrorNetworkObserver` 和 `ReadOnlyDiscoveryGuard`。
5. 打开 Seller 错误商品列表，通过页面自身行为产生只读响应。
6. 提取器从响应中筛选完整文字含“名称”或“标题”的候选。
7. 服务逐项打开对应商品详情并读取页面错误弹窗。
8. 规范化后比较接口文字与页面文字，保存独立证据行。
9. 收集 30 个有效样本或遍历 839 当前可用候选后停止。
10. 服务计算契约指纹并根据验收规则关闭运行。

开始接口在目标、会话、登录以及只读 guard/observer 安装成功并创建本地运行后立即返回 HTTP 202。后台任务在同一个账号操作租约内继续运行，阶段和计数原子持久化；控制台约每秒 GET 运行详情。阶段和计数不得回退，所有成功、拒绝、样本不足、失败或取消终态均写为 `stage=finished`。应用退出时先取消并等待后台发现任务，再关闭共享浏览器会话。

## 抽样与契约验收

首轮只抽取疑似标题错误，不混入图片或其他错误类型。抽样上限和目标均为 30：

- 同一 item_id 与同一规范化错误文字只计一次；
- 一个商品存在多个标题错误文字时，每个不同文字可独立计样本，但必须分别对照页面；
- 页面中没有对应文字的接口候选记为 mismatch 或 page_missing，不能替换为另一个页面错误；
- Ozon-839 不足 30 个有效样本时状态为 `insufficient_samples`，不跨店铺补齐。

契约只有同时满足以下条件才能是 `validated`：

1. 有效样本数恰好达到 30；
2. 30/30 接口错误文字与页面错误文字规范化后完全一致；
3. 30/30 接口错误文字都包含“名称”或“标题”；
4. 30 个样本使用相同的请求方法、稳定路径模板和响应字段路径；
5. 全程没有商品写请求、安全违规、目标错配或凭据泄露；
6. 旧业务表和运行状态在发现前后完全不变。

任一条件不满足时，契约不能标记为 validated。发现接口路径或字段变化时必须重新执行完整 30 样本验证，不能沿用旧指纹。

## 安全与失败关闭

运行在以下情况立即停止：

- 登录失效或需要验证码；
- account/shop/company_id 不一致；
- 页面 origin 不是 `seller.ozon.ru`；
- 页面语言不是 `zh-Hans`；
- 响应不是预期 JSON、缺少商品标识或错误文字；
- 分页游标重复、样本重复关系异常或商品详情与候选不对应；
- 页面错误文字与接口错误文字不一致；
- 拦截到商品写请求；
- 浏览器页面关闭、超时或响应丢失。

单个语义 mismatch 不需要中止剩余只读收集，但最终运行必须 rejected；安全违规、目标错配和被拦截的写请求必须立即中止。任何失败都不能写入生产修复数据，也不能自动重试页面写操作。

## 本地控制台

在现有“运行控制”和“官方 API 影子扫描”之外增加独立区域“页面错误契约发现（只读）”。它包含：

- 独立开始按钮和二次确认；
- 当前阶段：预检、监听、筛选、页面对照、结束；
- 进度：候选数、有效样本数和 `n/30`；
- 只读结果：方法、路径、字段位置、匹配/不一致/缺失数量、最终状态；
- 样本对照表：offer_id、接口文字、页面文字、比较结果。

账号或店铺选择变化时清空旧结果。所有错误与响应文字通过 `textContent` 渲染。该区域不提供生成候选、批准、重试提交或修改商品按钮。

## 测试设计

### 单元测试

- 只接受 Seller 同源业务响应；
- 忽略静态资源、聊天、通知、广告、分析和遥测；
- 关键词必须来自完整错误文字；
- Unicode/空白规范化和精确比较；
- 样本去重、上限30和样本不足；
- 契约指纹稳定性；
- 请求/响应脱敏；
- 写请求、安全违规和目标错配失败关闭；
- repository 事务、唯一性和运行终态。

### 集成测试

使用固定合成响应覆盖：

- 30/30一致并生成 validated；
- 29个有效样本生成 insufficient_samples；
- 第30个页面文字不同生成 rejected；
- 字段路径在批次中变化生成 rejected；
- 只有 error code 或 attribute_id、没有完整文字时不入候选；
- 页面语言错误、登录失效、company_id错配；
- `item/update` 或 `draft_storage/complete` 在发出前被阻断并令运行立即失败；
- 运行失败后没有半批生产数据。

### UI 与回归测试

- 新按钮与浏览器扫描、官方 API 影子扫描、候选、审核和提交按钮完全隔离；
- 请求体固定为 account 1、shop 1、requested_samples 30 和显式 confirmed；
- HTML样式错误文字只能作为文本显示；
- 原有全部测试、Ruff、compileall 和 `git diff --check` 通过。

## 真实只读验收

获得单独批准后，对 Ozon-839 执行一次真实发现运行：

1. 停止本地服务并记录旧业务表计数及活动运行状态；
2. 使用 SQLite backup API 创建一致性备份；
3. 人工确认专属 Chrome 已登录 Ozon-839；
4. 执行一次最多30个有效标题错误样本的只读发现；
5. 检查网络审计中没有商品写请求；
6. 复算契约指纹与样本文字哈希；
7. 检查旧业务表计数和运行状态与执行前完全一致；
8. 只在30/30一致时记录 validated，否则如实记录 rejected 或 insufficient_samples。

验收报告只提交脱敏计数、接口路径模板、字段路径、契约指纹、样本哈希和比较结果，不提交完整卖家响应、Cookie、凭据、数据库或截图。

## 恢复与后续边界

发现运行失败时保留失败记录，修正登录或页面条件后创建新运行；禁止把失败记录直接改为 validated。若拦截到写请求，立即停止相关本地服务并人工核对 Ozon 页面，但不得通过恢复本地数据库声称回滚远端状态。

本设计完成后仍不自动修改标题。只有真实运行获得30/30 validated，才允许另行设计“用已验证契约替换现有标题错误分类输入”的阶段；该阶段需要新的设计、实施计划和真实授权。
