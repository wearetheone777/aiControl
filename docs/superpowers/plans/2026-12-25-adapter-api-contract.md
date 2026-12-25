# 适配器与 API 契约健壮性迭代 实施计划

> 编号：F160–F164（原自标编号撞号已重排，逐条对照见设计稿 E1/E2/E4/E5/E6；旧→新映射见 docs/ITERATION.md 第九十二轮）。

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:executing-plans（本任务由主控内联执行，逐任务勾选）。

**Goal:** 修复 5 个适配器/API 契约健壮性缺陷（业务码字符串容错、Loomy 信封口径、模板地址请求期异常、批量签到 ids 校验、badazi 业务码口径统一），每个条目配回归测试。

**Architecture:** 只改 `backend/app/adapters/**` 与 `backend/app/api/**`；适配器条目用 `tests/helpers.Fake`（httpx.MockTransport 回放）测，API 条目用请求级测试（临时数据目录）。TDD：先写失败测试，再实现。

**Tech Stack:** Python 3 + Starlette + httpx.MockTransport + pytest（后端纯 Python 依赖，不引入新包）。

## Global Constraints

- 只动 `backend/app/adapters/**`、`backend/app/api/**` 与新增测试文件；不改 `backend/app/services/**`、`frontend/**`、`docs/**`（本计划与设计稿除外）、`backend/app/api/accounts.py`、`backend/app/services/export_service.py`。
- 不引入新依赖；不改对外 API 数据格式（仅收紧非法输入拒绝口径）。
- 测试用临时数据目录，不读写真实 `backend/data/`；适配器测试一律本地回放，不打真实接口。
- 提交信息沿用 `feat(scope): …` / `fix(scope): …` / `test(scope): …` 中文风格；一个可验收增量一个 commit；只提交本地，不 push。
- 在工作树 `.worktrees/feat-adapter-contract-robustness-20261225`（分支 `feat/adapter-contract-robustness-20261225`）内改，不改主目录工作区。

---

## Task 1: E1 `Reply.business_ok()` 认字符串业务码 "0"

**Files:**
- Modify: `backend/app/adapters/http.py`（`Reply.business_ok`）
- Test: `backend/tests/test_adapter_contract.py`（新建）

**Interfaces:**
- Produces: `Reply.business_ok() -> bool`，对 `code` 为 0 / 0.0 / "0" / "00" 返回 True，其余 False。

- [ ] **Step 1: 写失败测试**（已写：`test_reply_business_ok_accepts_zero_code_shapes` / `test_reply_business_ok_rejects_nonzero_code_shapes`）
- [ ] **Step 2: 跑测试确认失败**（已确认 RED：`{"code":"0"}`、`{"code":"00"}` 判 False）
- [ ] **Step 3: 最小实现**（已实现：`Reply.business_ok` 归一化零值口径）
- [ ] **Step 4: 跑测试确认通过**（已确认 GREEN：9 passed）
- [ ] **Step 5: 提交**（已提交：`fix(adapters): business_ok 认字符串业务码 0（F160）`）

## Task 2: E2 Loomy `_call` 信封判定与 `_invites_call` 一致

**Files:**
- Modify: `backend/app/adapters/loomy.py`（`LoomyAdapter._call`）
- Test: `backend/tests/test_adapter_contract.py`（追加）

**Interfaces:**
- Consumes: `LoomyAdapter._call(path, method, body) -> (data | None, error | None, code)`
- Produces: `_call` 在 `success is True` 或（`success` 缺省、`code` 缺省 / `code in _POINTS_OK_CODES`、payload 非空）时判成功。

