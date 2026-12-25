"""首次启动种子数据：示例账号、任务、抽奖活动。真实账号在面板里自行添加。

示例账号用的是演示凭据（Mock），用来走通签到 → 积分 → 过期 → 通知整条链路，名字里带"演示"。
已实装真实签到的平台（Trae、WorkBuddy、Qoder、百度搭子、豆包、有道 LobsterAI、智谱清言、MiniMax、CodeArts）不放示例，
免得和真账号混淆。老库里早期种子放过的示例账号由 retire_demos 补上显式的演示标记，照旧当演示跑。

AICTRL_SEED=0 可关闭（测试用）。
"""
from __future__ import annotations

import json

from . import config, db, security

SAMPLES = [
    # 已实装真实签到的平台不再放示例账号；老库里的示例由 retire_demos 补 mock 标记
]
# 早期版本给这些平台放过示例账号；它们接了真实适配器之后不再放。平台、别名、凭据都原样没动过的才算
_RETIRED = [
    ("codearts", "CodeArts-演示", {"points": 80, "signin_points": 15, "expire_in_days": 2, "expire_points": 30, "streak_days": 3}),
    ("doubao", "豆包-演示", {"points": 120, "signin_points": 10, "expire_in_days": 5, "expire_points": 50, "streak_days": 7}),
    ("zhipu", "智谱清言-演示", {"points": 300, "signin_points": 8, "expire_in_days": 20, "expire_points": 100, "streak_days": 12}),
    ("minimax", "MiniMax-演示", {"points": 200, "signin_points": 5, "expire_in_days": 45, "expire_points": 0, "streak_days": 1}),
]
_DEMO_LOTTERY = [{"name": "谢谢参与", "weight": 60}, {"name": "+5 积分", "weight": 30}, {"name": "+20 积分", "weight": 10}]
# 平台真实抽奖（适配器提供 lottery_status / draw）：有对应平台账号时自动建一条配置，奖池由平台实时提供
_PLATFORM_LOTTERIES = (
    ("badazi", "百度搭子积分抽奖", 0),
)
# 出厂默认任务「每日全平台签到」的动作：签到完紧接着把平台给的每日免费抽奖抽掉（每个活动每天一次，幂等靠 action_records）
DEFAULT_CHECKIN_ACTIONS = [{"platform": "all", "action": "checkin"}]
DAILY_LOTTERY_ACTION = {"platform": "all", "action": "lottery"}
# 小浣熊每日任务：有小浣熊账号时自动建一条单独的定时任务（排在 08:00 全平台签到之后，每日积分先说已到账）
XHX_DAILY_ACTION = {"platform": "xiaohuanxiong", "action": "xhx_tasks"}
XHX_DAILY_TASK = {"name": "小浣熊每日任务", "cron": "25 8 * * *"}


def ensure_platform_lotteries() -> list[int]:
    """给已有真实账号的平台补齐平台抽奖配置（幂等，只补缺失的）。返回新建的活动 id。

    lotteries 是全平台共享配置（已移出 OWNED_TABLES），这里建的行 owner_id 恒为 0（全局）。
    """
    created = []
    now = db.now()
    for platform, name, cost in _PLATFORM_LOTTERIES:
        if not db.one("SELECT 1 FROM accounts WHERE platform = ? LIMIT 1", (platform,)):
            continue
        if db.one("SELECT 1 FROM lotteries WHERE platform = ? AND name = ? LIMIT 1", (platform, name)):
            continue
        created.append(db.insert("lotteries", {
            "platform": platform, "name": name, "cost_points": cost, "enabled": 1,
            "prizes": "[]", "created_at": now}))
    return created


def ensure_daily_lottery() -> list[int]:
    """给仍保持出厂形状的「每日全平台签到」任务补上抽奖动作（幂等，只补缺失的）。

    抽奖（runner 的 lottery 动作）只消耗平台的免费次数、不扣本地积分，靠 action_records 保证一天一次；
    已有库在 2026-12-23 之前建的默认任务只有 checkin，升级后不重启面板也要能自动抽，所以启动时在这里补。
    只在真的有可用的平台抽奖活动（enabled=1 且该平台还有未删除账号）时才补，没有活动的库不凭空多一个动作；
    用户改过动作列表的任务（删了 / 加了别的动作）保持原样，不动。
    """
    if not db.one("SELECT 1 FROM lotteries l JOIN accounts a ON a.platform = l.platform "
                  "AND a.deleted_at IS NULL WHERE l.enabled = 1 LIMIT 1"):
        return []
    changed = []
    for row in db.all("SELECT id, adapter_actions FROM tasks WHERE enabled = 1 ORDER BY id"):
        actions = db.loads(row["adapter_actions"], [])
        if actions != DEFAULT_CHECKIN_ACTIONS or DAILY_LOTTERY_ACTION in actions:
            continue
        db.update("tasks", row["id"], {"adapter_actions": json.dumps(
            [*actions, DAILY_LOTTERY_ACTION], ensure_ascii=False)})
        changed.append(row["id"])
    return changed


