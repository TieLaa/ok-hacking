"""选项页卡片实例化（2026-12-29/30）：几何闸 + 分类 + 优先级 + 数学期望。

判据来源：主人在实跑几轮后拍板
  - 选项页 = 固定位置的两个黄色卡片（跨 1307~1920 五种分辨率一致）；
  - 优先级：技能 > 精力 > 属性（上限并入属性）；
  - 精力+10 只有缺口（上限−当前）> 门槛才选，否则顺延；
  - 两张都是属性时按数学期望选（「篮球周刊」事件：体能+10 vs 50%概率体能+40）。
"""

import unittest

from src.tasks.training import choices


def _rect(x, y, w, h):
    return {"rect": [x, y, w, h]}


def _text(text, x, y, w, h):
    return {"text": text, "x": x, "y": y, "w": w, "h": h,
            "cx": x + w / 2, "cy": y + h / 2}


# 主人的参照帧（1920x1080 的「篮球周刊」事件）：
# 左卡 (406,861,519,160)、右卡 (992,861,519,160)
W, H = 1920, 1080
LEFT = (406, 861, 519, 160)
RIGHT = (992, 861, 519, 160)


class GeometryGate(unittest.TestCase):
    """几何闸：只认固定位置的两个黄色卡片。"""

    def test_reference_pair_passes(self):
        passed, diag = choices.is_choice_page(
            [_rect(*LEFT), _rect(*RIGHT)], W, H)
        self.assertTrue(passed, diag.get("reason"))

    def test_same_pair_scales_with_resolution(self):
        """同比例放大到 1920x1080 仍应通过。"""
        scale = 1.2
        rects = [_rect(int(LEFT[0] * scale), int(LEFT[1] * scale),
                      int(LEFT[2] * scale), int(LEFT[3] * scale)),
                 _rect(int(RIGHT[0] * scale), int(RIGHT[1] * scale),
                       int(RIGHT[2] * scale), int(RIGHT[3] * scale))]
        passed, diag = choices.is_choice_page(rects, int(W * scale), int(H * scale))
        self.assertTrue(passed, diag.get("reason"))

    def test_vertical_state_panel_rejected(self):
        """状态播报页（获得状态｜扎实训练）：竖排两个黄框，尺寸也小 → 挡掉。"""
        passed, _ = choices.is_choice_page(
            [_rect(480, 540, 220, 80), _rect(490, 690, 220, 60)], W, H)
        self.assertFalse(passed)

    def test_subject_page_panel_rejected(self):
        """科目页属性面板（体能｜意识）：尺寸小 → 挡掉。"""
        passed, _ = choices.is_choice_page(
            [_rect(500, 620, 160, 50), _rect(500, 700, 160, 50)], W, H)
        self.assertFalse(passed)

    def test_swapped_positions_rejected(self):
        """左右颠倒（cx 0.674 / 0.130）→ 挡掉。"""
        passed, _ = choices.is_choice_page(
            [_rect(1000, 717, 220, 133), _rect(120, 717, 220, 133)], W, H)
        self.assertFalse(passed)

    def test_single_box_rejected(self):
        passed, _ = choices.is_choice_page([_rect(*LEFT)], W, H)
        self.assertFalse(passed)


class BuildCards(unittest.TestCase):
    """卡片实例：标题在上半部、效果在下半部（相对位置 0.29 / 0.71）。"""

    def _texts(self):
        return [
            _text("训练中途，《高校篮球周刊》的记者突然来袭，", 519, 444, 850, 48),
            _text("面对记者，要怎么回答呢？", 520, 573, 480, 45),
            _text("老实回答", 561, 876, 214, 60),
            _text("黑红也是红", 1124, 878, 261, 58),
            _text("体能+10", 624, 955, 134, 39),
            _text("50%概率体能+40", 1099, 955, 312, 38),
        ]

    def test_title_and_effect_split(self):
        cards = choices.build_cards(
            [_rect(*LEFT), _rect(*RIGHT)], self._texts(), W, H)
        self.assertEqual(len(cards), 2)
        self.assertEqual(cards[0]["name"], "老实回答")
        self.assertEqual(cards[0]["effect_texts"], ["体能+10"])
        self.assertEqual(cards[1]["name"], "黑红也是红")
        self.assertEqual(cards[1]["effect_texts"], ["50%概率体能+40"])

    def test_effect_without_digit_is_captured(self):
        """「获得防守」没有数字 —— 老判据（框内+含数字）会漏掉它。

        坐标取主人在 1600x900 那张实帧上的实测值。
        """
        texts = [
            _text("泡茶一起吃吧", 427, 732, 261, 46),
            _text("留着当奖励", 938, 731, 217, 49),
            _text("精力+10", 490, 796, 135, 31),
            _text("获得防守", 1001, 797, 116, 31),
        ]
        cards = choices.build_cards(
            [_rect(338, 717, 433, 133), _rect(827, 717, 433, 133)], texts, 1600, 900)
        self.assertEqual(cards[0]["effect_texts"], ["精力+10"])
        self.assertEqual(cards[1]["effect_texts"], ["获得防守"])


