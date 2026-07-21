# Ozon 提交契约失败证据设计

**日期：** 2026-07-21

**状态：** 已获得聊天方案批准，待书面规格确认

**范围：** 仅补充离线诊断可观测性；不改变 Ozon 请求、提交顺序或重试策略

## 1. 背景

Ozon-839 的十商品运行在第一个商品的预提交阶段以
`SubmissionContractChanged: captured submission template is invalid` 安全停止。数据库证明没有开始远程重放，但现有代码把多种底层原因统一包装成同一条错误消息，导致运行记录无法区分：额外写请求、请求数量不符、请求体结构不符，或标题字段匹配数量不符。

本改动只恢复这些失败之间的可审计差异，不放宽任何写入边界，也不尝试修复或绕过失败。

## 2. 目标

1. 每个 `SubmissionContractChanged` 携带固定、可枚举的 `reason_code`。
2. 失败记录通过现有 `evidence_json` 保存脱敏结构证据。
3. 证据足以判断失败发生在哪个路径和结构检查，但不能还原请求正文或商品标题。
4. 十商品运行的“遇到致命契约变化立即停止”行为保持不变。
5. 完成离线测试后仍不启动真实 Ozon；新的真实诊断必须重新取得单商品授权。

## 3. 非目标

- 不修改允许的 Seller 写请求路径。
- 不增加自动重试、自动继续或降级为纯 UI 提交。
- 不保存请求正文、响应正文、字段值、标题、Cookie、请求头、Token、CSRF、Authorization 或 API 密钥。
- 不迁移数据库，不新增 API，不调整页面。
- 不根据本次证据直接猜测或适配新的 Ozon 契约。

## 4. 采用方案

采用“异常携带固定原因码和脱敏结构证据”的最小方案：底层契约异常在发生位置生成安全诊断；`RepairWorker` 将其包装为 `SubmissionContractChanged` 时保留诊断；`SubmissionService` 将诊断写入现有任务 `evidence_json`。

不采用以下方案：

- 保存原始异常文本：文本可能包含动态 URL、值或未来新增的敏感信息，且不适合稳定统计。
- 保存原始请求或请求哈希：原始正文违反敏感数据边界；正文哈希也不是所需的结构证据。
- 只在日志中输出：日志与具体任务关联不稳定，不能作为数据库中的审计事实。

## 5. 数据契约

`SubmissionContractChanged.evidence` 为一个映射，写入任务证据时包装为：

```json
{
  "contract_failure": {
    "reason_code": "title_structure_mismatch",
    "method": "POST",
    "path": "/api/v1/item/update",
    "expected_count": 1,
    "observed_count": 2,
    "payload_kind": "object",
    "payload_keys": ["data", "values"],
    "title_paths": ["data.values.$json.name"],
    "structure_sha256": "<64 lowercase hex characters>"
  }
}
```

字段按失败场景选填，不为不存在的信息填充猜测值。允许的原因码固定为：

- `unexpected_write`
- `capture_count_mismatch`
- `payload_not_object`
- `title_structure_mismatch`
- `replay_validation_mismatch`
- `capture_drain_timeout`
- `contract_mismatch`

`path` 只保存 `urlsplit(url).path`，不包含查询参数、来源主机或片段。`structure_sha256` 只对“键名、容器类型、标量类型”组成的规范化结构计算，不对原始正文或字段值计算。

## 6. 组件边界

### 6.1 请求结构摘要

复用 `contract_observer.py` 的递归键名和标题路径识别规则，提取一个不含值的结构摘要。摘要只包含：

- 顶层/递归安全键名；
- 标题字段路径；
- 容器和标量类型组成的结构；
- 该结构的 SHA-256。

任何键名包含 `cookie`、`authorization`、`token`、`csrf` 或 `password` 时，键和值都不进入摘要。证据中不保存 `safe_headers`，因为本需求不需要任何请求头值。

### 6.2 底层契约异常

`UnexpectedWriteRequest` 和 `ContractMismatch` 提供固定 `reason_code` 与安全 `evidence`。每个抛出点只传入当时已经知道的结构信息；禁止通过解析自由文本重新推断正文内容。

### 6.3 Worker 包装

`RepairWorker.submit()` 继续把 `ContractMismatch` 和 `UnexpectedWriteRequest` 转换为 `SubmissionContractChanged`，但将底层安全证据原样复制到新异常。用户可见错误摘要仍保持通用文案，避免泄露内部值。

### 6.4 服务持久化

`SubmissionService` 在记录致命 `SubmissionContractChanged` 时，将其证据作为 `contract_failure` 传给现有 `record_failure()`。停止运行、任务状态和失败分类保持现状。没有证据的历史/测试异常仍可安全持久化为空证据，不反向猜测原因。

## 7. 安全规则

1. 证据只能由固定字段构造，不能直接序列化异常 `args`、请求或响应对象。
2. 不保存任何请求头，包括当前观察器认为安全的请求头。
3. 不保存 item ID、company ID、offer ID 或标题值；这些已有业务字段不需要在失败证据中重复。
4. 路径必须去除查询参数。
5. 结构哈希必须对脱敏结构计算，禁止对原始正文计算。
6. 现有仓储层敏感键和值检查继续作为最后一道拒绝持久化防线。

## 8. 错误处理

- 未批准的写请求：`unexpected_write`，记录 method/path，不记录请求体。
- 允许路径捕获数量不是预期值：`capture_count_mismatch`，记录 path、expected/observed count。
- 捕获请求体不是 JSON 对象：`payload_not_object`，记录 path 和 payload kind。
- 标题字段缺失、重复或序列化结构不合法：`title_structure_mismatch`，记录路径、数量和结构摘要。
- 重放前 method/path/company/header 等校验失败：`replay_validation_mismatch`，只记录固定检查类别和 method/path。
- 捕获结束等待超时：`capture_drain_timeout`，记录已观察的安全计数。
- 未细分但属于契约错误：`contract_mismatch`，作为故障关闭的兜底原因码。

任何上述错误都继续阻止远程重放；不得因为诊断信息不足而继续提交。

## 9. 测试与验收

必须使用测试先行：

1. 错误旧标题、重复标题字段和未知尾部写请求分别产生不同固定原因码。
2. 未知写请求证据只有规范化 method/path，查询参数被删除。
3. 结构证据包含键路径、计数和结构哈希，但不包含原标题、新标题、请求正文或请求头。
4. `SubmissionService` 将证据写入 `evidence_json`，同时仍在第一项致命失败后停止。
5. 仓储层继续拒绝敏感键和值。
6. 相关单元测试、集成测试、Ruff、compileall 和完整 pytest 全部通过。
7. 验证过程中不得启动本地 Ozon 服务、专属 Chrome 或任何真实网络写入。

## 10. 完成标准

- 对当前三类已复现失败，数据库能够区分其固定原因码。
- 所有证据通过敏感数据测试，且代码审查能证明没有正文或值的持久化路径。
- 提交边界、路径白名单、重放顺序和致命停止行为没有变化。
- 离线验证全部通过并形成一个范围单一的代码提交。
- 后续若需真实验证，先提出新的、只限一个商品的明确授权请求。
