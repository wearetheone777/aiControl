"""F105 浏览器扩展的静态检查 + core.js 纯函数回放（不启动 Chrome；弹窗交互见 tools/verify_extension.py）。"""
import json
import shutil
import subprocess
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
EXT = ROOT / "extension"
NODE = shutil.which("node")


def test_manifest_and_popup_are_self_contained():
    manifest = json.loads((EXT / "manifest.json").read_text(encoding="utf-8"))
    assert manifest["manifest_version"] == 3
    assert manifest["action"]["default_popup"] == "popup.html"
    assert {"cookies", "storage", "scripting", "activeTab"} <= set(manifest["permissions"])
    hosts = " ".join(manifest["host_permissions"])
    for needle in ("127.0.0.1", "localhost", "doubao.com", "baidu.com", "modelscope.cn", "chatglm.cn",
                     "xiaomimimo.com", "longcat.chat", "meoo.com", "tokenharbor.ai", "river.ai",
                     "xiaohuanxiong.com", "kdocs.cn", "qwenwork.cn"):
        assert needle in hosts
    html = (EXT / "popup.html").read_text(encoding="utf-8")
    assert html.index('src="core.js"') < html.index('src="popup.js"')
    assert '<script src="http' not in html and 'href="http' not in html      # 不加载远程脚本 / 样式
    popup = (EXT / "popup.js").read_text(encoding="utf-8")
    assert "/api/accounts" in popup and "X-AIC-Token" in popup and "credential_ref" in popup
    assert "eval(" not in popup and "eval(" not in (EXT / "core.js").read_text(encoding="utf-8")
    for name in ("core.js", "popup.js", "popup.html", "manifest.json"):
        assert (EXT / name).is_file()


def run_node(script: str):
    path = EXT / ".core-test.cjs"
    path.write_text(script, encoding="utf-8")
    try:
        out = subprocess.run([NODE, str(path)], capture_output=True, text=True, encoding="utf-8", timeout=60)
    finally:
        path.unlink(missing_ok=True)
    assert out.returncode == 0, out.stderr
    return out.stdout.strip()


