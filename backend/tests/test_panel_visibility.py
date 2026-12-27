"""面板可见性：把后端已有的能力落到面板上（严格先红后绿）。

- 接口：GET /api/switcher/zcode/provider-alignment 只读巡检（复用每日前瞻里那次 provider 对齐检查），
  返回一致 / 错位 / 无法判定三态与命令行工具同口径的退出码；不写文件、不发通知、不 apply。
- 接口字段契约：/api/accounts/credential-expiry 的每一项带着凭据来源、是否只读、消费方数量、
  最后成功鉴权与活性状态（面板按这些字段画账号页的凭据单元格）。
- 前端：用 node + vm 真跑 frontend/dist/js 下的页面函数（和 test_frontend_switcher_zcode.py 同一套夹具）。
  账号页每个账号能看到来源 / 只读与消费方 / 最后成功鉴权 / 活性四态；ZCode 卡片显示 provider 对齐状态、
  错位时的下一步和「重新检查」；「切换」按钮先走预检弹窗，预检没通过就挡住。
- i18n：新增文案中英都有；页面代码不硬编码中文，文案一律取自 i18n.js 的词条表。

数据目录 AICTRL_DATA_DIR=.testdata-panel；ZCode 数据目录一律是临时目录（conftest 把默认目录指到不存在的
临时路径），不读真实 ~/.zcode。
"""
import base64
import importlib.util
import json
import os
import re
import shutil
import subprocess
from datetime import datetime, timedelta
from pathlib import Path

os.environ["AICTRL_DATA_DIR"] = os.path.join(os.path.dirname(__file__), ".testdata-panel")
os.environ["AICTRL_SEED"] = "0"

import httpx  # noqa: E402
import pytest  # noqa: E402
from starlette.testclient import TestClient  # noqa: E402

from app import config, db, security  # noqa: E402
from app.db import init_db, reset_data  # noqa: E402
from app.main import app  # noqa: E402
from app.services import credential_watch, host, zcode_provider_check  # noqa: E402

ROOT = Path(__file__).resolve().parents[2]
DIST = ROOT / "frontend" / "dist"
TOOL = ROOT / "tools" / "check_zcode_provider_alignment.py"
NODE = shutil.which("node")

needs_node = pytest.mark.skipif(NODE is None, reason="没装 node：页面函数是 JS，跑不了")

ALIGN_URL = "/api/switcher/zcode/provider-alignment"
UID_A = "11111111-2222-4333-8444-555555555555"
UID_B = "66666666-7777-4888-8999-aaaaaaaaaaaa"
NAME = "ZCode 智谱（GLM / Z.ai 桌面端）"
SWITCH_FILES = ["credentials.json", "config.json", "provider_config.json", "telemetry-state.json"]
MERGE_KEYS = ["providerFamilyDomain", "providerFamilyDomainUpdatedAt", "modelProviderFamilyModes",
              "modelProviderFamilySelectedKeys"]
TOTAL = 100_000_000

_LOADER = r'''const fs = require('fs');
const path = require('path');
const vm = require('vm');
const dist = process.env.FE_DIST;
const fixture = JSON.parse(fs.readFileSync(process.env.FE_FIXTURE, 'utf8'));
function makeNode(id) {
  return { id, innerHTML: '', textContent: '', className: '', disabled: false, dataset: {}, offsetWidth: 0,
    classList: { add() {}, remove() {}, toggle() {} },
    querySelector: () => null, querySelectorAll: () => [], addEventListener() {}, appendChild() {}, remove() {},
    click() {}, focus() {}, select() {}, setAttribute() {}, getAttribute: () => null, firstElementChild: null };
}
const nodes = {};
const nodeFor = id => nodes[id] || (nodes[id] = makeNode(id));
const ctx = {
  console, URL, URLSearchParams, Date, JSON, Math, Number, String, Object, Array, Promise, Error, RegExp,
  setTimeout: () => 0, clearTimeout() {}, setInterval: () => 0, clearInterval() {},
  localStorage: { getItem: () => null, setItem() {}, removeItem() {} },
  sessionStorage: { getItem: () => null, setItem() {}, removeItem() {} },
  navigator: { language: 'zh-CN' },
  location: { reload() {}, href: 'http://127.0.0.1/', search: '', hash: '' },
  history: { replaceState() {} },
  Icon: () => '',
  document: {
    activeElement: null,
    querySelector: () => null, querySelectorAll: () => [], addEventListener() {}, removeEventListener() {},
    getElementById: id => nodeFor(id), createElement: () => makeNode('el'), body: { appendChild() {} },
  },
};
ctx.window = ctx; ctx.globalThis = ctx;
vm.createContext(ctx);
for (const rel of (process.env.FE_LOAD || 'ui.js').split(',')) {
  vm.runInContext(fs.readFileSync(path.join(dist, 'js', rel), 'utf8'), ctx, { filename: rel });
}
ctx.fixture = fixture;
const out = vm.runInContext(fs.readFileSync(process.env.FE_BODY, 'utf8'), ctx, { filename: 'body.js' });
Promise.resolve(out).then(v => process.stdout.write(JSON.stringify(v)), e => { console.error(e && e.stack || e); process.exit(1); });'''


def run_node(tmp_path, load, body, fixture=None):
    fx = tmp_path / "fixture.json"
    fx.write_text(json.dumps(fixture or {}, ensure_ascii=False), encoding="utf-8")
    loader = tmp_path / "loader.js"
    loader.write_text(_LOADER, encoding="utf-8")
    bodyf = tmp_path / "body.js"
    bodyf.write_text(body, encoding="utf-8")
    env = {**os.environ, "FE_DIST": str(DIST), "FE_FIXTURE": str(fx), "FE_BODY": str(bodyf), "FE_LOAD": load}
    out = subprocess.run([NODE, str(loader)], capture_output=True, text=True, encoding="utf-8", timeout=60, env=env)
    assert out.returncode == 0, out.stderr
    return json.loads(out.stdout)


