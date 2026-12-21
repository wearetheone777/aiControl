#!/usr/bin/env python3
"""今晚到期积分池真实端到端评测：OpenAI / Anthropic / Responses 三入口 + 流式。

    python tools/eval_expiring_pools.py --out docs/eval-expiring-2026-12-21.md
    python tools/eval_expiring_pools.py --base http://127.0.0.1:3425 --groups group/a,group/b

只向 --groups 指定的路由组发极短请求（max_tokens 上限），用于把「今晚过期清零」的额度
做一次真实兼容性 + 可用性验证，并产出可存档的报告。不带 --groups 时默认只跑三个
今晚到期组（codearts-tonight / dumate-tonight / loomy）。

退出码：0 全部请求 2xx；1 有请求失败；2 参数/环境问题。
"""
from __future__ import annotations

import argparse
import datetime as dt
import json
import sys
import time
from pathlib import Path

import httpx

DEFAULT_BASE = "http://127.0.0.1:3425"
DEFAULT_GROUPS = ["group/codearts-tonight", "group/dumate-tonight", "group/loomy"]

PROMPT = "用一句话说明 HTTP 429 状态码的含义。"
MAX_TOKENS = 64

# 评测题：覆盖短答、结构化输出、代码、推理，都是低 token 上限，避免多烧
CASES = [
    ("short_qa", "用一句话说明 HTTP 429 状态码的含义。", 64),
    ("json_out", '只输出 JSON，不要解释：{"status":"ok","code":0}', 48),
    ("code", "写一个 Python 函数 is_pal(s) 判断回文，只给代码。", 96),
    ("reason", "3 个盒子有一个装奖品，只能问一个只能答是/否的问题，怎么问？一句话。", 80),
]


def hdr() -> dict:
    return {"Authorization": "Bearer local", "Content-Type": "application/json"}


def ms(t0: float) -> int:
    return round((time.perf_counter() - t0) * 1000)


def call_openai(c: httpx.Client, base: str, group: str, prompt: str, cap: int, stream: bool):
    t0 = time.perf_counter()
    body = {"model": group, "messages": [{"role": "user", "content": prompt}],
            "max_tokens": cap, "temperature": 0, "stream": stream}
    if not stream:
        r = c.post(base + "/v1/chat/completions", headers=hdr(), json=body)
        d = r.json()
        msg = ((d.get("choices") or [{}])[0].get("message") or {}).get("content", "")
        return {"http": r.status_code, "ms": ms(t0), "usage": d.get("usage"),
                "text": (msg or "")[:300], "error": d.get("error")}
    chunks, text = 0, []
    with c.stream("POST", base + "/v1/chat/completions", headers=hdr(), json=body) as r:
        status = r.status_code
        for line in r.iter_lines():
            if not line or not line.startswith("data:"):
                continue
            payload = line[5:].strip()
            if payload == "[DONE]":
                break
            chunks += 1
            try:
                j = json.loads(payload)
                delta = ((j.get("choices") or [{}])[0].get("delta") or {}).get("content") or ""
                if delta:
                    text.append(delta)
            except ValueError:
                pass
    return {"http": status, "ms": ms(t0), "chunks": chunks, "text": "".join(text)[:300]}


def call_anthropic(c: httpx.Client, base: str, group: str, prompt: str, cap: int):
    t0 = time.perf_counter()
    r = c.post(base + "/v1/messages", headers=hdr(), json={
        "model": group, "max_tokens": cap, "messages": [{"role": "user", "content": prompt}]})
    d = r.json()
    txt = "".join(b.get("text", "") for b in (d.get("content") or [])
                  if isinstance(b, dict) and b.get("type") == "text")
    return {"http": r.status_code, "ms": ms(t0), "usage": d.get("usage"),
            "text": txt[:300], "error": d.get("error")}


def call_responses(c: httpx.Client, base: str, group: str, prompt: str, cap: int):
    t0 = time.perf_counter()
    r = c.post(base + "/v1/responses", headers=hdr(), json={
        "model": group, "input": prompt, "max_output_tokens": cap})
    d = r.json()
    txt = ""
    for item in d.get("output") or []:
        for part in item.get("content") or []:
            if isinstance(part, dict) and part.get("type") == "output_text":
                txt += part.get("text", "")
    return {"http": r.status_code, "ms": ms(t0), "usage": d.get("usage"),
            "text": txt[:300], "error": d.get("error")}


