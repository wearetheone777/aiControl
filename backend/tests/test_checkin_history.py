"""账号签到历史（2026-12-28）：最近 N 天逐日结论、失败分类、未知口径与前端折叠。

口径与 /api/checkins/daily 同源（逐日复用 checkin_board 的日结论构造），所以同一账号同一天
在账号详情与签到页必须给出同一个结论。六条用例对应本批验收：

  ① 历史聚合（含未执行日）      ② 失败分类映射（临时 / 终态 / 需重登 / 未知）
  ③ 未知积分不显示 0            ④ 默认折叠 7 天、展开更多
  ⑤ 账号页与签到页结论一致      ⑥ 未知 i18n code 走兜底

反向验证：把 checkin_history._gained 的「未知」分支改回 0（`return value, True`），
③ 必须变红——这是「未知不写 0」这条口径的唯一守卫。
"""
import json
import os
import shutil
import subprocess
from datetime import datetime, timedelta
from pathlib import Path

# 本批按任务书用独立数据目录；conftest 若已把 AICTRL_DATA_DIR 固定成别的测试目录，
# config 会沿用先导入的那一个（同一个库，不影响断言），所以这里只设、不清理别人的目录。
os.environ.setdefault("AICTRL_DATA_DIR", os.path.join(os.path.dirname(__file__), ".testdata-chist"))
os.environ.setdefault("AICTRL_SEED", "0")

import pytest
from starlette.testclient import TestClient

from app import config, db, security
from app.db import init_db, reset_data
from app.main import app
from app.services import checkin_history

ROOT = Path(__file__).resolve().parents[2]
DIST = ROOT / "frontend" / "dist"
NODE = shutil.which("node")

_LOADER = r'''const fs = require('fs');
const path = require('path');
const vm = require('vm');
const dist = process.env.FE_DIST;
const fixture = JSON.parse(fs.readFileSync(process.env.FE_FIXTURE, 'utf8'));
const ctx = {
  console,
  setTimeout: () => 0, clearTimeout: () => 0, setInterval: () => 0, clearInterval: () => 0,
  localStorage: { getItem: () => null, setItem() {}, removeItem() {} },
  navigator: { language: 'zh-CN' },
  location: { reload() {} },
  fixture,
  document: {
    querySelector: () => null, querySelectorAll: () => [], addEventListener() {},
    createElement: () => ({ style: {}, setAttribute() {}, appendChild() {},
                            querySelector: () => ({ addEventListener() {} }) }),
  },
};
ctx.window = ctx;
ctx.globalThis = ctx;
ctx.Icon = () => '';
vm.createContext(ctx);
for (const rel of (process.env.FE_LOAD || 'ui.js').split(',')) {
  const file = path.join(dist, 'js', rel);
  vm.runInContext(fs.readFileSync(file, 'utf8'), ctx, { filename: rel });
}
const body = fs.readFileSync(process.env.FE_BODY, 'utf8');
process.stdout.write(JSON.stringify(vm.runInContext(body, ctx, { filename: 'body.js' })));'''


def run_node(tmp_path, load, body, fixture=None):
    """在 node 里按页面真实加载顺序跑前端函数（没装 node 就跳过）。"""
    if NODE is None:
        pytest.skip("没装 node：前端函数是 JS，跑不了")
    loader = tmp_path / "loader.js"
    loader.write_text(_LOADER, encoding="utf-8")
    bodyf = tmp_path / "body.js"
    bodyf.write_text(body, encoding="utf-8")
    fixturef = tmp_path / "fixture.json"
    fixturef.write_text(json.dumps(fixture or {}, ensure_ascii=False), encoding="utf-8")
    env = {**os.environ, "FE_DIST": str(DIST), "FE_BODY": str(bodyf), "FE_LOAD": load,
           "FE_FIXTURE": str(fixturef)}
    out = subprocess.run([NODE, str(loader)], capture_output=True, text=True,
                         encoding="utf-8", timeout=60, env=env)
    assert out.returncode == 0, out.stderr
    return json.loads(out.stdout)


@pytest.fixture()
def client():
    init_db()
    with TestClient(app) as c:
        reset_data()
        yield c


@pytest.fixture()
def clock(monkeypatch):
    now = {"t": datetime(2026, 12, 28, 9, 0)}
    monkeypatch.setattr(config, "now", lambda: now["t"])
    monkeypatch.setattr(config, "today", lambda: now["t"].date())
    return now


