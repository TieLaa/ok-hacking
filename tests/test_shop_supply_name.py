# -*- coding: utf-8 -*-
"""商店商品名「补给」字样清洗回归（2027-01-02 用户日志「给箱」误报未识别暂停）。"""

import unittest

from src.tasks.training import codex
from src.tasks.training.handlers.weekend import _clean_shop_supply_label
from tests.test_training_rules import FakeTask, box


class ShopSupplyLabelCleanTest(unittest.TestCase):

    def setUp(self):
        self._prev_season = codex.active_season()
        codex.set_season("雪原越冬")

    def tearDown(self):
        codex.set_season(self._prev_season)

    def test_supply_in_catalog_name_is_kept(self):
        """商品真名自带「补给」（豪华补给箱 / 神秘补给箱）→ 原样保留，绝不删成「豪华箱」。"""
        self.assertEqual(_clean_shop_supply_label("豪华补给箱"), "豪华补给箱")
        self.assertEqual(_clean_shop_supply_label("神秘补给箱"), "神秘补给箱")

    def test_only_trailing_buxu_suffix_is_stripped(self):
        """末尾粘连的独立「补给」角标后缀仍去掉；内部字样不动。"""
        self.assertEqual(_clean_shop_supply_label("神秘补给箱补给"), "神秘补给箱")
        self.assertEqual(_clean_shop_supply_label(" 豪华补给箱 "), "豪华补给箱")

    def test_fragment_geixiang_resolves_via_detail_title(self):
        """实拍「给箱」（被横幅/气泡遮住前半截的补给箱残名）→ 点详情红框读全名后正常归一：
        - 标题「豪华补给箱」（效果 随机一个属性+30+4）→ 归一为豪华补给箱，0 元免费；
        - 标题「神秘补给箱」（效果 随机一个属性+20）→ 归一为神秘补给箱，0 元免费。"""
        for title_text, eff_text, expect_name in (
                ("豪华补给箱", "随机一个属性+30+4", "豪华补给箱"),
                ("神秘补给箱", "随机一个属性+20", "神秘补给箱")):
            with self.subTest(title=title_text):
                t_box = box(1270, 270, title_text, 180, 40)     # 红框标题行 cy≈0.27
                e_box = box(1290, 605, eff_text, 260, 40)        # 蓝框属性行 cy≈0.58
                task = FakeTask([])

                def ocr_region(region_name=None, box=None):
                    if box is None:
                        return [t_box, e_box]
                    cy = (box.y + box.height / 2) / 1080
                    if abs(cy - 0.275) < 0.05:
                        return [t_box]
                    if abs(cy - 0.59) < 0.08:
                        return [e_box]
                    return []

                task._ocr_region = ocr_region
                item = {"name": "给箱", "price": 0, "quality": "蓝",
                        "x": 350, "y": 300}
                detail = task.probe_shop_detail(item)
                self.assertIsNotNone(detail)
                self.assertEqual(item["name"], expect_name)
                self.assertTrue(codex.known(item["name"]))
                self.assertTrue(codex.is_free(item["name"]))
                self.assertNotIn("_title_miss", item)

    def test_mismatched_detail_title_not_accepted(self):
        """卡面残名「给箱」但详情标题完全不相关（如「防守秘籍」）→ 不采信，留给下一拍重读详情，
        绝不能把别人的详情套到它头上后判真未知。"""
        t_box = box(1270, 270, "防守秘籍", 160, 40)
        e_box = box(1290, 605, "防守+20", 200, 40)
        task = FakeTask([])

        def ocr_region(region_name=None, box=None):
            if box is None:
                return [t_box, e_box]
            cy = (box.y + box.height / 2) / 1080
            if abs(cy - 0.275) < 0.05:
                return [t_box]
            if abs(cy - 0.59) < 0.08:
                return [e_box]
            return []

        task._ocr_region = ocr_region
        item = {"name": "给箱", "price": 0, "quality": "蓝",
                "x": 350, "y": 300}
        detail = task.probe_shop_detail(item)
        self.assertIsNone(detail)
        self.assertTrue(item.get("_title_miss"))
        self.assertEqual(item["name"], "给箱")


if __name__ == "__main__":
    unittest.main()
