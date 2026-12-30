"""餐厅（打工）：**地点模块**。

用户 2026-11-01 的架构（见 `docs/ARCHITECTURE.md`）：
每个地点有自己的模块，只管自己的判断（内页判据 + 做什么 + 自己的状态）。

餐厅的规则（用户口径，**通用**，不分流派）：
1. 默认选**当服务员**（右边、耗精力、零用钱++）；
2. **桌游GM**（左边、不耗精力）的队友比当服务员**多两个及以上** → 优先桌游GM
   （2026-11-03 用户口径；差 1 个仍然选当服务员）；
3. 体力/精力不够那张 → 改选另一张（`option_selectable`）。

2026-10-31 补两条：
- 精力取**整帧 OCR**（`top_bar(texts)`）。裁剪顶栏重 OCR 会丢斜杠，
  stamina 恒为 None，这条规则等于没实现（餐厅实跑：23/130 仍去点 25 的卡）；
- `blocked_activities()`：详情弹窗说过「精力不足」或「前往」点不动的卡，
  今天不再选。
- 队友个数按**脸**数（`parsers.mate_face_count`，2026-11-03）：现版本的队友条是
  「深蓝胶囊 + chibi 头像」，旧兜底只能给「有/没有」，2 人 vs 1 人被读成平局。

2026-11-03 20:37 实跑补一条（`logs/events/1103-203745_handle_restaurant.jpg`）：
数脸本身是准的（左卡 2 张脸、右卡 0 张），**是「数不到就退回深蓝兜底」这条把人数加脏了** ——
右卡自己的深蓝**背心图标**正好落在兜底那条带里（深蓝占比 0.107 > 0.08 阈值），被记成 1 个队友；
左卡的骑士图标 0.075 刚好没过线 → 「2 人 vs 0 人」读成「2 人 vs 1 人」，差 1 不够 2，
用户这条规则在**每一局**都不生效（日志 15 次餐厅决策：当服务员 恒为 1 人）。
所以兜底改成**整页一个脸都没数到**才用（见 `card_mate_counts`）。
"""

import re

from src.tasks.training import season
from src.tasks.training.constants import WORK_STAMINA_COST
from src.tasks.training.strategy import styles
from src.tasks.training.strategy.context import WorkContext
from src.tasks.ui import labels

# 地点名（地图上的按钮文字 / 状态里的键）
PLACE = "餐厅"

# 退出餐厅的兜底坐标（右上角返回）。通用层不认识这一页长什么样。
EXIT_COORDS = (0.945, 0.040)


