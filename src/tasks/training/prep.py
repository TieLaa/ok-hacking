"""准备页两模式（自动选择 / 半自动）的决策层。

只做**判断**，不点击；点击仍由 `handlers/entry.py` 的三个 handler 执行。
这样模式规则只有一份，三个页面不会各写一遍。

2026-12-14 用户口径：删除「预配置」占位模式；旧存档里的「预配置」
由 `_ALIASES` 回落到自动选择。

2026-12-27 用户口径：半自动下槽位填满后**不要立刻**点「下一步」——
用户反馈太快、来不及反悔。改成「填满 → 等 `prep.full_confirm_seconds`
秒 → 才点下一步」；这段时间里用户改选（槽位又空了）就作废重来。
时长放在 `strategy/params.json`（内部参数，玩家改不了）。

状态机（都记在 `task._prep_wait` 这一个字典里）：

    有空位 ──wait──▶ 等用户来填
        │ 用户填满
        ▼
    已填满 ──confirm──▶ 等确认期（改选就作废重来）
        │ 期满
        ▼
      next ──▶ 点「下一步」

`decide()` 是唯一的决策入口；半自动分支自己管确认期计时（`semi_decide`）。
"""

import time

from src.tasks.training import params

MODE_AUTO = "自动选择"
MODE_SEMI = "半自动"
MODES = (MODE_AUTO, MODE_SEMI)
KEY = "准备页模式"

# 旧叫法（用户早期口径）→ 新选项
_ALIASES = {"全自动": MODE_AUTO, "预配置": MODE_AUTO}

PAGE_LABELS = {
    "team": "选择队友",
    "note": "选择笔记",
    "equipment": "选择器材",
}

WAIT_HEARTBEAT_SECONDS = 30

# 等待态的两个阶段（记在 `task._prep_wait` 的同一个字典里）：
#   PHASE_WAIT    有空位，等用户来填；
#   PHASE_CONFIRM 填满了，等确认期过去再推进（用户改选就作废重来）。
PHASE_WAIT = "wait"
PHASE_CONFIRM = "confirm"

# 确认期里要**连续几拍**读到空位才认定「用户真的改选了」。
#
# 为什么不能一帧就作废（2026-12-27 复查）：`prep_slots` 是图像判据，
# 卡片高亮时某一帧可能没认出 `+`（`prep_slots.py` 自己的注释：
# 「黄色是当前待选高亮，空/满都可能黄」）。单帧抖动就把用户的确认期
# 废掉 = 脚本永远等不满 3 秒，主人填得越慢越容易踩到。
EMPTY_CONFIRM_FRAMES = 2


def _now():
    """当前时刻（秒）。测试可替换成假时钟。"""
    return time.time()


def _confirm_seconds():
    """填满后的确认期时长（秒）；0 = 不等，填满立刻推进（旧行为）。"""
    return float(params.prep.full_confirm_seconds)


def mode(task):
    """当前准备页模式；配置缺失/非法一律回落到自动选择。"""
    if getattr(task, "config", None) is None:
        return MODE_AUTO
    # 写成 `task.config.get("准备页模式")` 是为了过 check_handlers 的配置门禁；
    # 其它地方写回时用 `prep.KEY`，两处必须保持一致。
    value = (task.config.get("准备页模式") or MODE_AUTO).strip()
    value = _ALIASES.get(value, value)
    return value if value in MODES else MODE_AUTO


def page_label(page):
    return PAGE_LABELS.get(page, page)


def is_first_round(task):
    """本 run 的第一局。`run_rounds` 在每局开头写 `_round_no`（从 1 开始）。"""
    return int(getattr(task, "_round_no", 0) or 0) <= 1


def decide(task, page, empty):
    """返回 `auto` / `next` / `wait` / `confirm`。

    `empty`：每个槽位是否为空（True=空）；`None` = 没识别出状态。
    """
    any_empty = True if empty is None else any(empty)
    full = empty is not None and not any_empty

    # MCP / CLI：不等待；空→自动选择，满→下一步；状态未知按空处理
    if getattr(task, "mcp_driven", False):
        return "next" if full else "auto"

    current = mode(task)
    if current == MODE_SEMI:
        return semi_decide(task, page, empty)

    # 自动选择：
    # 第一局保持现状，始终点自动选择；后续局满了才直接下一步。
    if is_first_round(task):
        return "auto"
    return "next" if full else "auto"


