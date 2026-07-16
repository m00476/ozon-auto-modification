# Ozon 点击提交模板补丁设计

日期：2026-07-16
状态：已获用户口头批准，待文档审阅

## 背景与根因

当前 `RepairWorker` 在标题输入框写入候选标题后按 `Tab`，等待
`/api/draft_storage/update` 自动草稿请求。单元测试中的假页面把 `Tab` 模拟成必然触发草稿，
但真实 Ozon 页面中 `Tab` 只把焦点移动到下一个“类目和类型”控件，并不保证产生草稿请求。

2026-07-16 的真实金丝雀 run 13 因 `candidate draft update was not observed` 停在
`failed_safe`。`draft_saved_at`、`submission_started_at`、update/draft 回执均为空，刷新远端
商品后标题仍为原标题。根因是测试假设与真实页面提交顺序不一致，不是 Ozon 接口返回错误。

人工确认的真实流程是：修改标题后不等待自动保存，直接点击“发送进行审核”。

## 目标

1. 移除对 `Tab -> 自动草稿请求` 的依赖。
2. 使用 Ozon 页面点击“发送进行审核”产生的当前原生请求作为模板。
3. 页面产生的模板请求必须先被本地拦截，不能直接到达 Ozon。
4. 只允许把一个精确匹配的原标题 `name` 替换为候选标题；其他请求字段保持不变。
5. 使用同一已登录浏览器上下文重放已验证请求，并保留现有金丝雀硬停止和持久化阶段。

## 非目标

- 不保存或复用跨会话静态 curl 模板。
- 不修改类目、价格、尺寸、重量、媒体、属性或其他商品字段。
- 不在本次修复中处理其他错误类型。
- 不在本地验证完成前再次运行真实 Ozon 金丝雀。
- 不自动确认金丝雀或提交剩余 63 条任务。

## 方案选择

采用“点击提交生成原始模板，再单字段补丁”的方案。

不采用“输入候选标题后直接点击提交”，因为它仍依赖 Ozon 受控输入组件的事件与回写行为。
不采用静态 curl 模板，因为 guid、checksum、页面版本和接口字段可能变化。

## 运行流程

### 1. 前置校验

`RepairWorker` 继续执行以下校验：

- 登录状态为 authenticated；
- 当前 company_id 与选定店铺完全一致；
- 页面 item_id 与目标一致；
- 名称输入框稳定显示数据库中的原标题；
- 候选标题非空且不超过页面 `maxlength`；
- “发送进行审核”按钮存在且可见。

任何校验失败均在页面写请求产生前停止。

### 2. 原生模板捕获

在点击按钮前，`BrowserRequestTransport` 对 `**/api/**` 安装路由拦截器。

- 所有 POST 写请求均不允许直接访问网络；
- 只允许以下路径：
  - `/api/draft_storage/update`（可选）；
  - `/api/v1/item/update`（必须且只能一个）；
  - `/api/draft_storage/complete`（必须且只能一个）；
- 任何未知 POST 路径、非 JSON 对象 payload、重复必需请求或缺失必需请求都会失败关闭；
- 拦截器只返回本地模拟回执，使页面完成一次“提交”交互；
- 程序不在输入框按 `Tab`，也不点击或聚焦类目。

页面保持原标题时点击一次“发送进行审核”，捕获当前页面和当前 Ozon 版本生成的完整请求模板。

### 3. 单字段补丁与契约校验

对捕获请求执行以下校验：

- `x-o3-company-id` 等于目标 company_id；
- update payload 包含目标 item_id；
- update payload 中精确存在一个值为原标题的 `name`；
- 如果存在 draft update，它也必须精确存在一个值为原标题的 `name`；
- `patch_title_request()` 对 payload 做深复制，只替换这一个 `name`；
- 补丁结果的 `changed_paths` 必须只有一个路径；
- complete 请求不修改，只复用同一次页面交互产生的 guid 等动态字段；
- 请求头继续限制为允许列表，不复制 cookie、authorization、csrf 或其他凭据。

补丁失败、匹配零个或多个 `name`、item/company 不一致时停止，不重放任何远端写请求。

### 4. 浏览器上下文重放

捕获和验证结束后才允许远端写入：

