# 本地扫描客户端验证报告（22a855a）

## 结论

提交 `22a855a fix: route scans through local scheduler` 修复了上一轮多数问题，但本阶段仍有
核心本地功能未完成，暂不进入打包或真实批量提交阶段。

## 已验证通过

1. 手工 scan/simulate 已进入 `RunScheduler.run_manual()`，与定时任务复用同一把锁。
2. 启动迁移连接使用 `closing()` 关闭。
3. 不存在账号的登录请求返回 JSON 404。
4. 补跑判断已结合时区、计划时间和最后成功日期，昨天成功而今天错过计划时间会返回 true。
5. CSRF、HTTPException、contract profile 错误统一为 JSON，前端可显示 409 错误。
6. 已增加任务历史 API。
7. localhost smoke：页面 200，扫描 409 JSON，运行历史写入 `unavailable`，任务历史可查询。
8. 错误展示截图内容正常，未发现 Cookie、Token 或完整邮箱。
9. 最新验证：`81 passed, 1 skipped, 1 warning`；Ruff、`compileall`、`git diff --check` 通过。

## 最后阻塞项

### 1. 生产登录仍未打开普通 Chrome

`LocalLoginService` 虽然支持可选 `BrowserSessionManager`，但 `build_production_dependencies()`
实际构造时没有传入 sessions，因此生产环境仍只校验账号并返回固定的
`waiting_for_browser_login` / `waiting_for_browser_verification`。

必须在 FastAPI lifespan 中启动 Playwright，构造使用 `channel="chrome"`、可见模式和本地 profiles
目录的 BrowserSessionManager，并在应用关闭时关闭上下文及 Playwright。初始化登录和重新验证必须
返回 `detect_login_state()` 的真实结果。测试使用 fake manager，不得在自动测试中启动真实 Chrome。

### 2. 运行记录仍不完整

当前只有 `ContractProfileUnavailable` 会写一条起止时间相同的 `unavailable` 记录。必须记录手工与
定时任务的 started、succeeded、failed、stopped，以及真实开始/结束时间；异常也要保存脱敏摘要。

### 3. 脱敏仍未覆盖安全日志

当前 HTTP 和历史输出会调用 `redact()`，但没有日志脱敏集成测试。增加安全日志边界并验证包含
Cookie、Authorization、Ozon token、完整邮箱和 known secret 的异常不会出现在 caplog、API 或历史。

### 4. 并发与正式模式测试仍不足

新增测试没有证明两个真实并发任务的活跃区间不重叠，也没有证明正式模式请求在 API 和服务层
均拒绝且 repair/submit fake 调用次数为 0。补齐这两组测试。

### 5. 页面没有展示账号、店铺和任务历史

API 已存在，但页面刷新只请求 stats、makeup、run history，没有请求账号列表、店铺列表或
`/api/tasks/history`。员工仍无法在页面确认账号/店铺状态和任务记录。补齐页面展示及静态契约测试。

## 外部阻塞边界

完成以上五项后，本地扫描客户端阶段可只剩一个外部阻塞：需要用户提供已登录的单账号、单店铺
环境和确认的 Ozon contract profile，进行一次人工监督的真实扫描验证。该验证不得修改或送审商品。

完成最后五项后停止，提交完整测试、localhost smoke、登录 fake 集成证据、页面截图和提交列表，
交回 Codex 复核。不得推送远程，不得开始打包、全量扫描或真实修改。

