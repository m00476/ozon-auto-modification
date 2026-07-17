# Ozon 金丝雀成功判定与受控恢复设计

**日期：** 2026-07-17  
**状态：** 用户已确认采用方案 1，待书面审阅  
**范围：** 真实诊断提交的成功判定，以及既有 run 16 的一次性受控恢复

## 1. 背景与已验证事实

839 店铺的 run 16 已完成一次真实金丝雀操作，目标固定为：

- account `1`；
- shop `1`，company `3510821`；
- item `5481494754`；
- offer `CJB2731A3@#839`；
- 候选标题 `Пеналы`；
- 审核人 `马允杰`。

本次运行的脱敏证据证明：

1. 输入框清空后写入候选标题，并连续 5 次读回一致；
2. “发送进行审核”只点击 1 次；
3. `POST /api/v1/item/update` 请求包含目标商品和标题字段，响应为 200 且包含目标商品 ID；
4. `POST /api/draft_storage/complete` 请求和 200 响应均被观察到；
5. 点击后远端标题为 `Пеналы`；
6. 货号、类目、价格、折前价、长、宽、高、重量均未变化；
7. 员工在商品列表中看到新标题，原标题错误消失，商品进入“准备出售”；当前唯一提示为与标题无关的“库存不足”。

现有程序仍把 run 16 标记为 `stopped_uncertain`，唯一原因是商品编辑页没有出现“审核中”文字。根因是成功判定把易变化的页面文案当成强制条件，忽略了更强的请求回执和远端状态证据。

## 2. 目标与非目标

### 2.1 目标

1. 用稳定的请求与远端不变量判定真实诊断提交是否成功。
2. 页面审核文案只记录为辅助信息，不再单独否决已被强证据证明的成功。
3. 为 run 16 提供一个严格、原子、可审计的人工核对恢复方法。
4. 保持剩余 63 个任务停在原状态，恢复动作本身绝不启动批量提交。

### 2.2 非目标

- 不放宽标题输入连续 5 次稳定门禁。
- 不增加点击次数、重试或自动调用 `/confirm-canary`。
- 不直接修改 SQLite。
- 不改变普通 `BrowserRequestTransport` 提交流程。
- 不把“标题发生变化”单独作为成功条件。
- 不在本阶段启动剩余 63 个商品。

## 3. 方案选择

### 方案 A：四重证据判定加受控恢复（采用）

同时要求候选标题持久化、受保护字段不变、item update 明确成功、draft complete 明确成功。对既有不确定运行使用同一判定器和额外人工核对信息执行一次原子恢复。

优点是证据强、可以复用真实样本、不会依赖 Ozon 文案；缺点是实现比只改一行判断多一个小型纯判定组件和一个仓储事务。

### 方案 B：只恢复 run 16

保留当前自动判定，仅手工修复历史状态。风险是下一次同类成功仍会被误判为不确定。

### 方案 C：只看远端标题

候选标题读回后立即判成功。实现最小，但可能把只保存草稿、未完成最终送审的情况误判为成功，因此拒绝采用。

## 4. 成功判定

新增一个纯函数式判定组件，输入为脱敏 `ContractEvent` 序列和目标 item ID，输出两个明确回执：

- `update_ack`；
- `complete_ack`。

### 4.1 `update_ack` 条件

必须同时满足：

1. 恰好一个 `POST /api/v1/item/update` 请求；
2. 该请求的 `item_ids` 包含目标 item ID；
3. 该请求的标题路径包含顶层 `name`；
4. 请求之后恰好一个同路径响应；
5. 响应状态在 200–299；
6. 响应 `item_ids` 包含目标 item ID；
7. 不存在该路径的 `request_failed` 事件。

### 4.2 `complete_ack` 条件

必须同时满足：

1. 恰好一个 `POST /api/draft_storage/complete` 请求；
2. 请求之后恰好一个同路径响应；
3. 响应状态在 200–299；
4. 响应是空 JSON 对象，即 `payload_kind == "object"` 且 `payload_keys` 为空；
5. 不存在该路径的 `request_failed` 事件。

### 4.3 最终成功条件

真实诊断提交只有同时满足以下条件才返回 `SubmissionResult.ACCEPTED`：

