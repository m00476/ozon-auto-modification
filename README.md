# Ozon 标题错误自动修复

面向 Windows 员工电脑的本地 Ozon 标题错误修复客户端。

常规开发与测试默认不会对真实店铺提交修改。真实写入必须显式开启提交开关；
用于采集当前 Ozon 写入契约的诊断模式还必须同时开启第二重开关：

```powershell
& '.\.venv\Scripts\python.exe' -m ozon_repair.main `
  --data-dir 'D:\ozon_zidongxiugai\data\live-pilot-2026-07-15-03' `
  --enable-submission `
  --real-contract-diagnostic
```

诊断模式只允许通过 `/api/submission-runs/canary` 提交一个已批准的金丝雀商品。
该模式不会自动重试，也不允许继续剩余批次；调用 `/confirm-canary` 固定返回
冲突/禁用响应。必须根据重新打开的 Ozon 商品页和脱敏证据共同判断结果，不能仅凭
HTTP 2xx 认定成功。

固定 Ozon-839 十商品真实标题批次必须遵循
`docs/runbooks/ozon-839-ten-item-live-submission.md`。不得用单金丝雀诊断命令替代，
也不得添加 `--real-contract-diagnostic`。