def semi_decide(task, page, empty):
    """半自动的决策（自己管确认期计时）。

    返回 `wait` / `confirm` / `next`：
      - 有空位（或状态读不到）→ `wait`：等用户来填；
      - 填满了 → `confirm`：进入确认期，等满 `prep.full_confirm_seconds` 秒；
      - 确认期走完 → `next`：可以点下一步了。

    确认期里用户改选（槽位又空了）→ 回到 `wait`，**计时作废**；
    重新填满时重新计时（这次填满是新的决定，不该沿用旧的计时）。

    **「有空位」要连续两拍才算数**（`EMPTY_CONFIRM_FRAMES`）：`prep_slots`
    是图像判据，卡片高亮时某一帧可能没认出 `+`（`prep_slots.py` 注释：
    「黄色是当前待选高亮，空/满都可能黄」）——单帧抖动不该把用户的
    确认期作废。要连续两拍都读到空位，才认定用户真的改选了。

    确认期 **只在半自动下生效**：自动选择照旧（点了「自动选择」就是定了）。
    """
    if empty is None:
        # 状态读不到（没有帧）→ **不算**改选（读不到 ≠ 读出空位），
        # 也不能推进。确认期照旧计时（还不满就是 confirm）。
        return _hold(task, page)
    full = not any(empty)
    if not full:
        # 读到空位：连续两拍才认定用户改选（`_cancel_confirm` 负责防抖）。
        # 没到两拍 → 确认期继续，返回 confirm（这一拍不点）。
        if _cancel_confirm(task, page):
            return "wait"
        return _hold(task, page)
    seconds = _confirm_seconds()
    if seconds <= 0:
        return "next"
    state = getattr(task, "_prep_wait", None)
    if (state is None or state.get("page") != page
            or state.get("phase") != PHASE_CONFIRM):
        # 第一次看到填满 → 起计时（可能刚离开等待态，也可能换了一页）。
        start_confirm(task, page)
        return "confirm"
    # 又读到填满 → 「连续空位」的计数作废（刚才那一帧是抖动，不是改选）。
    state["empty_ticks"] = 0
    if _now() - state.get("full_since", 0.0) >= seconds:
        return "next"
    return "confirm"


def _hold(task, page):
    """状态读不到 / 空位还没数够 → 保持当前阶段，别推进。

    已经在确认期 → 继续等（返回 `confirm`，这一拍不点）；
    不在确认期 → 继续等用户填（返回 `wait`）。
    """
    state = getattr(task, "_prep_wait", None)
    if state is not None and state.get("page") == page \
            and state.get("phase") == PHASE_CONFIRM:
        return "confirm"
    return "wait"


def _cancel_confirm(task, page):
    """确认期里连续读到空位 → 计时作废（退回「等用户填」）。

    只有**连续两拍**都读到空位才作废（`EMPTY_CONFIRM_FRAMES`）：
    单帧读不到 `+` 只是图像抖动，不能当作用户改选了。

    返回 True = 这次真的作废了（调用方可以打日志）。
    """
    state = getattr(task, "_prep_wait", None)
    if state is None or state.get("page") != page:
        return False
    if state.get("phase") != PHASE_CONFIRM:
        return False
    seen = state.get("empty_ticks", 0) + 1
    state["empty_ticks"] = seen
    if seen < EMPTY_CONFIRM_FRAMES:
        # 还不够数：先记着，计时不动。
        task.log_debug(f"准备页：{page_label(page)} 读到空位（{seen}/"
                       f"{EMPTY_CONFIRM_FRAMES} 拍），确认期先不动")
        return False
    state["phase"] = PHASE_WAIT
    state["full_since"] = None
    state["empty_ticks"] = 0
    state["since"] = _now()
    state["last_log"] = state["since"]
    _set_hint(task, page, "又有空位，取消推进")
    task.log_info(f"准备页：{page_label(page)} 又有空位 → 取消推进，继续等你选")
    return True


