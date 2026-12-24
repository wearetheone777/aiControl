# CodeArts 签到假成功修复 Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** 修掉 CodeArts 适配器的「假成功」——签到成功必须以平台侧真实到账 / 真实签到状态为准；同时修正余额读数口径（remain 取错字段），并补回归测试锁死「HTTP 没报错 ≠ 签到成功」。

**Architecture:** 只改 `backend/app/adapters/codearts.py` 一个生产文件 + 一个新测试文件。核心三处：
1. `_checkin()` 的 claim 判定从「HTTP 200 / code==0 就算成功」改成「平台回执里 status 属于已到账态（CLAIMED/CONFIRMED/CONSUMED）才算成功」，claim 被平台拒（HTTP 400 + `error_code`）时判 failed。
2. `idempotentKey` 不再用含 `:` 的 IAM uid 拼（原值含冒号 → 平台直接 400 `idempotentKey : Parameter is invalid`），改成 uid 的 sha1 摘要 + 时间戳。
3. `parse_stats()` 的 remain 不再从 `package_credit_amount - package_credit_used` 反推，改读平台真实的 `package_credit_remain`；total/used 读 `total_credit_pool`/`used_credit_pool`。

**Tech Stack:** Python 3.12 标准库 + httpx（回放用 `httpx.MockTransport`）+ pytest。

## Global Constraints

- 工作树：`C:\code\zcode\aiControl\.worktrees\fix-codearts-checkin-20261225`，分支 `fix/codearts-checkin-20261225`，基于 `f68d820`。**只在这个工作树里改**，主目录 dev 工作区不动。
- 不改对外 API / 数据格式（`checkin_records.detail_json` 只新增字段，不删不改既有字段语义）。
- 不引入新依赖；只用标准库 + 已有 httpx。
- 不动 WorkBuddy #67 / wb2api / claude-remote glados；不调用 refresh 接口；不 push、不发版。
- 提交信息风格：`fix(codearts): …`，中文描述。
- 测试：`cd backend; python -m pytest tests/test_codearts_adapter.py -q`（工作树内）。
- 已知的环境性失败项（与本改动无关）：`tests/test_deploy_template.py::test_install_script_syntax_and_wiring`。

---

## 已确认的根因（Phase 1–3 已完成，勿重复猜测）

2026-12-25 实测（真实账号 #55–#60，只读复现 + 一次真实 claim）：

1. **假成功的直接原因**（`backend/app/adapters/codearts.py` 的 `_checkin()`）：
   claim 请求真实返回 **HTTP 400**，body 是 `{"error_code":"PROMPTCENTER.00000001","error_msg":"idempotentKey : Parameter is invalid"}`。
   这个 body **没有 `code` 字段**，而 `_envelope_code()` 对没有 `code` 的 dict 返回 `0`
   （`num = _num(body.get("code"))` → `_num(None)` → `None` → `int(num) if num is not None else 0` → **0**）。
   于是 `elif code == 0 or reply.status == 200:` 分支成立 → `did_success = True` → 报「签到成功 +50 积分」。
   同时 `reward` 取自 **claim 响应**的 `benefitAmount`（为 None），回退到 **delivery 活动项**的 `benefitAmount=50` → 凭空写出 +50。
   平台侧实际上一次都没领到（`campaignId=34` 仍是 `ELIGIBLE`、`pendingCount=1`）。

2. **为什么 claim 会 400**：`idempotentKey` 原为 `f"claim_{uid}_{ms}"`，而 uid 是 IAM 串 `iam::01a27f87aa74731fb7550f6ab98adfab:user:hw150account3`，
   含 `:` → 平台报 `idempotentKey : Parameter is invalid`。
   实测有效形态：`claim_<sha1(uid|date) 十六进制>`、纯 32 位 hex、`claim_<uid 去冒号>` 均 HTTP 200；含冒号必 400。

