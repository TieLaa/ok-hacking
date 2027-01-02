"""页面分类（Page Registry）—— 页面 → 锚点的**唯一出处**。

为什么要有这一层（2026-11-13 全局方案）：
    之前 30+ 个 handler 各自在内部判断「这是不是我的页面」，判据散落、
    互不知道对方的边界；冲突只能靠 `HANDLERS` 顺序和一条条排除条件消化。
    结果是每撞一次事故就补一条排除（2026-11-13「在公园」正文让事件页
    被跳过、又被当成周末地图，就是典型）。

2026-11-14 阶段 2：从旁路变成**执行路径**。
    `flow._handle_any` 现在是「先分类成 PageID，再按 PageID 路由到
    对应的 handler」；路由到的 handler 跑不到就照旧全量顺序遍历。

    **分类器只当加速器，绝不排除任何 handler** —— 顺序遍历里沉淀了
    踩坑的教训（「共用『下一步/确定』的必须排在专属 handler 之后」），
    丢掉它就等于丢掉那些教训。最坏情况 = 改之前的行为。

    页面 → handler 的对应在 `page_handlers.py`；
    路由的回归门禁在 `tools/check_route.py`（跑真实流程，
    因为 handler 之间有状态，单独跑每个 handler 测不出顺序变化）。

判据约定（和 docs/ENGINEERING.md §3.1 一致）：
- 锚点只用 **UI 词/形态**（整框按钮、黄色边框、整框地点名），
  正文长句不参与判页。
- 一个页面至少有一个独有锚点；没有独有锚点时先不登记。
- 多个页面同时命中时按 `PRIORITY` 取第一个，但把 candidates 一起返回——
  旁路日志会把它打出来，这就是「判据重叠」的可观测入口。

**识别率**（2026-11-14）：
- 实跑存证帧 2785 张，认对 95.5%（`tools/check_pages.py`）
- 人工确认过的回归图 49 张，认对 95.9%
剩下认不出的是过渡态（悬停浮层、剧情开场），本来就没有稳定的页面身份。
"""

import time

from src.tasks.ui import Defs, labels
from src.tasks.training import season

# 页面 ID → 优先级（数字越小越先；和 HANDLERS 的顺序保持同一口径）
#
# 排法原则（2026-11-14 回放修正）：**独有整句标题**的页面排在前面，
# 靠通用关键词认的页面排在后面。
# 反例：技能三选一页的卡片说明里有「得分」（技能效果描述），
# 比赛结算页也按「得分」认 —— 谁在前谁赢。
# 独有标题（整句、只出现在那一页）：
#   请选择1个技能 / 请选择一种加强训练 / 赛前准备 / XX的训练计划 / 请选择1个扭蛋
PRIORITY = {
    # 专注不足弹框排在最前：它叠加在任何页面上，必须先处理
    "stamina_short": 5,
    # 「专注恢复」整页同样是叠加层（盖在大厅 / 训练剧本上），
    # 而且它的三行卡片会被当成竖排三选一 —— 2026-11-15 用户实跑里
    # event_choice 抢走它连点「钻石购买」112 下，所以紧跟弹框。
    "stamina_recover": 6,
    # 注册球员达到上限弹窗：同样叠加在确认编队页上，必须先于 confirm_team 认领。
    "register_limit": 7,
    "game_title": 10,
    "construction": 20,
    # 天赋事件「玩游戏」（降旗千红纱）弹窗同样盖着训练日主界面（背景有「训练」），
    # 和工地同级排在 training_hub / event_choice 之前。
    "game_play": 21,
    "register_player": 25,
    # 雪原「出行建材预选」盖在出行地图上：背景有地点名/零用钱，选中卡后还有黄按钮，
    # 必须排在 result(30)、match_result(65)、weekend_map(66) 之前，避免路由抢走。
    "winter_outing_pick": 28,
    "result": 30,
    # PT 活动积分结算页（「恭喜获得 / 获得活动积分 / 游戏进度 / 活动积分 NNNpt」）：
    # **长期存在的机制**（每次版本更新都有积分兑换），不是冬季一次性页面。
    # 判据要同时有「获得活动积分」+「游戏进度」，但这页还有个「恭喜获得」，
    # 会被 result(30) 命中 —— 必须排在 result 前面，否则路由把它交给
    # handle_result，那儿只会点「下一步」（这页没这按钮）→ 无人推进。
    "pt_points": 29,
    # --- 独有整句标题 ---
    "boost_training": 35,
    "prepare": 40,
    "skill_select": 42,
    "result_page": 45,
    "training_plan": 48,
    "announcement": 49,
    "theme_select": 51,
    "ingredient_select": 52,
    "izumi_question": 53,
    "divination": 53.5,
    "stock_pick": 54,
    "spin_wheel": 56,
    "arcade": 57,
    "manuscript_submit": 58,
    "training_entry": 59,
    "lobby": 61,
    # 全国大赛：玩法目录（赛事入口）→ 关卡列表。都排在 lobby 前，
    # 因为玩法目录页背后还能 OCR 到大厅底栏（2026-11-22 实拍）。
    "national_menu": 60,
    "national_stage_list": 60.5,
    # 活动试炼赛地图：右下角并排「第1章 / 第2章 / 第3章」。
    # 同样排在 lobby 前 —— 这类活动页背后也可能带大厅底栏。
    "activity_map": 60.4,
    # 度假页要在 story_arrow 之前 —— 它也有右下角 ▼，但要点的是主按钮
    "vacation": 62,
    "captain_filter": 63,
    "breath_difficulty": 64,
    # --- 靠通用关键词，排在标题页之后 ---
    "match_result": 65,
    "boost_status": 66,
    "training_subject": 67,
    "event_choice": 68,
    "weekend_map": 66,
    "go_out": 67,
    "restaurant": 70,
    "street": 80,
    "park": 90,
    "park_detail": 91,
    "shop": 100,
    "story_arrow": 120,
    # 钓鱼结算页（成功/大成功 + 小鱼也是鱼/满载而归）：**必须排在 popup 之前**，
    # 否则会被「点击屏幕继续」这行字先归成 popup，交给通用兜底
    # （2026-12-10 14:30 实跑：通用兜底被跨局计数误判，一拍没点就停任务）。
    "fishing_result": 124,
    "popup": 125,
    # 训练日主界面最后：很多页面都有「训练」这个词，必须让专属页面先认
    "training_hub": 140,
    # --- 需要组合判据的（两三个词同时出现才算）---
    "stage_list": 130,
    "confirm_team": 131,
    "equipment": 132,
    "team": 133,
    "note_study": 134,
    "captain": 135,
    "rest_confirm": 136,
}

