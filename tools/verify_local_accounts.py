#!/usr/bin/env python3
"""用本机已登录的客户端账号做只读实测（不写账号库、不轮换凭据）。

逐个平台扫描本机登录态（Trae CN / 国际版、WorkBuddy、Qoder、百度搭子、豆包工作、MiniMax 等），
从本机客户端读出的凭据副本里**去掉刷新令牌与客户端授权文件指针**后调用适配器的 probe / balance：
  · 只读：不签到、不写库、不改客户端文件；
  · 不带 refresh_token / refreshToken / authFile → 即使令牌过期也不会触发刷新轮换，凭证状态保持原样；
  · 输出不含任何凭据值。

    python tools/verify_local_accounts.py
退出码 0 表示脚本跑完（各账号 ok / no_session / failed 如实列出），2 表示没找到任何本机登录态。
"""
from __future__ import annotations

import json
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "backend"))

from app.adapters import local                     # noqa: E402
from app.adapters.factory import get_adapter        # noqa: E402

PLATFORMS = ("trae", "workbuddy", "qoder", "badazi", "doubao", "youdao", "minimax")


def strip_refresh(obj: dict) -> dict:
    out = dict(obj)
    for key in ("refresh_token", "refreshToken", "authFile"):
        out.pop(key, None)
    return out


def main() -> int:
    found = 0
    for platform in PLATFORMS:
        try:
            items = local.scan(platform)
        except Exception as e:                      # noqa: BLE001
            print(f"== {platform}: 扫描出错 {type(e).__name__}: {e}")
            continue
        for item in items:
            if not item.get("ready"):
                continue
            found += 1
            label = item.get("label") or ""
            edition = item.get("edition") or ""
            try:
                credential, _ed, name = local.credential_for(platform, item["source"])
                obj = json.loads(credential) if isinstance(credential, str) else dict(credential)
                adapter = get_adapter(platform, credential=json.dumps(strip_refresh(obj)), dry_run=True)
                started = time.time()
                probe = adapter.probe()
                balance = adapter.balance()
                took = time.time() - started
            except Exception as e:                  # noqa: BLE001
                print(f"== {platform}/{edition} {name or label}: 异常 {type(e).__name__}: {e}")
                continue
            print(f"== {platform}/{edition} {name or label} ({took:.1f}s)")
            print(f"   probe: {probe.result} {probe.code or ''} {(probe.message or '')[:140]}")
            if balance.result == "ok":
                print(f"   bal:   ok points={balance.points_after} {(balance.message or '')[:120]}")
            else:
                print(f"   bal:   {balance.result} {balance.code or ''} {(balance.message or '')[:120]}")
    if not found:
        print("没有在本机找到已登录的客户端账号。")
        return 2
    return 0


if __name__ == "__main__":
    sys.exit(main())
