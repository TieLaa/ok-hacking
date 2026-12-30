"""监控页布局迁移：老用户手里的 configs/monitor_layout.json 要跟着默认布局升级。

2026-12-04：v0.2.12 把「商店」卡换成赛事卡，但布局文件只在自己不存在时才写默认，
已经落盘的 v2 布局永远不会变 → 老用户升级后监控页还是旧卡片。
"""

import copy
import unittest

from src.ui.MonitorTab import DEFAULT_LAYOUT, MonitorTab


def _section(layout, kind):
    return next(s for s in layout["sections"] if s.get("type") == kind)


def _side_cards(layout, side):
    split = _section(layout, "split")
    return next(s for s in split[side] if s.get("type") == "cards")


def _flat_cards(items, version, hero_height=204):
    return {
        "version": version,
        "sections": [
            {"type": "captain", "height": 54},
            {"type": "cards", "height": 160, "items": items},
            {"type": "hero", "height": hero_height},
            {"type": "timeline", "title": "最近事件"},
        ],
    }


class MonitorLayoutMigration(unittest.TestCase):
    def test_v2_drops_shop_card_and_keeps_hand_added(self):
        """v2 → v8：商店卡换成赛事卡，手工加的卡片项保留，默认布局不被就地改。"""
        snapshot = copy.deepcopy(DEFAULT_LAYOUT)
        layout = _flat_cards([
            {"id": "prep", "title": "准备页模式", "options": ["自动选择"]},
            {"id": "shop", "title": "商店",
             "rows": [["今日已逛", "{shop_today}"]]},
            {"id": "mine", "title": "手工卡", "rows": [["a", "b"]]},
        ], version=2)
        _section(layout, "captain")["show_quick_match"] = True

        data, changed = MonitorTab._migrate_layout(layout)

        self.assertTrue(changed)
        self.assertEqual(data["version"], DEFAULT_LAYOUT["version"])
        items = _side_cards(data, "left")["items"]
        self.assertEqual([i["id"] for i in items], ["prep", "race", "mine"])
        self.assertEqual(items[1].get("title"), "增强功能")
        self.assertEqual([c["action"] for c in items[1]["controls"]],
                         ["auto_save", "national_cup", "trial"])
        self.assertEqual([i["id"] for i in _side_cards(data, "right")["items"]],
                         ["recent"])
        self.assertNotIn("show_quick_match", _section(data, "captain"))
        self.assertEqual(DEFAULT_LAYOUT, snapshot)

    def test_v1_gets_prep_card_and_collapses_into_split(self):
        """v1 → v8：插准备页卡、删「连接」栏、时间线改名，最后收进左右分栏。"""
        layout = {
            "version": 1,
            "sections": [
                {"type": "connection", "height": 54},
                {"type": "cards", "height": 126, "items": [
                    {"id": "risk", "title": "风险"},
                    {"id": "shop", "title": "商店"},
                ]},
                {"type": "hero", "height": 204},
                {"type": "timeline", "title": "最近动作"},
            ],
        }

        data, changed = MonitorTab._migrate_layout(layout)

        self.assertTrue(changed)
        self.assertEqual(data["version"], DEFAULT_LAYOUT["version"])
        self.assertEqual([s["type"] for s in data["sections"]],
                         ["split", "timeline"])
        self.assertEqual([i["id"] for i in _side_cards(data, "left")["items"]],
                         ["prep", "race"])
        self.assertEqual([i["id"] for i in _side_cards(data, "right")["items"]],
                         ["recent"])
        self.assertEqual(_section(data, "timeline")["title"], "最近事件")

    def test_v5_today_card_becomes_recent(self):
        """v5 → v6：「今日计划」卡换成「最近训练」，位置不变、手工卡保留。"""
        layout = _flat_cards([
            {"id": "prep", "title": "准备页模式", "options": ["自动选择"]},
            {"id": "today", "title": "今日计划", "rows": [["a", "b"]]},
            {"id": "race", "controls": []},
            {"id": "mine", "title": "手工卡"},
        ], version=5)

        data, changed = MonitorTab._migrate_layout(layout)

        self.assertTrue(changed)
        self.assertEqual([i["id"] for i in _side_cards(data, "left")["items"]],
                         ["prep", "race", "mine"])
        self.assertEqual([i["id"] for i in _side_cards(data, "right")["items"]],
                         ["recent"])

    def test_v6_cards_split_and_hero_shrinks(self):
        """v6 → v7：最近训练移到右列，hero 缩到 184，旧 stats 键去掉。"""
        layout = _flat_cards([
            {"id": "prep", "title": "准备页模式", "options": ["自动选择"]},
            {"id": "recent", "title": "最近训练"},
            {"id": "race", "controls": []},
        ], version=6)
        _section(layout, "hero")["stats"] = [{"label": "精力"}]

        data, changed = MonitorTab._migrate_layout(layout)

        self.assertTrue(changed)
        split = _section(data, "split")
        self.assertEqual([i["id"] for i in _side_cards(data, "left")["items"]],
                         ["prep", "race"])
        self.assertEqual([i["id"] for i in _side_cards(data, "right")["items"]],
                         ["recent"])
        hero = next(s for s in split["left"] if s.get("type") == "hero")
        self.assertEqual(hero["height"], 184)
        self.assertNotIn("stats", hero)

    def test_v8_drops_preset_mode(self):
        """v8 → v9 → v12：准备卡改名「准备与扭蛋」，旧 options 键被 v12 清掉。"""
        layout = copy.deepcopy(DEFAULT_LAYOUT)
        layout["version"] = 8
        prep_card = next(i for i in _side_cards(layout, "left")["items"]
                         if i["id"] == "prep")
        prep_card["title"] = "准备页模式"
        prep_card["options"] = ["自动选择", "半自动", "预配置"]

        data, changed = MonitorTab._migrate_layout(layout)

        self.assertTrue(changed)
        migrated = next(i for i in _side_cards(data, "left")["items"]
                        if i["id"] == "prep")
        self.assertEqual(migrated["title"], "准备与扭蛋")
        self.assertNotIn("options", migrated)

    def test_v11_drops_prep_options(self):
        """v11 → v12：懒鬼开关 + 训练代码下拉替代模式单选，旧 options 清掉。"""
        layout = copy.deepcopy(DEFAULT_LAYOUT)
        layout["version"] = 11
        prep_card = next(i for i in _side_cards(layout, "left")["items"]
                         if i["id"] == "prep")
        prep_card["options"] = ["自动选择", "半自动"]

        data, changed = MonitorTab._migrate_layout(layout)

        self.assertTrue(changed)
        migrated = next(i for i in _side_cards(data, "left")["items"]
                        if i["id"] == "prep")
        self.assertNotIn("options", migrated)

    def test_v9_renames_trial_button(self):
        """v9 → v10：赛事卡【试炼赛】按钮改名【满星通关】。"""
        layout = copy.deepcopy(DEFAULT_LAYOUT)
        layout["version"] = 9
        race = next(i for i in _side_cards(layout, "left")["items"]
                    if i["id"] == "race")
        next(c for c in race["controls"] if c["action"] == "trial")["label"] = "试炼赛"

        data, changed = MonitorTab._migrate_layout(layout)

        self.assertTrue(changed)
        race = next(i for i in _side_cards(data, "left")["items"]
                    if i["id"] == "race")
        trial = next(c for c in race["controls"] if c["action"] == "trial")
        self.assertEqual(trial["label"], "满星通关")

    def test_v10_drops_captain_labels(self):
        """v10 → v11：第一栏去掉文字标签 label / hint（两个下拉保留）。"""
        layout = copy.deepcopy(DEFAULT_LAYOUT)
        layout["version"] = 10
        captain = _section(layout, "captain")
        captain["label"] = "指定队长"
        captain["hint"] = "勾选 = 开局自动选这个人"

        data, changed = MonitorTab._migrate_layout(layout)

        self.assertTrue(changed)
        captain = _section(data, "captain")
        self.assertNotIn("label", captain)
        self.assertNotIn("hint", captain)

    def test_current_version_untouched(self):
        """已经是当前版本：原样返回，不重写文件。"""
        layout = copy.deepcopy(DEFAULT_LAYOUT)

        data, changed = MonitorTab._migrate_layout(layout)

        self.assertFalse(changed)
        self.assertIs(data, layout)

    def test_bad_input_untouched(self):
        """坏数据（不是字典）不炸，也不改。"""
        data, changed = MonitorTab._migrate_layout(["not a layout"])

        self.assertFalse(changed)
        self.assertEqual(data, ["not a layout"])


if __name__ == "__main__":
    unittest.main()
