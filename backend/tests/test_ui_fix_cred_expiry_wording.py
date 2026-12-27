"""界面六处问题之五：账号明细里「状态 即将到期」与「剩余 已过期 33.6 小时」同框矛盾。

根因：状态按「还能不能自动续期」判（access 过期、refresh 仍有效就是 expiring_soon），
「剩余」显示的却是已经过期的 access 令牌；两格谁也没说清指的是哪一份令牌。
这里钉住：后端补「这份到期时间是哪个令牌的」与「它是不是已经过期」两个只读字段，
界面在 access 已过期但本处可续期时改口写「访问令牌已过期，可自动续期」，剩余带上令牌名。
"""
import base64
import json
import os
import shutil
import subprocess
import sys
from datetime import datetime, timedelta
from pathlib import Path

os.environ["AICTRL_DATA_DIR"] = os.path.join(os.path.dirname(__file__), ".testdata-uifix")

import pytest  # noqa: E402

from app import config, db, security  # noqa: E402
from app.db import init_db, reset_data  # noqa: E402
from app.services import credential_probe, credential_watch  # noqa: E402

DIST = Path(__file__).resolve().parents[2] / "frontend" / "dist"
NODE = shutil.which("node")
NOW = datetime(2026, 12, 28, 4, 30)
DAY = timedelta(days=1)

LOADER = r'''const fs = require('fs'), path = require('path'), vm = require('vm');
const dist = process.env.FE_DIST, fixture = JSON.parse(fs.readFileSync(process.env.FE_FIXTURE, 'utf8'));
function makeNode(id) {
  return { id, innerHTML: '', textContent: '', className: '', disabled: false, dataset: {}, offsetWidth: 0,
    classList: { add() {}, remove() {}, toggle() {} },
    querySelector: () => null, querySelectorAll: () => [], addEventListener() {}, appendChild() {}, remove() {},
    click() {}, focus() {}, select() {}, setAttribute() {}, getAttribute: () => null, firstElementChild: null };
}
const nodes = {};
const nodeFor = id => nodes[id] || (nodes[id] = makeNode(id));
const ctx = {
  console, URL, URLSearchParams, Date, JSON, Math, Number, String, Object, Array, Promise, Error,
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


@pytest.fixture(autouse=True)
def world(tmp_path, monkeypatch):
    home = tmp_path / "home"
    home.mkdir()
    data = tmp_path / "data"
    data.mkdir()
    monkeypatch.setenv("HOME", str(home))
    monkeypatch.setenv("USERPROFILE", str(home))
    monkeypatch.setattr(config, "DATA_DIR", data)
    monkeypatch.setattr(config, "SECRET_KEY_PATH", data / ".secret.key")
    monkeypatch.setattr(config, "now", lambda: NOW)
    monkeypatch.setattr(config, "today", lambda: NOW.date())
    security._fernet.cache_clear()
    from app.adapters import local
    monkeypatch.setattr(local, "workbuddy_auth_files", lambda: [])
    monkeypatch.setattr(local, "read_workbuddy", lambda *a, **k: (_ for _ in ()).throw(AssertionError("不该读本机客户端文件")))
    init_db()
    reset_data()
    yield
    reset_data()
    security._fernet.cache_clear()


def _jwt(exp: datetime, **claims) -> str:
    def seg(part):
        return base64.urlsafe_b64encode(json.dumps(part).encode()).rstrip(b"=").decode()
    return f"{seg({'alg': 'none'})}.{seg({'exp': int(exp.timestamp()), **claims})}.sig"


def _account(*, access_exp: datetime, refresh_exp: datetime, issued: datetime):
    cred = {"accessToken": _jwt(access_exp, sub="u-1", sid="sess-a", jti="jti-a"),
            "refreshToken": _jwt(refresh_exp, sub="u-1", sid="sess-a", jti="jti-r"),
            "uid": "u-1", "domain": "www.codebuddy.cn",
            "expiresAt": int(access_exp.timestamp() * 1000), "session_owner": "aiControl"}
    return db.insert("accounts", {"platform": "workbuddy", "alias": "如约而至", "status": "active",
                                  "credential_ref": security.encrypt(json.dumps(cred)),
                                  "credential_issued_at": issued.isoformat(timespec="seconds"),
                                  "created_at": issued.isoformat(timespec="seconds")})


def _item(account_id: int) -> dict:
    report = credential_watch.inspect_credentials(now=NOW)
    rows = [i for i in report["items"] if int(i["account_id"]) == int(account_id)]
    assert rows, "巡检结果里没有这个账号"
    return rows[0]


def _render(item: dict, body_src: str):
    if NODE is None:
        pytest.skip("没装 node：页面函数是 JS，跑不了")
    tmp = Path(os.environ["PYTEST_CURRENT_TEST"].split("::")[0]).parent / ".testdata-uifix"
    tmp.mkdir(parents=True, exist_ok=True)
    fx = tmp / "fixture.json"
    fx.write_text(json.dumps({"cw": item}, ensure_ascii=False, default=str), encoding="utf-8")
    (tmp / "loader.js").write_text(LOADER, encoding="utf-8")
    (tmp / "body.js").write_text(body_src, encoding="utf-8")
    env = {**os.environ, "FE_DIST": str(DIST), "FE_FIXTURE": str(fx),
           "FE_BODY": str(tmp / "body.js"), "FE_LOAD": "ui.js,labels.js,i18n.js,pages/accounts.js"}
    out = subprocess.run([NODE, str(tmp / "loader.js")], capture_output=True, text=True,
                         encoding="utf-8", timeout=60, env=env)
    assert out.returncode == 0, out.stderr
    return json.loads(out.stdout)


def test_expired_access_token_is_named_so_status_and_remaining_agree(tmp_path):
    aid = _account(access_exp=NOW - timedelta(hours=33.6), refresh_exp=NOW + 20 * DAY, issued=NOW - 2 * DAY)
    item = _item(aid)
    # 状态仍是「还能续」这一类，但剩余是负的：必须能看出这两格说的是不同的令牌
    assert item["state"] == "expiring_soon" and item["reason_code"] == "access_expired_renewable"
    assert item["expires_in_hours"] < 0
    assert item["effective_expires_token"] == "access", "要说明这份到期时间是访问令牌还是续期令牌"
    assert item["access_token_expired"] is True and item["effective_token_expired"] is True

    out = _render(item, """
(() => ({ state: credStateCell(fixture.cw), hours: credHoursText(fixture.cw) }))()
""")
    assert "访问令牌已过期" in out["state"] and "可自动续期" in out["state"], out["state"]
    assert "即将到期" not in out["state"], "访问令牌已过期时不能再写「即将到期」"
    assert out["hours"] == "已过期 33.6 小时 · 访问令牌", out["hours"]


def test_remaining_time_of_a_healthy_account_still_reads_plainly(tmp_path):
    aid = _account(access_exp=NOW + 10 * DAY, refresh_exp=NOW + 20 * DAY, issued=NOW - 1 * DAY)
    item = _item(aid)
    assert item["state"] == "ok" and item["access_token_expired"] is False
    out = _render(item, """
(() => ({ state: credStateCell(fixture.cw), hours: credHoursText(fixture.cw) }))()
""")
    # 两个令牌都没过期时，「剩余」看的是续期令牌（可续期的账号优先报它），状态也不是「即将到期」
    assert "即将到期" not in out["state"] and "已过期" not in out["hours"]
    assert out["hours"].endswith(" 小时 · 续期令牌"), out["hours"]
