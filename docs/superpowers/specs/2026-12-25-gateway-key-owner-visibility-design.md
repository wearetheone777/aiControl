# 网关 Key 归属可见性与面板提示（设计）

日期：2026-12-25　分支：`feat/key-owner-visibility-20251225`　基线：dev `2b8ba0c`

## 背景

上一批（`d24e9b4` / 现 `2b8ba0c`）已让 `migrate()` 在 multi 模式下把 `owner_id = 0` 的历史网关 Key
归给 id 最小的启用管理员，审计动作名 `gateway_keys_owner_adopt_admin`。盘点后发现两个可用性缺口：

1. `keys.public()` 不输出任何 owner 字段。管理员在面板上看不出 Key 属于谁，也看不出哪条 Key
   归属缺失（`owner_id = 0` 或指向已删用户）。
2. 三个与归属相关的审计动作在管理端审计页只显示原始动作码，没有可读文案：
   `gateway_keys_owner_adopt_admin`、`legacy_orphan_backfill`、`legacy_orphan_backfill_failed`。

## 复现证据（先红后绿）

| 缺口 | 复现方式 | 改前表现 |
| --- | --- | --- |
| public() 不带归属 | multi 下建管理员 + 无主 Key，调 `keys.list_keys()` | 返回字段集合里没有 `owner_id` / `owner_name` / `owner_missing`，管理员无法判断归属 |
| 面板看不出归属 | node + vm 加载 `frontend/dist/js/pages/gateway.js`，用带 owner 的 Key 数据调 `gatewayKeys()` | 输出 HTML 里不出现用户名，也不出现「归属缺失」标记；无主 Key 与正常 Key 外观一致 |
| 审计动作无文案 | 同一 node 环境取 `admin.js` 的动作文案表并渲染审计行 | 三个动作直接显示为下划线动作码，没有中文/英文可读名 |

三条均先写成失败测试（`backend/tests/test_gateway_key_owner_visibility_*.py`），实现后再转绿。

## 设计

### 1. `keys.public()` 输出归属（只做加法，且只在 multi）

```python
owner_id: int          # 行上的 owner_id，缺列/空值按 0
owner_name: str | None # 解析到的用户名；解析不到为 None
owner_missing: bool    # owner_id <= 0 或指向不存在/已删除的用户
```

- **single 模式一个字段都不加**：`config.AUTH_MODE != "multi"` 时 `public()` 返回的键集合与改动前
  完全一致（既有前端与既有测试不受影响）。
- **解析方式**：`list_keys()` 一次性 `SELECT id, username FROM users` 建 `{id: username}` 映射再逐行渲染，
  避免 N+1；`get()` 单行解析。用户表不是 `OWNED_TABLES` 成员，作用域内查询不会被改写。
- **owner_missing 口径**：只要名字解析不到就为 true——包含 `owner_id = 0`（历史无主行）与
  `owner_id` 指向已删用户（孤儿行）。这类 Key 在网关上会 403 `missing_owner`，面板必须能看出来。
- 不新增字段到备份 / 导出路径（`BACKUP_FIELDS` 不动），归属不可外带的既有口径不变。

### 2. 面板展示

`gatewayKeys()` 的每一行在标题旁加一枚归属标记：

- 解析到属主：`<span class="chip"><span>归属</span> <b data-i18n-skip>用户名</b></span>`
  （用户名是用户数据，标 `data-i18n-skip` 防止被 i18n 字典误翻）。
- 解析不到：`tag('failed', '归属缺失')`，与「已过期」同级视觉；卡片底部在该状态存在时补一句说明
  「归属缺失的 Key 没有可用属主，网关调用会返回 403 missing_owner；多用户下由迁移归给管理员或删除重建」。
- single 模式下后端不下发 owner 字段，前端 `k.owner_id === undefined` → 两个分支都不渲染，外观与现在一致。

### 3. 审计动作文案

审计页没有动作字典（`admin.js` 直接渲染 `l.action`）。按既有「中文写在 JS 里 + `i18n-en.js` 登记英文」
的零构建 i18n 口径新增：

```js
const AUDIT_ACTION_LABEL = {
  gateway_keys_owner_adopt_admin: '网关 Key 归属回填（归给管理员）',
  legacy_orphan_backfill: '存量无主行回填',
  legacy_orphan_backfill_failed: '存量无主行回填失败',
};
```

渲染为「可读名 + 灰色动作码（`data-i18n-skip`）」，动作码保留，管理员仍能按码筛选与排障。
三条中文在 `i18n-en.js` 的 `exact` 字典里补英文。

## 错误处理与边界

- 用户表不存在（极老库 / 测试手工建库）：解析失败一律 `owner_name = None`、`owner_missing = true`，不抛异常。
- `owner_id` 为字符串或 NULL：按 `int(... or 0)` 收敛，解析不到就标记缺失。
- 不新增查询失败路径：owner 映射查询失败按空映射处理，Key 列表照旧返回。

## 测试

新增 `backend/tests/test_gateway_key_owner_visibility_public.py` 与
`backend/tests/test_gateway_key_owner_visibility_panel.py`（只新增，不改既有测试文件）：

- multi：管理员可见 `owner_id/owner_name`；无主 Key `owner_missing=True`；指向已删用户也标记缺失。
- single：字段集合与改动前逐键相等（锁定「不加字段」）。
- 面板：node + vm 调 `gatewayKeys()`，属主用户名出现、无主 Key 出现「归属缺失」徽标；
  single 数据（无 owner 字段）不出现归属标记。
- 审计：三个动作码都能拿到中文可读名，且 `i18n-en.js` 里有对应英文。

## 不做（YAGNI）

- 不做面板上「改归属」的交互（属主变更走 auth 的 transfer / purge 既有口径）。
- 不动备份导出格式、不动网关鉴权与 `server._owner_of()`。
