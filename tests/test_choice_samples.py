"""黄框选项页采集器（2026-12-29）：开发版把这类页面的素材抓全，供重写实例化方案。

只测采集器本身：落盘内容、去重、安装版不写、效果文本能抓到「无数字」的那种。
"""

import json
import os
import shutil
import tempfile
import unittest
from unittest import mock

import numpy as np

from ok.feature.Box import Box

from src.tasks import retention
from src.tasks.training import choice_samples


def _box(x, y, name, w=200, h=45):
    return Box(x=x, y=y, width=w, height=h, name=name)


class FakeTask:
    """最小 task 替身：采集器只用到 frame / width / height / config / log_* / evidence。"""

    def __init__(self, frame, texts):
        self.frame = frame
        self.height, self.width = frame.shape[:2]
        self._texts = texts
        self.config = {}
        self.logs = []
        self.evidence = type("E", (), {"round_id": "1229-120000_测试"})()

    def log_info(self, msg, **kw):
        self.logs.append(str(msg))

    log_debug = log_info
    log_warning = log_info


def _yellow_frame():
    """造一张「两个黄色卡片 + 各自下方效果条」的帧（1600x900）。

    布局照主人给的实帧：标题在 y≈732，效果条在 y≈796。
    """
    import cv2
    frame = np.full((900, 1600, 3), 40, dtype=np.uint8)
    # 左卡：黄色矩形 (338,717)-(771,850)；右卡：(827,717)-(1260,850)
    for x in (338, 827):
        cv2.rectangle(frame, (x, 717), (x + 433, 850), (40, 190, 245), -1)
    # 效果条（白色圆角）：左 (450,790)-(730,825)；右 (960,790)-(1150,825)
    cv2.rectangle(frame, (450, 790), (730, 825), (250, 250, 250), -1)
    cv2.rectangle(frame, (960, 790), (1150, 825), (250, 250, 250), -1)
    return frame


class ChoiceSampleCollect(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp(prefix="ok-choice-samples-")
        self._root = choice_samples.SAMPLE_ROOT
        choice_samples.SAMPLE_ROOT = os.path.join(self.tmp, "choice_samples")
        self._config = {"保存调试存证": True}

    def tearDown(self):
        choice_samples.SAMPLE_ROOT = self._root
        shutil.rmtree(self.tmp, ignore_errors=True)

    def _task(self, texts, config=None):
        task = FakeTask(_yellow_frame(), texts)
        task.config = config if config is not None else dict(self._config)
        return task

    def test_collects_full_frame_crops_and_meta(self):
        texts = [
            _box(427, 732, "泡茶一起吃吧", 261, 46),
            _box(938, 731, "留着当奖励", 217, 49),
            _box(490, 796, "精力+10", 135, 31),
            _box(1001, 797, "获得防守", 116, 31),
        ]
        group = [(338, 717, 433, 133), (827, 717, 433, 133)]
        task = self._task(texts)
        stem = choice_samples.collect_choice_samples(task, texts, group, "h")
        self.assertIsNotNone(stem)
        self.assertTrue(os.path.isfile(stem + "_full.png"))
        self.assertTrue(os.path.isfile(stem + "_card1.png"))
        self.assertTrue(os.path.isfile(stem + "_card2.png"))
        with open(stem + ".json", encoding="utf-8") as f:
            meta = json.load(f)
        self.assertEqual(meta["kind"], "h")
        self.assertEqual(len(meta["cards"]), 2)
        self.assertEqual(meta["cards"][0]["name"], "泡茶一起吃吧")
        self.assertEqual(meta["cards"][1]["name"], "留着当奖励")

    def test_effect_text_without_digit_is_captured(self):
        """「获得防守」没有数字 —— 旧判据（框内+含数字）会漏掉它。"""
        texts = [
            _box(427, 732, "泡茶一起吃吧", 261, 46),
            _box(938, 731, "留着当奖励", 217, 49),
            _box(490, 796, "精力+10", 135, 31),
            _box(1001, 797, "获得防守", 116, 31),
        ]
        group = [(338, 717, 433, 133), (827, 717, 433, 133)]
        task = self._task(texts)
        stem = choice_samples.collect_choice_samples(task, texts, group, "h")
        with open(stem + ".json", encoding="utf-8") as f:
            meta = json.load(f)
        self.assertEqual(meta["cards"][0]["effect_texts"], ["精力+10"])
        self.assertEqual(meta["cards"][1]["effect_texts"], ["获得防守"])

    def test_same_page_deduplicated(self):
        texts = [
            _box(427, 732, "泡茶一起吃吧", 261, 46),
            _box(938, 731, "留着当奖励", 217, 49),
            _box(490, 796, "精力+10", 135, 31),
            _box(1001, 797, "获得防守", 116, 31),
        ]
        group = [(338, 717, 433, 133), (827, 717, 433, 133)]
        task = self._task(texts)
        first = choice_samples.collect_choice_samples(task, texts, group, "h")
        self.assertIsNotNone(first)
        for _ in range(5):
            self.assertIsNone(
                choice_samples.collect_choice_samples(task, texts, group, "h"))
        files = os.listdir(os.path.dirname(first))
        self.assertEqual(len([f for f in files if f.endswith("_full.png")]), 1)

    def test_installed_build_writes_nothing(self):
        """安装版（is_dev_build=False）不落盘。"""
        texts = [
            _box(427, 732, "泡茶一起吃吧", 261, 46),
            _box(938, 731, "留着当奖励", 217, 49),
        ]
        group = [(338, 717, 433, 133), (827, 717, 433, 133)]
        task = self._task(texts)
        from src.tasks.training import config_spec
        with mock.patch.object(config_spec, "is_dev_build", return_value=False):
            self.assertIsNone(
                choice_samples.collect_choice_samples(task, texts, group, "h"))
        self.assertFalse(os.path.isdir(choice_samples.SAMPLE_ROOT))

    def test_registry_entry_declares_dev_only(self):
        entry = retention.LOG_NAMES["choice_samples"]
        self.assertEqual(entry["build"], "dev")
        self.assertFalse(entry["install_default"])


if __name__ == "__main__":
    unittest.main()
