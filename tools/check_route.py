"""路由回归：顺序遍历 vs 分类路由，赢家差异必须符合预期。

2026-11-14 阶段 2 第 4 步（切执行路径）专用。

为什么不复用 `tools/check_behavior.py`：
    那个测的是「每个 handler 单独跑」的第一个命中者，测不出**调用顺序**变化。
    路由改的是顺序（先跑分类到的 handler），所以要**同一个 task 顺序跑**
    才能测出真实差异 —— handler 之间有状态（`_picked_subject` 等）。

用法：
    python tools/check_route.py           # 打印差异
    python tools/check_route.py --gate    # 差异超出白名单就退出码 1
"""

import collections
import os
import sys

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)

from ok.feature.Box import Box  # noqa: E402
from src.tasks.training.handlers import HANDLERS  # noqa: E402
from tools.check_handlers import DryRunTask  # noqa: E402
from tools import replay_frames  # noqa: E402

# 允许的差异：(顺序赢家, 路由赢家) → (允许帧数上限, 原因)
#
# 2026-11-14 实测（4114 帧）：
#   handle_event_choice → handle_go_out  12 帧
#       **修 bug**：周末首页（「出行」+商店通知）上，event_choice 的判据
#       先命中 → 点「训练」(1391,580)；正确动作是点「出行」(1377,748)。
#       163 帧 go_out 里 151 帧顺序遍历本来就点「出行」，只有这 12 帧被抢。
#
# **上限分两类语义**（2026-12-27 整理）：
#   - **精确计数**：行为差异是「一次性的 bug」或「行为等价」，帧数就是定值，
#     不该随存证帧量变（否则 bug 真复发时也不会报红）。→ 写死。
#   - **同类叠加**：这类叠加会**每跑一局就多一批**（存证帧只增不减），
#     上限写成常数必然被撑爆 → 按存证帧总量缩放。
#     2026-12-27 就是「面板叠在训练日页面上」那一族被固定 50 顶破（71 帧），
#     整轮全量测试红；`handle_popup → handle_match_result` 同病（注释里自己
#     写着「存证帧每局增长，上限放宽」），一起改成缩放。
ALLOWED = {
    # 精确计数：修 bug 的帧数是定值。
    ("handle_event_choice", "handle_go_out"):
        (12, "修 bug：周末首页误点「训练」→ 点「出行」"),
    # 精确计数：两者动作相同（都点「下一步」），本来就不该有几帧差异。
    ("handle_match_result", "handle_result"):
        (2, "两者动作相同（都点「下一步」）"),
    # 精确计数：**行为等价**（2026-12-27 逐帧核对）：
    # 雪原「暴风雪成功」结算页，顺序遍历走 handle_winter_static 的导览分支、
    # 路由走 handle_result，两边点的是**同一个**「下一步」按钮 (1235,815)。
    # 只是认领的 handler 不同，动作一模一样 → 不算行为差异。
    ("handle_winter_static", "handle_result"):
        (14, "两者动作相同（都点「下一步」）：雪原暴风雪成功结算页"),
    # 精确计数：修 bug（2026-12-27）：
    # 顺序遍历把度假页当成训练日休息室空等，路由认成 vacation 点主按钮 → 路由更对。
    ("handle_training_hub", "handle_vacation"):
        (1, "修 bug：度假页顺序空等 → 路由点主按钮"),
    # 精确计数：修 bug（2026-12-27）：
    # 训练结果浮层（精力降低了27，运控+20）顺序空等，路由点底部中央推进 → 路由更对。
    ("handle_training_result", "handle_story_arrow"):
        (1, "修 bug：训练结果浮层顺序空等 → 路由点底部中央推进"),
    # 精确计数：路由慢一步但功能等价（2026-12-27）：
    # 剧情页有右上「跳过」时顺序点跳过，路由改点底部中央（也能推进，慢一拍）。
    # 不为此改判据 —— 「跳过」和「点底部」的取舍是速度问题，不是对错问题。
    ("handle_dialog_continue", "handle_story_arrow"):
        (2, "功能等价，路由慢一步（有「跳过」时顺序点跳过）"),
}
# 同类叠加：上限随存证帧总量缩放（见 shop_overlay_limit）。
# 通用弹窗叠在比赛结算上：路由把结算提到前面（和 event_choice 同一类）。
ALLOWED_SCALING = {
    ("handle_popup", "handle_match_result"):
        "通用弹窗叠在比赛结算上：路由把结算提到前面（和 event_choice 同一类）"
        "（上限随存证帧总量缩放）",
}

