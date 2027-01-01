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
from src.tasks.training.parsers import TrainingParsersMixin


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


class ShopNewUITest(unittest.TestCase):
    """新版商店（2026-12-24）：原价+现价 + 冻卡提示 + 翻页扫描。"""

    def test_price_pairs_split_original_and_current(self):
        from src.tasks.training.parsers import TrainingParsersMixin
        parse = TrainingParsersMixin._shop_parse_price
        self.assertEqual(parse("3020"), 20)
        self.assertEqual(parse("4030"), 30)
        self.assertEqual(parse("6050"), 50)
        self.assertEqual(parse("7060"), 60)
        self.assertEqual(parse("60 50"), 50)
        self.assertEqual(parse("10090"), 90)
        self.assertEqual(parse("30"), 30)
        self.assertEqual(parse("免费"), 0)
        self.assertIsNone(parse("精力+60"))

    def test_frozen_banner_detect(self):
        from src.tasks.training.handlers.weekend import WeekendHandlers
        texts = [Box(427, 428, 742, 41,
                     name="该商品已冻结，将温度提升至-20°以上以解锁")]
        self.assertIn("已冻结", WeekendHandlers.shop_frozen_banner(texts))
        self.assertIsNone(WeekendHandlers.shop_frozen_banner(_boxs()))

class WinterHandlerBranchTest(unittest.TestCase):
    """雪原越冬新界面（2026-12-24 实拍）：迎战主按钮、建筑详情返回、赛事目标浮层。"""

    class FakeEntry(TrainingParsersMixin):
        width, height = 1600, 900

        def __init__(self, texts):
            self.texts = texts
            self.clicks, self.box_clicks, self.logs = [], [], []

        def texts_in_region(self, texts, region_name):
            """按 Defs 区域过滤（和 BaseGirlsTask 同口径；主按钮格判据要用）。"""
            from src.tasks.ui import Defs
            x1, y1, x2, y2 = Defs.region(region_name)
            out = []
            for t in texts:
                cx = (t.x + t.width / 2) / self.width
                cy = (t.y + t.height / 2) / self.height
                if x1 <= cx <= x2 and y1 <= cy <= y2:
                    out.append(t)
            return out

        def log_debug(self, message, **kwargs):
            self.logs.append(message)

        def match_text(self, texts, names):
            names = (names,) if isinstance(names, str) else tuple(names)
            return next((t for t in texts
                         if any(n in t.name for n in names)), None)

        def exact_text(self, texts, names):
            names = (names,) if isinstance(names, str) else tuple(names)
            return next((t for t in texts if t.name.strip() in names), None)

        def log_info(self, message, **kwargs):
            self.logs.append(message)

        def click(self, x, y, after_sleep=0):
            self.clicks.append((x, y))

        def click_box(self, box, after_sleep=0):
            self.box_clicks.append(box.name.strip())

        def click_button(self, key, texts=None, after_sleep=0.6, must=True):
            from src.tasks.ui import labels
            names = labels.BUTTONS.get(key, ())
            target = self.exact_text(texts or self.texts, names)
            if target is None:
                return False
            self.click_box(target, after_sleep=after_sleep)
            return True

    def _entry_task(self, texts):
        from src.tasks.training.handlers.entry import EntryHandlers
        task = self.FakeEntry(texts)
        task.handle_story_arrow = EntryHandlers.handle_story_arrow.__get__(task)
        task.handle_winter_static = EntryHandlers.handle_winter_static.__get__(task)
        return task

    def test_building_detail_exits_top_left(self):
        task = self._entry_task([Box(128, 31, 143, 43, name="建筑详情"),
                                 Box(1010, 727, 324, 28, name="更多能力将在大师模式解锁")])
        self.assertTrue(task.handle_winter_static(task.texts))
        self.assertEqual(task.clicks, [(int(1600 * 0.028), int(900 * 0.053))])
        self.assertEqual(task.box_clicks, [])

    def test_event_target_overlay_closes_x(self):
        task = self._entry_task([Box(76, 81, 141, 43, name="当前目标"),
                                 Box(1465, 81, 49, 46, name="X"),
                                 Box(1077, 302, 116, 36, name="对手情况")])
        self.assertTrue(task.handle_winter_static(task.texts))
        self.assertEqual(task.box_clicks, ["X"])

    def test_winter_start_guide_clicks_next(self):
        task = self._entry_task([
            Box(31, 40, 205, 41, name="雪原越冬合训"),
            Box(918, 429, 360, 35, name="提升营地温度，迎接暴风雪"),
            Box(1178, 791, 114, 48, name="下一步"),
        ])
        self.assertTrue(task.handle_winter_static(task.texts))
        self.assertEqual(task.box_clicks, ["下一步"])

    def test_winter_start_guide_not_story_arrow(self):
        """导览页有长说明 + 「下一步」白字，不能被当成剧情页连点空白。"""
        from src.tasks.training import pages
        task = self._entry_task([
            Box(73, 280, 417, 91, name="越终合训"),
            Box(703, 799, 297, 27, name="只升级单一建筑，营地的升温会"),
            Box(703, 831, 282, 27, name="变慢，请均衡地进行建筑升级。"),
            Box(1177, 791, 115, 48, name="下一步"),
        ])
        task.has_story_arrow = lambda: True
        task.texts_in_region = lambda texts, region_name: texts
        self.assertFalse(pages._is_story_arrow(task, task.texts))
        self.assertFalse(task.handle_story_arrow(task.texts))
        self.assertTrue(task.handle_winter_static(task.texts))
        self.assertEqual(task.box_clicks, ["下一步"])
        self.assertEqual(task.clicks, [])

    def test_weather_and_camp_use_own_close_points(self):
        task = self._entry_task([Box(605, 367, 189, 56, name="当前温度"),
                                 Box(76, 81, 141, 43, name="当前目标"),
                                 Box(450, 700, 150, 35, name="目标达成奖励")])
        self.assertTrue(task.handle_winter_static(task.texts))
        self.assertEqual(task.clicks, [(1489, 104)])
        task = self._entry_task([Box(335, 142, 207, 44, name="营地建筑说明"),
                                 Box(129, 33, 140, 39, name="建筑详情")])
        self.assertTrue(task.handle_winter_static(task.texts))
        self.assertEqual(task.clicks, [(1243, 168)])

    def test_camp_modal_wins_over_background_building_detail(self):
        task = self._entry_task([Box(335, 142, 207, 44, name="营地建筑说明"),
                                 Box(129, 33, 140, 39, name="建筑详情")])
        self.assertTrue(task.handle_winter_static(task.texts))
        self.assertEqual(task.clicks, [(1243, 168)])

    def test_hub_yingzhan_clicks_button_box(self):
        from src.tasks.training.handlers.training import TrainingHandlers

        class FakeHub(self.FakeEntry):
            HUB_SETTLE_TICKS = 0

            def __init__(self, texts):
                super().__init__(texts)
                self._training_hub_ticks = 0

            def texts_in_region(self, texts, region_name):
                return texts

            def snapshot_lounge_once(self, texts, flag):
                pass

        task = FakeHub([Box(1321, 739, 180, 106, name="迎战")])
        self.assertTrue(TrainingHandlers.handle_training_hub(task, task.texts))
        self.assertEqual(task.box_clicks, ["迎战"])

    def test_hub_wait_branch_skips_go_out_home(self):
        """右下角是「出行」时，不能当成雪原休息室过渡帧空等（2026-12-27 修）。

        雪原出行首页也显示球场/餐车/营舍，光看这三座建筑会把它当成休息室
        过渡帧 → 顺序遍历（**生产主路径**，路由只是加速器）在这里空等 20 拍。
        区分靠右下角主按钮：出行首页 = 「出行」，休息室/科目页 = 别的。

        安全核查（全量 6170 帧）：会走进这个分支的 4707 帧里，右下角有「出行」
        的 74 帧（全是出行首页）、没有的 4633 帧（科目页/休息室）—— 零重叠。
        """
        from src.tasks.training.handlers.training import TrainingHandlers

        class FakeHub(self.FakeEntry):
            HUB_SETTLE_TICKS = 0

            def __init__(self, texts, region_texts):
                super().__init__(texts)
                self._training_hub_ticks = 0
                self._region_texts = region_texts
                self.slept = 0

            def texts_in_region(self, texts, region_name):
                # 判据已切到 `main_button` 精确格（2026-12-28）
                return self._region_texts if region_name == "main_button" else []

            def snapshot_lounge_once(self, texts, flag):
                pass

            def sleep(self, seconds):
                self.slept += 1

        buildings = [Box(100, 248, 148, 47, name="球场 Lv.3"),
                     Box(101, 358, 145, 47, name="餐车 Lv.7"),
                     Box(104, 470, 144, 44, name="营舍Lv.1")]

        # 出行首页：右下角是「出行」→ **不进等待分支**（不认领这一帧）
        task = FakeHub(buildings, [Box(1342, 727, 166, 94, name="出行")])
        self.assertFalse(TrainingHandlers.handle_training_hub(task, task.texts))
        self.assertEqual(task.slept, 0)

        # 科目页：右下角是别的（Lv.x / 决定 / 意识）→ 仍然进等待分支（行为不变）
        task = FakeHub(buildings, [Box(100, 700, 60, 40, name="Lv.1"),
                                   Box(300, 700, 60, 40, name="意识")])
        self.assertTrue(TrainingHandlers.handle_training_hub(task, task.texts))
        self.assertEqual(task.slept, 1)


