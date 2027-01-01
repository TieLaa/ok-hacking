"""六科升级包（18 张）归训练流专属（2027-01-01 用户口径）。

- 图鉴详情实拍：运控升级包 60（蓝，属性+20/等级+1）/ + 80（紫，+30/+2）/
  ++ 100（金，+40/+3）；6 个科目同族 → 18 张。
- 归 **训练流专属**（`layer="style"`、`styles=["训练流"]`、`exclusive=True`）。
- **专属压普通（跨品质也是）**：紫专属 > 金普通（`style_rank` 在品质分前面）。
- **专属内部优先级**：训练增强（含苦寒训练）> 升级包 > 器材暴击 > 器材熟练度；
  品质购买优先级在**同一梯度内**生效（如金升级包++ > 紫升级包+）。
- 遵守 **120 储备**（目标卡未齐时买完要剩 ≥120）与品质白名单（蓝卡平时不买）；
  探卡池模式也买本流派专属卡（同样留 120）。
"""

import os
import sys
import unittest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)

from tests.test_training_rules import FakeTask  # noqa: E402
from src.tasks.training import codex  # noqa: E402

ATTRS = ("投射", "弹跳", "防守", "体能", "运控", "意识")


def _card(name, quality, price, effect=""):
    return {"name": name, "quality": quality, "price": price,
            "mate": False, "enhanced": False, "clear": False,
            "effect": effect, "recover": 0, "recover_immediate": 0,
            "full_recover": False, "x": 0, "y": 0}


class UpgradePacksCatalog(unittest.TestCase):

    def test_all_18_are_train_style_rank3(self):
        for a in ATTRS:
            for suffix, base in (("", 60), ("+", 80), ("++", 100)):
                name = f"{a}升级包{suffix}"
                item = codex.lookup(name)
                self.assertIsNotNone(item, name)
                self.assertEqual(item["layer"], "style", name)
                self.assertEqual(item["styles"], ["训练流"], name)
                self.assertTrue(item["exclusive"], name)
                self.assertEqual(item["rank"], 3, name)
                self.assertEqual(item["base_value"], base, name)
                self.assertEqual(item["attr_target"], a, name)


