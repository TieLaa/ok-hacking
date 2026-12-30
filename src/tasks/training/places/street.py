"""步行街（扭蛋）：**地点模块**。

用户 2026-11-01 的架构（见 `docs/ARCHITECTURE.md`）：

    每个地点有自己的模块，只管自己的判断：
    **内页判据**（这是不是我的页面）+ **买什么/做什么** + **自己的状态**。

这个模块提供三样东西，handler 只负责「照它说的做」：

    1. `street_page(texts)`  —— 这是不是步行街扭蛋页？
    2. `choose_gacha_card(...)` —— 三张卡里买哪张？（纯函数，不点击）
    3. `street_state()` —— 我自己的状态（试过没有 / 买成了没有）

**它不需要知道别的地点**。「现在在餐厅但今天本来该进步行街」
这种问题由**地图模块**回答（说明是钱不够或没有合适的扭蛋）。

品质优先级（用户 2026-10-26，2026-11-01 更新）：

    0. **「笔记继承 / 球员位置」的彩色版本永远第一**（用户 2026-11-15 口径）：
       压过零用钱卡和品质分。所有流派的出行日都先进步行街找它们
       （`places/map.py: gacha_probe`），探卡池时只买这两张 + 零用钱卡 +
       本流派专属卡（都留 120）；买到一张后这一趟转正常购买逻辑继续买
       （用户 2026-11-17 口径）。
       **「球员位置」受配置开关 `扭蛋购买球员位置` 控制**（2026-12-14 用户
       口径）：关掉后两种模式都不买、不为它探卡池、也不为它留 120；
       「笔记继承」恒开；
    1. 品质优先级 **彩色 > 金色 > 紫色**（彩色是训练等级提升后解锁的最高品质）；
       蓝色、其他平时不买（宁可退出）。**例外**：第 7 周周六/周日是最后一次
       出行，第一张起就放开品质（蓝/其他也买，2026-12-16 用户口径，避免
       进去只剩蓝卡直接退出）；步行街打折日仍只在当天已买过一张后
       （「再买一次」页）才放开（2026-12-14 口径）；
    2. 同等情况下**先「增强款」，再有队友加成的，然后才是恢复精力的**
       （都相同才比价格）。2026-11-03 前恢复量是直接加进分数的，会压过
       「增强款 / 队友」这两个用户明确要求的档位，见下面的事故记录；
    3. 「消耗/清空精力」的卡：只有精力低于阈值（默认 30）才买；
       品质平时也要在白名单里（蓝/其他不买），只有上面第 7 周最后一次
       出行 / 「已买到过一张后的打折日」的例外放开（2026-11-04 事故 / 2026-12-16 口径）；
    4. 恢复精力的卡**三类资格门槛**（2026-11-08 用户口径，`recover_rejected`）：
       ① 立刻恢复xx → 当前+xx 超上限拒买（溢出）；② 全部恢复 → 缺口 >100 才买；
       ③ 接下来几日恢复xx → 当前精力不到上限一半才买。读不到精力不拦。
       2026-12-24 用户口径（2026-12-25 澄清）：购买恢复精力商品/扭蛋都要有
       缺口门槛——**精力缺口 >60 才买**（缺口≤60 一律拒；不设当前精力绝对值）。
       ① 的 xx 按 2026-12-07 口径拆两段：基础全额、增强额外只算一半；
       持续段（每天恢复xx）不参与判断 —— 基础装得下、加全增强会溢出时，
       仍有一半的情况会买。
       另：恢复精力的商品/扭蛋/小游戏在**同等条件**下优先级最低
       （2026-11-07 口径，用户原话「同等条件下，恢复精力的商品/扭蛋/小游戏
       优先级最低」）——比较键里恢复价值排最后就是这个意思；
    5. **六维「XX暴涨」**（2026-11-15 用户口径）：一次性 +250 该属性，但主力
       之后不能再从训练中获得该属性。前期买等于封掉一门训练 → **第 7 周
       （赛季最后一周）之前不买**。名单只列六维（`SURGE_NAMES`），
       「熟练度暴涨」是器材熟练度、不属于这一类，不要改成泛匹配「暴涨」；
    6. **启用的目标卡**没齐之前，**非目标卡要买完还剩 120** 才买（用户
       2026-11-17 口径）—— 留着买下一张「笔记继承 / 球员位置」，正常模式
       同样生效；关掉球员位置后只给笔记继承留；
    7. 没有合格卡就退出，不点确定。

历史事故（都写在这里，避免又被改坏）：

    - 2026-10-26：旧版只按 rank*10 打分，蓝卡也有 10 分，结果 72 精力买了
      「精力转换-意识（消耗所有精力）」，精力归 0，周日只能划船回 30。
      现在清空卡在精力够时必须排除。
    - 2026-11-01：彩色卡（`体能增加+++`，卡头是彩虹渐变）被 `card_quality_at`
      按中位色相判成「紫」（彩虹带的中位色相正好落在紫区），于是金卡 300 压过
      它 200 → 又买了金卡（用户：「中间的是彩色，你已经点错了一次了」）。
      现在 `card_band_quality` 先认彩虹（彩），再退回单色判据。
    - 2026-11-01 15:09：卡面文字先渲染、价格药丸后渲染，中间那一拍读不到卡，
      旧代码当成「页面是空的」→ 退出 → 白丢一次扭蛋。现在读卡有兜底定位、
      价格未出不算「稳定」、空结果等 4 拍。
    - 2026-11-03 10:11：第2周星期五（54/130、398 币）三张紫/蓝卡，
      右边「意识增加+」**卡头有队友标记**，却买了中间「精力恢复+」。
      日志原文 `精力恢复+(紫·增强·恢复110/70币/138)、意识增加+(紫+队友·增强/70币/100)`：
      识别全对，错在**恢复量直接进了 score**（138 > 100），
      队友只在「分数相同」时才当 tie-break，永远轮不到。
      现在恢复量从 score 里拿出来，排到「增强款 → 队友」之后。
    - 2026-11-04 23:56：精力 23（低于清空阈值 30）时买了**蓝卡**
      「精力转换-体能（消耗所有精力）」，精力直接清到 0（用户：「怎么买了一个
      蓝色的，不是不买吗」）。根因：品质白名单写成了 `elif`，只挂在非清空卡上，
      清空卡绕过了白名单。现在白名单对清空卡同样生效。
"""