# 有意的「包含关系」：优先页本身就会包含后者，不是两个页面都判错。
# 这些重叠不报 warning；新出现的、不在表里的重叠才报。
EXPECTED_OVERLAPS = {
    frozenset(("register_player", "result")),
    frozenset(("match_result", "popup")),
    # 钓鱼结算页本身带「点击屏幕继续」，popup 的判据也会命中它。
    frozenset(("fishing_result", "popup")),
    frozenset(("park", "park_detail")),
    # 出行建材预选浮层盖在出行地图上：背景漏出的地点名可能让地图/事件锚点同时命中，
    # 浮层优先级更高，由它先认领处理。
    frozenset(("winter_outing_pick", "weekend_map")),
    frozenset(("winter_outing_pick", "event_choice")),
    # PT 活动积分结算页本身带「恭喜获得」，result 的判据也会命中它。
    # pt_points 优先级更高（29 < 30），由它先认领。
    frozenset(("pt_points", "result")),
}


def only_expected_overlaps(page, candidates):
    """候选里除 `page` 外，是否每一条都在 EXPECTED_OVERLAPS 里。"""
    return all(c == page or frozenset((page, c)) in EXPECTED_OVERLAPS
               for c in candidates)


def _short_place_names(texts, task=None):
    """地图上的整框地点名（允许「公园+」这种带加号的短标签）。"""
    names = labels.WEEKEND_PLACES
    if task is not None and not season.is_winter(task):
        names = tuple(n for n in names if n not in labels.WEEKEND_PLACE_ALIASES)
    return [t for t in texts
            if len(t.name.strip()) <= 4
            and t.name.strip().rstrip("+") in names]


# ---------- 每个页面的锚点 ----------

def _is_captain(task, texts):
    """选队长页：整框「训练核心」。

    必须**整框**：`match_text` 的「整段拼接」兜底会把训练日主界面里
    「…都给我好好训练…」「核心评分提升！」拼成「训练核心」，
    于是主界面被当成选队长页（`handlers/entry.py: handle_captain` 同源判据）。
    """
    return task.exact_text(texts, ("训练核心",)) is not None


def _is_training_entry(task, texts):
    """训练剧本页（大厅 → 训练）：「训练剧本」+ 右下「启程」。

    单看「训练剧本」不够 —— 训练日台词也会提到「训练剧本」。
    """
    if task.match_text(texts, "训练剧本") is None:
        return False
    return task.exact_text(texts, ("启程",)) is not None


def _is_lobby(task, texts):
    """大厅（首页子菜单）：「赛事 / 社团GO / 新人抽奖 / 转一圈 / 冠军之路」。

    新版大厅的「社团GO」有时 OCR 读不到，只靠它会在主界面空转
    （实测 2026-10-26）。
    """
    return task.match_text(texts, ("赛事", "社团GO", "新人抽奖",
                                   "转一圈", "冠军之路")) is not None


def _is_arcade(task, texts):
    """游戏厅（需「强化」里解锁）：标题「请选择一个小游戏 / 幸运小游戏」。"""
    return task.match_text(texts, labels.ARCADE_TITLE) is not None


def _is_stage_list(task, texts):
    """锦标赛对阵图（关卡列表页）：「赛程已完成 / 距离下场比赛 / 挑战中」。

    这一页只有「下一步」和学校名，没有「结算/赛程」这种整词标题，
    旧判据认不出来会被事件 handler 当成竖排选项。
    """
    return task.match_text(texts, labels.STAGE_LIST_MARKS) is not None


def _is_national_menu(task, texts):
    """赛事玩法目录：「玩法目录」标题（大厅 → 赛事 → 全国大赛/挑战赛/圣山）。

    2026-11-22 实拍：标题「玩法目录」+ 四张模式卡。这一页背后还能 OCR 到
    大厅底栏的「训练/赛事」，所以优先级要高于 `lobby`。
    """
    return task.match_text(texts, "玩法目录") is not None


def _is_national_stage_list(task, texts):
    """全国大赛关卡列表：左上「全国大赛」标题 + 右侧「前往挑战 / 对手实力」。

    个人信息页的战绩栏也有「全国大赛」，玩法目录页有模式卡「全国大赛」，
    都没有挑战按钮；用组合判据把这两页排除掉：
      - 全国大赛页（2026-11-22 实拍）：`全国大赛 / 对手实力 46097 /
        奖励预览 / 消耗： / 前往挑战`，左侧竖列关卡 `22-16 / 22-15 …`。
    """
    if task.exact_text(texts, ("全国大赛",)) is None:
        return False
    return task.match_text(texts, ("前往挑战", "对手实力")) is not None


def _is_activity_map(task, texts):
    """活动试炼赛地图：右下角并排「第1章 / 第2章 / 第3章」。

    2026-12-03 实拍：地图页有 `第1关`~`第6关`、星星、倒计时，
    右下角三个章节标签是整框文字（置信度 1.00）；左上角是「第一章」
    （汉字），不会和「第1章」混淆。三个同时命中才算，避免比赛页
    里偶尔出现的「第1章」字样把任务停掉。
    """
    return all(task.exact_text(texts, (f"第{i}章",)) is not None
               for i in (1, 2, 3))


def _is_register_limit(task, texts):
    """注册球员达到上限弹窗：「注册球员达到上限无法开始新的训练」。

    2026-12-16 14:08 实拍：点「开始训练」时弹出，底下「确认编队 / 开始训练」还在；
    不先认它就会被 handle_confirm_team 反复点「开始训练」（连点 12 次）。
    """
    return task.match_text(texts, labels.REGISTER_LIMIT_TEXTS) is not None


def _is_confirm_team(task, texts):
    """确认编队页：整框「确认编队」+「开始训练」。

    「确认编队」单独出现不够 —— 选器材/选笔记页也会出现这个词。
    """
    if task.match_text(texts, "确认编队") is None:
        return False
    return task.match_text(texts, "开始训练") is not None


def _is_equipment(task, texts):
    """选器材页：整框「选择器材」+「自动选择」。"""
    if task.match_text(texts, "选择器材") is None:
        return False
    return task.match_text(texts, "自动选择") is not None


def _is_team(task, texts):
    """选队友页：整框「选择队友」+「队伍能力」。"""
    if task.match_text(texts, "选择队友") is None:
        return False
    return task.match_text(texts, "队伍能力") is not None


def _is_note_study(task, texts):
    """笔记/球星卡「学习」页：「契合度」+「评分」。

    「契合度」是这一页独有的标签（选卡详情弹窗也会弹它，但那一页
    有「选择笔记/选择器材」，被 `handle_note_select`/`handle_equipment` 认领）。
    """
    if task.match_text(texts, "契合度") is None:
        return False
    return task.match_text(texts, "评分") is not None


def _is_theme_select(task, texts):
    """题材选择页：标题「请选择一个题材」。"""
    return task.match_text(texts, "请选择一个题材") is not None


def _is_ingredient_select(task, texts):
    """食材选择页：标题「请选择要使用的食材」。"""
    return task.match_text(texts, "请选择要使用的食材") is not None


