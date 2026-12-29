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
        for name in ("器材暴击++", "器材熟练度+", "训练增强+"):
            item = self.by_name[name]
            self.assertEqual(item["layer"], "style", name)
            self.assertEqual(item["styles"], ["训练流"], name)
            self.assertTrue(item["exclusive"], name)
            self.assertEqual(item["rank"], 1, name)
        for name in ("必定成功", "投射升级包++", "熟练度暴涨"):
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
        self.assertEqual(self.by_name["特训牛奶"]["styles"], ["训练流"])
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

    def test_winter_gacha_new_cards_registered(self):
        """2026-12-29 实拍扭蛋三选一：苦寒训练 / 以寒淬骨+ 登记进 winter 扭蛋清单。

        同框的「弹跳升级包+」旧 catalog 早就有（layer=never），
        「体能增加」也有（layer=color），不重复登记。
        """
        from src.tasks.training import codex

        # 升级包：旧表已有，仍是 never
        pack = codex.lookup("弹跳升级包+")
        self.assertIsNotNone(pack)
        self.assertEqual(pack.get("layer"), "never")
        self.assertEqual(pack.get("attr_target"), "弹跳")

        # 体能增加：旧表已有
        self.assertEqual(codex.lookup("体能增加").get("layer"), "color")

        # 苦寒训练：2026-12-29 用户口径 → 训练流专属（同「训练增强」rank 1）
        cold = codex.lookup("苦寒训练")
        self.assertIsNotNone(cold)
        self.assertEqual(cold.get("source"), "gacha")
        self.assertEqual(cold.get("layer"), "style")
        self.assertEqual(cold.get("styles"), ["训练流"])
        self.assertTrue(cold.get("exclusive"))
        self.assertEqual(cold.get("rank"), 1)
        self.assertEqual(cold.get("base_value"), 80)

        # 以寒淬骨+：金卡「增强 | 精力上限不降低」，主能力能、意识各 +105
        card = codex.lookup("以寒淬骨+")
        self.assertIsNotNone(card)
        self.assertEqual(card.get("source"), "gacha")
        self.assertEqual(card.get("layer"), "color")
        self.assertEqual(card.get("base_value"), 100)
        # 卡名认不出六维属性名 → 不猜具体属性（留空走效果兜底）
        self.assertEqual(card.get("attr_target", ""), "")

        # 普通款（推论档位）：有「本局精力上限-20」真负面
        normal = codex.lookup("以寒淬骨")
        self.assertIsNotNone(normal)
        self.assertEqual(normal.get("layer"), "color")

        # 登记后不再被「图鉴未收录」拦掉
        self.assertTrue(codex.known("苦寒训练"))
        self.assertTrue(codex.known("以寒淬骨+"))
        self.assertTrue(codex.known("以寒淬骨"))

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