def _function_source(rel: str, name: str) -> str:
    """页面文件里某个顶层函数的源码（去掉注释）：用来核对「页面代码不硬编码中文」。"""
    text = (DIST / "js" / rel).read_text(encoding="utf-8")
    found = re.search(r"^(?:async )?function " + re.escape(name) + r"\(.*?^\}", text, re.S | re.M)
    assert found, f"{rel} 里找不到顶层函数 {name}"
    body = re.sub(r"^\s*//.*$", "", found.group(0), flags=re.M)
    return re.sub(r"/\*.*?\*/", "", body, flags=re.S)


# ================================================================ 夹具

@pytest.fixture()
def world(tmp_path, monkeypatch):
    home = tmp_path / "home"
    home.mkdir()
    data = tmp_path / "data"
    data.mkdir()
    monkeypatch.setenv("HOME", str(home))
    monkeypatch.setenv("USERPROFILE", str(home))
    monkeypatch.setattr(config, "DATA_DIR", data)
    monkeypatch.setattr(config, "SECRET_KEY_PATH", data / ".secret.key")
    security._fernet.cache_clear()
    init_db()
    reset_data()
    yield
    reset_data()
    security._fernet.cache_clear()


@pytest.fixture()
def api(monkeypatch):
    real = host.capable
    monkeypatch.setattr(host, "capable", lambda name: True if name == "login_switch" else real(name))
    with TestClient(app) as client:
        yield client


def _fake_zcode(root: Path, *, kind: str, with_log: bool = True) -> Path:
    """假的 ZCode 数据目录：额度记在 bigmodel 的 start-plan 上，kind 写客户端当前的连接方式。"""
    v2 = root / ".zcode" / "v2"
    (v2 / "logs").mkdir(parents=True)
    now = datetime.now()
    if with_log:
        at = (now - timedelta(hours=1)).strftime("%Y-%m-%d %H:%M:%S.%f")[:-3]
        balances = [{"entitlement_id": "ent-x", "show_name": "GLM-5.4", "total_units": TOTAL, "used_units": 1,
                     "remaining_units": TOTAL - 1, "available_units": TOTAL - 1, "reserved_units": 0}]
        obj = {"balanceCount": 1, "balances": balances, "code": 0, "msg": "ok", "planCount": 1,
               "providerId": "account:bigmodel-start-plan", "success": True, "url": "https://zcode.z.ai/x"}
        (v2 / "logs" / f"{now.date().isoformat()}.log").write_text(
            f"[{at}] [info] [pid:1] [main] [host] [{at}] [pid:2] [usage-stats] billing/balance 请求完成 "
            f"{json.dumps(obj, ensure_ascii=False)}\n", encoding="utf-8")
    (v2 / "setting.json").write_text(json.dumps({
        "locale": "zh-CN", "providerFamilyDomain": "bigmodel", "providerFamilyDomainUpdatedAt": 1_797_000_000_000,
        "providerFamilyMigrated": True,
        "providerFamilyConnectionSelections": {"bigmodel": {"kind": kind}},
    }), encoding="utf-8")
    (v2 / "provider_config.json").write_text(json.dumps({"schemaVersion": 1, "config": {
        "defaultModelSelection": {"providerId": "account:bigmodel-start-plan", "modelId": "GLM-5.4"},
        "providerOrder": []}}), encoding="utf-8")
    return v2


def _tree(root: Path) -> dict:
    return {str(p.relative_to(root)): p.read_bytes() for p in root.rglob("*") if p.is_file()}


ALIGN_CASES = {
    # kind 写的连接方式 / 有没有日志 → 接口应给的 state 与命令行退出码
    ("start-plan", True): ("aligned", 0),
    ("individual-coding-plan", True): ("misaligned", 2),
    ("start-plan", False): ("no_quota", 3),
}


# ================================================================ 1 接口：只读巡检

@pytest.mark.parametrize(("kind", "with_log"), list(ALIGN_CASES))
def test_alignment_endpoint_reports_three_states_with_tool_exit_codes(api, world, tmp_path, monkeypatch, kind, with_log):
    live = _fake_zcode(tmp_path, kind=kind, with_log=with_log)
    monkeypatch.setattr(zcode_provider_check, "default_live_dir", lambda: live)
    state, exit_code = ALIGN_CASES[(kind, with_log)]
    before = _tree(live)

    r = api.get(ALIGN_URL)

    assert r.status_code == 200, r.text
    out = r.json()
    assert out["ok"] is True and out["state"] == state
    assert out["exit_code"] == exit_code                    # 与 tools/check_zcode_provider_alignment.py 同口径
    assert out["checked_at"] and out["live_dir"] == str(live)
    for key in ("family", "plan", "provider_id", "expected", "actual", "suggestion", "note"):
        assert key in out, key
    assert out["alert"] is None                              # 面板上的检查只看，不告警
    if state == "misaligned":
        assert out["family"] == "bigmodel" and out["expected"] == "start-plan"
        assert out["actual"] == "individual-coding-plan" and "bigmodel" in out["suggestion"]
    # 只读：客户端目录一个字节不变，也不往通知表里写
    assert _tree(live) == before
    assert db.all("SELECT COUNT(*) AS n FROM notifications")[0]["n"] == 0