class EffectCategory(unittest.TestCase):
    """效果分类：技能 / 精力 / 属性（含上限）/ 状态 / 数值。"""

    def test_categories(self):
        cases = [
            ("精力+10", "精力"),
            ("精力+20", "精力"),
            ("恢复精力", "精力"),
            ("随机比赛技能", "技能"),
            ("获得剧本技能", "技能"),
            ("获得踏雪游龙Ⅱ", "技能"),
            ("获得体能", "属性"),
            ("获得零用钱", "其它"),
            ("获得意识", "属性"),
            ("体能+10", "属性"),
            ("50%概率体能+40", "属性"),
            ("获得体能上限", "属性"),      # 上限并入属性
            ("体能上限", "属性"),
            ("722", "数值"),
            ("1,131", "数值"),
            ("+36", "数值"),
            ("获得了扎实训练状态，训练推荐属性+15%", "状态"),
        ]
        for text, want in cases:
            self.assertEqual(choices.classify_effect(text), want, text)

    def test_stamina_gain(self):
        self.assertEqual(choices.stamina_gain_of(["精力+10"]), 10)
        self.assertEqual(choices.stamina_gain_of(["精力+20"]), 20)
        self.assertEqual(choices.stamina_gain_of(["获得体能上限"]), 0)


class RetryMechanism(unittest.TestCase):
    """未识别复检：内容不完整 → 这一拍不点、置复检标记，等下一拍再看。"""

    def test_incomplete_cards_set_retry_and_do_not_click(self):
        import numpy as np
        from ok.feature.Box import Box
        from tools.check_handlers import DryRunTask, _FakeMethod

        img = np.zeros((H, W, 3), dtype=np.uint8)
        import cv2
        cv2.rectangle(img, (406, 861), (925, 1021), (0, 200, 240), -1)
        cv2.rectangle(img, (992, 861), (1511, 1021), (0, 200, 240), -1)
        # 只有标题、没有效果条 → 内容不完整
        texts = [Box(x=561, y=876, width=214, height=60, name="老实回答"),
                 Box(x=1124, y=878, width=261, height=58, name="黑红也是红")]
        task = DryRunTask(img, texts)
        task._executor.frame = img
        task._executor.method = _FakeMethod(W, H)
        task.config = {"选项卡优先级": ["技能", "精力", "属性"], "选项卡精力门槛": 10}
        self.assertFalse(task.handle_event_choice(texts))
        self.assertTrue(getattr(task, "_choice_retry", False),
                        "内容不完整时应置复检标记")
        self.assertEqual(task.actions, [], "复检这一拍不能点任何东西")

    def test_yellow_cards_take_priority_rule_before_old_card_branch(self):
        """两张固定位置黄卡先走新优先级：缺口 18 > 门槛 10 → 选「精力+10」。

        2026-12-30 15:59 实跑：「姑且看一下(推荐属性+10) / 还是下次再说吧(精力+10)」
        被旧 `_card_choices` 横向大卡分支抢先认领，按「排除纯回精力」选了属性卡。
        """
        import numpy as np
        from ok.feature.Box import Box
        from tools.check_handlers import DryRunTask, _FakeMethod

        img = np.zeros((H, W, 3), dtype=np.uint8)
        texts = [
            Box(x=380, y=16, width=210, height=53, name="112/130"),
            Box(x=560, y=880, width=214, height=60, name="姑且看一下"),
            Box(x=1124, y=880, width=261, height=58, name="还是下次再说吧"),
            Box(x=624, y=955, width=134, height=39, name="推荐属性+10"),
            Box(x=1100, y=955, width=180, height=38, name="精力+10"),
        ]
        task = DryRunTask(img, texts)
        task._executor.frame = img
        task._executor.method = _FakeMethod(W, H)
        # 黄框由 _yellow_buttons 从 frame 颜色检出：参考帧同款位置尺寸
        import cv2
        cv2.rectangle(img, (406, 861), (925, 1021), (0, 180, 255), 5)
        cv2.rectangle(img, (992, 861), (1511, 1021), (0, 180, 255), 5)
        self.assertTrue(task.handle_event_choice(texts))
        self.assertEqual(task.actions[-1][1], "还是下次再说吧")

    def test_geometry_fail_does_not_set_retry(self):
        """几何不达标 = 不是选项页（状态播报页等），不复检等待。

        构造：两个黄框成行、位置对，但**尺寸小**（宽 0.14w）—— 会走到
        黄框分支，但几何闸挡下 → 不置复检标记。
        """
        import numpy as np
        from ok.feature.Box import Box
        from tools.check_handlers import DryRunTask, _FakeMethod

        img = np.zeros((H, W, 3), dtype=np.uint8)
        import cv2
        cv2.rectangle(img, (790, 610), (990, 690), (0, 200, 240), -1)
        cv2.rectangle(img, (1130, 610), (1330, 690), (0, 200, 240), -1)
        texts = [Box(x=800, y=620, width=120, height=40, name="获得状态"),
                 Box(x=1140, y=620, width=120, height=40, name="扎实训练")]
        task = DryRunTask(img, texts)
        task._executor.frame = img
        task._executor.method = _FakeMethod(W, H)
        self.assertFalse(task.handle_event_choice(texts))
        self.assertFalse(getattr(task, "_choice_retry", False),
                         "不是选项页时不该进复检等待")


