# Ozon-839 十商品真实标题提交手册

本手册仅适用于已经批准的固定批次：account `1`、shop `1`、company
`3510821`、review batch `1`、limit `10`。任何目标、数量或审核批次不一致都必须
停止，不得临时扩大范围。

生产数据库固定为：

```text
D:\ozon_zidongxiugai\data\live-pilot-2026-07-15-03\repair.sqlite3
```

全程禁止在终端、日志、截图、报告或聊天中打印 secrets、请求头、请求体、Cookie、
token、API key 或原始响应。证据只保留运行 ID、任务/商品 ID、状态、时间、摘要和
脱敏错误类型。

## 1. 离线完成门

开始实盘前必须使用当前提交重新执行完整测试、Ruff、compileall 和 `git diff --check`。
要求全部通过，仅允许已知的 Starlette/httpx 弃用警告；跟踪文件必须干净，并确认当前
分支包含十商品批次功能提交。旧测试结果不能代替本次完成门。

确认 8765 端口没有监听者。若存在监听者，先定位该连接对应的 PID，核对它确实是本项目
本次启动的服务，再只停止该 PID；不得按名称批量结束 Python 或 Chrome。

## 2. 只读预检

在服务停止状态下只读检查数据库，必须同时满足：

- 数据库已迁移到当前代码要求的 schema；
- account 1 / shop 1 对应 company `3510821`；
- review batch 1 已批准；
- 没有活动中的 submission run；
- 至少 10 个规范批准任务仍为 `ready`、`attempts=0`、`submitted_at IS NULL`；
- 固定预览返回恰好 10 项，顺序和 `selection_digest` 可重复得到相同结果。

预检输出不得包含标题正文或凭据，只能输出 ID、数量、状态、摘要以及标题长度/哈希。

## 3. 停机备份

备份前再次确认服务和对应的托管 Chrome 已停止。若
`repair.sqlite3-wal` 存在且长度不为 0，立即拒绝备份和实盘操作；不得直接复制一个仍有
未合并 WAL 的数据库。

在以下目录创建一个全新的、带 Asia/Shanghai 时间戳且不覆盖旧文件的备份：

```text
D:\ozon_zidongxiugai\data\live-pilot-2026-07-15-03\backups\repair.before-ten-item-submit-<时间戳>.sqlite3
```

使用 `Copy-Item -LiteralPath` 复制。复制前解析源和目标绝对路径，确认二者都位于
`D:\ozon_zidongxiugai\data\live-pilot-2026-07-15-03` 内。复制后必须比较源/备份字节数
和 SHA-256；任一不一致就停止。

## 4. 启动正式提交模式

从当前功能分支根目录运行：

```powershell
& 'D:\ozon_zidongxiugai\.venv\Scripts\python.exe' -m ozon_repair.main `
  --data-dir 'D:\ozon_zidongxiugai\data\live-pilot-2026-07-15-03' `
  --enable-submission
```

不得添加 `--real-contract-diagnostic`；该参数属于单商品契约诊断，不能用于十商品批次。
确认 `http://127.0.0.1:8765/` 返回 HTTP 200，并再次确认运行中的数据库 schema 是最新
版本。

## 5. 登录与固定目标校验

只打开或复用 account 1 的项目托管 Chrome。必须满足：

- 登录状态是 `authenticated`；
- Seller 商品列表可正常访问；
- 页面观察到的 company 是 `3510821`；
- 当前账号没有扫描、登录、契约发现、金丝雀或其他批次操作占用。

出现登录页、验证码页、company 不一致或账号操作冲突时立即停止，不创建提交运行。

## 6. 预览和一次整批确认

在控制台选择 account 1 / shop 1，确认 review batch 1 已批准且审核人正确。点击
“预览 10 个真实提交商品”，要求返回恰好 10 项。逐项核对商品 ID、货号、原标题、
候选标题、顺序和选择摘要；任何差异都重新预检，不得启动。

启动前必须获得当次、逐字一致的明确授权：

```text
开始 Ozon-839 十商品真实提交
```

获得授权后只点击一次“开始 10 个真实提交”并确认整批弹窗。不得调用旧金丝雀按钮，
不得逐商品确认，也不得重复发送启动请求。

## 7. 运行期间

只轮询本地 submission run 状态，不刷新受保护的 Ozon 提交页面，不修改数据库行，
不启动同账号的其他操作。真实 replay 一旦开始，任何商品都不允许按商品自动重试；
业务拒绝按规则记录后继续，致命错误立即停止，连续第三个系统错误停止。

运行结束后分别核对，禁止合并统计：

- `submitted`：双回执和持久化证据完整；
- `failed`：明确业务失败；
- `uncertain`：最终提交可能已经开始，禁止自动重试，必须人工核对 Ozon；
- `pending`：未被处理或因停止而保留。

不得仅凭 HTTP 2xx 或页面标题变化宣布整批成功。

## 8. 证据与收尾

先生成脱敏证据：固定目标、代码提交、数据库备份文件名及其 SHA-256、运行 ID、选择
摘要、开始/结束时间、四类状态数量、每项脱敏状态和错误类型。不得记录原始响应或任何
认证材料。

证据落盘并核对后，只停止本手册启动的 8765 服务进程。通过应用生命周期关闭该服务
管理的 account 1 Chrome；不得关闭员工其他普通 Chrome，也不得结束无关进程。最后确认
端口释放、没有活动 submission run，并保持数据库和证据文件不再改写。

