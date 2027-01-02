"""商店、公园、步行街、游戏厅、外出。

从 TrainingTask 拆出；方法仍通过 self 访问任务状态。
禁止在这里 import TrainingTask（循环依赖），需要类时用 handler.__name__ 判断。

炒股（天赋「股神!」）、钓鱼、写小说题材、做饭这些**角色天赋事件**
2026-11-05 起归 `handlers/talent.py`，不在这里。
"""

import re
import time

from src.tasks.ui import labels
from src.tasks.training import attributes, codex, config_spec, params, roster, season, winter_review
from src.tasks.training import pages as page_registry
from src.tasks.training.constants import SHOP_SEASON_WEEKS
from src.tasks.training.places import activities
from src.tasks.training.places import shop
from src.tasks.training.places import street
from src.tasks.training.strategy import styles
from src.tasks.training.strategy import gacha_fields


def gacha_reason_text(cards, best):
    """每张卡不买的理由，一行给监控「最近事件」（2026-12-14 用户口径）。

    用户在步行街看到一张金卡没买、界面一闪就过，看不出为什么；这里把
    候选判断已经算好的 `reject`（缺口不足 / 买不起 / 探卡池只买…）拼出来。
    没 reject 又不是 best 的卡 = 符合条件但输给了更好的那张。
    """
    picked = best["name"] if best else None
    notes = []
    for c in cards:
        if c is best:
            continue
        why = c.get("reject") or (f"未选中，选了「{picked}」" if picked else "未选中")
        notes.append(f"{c['name']}({c['quality']})：{why}")
    text = "；".join(notes)
    # 时间线详情只有一行（不换行），超长会把结果列挤出卡片；完整版在日志里。
    return text if len(text) <= 90 else text[:89] + "…"


def _clean_shop_supply_label(text):
    """清洗商品名里粘连的「补给」角标后缀，但绝不能删掉商品名自带的「补给」二字。

    2027-01-02 用户日志实证：详情标题「豪华补给箱」被旧的 replace("补给","") 删成
    「豪华箱」→ 图鉴查无此名 → 卡面残名「给箱」被误判真未知暂停 600+ 秒。
    规则：图鉴精确全名原样保留；只去掉末尾粘连的独立「补给」后缀（如 防守秘籍补给）。
    """
    raw = (text or "").strip()
    if not raw:
        return ""
    if codex.lookup(raw):
        return raw
    if raw.endswith("补给") and len(raw) > 2:
        return raw[:-2]
    return raw