class WinterSubjectScoringTest(unittest.TestCase):
    """雪原越冬：流派建材加权 × 属性净收益 × 人数倍率（无 +22）。"""

    def test_winter_temp_low(self):
        """2026-12-25：温度开关口径（<-20℃ 低温；寒冷及以上不算低温；读不到 None）。"""
        from src.tasks.training.scoring import TrainingScoringMixin as S
        self.assertTrue(S.winter_temp_low({"label": "严寒", "value": -22}))
        self.assertTrue(S.winter_temp_low({"label": "极寒", "value": -30}))
        self.assertTrue(S.winter_temp_low({"value": -21}))
        self.assertFalse(S.winter_temp_low({"label": "寒冷", "value": -8}))
        self.assertFalse(S.winter_temp_low({"label": "温暖", "value": 6}))
        self.assertFalse(S.winter_temp_low({"label": "温暖"}))
        self.assertFalse(S.winter_temp_low({"value": -20}))
        self.assertFalse(S.winter_temp_low({"label": "寒冷"}))
        self.assertIsNone(S.winter_temp_low({}))
        self.assertIsNone(S.winter_temp_low(None))

    def test_weighted_material_and_net_attribute_formula(self):
        from src.tasks.training.scoring import TrainingScoringMixin as S
        # #21：非商店流球场 +19 → 19×0.8=15.2；属性净 (42-2)+(20-1)=59
        r21 = {"winter": True, "winter_materials": {"球场": 19},
               "winter_attr_net": 59, "mates": 3, "manager": 0}
        # #22：商店流餐车 +26 → 26；属性净 (20-1)+(11-1)=29
        r22 = {"winter": True, "winter_materials": {"餐车": 26},
               "winter_attr_net": 29, "mates": 2, "manager": 0}
        expected21 = 19 * 0.8 * 59 * S.people_mult(3, "商店流")
        expected22 = 26 * 29 * S.people_mult(2, "商店流")
        self.assertAlmostEqual(S.subject_value(r21, 0, "商店流"), expected21)
        self.assertAlmostEqual(S.subject_value(r22, 0, "商店流"), expected22)
        # 非本流派权重 0.5→0.8 后，#21 属性净 59 + 3 人不再输给 #22 的 29 + 2 人
        self.assertGreater(expected21, expected22)
        self.assertNotIn("经理", S.subject_value_text(r22, 0, "商店流"))

    def test_extra_training_without_material_bonus_uses_attr_times_mult(self):
        """2027-01-01：加训页无建筑加成时，不按 0 分全并列，改按 属性净 × 人数倍率。"""
        from src.tasks.training.scoring import TrainingScoringMixin as S
        # 主人实拍：运控 42(1人) / 防守 52(2人) / 弹跳 48(2人)，均无建材加成
        yunkong = {"winter": True, "winter_materials": {},
                   "winter_attr_net": 42, "mates": 1, "manager": 0}
        fangshou = {"winter": True, "winter_materials": {},
                    "winter_attr_net": 52, "mates": 2, "manager": 0}
        tandan = {"winter": True, "winter_materials": {},
                  "winter_attr_net": 48, "mates": 2, "manager": 0}
        v_yun = S.subject_value(yunkong, 0, "训练流")
        v_fang = S.subject_value(fangshou, 0, "训练流")
        v_tan = S.subject_value(tandan, 0, "训练流")
        self.assertAlmostEqual(v_yun, 42 * 1.10)
        self.assertAlmostEqual(v_fang, 52 * 1.64)
        self.assertAlmostEqual(v_tan, 48 * 1.64)
        self.assertGreater(v_fang, v_tan)
        self.assertGreater(v_tan, v_yun)
        text = S.subject_value_text(fangshou, 0, "训练流")
        self.assertIn("无建材加成", text)
        self.assertIn("属性净52", text)
        # 正常有建材时仍走原公式
        normal = dict(yunkong, winter_materials={"球场": 10})
        self.assertAlmostEqual(
            S.subject_value(normal, 0, "训练流"),
            10 * 42 * 1.10)

    def test_winter_temperature_building_weights(self):
        """第1~5周极寒/严寒（<-20℃）最高等级建筑建材×0.8、其余×1.0；
        寒冷（≥-20℃）及第6周起雪灯祭本流派建筑×1.0、其它×0.8。"""
        from src.tasks.training.scoring import TrainingScoringMixin as S
        for style, building in (("训练流", "球场"), ("商店流", "餐车"),
                                ("扭蛋流", "营舍"), ("小游戏流", "营舍")):
            self.assertEqual(S.winter_style_building(style), building)
        blds = {"球场": {"lv": 5}, "餐车": {"lv": 3}, "营舍": {"lv": 2}}
        mats = {"球场": 10, "餐车": 4, "营舍": 10}
        # 严寒：最高等级球场降权到 80%，其余 100% → 8+4+10=22
        self.assertEqual(S.winter_material_score(
            mats, "商店流", temp={"label": "严寒", "value": -25},
            buildings=blds, week=4), 22)
        # 寒冷：按文字判（-20℃以上），本流派餐车 100%、其余 80% → 8+4+8=20
        self.assertEqual(S.winter_material_score(
            mats, "商店流", temp={"label": "寒冷", "value": -25},
            buildings=blds, week=4), 20)
        # 无文字时用数值兜底；都读不到按本流派
        self.assertEqual(S.winter_material_score(
            mats, "商店流", temp={"label": None, "value": -25},
            buildings=blds, week=4), 22)
        self.assertEqual(S.winter_material_score(
            mats, "商店流", temp={"label": None, "value": None},
            buildings=blds, week=4), 20)
        # 等级并列最高时并列都降权：球场5/餐车5 → 8+3.2+10=21.2
        tied = {"球场": {"lv": 5}, "餐车": {"lv": 5}, "营舍": {"lv": 2}}
        self.assertAlmostEqual(S.winter_material_score(
            mats, "商店流", temp={"label": "极寒", "value": -30},
            buildings=tied, week=4), 21.2)
        # 第5周仍按低温均衡（最高等级球场降权）→ 22
        self.assertEqual(S.winter_material_score(
            mats, "商店流", temp={"label": "严寒", "value": -25},
            buildings=blds, week=5), 22)
        # 第6周起进入雪灯祭：即使严寒也恢复本流派优先 → 20
        self.assertEqual(S.winter_material_score(
            mats, "商店流", temp={"label": "严寒", "value": -25},
            buildings=blds, week=6), 20)
        self.assertEqual(S.winter_material_score(
            mats, "商店流", temp={"label": "严寒", "value": -25},
            buildings=blds, week=7), 20)
        # 建筑等级读不全时回退本流派规则
        partial = {"球场": {"lv": 5}, "餐车": {"lv": None}, "营舍": {"lv": 2}}
        self.assertEqual(S.winter_material_score(
            mats, "商店流", temp={"label": "严寒", "value": -25},
            buildings=partial, week=4), 20)

    def test_winter_last_warm_day_and_upgrade_buildings(self):
        """第1/3/5周周五：优先能升级建筑的项目（当前经验+获得经验>=需要经验）。"""
        from src.tasks.training.scoring import TrainingScoringMixin as S
        for week, day, want in ((1, "五", True), (3, "五", True),
                                (5, "五", True), (2, "五", False),
                                (1, "四", False), (6, "五", False),
                                (None, None, False)):
            self.assertEqual(S.winter_upgrade_day(week, day), want, (week, day))

        def b(lv, cur, need, mat):
            return {"lv": lv, "cur": cur, "need": need, "material": mat}

        # 主人给的四个实拍例都判升级：0/10+14、3/15+12、4/15+13、0/20+13+13
        for info in (b(1, 0, 10, 14), b(2, 3, 15, 12),
                     b(2, 4, 15, 13), b(3, 0, 20, 26)):
            self.assertEqual(S.winter_upgrade_buildings({"球场": info}),
                             ("球场",), info)
        # 差 1 点不升级 / 无材料不升级
        self.assertEqual(S.winter_upgrade_buildings(
            {"球场": b(1, 3, 15, 11)}), ())
        self.assertEqual(S.winter_upgrade_buildings(
            {"球场": b(0, 5, 10, 0)}), ())
        # 材料 +N 被 OCR 粘成 +141：公式看似升级，但预览 Lv 没升 → 不判升级
        self.assertEqual(S.winter_upgrade_buildings(
            {"餐车": b(6, 8, 48, 141)}), ())
        # 预览 Lv 没读到 → 退回公式；need 被粘成 151 → 回退 15
        self.assertEqual(S.winter_upgrade_buildings(
            {"球场": b(None, 4, 15, 11)}), ("球场",))
        self.assertEqual(S.winter_upgrade_buildings(
            {"营舍": b(2, 12, 151, 13)}), ("营舍",))

    def test_small_lamp_counts_as_one_person(self):
        from src.tasks.training.scoring import TrainingScoringMixin as S
        r = {"winter": True, "winter_materials": {"餐车": 10},
             "winter_attr_net": 5, "mates": 1, "manager": 0}
        r2 = dict(r, mates=2)          # 小灯算进 mates 后的人数 +1
        self.assertGreater(S.subject_value(r2, 0, "商店流"),
                           S.subject_value(r, 0, "商店流"))