3. **余额读数口径 —— 实测无问题，不改**：拿 6 个账号的真实 `/snap-manager/v1/statistics/plugin` 响应，
   把**修复前**的 `parse_stats()` 与**修复后**逐项对比，结果 **remain / total / used 三项完全一致**。
   平台 `usageTotalPackageCredit` 里 `package_credit_amount` / `package_credit_used` / `package_credit_remain` 本来就自洽
   （remain 是平台算好的真实剩余）；「total/used 没变」的表象是**假成功**造成的 —— 领取从未发生，余额自然一动不动。
   **因此余额口径不做修改**，只新增 `expiring`（`package_credit_expiring_amount`，2026-12-25 领取后 = 50，
   即当日签到所得的 50 分次日过期）作为可见信息，不改变任何既有字段的取值。
   （计划初稿曾假设「remain 由 total-used 反推导致读错」，被实测证伪，已作废。）

4. **真实签到入口确认**：`GET /v1/ops/delivery?channel=IDE` → `data.items[]` 里 `type=USER_LOGIN`、`campaignId=34`、
   `title="Daily Check-in: Claim 50 Credits"`、`benefitAmount=50` → `POST /v1/ops/claim`（`campaignId=34, channel=IDE`）
   → `POST /v1/ops/confirm`（`campaignId=34`）→ `GET /snap-manager/v1/statistics/plugin` 回读 `package_credit_remain`。
   claim 回执字段：`data.status`（CLAIMED → confirm 后 CONFIRMED）、`data.totalAmount=50`、`data.claimedAt`、
   `data.expireAt`（次日过期）、`data.pointBucket="GENERAL"`。
   平台「每天只能领一次」的真实信号是业务码 **40001**（`"尚未到达权益刷新时间，暂时无法领取"`）。

## 真实签到结果（2026-12-25 已执行，平台侧回读确认）

| # | 账号 | campaign 状态 | remain（领取后） | 真实到账 |
|---|---|---|---:|---:|
| 55 | CodeArts hw150-1(86e9) | CONFIRMED | 50.00 | +50 |
| 56 | CodeArts hw150account3 | CONFIRMED | 346.48 | +50 |
| 57 | CodeArts hw150-4 | CONFIRMED | 233.74 | +50 |
| 58 | CodeArts hw157-02 | CONFIRMED | 314.19 | +50 |
| 59 | CodeArts hw090312416572347 | CONFIRMED | 348.73 | +50 |
| 60 | CodeArts hw157account | CONFIRMED | 50.00 | +50 |

领取后 `package_credit_amount` 300 → 350、`package_credit_expiring_amount` 0 → 50（当日新增的 50 分次日过期）。

---

### Task 1: claim 回执判定 —— 只有平台说「已到账」才算成功

**Files:**
- Modify: `backend/app/adapters/codearts.py`（`_checkin()` 内 claim 分支，约 500–540 行）
- Test: `backend/tests/test_codearts_adapter.py`

**Interfaces:**
- Consumes: `_envelope_code(body) -> int`（已存在）、`_dig(obj, *keys)`（已存在）、`AdapterResult`。
- Produces: 新增模块级函数 `_claim_receipt_ok(body) -> tuple[bool, str]`，
  返回 `(是否已到账, 说明文字)`。判定依据：`data.status` ∈ {CLAIMED, CONFIRMED, CONSUMED} 为真到账；
  `data.status` 为空/未知为假；`code==40001` 为「今日已领」。

- [ ] **Step 1: 写失败测试**

在 `backend/tests/test_codearts_adapter.py` 末尾追加：

