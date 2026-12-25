"""商店卡片矩形归属的离线回归（2026-12-20 实装）。

fixture 来自第 4 周新品上市稳定帧（tests/fixtures/shop/round4.jpg + .txt），
覆盖 6 卡完整解析、底部第 7 件裁切排除、以及缺名称时不完整。
"""
import os
import sys
import unittest

import cv2

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if ROOT not in sys.path:
    sys.path.insert(0, ROOT)

from ok.feature.Box import Box  # noqa: E402
from src.tasks.training.parsers import TrainingParsersMixin  # noqa: E402

FIXTURE = os.path.join(ROOT, "tests", "fixtures", "shop", "round4")


class ShopCardTask(TrainingParsersMixin):
    def __init__(self, frame):
        self.frame = frame
        self.width = frame.shape[1]
        self.height = frame.shape[0]

    def log_warning(self, msg, **kwargs):
        pass

    def log_debug(self, msg, **kwargs):
        pass


def load_fixture():
    frame = cv2.imread(FIXTURE + ".jpg")
    texts = []
    with open(FIXTURE + ".txt", encoding="utf-8") as f:
        for line in f:
            line = line.rstrip("\n")
            if not line:
                continue
            name, coord, conf = line.split("\t")
            x, y, w, h = [int(float(v)) for v in coord.strip("()").split(",")]
            texts.append(Box(x=x, y=y, width=w, height=h, name=name,
                             confidence=float(conf)))
    return ShopCardTask(frame), texts