class UpgradePacksDecision(unittest.TestCase):

    def _best(self, cards, style="训练流", **kw):
        task = FakeTask([])
        task._style = style
        kw.setdefault("stamina", 100)
        kw.setdefault("stamina_max", 130)
        kw.setdefault("money", 1000)
        kw.setdefault("week", 3)
        kw.setdefault("day", "六")
        best, detail, _ = task.gacha_candidates(cards, **kw)
        return best, detail

    def test_exclusive_beats_normal_across_quality(self):
        """专属压普通（跨品质也是）：紫升级包 > 金普通卡；紫训练增强 > 金普通卡。"""
        best, _ = self._best([
            _card("投射升级包+", "紫", 80, "投射属性+30，投射训练的训练等级+2"),
            _card("运控增加++", "金", 100, "主力运控+72"),
        ])
        self.assertEqual(best["name"], "投射升级包+")

        best, _ = self._best([
            _card("训练增强+", "紫", 80, "训练可以额外获得2点主属性"),
            _card("运控增加+++", "彩", 120, "主力运控+100"),
        ])
        self.assertEqual(best["name"], "训练增强+")

    def test_quality_priority_within_same_tier(self):
        """同一梯度内部按品质购买优先级：金升级包++ > 紫升级包+；金器材暴击++ > 紫器材暴击+。"""
        best, _ = self._best([
            _card("投射升级包+", "紫", 80, "投射属性+30，投射训练的训练等级+2"),
            _card("意识升级包++", "金", 100, "意识属性+40，意识训练的训练等级+3"),
        ])
        self.assertEqual(best["name"], "意识升级包++")

        best, _ = self._best([
            _card("器材暴击+", "紫", 80, "器材暴击加成提高10%"),
            _card("器材暴击++", "金", 100, "器材暴击加成提高20%"),
        ])
        self.assertEqual(best["name"], "器材暴击++")

    def test_exclusive_internal_tier_beats_quality_of_lower_tier(self):
        """高梯度专属压过低梯度专属（跨品质）：紫训练增强 > 金升级包、金升级包 > 紫器材暴击。"""
        best, _ = self._best([
            _card("训练增强+", "紫", 80, "训练可以额外获得2点主属性"),
            _card("投射升级包++", "金", 100, "投射属性+40，投射训练的训练等级+3"),
        ])
        self.assertEqual(best["name"], "训练增强+")

        best, _ = self._best([
            _card("器材暴击++", "金", 100, "器材暴击加成提高20%"),
            _card("投射升级包+", "紫", 80, "投射属性+30，投射训练的训练等级+2"),
        ])
        self.assertEqual(best["name"], "投射升级包+")

    def test_exclusive_internal_order_same_quality(self):
        """同品质专属内部：训练增强 > 升级包 > 器材暴击 > 器材熟练度 > 普通卡。"""
        order = [
            ("训练增强+", "训练可以额外获得2点主属性"),
            ("运控升级包+", "运控属性+30，运控训练的训练等级+2"),
            ("器材暴击+", "接下来的训练中，器材的暴击加成提高10%"),
            ("器材熟练度+", "随机2个器材增加30熟练度"),
            ("运控增加++", "主力运控+72"),
        ]
        # 一次拿全部，逐个验证相邻两项谁赢（priority 故意给普通卡，专属仍压普通）
        for i in range(len(order) - 1):
            for j in range(i + 1, len(order)):
                a_name, a_eff = order[i]
                b_name, b_eff = order[j]
                best, _ = self._best([
                    _card(a_name, "金", 100, a_eff),
                    _card(b_name, "金", 100, b_eff),
                ], priority={"运控"})
                self.assertEqual(best["name"], a_name, (a_name, b_name))

    def test_exclusive_beats_non_exclusive_same_quality(self):
        """同品质：训练流专属（升级包）压过非专属普通卡（含属性档更高的推荐属性）。"""
        best, _ = self._best([
            _card("投射升级包++", "金", 100, "投射属性+40，投射训练的训练等级+3"),
            _card("推荐属性++", "金", 100, "主力两项推荐属性+36"),
        ], priority={"投射"})
        self.assertEqual(best["name"], "投射升级包++")

    def test_cold_training_same_tier_as_train_enhance(self):
        """苦寒训练归「训练增强」档（高于升级包）。"""
        best, _ = self._best([
            _card("苦寒训练", "紫", 80,
                  "本局训练主属性+3、副属性+3，训练精力消耗+10%"),
            _card("投射升级包+", "紫", 80, "投射属性+30，投射训练的训练等级+2"),
        ])
        self.assertEqual(best["name"], "苦寒训练")

    def test_other_styles_never_buy_packs(self):
        for style in ("商店流", "扭蛋流", "小游戏流"):
            best, detail = self._best(
                [_card("运控升级包++", "金", 100,
                       "运控属性+40，运控训练的训练等级+3")],
                style=style)
            self.assertIsNone(best, style)
            self.assertIn("训练流专属", detail)

    def test_blue_pack_filtered_by_quality_whitelist(self):
        """蓝卡平时不买（品质白名单优先于专属）。"""
        best, detail = self._best([
            _card("运控升级包", "蓝", 60, "运控属性+20，运控训练的训练等级+1")])
        self.assertIsNone(best)
        self.assertIn("蓝卡不买", detail)

    def test_probe_mode_buys_pack_keeping_120(self):
        """探卡池模式：训练流专属照买，但要留够 120 给目标卡。"""
        pack = _card("运控升级包+", "紫", 80,
                     "运控属性+30，运控训练的训练等级+2")
        best, _ = self._best([pack], allow_others=False, money=200)
        self.assertIsNotNone(best)
        self.assertEqual(best["name"], "运控升级包+")

        best, detail = self._best([pack], allow_others=False, money=199)
        self.assertIsNone(best)
        self.assertIn("120", detail)

    def test_normal_mode_keeps_120_until_target_got(self):
        pack = _card("运控升级包+", "紫", 80,
                     "运控属性+30，运控训练的训练等级+2")
        best, detail = self._best([pack], allow_others=True, money=199)
        self.assertIsNone(best)
        self.assertIn("要留 120", detail)

        task = FakeTask([])
        task._style = "训练流"
        task._top_gacha_got = {"笔记继承", "球员位置"}
        best, _detail, _ = task.gacha_candidates(
            [pack], stamina=100, stamina_max=130,
            money=100, week=3, allow_others=True)
        self.assertIsNotNone(best)


if __name__ == "__main__":
    unittest.main()