```python
def test_claim_rejected_by_platform_is_not_reported_as_success():
    """平台用 400 + error_code 拒了 claim（没有 code 字段）时必须判失败，不能报「签到成功」。"""
    fake = Fake({DELIVERY: [ok(DAILY_ELIGIBLE)],
                 CLAIM: [(400, {"error_code": "PROMPTCENTER.00000001",
                                "error_msg": "idempotentKey : Parameter is invalid"})],
                 STATS: [ok(STATS_OK)]})
    res = ca(fake).checkin()
    assert res.result == "failed"
    assert "Parameter is invalid" in res.message or "PROMPTCENTER" in res.message
    assert res.gained_points == 0


def test_claim_http_200_but_no_credit_status_is_not_success():
    """HTTP 200 + code=0 但回执里没有「已到账」状态（老平台只回 benefitAmount）时也不能算成功。"""
    fake = Fake({DELIVERY: [ok(DAILY_ELIGIBLE)],
                 CLAIM: [ok({"benefitAmount": 50})],
                 STATS: [ok(STATS_OK)]})
    res = ca(fake).checkin()
    assert res.result == "failed"
    assert res.gained_points == 0


def test_claim_confirmed_receipt_counts_as_real_credit():
    """回执 status=CLAIMED/CONFIRMED 才算真到账，积分取回执里的真实数额。"""
    for status in ("CLAIMED", "CONFIRMED", "CONSUMED"):
        fake = Fake({DELIVERY: [ok(DAILY_ELIGIBLE)],
                     CLAIM: [ok({"status": status, "totalAmount": 50})],
                     CONFIRM: [ok({"status": "CONFIRMED"})],
                     STATS: [ok(STATS_OK)]})
        res = ca(fake).checkin()
        assert res.result == "ok", status
        assert res.gained_points == 50, status


def test_platform_says_already_claimed_today_is_already_not_ok():
    """平台回 40001（每天只能领一次）时判 already，不重复记到账。"""
    fake = Fake({DELIVERY: [ok(DAILY_ELIGIBLE)],
                 CLAIM: [(200, {"code": 40001, "message": "尚未到达权益刷新时间，暂时无法领取"})],
                 STATS: [ok(STATS_OK)]})
    res = ca(fake).checkin()
    assert res.result == "already"
    assert res.gained_points == 0
```

- [ ] **Step 2: 跑测试确认失败（RED）**

Run: `cd backend; python -m pytest tests/test_codearts_adapter.py -q`
Expected: 上面 4 个新用例失败（前 3 个得到 `ok`/gained 50，第 4 个得到 `ok`）。

- [ ] **Step 3: 实现最小修复**

在 `backend/app/adapters/codearts.py` 里：

(a) 把 `_envelope_code` 改成「body 里没有 `code` 字段就返回 `None`，不要当成 0」：

```python
def _envelope_code(body) -> int | None:
    """业务码。body 里没有 code 字段时返回 None —— 「没有业务码」和「业务码=0」不是一回事，
    平台用 error_code 报错时就是这种形状，当成 0 会把失败读成成功。"""
    if not isinstance(body, dict):
        return None
    num = _num(body.get("code"))
    return int(num) if num is not None else None
```

(b) 新增回执判定函数：

```python
_CREDITED_STATUSES = {"CLAIMED", "CONFIRMED", "CONSUMED"}


def _claim_receipt(body) -> tuple[bool, str]:
    """领取回执 → (是否已到账, 说明)。只有平台回执里的 status 是已到账态才算真领到。"""
    if not isinstance(body, dict):
        return False, "领取回执格式无法识别"
    code = _envelope_code(body)
    message = str(body.get("message") or body.get("msg") or "").strip()
    if code == 40001:
        return False, "今日已领取（平台返回 40001）"
    if code not in (None, 0):
        return False, message or f"领取被平台拒绝（code={code}）"
    error_code = str(body.get("error_code") or "").strip()
    if error_code:
        return False, (str(body.get("error_msg") or message or error_code).strip()
                       or f"领取被平台拒绝（{error_code}）")
    data = body.get("data") if isinstance(body.get("data"), dict) else {}
    status = str(_dig(data, "status") or body.get("status") or "").upper()
    if status in _CREDITED_STATUSES:
        return True, status
    return False, message or "平台未回执到账状态，不能算签到成功"
```

(c) 在 `_checkin()` 的 claim 分支里替换判定：

