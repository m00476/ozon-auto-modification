# 给另一个模型的实施话术：单账号单店铺真实只读扫描

请在仓库 `D:\ozon_zidongxiugai` 中实施下一阶段。开始前完整阅读：

- `docs/superpowers/specs/2026-07-14-single-account-single-shop-live-scan-design.md`
- `docs/superpowers/plans/2026-07-14-single-account-single-shop-live-scan.md`
- `docs/superpowers/specs/2026-07-14-ozon-title-error-automation-design.md`
- `docs/superpowers/plans/2026-07-14-ozon-title-error-automation-implementation.md`
- `docs/model-collaboration/conversations/2026-07-14-real-contract-correction.md`

当前基线提交为 `09a811e fix: complete scan client safety gates`。先检查实际 `HEAD` 和工作区；不得覆盖用户已有修改。

任务目标是接通“一个本地账号、一个店铺、一个页面、只读扫描”的真实生产路径。严格按实施计划 Task 1 至 Task 8 顺序执行并勾选步骤，不得跳过 RED、GREEN、独立提交或最终安全审查。员工使用系统管理的可见 Chrome 独立 profile 手工登录，系统通过观察 Ozon 页面自身发出的 `POST /api/v1/products/list-by-filter` 请求体确认当前 `company_id`，严格一致后才使用现有 `PageFetchTransport`、`ProductScanner`、`ScanRunner` 和仓储扫描第一页。

硬性边界：

1. 首次扫描最多请求一页、最多 100 个商品。
2. 不复制或持久化 Cookie、Token、验证码、完整请求头或完整抓包。
3. 不猜页面内部全局变量，不发明 Ozon 接口或字段。
4. 账号和店铺必须由请求显式选择，并验证归属关系和启用状态。
5. 未登录、无法观察店铺请求、公司不一致或响应结构异常时立即停止。
6. 不翻译、不修改商品、不调用 repair、update、draft complete 或 submit。
7. 正式模式继续在 API 和服务层拒绝。
8. 不开始多账号、分页全量扫描、Windows 打包或远程推送。

必须测试驱动：先写失败测试并保留 RED 证据，再做最小实现。重点覆盖设计文档“测试与验收”中的 10 项自动化测试，特别是公司不一致、未登录和正式操作的零调用 spy。

完成后运行：

```powershell
.\.venv\Scripts\python.exe -m pytest -q -p no:cacheprovider --basetemp .pytest-live-scan
.\.venv\Scripts\python.exe -m ruff check src tests
.\.venv\Scripts\python.exe -m compileall -q src tests
git diff --check
```

再做 localhost fake smoke。真实 Ozon 人工监督 smoke 必须等用户在专属 Chrome 登录并明确开始；不得自行执行可能修改商品的操作。

按独立功能提交本地 Git，不推送。交付时提供：改动摘要、RED/GREEN 证据、全量测试结果、提交列表、工作区状态、真实联调操作步骤，以及仍需用户配合的唯一事项。不得只说“测试通过”而省略真实生产依赖组装证据。