def day(offset=0):
    """offset 为正是过去第几天。"""
    return (config.today() - timedelta(days=offset)).isoformat()


def add(platform="trae", alias="甲", status="active"):
    return db.insert("accounts", {
        "platform": platform, "alias": alias, "status": status, "created_at": db.now(),
        "credential_ref": security.encrypt(json.dumps({"token": f"t-{alias}"})),
    })


def record(account_id, result, *, date=None, gained=0, before=0, after=0, detail=None,
           attempts=1, code="", channel="http", started=None, finished=None):
    date = date or day(0)
    return db.insert("checkin_records", {
        "account_id": account_id, "checkin_date": date, "result": result,
        "gained_points": gained, "points_before": before, "points_after": after,
        "streak_days": 0, "detail_json": json.dumps(detail or {}, ensure_ascii=False),
        "started_at": started or f"{date}T08:00:00", "finished_at": finished or f"{date}T08:01:00",
        "attempts": attempts, "code": code, "channel": channel,
    })


def known_detail(message, basis="reported"):
    return {"points_after_known": True, "points_after_basis": basis, "message": message}


# ---- ① 历史聚合（含未执行日）

def test_history_aggregates_every_day_including_not_run(client, clock):
    a = add("trae", "历史号")
    record(a, "ok", date=day(0), gained=10, before=100, after=110, detail=known_detail("签到成功 +10"))
    record(a, "failed", date=day(1), code="timeout", detail={"message": "请求超时"}, attempts=2)
    record(a, "already", date=day(3), before=500, after=500, detail=known_detail("今日已领取"))

    out = client.get(f"/api/checkins/history?account_id={a}&days=7").json()
    assert out["days"] == 7 and out["collapsed_days"] == 7
    assert [i["date"] for i in out["items"]] == [day(n) for n in range(7)]
    states = {i["date"]: i["state"] for i in out["items"]}
    assert states[day(0)] == "success" and states[day(1)] == "failed"
    assert states[day(3)] == "already"
    # 没跑签到的日子也占一行，但绝不补一条 0 分记录
    assert states[day(2)] == "not_run"
    assert out["items"][2]["has_record"] is False and out["items"][2]["gained_points"] is None
    summary = out["summary"]
    assert (summary["success"], summary["already"], summary["failed"], summary["not_run"]) == (1, 1, 1, 4)
    assert summary["participated"] == 3
    # 平台原文摘要与重试标记
    assert out["items"][1]["message"] == "请求超时"
    assert out["items"][1]["retried"] is True and out["items"][1]["attempts"] == 2
    assert out["items"][0]["retried"] is False


def test_history_rejects_missing_account_and_clamps_days(client, clock):
    a = add("trae", "窗口号")
    out = client.get(f"/api/checkins/history?account_id={a}&days=500").json()
    assert out["days"] == checkin_history.MAX_DAYS and len(out["items"]) == checkin_history.MAX_DAYS
    small = client.get(f"/api/checkins/history?account_id={a}&days=0").json()
    assert small["days"] == 1 and len(small["items"]) == 1
    assert client.get("/api/checkins/history").status_code == 422
    assert client.get("/api/checkins/history?account_id=99999").status_code == 404


# ---- ② 失败分类映射

def test_failure_kind_maps_the_four_classes(clock):
    # 临时失败：限流 / 网络类 / 未知失败（补跑阶梯会再试）
    assert checkin_history.failure_kind("cooldown", "not_delivered") == "temporary"
    assert checkin_history.failure_kind("failed", "") == "temporary"
    assert checkin_history.failure_kind("failed", "write_result_unknown") == "terminal"
    # 需重新登录：会话失效、凭据没了、客户端里登录的不是这个账号、平台原文说 revoked / expired
    assert checkin_history.failure_kind("no_session", "") == "relogin"
    assert checkin_history.failure_kind("failed", "no_credential") == "relogin"
    assert checkin_history.failure_kind("failed", "", {"auth_failure": "revoked"}) == "relogin"
    assert checkin_history.failure_kind("failed", "", {"auth_failure": "expired"}) == "relogin"
    # 终态失败：设备号被占 / 账号受限 / 渠道被拦 / 配置类不重试码
    assert checkin_history.failure_kind("device_rejected", "") == "terminal"
    assert checkin_history.failure_kind("restricted", "") == "terminal"
    assert checkin_history.failure_kind("failed", "710010702") == "terminal"
    # 说不清的按未知，不猜成可重试也不猜成终态
    assert checkin_history.failure_kind("dry_run", "") == "unknown"
    # 不是失败：成功 / 已领取 / 无活动 / 未执行
    for result in ("ok", "already", "inactive", "unsupported", "no_entry", ""):
        assert checkin_history.failure_kind(result) is None