把
```python
                code = _envelope_code(reply.dict)
                if code == 40001:
                    did_already = True
                elif code in (40401, 4006):
                    continue        # 当前不在活动期：跳过这一项
                elif code == 0 or reply.status == 200:
                    did_success = True
                    r = _num(_dig(reply.dict, "benefitAmount", "benefit_amount", "reward")) if isinstance(reply.dict, dict) else None
                    if r is None:
                        r = _num(_dig(c, "benefitAmount", "benefit_amount", "reward"))
                    reward += r or 0.0
                    self._confirm(cid)
                else:
                    msg = _envelope_message(reply.dict) or (reply.text or "")[:120] or f"code={code}"
                    last_fail = AdapterResult(result="failed", code=str(code), message=f"领取失败：{msg}")
                    continue
```
改成
```python
                if reply.status >= 400:
                    # 平台直接拒了（4xx）：这是失败，不能按「没报错」算成功
                    detail_msg = (str(reply.dict.get("error_msg") or "").strip()
                                  or str(reply.dict.get("message") or "").strip()
                                  or (reply.text or "")[:120] or f"HTTP {reply.status}")
                    error_code = str(reply.dict.get("error_code") or reply.status)
                    last_fail = AdapterResult(result="failed", code=str(error_code),
                                              message=f"领取失败：{detail_msg}")
                    continue
                credited, receipt_note = _claim_receipt(reply.dict)
                if not credited:
                    if _envelope_code(reply.dict) == 40001:
                        did_already = True
                    elif _envelope_code(reply.dict) in (40401, 4006):
                        continue    # 当前不在活动期：跳过这一项
                    else:
                        last_fail = AdapterResult(result="failed", code=str(_envelope_code(reply.dict) or ""),
                                                  message=f"领取未到账：{receipt_note}")
                        continue
                else:
                    did_success = True
                    data = reply.dict.get("data") if isinstance(reply.dict.get("data"), dict) else {}
                    r = _num(_dig(data, "totalAmount", "total_amount", "benefitAmount",
                                  "benefit_amount", "reward"))
                    reward += r or 0.0
                    self._confirm(cid)
```

- [ ] **Step 4: 跑测试确认通过（GREEN）**

Run: `cd backend; python -m pytest tests/test_codearts_adapter.py -q`
Expected: 全部 PASS（含原有 13 项）。
注意：原 `test_checkin_claims_eligible_daily_campaign_and_confirms` 用的回放是 `ok({"benefitAmount": 100})`
（没有 status），按新规则会判失败 —— 需要把该用例的回放改成真实形状 `ok({"status": "CLAIMED", "totalAmount": 100})`，
这是**修正回放数据以匹配真实平台回执**，不是削弱断言（新增用例另行锁住「无 status 不得判成功」）。

- [ ] **Step 5: 提交**

```bash
git add backend/app/adapters/codearts.py backend/tests/test_codearts_adapter.py
git commit -m "fix(codearts): 领取以平台回执到账状态为准，不再把 HTTP 没报错当签到成功"
```

---

### Task 2: idempotentKey 不再用带冒号的 IAM uid

**Files:**
- Modify: `backend/app/adapters/codearts.py`（`_checkin()` 拼 idempotentKey 处）
- Test: `backend/tests/test_codearts_adapter.py`

**Interfaces:**
- Consumes: `pick(self.cred, "uid", "userId")`（已存在）。
- Produces: 新增模块级函数 `_idempotent_key(uid: str, stamp_ms: int) -> str`，返回不含 `:` 的 `claim_<sha1前16位>`。

- [ ] **Step 1: 写失败测试**

