"""界面六处问题之六：「最后成功鉴权 从未成功过 6 天前」自相矛盾。

根因：days_since_auth_ok 是从「最后一次成功鉴权」与「凭据写入时刻」里较晚的那个起算的，
界面只拿到天数、没拿到起算点，就把「存进凭据 6 天」说成了「6 天前鉴权过」。
这里钉住：后端把起算点一起给出来（只读字段），界面据此写「从未成功鉴权（凭据存入 …，6 天前）」。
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
# 用例里的「现在」跟着真实时钟走：界面上的「N 天前」是按当前时间算出来的，把「现在」写死成某一天，
# 第二天同一条断言就会变成「7 天前」而整条用例变红（2026-12-29 修；断言的意图没变，只是不再随日历腐烂）。
NOW = datetime.now().replace(second=0, microsecond=0)
DAY = timedelta(days=1)
AUTH_AT = NOW - 2 * DAY          # 最后一次成功鉴权的时刻（界面上应当写「2 天前」）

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


def test_days_without_auth_never_read_as_a_time_that_never_happened(tmp_path):
    aid = _account(access_exp=NOW + 10 * DAY, refresh_exp=NOW + 20 * DAY, issued=NOW - 6 * DAY)
    item = _item(aid)
    assert item["last_auth_ok_at"] is None            # 一次都没成功过
    assert round(item["days_since_auth_ok"], 2) == 6.0
    assert item["days_since_auth_ok_anchor"] == "credential_issued", "6 天是从凭据写入起算的"
    assert item["days_since_auth_ok_anchor_at"]

    text = _render(item, """
(() => ({ text: credLastAuthHtml(fixture.cw) }))()
""")["text"]
    assert "从未成功鉴权" in text and "凭据存入" in text and "6 天前" in text, text
    assert "从未成功过 6 天前" not in text, "两个互相矛盾的片段不能再拼在一起"


def test_a_successful_auth_shows_its_own_time_and_age(tmp_path):
    aid = _account(access_exp=NOW + 10 * DAY, refresh_exp=NOW + 20 * DAY, issued=NOW - 6 * DAY)
    db.insert("checkin_records", {"account_id": aid, "checkin_date": AUTH_AT.date().isoformat(),
                                  "result": "ok", "finished_at": AUTH_AT.isoformat(timespec="seconds")})
    item = _item(aid)
    assert item["days_since_auth_ok_anchor"] == "auth_ok"
    text = _render(item, """
(() => ({ text: credLastAuthHtml(fixture.cw) }))()
""")["text"]
    assert text.startswith(AUTH_AT.strftime("%Y-%m-%d %H:%M")) and "2 天前" in text, text
