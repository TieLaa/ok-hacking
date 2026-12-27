"""页面签名（Page Signature）—— 页面**特征片段**的集中声明处。

阶段 2 之前，每个 handler 自己在开头写一串「我不是这个页面」的排除条件：

    # handle_event_choice 里就有 20 个词
    if self.match_text(texts, "失败率") is not None: return False
    if self.match_text(texts, ("上新时间", "能力详情")) is not None: return False
    ...

这些条件其实是**别的页面的签名**。散在 30+ 个 handler 里，谁改了都会互相影响，
每撞一次事故就再补一条（2026-11-13「在公园」正文那一次就是）。

这一模块把「某个页面的特征词」集中声明一次：

    SIGNATURES = {
        "shop": (("上新时间",), ("能力详情",), ("剩余",)),
        ...
    }

用法（handler 里一行）：

    if self.page_is_other(texts, "event_choice"):
        return False

`page_is_other(page)` = 「这一帧命中了**除 page 以外**某个页面的签名」。
于是「排除邻居」变成「声明自己」，互斥关系只存在这一张表里。

**和 `pages.py` 的分工**（2026-11-14 阶段 2 明确）：

| 表 | 回答的问题 | 判据宽严 | 用在哪 |
|---|---|---|---|
| `pages.py` | 「这一帧**是什么**页面」 | **严**：要能独立认出这个页面 | 页面分类器（旁路 → 将来切执行路径）|
| 本表 | 「这一帧**有哪些**特征」 | **宽**：只要像这个页面就排除 | handler 的排除条件 |

所以同一页面的判据**两处不完全一样是正常的**，例如：
- `pages.py` 的 `shop` 要求「商店」+「上新时间/剩余/能力详情」才算商店页；
  本表的 `shop` 只要看到「能力详情」就算有商店特征 ——
  技能三选一页也有「能力详情」，认页时不能算商店，但排除时宁可多排。
- `pages.py` 的 `training_subject` 用形态判据（失败率 + 最右边的汉字按钮），
  因为 OCR 会把「决定」读成「快定」；本表用整框「决定」——
  排除时宁可漏排也不能误排。

**语义**：
- 一个片段 = 若干个**组**，组之间是**或**（任一组命中就算这个片段）；
- 一组内部是**且**（组里的词必须同时出现）；
- 词可以是：
  - 字符串 → 包含匹配（「上新时间」这种不会出现在正文里的词）；
  - `Exact("词")` → **整框**（「决定」「训练核心」这种正文里也会出现的词；
    2026-10-27 事故：事件页正文「成功后，决定通过广播站平台支持球队。」
    里有「决定」，包含匹配会把事件页判成科目页 → 事件选项没人认领）；
  - `Places()` → 整框地点名 ≥2 个（周末地图页）；
  - `MainAction("VS", ...)` → 右下角主按钮区域（训练日主界面 / 比赛开场页）。
"""

from src.tasks.training import pages as page_registry
from src.tasks.ui import labels


class Exact:
    """标记一个签名词必须**整框**匹配（正文里出现不算）。

    2026-10-27 事故：事件页正文「成功后，决定通过广播站平台支持球队。」里有
    「决定」，包含匹配会把事件页判成训练科目页 → 事件选项没人认领 →
    兜底点屏幕中央 → 3 次没反应 → 卡死停止（docs/shots/2026-10-27-broadcast-event.png）。
    """

    __slots__ = ("value",)

    def __init__(self, value):
        self.value = value


class Places:
    """标记一个签名靠「整框地点名 ≥2 个」判定（周末地图页）。

    地图上有「公园/餐厅/游戏厅/步行街」等整框地点名；正文里提到地名不算
    （2026-10-26 卡死：周末首页台词「告诉她公园的草坪是假的」把首页判成地图，
    于是反复点「划船」→ 空转 50 秒）。
    """

    __slots__ = ("value",)

    def __init__(self, value="地图地点"):
        self.value = value


class MainAction:
    """标记一个签名靠「右下角主按钮区域」判定（训练日主界面 / 比赛开场页）。

    只看 `main_action` 区域（右下角），不看全屏 —— 全屏的台词里
    也会出现「比赛」「训练」。
    """

    __slots__ = ("words",)

    def __init__(self, *words):
        self.words = words


class Anchor:
    """标记一个签名**直接复用 `pages.py` 的页面锚点**（判据单一来源）。

    2026-11-15 事故（用户同一段剧情撞了两次）：`training_plan` 原来是裸词
    「训练计划」，事件选项页正文写着「独一无二的训练计划」→ 签名命中 →
    `handle_event_choice` 见「这是别的页面」直接让位 → 全表无人认领 →
    兜底点屏幕中央（那位置是对话框，点不动）→ 3 轮无变化停任务。
    页面锚点用「左上角标题区 + 整周课表」判，正文词不会算进来。
    """

    __slots__ = ("page",)

    def __init__(self, page):
        self.page = page