class PickCard(unittest.TestCase):
    """优先级选卡：技能 > 精力 > 属性；同类按数学期望。"""

    def _card(self, name, effects):
        return {"name": name, "effect_texts": effects, "rect": [0, 0, 1, 1],
                "name_rect": None, "effect_rects": []}

    def test_skill_named_directly_beats_stamina_20(self):
        """2027-01-01 实拍 171823：右卡直写技能名「获得踏雪游龙Ⅱ」，不能被精力+20 压过。

        存证：logs/choice_samples/20270101/171823_3fd3c28d1af0_h.json
        """
        cards = [
            {"name": "休息恢复", "effect_texts": ["精力+20"], "rect": [338, 717, 433, 133],
             "name_rect": [469, 730, 177, 50], "effect_rects": [[490, 796, 136, 32]]},
            {"name": "获得历练", "effect_texts": ["获得踏雪游龙Ⅱ"], "rect": [827, 717, 433, 133],
             "name_rect": [957, 731, 177, 47], "effect_rects": [[951, 798, 182, 28]]},
        ]
        pick, why = choices.pick_card(cards, 78, ["技能", "精力", "属性"], 10)
        self.assertEqual(pick["name"], "获得历练")
        self.assertIn("技能", why)

    def test_skill_wins_over_stamina(self):
        cards = [self._card("婉拒邀请", ["精力+10"]),
                 self._card("热情答应", ["随机比赛技能"])]
        pick, why = choices.pick_card(cards, 60, ["技能", "精力", "属性"], 10)
        self.assertEqual(pick["name"], "热情答应")
        self.assertIn("技能", why)

    def test_stamina_wins_when_gap_large(self):
        """没有技能类时，缺口够大 → 选精力。"""
        cards = [self._card("休息恢复", ["精力+20"]),
                 self._card("把大爷扶起来", ["获得体能上限"])]
        pick, why = choices.pick_card(cards, 60, ["技能", "精力", "属性"], 10)
        self.assertEqual(pick["name"], "休息恢复")
        self.assertIn("精力", why)

    def test_skill_beats_stamina_even_with_big_gap(self):
        """技能优先级最高：缺口再大也不换（主人口径）。"""
        cards = [self._card("休息恢复", ["精力+20"]),
                 self._card("获得历练", ["获得剧本技能"])]
        pick, why = choices.pick_card(cards, 60, ["技能", "精力", "属性"], 10)
        self.assertEqual(pick["name"], "获得历练")
        self.assertIn("技能", why)

    def test_stamina_skipped_when_gap_small(self):
        """缺口不大 → 顺延到属性。"""
        cards = [self._card("和大爷道歉", ["精力+10"]),
                 self._card("把大爷扶起来", ["获得体能上限"])]
        pick, why = choices.pick_card(cards, 5, ["技能", "精力", "属性"], 10)
        self.assertEqual(pick["name"], "把大爷扶起来")
        self.assertIn("属性", why)

    def test_attribute_uses_expectation(self):
        """「篮球周刊」事件：两张都是属性 → 按数学期望选（10 vs 20）。"""
        cards = [self._card("老实回答", ["体能+10"]),
                 self._card("黑红也是红", ["50%概率体能+40"])]
        pick, why = choices.pick_card(cards, 57, ["技能", "精力", "属性"], 10)
        self.assertEqual(pick["name"], "黑红也是红")
        self.assertIn("期望", why)

    def test_order_is_configurable(self):
        """优先级顺序来自配置项，改了顺序结果跟着变。"""
        cards = [self._card("休息恢复", ["精力+20"]),
                 self._card("获得历练", ["获得剧本技能"])]
        pick, _ = choices.pick_card(cards, 60, ["精力", "技能", "属性"], 10)
        self.assertEqual(pick["name"], "休息恢复")
        pick, _ = choices.pick_card(cards, 60, ["技能", "精力", "属性"], 10)
        self.assertEqual(pick["name"], "获得历练")


if __name__ == "__main__":
    unittest.main()