1. 点击前输入证据表明候选标题连续 5 次稳定；
2. 点击次数为 1；
3. 点击后远端标题严格等于候选标题；
4. 所有受保护字段与点击前快照严格相等；
5. `update_ack == true`；
6. `complete_ack == true`。

`moderation` 继续进入诊断证据，但不再是强制成功条件。任一强条件缺失仍抛出 `RealSubmissionOutcomeUnknown`，禁止自动重试。

## 5. run 16 受控恢复

在 `SubmissionRepository` 新增唯一公开方法 `reconcile_verified_canary_success()`。它必须在一个 `BEGIN IMMEDIATE` 事务中重新验证所有条件，不允许调用方传入任意目标状态。

### 5.1 必须满足的数据库状态

- run 为 `stopped_uncertain`，canary task 为目标任务，`stop_requested == 1`；
- item 为 `uncertain/manual_review_required`；
- `submission_started_at` 非空；
- task 为 `submission_failed`，`attempts == 1`，`submitted_at IS NULL`；
- 目标 item、offer、原始标题和候选标题与运行快照一致；
- 剩余 63 个 run item 全部为 `pending` 且从未开始；
- 同店铺不存在其他活动提交运行。

### 5.2 必须满足的持久化证据

- `diagnostic.click_count == 1`；
- `preclick_input.submit_clicked == true`；
- 最后一个稳定样本 `equals_candidate == true` 且 `consecutive_matches >= 5`；
- `verification.after.title` 等于候选标题；
- `verification.changed_fields == ["title"]`；
- before/after 的全部受保护字段相等；
- 第 4 节的 `update_ack` 和 `complete_ack` 均为真。

### 5.3 人工核对输入

调用方必须提供：

- reviewer `马允杰`；
- 远端读回标题 `Пеналы`；
- 人工观察结果 `title_error_absent`；
- 当前非标题状态说明；run 16 固定记录为 `准备出售/库存不足`。

仓储只保存这些业务核对信息，不保存截图、Cookie、Token、请求体或响应体。

### 5.4 原子状态转换

条件全部通过后，一次事务完成：

- run item：`uncertain -> submitted`，phase 设为已提交，`update_ack=1`、`draft_ack=1`，清除错误；
- repair task：`submission_failed -> submitted`，写入 `submitted_at`，清除错误；
- run：`stopped_uncertain -> awaiting_canary_confirmation`，`stop_requested=0`，清除运行错误，但不设置批量确认人；
- 在原 evidence 中追加 `manual_success_reconciliation`，保留所有旧诊断证据。

任何条件或影响行数不符都回滚。恢复动作不创建线程、不启动服务、不处理下一条任务。

## 6. 测试策略

### 6.1 纯判定测试

- run 16 形状的完整事件序列返回两个 ack；
- 缺少 item response、错误 item ID、非 2xx、重复请求或 request_failed 均拒绝；
- complete 非空对象、顺序倒置或重复事件均拒绝。

### 6.2 真实诊断测试

- 候选标题持久化、受保护字段不变、两个 ack 成功，即使 moderation 为 `before_submission` 也接受；
- 标题或受保护字段异常继续保持 uncertain；
- 任何 ack 缺失继续保持 uncertain；
- 点击次数仍为 1。

### 6.3 仓储恢复测试

- 完整 run 16 证据可以原子转为 awaiting confirmation；
- 每个数据库状态与证据前置条件分别有拒绝测试；
- 敏感证据仍被拒绝；
- 事务失败后所有状态不变；
- 63 个剩余任务与 run item 完全不变。

### 6.4 完整验证

运行聚焦测试两遍，然后运行全量 pytest、Ruff、compileall 和 `git diff --check`。真实 Ozon 金丝雀不再重复执行。

## 7. 验收标准

1. 未来同类真实诊断不会因为缺少“审核中”文案而误报不确定。
2. 缺少任一强证据时仍失败关闭。
3. run 16 只能通过受控仓储方法恢复，且恢复后停在 `awaiting_canary_confirmation`。
4. 任务 1 为已提交；其余 63 个任务仍为 ready、attempts 0、submitted_at 空。
5. 没有真实网络重试、没有第二次点击、没有批量继续。
