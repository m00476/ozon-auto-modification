# 正式批次统一条件回读设计

日期：2026-07-22
状态：已确认，等待实施计划

## 背景与目标

Ozon-839 的单商品 run 20 和三商品 run 21 已通过 `RealTitleSubmitter` 完成真实标题提交，并在一次点击后用网络回执与远端页面条件回读验证结果。正式十商品 run 22 却使用旧 `RepairWorker` + `BrowserRequestTransport` 捕获/重放路径；该路径将 `POST /api/logs-gateway/input` 判为未知写入并在第一项安全停止。

本设计让正式限量批次与已验证成功的单件/三件试运行共用同一提交实现。目标是消除双路径差异，而不是扩大写入权限、增加自动重试或修改 Ozon 业务接口。

## 范围

包含：

- 正式限量批次改用 `RealTitleSubmitter`。
- 统一点击前/点击后失败分类和继续策略。
- 新增“处理完成，部分失败”运行终态。
- 调整本地控制台状态显示、测试和运行手册。

不包含：

- 合并 `codex/ignore-ozon-telemetry` 分支。
- 删除旧 `RepairWorker` 或 `BrowserRequestTransport`。
- 改动 Ozon 写入接口、允许新网络路径或绕过条件回读。
- 自动补位、自动重试、扩大店铺范围或复用 run 22 授权。

## 架构

`SubmissionService` 继续拥有批次顺序、账号互斥锁、固定快照、停止和审计职责。`_ManagedSubmissionWorker` 无论服务启动模式如何，均构造 `RealTitleSubmitter`；`real_contract_diagnostic` 只限制可启动的运行类型（单件/三件诊断或正式批次），不再决定底层写入实现。

`RealTitleSubmitter` 是唯一生产提交路径：页面和目标预检、标题输入稳定性验证、一次“发送进行审核”点击、回执观察、最长 15 秒且每秒一次的远端回读，以及标题和受保护字段核验。成功必须同时满足远端标题等于候选标题、受保护字段不变、必要回执已观察到。

旧捕获/重放实现保留在代码库，避免无关删除和方便历史复核，但不再由正式服务实例化。历史 telemetry 隔离分支不合入本次改动。

## 批次数据流

1. 只读预检生成固定、顺序稳定的 10 商品快照和 `selection_digest`；两次预览必须一致。
2. 明确授权后只发送一次启动请求；不会动态选品、补位或重试。
3. 每个商品只执行一次统一提交路径。
4. 点击前安全失败时记录该商品失败，保持固定顺序处理下一项。
5. 两个相邻商品出现同一点击前错误类型时熔断；后续项目保持 `pending`。
6. 任意点击后结果不确定时立即停止；后续项目保持 `pending`。
7. 固定快照全部遍历后，全部成功记为 `completed`；存在点击前安全失败则记为 `completed_with_failures`。

## 失败分类和仓储约束

### 点击前可继续的商品级失败

以下错误必须在 `submission_started` 之前发生，记录为 `failed/failed_safe`，且可继续：`InputStabilityFailed`、`ConcurrentEdit`、`InvalidTitle`、`PageChanged`（商品页面、货号、原始标题或控件预检不匹配）。

### 点击前但必须停止的系统级失败

登录失效、账号/店铺/company 不一致、浏览器会话故障和运行被人工停止，均立即记为 `stopped`，不处理其他商品。

### 点击后不确定失败

`RealSubmissionOutcomeUnknown`、必要回执缺失、远端状态不可读取、远端标题异常、受保护字段变化，以及所有已进入 `SUBMITTING` 阶段后的异常，均记录为 `uncertain/manual_review_required`，运行状态为 `stopped_uncertain`。

仓储层必须以持久化 `phase` 为最终边界：如果当前项目已经进入 `SUBMITTING`，即使调用方错误传入继续标记，也不得继续运行。正式批次删除现有的两次尝试循环；每个项目只能调用提交器一次。

## 状态与数据库迁移

在 `SubmissionState` 中新增 `COMPLETED_WITH_FAILURES = "completed_with_failures"`。

SQLite 当前 `submission_runs.state` 使用 CHECK 约束，因此数据库迁移版本从 9 升至 10：重建 `submission_runs` 表，将既有行原样复制，扩展 CHECK 列表，并重新创建现有活动运行唯一索引和 review batch 索引。迁移前后的活动状态集合保持不变；`completed_with_failures` 是终态，不占用活动店铺锁。

完成运行时，仓储根据已处理项目的结果决定 `completed` 或 `completed_with_failures`。`stopped` 与 `stopped_uncertain` 的既有语义不变。

## 本地控制台和审计

本地控制台为 `completed_with_failures` 显示“处理完成，部分失败”，并分别显示 submitted、failed、uncertain、pending 数量。不得把该状态显示为全部成功。

审计证据仅记录任务/商品 ID、阶段、错误类型、脱敏消息、回读计数、回执布尔值、耗时和摘要。不得记录标题正文、Cookie、token、API Key、CSRF、请求头、请求体或原始响应。

## 验证

- 单元测试覆盖统一 worker 选择、正式批次不实例化旧捕获器、一次尝试、连续同类安全失败熔断、点击后不确定立即停止和新终态。
- 仓储测试覆盖 v9 到 v10 迁移、`SUBMITTING` 阶段的不可继续约束、剩余 pending 项目和 `completed_with_failures`。
- API/服务集成测试覆盖固定 digest、一次启动、无补位、无自动重试和控制台状态投影。
- 完整 pytest、Ruff、compileall、JavaScript 检查和 `git diff --check` 必须通过。
- 真实验收必须重新预览、重新备份、确认登录、获取新的明确十商品授权；不得重试 run 22。

## 验收标准

1. 正式批次的生产 worker 只使用 `RealTitleSubmitter`。
2. 一个商品最多一次点击和一次提交尝试。
3. 点击前安全失败可按规则继续；两个连续同类错误熔断。
4. 点击后任何不确定状态必定停止，且不得处理下一项。
5. 全成功与部分安全失败在数据库和界面中可明确区分。
6. 现有单件和三件运行的真实验证边界不被削弱。