def _is_spin_wheel(task, texts):
    """转盘页（钓鱼/做饭）：标题「开始做饭 / 钓鱼啦」+「转一转」。"""
    if task.match_text(texts, labels.WHEEL_TITLES) is None:
        return False
    return task.match_text(texts, "转一") is not None


def _is_izumi_question(task, texts):
    """和泉的问题（对话二选一）：「继续倾听和泉的问题」。"""
    return task.match_text(texts, "继续倾听和泉的问题") is not None


def _is_divination(task, texts):
    """占卜页：标题「占卜时间」（选牌页和结果页共用这一句）。

    选牌页 6 张背面牌没有文字，OCR 只能读到标题；结果页有「中吉 / 确定」。
    两种形态都归 `handle_divination`（用户 2026-12-08 口径）。
    """
    return task.match_text(texts, labels.DIVINATION_TITLE) is not None


def _is_stock_pick(task, texts):
    """选股页（天赋「股神!」）：标题「请选择你要投资的股票」。"""
    return task.match_text(texts, labels.STOCK_PICK_TITLE) is not None


def _is_rest_confirm(task, texts):
    """休息确认框：「休息需要消耗一天」等（`labels.REST_CONFIRM_TEXTS`）。"""
    return task.match_text(texts, labels.REST_CONFIRM_TEXTS) is not None


def _is_manuscript_submit(task, texts):
    """WARD 文档汇报页：标题「WARD文档」+「收集到的idea」。

    不能只认标题 —— 页面底部（y≈0.93）还印着一个装饰用的「WARD文档」，
    只靠标题判会出现只有标题的中间态（`handlers/talent.py` 同源判据）。
    """
    if task.match_text(texts, "WARD文档") is None:
        return False
    return task.match_text(texts, "收集到的idea") is not None


def _is_winter_outing_pick(task, texts):
    """雪原「出行建材预选」三选一浮层：独有横幅/底部提示 + 三座建筑名 + 整词「预选」。

    三座建筑名单独不够（休息室/科目页也有），两条独有提示文案才是这页的身份；
    整词「预选」确保底部按钮已画出来（未淡入时宁可不抢）。
    """
    if task.match_text(texts, labels.WINTER_OUTING_PICK_MARKS) is None:
        return False
    if task.exact_text(texts, labels.BUTTONS["preselect"]) is None:
        return False
    return all(task.match_text(texts, b) is not None
               for b in ("球场", "餐车", "营舍"))


def _is_announcement(task, texts):
    """整页公告：标题「公告」。

    2026-11-10 实机：游戏刚启动时这页盖住全部界面。
    """
    return task.match_text(texts, "公告") is not None


def _is_vacation(task, texts):
    """度假 / 海边合宿页：「海边合宿 / 度假 / 合宿」。

    2026-11-14 路由修正：分类器把这页认成 `story_arrow`（剧情页），
    路由后 `handle_story_arrow` 会抢先，点右下角 ▼ 推进剧情 ——
    但这一页要点的是主按钮（`handle_vacation` 的行为）。
    「合宿」是这一页独有的词，别处不出现。
    """
    if task.match_text(texts, "训练计划") is not None:
        return False
    return task.match_text(texts, labels.VACATION_TEXTS) is not None


def _is_captain_filter(task, texts):
    """选队长的「显示设定 → 筛选」面板：「显示设定」+ 排序维度。

    2026-11-14 实跑：这一页在 20:17:12 掉进 unknown（`handle_captain_filter`
    自己认得出来，但分类器没登记）。
    「显示设定」是这一页独有的标题。
    """
    if task.match_text(texts, "显示设定") is None:
        return False
    return task.match_text(texts, ("稀有度", "位置", "排序", "筛选")) is not None


def _is_training_hub(task, texts):
    """训练日主界面：右下角主按钮写着「训练 / 比赛 / VS / 迎战」。

    判据在 `parsers.main_button_box`（**唯一来源**）：只认右下角那颗主按钮的
    精确位置 + 整词 + 字号。2026-12-28 之前用的是 `main_action` 大区域 +
    包含匹配，那块区域里混着 决定 / MAX / 确定 / 前往比赛 / 六维数字，
    赛前准备页的「前往比赛」会被当成「比赛」→ 误认成休息室
    （全量 6170 帧实测 20 帧；收紧后这 20 帧的顺序遍历赢家一个都没变）。

    2026-11-15 百目鬼「周六加训」：这一页的「训练」在**上一格**
    （`second_button`，平时「休息」的位置），主按钮那一格被「出行」占了。
    实拍 `logs/1115-155619_百目鬼剑/events/1115-160121_handle_go_out.jpg`
    （训练框 1332,548）：只查主按钮会判成 `go_out` → 整个周六加训被点掉。
    按钮上的彩框只是「里面有彩框科目」，不参与识别。
    """
    box = task.main_button_box(texts)
    if box is not None and box.name.strip() in ("VS", "比赛", "训练", "迎战"):
        return True
    second = task.second_button_box(texts)
    return second is not None and second.name.strip() == "训练"


def _is_breath_difficulty(task, texts):
    """憋气难度页：标题「选择憋气难度」。

    2026-11-14 实跑：这一页被认成 `event_choice`（三张卡的形态一样），
    路由先试 event_choice 失败后才落到 `handle_breath_difficulty` ——
    行为对，但分类日志不准，且万一 event_choice 命中就会抢走。
    标题是这一页独有的。
    """
    return task.match_text(texts, "选择憋气难度") is not None


def _is_stamina_short(task, texts):
    """专注不足弹框：「训练所需专注还差 N，是否进行恢复呢？」（2026-12-30 实拍）。

    2026-11-14 实跑（logs/1114-231948_第2局_野上泷）：点「开始训练」时
    专注差 20，弹出这个框。但分类器看到底下的「选择器材 / 自动选择」，
    把这一帧认成 `equipment` —— 路由把 `handle_equipment` 提到最前，
    抢走了本该由 `handle_stamina_short`（顺序表位置 5）处理的弹框，
    于是「点自动选择 → 点开始训练 → 弹框 → 再点自动选择」死循环，
    一天点了 101 下后被看门狗停任务。

    弹框是**叠加在任何页面上的**，所以它的优先级要比所有页面都高。
    """
    return task.match_text(texts, ("专注还差", "是否进行恢复")) is not None


def _is_stamina_recover(task, texts):
    """「专注恢复」整页 + 它的道具详情层（点「使用」后弹出）。

    2026-11-15 用户实跑（v0.1.20，`run.log` 20:13:24）：这一页原来没有登记锚点，
    分类器看到三行卡片就认成 `event_choice` → 路由把 `handle_event_choice`
    提到最前 → 它把「钻石购买」当作竖排三选一的第一个，每秒点一次标题框
    `(656,226)`，连点 112 下，一直到用户手动关窗口。

    判据和 `handlers/stamina.py: in_stamina_recover_page` 同源 —— 那个方法
    现在直接调 `is_page`，两份不会再漂移。
    """
    if task.match_text(texts, labels.STAMINA_RECOVER_MARKS[0]) is not None:
        return True                                     # 标题「专注恢复」
    if task.match_text(texts, labels.STAMINA_ITEM_DETAIL) is not None:
        return True                                     # 详情层「使用道具」
    return (task.match_text(texts, labels.STAMINA_RECOVER_MARKS[1]) is not None
            and task.match_text(texts, "下次恢复") is not None)


