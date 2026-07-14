# 真实只读扫描阶段进度验证（38696ab）

## 结论

本轮只完成实施计划 Task 1—Task 3，阶段尚未完成，不得开始真实 Ozon 扫描。

已完成并提交：

1. `349b2fb feat: verify company from seller request`
2. `1439888 feat: limit supervised scan to one page`
3. `38696ab feat: persist scanned product errors`

尚未完成：Task 4—Task 8，包括真实扫描服务、目标参数经过调度器传递、生产依赖组装、账号/店铺选择页面、fake 生产路径集成测试、真实联调 runbook 和最终安全审查。

## 验证证据

- 聚焦测试：`13 passed in 1.31s`。
- 全量测试：`94 passed, 1 skipped, 1 warning in 15.35s`。
- Ruff：`All checks passed!`。
- `compileall`：退出码 0。
- `git diff --check f238322..HEAD`：通过。
- localhost 冒烟：页面 HTTP 200，但扫描仍返回 HTTP 409：
  `{"error":"Ozon contract profile not configured"}`。
- 工作区干净。

这些结果只能证明 Task 1—Task 3 的局部实现没有破坏现有测试，不能证明真实扫描路径已经接通。

## 阻断问题

### 1. 生产扫描仍是永久占位实现

`src/ozon_repair/main.py` 仍实例化无依赖的 `LocalScanControlService()`；
`src/ozon_repair/web/services.py` 的 `scan()` 和 `simulate()` 仍永久抛出
`ContractProfileUnavailable("Ozon contract profile not configured")`。

因此新增加的观察器、单页扫描器和错误仓储没有进入生产调用路径。

### 2. API 和页面无法指定扫描目标

`ControlRequest` 仍只有 `mode`。扫描路由调用 `scheduler.run_manual()` 时没有
`account_id` 和 `shop_id`。页面 JavaScript 仍向 `/api/control/scan` 发送空对象。

因此系统无法证明员工选择的是哪个账号、哪个店铺。

### 3. 店铺请求观察器缺少同源校验和计划要求的测试

观察器目前只比较 URL path，没有要求 `https://seller.ozon.ru`。必须同时校验 scheme、hostname 和 path，避免第三方请求使用相同路径时被误接受。

现有测试只覆盖成功与缺少 `company_id`，未覆盖：

- 无关 method/path/origin；
- `post_data_json` 不是字典；
- 观察超时；
- 异常信息不泄露请求或认证数据。

## 给另一个模型的纠偏话术

请继续仓库 `D:\ozon_zidongxiugai` 的真实只读扫描阶段。当前 `HEAD` 应为
`38696ab`，开始前先核对实际 HEAD 和干净工作区。

完整阅读：

- `docs/superpowers/specs/2026-07-14-single-account-single-shop-live-scan-design.md`
- `docs/superpowers/plans/2026-07-14-single-account-single-shop-live-scan.md`
- `docs/model-collaboration/conversations/2026-07-14-live-scan-progress-verification-38696ab.md`

不要重复 Task 1—Task 3。先为 `ListRequestCompanyObserver` 补充严格同源校验：只接受
scheme=`https`、hostname=`seller.ozon.ru`、path=`/api/v1/products/list-by-filter`
且 method=`POST` 的请求，并补齐无关 origin/path/method、非字典 JSON、缺少
`company_id` 和超时测试。使用 TDD，先记录 RED，再做最小修改并独立提交。

随后严格继续实施计划 Task 4—Task 8：

1. 建立共享 `ScanTarget`、 distinct product 计数和真实只读扫描服务。
2. 登录、归属、启用状态、公司不一致必须失败关闭，并用 zero-call spy 证明后续调用为 0。
3. 401/403 转为等待员工重新登录；429 不重试；5xx/超时最多重试一次。
4. 调度器必须携带显式 `account_id`、`shop_id` 并返回扫描摘要。
5. FastAPI lifespan 必须把同一个 `BrowserSessionManager` 注入登录服务和扫描服务。
6. 页面必须显式选择账号和属于该账号的店铺，只提供“只读扫描（最多 100 个商品）”。
7. 增加完整 fake 生产路径集成测试，证明只调用一次 list-by-filter，repair/update/complete/submit 调用均为 0。
8. 更新真实 profile 合同测试，生成真实联调 runbook，完成最终安全审查。

每个独立任务都要测试驱动并单独本地提交，不推送远程。完成后运行：

```powershell
.\.venv\Scripts\python.exe -m pytest -q -p no:cacheprovider --basetemp .pytest-live-scan
.\.venv\Scripts\python.exe -m ruff check src tests
.\.venv\Scripts\python.exe -m compileall -q src tests
git diff --check
```

再做全新的 localhost fake smoke。交付时列出 Task 4—Task 8 每项对应的提交和测试证据。
不得仅凭全量测试通过宣告阶段完成；生产 `/api/control/scan` 必须已经能接收显式账号和店铺，且 fake 生产路径能完成扫描摘要。真实 Ozon 网络扫描仍等待用户单独授权，不得自行启动。