def test_alignment_endpoint_says_not_installed_or_error_instead_of_raising(api, world, monkeypatch):
    # conftest 把默认目录指到一个不存在的临时路径：等于「没装客户端」
    out = api.get(ALIGN_URL).json()
    assert out["ok"] is True and out["state"] == "not_installed" and out["exit_code"] == 1

    def boom(_live, now=None):
        raise OSError("disk gone")

    monkeypatch.setattr(zcode_provider_check, "check", boom)
    monkeypatch.setattr(zcode_provider_check, "default_live_dir", lambda: Path("."))
    out = api.get(ALIGN_URL).json()
    assert out["ok"] is True and out["state"] == "error" and out["exit_code"] == 1


def test_alignment_exit_codes_match_the_cli_tool():
    spec = importlib.util.spec_from_file_location("zcode_align_tool", TOOL)
    tool = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(tool)
    assert dict(tool.EXIT_BY_VERDICT) == credential_watch.ALIGN_EXIT_BY_STATE
    assert tool.EXIT_TOOL == credential_watch.ALIGN_EXIT_TOOL


def test_alignment_endpoint_is_admin_only_and_get_only():
    """只读巡检和其它切号接口一样登记成管理员接口（多用户下非管理员不能看本机客户端的配置），且只收 GET。"""
    src = (ROOT / "backend" / "app" / "api" / "switcher.py").read_text(encoding="utf-8")
    assert '@endpoint("/api/switcher/zcode/provider-alignment", admin=True)' in src


# ================================================================ 2 接口字段契约：账号页凭据单元格的数据来源

def _jwt(sub: str, exp: int) -> str:
    def seg(part):
        return base64.urlsafe_b64encode(json.dumps(part).encode()).rstrip(b"=").decode()
    return f"{seg({'alg': 'none'})}.{seg({'sub': sub, 'exp': exp})}.sig"


def _add_session_account() -> int:
    now = datetime.now()
    cred = {"accessToken": _jwt("u1", int(now.timestamp()) + 10 * 86400),
            "refreshToken": _jwt("u1", int(now.timestamp()) + 30 * 86400),
            "uid": "u1", "session_owner": "aiControl"}
    return db.insert("accounts", {
        "platform": "workbuddy", "alias": "主号", "status": "active",
        "credential_ref": security.encrypt(json.dumps(cred)),
        "credential_issued_at": now.isoformat(timespec="seconds"), "created_at": db.now()})


def test_credential_expiry_items_carry_source_readonly_consumers_and_liveness(api, world):
    """账号页的凭据单元格按 /api/accounts/credential-expiry 的字段画：这些字段一个都不能少（只加不改）。"""
    aid = _add_session_account()
    item = api.get("/api/accounts/credential-expiry").json()["items"][0]
    assert item["account_id"] == aid
    assert item["session_source"] in ("local", "external", "import") and item["session_source_label"]
    assert item["read_only"] is False and item["consumer_count"] == 1 and item["read_only_reason"] == ""
    assert item["liveness_state"] in ("alive", "stale", "revoked", "transient", "unknown")
    assert "last_auth_ok_at" in item and "days_since_auth_ok" in item
    assert isinstance(item["terminal"], bool)


# ================================================================ 3 接口封装与动作分发

def test_api_wrapper_calls_the_alignment_endpoint(tmp_path):
    body = r"""
(async () => {
  const seen = [];
  globalThis.fetch = async (path, opts) => {
    seen.push({ path, method: (opts || {}).method || 'GET' });
    return { ok: true, status: 200, headers: { get: () => 'application/json' }, json: async () => ({ state: 'aligned' }) };
  };
  return { seen, out: await API.switcherZcodeAlignment() };
})()
"""
    out = run_node(tmp_path, "api.js", body)
    assert out["seen"] == [{"path": ALIGN_URL, "method": "GET"}]
    assert out["out"] == {"state": "aligned"}


def test_app_dispatches_the_recheck_action():
    src = (DIST / "js" / "app.js").read_text(encoding="utf-8")
    assert "'sw-zcode-recheck': el => swZcodeRecheck(el, el.dataset.key)," in src


# ================================================================ 4 账号页：凭据来源 / 只读与消费方 / 最后成功鉴权 / 活性四态

def _cell(tmp_path, cw):
    return run_node(tmp_path, "ui.js,labels.js,i18n.js,pages/accounts.js", "livenessCell(fixture)", cw)


def test_cell_shows_source_readonly_with_consumer_count_and_last_auth(tmp_path):
    html = _cell(tmp_path, {
        "session_source": "external", "read_only": True, "consumer_count": 3,
        "read_only_reason": "外部目录 workbuddy-u1.json 持有同一账号（另有一条会话）",
        "liveness_state": "stale", "terminal": False,
        "last_auth_ok_at": "2026-12-25T07:30:00", "days_since_auth_ok": 3})
    # a) 凭据来源
    assert 'data-role="cred-source" data-source="external"' in html and "外部会话（只读）" in html
    # b) 只读时写明「该账号有 N 个消费方，本处只读」，原因放进 title
    assert 'data-role="cred-access" data-read-only="1"' in html
    assert "该账号有 3 个消费方，本处只读" in html and html.count("该账号有") == 1
    assert 'title="外部目录 workbuddy-u1.json 持有同一账号（另有一条会话）"' in html
    assert "本处可续期" not in html
    # c) 最后成功鉴权 + 相对时间。2026-12-28 起相对时间由 ui.js 的 fmtRel 按本机时钟算，
    # 所以这里断言「形状」（刚刚 / N 小时前 / 今天 HH:mm / 昨天 HH:mm / N 天前），不咬死天数——
    # 咬死天数的话用例会随日期漂移变红
    assert "最后成功鉴权" in html and "2026-12-25" in html
    assert re.search(r'<span class="muted" title="2026-12-25[^"]*">'
                     r'(刚刚|\d+ 分钟前|\d+ 小时前|今天 \d{2}:\d{2}|昨天 \d{2}:\d{2}|\d+ 天前)</span>', html), html
    # d) 活性四态文案：状态码不直接丢给用户
    assert 'data-role="cred-liveness" data-state="stale"' in html and "疑似已被吊销" in html
    assert ">stale<" not in html


