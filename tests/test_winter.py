"""winter 赛季基础模块：诊断页截图、winter 清单、未知记录与审查包。"""

import json
import os
import shutil
import tempfile
import unittest

import numpy as np
from ok import Box

from src.tasks import diagnosis_shots
from src.tasks.training import codex, winter_catalog, winter_review


def _boxs():
    return [Box(10, 10, 80, 24, name="未知商品", confidence=0.9),
            Box(20, 50, 60, 24, name="未识别扭蛋", confidence=0.8)]


class FakeEvidence:
    round_id = "1224-120000_岚山吟子"
    save = False


class FakeTask:
    def __init__(self, frame):
        self.frame = frame
        self._tick_frame = frame
        self._style = "商店流"
        self.evidence = FakeEvidence()
        self.mcp_driven = False
        self._winter_guard = True
        self.logs = []
        self.notes = []

    def log_info(self, message, **kwargs):
        self.logs.append(message)

    log_warning = log_info
    log_error = log_info
    log_debug = log_info

    def ui_note(self, event, detail, result=""):
        self.notes.append((event, detail, result))


class DiagnosisShotsTest(unittest.TestCase):
    def test_save_shot_writes_original_and_boxed_pair(self):
        frame = np.zeros((120, 200, 3), dtype=np.uint8)
        with tempfile.TemporaryDirectory() as folder:
            stem = diagnosis_shots.save_shot(frame, _boxs(), "winter_shop_测试", folder=folder)
            self.assertTrue(stem)
            for suffix in ("_original.png", "_boxed.png"):
                self.assertTrue(os.path.isfile(stem + suffix), suffix)
            with open(stem + "_original.png", "rb") as f:
                self.assertEqual(f.read(8), b"\x89PNG\r\n\x1a\n")
            # 同名不复用同一文件，避免覆盖旧图
            stem2 = diagnosis_shots.save_shot(frame, _boxs(), "winter_shop_测试", folder=folder)
            self.assertNotEqual(stem, stem2)
            # 无画面返回 None
            self.assertIsNone(diagnosis_shots.save_shot(None, [], "x", folder=folder))

    def test_copy_pair(self):
        frame = np.zeros((60, 80, 3), dtype=np.uint8)
        with tempfile.TemporaryDirectory() as tmp:
            shot_dir, out = os.path.join(tmp, "shots"), os.path.join(tmp, "out")
            stem = diagnosis_shots.save_shot(frame, _boxs(), "winter_gacha_x", folder=shot_dir)
            self.assertEqual(diagnosis_shots.copy_pair(stem, out), 2)
            self.assertEqual(sorted(os.listdir(out)),
                             sorted(os.path.basename(stem) + s
                                    for s in ("_original.png", "_boxed.png")))


class WinterCatalogTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp(prefix="winter-cat-")
        self._paths = dict(winter_catalog.PATHS)
        self._winter_paths = codex._winter_paths
        shop = os.path.join(self.tmp, "winter_shop_catalog.json")
        gacha = os.path.join(self.tmp, "winter_gacha_catalog.json")
        for path, source in ((shop, "shop"), (gacha, "gacha")):
            with open(path, "w", encoding="utf-8") as f:
                json.dump({"season": "winter", "source": source, "items": []}, f)
        winter_catalog.PATHS.update({"shop": shop, "gacha": gacha})
        codex._winter_paths = lambda: (shop, gacha)
        codex.reload()

    def tearDown(self):
        winter_catalog.PATHS.update(self._paths)
        codex._winter_paths = self._winter_paths
        codex.reload()
        shutil.rmtree(self.tmp, ignore_errors=True)

    def test_real_winter_files_exist_and_empty_start(self):
        for path, source in zip(self._winter_paths(), ("shop", "gacha")):
            with open(path, encoding="utf-8") as f:
                data = json.load(f)
            self.assertEqual(data["season"], "winter")
            self.assertEqual(data["source"], source)
            self.assertIsInstance(data.get("items"), list)

    def test_new_season_entry_wins_over_old_catalog(self):
        # 「精力饮料」在旧清单里已存在；winter 里用同名不同字段验证优先级
        winter_catalog.add_pending("shop", {
            "name": "精力饮料", "category": "stamina", "layer": "color",
            "base_value": 999, "review": "pending_review"})
        item = codex.lookup("精力饮料")
        self.assertEqual(item["season"], "winter")
        self.assertEqual(item["base_value"], 999)
        self.assertEqual(item["review"], "pending_review")

    def test_pending_entry_is_known_and_persisted(self):
        entry = winter_catalog.add_pending("gacha", {
            "name": "雪原测试卡", "layer": "unassigned", "review": "pending_review"})
        self.assertEqual(entry["season"], "winter")
        self.assertTrue(codex.known("雪原测试卡"))
        rows = winter_catalog.load("gacha")
        self.assertEqual([r["name"] for r in rows], ["雪原测试卡"])
        # 同名的再次写入是覆盖，不是追加
        winter_catalog.add_pending("gacha", {
            "name": "雪原测试卡", "layer": "color", "review": "pending_review"})
        self.assertEqual(len(winter_catalog.load("gacha")), 1)


class WinterReviewTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp(prefix="winter-review-")
        self._folder = diagnosis_shots.screenshot_folder
        self._report = winter_review.REPORT_ROOT
        diagnosis_shots.screenshot_folder = lambda: os.path.join(self.tmp, "screenshots")
        winter_review.REPORT_ROOT = os.path.join(self.tmp, "reports")
        self.frame = np.zeros((120, 200, 3), dtype=np.uint8)
        self.task = FakeTask(self.frame)
        winter_review.reset(self.task)

    def tearDown(self):
        diagnosis_shots.screenshot_folder = self._folder
        winter_review.REPORT_ROOT = self._report
        shutil.rmtree(self.tmp, ignore_errors=True)

    def test_unknown_recorded_once_with_shot(self):
        e1 = winter_review.record_unknown(self.task, "shop", "雪原新饮料",
                                          _boxs(), detail="精力+50")
        e2 = winter_review.record_unknown(self.task, "shop", "雪原新饮料",
                                          _boxs(), detail="精力+50")
        self.assertIsNotNone(e1)
        self.assertIsNone(e2)
        self.assertTrue(os.path.isfile(e1["shot"] + "_boxed.png"))
        self.assertEqual(len(self.task._winter_findings), 1)

    def test_shelf_recorded_once_per_changed_shelf(self):
        cards = [{"name": "精力饮料", "price": 30},
                 {"name": "投射教科书", "price": 100}]
        self.assertIsNotNone(winter_review.record_shelf(self.task, _boxs(), cards=cards))
        self.assertIsNone(winter_review.record_shelf(self.task, _boxs(), cards=cards))
        # 上货架变化 → 再记一次
        cards2 = cards + [{"name": "雪原新饮料", "price": 60}]
        self.assertIsNotNone(winter_review.record_shelf(self.task, _boxs(), cards=cards2))
        self.assertEqual(len(self.task._winter_shelves), 2)

    def test_guard_dev_waits_install_prompts_mcp_skips(self):
        from unittest import mock
        winter_review.reset(self.task)
        with mock.patch.object(winter_review.config_spec, "is_dev_build", return_value=True):
            self.assertTrue(winter_review.guard_unknown(
                self.task, "shop", "雪原待定商品", _boxs()))
            self.assertEqual(self.task._winter_wait["name"], "雪原待定商品")
        # 安装版：只提示不等待
        task2 = FakeTask(self.frame)
        winter_review.reset(task2)
        with mock.patch.object(winter_review.config_spec, "is_dev_build", return_value=False), \
                mock.patch.object(winter_review, "notify_install_unknown") as noted:
            self.assertFalse(winter_review.guard_unknown(
                task2, "gacha", "雪原待定扭蛋", _boxs()))
            self.assertIsNone(getattr(task2, "_winter_wait", None))
            noted.assert_called_once()
        # MCP：开发版也不等待（记录即可）
        task3 = FakeTask(self.frame)
        task3.mcp_driven = True
        winter_review.reset(task3)
        with mock.patch.object(winter_review.config_spec, "is_dev_build", return_value=True):
            self.assertFalse(winter_review.guard_unknown(
                task3, "shop", "雪原MCP商品", _boxs()))
            self.assertIsNone(getattr(task3, "_winter_wait", None))

    def test_round_report_written_with_copied_shots(self):
        winter_review.record_unknown(self.task, "gacha", "雪原新卡", _boxs(),
                                     extra={"quality": "金", "price": 80})
        winter_review.record_shelf(self.task, _boxs(),
                                   cards=[{"name": "精力饮料", "price": 30}])
        index = winter_review.write_round_report(self.task)
        self.assertTrue(index and os.path.isfile(index))
        folder = os.path.dirname(index)
        with open(os.path.join(folder, "items.json"), encoding="utf-8") as f:
            data = json.load(f)
        self.assertEqual(len(data["findings"]), 1)
        self.assertEqual(len(data["shelves"]), 1)
        with open(index, encoding="utf-8") as f:
            page = f.read()
        self.assertIn("雪原新卡", page)
        self.assertIn("OCR", page)
        shots = os.listdir(os.path.join(folder, "shots"))
        self.assertGreaterEqual(len(shots), 4)       # 2 个对象 × original/boxed
        # 没有发现时不写空审查包
        empty = FakeTask(self.frame)
        winter_review.reset(empty)
        self.assertIsNone(winter_review.write_round_report(empty))


if __name__ == "__main__":
    unittest.main()