def _is_fishing_result(task, texts):
    """钓鱼结算页：「成功/大成功」+ 钓鱼独有文案（小鱼也是鱼 / 满载而归）。

    只看「点击屏幕继续」会把它归成 popup（通用兜底），业务上没有归口；
    这页有专属 handler `handle_fishing_result`，按独有文案认领后点提示推进。
    """
    return task.match_text(texts, labels.FISHING_RESULT_MARKS) is not None


def _is_popup(task, texts):
    """弹层：「点击屏幕继续 / 点击任意区域继续」等纯文本弹窗。

    和 `result_page`（活动结算，有奖励明细）分开 —— 这一页没有明细，
    只是一句提示 + 提示文字。
    """
    return task.match_text(texts, labels.TAP_TO_CONTINUE_HINTS) is not None


def _is_park_detail(task, texts):
    """公园详情页（选了某个项目后）：「前往划船 / 前往野餐」。

    和 `park`（公园首页）分开 —— 详情页上才有「前往XX」。
    冬季雪原选项改名后同样平行替换（前往雾湖泛舟 / 前往雪见便当 / 前往后山鹿道）。
    """
    names = labels.PARK_OPTIONS
    if season.is_winter(task):
        names = names + tuple(labels.PARK_OPTION_ALIASES)
    return task.match_text(texts, tuple(f"前往{x}" for x in names)) is not None


def _is_game_title(task, texts):
    if task.exact_text(texts, (labels.GAME_TITLE_ENTER,)) is None:
        return False
    return task.match_text(texts, labels.GAME_TITLE_MARKS) is not None


def _is_construction(task, texts):
    return (task.match_text(texts, labels.CONSTRUCTION_TITLE) is not None
            and task.exact_text(texts, (labels.CONSTRUCTION_START,)) is not None)


def _is_game_play(task, texts):
    """天赋事件「玩游戏」（降旗千红纱）：标题 + 说明同时出现（2027-01-02 主人口径）。"""
    return (task.match_text(texts, labels.GAME_PLAY_TITLE) is not None
            and task.match_text(texts, labels.GAME_PLAY_HINT) is not None)


def _is_register_player(task, texts):
    """注册球员页：标题「注册球员」+ 流程词（下一步 / 记录笔记 / 编队 / 保存调整）。

    注意：结算页（恭喜获得 / 训练奖励）**也算**这一页 ——
    `handlers/match.py: handle_register_player` 在这一页上读五个位置的评分
    （达标判据），所以它优先于 `handle_result`。分类器要和 handler 一致，
    否则阶段 2 切换分派时会改变行为。
    """
    if task.match_text(texts, "注册球员") is None:
        return False
    return task.match_text(texts, ("下一步", "记录笔记", "编队", "保存调整")) is not None


def _is_training_subject(task, texts):
    """训练科目页：「失败率」+ 右边有个 2~3 字的按钮。

    2026-11-14 回放修正：原来要求 `confirm` 区（右上）整框是「决定」，
    但科目页的「决定」在**最右边**（cx≈0.95），而且 **cy 随选中科目移动**
    （0.34~0.83 都有 —— 右侧是纵向滚动的科目列表，「决定」跟着选中项走），
    所以固定区域框不住它。
    而且 OCR 常把它读成「快定」（实跑帧里 113 帧如此，占 16%）。

    加「快定」到词表是治标 —— OCR 错读会一直变。改成**形态判据**：
    失败率 + 最右边（cx>0.85）有一个 2~3 字的**汉字**框。
    左边（cx≈0.13）那些是队友名（望月/真崎/希雅），也是 2~3 字汉字，
    靠 cx 区分；「Lv.1」「MAX」是等级，靠「只含汉字」排除。
    """
    if task.match_text(texts, "失败率") is None:
        return False
    for t in texts:
        s = t.name.strip()
        if not (2 <= len(s) <= 3):
            continue
        if not all("\u4e00" <= c <= "\u9fff" for c in s):
            continue
        if (t.x + t.width / 2) / task.width <= 0.85:
            continue
        return True
    return False


# 比赛结算页的统计表头：同一函数里两个分支共用，出现 >=2 个才算结算页。
BOX_STATS = ("得分", "篮板", "助攻", "盖帽", "抢断")


def bottom_advance_button(task):
    """底部居中的黄色大按钮（结算/奖励页的「下一步」），返回 (x, y, w, h) 或 None。

    2026-12-08 实拍：结算弹层的「下一步」是白字黄底，OCR 偶尔读不出来；
    「结算」标题也会被读成「十」。按像素找按钮，页面分类和 handler 共用这一处。
    """
    for bx, by, bw, bh in task._yellow_buttons():
        cx = (bx + bw / 2) / task.width
        cy = (by + bh / 2) / task.height
        if 0.35 <= cx <= 0.65 and cy >= 0.75 and bw >= task.width * 0.15:
            return bx, by, bw, bh
    return None


def settlement_reward(task, texts):
    """结算奖励行：「获得 + 零用钱N」+ 底部居中的黄色推进按钮。

    2026-12-08 实拍：这页的「结算」标题会被读成「十」，白字黄底的「下一步」
    也偶尔漏读；这两样失败时仍靠奖励行认出页面并点按钮。
    """
    return (task.exact_text(texts, ("获得",)) is not None
            and task.match_text(texts, "零用钱") is not None
            and bottom_advance_button(task) is not None)


def _bottom_right_skip(task, texts):
    """右下角的整词「跳过」（cx≥0.7、cy≥0.78，实测胜利横幅跳过中心约 0.83, 0.89）。

    右上剧情「跳过」（cy≈0.13）和结算中部偏右的「跳过」（cx≈0.63）都不算。
    """
    for t in texts:
        if t.name.strip() != "跳过":
            continue
        cx = (t.x + t.width / 2) / max(task.width, 1)
        cy = (t.y + t.height / 2) / max(task.height, 1)
        if cx >= 0.7 and cy >= 0.78:
            return t
    return None


def win_banner_skip(task, texts):
    """干净胜利横幅上的右下「跳过」按钮（没有赛前准备标题/赛前按钮残影）。

    为什么排除赛前残影：横幅「跳过」（1600x900 中心约 1331,803）正好叠在赛前页
    「开始比赛」按钮（中心约 1378,805）上方；背景赛前按钮还没退干净时点下去，
    点到的是「开始比赛」。干净横幅才直接点，残影交给 `skip_transition_waiting` 等。
    """
    skip = _bottom_right_skip(task, texts)
    if skip is None:
        return None
    if task.match_text(texts, "赛前准备") is not None:
        return None
    if task.match_text(texts, labels.BUTTONS["skip_match"] + ("前往比赛",)) is not None:
        return None
    return skip