from src.tasks.ui import labels
from src.tasks.training import attributes
from src.tasks.training import codex
from src.tasks.training import params
from src.tasks.training.constants import (SHOP_SEASON_WEEKS,
                                          STAMINA_RECOVER_GAP_MIN)


    # 地点名（地图上的按钮文字 / 状态里的键）
PLACE = "步行街"

# 「XX暴涨」= 一次性 +250 该属性，但主力之后不能再从训练中获得该属性
# （2026-11-15 用户口径）。名单只列六维：同名的「熟练度暴涨」是器材熟练度，
# 不在名单里；运行时**不要**改成泛匹配「暴涨」。
SURGE_NAMES = tuple(f"{a}暴涨" for a in labels.TRAINING_SUBJECTS)

# 「超前消费」：立刻 +300 零用钱，但所有打工基础收入 -60。
# 2026-12-07 用户口径：第 4 周起可买。算账（野上泷天赋下）：
# 第 4–6 周各 3 天 + 第 7 周周六 = 剩余 10 次出行，按一次休息一次打工
# 约 5 次打工 × 60 = 300，正好抵平；更早买剩余打工更多，净亏。
LATE_CASH_NAMES = ("超前消费",)
LATE_CASH_WEEK = 4

# 「降低精力上限」的扭蛋（2026-12-29 用户口径：「以寒淬骨」普通款）。
# 卡面写「本局精力上限-20」= 真负面：上限掉了，后面每场训练能用的精力都少，
# 前中期买了等于拿一整周训练换属性。
#
# **门槛为什么是「第 6 周周五起」**（用户 2026-12-29 口径）：
#   - 扭蛋只有周末能买（野上泷周五那次是**额外**出行，不是周末）；
#   - 第 7 周**没有任何训练日**（日志实测：wk7 只剩商店/事件/度假），
#     上限掉了也没有训练可以浪费 → 第 7 周起买是零成本；
#   - 所以真正的起点是「最后一个还能训练的周末之前」——野上泷周五能出行，
#     第 6 周周五就能买，买完第 7 周反正没训练要练。
#
# 读不到周数/星期 → 按保守不买（跟「XX暴涨」同一口径：买错的代价是浪费训练）。
GACHA_STAMINA_CAP_NAMES = ("以寒淬骨",)
GACHA_STAMINA_CAP_WEEK = SHOP_SEASON_WEEKS - 1      # 第 6 周
GACHA_STAMINA_CAP_DAY = "五"                        # 周五（野上泷额外出行）

# 「以寒淬骨+」这类「属性/元价值远超其他扭蛋」的卡（2026-12-29 用户口径）：
# 一张卡给两项属性各 +105、队友大幅提升，比普通金卡划算得多 → 优先买，
# 压过同品质的其他卡（但仍在「笔记继承/球员位置」和零用钱卡之后）。
GACHA_VALUE_NAMES = ("以寒淬骨",)

# 增强款在卡面正文之外**另写一行**说明抵消了什么（2026-12-29 实跑先例）：
# 「以寒淬骨+」写「增强 | 精力上限不降低」，「弹跳专注」写「增强 | 不需消耗所有精力」。
# OCR 读到的是一整框（如「增强精力上限不降低」），所以只认关键词片段。
GACHA_CAP_DROP_CANCELLED = ("精力上限不降低", "上限不降低", "不降低精力上限")

# 「笔记继承」「球员位置」：用户 2026-11-15 口径 —— 彩色版本是**全局第一优先**，
# 压过零用钱卡和品质分。所有流派的出行日都先进步行街找它们；
# 探卡池模式（`allow_others=False`）下只买这两张（关掉「球员位置」时只剩
# 「笔记继承」；其他彩卡可用闲钱）；
# 买到一张后 `handle_street` 把这一趟切正常逻辑（2026-11-17 用户口径）。
# 2026-12-14：`球员位置` 可由配置「扭蛋购买球员位置」单独关掉（见
# `gacha_targets`），`笔记继承` 恒开。
TOP_GACHA_NAMES = ("笔记继承", "球员位置")