def test_cell_for_writable_local_account_shows_consumers_without_readonly(tmp_path):
    html = _cell(tmp_path, {
        "session_source": "local", "read_only": False, "consumer_count": 1,
        "liveness_state": "alive", "terminal": False,
        "last_auth_ok_at": "2026-12-27T07:30:00", "days_since_auth_ok": 0.4})
    assert 'data-source="local"' in html and "本项目登录" in html
    assert 'data-read-only="0"' in html and "本处可续期" in html
    assert "消费方" in html and "<b>1</b>" in html
    assert "本处只读" not in html and "该账号有" not in html
    # 2026-12-28：这里原先断言的就是「0 天前」——那正是要修的 bug（天数是 0.4 天，四舍五入成 0）
    assert "活性正常" in html and "从未成功过" not in html
    assert "0 天前" not in html, "刚鉴权过不能显示「0 天前」"
    assert '<span class="muted" title="2026-12-27 07:30">' in html, html   # 相对时间 + 确切时刻


@pytest.mark.parametrize(("state", "terminal", "label"), [
    ("alive", False, "活性正常"),
    ("stale", False, "疑似已被吊销"),
    ("revoked", True, "已被吊销（终态）"),
    ("transient", False, "临时失败（可重试）"),
])
def test_cell_renders_the_four_liveness_states(tmp_path, state, terminal, label):
    html = _cell(tmp_path, {"session_source": "local", "read_only": False, "consumer_count": 1,
                            "liveness_state": state, "terminal": terminal})
    assert label in html and f'data-state="{state}"' in html
    assert "从未成功过" in html                        # 从来没有成功鉴权过：如实写
    if terminal:
        assert 'class="tag failed"' in html


def test_cell_unknown_codes_fall_back_instead_of_showing_raw(tmp_path):
    html = _cell(tmp_path, {"session_source": "martian", "read_only": False, "consumer_count": 2,
                            "liveness_state": "weird-state", "terminal": False})
    assert "其他来源" in html
    assert html.count("martian") == 1 and 'data-source="martian"' in html     # 原始 code 只出现在 data 属性里
    assert "未知状态" in html
    assert html.count("weird-state") == 1 and 'data-state="weird-state"' in html   # 原始 code 只出现在 data 属性里
    assert "<b>2</b>" in html


def test_accounts_page_merges_patrol_items_into_every_row(tmp_path):
    body = r"""
(async () => {
  globalThis.canUseHost = () => true;
  const acct = (id, alias) => ({ id, alias, platform: 'demo', platform_name: '演示平台', status: 'active',
    today_state: 'todo', today_state_text: '今日未签', success_list: [], fail_list: [],
    total_days: 3, streak_days: 1, streak_source: '', points_before: 1, points_after: 2,
    today_gained: 0, tier: 'none', real: false, tags: [], group_name: '', username: '' });
  const item = (account_id, session_source, read_only, consumer_count, liveness_state) => ({
    account_id, session_source, read_only, consumer_count, liveness_state, terminal: false,
    read_only_reason: read_only ? '别处也在续期' : '', last_auth_ok_at: '2026-12-27T07:30:00', days_since_auth_ok: 1 });
  globalThis.API = {
    accounts: async () => [acct(1, '甲'), acct(2, '乙')],
    accountGroups: async () => ({ groups: [], tags: [] }),
    trashList: async () => [],
    capabilities: async () => null,
    credentialExpiry: async () => ({ items: [
      item(1, 'import', true, 2, 'transient'), item(2, 'local', false, 1, 'revoked')] }),
  };
  const out = await pageAccounts();
  return { html: typeof out === 'string' ? out : out.html };
})()
"""
    html = run_node(tmp_path, "ui.js,labels.js,i18n.js,pages/accounts.js", body)["html"]
    assert 'data-role="cred-source" data-source="import"' in html and "导入快照（只读）" in html
    assert "该账号有 2 个消费方，本处只读" in html and "临时失败（可重试）" in html
    assert 'data-role="cred-source" data-source="local"' in html and "已被吊销（终态）" in html
    assert html.count('data-role="cred-liveness"') == 2 and html.count('data-role="cred-access"') == 2


def test_cell_has_no_hardcoded_chinese_in_page_code():
    for rel, name in (("pages/accounts.js", "livenessCell"), ("ui.js", "aicText")):
        src = _function_source(rel, name)
        assert not re.search(r"[\u4e00-\u9fff]", src), f"{rel}::{name} 里硬编码了中文"


# ================================================================ 5 切号页：ZCode 卡片的 provider 对齐 + 重新检查

ZCODE = {"key": "zcode", "name": NAME, "edition": "cn", "layout": "multifile", "platforms": ["zcode"],
         "installed": True, "exe": "C:/fake/ZCode.exe", "version": "", "running": False,
         "live_dir": "C:/fake/home/.zcode/v2", "note": "切号只碰四个文件", "reference": "",
         "requires_stopped": True, "switch_files": SWITCH_FILES, "merge_files": ["setting.json"],
         "never_touch": ["cli/db/db.sqlite", "v2/tasks-index.sqlite"], "auto_accounts": False,
         "current": {"uid": UID_A, "logged_in": True, "message": "已读取 credentials.json"},
         "marker": UID_A, "slots": [], "profiles": [], "accounts": []}

