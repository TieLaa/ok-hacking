"""图鉴 catalog 增量合并工具（扭蛋 + 商品一张表）。

用法：
    python tools/codex_catalog_build.py            # 合并后写回 catalog
    python tools/codex_catalog_build.py --dry-run  # 只报告差异，不写

做三件事：
1. TSV 里有、catalog 里没有的条目 → 新增为 `layer=unassigned`（待会话识别补判据）；
2. catalog 里 `origin=inferred` 的条目出现在 TSV 里 → 打 PROMOTE 提示
   （会话核对后改成 observed；测试会拦）；
3. 已有条目保持原样（分类是人工/catalog 维护的唯一真相）。

旧图鉴板（docs/codex_board.html / tools/codex_board_build.py）已退役。
"""

import argparse
import io
import json
import os
import re
import sys

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
CATALOG = os.path.join(ROOT, "src", "tasks", "training", "strategy",
                       "codex_catalog.json")
GACHA_TSV = os.path.join(ROOT, "logs", "captures", "codex", "codex_items_gacha.tsv")
SHOP_TSV = os.path.join(ROOT, "logs", "captures", "codex", "codex_items.tsv")


def tsv_rows(path):
    rows = []
    with io.open(path, encoding="utf-8") as f:
        for line in f:
            parts = line.rstrip("\n").split("\t")
            if len(parts) == 4:
                rows.append((parts[2], parts[3]))
    return rows


def base_value(detail):
    hits = re.findall(r"基础价[^0-9]{0,6}(\d+)", detail or "")
    return int(hits[-1]) if hits else None


def new_gacha(name, detail):
    return {
        "source": "gacha", "name": name, "layer": "unassigned", "styles": [],
        "exclusive": False, "rank": 0, "attr_kind": "", "attr_target": "",
        "late": False, "target_rank": 0, "config_gate": "", "money": False,
        "week_min": 0, "base_value": base_value(detail), "origin": "observed",
        "inferred_from": "", "confidence": "", "note": "待分类",
    }


def new_shop(name, detail):
    return {
        "source": "shop", "name": name, "category": "", "layer": "unassigned",
        "styles": [], "exclusive": False, "rank": 0, "attr_kind": "",
        "attr_target": "", "base_value": base_value(detail), "origin": "observed",
        "inferred_from": "", "confidence": "", "note": "待分类",
    }


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--dry-run", action="store_true")
    args = ap.parse_args()

    with io.open(CATALOG, encoding="utf-8") as f:
        data = json.load(f)
    items = data.get("items") or []
    by_name = {i["name"]: i for i in items}

    added, promoted = [], []
    sources = [("gacha", GACHA_TSV, new_gacha), ("shop", SHOP_TSV, new_shop)]
    for kind, path, factory in sources:
        for name, detail in tsv_rows(path):
            item = by_name.get(name)
            if item is None:
                item = factory(name, detail)
                items.append(item)
                by_name[name] = item
                added.append(f"{kind}:{name}")
            elif item.get("origin") == "inferred":
                promoted.append(name)

    for line in added:
        print("NEW", line)
    for name in promoted:
        print("PROMOTE", name, "（图鉴已点亮，核对后改 origin=observed）")
    print(f"catalog {len(items)} 条（新增 {len(added)}，待核对 {len(promoted)}）")

    if args.dry_run:
        return 0
    data["items"] = items
    with io.open(CATALOG, "w", encoding="utf-8", newline="\n") as f:
        json.dump(data, f, ensure_ascii=False, indent=2)
        f.write("\n")
    print("写入", CATALOG)
    return 0


if __name__ == "__main__":
    sys.exit(main())
