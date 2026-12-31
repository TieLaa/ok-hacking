"""扭蛋卡片字段规范（2026-12-31 用户口径）。

主人口令：**必须有字段和可选字段**——
- 缺**必须字段** → 影响训练效果（买错卡）→ **停下来等识别**；
- 缺**可选字段** → 不影响决策 → **不停**，但**存证**等补。
"""

import unittest


class GachaFieldsSpec(unittest.TestCase):

    def test_required_fields_are_the_decision_inputs(self):
        """必须字段 = 决策依赖（缺了会买错/买贵）。"""
        from src.tasks.training.strategy import gacha_fields as F
        self.assertEqual(set(F.REQUIRED_FIELDS),
                         {"name", "price", "quality", "effect"})

    def test_missing_required_detected(self):
        from src.tasks.training.strategy import gacha_fields as F
        base = {"name": "极寒苦行+", "price": 100, "quality": "金",
                "effect": "不受负面效果影响 主力两项推荐属性各+52"}
        for key in F.REQUIRED_FIELDS:
            card = dict(base)
            card[key] = None
            req, _opt = F.check_card(card)
            self.assertEqual(req, [key], key)
        # 全齐 → 不缺
        self.assertEqual(F.check_card(base)[0], [])

    def test_price_zero_is_legal(self):
        """0 元卡是合法的，不能当「price 缺失」。"""
        from src.tasks.training.strategy import gacha_fields as F
        card = {"name": "神秘补给箱", "price": 0, "quality": "蓝", "effect": "x"}
        self.assertEqual(F.check_card(card)[0], [])

    def test_absent_optional_is_not_missing(self):
        """「本来就没有」≠「该有却没读到」。

        普通卡没有增强、没有温度增益、没有档位 —— 都不算缺
        （否则每张卡都会误报一串缺失，存证事件刷屏）。
        """
        from src.tasks.training.strategy import gacha_fields as F
        card = {"name": "投射增加", "price": 60, "quality": "蓝",
                "effect": "主力投射+30", "enhance": F.ENHANCE_NONE,
                "enhance_note": "", "tier": "", "temp_bonus": None,
                "mate": False, "hue": 100, "sat": 200}
        self.assertEqual(F.check_card(card)[1], [])

    def test_enhance_without_note_is_missing(self):
        """有增强但说明没读到 → 算缺（要存证等补）。"""
        from src.tasks.training.strategy import gacha_fields as F
        card = {"name": "极寒苦行", "price": 80, "quality": "紫",
                "effect": "主力两项推荐属性各+36", "enhance": F.ENHANCE_NORMAL,
                "enhance_note": "", "tier": "", "temp_bonus": None,
                "mate": False, "hue": 130, "sat": 200}
        self.assertEqual(F.check_card(card)[1], ["enhance_note"])

    def test_enhance_level_three_tiers(self):
        """增强三档：none / normal / super（实跑日志有「超增强款」）。"""
        from src.tasks.training.strategy import gacha_fields as F
        self.assertEqual(F.enhance_level("增强款↑"), F.ENHANCE_NORMAL)
        self.assertEqual(F.enhance_level("增强"), F.ENHANCE_NORMAL)
        self.assertEqual(F.enhance_level("增强款个"), F.ENHANCE_NORMAL)
        self.assertEqual(F.enhance_level("超增强款"), F.ENHANCE_SUPER)
        self.assertEqual(F.enhance_level(""), F.ENHANCE_NONE)
        self.assertEqual(F.enhance_level("投射增加"), F.ENHANCE_NONE)

    def test_tier_from_card_name(self):
        """卡面档位（「+」/「++」）从卡名尾部取 —— 跟增强是两回事。"""
        from src.tasks.training.strategy import gacha_fields as F
        self.assertEqual(F.tier_of("冰湖冬钓"), "")
        self.assertEqual(F.tier_of("冰湖冬钓+"), "+")
        self.assertEqual(F.tier_of("冰湖冬钓++"), "++")
        self.assertEqual(F.tier_of("以寒淬骨+"), "+")

    def test_temp_bonus_only_interval_shape(self):
        """温度增益只认「区间 + 第二个 +N」。

        「主力两项推荐属性各+52」里的 +52 是**属性**，不是温度 ——
        正则放宽就会把它误当温度增益（不同量纲，不能混进属性收益）。
        """
        from src.tasks.training.strategy import gacha_fields as F
        self.assertEqual(F.temp_bonus_of("随机获得1项推荐属性+15~55+12"), 12)
        self.assertEqual(F.temp_bonus_of("随机获得1项推荐属性+36~128+59"), 59)
        self.assertEqual(F.temp_bonus_of("随机获得1项推荐属性+24~88+17"), 17)
        self.assertIsNone(F.temp_bonus_of("主力两项推荐属性各+52"))
        self.assertIsNone(F.temp_bonus_of("主力体能、意识各+105"))


if __name__ == "__main__":
    unittest.main()