class ShopCardsTest(unittest.TestCase):
    def test_full_shelf_round4(self):
        task, texts = load_fixture()
        items = task.read_shop_items(texts)
        self.assertTrue(task._shop_parse["complete"])
        self.assertEqual(len(task._shop_parse["cards"]), 6)
        self.assertEqual(
            [(i["name"], i["price"], i["quality"], i["stock"]) for i in items],
            [("特训牛奶+", 60, "金", 1),
             ("投射秘籍+", 100, "紫", 2),
             ("运控教科书", 100, "紫", 1),
             ("全能饮料", 70, "蓝", 2),
             ("偶然饮料", 30, "蓝", 2),
             ("摇摆专属饮料", 60, "蓝", 2)])
        clipped = task._shop_parse["clipped"]
        self.assertEqual(len(clipped), 1)
        self.assertIn("秘筑", clipped[0]["text"])

    def test_missing_name_marks_incomplete(self):
        task, texts = load_fixture()
        texts = [t for t in texts if t.name.strip() != "特训牛奶+"]
        items = task.read_shop_items(texts)
        self.assertFalse(task._shop_parse["complete"])
        self.assertEqual(len(items), 5)
        self.assertEqual([c["complete"] for c in task._shop_parse["cards"]],
                         [False, True, True, True, True, True])

    def test_no_frame_falls_back_to_text(self):
        task = ShopCardTask.__new__(ShopCardTask)
        task.frame = None
        task.width = 1920
        task.height = 1080
        # 旧文本兜底路径仍可用（无帧/黑帧夹具）
        texts = [
            Box(x=310, y=220, width=130, height=35, name="投射教科书"),
            Box(x=305, y=600, width=70, height=40, name="100"),
        ]
        items = task.read_shop_items(texts)
        self.assertTrue(task._shop_parse["legacy"])
        self.assertEqual([(i["name"], i["price"]) for i in items],
                         [("投射教科书", 100)])

    def test_free_gift_card_not_filtered_as_badge(self):
        """常客福利「神秘补给箱」（名字含补给、0 元、卡面缺价格）要能补格并解析。"""
        class Task(ShopCardTask):
            def card_quality(self, name_box, price_box):
                return ("紫", 30, 150)

        task = Task.__new__(Task)
        task.width, task.height = 1600, 900
        rects = [(470, 236, 206, 243), (684, 236, 202, 243),
                 (256, 487, 202, 243), (470, 487, 202, 243),
                 (684, 487, 206, 243)]
        texts = [
            Box(x=288, y=244, width=136, height=31, name="神秘补给箱"),
            Box(x=311, y=397, width=89, height=33, name="剩余：1"),
            Box(x=608, y=363, width=61, height=35, name="补给"),
        ]
        filled = task._shop_fill_grid_rects(rects, texts)
        self.assertEqual(len(filled), 6)
        self.assertTrue(any(r[0] == 256 and r[1] == 236 for r in filled))
        card = task._shop_assign_card(
            (256, 236, 202, 243), texts, 900)
        self.assertEqual(card["name"], "神秘补给箱")
        self.assertFalse(card["restocked"])
        self.assertEqual(card["price"], 0)
        self.assertTrue(card["price_backfilled"])
        self.assertTrue(card["complete"])

    def test_top_scroll_price_remnant_not_incomplete(self):
        """下拉后残留在卡片上方的上一排价格不计入 suspicious，整帧应立刻完整。"""
        import numpy as np

        class Task(ShopCardTask):
            def shop_card_rects(self):
                return [(256, 256, 202, 243), (470, 256, 202, 243),
                        (684, 256, 202, 243), (256, 501, 202, 243)]

            def _shop_fill_grid_rects(self, rects, texts):
                return rects

            def card_quality(self, name_box, price_box):
                return ("紫", 30, 150)

        task = Task.__new__(Task)
        task.width, task.height = 1600, 900
        task.frame = np.zeros((900, 1600, 3), dtype=np.uint8)
        task.frame[0, 0] = 1
        texts = [Box(x=324, y=211, width=102, height=25, name="150140")]
        for i, name in enumerate(("奇妙投射秘籍", "奇妙体能秘籍",
                                  "特调专属饮料", "摇摆专属饮料")):
            x = 276 + (i % 3) * 212
            y = 264 + (i // 3) * 245
            texts.append(Box(x=x, y=y, width=160, height=32, name=name))
            texts.append(Box(x=x + 34, y=y + 150, width=80, height=32,
                             name="6050"))
        info = task.shop_cards_parse(texts)
        self.assertTrue(info["complete"])
        self.assertEqual(info["suspicious"], [])
        self.assertIn("150140", [c["text"] for c in info["clipped"]])

    def test_card_decoration_not_banner(self):
        """2026-12-25：卡面「效果提升」装饰字不是货架横幅，不能触发横幅等待。"""
        import numpy as np
        task = ShopCardTask(np.full((900, 1600, 3), 40, dtype=np.uint8))
        self.assertEqual(task._shop_banners(
            [Box(x=185, y=323, width=212, height=61, name="效果提升")]), ())
        self.assertEqual(task._shop_banners(
            [Box(x=186, y=215, width=209, height=64, name="丰收盛典")]),
            ("丰收盛典",))

    def test_banner_over_shelf_flagged(self):
        """丰收盛典横幅盖住货架区（左上卡片）时标记 banner_over。"""
        task = ShopCardTask.__new__(ShopCardTask)
        task.frame = None
        task.width, task.height = 1600, 900
        texts = [Box(x=186, y=215, width=209, height=64, name="丰收盛典"),
                 Box(x=310, y=220, width=130, height=35, name="投射教科书"),
                 Box(x=305, y=600, width=70, height=40, name="100")]
        task.read_shop_items(texts)
        self.assertTrue(task._shop_parse["banner_over"])
        right = task.shop_cards_parse([
            Box(x=1200, y=300, width=100, height=30, name="丰收盛典")])
        self.assertFalse(right["banner_over"])

    def test_decoration_text_is_not_card_name(self):
        """被立绘/「效果激增」大字盖住的卡，装饰词+角标不能拼成幽灵商品。"""
        import numpy as np
        frame = np.full((900, 1600, 3), 40, dtype=np.uint8)
        task = ShopCardTask(frame)
        card = task._shop_assign_card(
            (256, 236, 202, 243),
            [Box(x=184, y=218, width=213, height=60, name="效果激增"),
             Box(x=396, y=250, width=29, height=21, name="++"),
             Box(x=371, y=429, width=62, height=43, name="100")],
            900)
        self.assertIsNone(card["name"])
        self.assertFalse(card["complete"])
        self.assertEqual(card["price"], 100)

    def test_duplicate_names_mark_incomplete_and_dedupe(self):
        """同帧同名卡=错位矩形/补货动画：判不完整并去重，不产生重复商品。"""
        import numpy as np

        class Task(ShopCardTask):
            def shop_card_rects(self):
                return [(256, 256, 202, 243), (470, 256, 202, 243),
                        (684, 256, 202, 243), (256, 501, 202, 243),
                        (470, 501, 202, 243), (684, 501, 202, 243)]

            def _shop_fill_grid_rects(self, rects, texts):
                return rects

            def card_quality(self, name_box, price_box):
                return "紫", 30, 150

        task = Task(np.full((900, 1600, 3), 40, dtype=np.uint8))
        names = ("奇妙体能秘籍", "奇妙体能秘籍", "特调专属饮料",
                 "防守秘籍", "投射秘籍", "偶然饮料")
        texts = []
        for i, name in enumerate(names):
            x = 276 + (i % 3) * 212
            y = 264 + (i // 3) * 245
            texts.append(Box(x=x, y=y, width=160, height=32, name=name))
            texts.append(Box(x=x + 34, y=y + 150, width=80, height=32,
                             name="50"))
        info = task.shop_cards_parse(texts)
        self.assertFalse(info["complete"])
        self.assertEqual(len(info["cards"]), 5)
        self.assertEqual(len(info["items"]), 5)
        self.assertEqual(len({i["name"] for i in info["items"]}), 5)

    def test_card_quality_frozen_thresholds(self):
        """2026-12-25 雪原冰冻：H≈110/V≈230 是冰冻紫、H≈89/V≈202 是冻金。"""
        import cv2
        import numpy as np

        def bgr(hsv):
            return cv2.cvtColor(np.uint8([[[hsv[0], hsv[1], hsv[2]]]]),
                                cv2.COLOR_HSV2BGR)[0][0]

        cases = [
            ((110, 83, 230), "紫"),    # 冰冻紫（防守秘籍+/弹跳秘籍+/精力饮料+）
            ((104, 93, 230), "蓝"),    # 正常蓝卡低 V 不误判紫
            ((89, 41, 202), "金"),     # 冰冻金（意识秘籍++）
            ((94, 26, 255), "其他"),   # 极淡冰冻卡不判蓝（照买、排序靠后）
            ((135, 69, 245), "紫"),
            ((24, 150, 252), "金"),
        ]
        for i, (hsv, want) in enumerate(cases):
            task = ShopCardTask(np.full((900, 1600, 3), bgr(hsv),
                                        dtype=np.uint8))
            got, _, _ = task.card_quality(
                Box(x=400, y=200, width=150, height=32, name="测试%d" % i),
                Box(x=430, y=420, width=60, height=36, name="60"))
            self.assertEqual(got, want, hsv)

    def test_card_quality_memo_keeps_higher_grade(self):
        """同名同价品质只往高档存：冰冻帧读成蓝不再覆盖已见紫；0 元不缓存。"""
        import cv2
        import numpy as np

        def bgr(hsv):
            return cv2.cvtColor(np.uint8([[[hsv[0], hsv[1], hsv[2]]]]),
                                cv2.COLOR_HSV2BGR)[0][0]

        task = ShopCardTask(np.full((900, 1600, 3), bgr((135, 69, 245)),
                                    dtype=np.uint8))
        nb = Box(x=400, y=200, width=150, height=32, name="奇妙体能秘籍")
        pb = Box(x=430, y=420, width=60, height=36, name="50")
        self.assertEqual(task.card_quality(nb, pb)[0], "紫")
        task.frame[:] = bgr((104, 93, 230))        # 冰冻帧读成蓝
        self.assertEqual(task.card_quality(nb, pb)[0], "紫")
        pb0 = Box(x=430, y=420, width=60, height=36, name="0")
        task.frame[:] = bgr((24, 150, 252))        # 0 元商品随机金
        self.assertEqual(task.card_quality(nb, pb0)[0], "金")
        task.frame[:] = bgr((104, 93, 230))        # 下一帧随机蓝
        self.assertEqual(task.card_quality(nb, pb0)[0], "蓝")


if __name__ == "__main__":
    unittest.main()