@pytest.mark.skipif(NODE is None, reason="没装 node：core.js 是 JS，跑不了")
def test_extension_core_maps_sites_and_builds_credentials():
    script = r"""
const c = require('./core.js');
const assert = require('assert');
assert.strictEqual(c.platformForUrl('https://www.doubao.com/chat/').key, 'doubao');
assert.strictEqual(c.platformForUrl('https://console.bce.baidu.com/dumate').key, 'badazi');
assert.strictEqual(c.platformForUrl('https://www.modelscope.cn/home').key, 'modelscope');
assert.strictEqual(c.platformForUrl('https://chatglm.cn/main/alltoolsdetail').key, 'zhipu');
assert.strictEqual(c.platformForUrl('https://example.com/'), null);

const doubao = c.capture('doubao', [{name: 'sessionid', value: 's1'}, {name: 'uid_tt', value: 'u1'}, {name: 'empty', value: ''}]);
assert.deepStrictEqual(doubao.credential, {cookie: 'sessionid=s1; uid_tt=u1'});
const badazi = c.capture('badazi', [
  {name: 'bce-user-info', value: '"csrf1"'}, {name: 'bce-sessionid', value: 'sess'},
  {name: 'BDUSS', value: 'b1'}, {name: 'BDUSS', value: 'b2'}]);
assert.deepStrictEqual(badazi.credential, {cookie: 'bce-user-info="csrf1"; bce-sessionid=sess; BDUSS=b1', csrf: 'csrf1'});
const zhipu = c.capture('zhipu', [{name: 'chatglm_token', value: 'tok'}], {'chatglm-deid': 'deid1'});
assert.deepStrictEqual(zhipu.credential, {token: 'tok', device_id: 'deid1'});
const zhipuNoDeid = c.capture('zhipu', [{name: 'chatglm_token', value: 'tok'}], {});
assert.deepStrictEqual(zhipuNoDeid.credential, {token: 'tok'});
const scope = c.capture('modelscope', [{name: 'm_session', value: 'ms1'}]);
assert.deepStrictEqual(scope.credential, {cookie: 'm_session=ms1'});
// F07 会话即额度站点：Cookie 整串直接进 credential
assert.strictEqual(c.platformForUrl('https://platform.xiaomimimo.com/console/balance').key, 'mimo');
assert.strictEqual(c.platformForUrl('https://longcat.chat/platform/usage').key, 'longcat');
assert.strictEqual(c.platformForUrl('https://meoo.com/').key, 'meoo');
assert.strictEqual(c.platformForUrl('https://tokenharbor.ai/dashboard').key, 'tokenharbor');
assert.strictEqual(c.platformForUrl('https://auth.console.river.ai/').key, 'river');
assert.deepStrictEqual(c.capture('mimo', [{name: 'sso', value: 'm1'}]).credential, {cookie: 'sso=m1'});
assert.deepStrictEqual(c.capture('river', [{name: 'w1', value: 'a'}, {name: 'w2', value: 'b'}]).credential, {cookie: 'w1=a; w2=b'});
assert.strictEqual(c.capture('tokenharbor', [{name: 't', value: '1'}]).defaultAlias, 'Token Harbor（网页导入）');
assert.strictEqual(c.platformForUrl('https://office.xiaohuanxiong.com/home').key, 'xiaohuanxiong');
assert.strictEqual(c.platformForUrl('https://lingxi.kdocs.cn/').key, 'lingxi');
assert.deepStrictEqual(c.capture('xiaohuanxiong', [{name: 'raccoon_token', value: 'jwt1'}]).credential, {cookie: 'raccoon_token=jwt1'});
assert.deepStrictEqual(c.capture('lingxi', [{name: 'wps_sid', value: 's1'}, {name: 'uid', value: '9'}]).credential, {cookie: 'wps_sid=s1; uid=9'});
// 千问办公：网页登录态是 HttpOnly Cookie，扩展整串导入 + edition=cn
assert.strictEqual(c.platformForUrl('https://qwenwork.cn/app/').key, 'qwenwork');
assert.strictEqual(c.platformForUrl('https://www.qwenwork.cn/').key, 'qwenwork');
const qwenwork = c.capture('qwenwork', [{name: 'sid', value: 'q1'}, {name: 'cna', value: 'c1'}]);
assert.deepStrictEqual(qwenwork.credential, {cookie: 'sid=q1; cna=c1', edition: 'cn'});
console.log(JSON.stringify({ok: true, aliases: [doubao.defaultAlias, badazi.defaultAlias, zhipu.defaultAlias, scope.defaultAlias,
  c.capture('mimo', [{name: 'a', value: '1'}]).defaultAlias, c.capture('longcat', [{name: 'a', value: '1'}]).defaultAlias,
  c.capture('meoo', [{name: 'a', value: '1'}]).defaultAlias, c.capture('tokenharbor', [{name: 'a', value: '1'}]).defaultAlias,
  c.capture('river', [{name: 'a', value: '1'}]).defaultAlias, c.capture('xiaohuanxiong', [{name: 'a', value: '1'}]).defaultAlias,
  c.capture('lingxi', [{name: 'a', value: '1'}]).defaultAlias,
  qwenwork.defaultAlias]}));
"""
    result = json.loads(run_node(script))
    assert result["ok"] is True and len(result["aliases"]) == 12


@pytest.mark.skipif(NODE is None, reason="没装 node：core.js 是 JS，跑不了")
def test_extension_core_rejects_incomplete_sessions():
    script = r"""
const c = require('./core.js');
const assert = require('assert');
assert.throws(() => c.capture('doubao', [{name: 'uid_tt', value: 'u1'}]), /sessionid/);
assert.throws(() => c.capture('badazi', [{name: 'bce-sessionid', value: 's'}]), /bce-user-info/);
assert.throws(() => c.capture('badazi', [{name: 'bce-user-info', value: 'c'}]), /bce-sessionid/);
assert.throws(() => c.capture('modelscope', []), /Cookie/);
assert.throws(() => c.capture('zhipu', [{name: 'other', value: 'x'}]), /chatglm_token/);
assert.throws(() => c.capture('mimo', []), /Cookie/);
assert.throws(() => c.capture('longcat', []), /Cookie/);
assert.throws(() => c.capture('meoo', []), /Cookie/);
assert.throws(() => c.capture('tokenharbor', []), /Cookie/);
assert.throws(() => c.capture('river', []), /Cookie/);
assert.throws(() => c.capture('xiaohuanxiong', []), /Cookie/);
assert.throws(() => c.capture('lingxi', []), /Cookie/);
assert.throws(() => c.capture('qwenwork', []), /登录/);
assert.throws(() => c.capture('unknown', []), /不支持/);
assert.strictEqual(c.cookieValue([{name: 'x', value: " 'v' "}], 'x'), 'v');
console.log('rejected');
"""
    assert run_node(script) == "rejected"