# 转运刷新（2026-12-03 新角色天赋）：扭蛋页右上角紫色按钮，刷新后三张卡重抽。
# 用户口径：只在「没有可买」时点；零用钱 < 120 不点（刷了也买不起，浪费一次）。
# 占卜页不单独判断（占卜是独立事件）：按钮不可点时会白点一次，调用方的
# `_gacha_refresh_pending` 保证下一拍直接退出，不会连续点。
GACHA_REFRESH_TEXT = "转运刷新"
GACHA_REFRESH_MIN_MONEY = 120

# 和歌初咲天赋「观星占卜」：买卡 / 刷新后会在扭蛋页播一段占星动画，
# 期间卡片文字还在变、转运刷新按钮点不动（2026-12-03 用户实测）。
DIVINATION_TEXT = "观星占卜"


def top_gacha_key(name):
    """「笔记继承 / 球员位置」→ 它的关键字；不是这两张返回 None。"""
    for key in TOP_GACHA_NAMES:
        if key in (name or ""):
            return key
    return None


class StreetPlace:
    """步行街的判断与状态。**不点击**，只给判断。"""

    # 退出扭蛋页的兜底坐标（右上角 ↩）。
    # 2026-10-27 实测（logs/debug/1027-000428_nochange3）：第一次进店的
    # 「请选择1个扭蛋」页底部只有「能力详情 / 确定」，**没有「放弃」**，
    # 旧兜底坐标 (0.346w, 0.896h) 正好落在两个按钮中间的空白，
    # 连续 9 拍点不动 → 任务被判「连续 3 轮点不动」停止。
    # 右上角 ↩ (0.957w, 0.047h) 实测有效，退回周末地图页。
    #
    # 坐标放在**地点模块**里：通用层不认识这一页长什么样。
    EXIT_COORDS = (0.957, 0.047)

    # ---------- 页面判据 ----------

    def street_page(self, texts):
        """这是不是步行街扭蛋页？返回 True/False。

        2026-10-31 实跑（野上泷额外周末，第3周星期五）：**周末地图**上步行街
        那条奖励提示这次写的是「扭蛋增强」（平时是「零用钱+」），`STREET_TITLE`
        里的「扭蛋」用包含匹配把地图判成了扭蛋页 → 三张卡当然读不出来 →
        退出 → 又回到训练日主界面，当天的外出白跑（用户：「进了出行地图然后
        就退回来了，又点了训练」）。

        2026-11-14 修正：标题改成扭蛋页**专有**的「请选择1个扭蛋 / 超级扭蛋机」，
        不再认「扭蛋」这种泛词 —— 「扭蛋加成」技能状态说明页（11:37:52 实跑）
        会被误判成扭蛋页，在那页上找三张卡当然找不到，白丢一次扭蛋。
        状态说明/结算页的字（「扭蛋加成」「获得了…」「购买了扭蛋…」）一律排除。

        地图上有 ≥2 个地点名，扭蛋页只有一个，用它区分。
        """
        if self.match_text(texts, labels.STREET_TITLE) is None:
            return False
        for t in texts:
            name = t.name.strip()
            if any(w in name for w in labels.STREET_TITLE_EXCLUDE):
                return False
        places = [t for t in texts
                  if t.name.strip() in labels.WEEKEND_PLACES]
        return len(places) < 2

    # 买完扭蛋后的「属性提升」过场页排除项：带这些词的都不是这个过场
    # （休息室/训练日有建筑卡，科目页有失败率/决定，训练日有出行/休息，
    # 商店/科目等内页有「下一步/请选择」）。
    GACHA_RESULT_EXCLUDE = ("球场", "餐车", "营舍", "失败率", "决定",
                            "出行", "休息", "下一步", "请选择")

    def gacha_result_page(self, texts):
        """买完扭蛋后的「属性提升」过场页？返回 True/False。

        2026-12-30 实跑（16:07、16:20 两次）：买完扭蛋先出「购买了扭蛋：…」
        提示页（2~3 秒），再切到这一页（整页只有顶栏 + 六维面板 + Q 版小人），
        约 2 秒自动播完。这一页 OCR 全是面板数字，`flow._unknown_anchor`
        返回 None；前一页文字含「购买」被按钮词排除，也是 None → 两页共用空
        key 连续累加到 10 拍 → 冬季未知拦截挂起。`handle_street` 认领它只等
        不点，不让它掉进未知兜底。
        """
        if self.match_text(texts, labels.STREET_TITLE) is not None:
            return False
        stats = [s for s in labels.TRAINING_SUBJECTS
                 if self.match_text(texts, s) is not None]
        if len(stats) < 4:
            return False
        return self.match_text(texts, self.GACHA_RESULT_EXCLUDE) is None

    def street_enabled(self):
        """配置开关「允许进步行街」开了吗？"""
        return bool(self.config.get("允许进步行街"))

    def gacha_refresh_target(self, texts, money):
        """没有可买时该不该点转运刷新；返回按钮框或 None。

        2026-12-03 用户口径：零用钱 < 120 不点 —— 刷新了也买不起，浪费一次。
        不按占卜页排除：占卜是独立事件，按钮被遮罩时由调用方 pending 兜底。
        """
        if money is None or money < GACHA_REFRESH_MIN_MONEY:
            return None
        return self.match_text(texts, GACHA_REFRESH_TEXT)

    # ---------- 买哪张卡（纯判断，不点击） ----------

    def top_gacha_got(self):
        """这一局已经买到过哪几张「笔记继承 / 球员位置」（存关键字）。

        用户 2026-11-15 口径：启用的目标卡都到手之后，探卡池就不用再
        为它们留 120 了。每局重置在 `flow._run_one_round`。
        """
        got = getattr(self, "_top_gacha_got", None)
        if got is None:
            got = self._top_gacha_got = set()
        return got

    def gacha_targets(self):
        """本局启用的目标卡：「笔记继承」恒开，「球员位置」受配置开关控制。

        2026-12-14 用户口径：关掉「扭蛋购买球员位置」后，看到球员位置也不买、
        不为它探卡池、也不为它留 120。
        """
        return tuple(n for n in TOP_GACHA_NAMES
                     if n != "球员位置" or self.config.get("扭蛋购买球员位置"))

    def is_top_gacha(self, card):
        """这张卡是不是**启用中**目标卡的彩色版？"""
        return (card.get("quality") == "彩"
                and top_gacha_key(card.get("name")) in self.gacha_targets())

    def gacha_cap_drop_cancelled(self, effect, enhanced=False):
        """这张卡**真会掉精力上限**吗？（False = 已被增强款抵消）

        2026-12-29 用户口径 + 先例（logs/1227-103408/events/1227-104808_handle_street.json）：
        **「增强款」会把卡面正文的负面效果抵消掉**，游戏用单独一行写明。
        实拍「弹跳专注」正文是「消耗所有精力 / 获得弹跳+48+26」，另一行写
        「增强 | 不需消耗所有精力」；「以寒淬骨+」正文写「本局精力上限-20」，
        另一行写「增强 | 精力上限不降低」。

        两个信号任一成立就算抵消：
        - 卡面正文里有那行抵消说明（`effect` 含「精力上限不降低」）——最直接；
        - 卡头有「增强款」斜标（`enhanced`）——那就是增强版，正文写明了它改了什么。

        两个都读不到 → 不当成已抵消，保守走门槛（跟其它闸同一口径：
        读不到就按更严的那边）。
        """
        text = (effect or "").replace(" ", "").replace("　", "")
        if any(p in text for p in GACHA_CAP_DROP_CANCELLED):
            return True
        return bool(enhanced)

    def gacha_candidates(self, cards, stamina, stamina_max, money,
                         priority=None, attrs=None, caps=None, gap_limit=100,
                         week=None, day=None, allow_others=True,
                         gacha_spent=False, discounted=False):
        """三张卡里哪些值得买、买哪张。

        返回 (best, detail, all_cards)：
        - `best` 是要买的那张（None = 没有可买的）
        - `detail` 是给人看的候选清单（日志用）
        - `all_cards` 是全部三张（不管买不买）

        `allow_others=False` = **探卡池模式**（2026-12-14 用户口径）：
        今天本来不该进步行街，只为启用的目标卡（笔记继承 / 球员位置）来的；
        只买这两张的彩色版 + 零用钱卡 + **当前流派独占卡**（catalog style 层命中，
        都留够 120）。买到一张后 `handle_street` 把这一趟切成正常模式
        （2026-11-17 用户口径）。没买到就退出，回地图走原计划。

        `gacha_spent=True` = 今天已经在步行街买到过卡（`DayState.gacha_spent`）。
        第 7 周周六/周日是最后一次出行：第一张起就放开品质，蓝/其他也买
        （2026-12-16 用户口径，避免进去只剩蓝卡直接退出）。

        `discounted=True` = 本帧扭蛋页有「打折」标签（2026-12-14 用户口径）：
        平时打折时，今天已经买过卡后品质白名单也放开（蓝/其他也买，仍留 120）；
        还没买过时不放开，第一张仍只买 彩/金/紫（买张蓝卡就结束会浪费一周）；
        第 7 周最后一次出行直接放开，不受 gacha_spent 限制。

        参数里 `stamina` / `money` / `week` 可能是 None（读不到）——
        读不到零用钱或价格时**不买**（买不起点「确定」游戏不扣钱、页面也不关，
        旧代码会一直「选卡 → 确定 → 没反应」，2026-10-26 实测）。
        `week` 读不到时「XX暴涨」按不买处理（买错的代价是封掉一门训练）。
        """
        clear_limit = int(self.config.get("扭蛋清空精力阈值"))
        allow_clear = stamina is not None and stamina < clear_limit
        surge_late = week is not None and week >= SHOP_SEASON_WEEKS
        cash_late = week is not None and week >= LATE_CASH_WEEK
        priority = set(priority or ())
        targets = self.gacha_targets()
        attrs = attrs or {}
        caps = caps or {}

        # 品质优先级（配置项「扭蛋品质优先」，默认 彩色 > 金色 > 紫色）：
        # 列表 = 从高到低的品质名，分数按位置给（第一位 400、第二位 300……），
        # 间隔远大于同品质内的任何差别，保证「品质永远是第一权重」；
        # 不在列表里的品质（蓝/其他）直接不当候选。
        order = list(self.config.get("扭蛋品质优先") or ["彩", "金", "紫"])
        base_of = {q: (len(order) - i) * 100 for i, q in enumerate(order)}

        def score(c):
            """品质分：只由配置顺序决定（品质永远是第一权重）。

            名字里的「+」**不进分**（用户 2026-11-02）：「+」只代表**同名卡片**
            之间的档位差，没「+」的同名卡本来就是低一级（紫/蓝）—— 那已经由
            `quality` 体现，再算一次是重复计分。
            2026-11-02 01:07:59 实跑就是这么买错的：
              `随机加成(金·+队友/90币/200)` 输给 `体能增加++(金/90币/201)`，
              中间那张带队友的卡被这 +1 分压掉（用户当场指出）。
            """
            return base_of.get(c["quality"], 0)

        def recover_bonus(c):
            """恢复卡之间的比较值：按「这次真能补上的精力」折半。

            2026-11-08 用户口径：恢复精力的卡在**同等条件**下优先级最低
            （见下面 max 的比较键），这个加分**只在多张恢复卡之间**起作用
            ——属性卡永远排在恢复卡前面，轮不到它。
            历史口径（已被取代，留档防回改）：2026-10-27「恢复量必须参与比较」、
            2026-11-03「排在增强款→队友之后」，都是「恢复卡同分要赢」；
            2026-11-07 用户改口「同等条件下恢复精力优先级最低」。
            """
            if not c.get("recover") or stamina is None:
                return 0
            room = max(stamina_max - stamina, 0)
            return int(min(c["recover"], room) * 0.5)

        def recover_rejected(c):
            """恢复卡的门槛（用户 2026-11-08 / 2026-12-07 / 2026-12-24 口径），过不了 → 不买。

            读不到精力/上限时**不拦**（顶栏 OCR 抖一帧不能让扭蛋整拍罢工，
            同「第 7 周周数读不到不过滤」的既有口径）。
            混合卡（立刻60 + 每天20×4天）：持续部分不占这次的口子；
            立刻段拆基础/增强（2026-12-07 用户口径）：基础全额、增强只算一半
            —— 基础装得下、加上全部增强会溢出时，仍有一半的情况会买。
            另有缺口门槛（2026-12-24 用户口径，2026-12-25 澄清）：精力缺口
            必须 >60 才买，不设当前精力绝对值门槛（全部恢复的 >100 更严）。
            """
            if not self.is_stamina_recover_card(c.get("effect")):
                return None
            if stamina is None or stamina_max is None:
                return None                      # 读不到 → 不拦，按老规则买
            room = max(stamina_max - stamina, 0)
            base = c.get("recover_immediate_base") or 0
            extra = c.get("recover_immediate_extra") or 0
            if c.get("full_recover"):
                # ② 全部恢复（拉满）：缺口 >100 才值得花一张卡的钱
                if room <= 100:
                    return f"缺口 {room} ≤ 100"
                return None
            if base or extra:
                # ① 立刻恢复xx：基础 + 增强÷2 超过缺口 = 溢出，回不上的白花钱
                need = base + extra // 2
                if stamina + need > stamina_max:
                    return (f"立刻 {base}+{extra}÷2={need} 会溢出"
                            f"（{stamina}+{need}>{stamina_max}）")
                if room <= STAMINA_RECOVER_GAP_MIN:
                    return f"精力缺口 {room} ≤ {STAMINA_RECOVER_GAP_MIN}"
                return None
            # ③ 接下来几日恢复xx（没有立刻量）：精力还剩一半以上时不缺这几天的
            if stamina_max > 0 and stamina / stamina_max >= 0.5:
                return f"精力 {stamina}/{stamina_max} ≥ 一半"
            if room <= STAMINA_RECOVER_GAP_MIN:
                return f"精力缺口 {room} ≤ {STAMINA_RECOVER_GAP_MIN}"
            return None

        ok = []
        # 探卡池要留的零花钱：和商店同一条储备线（`shop.keep_money_before_last_day`），
        # 钱留给**启用的**目标卡（笔记继承 / 球员位置）。
        # 2026-11-17 用户口径：第 7 周**周六起**不再留 —— 最后一次出行就在周六，
        # 再留也买不到下一张，反而挡住当天的金/彩卡。
        # 这个「最后周末」标记也用于放开品质白名单（见循环里）。
        final_weekend = (week == SHOP_SEASON_WEEKS and day in ("六", "日"))
        no_reserve = final_weekend
        probe_reserve = 0 if no_reserve else int(params.shop.keep_money_before_last_day)
        # 启用的目标卡**都到手之后**就不用再留了（用户 2026-11-15 口径）。
        # 2026-12-14：关掉球员位置后只看笔记继承是否到手。
        got = self.top_gacha_got()
        need_reserve = (not no_reserve) and any(
            key not in got for key in targets)
        for c in cards:
            # 分类判据只看 catalog（2026-12-14 收口）：
            #   - 未收录 → 不买（读卡时已记「未分类」+ 存证，待补录）；
            #   - layer=never（熟练度暴涨 / 必定成功 / 升级包）→ 所有流派都不买；
            #   - exclusive 且当前流派不在 styles 里 → 别的流派独占，跳过。
            item = codex.lookup(c.get("name"))
            if item is None:
                c["reject"] = "图鉴未收录"
                continue
            if item.get("layer") == "never":
                c["reject"] = "图鉴：不买"
                continue
            c_styles = item.get("styles") or []
            style_match = (item.get("layer") == "style"
                           and self.style in c_styles)
            if item.get("exclusive") and c_styles and not style_match:
                c["reject"] = f"{'/'.join(c_styles)}专属"
                continue
            # 开关关掉的「球员位置」：两种模式都不买（2026-12-14 用户口径）。
            # 优先于下面的品质白名单和第 7 周周六的品质放开。
            key = top_gacha_key(c.get("name"))
            if key is not None and key not in targets:
                c["reject"] = f"「{key}」开关关闭"
                continue
            # 探卡池模式（2026-12-14 用户口径，取代 2026-11-15「其它彩卡也买」）：
            #   - 目标卡「笔记继承 / 球员位置」的彩色版：照买；
            #   - 零用钱卡（额外零用钱 / 超前消费）：留够 120 后买；
            #   - **当前流派独占卡**（catalog style 层命中）：同样留 120；
            #   - 其它彩/金/紫一律不买 —— 钱再多也不拿一张普通卡换掉一整天
            #     （扭蛋流进店读到 ≥360 时由 `handle_street` 转正常模式）。
            if not allow_others and not self.is_top_gacha(c):
                price = c["price"]
                spare = (money is not None and price is not None
                         and money - price >= probe_reserve)
                if not ((attributes.is_money_card(c["name"]) or style_match)
                        and (spare or not need_reserve)):
                    c["reject"] = (f"探卡池只买{'/'.join(targets)}/零用钱卡"
                                   f"/本流派专属卡（要留 {probe_reserve}）")
                    continue
            # 品质白名单对**所有**卡生效，清空卡也不例外（用户 2026-11-04：
            # 「怎么买了一个蓝色的，不是不买吗」）。
            # 2026-11-04 23:56 实跑就是这么买错的：这两条以前写成 `if clear / elif
            # quality not in base_of` —— 白名单只挂在**非清空卡**上，于是
            # 「精力转换-体能(蓝+队友·清空/50币)」绕过了白名单；精力 23 < 阈值 30
            # → 买下蓝卡把精力清到 0，当天剩下的训练全废
            # （日志：`体能增加(蓝/50币/0)、精力转换-体能(蓝+队友·清空/50币/0)、
            #   全属性增加(蓝/50币/0) → 选「精力转换-体能」`）。
            # 2026-12-16 用户口径：第 7 周周六/周日是最后一次出行，第一张起
            # 就放开品质，蓝/其他都买；打折日仍只在今天已买过一张后放开
            # （未买过时先买彩/金/紫，第一张买蓝卡会浪费一周）。
            # 2026-12-16：蓝「额外零用钱」本身是零用钱卡最高优先，不按蓝卡拦
            # （探卡池/正常模式都生效；回本门槛见下方周数闸；超前消费不豁免）。
            if (c["quality"] not in base_of
                    and not attributes.is_extra_allowance(c["name"])
                    and not (final_weekend
                             or (discounted and gacha_spent))):
                c["reject"] = f"{c['quality']}卡不买"
                continue
            # 六维「XX暴涨」：第 7 周（赛季最后一周）之前不买（2026-11-15 用户口径）。
            # 周数读不到（week=None）按不买：买错的代价是封掉一门训练。
            if not surge_late and any(n in c["name"] for n in SURGE_NAMES):
                c["reject"] = "属性暴涨卡（第7周后才买）"
                continue
            if not cash_late and any(n in c["name"] for n in LATE_CASH_NAMES):
                c["reject"] = f"超前消费（第{LATE_CASH_WEEK}周后才买）"
                continue
            # 「降低精力上限」的卡（2026-12-29 用户口径：「以寒淬骨」普通款）：
            # 卡面「本局精力上限-20」是真负面 → 第 6 周周五起才买。
            # **增强款抵消负面**（卡面另一行写「增强 | 精力上限不降低」）→ 不拦。
            # 判据看卡面有没有那行增强说明（`effect` 里含「精力上限不降低」），
            # 不看卡名 —— 增强与否是这一张卡的属性，不是名字的属性。
            if any(n in c["name"] for n in GACHA_STAMINA_CAP_NAMES):
                if not self.gacha_cap_drop_cancelled(c.get("effect"),
                                                      c.get("enhanced")):
                    if week is None or day is None:
                        c["reject"] = "降精力上限的卡：周数/星期读不到，不买"
                        continue
                    cap_ok = (week > GACHA_STAMINA_CAP_WEEK
                              or (week == GACHA_STAMINA_CAP_WEEK
                                  and day == GACHA_STAMINA_CAP_DAY))
                    if not cap_ok:
                        c["reject"] = (f"降精力上限的卡（第{GACHA_STAMINA_CAP_WEEK}周"
                                       f"{GACHA_STAMINA_CAP_DAY}起才买）")
                        continue
            # 清空卡额外一道门槛：只有精力低于阈值时才买（这时是拿精力换属性）
            if c["clear"] and not allow_clear:
                c["reject"] = f"清空卡（精力 {stamina} ≥ {clear_limit}）"
                continue
            # 恢复卡三类资格门槛（2026-11-08 用户口径）：立刻溢出 / 全部恢复缺口
            # ≤100 / 持续型精力过半，都不买（拒绝理由进日志，方便复盘调阈值）。
            why = recover_rejected(c)
            if why:
                c["reject"] = why
                continue
            # 流派独占卡已在循环开头处理：异流派跳过，命中流派的用 catalog rank。
            # 属性取向（2026-11-13）：该属性缺口不足阈值 → 不买（加了会溢出）。
            target = attributes.item_attr_target(c.get("name"))
            if target is None:
                # 卡名认不出六维属性名时，用**效果文本**兜底（2026-11-14）：
                # 「延迟满足」的效果是「5天后，全队成员获得全属性+13」，
                # 实际是全属性卡（78 点），卡名认不出 → 归「其他专项」就输了。
                target = attributes.effect_attr_target(c.get("effect"))
            random_effect = attributes.is_random_effect(c.get("name"))
            if target and target not in ("ALL", "PREFERRED", "CASH"):
                cap, cur = caps.get(target), attrs.get(target)
                if (cap is not None and cur is not None
                        and cap - cur < gap_limit):
                    c["reject"] = "缺口不足"
                    continue
            # 读不到价格就不买：买不起时点「确定」游戏不扣钱、页面也不关，
            # 旧代码会一直「选卡 → 确定 → 没反应」（2026-10-26 实测）。
            # 2026-11-01 15:09：卡面先渲染、价格后渲染的那一拍价格是 None，
            # 这时宁可退出等下一轮，也不能按「猜的价格」买。
            if c["price"] is None:
                c["reject"] = "价格未出"
                continue
            # 买不起就跳过，看下一张（2026-10-26：零用钱 50、卡片 60，
            # 旧代码照样点确定 → 停留在扭蛋页反复点）。
            if money is not None and c["price"] > money:
                c["reject"] = f"买不起（{c['price']}>{money}）"
                continue
            # 2026-12-16 用户口径：额外零用钱回本看「之后还能拿几个周六」：
            #   第 1–5 周：至少还能拿第 6、7 周两次到账 → 三档无条件下买（纯赚）；
            #   第 6 周：只剩第 7 周 1 次到账 → 打折或卡面「增强款」斜标占一个即可
            #     （增强款返钱提高：实拍蓝 40→80、紫 80→120；和歌「扭蛋升级」
            #     还能概率超增强，属额外收益，不参与门槛）；都没有就不回本；
            #   第 7 周：之后没有周六 → 纯亏不买；周数读不到保守不买。
            if attributes.is_extra_allowance(c["name"]):
                if week is None:
                    c["reject"] = "额外零用钱：周数读不到，不买"
                    continue
                if week >= SHOP_SEASON_WEEKS:
                    c["reject"] = (f"额外零用钱：第{SHOP_SEASON_WEEKS}周"
                                   "无后续周六，不买")
                    continue
                if (week == SHOP_SEASON_WEEKS - 1
                        and not discounted and not c.get("enhanced")):
                    c["reject"] = (
                        f"额外零用钱：第{SHOP_SEASON_WEEKS - 1}周只剩"
                        "1次到账，不打折又不是增强款不回本")
                    continue
            # 正常模式也留 120（用户 2026-11-17 口径）：探卡池买到目标卡会
            # 转成正常逻辑继续买，不能把留给其它启用目标卡的钱花掉。
            if (allow_others and need_reserve and not self.is_top_gacha(c)
                    and money is not None
                    and money - c["price"] < probe_reserve):
                c["reject"] = f"要留 {probe_reserve} 给{'/'.join(targets)}"
                continue
            c["score"] = score(c)
            # 属性子档：优先专项 > 推荐属性 > 其他专项 > **全属性** > 随机效果 > 延迟满足。
            # 2026-12-09 用户口径：扭蛋里全属性排在其他专项之后
            # （商店的档位不变，仍是全属性最前，见 `shop.pick_shop_item`）。
            # 2026-12-14 用户口径：「延迟满足」5 天后才生效，压到最后一档
            # （catalog `late=true`，排在随机效果之后）。
            c["attr_rank"] = (
                5 if codex.is_late(c.get("name"))
                else 4 if random_effect
                else 3 if target == "ALL"
                else 0 if target in priority
                else 1 if target == "PREFERRED" else 2)
            # 2026-11-24 用户口径：零用钱卡是**刚需**，所有流派都优先
            # （catalog essential：额外零用钱 / 超前消费）。超前消费另受
            # `LATE_CASH_WEEK`（第 4 周，2026-12-07 放宽）门槛。
            c["money_rank"] = 1 if target == "CASH" else 0
            # 流派独占卡：只有命中当前流派才有 rank（catalog rank；2026-12-14
            # 训练流三张 / 小游戏强化同级 1）。排序键里流派**压过品质**。
            c["style_rank"] = codex.style_rank(c.get("name"), self.style)
            # 目标卡名次：笔记继承 2 > 球员位置 1（2026-12-14 用户口径）；
            # 只认彩色版本（两张卡游戏内只有彩色）。
            c["target_rank"] = (codex.target_rank(c.get("name"))
                                if c.get("quality") == "彩" else 0)
            # 2026-12-29 用户口径：「以寒淬骨」这类卡的属性/元价值远超其他扭蛋
            # （一项给两项属性各 +105 + 队友大幅提升）→ 同品质里优先买。
            # 放在品质之后、属性档之前：压过同品质普通金卡，但**不压过**
            # 「笔记继承/球员位置」和零用钱卡（那两张是刚需）。
            c["value_rank"] = (1 if any(n in c["name"] for n in GACHA_VALUE_NAMES)
                               else 0)
            ok.append(c)

        detail = "、".join(
            f"{c['name']}({c['quality']}{'+队友' if c['mate'] else ''}"
            f"{'·增强' if c.get('enhanced') else ''}"
            f"{'·恢复' + str(c['recover']) if c.get('recover') else ''}"
            f"{'·清空' if c['clear'] else ''}"
            f"{'·' + c['reject'] if c.get('reject') else ''}"
            f"{'/' + str(c['price']) + '币' if c['price'] is not None else '/价格未出'}"
            f"/{score(c)})" for c in cards)
        if not ok:
            return None, detail, cards
        # 取舍顺序（2026-12-14 用户口径）：
        # **笔记继承 > 球员位置 > 零用钱卡 > 流派独占卡（rank） > 品质** →
        # 属性档 → 增强款 → 队友 → **非恢复优先** → 恢复价值 → 便宜的。
        # 非恢复卡恒为 1、恢复卡恒为 0，恢复卡只有池里全是恢复卡时才轮得到。
        # 2026-11-08 修：判据从 `recover > 0` 改成按效果文本
        # （`is_stamina_recover_card`）——「精力补充」这类**全部恢复卡 recover=0**，
        # 旧判据把它当成非恢复卡，反而排在所有恢复卡前面（同类 bug 的前提已消失）。
        #
        # 2026-12-14：流派确实压过品质（紫器材卡也排在彩普通卡之前）；
        # 零用钱仍在目标卡之后、流派之前；目标卡内部笔记继承 > 球员位置。
        # 2026-12-29：「以寒淬骨」这类超高价值卡（value_rank）排在品质之后、
        # 属性档之前 —— 压过同品质普通卡，不压过刚需卡。
        best = max(ok, key=lambda c: (
            c.get("target_rank", 0),
            c.get("money_rank", 0),
            c.get("style_rank", 0),
            c["score"],
            c.get("value_rank", 0),
            -c.get("attr_rank", 2),
            bool(c.get("enhanced")), c["mate"],
            not self.is_stamina_recover_card(c.get("effect")),
            recover_bonus(c), -c["price"]))
        return best, detail, cards

    # ---------- 地图侧：值不值得来 ----------

    def has_boost_label(self, texts, label_box):
        """步行街名字框的**左上方**有没有「扭蛋增强！」标签？

        2026-11-01 修：原来只 `match_text(texts, ("扭蛋增强","扭蛋加强"))` ——
        全屏出现这四个字就生效，不看它贴在哪。于是别处只要出现同样的字
        （比如队友台词、别的界面的说明文字），就会误判成「步行街有加成」
        → 不管钱和队友直进步行街。

        现在连**位置**一起判（和 `venue_on_discount` 同一套路）：
        标签必须贴着步行街名字的左上方（Δcx ≤ 0.20、Δcy ≤ 0.12、且在左边）。
        实测 10 张真实帧的 Δcx=0.105~0.107 / Δcy=0.048~0.049，阈值留了 2 倍余量。
        """
        if label_box is None:
            return False
        cx = label_box.x + label_box.width / 2
        cy = label_box.y + label_box.height / 2
        for t in texts or []:
            name = t.name.strip()
            if not any(k in name for k in labels.STREET_BOOST_TEXTS):
                continue
            tcx = t.x + t.width / 2
            tcy = t.y + t.height / 2
            if tcx >= cx:                      # 必须在名字左边
                continue
            if abs(tcx - cx) / self.width > self.STREET_BOOST_DX:
                continue
            if abs(tcy - cy) / self.height > self.STREET_BOOST_DY:
                continue
            return True
        return False

    # 「扭蛋增强！」标签与「步行街」名字框的相对位置阈值（比例）。
    # 实测 10 张真实地图帧（1549x871）：标签 cx=0.457 cy=0.809、
    # 步行街 cx=0.564 cy=0.858 → Δcx=0.105~0.107、Δcy=0.048~0.049。
    STREET_BOOST_DX = 0.20
    STREET_BOOST_DY = 0.12

    # ---------- 我自己的状态 ----------

    def street_state(self):
        """步行街自己的状态（试过没有 / 买成了没有）。

        三个状态分开（2026-11-01 15:09 事故的教训）：
        - `visited`     今天**进过**步行街（进过就算来过，防止反复进）
        - `gacha_tried` 今天**试过**抽扭蛋（买没买成都算）
        - `gacha_spent` 今天**买成了**

        地图上按 `gacha_tried` 排除步行街（试过了就不再试），
        按 `gacha_spent` 决定还要不要去餐厅打工。

        为什么不干脆只记一个「进过」：15:09 那次没买到，如果完全不登记，
        回到地图 todo 里还留着步行街 → 又点进去 → 又失败 → **无限循环**。
        """
        return self.day_state()

    def mark_tried(self):
        """今天试过抽扭蛋了（进过页面就算）。"""
        self.street_state().gacha_tried.add(PLACE)

    def mark_spent(self):
        """今天买成了（点「确定」成功才算）。"""
        self.street_state().gacha_spent = True