class WinterLastWarmPickTest(unittest.TestCase):
    """第1/3/5周周五：能升级建筑的科目优先于原评分第一。"""

    def _task(self, week, day):
        from tests.test_training_rules import FakeTask

        def b(x, y, name, w, h):
            return Box(x=x, y=y, width=w, height=h, name=name)

        texts = [b(1150, 150, "失败率0%", 220, 40),
                 b(1700, 300, "决定", 120, 50),
                 b(1700, 300, "投射", 120, 40),
                 b(1700, 420, "意识", 120, 40)]
        task = FakeTask(texts, config={"失败率上限(%)": 50})
        boxes = task.subjects_from_texts(texts)
        base = {"names": [], "mates": 1, "manager": 0, "equip": 0,
                "full": 0, "gold": 0, "crit": False, "color": 0,
                "manager_crit": 0}

        def winter_info(subject):
            blds = {bld: {"lv": 0, "cur": 5, "need": 10, "material": 0}
                    for bld in ("球场", "餐车", "营舍")}
            if subject == "投射":
                blds["球场"]["material"] = 2          # 5+2 < 10，不升级
                mats, attr_net = {"球场": 2}, 100     # 原分远高于意识
            else:
                blds["营舍"] = {"lv": 2, "cur": 8,
                                "need": 15, "material": 10}  # 8+10>=15
                mats, attr_net = {"营舍": 10}, 1
            return {"winter": True, "winter_buildings": blds,
                    "winter_materials": mats,
                    "winter_temp": {"label": "极寒", "value": -30},
                    "winter_week": week, "winter_day": day,
                    "winter_attr_net": attr_net}

        task.is_winter_subject_page = lambda texts: True
        task.read_winter_icons = lambda texts: {
            "投射": {"color": "green", "building": "球场"},
            "意识": {"color": "purple", "building": "营舍"}}
        task.has_gold_border = lambda *a, **k: False
        task.has_crit_border = lambda *a, **k: False
        task.find_subject_box = lambda name: boxes.get(name)
        task.analyze_preview = lambda t, subject=None: dict(base)
        task.preview_stamina = lambda t: 50
        task.read_attribute_values = lambda t: {}
        task.stamina_gate_day = lambda t: False
        task.analyze_winter_subject = (
            lambda texts, subject: winter_info(subject))
        task.probe_subject = (
            lambda name, **_kw: dict(
                base, after=50, fail=0, **winter_info(name)))
        task.click_button = lambda name, **kw: (
            task.actions.append(("button", name)) or True)
        return task

    def test_friday_prefers_upgradable_over_higher_score(self):
        task = self._task(1, "五")
        self.assertTrue(task.handle_subject_select(task._texts))
        self.assertTrue(any("训练「意识」" in m for m in task.logs), task.logs)
        self.assertTrue(any("升级优先" in m for m in task.logs), task.logs)

    def test_other_day_keeps_score_order(self):
        task = self._task(1, "四")
        self.assertTrue(task.handle_subject_select(task._texts))
        self.assertTrue(any("训练「投射」" in m for m in task.logs), task.logs)
        self.assertFalse(any("升级优先" in m for m in task.logs), task.logs)

    def test_winter_ring_only_subject_is_not_candidate(self):
        """2027-01-01：雪原同样只认队友小人；只有金框/彩框的科目不进候选。"""
        task = self._task(1, "四")
        task.read_winter_icons = lambda texts: {
            "意识": {"color": "purple", "building": "营舍"}}
        task.has_gold_border = lambda texts, subject=None, **k: subject == "投射"
        self.assertTrue(task.handle_subject_select(task._texts))
        self.assertTrue(any(
            "候选科目（小人 意识:营舍｜圈亮 投射｜当前 投射）：意识" in m
            for m in task.logs), task.logs)
        self.assertFalse(any("训练「投射」" in m for m in task.logs), task.logs)


