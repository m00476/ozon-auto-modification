# 真实接口纠偏阶段决策

## 决策

暂停实施计划任务 14–18。先修正现有任务 4、5、7、11 中与真实 Ozon 请求、响应和页面校验不一致的部分，完成后交回审查，再决定是否继续调度、界面、报表和打包。

## 原因

虽然当前测试结果为 63 passed、1 skipped，Ruff 和编译检查通过，但测试夹具与真实 Ozon 响应结构不同，尚不能证明真实扫描可用。

已确认的问题：

1. 扫描请求体使用了 `filter.visibility` 和小写 `with`，与真实请求的顶层 `visibility`、`aggregate.parts` 和 `filters` 不一致。
2. 真实错误信息位于 `part_errors.errors[].texts`，当前解析器错误地读取顶层 `attribute_name` 和 `description`。
3. 浏览器修改器在填入新标题之前检查页面 validity，实际检查的是旧标题。
4. `AccountRepository` 只有构造函数，没有账号和店铺持久化方法。
5. `.gitignore` 尚未覆盖浏览器配置、SQLite、日志、截图、报表和本地密钥等运行数据。

## 纠偏范围

### 1. 真实扫描契约

请求继续使用：

`POST /api/v1/products/list-by-filter`

已知请求结构如下，认证信息由登录浏览器自动携带：

```json
{
  "aggregate": {
    "parts": [
      "PART_AMS_TAGS", "PART_ATTRIBUTES", "PART_ARCHIVE", "PART_AVAILABILITY",
      "PART_BARCODE", "PART_CATEGORY", "PART_COPY", "PART_DIMENSION",
      "PART_DISCOUNT", "PART_DISCOUNT_FBO", "PART_ERROR", "PART_ITEM",
      "PART_MARKETING_PRICE", "PART_MODEL_COUNT", "PART_PRICE",
      "PART_PRICE_INDEXES", "PART_RATING", "PART_SOURCE", "PART_STATUS",
      "PART_STOCK", "PART_TAGS", "PART_SHOWCASES", "PART_VARIANT",
      "PART_SELLER_MODEL", "PART_REPRICER", "PART_MISMATCHES",
      "PART_DETAILED_STOCK"
    ],
    "attribute_ids": ["4194", "4195", "8229", "10098", "85", "31"],
    "human_texts": true
  },
  "filters": {"price_color_indexes": [], "search": "", "categories": []},
  "visibility": "VALIDATION_STATE_FAIL",
  "sort_by": "SORT_BY_CREATED_AT",
  "sort_dir": "SORT_DIRECTION_DESC",
  "company_id": "<target company id>",
  "is_sell_services": false,
  "is_super_econom_enabled": false,
  "is_global_seller": true,
  "return_total_items": true,
  "offset": 0,
  "limit": 100,
  "cursor": ""
}
```

除 `company_id`、分页游标和经真实页面证明确需变化的店铺能力字段外，不自行发明字段。`x-o3-company-id` 必须与请求体 `company_id` 一致。

### 2. 真实响应解析

错误结构按下列真实层级处理：

```json
{
  "code": "DESCRIPTION_DECLINE",
  "field": "description",
  "attribute_id": "4180",
  "state": "moderated",
  "level": "ERROR_LEVEL_ERROR",
  "texts": {
    "attribute_name": "名称",
    "description": "错误描述",
    "short_description": "",
    "params": {},
    "hint_code": "",
    "message": "",
    "hint_content": ""
  }
}
```

测试夹具必须保留该嵌套层级，并继续验证图片错误即使描述包含“名称”也不会被自动处理。

### 3. 页面标题校验

先完成静态检查，再填写新标题，触发页面校验，最后检查新值的 `validity.valid`。校验失败时禁止点击送审，并恢复原名称或安全退出。

### 4. 账号与店铺仓储

补齐账号和店铺的创建、查询、状态更新、启用/停用、关联查询及测试。不能把邮箱密码、验证码、Cookie 或令牌写入 SQLite。

### 5. 本地数据保护

更新 `.gitignore`，至少排除 `data/`、`profiles/`、SQLite 数据库及其 WAL/SHM、日志、截图、报表临时文件和本地密钥配置。

## 验收条件

1. 用真实结构脱敏夹具证明扫描请求体和响应解析正确。
2. 标题错误和图片错误排除测试通过。
3. 新标题填写后的 validity 校验有回归测试。
4. 账号和店铺仓储方法有数据库测试。
5. `pytest`、Ruff 和 `compileall` 全部通过。
6. 工作区干净，每个独立修复有清晰提交。
7. 不执行真实商品修改，不推送远程仓库。

## 阶段结束条件

完成上述纠偏后停止继续开发，提交测试证据和 Git 提交列表，交由 Codex 复核。复核通过后才继续任务 14–18。