def skip_transition_waiting(task, texts):
    """点过「跳过比赛」后的确认窗内，画面仍是带赛前标题的残影 → 各 handler 让路等待。

    实测（2026-12-28 全量日志）：跳过成功后赛前残影最晚约 3.16s 退净，窗内纯横幅
    一出来（win_banner_skip 非空）立即放行去点，不等窗口结束；真跳不过的局一直停在
    原赛前页（有「赛前准备」），窗口到期后照常降级开赛。
    「支援效果选择」面板、只有「跳过比赛/开始比赛」的中间页、胜利预测「确认」页
    都不是残影，不拦。
    """
    requested_at = getattr(task, "_skip_requested_at", 0.0)
    if not requested_at:
        return False
    seconds = getattr(task, "SKIP_CONFIRM_SECONDS", 3.5)
    if time.monotonic() - requested_at >= seconds:
        return False
    if win_banner_skip(task, texts) is not None:
        return False
    if task.match_text(texts, "赛前准备") is None:
        return False
    return task.match_text(
        texts, labels.BUTTONS["skip_match"] + ("前往比赛",) + labels.BUTTONS["start_match"]
    ) is not None


def _is_match_result(task, texts):
    """比赛结算页：比分大字 + 统计表头 + 奖励弹层。

    2026-11-14 回放：4116 帧里 286 帧属于这一页，原先全部掉进 unknown。
    统计词要**≥2 个**才算 —— 技能三选一页的卡片说明里也出现「得分」
    （技能效果描述），单看一个词会把那一页抢走。

    这一页有三个变体，锚点各不相同：
      - 完整结算：「胜利 26 20」+ 得分/篮板/助攻 统计表
      - 目标达成：「目标达成」+「获得奖励」
      - 胜利结算：「战胜XX学校」+「获得奖励」

    「获得奖励」单独出现**不够** —— 专注恢复页弹出的奖励提示框
    （`获得奖励 | 点击任意区域关闭`）也有这个词，
    会被误判成比赛结算页、进而抢走「专注恢复」的关闭按钮
    （2026-11-14 路由实测发现）。所以要求**同时**有比赛结算的另一样标志：
    比分（「胜利」/「战胜XX学校」）或统计表头。

    「失败」不能用：训练科目页的「失败率 27%」含「失败」
    （docs/shots/2026-10-26-subject-crit.png 就是这样被抢走的）。
    """
    if skip_transition_waiting(task, texts):
        return False
    if win_banner_skip(task, texts) is not None:
        return True
    if task.match_text(texts, "失败率") is not None:
        return False
    # 赛前准备（含胜利预测确认页）不是比赛结算页，「胜利」大字会误命中。
    if task.match_text(texts, "赛前准备") is not None:
        return False
    # 2026-12-08 实拍：结算弹层的「结算」会被读成「十」、「下一步」也偶尔漏读，
    # 但「获得 + 零用钱N」奖励行和底部黄色按钮是稳定的。只认这种组合，
    # 避免商店/正文里的「获得…零用钱」把别的页面抢走。
    if settlement_reward(task, texts):
        return True
    if task.match_text(texts, ("胜利", "失败", "平局", "结算", "目标达成")) is not None:
        return True
    if task.match_text(texts, "获得奖励") is not None:
        # 奖励弹窗要在**同时**有比分或统计表头才算比赛结算：
        # - 专注恢复页的奖励提示框（`获得奖励 | 点击任意区域关闭`）
        # - 注册球员编队页的奖励弹层（`获得奖励：钻石500 | 关闭`）
        # 这两处都只有「获得奖励」，没有比分 → 不能算比赛结算页。
        if task.match_text(texts, "战胜") is not None:
            return True
        stats = [w for w in BOX_STATS
                 if task.match_text(texts, w) is not None]
        return len(stats) >= 2
    stats = [w for w in BOX_STATS
             if task.match_text(texts, w) is not None]
    return len(stats) >= 2


def _is_boost_training(task, texts):
    """加强训练二选一：标题「请选择一种加强训练」。

    这是这一页独有的标题（`handlers/training.py: handle_boost_training`
    的判据），其它页面不会有这句整句。
    """
    return task.match_text(texts, "请选择一种加强训练") is not None


def _is_prepare(task, texts):
    """赛前准备页：标题「赛前准备」+（跳过比赛 / 前往比赛）。

    两个词同时出现才算 —— 单看「跳过比赛」会撞活动赛赛程页。
    「赛前准备 + 胜利 + 确认」（跳过比赛后的战力预测页）也归这一页。
    跳过确认窗内的赛前残影和干净胜利横幅都不算赛前页。
    """
    if skip_transition_waiting(task, texts) or win_banner_skip(task, texts) is not None:
        return False
    if task.match_text(texts, "赛前准备") is None:
        return False
    if task.match_text(texts, ("跳过比赛", "前往比赛")) is not None:
        return True
    return task.exact_text(texts, labels.BUTTONS["confirm"]) is not None


def _is_skill_select(task, texts):
    """技能三选一：标题「请选择1个技能」。

    这一页原来完全没登记（4116 帧里 45 帧，100% 被 event_choice 抢走）。
    「请选择1个技能」是这一页独有的标题。
    """
    return task.match_text(texts, "请选择1个技能") is not None


def _is_result_page(task, texts):
    """活动/打工结算页：「成功！」+「下一步」。

    和 `match_result`（比赛结算）分开：这一页是**地点活动**的结算
    （划船/野餐/打工），没有比分统计，只有「成功！」和奖励。

    2026-11-14 回放修正：原来只认「成功！/成功!」两个词形，
    但 OCR 把「成功」读成过「成动」「茂功」「俄动」（实测 111/16/1/1 次），
    19 帧因此掉进 unknown。改成形态判据：整框 2~3 字，
    含「功」或「动」字（成功 / 感动 / 激动的客人 / 成功）。
    """
    if task.match_text(texts, "下一步") is None:
        return False
    for t in texts:
        s = t.name.strip()
        if not (2 <= len(s) <= 3):
            continue
        if "功" in s or "动" in s:
            return True
    return False


def _is_training_plan(task, texts):
    """训练计划（日历）页：左上角标题「XX的训练计划」。

    必须整框（`plan_title` 区域）：训练日台词「今天的训练计划，我看看」
    也含这四个字，包含匹配会把台词当标题。
    """
    for t in task.texts_in_region(texts, "plan_title"):
        if labels.PLAN_TITLE_RE.match(t.name.strip()):
            return True
    return False