class WinterSubjectParserTest(unittest.TestCase):
    def _task(self):
        from src.tasks.training.parsers import TrainingParsersMixin
        import numpy as np

        class Parser(TrainingParsersMixin):
            width, height = 1600, 900

            def __init__(self):
                self.frame = np.ones((900, 1600, 3), dtype=np.uint8)
                self.calls = 0

            def ocr(self, frame=None, **kwargs):
                self.calls += 1
                return [Box(10, 10, 20, 20, name="B+ 506/+9-1")]

        return Parser()

    @staticmethod
    def _mate_color(hue):
        import cv2
        import numpy as np
        hsv = np.uint8([[[hue, 200, 200]]])
        return cv2.cvtColor(hsv, cv2.COLOR_HSV2BGR)[0, 0].tolist()

    def _paint_mate(self, task, color, cx, cy):
        mask = task._winter_mate_templates(900)[color] > 0.5
        hh, ww = mask.shape
        x1, y1 = int(cx - ww / 2), int(cy - hh / 2)
        patch = task.frame[y1:y1 + hh, x1:x1 + ww]
        patch[mask] = self._mate_color(task._mate_hue[color])

    def test_winter_mate_icons_match_all_three_colors(self):
        """三色小人统一色块模板：按行归属正确、颜色不串。"""
        from ok import Box
        task = self._task()
        task._mate_hue = {"green": 60, "yellow": 22, "purple": 140}
        task.frame[:] = (60, 60, 60)
        specs = [("投射", 1288, 173, "green", "球场"),
                 ("防守", 1386, 393, "yellow", "餐车"),
                 ("体能", 1374, 502, "purple", "营舍")]
        boxes = []
        for name, x, y, color, _b in specs:
            box = Box(x, y, 89, 50, name=name)
            boxes.append(box)
            self._paint_mate(task, color,
                             box.x + box.width / 2 + 80,
                             box.y + box.height / 2 - 40)
        task.subjects_from_texts = lambda ts: {b.name: b for b in ts}
        icons = task.read_winter_icons(boxes)
        self.assertEqual({k: (v["color"], v["building"]) for k, v in icons.items()},
                         {name: (color, building)
                          for name, _x, _y, color, building in specs})

    def test_yellow_mate_icon_on_gold_pill(self):
        """金色按钮底色（与小人邻近）上仍能识别黄色餐车小人。"""
        from ok import Box
        task = self._task()
        task._mate_hue = {"green": 60, "yellow": 22, "purple": 140}
        task.frame[:] = self._mate_color(8)      # 金橙色按钮底色
        cx, cy = 1498, 488
        self._paint_mate(task, "yellow", cx, cy)
        texts = [Box(1374, 502, 90, 51, name="体能"),
                 Box(1386, 393, 88, 51, name="防守")]
        task.subjects_from_texts = lambda ts: {b.name: b for b in ts}
        icons = task.read_winter_icons(texts)
        self.assertEqual(icons.get("体能", {}).get("building"), "餐车")
        self.assertEqual(icons["体能"]["color"], "yellow")
        self.assertNotIn("防守", icons)

    def test_green_mate_icon_touching_rainbow_border(self):
        """体能绿色小人与上方彩虹框绿边连成一片时仍按模板识别。"""
        from ok import Box
        task = self._task()
        task._mate_hue = {"green": 60, "yellow": 22, "purple": 140}
        task.frame[:] = (60, 60, 60)
        cx, cy = 1498, 488
        task.frame[445:465, 1320:1540] = self._mate_color(60)  # 彩虹框绿边
        self._paint_mate(task, "green", cx, cy)
        texts = [Box(1374, 502, 90, 51, name="体能"),
                 Box(1386, 393, 88, 51, name="防守")]
        task.subjects_from_texts = lambda ts: {b.name: b for b in ts}
        icons = task.read_winter_icons(texts)
        self.assertEqual(icons.get("体能", {}).get("building"), "球场")
        self.assertEqual(icons["体能"]["color"], "green")

    def test_buildings_sum_all_plus_including_lamp(self):
        task = self._task()
        texts = [
            Box(100, 360, 145, 43, name="餐车 Lv.7"),
            Box(121, 411, 290, 39, name="26/48+13+13"),
            Box(101, 248, 148, 47, name="球场 Lv.3"),
            Box(122, 300, 113, 41, name="15/25"),
            Box(101, 468, 150, 50, name="营舍 Lv.1"),
            Box(119, 517, 120, 47, name="14/15"),
        ]
        b = task.read_winter_buildings(texts)
        self.assertEqual(b["餐车"]["lv"], 7)
        self.assertEqual((b["餐车"]["cur"], b["餐车"]["need"]), (26, 48))
        self.assertEqual(b["餐车"]["material"], 26)
        self.assertEqual(b["球场"]["material"], 0)

    def test_temperature_accepts_warm_label(self):
        """6℃ 显示「温暖」：解析器要认出且不能按低温把正数改成负数。"""
        task = self._task()
        texts = [Box(25, 234, 70, 39, name="6℃"),
                 Box(21, 539, 82, 46, name="温暖")]
        self.assertEqual(task.read_winter_temperature(texts),
                         {"value": 6, "label": "温暖"})

    def test_analyze_winter_subject_reads_week_and_day(self):
        task = self._task()
        task.read_winter_buildings = lambda texts: {
            b: {"lv": None, "cur": None, "need": None, "material": 0}
            for b in ("球场", "餐车", "营舍")}
        task.read_winter_panel = lambda texts: {
            n: {"plus": 0, "minus": 0, "net": 0}
            for n in ("投射", "体能", "弹跳", "防守", "运控", "意识")}
        task.read_winter_icons = lambda texts: {}
        task.read_winter_temperature = lambda texts: {
            "value": -25, "label": "严寒"}
        task.current_day = lambda texts: (3, "五")
        r = task.analyze_winter_subject([], "投射")
        self.assertEqual((r["winter_week"], r["winter_day"]), (3, "五"))

    def test_panel_row_reocr_fixes_merged_plus_and_red_minus(self):
        task = self._task()
        from src.tasks.training.parsers import TrainingParsersMixin
        task.panel_attr_of = TrainingParsersMixin.panel_attr_of.__get__(task)
        task.panel_cell = TrainingParsersMixin.panel_cell.__get__(task)
        texts = [
            Box(184, 695, 77, 41, name="投射"),
            Box(273, 693, 187, 46, name="B 465/+94"),
            Box(464, 697, 52, 37, name="-1"),
        ]
        panel = task.read_winter_panel(texts)
        self.assertEqual(panel["投射"]["plus"], 9)
        self.assertEqual(panel["投射"]["minus"], 1)
        self.assertEqual(panel["投射"]["net"], 8)
        self.assertEqual(panel["体能"]["net"], 0)   # 无 + 的行不猜

    def test_panel_crop_misread_keeps_smaller_full_frame_gain(self):
        """行裁图把 +9-3 读成 +96-3 时，不能覆盖整帧读到的 +9。"""
        task = self._task()
        task.ocr = lambda frame=None, **kw: [Box(10, 10, 20, 20, name="S 1033/+96-3")]
        from src.tasks.training.parsers import TrainingParsersMixin
        task.panel_attr_of = TrainingParsersMixin.panel_attr_of.__get__(task)
        task.panel_cell = TrainingParsersMixin.panel_cell.__get__(task)
        texts = [
            Box(183, 694, 74, 43, name="投射"),
            Box(326, 694, 174, 46, name="1033/+9"),
            Box(516, 695, 41, 40, name="-3"),
        ]
        panel = task.read_winter_panel(texts)
        self.assertEqual(panel["投射"]["plus"], 9)
        self.assertEqual(panel["投射"]["minus"], 3)
        self.assertEqual(panel["投射"]["net"], 6)

    def test_full_frame_plus_collision_folds_upper_residue(self):
        """整帧把上限残字粘进 +N（+91/+81）时折回真值，不把负分丢掉。"""
        task = self._task()
        from src.tasks.training.parsers import TrainingParsersMixin
        task.panel_attr_of = TrainingParsersMixin.panel_attr_of.__get__(task)
        task.panel_cell = TrainingParsersMixin.panel_cell.__get__(task)
        texts = [
            Box(184, 695, 82, 41, name="投射"),
            Box(274, 693, 205, 46, name="A 600/+18"),
            Box(480, 695, 42, 40, name="-9"),
            Box(188, 824, 80, 38, name="运控"),
            Box(271, 822, 189, 46, name="B 448/+91"),
            Box(182, 756, 78, 47, name="弹跳"),
            Box(271, 745, 388, 64, name="A+34-15"),      # 暴击增益与负分黏成一框
            Box(655, 756, 73, 47, name="防守"),
            Box(791, 764, 160, 59, name="B+564/1875"),   # 评级 B+ 的 564 不是增益
        ]
        panel = task.read_winter_panel(texts)
        self.assertEqual(panel["投射"]["plus"], 18)
        self.assertEqual(panel["投射"]["minus"], 9)
        self.assertEqual(panel["投射"]["net"], 9)
        self.assertEqual(panel["运控"]["plus"], 9)
        self.assertEqual(panel["运控"]["minus"], 0)
        self.assertEqual(panel["运控"]["net"], 9)
        self.assertEqual(panel["弹跳"]["plus"], 34)
        self.assertEqual(panel["弹跳"]["minus"], 15)
        self.assertEqual(panel["弹跳"]["net"], 19)
        self.assertEqual(panel["防守"]["plus"], 0)
        self.assertEqual(panel["防守"]["minus"], 0)

    def test_color_masks_split_up_and_red_penalty(self):
        """橙金 +N 与冰晶纯红 -N 分开抠图：整帧漏负分时颜色补回。"""
        task = self._task()
        frame = np.full((900, 1600, 3), 20, dtype=np.uint8)
        # 防守行右列（y≈780）画橙金色块与冰晶纯红色块
        frame[750:790, 900:930] = (40, 150, 230)    # BGR 橙金
        frame[750:790, 960:990] = (2, 2, 253)       # BGR 纯红
        task.frame = frame
        replies = iter([Box(10, 10, 20, 20, name="+8"),
                        Box(10, 10, 20, 20, name="+26 4")])
        task.ocr = lambda frame=None, **kw: [next(replies)]
        from src.tasks.training.parsers import TrainingParsersMixin
        task.panel_attr_of = TrainingParsersMixin.panel_attr_of.__get__(task)
        task.panel_cell = TrainingParsersMixin.panel_cell.__get__(task)
        texts = [
            Box(654, 757, 74, 44, name="防守"),
            Box(794, 758, 155, 46, name="1146/+81"),   # 上限残字粘连，整帧无负分
        ]
        panel = task.read_winter_panel(texts)
        self.assertEqual(panel["防守"]["plus"], 8)
        self.assertEqual(panel["防守"]["minus"], 4)   # 红掩码里的 +26 是橙字漏入，只认 4
        self.assertEqual(panel["防守"]["net"], 4)