WARM = {key: value for key, value in ZCODE.items() if key != "provider_alignment"}
WARM.update({"key": "trae_cn", "name": "Trae 国内版 IDE", "layout": "icube", "platforms": ["trae"],
             "exe": "C:/fake/Trae.exe", "live_dir": "C:/fake/trae", "requires_stopped": False,
             "auto_accounts": True, "switch_files": ["User/globalStorage/storage.json"], "merge_files": [],
             "never_touch": []})

MISALIGNED_NOTE = ("套餐错位：服务端额度在 account:bigmodel-start-plan，本地设置没有指向它；"
                   "providerFamilyConnectionSelections.bigmodel.kind 是 individual-coding-plan，带额度的是 start-plan")
ALIGN_MISALIGNED = {
    "ok": True, "state": "misaligned", "family": "bigmodel", "plan": "start-plan",
    "provider_id": "account:bigmodel-start-plan", "expected": "start-plan", "actual": "individual-coding-plan",
    "domain": "bigmodel", "default_provider_id": "account:bigmodel-start-plan",
    "remaining_units": TOTAL - 1, "total_units": TOTAL, "used_units": 1,
    "at": "2026-12-28T06:30:00", "source": "logs/2026-12-28.log:1", "quota_reason": "",
    "problems": ["套餐错位：服务端额度在 account:bigmodel-start-plan，本地设置没有指向它",
                 "providerFamilyConnectionSelections.bigmodel.kind 是 individual-coding-plan，带额度的是 start-plan"],
    "suggestion": "在 ZCode 客户端里把 bigmodel 家族的连接方式改成 start-plan（aiControl 只告警，不改文件）",
    "note": MISALIGNED_NOTE, "live_dir": "C:/fake/home/.zcode/v2", "alert": None,
    "checked_at": "2026-12-28T01:35:58", "exit_code": 2,
}
ALIGN_ALIGNED = {**ALIGN_MISALIGNED, "state": "aligned", "actual": "start-plan", "exit_code": 0, "problems": [],
                 "suggestion": "", "note": "一致：account:bigmodel-start-plan 有额度，连接方式与默认模型都指向它"}
ALIGN_NO_QUOTA = {**ALIGN_MISALIGNED, "state": "no_quota", "family": "", "plan": "", "provider_id": "",
                  "expected": "", "actual": "", "exit_code": 3, "problems": [], "suggestion": "",
                  "note": "无法判定是否对齐：日志里没有 billing/balance 记录（客户端还没拉过余额）"}

_PAGE_LOAD = "ui.js,labels.js,i18n.js,pages/switcher.js"


def _card(tmp_path, client):
    return run_node(tmp_path, _PAGE_LOAD, "swClientCard(fixture)", client)


def test_zcode_card_shows_misalignment_with_next_step_and_recheck(tmp_path):
    html = _card(tmp_path, {**ZCODE, "provider_alignment": ALIGN_MISALIGNED})
    assert 'data-role="zcode-align" data-state="misaligned"' in html
    assert ">错位</span>" in html and "Provider 对齐" in html
    # 认到哪个家族 / 套餐，期望与实际的 kind
    assert "认到：bigmodel 家族的 start-plan（account:bigmodel-start-plan）" in html
    assert "期望 kind：start-plan；实际：individual-coding-plan" in html
    # 可执行的下一步
    # 2026-12-28 界面六处修复：不再无条件「把连接方式改成 start-plan」——
    # 先让人去客户端确认这个套餐是否仍可用（Start Plan 已被官方停用）
    assert "下一步：先在客户端「设置 → 模型设置」确认 bigmodel 家族的 start-plan 仍可用" in html
    assert f'data-i18n-skip>{MISALIGNED_NOTE}</p>' in html                 # 后端给的原始结论照登
    # 只读声明 + 命令行复核（退出码口径）+ 重新检查
    assert "只读检查" in html and "不改任何文件" in html
    assert "python tools/check_zcode_provider_alignment.py --json" in html
    assert "退出码 0 = 一致，2 = 错位，3 = 无法判定" in html
    assert 'data-act="sw-zcode-recheck" data-key="zcode"' in html and "重新检查" in html
    # 没有任何「应用 / 修复」入口：对齐块（到卡片底部的「回滚」按钮为止）里唯一的动作是重新检查
    block = html[html.index('data-role="zcode-align"'):html.index('data-act="sw-rollback"')]
    assert re.findall(r'data-act="([^"]+)"', block) == ["sw-zcode-recheck"]
    assert "--apply" not in html
    assert "2026-12-28" in html                                          # 检查时间


def test_zcode_card_shows_aligned_without_next_step(tmp_path):
    html = _card(tmp_path, {**ZCODE, "provider_alignment": ALIGN_ALIGNED})
    assert 'data-state="aligned"' in html and ">一致</span>" in html
    assert "下一步" not in html and ">错位</span>" not in html and "期望 kind" not in html
    assert ALIGN_ALIGNED["note"] in html
    assert 'data-act="sw-zcode-recheck"' in html


def test_zcode_card_says_cannot_determine_instead_of_aligned(tmp_path):
    html = _card(tmp_path, {**ZCODE, "provider_alignment": ALIGN_NO_QUOTA})
    assert 'data-state="no_quota"' in html and ">无法判定</span>" in html
    assert ALIGN_NO_QUOTA["note"] in html and "下一步" not in html
    assert ">一致</span>" not in html and ">错位</span>" not in html


@pytest.mark.parametrize(("state", "label"), [
    ("not_installed", "未装客户端"), ("error", "检查出错"), ("skipped", "未检查"), ("weird", "未知状态")])