```python
def test_idempotent_key_has_no_colon_and_is_stable_per_uid():
    """IAM uid 含冒号，直接拼进 idempotentKey 会被平台拒（400）。键必须是 uid 的摘要。"""
    key = codearts._idempotent_key("iam::abc:user:someone", 1700000000000)
    assert ":" not in key
    assert key.startswith("claim_")
    assert key == codearts._idempotent_key("iam::abc:user:someone", 1700000000000)
    assert key != codearts._idempotent_key("iam::other:user:someone", 1700000000000)


def test_claim_request_sends_colon_free_idempotent_key():
    fake = Fake({DELIVERY: [ok(DAILY_ELIGIBLE)],
                 CLAIM: [ok({"status": "CLAIMED", "totalAmount": 50})],
                 CONFIRM: [ok({"status": "CONFIRMED"})],
                 STATS: [ok(STATS_OK)]})
    ca(fake, uid="iam::01a27f87aa74731fb7550f6ab98adfab:user:hw150account3").checkin()
    body = json.loads(fake.requests[1][4])
    assert ":" not in body["idempotentKey"]
    assert body["idempotentKey"].startswith("claim_")
```

- [ ] **Step 2: 跑测试确认失败（RED）**

Run: `cd backend; python -m pytest tests/test_codearts_adapter.py -q`
Expected: 两个新用例失败（`AttributeError: module 'app.adapters.codearts' has no attribute '_idempotent_key'` /
`":" in body["idempotentKey"]`）。

- [ ] **Step 3: 实现**

在 `backend/app/adapters/codearts.py` 顶部 import 区加 `import hashlib`，并新增：

```python
def _idempotent_key(uid: str, stamp_ms: int) -> str:
    """领取幂等键。IAM uid 里带冒号（iam::xxx:user:yyy），直接拼进 idempotentKey
    会被平台判参数非法（HTTP 400 / PROMPTCENTER.00000001）；用摘要代替冒号。"""
    seed = hashlib.sha1(f"{uid}|{stamp_ms}".encode("utf-8")).hexdigest()[:16]
    return f"claim_{seed}"
```

并在 `_checkin()` 里把
```python
                body = {"campaignId": cid, "channel": "IDE",
                        "idempotentKey": f"claim_{uid}_{int(time.time() * 1000)}"}
```
改成
```python
                body = {"campaignId": cid, "channel": "IDE",
                        "idempotentKey": _idempotent_key(uid, int(time.time() * 1000))}
```

- [ ] **Step 4: 跑测试确认通过（GREEN）**

Run: `cd backend; python -m pytest tests/test_codearts_adapter.py -q`
Expected: 全部 PASS。

- [ ] **Step 5: 提交**

```bash
git add backend/app/adapters/codearts.py backend/tests/test_codearts_adapter.py
git commit -m "fix(codearts): 领取幂等键改用 uid 摘要，避免 IAM uid 里的冒号被平台判非法"
```

---

### Task 3: 余额读数口径 —— remain 取平台真实剩余，total/used 取积分池字段

**Files:**
- Modify: `backend/app/adapters/codearts.py`（`parse_stats()`）
- Test: `backend/tests/test_codearts_adapter.py`

**Interfaces:**
- Consumes: `parse_stats(body) -> dict`（已存在，外部调用方：`_fetch_stats()`）。
- Produces: `parse_stats()` 返回的 dict 语义收紧：
  `total` = 积分池总额（`total_credit_pool`）、`used` = 池内已用（`used_credit_pool`）、
  `remain` = 平台真实剩余（`package_credit_remain`）；并新增 `expiring`（`package_credit_expiring_amount`，快到期的部分）。
  保留原有键名 `remain`/`total`/`used`/`end_date`，不删不改既有语义。

- [ ] **Step 1: 写失败测试**