1. 若捕获到 draft update：
   - 重放补丁后的 draft request；
   - 要求 HTTP 成功；
   - 持久化 `draft_saved`、`draft_saved_at` 和脱敏证据。
2. 在最终 update 前持久化 `submission_started`：
   - 有 draft 时允许从 `draft_saved -> submitting`；
   - 无 draft 时允许从 `preflight -> submitting`；
   - `draft_saved_at` 在无 draft 流程中保持为空，不能伪造草稿成功。
3. 重放补丁后的 `/api/v1/item/update`；回执必须包含目标 item_id。
4. 只有 update 回执正确时才重放 `/api/draft_storage/complete`；回执必须为空对象。
5. 重新打开商品详情页，名称必须稳定为候选标题，才记录 `submitted`。

直接重放继续使用页面内 `fetch`、`credentials: same-origin` 和已过滤的安全请求头；程序不读取、记录或导出浏览器 cookie。

## 持久化与恢复语义

- `preflight`：身份、页面、原标题和模板均未完成远端写入。
- `draft_saved`：仅在实际 draft replay 成功后出现。
- `submitting`：最终 item update 即将发送；进程中断必须转为 `manual_review_required`。
- `submitted`：update、complete 与远端页面复核全部成功。
- 捕获、补丁或校验失败：`failed_safe`，可在人工确认远端未修改后重新排队。
- draft 成功而 final 未开始：`draft_saved_not_submitted`。
- final 开始后回执不确定：`manual_review_required`，禁止自动重试。

历史 submission run 不删除、不覆盖。每次真实金丝雀都需要新的明确批准。

## 错误处理

- 未捕获 update/complete：`TemplateCaptureFailed` 或现有等价安全异常；不写 Ozon。
- 捕获到未知写路径：`UnexpectedWriteRequest`；阻断并停止。
- 原标题匹配数量不为一：`ContractMismatch`；不写 Ozon。
- update 回执缺少目标 item_id：停止，不调用 complete。
- complete 回执不为空对象：结果不可信，转人工复核。
- 最终页面标题不是候选：转人工复核，禁止自动重试。
- UI 点击后发生导航不影响重放，只要页面仍在 `seller.ozon.ru` 同源；其他 origin 立即停止。

## 测试策略

### 单元测试

先写失败测试并确认 RED：

- 标题写入路径不再按 `Tab`；
- 点击按钮是模板捕获的唯一触发动作；
- 原始 update payload 只补丁一个 `name`；
- 补丁后其他 payload 字段深度相等；
- optional draft 存在时先重放 draft；
- optional draft 缺失时直接进入 `submitting`，且 `draft_saved_at` 为空；
- 缺失/重复 update 或 complete、未知路径、错误 company/item/name 均停止；
- update 回执错误时 complete 零调用；
- 任务阶段回调顺序与有无 draft 的路径一致。

修正假页面：`Tab` 不再产生草稿请求，按钮点击才产生模板请求，防止测试再次掩盖真实问题。

### 本地浏览器集成测试

本地 FastAPI 页面模拟真实顺序：原标题页面直接点击提交，浏览器路由本地拦截模板，服务器写入计数仍为零；验证补丁后才允许重放。要求：

- 远端测试服务器调用顺序符合 optional draft + update + complete 契约；
- 只有标题改变，价格、尺寸、媒体和属性保持原值；
- 错误 item 回执时 complete 从未调用；
- 未知写路径被阻断；
- 全过程无外部网络。

### 全量验证

- 全部 pytest 通过；
- Ruff、compileall、`git diff --check` 通过；
- 写接口只集中在 `browser_requests.py`；
- 64 条本地金丝雀测试仍只处理第一条，剩余 63 条零尝试。

## 验收标准

1. 代码中候选标题流程不再对名称输入框发送 `Tab`。
2. 真实操作顺序被建模为“点击发送 -> 捕获模板 -> 单字段补丁 -> 浏览器重放”。
3. 页面模板请求在验证前不会到达 Ozon。
4. 请求契约能证明只有一个 `name` 被替换，其他 payload 数据不变。
5. optional draft 与无 draft 两条路径都有阶段正确的自动测试。
6. 本地集成和全量检查全部通过。
7. 完成上述验收后停止，由用户单独批准下一次真实金丝雀。