def test_zcode_card_other_states_and_unknown_code_fall_back(tmp_path, state, label):
    html = _card(tmp_path, {**ZCODE, "provider_alignment": {**ALIGN_MISALIGNED, "state": state, "note": ""}})
    assert f'data-state="{state}"' in html and label in html
    assert "下一步" not in html


def test_card_without_alignment_data_renders_exactly_as_before(tmp_path):
    plain = _card(tmp_path, ZCODE)
    empty = _card(tmp_path, {**ZCODE, "provider_alignment": None})
    assert plain == empty and "Provider 对齐" not in plain


def test_switcher_page_fetches_alignment_once_and_puts_it_on_the_zcode_card_only(tmp_path):
    body = r"""
(async () => {
  const calls = [];
  globalThis.API = {
    switcherClients: async () => ({ supported: true, clients: fixture.clients }),
    switcherZcodeAlignment: async () => { calls.push('alignment'); return fixture.align; },
  };
  const html = await pageSwitcher();
  return { calls, html };
})()
"""
    out = run_node(tmp_path, _PAGE_LOAD, body, {"clients": [ZCODE, WARM], "align": ALIGN_MISALIGNED})
    assert out["calls"] == ["alignment"]
    html = out["html"]
    assert html.count('data-role="zcode-align"') == 1 and "下一步：先在客户端「设置 → 模型设置」确认" in html
    # 对齐块只出现在 ZCode 卡片里：从 ZCode 卡片标题到下一张卡片标题之间有它，页面其余部分没有
    zcode_at = html.index(f'<span class="card-title">{NAME}</span>')
    rest = html[zcode_at:]
    upto = rest.find('<span class="card-title">', 1)
    zcode_card = rest if upto < 0 else rest[:upto]
    assert "Provider 对齐" in zcode_card
    assert "Provider 对齐" not in html.replace(zcode_card, "")
    assert '<span class="card-title">Trae 国内版 IDE</span>' in html


def test_switcher_page_still_renders_when_alignment_request_fails(tmp_path):
    body = r"""
(async () => {
  globalThis.API = {
    switcherClients: async () => ({ supported: true, clients: [fixture.client] }),
    switcherZcodeAlignment: async () => { throw new Error('巡检接口 503'); },
  };
  const html = await pageSwitcher();
  return { html };
})()
"""
    html = run_node(tmp_path, _PAGE_LOAD, body, {"client": ZCODE})["html"]
    assert NAME in html and 'data-role="zcode-align" data-state="error"' in html and "检查出错" in html
    assert "巡检接口 503" in html
    # 旧版本后端没有这个接口时页面照常
    html_old = run_node(tmp_path, _PAGE_LOAD, r"""
(async () => {
  globalThis.API = { switcherClients: async () => ({ supported: true, clients: [fixture.client] }) };
  return { html: await pageSwitcher() };
})()""", {"client": ZCODE})["html"]
    assert NAME in html_old and "Provider 对齐" not in html_old


def test_recheck_button_only_reads_and_rerenders(tmp_path):
    body = r"""
(async () => {
  const calls = [];
  const record = name => async (...args) => { calls.push([name, ...args]); return fixture.align; };
  globalThis.API = { switcherZcodeAlignment: record('alignment'), switcherPreflight: record('preflight'),
                     switcherSwitch: record('switch'), switcherSnapshot: record('snapshot') };
  const rendered = [];
  globalThis.render = async page => { rendered.push(page); };
  globalThis.current = 'switcher';
  globalThis.toast = (msg, type) => calls.push(['toast', msg, type]);
  const btn = { innerHTML: '重新检查', disabled: false };
  await swZcodeRecheck(btn, 'zcode');
  return { calls, rendered, btn };
})()
"""
    out = run_node(tmp_path, _PAGE_LOAD, body, {"align": ALIGN_ALIGNED})
    # 2026-12-28 界面六处修复：成功要给一条带秒级时刻的 toast（原来什么都不提示，同一分钟内连点看不出变化）
    assert out["calls"] == [["alignment"], ["toast", "已重新检查：2026-12-28 01:35:58", None]]
    assert not [c for c in out["calls"] if c[0] in ("preflight", "switch", "snapshot")], "只调只读巡检接口"
    assert out["rendered"] == ["switcher"]
    assert out["btn"]["disabled"] is False and out["btn"]["innerHTML"] == "重新检查"


def test_recheck_button_reports_a_failed_request_without_rendering(tmp_path):
    body = r"""
(async () => {
  const toasts = [];
  globalThis.API = { switcherZcodeAlignment: async () => { throw new Error('巡检接口 503'); } };
  const rendered = [];
  globalThis.render = async page => { rendered.push(page); };
  globalThis.current = 'switcher';
  globalThis.toast = (msg, type) => toasts.push([msg, type]);
  await swZcodeRecheck({ innerHTML: '重新检查', disabled: false }, 'zcode');
  return { toasts, rendered };
})()
"""
    out = run_node(tmp_path, _PAGE_LOAD, body)
    # 失败要写明是「重新检查」失败，光甩后端原文看不出是哪个动作
    assert out["toasts"] == [["重新检查失败：巡检接口 503", "err"]] and out["rendered"] == []


def test_switch_page_code_has_no_hardcoded_chinese():
    for name in ("swAlignBlock", "swZcodeRecheck", "swSwitch"):
        src = _function_source("pages/switcher.js", name)
        assert not re.search(r"[\u4e00-\u9fff]", src), f"pages/switcher.js::{name} 里硬编码了中文"


# ================================================================ 6 切换先走预检弹窗