# 页面 ID → 特征词组。
# 组之间是「或」，组内是「且」。只放**页面级强特征**。
def any_of(words):
    """「这些词命中任一就算」的签名片段。

    **组内是「且」**（`_match_group` 用 all），所以「任一」必须拆成一词一组。
    2026-11-15 事故：`gacha_page` / `match_event` / `weekly_summary` 第一组
    都是从旧代码的 `match_text(元组)`（或）搬来的，直接裹成一整组 →
    变成「所有词同时出现」→ 签名永远不命中（「专注恢复」页因此没被
    `handle_event_choice` 排掉，连点 112 下「钻石购买」）。
    新增多词「或」的签名一律用这个函数。
    """
    return tuple((w,) for w in words)


SIGNATURES = {
    # 雪原「出行建材预选」浮层：独有横幅或底部提示词任一命中
    "winter_outing_pick": any_of(labels.WINTER_OUTING_PICK_MARKS),
    # 商店内页：右上「上新时间」/ 左下「能力详情」/ 列表「剩余」任一出现
    "shop": (("上新时间",), ("能力详情",), ("剩余",)),
    # 训练科目页：右上独立的「决定」按钮（整框）
    "training_subject": ((Exact("决定"),),),
    # 训练日主界面 / 比赛开场页：右下角主按钮写着 VS / 比赛 / 训练。
    # 百目鬼「周六加训」那天主按钮换成「出行」、训练挪到上一格（extra_train），
    # 只认 main_action 会漏（2026-12-10 实跑 logs/1210-153244_接手：
    # handle_event_choice 把这页当成「出行/训练」二选一，反复点训练）。
    # 判据直接复用 `pages._is_training_hub`，和页面分类器单一来源。
    "training_hub": ((Anchor("training_hub"),),),
    # 训练计划（日历）页。2026-11-15：裸词「训练计划」会撞正文，改成页面锚点
    # （左上角「XX的训练计划」标题；判据在 `pages._is_training_plan`）。
    "training_plan": ((Anchor("training_plan"),),),
    # 关卡列表页（**不是**比赛结算页）：右侧栏目成对出现。
    # 2026-11-14 改名：原来叫 `match_result`，和 `pages.py` 的
    # `match_result`（比赛结算页）同名但判据完全不同 ——
    # 同一个名字两套答案，实测同名页面判定结果有 331 帧不一致。
    # 这里指的是「关卡加成 + 奖励预览」那一页（锦标赛对阵/关卡列表）。
    "stage_list": (("关卡加成", "奖励预览"),),
    "match_detail": (("对手实力", "前往挑战"),),
    # 本周总结页（球队评分表格）：左列竖排「控卫／分卫／小前／大前／中锋」，
    # 同一列、2 字短文本，被 choice_candidates 当成竖排三选一，
    # 每拍点一次「控卫」连点 4~5 下（2026-10-27 00:02 实机）。
    # 页面在播动画（分数每拍都在变），看门狗的「3 次无变化」判不出来，
    # 只能靠页面特征排除 —— 第二组三个词要**同时**出现才算（旧代码就是 and）；
    # 第一组两个标题是「任一」（旧代码 match_text 元组 = 或）。
    "weekly_summary": any_of(("本周总结", "球队评分")) + (("球员", "位置", "评分"),),
    # 活动赛赛程页：「继续匹配」「暂时退出」并排（任一出现就说明是这页）
    "match_event": any_of(("继续匹配", "暂时退出")),
    # 周末地图：整框地点名 ≥2 个
    "weekend_map": ((Places(),),),
    # 炒股选股页（天赋「股神!」）
    "stock_pick": ((labels.STOCK_PICK_TITLE,),),
    # 注册球员流程
    "register_player": (("注册球员",),),
    # 组队 / 笔记 / 器材 / 编队确认
    "team": (("选择队友",),),
    "note_select": (("选择笔记",),),
    "equipment": (("选择器材",),),
    "confirm_team": (("确认编队",),),
    # 笔记/球星卡「学习」页：只用来让 `handle_event_choice` 让位（识别要严、排除要宽）。
    # 点完「学习」之后的过场也只剩「契合度 / 评分 / 技能名」，所以这里**只认契合度**
    # ——「学习」是点击条件（handlers/training.py），「评分」是分类器的严格判据，
    # 两者都不参与排除。2026-12-12 实跑：双卡页的「控卫/东部/运控上限 + 契合度：极优」
    # 同时满足事件选项的「整句选项」形态，路由按优先级先跑 handle_event_choice，
    # 点卡片名「控卫」→ 3.7 秒没变化 → 接管 3 次后停任务。
    "note_study": any_of(labels.NOTE_STUDY_MARKS),
    # 选队长页
    "captain": ((Exact("训练核心"),),),
    # 「专注恢复」整页 / 道具详情层：给 `page_is_other` 用，判据复用页面锚点。
    # 2026-11-15 用户实跑：事件三选一曾经把这一页当竖排三选一，连点「钻石购买」
    # 112 下（路由没开时靠这条让位，路由开了靠 `pages.stamina_recover` 直接认领）。
    "stamina_recover": ((Anchor("stamina_recover"),),),
    # 公告页
    "announcement": (("公告",),),
    # 扭蛋页的说明文字里也会出现「体能」「投射」等词
    # （例：「所有小游戏额外获得20点体能」）—— 不排除掉会被当成科目页，
    # 然后疯狂点卡片、点确定（2026-10-25 死循环）。旧代码是 match_text(元组) = 或。
    # `熟练度。` 的句号不能省：事件选项的效果文字「器材加成-100熟练度」也含
    # 这三个字，去掉句号会让 16 帧事件页被排掉（2026-11-15 回放实测）。
    "gacha_page": any_of(("扭蛋", "本局训练中", "小游戏强化",
                          "器材熟练度", "熟练度。")),
    # 「专属页面」的聚合签名：这些页面上也有 2~3 张上色卡，
    # 但点下去会花钱或改阵容 —— 未登记卡兜底（handle_unmarked_cards）不能碰。
    # 2026-11-03 实跑暴露：扭蛋/商店/游戏厅/地图/餐厅/队伍/结算都会被兜底抢走。
    # 原来这 31 个词写在 `labels.QUALITY_CARD_EXCLUDE`，由那个 handler 自己
    # `any()` 判断（= 或）。
    #
    # **这条故意不改成 any_of**（2026-11-15 实测）：这 31 个词里有「获得了」
    # 「成功！」「获得奖励」这类**结算页正文**，而 `page_is_other` 会把它用在
    # `handle_story_arrow` / `handle_event_choice` / `handle_match_result` 上 ——
    # 一旦按「或」生效，194 张存证帧（比赛结算、剧情、编队）会集体没人认领。
    # 要复活这条，先把词拆成「页面级」和「正文级」两组（TODO，独立改动）。
    "exclusive_page": (labels.QUALITY_CARD_EXCLUDE,),
    # 剧情/训练事件推进页（右下角白色 ▼）。2026-12-08 实拍：剧本事件
    # 「球星卡生效 / 训练等级提升 / 运控训练的等级增加至2」——台词带数字且不足
    # 12 字，页面锚点认不出；「球星卡生效」是这页独有的页面级强特征。
    # 这里只用来让 event_choice 让位（识别要严，排除要宽）。
    "story_arrow": (("球星卡生效",),),
}


