# 本地扫描客户端验证报告（6ee4d9c）

## 结论

登录初始化、会话复用、Ozon 导航、上海时区补跑和并发互斥均已通过代码与测试验证。
本阶段只剩安全边界和运行停止语义，完成后即可进入用户配合的真实单店铺扫描验证。

## 已验证通过

1. BrowserSessionManager 提供 `get_context()` / `get_or_activate()`，重新验证复用已有上下文。
2. 初始化登录会导航到确认的 Ozon Seller 商品错误页面。
3. fake 流程覆盖初始化登录、员工完成登录状态、重新验证为 authenticated。
4. 最后成功时间先转换为 Asia/Shanghai 日期，UTC 跨日测试通过。
5. 手工与定时任务使用真实并发测试，最大活跃数为 1。
6. stop 更新最近的未结束 active run，不再伪造新的 stopped 记录。
7. 服务层 formal 方法拒绝正式模式。
8. 最新验证：`84 passed, 1 skipped, 1 warning`，Ruff、`compileall` 和 diff 检查通过。
9. localhost smoke：页面 200，扫描返回 JSON 409，失败运行写入历史。

## 最后阻塞项

### 1. 日志与 known secrets 尚未接入脱敏

仓库没有生产日志脱敏 handler/filter；`main.py` 调用 `redact()` 时也没有传入 Credential Manager
中已知秘密。未处理异常可能由 Uvicorn/应用日志输出完整异常消息。

必须建立统一的安全 redactor/日志边界，并通过依赖注入使用 fake known secrets。集成测试需要把同一条
包含 Cookie、Authorization、Ozon secure token、完整邮箱和 fake secret-store 值的错误送入：

1. 应用日志/caplog；
2. HTTP JSON 错误；
3. runs 或 task history。

三条输出均不得包含原敏感值，只能包含安全替代文本。测试不得把真实秘密写进仓库。

### 2. 正式模式零调用证明不足

现有测试只直接调用 `LocalScanControlService.formal()` 并断言抛错，没有向 API 注入带计数的
repair/submit spy。增加 API 测试，分别请求 formal、repair、submit 和 `mode=formal`，断言全部拒绝，
且 repair/submit/scan fake 调用次数始终为 0。

### 3. stop 没有取消当前协程

`stop_active_run()` 只把数据库记录改为 stopped；当前运行协程仍会继续执行，只是后续 finish 因
`result IS NULL` 条件不会覆盖状态。统一运行控制器必须持有 active asyncio.Task 或 cancellation
event；stop 应发出取消/停止信号并等待安全退出。测试证明 runner 不再继续处理后续工作，记录保持
stopped。

## 完成条件

只修复以上三项，运行完整 pytest、Ruff、`compileall` 和 localhost smoke，提交三路径脱敏测试、
formal/repair/submit 零调用测试、stop 取消测试及提交列表，然后停止并交回 Codex。

不得推送远程，不得开始打包、全量账号运行或真实商品修改。

