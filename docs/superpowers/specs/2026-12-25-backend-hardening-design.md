# 后端健壮性加固批次设计（边界校验 / 账本一致性 / 导出安全 / 适配器健壮性）

- 日期：2026-12-25
- 分支：`feat/backend-hardening-20261225`（工作树 `.worktrees/feat-backend-hardening-20261225`，基于 dev HEAD `118fef8`）
- 来源：自主盘点（`docs/superpowers/**`、`docs/FEATURE-BACKLOG.md`、git log）后，从"无需用户拍板 / 不依赖真实账号 / 不涉外部授权"的后端可信缺陷里挑出的 5 条
- 约束：不改对外 API 结构 / 数据表结构 / CI / 版本号 / 依赖；测试全部本地回放 + 临时数据目录，不碰真实 `backend/data/`；只提交本地、不 push。

## 一、条目选择与理由

现有 4.1 队列已清空、4.2 剩余项都要真实凭据或用户拍板。因此本轮转向**可独立验证的后端健壮性缺陷**（任务允许的三类：错误处理与边界校验 / 幂等与账本一致性 / 适配器健壮性），逐条都先读代码确认是真实缺陷、有明确根因、能写回放测试。

| # | 条目 | 模块 | 类别 | 根因（现行代码事实） |
|---|---|---|---|---|
| H1 | `POST /api/lottery` 的 `cost_points` 边界校验 | `api/lottery.py` | 边界校验 + 账本一致性 | `int(body.get("cost_points") or 0)` 无校验：非数字/列表 → 500；负数被接受 → `run_lottery` 的 `after = before - cost + gain` 会把负成本当"送分"，凭空造出积分；布尔 `True` 被当 1 |
| H2 | `run_lottery` 负成本钳制 | `services/checkin_service.py` | 账本一致性（纵深防御） | 即便历史/脏数据里有负 `cost_points` 行，`cost = int(lottery["cost_points"] or 0)` 仍会铸分；非数字脏值还会抛异常 |
| H3 | `POST /api/accounts/import` 的 `account_id` 非整数 | `api/accounts.py` | 边界校验 | `target_id = int(target) if target else None` 未捕获 `ValueError`：传 `"abc"` → 500（应 422） |
| H4 | CSV 导出公式注入防护 | `services/export_service.py` | 导出安全（CWE-1236） | `_csv` 原样写出单元格；别名 / 备注 / 日志 / 平台报错等字段以 `= + - @` 开头时会被 Excel / Sheets 当公式执行 |
| H5 | 自定义模板 `status` 选择器健壮性 | `adapters/generic.py` | 适配器健壮性 | `reply.status in [int(s) for s in wanted]`：`status` 写成单个 int（本可视为合法）→ `TypeError: 'int' object is not iterable`，整个 runner 崩；`validate_template` 也不校验 status 字段 |

## 二、逐条设计（最小改动）

- **H1**：在写入前把 `cost_points` 归一为"不小于 0 的整数"（接受 int 与整数值 float，拒绝 bool / 非数字 / 负 / 非整 float → 422），落库用归一后的值。
- **H2**：`cost = 0 if managed else max(0, int(lottery["cost_points"] or 0))`，并用 `try/except (TypeError, ValueError)` 兜底脏值为 0；负成本 → 0，不再 `before - (-100)` 铸分。
- **H3**：`target` 非空时 `try: int(target) except (TypeError, ValueError): raise ApiError(422, "account_id 必须是整数")`。
- **H4**：新增 `_safe_cell(value)`：字符串且首字符 ∈ `= + - @ \t \r` 且不是纯数字（`^-?\d+(\.\d+)?$`）时前缀单引号；**纯数字（含负数金额）保持原样**。所有 CSV 出口（流水 / 签到 / 账号 / 任务运行 / 网关请求）共用 `_csv`，一处修全覆盖。
- **H5**：新增 `_status_codes()`（单个 int/数字串或数组都接受，解析不出的跳过，无有效值回退为 2xx 判定）与 `_is_status_code()`；`_step` 用归一后的集合判定；`_check_step` 校验 `status` 若存在必须是 100–599 的码或数组（否则模板校验报问题）。

## 三、测试与验证策略

- 新建 `backend/tests/test_backend_hardening.py`，每条一个用例（H1 用参数化坏值、H3 用 `"abc"`、H4 断言危险字符被中和且负数保留、H5 覆盖单个 int 与非法值）。全部临时数据目录。
- 先 RED（6 failed，失败原因与根因逐一对应）→ 再实现 → GREEN → 相关主题回归（test_api / test_p14 / test_p1 / test_custom / test_gateway_logs）→ 全量 `python -m pytest tests -q`。
- 全量预期：仅已知环境失败 `test_deploy_template::test_install_script_syntax_and_wiring`（WSL bash 不认 Windows 路径）。

## 四、非目标

- 不重构无关代码；不改对外接口形状（H1/H3 只是把 500 变 422、把越界值拒掉）；不引入依赖。
