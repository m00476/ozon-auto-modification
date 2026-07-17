# Ozon 提交模板捕获中的遥测隔离设计

## 目标

修复 run 16 在第 2 个商品进入正式非纯 UI 提交流程时的安全误判。页面点击“发送进行审核”后，首先发出：

`POST https://xapi.ozon.ru/api/logs-gateway/input`

它是日志遥测，不是商品修改合同。现有 `BrowserRequestTransport` 已阻止该请求离开浏览器，但同时把它记录为 `UnexpectedWriteRequest`，导致后续 seller 商品请求尚未捕获就安全停止。

## 已确认事实

- 失败运行状态为：1 个已提交、1 个 `failed_safe`、62 个 pending。
- 失败商品没有进入 `submission_started`，没有执行 `replay_draft` 或 `replay_final`。
- 只捕获诊断显示 `CapturedTemplates.paths == ()`，即失败前没有捕获 seller 商品写请求。
- 登录状态为 authenticated，company `3510821` 校验通过。
- 批量前备份为：
  `data/live-pilot-2026-07-15-03/repair.before-run16-batch-20260717-161256.bak`
- 该备份长度 921600 字节，SHA-256：
  `8C574A352448AE3012854DB551F9D01DAEBA1CA5DAA86340C0EEC8488F6A7A2E`

## 方案比较

### 方案 A：精确遥测例外（采用）

只匹配以下三项同时成立：

- method 为 `POST`；
- origin 为 `https://xapi.ozon.ru`；
- path 为 `/api/logs-gateway/input`。

匹配后仍由路由本地响应，真实网络请求保持阻断，但不污染商品模板捕获结果，也不设置 `CapturedTemplates.error`。

优点：修复范围最小，商品写入白名单不变。缺点：如果 Ozon 增加新的遥测地址，需要重新取证后单独批准。

### 方案 B：忽略所有外域写请求（不采用）

所有外域 POST 都阻断但不判失败。实现简单，但可能掩盖未知或恶意写请求，安全边界过宽。

### 方案 C：剩余商品全部改为直接 UI（不采用）

避开模板重放路径，但速度慢、对页面结构依赖更强，并违背已经确认的“不要纯 UI 操作”方向。

## 代码边界

只修改 `src/ozon_repair/repair/browser_requests.py`：

1. 增加精确遥测常量或判定函数；
2. 在活动捕获的 mutating route 中，先识别精确遥测；
3. 对精确遥测返回本地 204，不加入 `captured.requests`，不设置 `captured.error`；
4. 其他请求继续执行原有 fail-closed 判断。

不修改：

- seller 商品写入白名单；
- payload、company ID、method、origin 校验；
- 模板 patch 与 replay 逻辑；
- 数据库结构或提交状态机；
- 直接 UI 金丝雀成功判定。

## 测试设计

新增测试必须先失败，再实现：

1. 精确遥测请求被本地响应、没有网络发送、没有捕获、不会让 capture 失败；随后同一 capture 中的合法 seller update 仍能被捕获。
2. `https://xapi.ozon.ru` 的其他 path 仍失败。
3. 其他 origin 使用 `/api/logs-gateway/input` 仍失败。
4. 精确 origin/path 但使用其他变更方法（如 `PUT`）仍失败；普通只读请求不改变现有处理方式。
5. 现有 cross-origin、unknown path、unexpected method、安全脱敏测试全部保持通过。

完成后运行：聚焦测试两次、相关 repair/submission 集成测试、完整 pytest、Ruff、compileall 与 `git diff --check`。

## 真实验证与恢复

1. 所有服务和专属 Chrome 关闭，WAL 缺失或为 0。
2. 先复制当前失败数据库，保留本次失败证据。
3. 校验批量前备份长度与 SHA-256 后恢复 `repair.sqlite3`。
4. 只读审计必须恢复为：run 16 awaiting confirmation、1 submitted、63 pending/ready。
5. 使用修复后的代码再次执行一次“只捕获、不 replay”诊断。
6. 只有诊断证明合法 seller update/complete 模板可捕获、patch 与 validate 均成功，才重新确认 run 16。
7. 正式批量依旧顺序执行、无自动重试，任何商品失败立即停止。

## 验收标准

- 精确日志遥测永远不离开浏览器；
- 商品写入白名单与严格校验没有放宽；
- 禁止真实写入的诊断证明模板捕获、标题 patch、company 校验均成功；
- 恢复与重启均有可核对备份；
- 批量失败时保留已成功历史，后续商品不启动；
- 所有本地门禁通过后才能重新发起真实批量。
