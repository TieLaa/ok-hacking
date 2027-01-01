"""一天的周期：新一天的**两个入口** + 全局日期。

用户 2026-11-01 定下的架构（见 `docs/ARCHITECTURE.md`）：

    **一天只有一个标识：顶栏的「第N周 星期X」。**
    游戏里「打工 / 消费 / 划船 / 买扭蛋」只要发生交互就过一天，所以
    日期变了就是新的一天，没变就是同一天 —— 不需要另外维护「今天过没过」。

    新一天有**两个入口**，它们是同级的：
      ① 训练日主界面（右下「训练 / 休息」）
      ② 出行前跟队长说话的界面（「出行」按钮所在的那页）

    这两个入口放在**同一个模块**（本文件），全局日期也写在这里 ——
    其他模块不自己读顶栏，只向这里要日期。

为什么不能各模块自己读顶栏（2026-11-01 的真实 bug）：

    `top_bar()` 会被 20 多个地方调用，而同一帧里 OCR 可能读到不同的值。
    `day_state()` 原来按「日期键变了就重建整个状态」，
    于是顶栏抖一帧 → `visited` / `gacha_spent` 全被清空 →
    当天「已经买过扭蛋」的事实丢了，又要去餐厅打工一次。

2026-11-15：当天状态收进 `DayState` 实例，只放**一天最多变一次**的值
（去过哪、试过没、当前步骤…）。钱/精力每拍都在变，不存进实例，
决策时从同一份 `texts` 现读 —— 避免为了校准再长出一套资源账本。

所以本模块提供**唯一的**日期读取入口，并且**每帧只读一次**。
"""

import time

from src.tasks.ui import Defs
from src.tasks.training.constants import (SHOP_ENTRY_TRIES,
                                          SHOP_SEASON_WEEKS)
from src.tasks.training.strategy import styles
from src.tasks.training import season
from src.tasks.training.strategy.context import RestContext


class DayState:
    """一天的行程状态：只放**一天最多变一次**的值（2026-11-15 用户口径）。

    为什么不放零花钱/精力：它们每拍都可能变，存进实例就得跟着 OCR 校准，
    扣减点也要逐个接，架构反而更重。钱/精力由决策当场从 `texts` 读一次。

    生命周期：日期键（第N周+星期X）一变就换新实例；顶栏读不到时沿用旧实例。
    """

    __slots__ = ("date", "style", "visited", "gacha_tried", "gacha_spent",
                 "outing_done", "current_step", "blocked", "shop_checked",
                 "bought", "park_choice", "gacha_mate", "rest_outing")

    def __init__(self, date, style):
        self.date = date
        self.style = style
        self.visited = set()
        # 今天在步行街**试过**抽扭蛋（买没买成都算）；地图按它排除步行街，
        # 防止「买不到 → 又点进去」的无限循环。
        self.gacha_tried = set()
        # 今天在步行街抽到过扭蛋（扭蛋流决定要不要再去餐厅打工）
        self.gacha_spent = False
        # 训练日里出现「出行」时先外出（野上泷周五也能出行），一天只做一次
        self.outing_done = False
        # 这次出行是为了休息（加训页低精力/强制休息 → 点出行替代休息）：
        # 进地图后不探卡池，直接去公园/餐厅（用户 2027-01-01 口径：
        # 不点开步行街不影响笔记继承刷新，休息日不必绕去探卡池）
        self.rest_outing = False
        # 地图上刚点的这一步（WeekendStep）：place + urgent + probe（探卡池）。
        # 餐厅 handler 靠 urgent 区分「主计划」和「急招临时插队」。
        self.current_step = None
        # 今天已经证实点不动的打工选项 / 地点
        self.blocked = set()
        self.shop_checked = False
        self.bought = False
        self.park_choice = None
        # 今天扭蛋卡上出现过队友的名字（读不到 mate 的卡按它补 True）
        self.gacha_mate = set()

    def __repr__(self):
        return (f"DayState(date={self.date}, style={self.style!r}, "
                f"visited={sorted(self.visited)}, "
                f"gacha_spent={self.gacha_spent}, "
                f"outing_done={self.outing_done})")


