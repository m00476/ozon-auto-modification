# Ozon 标题错误自动修复项目换电脑交接

更新时间：2026-07-22（Asia/Shanghai）

## 项目状态

- 主分支：`master`。
- 原远程：Gitee `here-comes-the-expert/ozon-store`。
- 新电脑迁移远程：GitHub `m00476/ozon-auto-modification`。
- 当前离线完成门：pytest `1060 passed, 1 skipped, 1 warning`；Ruff、compileall、JavaScript `node --check` 和 `git diff --check` 均通过。
- 真实写入默认关闭；每次真实店铺运行仍必须重新完成预检、固定预览和明确授权。

## 已完成能力

- Windows 本地 FastAPI 控制台、SQLite 数据层和账号互斥调度。
- 每个账号使用独立普通 Chrome profile；登录失效时由员工人工输入邮箱验证码。
- Ozon 错误商品只读扫描、错误快照、标题错误识别及任务生成。
- “名称”或“标题”关键词规则、中文类目翻译、俄文候选标题生成。
- 候选批次人工审核、固定 selection digest、审计记录及限量提交控制。
- Seller 页面只读错误契约发现和官方 Seller API shadow 扫描安全边界。
- 单商品真实提交及固定三商品真实试运行，均使用条件式远程回读并成功完成。

## 已验证的真实结果

- 单商品 run `20`：成功提交并完成条件回读，仅标题字段变化。
- 三商品 run `21`：3/3 成功，均一次点击、一次回读、无读取失败。
- 上述结果表示 Ozon 已接受标题更新并进入后续平台流程，不等同于平台审核已经通过。

对应证据：

- `docs/evidence/2026-07-22-ozon-839-conditional-readback-canary.md`
- `docs/evidence/2026-07-22-ozon-839-three-item-conditional-readback.md`

## 当前卡点

2026-07-22 获得固定十商品授权后只发送了一次启动请求，创建 run `22`。运行在第 1 个商品处安全停止，后 9 个未继续，也没有自动重试。

- 错误：`SubmissionContractChanged`。
- 安全证据：`POST /api/logs-gateway/input` 被旧捕获器判定为 `unexpected_write`。
- 数据库没有 `submission_started_at` 或 `submitted_at`，捕获器也没有进入远程 replay；因此本轮 10 个商品均未完成标题写入或送审。
- 根因不是候选标题或 Ozon 标题更新接口本身，而是正式十商品批次仍走旧 `RepairWorker` + `BrowserRequestTransport` 捕获/重放路径。
- 已在 1+3 商品验证成功的 `RealTitleSubmitter` 条件回读路径目前只用于 diagnostic 模式；`reserve_batch` 又禁止 diagnostic 模式，导致正式批次无法复用成功路径。

完整证据：`docs/evidence/2026-07-22-ozon-839-ten-item-formal-capture-blocked.md`。

## 下一步建议（尚未批准、尚未实施）

先完成设计确认，再做最小范围修改：让正式限量批次复用已经真实验证的 `RealTitleSubmitter` 条件回读路径，避免继续依赖旧捕获/重放链。修改后必须重新运行完整测试、重新生成固定十商品预览，并取得新的真实提交授权；不得沿用 run `22` 的旧授权自动重试。

## 新电脑恢复步骤

```powershell
git clone https://github.com/m00476/ozon-auto-modification.git D:\ozon_zidongxiugai
Set-Location D:\ozon_zidongxiugai
py -3.12 -m venv .venv
& '.\.venv\Scripts\python.exe' -m pip install -e '.[dev]'
& '.\.venv\Scripts\python.exe' -m pytest -q
& '.\.venv\Scripts\python.exe' -m ruff check src tests
```

运行前确认普通 Chrome 安装于：

```text
C:\Program Files\Google\Chrome\Application\chrome.exe
```

首次在新电脑启动时，应在本地控制台重新创建账号和店铺配置，并让员工在系统启动的账号专属 Chrome 中人工登录一次。不要复制普通个人 Chrome profile 覆盖项目 profile。

## 不在 Git 仓库中的本机数据

以下内容因包含运行状态或敏感信息而被 `.gitignore` 排除，不会上传 GitHub：

- `data/`：SQLite、运行历史、备份。
- `profiles/`：账号专属 Chrome 登录状态和 Cookie。
- `.env*`、本地密钥、API Key、系统凭据库内容。
- `logs/`、截图、报表、pytest 临时目录及临时诊断脚本。

换电脑后默认从一个干净的本地运行环境开始。如确实需要迁移旧数据库，只能停机后单独离线复制并核验哈希；Chrome 登录资料和密钥不得通过 Git 迁移。