PLAN_READY = {
    "ok": True, "ready": True, "code": "", "message": f"可以切换到账号 {UID_B}：改写 5 个文件，会话库不动",
    "client": {"key": "zcode", "name": NAME, "installed": True, "running": False, "requires_stopped": True,
               "live_dir": "C:/fake/home/.zcode/v2"},
    "target": {"uid": UID_B, "name": UID_B, "snapshot": {"exists": True, "generations": ["current", ".bak"], "files": 4,
                                                           "saved_at": "2026-12-27T12:00:00", "probed_uid": UID_B},
               "in_client": False, "restore": "snapshot", "bound_account": None},
    "current": {"uid": UID_A, "logged_in": True, "message": "已读取 credentials.json", "marker": UID_A,
                "matches_marker": True},
    "files": [{"path": name, "mode": "replace", "in_snapshot": True, "in_live": True} for name in SWITCH_FILES]
             + [{"path": "setting.json", "mode": "merge", "in_snapshot": False, "in_live": True, "keys": MERGE_KEYS}],
    "untouched": [{"path": "cli/db/db.sqlite", "abs": "C:/fake/home/.zcode/cli/db/db.sqlite", "exists": True,
                   "size": 20480, "mtime_ns": 1798700000000000000}],
    "steps": [{"stage": "precheck", "status": "ok", "message": "账号 已有快照，可以直接切换"}],
    "warnings": [],
}
PLAN_BLOCKED = {**PLAN_READY, "ready": False, "code": "client_running",
                "message": "客户端正在运行，请先退出客户端后再切换"}

_SWITCH_BODY = r"""
async (fixture) => {
  const calls = { preflight: [], switch: [], modals: [], confirm: [] };
  globalThis.API = {
    switcherPreflight: async (client, uid) => {
      if (typeof fixture.plan === 'string') throw new Error(fixture.plan);   // 预检请求本身失败
      calls.preflight.push([client, uid]); return fixture.plan;
    },
    switcherSwitch: async body => { calls.switch.push(body); return { ok: true, steps: [], message: '切了' }; },
  };
  globalThis.confirm = message => { calls.confirm.push(message); return true; };
  globalThis.openModal = (title, body, wide) => { calls.modals.push({ title, body, wide }); };
  globalThis.render = async () => {};
  globalThis.current = 'switcher';
  const btn = { innerHTML: '切换到此账号', disabled: false };
  await swSwitch(btn, 'zcode', fixture.uid, fixture.name);
  return calls;
}
"""


def _switch(tmp_path, plan, uid=UID_B):
    return run_node(tmp_path, _PAGE_LOAD, f"(async () => await ({_SWITCH_BODY})(fixture))()",
                    {"plan": plan, "uid": uid, "name": NAME})


def test_switch_button_opens_the_precheck_modal_and_never_switches_by_itself(tmp_path):
    calls = _switch(tmp_path, PLAN_READY)
    assert calls["confirm"] == []                              # 不再用原生 confirm 直接切
    assert calls["preflight"] == [["zcode", UID_B]]
    assert calls["switch"] == []                               # 没有「确认切换」之前绝不调切换接口
    assert len(calls["modals"]) == 1
    title, body, wide = calls["modals"][0]["title"], calls["modals"][0]["body"], calls["modals"][0]["wide"]
    assert title == "切换预检（只算不切）" and wide is True
    assert "可以切换。点「确认切换」才会真的改写文件。" in body
    # 将改写的文件、目标账号与当前账号、会话库不碰
    for name in [*SWITCH_FILES, "setting.json"]:
        assert f"data-i18n-skip>{name}</span>" in body, name
    assert "目标账号" in body and UID_B in body and "当前登录" in body and UID_A in body
    assert "不会被碰的文件" in body and "cli/db/db.sqlite" in body and "会话库与任务索引不在任何改写清单里" in body
    assert f'data-act="sw-do-switch" data-key="zcode" data-uid="{UID_B}"' in body and "确认切换" in body


def test_switch_button_is_blocked_when_preflight_says_not_ready(tmp_path):
    calls = _switch(tmp_path, PLAN_BLOCKED)
    assert calls["switch"] == [] and len(calls["modals"]) == 1
    body = calls["modals"][0]["body"]
    assert "现在不能切换" in body and PLAN_BLOCKED["message"] in body
    assert 'data-act="sw-do-switch"' not in body and "确认切换" not in body


def test_switch_button_is_blocked_with_the_reason_when_the_preflight_request_fails(tmp_path):
    calls = _switch(tmp_path, "客户端正在运行，请先退出客户端后再切换")
    assert calls["switch"] == [] and calls["confirm"] == []
    assert len(calls["modals"]) == 1
    modal = calls["modals"][0]
    assert modal["title"] == "预检没有完成"
    assert "预检没有通过，已阻止切换：客户端正在运行，请先退出客户端后再切换" in modal["body"]
    assert 'data-act="sw-do-switch"' not in modal["body"] and 'data-act="close-modal"' in modal["body"]


def test_switch_button_says_it_prechecks_first():
    """按钮的悬停提示写明「先预检再切换」，文案取自词条表而不是写死在页面里。"""
    line = [l for l in (DIST / "js" / "pages" / "switcher.js").read_text(encoding="utf-8").split("\n")
            if 'data-act="sw-switch"' in l]
    assert len(line) == 1 and "aicText('switch_via_precheck')" in line[0], line


# ================================================================ 7 i18n：中英都有，未知 code 走兜底

