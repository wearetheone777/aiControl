"""豆包多账号切号 + 任务面板兜底（F03 补）：用页面替身回放，不启动真客户端。"""
import json
import os

os.environ.setdefault("AICTRL_DATA_DIR", os.path.join(os.path.dirname(__file__), ".testdata"))
os.environ.setdefault("AICTRL_SEED", "0")

import pytest

from app.adapters import client as client_adapters
from app.channels import clients


def spec(**over):
    base = json.loads((clients.BUILT_IN / "doubao.json").read_text(encoding="utf-8"))
    base.update(over)
    return base


class Page:
    def __init__(self, evals=None, default=True, text="退出登录", shots=b"png"):
        self.evals, self.default, self.shots = dict(evals or {}), default, shots
        self.clicks, self.closed, self.screenshots = [], 0, 0
        self.texts = []

    def eval(self, expression, **kwargs):
        value = self.evals.get(expression, self.default)
        if isinstance(value, list):
            return value.pop(0) if len(value) > 1 else value[0]
        return value

    def wait_for(self, expression, timeout=30.0, interval=0.5):
        value = self.eval(expression)
        return value or None

    def text(self, limit=20000):
        return self.evals.get("__text__", self.text or "")

    def click(self, x, y):
        self.clicks.append(("at", x, y))

    def click_selector(self, selector):
        self.clicks.append(("sel", selector))
        return True

    def click_text(self, texts):
        self.texts.append(list(texts))
        return texts[0] if texts else None

    def screenshot(self, scale=0.5):
        self.screenshots += 1
        return self.shots

    def close(self):
        self.closed += 1


class Session:
    def __init__(self, page, extra=None):
        self.page = page
        self.extra = list(extra or [])
        self.opened = self.closed = 0
        self.connects = []

    def open(self):
        self.opened += 1
        return self.page

    def connect_target(self, match="", timeout=2.0):
        self.connects.append((match, timeout))
        return self.extra.pop(0) if self.extra else None

    def close(self):
        self.closed += 1


def adapter(session, credential=None, alias="", **over):
    s = spec(**over)
    return client_adapters.DomClientAdapter(s, credential=credential, alias=alias,
                                            takeover_factory=lambda _: session, sleep=lambda _: None)


OPEN_MENU = None


def menu_evals(spec_obj, *, current="A", names=("A", "B"), open_now=True):
    return {spec_obj["accounts"]["popover_js"]: {"open": open_now, "names": list(names), "current": current}}


def test_doubao_spec_declares_accounts_and_fallback_and_problems_catches_bad_shapes():
    spec_obj = spec()
    assert clients.problems(spec_obj) == []
    acc = spec_obj["accounts"]
    assert "__TARGET__" in acc["click_js"] and acc["name_from"] == ["username", "alias"]
    fb = spec_obj["fallback"]
    assert fb["url_match"] == "agent-explore" and "daily_signin" in fb["card_state_js"]
    assert "免费用豆包工作" in fb["entry_text"]
    assert "每日签到" in spec_obj["note"] or "任务面板" in spec_obj["note"]
    bad = {**spec_obj, "accounts": {**acc, "button_js": "", "click_js": "x"}}
    problems = clients.problems(bad)
    assert any("accounts.button_js" in p for p in problems) and any("__TARGET__" in p for p in problems)
    bad2 = {**spec_obj, "fallback": {**fb, "entry_text": [], "card_state_js": ""}}
    problems2 = clients.problems(bad2)
    assert any("fallback.entry_text" in p for p in problems2) and any("fallback.card_state_js" in p for p in problems2)