```python
REAL_STATS = {"metrics": [
    {"name": "usageTotalPackageCredit", "value": 100, "package_credit_amount": 300.0,
     "package_credit_used": 300.0, "package_credit_remain": 0, "package_credit_expiring_amount": 0,
     "package_credit_available": 0, "total_credit_pool": 300.0, "used_credit_pool": 300.0},
], "start_date": "2026-12-16", "end_date": "2027-01-04"}


def test_parse_stats_reads_pool_total_used_and_true_remain():
    """余额口径：total/used 取积分池字段，remain 取平台真实的 package_credit_remain。"""
    stats = codearts.parse_stats(REAL_STATS)
    assert stats["total"] == 300.0
    assert stats["used"] == 300.0
    assert stats["remain"] == 0.0


def test_parse_stats_remain_follows_claimed_credits_not_amount_minus_used():
    """领取后套餐额度重置（amount 300→350）、已用停在原值：remain 必须读平台给的真实剩余。"""
    body = {"metrics": [{"name": "usageTotalPackageCredit", "value": 85,
                         "package_credit_amount": 350.0, "package_credit_used": 300.0,
                         "package_credit_remain": 50.0, "package_credit_expiring_amount": 50.0,
                         "package_credit_available": 50.0, "total_credit_pool": 350.0,
                         "used_credit_pool": 300.0}]}
    stats = codearts.parse_stats(body)
    assert stats["remain"] == 50.0
    assert stats["expiring"] == 50.0


def test_balance_reports_expiring_amount():
    """余额结果要带上快到期的额度（当日签到得的 50 分次日过期）。"""
    fake = Fake({DELIVERY: [ok(DAILY_ELIGIBLE)], STATS: [ok(REAL_STATS)]})
    res = ca(fake).balance()
    assert res.result == "ok"
    assert res.points_after == 0
    assert res.detail["expiring"] == 0
```

- [ ] **Step 2: 跑测试确认失败（RED）**

Run: `cd backend; python -m pytest tests/test_codearts_adapter.py -q`
Expected: 前两个新用例失败（`remain` 现在是 `total-used` 反推 =`0.0` 而非平台真实值，
`expiring` 键不存在）；第三个用例因 `detail` 里没有 `expiring` 失败。

- [ ] **Step 3: 实现**

改写 `backend/app/adapters/codearts.py` 的 `parse_stats()` 关键部分：

```python
    def metric_value(item, *keys):
        for k in keys:
            if k in item:
                n = _num(item[k])
                if n is not None:
                    return n
        return None

    total_item = named("usageTotalPackageCredit", "totalCredit", "total_credit", "total") or {}

    # 口径（2026-12-25 真机核对）：平台同时给两套数——
    #   package_credit_amount/used 是「套餐额度」这一层，签到后会被重置并加赠，
    #   total_credit_pool/used_credit_pool 才是整个积分池的总额与已用，
    #   package_credit_remain 是平台算好的真实剩余。
    # 读数一律以池子与 remain 为准，别拿 amount - used 反推。
    total = metric_value(total_item, "total_credit_pool")
    if total is None:
        total = metric_value(total_item, "package_credit_amount")
    used = metric_value(total_item, "used_credit_pool")
    if used is None:
        used = metric_value(total_item, "package_credit_used")
    remain = metric_value(total_item, "package_credit_remain", "package_credit_available")
    if remain is None:
        remain = metric_value(total_item, "usageTotalPackageCreditRemain",
                              "usageTotalPackageCreditRemaining", "remainCredit",
                              "remainingCredit", "remaining_credit", "remain", "remaining")
    if remain is None and total is not None and used is not None:
        remain = max(0.0, total - used)
    elif remain is None and total is not None:
        remain = max(0.0, total)
    expiring = metric_value(total_item, "package_credit_expiring_amount") or 0.0
```

（删掉原来那套 `pkg_amount`/`pkg_used`/`pkg_remain` 与 `metric(...)` 反推逻辑，
把 `return {...}` 改成 `{"remain": remain, "total": total, "used": used, "end_date": end_date, "expiring": expiring}`。）

同时在 `_balance()` 里把 `expiring` 带进 detail：

```python
        detail = {"points": remain, "total": int(round(stats["total"] or 0)),
                  "used": int(round(stats["used"] or 0)) if stats["used"] is not None else 0,
                  "expiring": int(round(stats.get("expiring") or 0))}
```

并在 `_with_balance()` 的 `detail_keys` 里加 `"expiring"`（调用处传入 `("total", "used", "expire_at", "expiring")`）。