def _is_go_out(task, texts):
    """周末 / 雪原出行首页：右下角**主按钮**写着「出行」。

    和 `weekend_map`（出行地图，整框地点名 ≥2）分开 ——
    2026-11-14 拆分：两者是**两个页面**，之前合并导致 42% 的地图帧
    被当成首页（首页有「出行」，地图没有）。

    2026-12-28：判据从「全页整词出行」收紧成「主按钮格=出行」，和
    `_is_training_hub` 共用 `parsers.main_button_box`（唯一来源）。
    全量 6170 帧实测：含「出行」的 80 帧**全部**落在主按钮格内
    （0 帧「只在别处」），所以收紧零损失，换来的是「台词/文案里出现出行」
    再也不会把页面认成出行首页。

    2026-11-15：百目鬼「周六加训」页主按钮也是「出行」，但**第二格是「训练」**——
    那是训练日入口，不是周末首页（实拍 `logs/1115-155619_百目鬼剑/events/
    1115-160121_handle_go_out.jpg`：训练框 1332,548、出行框 1296,702）。
    """
    if len(_short_place_names(texts, task)) >= 2:
        return False
    box = task.main_button_box(texts)
    if box is None or box.name.strip() != "出行":
        return False
    second = task.second_button_box(texts)
    return second is None or second.name.strip() != "训练"


def _choice_buttons(task, texts):
    """黄色选项按钮：成行、尺寸相近、框内有非数字名字。

    和 `handlers/match.py: handle_event_choice` 的黄框分支同源（阶段 2 合并）。
    只看黄框数量不够：扭蛋详情页的「100」价格也是黄框，训练剧本页的
    「东部大赛」标题卡 + 「启程」按钮也各是一个黄框（2026-11-13 回归集误判）。
    """
    buttons = task._yellow_buttons()
    if len(buttons) < 2:
        return []

    def center(b):
        return b[0] + b[2] / 2, b[1] + b[3] / 2

    def similar(a, b):
        return (max(a[2], b[2]) / max(min(a[2], b[2]), 1) < 2.6
                and max(a[3], b[3]) / max(min(a[3], b[3]), 1) < 2.2)

    row = []
    for b in sorted(buttons, key=lambda b: b[1]):
        group = [b]
        for c in buttons:
            if c is b:
                continue
            if (abs(center(b)[1] - center(c)[1]) < task.height * 0.05
                    and similar(b, c)):
                group.append(c)
        if len(group) > len(row):
            row = group
    if len(row) < 2:
        return []

    names = []
    for bx, by, bw, bh in row:
        inside = [t for t in texts
                  if bx <= (t.x + t.width / 2) <= bx + bw
                  and by <= (t.y + t.height / 2) <= by + bh]
        cand = [t for t in inside
                if 2 <= len(t.name.strip()) <= 12
                and not t.name.strip().isdigit()
                and t.name.strip() not in ("确定", "取消", "关闭", "下一步")]
        if cand:
            names.append(max(cand, key=lambda t: t.height))
    return names if len(names) >= 2 else []


def _has_yellow_choices(task, texts):
    return len(_choice_buttons(task, texts)) >= 2


def _has_centered_choices(task, texts):
    """居中竖排的选项组（`choice_candidates` 一列，中心 0.38~0.62）。

    训练动画页的「训练加成/表情加成」是横向三张，分组后每组只有 1 个；
    周结算页的「控卫/分卫…」是贴边一列，中心 0.26 —— 都被这条排除。

    还要排除「地点内页的属性面板」：公园/餐厅页底部那六行属性
    （投射/弹跳/防守…）也是居中一列的短词，但不是选项。
    """
    group = task.choice_candidates(texts)
    if len(group) < 2 or len(group) > 3:
        return False
    centers = [(t.x + t.width / 2) / task.width for t in group]
    if max(centers) - min(centers) > 0.06:
        return False
    if not 0.38 <= sum(centers) / len(centers) <= 0.62:
        return False
    # 属性面板：六维名 + 数值（分开两个框，数值那列更靠右）。
    if any(any(a in t.name for a in labels.TRAINING_SUBJECTS) for t in group):
        return False
    return True


def _is_boost_status(task, texts):
    """加成状态页：底部列着「表情加成 / 倍率加成 / 属性加成」等增益标签。

    2026-11-14 回放：4116 帧里有 56 帧属于这一页，之前全掉进 unknown，
    被 `handle_event_choice` 兜底认领。它和事件选项页长得像（都在底部属性
    面板上方），但**没有可点选项**。

    只认**这几个固定标签**，不能用「xx加成」泛匹配 ——
    选队长页会显示流派名「扭蛋加成 / 训练加成」，也会被泛匹配命中
    （2026-11-14 实跑 20:17:11 实测：那一帧是选队长页，被认成加成状态页）。
    也不能用泛词「加成」—— 正文里到处是「器材加成-70熟练度」
    「暴击训练的加成」这类效果描述。
    「额外队友」也不能单独当判据：训练核心开局的 tab 栏一直挂着这个词，
    2026-12-03 08:47 实跑因此把选队长页认成这一页，连点屏幕中央 33 拍卡死。
    """
    for t in texts:
        s = t.name.strip()
        if s in ("表情加成", "倍率加成", "Bonus", "Bonus:"):
            return True
        if s.startswith("属性加") and len(s) <= 5:
            return True
    return False