class WinterOutingPickTest(unittest.TestCase):
    """雪原「出行建材预选」浮层：温度/流派选卡规则 + 先选卡再点「预选」（2026-12-27）。"""

    @staticmethod
    def _texts():
        from ok import Box
        raw = [
            ("第1周", 55, 19, 88, 36), ("星期五", 181, 18, 91, 36),
            ("今日出行可额外获得建筑材料！", 659, 109, 401, 35),
            ("-2℃", 23, 272, 75, 37), ("寒冷", 16, 535, 89, 55),
            ("球场 Lv.2", 183, 325, 233, 72), ("餐车 Lv.2", 672, 324, 234, 75),
            ("营舍Lv.4", 1164, 324, 231, 72),
            ("0/20", 259, 401, 98, 46), ("0/20", 750, 401, 97, 45),
            ("3/30", 1238, 400, 100, 48),
            ("获得", 201, 615, 87, 46), ("+23", 341, 619, 78, 38),
            ("获得", 692, 616, 87, 45), ("+23", 829, 620, 78, 37),
            ("获得", 1181, 615, 88, 46), ("+23", 1319, 620, 79, 37),
            ("零用钱+", 275, 737, 114, 37), ("预选", 754, 766, 84, 50),
            ("商业街", 977, 767, 125, 48),
            ("确认出行前可以随时进行调整", 629, 837, 344, 34),
            ("随机增益+", 988, 831, 141, 36),
        ]
        return [Box(x, y, w, h, name=s, confidence=0.99)
                for s, x, y, w, h in raw]

    def _task(self, style="扭蛋流"):
        import time

        from tools.check_handlers import DryRunTask

        frame = np.full((900, 1600, 3), 40, dtype=np.uint8)
        texts = self._texts()
        task = DryRunTask(frame, texts)
        task._style = style
        task._tick_frame = frame

        def tracked_click(x=-1, y=-1, **kwargs):
            task.actions.append(("click", int(x), int(y)))
            task._last_click_at = time.time()

        task.click = tracked_click

        def tracked_click_box(box, **kwargs):
            task.actions.append(("click_box", box.name,
                                 int(box.x + box.width / 2),
                                 int(box.y + box.height / 2)))

        task.click_box = tracked_click_box
        return task

    def _draw_corner_marks(self, frame, building):
        xl, xr = {"球场": (0.072, 0.316), "餐车": (0.378, 0.622),
                  "营舍": (0.684, 0.928)}[building]
        h, w = frame.shape[:2]
        strips = (
            (xl - 0.013, 0.178, xl + 0.025, 0.235),
            (xr - 0.025, 0.178, xr + 0.013, 0.235),
            (xl - 0.013, 0.753, xl + 0.025, 0.808),
            (xr - 0.025, 0.753, xr + 0.013, 0.808),
        )
        for x1, y1, x2, y2 in strips:
            frame[int(y1 * h):int(y2 * h), int(x1 * w):int(x2 * w)] = (40, 225, 250)

    def test_card_pick_by_temperature_and_style(self):
        from src.tasks.training.scoring import TrainingScoringMixin as S

        # 实拍这组：球场/餐车能升，营舍 Lv.4 差 4 点不能升
        cards = {
            "球场": {"lv": 2, "cur": 0, "need": 20, "gain": 23},
            "餐车": {"lv": 2, "cur": 0, "need": 20, "gain": 23},
            "营舍": {"lv": 4, "cur": 3, "need": 30, "gain": 23},
        }
        # 温度够（寒冷/温暖）：不看升级，一律选本流派
        self.assertEqual(S.winter_outing_card_pick(
            cards, {"value": -2, "label": "寒冷"}, "扭蛋流")[0], "营舍")
        self.assertEqual(S.winter_outing_card_pick(
            cards, {"value": 6, "label": "温暖"}, "商店流")[0], "餐车")
        self.assertEqual(S.winter_outing_card_pick(
            cards, {"value": -20, "label": ""}, "训练流")[0], "球场")
        # 温度不够（极寒/严寒 或 < -20）：优先能升级的，多张能升本流派优先
        self.assertEqual(S.winter_outing_card_pick(
            cards, {"value": -23, "label": "严寒"}, "扭蛋流")[0], "球场")
        self.assertEqual(S.winter_outing_card_pick(
            cards, {"value": -23, "label": "严寒"}, "商店流")[0], "餐车")
        self.assertEqual(S.winter_outing_card_pick(
            cards, {"value": -30, "label": "极寒"}, "训练流")[0], "球场")
        # 本流派在能升的里面 → 选本流派（即使顺序靠后）
        cards2 = dict(cards, 营舍={"lv": 4, "cur": 10, "need": 30, "gain": 23})
        self.assertEqual(S.winter_outing_card_pick(
            cards2, {"value": -23, "label": "严寒"}, "扭蛋流")[0], "营舍")
        # 一张都不能升 → 回退本流派
        cards3 = {b: dict(v, gain=1) for b, v in cards.items()}
        self.assertEqual(S.winter_outing_card_pick(
            cards3, {"value": -23, "label": "严寒"}, "扭蛋流")[0], "营舍")
        # need 粘连成 151 → 回退 15；温度读不到 → 本流派
        cards4 = dict(cards3, 球场={"lv": 1, "cur": 4, "need": 151, "gain": 12})
        self.assertEqual(S.winter_outing_card_pick(
            cards4, {"value": -23, "label": "严寒"}, "扭蛋流")[0], "球场")
        self.assertEqual(S.winter_outing_card_pick(
            cards, {"value": None, "label": None}, "扭蛋流")[0], "营舍")

    def test_parser_reads_three_columns_and_selected_state(self):
        task = self._task()
        cards = task.read_winter_outing_cards(task._texts)
        self.assertEqual(cards["球场"], {"lv": 2, "cur": 0, "need": 20, "gain": 23})
        self.assertEqual(cards["餐车"], {"lv": 2, "cur": 0, "need": 20, "gain": 23})
        self.assertEqual(cards["营舍"], {"lv": 4, "cur": 3, "need": 30, "gain": 23})
        self.assertEqual(task.read_winter_temperature(task._texts),
                         {"value": -2, "label": "寒冷"})
        # 灰按钮状态 → 没点亮
        self.assertIsNone(task.winter_preselect_target(task._texts))
        # 画黄按钮但未画选中角标：按钮已点亮、卡未选中（两者独立判断）
        task._executor.frame[760:825, 620:978] = (30, 220, 245)
        target = task.winter_preselect_target(task._texts)
        self.assertIsNotNone(target)
        self.assertEqual(target.name, "预选")
        self.assertFalse(task.winter_outing_card_selected("营舍"))
        # 再画上营舍四角黄角标 → 卡和按钮都就绪
        self._draw_corner_marks(task._executor.frame, "营舍")
        self.assertTrue(task.winter_outing_card_selected("营舍"))
        self.assertFalse(task.winter_outing_card_selected("球场"))

    def test_two_step_handler_clicks_card_then_preselect(self):
        task = self._task("扭蛋流")
        texts = self._texts()
        # 第一拍：淡入期只等不点
        self.assertTrue(task.handle_winter_outing_pick(texts))
        self.assertEqual(task.actions, [])
        # 第二拍：目标营舍未选中 → 点营舍卡片区域，不点预选
        self.assertTrue(task.handle_winter_outing_pick(texts))
        self.assertEqual(len(task.actions), 1)
        kind, cx, cy = task.actions[0]
        self.assertEqual(kind, "click")
        self.assertAlmostEqual(cx / 1600, 0.800, places=2)
        self.assertAlmostEqual(cy / 900, 0.57, places=2)

        # 玩家/上一拍已选中别的卡（球场）→ 仍点营舍纠正回来
        task.actions.clear()
        frame = np.full((900, 1600, 3), 40, dtype=np.uint8)
        frame[760:825, 620:978] = (30, 220, 245)
        self._draw_corner_marks(frame, "球场")
        task._executor.frame = task._tick_frame = frame
        self.assertTrue(task.handle_winter_outing_pick(texts))
        self.assertTrue(any(a[0] == "click" and a[1] > 1200 for a in task.actions))
        self.assertFalse(any(a[0] == "click_box" for a in task.actions))

        # 选中目标营舍且预选变黄 → 点「预选」按钮
        task.actions.clear()
        frame = np.full((900, 1600, 3), 40, dtype=np.uint8)
        frame[760:825, 620:978] = (30, 220, 245)
        self._draw_corner_marks(frame, "营舍")
        task._executor.frame = task._tick_frame = frame
        self.assertTrue(task.handle_winter_outing_pick(texts))
        self.assertEqual(len(task.actions), 1)
        self.assertEqual(task.actions[0][0:2], ("click_box", "预选"))
        self.assertEqual(task.actions[0][2:], (796, 791))

    def test_low_temperature_selects_upgradable_card(self):
        task = self._task("扭蛋流")
        texts = self._texts()
        # 把温度改成严寒 -23℃ → 温度不够 → 球场/餐车能升 → 左起球场
        for t in texts:
            if t.name == "-2℃":
                t.name = "-23℃"
            elif t.name == "寒冷":
                t.name = "严寒"
        task.handle_winter_outing_pick(texts)  # 头一拍淡入
        task.actions.clear()
        task.handle_winter_outing_pick(texts)
        self.assertEqual(task.actions[0][0], "click")
        self.assertAlmostEqual(task.actions[0][1] / 1600, 0.187, places=2)

    def test_claims_page_before_match_result_and_hub(self):
        from tools.check_handlers import DryRunTask
        from src.tasks.training import pages as page_registry
        from src.tasks.training.handlers import HANDLERS

        frame = np.full((900, 1600, 3), 40, dtype=np.uint8)
        frame[760:825, 620:978] = (30, 220, 245)   # 最容易误判成 match_result 的状态
        texts = self._texts()
        self._draw_corner_marks(frame, "营舍")
        t = DryRunTask(frame, texts)
        page, candidates = page_registry.classify_page(t, texts)
        self.assertEqual(page, "winter_outing_pick", candidates)

        hits = []
        for h in HANDLERS:
            probe = DryRunTask(frame, texts)
            probe._style = "扭蛋流"
            if h(probe, texts):
                hits.append(h.__name__)
        self.assertTrue(hits)
        self.assertEqual(hits[0], "handle_winter_outing_pick")