- [ ] **Step 4: 跑测试确认通过（GREEN）**

Run: `cd backend; python -m pytest tests/test_codearts_adapter.py -q`
Expected: 全部 PASS。
注意：原 `test_probe_unclaimed_returns_ok_with_balance` 断言 `res.points_after == 4463` 且 `res.detail["total"] == 13600`；
按新口径（`total_credit_pool` 缺失时回退 `package_credit_amount=13600`）仍成立，
但 `remain` 现在优先取 `package_credit_remain=4462.94` → 4463，不变。该用例应仍 PASS。

- [ ] **Step 5: 提交**

```bash
git add backend/app/adapters/codearts.py backend/tests/test_codearts_adapter.py
git commit -m "fix(codearts): 余额按平台积分池口径读取，remain 不再由总额减已用反推"
```

---

### Task 4: 真实联调复核（工作树代码跑真账号）

**Files:**
- Modify: 无（只跑）
- Test: 一次性脚本（临时文件，不入库）

- [ ] **Step 1: 用修好的适配器对 #55–#60 跑一次真实 checkin**

一次性脚本放在系统临时目录（不入库），用工作树里的 `backend`：
对每个账号 `get_adapter("codearts", credential=decrypted_cred)` → `checkin()`，
打印 `result` / `gained_points` / `message` / `detail`。
预期：6 个账号今天都已领过 → 平台返回 40001 或 campaign 状态 CONFIRMED → 结果应为 `already`（不再是假的 `ok +50`）。

- [ ] **Step 2: 平台侧回读确认**

再跑一次只读探针（delivery + statistics），确认 6 个账号仍是 `CONFIRMED`、`remain` 与 Task 表格一致。

- [ ] **Step 3: 记录到文档**

在 `docs/REAL-WORLD-VERIFICATION.md` 追加一条（编号接续现有最大编号），写明：
真实入口（delivery→claim→confirm→statistics）、真实业务码 40001 的含义、
`idempotentKey` 必须去冒号、回执 `status` 才是到账依据、余额口径字段、
以及 #55–#60 六个账号的真实到账数字。
在 `docs/ITERATION.md` 追加本轮记录（基线、候选队列、决策、已知坑）。

- [ ] **Step 4: 提交**

```bash
git add docs/REAL-WORLD-VERIFICATION.md docs/ITERATION.md
git commit -m "docs: 记录 CodeArts 真实签到入口、假成功根因与 #55-#60 真实到账"
```

---

### Task 5: 主题回归 + 全量测试

**Files:**
- 无（只跑）

- [ ] **Step 1: 主题测试**

Run: `cd backend; python -m pytest tests/test_codearts_adapter.py tests/test_codearts_officeace_cloud.py tests/test_adapters.py -q`
Expected: 全部 PASS。

- [ ] **Step 2: 全量测试**

Run: `cd backend; python -m pytest tests -q`
Expected: 唯一失败是已知环境项 `tests/test_deploy_template.py::test_install_script_syntax_and_wiring`。
若出现其他失败，逐条查清再改，**不要**为了通过而弱化断言。

- [ ] **Step 3: 汇总**

回报工作树路径、分支、commit 列表、全量测试结果（以 pytest 自己的汇总为准，不要用 `| tail` 截断）。

---

## 自查（写完计划后逐条核对）

- **规格覆盖**：完成标准「真实入口」→ Task 1/4；「真实到账」→ Task 1/3/4；「假成功判定已修复 + 回归测试」→ Task 1/2/3/5。全部有对应任务。
- **占位符扫描**：无 TBD/TODO/「类似 Task N」；每个代码步骤都给了完整代码。
- **类型一致性**：`_claim_receipt(body) -> tuple[bool, str]`、`_idempotent_key(uid: str, stamp_ms: int) -> str`、
  `parse_stats(body) -> dict`（键 `remain/total/used/end_date/expiring`）在 Task 1/2/3 中一致。