def test_doubao_switches_account_before_checkin_and_restores_afterwards():
    spec_obj = spec(accounts={**spec()["accounts"], "switch_timeout": 0.5})
    btn_script = spec_obj["accounts"]["button_js"]
    click_b = spec_obj["accounts"]["click_js"].replace("__TARGET__", json.dumps("B", ensure_ascii=False))
    click_a = spec_obj["accounts"]["click_js"].replace("__TARGET__", json.dumps("A", ensure_ascii=False))
    state_js = spec_obj["state_js"]
    states = [{"signed": False, "btn": {"x": 10, "y": 20}, "text": ""},
              {"signed": True, "btn": None, "text": "今日已签到"}]
    chat = Page({**menu_evals(spec_obj, current="A"), btn_script: {"x": 100, "y": 720, "name": "A"},
                 click_b: {"x": 50, "y": 60}, state_js: states, "__text__": "退出登录"}, shots=b"chat")
    after_switch = Page({**menu_evals(spec_obj, current="B"), btn_script: {"x": 100, "y": 720, "name": "B"},
                         click_a: {"x": 50, "y": 70}, state_js: list(states), "__text__": "退出登录",
                         spec_obj["ready_js"]: True}, shots=b"switched")
    back = Page({**menu_evals(spec_obj, current="A"), btn_script: {"x": 100, "y": 720, "name": "A"},
                 "__text__": "退出登录"}, shots=b"back")
    session = Session(chat, [after_switch, back])
    shots = []
    a = client_adapters.DomClientAdapter(spec_obj, credential=json.dumps({"username": "B"}),
                                         takeover_factory=lambda _: session, sleep=lambda _: None,
                                         evidence=lambda png, action: shots.append((png, action)) or "shot.png")
    res = a.checkin()
    assert res.result == "ok" and res.writes == 1
    assert res.detail["client_account"] == "verified"
    switch = res.detail["account_switch"]
    assert switch == {"from": "A", "to": "B", "restored": True}
    assert ("at", 50, 60) in chat.clicks and ("at", 10, 20) in after_switch.clicks
    assert ("at", 50, 70) in after_switch.clicks              # 切回原账号 A 的点击发生在当前页面
    assert chat.closed == 1 and after_switch.closed == 1 and back.closed == 1
    assert shots and shots[0][0] == b"switched"               # 截图取的是操作那个账号的页面


def test_doubao_switch_failures_are_explicit(monkeypatch):
    spec_obj = spec(accounts={**spec()["accounts"], "switch_timeout": 0.05})
    state_js = spec_obj["state_js"]
    # 1) 目标账号不在客户端账号列表
    p1 = Page({**menu_evals(spec_obj, current="A", names=("A", "C")), state_js: {"signed": True}})
    s1 = Session(p1)
    res = adapter(s1, credential=json.dumps({"username": "B"})).checkin()
    assert res.result == "failed" and res.code == "client_account_missing" and "B" in res.message
    assert s1.connects == []
    # 2) 找不到左下角账号按钮（客户端改版）
    btn_js = spec_obj["accounts"]["button_js"]
    p2 = Page({spec_obj["accounts"]["popover_js"]: {"open": False, "names": [], "current": ""},
               btn_js: None, state_js: {"signed": True}})
    res2 = adapter(Session(p2), credential=json.dumps({"username": "B"})).checkin()
    assert res2.result == "failed" and res2.code == "client_account_menu" and "账号按钮" in res2.message
    # 3) 点了目标账号但页面一直没有切过去
    click_b = spec_obj["accounts"]["click_js"].replace("__TARGET__", json.dumps("B", ensure_ascii=False))
    p3 = Page({**menu_evals(spec_obj, current="A"), click_b: {"x": 50, "y": 60}, state_js: {"signed": True}})
    s3 = Session(p3, [])
    res3 = adapter(s3, credential=json.dumps({"username": "B"}),
                   accounts={**spec()["accounts"], "switch_timeout": 0.05}).checkin()
    assert res3.result == "failed" and res3.code == "client_switch_failed" and "没成功" in res3.message
    assert s3.connects                                     # 尝试过重连
    # 4) 账号列表解析异常（太长 / 带换行）不硬切
    p4 = Page({**menu_evals(spec_obj, current="A", names=tuple(str(i) for i in range(12)))})
    res4 = adapter(Session(p4), credential=json.dumps({"username": "B"})).checkin()
    assert res4.result == "failed" and res4.code == "client_account_menu" and "解析异常" in res4.message
    # 5) 当前已经是目标账号：不点账号菜单、不重连
    p5 = Page({**menu_evals(spec_obj, current="B"), state_js: {"signed": True}})
    s5 = Session(p5)
    res5 = adapter(s5, credential=json.dumps({"username": "B"})).checkin()
    assert res5.result == "already" and s5.connects == [] and p5.clicks == []
    assert res5.detail["client_account"] == "verified"