def _match_word(task, texts, word):
    """签名里的一个词怎么算命中。"""
    if isinstance(word, Exact):
        return task.exact_text(texts, (word.value,)) is not None
    if isinstance(word, Places):
        return len([t for t in texts
                     if t.name.strip().rstrip("+") in labels.WEEKEND_PLACES
                     and len(t.name.strip()) <= 4]) >= 2
    if isinstance(word, MainAction):
        action = task.texts_in_region(texts, "main_action")
        return task.match_text(action, word.words) is not None
    if isinstance(word, Anchor):
        return page_registry.is_page(task, texts, word.page)
    return task.match_text(texts, word) is not None


def _match_group(task, texts, group):
    """一组词：全部命中才算（且）。"""
    return all(_match_word(task, texts, w) for w in group)


def matched_signatures(task, texts):
    """这一帧命中了哪些页面签名（返回页面 ID 列表）。"""
    hits = []
    for page, groups in SIGNATURES.items():
        if any(_match_group(task, texts, g) for g in groups):
            hits.append(page)
    return hits


def page_is_other(task, texts, page):
    """这一帧是不是**别的**页面（命中了除 `page` 以外的签名）。

    `page` 传 None 时 = 「命中了任何签名」。
    """
    for other in matched_signatures(task, texts):
        if other != page:
            return True
    return False


def page_has(task, texts, page):
    """这一帧命中了**指定**页面的签名吗（只看这一页）。"""
    return page in matched_signatures(task, texts)
