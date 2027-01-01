"""商店决策的基线用例（2026-11-15）。

只做一件事：把 `pick_shop_item` 当前的行为钉住，供谓词化重写时当裁判。
**不改逻辑**；如果某条用例和文档口径冲突，先记下来，不要顺手改代码。

为什么单独一个文件：`tests/test_training_rules.py` 是多会话共写的大文件，
这套决策表放在这里，谓词化时只动这个文件。
"""

import os
import sys
import unittest
from types import SimpleNamespace

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)

from src.tasks.training import config_spec, season  # noqa: E402
from src.tasks.training.constants import SHOP_ITEMS  # noqa: E402
from src.tasks.training.places.shop import ShopPlace  # noqa: E402
from src.tasks.training.places.street import StreetPlace  # noqa: E402

POLICY = "红包→彩→金→紫"


def item(name, price, quality="金", y=300):
    return {"name": name, "price": price, "quality": quality, "y": y}


class ShopTask(ShopPlace, StreetPlace):
    """只实现 `pick_shop_item` 需要的最小环境（不启动游戏、不 OCR）。

    2026-12-14：商店的 120 储备改为读 `gacha_targets()` / `top_gacha_got()`
    （「笔记继承 / 球员位置」开关），所以夹具也要带上 StreetPlace 和
    **真实的 default_config**（和生产一样）。
    """

    def __init__(self, style="训练流", day=(8, "一")):
        self._style = style
        self._day = SimpleNamespace(date=day)
        self.config = config_spec.build_default_config()
        self.logs = []

    @property
    def style(self):
        return self._style

    @property
    def style_known(self):
        return True

    def current_day(self, texts=None):
        return self._day.date

    def log_info(self, msg):
        self.logs.append(msg)


class ShopPageShopTask(ShopTask):
    """模拟商店内页：顶栏没有「第N周 星期X」，`current_day` 读不到。"""

    def current_day(self, texts=None):
        return (None, None)


class FirstDayShopTask(ShopPageShopTask):
    """第一天进店：`_day` 还没建过，只有流程层每拍维护的 `_day_key`。"""

    def __init__(self, style="扭蛋流", day_key=(1, "一")):
        super().__init__(style=style, day=(1, "一"))
        self._day = None
        self._day_key = day_key