class RestaurantPlace:
    """餐厅的判断与状态。**不点击**，只给判断。"""

    # 桌游GM 比当服务员多几个人才改选左边（用户 2026-11-03 口径：多两个）。
    MATE_MARGIN = 2

    # ---------- 页面判据 ----------

    def restaurant_page(self, texts):
        """这是不是餐厅内页？"""
        titles = (labels.RESTAURANT_TITLE if season.is_winter(self)
                  else labels.RESTAURANT_TITLE_EASTERN)
        return self.match_text(texts, titles) is not None

    # ---------- 选哪张卡（纯判断） ----------

    def restaurant_order(self, texts, allow_fallback=True):
        """打工两张卡的点击顺序：**能选的优先** → **急招卡优先** → 默认当服务员
        → 桌游GM 多 2 人才改。

        返回选项名的元组（空的元组 = 没有可选的卡）。

        - 先看这张卡现在**能不能选**（`option_selectable`）：界面提示不可用、
          或精力不够它标的消耗 → 不可选；
        - 卡片上有「急招！」标签 → 那张卡排第一（周末餐厅打工双倍，
          2026-11-13 用户口径）；
        - 急招卡不可选时：
          - `allow_fallback=True`（今天主计划就是餐厅）→ 改选另一张（桌游GM）；
          - `allow_fallback=False`（急招临时插队）→ 返回空，退出餐厅，回原计划。
        - 没有急招时：两张都可选 → 默认当服务员（右边、零用钱++）；
          只有桌游GM 的队友比当服务员多 `MATE_MARGIN`（2）个及以上才改选左边
          （用户 2026-11-03 口径，差 1 个仍然选当服务员）。
        当服务员默认按 `WORK_STAMINA_COST`（25）算消耗、桌游GM 按 0（不耗精力），
        卡片上写明消耗时以卡片为准。
        """
        opts = self.texts_in_region(texts, "weekend_options")
        options = (labels.RESTAURANT_OPTIONS if season.is_winter(self)
                   else labels.RESTAURANT_OPTIONS_EASTERN)
        found = []
        for name in options:
            box = self.exact_text(opts, (name,)) or self.match_text(opts, (name,))
            if box is not None:
                found.append(box)
        if not found:
            return options

        stamina = self.top_bar(texts).get("stamina")
        blocked = self.blocked_activities()
        counts, how = self.card_mate_counts(found)
        ranked, why = self.restaurant_preference(found, counts)
        urgent = self.restaurant_urgent_card(texts, found)
        # 训练流·周六「看一眼」趟（地图缺口大才进来的）：只打「单卡 ≥3 人」的高收益工。
        # 两张卡分散（2+2）= 普通工资，不如地图上的另一个地点 —— 返回空，走
        # 「没有可选的卡」的退出路径，交回地图决定下一步；周日精力花光没法补，
        # 那天根本不会走到这里（map.py 直接选另一个地点）。
        # 急招插队趟不看这条（双倍工资本身就不亏）。
        ctx = WorkContext(
            style=self.style,
            allow_fallback=allow_fallback,
            week=self.current_day()[0],
            gap=self.weekend_gap() or 0,
            row_gap=int(self.config.get("训练流-周末划船缺口")),
            mate_counts=tuple(counts),
        )
        ok, why = styles.style_spec(self.style).accept_work_card(ctx)
        if not ok:
            self.log_info(why)
            return ()
        if not allow_fallback:
            # 插队趟（因地图急招才进餐厅）：**只认急招卡**。
            # 认不出 → ranked 为空，走下面「没有可选的卡」统一退出；
            # 认得出但不可选 → usable 为空，走下面「急招卡不可选」统一退出。
            ranked = [urgent] if urgent is not None else []
            why = (f"急招！{urgent.name.strip()}双倍" if urgent is not None
                   else "急招插队，但没认出急招卡")
        elif urgent is not None:
            # 主计划趟（本来就要来餐厅）：急招优先；吃不到就按原顺序改选另一张。
            ranked = [urgent] + [b for b in ranked if b is not urgent]
            why = f"急招！{urgent.name.strip()}双倍"
        free = [b for b in ranked if b.name.strip() not in blocked]
        if not free:
            self.log_warning(
                f"餐厅：没有可选的卡（今天点不动 {sorted(blocked) or '无'}）")
            return ()
        usable = [b for b in free
                  if self.option_selectable(
                      b, texts, stamina, self.restaurant_card_cost(b, found))]
        if urgent is not None and urgent not in usable:
            if not allow_fallback:
                self.log_info("餐厅：急招卡不可选，且这趟是急招插队 → 退出回原计划")
                return ()
            if not usable:
                self.log_info("餐厅：急招卡不可选，另一张也不可选 → 退出")
                return ()
            self.log_info(f"餐厅：急招卡不可选 → 改 {usable[0].name}（普通工资）")
        detail = "、".join(
            f"{b.name}={counts[found.index(b)]}人"
            f"{'' if b in usable else '（不可选）'}"
            for b in ranked)
        if not usable:
            tail = "都不可选，按同一顺序试"
        elif usable[0] is ranked[0]:
            tail = f"→ {usable[0].name}"
        else:
            tail = f"→ {ranked[0].name}不可选，改 {usable[0].name}"
        self.log_info(f"餐厅：{detail}（队友按{how}）｜精力 {stamina}"
                      f"｜今天点不动的 {sorted(blocked) or '无'}"
                      f"｜{why} {tail}")
        return tuple(b.name for b in (usable or free))

    def restaurant_urgent_card(self, texts, found):
        """「急招！」贴在哪个打工卡上？返回那张卡的文本框，认不出返回 None。

        2026-11-12 00:24 实拍（GM急招）：橙色标签在桌游GM 图标左侧，
        但脚本按旧规则点了当服务员，双倍工资没吃到。标签本身不写卡名，
        所以按位置认：取离「急招」文本框中心最近的那张卡。
        """
        urgent = next((t for t in texts or []
                       if "急招" in t.name.replace(" ", "")), None)
        if urgent is None or not found:
            return None
        ucx = urgent.x + urgent.width / 2
        ucy = urgent.y + urgent.height / 2
        return min(found, key=lambda b: (b.x + b.width / 2 - ucx) ** 2
                                      + (b.y + b.height / 2 - ucy) ** 2)

    def restaurant_preference(self, found, counts):
        """两张卡的优先顺序（`counts` 与 `found` 同序）→ (顺序, 选它的一句话原因)。

        用户 2026-11-03 口径：**默认当服务员**；桌游GM 的队友比当服务员多
        `MATE_MARGIN` 个及以上才把桌游GM 排到前面（「左边的队友比右边的多两个
        优先选左边」）。名字认不出时按位置理解：右边 = 当服务员、左边 = 桌游GM。
        """
        servant = next((b for b in found if "当服务员" in b.name), None)
        gm = next((b for b in found if "桌游GM" in b.name), None)
        if servant is None or gm is None:
            servant = max(found, key=lambda b: b.x)     # 右边默认当服务员
            gm = min(found, key=lambda b: b.x)
        if gm is None or servant is None or gm is servant:
            return list(found), "只有一张卡"
        diff = counts[found.index(gm)] - counts[found.index(servant)]
        if diff >= self.MATE_MARGIN:
            return ([gm] + [b for b in found if b is not gm],
                    f"桌游GM 队友多 {diff} 人")
        return ([servant] + [b for b in found if b is not servant],
                "队友一样多" if diff == 0 else f"桌游GM 只多 {diff} 人，不够 {self.MATE_MARGIN} 人")

    def restaurant_card_cost(self, box, found):
        """这张卡没写明消耗时的默认精力消耗：当服务员耗、桌游GM 不耗。"""
        if "桌游GM" in box.name:
            return 0
        if "当服务员" in box.name:
            return WORK_STAMINA_COST
        right = max(found, key=lambda b: b.x)
        return WORK_STAMINA_COST if box is right else 0

    def card_mate_counts(self, found):
        """两张卡各挂几个队友 → (与 `found` 同序的人数, 用的哪套判据)。

        **先数脸，只要有一张卡数到脸，就只认脸**：现版本（深蓝胶囊 + chibi）的这个
        判据在真帧上是准的（2026-11-03 四帧实跑：2/0、1/0、2/0 全对）。

        旧版深蓝兜底（`mates_on_card`）**只在整页一个脸都没数到**时才用 —— 它分不清
        「队友标记」和「卡片自己的图标」，而现版本每张卡的图标都是深蓝的：
        实跑帧 `logs/events/1103-203745` 里当服务员头顶 0 张脸，背心图标却让兜底那条带
        的深蓝占比到 0.107（阈值 0.08）→ 白送 1 个队友，2 人 vs 0 人变 2 人 vs 1 人，
        「桌游GM 多两个就选左边」永远差 1 个。数到脸就不许再走兜底，这个加法就没了。

        判据本体在 `parsers.option_mate_counts`（公园三个图标用的是同一套视觉，
        2026-11-08 起两边共用，不各写一份）。
        """
        return self.option_mate_counts(found)

    def option_selectable(self, box, texts, stamina=None, default_cost=0):
        """这张打工卡现在能不能选。

        两个判据都来自界面，而不是硬写一个精力门槛：
        1. 卡片附近写明「精力不足 / 无法选择 / 不可」→ 不可选；
        2. 卡片自己标了消耗（`精力-30`）时，当前精力不够它 → 不可选；
           卡片没写消耗时按 `default_cost` 估（右边 = `WORK_STAMINA_COST` 25，
           左边 = 0，因为不耗精力的是左边那张）。
        """
        if box is None:
            return False
        for t in texts:
            s = t.name.replace(" ", "")
            if not any(k in s for k in ("不足", "不可", "无法")):
                continue
            if abs((t.y + t.height / 2) - (box.y + box.height / 2)) < box.height * 2.5:
                return False
        cost = self.card_stamina_cost(box, texts)
        if cost is None:
            cost = default_cost
        return stamina is None or stamina >= cost

    def card_stamina_cost(self, box, texts):
        """卡片上写的精力消耗（「精力-20」/「消耗20精力」），读不到返回 None。

        「精力+30」「精力恢复20」这类是**收益**不是消耗，必须排除 ——
        否则会给一张回精力的卡判出「要花 30 精力」，把好选项挡掉。
        """
        if box is None:
            return None
        best = None
        for t in texts:
            s = t.name.replace(" ", "")
            if "精力" not in s:
                continue
            if any(k in s for k in labels.GACHA_CLEAR_EXCLUDE) or "+" in s:
                continue
            if abs((t.y + t.height / 2) - (box.y + box.height / 2)) > box.height * 2.5:
                continue
            if abs((t.x + t.width / 2) - (box.x + box.width / 2)) > box.width * 1.2:
                continue
            m = (re.search(r"精力\D{0,3}(\d{1,3})", s)
                 or re.search(r"(\d{1,3})\D{0,3}精力", s))
            if m:
                best = int(m.group(1))
        return best
