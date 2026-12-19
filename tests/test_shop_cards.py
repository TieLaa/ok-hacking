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


if __name__ == "__main__":
    unittest.main()