def _is_event_choice(task, texts):
    """事件选项：**成行的黄色选项按钮**（≥2 个），且不是邻居页面。

    2026-11-14 实测：竖排分支（`choice_candidates` 居中一列）会和
    公园/餐厅的属性面板、选股页的卡片列重叠 —— 同一形态在多个页面出现。
    阶段 1 只保留**最可靠**的黄框形态，竖排事件页等阶段 2 再用
    「页面级标题」单独登记。

    排除项都是**页面级强特征**，不是正文词：
    科目页有「失败率」、结算页有「下一步」、首页/内页有「出行」、
    地图有 ≥2 个整框地点名、赛程页有「继续匹配 / 暂时退出」、
    选股页有「请选择你要投资的股票」。
    """
    if not (_has_yellow_choices(task, texts)
            or _has_centered_choices(task, texts)
            or len(task.options_not_paragraph(texts)) >= 2
            or len(task.choice_bars()) >= 2):
        return False
    if task.match_text(texts, "失败率") is not None:
        return False
    if task.match_text(texts, "下一步") is not None:
        return False
    # 「点击屏幕继续」类过场（训练日弹窗 / 结算）：不是选项页。
    # 2026-12-08 1536 OCR 读到更多正文后，训练日弹窗被 event_choice 抢走。
    if task.match_text(texts, labels.TAP_TO_CONTINUE_HINTS) is not None:
        return False
    if task.match_text(texts, "出行") is not None:
        return False
    if task.match_text(texts, ("继续匹配", "暂时退出")) is not None:
        return False
    if task.match_text(texts, labels.STOCK_PICK_TITLE) is not None:
        return False
    if len(_short_place_names(texts, task)) >= 2:
        return False
    # 比赛进行中（2026-12-27 路由回放发现）：比赛画面里有大量「像选项」的东西 ——
    # 中央的球员名（`羽田`/`渐入佳境`）、黄色技能卡（`得分高手`）、底部队容栏
    # （`控卫 羽田 / 分卫 降旗 / 小前 岚山 …`），形态和竖排事件选项一模一样，
    # 于是这一页被认成事件页 → 路由后去点「渐入佳境」这种**球员名/技能卡**，
    # 比赛里点这种东西是错的（该点左下角 ▶▶ 快进）。
    #
    # 排除条件用**比赛 HUD**（`match_hud` = 左下角 快进/倍速/自动·手动 区域）：
    # 只有比赛进行中才渲染「自动/手动」，真正的选项页不会有。
    # 安全核查（2026-12-27，全量 6170 帧）：当前被判成 event_choice 的 286 帧里，
    # 带比赛 HUD 的正好 18 帧，全是比赛进行中的画面（ground truth=choice.jpg），
    # 没有真正的选项页被误伤 → 排除条件精准。
    hud = task.texts_in_region(texts, "match_hud")
    if task.match_text(hud, ("自动", "手动")) is not None:
        return False
    # 编队 / 战术板页（2026-11-14 路由实测发现）：
    # 这一页的「自动编队 / 保存成功 / 评分奖励」是竖排的**面板标签**，
    # 形态和竖排事件选项一样（`choice_candidates` 会把它们当候选），
    # 于是这一页被认成事件页，路由后点了「AN」这种 OCR 碎片。
    # 用**页面级强特征**排除：这几个词只出现在编队页。
    if task.match_text(texts, ("自动编队", "保存调整", "奖励总览",
                               "战术板", "下级奖励")) is not None:
        return False
    # 地点内页的底部按钮（野餐/划船、桌游GM/当服务员）也是居中一列短词，
    # 形态和竖排事件选项一样 —— 用**页面标题**区分（2026-11-14 实测）。
    if _is_park(task, texts) or _is_restaurant(task, texts):
        return False
    # 商店内页（2026-11-16 回归图 `shop-detail-train-effect.png`）：
    # 货架是三列卡片、每张卡下面有价格，`options_not_paragraph` 会当成
    # 两个以上选项 → 被认成事件页。用**商店独有的「上新时间」**排除
    # （扭蛋/游戏厅卡面也有「能力详情」，但都没有这一行）。
    if task.match_text(texts, "上新时间") is not None:
        return False
    if _is_shop(task, texts):
        return False
    return True


def _is_weekend_map(task, texts):
    if task.match_text(texts, "出行") is not None:
        return False
    return len(_short_place_names(texts, task)) >= 2


def _is_training_plan(task, texts):
    """训练计划（日历）页：左上角标题「XX的训练计划」。

    2026-11-14 回放修正：原来用 `labels.PLAN_TITLE_RE` 匹配**整框**，
    但那一页的标题被 OCR 拆成两个框 —— 角色名「真崎」一个框、
    「的训练计划」另一个框（实测 4 张存证帧全是这样），所以整框正则
    永远不中，35 帧全掉进 restaurant（活动格里也写着「当服务员」）。

    改成：plan_title 区域里有「的训练计划」这个框就算。
    区域限定仍要保留 —— 训练日台词「今天的训练计划，我看看」也含这四个字，
    但它不在左上角标题区（`parsers.read_plan_captain` 用同一招）。
    """
    for t in task.texts_in_region(texts, "plan_title"):
        if "的训练计划" in t.name:
            return True
    return False


def _is_restaurant(task, texts):
    """餐厅内页：标题是「在餐厅 / 桌游GM / 当服务员」之一。

    但**详情页**（点开某个打工项）也算餐厅流程 —— 那页有「前往当服务员」，
    同样属于餐厅 handler 的工作范围。

    2026-11-14 回放修正：日历页（训练计划）的活动格里也写着「当服务员」
    「桌游GM」「野餐」—— 32 帧因此被误判成餐厅页。
    排除：训练计划页有自己独有的左上角标题。
    """
    titles = labels.RESTAURANT_TITLE
    if not season.is_winter(task):
        titles = labels.RESTAURANT_TITLE_EASTERN
    if task.exact_text(texts, titles) is not None:
        if _is_training_plan(task, texts):
            return False
        return True
    return task.match_text(texts, ("前往当服务员", "前往桌游GM")) is not None


def _is_street(task, texts):
    """步行街扭蛋页：标题是「请选择1个扭蛋」或「超级扭蛋机」。

    2026-11-14 修正：原来标题含「扭蛋」就行，「扭蛋加成」技能状态说明页
    会被误判成扭蛋页（实跑 11:37:52）。现在只认扭蛋页专有标题。
    """
    if task.match_text(texts, labels.STREET_TITLE) is None:
        return False
    for t in texts:
        name = t.name.strip()
        if any(w in name for w in labels.STREET_TITLE_EXCLUDE):
            return False
    return len(_short_place_names(texts, task)) < 2


def _is_park(task, texts):
    """公园内页：标题含「在公园 / 干点什么好呢 / 野餐」。

    必须**整框**：事件正文里的「在公园打街球」（2026-11-13 事故）
    会命中包含匹配；整框 + 短标签才不会。
    冬季「湖边步道」页的选项是平行改名（后山鹿道/雾湖泛舟/雪见便当），
    标题整句「在湖边步道干点什么好呢?」靠子串命中（短标题 ≤25 字）。
    """
    if task.match_text(texts, "出行") is not None:
        return False
    if len(_short_place_names(texts, task)) >= 2:
        return False
    names = labels.PARK_TITLE
    if season.is_winter(task):
        names = names + (labels.PARK_OPTION_DISPLAY.get("野餐"),)
    for name in names:
        if name and task.exact_text(texts, (name,)) is not None:
            return True
    return any("干点什么好呢" in (t.name or "")
               and len((t.name or "").strip()) <= 25 for t in texts)


def _is_shop(task, texts):
    """商店内页：有「商店」且有「上新时间 / 剩余 / 能力详情」之一。

    商店内页以「商店」为关键（必须有）；「上新时间/剩余/能力详情」是辅助。
    内页独有的「上新时间」优先于背景里的「出行」；没有它才用短词「出行」排除。
    """
    if task.match_text(texts, "干点什么好呢") is not None:
        return False
    if _is_park(task, texts):
        return False
    if task.match_text(texts, "商店") is None:
        return False
    if task.match_text(texts, "上新时间") is not None:
        return True
    if any("出行" in (t.name or "").strip()
           and len((t.name or "").strip()) <= 6 for t in texts):
        return False
    return task.match_text(texts, ("剩余", "能力详情")) is not None


def _is_result(task, texts):
    """结算页：标题含「恭喜获得 / 训练奖励 / 训练评分」等。"""
    if task.match_text(texts, labels.SQUAD_AWARD_MARKS) is not None:
        return True
    return task.match_text(texts, labels.TRAINING_SCORE_MARKS) is not None