class WeekendHandlers:

    # 训练流周末首页「出行」头几拍先等：加训页的横幅/上一格「训练」按钮
    # 可能比主按钮「出行」晚画出来；这一拍只有「出行」会被 `_is_go_out`
    # 误认成周末首页，直接点就错过当天加训（2027-01-01 用户口径）。
    GO_OUT_SETTLE_TICKS = 2

    # 扭蛋页「连续几拍读不到卡就放弃」的阈值。
    # 2026-11-01 15:09 实跑：卡面文字先画出来、价格药丸后画出来，中间那一拍
    # 旧判据（2 拍）正好卡在「卡面在、价格没有」这个中间态上 → 退出，白丢一次扭蛋。
    # 现在放宽到 4 拍（≈3.2 秒），末尾还有「再等一拍 1.2 秒」的兜底。
    GACHA_EMPTY_LIMIT = 4

    # 2026-12-25 实拍：购买后弹「购买并使用」剧情，回店那拍卡片不完整且
    # items 解析为空；空帧继续等几拍，不当作「本页没有可买的」去上滑/关店。
    # 2026-12-31 用户口径：字段缺失的卡不再整帧等拍子，直接点详情二次确认；
    # 只有完全没卡可点的空帧才按这个上限等。
    SHOP_EMPTY_WAIT_TICKS = 3
    # 2026-12-26 实拍：横幅「效果提升/丰收盛典」盖货架持续 1~2 秒（3~5 拍）。
    # 横幅拍单独计数（不再吃掉卡片不完整额度），上限放宽到 10 拍（≈3 秒）防卡死。
    SHOP_BANNER_WAIT_TICKS = 10
    # 残缺卡点详情补全（价格/名字）：同一张卡最多试 2 次，仍缺字段就不再空转点击。
    SHOP_RECONFIRM_MAX = 2
    # 点详情后标题对不上（动画/转场中）不算确认失败，按这个拍数容忍重试，
    # 免得进店/买完后的动画把确认次数吃光（旧逻辑先等 4 拍避开动画）。
    SHOP_RECONFIRM_MISS_MAX = 4

    # 地点详情弹窗的「前往XXX」：公园点「划船」只是打开详情，还要再点这个。
    # 2026-11-01：原来是一个正则塞了 9 个地点名（住在通用层里 → 新增地点就要改
    # 通用层，而且「前往游戏厅」这种从没见过的组合也会被匹配）。
    # 现在每个地点模块给自己的正则（`places/activities.py`），这里只管找。
    ACTIVITY_GO = activities.PARK_GO
    ACTIVITY_GO_ALL = (activities.PARK_GO, activities.RESTAURANT_GO,
                       activities.ARCADE_GO, activities.SHOP_GO,
                       activities.STREET_GO)

    def handle_activity_go(self, texts):
        """地点详情弹窗：右下「前往划船 / 前往野餐」才是真正进入。

        坑（2026-10-26）：公园点「划船」只弹出详情（推荐属性 / 随机属性+10 /
        前往划船），必须再点「前往划船」。旧流程没有这个二级确认，
        于是停在详情页、每拍点屏幕中央都没反应，最后被卡死检测停掉。

        坑（2026-10-31 12:13 实跑，餐厅）：精力只剩 23/130，右卡「当服务员」
        的详情弹窗写着「精力不足 ⚡25」，「前往当服务员」是**灰的**。旧代码把它
        当普通按钮连点 4 分钟（每拍 OCR 有细抖动，`_no_change` 计数被复位，
        连「3 轮点不动就停任务」都没触发）。现在两级判据：弹窗自己说不足、
        或同一个「前往」点过一次画面没变 → **不点**，退出弹窗并把这张卡记成
        今天不可选；下一拍回到卡片页会自动改选另一张（桌游GM 不耗精力）。
        """
        target = self.find_go_button(texts, self.ACTIVITY_GO_ALL)
        if target is None:
            self._activity_go_key = None
            return False
        reason = self.activity_go_blocked(target, texts)
        if reason:
            name = self.block_activity(target.name)
            self.log_warning(
                f"「{target.name.strip()}」点不动（{reason}）→ 退出详情，改选「{name}」以外的卡",
                notify=True)
            self.close_activity_detail()
            return True
        self.click_box(target, after_sleep=0.9)
        self.log_info(f"地点确认：{target.name.strip()}")
        return True

    # 详情弹窗里「这个按钮现在点不动」的文字证据（2026-10-31 餐厅实测「精力不足」）。
    # 「体力不足」是同一状态的别名（旧文案/玩家说法），留着不冲突。
    BLOCKED_HINTS = ("精力不足", "体力不足", "条件不足", "无法选择", "无法前往",
                     "不可选择", "尚未满足")

    def activity_go_blocked(self, target, texts):
        """这个「前往XXX」现在点不点得动：点得动返回 None，否则返回原因。"""
        for t in texts:
            s = t.name.replace(" ", "")
            if not any(k in s for k in self.BLOCKED_HINTS):
                continue
            dy = abs((t.y + t.height / 2) - (target.y + target.height / 2))
            if dy < self.height * 0.25:
                return s
        # 上一拍点过**同一个**按钮、画面文字却一模一样 → 这个按钮对本页无效。
        # 比 flow 的 `_no_change` 靠谱：后者按整页指纹算，OCR 抖一下就被复位。
        key = (target.name.strip(), self._signature(texts))
        if getattr(self, "_activity_go_key", None) == key:
            return "上一下点了没反应"
        self._activity_go_key = key
        return None

    def block_activity(self, go_text):
        """「前往当服务员」→ 把选项名「当服务员」记成今天不可选。"""
        option = re.sub(r"^前往", "", go_text.strip())
        self.blocked_activities().add(option)
        return option

    def blocked_activities(self):
        """今天已经证实点不动的打工选项。

        挂在当天实例上：跟着「第N周 + 星期X」一起重置（`day_state()`），
        不落盘、不跨天。
        """
        return self._ensure_day().blocked

    # 地点详情弹窗右上角的 ×：2026-10-31 实测（餐厅 / 1549x871）在 (0.87w, 0.19h)。
    # 图上就是一个叉，OCR 读不到，所以先试文字、再按坐标兜底。
    ACTIVITY_CLOSE = (0.870, 0.195)

    def close_activity_detail(self, after_sleep=0.6):
        """关掉地点详情弹窗、退回卡片页 —— 别直接退出地点，那样就没法改选另一张。

        退出类按钮走 `labels.BUTTONS["exit_hatch"]`（全等匹配，2026-11-01 统一）：
        原来这里写的是 `click_text(("关闭","取消","返回"))`，那是**包含**匹配，
        正文里出现「返回」两个字也会被点；改成全等之后认不出来还有下面的坐标兜底。

        兜底坐标由**调用方**给（通用层不认识这个弹窗长什么样）。
        """
        if self.click_button("exit_hatch", after_sleep=after_sleep, must=False):
            return True
        self.exit_with_coords(self.ACTIVITY_CLOSE, after_sleep=after_sleep,
                              what="地点详情")
        return True

    def mark_visited(self, place):
        """地点内页真的打开后才登记「今天去过」。

        2026-10-26 用户反馈：在地图上点了「公园」，页面其实没打开，
        但旧代码点击前就 `visited.add(place)`，结果整天的公园都被跳过。
        现在只在各地点 handler 识别到自己的内页标题时登记。

        这里直接写当天实例，**不**走 `day_state()` —— 后者按顶栏日期判断，
        地点内页如果读不到顶栏会重建整个状态，把 visited 清空。
        （`day_state()` 现在已经修成「读不到日期就沿用旧状态」，但
        `_ensure_day()` 更稳：登记不该依赖「读得到日期」。）
        """
        self._ensure_day().visited.add(place)

    def leave_street(self, after_sleep=0.5):
        """退出扭蛋页：先找文字退路，再点右上角 ↩。

        2026-10-26 实测（1349x759）：**买完卡的详情页**底部有「放弃」，
        点它立即回到周末首页，「放弃」中心约 (0.346w, 0.896h)。

        退出类按钮走 `labels.BUTTONS["exit_hatch"]`（全等匹配）：两个页面各自
        只出现其中一个词，合成一个集合不改行为；同屏出现时「关闭」优先。

        兜底坐标由**步行街模块**给（`StreetPlace.EXIT_COORDS`）——
        通用层不认识这一页长什么样（2026-11-01）。
        """
        # 主动退出扭蛋页：刷新待重判标记作废，下次进来是新的机会。
        self._gacha_refresh_pending = False
        if self.click_button("exit_hatch", after_sleep=after_sleep, must=False):
            return
        self.exit_with_coords(self.EXIT_COORDS, after_sleep=after_sleep,
                              what="步行街")

    def handle_restaurant(self, texts):
        """餐厅内页：打工二选一（当服务员 / 桌游GM）。

        用户 2026-11-03 / 2026-11-13 口径（**通用**，不分流派）：
        0. 卡片上有「急招！」→ **优先那张**（周末餐厅打工双倍）；
        1. 默认选**当服务员**（右边、耗精力、零用钱++）；
        2. **桌游GM**（左边）的队友比当服务员多两个及以上 → 优先桌游GM；
        3. 精力不够那张 → 改选另一张（规则细节在 `places/restaurant.py`）。
        4. 急招卡不可选时：
           - 这一趟是今天的主计划（`current_step.urgent=False`）→ 改打桌游GM；
           - 这一趟是急招临时插队（`urgent=True`）→ 退出，回原计划。
        """
        if not self.restaurant_page(texts):
            return False
        self.mark_visited("餐厅")
        step = self._ensure_day().current_step
        allow_fallback = not bool(getattr(step, "urgent", False))
        order = self.restaurant_order(texts, allow_fallback=allow_fallback)
        if not order:
            mode = "急招插队" if not allow_fallback else "原计划"
            self.log_warning(f"餐厅：{mode}，没有可选的卡 → 退出餐厅",
                             notify=True)
            self.exit_page()
            return True
        return self.choose_option(texts, order)

    def handle_park(self, texts):
        """公园内页：散步（零用钱+）/ 划船（属性+）/ 野餐（精力++）。

        实机（2026-10-26 debug 包）：三个**圆形图标**按钮，名字和效果都在图标下方
        （「划船 属性+」），页顶有「在公园干点什么好呢?」。
        旧判据 `labels.PARK_TITLE = ("在公园", ...)` 依赖「在公园」三个字，
        但实际文案是「在公园干点什么好呢?」整句 —— 整句 OCR 时「在公园」不是独立框，
        match_text 的子串匹配靠"整段拼接"兜底才能命中，命中后返回的是**最长的框**
        （整句话），click_box 会点到句子中间，什么都点不到 → 卡死。

        现在改成：标题只当**判据**（有「公园」相关字样 + 有三个圆形选项就处理），
        实际点击永远走选项文字框（散步/划船/野餐）。
        """
        if not self.park_page(texts):
            return False
        order = self.park_order(texts, self.style)
        ok = self.choose_option(texts, order)
        if ok:
            self.mark_visited("公园")
        return ok

    def handle_shop(self, texts):
        """商店：按「商店购买策略」买；买得起就多买几件，买不动了才关店。

        实机界面（2026-10-26）：
        - 左侧商品卡：名称 + 剩余数量 + 价格（100 / 60 / 45），**卡片底色 = 品质色**；
        - 右侧是选中商品的详情和**黄色购买条**（价格就在条上）；
        - 右上角 X 关闭；顶栏金币是专注条右边那个独立数字。

        用户口径（2026-11-08）：
        - 第 7 周之前只买 0 元商品（红包）；第 7 周以后按 红包 → 彩 → 金 → 紫；
        - 精力类商品垫底 + 过三类门槛，只买符合条件的（`pick_shop_item`）；
        - **不清空**：只按策略买合适的，买不动了才关店。
        所以这里一拍只买**一件**：买完不关店，下一拍重新 OCR 再决定。
        """
        if not self.shop_page(texts):
            return False

        # 确认真的进到商店页了才记「今天逛过」。点空不算（2026-10-30 15:04:04
        # 点在顶栏「新品上市」上），那样当天该允许再试一次。
        # 手动在店里起任务时 `_shop_try_key` 还是 None → 用当前日期兜底，
        # 否则关店后这一页还会再判一次「有标签 → 进店」。
        entry_key = (getattr(self, "_shop_try_key", None)
                     or self.current_day(texts))
        if getattr(self, "_shop_day", None) != entry_key:
            self._shop_empty_ticks = 0
            self._shop_banner_ticks = 0
            self._shop_reconfirm_fail = {}
            self._shop_reconfirm_miss = {}
            self._shop_verified_cards = {}
            # 2026-12-25 用户口径：冻结跳过名单不释放（跨天保留）；
            # 温度到寒冷（≥ -20℃）时忽略名单（见下方过滤处），仍低温照名单跳过。
            if not isinstance(getattr(self, "_shop_frozen_names", None), set):
                self._shop_frozen_names = set()
            self._shop_title_miss = {}
            self._winter_shelf_acc = {}
            self._winter_shelf_recorded = False
            # 2027-01-01 用户口径（识别 / 购买 / 库存分开）：
            #   识别 = 刷新「本次到店货架记忆」`_shop_visit`（带页码、成交扣减）；
            #   购买 = 每拍从「当前屏 + 整架记忆」里按 pick_shop_item 全局挑第一名：
            #          在当前屏就买，只在另一页就切到那一页买（不拿眼前低优先级凑合）；
            #   离店 = 两页和整架记忆都没有可买的才离店，把记忆写进跨天库存表。
            self._shop_page = None              # 当前页 1 / 2（由滑动动作决定）
            self._shop_seed_pages = set()       # 进店扫描已识别的页
            self._shop_seeded = False           # 进店两页是否都已识别
            self._shop_nav_miss = {}            # 按记忆找货但扑空的次数（防死循环）
            self._shop_visit = {}               # 本次到店货架记忆
            self._shop_visit_touched = False    # 本次到店是否识别过可信货架
            self._shop_browse_empty = set()     # 合并记忆也空货时已确认过的页
        self._shop_day = entry_key

        # 2027-01-01 用户口径：中间固定区域蓝底白字「商品已售罄」= 全部售罄 → 直接关店。
        if self.shop_sold_out(texts):
            self.log_info("商店：全部商品已售罄 → 关店")
            self.finish_shop(texts)
            return True

        # 2026-12-25 用户口径：有时打开商店首屏不在第一位商品上（沿用上次滚动位置）。
        # 新版货架进店先下滑一次对齐到第一个商品（只允许一次，不循环），再 OCR 识别。
        if (getattr(self, "_shop_page", None) is None
                and self.match_text(texts, "本期商店已补给") is not None):
            self._shop_page = 1
            self.log_info("商店：进店回到第一页对齐第一位商品")
            self._shop_swipe(up=False)
            return True

        page = getattr(self, "_shop_page", None) or 1
        policy = self.config.get("商店购买策略")
        money = self.read_money(texts)
        items = self.shop_items(texts)
        info = getattr(self, "_shop_parse", None) or {}
        banner_over = bool(info.get("banner_over"))
        # 横幅盖住货架时卡片可能整张消失（只读到 4~5 张也像「完整」）：
        # 2026-12-26 实拍防守秘籍++被「效果提升」盖住漏读 → 误判本页没可买的直接上滑关店。
        # 横幅拍单独等（不消耗卡片不完整额度、不拿被遮的货架做买/翻页决定），
        # 上限 SHOP_BANNER_WAIT_TICKS 拍防异常常驻横幅卡死。
        if banner_over:
            bt = getattr(self, "_shop_banner_ticks", 0) + 1
            self._shop_banner_ticks = bt
            if bt == 1:
                # 2026-12-25 用户口径：事件横幅等休眠帧不再 sleep 等横幅消失。
                self.log_info("商店：活动横幅「"
                              + "、".join(info.get("banners") or ())
                              + "」盖住货架 → 未识别商品点详情二次确认")
                self.log_info("商店：横幅遮挡货架 → 等下一拍重识别")
            if bt <= self.SHOP_BANNER_WAIT_TICKS:
                return True
            if bt == self.SHOP_BANNER_WAIT_TICKS + 1:
                self.log_warning(
                    f"商店：横幅连续 {bt} 拍仍未消失 → 按已解析商品继续"
                    "（不更新待买清单）")
        else:
            self._shop_banner_ticks = 0
        ready = bool(info.get("complete")) and not banner_over
        if ready:
            self._shop_empty_ticks = 0
        else:
            # 2026-12-31 用户口径：字段缺失的卡不整帧等拍子，直接进下方
            # 「点卡片读右侧详情」二次确认；只有完全没卡可点的空帧
            # （剧情弹窗 / 切页瞬间）才等几拍，不当作「本页没有可买的」关店。
            if not items and not (info.get("cards") or []):
                empties = getattr(self, "_shop_empty_ticks", 0) + 1
                self._shop_empty_ticks = empties
                if empties <= self.SHOP_EMPTY_WAIT_TICKS:
                    if empties == 1:
                        self.log_info("商店：没解析到卡片/商品 → 再等下一拍")
                    return True
            else:
                self._shop_empty_ticks = 0
        # 卡名/价格残缺或待档位确认的卡不在 items 里：
        # - 残卡（缺名/缺价）：点详情补全（免费品回填 0 元、缺价从购买条回填）；
        # - 同名碰撞 / 卡面价高于该名档位价（OCR 丢了 +/++）：点详情用标题归一档位。
        # 重试计数键 = (卡面名, 价格)，不用位置（售罄重排会挪位）；验证成功的结果
        # 按同键缓存到本店次，下一拍直接复用，不再每拍重复点详情。
        reconfirm_fail = getattr(self, "_shop_reconfirm_fail", None)
        if not isinstance(reconfirm_fail, dict):
            reconfirm_fail = self._shop_reconfirm_fail = {}
        verified = getattr(self, "_shop_verified_cards", None)
        if not isinstance(verified, dict):
            verified = self._shop_verified_cards = {}
        confirm_keys = {(i.get("name"), i.get("price")) for i in items}
        unconfirmed = False                      # 有卡未确认（待重试或已放弃）→ 不写待买清单
        pending = False                          # 有卡等下一次详情确认 → 本拍别关店/翻页
        reconfirm_miss = getattr(self, "_shop_reconfirm_miss", None)
        if not isinstance(reconfirm_miss, dict):
            reconfirm_miss = self._shop_reconfirm_miss = {}
        for card in (info.get("cards") or []):
            if card.get("sold_out"):
                continue
            needs_detail = bool(card.get("needs_detail"))
            if card.get("complete") and not needs_detail:
                continue
            if card.get("x") is None or card.get("y") is None:
                unconfirmed = True
                continue
            item = {
                "name": card.get("name") or "",
                "price": card.get("price"),
                "quality": card.get("quality") or "未知",
                "hue": card.get("hue", -1),
                "sat": card.get("sat", -1),
                "x": card["x"], "y": card["y"],
                "sold_out": False,
                "stock": card.get("stock"),
                "restocked": card.get("restocked", False),
            }
            key = (item["name"], item["price"])
            cached = verified.get(key) if key[0] else None
            if cached is not None:
                item["needs_detail"] = False   # 已确认过的卡不再被下方重复点详情
                if cached.get("name"):
                    item["name"] = cached["name"]
                if (item.get("price") is None
                        or (item.get("price") or 0) >= 200) \
                        and cached.get("price") is not None:
                    item["price"] = cached["price"]
                    item["price_backfilled"] = True
                for k in ("detail", "detail_category", "stamina_amount"):
                    if cached.get(k) is not None:
                        item[k] = cached[k]
            else:
                if reconfirm_fail.get(key, 0) >= self.SHOP_RECONFIRM_MAX:
                    unconfirmed = True
                    continue
                if not reconfirm_fail.get(key):
                    if needs_detail:
                        self.log_info(
                            f"商店：卡片档位/同名待确认「{item['name'] or '?'}」"
                            "→ 点详情二次确认")
                    else:
                        self.log_info(
                            f"商店：卡片未完整「{item['name'] or '?'}」→ 点详情二次确认")
                item["needs_detail"] = needs_detail
                self.read_shop_details([item], money)
                if (item.get("name") and item.get("price") is not None
                        and (item.get("detail") if needs_detail else True)):
                    verified[key] = {
                        "name": item["name"],
                        "price": item["price"],
                        "detail": item.get("detail"),
                        "detail_category": item.get("detail_category"),
                        "stamina_amount": item.get("stamina_amount"),
                    }
                    reconfirm_miss.pop(key, None)
                else:
                    if (item.get("_title_miss")
                            and reconfirm_miss.get(key, 0)
                            < self.SHOP_RECONFIRM_MISS_MAX):
                        # 动画/转场：标题对不上只耗动画容忍额度，不扣确认次数
                        reconfirm_miss[key] = reconfirm_miss.get(key, 0) + 1
                        if reconfirm_miss[key] == 1:
                            self.log_info(
                                f"商店：「{item['name'] or '?'}」详情标题对不上"
                                "（可能动画/转场中）→ 下一拍重试")
                        unconfirmed = True
                        pending = True
                        continue
                    reconfirm_fail[key] = reconfirm_fail.get(key, 0) + 1
                    unconfirmed = True
                    if reconfirm_fail[key] >= self.SHOP_RECONFIRM_MAX:
                        why = ("缺价格" if item.get("price") is None
                               else "标题/档位未确认")
                        self.log_info(
                            f"商店：「{item['name'] or '?'}」详情二次确认仍{why} → 本店不再尝试")
                    else:
                        pending = True
                    continue
            ck = (item["name"], item.get("price"))
            if (item.get("name") and item.get("price") is not None
                    and ck not in confirm_keys):
                confirm_keys.add(ck)
                # 详情确认已完成 → 清掉 needs_detail，防下方 read_shop_details 再点一次
                item["needs_detail"] = False
                items.append(item)
                if cached is None:
                    self.log_info(
                        f"商店：详情确认补回「{item['name']}」"
                        f"({item['price']}/{item['quality']})")
        # 新版商店（2026-12-24）：一页 3x2 最多 6 件。进店第一屏就是顶部 6 件，
        # 不再一进店就上下翻页（无效点击）；只有当前页没有可买的了才上滑一次翻页。
        winter_shop = (season.is_winter(self)
                       and (self.match_text(texts, "本期商店已补给") is not None
                            or bool(getattr(self, "_winter_shelf_acc", None))))
        shelf_items = items
        guarded = winter_review.guard_active(self)
        # 详情二次确认后整架卡都可信（或原始帧本就完整）才记冬季货架/待买清单：
        # 气泡常驻把第一排第一张吞成残缺帧时，确认补回后仍能更新清单。
        # 数量不足 / duplicate（重影）/ legacy 三关沿用 complete 的口径，
        # 不让残帧覆盖跨天的待买清单。
        shelf_ready = (not banner_over and not info.get("suspicious")
                       and not info.get("duplicate") and not unconfirmed
                       and (ready or (not info.get("legacy")
                                      and len(info.get("cards") or [])
                                      >= self.SHOP_CARD_MIN_COUNT)))
        if shelf_ready and guarded and winter_shop:
            acc = getattr(self, "_winter_shelf_acc", None)
            if not isinstance(acc, dict):
                acc = self._winter_shelf_acc = {}
            for c in (info.get("cards") or []):
                if (c.get("name") and c.get("complete")
                        and not c.get("needs_detail")):
                    acc[c["name"]] = c
            for it in items:
                acc.setdefault(it["name"], dict(it))
            shelf_items = list(acc.values())
            restocked = [i["name"] for i in items if i.get("restocked")]
            if restocked:
                self.log_info("商店：补货生效「" + "、".join(restocked)
                              + "」（丰收盛典：库存+1，可继续买）")
        # catalog 未收录的商品：监控「图鉴」事件 + 存证（在识别出商品列表之后，
        # 不在 read_shop_items 的逐帧解析里触发）。
        # 2026-12-25 用户口径：未识别商品的 0.3 秒×8 休眠帧兜底改为右侧详情
        # 二次确认——不再等重识别，直接由下方 read_shop_details 点卡读大字标题/效果。
        unknown_names = [i["name"] for i in items if not codex.known(i["name"])]
        if unknown_names:
            self.log_info("商店：未识别商品「" + "、".join(unknown_names)
                          + "」→ 点详情二次确认")
        guarded = winter_review.guard_active(self)
        for i in items:
            if not codex.known(i["name"]) and not guarded:
                self.note_unknown_codex(texts, "商品", i["name"])
        # 商品卡不显示效果：逐张点选读右侧详情（只选中、不花钱），
        # 把「类别」从图鉴表换成游戏自己给的效果文案（2026-11-12）。
        self.read_shop_details(items, money)
        if winter_shop:
            acc = getattr(self, "_winter_shelf_acc", None)
            if isinstance(acc, dict):
                for it in items:
                    if it["name"] in acc:
                        acc[it["name"]].update({
                            k: it[k] for k in ("detail", "detail_category",
                                               "stamina_amount", "stock",
                                               "restocked")
                            if k in it})
                shelf_items = list(acc.values())
        page = getattr(self, "_shop_page", None) or 1
        # 本页可信、或在场卡片都已做过详情确认（含重试后放弃的）→ 可用来刷新记忆/翻页。
        page_known = bool(
            not banner_over and not info.get("suspicious")
            and not info.get("duplicate") and not pending
            and (shelf_ready or (info.get("cards") and not unconfirmed)))
        page_clean = page_known and not unconfirmed and not info.get("legacy")
        if page_known:
            # 整架导航到目标页后没在当前屏见到目标商品 → 记一次扑空；
            # 同一件扑空满 2 次（已被补货刷掉）→ 移出本次记忆，不再为它来回翻页。
            nav_target = getattr(self, "_shop_nav_target", None)
            self._shop_nav_target = None
            if nav_target and nav_target not in {i.get("name") for i in items}:
                miss_map = getattr(self, "_shop_nav_miss", None)
                if not isinstance(miss_map, dict):
                    miss_map = self._shop_nav_miss = {}
                n = miss_map.get(nav_target, 0) + 1
                if n >= 2:
                    (getattr(self, "_shop_visit", None) or {}).pop(nav_target, None)
                    miss_map.pop(nav_target, None)
                    self.log_info(f"商店：找「{nav_target}」两次翻页都没见到"
                                  "（已刷新下架）→ 移出货架记忆")
                else:
                    miss_map[nav_target] = n
            # 2027-01-01 用户口径：识别 = 刷新「本次到店货架记忆」（带页码、按页合并）；
            # 购买 = 成交扣记忆；离店 = 记忆整份写进跨天库存表。
            if getattr(self, "_shop_visit", None) is None:
                self._shop_visit = {}
            seed_pages = getattr(self, "_shop_seed_pages", None)
            if not isinstance(seed_pages, set):
                seed_pages = self._shop_seed_pages = set()
            self.shop_visit_merge(items, page, replace=page_clean)
            self._shop_visit_touched = True
            # 进店先把两页都识别一遍（识别完才允许做购买决策）。
            if winter_shop and not getattr(self, "_shop_seeded", False):
                seed_pages.add(page)
                # 扫描时这页本来就挑不出可买的 → 记入已空页，两页都空就直接离店不多滑。
                seed_bar = self.top_bar(texts)
                seed_pick, _ = self.pick_shop_item(
                    items, money, policy, stamina=seed_bar.get("stamina"),
                    stamina_max=seed_bar.get("stamina_max"),
                    **self.shop_pick_kwargs())
                if seed_pick is None and not pending:
                    empty = set(getattr(self, "_shop_browse_empty", ()) or ())
                    empty.add(page)
                    self._shop_browse_empty = empty
                other = 2 if page == 1 else 1
                if other not in seed_pages:
                    self.log_info(f"商店：进店扫描 → 切到第 {other} 页识别")
                    self._shop_swipe(up=(other == 2))
                    return True
                self._shop_seeded = True
            if (winter_shop and self._shop_seeded and guarded
                    and not getattr(self, "_winter_shelf_recorded", False)):
                acc = getattr(self, "_winter_shelf_acc", None)
                if isinstance(acc, dict) and acc:
                    winter_review.record_shelf(
                        self, texts, cards=list(acc.values()),
                        items=list(acc.values()))
                    self._winter_shelf_recorded = True
        # winter 赛季（2026-12-24）：未识别商品开发版停下等推理，
        # 安装版只弹常驻提示并跳过，不拿未知商品做买卖决策。
        # 未知拦截只看**当前帧在售** items：2026-12-25 实拍丰收补货动画把首位
        # 卡名遮成残片「秘籍」，残名进了 _winter_shelf_acc，下一拍恢复后当前
        # items 里已没有它；按累计货架判会把已恢复的商品挂成等待推理。
        # 售罄/不完整卡本来就不在 items 里，也不会被拦。
        unknown = [i for i in items if not codex.known(i["name"])]
        if unknown and winter_review.guard_active(self):
            # 2027-01-01 用户口径：未识别商品先走详情面板二次确认；详情读不到
            # （标题对不上，多是画面还在动画/特效遮住卡名）不算真未知——下一拍
            # 重读详情确认；详情确认后仍是未知（真未知商品）才停下等推理。
            unseen = [i for i in unknown if not i.get("detail")]
            if unseen:
                self.log_info(
                    "商店：未识别商品「" + "、".join(i["name"] for i in unseen)
                    + "」详情未确认（标题对不上）→ 下一拍重读详情")
                return True
            for i in unknown:
                extra = {k: i.get(k) for k in
                         ("price", "quality", "stock", "detail_category") if i.get(k) is not None}
                winter_review.guard_unknown(
                    self, "shop", i["name"], texts,
                    detail=i.get("detail") or "", extra=extra)
            if getattr(self, "_winter_wait", None):
                return True
            if getattr(self, "paused", False):
                # 安装版：已暂停（提示手动前进，等适配）→ 本拍**不买卖**，
                # 免得在没认清的一架货上乱花。2026-12-31 用户口径。
                self.log_info("商店：已暂停（未识别商品）→ 本拍不买卖，等手动推进")
                return True
            names = {i["name"] for i in unknown}
            items = [i for i in items if i["name"] not in names]
        frozen_names = getattr(self, "_shop_frozen_names", None)
        if not isinstance(frozen_names, set):
            frozen_names = self._shop_frozen_names = set()
        # 2026-12-25 用户口径：名单不释放，但温度到寒冷（≥ -20℃）时忽略名单；
        # 仍低温或温度读不到时照名单跳过冻结商品。
        if (season.is_winter(self) and frozen_names
                and self.winter_temp_low(getattr(self, "_shop_temp", None))
                is not False):
            items = [i for i in items if i["name"] not in frozen_names]
        bar = self.top_bar(texts)
        self.log_info("商店：" + "、".join(
            f"{i['name']}({i['price']}/{i['quality']})" for i in items)
            + f"｜零用钱 {money}｜策略 {policy}")

        # 未登记商品：按品质色兜底的同时留一份 unmark 样本（一局每个名字只存一次），
        # 人工看 json/txt 就能往 `constants.SHOP_ITEMS` 补一行。
        fresh = [i for i in items if not self.shop_known(i["name"])]
        if guarded:
            fresh = []                              # 冬季路径：证据只在诊断页/审查包
        seen = getattr(self, "_shop_unmark_seen", None)
        if seen is None:
            seen = self._shop_unmark_seen = set()
        fresh = [i for i in fresh if i["name"] not in seen]
        if fresh:
            seen.update(i["name"] for i in fresh)
            self.log_info("商店：未登记商品 " + "、".join(
                "%s(%s/%s)" % (i["name"], i["price"], i["quality"])
                for i in fresh))
            if hasattr(self, "dump_unmark"):
                self.dump_unmark(
                    texts, "shop_item",
                    cards=[{"name": i["name"], "price": i["price"],
                            "quality": i["quality"],
                            "detail": i.get("detail")} for i in fresh],
                    note="商店未登记商品")

        # 2027-01-01 用户口径：每拍都在「当前屏 + 整架记忆」里用同一套 pick_shop_item
        # 排全局最优；最优在当前屏就直接买，只在另一页就滑过去买（不拿眼前蓝卡凑合）。
        # 记忆里的候选同样过滤冻结商品和未识别商品，避免为买不了的东西反复翻页。
        here_names = {i.get("name") for i in items}
        visit_extra = []
        for v in (getattr(self, "_shop_visit", None) or {}).values():
            name = v.get("name")
            if not name or name in here_names:
                continue
            if name in frozen_names and (
                    not season.is_winter(self)
                    or self.winter_temp_low(getattr(self, "_shop_temp", None)) is not False):
                continue
            if guarded and not codex.known(name):
                continue
            visit_extra.append(v)
        # 非雪原商店没有「本期商店已补给」两页机制，仍只看当前屏实时商品。
        candidates = (items + visit_extra) if winter_shop else items
        pick, reason = self.pick_shop_item(
            candidates, money, policy, stamina=bar.get("stamina"),
            stamina_max=bar.get("stamina_max"), **self.shop_pick_kwargs())
        if pick is not None and pick["name"] not in here_names and winter_shop:
            # 全局最优不在当前屏（在另一页记忆）→ 往它那一页滑去找；
            # 若刚滑过还没见到（可能没滑到位或已下架），由 _shop_nav_target 在
            # 上方可信帧里计扑空，满 2 次才移出记忆，绝不因一次没滑到位误删。
            target = pick.get("page") or (2 if page == 1 else 1)
            self._shop_nav_target = pick["name"]
            self.log_info(
                f"商店：整架全局挑中「{pick['name']}」({pick['price']}/{pick['quality']})"
                f"在第 {target} 页 → 切过去买（不先买当前屏低优先级商品）")
            self._shop_swipe(up=(target == 2))
            return True

        if pick is None:
            if pending:
                self.log_info("商店：还有卡片待详情确认 → 下一拍再确认，先不关店")
                return True
            # 当前屏和整架记忆都没可买的：若另一页本轮还没确认过（涵盖新刷出
            # 的 0 元商品在另一页），切去另一页确认一次；两页都确认过 → 离店写库存。
            empty = set(getattr(self, "_shop_browse_empty", ()) or ())
            empty.add(page)
            other = 2 if page == 1 else 1
            if winter_shop and other not in empty:
                self._shop_browse_empty = empty
                self.log_info(
                    f"商店：第 {page} 页与货架记忆都没有可买的 → 切到第 {other} 页确认")
                self._shop_swipe(up=(other == 2))
                return True
            self._shop_browse_empty = empty
            tail = "，两页都没有可买的" if winter_shop else ""
            self.log_info(f"商店：{reason}{tail} → 关店")
            self.finish_shop(texts)
            return True

        if self.buy_stalled("商店", money, (pick["name"], pick["price"]),
                            counter=self.buy_counter("商店")):
            self.log_warning(
                f"商店：「{pick['name']}」连续 {self.BUY_RETRY_LIMIT} 次点了没成交"
                "（零用钱没变、卡片还在）→ 今天不再买，关店")
            self.reset_buy_counter(self.buy_counter("商店"))
            self.finish_shop(texts)
            return True

        # 点购买条前先确认右侧详情是这件：售罄卡点不动时右侧还停着上一件，
        # 直接点会买错（2026-11-28 实跑：日志写「买老板的馈赠」，实际每拍
        # 买走的是右侧的大乐透，5 次共花 300）。
        title, _texts = self.shop_select(pick)
        if title is None:
            # 2026-12-25 用户口径：首次点卡标题对不上多是点击时机不对（转场/动画/残留
            # 冻结提示），先重试下一拍——别马上当冻结/售罄拉黑，错过可点击窗口
            # （23:10:40 白神的馈赠就是这样被误判冻结跳过）。连续两次才对不上才判。
            miss = getattr(self, "_shop_title_miss", None)
            if not isinstance(miss, dict):
                miss = self._shop_title_miss = {}
            key = pick["name"]
            misses = miss.get(key, 0) + 1
            miss[key] = misses
            if misses < 2:
                self.log_info(
                    f"商店：点「{key}」后右侧详情对不上（可能动画/转场中）"
                    "→ 下一拍重试")
                return True
            # 第二次仍对不上：先看屏幕中间的冻卡提示（温度太低，点也没用）；
            # 没提示就按售罄/没货跳过该件（同屏其它可买的继续挑）。
            now_texts = self._ocr_region() or []
            frozen = self.shop_frozen_banner(now_texts)
            frozen_names = getattr(self, "_shop_frozen_names", None)
            if not isinstance(frozen_names, set):
                frozen_names = self._shop_frozen_names = set()
            frozen_names.add(key)
            miss.pop(key, None)
            if frozen:
                self.log_info(f"商店：「{key}」已冻结（{frozen}）→ 跳过不买")
                self.ui_note("商店", f"「{key}」已冻结，跳过", "冻结")
                return True
            self.log_info(
                f"商店：点「{key}」后右侧详情对不上（已售罄/没货）"
                "→ 跳过该商品")
            self.ui_note("商店", f"「{key}」右侧详情对不上，跳过", "跳过")
            return True
        if isinstance(getattr(self, "_shop_title_miss", None), dict):
            self._shop_title_miss.pop(pick["name"], None)
        # 卡名是滚动截断/半边字片段时，以右侧详情标题的完整图鉴名为准。
        title_name = _clean_shop_supply_label((title or ""))
        matched = codex.lookup(title_name) if title_name else None
        self._unfreeze_shop_names(pick["name"], title_name)
        if matched and matched.get("name"):
            pick["name"] = matched["name"]
            self._unfreeze_shop_names(matched["name"])
        # 右侧黄色购买条（实机相对位置 0.79, 0.84）
        # 购买后可能弹「购买并使用」剧情页再回店：清掉空帧计数，
        # 回店重新给满等待额度（否则旧的连续空帧计数会立刻超限）。
        self._shop_empty_ticks = 0
        self._shop_reconfirm_miss = {}   # 买完进入新动画阶段，动画容忍重新计
        # 2027-01-01 用户口径：成交后允许再确认另一页（新刷出的 0 元商品）；
        # 整架记忆由 `shop_stock_bought` 扣减，下一拍在记忆+当前屏里重新全局挑。
        self._shop_browse_empty = set()
        self.click(int(self.width * 0.79), int(self.height * 0.84), after_sleep=1.0)
        self.log_info(f"商店：买「{pick['name']}」{pick['price']}（{pick['quality']}｜零用钱 {money}）")

        confirm = self.find_text(labels.BUTTONS["confirm"], region_name="confirm_bar")
        if confirm is not None:
            self.click_box(confirm, after_sleep=0.6)
            self.log_info("商店：确认购买")
        # 成交后才扣库存表（2027-01-01 用户口径：购买是扣减库存表的内容）。
        self.shop_stock_bought(pick["name"])
        return True

    # 右侧详情面板四个固定识别框（2027-01-01 主人在 1600x900 实拍上逐框指定）：
    # 旧框 SHOP_DETAIL_REGION 右边界 0.90 会把 9 字名「超·白神的训练手册」的
    # 「册」切在框外，导致标题少字归一失败。拆成四个独立框：红=名字、绿=X、
    # 蓝=属性效果、黑=购买条金额，互不串字。
    SHOP_NAME_REGION = (0.6594, 0.2389, 0.9281, 0.3122)    # 红框：商品名标题
    SHOP_X_REGION = (0.9150, 0.1278, 0.9481, 0.1911)       # 绿框：右上角关闭 X
    SHOP_ATTR_REGION = (0.6594, 0.4933, 0.9281, 0.6944)    # 蓝框：属性/效果文案
    SHOP_PRICE_REGION = (0.7188, 0.7689, 0.8756, 0.8611)   # 黑框：购买条金额

    # 新版商店货架翻页（2026-12-24）：一页 3x2 = 6 件，上滑可看到下一页（第7件起）。
    SHOP_GRID_SWIPE = (0.375, 0.78, 0.375, 0.29)

    @staticmethod
    def shop_frozen_banner(texts):
        """冻卡提示文字 → 提示内容；不是冻卡提示返回 None。"""
        for t in texts or []:
            s = (t.name or "").strip()
            if "已冻结" in s or ("温度" in s and "解锁" in s):
                return s
        return None

    def _shop_swipe(self, up=True):
        x1, y1, x2, y2 = self.SHOP_GRID_SWIPE
        if not up:
            y1, y2 = y2, y1
        # 2027-01-01 用户口径：页位置只由滑动动作自己记（上滑 = 第二页）。
        self._shop_page = 2 if up else 1
        # 翻页后是全新一页卡片，空帧/确认计数从 0 重新等。
        self._shop_empty_ticks = 0
        self._shop_banner_ticks = 0
        self._shop_reconfirm_fail = {}
        self._shop_reconfirm_miss = {}
        self.swipe(int(self.width * x1), int(self.height * y1),
                   int(self.width * x2), int(self.height * y2),
                   duration=0.5, after_sleep=0.7, settle_time=0.1)
        # 不在滑动后额外截图+OCR：主循环下一拍本就会重新取帧识别，
        # 这里的结果过去被 handle_shop 直接丢弃（白等约 0.45s）。

    def read_shop_details(self, items, money):
        """缺字段的商品点开右侧详情补全：图鉴未收录的认类别，已知但缺价格的补价。

        2026-12-17 用户口径：图鉴 catalog 已覆盖全部已知商店商品（分类/目标数值
        都在 catalog + SHOP_ITEMS / SHOP_STAMINA_ITEMS），分类已知且价格已读到
        就不点卡（否则每个新名字第一次都要点一次，光标来回跳）。
        2026-12-26 实拍：卡面价格被常客气泡/横幅盖住时 price=None，不能因为
        catalog 已收录就不点 —— 这类残缺卡照走详情（标题归一 + 购买条补价）。
        真正未收录的（`codex.known` 为假）点详情识别类别，读到后写入
        `_shop_detail_cache`（None 也缓存，避免每拍重复点同一张不认识卡）。
        未登记商品仍一律读详情（不管买不买得起），给 `unmark/shop_item` 留样本。
        """
        cache = getattr(self, "_shop_detail_cache", None)
        if cache is None:
            cache = self._shop_detail_cache = {}
        # 最后一场比赛（第 7 周周日）不分品质：蓝/白商品的详情也要读，
        # 否则只能靠名字表判断类别，未登记的蓝卡会被漏掉。
        for item in items:
            name = item.get("name") or ""
            known = codex.known(name)
            if (known and item.get("price") is not None
                    and not item.get("needs_detail")):
                # catalog 已收录且价格已读到：分类/数值/恢复量都从表读，不点详情。
                continue
            # 未知商品即使价格读成 0 也要点开详情（年货福袋等），不能再跳过；
            # 已知但缺价格的残缺卡同样每次走 probe（不读 detail 缓存，缓存里没价）。
            if not known and name and name in cache:
                detail = cache[name]            # 上次读到的详情
                canon = (getattr(self, "_shop_canon_names", None)
                         or {}).get(name)
                if canon and canon != item.get("name"):
                    self._rename_shop_item(item, canon)
                if detail is None:
                    continue                    # 明确缓存为无 → 不再重复点
            else:
                detail = self.probe_shop_detail(item)
                if detail is None:
                    continue                    # 读不到 → 下拍再试（不缓存失败）
                if name and not known:
                    cache[name] = detail        # 空名不缓存，避免多张缺名卡串用
            item["detail"] = detail
            item["detail_category"] = self.parse_shop_detail(detail)
            item["stamina_amount"] = self.parse_shop_stamina(detail)
            self.log_info(f"商店：详情「{item['name']}」→ {detail[:40]}"
                          f"（{item['detail_category'] or '认不出'}）")

    def shop_select(self, item):
        """点商品卡（只选中、不花钱）并校验右侧详情标题。

        返回 (title, texts)；`title=None` = 右侧不是这张卡（售罄点不动、
        列表滑动后坐标偏了）。**购买前必须过这一步**：右侧可能还停着上一件，
        直接点购买条会买错（2026-11-28 实跑：日志写「买老板的馈赠」，
        实际每拍买走的是右侧的大乐透）。

        **必须校验标题**：售罄卡点不动时右侧还停在上一个商品，不校验就会把
        上一件的效果安到这一件头上（商店列表里「剩余」不参与解析）。
        """
        self.click(item["x"], item["y"], after_sleep=0.25)
        name_texts = self._ocr_region(
            box=self.box_of_screen(*self.SHOP_NAME_REGION)) or []
        effect_texts = self._ocr_region(
            box=self.box_of_screen(*self.SHOP_ATTR_REGION)) or []
        price_texts = self._ocr_region(
            box=self.box_of_screen(*self.SHOP_PRICE_REGION)) or []
        texts = list(effect_texts)
        seen_t = {(t.name, t.x, t.y) for t in texts}
        for t in price_texts:
            if (t.name, t.x, t.y) not in seen_t:
                texts.append(t)
                seen_t.add((t.name, t.x, t.y))
        name = item.get("name") or ""
        # 标题只从主人指定的红框里读；若 OCR 把长标题拆成两段，按从左到右/从上到下拼回整名。
        title = None
        title_row = [t for t in name_texts
                     if self.SHOP_DETAIL_TITLE_ROW[0] <=
                     (t.y + t.height / 2) / self.height <=
                     self.SHOP_DETAIL_TITLE_ROW[1]]
        parts_title = "".join((t.name or "").strip() for t in
                              sorted(title_row, key=lambda t: (round(t.y / 20), t.x))
                              if (t.name or "").strip() and t.name.strip().upper() != "X")
        if parts_title:
            s_clean = _clean_shop_supply_label(parts_title)
            if s_clean:
                # 优先返回图鉴规范名（精确命中时）；匹配校验仍走下面的原逻辑
                hit = codex.lookup(s_clean)
                if hit and (not name or name in s_clean or s_clean in name
                            or labels.name_matches_loose(name, s_clean)
                            or labels.name_matches_fragment(name, s_clean)
                            or any(labels.name_matches_loose(c.get("name") or "", s_clean)
                                   or (c.get("name") or "") in s_clean
                                   for c in codex.shop_candidates(name))):
                    return hit.get("name") or s_clean, texts
        for t in title_row:
            s = (t.name or "").strip()
            s_clean = _clean_shop_supply_label(s)
            if s_clean and (not name or s_clean == name or name in s_clean
                            or s_clean in name):
                title = s
                break
        if title is None:
            # OCR 错字：商品卡名读成「大乐边」、详情标题读成「大乐透」。
            # 2026-11-14 实跑：严格比对判不出来 → 详情整段作废 →
            # 这张 60 币的现金类（大乐透）既没买也没进正常流程。
            for t in title_row:
                s = (t.name or "").strip()
                if s and labels.name_matches_loose(name, s):
                    title = s
                    break
        if title is None:
            # 长名滚动截断成 6 字窗口（如 导妙防守秘籍+）：以右侧详情全名
            # 匹配该片段解析出的图鉴候选，+/++ 撞窗时任一候选都认。
            cand_names = [c.get("name") for c in codex.shop_candidates(name)
                          if c.get("name")]
            for t in title_row:
                s = (t.name or "").strip()
                s_clean = _clean_shop_supply_label(s)
                if s_clean and any(
                        s_clean == cand or labels.name_matches_loose(cand, s_clean)
                        for cand in cand_names):
                    title = s
                    break
        if title is None:
            # 2026-12-25 实拍：残片名「摆专饮料」（摇摆专属饮料+掉字）与标题
            # 差 3 字、不足 6 字窗口 → 标题是图鉴已知名且卡名字符按序包含则采信。
            for t in title_row:
                s = (t.name or "").strip()
                s_clean = _clean_shop_supply_label(s)
                if (s_clean and codex.known(s_clean)
                        and labels.name_matches_fragment(name, s_clean)):
                    title = s
                    break
        if title is None:
            self.log_debug(f"商店：点「{name}」后详情标题对不上 → 不采信")
        return title, texts

    @staticmethod
    def _shop_canonical_name(title):
        name = _clean_shop_supply_label((title or ""))
        matched = codex.lookup(name) if name else None
        if matched and matched.get("name"):
            return matched["name"].strip()
        # 兜底：标题末/首字偶尔被 OCR 漏读（如「超·白神的训练手」少「册」），
        # 仅当与标题存在前缀/后缀包含关系的图鉴候选**唯一**时才归一，不猜。
        if len(name) < 5:
            return ""
        uniq = {}
        for cand in codex.shop_candidates(name):
            cn = (cand.get("name") or "").strip()
            if cn and len(cn) > len(name) and (cn.startswith(name) or cn.endswith(name)):
                uniq[cn] = True
        return next(iter(uniq)) if len(uniq) == 1 else ""

    def _unfreeze_shop_names(self, *names):
        """详情/标题已确认可点 → 从冻结跳过名单移除（同名旧误判不再拦）。

        2026-12-26 实拍：白神的训练手册昨天误记冻结，今天详情确认「两个推荐属性+15」
        正常可点，但旧名单仍把它过滤掉 → 确认即从名单删除。
        """
        frozen = getattr(self, "_shop_frozen_names", None)
        if not isinstance(frozen, set):
            return
        for name in names:
            clean = _clean_shop_supply_label((name or ""))
            if clean:
                frozen.discard(clean)

    def _rename_shop_item(self, item, canon):
        """残片名以详情标题解析出的图鉴全名为准，同步货架累积/缓存映射。"""
        old = item.get("name")
        item["name"] = canon
        self._unfreeze_shop_names(old, canon)
        acc = getattr(self, "_winter_shelf_acc", None)
        if isinstance(acc, dict) and old in acc:
            entry = acc.pop(old)
            if canon not in acc:
                entry = dict(entry or {})
                entry["name"] = canon
                acc[canon] = entry
        canon_map = getattr(self, "_shop_canon_names", None)
        if not isinstance(canon_map, dict):
            canon_map = self._shop_canon_names = {}
        if old:
            canon_map[old] = canon

    def _shop_detail_price(self, texts):
        """右侧详情底部购买条的价格（纯数字/免费）；数量选择器行不算。"""
        lo, hi = self.SHOP_DETAIL_PRICE_ROW
        for t in texts or []:
            s = (t.name or "").strip()
            if not s:
                continue
            cy = (t.y + t.height / 2) / self.height
            if not (lo <= cy <= hi):
                continue
            values = self._shop_price_values(s)
            if values:
                return values[-1]
        return None

    def probe_shop_detail(self, item):
        """点一下卡片（只选中），读右侧详情面板的效果文本；读不到 None。"""
        title, texts = self.shop_select(item)
        if title is None:
            item["_title_miss"] = True      # 标题对不上（动画/转场），外层按动画容忍重试
            return None
        # 残片卡名（饮料 / 守秘籍+ / 书+）以详情标题里的图鉴全名为准：
        # unknown 判断 / 待买清单 / 购买都用规范名，不再把残片记成未识别商品。
        canon = self._shop_canonical_name(title)
        self._unfreeze_shop_names(item.get("name"), title, canon)
        if canon and canon != item.get("name"):
            self._rename_shop_item(item, canon)
        # 卡面没读到价格、或卡面价 >=200（多半是原价 20/30 粘连误读如「200/300」）：以黑框
        # 购买条的实付价为准；黑框只写「购买」（无数字）= 免费品回填 0 元（2027-01-01 主人指定）。
        cur_price = item.get("price")
        if cur_price is None or cur_price >= 200:
            price = self._shop_detail_price(texts)
            has_free_bar = any((t.name or "").strip() in ("购买", "购 买") for t in texts)
            if price is not None:
                item["price"] = price
                item["price_backfilled"] = True
            elif has_free_bar or (cur_price is None and codex.is_free(item.get("name"))):
                item["price"] = 0
                item["price_backfilled"] = True
        # 效果文案只取蓝框里的文字（同时兼容旧测试按整详情框坐标 mock 的 texts）：
        # 排除标题行、购买条价格行、按钮文字「购买」、数量数字，避免混进「购买」后缀。
        parts = []
        for t in texts:
            s = (t.name or "").strip()
            if not s or s == title or s.isdigit() or len(s) < 2:
                continue
            if s in ("补给", "免费", "购买"):
                continue
            cy = (t.y + t.height / 2) / self.height
            if (self.SHOP_PRICE_REGION[1] <= cy <= self.SHOP_PRICE_REGION[3]
                    or self.SHOP_DETAIL_TITLE_ROW[0] <= cy <= self.SHOP_DETAIL_TITLE_ROW[1]):
                continue
            parts.append(s)
        detail = "".join(parts)
        # 卫生检查：详情区只有一句效果文案。混进「商店/上新时间/剩余/出行」
        # 说明这块区域不是详情面板（或 OCR 没按区域裁剪、拿到整帧），
        # 宁可退回名字表，也不要把整页文本当效果（假阳性会改错类别）。
        if not detail or len(detail) > 40 or any(
                w in detail for w in ("商店", "上新时间", "剩余", "出行")):
            self.log_debug(f"商店：详情文本不像效果文案 → 不采信：{detail[:60]}")
            return None
        self.note_unknown_shop_detail(item, detail, texts)
        return detail

    def note_unknown_shop_detail(self, item, detail, texts):
        """开发版（源码直跑）：未收录商品的详情页存图，供跑完后人工识别补录。

        复用 `note_unknown_codex` 的存证通道（`unknown/` 目录、jpg+txt、按名字每局
        一次）；打包版不落盘（源码直跑 = 开发版，2026-12-17 用户口径）。
        """
        if winter_review.guard_active(self):
            return                                  # 冬季路径：证据走诊断页/审查包
        if not config_spec.is_dev_build():
            return
        name = (item.get("name") or "").strip()
        if not name or codex.known(name):
            return
        seen = getattr(self, "_codex_shop_detail_seen", None)
        if seen is None:
            seen = self._codex_shop_detail_seen = set()
        if name in seen:
            return
        seen.add(name)
        safe = re.sub(r'[\\/:*?"<>|\s]+', "_", name)[:24] or "item"
        header = (
            f"round={getattr(self.evidence, 'round_id', '')}\t"
            f"商品={name}\t价格={item.get('price')}\t品质={item.get('quality')}\n"
            f"详情={detail}\t初步分类={self.parse_shop_detail(detail) or '认不出'}")
        try:
            base = self.evidence.dump_unknown(
                texts or [], f"codex_商品详情_{safe}",
                frame=getattr(self, "frame", None),
                step=getattr(self, "_steps", 0), header=header)
            if base:
                self.log_info(f"未收录商品详情存证 {base}.jpg")
        except Exception as e:                       # noqa: BLE001
            self.log_debug(f"未收录商品详情存证失败：{type(e).__name__}: {e}")

    def finish_shop(self, texts=None):
        """关店。一天只真进一次由 `_shop_day`（handle_shop 确认商店页后记账）负责。"""
        acc = getattr(self, "_winter_shelf_acc", None)
        if (isinstance(acc, dict) and acc
                and not getattr(self, "_winter_shelf_recorded", False)
                and winter_review.guard_active(self)):
            texts = texts if texts is not None else (self._ocr_region() or [])
            winter_review.record_shelf(self, texts, cards=list(acc.values()))
            self._winter_shelf_recorded = True
        # 2027-01-01 用户口径：离店时把本次到店货架记忆（两页合并、已扣购买）
        # 整份写进跨天库存表，供离店后判断「下次要不要进店」；全买光则清空旧表。
        visit = getattr(self, "_shop_visit", None)
        if getattr(self, "_shop_visit_touched", False) and isinstance(visit, dict):
            self.shop_stock_save(list(visit.values()))
            if not visit:
                self._shop_stock = {"items": []}
        self.close_shop(texts)

    def close_shop(self, texts=None):
        """点右上角 X 关商店。

        X 偶尔会漏读（2026-12-10 实跑：同页前几拍都读到 X，关店那一拍没读到 → 走了
        兜底），所以兜底坐标必须按**实测 X 中心**放（`shop.EXIT_COORDS`）。
        只认整词 X/×：`match_text` 是子串匹配，会把 OCR 拼出的「X1」和售罄卡上的
        大 X 也当成关闭按钮。
        """
        texts = texts or self._ocr_region()
        target = next((t for t in self.texts_in_region(texts, "top_right")
                       if (t.name or "").strip().upper() in ("X", "×")), None)
        if target is None:
            # 主人指定的绿框（右上角 X 专用小框）：整屏漏读 X 时在绿框内补读一次。
            x_texts = self._ocr_region(
                box=self.box_of_screen(*self.SHOP_X_REGION)) or []
            gx1, gy1, gx2, gy2 = self.SHOP_X_REGION
            target = next((
                t for t in x_texts
                if (t.name or "").strip().upper() in ("X", "×")
                and gx1 <= (t.x + t.width / 2) / self.width <= gx2
                and gy1 <= (t.y + t.height / 2) / self.height <= gy2), None)
        if target is not None:
            x, y = self._x_click_point(target)
            self.click(x, y, after_sleep=0.8)
        else:
            x, y = shop.EXIT_COORDS
            self.log_warning(f"商店：没读到右上角 X → 按实测坐标 ({x}, {y}) 关店")
            self.click(int(self.width * x), int(self.height * y), after_sleep=0.8)
        self.log_info("商店：关闭")

    def _x_click_point(self, target):
        """X 框 → 点击点：框内**暗色墨迹的质心**，算不出来退回框中心。

        OCR 框的左右留白不对称（2026-12-10 实拍框 (1344,120,26,27)：X 墨迹
        x 1347..1369，框中心 1357、叉号中心 1359；1920 截图框中心偏左 8px），
        点框中心会略微偏左，点墨迹质心才是叉号正中。
        """
        x0, y0 = int(target.x), int(target.y)
        x1, y1 = x0 + int(target.width), y0 + int(target.height)
        center = (int((x0 + x1) / 2), int((y0 + y1) / 2))
        frame = getattr(self, "frame", None)
        if frame is None:
            return center
        x0, y0 = max(0, x0), max(0, y0)
        x1, y1 = min(frame.shape[1], x1), min(frame.shape[0], y1)
        roi = frame[y0:y1, x0:x1]
        if roi.size == 0:
            return center
        ys, xs = (roi.max(axis=2) < 120).nonzero()
        if len(xs) < 20:                 # 暗像素太少 = 没读到字形，不采信
            return center
        return int(x0 + xs.mean()), int(y0 + ys.mean())

    @staticmethod
    def _gacha_prices_ready(cards):
        """这组卡的价格都读到了吗？

        2026-11-01 15:09：卡面先渲染、价格后渲染。价格是 None 时买不了
        （买不起点「确定」会卡在扭蛋页反复点，见 handle_street 的注释），
        所以价格没出来就不能算「卡片已稳定」。
        """
        return bool(cards) and all(c.get("price") is not None for c in cards)

    @staticmethod
    def _gacha_signature(cards):
        """一组扭蛋卡的指纹：名字 + 价格 + 品质 + 队友标记。空组返回 None。

        2026-10-31 23:41 实跑（用户：「没有识别到中间的卡片有队友，又选择了左边
        的卡片」）：只比「名字 + 价格」不够 —— 卡片淡入期的半透明画面上，OCR 读
        出的名字和价格**完全正确**，但品质/队友是从透出来的背景取的：暖色店面被
        判成金卡、蓝色货架被判成队友标记。于是「两帧一致」立刻通过，左边的
        「运控增加」以金+队友 321 分和中间的「防守升级包++」打平，max() 按顺序
        取了左边。把品质和队友也放进指纹，画面没定下来时就会继续等。
        """
        if not cards:
            return None
        return tuple(sorted((c["name"], c["price"], c["quality"], bool(c["mate"]))
                            for c in cards))

    def _merge_mate_cache(self, cards):
        """用当天缓存补 mate：读不到徽章的卡沿用「今天见过它带队友」的事实。

        2026-11-07 19:16 实跑（第3周周日第2次扭蛋买错）：「再买一次！」橙色
        横幅（x 210~382, y 203~280）**物理盖住**左卡徽章位置（x 215~356,
        y 212~266），那一拍任何颜色判据都读不到徽章 —— 左「投射增加+」
        实际带队友（首次出卡时判到过 mate=True），被当成无队友，
        同品质下输给右边「精力恢复+」的恢复分。所以：
          - 识别到 mate=True 的卡，按**卡名**记进当天状态（day_state 隔天清空，
            不会把昨天的事实带过来）；
          - 读不到（False）的卡先查缓存，查到就用 True。
        不担心同名不同货：扭蛋页同名卡同品质（「+」只代表档位、档位由品质色
        区分），带不带队友是**当天刷新时**定的属性，一天内不会变。
        """
        cache = None
        for c in cards:
            if c.get("mate"):
                if cache is None:
                    cache = self.day_state().gacha_mate
                cache.add(c["name"])
        if cache:
            for c in cards:
                if not c.get("mate") and c["name"] in cache:
                    c["mate"] = True
        return cards

    def note_unknown_gacha_cards(self, cards, texts):
        """扭蛋卡的**字段体检**（2026-12-31 用户口径）+ 未收录卡的存证。

        主人的规矩：**必须有字段和可选字段**——
        - 缺**必须字段**（name/price/quality/effect）→ 影响买哪张卡
          → **停下来等识别**（`guard_unknown` 在开发版会挂起等待）；
        - 缺**可选字段**（enhance/enhance_note/temp_bonus/tier/mate/hue/sat）
          → 不影响决策，**不停**，但**存证**下来等补。

        另：catalog 里**没有**的卡也算「缺必须字段」（name 有但查不到分类）
        → 同样停下来等补录。

        只在这里（settle_gacha_cards 确认稳定之后）检查；`read_gacha_cards`
        的动画中间帧不触发，避免半透明/翻牌中的 OCR 误读被当成新卡。
        """
        for c in cards:
            miss_req, miss_opt = gacha_fields.check_card(c)
            unknown = not codex.known(c.get("name"))
            if not miss_req and not unknown:
                # 字段齐全且已收录：可选字段缺失只存证，不打断。
                if miss_opt:
                    self.note_gacha_fields_gap(c, texts, miss_opt)
                continue
            extra = {k: c.get(k) for k in ("quality", "price", "effect",
                                           "enhance", "enhance_note",
                                           "tier", "temp_bonus")
                     if c.get(k) is not None}
            if miss_req:
                extra["missing_required"] = miss_req
            if miss_opt:
                extra["missing_optional"] = miss_opt
            detail = ("图鉴未收录" if unknown
                      else "缺必须字段：" + "、".join(miss_req))
            if winter_review.guard_active(self):
                winter_review.guard_unknown(
                    self, "gacha", c.get("name") or "(无名)", texts,
                    detail=detail, extra=extra)
            else:
                self.note_unknown_codex(texts, "扭蛋", c.get("name"))

    def dump_gacha_page_once(self, texts, cards):
        """每局**第一次**读到扭蛋三张卡 → 无条件存一张图（带坐标的 OCR 文本）。

        2026-12-31 用户口径（起因：主人说「闪一下就跳过了，你没存证」）：
        以前只有「未收录的卡」才存证 —— 已收录的卡**不留任何痕迹**，出问题时
        只能靠 events 里的 OCR 文本反推列归属（紫卡「以寒淬骨」那次就这样）。
        这里补一道底：**每局第一次**进扭蛋页就存一张，之后不再存（免得刷屏）。

        存到 `logs/<局ID>/unmark/`（跟「按品质猜着选的页面」同一目录）。
        """
        if getattr(self, "_gacha_page_dumped", False):
            return
        self._gacha_page_dumped = True
        try:
            rows = []
            for c in (cards or []):
                rows.append(f"{c.get('name')}（{c.get('quality')}，"
                            f"{c.get('price')}币）")
            self.dump_unmark(texts, "gacha_page", cards=None,
                            picked=None,
                            note="每局第一次扭蛋页存证：" + "、".join(rows))
        except Exception as e:                       # noqa: BLE001
            self.log_debug(f"扭蛋页存证失败：{type(e).__name__}: {e}")

    def note_gacha_fields_gap(self, card, texts, missing):
        """卡已收录、但**可选字段**缺失 → 只存证等补（不停）。

        2026-12-31 用户口径：可选字段缺了不影响买哪张卡，所以不打断训练；
        但要留证据（整帧 + OCR）以便事后补识别规则。
        """
        seen = getattr(self, "_gacha_field_gap_seen", None)
        if seen is None:
            seen = self._gacha_field_gap_seen = set()
        key = (card.get("name"), tuple(missing))
        if key in seen:
            return
        seen.add(key)
        self.log_info(f"扭蛋「{card.get('name')}」缺可选字段 {'、'.join(missing)}"
                      f"（不影响购买，存证待补）")
        self.ui_note("扭蛋", f"「{card.get('name')}」缺 {'、'.join(missing)}"
                                "（存证待补）", "待补")
        safe = re.sub(r'[\\/:*?"<>|\s]+', "_", str(card.get("name") or "card"))[:24]
        try:
            self.dump_unknown(texts, f"gacha_fields_{safe}")
        except Exception as e:                       # noqa: BLE001
            self.log_debug(f"扭蛋字段存证失败：{type(e).__name__}: {e}")

    def settle_gacha_cards(self, texts):
        """读扭蛋三张卡，**等开场动画稳定**后再返回。

        2026-10-27 实测（第 4 局 10:07:52）：卡片飞入/翻转期间 `read_gacha_cards`
        也能返回 3 张卡（中间态），脚本 0.3 秒就点了「确定」，买下中间那张紫卡；
        1.7 秒后重进才看清同价位的金卡（防守增加++/80 币），等于白扔一次机会。
        所以连续两次识别一致才认账；空结果继续等（旧版只处理了"空"这一种）。
        同一组卡确认过就不再重复等，避免每拍多花 1.6 秒；一直不稳时
        最后还会多等一拍 1.2 秒（见函数末尾），最多约 3.6 秒定不下来才放弃。

        2026-11-01 15:09 新增：**价格还没渲染出来时不算「稳定」**。
        卡面文字先画出来、价格数字后画出来，那一拍卡是「读到了但价格是 None」；
        旧判据只看指纹（名字/价格/品质/队友），价格从 None 变成 80 这一下
        会被当成「变了」→ 继续等；但反过来「两拍都是 None」就等于认账了，
        于是拿不到价格、买不了。现在价格未出就**继续等**，直到价格出来。

        2026-11-07 新增：返回前把 mate 过一遍**当天缓存**（`_merge_mate_cache`）
        ——「再买一次！」横幅会盖住左卡徽章，读不到时沿用当天见过的事实。
        """
        self._gacha_left_page = False
        cards = self.read_gacha_cards(texts)
        sig = self._gacha_signature(cards)
        prev_sig = getattr(self, "_gacha_sig", None)
        if sig and sig == prev_sig and time.monotonic() - getattr(self, "_gacha_at", 0.0) < 3.0:
            if self._gacha_prices_ready(cards):
                settled = self._merge_mate_cache(cards)
                self.note_unknown_gacha_cards(settled, texts)
                return settled
        last_cards, empty_streak, last_texts = cards, 0, texts
        for _ in range(3):
            self.sleep(0.8)
            try:
                self.next_frame()
            except Exception:                     # noqa: BLE001
                pass
            nxt_texts = self._ocr_region() or []
            if nxt_texts and self.match_text(nxt_texts, labels.STREET_TITLE) is None:
                # 页面已经离开扭蛋页（买完切回周末首页/结算等）：不能把上一拍的
                # 旧卡当成还在，否则会按旧坐标点卡、再在底部乱点「确定」兜底。
                self._gacha_sig, self._gacha_at = None, time.monotonic()
                self._gacha_left_page = True
                return []
            nxt = self.read_gacha_cards(nxt_texts)
            nsig = self._gacha_signature(nxt)
            if nsig and nsig == sig and self._gacha_prices_ready(nxt):
                if sig != prev_sig:
                    self.log_info("扭蛋：卡片已稳定（" + "、".join(
                        c["name"] for c in nxt) + "）")
                self._gacha_sig, self._gacha_at = nsig, time.monotonic()
                settled = self._merge_mate_cache(nxt)
                self.note_unknown_gacha_cards(settled, nxt_texts)
                return settled
            if nsig:
                last_cards, empty_streak, last_texts = nxt, 0, nxt_texts
            else:
                empty_streak += 1
                if empty_streak >= self.GACHA_EMPTY_LIMIT:
                    # 2026-11-01 15:09 实跑：卡面文字先画出来、价格数字后画出来，
                    # 旧判据「连续两拍读不到卡就退出」正好卡在这个**中间态**上：
                    # 19.5s 那拍卡面（训练增强/运控增加+++）已经在了，只是没有价格，
                    # 于是被判成「页面是空的」→ 退出 → 白丢一次扭蛋。
                    # 现在放宽到 4 拍（≈3.2 秒）；末尾还有「再等一拍 1.2 秒」的兜底。
                    self._gacha_sig, self._gacha_at = None, time.monotonic()
                    return []
            cards, sig = nxt, nsig
        # 3 拍都还在变（打折数字滚动 + 卡片淡入）：再等一拍**慢的**，用画面定下来
        # 以后的那一帧决定。快速循环里最后那一帧往往正好是淡入中间态
        # （2026-10-31 23:41 就是这么买错的，见 `_gacha_signature`）。
        self.sleep(1.2)
        try:
            self.next_frame()
        except Exception:                         # noqa: BLE001
            pass
        final_texts = self._ocr_region() or []
        if final_texts and self.match_text(final_texts, labels.STREET_TITLE) is None:
            self._gacha_sig, self._gacha_at = None, time.monotonic()
            self._gacha_left_page = True
            return []
        final = self.read_gacha_cards(final_texts)
        if final:
            if self._gacha_signature(final) != self._gacha_signature(last_cards):
                self.log_info("扭蛋：又等一拍（1.2 秒）画面才定下来（"
                              + "、".join(c["name"] for c in final) + "）")
            last_cards, last_texts = final, final_texts
        elif last_cards:
            self.log_warning("扭蛋：卡片一直在变（动画/刷新），按最后一次识别结果处理")
        self._gacha_sig = self._gacha_signature(last_cards)
        self._gacha_at = time.monotonic()
        settled = self._merge_mate_cache(last_cards)
        self.note_unknown_gacha_cards(settled, last_texts)
        return settled

    def _try_gacha_refresh(self, texts, money, detail=""):
        """没有可买 → 先点一次转运刷新（用户 2026-12-03 口径）。

        只在 `best is None` 时调用。零用钱 < 120 不刷（刷了也买不起）。
        同一页刷过一次后仍没可买 → 下一拍清标记并返回 False，调用方走原退出；
        按钮被遮罩/次数用完时不会在同一页连续点刷新。
        """
        if getattr(self, "_gacha_refresh_pending", False):
            self._gacha_refresh_pending = False
            return False
        # 按钮比卡片后渲染：进页面第一拍的 texts 里可能还没有「转运刷新」
        # （2026-12-03 16:05 实跑：探卡池退出时就是因为拿入口帧找按钮而没刷新）。
        # settle_gacha_cards 已经推进到最新帧，这里重新识别一次再找。
        target = self.gacha_refresh_target(self._ocr_region() or texts, money)
        if target is None:
            return False
        self._gacha_refresh_pending = True
        # 清卡片指纹：下一拍必须重新等刷新动画稳定，不能命中旧卡缓存。
        self._gacha_sig = None
        # 刷新后可能再触发一轮「观星占卜」，允许再等一次。
        self._divination_waited = False
        self.click_box(target, after_sleep=1.0)
        self.log_info(f"扭蛋：没有可买的（{detail}）→ 转运刷新一次"
                      f"（零用钱 {money}）")
        return True

    def note_gacha_rows(self, prefix, cards, result):
        """三张都不买时**一张一行**写时间线（2026-12-15 用户口径：要能排查三张）。

        合并成一行时详情列放不下，第三张的理由会被截掉。`ui_note` 是插到最前，
        所以从最后一张往前写，显示顺序仍是 1/3、2/3、3/3；prefix 只标第一张。
        """
        total = len(cards)
        for i in range(total, 0, -1):
            c = cards[i - 1]
            head = prefix if i == 1 else ""
            self.ui_note("扭蛋", f"{head}{i}/{total} {c['name']}({c['quality']})："
                         f"{c.get('reject') or '未选中'}", result)

    def handle_street(self, texts):
        """步行街扭蛋：**判断在 `training/places/street.py`**（地点模块）。

        这里只负责「认页面 → 问模块 → 照它说的点」。
        步行街模块只管自己的事（买哪张卡、试过没有），不需要知道别的地点。
        """
        if self.gacha_result_page(texts):
            # 买完扭蛋后的属性提升过场（自动播完）：只等不点，别掉进未知兜底。
            # 最多认领 20 拍（约 8 秒），还不走就放手交给未知兜底。
            self._gacha_result_wait = getattr(self, "_gacha_result_wait", 0) + 1
            if self._gacha_result_wait <= 20:
                return True
        else:
            self._gacha_result_wait = 0
        if not self.street_page(texts):
            return False
        if not self.street_enabled():
            self.log_info("步行街扭蛋：未开启，退出")
            self.leave_street()
            return True

        # 「观星占卜」动画（和歌初咲天赋）：买卡 / 刷新后播一段占星动画，
        # 期间点转运刷新会被吃掉（2026-12-03 用户实测：刷新要等几秒才生效）。
        # 每轮占卜只等一次；没有占卜的角色不会走这个分支，不拖慢时间。
        if self.match_text(texts, street.DIVINATION_TEXT) is not None:
            if not getattr(self, "_divination_waited", False):
                self._divination_waited = True
                self.sleep(2.0)
                self.next_frame()
                texts = self._ocr_region() or texts
        else:
            self._divination_waited = False

        cards = self.settle_gacha_cards(texts)
        if getattr(self, "_winter_wait", None):
            return True                         # 开发版未知扭蛋：原地等推理，不点击
        if getattr(self, "paused", False):
            # 安装版未知扭蛋：已暂停（提示手动前进，等适配）—— 本拍**不点击**，
            # 免得在没认清的卡上乱买。2026-12-31 用户口径。
            self.log_info("扭蛋：已暂停（未识别内容）→ 本拍不点击，等手动推进")
            return True

        # 2026-11-01 15:09 事故：`mark_visited("步行街")` 原来写在**读卡之前**，
        # 于是「进步行街 → 没读到卡 → 退出」也算「今天来过步行街」，
        # 回到地图只剩餐厅可去 → 白跑一趟外出（只赚了 110 零用钱）。
        #
        # 但**不能**简单地「没读到卡就不标记 visited」：那样回到地图时
        # todo 里还有步行街 → 又点进去 → 又失败 → 无限循环。
        # 所以分两件事（见 places/street.py 的说明）：
        #   - `visited`：今天**进过**步行街（进过就算来过，防止反复进）；
        #   - `gacha_tried`：今天**试过**抽扭蛋（不管买没买成）。
        # 地图上只按 `gacha_tried` 排除步行街（试过了就不再试），
        # 「买没买成」交给 gacha_spent 决定要不要去餐厅打工。
        self.mark_visited("步行街")
        self.mark_tried()
        # 探卡池（所有流派出行日的第一步）：只买启用目标卡（笔记继承 /
        # 球员位置）的彩色版本 + 零用钱卡 + 本流派专属卡（都留 120）。
        # 进店读到钱 ≥ 360 时，只有扭蛋流转正常购买流程（2026-12-14 用户口径，
        # 见下面 gate 块）。买到一张卡后这一趟转正常逻辑（2026-11-17）。
        # `handle_weekend` 点「步行街」时把带 probe=True 的 WeekendStep 写进
        # current_step。
        probe = bool(getattr(self._ensure_day().current_step, "probe", False))
        if not cards:
            if getattr(self, "_gacha_left_page", False):
                self.log_info("扭蛋：页面已离开步行街（切换/结算），不点击退出")
                return True
            self.log_warning("扭蛋：" + ("探卡池" if probe else "三张卡都没认出来")
                             + "，退出不买")
            self.ui_note("扭蛋", ("探卡池：" if probe else "")
                         + "三张卡都没认出来，退出不买", "不买")
            self.leave_street()
            return True

        self.dump_gacha_page_once(texts, cards)

        bar = self.top_bar(texts)
        stamina = bar.get("stamina")
        stamina_max = bar.get("stamina_max") or 130
        money = self.read_money(texts)
        if money is None:
            # 读不到零用钱就不能判断买不买得起：点「确定」买不起时游戏不会扣钱，
            # 页面也不关，旧代码会一直「选卡 → 确定 → 没反应」（2026-10-26 实测）。
            self.log_warning("扭蛋：读不到零用钱，保守退出不买")
            self.ui_note("扭蛋", "读不到零用钱，退出不买", "不买")
            self.leave_street()
            return True

        # 2026-12-14 用户口径：探卡池进店读到钱 ≥ 360 时，只有**扭蛋流**把这一趟
        # 切成正常购买（彩/金/紫照买，目标卡仍第一优先）。探卡池本来就是给它
        # 钱 < 360 时进街用的；进店够钱还按「只买目标卡」处理会空手退出，而当天
        # 已记 `gacha_tried`，就再也进不来（这条补充规则的由来）。
        # 训练流/商店流/小游戏流的探卡池只买目标卡/零用钱卡/本流派专属卡，
        # 钱再多也不拿一张普通卡换掉一整天。
        gate = int(params.weekend.work_money_gate)
        if (probe and money >= gate
                and styles.style_spec(self.style).weekend_main == "步行街"):
            probe = False
            st = self._ensure_day()
            if getattr(st.current_step, "probe", False):
                st.current_step = st.current_step._replace(probe=False)
            self.log_info(f"扭蛋：零用钱 {money} ≥ {gate} → 探卡池转正常购买")

        week_now, day_now = self.current_day(texts)
        info = roster.lookup(self.effective_captain())
        best, detail, all_cards = self.gacha_candidates(
            cards, stamina, stamina_max, money,
            priority=attributes.priority_attrs(info.get("position")),
            attrs=dict(self.info.get("attrs") or {}),
            caps=getattr(self, "_attr_caps", None) or {},
            gap_limit=int(params.attributes.gap_limit),
            week=week_now,
            day=day_now,
            allow_others=not probe,
            gacha_spent=self._ensure_day().gacha_spent,
            discounted=self.match_text(texts, "打折") is not None)
        if best is None:
            if self._try_gacha_refresh(texts, money, detail):
                self.note_gacha_rows("刷新前：", all_cards, "刷新")
                return True
            if probe:
                self.log_info(f"扭蛋探卡池：{detail} → 没有"
                              f"{'/'.join(self.gacha_targets())}/零用钱卡"
                              f"/本流派专属卡，退出"
                              f"（零用钱 {money}，精力 {stamina}）")
            else:
                self.log_info(f"扭蛋：{detail} → 没有可买的"
                              f"（零用钱 {money}，精力 {stamina}），退出")
            prefix = ("探卡池：" if probe
                      else "已买过，不再买：" if self._ensure_day().gacha_spent
                      else "")
            self.note_gacha_rows(prefix, all_cards, "不买")
            self.leave_street()
            return True

        self.click(best["x"], best["y"], after_sleep=0.5)
        self.log_info(f"扭蛋：{detail} → 选「{best['name']}」"
                      f"（{best['quality']}，{best['price']}币，"
                      f"零用钱 {money}，精力 {stamina}）")

        if self.click_button("confirm", after_sleep=0.8, must=False):
            self.log_info("扭蛋：确定")
            # 买到卡 = 刷新生效（或本来就有可买），「再买一次」页没可买时可以再刷。
            self._gacha_refresh_pending = False
            # 下一轮买卡会再触发「观星占卜」，允许再等一次。
            self._divination_waited = False
            # 今天花过钱了：扭蛋流周末不必再去餐厅打工（flow.weekend_priority 用）
            self.mark_spent()
            reasons = gacha_reason_text(all_cards, best)
            self.ui_note("扭蛋", f"选「{best['name']}」"
                         + (f"；{reasons}" if reasons else ""), "购买")
            # 买到**任何一张卡** = 这一天已经耗掉了（点放弃同样过一天），
            # 后续按正常逻辑买符合条件的卡；一张没买才按探卡池退出
            # （2026-12-04 用户口径）。
            st = self._ensure_day()
            if getattr(st.current_step, "probe", False):
                st.current_step = st.current_step._replace(probe=False)
            # 启用的目标卡「笔记继承 / 球员位置」到手就记一笔：都齐了以后
            # 探卡池就不用再为它们留 120（用户 2026-11-15 口径）。
            key = street.top_gacha_key(best["name"])
            if key:
                self.top_gacha_got().add(key)
                self.log_info(f"扭蛋：目标卡「{key}」已到手"
                              f"（{len(self.top_gacha_got())}/"
                              f"{len(self.gacha_targets())}）")
        else:
            self.dump_debug_once(texts, "fixed_click_gacha_confirm")
            self.click(int(self.width * 0.5), int(self.height * 0.93), after_sleep=0.8)
            self.log_warning("扭蛋：没认出「确定」，按底部中间兜底")
        return True

    def handle_arcade(self, texts):
        """游戏厅：优先「跳过」已三星的小游戏；否则花钱进**带「自动」标记**的小游戏。

        界面字段与选卡规则的**单一真相**在 `places/arcade.py` 的模块 docstring，
        这里不再抄第二份 —— 2026-11-10 发现两份已经漂了
        （本页写「没有蓝」，模块里还写着「彩 > 金 > 紫 > 蓝」）。

        本 handler 只做动作：认页面 → 标「已去过」→ 跳过已三星 → 问
        `pick_arcade_card` 该买哪张 → 点「确定」。判断全在 places/arcade.py。

        付完钱小游戏会**自己打完**（探针实测：零用钱 219→155，之后走普通剧情/结算），
        后续交给通用 handler 推进。
        """
        if not self.arcade_page(texts):
            return False
        self.mark_visited("游戏厅")
        skip = self.arcade_skip(texts)
        if skip is not None:
            self.click_box(skip, after_sleep=0.4)
            confirm = self.match_text(self._ocr_region("confirm_bar"), labels.CONFIRM_TEXTS)
            if confirm is not None:
                self.click_box(confirm, after_sleep=0.45)
            self.log_info("游戏厅：跳过已三星小游戏")
            return True

        if not self.arcade_paid_enabled():
            self.log_info("游戏厅：未开启付费，退出")
            self.exit_page()
            return True

        money = self.read_money(texts)
        cards = self.arcade_cards(texts)
        info = roster.lookup(self.effective_captain())
        pick, reason = self.pick_arcade_card(
            cards, money,
            priority=attributes.priority_attrs(info.get("position")),
            attrs=dict(self.info.get("attrs") or {}),
            caps=getattr(self, "_attr_caps", None) or {},
            gap_limit=int(params.attributes.gap_limit))
        if pick is None:
            self.log_warning(f"游戏厅：{reason}，退出")
            self.exit_page()
            return True

        confirm = self.exact_text(texts, labels.BUTTONS["confirm"])
        if confirm is not None:
            if self.buy_stalled("游戏厅", money, (pick["attr"], pick["price"]),
                                counter=self.buy_counter("游戏厅")):
                self.log_warning(
                    f"游戏厅：「{pick['attr']}」连续 {self.BUY_RETRY_LIMIT} 次点了没成交"
                    "（零用钱没变、卡片还在）→ 今天不再买，退出")
                self.reset_buy_counter(self.buy_counter("游戏厅"))
                self.exit_page()
                return True
            self.click_box(pick["box"], after_sleep=0.4)
            self.click_box(confirm, after_sleep=1.0)
            # 小游戏会自己打完（用户 2026-10-29 口径），中间只有一段没有按钮的
            # 动画：交给 run() 的等待分支，不要点、也不要让卡死看门狗误判。
            self._arcade_wait_since = time.time()
            self.log_info(f"游戏厅：买了「{pick['attr']}」小游戏"
                          f"（{pick['quality']}，奖励上限 {pick['hi']}，"
                          f"价格 {pick['price']}，零用钱 {money}，"
                          f"队友 {self._arcade_mates(pick)} 人），"
                          "等它自己打完")
            return True

        self.log_warning("游戏厅：没有「确定」按钮 → 退出")
        self.exit_page()
        return True

    WINTER_OUTING_SETTLE_TICKS = 1     # 头一拍只等淡入，不点卡也不点按钮

    def handle_winter_outing_pick(self, texts):
        """雪原「出行建材预选」三选一浮层：按温度选目标卡，再点「预选」。

        2026-12-27 用户口径（与科目页 1/3/5 周周五规则无关，这里只看温度）：
        - 温度够（寒冷/温暖，≥ -20℃）→ 选本流派建筑（扭蛋/小游戏→营舍，训练→球场，商店→餐车）；
        - 温度不够（极寒/严寒，< -20℃）→ 优先选能升级的卡（cur + 获得 >= 需要），
          多张能升本流派优先、否则左起第一张，没有能升的回退本流派。

        交互是两步：先点卡片选中（四角亮黄角框、「预选」由灰变黄），再点「预选」。
        每拍重算当前选中态，不缓存「我点过了」，选错卡会自己纠正回来。

        2026-12-30：只在「雪原越冬」训练代码下启用。
        """
        if not season.is_winter(self):
            return False
        if not page_registry.is_page(self, texts, "winter_outing_pick"):
            return False
        ticks = getattr(self, "_winter_outing_ticks", 0) + 1
        self._winter_outing_ticks = ticks
        if ticks <= self.WINTER_OUTING_SETTLE_TICKS:
            self.sleep(0.3)
            return True
        cards = self.read_winter_outing_cards(texts)
        # 三座建筑的数值一个都没读出来 = 卡片还在淡入，再等一拍，别盲点固定位置。
        if not any(c["cur"] is not None and c["need"] is not None
                   and c["gain"] for c in cards.values()):
            self.log_debug("出行建材预选：卡片数值还没读全 → 等下一拍")
            self.sleep(0.3)
            return True
        temp = self.read_winter_temperature(texts)
        target, why = self.winter_outing_card_pick(cards, temp, self.style)
        pre_target = self.winter_preselect_target(texts)
        selected = self.winter_outing_card_selected(target)
        if selected and pre_target is not None:
            self.log_info(f"出行建材预选：{why} → 目标「{target}」已选中、"
                          f"「预选」已点亮，点击「预选」")
            self.click_button("preselect", texts=texts, after_sleep=0.8, must=False)
            self.info_set("预选建材", target)
            return True
        # 点目标卡卡片中部（避开顶部标题和底部数字，点实心卡身）。
        col_x = {"球场": 0.187, "餐车": 0.493, "营舍": 0.800}[target]
        cx, cy = int(self.width * col_x), int(self.height * 0.57)
        self.log_info(f"出行建材预选：{why} → 选「{target}」"
                      f"（当前选中={selected}，预选已亮={pre_target is not None}）")
        self.click(cx, cy, after_sleep=0.5)
        return True

    def handle_go_out(self, texts):
        """周末首页：点「出行」进地图。

        实机（2026-10-25 周六）：出行页只有「出行」两个字，没有任何地点名，
        所以 handle_weekend 认不出来，必须先点这一下。

        2026-10-29 口径：周末首页**不再进店**（进店统一由
        `training/daycycle.py: late_shop_step` 判断：看到「新品上市」标签才进），
        这里只负责点出行。

        **判断在 `training/daycycle.py`**（与训练日那个入口同级）：
        `outing_offer(..., block_if_used=False)` —— 周末出行是**主流程**，
        不是野上泷周五那种「额外外出」，所以**不受** `outing_done` 限制。
        """
        # 地图上没有「出行」按钮（2026-10-27 修正）：旧判据是「有地点名就是地图」，
        # 但周末首页的台词也含地点名（「告诉她公园的草坪是假的」），
        # 结果首页被判成地图、永远不点「出行」。现在统一用「有出行 = 首页」。
        if self.match_text(texts, "出行") is None:
            return False
        # 2026-11-14 用户口径（游戏设置）：第 7 周周日不能再出行，只进商店。
        # 游戏里这页即使还露出「出行」也不点，避免空点。
        week, day = self.current_day(texts)
        if week == SHOP_SEASON_WEEKS and day == "日":
            self.log_info("第7周星期日：不能再出行 → 不点「出行」")
            return False

        # 训练日里的额外出行（野上泷：周五也能出行）：一天只用一次。
        # 用过之后如果又停在一个「有出行」的页面（进地图又退回来的首页），
        # 再点就是「出行 → 地图 → 退回首页」打转，所以这里直接退出去。
        # 注意：**只对非周末生效** —— 周末出行是主流程，每次进地图都要点。
        # `outing_done` 由 `handle_weekend` 在**真的看到地图**那一拍置位
        # （2026-11-03），所以「点了出行但没进地图」时这里还会再点一次，
        # 不会出现「周五点空一次就整天进不去」。
        st = self.day_state()
        day = st.date[1] if st.date else day
        if st.outing_done and day not in ("六", "日"):
            self.exit_page()
            self.log_info("训练日的额外出行已经用过 → 返回主界面")
            return True
        # 训练流周末（周六/周日）先等两拍：加训页可能还没画出横幅/上一格「训练」，
        # 只有主按钮「出行」时会被判成周末首页；等两拍让它长出来，再决定点不点。
        # 已经进过地图（outing_done）的周末首页不必再等。
        if (self.style == "训练流" and day in ("六", "日")
                and not st.outing_done):
            ticks = getattr(self, "_go_out_ticks", 0) + 1
            self._go_out_ticks = ticks
            if ticks <= self.GO_OUT_SETTLE_TICKS:
                self.log_info(
                    f"周末首页：训练流先等 {ticks}/{self.GO_OUT_SETTLE_TICKS} 拍"
                    "（防加训页按钮/横幅未画出时误点出行）")
                return True

        # 2026-10-30 用户截图（野上泷周五额外周末）：对话框里有一句
        # 「今天可以出行哦！要不…」，click_text("出行") 会命中这句**台词**
        # （日志 `left_click 今天可以出行哦！要不 (950, 182)`），不是右侧按钮。
        # 2026-10-31：判据收进 parsers.find_go_out_button（只认整词/短词，
        # 多个候选时优先右下按钮区），训练日那边也用它，别各写一份。
        action, reason = self.outing_offer(texts, block_if_used=False)
        if action == "点按钮":
            target = self.find_go_out_button(texts)
            self.click_box(target, after_sleep=0.6)
            self.log_info(f"周末：点「出行」进地图"
                          f"@({target.x + target.width // 2},"
                          f"{target.y + target.height // 2})")
        else:
            # 只有台词、没有按钮：这一拍什么都不点，等下一拍按钮出来。
            # 注意：这里**不点台词** —— 周末首页的台词不是按钮，
            # 点它就是对话框里的空点击（2026-10-30、2026-11-02 实跑）。
            return False
        return True

    def venue_on_discount(self, texts, label_box):
        """地点名字**左边**有没有红色大号「打折」字样。

        用户 2026-10-30：打折标记是地点名左侧的红色大号文字「打折」。
        用 OCR 文本判（游戏里这两个字够大，OCR 能读到——2026-10-30 01:32 的
        handle_weekend 事件里就出现了「打折」）；位置要求在同一行、且在名字左边，
        避免把别处的「打折」算进来。
        """
        if label_box is None:
            return False
        cx = label_box.x + label_box.width / 2
        cy = label_box.y + label_box.height / 2
        for t in texts or []:
            name = t.name.strip()
            if "打折" not in name:
                continue
            tcx = t.x + t.width / 2
            tcy = t.y + t.height / 2
            if tcx < cx and abs(tcy - cy) <= self.height * 0.12:
                return True
        return False

    def handle_weekend(self, texts):
        """出行地图（周末 + 训练日的额外出行）：去今天该去的地点。

        用户 2026-10-29 / 2026-11-10 / 2026-11-11 / 2026-11-17 口径
        （见 `strategy/styles.py` 的 `weekend_places`）：
        - **训练流**：按精力缺口选动作（缺口 = 上限−当前）——
          缺口 < 30 → 餐厅 → 公园；缺口 ≥ 30 的周六 → 餐厅 → 公园
          （单卡队友 <3 人就退出餐厅回公园）；缺口 ≥ 30 的周日 → 公园；
          第 7 周周六 · 钱 >120 → 步行街 → 餐厅；缺口读不到 → 餐厅 → 公园；
        - **商店流**：周六/周日去餐厅打工；
        - **扭蛋流 / 小游戏流**：候选固定「主地点 + 餐厅」，**与星期无关**
          （2026-11-10：训练日的额外出行日也走同一条门槛）——
          零用钱 ≥ 360 → 主地点，< 360 → 餐厅打工，队友和标签都不参与
          （`places/map.py: prefer_venue`）。
        """
        # 周末首页有「出行」大按钮，地图上没有（2026-10-27 核对 run2 地图页三帧 OCR：
        # 地图只有「公园/公园+」「游戏厅/属性+」「步行街/零用钱+」，无「出行」）。
        # 台词常含地点名（「告诉她公园的草坪是假的」「游戏厅地狱挑战开始了！」），
        # 只靠地点名会把首页当地图：点中台词 → 误 mark_visited → todo 空 → 点右上角。
        if not self.weekend_map_page(texts):
            return False
        st = self.day_state()
        # 2026-11-03：**真的看到地图**这一刻才记「今天的出行机会用掉了」。
        # 记账点原来在 `handle_training_day` 的点击处，于是点空了也算用过 ——
        # 周五（野上泷额外周末）当天就再也进不去地图（`handle_go_out` 对非周末
        # 的 `outing_done` 是直接返回）。放这里同时也保住了「出图 → 回首页 →
        # 再点出行」的打转守卫。
        self.mark_outing_used()
        visited = st.visited
        day = st.date[1] if st.date else None

        # 今天要走的步骤：地图模块算主计划 + 急招 detour。
        # visited / gacha_tried 的过滤已经收进 `weekend_plan`。
        plan = self.weekend_plan(day, st, texts)
        if not plan:
            # 地点都去过：停在周末地图上什么都不会发生（2026-10-26 卡死：
            # 地图被 story_arrow 当成剧情页连点 ▼，反复 50 秒）。
            # 点右上角返回周末首页，让当天结算。
            st.current_step = None
            self.log_info(f"周末：{sorted(visited)} 都去过了 → 返回")
            self.exit_page()
            return True

        # 日志打**真实**星期：旧写法 `'日' if day == '日' else '六'` 把周五也印成
        # 「周末六」，排查「周五没进出行地图」时会把周五看成周六（2026-11-03）。
        self.log_info(f"周末（星期{day or '读不到'}）：待走 "
                      f"{[s.place for s in plan]}（已去 {sorted(visited)}）")
        for step in plan:
            place = step.place
            # 只认「公园」「餐厅」这种**整框就是地点名**的按钮。
            # 2026-10-27 事故：地图页有对白「告诉她公园的草坪是假的」「要去野餐」，
            # match_text 的包含匹配会命中长句，click_box 点到句子中间（图上什么都没发生），
            # 下一拍又判「都去过了」→ 返回死循环。
            display = (labels.WEEKEND_PLACE_DISPLAY.get(place)
                       if season.is_winter(self) else None)
            names = (place, display) if display else (place,)
            target = None
            for nm in names:
                target = self.exact_text(texts, (nm,))
                if target is not None:
                    break
                target = next((t for t in texts
                               if nm in t.name and len(t.name.strip()) <= 4), None)
                if target is not None:
                    break
            if target:
                # 不在这里记 visited：要等地点的内页 handler 真认到标题才登记，
                # 否则「点了没打开」也会被当成去过（2026-10-26 公园没打开就被跳过）。
                # current_step 让餐厅 handler 知道这趟是主计划还是急招插队。
                st.current_step = step
                self.click_box(target, after_sleep=0.5)
                self.log_info(f"周末点「{place}」（{self.style}）")
                return True
        return False
