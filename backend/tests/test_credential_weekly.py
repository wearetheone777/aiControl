"""凭据健康周报（2026-12-29）。

为什么要有这批用例：告警台账（`cred_alert_center`）与凭据状态机（`credential_watch`）都只看「现在」，
答不上「这周比上周好还是坏」。周报要能被信，五件事必须锁死：

  ① 本周 / 上周的「新增到期/失效」数字与升降方向正确（夹具造两周数据）；
  ② 「已修复」把 expired → ok 的账号算进去，且**仍处于 expired 的账号绝不算已修复**；
  ③ 「仍在使用中的即将到期」只取未来 7 天内、按到期时间从近到远，超窗口的不进；
  ④ 没有任何事件时写「本周无相关事件」，不写「0 个」；
  ⑤ 输出里不出现任何凭据字段（令牌、Cookie、凭据引用）——结构字段也一并检查。

反向验证（② 的反面）：把「已修复」的判定改错（去掉「此刻仍在需处理清单里」或「此刻状态必须是 ok」
这两道闸之一，让仍是 expired 的账号也算作已修复）→ ② 必红。

数据目录 AICTRL_DATA_DIR=backend/tests/.testdata（本工作树独占），不碰用户真实 backend/data。
"""
import json
import os
from datetime import datetime, timedelta

os.environ["AICTRL_DATA_DIR"] = os.path.join(os.path.dirname(__file__), ".testdata")
os.environ["AICTRL_SEED"] = "0"

import pytest  # noqa: E402

from app import config, db, security  # noqa: E402
from app.db import init_db, reset_data  # noqa: E402
from app.services import credential_weekly  # noqa: E402

#: 固定「现在」：2026-12-31 是周四。本周 = 12-28（周一）~ 12-31；上周 = 12-21 ~ 12-27。
NOW = datetime(2026, 12, 31, 10, 0, 0)


@pytest.fixture(autouse=True)
def clean():
    init_db()
    reset_data()
    yield
    reset_data()


def add(alias, platform="loomy", status="active", cred=None, issued_hours_ago=2):
    """一个账号（凭据加密存在 credential_ref 里，与生产一致）。"""
    fields = {"platform": platform, "alias": alias, "status": status, "created_at": db.now()}
    if cred is not None:
        fields["credential_ref"] = security.encrypt(json.dumps(cred, ensure_ascii=False))
    if issued_hours_ago is not None:
        fields["credential_issued_at"] = (NOW - timedelta(hours=issued_hours_ago)).isoformat()
    return db.insert("accounts", fields)


def cred_expiring(hours: float) -> dict:
    """一个 expiresAt 落在 hours 小时后的凭据（loomy 走 accessToken 到期判定，与告警测试同一造法）。"""
    return {"token": "opaque-token", "expiresAt": int((NOW + timedelta(hours=hours)).timestamp())}


def alert(account_id, kind, day, alias="", platform="loomy"):
    """往逐日台账里写一条事件行（周报只读这张表）。"""
    return db.insert("cred_alerts", {
        "account_id": account_id, "kind": kind, "event_date": str(day),
        "alias": alias, "platform": platform, "reason": "", "reason_code": "",
        "seen_at": db.now(), "updated_at": db.now(),
    })


# ============================================================ ① 本周 / 上周对比数字与升降
def test_week_over_week_compare_counts_and_delta():
    """本周 1 个新增到期、上周 2 个：delta = -1，文案写「降 1」。

    丙在上周连着两天都是已失效 —— 同一次事件（连续日期）只算 1 个，不能一天算一个。
    """
    a = add("甲", status="expired")
    alert(a, "expired", "2026-12-29", "甲")                     # 本周（周二）
    b = add("乙", status="expired")
    alert(b, "no_session", "2026-12-22", "乙")                  # 上周（周二）
    c = add("丙", status="expired")
    alert(c, "expired", "2026-12-23", "丙")                     # 上周，连续两天
    alert(c, "expired", "2026-12-24", "丙")
    d = add("丁", cred=cred_expiring(30))
    alert(d, "expiring_soon", "2026-12-30", "丁")               # 本周新增即将到期

    report = credential_weekly.collect(now=NOW)
    dead = report["compare"]["dead"]
    assert (dead["this"], dead["last"], dead["delta"]) == (1, 2, -1)
    assert [item["account_id"] for item in dead["accounts"]] == [a]
    assert sorted(item["account_id"] for item in dead["last_accounts"]) == sorted([b, c])

    expiring = report["compare"]["expiring"]
    assert (expiring["this"], expiring["last"]) == (1, 0)
    assert report["compare"]["renew_failed"]["this"] == 0

    text = credential_weekly.render(report, "zh")
    assert "新增到期/失效：本周 1 个 · 上周 2 个（降 1）" in text
    assert "新增续期失败：本周无相关事件" in text              # 没有数据的那一项不写成 0
    # 本周截止到今天（周四），不把 01-01 之后算进来
    assert "12-28 至 12-31（周一至今天）" in text


