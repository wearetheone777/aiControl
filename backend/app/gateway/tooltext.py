"""F48 推理模型工具调用还原：有些推理模型不按结构化的 tool_calls 回，而是把调用写在正文里。

识别规则（宁可不认，也不乱猜；只认下面三种，且必须整块是合法 JSON）：

  1. <tool_call>{"name": "...", "arguments": {...}}</tool_call>
     （也认 <tool_calls>…</tool_calls>，大小写不敏感；块里可以放 {"tool_calls": [...]} 多个）
  2. 代码块 ```tool_call 或 ```tool_calls，块内同上
  3. 整个正文就是一个 JSON 对象，且带 "tool_calls" 数组

块里的每个调用：
  name      取 name / tool / function.name，必须是字符串
  arguments 取 arguments / parameters / input / args，不给就当 {}；
            字符串要求能 json.loads（否则整块当正文），对象直接序列化
  id        由 name + arguments 算 sha1 前 12 位、前缀 call_——流式与非流式一致，客户端对得上

只在这个请求本身声明了 tools 时才启用（见 server）：没声明工具时正文里的尖括号是正常内容，
不能动。解析失败的块原样留在正文里，宁可让调用方看到原文，也不静默吞掉。
"""
from __future__ import annotations

import hashlib
import json
import re

_TAG = re.compile(r"<(tool_calls?)\s*>(.*?)</\1\s*>", re.DOTALL | re.IGNORECASE)
_FENCE = re.compile(r"```(tool_calls?)[^\n]*\n?(.*?)```", re.DOTALL | re.IGNORECASE)
# 正文里可能是工具调用块的开头；流式靠它判断"这段先扣住别发"
_HEAD = re.compile(r"<(tool_calls?)\s*>|```tool_calls?", re.IGNORECASE)
_MARKERS = ("<tool_call>", "<tool_calls>", "```tool_call", "```tool_calls")


def call_id(name: str, arguments: str) -> str:
    """调用 id：同样的 name + arguments 永远同一个 id（流式分片、重复解析都对得上）。"""
    return "call_" + hashlib.sha1(f"{name}:{arguments}".encode("utf-8")).hexdigest()[:12]


def _one_call(item) -> dict | None:
    """一段 JSON 里的单个调用 → {"id","name","arguments"}；不合法返回 None。"""
    if not isinstance(item, dict):
        return None
    name = item.get("name") or item.get("tool")
    fn = item.get("function") if isinstance(item.get("function"), dict) else {}
    if not name:
        name = fn.get("name")
    if not isinstance(name, str) or not name.strip():
        return None
    raw = item.get("arguments", item.get("parameters", item.get("input", item.get("args"))))
    if raw is None:
        raw = fn.get("arguments", fn.get("parameters", {}))
    if isinstance(raw, str):
        try:
            raw = json.loads(raw) if raw.strip() else {}
        except ValueError:
            return None
    if raw is None:
        raw = {}
    if not isinstance(raw, dict):
        return None
    arguments = json.dumps(raw, ensure_ascii=False, separators=(",", ":"))
    return {"name": name.strip(), "arguments": arguments, "id": call_id(name.strip(), arguments)}


def calls_of(block: str) -> list[dict] | None:
    """一整块文本 → 调用列表；不是合法调用返回 None（调用方当正文保留）。"""
    text = (block or "").strip()
    if not text:
        return None
    try:
        payload = json.loads(text)
    except ValueError:
        return None
    items = payload.get("tool_calls") if isinstance(payload, dict) else None
    if isinstance(items, list) and items:
        calls = [_one_call(item) for item in items]
        return None if any(call is None for call in calls) else calls
    one = _one_call(payload)
    return [one] if one else None


def restore(text: str) -> tuple[str, list[dict]]:
    """非流式：抽出正文里的工具调用块。返回 (剩下的正文, 调用列表)。"""
    if not text:
        return text, []
    spans = sorted([(m.start(), m.end(), m.group(2)) for m in _TAG.finditer(text)]
                   + [(m.start(), m.end(), m.group(2)) for m in _FENCE.finditer(text)])
    calls: list[dict] = []
    out, last = [], 0
    for start, end, payload in spans:
        if start < last:                       # 被前一个块吃掉了
            continue
        found = calls_of(payload)
        if not found:
            continue                           # 解析不了：原样留着
        out.append(text[last:start])
        calls.extend(found)
        last = end
    if not calls:
        whole = calls_of(text.strip())          # 整段就是一个 {"tool_calls": [...]}
        return ("", whole) if whole else (text, [])
    out.append(text[last:])
    return "".join(out).strip("\n"), calls


class StreamFilter:
    """流式：正文分片到达时，先把"像工具调用块"的那段扣住，凑齐再一次性还原。

    只扣住从开口标记起、还没等到闭口的部分；正文照常先行下发。流结束时还没闭合的按正文
    吐出来（不丢内容），也不会把半个块当成调用。
    """

    HOLD = 16          # 末尾最多扣住多少字符（够兜住被切开的标记）

    def __init__(self):
        self.buf = ""
        self._block_end = 0

    def feed(self, text: str) -> tuple[str, list[dict]]:
        self.buf += text or ""
        return self._drain(final=False)

    def finish(self) -> tuple[str, list[dict]]:
        return self._drain(final=True)

    def _drain(self, final: bool) -> tuple[str, list[dict]]:
        emitted, calls = [], []
        while self.buf:
            head = _HEAD.search(self.buf)
            if head is None:
                keep = 0 if final else self._tail_hold()
                if keep >= len(self.buf):
                    break
                emitted.append(self.buf[:-keep] if keep else self.buf)
                self.buf = self.buf[-keep:] if keep else ""
                break
            if head.start() > 0:
                emitted.append(self.buf[:head.start()])
                self.buf = self.buf[head.start():]
                continue
            block = self._match_block()
            if block is None:
                if not final:
                    break                      # 还没闭合：继续扣着
                emitted.append(self.buf)       # 流结束还没闭合：当正文
                self.buf = ""
                break
            found = calls_of(block)
            if not found:
                emitted.append(self.buf[:self._block_end])
                self.buf = self.buf[self._block_end:]
                continue
            calls.extend(found)
            self.buf = self.buf[self._block_end:]
        return "".join(emitted), calls

    def _tail_hold(self) -> int:
        """末尾正好是某个标记的开头 / 半个标记时扣住，免得把标记发出去。"""
        tail = self.buf[-self.HOLD:].lower()
        best = 0
        for marker in _MARKERS:
            for size in range(1, min(len(marker), len(tail)) + 1):
                if tail.endswith(marker[:size]):
                    best = max(best, size)
        return best

    def _match_block(self) -> str | None:
        """开头就是一个块标记：返回块内文本；没闭合返回 None（_block_end 记下整块结束位置）。"""
        for regex in (_TAG, _FENCE):
            match = regex.match(self.buf)
            if match:
                self._block_end = match.end()
                return match.group(2)
        return None