def _is_pt_points(task, texts):
    """PT 活动积分结算页（「恭喜获得 / 获得活动积分 / 游戏进度 / 活动积分 NNNpt」）。

    2026-12-30 实跑：这页**没有任何按钮**，靠点「游戏进度」下面那条积分横幅
    推进 —— 点一下积分条会往前滚一格奖励预览（冰岚结晶 → 铲子 → …），
    滚到最后一格才出现右下角「下一步」。旧版没人认领它，机器人退到
    「点最大的非按钮文字」兜底，于是每拍去点积分数字（837,564），
    点了 13 下也只是让数字滚动，页面永远不推进（2026-12-29 22:49、
    12-30 01:48 两局都卡死）。

    判据要**同时**有「获得活动积分」和「游戏进度」：
    - 「获得活动积分」是这页独有的标题（注册球员页的奖励行没有它）；
    - 「游戏进度」是这一栏的标题，普通结算页没有。
    缺一个都不算，避免抢走别的结算页。
    """
    if task.match_text(texts, "获得活动积分") is None:
        return False
    return task.match_text(texts, "游戏进度") is not None


def _is_story_arrow(task, texts):
    """剧情/事件推进页：底部台词条有 12 字以上长中文，且右下角有白色 ▼。

    和 `handlers/entry.py: handle_story_arrow` 同源：光靠像素的 ▼ 太宽
    （几乎每页右下角都有白像素，实测会把 11 张回归图误判成剧情页），
    必须再叠一条「底部台词条里有长中文」。
    """
    if task.match_text(texts, ("失败率", "决定", "休息", "赢得比赛", "VS")) is not None:
        return False
    if len(_short_place_names(texts, task)) >= 2:
        return False
    # 有其它页面的强特征就不是剧情页
    titles = labels.RESTAURANT_TITLE
    if not season.is_winter(task):
        titles = labels.RESTAURANT_TITLE_EASTERN
    if task.exact_text(texts, titles) is not None:
        return False
    if task.match_text(texts, labels.STREET_TITLE) is not None:
        return False
    if task.match_text(texts, "商店") is not None:
        return False
    if task.match_text(texts, "训练剧本") is not None:
        return False
    # 雪原越冬合训导览页：底部也有长说明文字，「下一步」的白字还会落进
    # story_arrow 采样区，误判成剧情页后会连点空白。交给 handle_winter_static。
    if (task.match_text(texts, ("雪原越冬合训", "越终合训", "越冬合训")) is not None
            and task.match_text(texts, labels.BUTTONS["next"]) is not None):
        return False
    # 2026-12-08 实拍：剧本事件「球星卡生效 / 训练等级提升 /
    # 运控训练的等级增加至2」——台词带数字且不足 12 字，下面的长台词判据
    # 会漏掉；「球星卡生效」是这页独有的标签，直接认（右下 ▼ 有时发灰、
    # 像素判据读不到，实测只有 1 个白像素）。
    if task.match_text(texts, "球星卡生效") is not None:
        return True
    if not task.has_story_arrow():
        return False
    x1, y1, x2, y2 = Defs.region("dialog_text")
    for t in texts:
        cx = (t.x + t.width / 2) / task.width
        cy = (t.y + t.height / 2) / task.height
        if not (x1 <= cx <= x2 and y1 <= cy <= y2):
            continue
        s = t.name.strip()
        if len(s) < 12:
            continue
        if any(ch.isdigit() for ch in s) or "/" in s:
            continue
        if any("\u4e00" <= ch <= "\u9fff" for ch in s):
            return True
    return False


_ANCHORS = {
    "winter_outing_pick": _is_winter_outing_pick,
    "game_title": _is_game_title,
    "construction": _is_construction,
    "game_play": _is_game_play,
    "register_player": _is_register_player,
    "training_subject": _is_training_subject,
    "event_choice": _is_event_choice,
    "weekend_map": _is_weekend_map,
    "go_out": _is_go_out,
    "restaurant": _is_restaurant,
    "street": _is_street,
    "park": _is_park,
    "shop": _is_shop,
    "result": _is_result,
    "story_arrow": _is_story_arrow,
    # --- 2026-11-14 补登记（依据 4116 张实跑存证帧回放）---
    "match_result": _is_match_result,
    "boost_status": _is_boost_status,
    "boost_training": _is_boost_training,
    "prepare": _is_prepare,
    "skill_select": _is_skill_select,
    "result_page": _is_result_page,
    "training_plan": _is_training_plan,
    # --- 2026-11-14 补登记（依据 docs/shots 50 张人工确认过的回归图）---
    "captain": _is_captain,
    "training_entry": _is_training_entry,
    "lobby": _is_lobby,
    "arcade": _is_arcade,
    "stage_list": _is_stage_list,
    "national_menu": _is_national_menu,
    "national_stage_list": _is_national_stage_list,
    "activity_map": _is_activity_map,
    "confirm_team": _is_confirm_team,
    "equipment": _is_equipment,
    "team": _is_team,
    "note_study": _is_note_study,
    "theme_select": _is_theme_select,
    "ingredient_select": _is_ingredient_select,
    "spin_wheel": _is_spin_wheel,
    "izumi_question": _is_izumi_question,
    "divination": _is_divination,
    "stock_pick": _is_stock_pick,
    "rest_confirm": _is_rest_confirm,
    "manuscript_submit": _is_manuscript_submit,
    "announcement": _is_announcement,
    "fishing_result": _is_fishing_result,
    "popup": _is_popup,
    "park_detail": _is_park_detail,
    "vacation": _is_vacation,
    "captain_filter": _is_captain_filter,
    "training_hub": _is_training_hub,
    "breath_difficulty": _is_breath_difficulty,
    "stamina_short": _is_stamina_short,
    "stamina_recover": _is_stamina_recover,
    "register_limit": _is_register_limit,
    "pt_points": _is_pt_points,
}


def is_page(task, texts, page):
    """`page` 的锚点判据（`page_signatures` 复用，判据只写一份）。

    2026-11-15：签名表原来自己写「训练计划」裸词，事件选项页正文里
    一句「独一无二的训练计划」就把整页排成日历页 → 事件 handler 让位 →
    全表无人认领 → 兜底点屏幕中央（对话框）→ 3 轮无变化停任务。
    """
    return _ANCHORS[page](task, texts)


def classify_page(task, texts):
    """返回 `(page_id, candidates)`。

    `page_id` 是优先级最高的命中页；没有命中时是 None。
    `candidates` 是**所有**命中的页面（按优先级），用来发现判据重叠。
    """
    hits = [name for name, check in _ANCHORS.items() if check(task, texts)]
    if not hits:
        return None, ()
    hits.sort(key=lambda name: PRIORITY[name])
    return hits[0], tuple(hits)
