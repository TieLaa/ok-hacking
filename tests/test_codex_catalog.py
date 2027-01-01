"""图鉴 catalog 门禁：覆盖 TSV、字段合法、推论未被点亮时保持 inferred。"""

import io
import json
import os
import unittest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
CATALOG = os.path.join(ROOT, "src", "tasks", "training", "strategy",
                       "codex_catalog.json")
GACHA_TSV = os.path.join(ROOT, "tests", "fixtures", "codex",
                         "codex_items_gacha.tsv")
SHOP_TSV = os.path.join(ROOT, "tests", "fixtures", "codex", "codex_items.tsv")

LAYERS = {"essential", "conditional", "style", "color", "never", "unassigned"}
ATTR_KINDS = {"", "all", "preferred", "specific", "weird", "random"}


def tsv_names(path):
    names = []
    with io.open(path, encoding="utf-8") as f:
        for line in f:
            parts = line.rstrip("\n").split("\t")
            if len(parts) == 4:
                names.append(parts[2])
    return names


class CodexCatalogGate(unittest.TestCase):

    @classmethod
    def setUpClass(cls):
        with io.open(CATALOG, encoding="utf-8") as f:
            cls.data = json.load(f)
        cls.by_name = {i["name"]: i for i in cls.data["items"]}

    def test_tsv_items_all_in_catalog(self):
        for name in tsv_names(GACHA_TSV) + tsv_names(SHOP_TSV):
            self.assertIn(name, self.by_name, f"TSV 新增条目未入 catalog：{name}")

    def test_inferred_items_not_yet_in_tsv(self):
        """推论条目一旦在 TSV 点亮，就必须升级成 observed 并核对。"""
        tsv = set(tsv_names(GACHA_TSV)) | set(tsv_names(SHOP_TSV))
        for item in self.data["items"]:
            if item.get("origin") == "inferred":
                self.assertNotIn(item["name"], tsv,
                                 f"推论已点亮，请核对并改为 observed：{item['name']}")

    def test_fields_valid(self):
        for item in self.data["items"]:
            self.assertIn(item.get("layer"), LAYERS, item["name"])
            self.assertIn(item.get("attr_kind", ""), ATTR_KINDS, item["name"])
            if item["layer"] == "style":
                self.assertTrue(item.get("styles"), item["name"])
            if item.get("exclusive"):
                self.assertTrue(item.get("styles"), item["name"])
            self.assertIsInstance(item.get("styles", []), list, item["name"])

    def test_gacha_policy_samples(self):
        # 2027-01-01 专属内部梯度：训练增强(4) > 升级包(3) >
        # 器材暴击(2) > 器材熟练度(1)
        for name, rank in (("器材暴击++", 2), ("器材熟练度+", 1), ("训练增强+", 4)):
            item = self.by_name[name]
            self.assertEqual(item["layer"], "style", name)
            self.assertEqual(item["styles"], ["训练流"], name)
            self.assertTrue(item["exclusive"], name)
            self.assertEqual(item["rank"], rank, name)
        # 升级包（6 科 × 3 档 = 18 张）：2027-01-01 用户口径 → 训练流专属，
        # rank=3（同梯度内再按品质排，品质优先于低梯度以外的普通卡）
        for a in ("投射", "弹跳", "防守", "体能", "运控", "意识"):
            for suffix, base in (("", 60), ("+", 80), ("++", 100)):
                name = f"{a}升级包{suffix}"
                item = self.by_name[name]
                self.assertEqual(item["layer"], "style", name)
                self.assertEqual(item["styles"], ["训练流"], name)
                self.assertTrue(item["exclusive"], name)
                self.assertEqual(item["rank"], 3, name)
                self.assertEqual(item["base_value"], base, name)
        for name in ("必定成功", "熟练度暴涨"):
            self.assertEqual(self.by_name[name]["layer"], "never", name)
        self.assertEqual(self.by_name["小游戏强化+"]["styles"], ["小游戏流"])
        self.assertTrue(self.by_name["小游戏强化+"]["exclusive"])
        self.assertEqual(self.by_name["笔记继承"]["target_rank"], 2)
        self.assertEqual(self.by_name["球员位置"]["target_rank"], 1)
        self.assertEqual(self.by_name["球员位置"]["config_gate"],
                         "扭蛋购买球员位置")
        self.assertTrue(self.by_name["额外零用钱"]["money"])
        self.assertTrue(self.by_name["超前消费"]["money"])
        self.assertEqual(self.by_name["超前消费"]["week_min"], 4)
        late = self.by_name["延迟满足"]
        self.assertEqual(late["layer"], "color")
        self.assertEqual(late["attr_kind"], "all")
        self.assertTrue(late["late"])
        self.assertEqual(late["attr_target"], "ALL")

    def test_shop_policy_samples(self):
        self.assertGreaterEqual(len([i for i in self.data["items"]
                                     if i["source"] == "shop"]), 85)
        self.assertTrue(self.by_name["神之庇佑"]["exclusive"])
        self.assertTrue(self.by_name["器材手册"]["exclusive"])
        self.assertEqual(self.by_name["器材手册"]["styles"], ["训练流"])
        self.assertEqual(self.by_name["特训牛奶"]["styles"], [])
        self.assertFalse(self.by_name["特训牛奶"]["exclusive"])
        self.assertEqual(self.by_name["特训牛奶"]["category"], "stamina_enhance")
        self.assertEqual(self.by_name["投射教科书"]["styles"], ["训练流"])
        self.assertEqual(self.by_name["神之庇佑"]["category"], "training")
        self.assertEqual(self.by_name["怪味饮料+"]["layer"], "conditional")
        self.assertEqual(self.by_name["怪味饮料+"]["category"], "stamina")

    def test_shop_runtime_reads_catalog(self):
        from src.tasks.training import attributes
        from src.tasks.training.constants import SHOP_ITEMS
        from src.tasks.training.places.shop import ShopPlace
        place = ShopPlace()
        self.assertEqual(place.shop_category("神之庇佑"), "training")
        self.assertEqual(place.shop_category("苦味饮料"), "stamina")
        self.assertEqual(place.shop_slot("投射教科书+", "textbook"), 2)
        self.assertTrue(place.shop_known("投射教科书+"))
        self.assertEqual(attributes.item_attr_target("全能饮料+"), "ALL")
        self.assertEqual(sorted(set(SHOP_ITEMS) - set(self.by_name)), [])

    def test_ocr_typo_chite_to_tetiao(self):
        """PP-OCRv6 把「特调」读成「持调」：查询入口纠正后三个变体都认得。"""
        from src.tasks.training import codex
        from src.tasks.training.places.shop import ShopPlace
        place = ShopPlace()
        for suffix in ("", "+", "++"):
            bad = "持调专属饮料" + suffix
            want = "特调专属饮料" + suffix
            self.assertTrue(codex.known(bad), bad)
            self.assertEqual(codex.lookup(bad)["name"], want)
            self.assertTrue(place.shop_known(bad), bad)
        self.assertIsNone(codex.lookup("持调不存在"))

    def test_sandwiches_are_two_distinct_items(self):
        """2026-12-25 核实：招牌三明治 / 自选三明治 是两个不同商品，不是 OCR 误读。"""
        from src.tasks.training import codex
        a, b = codex.lookup("招牌三明治"), codex.lookup("自选三明治")
        self.assertEqual((a or {}).get("name"), "招牌三明治")
        self.assertEqual((a or {}).get("attr_target"), "ALL")
        self.assertEqual((b or {}).get("name"), "自选三明治")
        self.assertEqual((b or {}).get("attr_target"), "PREFERRED")

    def test_generic_ocr_fallbacks_removed_for_detail_confirm(self):
        """2026-12-25 用户口径：通用兜底（音→+、长名窗口）不再分类，改由详情二次确认。"""
        from src.tasks.training import codex
        self.assertIsNone(codex.lookup("意识秘籍音"))
        self.assertIsNone(codex.lookup("导妙防守秘籍+"))
        self.assertIsNone(codex.lookup("单跳秘籍++"))
        # 精确名仍直接命中
        self.assertEqual(codex.lookup("意识秘籍+")["name"], "意识秘籍+")

    def test_ocr_typo_sidiao_to_tetiao(self):
        """2026-12-20 第7周实拍：长名两端截断成「寺调专属饮料+」，寺调也要纠正。"""
        from src.tasks.training import codex
        self.assertTrue(codex.known("寺调专属饮料+"))
        self.assertEqual(codex.lookup("寺调专属饮料+")["name"], "特调专属饮料+")
        self.assertIsNone(codex.lookup("寺调不存在"))

    def test_luxury_supply_box_registered_free(self):
        """2027-01-01 用户反馈 PDF：商店流 4 件未识别均为「豪华补给箱」。

        来源为「本期商店已补给」购买次数达标赠送，0 元免费、必须拿；
        同名不同品质（蓝+30 / 紫+45 / 金+60），图鉴只登记一条，取最低档 30。
        """
        from src.tasks.training import attributes, codex
        from src.tasks.training.places.shop import ShopPlace
        item = codex.lookup("豪华补给箱")
        self.assertIsNotNone(item)
        self.assertEqual(item.get("category"), "attribute")
        self.assertEqual(item.get("attr_kind"), "random")
        self.assertEqual(item.get("base_value"), 30)
        self.assertTrue(codex.is_free("豪华补给箱"))
        self.assertTrue(attributes.is_random_effect("豪华补给箱"))
        self.assertEqual(
            ShopPlace().item_category({"name": "豪华补给箱"}), "attribute")

    def test_lushen_hufu_registered_shop_style(self):
        """2027-01-01 用户截图+口径：鹿神护符 = 商店流专属，商店道具效果+10%。

        金卡 120；category=shop_effect（不是 training，避免被训练限时/第7周过滤）。
        """
        from src.tasks.training import codex
        from src.tasks.training.places.shop import ShopPlace
        item = codex.lookup("鹿神护符")
        self.assertIsNotNone(item)
        self.assertEqual(item.get("category"), "shop_effect")
        self.assertEqual(item.get("layer"), "style")
        self.assertEqual(item.get("styles"), ["商店流"])
        self.assertTrue(item.get("exclusive"))
        self.assertEqual(item.get("base_value"), 120)
        self.assertFalse(codex.is_free("鹿神护符"))
        place = ShopPlace()
        self.assertEqual(place.shop_category("鹿神护符"), "shop_effect")
        self.assertEqual(
            place.parse_shop_detail("1周内，商店道具效果+10%"), "shop_effect")

    def test_chao_baishi_note_registered(self):
        """2027-01-01 用户截图：超·白神的笔记（金 30，随机属性+55（+18））=
        白神天赋升级款。"""
        from src.tasks.training import codex
        item = codex.lookup("超·白神的笔记")
        self.assertIsNotNone(item)
        self.assertEqual(item.get("category"), "attribute")
        self.assertEqual(item.get("attr_kind"), "random")
        self.assertFalse(item.get("free"))
        self.assertEqual(item.get("base_value"), 55)
        # 原 0 元白神的笔记不受影响
        self.assertTrue(codex.is_free("白神的笔记"))

    def test_chao_baishi_training_manual_registered(self):
        """2027-01-01 用户截图：超·白神的训练手册（金 30，两个推荐属性+28（+7））=
        白神天赋升级款；卡面截断成「神的训练手册」。"""
        from src.tasks.training import codex
        item = codex.lookup("超·白神的训练手册")
        self.assertIsNotNone(item)
        self.assertEqual(item.get("category"), "attribute")
        self.assertEqual(item.get("attr_kind"), "preferred")
        self.assertEqual(item.get("attr_target"), "PREFERRED")
        self.assertFalse(item.get("free"))
        self.assertEqual(item.get("base_value"), 28)
        # 原 0 元白神的训练手册不受影响
        self.assertTrue(codex.is_free("白神的训练手册"))

    def test_chao_baishi_special_drink_registered(self):
        """2027-01-01 用户截图：超·白神特制饮料（金 30，精力+70）= 白神天赋升级款。

        卡面名字被截成「白神特制饮料」30 元（原 0 元白神特制饮料是 free）；
        详情标题才是全名。
        """
        from src.tasks.training import codex
        from src.tasks.training.constants import SHOP_STAMINA_ITEMS
        from src.tasks.training.places.shop import ShopPlace
        item = codex.lookup("超·白神特制饮料")
        self.assertIsNotNone(item)
        self.assertEqual(item.get("category"), "stamina")
        self.assertFalse(item.get("free"))
        self.assertEqual(item.get("base_value"), 70)
        self.assertEqual(SHOP_STAMINA_ITEMS["超·白神特制饮料"], ("immediate", 70))
        # 原 0 元白神特制饮料不受影响
        self.assertTrue(codex.is_free("白神特制饮料"))
        self.assertEqual(SHOP_STAMINA_ITEMS["白神特制饮料"], ("immediate", 65))
        place = ShopPlace()
        self.assertEqual(place.parse_shop_detail("精力+70"), "stamina")
        item_chao = {"name": "超·白神特制饮料"}
        # 60/130 缺口 70 > 60 且 60+70=130 ≤ 130 → 可买；61/130 → 溢出拒
        self.assertIsNone(place.shop_stamina_gate(item_chao, 60, 130))
        self.assertIn("溢出", place.shop_stamina_gate(item_chao, 61, 130))

    def test_winter_free_gift_catalog_flag(self):
        from src.tasks.training import codex
        self.assertTrue(codex.is_free("神秘补给箱"))
        self.assertFalse(codex.is_free("专属饮料+"))

    def test_winter_lasi_kunbu_ju_registered(self):
        """2026-12-27 图鉴「商品」页实拍：拉丝昆布汁 = 随机一个属性+30~80（基础价值 50）。"""
        from src.tasks.training import codex
        from src.tasks.training.places.shop import ShopPlace
        item = codex.lookup("拉丝昆布汁")
        self.assertIsNotNone(item)
        self.assertEqual(item.get("category"), "attribute")
        self.assertEqual(item.get("attr_kind"), "random")
        self.assertFalse(item.get("exclusive"))
        self.assertEqual(item.get("base_value"), 50)
        # 随机效果 → 属性类里排最后（attr_sub=5）
        place = ShopPlace()
        self.assertTrue(place.item_category({"name": "拉丝昆布汁"}) == "attribute")
        self.assertEqual(
            place.parse_shop_detail("随机一个属性+30~80"), "attribute")
        self.assertFalse(codex.is_free("拉丝昆布汁"))

    def test_chocolate_cracker_registered_for_detail_confirm(self):
        """2026-12-28 实拍：巧克力夹心薄饼没登记 → 残名「巧克力夹心薄」挂冬季等待。

        2026-12-29 用户口径：残名兜底走详情二次确认，不再加 OCR 纠错；
        所以只登记全名——详情标题读全后由 `_shop_canonical_name` 归一。
        """
        from src.tasks.training import codex
        from src.tasks.training.constants import SHOP_STAMINA_ITEMS
        item = codex.lookup("巧克力夹心薄饼")
        self.assertIsNotNone(item)
        self.assertEqual(item.get("category"), "stamina")
        self.assertEqual(item.get("base_value"), 120)
        self.assertEqual(SHOP_STAMINA_ITEMS["巧克力夹心薄饼"], ("immediate", 120))
        # 残名本身不直接 known（交给详情面板），6 字窗口候选能命中全名
        self.assertFalse(codex.known("巧克力夹心薄"))
        self.assertEqual(
            [c["name"] for c in codex.shop_candidates("巧克力夹心薄")],
            ["巧克力夹心薄饼"])

    def test_shop_stamina_items_all_have_recovery_amount(self):
        """门禁：catalog 的 stamina 商品都要在 SHOP_STAMINA_ITEMS 能查到恢复量。

        「精力料」曾把误读名登记成 stamina 新商品，表里查不到恢复量 →
        门槛和排序落到未知路径；漏登记（怪味/巧克力）也是同类事故。
        """
        from src.tasks.training import codex
        from src.tasks.training.constants import SHOP_STAMINA_ITEMS
        paths = (CATALOG,
                 os.path.join(ROOT, "src", "tasks", "training", "strategy",
                              "winter_shop_catalog.json"))
        checked = 0
        for path in paths:
            for item in codex.load_file(path):
                if (item.get("source") != "shop"
                        or item.get("category") != "stamina"):
                    continue
                checked += 1
                name = item.get("name") or ""
                self.assertTrue(
                    any(w in name for w in SHOP_STAMINA_ITEMS), name)
        self.assertGreater(checked, 0)

    def test_jingli_liao_is_jingli_drink_misread(self):
        """2027-01-01 存证（1224-122856）：卡名被常客气泡遮住读成「精力料」，
        右侧详情标题「精力饮料」（精力+20）；按误读纠正，不当新商品登记。"""
        from src.tasks.training import codex
        from src.tasks.training.places.shop import ShopPlace
        item = codex.lookup("精力料")
        self.assertIsNotNone(item)
        self.assertEqual(item.get("name"), "精力饮料")
        self.assertEqual(item.get("category"), "stamina")
        place = ShopPlace()
        self.assertEqual(place.shop_category("精力料"), "stamina")
        self.assertEqual(place.stamina_effect({"name": "精力料"}),
                         ("immediate", 20))

    def test_winter_gacha_new_cards_registered(self):
        """2026-12-29 实拍扭蛋三选一：苦寒训练 / 以寒淬骨+ 登记进 winter 扭蛋清单。

        同框的「弹跳升级包+」旧 catalog 早就有（2027-01-01 起为训练流专属），
        「体能增加」也有（layer=color），不重复登记。
        """
        from src.tasks.training import codex

        # 升级包：旧表已有，训练流专属（rank=3）
        pack = codex.lookup("弹跳升级包+")
        self.assertIsNotNone(pack)
        self.assertEqual(pack.get("layer"), "style")
        self.assertEqual(pack.get("rank"), 3)
        self.assertEqual(pack.get("attr_target"), "弹跳")

        # 体能增加：旧表已有
        self.assertEqual(codex.lookup("体能增加").get("layer"), "color")

        # 苦寒训练：2026-12-29 用户口径 → 训练流专属（同「训练增强」档）
        cold = codex.lookup("苦寒训练")
        self.assertIsNotNone(cold)
        self.assertEqual(cold.get("source"), "gacha")
        self.assertEqual(cold.get("layer"), "style")
        self.assertEqual(cold.get("styles"), ["训练流"])
        self.assertTrue(cold.get("exclusive"))
        self.assertEqual(cold.get("rank"), 4)
        self.assertEqual(cold.get("base_value"), 80)

        # 以寒淬骨+：金卡「增强 | 精力上限不降低」，主能力能、意识各 +105
        card = codex.lookup("以寒淬骨+")
        self.assertIsNotNone(card)
        self.assertEqual(card.get("source"), "gacha")
        self.assertEqual(card.get("layer"), "color")
        self.assertEqual(card.get("base_value"), 100)
        # 卡名认不出六维属性名 → 不猜具体属性（留空走效果兜底）
        self.assertEqual(card.get("attr_target", ""), "")

        # 普通款（紫卡）：2026-12-31 实跑 OCR 实证「体能、意识各+60(+28)，
        # 本局精力上限-15」—— **无增强** → 上限-15 是真负面。
        normal = codex.lookup("以寒淬骨")
        self.assertIsNotNone(normal)
        self.assertEqual(normal.get("layer"), "color")
        self.assertEqual(normal.get("base_value"), 60)
        self.assertEqual(normal.get("origin"), "observed")

        # 极寒苦行 / 极寒苦行+：机制型增强（抵消训练精力消耗负面），两项推荐属性
        for name, base in (("极寒苦行", 80), ("极寒苦行+", 100)):
            c2 = codex.lookup(name)
            self.assertIsNotNone(c2, name)
            self.assertEqual(c2.get("layer"), "color", name)
            self.assertEqual(c2.get("attr_target"), "PREFERRED", name)
            self.assertEqual(c2.get("base_value"), base, name)

        # 风雪强训：机制型增强（抵消训练失败率+15%），全属性
        snow = codex.lookup("风雪强训")
        self.assertIsNotNone(snow)
        self.assertEqual(snow.get("layer"), "color")
        self.assertEqual(snow.get("attr_target"), "ALL")
        self.assertEqual(snow.get("base_value"), 100)

        # 冰湖冬钓：数值型增强（抬下限），随机一个推荐属性
        lake = codex.lookup("冰湖冬钓")
        self.assertIsNotNone(lake)
        self.assertEqual(lake.get("layer"), "color")
        self.assertEqual(lake.get("attr_target"), "PREFERRED")
        self.assertEqual(lake.get("base_value"), 60)
        # 冰湖冬钓+：**无增强款**（「+」是卡面档位，跟增强款是两回事）
        lake_mid = codex.lookup("冰湖冬钓+")
        self.assertIsNotNone(lake_mid)
        self.assertEqual(lake_mid.get("layer"), "color")
        self.assertEqual(lake_mid.get("attr_target"), "PREFERRED")
        self.assertEqual(lake_mid.get("base_value"), 80)
        # 冰湖冬钓++：同族高档位（最低 82，+36~128）
        lake2 = codex.lookup("冰湖冬钓++")
        self.assertIsNotNone(lake2)
        self.assertEqual(lake2.get("layer"), "color")
        self.assertEqual(lake2.get("attr_target"), "PREFERRED")
        self.assertEqual(lake2.get("base_value"), 100)

        # 扭蛋折扣卡：2026-12-31 用户口径 → 扭蛋流专属（价格卡，不是属性卡）
        discount = codex.lookup("扭蛋折扣卡")
        self.assertIsNotNone(discount)
        self.assertEqual(discount.get("source"), "gacha")
        self.assertEqual(discount.get("layer"), "style")
        self.assertEqual(discount.get("styles"), ["扭蛋流"])
        self.assertTrue(discount.get("exclusive"))
        self.assertEqual(discount.get("rank"), 1)
        self.assertEqual(discount.get("base_value"), 120)
        # 不是属性卡 → 不给 attr_target（主力没有直接属性收益）
        self.assertEqual(discount.get("attr_target", ""), "")

        # 高端购物：不是属性卡（好卡概率+5% / 扭蛋价格+15），attr_target 留空
        luxury = codex.lookup("高端购物")
        self.assertIsNotNone(luxury)
        self.assertEqual(luxury.get("layer"), "color")
        self.assertEqual(luxury.get("attr_target", ""), "")
        self.assertEqual(luxury.get("base_value"), 80)

        # 登记后不再被「图鉴未收录」拦掉
        for name in ("苦寒训练", "以寒淬骨", "以寒淬骨+", "极寒苦行",
                     "极寒苦行+", "风雪强训", "冰湖冬钓", "冰湖冬钓+",
                     "冰湖冬钓++", "扭蛋折扣卡", "高端购物"):
            self.assertTrue(codex.known(name), name)

    def test_shop_long_name_windows_only_for_detail_title(self):
        """2026-12-25：7/8 字窗口容错只给详情标题校验（shop_select），不再 lookup 分类。"""
        from src.tasks.training import codex
        # 7 字头/尾 6 字；8 字头/中/尾 6 字（撞窗返回同族候选）
        self.assertEqual(
            [c["name"] for c in codex.shop_candidates("妙防守秘籍+")],
            ["奇妙防守秘籍+", "奇妙防守秘籍++"])
        # 残片不再直接 known：交给详情面板二次确认
        self.assertIsNone(codex.lookup("导妙防守秘籍+"))
        self.assertIsNone(codex.lookup("单跳秘籍++"))
        # 精确全名仍照常命中
        self.assertEqual(codex.lookup("奇妙防守秘籍")["name"], "奇妙防守秘籍")
        self.assertEqual(codex.lookup("器材指导教程")["name"], "器材指导教程")
        self.assertEqual(codex.lookup("专属饮料++")["name"], "专属饮料++")
        # 扭蛋长名不进商店窗口索引；过短片段不瞎匹配
        self.assertIsNone(codex.lookup("能升级包++"))
        self.assertIsNone(codex.lookup("必籍"))


if __name__ == "__main__":
    unittest.main()
