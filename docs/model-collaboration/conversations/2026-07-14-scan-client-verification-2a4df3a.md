# 本地扫描客户端验证报告（2a4df3a）

## 结论

提交 `2a4df3a feat: add local scan console services` 有实质进展，但本阶段仍不通过验收。

## 已验证通过

1. localhost 服务能够启动，首页返回 HTTP 200。
2. 页面已改为 Jinja2 模板，并加载同源 JavaScript、CSS 和 CSRF token。
3. 生产 API smoke 能创建账号、创建店铺、重新查询账号/店铺和统计数据。
4. 未配置 Ozon contract profile 时扫描返回 HTTP 409。
5. FastAPI lifespan 已调用 scheduler start/shutdown。
6. AccountRepository 的主要方法已使用 `closing()` 关闭连接。
7. 最新验证为 `78 passed, 1 skipped, 1 warning`，Ruff、`compileall` 和 `git diff --check` 通过。

## 阻止验收的问题

### 1. 手工扫描绕过调度互斥和运行记录

`/api/control/scan` 直接调用 `dependencies.control.scan()`，没有调用
`scheduler.run_manual()`。因此手工扫描与定时扫描不共用 RunScheduler 的锁，也不会写运行记录。

必须让手工扫描和定时扫描进入同一个 orchestration 入口，并测试并发时活跃区间不重叠。

### 2. 补跑判断错误

`LocalQueryService.makeup()` 只判断数据库中是否曾经存在任何成功运行。只要历史上成功过一次，
以后即使今天已经错过计划时间也永远返回 `needed=false`。

已复现：写入 2026-07-13 的成功记录后，查询补跑仍返回：

```text
{"needed": false, "last_successful_run_at": "2026-07-13T08:01:00+00:00"}
```

必须使用当前本地时区、计划时间和最后成功日期调用统一的 `should_offer_makeup_run()`。

### 3. 登录接口仍是假状态

`LocalLoginService` 不查询账号、不启动普通 Chrome profile，也不调用 BrowserSessionManager 或
登录状态检测，只返回固定字符串。

已复现：不存在的账号 ID 999 调用初始化登录仍返回 HTTP 200 和
`waiting_for_browser_login`。必须先校验账号存在，再调用浏览器会话服务并返回真实登录状态。

### 4. 页面无法展示扫描错误

后端对 contract profile 未配置返回纯文本 HTML 409，而 `app.js` 对所有响应强制执行
`response.json()`。员工点击扫描后 JavaScript 会抛解析错误，页面不会显示“未配置”原因。

API 应统一返回 JSON 错误结构；前端必须处理非 2xx、JSON 和安全文本兜底，并显示脱敏错误。

### 5. 运行与任务历史不完整

当前只记录定时扫描的 `ContractProfileUnavailable`，没有持久化运行开始、成功、失败、暂停、停止；
页面只读取 `runs`，没有 repair task 历史。必须补齐运行全生命周期和任务历史查询。

### 6. 脱敏没有覆盖要求的三条路径

当前只对两个已知 RuntimeError 的 HTTP 响应及 history 返回值调用 `redact()`；没有安全日志边界，
也没有包含 Cookie、Token、完整邮箱和 known secret 的日志/API/历史集成测试。

### 7. 新代码没有新增测试

本提交增加约 345 行生产代码，但没有修改或新增任何测试文件；测试总数仍为 78。
必须为服务、路由、scheduler lifespan、并发互斥、补跑、脱敏和前端静态契约增加测试。

### 8. 启动迁移连接仍未关闭

`build_production_dependencies()` 使用 `with factory() as connection`，该上下文只管理事务，
不会关闭 SQLite 连接。应使用 `closing(factory())` 与事务上下文组合。

## 下一次验收范围

只修复以上八项，并完成 localhost smoke。真实 Ozon 单账号、单店铺扫描仍可标记为等待用户提供
contract profile 和登录环境，但其余本地测试与实现不能因此停止。

完成后提交完整测试输出、API smoke、页面错误展示截图、Git 提交列表和唯一剩余外部阻塞，
然后停止并交回 Codex 复核。不得开始打包、全量扫描或真实商品修改。

