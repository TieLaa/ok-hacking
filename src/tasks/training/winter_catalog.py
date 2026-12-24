"""雪原越冬合训（winter）赛季的商店 / 扭蛋清单。

2026-12-24 用户口径：新赛季的商品和扭蛋全部重认，旧 `codex_catalog.json`
退为只读兜底；新清单文件名带 `winter` 以区分。
"""

import json
import os

_HERE = os.path.dirname(os.path.abspath(__file__))
PATHS = {
    "shop": os.path.join(_HERE, "strategy", "winter_shop_catalog.json"),
    "gacha": os.path.join(_HERE, "strategy", "winter_gacha_catalog.json"),
}


def load(source):
    """读一份 winter 清单；缺失/损坏返回空列表。"""
    from src.tasks.training import codex
    return list(codex.load_file(PATHS[source]))


def add_pending(source, item):
    """把推理结果写入 winter 清单，标记待审查；返回写好的条目。"""
    if source not in PATHS:
        raise ValueError(f"未知来源: {source}")
    path = PATHS[source]
    data = {"season": "winter", "source": source, "items": []}
    if os.path.exists(path):
        try:
            with open(path, encoding="utf-8") as f:
                data = json.load(f)
        except (OSError, ValueError):
            data = {"season": "winter", "source": source, "items": []}
    items = data.setdefault("items", [])
    name = item.get("name")
    if not name:
        raise ValueError("item 缺 name")
    entry = dict(item)
    entry["name"] = name
    entry["season"] = "winter"
    entry["source"] = source
    entry["review"] = entry.get("review") or "pending_review"
    entry.setdefault("origin", "inferred")
    for i, old in enumerate(items):
        if old.get("name") == name:
            items[i] = entry
            break
    else:
        items.append(entry)
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, "w", encoding="utf-8", newline="\n") as f:
        json.dump(data, f, ensure_ascii=False, indent=2)
        f.write("\n")
    from src.tasks.training import codex
    codex.reload()
    return entry