# ============================================================ ② 已修复：expired → ok 才算
def test_fixed_counts_recovered_and_never_still_expired():
    """一个从 expired 转回 ok 的账号算已修复；仍是 expired 的那个绝不能算进去。"""
    good = add("已恢复", cred=cred_expiring(100))                # 此刻 ok（100h 远超 72h 阈值）
    alert(good, "expired", "2026-12-29", "已恢复")
    bad = add("还没好", status="expired")                        # 此刻仍 expired
    alert(bad, "expired", "2026-12-29", "还没好")

    report = credential_weekly.collect(now=NOW)
    fixed = {item["account_id"]: item for item in report["fixed"]}
    assert good in fixed
    assert bad not in fixed
    entry = fixed[good]
    assert entry["kinds"] == ["expired"]
    assert entry["last_alert_date"] == "2026-12-29"
    assert entry["recovered_from"] == "2026-12-30"               # 恢复日 ∈ [最后异常日+1, 今天]
    assert entry["recovered_to"] == "2026-12-31"

    text = credential_weekly.render(report, "zh")
    assert "已修复" in text and "已恢复" in text


# ============================================================ ③ 未来 7 天到期：窗口 + 排序
def test_upcoming_only_within_seven_days_and_sorted_by_expiry():
    far = add("一百五十小时后", cred=cred_expiring(150))
    near = add("五小时后", cred=cred_expiring(5))
    mid = add("二十小时后", cred=cred_expiring(20))
    beyond = add("两百小时后", cred=cred_expiring(200))          # 超过 7 天窗口
    expired = add("已经过期", cred=cred_expiring(-3), status="expired")

    report = credential_weekly.collect(now=NOW)
    order = [item["account_id"] for item in report["upcoming"]]
    assert order == [near, mid, far]
    assert beyond not in order and expired not in order
    hours = [item["expires_in_hours"] for item in report["upcoming"]]
    assert hours == sorted(hours)
    assert all(0 <= value <= 7 * 24 for value in hours)

    text = credential_weekly.render(report, "zh")
    assert "仍在使用中的即将到期" in text
    assert text.index("五小时后") < text.index("二十小时后") < text.index("一百五十小时后")


# ============================================================ ④ 无数据写「无相关事件」，不写 0
def test_no_data_says_no_events_instead_of_zero():
    report = credential_weekly.collect(now=NOW)
    assert report["compare"]["dead"]["this"] == 0 and report["compare"]["dead"]["last"] == 0
    text = credential_weekly.render(report, "zh")
    assert "本周无相关事件" in text
    assert "新增到期/失效：本周无相关事件" in text
    assert "0 个" not in text                                    # 不把「没数据」印成「0 个」
    assert credential_weekly.headline(report, "zh").startswith("本周无相关事件")
    # 库里没有账号时也不编数字
    assert "库里还没有账号" in text
    assert "No accounts yet" in credential_weekly.render(report, "en")


# ============================================================ ⑤ 输出不含任何凭据字段
FAKE_ACCESS = "fake-access-token-weekly-1"
FAKE_REFRESH = "fake-refresh-token-weekly-2"

FORBIDDEN_KEYS = {"token", "access_token", "refresh_token", "credential_ref", "cookie",
                  "secret", "password", "authorization", "credential"}


def _walk_keys(node, out: set):
    if isinstance(node, dict):
        for key, value in node.items():
            out.add(str(key))
            _walk_keys(value, out)
    elif isinstance(node, list):
        for value in node:
            _walk_keys(value, out)


