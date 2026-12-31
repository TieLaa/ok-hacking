"""扭蛋卡片**负面接受条件**（2026-12-31 用户口径）。

负面不是「能买 / 不能买」两分：每类负面挂一组接受条件 ——
**增强 / 周数 / 星期 / 精力门槛** —— 满足其中之一就能买；一个都不满足才不买。
"""

import os
import sys
import unittest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)

from tests.test_training_rules import FakeTask  # noqa: E402
from src.tasks.training.strategy import gacha_negatives as GN  # noqa: E402


def _card(name, quality="彩", price=120, effect=""):
    return {"name": name, "quality": quality, "price": price,
            "mate": False, "enhanced": False, "clear": False,
            "effect": effect, "recover": 0, "recover_immediate": 0,
            "full_recover": False, "x": 0, "y": 0}


class NegativeAcceptConditions(unittest.TestCase):
    """四类接受条件名（2026-12-31 用户口径）。"""

    def test_condition_names(self):
        self.assertEqual(
            (GN.COND_ENHANCE, GN.COND_WEEK, GN.COND_DAY, GN.COND_STAMINA),
            ("增强", "周数", "星期", "精力门槛"))


class AuroraSacrificeAnyAccept(unittest.TestCase):
    """2026-12-31 用户口径：极光献祭的「立刻扣除40精力」归**任意接受**（不过闸）。"""

    # 2026-12-31 实跑 OCR 原文（logs/1231-133052_洺瑶/events/1231-134716_handle_street.json）
    EFF = ("主力两项推荐属性各+78 +36，立刻扣除40精力且4回合训练"
           "精力消耗+10%。队友属性巨幅提升")

    def test_any_acceptance_no_stamina_gate(self):
        """精力多少都照常参与排序（不按「扣完剩余」拦）。"""
        for stamina in (130, 50, 10, None):
            task = FakeTask([])
            best, _detail, _ = task.gacha_candidates(
                [_card("极光献祭", effect=self.EFF)],
                stamina=stamina, stamina_max=130, money=500, week=5, day="日")
            self.assertEqual(best["name"], "极光献祭", stamina)

    def test_enhanced_cancels_negative(self):
        task = FakeTask([])
        best, _detail, _ = task.gacha_candidates(
            [_card("极光献祭", effect="不受负面效果影响 " + self.EFF)],
            stamina=50, stamina_max=130, money=500, week=5, day="日")
        self.assertEqual(best["name"], "极光献祭")


class ConditionBoundaries(unittest.TestCase):
    """精力门槛 40 与 精力上限 第 7 周起（2026-12-31 用户口径）。"""

    @staticmethod
    def _reason(card, **kw):
        args = dict(week=5, day="六", stamina=100, clear_limit=40,
                    cancelled=False)
        args.update(kw)
        return GN.reject_reason(card, **args)

    def test_clear_threshold_is_40(self):
        """清空卡：增强 或 精力 < 40（严格小于）。"""
        card = _card("投射专注", quality="紫", price=60,
                     effect="消耗所有精力，训练主力 获得投射+48 队友属性中幅提升")
        card["clear"] = True
        self.assertIsNone(self._reason(card, stamina=39))       # 39 < 40 → 买
        self.assertIn("清空卡（精力 40 ≥ 40）",
                      self._reason(card, stamina=40))           # 40 → 不买
        self.assertIsNone(self._reason(card, stamina=130,
                                       cancelled=True))         # 增强 → 免闸

    def test_cap_drop_needs_week7(self):
        """精力上限-N：增强 或 周数（第 7 周起）—— 第 6 周仍不买。"""
        eff = "主力体能、意识各+60 +28，本局精力上限-15。队友属性中幅提升"
        card = _card("以寒淬骨", quality="紫", price=80, effect=eff)
        self.assertIn("降精力上限", self._reason(card, week=6))
        self.assertIsNone(self._reason(card, week=7))
        self.assertIsNone(self._reason(card, week=1, cancelled=True))


class NegativeByTypeNotName(unittest.TestCase):
    """按负面类型判（2026-12-31 用户口径：负面应该归类）—— 换张卡名同样过闸。"""

    @staticmethod
    def _reject(name, effect, **kw):
        args = dict(week=5, day="六", stamina=100, clear_limit=40,
                    cancelled=False)
        args.update(kw)
        return GN.reject_reason(_card(name, effect=effect), **args)

    def test_unknown_name_with_fail_rate_still_gated(self):
        why = self._reject(
            "新测试卡",
            "主力全属性+28+4，接下来6回合训练失败率+15%。队友属性大幅提升")
        self.assertIn("负面没被增强抵消", why)

    def test_unknown_name_with_cap_drop_still_gated(self):
        why = self._reject(
            "新测试卡",
            "主力体能、意识各+60 +28，本局精力上限-15。队友属性中幅提升",
            week=2, day="六")
        self.assertIn("降精力上限", why)

    def test_any_acceptance_negative_ungated(self):
        """训练精力消耗+10% 属「任意接受」：没有接受条件闸，照常买。"""
        task = FakeTask([])
        task._style = "训练流"
        best, _detail, _ = task.gacha_candidates(
            [_card("苦寒训练", quality="紫", price=80,
                   effect="本局训练主属性+3、副属性+3，训练精力消耗+10%。"
                          "队友属性中幅提升")],
            stamina=100, stamina_max=130, money=500, week=2, day="六")
        self.assertEqual(best["name"], "苦寒训练")


if __name__ == "__main__":
    unittest.main()