class ShopDecisionBaseline(unittest.TestCase):
    def pick(self, items, money=300, week=6, day="一", stamina=None,
             stamina_max=None, style="训练流", policy=POLICY, **kw):
        task = ShopTask(style=style, day=(week, day))
        pick, _reason = task.pick_shop_item(
            items, money, policy, stamina=stamina, stamina_max=stamina_max, **kw)
        return pick["name"] if pick else None

    # ---------- 现金必拿 ----------
    def test_cash_free_first(self):
        self.assertEqual(self.pick(
            [item("老板的馈赠", 0), item("器材手册+", 100)], money=0),
            "老板的馈赠")

    def test_cash_free_even_when_money_unknown(self):
        self.assertEqual(self.pick(
            [item("老板的馈赠", 0), item("器材手册+", 100)], money=None),
            "老板的馈赠")

    def test_cash_paid_when_affordable(self):
        self.assertEqual(self.pick(
            [item("大乐透", 60), item("器材手册+", 100)], money=60),
            "大乐透")

    def test_cash_paid_not_bought_when_poor(self):
        self.assertIsNone(self.pick([item("大乐透", 60)], money=50))

    # ---------- 第 7 周前后 ----------
    def test_gacha_style_before_week7_only_takes_paid_cash_and_stamina(self):
        # 2026-12-17：扭蛋/小游戏最后一天前只买现金+精力；付费手册/非功能不买。
        self.assertIsNone(self.pick(
            [item("器材手册+", 100), item("赠品", 10, "蓝")],
            week=3, style="扭蛋流"))

    def test_gacha_minigame_no_attribute_through_week7_saturday(self):
        # 2026-12-17：属性/秘籍最后一天前不买（扭蛋/小游戏同样）。
        for style in ("扭蛋流", "小游戏流"):
            self.assertIsNone(self.pick(
                [item("投射秘籍", 60)], week=7, day="六", style=style))

    def test_gacha_minigame_buys_attribute_week7_sunday(self):
        # 第 7 周周日（最后一天）：只买属性 + 0 元，蓝色也买。
        for style in ("扭蛋流", "小游戏流"):
            self.assertEqual(self.pick(
                [item("投射秘籍", 60)], week=7, day="日", style=style),
                "投射秘籍")
            self.assertEqual(self.pick(
                [item("投射秘籍", 60, "蓝")], week=7, day="日", style=style),
                "投射秘籍")

    def test_gacha_week7_unknown_day_stays_restricted(self):
        # 第 7 周但星期读不到：保守按未到周日处理（不买属性）。
        self.assertIsNone(self.pick(
            [item("投射秘籍", 60)], week=7, day=None, style="扭蛋流"))

    def test_training_style_week7_saturday_no_attribute(self):
        # 2026-12-17：属性/秘籍最后一天（第 7 周周日）之前不买，周六也不买。
        self.assertIsNone(self.pick(
            [item("投射秘籍", 60)], week=7, day="六"))

    def test_training_style_buys_paid_before_week7(self):
        # 训练流第 1–6 周可买训练专属（牛奶）和精力等，不再「只拿必拿」。
        self.assertEqual(self.pick(
            [item("特训牛奶", 50)], week=3), "特训牛奶")

    def test_gacha_style_before_week7_on_shop_page_without_date(self):
        # 商店内页顶栏没有日期：current_day 读不到，沿用当天状态的日期。
        task = ShopPageShopTask(style="扭蛋流", day=(1, "一"))
        pick, _reason = task.pick_shop_item(
            [item("器材指导教程", 120)], 250, POLICY)
        self.assertIsNone(pick)

    def test_training_style_on_shop_page_without_date(self):
        # 同一页训练流不受「留钱」限制，仍按顺序买（第 2 周起不受雪原第一周限制）。
        task = ShopPageShopTask(style="训练流", day=(2, "一"))
        pick, _reason = task.pick_shop_item(
            [item("器材指导教程", 120)], 250, POLICY)
        self.assertEqual(pick["name"], "器材指导教程")

    def test_gacha_first_day_uses_flow_day_key(self):
        # 第一天进店时 `_day` 还没建过：回退 flow 每拍维护的 `_day_key`，
        # 否则日期白名单会整条跳过（2026-12-03 实跑买了 50 元饮料）。
        task = FirstDayShopTask()
        pick, _reason = task.pick_shop_item(
            [item("偶然饮料+", 50, "紫")], 170, POLICY)
        self.assertIsNone(pick)

    # ---------- 最后一天之前留 120 给扭蛋（2026-11-15 用户口径） ----------
    def test_keeps_120_for_gacha_before_last_day(self):
        # 149 块买 60 的教科书（训练专属），买完只剩 89 < 120 → 不买
        self.assertIsNone(self.pick([item("投射教科书", 60)], money=149, week=6))

    def test_spends_only_above_the_floor(self):
        # 200 块买 60，剩 140 ≥ 120 → 买
        self.assertEqual(self.pick([item("投射教科书", 60)], money=200, week=6),
                         "投射教科书")

    def test_last_day_ignores_the_floor(self):
        # 第 7 周周日是最后一天：149 也照样买
        self.assertEqual(self.pick([item("投射秘籍", 60)], money=149,
                                   week=7, day="日"), "投射秘籍")

    def test_last_day_blue_attribute_uses_flow_day_key(self):
        # 2026-12-06 实跑：商店内页 `_day.date` 停在周六，`_day_key` 已是周日；
        # 第 7 周周日「属性商品蓝色也买」必须按 `_day_key` 判。
        task = ShopPageShopTask(style="扭蛋流", day=(7, "六"))
        task._day_key = (7, "日")
        pick, _reason = task.pick_shop_item(
            [item("投射秘籍", 60, "蓝")], 384, POLICY)
        self.assertEqual(pick["name"], "投射秘籍")

    def test_floor_does_not_block_free_items(self):
        self.assertEqual(self.pick([item("精力饮料", 0, "蓝")], money=30, week=6),
                         "精力饮料")

    def test_floor_kept_until_both_targets_got(self):
        # 只拿到笔记继承：球员位置还没到手（开关默认开）→ 仍要留 120
        task = ShopTask(day=(6, "一"))
        task._top_gacha_got = {"笔记继承"}
        pick, _reason = task.pick_shop_item(
            [item("投射教科书", 60)], 149, POLICY)
        self.assertIsNone(pick)

    def test_floor_dropped_after_both_targets_got(self):
        # 两张都到手 → 最后一天之前也不再留 120
        task = ShopTask(day=(6, "一"))
        task._top_gacha_got = {"笔记继承", "球员位置"}
        pick, _reason = task.pick_shop_item(
            [item("投射教科书", 60)], 149, POLICY)
        self.assertEqual(pick["name"], "投射教科书")

    def test_floor_only_note_when_player_position_off(self):
        # 关闭球员位置：笔记继承到手就放开，不用等球员位置
        task = ShopTask(day=(6, "一"))
        task.config["扭蛋购买球员位置"] = False
        task._top_gacha_got = {"笔记继承"}
        pick, _reason = task.pick_shop_item(
            [item("投射教科书", 60)], 149, POLICY)
        self.assertEqual(pick["name"], "投射教科书")

    def test_floor_applies_to_all_styles(self):
        # 2026-12-17：预留 120 所有流派都遵守（扭蛋流用精力试）。
        task = ShopTask(style="扭蛋流", day=(6, "一"))
        pick, _reason = task.pick_shop_item(
            [item("精力饮料++", 50)], 160, POLICY,
            stamina=50, stamina_max=130)
        self.assertIsNone(pick)          # 160-50=110 < 120
        pick, _reason = task.pick_shop_item(
            [item("精力饮料++", 50)], 170, POLICY,
            stamina=50, stamina_max=130)
        self.assertEqual(pick["name"], "精力饮料++")

    def test_floor_is_strategy_param(self):
        from src.tasks.training import params
        self.assertEqual(
            int(params.get("shop.keep_money_before_last_day")), 120)

    # ---------- 品质与排序 ----------
    def test_quality_color_first(self):
        # 同档（教科书）品质先于科目/等级：彩防守 > 紫投射。
        self.assertEqual(self.pick(
            [item("投射教科书", 100, "紫"),
             item("防守教科书", 100, "彩")]), "防守教科书")

    def test_same_quality_prefers_larger_value(self):
        # 属性最后一天才买；最后一天同品质 全能++ 值 60 > 全能+ 36。
        self.assertEqual(self.pick(
            [item("全能饮料+", 110, "金"), item("全能饮料++", 150, "金")],
            week=7, day="日"), "全能饮料++")

    def test_equipment_manual_series_values(self):
        # 2026-12-17：器材手册系列按 TSV 详情登记真实效果值（+5/+10/+15）。
        self.assertEqual(SHOP_ITEMS["器材手册"], ("equipment_boost", 80, 5))
        self.assertEqual(SHOP_ITEMS["器材手册+"], ("equipment_boost", 100, 10))
        self.assertEqual(SHOP_ITEMS["器材手册++"], ("equipment_boost", 110, 15))

    def test_equipment_manual_buyable_again(self):
        # 2026-12-17 最终口径：器材手册是训练流专属，放在训练流专属档最后。
        self.assertEqual(self.pick(
            [item("器材手册", 80), item("器材手册+", 100),
             item("器材手册++", 110)], week=6, style="训练流"), "器材手册++")
        self.assertEqual(self.pick(
            [item("器材手册", 80), item("器材手册+", 100)],
            week=6, style="训练流"), "器材手册+")
        # 训练流专属：商店流 / 扭蛋 / 小游戏都不买。
        for style in ("商店流", "扭蛋流", "小游戏流"):
            self.assertIsNone(self.pick(
                [item("器材手册+", 100)], week=6, style=style))
        # 第 7 周价值过滤仍把它挡掉。
        self.assertIsNone(self.pick(
            [item("器材手册+", 100)], week=7, day="三", style="训练流"))

    def test_added_gap_items_values(self):
        # 2026-12-17 按图鉴 TSV 补齐缺口商品的数值（未采到的 6 条仍不在表内）。
        self.assertEqual(SHOP_ITEMS["全能饮料"], ("attribute", 70, 18))
        self.assertEqual(SHOP_ITEMS["精力饮料"], ("stamina", 30, 20))
        self.assertEqual(SHOP_ITEMS["投射秘籍"], ("attribute", 60, 20))
        self.assertEqual(SHOP_ITEMS["奇妙防守秘籍++"], ("attribute", 70, 35))
        self.assertEqual(SHOP_ITEMS["大师课程+"], ("attribute", 100, 60))
        self.assertEqual(SHOP_ITEMS["大师课程++"], ("attribute", 130, 90))

    def test_textbook_plus_beats_base_by_level(self):
        # 同品质内 +（训练等级 2）优先基础（等级 1），6 科一致。
        for name in ("投射教科书", "弹跳教科书", "防守教科书", "体能教科书",
                     "运控教科书", "意识教科书"):
            self.assertEqual(self.pick(
                [item(name, 100, "紫"), item(name + "+", 150, "紫")]),
                name + "+")

    def test_refreshed_drink_series_orders_by_tier(self):
        # 属性最后一天才买；特调/摇摆同品质 ++ > + > 基础（value 20/40/60）。
        for base in ("特调专属饮料", "摇摆专属饮料"):
            self.assertEqual(self.pick(
                [item(base, 60), item(base + "+", 100),
                 item(base + "++", 130)], week=7, day="日"), base + "++")

    def test_blue_never_bought(self):
        # 非流派专属的蓝卡不买；流派专属已放开颜色限制；第 6 周起蓝也买
        self.assertIsNone(self.pick(
            [item("投射秘籍", 100, "蓝")], week=4, style="商店流"))
        self.assertIsNone(self.pick(
            [item("投射秘籍", 100, "蓝")], week=5, style="商店流"))
        # 第 6 周起蓝也买（不再等第 7 周周日）；第 7 周周六也放开
        self.assertEqual(self.pick(
            [item("投射秘籍", 100, "蓝")], week=6, style="商店流"),
            "投射秘籍")
        self.assertEqual(self.pick(
            [item("投射秘籍", 100, "蓝")], week=7, day="六", style="商店流"),
            "投射秘籍")
        # 白卡第 6 周起仍不买
        self.assertIsNone(self.pick(
            [item("投射秘籍", 100, "白")], week=6, style="商店流"))

    def test_unknown_money_does_not_buy_paid(self):
        self.assertIsNone(self.pick([item("投射教科书", 100)], money=None))

    def test_free_ignores_money(self):
        self.assertEqual(self.pick([item("精力饮料", 0)], money=0),
                         "精力饮料")

    def test_free_style_gift_beats_paid_item(self):
        """常客福利 0 元神秘补给箱：不花零用钱，排在同屏付费商品前。"""
        self.assertEqual(self.pick(
            [item("专属饮料+", 90, "紫"), item("神秘补给箱", 0, "蓝")],
            money=192, week=4, style="商店流"), "神秘补给箱")

    def test_style_exclusive_ignores_color(self):
        """本流派专属商品蓝/白也买；其他流派的付费专属仍不买。"""
        for quality in ("蓝", "白"):
            self.assertEqual(self.pick(
                [item("器材手册+", 100, quality)],
                money=300, week=4, style="训练流"), "器材手册+")
        self.assertIsNone(self.pick(
            [item("器材手册+", 100, "蓝")],
            money=300, week=4, style="商店流"))

    def test_luxury_supply_box_free_always_taken(self):
        """2027-01-01 用户反馈：豪华补给箱 = 商店补给达标赠送的 0 元属性品，必须拿。

        同名不同品质（蓝/紫/金同叫「豪华补给箱」）都照拿；0 元优先于付费；
        第 7 周整周也照拿（不受属性/周数过滤），各流派一致。
        """
        for quality in ("彩", "金", "紫", "蓝", "白", "未知"):
            self.assertEqual(self.pick(
                [item("豪华补给箱", 0, quality)],
                money=300, week=4, style="商店流"), "豪华补给箱")
        self.assertEqual(self.pick(
            [item("专属饮料+", 90, "紫"), item("豪华补给箱", 0, "白")],
            money=192, week=4, style="商店流"), "豪华补给箱")
        for style in ("商店流", "训练流", "扭蛋流"):
            self.assertEqual(self.pick(
                [item("豪华补给箱", 0, "白")], money=300, week=7, day="一",
                style=style), "豪华补给箱")

    def test_lushen_hufu_first_before_cash_and_free(self):
        """2027-01-01 用户口径：鹿神护符（商店流专属，商店道具效果+10%）
        会提升金额类收益 → 排在金额类/免费品/其他商品之前；
        仍遵守 120 预留；其他流派不买。"""
        # 同屏有金额类（老板的馈赠 0 元）→ 商店流先买鹿神护符
        self.assertEqual(self.pick(
            [item("老板的馈赠", 0, "蓝"), item("鹿神护符", 120, "金")],
            money=300, week=2, style="商店流"), "鹿神护符")
        # 免费品 / 精力 / 属性都不挡它
        self.assertEqual(self.pick(
            [item("精力饮料", 30, "紫"), item("豪华补给箱", 0, "蓝"),
             item("鹿神护符", 120, "金")],
            money=300, week=2, style="商店流"), "鹿神护符")
        # 其他流派不买（选流程里能买的精力饮料）
        for style in ("训练流", "扭蛋流", "小游戏流"):
            self.assertEqual(self.pick(
                [item("鹿神护符", 120, "金"), item("精力饮料", 30, "紫")],
                money=300, week=2, style=style), "精力饮料")
        # 120 预留：钱 200 买完剩 80 < 120 → 不买，先买别的
        self.assertEqual(self.pick(
            [item("鹿神护符", 120, "金"), item("精力饮料", 30, "紫")],
            money=200, week=2, style="商店流"), "精力饮料")
        # 钱 240 买完剩 120 → 买
        self.assertEqual(self.pick(
            [item("鹿神护符", 120, "金"), item("精力饮料", 30, "紫")],
            money=240, week=2, style="商店流"), "鹿神护符")
        # 零用钱读不到不盲买（只剩付费商品时直接关店）
        self.assertIsNone(self.pick(
            [item("鹿神护符", 120, "金"), item("精力饮料", 30, "紫")],
            money=None, week=2, style="商店流"))

    def test_other_style_free_gift_now_buyable(self):
        """0 元商品不是负收益：其他流派的专属免费商品也能买，且排在付费前。"""
        self.assertEqual(self.pick(
            [item("神秘补给箱", 0, "蓝"), item("精力饮料", 30, "紫")],
            money=300, week=4, style="训练流"), "神秘补给箱")
        self.assertEqual(self.pick(
            [item("神秘补给箱", 0, "蓝"), item("精力饮料", 30, "紫")],
            money=300, week=3, style="扭蛋流"), "神秘补给箱")

    def test_free_negative_drink_uses_gap_gate(self):
        # 2026-11-24：苦味/怪味不再在永不买名单；2026-12-25：0 元免费也要过精力门槛。
        self.assertEqual(self.pick([item("苦味饮料", 0)]), "苦味饮料")
        self.assertIsNone(self.pick(
            [item("苦味饮料", 0)], stamina=76, stamina_max=130))

    def test_free_stamina_item_still_uses_gap_gate(self):
        """2026-12-25 用户口径：0 元精力商品（白神特制饮料）也要判精力缺口；
        2026-12-26 按白神天赋加成后的实际值 65 判（50 × 1.3）。"""
        drink = item("白神特制饮料", 0)
        drink["detail_category"] = "stamina"
        drink["stamina_amount"] = 65
        # 77/130 缺口 53 ≤ 60 → 拒
        self.assertIsNone(self.pick(
            [drink], week=5, style="商店流", stamina=77, stamina_max=130))
        # 100/130 立刻 +65 溢出 → 拒
        self.assertIsNone(self.pick(
            [drink], week=5, style="商店流", stamina=100, stamina_max=130))
        # 66/130 缺口 64 > 60 但 66+65=131 溢出 → 拒
        self.assertIsNone(self.pick(
            [drink], week=5, style="商店流", stamina=66, stamina_max=130))
        # 60/130 缺口 70 > 60 且 60+65=125 ≤ 130 → 拿
        self.assertEqual(self.pick(
            [drink], week=5, style="商店流", stamina=60, stamina_max=130),
            "白神特制饮料")

    def test_stamina_enhance_item_above_exclusive_and_no_gate(self):
        """2027-01-01：精力增益类（stamina_enhance）流派通用、不判缺口，
        优先级仅次于精力恢复类；烤甘薯（+10 上限）第 7 周起不买。"""
        from src.tasks.training import codex
        entry = codex.lookup("烤甘薯")
        self.assertIsNotNone(entry)
        self.assertEqual(entry.get("category"), "stamina_enhance")
        self.assertFalse(entry.get("exclusive"))
        self.assertEqual(entry.get("styles"), [])
        self.assertEqual(
            ShopPlace().parse_shop_detail("本局精力上限+10"), "stamina_enhance")
        # 同价同品质：烤甘薯（增益）优先于属性商品
        self.assertEqual(self.pick(
            [item("烤甘薯", 60), item("专属饮料", 60)],
            money=500, week=2, style="商店流"), "烤甘薯")
        # 满精力也不被恢复门槛拒；非商店流也能买
        self.assertEqual(self.pick(
            [item("烤甘薯", 60)], money=500, week=2, style="扭蛋流",
            stamina=130, stamina_max=130), "烤甘薯")
        # 第 7 周精力类：不再买
        self.assertIsNone(self.pick(
            [item("烤甘薯", 60)], money=500, week=7, day="三", style="商店流"))

    def test_parse_detail_stamina_enhance_minus_goes_attribute(self):
        """2026-12-28：苦荞茶「本局精力上限-10」必须归属性，不能当增益类。"""
        place = ShopPlace()
        self.assertEqual(
            place.parse_shop_detail("本局精力上限-10，随机一个属性+100+43"),
            "attribute")
        self.assertEqual(
            place.parse_shop_detail("本局精力上限－10，随机一个属性+100"),
            "attribute")
        self.assertEqual(
            place.parse_shop_detail("本局精力上限+10"), "stamina_enhance")

    def test_trade_stamina_max_item_gated(self):
        """2026-12-28 用户口径：苦荞茶换精力上限（-10），只有上限 >130 或第 7 周起才买。"""
        from src.tasks.training import codex
        from src.tasks.training.constants import (SHOP_TRADE_ATTRIBUTE,
                                                  SHOP_TRADE_STAMINA_MAX_FLOOR)
        self.assertEqual(SHOP_TRADE_ATTRIBUTE, ("苦荞茶",))
        self.assertEqual(SHOP_TRADE_STAMINA_MAX_FLOOR, 130)
        entry = codex.lookup("苦荞茶")
        self.assertIsNotNone(entry)
        self.assertEqual(entry.get("category"), "attribute")
        self.assertEqual(entry.get("attr_kind"), "random")
        tea = item("苦荞茶", 100)
        # 上限正好 130（没有余量）第 5 周：负收益，拒买
        self.assertIsNone(self.pick(
            [tea], week=5, style="商店流", stamina=47, stamina_max=130))
        # 上限 140 有余量：第 5 周也买（所有流派同一口径）
        for style in ("商店流", "扭蛋流", "训练流"):
            self.assertEqual(self.pick(
                [tea], week=5, style=style, stamina=47, stamina_max=140),
                "苦荞茶", style)
        # 第 7 周起上限 130 也买，周中不用等周日
        for style in ("商店流", "扭蛋流", "训练流"):
            self.assertEqual(self.pick(
                [tea], week=7, day="三", style=style,
                stamina=47, stamina_max=130), "苦荞茶", style)
        # 上限 / 周数读不到 → 保守拒
        self.assertIsNone(self.pick([tea], week=5, style="商店流"))
        # 同屏有其他商品时只丢苦荞茶，别的照买
        self.assertEqual(self.pick(
            [tea, item("投射秘籍", 60)], week=5, style="商店流",
            stamina=47, stamina_max=130), "投射秘籍")

    # ---------- 最后一周 / 最后一场 ----------
    def test_final_week_no_milk(self):
        self.assertIsNone(self.pick([item("特训牛奶", 50)], week=7, day="三"))

    def test_final_week_before_sunday_no_attribute(self):
        # 2026-12-17：属性/秘籍最后一天之前不买，第 7 周周三也不买。
        self.assertIsNone(self.pick(
            [item("全能饮料+", 100)], week=7, day="三"))

    def test_final_match_blue_attribute_allowed(self):
        self.assertEqual(self.pick(
            [item("全能饮料+", 100, "蓝")], week=7, day="日"), "全能饮料+")

    # ---------- 精力商品 ----------
    def test_milk_stamina_gate_uses_60(self):
        """2026-12-25 截图：牧场牛奶 精力+60（随机推荐属性+30），按 60 判门槛。

        34/130（缺口 96）不溢出且缺口 >60 → 买；80/130 缺口 50 ≤60 → 拒；
        90/130 立刻 90+60=150 溢出 → 拒。
        """
        from src.tasks.training.constants import SHOP_STAMINA_ITEMS
        self.assertEqual(SHOP_STAMINA_ITEMS["牧场牛奶"], ("immediate", 60))
        milk = item("牧场牛奶", 70, "金")
        self.assertEqual(self.pick(
            [milk], style="商店流", stamina=34, stamina_max=130), "牧场牛奶")
        self.assertIsNone(self.pick(
            [milk], style="商店流", stamina=80, stamina_max=130))
        self.assertIsNone(self.pick(
            [milk], style="商店流", stamina=90, stamina_max=130))

    def test_stamina_overflow_rejected(self):
        self.assertIsNone(self.pick(
            [item("精力饮料++", 50)], stamina=120, stamina_max=130))

    def test_stamina_ok_when_room(self):
        self.assertEqual(self.pick(
            [item("精力饮料++", 50)], stamina=50, stamina_max=130),
            "精力饮料++")

    def test_stamina_gap_threshold(self):
        # 2026-12-24 用户口径：恢复精力商品缺口 >60 才买；没有当前精力绝对值门槛。
        # 缺口 54（76/130）不买（+45 虽不溢出也拒）
        self.assertIsNone(self.pick(
            [item("精力饮料+", 40)], stamina=76, stamina_max=130))
        # 缺口 65（65/130）：当前精力 65 也照买（不再要求 <60）
        self.assertEqual(self.pick(
            [item("精力饮料+", 40)], stamina=65, stamina_max=130),
            "精力饮料+")
        self.assertEqual(self.pick(
            [item("精力饮料+", 40)], stamina=59, stamina_max=130),
            "精力饮料+")

    def test_stamina_group_before_other_goods(self):
        """2026-12-17：精力第一档，早于训练专属（教科书等）。"""
        self.assertEqual(self.pick(
            [item("精力饮料++", 50), item("投射教科书+", 150)],
            stamina=50, stamina_max=130), "精力饮料++")

    def test_shop_stamina_low_level_bought_before_high_level(self):
        """2027-01-01 用户口径：商店恢复精力商品从低级的开始买，高级的最后买。"""
        # 同系列：基础（+20）→ +（+45）→ ++（+70）按恢复量升序。
        drinks = [item("精力饮料++", 70), item("精力饮料+", 50),
                  item("精力饮料", 30)]
        self.assertEqual(self.pick(drinks, stamina=50, stamina_max=130),
                         "精力饮料")
        self.assertEqual(self.pick(drinks[:2], stamina=50, stamina_max=130),
                         "精力饮料+")
        # 跨系列同样按恢复量：酸奶(+60) 先于 精力饮料++(+70)，
        # 怪味饮料(+30) 先于 酸奶(+60)。
        self.assertEqual(self.pick(
            [item("精力饮料++", 70), item("酸奶", 100)],
            stamina=50, stamina_max=130), "酸奶")
        self.assertEqual(self.pick(
            [item("酸奶", 100), item("怪味饮料", 25)],
            stamina=50, stamina_max=130), "怪味饮料")

    def test_shop_stamina_unknown_amount_falls_back_to_price(self):
        """恢复量读不到时按售价兜底：便宜的先买，贵的最后。"""
        def unknown(name, price):
            it = item(name, price)
            it["detail_category"] = "stamina"
            return it

        cheap = unknown("神秘补给剂甲", 30)
        pricey = unknown("神秘补给剂乙", 100)
        self.assertEqual(self.pick(
            [pricey, cheap], stamina=50, stamina_max=130), cheap["name"])
        self.assertEqual(self.pick(
            [item("精力饮料++", 70), unknown("神秘补给剂甲", 30)],
            stamina=50, stamina_max=130), "神秘补给剂甲")
        self.assertEqual(self.pick(
            [item("精力饮料", 30), unknown("神秘补给剂乙", 120)],
            stamina=50, stamina_max=130), "精力饮料")

    # ---------- 2026-12-17 新购买口径：白名单 / 专属档 / 属性禁令 ----------
    def test_training_exclusive_tier_order(self):
        # 精力 → 牛奶 → 同心护符 → 教程/指导书（同级）→ 教科书。
        self.assertEqual(self.pick(
            [item("特训牛奶+", 60), item("精力饮料++", 50)],
            stamina=50, stamina_max=130), "精力饮料++")
        self.assertEqual(self.pick(
            [item("特训牛奶+", 60), item("同心护符", 100)]), "特训牛奶+")
        self.assertEqual(self.pick(
            [item("同心护符", 100), item("器材指导教程+", 120)]), "同心护符")
        self.assertEqual(self.pick(
            [item("器材指导书", 100), item("器材指导书+", 130)]), "器材指导书+")
        # 教程与指导书同级：教程 40 > 指导书+ 30。
        self.assertEqual(self.pick(
            [item("器材指导书+", 130), item("器材指导教程", 100)]), "器材指导教程")
        self.assertEqual(self.pick(
            [item("投射教科书+", 150), item("器材指导书", 100)]), "器材指导书")
        # 器材手册在训练流专属档最后（教科书之后）；品质也压不过排位。
        self.assertEqual(self.pick(
            [item("器材手册+", 100), item("器材指导书", 100)]), "器材指导书")
        self.assertEqual(self.pick(
            [item("投射教科书+", 150), item("器材手册+", 100)]), "投射教科书+")
        self.assertEqual(self.pick(
            [item("投射教科书+", 150), item("器材手册+", 100, "彩")]),
            "投射教科书+")

    def test_textbook_priority_subject_same_quality(self):
        # 同品质内优先属性科目 > 其他科目。
        self.assertEqual(self.pick(
            [item("防守教科书", 100, "金"), item("投射教科书", 100, "金")],
            priority={"投射"}), "投射教科书")
        # 品质仍先于优先科目（彩防守 > 金投射）。
        self.assertEqual(self.pick(
            [item("防守教科书", 100, "彩"), item("投射教科书", 100, "金")],
            priority={"投射"}), "防守教科书")

    def test_milk_all_styles_no_gap_gate(self):
        """2027-01-01：特训牛奶归精力增益类、流派通用；满精力也买（不判缺口）。"""
        from src.tasks.training import codex
        entry = codex.lookup("特训牛奶")
        self.assertEqual(entry.get("category"), "stamina_enhance")
        self.assertFalse(entry.get("exclusive"))
        self.assertEqual(entry.get("styles"), [])
        self.assertEqual(
            ShopPlace().parse_shop_detail("训练消耗精力-40%"), "stamina_enhance")
        for style in ("训练流", "扭蛋流", "小游戏流", "商店流"):
            self.assertEqual(self.pick(
                [item("特训牛奶", 50)], week=3, style=style,
                stamina=130, stamina_max=130), "特训牛奶", style)
        # 精力增益次于精力恢复
        self.assertEqual(self.pick(
            [item("特训牛奶", 50), item("精力饮料", 30)],
            week=3, style="扭蛋流", stamina=50, stamina_max=130), "精力饮料")

    def test_winter_first_week_only_stamina_categories(self):
        """2027-01-01：雪原第一周只买精力恢复 + 精力增益（含 0 元/现金都不豁免）；
        第二周恢复原规则。"""
        w1 = dict(money=500, week=1, day="一")
        # 恢复 / 增益照常买
        self.assertEqual(self.pick(
            [item("精力饮料++", 50)], style="扭蛋流", stamina=50,
            stamina_max=130, **w1), "精力饮料++")
        self.assertEqual(self.pick(
            [item("烤甘薯", 60)], style="扭蛋流", **w1), "烤甘薯")
        self.assertEqual(self.pick(
            [item("特训牛奶+", 60)], style="商店流", **w1), "特训牛奶+")
        # 现金 / 0 元 / 护符 / 属性 / 教科书 全部等到第二周
        self.assertIsNone(self.pick([item("老板的馈赠", 0)], style="训练流", **w1))
        self.assertIsNone(self.pick([item("白神的馈赠", 0)], style="训练流", **w1))
        self.assertIsNone(self.pick([item("大乐透", 60)], style="训练流", **w1))
        self.assertIsNone(self.pick(
            [item("鹿神护符", 120)], style="商店流", **w1))
        self.assertIsNone(self.pick([item("投射秘籍", 60)], style="商店流", **w1))
        self.assertIsNone(self.pick([item("投射教科书", 100)], style="训练流", **w1))
        # 第二周起恢复原规则（护符、现金、属性都能买）
        self.assertEqual(self.pick(
            [item("鹿神护符", 120)], style="商店流", money=500, week=2, day="一"),
            "鹿神护符")
        self.assertEqual(self.pick(
            [item("老板的馈赠", 0)], style="训练流", money=500, week=2, day="一"),
            "老板的馈赠")
        # 仅雪原生效：东部大师第一周不受限
        task = ShopTask(style="训练流", day=(1, "一"))
        task.config[season.KEY] = season.EASTERN
        pick, _ = task.pick_shop_item([item("老板的馈赠", 0)], 500, POLICY)
        self.assertEqual(pick["name"], "老板的馈赠")
        # 周数完全读不到（没有日期栏/没有历史）：不按第一周限制（沿用原规则）

    def test_gacha_minigame_before_last_day_only_cash_and_stamina(self):
        # 扭蛋/小游戏：最后一天前只买现金+精力（教科书也不买）。
        self.assertIsNone(self.pick(
            [item("投射教科书", 100)], week=3, style="扭蛋流"))
        self.assertEqual(self.pick(
            [item("精力饮料++", 50)], week=3, style="扭蛋流",
            stamina=50, stamina_max=130), "精力饮料++")

    def test_attribute_banned_before_last_day_non_shop_styles(self):
        # 秘籍/属性饮料最后一天之前只有商店流能买（2026-12-19）。
        for style in ("训练流", "扭蛋流", "小游戏流"):
            self.assertIsNone(self.pick(
                [item("全能饮料+", 100)], week=3, style=style), style)
            self.assertEqual(self.pick(
                [item("全能饮料+", 100)], week=7, day="日", style=style),
                "全能饮料+")
        task = ShopTask(style="训练流", day=(None, None))
        pick, _reason = task.pick_shop_item([item("投射秘籍", 60)], 300, POLICY)
        self.assertIsNone(pick)          # 日期读不到：非商店流保守不买属性

    def test_shop_style_buys_confirmed_attribute_before_last_day(self):
        # 商店流最后一天前可以买属性（2026-12-19）：已登记的秘籍算已确认。
        self.assertEqual(self.pick(
            [item("投射秘籍", 60)], week=3, style="商店流"), "投射秘籍")
        # 详情读出 attribute 的未登记商品也算已确认。
        unknown = item("未登记属性饮料", 80)
        unknown["detail_category"] = "attribute"
        self.assertEqual(self.pick(
            [unknown], week=3, style="商店流"), "未登记属性饮料")
        # 只是名字兜底成属性、没详情也没登记的 → 仍不提前买（防误买新商品）。
        self.assertIsNone(self.pick(
            [item("赠品X", 50)], week=3, style="商店流"))
        # 蓝卡属性仍不买（最后一天才放开蓝色）。
        self.assertIsNone(self.pick(
            [item("投射秘籍", 60, "蓝")], week=3, style="商店流"))
        # 最后一天（第 7 周周日）：蓝也买，属性照旧。
        self.assertEqual(self.pick(
            [item("投射秘籍", 60, "蓝")], week=7, day="日", style="商店流"),
            "投射秘籍")

    def test_never_buy_items(self):
        for name in ("神之庇佑", "神之庇佑+", "神之庇佑++"):
            for style in ("训练流", "商店流"):
                self.assertIsNone(self.pick(
                    [item(name, 100)], week=3, style=style))

    def test_store_style_before_last_day(self):
        # 商店流不套白名单：训练专属仍被 exclusive 过滤，只买精力/已确认属性。
        self.assertIsNone(self.pick(
            [item("投射教科书", 100)], week=3, style="商店流"))
        self.assertIsNone(self.pick(
            [item("器材指导书", 100)], week=3, style="商店流"))
        self.assertEqual(self.pick(
            [item("精力饮料++", 50)], week=3, style="商店流",
            stamina=50, stamina_max=130), "精力饮料++")

    def test_non_training_day_skips_timed_training_gains(self):
        # 2026-12-20：比赛日 / 周末不出训练 → 牛奶、同心护符、教程、教科书不买；
        # 精力仍按门槛买；训练日照旧。
        for kind in ("match", "weekend"):
            task = ShopTask(style="训练流", day=(6, "六"))
            task._shop_day_kind = {"date": (6, "六"), "kind": kind}
            for name, price in (("特训牛奶+", 60), ("同心护符", 100),
                                ("器材指导书", 100), ("投射教科书", 100)):
                pick, _reason = task.pick_shop_item(
                    [item(name, price)], 500, POLICY)
                self.assertIsNone(pick, (kind, name))
            pick, _reason = task.pick_shop_item(
                [item("精力饮料++", 50)], 500, POLICY,
                stamina=40, stamina_max=130)
            self.assertEqual(pick["name"], "精力饮料++", kind)
        task = ShopTask(style="训练流", day=(6, "六"))
        task._shop_day_kind = {"date": (6, "六"), "kind": "training"}
        pick, _reason = task.pick_shop_item(
            [item("投射教科书", 100)], 500, POLICY)
        self.assertEqual(pick["name"], "投射教科书")

    def test_guaiwei_base_recorded_and_missing_stamina_is_conservative(self):
        # 2026-12-20：怪味饮料基础款漏登记恢复量，导致 120/130 又买一瓶。
        from src.tasks.training.constants import SHOP_STAMINA_ITEMS
        self.assertEqual(SHOP_STAMINA_ITEMS["怪味饮料"], ("immediate", 30))
        task = ShopTask(style="训练流", day=(6, "一"))
        # 基础款 30：120/130 再喝会溢出，必须拦
        self.assertIn("溢出", task.shop_stamina_gate(
            {"name": "怪味饮料"}, 120, 130) or "")
        # 已归 stamina 但表里漏登恢复量的：不按估值拦溢出，只走缺口门槛；
        # 缺口 30 ≤ 60 拒买（2027-01-01 用户口径：60 缺口就是余量）。
        why = task.shop_stamina_gate(
            {"name": "神秘补给剂", "price": 50, "detail_category": "stamina"},
            100, 130)
        self.assertIn("精力缺口 30", why or "")
        # 缺口 >60 时未登记恢复量照常买（不被溢出估值误拦）
        self.assertIsNone(task.shop_stamina_gate(
            {"name": "神秘补给剂", "price": 50, "detail_category": "stamina"},
            60, 130))
        # 非精力商品不在恢复表里，照常不拦
        self.assertIsNone(task.shop_stamina_gate(
            {"name": "投射教科书", "price": 100}, 100, 130))

    # ---------- 总开关 ----------
    def test_policy_buy_nothing(self):
        self.assertIsNone(self.pick(
            [item("老板的馈赠", 0)], policy="不买"))


if __name__ == "__main__":
    unittest.main()
