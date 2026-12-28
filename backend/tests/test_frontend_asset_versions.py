"""前端静态资源的 ?v= 内容指纹守卫（2026-12-29）。

616f698 改了 7 个前端文件却只升了 2 个 ?v=：浏览器继续拿缓存的旧 JS，签到页的「一键补跑」
按钮在普通刷新下根本不出现（首屏 checkins.js 48,923 字节，服务器返的是 54,582 字节的版本）。

第一版守卫按「文件最后一次 git 提交日期」比 ?v=（YYYYMMDD），被反向验证否掉了：
把 ?v= 升到当天日期之后，同一天里再改内容而不升版本，日期根本比不出来（2026-12-29 实测仍绿）。
现在改成看内容本身：

  · index.html 引用的每个本地 js / css 都必须带 ?v=<指纹>；
  · 指纹 = 该文件内容的 sha256 前 8 位（换行统一成 LF，Windows 的 CRLF 检出不会算出另一个指纹）；
  · ?v= 必须等于文件「此刻」的内容指纹。

于是「改了文件但没升 ?v=」不管是已提交还是只改了工作区，都会立刻红；文件内容没变时 ?v= 也不必动，
不会因为日期过去就整片变红。修法：失败信息里直接给出该文件应有的 ?v=，抄进 index.html 即可。

反向验证（两种都跑过）：
  · 工作区给某个前端文件加一行注释、不动 ?v= → 必红；
  · 把同样的改动提交上去、仍不动 ?v= → 同样必红。
"""
import hashlib
import os
import re
from pathlib import Path

os.environ["AICTRL_DATA_DIR"] = os.path.join(os.path.dirname(__file__), ".testdata")
os.environ["AICTRL_SEED"] = "0"

import pytest  # noqa: E402

ROOT = Path(__file__).resolve().parents[2]
DIST = ROOT / "frontend" / "dist"
INDEX = DIST / "index.html"

# src="..." / href="..." 上的 ?v=，以及 index.html 引用的本地 js / css（png、ico 这类不带指纹）
VERSIONED = re.compile(r'(?:src|href)="(/[^"?]+)\?v=([0-9A-Za-z._-]+)"')
LOCAL_ASSET = re.compile(r'(?:src|href)="(/(?:js|css)/[^"?]+)')


def fingerprint(path) -> str:
    """文件内容的指纹：sha256 前 8 位，换行先统一成 LF（CRLF 检出的副本要算出同一个指纹）。"""
    data = Path(path).read_bytes().replace(b"\r\n", b"\n")
    return hashlib.sha256(data).hexdigest()[:8]


def asset_refs():
    """index.html 里引用的本地 js / css：[(相对 frontend/dist 的路径, ?v= 的值或 None)]，保持文件里的顺序。"""
    html = INDEX.read_text("utf-8")
    versions = {path: version for path, version in VERSIONED.findall(html)}
    return [(path.lstrip("/"), versions.get(path)) for path in LOCAL_ASSET.findall(html)]


def test_every_asset_reference_carries_a_version():
    assert asset_refs(), "index.html 里没找到 js / css 引用，测试自己失效了"
    missing = [path for path, version in asset_refs() if not version]
    assert not missing, f"这些前端文件没有 ?v=，改完浏览器也不会换新缓存：{missing}"


def test_versions_match_the_file_content():
    stale = []
    for rel, version in asset_refs():
        actual = fingerprint(DIST / rel)
        if version != actual:
            stale.append(f"frontend/dist/{rel}: index.html 里是 ?v={version}，按现在的文件内容应为 ?v={actual}")
    assert not stale, ("前端文件内容变了却没升 ?v=（浏览器会继续用旧缓存，功能可能整个不出现）：\n"
                       + "\n".join(stale))


def test_fingerprint_ignores_line_endings_but_not_content(tmp_path):
    """同一个文件在 LF / CRLF 检出下指纹相同；内容真变了指纹就不同。"""
    lf = tmp_path / "lf.js"
    lf.write_bytes(b"line1\nline2\n")
    crlf = tmp_path / "crlf.js"
    crlf.write_bytes(b"line1\r\nline2\r\n")
    changed = tmp_path / "changed.js"
    changed.write_bytes(b"line1\nline2 // tail\n")
    assert fingerprint(lf) == fingerprint(crlf)
    assert fingerprint(changed) != fingerprint(lf)
