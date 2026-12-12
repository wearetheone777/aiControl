#!/usr/bin/env python3
"""经 GitHub API 推送本地提交（git 端点被网络阻断时的替代通道）。

    python tools/gh_push.py [--branch main] [--tag v1.0.0]

逐提交重放本地领先于远端的 commit：只上传变化的 blob（base_tree 增量），
重建 commit 链后 force 更新分支引用；--tag 删除重建以重新触发 Actions。
注意：API 重建的 commit SHA 与本地不同（author/date 保留但 committer 是机器人），
本地仓库仍是事实来源。
"""
from __future__ import annotations

import argparse
import base64
import json
import subprocess
import sys
import time
import urllib.error
import urllib.request

OWNER_REPO = "wearetheone777/aiControl"
API = f"https://api.github.com/repos/{OWNER_REPO}"


def token() -> str:
    return subprocess.run(["gh", "auth", "token"], capture_output=True, text=True).stdout.strip()


def make_api(tok: str):
    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))  # 绕开系统代理

    def api(method: str, path: str, body=None, tries: int = 4):
        for n in range(tries):
            req = urllib.request.Request(
                API + path, method=method,
                headers={"Authorization": f"token {tok}", "Accept": "application/vnd.github+json",
                         "Content-Type": "application/json", "User-Agent": "aiControl-push"},
                data=json.dumps(body).encode() if body is not None else None)
            try:
                with opener.open(req, timeout=90) as r:
                    return json.loads(r.read())
            except urllib.error.HTTPError as e:
                if e.code == 404 and method == "DELETE":
                    raise
                if n == tries - 1:
                    raise SystemExit(f"{method} {path}: {e.read().decode()[:200]}")
                time.sleep(1 + n)
            except Exception:
                if n == tries - 1:
                    raise
                time.sleep(1 + n)
    return api


def git(*args: str) -> str:
    return subprocess.run(["git"] + list(args), capture_output=True, text=True).stdout


def blob_sha_to_api_sha(api, git_sha: str) -> str:
    data = subprocess.run(["git", "cat-file", "blob", git_sha], capture_output=True).stdout
    return api("POST", "/git/blobs", {"content": base64.b64encode(data).decode(), "encoding": "base64"})["sha"]


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--branch", default="main")
    ap.add_argument("--tag", default="", help="重建该 tag 指向新 head（触发 tag-push CI）")
    args = ap.parse_args()

    tok = token()
    api = make_api(tok)
    remote_head = api("GET", f"/git/ref/heads/{args.branch}")["object"]["sha"]

    # 本地全部提交按时间序重放；以提交信息匹配远端 head 作为同步点
    log = git("log", "--reverse", "--format=%H").split()
    remote_msg = api("GET", f"/git/commits/{remote_head}")["message"]
    try:
        start = log.index(next(h for h in log if git("log", "-1", "--format=%B", h).strip() == remote_msg.strip()))
        pending = log[start + 1:]
    except StopIteration:
        pending = log
    if not pending:
        print("远端已是最新，无需推送")
        return 0

    parent = remote_head
    for h in pending:
        tree_entries = []
        for line in git("ls-tree", "-r", h).splitlines():
            meta, path = line.split("\t", 1)
            mode, _, sha = meta.split()
            tree_entries.append({"path": path, "mode": mode, "type": "blob", "sha": sha})
        # 增量：对比远端父提交树，只上传内容变化的 blob
        cache, entries = {}, []
        prev_tree = api("GET", f"/git/commits/{parent}")["tree"]["sha"]
        prev = {e["path"]: e.get("sha") for e in api("GET", f"/git/trees/{prev_tree}?recursive=1")["tree"]
                if e["type"] == "blob"}
        for e in tree_entries:
            if prev.get(e["path"]) == e["sha"]:
                entries.append(e)          # 远端已有同内容，直接引用 git sha
                continue
            if e["sha"] not in cache:
                cache[e["sha"]] = blob_sha_to_api_sha(api, e["sha"])
            entries.append({**e, "sha": cache[e["sha"]]})
        t = api("POST", "/git/trees", {"tree": entries})
        msg = git("log", "-1", "--format=%B", h).strip()
        author = git("log", "-1", "--format=%an|%ae|%aI", h).strip().split("|")
        c = api("POST", "/git/commits", {
            "message": msg, "tree": t["sha"], "parents": [parent],
            "author": {"name": author[0], "email": author[1], "date": author[2]}})
        parent = c["sha"]
        print(f"pushed {h[:7]} -> {parent[:7]}")

    api("PATCH", f"/git/refs/heads/{args.branch}", {"sha": parent, "force": True})
    print(f"branch {args.branch} -> {parent[:10]}")

    if args.tag:
        try:
            api("DELETE", f"/git/refs/tags/{args.tag}")
        except SystemExit:
            pass
        api("POST", "/git/refs", {"ref": f"refs/tags/{args.tag}", "sha": parent})
        print(f"tag {args.tag} recreated -> CI triggered")
    return 0


if __name__ == "__main__":
    sys.exit(main())