def start_confirm(task, page):
    """槽位填满 → 进入确认期（`prep.full_confirm_seconds` 秒后才推进）。

    从「等用户填」切进来时打一条日志；确认期内因为识别抖动重新计时
    只记 debug（避免刷屏）。
    """
    now = _now()
    state = getattr(task, "_prep_wait", None)
    fresh = state is None or state.get("page") != page
    if fresh:
        state = {"page": page, "since": now, "last_log": now}
        task._prep_wait = state
    was_confirm = state.get("phase") == PHASE_CONFIRM
    state["phase"] = PHASE_CONFIRM
    state["full_since"] = now
    state["last_log"] = now
    state["empty_ticks"] = 0
    seconds = _confirm_seconds()
    _set_hint(task, page, f"已填满，{seconds:g} 秒后推进")
    if fresh or not was_confirm:
        task.log_info(f"准备页：{page_label(page)} 已填满 → 等 {seconds:g} 秒后推进"
                      "（这段时间里改选就取消）")
    else:
        task.log_debug(f"准备页：{page_label(page)} 重新计时（确认期 {seconds:g} 秒）")
    return state


def _set_hint(task, page, hint=""):
    """写监控页的准备页状态。

    `info["prep_wait"]` = 页面名（监控页据此显示「等待用户：选择笔记」），
    `info["prep_hint"]` = 更具体的一句（例：已填满，即将推进）。
    """
    info = getattr(task, "info", None)
    if isinstance(info, dict):
        info["prep_wait"] = page_label(page)
        info["prep_hint"] = hint


def begin_wait(task, page, detail=""):
    """进入等待态（同一页同一阶段重复调用不重复打日志）。

    **不在这里作废确认期**：确认期的计时作废由 `_cancel_confirm` 负责
    （它有「连续两拍读到空位」的防抖，单帧抖动不该废掉用户的确认期）。
    本方法只负责「把状态摆成等待的样子」：
      - 没有状态 / 换了一页 → 新建等待态；
      - 已经是等待态 → 只刷新提示；
      - 正在确认期 → **原样保留**（计时继续，空位计数交给 `_cancel_confirm`）。
    """
    state = getattr(task, "_prep_wait", None)
    now = _now()
    if state is not None and state.get("page") == page:
        if state.get("phase") == PHASE_CONFIRM:
            # 确认期还没被 `_cancel_confirm` 作废 → 计时不动。
            return state
        _set_hint(task, page, "等你填")
        return state
    state = {"page": page, "phase": PHASE_WAIT, "since": now, "last_log": now,
             "full_since": None, "empty_ticks": 0}
    task._prep_wait = state
    _set_hint(task, page, "等你填")
    task.log_info(f"准备页：有空位 → 等待用户（{page_label(page)}{detail}）",
                  notify=True)
    return state


def clear_wait(task):
    """退出等待态；返回之前等待的页面（没在等返回 None）。"""
    state = getattr(task, "_prep_wait", None)
    if state is None:
        return None
    task._prep_wait = None
    info = getattr(task, "info", None)
    if isinstance(info, dict):
        info.pop("prep_wait", None)
        info.pop("prep_hint", None)
    return state.get("page")


def waiting_page(task):
    state = getattr(task, "_prep_wait", None)
    return state.get("page") if state else None


def waiting_phase(task):
    """当前等待态的阶段（`PHASE_WAIT` / `PHASE_CONFIRM`；没在等返回 None）。"""
    state = getattr(task, "_prep_wait", None)
    return state.get("phase") if state else None


def wait_heartbeat(task, now=None):
    """等待超过 30 秒写一行心跳，避免看起来像死机。测试可传 now。"""
    state = getattr(task, "_prep_wait", None)
    if state is None:
        return False
    now = _now() if now is None else now
    if now - state.get("last_log", state["since"]) < WAIT_HEARTBEAT_SECONDS:
        return False
    state["last_log"] = now
    minutes = int((now - state["since"]) // 60)
    if state.get("phase") == PHASE_CONFIRM:
        task.log_info(f"准备页：{page_label(state['page'])} 已填满，仍在等确认"
                      f"（已 {minutes} 分钟）")
    else:
        task.log_info(f"准备页：仍在等待用户（{page_label(state['page'])}，已 {minutes} 分钟）")
    return True