class DayCycleMixin:
    """全局日期 + 一天的周期状态。

    状态（按「第N周 + 星期X」重置）都挂在这里，别的模块通过
    `day_state()` 拿，**不直接碰** `self._day`。
    """

    # ---------- 全局日期（每帧只读一次） ----------

    DAY_ORDER = ("一", "二", "三", "四", "五", "六", "日")

    def _date_bar_present(self, texts=None):
        """这一帧的顶栏里有没有「日期栏」文字（周/星期，允许丢字只剩周/期）。"""
        pool = texts if texts is not None else getattr(self, "_tick_texts", None)
        if not pool:
            pool = getattr(self, "_texts", None)
        if not pool:
            return False
        for t in self.texts_in_region(pool, "top_bar") or []:
            name = (getattr(t, "name", "") or "").strip()
            if "周" in name or "期" in name:
                return True
        return False

    def _infer_day(self, texts, week, day):
        """顶栏日期栏在、但周/星期没解析出来时，按上次成功读到的日期兜底。

        2027-01-01 用户口径（只对「读到了日期却读取错误」生效）：
          - 周读不到 → 取上次读到的周；
          - 星期读不到 → 上次星期 +1，超过星期日则周 +1、回星期一；
          - 周日跨周 / 周缺失且星期倒退时推进一周，避免日期倒流；
          - 日期栏根本不在（内页/无日期页）→ 不推日期（保持原样）。
        """
        if week is not None and day is not None:
            self._last_known_day = (week, day)
            return week, day
        if not self._date_bar_present(texts):
            return week, day
        prev = getattr(self, "_last_known_day", None)
        if not prev or prev[0] is None or prev[1] not in self.DAY_ORDER:
            return week, day
        pw, pd = prev
        pi = self.DAY_ORDER.index(pd)
        if week is None:
            week = pw
            if day in self.DAY_ORDER and self.DAY_ORDER.index(day) < pi:
                week += 1
        if day is None:
            if pi + 1 >= len(self.DAY_ORDER):
                day = self.DAY_ORDER[0]
                week = (week if week is not None else pw) + 1
            else:
                day = self.DAY_ORDER[pi + 1]
        return week, day

    def current_day(self, texts=None):
        """当前是「第N周 星期X」，返回 (week, day)；读不到返回 (None, None)。

        每帧只读一次：同一帧里 OCR 结果固定，但不同模块各读一次会
        各自触发一次 OCR，可能读到不同的值（斜杠被吃、图标被读成假汉字…）。
        缓存键是**帧对象**，所以下一帧自动重读。

        日期栏在但字段没解析出来时走 `_infer_day` 兜底；顶栏没有日期栏
        （内页/无日期页）仍返回 (None, None) —— 调用方要当「顶栏 OCR 抖动」处理，
        **不能**当成「换了一天」。
        """
        frame = getattr(self, "_tick_frame", None)
        cache = getattr(self, "_day_cache", None)
        if isinstance(cache, dict) and cache.get("frame") is frame:
            return cache["value"]
        state = self.top_bar(texts)
        value = self._infer_day(texts, state.get("week"), state.get("day"))
        self._day_cache = {"frame": frame, "value": value}
        return value

    def day_name(self, texts=None):
        """「星期五」这样的星期几；读不到返回 None。"""
        return self.current_day(texts)[1]

    def is_weekend(self, texts=None):
        """今天是周末（六/日）吗？读不到日期时返回 False（不猜）。"""
        return self.current_day(texts)[1] in ("六", "日")

    # ---------- 一天的状态（按日期键重置） ----------

    def day_state(self):
        """今天的行程实例（`visited` / `gacha_spent` / `current_step` …）。

        **重置的唯一触发条件是日期变了** —— 因为游戏里交互就过天，
        所以「日期没变」=「还在同一天」= 状态不该变。

        顶栏 OCR 抖一帧（扭蛋页只读到专注、没读到「第1周 星期五」）时
        **沿用旧实例**，不能当成新的一天（2026-11-01 的 bug：visited 被清空，
        当天又去餐厅打了一次工）。
        """
        week, day = self.current_day()
        prev = getattr(self, "_day", None)
        if week is None or day is None:
            # 顶栏 OCR 抖动，不是「换了一天」→ 沿用旧实例
            if prev is not None:
                self.log_debug(
                    f"顶栏没读到周/星期（{week}/{day}）→ 沿用 {prev.date} 的当天状态")
                return self._sync_day_style(prev)
            # 第一次调用就读不到日期：先建一个没有日期的实例，
            # 之后读到日期会按 key 重建。
            self._day = DayState(None, self.style)
            return self._day
        key = (week, day)
        if prev is None or prev.date != key:
            if prev is not None:
                self.log_info(f"日期键 {prev.date} → {key}（新的一天，今日行程重置）")
            self._day = DayState(key, self.style)
        return self._sync_day_style(self._day)

    def _sync_day_style(self, st):
        """快速接手时流派可能当天才识别出来：实例里的 style 跟着当前值走。"""
        if st.style != self.style:
            st.style = self.style
        return st

    def _ensure_day(self):
        """直接拿当天的实例，不触发顶栏日期判断（内页读不到顶栏时用）。

        2026-10-26：`mark_visited` 在地点内页登记；内页顶栏可能被裁掉，
        不能因为读不到日期就重建实例、把 visited 清空。
        """
        if getattr(self, "_day", None) is None:
            self._day = DayState(None, self.style)
        return self._sync_day_style(self._day)

    # ---------- 一天的入口 ①：训练日主界面 ----------

    def training_day_action(self, texts):
        """训练日主界面：今天练还是休？返回 ("训练"/"休息", 理由) 或 (None, 理由)。

        判据都在这里（**强制休息**、失败率上限），别的地方不重复判「今天该不该休息」。

        2026-11-15 用户口径：**不再按精力数字预判休息**。精力低也先点「训练」进科目页
        （万一是意识训练还能回一点精力）；科目页里「失败率超限 / 没有合适的科目」
        会退出来并置 `_force_rest`，下一拍到这里就是休息 —— 周六加训页没有休息按钮，
        走「出行」（用户原话：有就进，不行就退出来休息）。

        **例外**（用户 2026-11-15 补充，2026-11-17 阈值 60→50）：扭蛋流 / 小游戏流**周四**的硬阈值（50）
        不是上面这条旧设计，而是保证**周五能进出行地图**的专用规则，照旧生效。

        注意用词（2026-11-15 用户口径）：这里是训练条上的**精力**（上限 130，
        每次训练扣它），不是大厅那个**专注**（上限 150，只用来开训练）。
        """
        state = self.top_bar(texts)
        cur = state.get("stamina")
        day = self.current_day(texts)[1]
        if self._force_rest:
            self._force_rest = False
            return "休息", f"强制休息（{getattr(self, '_force_reason', '') or '见上一条日志'}）"
        # 周四硬阈值：扭蛋流 / 小游戏流低精力休息 → 周五才进得去出行地图。
        ctx = RestContext(style=self.style, day=day, stamina=cur,
                          threshold=self.rest_threshold(day))
        rest, why = styles.style_spec(self.style).should_rest(ctx)
        if rest:
            return "休息", why
        return "训练", f"进入训练科目（精力 {cur if cur is not None else '?'}，失败率在科目页判）"

    # ---------- 一天的入口 ②：出行前（跟队长说话那页） ----------

    def outing_offer(self, texts, block_if_used=True):
        """这一页要不要外出？返回 ("点按钮", 理由) / ("推进对话", 理由) / (None, 理由)。

        **两个入口同级**：训练日主界面和周末首页都能外出，判断放一起。

        `block_if_used`：今天的外出机会用过了还让不让点？
        - 训练日（`handle_training_day`）：用过了就不点（野上泷周五的**额外**外出，一天一次）；
        - 周末首页（`handle_go_out`）：**不**拦（周末出行是主流程，不是额外机会）。

        2026-10-31 修正：只认**按钮**，而且点到了才记「今天用过了」。
        旧版 `click_text("出行")` 会把对话框台词「今天可以出行哦！要不」当按钮点
        （官方日志 `left_click 今天可以出行哦！要不 (950, 182)`），按钮一下没点到，
        外出标记却已经置上，下一拍直接进训练（用户：「为什么没有点出行，
        反而默认进了训练」）。

        2026-11-03 再修：「点到了」还不够 —— 点下去也可能**没生效**（页面淡入期、
        按钮被挡）。所以 `mark_outing_used()` 只在 `handle_weekend` **看到地图**时
        调用；点空了下一拍这里仍然返回 "点按钮"，会自动重试
        （`handle_training_day` 用 `OUTING_CLICK_LIMIT` 限次）。
        """
        if self.match_text(texts, "出行") is None:
            return None, "这一页没有「出行」"
        if block_if_used and self.outing_used():
            return None, "今天的额外出行已经用过了"
        button = self.find_go_out_button(texts)
        if button is not None:
            return "点按钮", "有「出行」按钮 → 外出（一天一次）"
        line = self.match_text(texts, "出行")
        if line is not None and len(line.name.strip()) > 4:
            # 按钮还没出来，这一拍只推进对话（不算用掉当天机会）
            return "推进对话", "对话框提到「出行」但还没按钮 → 先推进对话"
        return None, "「出行」按钮认不出来"

    # ---------- 一天的入口 ③：看到「新品上市」才进店（2026-11-08 起不分周数） ----------

    def track_winter_temp(self, texts):
        """记下最近一次读到的雪原温度（`_shop_temp`）。

        2026-12-25 用户口径：冻结跳过名单**不释放**；温度是寒冷（≥ -20℃）时
        忽略跳过名单（`handle_shop` 过滤处判断），仍极寒/严寒时照名单跳过。
        2026-12-30：只在「雪原越冬」训练代码下记录。
        """
        if not season.is_winter(self):
            return
        temp = self.read_winter_temperature(texts)
        if temp.get("value") is None and not temp.get("label"):
            return
        self._shop_temp = temp

    def late_shop_step(self, texts):
        """看到「新品上市」提示进店；没上新时待买清单今天有可买的也进店。

        用户 2026-11-08 口径：看到「新品上市」（商店按钮正上方）就进商店。
        2026-12-20 补充：上新日把货架记成待买清单（`places/shop.py:
        shop_stock_save`），之后一周的任意一天先用同一套 `pick_shop_item`
        按当天钱/精力/日期算一次，有可买的才进店（一天最多一次）；真正买
        仍以进店后的实时 OCR 为准。今天是不是训练日现场读按钮
        （比赛日/周末不买限时训练增益，`shop_day_kind`）。

        它和上面「训练/休息」「出行」是**同级的一天入口**，判断就写在这里
        （本模块管「一天」，不要在每个 handler 里各判一次）。调用点在 `flow.run`
        主循环里、`_handle_any` 之前 —— 一处盖住训练日主界面、比赛日主界面、
        周末首页三种页面，谁也不会先把手里的这一天用掉。
        """
        # 2026-12-25：购买时弹「零用钱不足」（余额不够/商店页误判后误点购买条）→
        # 直接关店退出，别停在未登记选项页反复点卡。写 _shop_day，今天不再进店。
        if self.match_text(texts, "零用钱不足") is not None:
            self.log_warning("商店：零用钱不足 → 关店退出")
            self._shop_day = (getattr(self, "_shop_try_key", None)
                              or self.current_day(texts))
            self.finish_shop(texts)
            return True
        week, day = self.current_day(texts)
        week_tag = f"第{week}周" if week is not None else "周数未知"
        if self.shop_page(texts):
            return False                       # 已经在店里 → handle_shop 买/关
        if (self.match_text(texts, "星期") is None
                and self.match_text(texts, "出行") is None):
            return False                       # 不是带日期的主界面（剧情/结算/开局页）
        self.track_winter_temp(texts)
        box = self.find_shop_button(texts)
        if box is None:
            return False
        # 入口必须在右上角 shop_entry 那块里：`find_shop_button` 的整屏兜底会返回
        # 台词里的「商店」（「那家商店早上六点会卖打折商品」），那个不能点。
        x1, y1, x2, y2 = Defs.region("shop_entry")
        cx = (box.x + box.width / 2) / self.width
        cy = (box.y + box.height / 2) / self.height
        if not (x1 - 0.06 <= cx <= x2 and y1 <= cy <= y2):
            return False
        # 判据：商店按钮**正上方**有「新品上市」提示（`places/shop.py: shop_fresh_badge`）。
        # 没提示 = 没上新 = 今天不进店。
        key = (week, day)
        final_match = (week == SHOP_SEASON_WEEKS and day == "日")
        if key == getattr(self, "_shop_day", None):
            return False                       # 今天已经真进过店（handle_shop 记的账）
        # 2026-12-20：今天是不是训练日现场读主界面按钮（比赛日 / 训练日 / 周末），
        # 不按星期几硬算（周六训练看百目鬼天赋、周五出行看野上泷）。
        self.shop_day_kind(texts)
        # 判据：商店按钮**正上方**有「新品上市」提示（`places/shop.py: shop_fresh_badge`）。
        # 没提示时看「待买清单」今天有没有符合时机/门槛的商品；第 7 周周日例外照旧。
        badge, why = self.shop_fresh_badge(texts, box)
        pick = None
        policy = self.config.get("商店购买策略")
        if badge is None and not final_match:
            stock = self.shop_stock_items()
            if not stock:
                stock_why = "没有新品上市，待买清单为空"
            else:
                money = self.read_money(texts)
                bar = self.top_bar(texts)
                pick, stock_why = self.shop_stock_pick(
                    money, bar.get("stamina"), bar.get("stamina_max"), policy)
            if pick is None:
                # 一天只打一行 INFO（DEBUG 没人翻；每拍打一条又会把日志刷满）
                if key != getattr(self, "_shop_nobadge_key", None):
                    self._shop_nobadge_key = key
                    self.log_info(
                        f"{week_tag} 星期{day or '?'}：商店上方没有「新品上市」提示"
                        f"（{why}）；待买清单今天没有可买的（{stock_why}）→ 不进店")
                return False
        if day is None:
            # 星期读不到：退化成「至少隔 60 秒再进一次」，别整天反复点
            if time.monotonic() - getattr(self, "_shop_at", 0.0) < 60:
                return False
            tries = 1
        else:
            if (key == getattr(self, "_shop_try_key", None)
                    and getattr(self, "_shop_try_count", 0) >= SHOP_ENTRY_TRIES):
                return False                   # 今天点了两次都没打开 → 别空点
            tries = (getattr(self, "_shop_try_count", 0) + 1
                     if key == getattr(self, "_shop_try_key", None) else 1)
        self._shop_try_key, self._shop_try_count = key, tries
        self._shop_at = time.monotonic()
        # 2027-01-01 用户口径：进店后的横幅/特效动画与购买后同性质 → 同样等 1 秒再识别。
        self.click_box(box, after_sleep=1.0)
        if badge is not None:
            self.log_info(f"{week_tag}：看到「{badge.name.strip()}」→ 进店"
                          f"（按「{policy}」买｜星期{day or '?'}"
                          f"｜第 {tries}/{SHOP_ENTRY_TRIES} 次点）")
        elif final_match:
            self.log_info(f"{week_tag} 星期日：最后一场比赛 → 无条件进店"
                          f"（只买属性商品｜第 {tries}/{SHOP_ENTRY_TRIES} 次点）")
        else:
            self.log_info(f"{week_tag} 星期{day or '?'}：待买清单有可买"
                          f"「{pick['name']}」→ 进店（按「{policy}」买"
                          f"｜第 {tries}/{SHOP_ENTRY_TRIES} 次点）")
        return True

    # ---------- 队长 / 流派：监控页/配置解析 ----------

    def configured_style(self):
        """配置里的「指定流派」；「未选择」/空/未知值返回空串（= 接手时识别一次）。"""
        value = (self.config.get("指定流派") or "").strip()
        return value if value in styles.STYLES else ""

    def remember_style(self, style, name=None):
        """定下流派并**写回配置**（2026-11-23：流派是存储值，不再实时跟随队长）。

        `name` 只填「这一局实际的队长」，报告/评分按它认人；不传就保留原值。
        """
        self._style = style
        if name:
            self._style_name = name
        if (self.config.get("指定流派") or "") != style:
            self.config["指定流派"] = style
        return True

    def resolve_style_by_config(self):
        """先看「指定流派」，再看「指定队长」。

        2026-12-13 用户口径：**先流派、后队长**。配置里已有流派就直接用；
        没有才按队长查一次表带出（兼容老存档/MCP），查不到不保底：

        返回 True = 定下来了；False = 认不出（调用方提示并停止，**不许保底**）。

        注意这里**不再**区分「是不是大厅开的局」——
        旧逻辑只在 `is_lobby()` 时套用配置队长，于是**接手的局**如果当前不是训练日
        （日历只在训练日弹），就永远读不到队长，`_style` 一直是空的
        → `style` 兜底「训练流」，周末计划全走错（实跑 2026-11-01 19:19：
        扭蛋流跑成了训练流）。
        """
        style = self.configured_style()
        if style:
            # 队长身份不是流派：本局实际队长（`_style_name`）优先，
            # 没有就记配置队长（报告/评分按位置用）。
            self.remember_style(style, getattr(self, "_style_name", None)
                                or self.configured_captain())
            self.log_info(f"流派：{style}（指定流派）")
            return True
        name = self.configured_captain()
        if not name:
            return False                    # 没配置 → 走路径 B
        style = self.style_for_name(name)
        if not style:
            self.log_warning(
                f"配置的队长「{name}」不在角色表（docs/roster）→ 认不出流派")
            return False
        self.remember_style(style, name)
        self.log_info(f"流派：{style}（配置指定队长「{name}」，跳过日历）")
        return True

    def remember_captain(self, name, style=None):
        """识别出队长 → 写回两个下拉（指定队长 / 指定流派）+ 运期。

        `style` 不传就按角色表查（`style_for_name`）。查不到流派返回 False。
        """
        full = (self.canon_scene_name(name) or name or "").strip()
        style = style or self.style_for_name(full)
        if not full or not style:
            return False
        if (self.config.get("指定队长") or "") != full:
            self.config["指定队长"] = full
        if (self.config.get("队长下拉选择") or "") != full:
            self.config["队长下拉选择"] = full
        self.remember_style(style, full)
        return True

    def resolve_style_from_team_page(self, texts):
        """新开局：已在「选择队友」页 → 读带「指导」徽章的队长 + 右上队伍能力主流派。

        流派读固定识别框（`read_team_style`，人数最多的那行），不是按队长查角色表
        （4 带 1 时队长可以是少数派）；两者一起写回两个下拉。
        读不到/不在角色表 → 弹窗提醒并返回 False（不猜、不保底）。
        """
        name = self.read_team_captain(texts)
        if not name:
            msg = "「选择队友」页没读到带「指导」徽章的队长，请配好队伍后再开始"
            self._abort_reason = msg
            self.log_error(msg, notify=True)
            self.alert("认不出队长", msg)
            return False
        style = self.read_team_style(texts)
        if not style:
            style = self.read_team_style(self._ocr_region() or [])
        if not style:
            msg = "没读到右上角「队伍能力」的流派，请确认停在「选择队友」页后再开始"
            self._abort_reason = msg
            self.log_error(msg, notify=True)
            self.alert("认不出流派", msg)
            return False
        if not self.remember_captain(name, style=style):
            msg = f"队长「{name}」不在角色表，认不出流派"
            self._abort_reason = msg
            self.log_error(msg, notify=True)
            self.alert("认不出队长", msg)
            return False
        self.log_info(f"「选择队友」页：队长「{name}」· 流派「{self.style}」"
                      "（已写回下拉）", notify=True)
        return True

    # ---------- 中途接手：点日历识别队长（2026-12-30 恢复） ----------

    CAPTAIN_ALERT_TITLE = "认不出队长"
    CAPTAIN_RETURN_MAX = 8         # 点「返回」的上限，防止点不动时无限循环

    def style_pending(self):
        """还在等识别队长吗？"""
        return bool(getattr(self, "_style_pending", False))

    def probe_captain_from_calendar(self, texts):
        """读日历页左上角「XX的训练计划」里的队长名；不是日历页 → None。"""
        if not self.is_training_plan(texts):
            return None
        return self.read_plan_captain(texts)

    def resolve_style_by_calendar_name(self, name):
        """日历拿到队长名字 → 查表定流派 → 写回两个下拉。"""
        if not self.remember_captain(name):
            return False
        self.log_info(f"流派：{self.style}（日历队长「{name}」）")
        return True

    def captain_alert(self):
        """识别不出队长：提醒用户并结束本次 run（不许保底继续用默认流派跑）。

        `_abort_reason` 会让主循环下一拍退出；重新点【开始】是一次全新 run
        （`reset_style` 清干净状态、重新识别），不会复用上次失败的 run。
        """
        self._abort_reason = "未能识别到队长（请回到带日历/选择队友页后重新开始）"
        self.log_error("未能识别到队长", notify=True)
        self.alert(self.CAPTAIN_ALERT_TITLE, "未能识别到队长")
        return False

    def _looks_like_calendar_host(self, texts):
        """这一页能不能点左上角日历：只认页面身份（训练日主页 / 出行首页）。

        不拿「顶栏有日期」当判据 —— 结算/过场/地点内页也有顶栏日期，但左上角
        不是日历（2026-12-31 实跑：结算页被误当带日历页，点空后报未能识别到队长）。
        页面判据在 `training/pages.py`（唯一出处）。
        """
        from src.tasks.training import pages
        return (pages.is_page(self, texts, "training_hub")
                or pages.is_page(self, texts, "go_out"))

    def _resolve_style_step(self, texts):
        """中途接手的一步：返回带日期的页 → 点日历 → 读名字 → 写回下拉。

        也在「选择队友」页直接读指导徽章：开局停在准备页后半段（选择笔记 /
        选择器材）点开始时，点左上角《 回到选择队友页读徽章+队伍能力，
        不把它当一局中途去点日历。
        返 True = 这一拍处理完了（主循环别进 handler）。
        """
        # 2026-12-30 实跑（17:00 从大厅点开始）：上一局刚回大厅（或用户在大厅点
        # 开始）开的是一次新 run（_round_no=1），不在「选择队友」页被当成了中途
        # 接手 → 点返回 8 次，把大厅右上角菜单页点开乱点后报「未能识别到队长」。
        # 大厅没有日历，直接按配置定流派、交回主循环走正常开局。
        if self.is_lobby(texts):
            self._style_pending = False
            self._style_probe_state = None
            if self.resolve_style_by_config():
                self.log_info(f"大厅开局：按配置流派「{self.style}」走正常开局")
            return False
        state = getattr(self, "_style_probe_state", None) or "返回"
        if self.is_announcement(texts):
            return self.handle_announcement(texts)
        if state == "返回":
            if self._start_at_team_page(texts):
                self._style_pending = False
                self._style_probe_state = None
                self.resolve_style_from_team_page(texts)
                return True
            if self._looks_like_calendar_host(texts):
                self._style_probe_state = "点日历"
                self.log_info("已回到带日历的页面 → 点左上角日历")
                return True
            from src.tasks.training import pages
            page, _ = pages.classify_page(self, texts)
            prep = self.match_text(texts, ("选择笔记", "选择器材"))
            if page is None and prep is None:
                # 未登记的过渡/结算/提示页（如奖励结算带「跳过」）：不是迷路页，
                # 交回主循环按正常 handler 推进（点跳过/关闭等），别盲点返回/日历。
                return False
            tries = getattr(self, "_style_return_tries", 0)
            if tries >= self.CAPTAIN_RETURN_MAX:
                self._style_pending = False
                self.captain_alert()
                return True
            self._style_return_tries = tries + 1
            # 准备页（选择笔记 / 选择器材）的返回在左上角《，右上角没有箭头；
            # 先点页面上的退出控件，没有才点右上角返回箭头。
            exit_control = self.find_exit_control(texts)
            if exit_control is not None:
                self.click_box(exit_control, after_sleep=0.6)
            else:
                self.click_back(after_sleep=0.6)
            self.log_info(f"队长识别：点返回（第 {self._style_return_tries} 次）")
            return True
        if state == "点日历":
            self.click_calendar(after_sleep=0.8)
            self._style_probe_state = "抓名字"
            return True
        if state == "抓名字":
            name = self.probe_captain_from_calendar(texts)
            if name:
                self._style_pending = False
                self._style_probe_state = None
                if self.resolve_style_by_calendar_name(name):
                    return True
                self.captain_alert()
                return True
            tries = getattr(self, "_style_calendar_tries", 0) + 1
            self._style_calendar_tries = tries
            if tries >= 3:
                self._style_pending = False
                self.captain_alert()
                return True
            self.click_calendar(after_sleep=0.8)
            return True
        return False

    def outing_used(self):
        """今天的额外出行机会用过了吗？"""
        return bool(self.day_state().outing_done)

    def mark_outing_used(self):
        """标记今天的额外出行机会已用。

        **置位点只有一个：真的看到地图的那一拍**（`weekend.handle_weekend`）。
        2026-11-03 之前是在 `handle_training_day` 点完「出行」就置位，于是
        点空了也算用过 —— 周五（野上泷额外周末）当天再也进不去地图：
        `handle_go_out` 对非周末的 `outing_done` 是直接 `exit_page()`。
        改成「进门才算」以后，点空了下一拍还能重试。
        """
        self.day_state().outing_done = True

