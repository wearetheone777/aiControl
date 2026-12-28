"""前端静态资源的 ?v= 版本号守卫（2026-12-29）。

616f698 改了 7 个前端文件却只升了 2 个 ?v=：浏览器继续拿缓存的旧 JS，签到页的「一键补跑」
按钮在普通刷新下根本不出现（首屏 checkins.js 48,923 字节，服务器返的是 54,582 字节的版本）。
「改文件时记得升版本号」这种约定守不住，所以这里不看约定、看事实：

  · index.html 引用的每个本地 js / css 都必须带 ?v=<数字>；
  · 每个 ?v= 的数字必须 ≥ 该文件「最后一次改动」所在的日期（YYYYMMDD）。
    最后一次改动 = 已提交的那一次；工作区里还有没提交的改动时，按今天算。

于是「改了前端文件但没升版本号」在提交前（工作区脏）和提交后都会红，升了就绿。

反向验证：随便改一个前端文件（只加一行注释也算）而不升它的 ?v= → 本文件必红。
"""
import datetime
import os
import re
import shutil
import subprocess
from pathlib import Path

os.environ["AICTRL_DATA_DIR"] = os.path.join(os.path.dirname(__file__), ".testdata")
os.environ["AICTRL_SEED"] = "0"

import pytest  # noqa: E402

ROOT = Path(__file__).resolve().parents[2]
DIST = ROOT / "frontend" / "dist"
INDEX = DIST / "index.html"
GIT = shutil.which("git")
needs_git = pytest.mark.skipif(GIT is None, reason="没装 git：取不到文件最后一次提交的日期")

# src="..." / href="..." 上的 ?v=，以及 index.html 引用的本地 js / css（png、ico 这类不带版本号）
VERSIONED = re.compile(r'(?:src|href)="(/[^"?]+)\?v=(\d+)"')
LOCAL_ASSET = re.compile(r'(?:src|href)="(/(?:js|css)/[^"?]+)')


def asset_refs():
    """index.html 里引用的本地 js / css：[(相对 frontend/dist 的路径, 版本号或 None)]，保持文件里的顺序。"""
    html = INDEX.read_text("utf-8")
    versions = {path: version for path, version in VERSIONED.findall(html)}
    return [(path.lstrip("/"), versions.get(path)) for path in LOCAL_ASSET.findall(html)]


def test_every_asset_reference_carries_a_version():
    assert asset_refs(), "index.html 里没找到 js / css 引用，测试自己失效了"
    missing = [path for path, version in asset_refs() if not version]
    assert not missing, f"这些前端文件没有 ?v=，改完浏览器也不会换新缓存：{missing}"


def _git(*args):
    done = subprocess.run([GIT, *args], cwd=str(ROOT), capture_output=True, text=True, encoding="utf-8")
    assert done.returncode == 0, done.stderr
    return done.stdout.strip()


def _last_change_date(rel):
    """文件最后一次改动的日期：工作区里有未提交的改动 → 今天；否则取最后一次提交的提交日。"""
    if _git("status", "--porcelain", "--", rel):
        return datetime.date.today()
    stamp = _git("log", "-1", "--format=%cs", "--", rel)
    return datetime.date.fromisoformat(stamp[:10]) if stamp else None


@needs_git
def test_asset_versions_are_not_older_than_the_last_change():
    stale = []
    for rel, version in asset_refs():
        if not version:
            continue                                   # 上一条用例负责「没有 ?v=」的情况
        changed = _last_change_date("frontend/dist/" + rel)
        if changed is None:
            continue                                   # 还没进版本库的文件：没有日期可比
        need = int(changed.strftime("%Y%m%d"))
        # ?v= 是 YYYYMMDD 加两位序号（2026122804），比日期只比前 8 位
        if int(str(version)[:8]) < need:
            stale.append(f"frontend/dist/{rel}: ?v={version} 早于最后改动 {changed.isoformat()}")
    assert not stale, "改了前端文件却没升 ?v=（浏览器会继续用旧缓存，功能可能整个不出现）：\n" + "\n".join(stale)