def test_doubao_task_panel_fallback_when_popup_entry_missing():
    spec_obj = spec()
    state_js = spec_obj["state_js"]
    card_js = spec_obj["fallback"]["card_state_js"]
    chat = Page({**menu_evals(spec_obj, current="A"),
                 state_js: {"signed": False, "btn": None, "text": "没有弹窗"}, "__text__": "退出登录"},
                shots=b"chat")
    cards = [{"found": True, "done": False, "btn": {"x": 7, "y": 8}},
             {"found": True, "done": True, "btn": None}]
    panel = Page({card_js: cards}, shots=b"panel")
    session = Session(chat, [panel])
    shots = []
    a = client_adapters.DomClientAdapter(spec_obj, takeover_factory=lambda _: session, sleep=lambda _: None,
                                         evidence=lambda png, action: shots.append(png) or "panel.png")
    res = a.checkin()
    assert res.result == "ok" and res.writes == 1 and "任务面板" in res.message
    assert chat.texts == [["免费用豆包工作"]]
    assert ("at", 7, 8) in panel.clicks
    assert panel.closed == 1 and shots == [b"panel"]        # 留证截图取兜底页面
    assert session.connects and session.connects[0][0] == "agent-explore"


def test_doubao_fallback_after_popup_click_is_unconfirmed():
    spec_obj = spec()
    state_js = spec_obj["state_js"]
    card_js = spec_obj["fallback"]["card_state_js"]
    chat = Page({**menu_evals(spec_obj, current="A"),
                 state_js: [{"signed": False, "btn": {"x": 10, "y": 20}, "text": ""}],
                 "__text__": "退出登录"})
    cards = [{"found": True, "done": True, "btn": None}]
    panel = Page({card_js: cards})
    a = client_adapters.DomClientAdapter(spec_obj, takeover_factory=lambda _: Session(chat, [panel]),
                                         sleep=lambda _: None)
    res = a.checkin()
    assert res.result == "ok" and res.writes == 1 and "兜底" in res.message
    assert ("at", 10, 20) in chat.clicks


def test_doubao_fallback_failures_are_reported_without_pretending():
    spec_obj = spec()
    state_js = spec_obj["state_js"]
    card_js = spec_obj["fallback"]["card_state_js"]
    # 弹窗没有入口 + 任务面板一直找不到卡片
    chat = Page({**menu_evals(spec_obj, current="A"),
                 state_js: {"signed": False, "btn": None, "text": ""}, "__text__": "退出登录"})
    panel = Page({card_js: {"found": False}}, default=False)
    spec_fast = spec(fallback={**spec_obj["fallback"], "card_timeout": 0.05})
    a = client_adapters.DomClientAdapter(spec_fast, takeover_factory=lambda _: Session(chat, [panel]),
                                         sleep=lambda _: None)
    res = a.checkin()
    assert res.result == "failed" and res.code == "client_no_entry"
    assert "任务面板兜底也没成功" in res.message and "没找到" in res.message
    # 账号菜单里没有「免费用豆包工作」入口
    chat2 = Page({**menu_evals(spec_obj, current="A"), state_js: {"signed": False, "btn": None}})
    chat2.click_text = lambda texts: None
    res2 = adapter(Session(chat2)).checkin()
    assert res2.result == "failed" and "找不到「免费用豆包工作」入口" in res2.message
    # 任务面板页面没打开
    chat3 = Page({**menu_evals(spec_obj, current="A"), state_js: {"signed": False, "btn": None}})
    fast = spec(fallback={**spec_obj["fallback"], "target_timeout": 0.05})
    res3 = client_adapters.DomClientAdapter(fast, takeover_factory=lambda _: Session(chat3),
                                            sleep=lambda _: None).checkin()
    assert res3.result == "failed" and "没等到" in res3.message
    # 卡片存在但按钮点完没变化
    chat4 = Page({**menu_evals(spec_obj, current="A"), state_js: {"signed": False, "btn": None}})
    panel4 = Page({card_js: {"found": True, "done": False, "btn": {"x": 1, "y": 2}}})
    res4 = adapter(Session(chat4, [panel4])).checkin()
    assert res4.result == "failed" and res4.code == "client_no_entry" and "任务面板兜底也没成功" in res4.message