- [ ] **Step 1: 写失败测试**（已写：`test_loomy_summary_accepts_code_envelope_without_success`）
- [ ] **Step 2: 跑测试确认失败**（已确认 RED：`_call` 要求 `success is True`，`{"code":"0"}` 返回 error）
- [ ] **Step 3: 最小实现**（已实现：`_call` 成功判定与 `_invites_call` 同口径，`success:false` / 非 JSON 仍失败）
- [ ] **Step 4: 跑测试确认通过**（已确认 GREEN：10 passed；既有 `test_loomy.py` 仅剩既有环境失败 `test_loomy_is_registered_with_checkin_and_balance`）
- [ ] **Step 5: 提交**（已提交：`fix(adapters): loomy _call 信封判定与 _invites_call 同口径（F161）`）

## Task 3: E4 `GenericAdapter._step` 请求期 `check_url` 异常兜底

**Files:**
- Modify: `backend/app/adapters/generic.py`（`GenericAdapter._step`）
- Test: `backend/tests/test_adapter_contract.py`（追加）

**Interfaces:**
- Consumes: `check_url`、`TemplateError`
- Produces: `_step` 在 `check_url` 抛 `TemplateError` 时返回
  `AdapterResult(result="failed", code="template_url")`，不抛异常。

- [ ] **Step 1: 写失败测试**

```python
# 追加到 backend/tests/test_adapter_contract.py
from app.adapters.generic import GenericAdapter


def test_generic_step_returns_failed_when_check_url_rejects():
    template = {"base_url": "https://127.0.0.1/api", "steps": {"probe": {"method": "GET", "path": "/u"}}}
    adapter = GenericAdapter(credential=json.dumps({"token": "t"}), template=template)
    # check_url 在请求期拦截回环地址 → 应翻成失败结果，而不是抛 TemplateError（500）
    res = adapter.probe()
    assert res.result == "failed" and res.code == "template_url"
```

- [ ] **Step 2: 跑测试确认失败**

Run: `cd backend && python -m pytest tests/test_adapter_contract.py::test_generic_step_returns_failed_when_check_url_rejects -q`
Expected: FAIL（抛 `TemplateError`）。

- [ ] **Step 3: 最小实现**

```python
# backend/app/adapters/generic.py —— _step 开头
        method = str(step.get("method", "GET")).upper()
        try:
            url = check_url(self.template.get("base_url", "").rstrip("/") + str(render(step["path"], self.ctx)))
        except TemplateError as e:
            return AdapterResult(result="failed", code="template_url",
                                 message=f"模板地址在请求期被拦：{e}")
```

- [ ] **Step 4: 跑测试确认通过**

Run: `cd backend && python -m pytest tests/test_adapter_contract.py -q`
Expected: PASS。

- [ ] **Step 5: 提交**

```bash
git add backend/app/adapters/generic.py backend/tests/test_adapter_contract.py
git commit -m "fix(adapters): 通用模板请求期地址校验异常兜底（F162）"
```

## Task 4: E5 `/api/checkins/run-stream` 的 ids 元素校验

**Files:**
- Modify: `backend/app/api/checkins.py`（`run_checkins_stream`）
- Test: `backend/tests/test_adapter_contract.py`（追加，请求级）

**Interfaces:**
- Consumes: `ApiError`
- Produces: `ids` 元素必须是整数（拒绝 bool / 非整数 float）→ 422。

- [ ] **Step 1: 写失败测试**

```python
# 追加到 backend/tests/test_adapter_contract.py
from app.api.checkins import run_checkins_stream


def _stream_call(body):
    class _Req:
        method = "POST"
        query_params = {}
        path_params = {}
        url = type("U", (), {"path": "/"})()
        state = {}
    try:
        run_checkins_stream(_Req(), body)
    except ApiError as e:
        return e.status
    return None


def test_checkin_stream_rejects_bool_and_float_ids():
    assert _stream_call({"ids": [True]}) == 422
    assert _stream_call({"ids": [1.5]}) == 422


def test_checkin_stream_accepts_int_ids():
    # 合法整数 ids 不因校验被拒（账号不存在走 missing 分支，不抛 422）
    assert _stream_call({"ids": [1, 2]}) is None
```

