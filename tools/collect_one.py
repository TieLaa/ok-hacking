"""采集当前打开的这个角色（角色详情页），写入球员名册。

整池采集见 `collect_roster.py` / `collect_ssr.py`；本脚本只采当前页的**一个**角色，
用于新卡池里的单个新角色。流程与 `collect_ssr.collect` 相同：

    详情页 → 点「训练」上方的原型图标采技能面板 → 关面板 → 基础信息 + 推荐属性 → 合并写盘

用法：
    python tools/collect_one.py            # 采集并打印，不写盘（先核对）
    python tools/collect_one.py --write    # 采集并写入 docs/roster/ssr_roster.json
"""

import argparse
import json
import os
import sys

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)

from tools.abs_mouse import find_game_hwnd  # noqa: E402
from tools.collect_roster import parse_detail  # noqa: E402
from tools.collect_ssr import (  # noqa: E402
    Screen, joined, parse_character, parse_skill_panel)
from tools._roster_json import merge_and_save  # noqa: E402


def read(screen):
    boxes, w, h = screen.boxes()
    return boxes, w, h, joined(boxes), screen.last_frame


def click_detail_tab(screen, boxes, w, h, txt, pause=0.8):
    """从「天赋」树切回「详情」页。"""
    if "升星" in txt and "天赋" in txt:
        return True
    tab = next((b for b in boxes if b["text"].strip() == "详情"), None)
    if tab is not None:
        screen.click(tab["x"] + tab["w"] / 2, tab["y"] + tab["h"] / 2, after=pause)
    else:
        screen.click(w * 0.070, h * 0.160, after=pause)   # 左侧菜单「详情」兜底
    return False


def click_icon(screen, boxes, w, h, pause=1.0):
    """点右下角「训练」按钮上方的原型头像（collect_ssr.click_icon 同款几何）。"""
    label = next((b for b in boxes if b["text"] == "训练"
                  and (b["x"] + b["w"] / 2) > w * 0.85), None)
    if label is not None:
        screen.click(label["x"] + label["w"] / 2,
                     label["y"] + label["h"] / 2 - h * 0.076, after=pause)
    else:
        screen.click(w * 0.952, h * 0.700, after=pause)


def main(argv=None):
    ap = argparse.ArgumentParser()
    ap.add_argument("--rarity", default="SSR", choices=("SSR", "SR", "R"))
    ap.add_argument("--out", default=None)
    ap.add_argument("--write", action="store_true")
    args = ap.parse_args(argv)
    out_path = args.out or os.path.join(
        ROOT, "docs", "roster", f"{args.rarity.lower()}_roster.json")

    hwnd = find_game_hwnd()
    if not hwnd:
        print("找不到游戏窗口")
        return 1
    screen = Screen(hwnd)
    try:
        boxes, w, h, txt, _ = read(screen)
        # 技能面板开着时先关掉（点面板外的空白）
        if "训练技能" in txt or "升星效果" in txt:
            screen.click(w * 0.30, h * 0.45, after=0.8)
            boxes, w, h, txt, _ = read(screen)
        for _ in range(3):
            if click_detail_tab(screen, boxes, w, h, txt):
                break
            boxes, w, h, txt, _ = read(screen)
        if not ("升星" in txt and "天赋" in txt):
            print("不在角色详情页，放弃。当前 OCR：", txt[:160])
            return 1

        # 1) 原型图标 → 技能面板（点不准就重试，3 次仍没有就失败，不硬写）
        panel = None
        for attempt in range(3):
            click_icon(screen, boxes, w, h)
            boxes, w, h, txt, frame = read(screen)
            if "训练技能" in txt or "升星效果" in txt:
                panel = parse_skill_panel(boxes, w, h, args.rarity)
                break
            print(f"技能面板没出现（{attempt + 1}/3）")
        if panel is None:
            print("采不到技能面板，放弃。当前 OCR：", txt[:160])
            return 1
        screen.click(w * 0.30, h * 0.45, after=0.8)   # 关面板

        # 2) 详情页：基础信息 + 六维 + 推荐属性
        boxes, w, h, txt, frame = read(screen)
        if not ("升星" in txt and "天赋" in txt):
            print("关面板后不在详情页，放弃。当前 OCR：", txt[:160])
            return 1
        base = parse_character(boxes, frame, w, h, args.rarity)
        detail = parse_detail(boxes, frame, w, h)

        row = {
            "name": base["name"],
            "rarity": base["rarity"],
            "position": base["position"],
            "style": base["style"],
            "stats": detail["stats"],
            "tag": base["tag"],
            "preferred": detail["preferred"],
            **panel,
        }
        print(json.dumps(row, ensure_ascii=False, indent=2))

        problems = []
        if row["name"] in ("?", ""):
            problems.append("名字没识别出来")
        if len(row["stats"]) != 6:
            problems.append(f"六维只有 {len(row['stats'])} 项")
        if row["style"] == "?":
            problems.append("风格没识别出来")
        if row["skill_name"] in ("?", "") or row["train_skill"] == "":
            problems.append("技能面板没采全")
        if problems:
            print("！数据不完整，未写盘：", "；".join(problems))
            return 1

        if args.write:
            count = merge_and_save([row], out_path)
            print(f"已记录 {row['name']}（{count} 个角色）")
        else:
            print("（--write 未给，只打印不写盘）")
        return 0
    finally:
        screen.close()


if __name__ == "__main__":
    sys.exit(main())
