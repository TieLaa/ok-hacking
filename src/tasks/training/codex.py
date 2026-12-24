"""图鉴分类判据的唯一读取入口（扭蛋 + 商品一张表）。

数据文件：`strategy/codex_catalog.json`（分类的唯一真相）。
- 字段由会话识别后写进 catalog，不再在业务代码里另写一份分类表；
- 运行时未命中的卡/商品走 `note_unknown_codex`（监控「最近事件」+ 截图存证）；
- 官方新增商品/扭蛋时：先抓 TSV，`tools/codex_catalog_build.py` 做增量合并，
  新条目进 `unassigned`，再由会话识别补 layer / styles / 等字段。
"""

import json
import os

_HERE = os.path.dirname(os.path.abspath(__file__))
_PATH = os.path.join(_HERE, "strategy", "codex_catalog.json")

_data = None
_by_name = None

# 商品名 OCR 纠错：PP-OCRv6 把「特调」读成「持调」（logs/1216-134747、1216-200222），
# 以及长名「特调专属饮料++」两端截断时读成「寺调专属饮料+」（2026-12-20 第7周实拍）。
# 「持调 / 寺调」不是词表里的商品词，在查询入口统一纠正，所有分类/商店判据共用。
_OCR_NAME_FIXES = (
    ("持调", "特调"), ("寺调", "特调"), ("待调专原饮", "特调专属饮料"),
    ("寺妙", "奇妙"), ("招牌三明治", "自选三明治"),
)


def _read(path):
    try:
        with open(path, encoding="utf-8") as f:
            rows = json.load(f)
        return list(rows if isinstance(rows, list) else rows.get("items") or [])
    except (OSError, ValueError):
        return []


def _winter_paths():
    here = os.path.dirname(os.path.abspath(__file__))
    return (os.path.join(here, "strategy", "winter_shop_catalog.json"),
            os.path.join(here, "strategy", "winter_gacha_catalog.json"))


def load_file(path):
    """读任意清单文件，统一成 list（给 winter_catalog 用）。"""
    return _read(path)


def _load():
    global _data, _by_name
    if _by_name is None:
        items = []
        # 新赛季清单优先，旧清单退为只读兜底（2026-12-24）。
        for path in (*_winter_paths(), _PATH):
            items.extend(_read(path))
        _data = {"items": items}
        _by_name = {}
        for item in items:
            name = item.get("name")
            if name and name not in _by_name:
                _by_name[name] = item


def reload():
    """测试/调试用：丢掉缓存，下次读取重新加载。"""
    global _data, _by_name
    _data = None
    _by_name = None


def lookup(name):
    """按卡名/商品名查一条；查不到返回 None。

    精确查不到时按 `_OCR_NAME_FIXES` 纠正一次 OCR 误读再查。
    """
    _load()
    s = (name or "").strip()
    item = _by_name.get(s)
    if item is not None:
        return item
    fixed = s
    for wrong, right in _OCR_NAME_FIXES:
        fixed = fixed.replace(wrong, right)
    if fixed == s:
        return None
    return _by_name.get(fixed)


def known(name):
    return lookup(name) is not None


def layer(name):
    item = lookup(name)
    return (item or {}).get("layer") or ""


def styles(name):
    item = lookup(name)
    return tuple((item or {}).get("styles") or ())


def style_rank(name, style):
    """当前流派命中流派卡时返回它的 rank（0 = 非流派卡或不命中）。"""
    item = lookup(name)
    if not item or item.get("layer") != "style":
        return 0
    if (style or "") not in (item.get("styles") or ()):
        return 0
    return int(item.get("rank") or 0)


def target_rank(name):
    item = lookup(name)
    return int((item or {}).get("target_rank") or 0)


def attr_target(name):
    item = lookup(name)
    return (item or {}).get("attr_target") or None


def attr_kind(name):
    item = lookup(name)
    return (item or {}).get("attr_kind") or ""


def is_late(name):
    item = lookup(name)
    return bool(item and item.get("late"))


def money(name):
    """True/False；catalog 未收录返回 None（由调用方走旧兜底）。"""
    item = lookup(name)
    if item is None:
        return None
    return bool(item.get("money"))


def config_gate(name):
    item = lookup(name)
    return (item or {}).get("config_gate") or ""


def category(name):
    item = lookup(name)
    return (item or {}).get("category") or ""