def run_case(c: httpx.Client, base: str, group: str, case: str, prompt: str, cap: int) -> list[dict]:
    out = []
    try:
        r = call_openai(c, base, group, prompt, cap, stream=False)
        out.append({"case": case, "proto": "openai_chat", **r})
    except Exception as e:
        out.append({"case": case, "proto": "openai_chat", "exception": str(e)})
    if case == "short_qa":
        try:
            r = call_openai(c, base, group, prompt, cap, stream=True)
            out.append({"case": case, "proto": "openai_stream", **r})
        except Exception as e:
            out.append({"case": case, "proto": "openai_stream", "exception": str(e)})
        try:
            r = call_anthropic(c, base, group, prompt, cap)
            out.append({"case": case, "proto": "anthropic_messages", **r})
        except Exception as e:
            out.append({"case": case, "proto": "anthropic_messages", "exception": str(e)})
        try:
            r = call_responses(c, base, group, prompt, cap)
            out.append({"case": case, "proto": "responses", **r})
        except Exception as e:
            out.append({"case": case, "proto": "responses", "exception": str(e)})
    return out


def to_markdown(rows: list[dict], base: str, groups: list[str], when: str) -> str:
    lines = ["# 今晚到期积分池真实评测", "",
             f"- 时间：{when}",
             f"- 网关：{base}",
             f"- 路由组：{', '.join(groups)}",
             "- 方式：极短请求（max_tokens 见下表），不消耗其它池", "",
             "| 组 | 用例 | 协议 | HTTP | 延迟ms | prompt | completion | total | 返回摘要 |",
             "|---|---|---|---|---|---|---|---|---|"]
    for r in rows:
        u = r.get("usage") or {}
        p = u.get("prompt_tokens") if "prompt_tokens" in u else u.get("input_tokens")
        comp = u.get("completion_tokens") if "completion_tokens" in u else u.get("output_tokens")
        tot = u.get("total_tokens")
        txt = (r.get("text") or "").replace("\n", " ").replace("|", "/")[:60]
        lines.append("| {} | {} | {} | {} | {} | {} | {} | {} | {} |".format(
            r.get("group"), r.get("case"), r.get("proto"), r.get("http"), r.get("ms"),
            p if p is not None else "-", comp if comp is not None else "-",
            tot if tot is not None else "-", txt or r.get("error") or r.get("exception") or "-"))
    return "\n".join(lines) + "\n"


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--base", default=DEFAULT_BASE)
    ap.add_argument("--groups", default=",".join(DEFAULT_GROUPS))
    ap.add_argument("--out", default="")
    ap.add_argument("--timeout", type=float, default=120.0)
    args = ap.parse_args()

    groups = [g.strip() for g in args.groups.split(",") if g.strip()]
    if not groups:
        print("no groups", file=sys.stderr)
        return 2

    rows: list[dict] = []
    with httpx.Client(trust_env=False, timeout=args.timeout) as c:
        for g in groups:
            for case, prompt, cap in CASES:
                for r in run_case(c, args.base, g, case, prompt, cap):
                    r["group"] = g
                    r["max_tokens"] = cap
                    rows.append(r)
                    print(f"{g} {case} {r['proto']} http={r.get('http')} ms={r.get('ms')} "
                          f"text={(r.get('text') or r.get('error') or r.get('exception') or '')[:40]!r}")

    when = dt.datetime.now(dt.timezone(dt.timedelta(hours=8))).strftime("%Y-%m-%d %H:%M %z")
    if args.out:
        Path(args.out).write_text(to_markdown(rows, args.base, groups, when), encoding="utf-8")
        print(f"report -> {args.out}")

    failed = [r for r in rows if not (isinstance(r.get("http"), int) and 200 <= r["http"] < 300)]
    return 0 if not failed else 1


if __name__ == "__main__":
    raise SystemExit(main())