NEW_ENTRIES = {
    # 账号页凭据单元格
    "本处可续期": "Renewable here",
    "最后成功鉴权": "Last successful authentication",
    "从未成功过": "Never succeeded",
    # ZCode 卡片：provider 对齐
    "Provider 对齐": "Provider alignment",
    "一致": "Aligned",
    "错位": "Misaligned",
    "无法判定": "Cannot determine",
    "未装客户端": "Client not installed",
    "未检查": "Not checked",
    "检查出错": "Check failed",
    "检查于": "Checked at",
    "只读检查：只看客户端的配置和日志，不改任何文件": "Read-only check: only reads the client’s configuration and logs; never changes any file",
    "命令行复核：": "Command-line cross-check: ",
    "（退出码 0 = 一致，2 = 错位，3 = 无法判定）": "(exit code 0 = aligned, 2 = misaligned, 3 = cannot determine)",
    "重新检查": "Re-check",
    # 切换先走预检
    "先预检再切换：看清会改写哪些文件，确认后才会动": "Pre-check before switching: see which files would change; nothing happens until you confirm",
    "预检没有完成": "Pre-check did not complete",
    # 活性五态（词条在 i18n.js 的 codeText 表里；英文要有，不能是中文兜底）
    "活性正常": "Liveness OK",
    "疑似已被吊销": "Suspected revocation",
    "已被吊销（终态）": "Revoked (terminal)",
    "临时失败（可重试）": "Temporary failure (retryable)",
    "活性未知": "Liveness unknown",
    "未知状态": "Unknown status",
}

RUNTIME_SAMPLES = {
    "该账号有 3 个消费方，本处只读": "This account has 3 consumers; this instance is read-only",
    "3 天前": "3 day(s) ago",
    "认到：bigmodel 家族的 start-plan（account:bigmodel-start-plan）":
        "Detected: the start-plan of the bigmodel family (account:bigmodel-start-plan)",
    "期望 kind：start-plan；实际：individual-coding-plan":
        "Expected kind: start-plan; actual: individual-coding-plan",
    "下一步：先在客户端「设置 → 模型设置」确认 bigmodel 家族的 start-plan 仍可用，再把它选为连接方式":
        "Next step: first confirm in the client’s “Settings → Model settings” that start-plan of the bigmodel family is still available, then select it as the connection type",
    "预检没有通过，已阻止切换：客户端正在运行，请先退出客户端后再切换":
        "Pre-check failed, switching is blocked: 客户端正在运行，请先退出客户端后再切换",
    # 凭据来源三种（labels.js 的词表）与兜底
    "本项目登录": "Signed in via aiControl",
    "外部会话（只读）": "External session (read-only)",
    "导入快照（只读）": "Imported snapshot (read-only)",
    "其他来源": "Other source",
}


@needs_node
def test_new_panel_strings_have_english(tmp_path):
    body = """
(() => {
  const { t, text } = window.AIC_I18N_CORE;
  const alignText = window.AIC_LABELS.providerAlignText;
  const tr = {};
  for (const k of %s) tr[k] = t(k);
  for (const k of %s) tr[k] = t(k);
  return { tr,
    table: {
      consumers: text('cred_read_only_consumers', { n: 3 }),
      next: text('align_next_step', { family: 'bigmodel', kind: 'start-plan' }),
      blocked: text('preflight_blocked', { reason: '客户端正在运行，请先退出客户端后再切换' }),
      missing: text('no-such-code', { n: 1 }),
      align: ['aligned', 'misaligned', 'no_quota', 'weird', ''].map(alignText),
      live: window.AIC_I18N_CORE.codeText('weird'),
    } };
})()
""" % (json.dumps(list(NEW_ENTRIES), ensure_ascii=False), json.dumps(list(RUNTIME_SAMPLES), ensure_ascii=False))
    out = run_node(tmp_path, "i18n-en.js,i18n.js,labels.js", body)
    expected = {**NEW_ENTRIES, **RUNTIME_SAMPLES}
    wrong = {k: v for k, v in out["tr"].items() if v != expected[k]}
    assert not wrong, wrong
    table = out["table"]
    assert table["consumers"] == "该账号有 3 个消费方，本处只读"
    assert table["next"] == "下一步：先在客户端「设置 → 模型设置」确认 bigmodel 家族的 start-plan 仍可用，再把它选为连接方式"
    assert table["blocked"] == "预检没有通过，已阻止切换：客户端正在运行，请先退出客户端后再切换"
    assert table["missing"] == ""                               # 没登记的 code 给空串，不把 code 丢给用户
    assert table["align"] == ["一致", "错位", "无法判定", "未知状态", ""]
    assert table["live"] == "未知状态"


@needs_node
def test_english_render_of_the_misaligned_block_has_no_chinese_left(tmp_path):
    """英文界面下，错位块里由前端拼的每一句都要翻掉（后端原样给的 note 不在此列）。"""
    body = """
(() => {
  const { t, text } = window.AIC_I18N_CORE;
  const lines = [
    text('align_title'), text('align_read_only_hint'), text('align_cli_hint'), text('align_cli_exit'),
    text('align_recheck'), text('align_checked_at'), window.AIC_LABELS.providerAlignText('misaligned'),
    text('align_recognized', { family: 'bigmodel', plan: 'start-plan', provider: 'account:bigmodel-start-plan' }),
    text('align_kinds', { expected: 'start-plan', actual: 'individual-coding-plan' }),
    text('align_next_step', { family: 'bigmodel', kind: 'start-plan' }),
    text('cred_writable'), text('cred_last_auth'), text('cred_never_auth'),
    text('cred_read_only_consumers', { n: 3 }), text('cred_days_ago', { n: 3 }),
    text('switch_via_precheck'), text('preflight_failed_title'),
  ].map(t);
  return { lines, hasCJK: lines.filter(l => /[\\u4e00-\\u9fff]/.test(l)) };
})()
"""
    out = run_node(tmp_path, "i18n-en.js,i18n.js,labels.js", body)
    assert out["hasCJK"] == [], out["lines"]