class WinterProbeRetryTest(unittest.TestCase):
    """雪原科目页：首拍复用坐标 + 未取到数字的候选统一回头补 1 次。"""

    def _texts(self, selected="投射", garbled=None):
        """雪原科目页 OCR：selected 在选中位左移，其余在未选中位。"""
        rows = [("投射", 173, 1286, 1382),
                ("弹跳", 281, 1293, 1389),
                ("防守", 391, 1285, 1382),
                ("体能", 500, 1279, 1373),
                ("运控", 608, 1254, 1353),
                ("意识", 721, 1227, 1321)]
        out = [Box(1141, 108, 139, 43, name="失败率0%", confidence=1.0),
               Box(98, 247, 150, 50, name="球场 Lv.6", confidence=1.0),
               Box(100, 358, 146, 47, name="餐车Lv.5", confidence=1.0),
               Box(103, 470, 144, 47, name="营舍Lv.9", confidence=1.0)]
        for name, y, sx, ux in rows:
            label = (garbled or {}).get(name, name)
            x = sx if name == selected else ux
            out.append(Box(x, y, 88, 48, name=label, confidence=0.95))
        sel_y = next(y for n, y, _sx, _ux in rows if n == selected)
        out.append(Box(1486, sel_y - 10, 96, 62, name="决定", confidence=0.99))
        # 底部面板六行 + 精力，供 analyze_preview / analyze_winter_subject 消费
        for n, yy in (("投射", 694), ("体能", 693), ("弹跳", 758), ("防守", 755),
                      ("运控", 822), ("意识", 824)):
            out.append(Box(183, yy, 75, 43, name=n, confidence=0.99))
            out.append(Box(326, yy - 2, 160, 43, name="1200/+12", confidence=0.99))
        out.append(Box(386, 17, 100, 39, name="79/130", confidence=1.0))
        return out

    def _parser_task(self):
        from src.tasks.training.parsers import TrainingParsersMixin
        from src.tasks.BaseGirlsTask import BaseGirlsTask

        class Parser(TrainingParsersMixin):
            width, height = 1600, 900
            texts_in_region = BaseGirlsTask.texts_in_region
            match_text = staticmethod(BaseGirlsTask.match_text)

            def __init__(self):
                self.frame = np.ones((900, 1600, 3), dtype=np.uint8)
                self.evidence = FakeEvidence()
                self.logs = []
                self.clicked = []
                self.ocr_queue = []
                self.next_frame_calls = 0
                self.info = {}

            def log_debug(self, msg, **kw):
                self.logs.append(str(msg))

            log_info = log_warning = log_debug

            def _ocr_region(self, region_name=None, box=None):
                if self.ocr_queue:
                    return self.ocr_queue.pop(0)
                return []

            def next_frame(self):
                self.next_frame_calls += 1
                return self.frame

            def click_box(self, b, **kw):
                self.clicked.append((b.name, int(b.x + b.width / 2),
                                     int(b.y + b.height / 2)))

        task = Parser()
        # 关掉解析器内部重 OCR 的外部依赖，聚焦选中确认与返回值逻辑
        task.read_winter_panel = lambda t: {
            n: {"plus": 12, "minus": 0, "net": 12}
            for n in ("投射", "体能", "弹跳", "防守", "运控", "意识")}
        task.read_winter_buildings = lambda t: {}
        task.read_winter_temperature = lambda t: {"value": -20, "label": "严寒"}
        task.analyze_preview = lambda t, subject=None: dict(
            names=[], mates=1, manager=0, equip=0, full=0, gold=0,
            crit=False, color=0, manager_crit=0)
        task.preview_stamina = lambda t: 79
        task.read_fail_rate = lambda t, subject=None: 0
        task.dump_subject_frame = lambda *a, **kw: None
        task.dump_panel_crop = lambda *a, **kw: None
        return task

    def test_first_probe_uses_initial_box_without_extra_locate_frame(self):
        """传了首拍 box 时不先抓帧定位：点 1 次、只抓 1 次预览帧即返回数据。"""
        task = self._parser_task()
        task.ocr_queue = [self._texts("防守")]
        box = Box(1382, 391, 88, 48, name="防守")
        r = task.probe_subject("防守", box=box, cached_icons={})
        self.assertIsNotNone(r)
        self.assertEqual(task.clicked, [("防守", 1426, 415)])
        self.assertEqual(task.next_frame_calls, 1, "只该抓点击后那一帧预览")

    def test_first_click_swallowed_returns_none_without_retry_inside(self):
        """第一下被吞（仍选中投射，防守未左移）→ 返回 None，不在 probe 内部连点第 2 次。"""
        task = self._parser_task()
        task.ocr_queue = [self._texts("投射")]
        box = Box(1382, 391, 88, 48, name="防守")
        r = task.probe_subject("防守", box=box, cached_icons={})
        self.assertIsNone(r)
        self.assertEqual(len(task.clicked), 1, "没点中绝不能自动补点，防双击开练")

    def test_garbled_selected_label_still_confirmed_by_shift(self):
        """选中标签被 OCR 读成「防寺」：靠左移确认已选中，不误判没切过去。"""
        task = self._parser_task()
        task.ocr_queue = [self._texts("防守", garbled={"防守": "防寺"})]
        r = task.probe_subject("防守", box=Box(1382, 391, 88, 48, name="防守"),
                               cached_icons={})
        self.assertIsNotNone(r, "花字标签已左移，不应误判未选中")

    def test_handler_collects_missing_then_retries_once_after_pass(self):
        """第一轮缺「防守」的数字 → 第一轮结束后统一回头补 1 次拿到并参与打分。"""
        from tests.test_training_rules import FakeTask

        texts = self._texts("投射")
        task = FakeTask(texts, config={"失败率上限(%)": 50})
        task.is_winter_subject_page = lambda t: True
        task.read_winter_icons = lambda t: {
            "防守": {"color": "green", "building": "球场"},
            "体能": {"color": "yellow", "building": "餐车"}}
        task.has_gold_border = lambda *a, **k: False
        task.has_crit_border = lambda *a, **k: False
        task.analyze_preview = lambda t, subject=None: dict(
            names=[], mates=1, manager=0, equip=0, full=0, gold=0,
            crit=False, color=0, manager_crit=0)
        task.preview_stamina = lambda t: 90
        task.read_attribute_values = lambda t: {}
        task.stamina_gate_day = lambda t: False
        task.find_subject_box = lambda name: next(
            (b for b in texts if b.name == name), None)
        task.analyze_winter_subject = lambda texts, subject, icons=None: dict(
            winter=True,
            winter_materials={"球场": 20 if subject == "防守" else 1},
            winter_buildings={},
            winter_temp={"label": "温暖", "value": -10},
            winter_week=6, winter_day="一", winter_attr_net=20)

        calls = []

        def fake_probe(name, box=None, cached_icons=None, retry=False):
            calls.append((name, retry))
            if name == "防守" and not retry:
                return None      # 第一轮第一下被吞
            if name == "投射":
                return dict(names=[], mates=0, manager=0, equip=0, full=0,
                            gold=0, crit=False, color=0, manager_crit=0,
                            after=90, fail=0, winter=True,
                            winter_materials={"球场": 2}, winter_buildings={},
                            winter_temp={"label": "温暖", "value": -10},
                            winter_week=6, winter_day="一", winter_attr_net=2)
            return dict(names=[], mates=1, manager=0, equip=0, full=0, gold=0,
                        crit=False, color=0, manager_crit=0, after=85, fail=0,
                        winter=True, winter_materials={"球场": 20},
                        winter_buildings={},
                        winter_temp={"label": "温暖", "value": -10},
                        winter_week=6, winter_day="一", winter_attr_net=20)

        task.probe_subject = fake_probe
        task.click_button = lambda name, **kw: task.actions.append(
            ("button", name)) or True

        self.assertTrue(task.handle_subject_select(texts))
        defense_calls = [r for n, r in calls if n == "防守"]
        self.assertEqual(defense_calls, [False, True],
                         "缺数字的候选应在第一轮后补 1 次（retry=True），且只补 1 次")
        self.assertTrue(any("训练「防守」" in m for m in task.logs), task.logs)

    def test_retry_still_missing_is_excluded_from_scoring(self):
        """补点后仍没取到数字 → 最多点 2 次、不进入打分池，绝不拿投射数据冒充。"""
        from tests.test_training_rules import FakeTask

        texts = self._texts("投射")
        task = FakeTask(texts, config={"失败率上限(%)": 50})
        task.is_winter_subject_page = lambda t: True
        task.read_winter_icons = lambda t: {
            "防守": {"color": "green", "building": "球场"},
            "体能": {"color": "yellow", "building": "餐车"}}
        task.has_gold_border = lambda *a, **k: False
        task.has_crit_border = lambda *a, **k: False
        task.analyze_preview = lambda t, subject=None: dict(
            names=[], mates=1, manager=0, equip=0, full=0, gold=0,
            crit=False, color=0, manager_crit=0)
        task.preview_stamina = lambda t: 90
        task.read_attribute_values = lambda t: {}
        task.stamina_gate_day = lambda t: False
        task.analyze_winter_subject = lambda texts, subject, icons=None: dict(
            winter=True, winter_materials={}, winter_buildings={},
            winter_temp={"label": "温暖", "value": -10},
            winter_week=6, winter_day="一", winter_attr_net=0)

        calls = []

        def fake_probe(name, box=None, cached_icons=None, retry=False):
            calls.append((name, retry))
            if name == "防守":
                return None
            return dict(names=[], mates=1, manager=0, equip=0, full=0, gold=0,
                        crit=False, color=0, manager_crit=0, after=85, fail=0,
                        winter=True, winter_materials={"球场": 10},
                        winter_buildings={},
                        winter_temp={"label": "温暖", "value": -10},
                        winter_week=6, winter_day="一", winter_attr_net=15)

        task.probe_subject = fake_probe
        task.click_button = lambda name, **kw: task.actions.append(
            ("button", name)) or True

        self.assertTrue(task.handle_subject_select(texts))
        defense_calls = [r for n, r in calls if n == "防守"]
        self.assertEqual(defense_calls, [False, True], "最多只点 2 次")
        self.assertFalse(any("训练「防守」" in m for m in task.logs), task.logs)


if __name__ == "__main__":
    unittest.main()