- [ ] **Step 2: 跑测试确认失败**

Run: `cd backend && python -m pytest tests/test_adapter_contract.py -q -k checkin_stream`
Expected: FAIL（`True` / `1.5` 被静默接受）。

- [ ] **Step 3: 最小实现**

```python
# backend/app/api/checkins.py —— run_checkins_stream 的 ids 元素校验
        ids = []
        for value in raw_ids:
            if isinstance(value, bool) or not isinstance(value, int):
                raise ApiError(422, "ids 里只能有整数")
            ids.append(value)
```

- [ ] **Step 4: 跑测试确认通过**

Run: `cd backend && python -m pytest tests/test_adapter_contract.py -q`
Expected: PASS。

- [ ] **Step 5: 提交**

```bash
git add backend/app/api/checkins.py backend/tests/test_adapter_contract.py
git commit -m "fix(api): 批量签到流式接口 ids 元素校验（F163）"
```

## Task 5: E6 `badazi._succeeded` 业务码口径与 `Reply.business_ok` 统一

**Files:**
- Modify: `backend/app/adapters/badazi.py`（`DumateAdapter._succeeded`）
- Test: `backend/tests/test_adapter_contract.py`（追加）

**Interfaces:**
- Consumes: `Reply.business_ok`（Task 1 已统一零值口径）
- Produces: `_succeeded(reply) -> bool` 复用 `reply.business_ok()`，认字符串 "0"。

- [ ] **Step 1: 写失败测试**

```python
# 追加到 backend/tests/test_adapter_contract.py
from app.adapters.badazi import DumateAdapter
from app.adapters.http import Reply


@pytest.mark.parametrize("body,expected", [
    ({"code": "0"}, True), ({"code": 0}, True), ({"success": True}, True),
    ({"success": False}, False), ({"code": "1"}, False), ({"code": 1}, False),
])
def test_badazi_succeeded_uses_business_ok_zero_code_rule(body, expected):
    assert DumateAdapter._succeeded(Reply(200, body)) is expected
```

- [ ] **Step 2: 跑测试确认失败**

Run: `cd backend && python -m pytest tests/test_adapter_contract.py -q -k badazi_succeeded`
Expected: FAIL（`{"code":"0"}` 当前判 False）。

- [ ] **Step 3: 最小实现**

```python
# backend/app/adapters/badazi.py —— DumateAdapter._succeeded
    @staticmethod
    def _succeeded(reply) -> bool:
        # 复用共享的 Reply.business_ok 零值口径（认数字 0 / 字符串 "0"），与同族适配器一致
        return reply.ok and reply.business_ok()
```

- [ ] **Step 4: 跑测试确认通过**

Run: `cd backend && python -m pytest tests/test_adapter_contract.py -q`
Expected: PASS。

- [ ] **Step 5: 提交**

```bash
git add backend/app/adapters/badazi.py backend/tests/test_adapter_contract.py
git commit -m "fix(adapters): badazi _succeeded 复用 business_ok 零值口径（F164）"
```

---

## 收尾（所有任务之后）

- [ ] 跑受影响主题测试：`python -m pytest tests/test_adapter_contract.py tests/test_adapters.py tests/test_loomy.py tests/test_checkin_stream.py tests/test_custom.py tests/test_badazi*.py -q`
- [ ] 跑全量：`python -m pytest tests -q`（预期仅 `tests/test_deploy_template.py::test_install_script_syntax_and_wiring` 环境性失败；`tests/test_loomy.py::test_loomy_is_registered_with_checkin_and_balance` 为既有环境失败，基线提交上同样失败）
- [ ] `docs/FEATURE-BACKLOG.md` 登记 F160–F164（若该文件正被他人改动冲突，则只在汇报中给出待登记条目，不强改）
- [ ] 将 `feat/adapter-contract-robustness-20261225` 合回本地 `dev`（fast-forward 优先；冲突手工解并说明），只提交本地不 push