def ensure_xhx_daily_task() -> list[int]:
    """有小浣熊账号时自动建「小浣熊每日任务」定时任务：每日积分 + 社区打卡自动部分 + 新人任务/余额核对。

    幂等：已有任何启用中的任务带 xhx_tasks 动作就不再建；没有小浣熊账号的库不凭空多一个任务。
    返回新建的任务 id。
    """
    if not db.one("SELECT 1 FROM accounts WHERE platform = 'xiaohuanxiong' AND deleted_at IS NULL LIMIT 1"):
        return []
    for row in db.all("SELECT id, adapter_actions FROM tasks WHERE enabled = 1"):
        actions = db.loads(row["adapter_actions"], [])
        if any(isinstance(x, dict) and x.get("action") == "xhx_tasks" for x in actions):
            return []
    task_id = db.insert("tasks", {"name": XHX_DAILY_TASK["name"], "cron": XHX_DAILY_TASK["cron"], "enabled": 1,
                                  "adapter_actions": json.dumps([XHX_DAILY_ACTION], ensure_ascii=False),
                                  "created_at": db.now()})
    return [int(task_id)]


def retire_demos() -> int:
    """平台接了真实适配器之后，隐式的演示凭据不再被当成演示（真实平台必须显式写 "mock": true）。

    老库里早期种子写入的示例账号补上这个标记，免得升级后它们每天报"凭据不可用"。
    判定按**凭据形状**而不是别名：用户改过显示名、改过平台（比如把 CodeArts 演示账号改成 Trae）
    的仍应继续当演示跑；凭据里的数被改过、或已经是真实凭据（含 token / cookie）的不动。
    这些演示字段（points / signin_points / expire_* / streak_days）不会被真实适配器读取，
    所以按整份 JSON 与已知示例完全相等来判定，不会误伤真凭据。返回改了几条。
    """
    samples = [sample for _platform, _alias, sample in (*_RETIRED, *SAMPLES)]
    changed = 0
    for row in db.all("SELECT id, credential_ref FROM accounts"):
        try:
            cred = json.loads(security.decrypt(row["credential_ref"]) or "")
        except ValueError:
            continue
        if not isinstance(cred, dict) or cred.get("mock") is True:
            continue
        body = {key: value for key, value in cred.items() if key != "mock"}
        if body in samples:
            db.update("accounts", row["id"], {"credential_ref": security.encrypt(
                json.dumps({**cred, "mock": True}, ensure_ascii=False))})
            changed += 1
    return changed


def _seed_owner() -> int | None:
    """出厂数据（示例账号 / 默认任务）该归谁。

    single 模式下 0 就是唯一归属，行为与历史完全一致。multi 模式下 accounts / tasks 都是
    按 owner 隔离的用户资源，写出厂数据只能归「第一个启用的管理员」——还没有管理员就返回
    None，这一轮不写：seed 的门槛是「库里一条账号都没有」，管理员建好、还没加账号时下次
    启动仍会进来补。（归 0 的结果是谁都看不见、调度器却每天照跑，那才是真正的坏数据。）
    """
    if config.AUTH_MODE != "multi":
        return 0
    row = db.one("SELECT id FROM users WHERE role = 'admin' AND disabled = 0 ORDER BY id LIMIT 1")
    return int(row["id"]) if row else None


def seed() -> None:
    """首次启动的出厂数据：示例账号、默认任务、演示抽奖。已有账号则不重复写入。

    归属口径（见 docs/superpowers/specs/2026-12-25-orphan-owner-core-design.md）：
    - lotteries 是全平台共享配置（不在 OWNED_TABLES 里），恒为 owner 0，对所有用户一致；
    - accounts / tasks 是用户自己的资源，不是设备配置：single 归 0，multi 归第一个管理员，
      没有管理员就整块跳过。两处原生 INSERT 都显式写 owner_id——启动线程没有请求作用域，
      交给 db 层补的话会落默认值 0。
    """
    if db.scalar("SELECT COUNT(*) FROM accounts"):
        return
    owner = _seed_owner()
    now = db.now()
    with db.tx() as c:
        if owner is not None:
            for platform, alias, cred in SAMPLES:
                c.execute("INSERT INTO accounts (platform, alias, status, credential_ref, credential_issued_at, "
                          "created_at, owner_id) VALUES (?,?,?,?,?,?,?)",
                          (platform, alias, "active", json.dumps(cred, ensure_ascii=False), now, now, owner))
            for name, cron, actions in (
                ("每日全平台签到", config.DEFAULT_MORNING_CRON,
                 [*DEFAULT_CHECKIN_ACTIONS, DAILY_LOTTERY_ACTION]),
                ("午间补跑 + 过期检查", config.DEFAULT_MAKEUP_CRON,
                 [{"platform": "all", "action": "checkin"}, {"platform": "all", "action": "expire_check"}]),
            ):
                c.execute("INSERT INTO tasks (name, cron, enabled, adapter_actions, created_at, owner_id) "
                          "VALUES (?,?,1,?,?,?)",
                          (name, cron, json.dumps(actions, ensure_ascii=False), now, owner))
        # 演示抽奖挂在没有真实适配器的平台上（CodeArts 接入真实适配器后换到 ima）：只用于演示/测试
        c.execute("INSERT INTO lotteries (platform, name, cost_points, enabled, prizes, created_at) VALUES (?,?,?,?,?,?)",
                  ("ima", "ima 每日抽奖", 10, 1, json.dumps(_DEMO_LOTTERY, ensure_ascii=False), now))