def test_history_exposes_failure_class_for_each_row(client, clock):
    a = add("workbuddy", "分类号")
    record(a, "no_session", date=day(0), detail={"message": "登录态已失效"})
    record(a, "device_rejected", date=day(1), detail={"message": "设备号已被占用"})
    record(a, "cooldown", date=day(2), code="not_delivered", detail={"message": "稍后再试"})
    record(a, "dry_run", date=day(3), detail={"message": "演练模式"})
    out = client.get(f"/api/checkins/history?account_id={a}&days=4").json()
    kinds = [i["failure"]["kind"] for i in out["items"]]
    assert kinds == ["relogin", "terminal", "temporary", "unknown"]
    assert out["items"][2]["failure"]["retryable"] is True
    assert out["items"][0]["failure"]["retryable"] is False
    assert out["summary"]["failed_kinds"] == {"temporary": 1, "terminal": 1, "relogin": 1, "unknown": 1}


# ---- ③ 未知积分不显示 0（反向验证的守卫）

def test_unknown_points_never_become_zero(client, clock, tmp_path):
    a = add("qoder", "未知号")
    record(a, "ok", date=day(0), gained=0, before=100, after=0,
           detail={"points_after_known": False, "points_after_basis": "unknown",
                   "message": "平台未在签到响应里返回余额"})
    record(a, "already", date=day(1), before=0, after=0, detail=known_detail("今日已领取"))

    out = client.get(f"/api/checkins/history?account_id={a}&days=2").json()
    today_item, yday = out["items"][0], out["items"][1]
    assert today_item["gained_points"] is None and today_item["gained_known"] is False
    assert today_item["points_after"] is None and today_item["points_known"] is False
    assert yday["gained_points"] == 0 and yday["gained_known"] is True     # 真的 0 分如实给 0
    assert out["summary"]["gained_unknown_days"] == 1
    assert out["summary"]["gained_points"] == 0

    # 界面同样不能把未知写成 0：账号详情的签到历史行要写「未知」
    rendered = run_node(tmp_path, "ui.js,labels.js,pages/accounts.js", """(() => ({
      unknownRow: checkinHistoryRow(fixture.unknown),
      zeroRow: checkinHistoryRow(fixture.zero),
      textUnknown: checkinPointsText(null, false, 'success'),
      textZero: checkinPointsText(0, true, 'already'),
    }))()""", {"unknown": today_item, "zero": yday})
    assert "未知" in rendered["unknownRow"] and ">0<" not in rendered["unknownRow"]
    assert "±0" in rendered["zeroRow"]
    assert rendered["textUnknown"] == "未知" and rendered["textZero"] == "±0"


# ---- ④ 默认折叠 7 天、展开后更多

def test_panel_collapses_to_seven_days_then_expands(client, clock, tmp_path):
    a = add("trae", "折叠号")
    for off in range(10):
        record(a, "ok" if off % 2 == 0 else "failed", date=day(off), gained=5, before=0, after=5,
               detail=known_detail("第 %d 天" % off))
    hist = client.get(f"/api/checkins/history?account_id={a}&days=30").json()
    out = run_node(tmp_path, "ui.js,labels.js,pages/accounts.js",
                   "(() => ({ html: checkinHistorySection(fixture.hist) }))()", {"hist": hist})
    html = out["html"]
    # 30 天全在 HTML 里：首表 7 行 + 折叠里 23 行
    assert html.count('data-role="ck-hist-row"') == 30
    head, _, rest = html.partition('<details class="ck-hist-more"')
    assert head.count('data-role="ck-hist-row"') == 7
    assert "展开其余 23 天" in rest
    assert "近 30 天" in head
    # 最近 7 天在首表、更早的在折叠里
    assert day(0) in head and day(6) in head
    assert day(7) in rest and day(9) in rest
    # 7 天以内不出现「展开」
    short = dict(hist, days=5, items=hist["items"][:5], collapsed_days=5)
    out2 = run_node(tmp_path, "ui.js,labels.js,pages/accounts.js",
                    "(() => ({ html: checkinHistorySection(fixture.hist) }))()", {"hist": short})
    assert "ck-hist-more" not in out2["html"]