def test_output_carries_no_credential_fields():
    account_id = add("带密账号", cred={"access_token": FAKE_ACCESS, "refresh_token": FAKE_REFRESH,
                                       "cookie": "ck-" + FAKE_ACCESS, "expiresAt":
                                           int((NOW + timedelta(hours=30)).timestamp())})
    alert(account_id, "expired", "2026-12-29", "带密账号")

    report = credential_weekly.collect(now=NOW)
    blob = json.dumps(report, ensure_ascii=False)
    texts = credential_weekly.render(report, "zh") + credential_weekly.render(report, "en")
    for secret in (FAKE_ACCESS, FAKE_REFRESH, "ck-" + FAKE_ACCESS):
        assert secret not in blob
        assert secret not in texts

    keys: set = set()
    _walk_keys(report, keys)
    assert not (keys & FORBIDDEN_KEYS), keys & FORBIDDEN_KEYS


# ============================================================ ⑥ 未知单列：不并入失效，也不算修复
def test_unknown_expiry_is_listed_apart_from_failures():
    """凭据在但读不出到期时刻的已失效账号：进「未知」段，不算修复。"""
    aid = add("到期时间说不清", status="expired", cred={"token": "opaque-token"})
    report = credential_weekly.collect(now=NOW)
    # 已失效但到期时刻未知：归「已失效 + 到期不知道」那一栏，不混进「还活着但判不出到期」那一栏
    assert aid in [item["account_id"] for item in report["unknown"]["expired_unknown"]]
    assert aid not in [item["account_id"] for item in report["unknown"]["expiry_unknown"]]
    assert aid not in [item["account_id"] for item in report["fixed"]]
    text = credential_weekly.render(report, "zh")
    assert "未知 / 判不了" in text
    assert "已失效但到期时刻也不知道" in text                     # 失效 + 到期未知：单列，不并入失效统计
    assert "未知 ≠ 失败" in text or "既不并入失效也不算修复" in text


# ============================================================ ⑦ CLI：一条命令出 Markdown
def test_cli_prints_markdown_and_json(capsys):
    from app.tools import weekly_credential as cli

    assert cli.main([]) == 0
    out = capsys.readouterr().out
    assert "# 凭据健康周报" in out and "本周 vs 上周" in out

    assert cli.main(["--json"]) == 0
    payload = json.loads(capsys.readouterr().out)
    assert payload["ok"] is True and payload["headline"] and payload["markdown"]

    assert cli.main(["--lang", "en"]) == 0
    assert "# Credential health weekly" in capsys.readouterr().out

# ---------------------------------------------------------------- ⑧ 外部会话账号：周报一行（Bunny 任务）
def test_weekly_external_sessions_line_and_english_has_no_cjk():
    """外部会话账号在周报里占一句：数量 + 名单 + 迁移入口；英文零 CJK；没有时不占位。"""
    from app.services import report_text

    # 平台用「显示名带中文」的那个（办公小浣熊）：英文侧要换成 Office Raccoon，不能露中文
    add("Raccoon-41", platform="xiaohuanxiong", cred={"accessToken": "t", "authFile": "C:/client/auth.json"})
    add("Local-1", platform="loomy", cred=cred_expiring(200))
    report = credential_weekly.collect(now=NOW)
    assert report["external"]["count"] == 1
    assert report["snapshot"]["total"] == 2          # 外部会话账号仍计在册（它不是失效）

    zh = credential_weekly.render(report, "zh")
    assert "外部会话 1 个" in zh
    assert "Raccoon-41" in zh                        # 名单：能一眼看出该迁移哪个
    assert "办公小浣熊" in zh                        # 平台写显示名，不写 key
    assert "迁移到本项目登录" in zh

    en = credential_weekly.render(report, "en")
    assert "read-only sessions imported from a client" in en
    assert "Office Raccoon" in en                    # 平台名换成英文译名
    assert "Migrate to a sign-in of this project" in en
    assert not report_text.has_cjk(en), en

    # 没有 external 账号：整行不出现（不写「外部会话 0 个」）
    reset_data()
    add("Local-1", platform="loomy", cred=cred_expiring(200))
    report2 = credential_weekly.collect(now=NOW)
    assert report2["external"]["count"] == 0
    assert "外部会话" not in credential_weekly.render(report2, "zh")
    assert "read-only sessions" not in credential_weekly.render(report2, "en")

