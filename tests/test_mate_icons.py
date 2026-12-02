"""队友小人判据的回归基线（2026-12-02 用户人工标注）。

为什么存在：金框和队友小人粘连、"防守"被 OCR 读成单字、选中行的小人下移，
这些都靠人工标注帧兜底。`fixtures/mate_icons/labels.json` 存了每帧的科目行框
和人工确认的「有小人」行；图来自实跑存证，直接放进仓库，不依赖 logs/。

跑法：
    .venv\\Scripts\\python.exe -m unittest tests.test_mate_icons
"""

import json
import os
import unittest

import cv2
import numpy as np

from src.tasks.training.parsers import TrainingParsersMixin

FIXTURES = os.path.join(os.path.dirname(os.path.abspath(__file__)),
                        "fixtures", "mate_icons")
ROWS = ("投射", "弹跳", "防守", "体能", "运控", "意识")


class _Task(TrainingParsersMixin):
    """只要 frame / height / width 的最小宿主。"""

    def __init__(self, frame):
        self.frame = frame
        self.height, self.width = frame.shape[:2]


def _load(name):
    path = os.path.join(FIXTURES, name)
    with open(path, "rb") as f:
        buf = np.frombuffer(f.read(), dtype=np.uint8)
    return cv2.imdecode(buf, cv2.IMREAD_COLOR)


class MateIconLabels(unittest.TestCase):
    def test_labels(self):
        with open(os.path.join(FIXTURES, "labels.json"), encoding="utf-8") as f:
            cases = json.load(f)
        tp = fn = fp = 0
        misses, extras = [], []
        for case in cases:
            frame = _load(case["img"])
            self.assertIsNotNone(frame, case["img"])
            task = _Task(frame)
            icons = task.find_teammate_icons()
            rows = {n: type("B", (), {"name": n, "x": x, "y": y,
                                      "width": w, "height": h})()
                    for n, (x, y, w, h) in case["rows"].items()}
            detected = {n for n in rows if task.has_teammate_icon(rows[n], icons)}
            truth = set(case["truth"])
            for name in ROWS:
                if name in truth and name in detected:
                    tp += 1
                elif name in truth:
                    fn += 1
                    misses.append((case["img"], name))
                elif name in detected:
                    fp += 1
                    extras.append((case["img"], name))
        recall = tp / max(1, tp + fn)
        precision = tp / max(1, tp + fp)
        self.assertGreaterEqual(
            recall, 0.95, "小人召回 %.1f%% < 95%%：漏 %s" % (recall * 100, misses))
        self.assertGreaterEqual(
            precision, 0.95, "小人精确 %.1f%% < 95%%：多 %s" % (precision * 100, extras))


if __name__ == "__main__":
    unittest.main()