# ---- ⑤ 账号页与签到页对同一记录结论一致

def test_account_page_and_checkin_page_agree(client, clock, tmp_path):
    a = add("workbuddy", "一致号")
    record(a, "already", date=day(0), before=500, after=500, detail=known_detail("今日已签到"))
    record(a, "cooldown", date=day(1), code="not_delivered",
           detail={"message": "活动列表里还没有可领取的 Credits", "retry_after": 600})

    board_today = {x["account_id"]: x for x in client.get("/api/checkins/daily").json()["items"]}
    board_yday = {x["account_id"]: x for x in
                  client.get(f"/api/checkins/daily?date={day(1)}").json()["items"]}
    hist = client.get(f"/api/checkins/history?account_id={a}&days=2").json()["items"]
    assert board_today[a]["state"] == hist[0]["state"] == "already"
    assert board_yday[a]["state"] == hist[1]["state"] == "failed"
    assert hist[0]["result"] == board_today[a]["result"]
    assert hist[1]["failure"]["kind"] == "temporary"

    # 前端两页对同一条记录：同一个词、同一个得分写法
    out = run_node(tmp_path, "ui.js,labels.js,pages/checkins.js,pages/accounts.js", """(() => ({
      ckTag: ckStateTag(fixture.already),
      acctRow: checkinHistoryRow(fixture.already),
      ckSigned: ckSigned(fixture.already.gained_points),
      acctZero: checkinPointsText(0, true, 'already'),
      ckFailed: ckStateTag(fixture.failed),
      acctFailed: checkinHistoryRow(fixture.failed),
    }))()""", {"already": hist[0], "failed": hist[1]})
    assert "已领取" in out["ckTag"] and "已领取" in out["acctRow"]
    # 徽标本身必须是「已领取」：老文案「已签到」只允许出现在平台原文里，不能再当结果标签
    assert '<span class="tag accent">已领取</span>' in out["acctRow"]
    assert '<span class="tag gray">已签到</span>' not in out["acctRow"]
    assert out["ckSigned"] == out["acctZero"] == "±0"
    assert "未成功" in out["ckFailed"] and "未成功" in out["acctFailed"]
    assert "临时失败（可重试）" in out["acctFailed"]
    assert "活动列表里还没有可领取的 Credits" in out["acctFailed"]


# ---- ⑥ 未知 i18n code 走兜底

def test_unknown_failure_kind_and_i18n_fall_back(tmp_path):
    out = run_node(tmp_path, "i18n-en.js,i18n.js,ui.js,labels.js", """(() => ({
      unknown: AIC_LABELS.checkinFailureText('no_such_kind'),
      empty: AIC_LABELS.checkinFailureText(''),
      temporary: AIC_LABELS.checkinFailureText('temporary'),
      relogin: AIC_LABELS.checkinFailureText('relogin'),
      enUnknown: window.AIC_I18N_CORE.t(AIC_LABELS.checkinFailureText('no_such_kind')),
      enTemporary: window.AIC_I18N_CORE.t(AIC_LABELS.checkinFailureText('temporary')),
      enRelogin: window.AIC_I18N_CORE.t(AIC_LABELS.checkinFailureText('relogin')),
      enHistory: window.AIC_I18N_CORE.t('签到历史'),
      state: checkinStateTag('no_such_state'),
    }))()""")
    assert out["unknown"] == "未知原因"                  # 不把 code 丢给用户
    assert out["empty"] == ""                            # 不是失败就没有分类
    assert out["temporary"] == "临时失败（可重试）"
    assert out["relogin"] == "需重新登录"
    assert out["enUnknown"] == "Unknown reason"
    assert out["enTemporary"] == "Temporary failure (retryable)"
    assert out["enRelogin"] == "Re-login required"
    assert out["enHistory"] == "Check-in history"
    assert "未知状态" in out["state"]                    # 未知五态同样兜底