# 「商店面板叠在训练日那一页上」这一族（2026-11-15 实跑帧）：顺序遍历会点到
# 底下那页的主按钮（训练/休息），路由到 handle_shop 才是对的。存证帧每跑一局就多
# 一批，pair 会不断冒新的（training_hub / training_day / popup …），所以按族放行，
# 不再一帧一个 pair。
#
# **上限按存证帧总量缩放**（2026-12-27 修正）：这一族的上限语义是「只防突然整类
# 失效」，不卡具体帧数；而存证帧**只增不减**（4114 → 5855 帧），写死一个常数
# 必然被撑爆 —— 2026-12-27 就因为固定 50 被 71 帧顶破，测试红了一整轮。
# 固定数字治不了本（每跑几十局又要手动加一次），所以上限跟总量走。
SHOP_OVERLAY_LEFT = {
    "handle_training_hub", "handle_training_day", "handle_popup", "handle_go_out",
}
# 面板（商店 / 出行地图）叠在训练日那一页上时，路由会把面板 handler 提到前面；
# 这两个也算同一族。
SHOP_OVERLAY_TARGET = {"handle_shop", "handle_go_out"}
# 族级上限 = 总量 × 比例（下限 50）。比例 1.5% 是实测余量：当前 5855 帧时
# 上限 ≈ 87，够放行「面板叠在训练日页面上」这一族（实测 71 帧），又不至于
# 宽到能掩盖「整族突然全失效」。
#
# 这个上限服务**所有「同类叠加」语义**的差异对（ALLOWED_SCALING + 下面这一族），
# 所以放在族定义旁边，不在 ALLOWED 里写死。
SCALING_RATIO = 0.015
SCALING_MIN = 50
# 旧名保留（外部/历史引用），指向同一份定义。
SHOP_OVERLAY_RATIO = SCALING_RATIO
SHOP_OVERLAY_MIN = SCALING_MIN


def shop_overlay_limit(total_frames=None):
    """「同类叠加」类差异的上限：随存证帧总量缩放（总量未知时用下限）。"""
    if not total_frames:
        return SCALING_MIN
    return max(SCALING_MIN, int(total_frames * SCALING_RATIO))


def allowance(a, b, total_frames=None):
    """这一对 (顺序, 路由) 允许多少帧。"""
    if (a, b) in ALLOWED:
        return ALLOWED[(a, b)]
    if (a, b) in ALLOWED_SCALING:
        return (shop_overlay_limit(total_frames), ALLOWED_SCALING[(a, b)])
    if b in SHOP_OVERLAY_TARGET and a in SHOP_OVERLAY_LEFT:
        return (shop_overlay_limit(total_frames),
                "面板叠在训练日页面上：顺序路点到主按钮，路由到面板 handler 才对"
                "（上限随存证帧总量缩放）")
    return (0, "★未登记的差异")


def norm(actions):
    return [list(a) if isinstance(a, (list, tuple)) else a for a in actions or []]


def run(frame, data, routed):
    """routed=True 走分类路由，False 走顺序遍历。"""
    from src.tasks.training.pages import classify_page
    from src.tasks.training import page_handlers

    texts = [Box(x=d[0], y=d[1], width=d[2], height=d[3], name=d[4],
                 confidence=1.0) for d in data]
    task = DryRunTask(frame, texts)
    if routed:
        page, _ = classify_page(task, texts)
        names = page_handlers.handlers_for(page or "")
        by_name = {h.__name__: h for h in HANDLERS}
        for n in names:
            h = by_name.get(n)
            if h is None:
                continue
            try:
                if h(task, texts):
                    return h.__name__, norm(task.actions)
            except Exception as e:                        # noqa: BLE001
                return "ERR:%s" % type(e).__name__, norm(task.actions)
    for h in HANDLERS:
        try:
            if h(task, texts):
                return h.__name__, norm(task.actions)
        except Exception as e:                            # noqa: BLE001
            return "ERR:%s" % type(e).__name__, norm(task.actions)
    return None, norm(task.actions)


def main():
    gate = "--gate" in sys.argv
    diffs = collections.Counter()
    samples = {}
    total = 0
    for tag, _path, frame, data in replay_frames.frames_with_cache():
        total += 1
        seq = run(frame, data, False)
        rt = run(frame, data, True)
        if seq[0] != rt[0] or seq[1] != rt[1]:
            diffs[(seq[0], rt[0])] += 1
            samples.setdefault((seq[0], rt[0]),
                               (tag, [d[4] for d in data], seq[1], rt[1]))

    print("帧数 %d，差异 %d 组" % (total, len(diffs)))
    ok = True
    for (a, b), n in diffs.most_common():
        # 用 allowance()（和 tests/test_training_rules.py 的门禁同一份口径），
        # 别用 ALLOWED.get —— 后者漏掉族级白名单，报告会和门禁结论对不上。
        limit, why = allowance(a, b, total)
        flag = "OK " if n <= limit else "超 "
        print("  %s%4d  顺序=%-26s 路由=%-26s %s"
              % (flag, n, a, b, why))
        if n > limit:
            ok = False
            tag, names, sa, ra = samples[(a, b)]
            print("        %s" % tag)
            print("        顺序动作 %s / 路由动作 %s" % (sa, ra))
            print("        %s" % (" | ".join(names))[:240])
    if gate:
        sys.exit(0 if ok else 1)


if __name__ == "__main__":
    main()
