"""图鉴分类判据的唯一读取入口（扭蛋 + 商品一张表）。

数据文件：`strategy/codex_catalog.json`（分类的唯一真相）。
- 字段由会话识别后写进 catalog，不再在业务代码里另写一份分类表；
- 运行时未命中的卡/商品走 `note_unknown_codex`（监控「最近事件」+ 截图存证）；
- 官方新增商品/扭蛋时：先抓 TSV，`tools/codex_catalog_build.py` 做增量合并，
  新条目进 `unassigned`，再由会话识别补 layer / styles / 等字段。
"""

import json
import os

from src.tasks.ui import labels
from src.tasks.training import season

_HERE = os.path.dirname(os.path.abspath(__file__))
_PATH = os.path.join(_HERE, "strategy", "codex_catalog.json")

_data = None
_by_name = None
_shop_windows = None
_season = season.DEFAULT

# 商品名 OCR 纠错：PP-OCRv6 把「特调」读成「持调」（logs/1216-134747、1216-200222），
# 以及长名「特调专属饮料++」两端截断时读成「寺调专属饮料+」（2026-12-20 第7周实拍）。
# 「持调 / 寺调」不是词表里的商品词，在查询入口统一纠正，所有分类/商店判据共用。
_OCR_NAME_FIXES = (
    ("持调", "特调"), ("寺调", "特调"), ("待调专原饮", "特调专属饮料"),
    ("寺妙", "奇妙"),
    # 2027-01-01 用户口径：存证 1224-122856 卡名被常客气泡遮住读成「精力料」，
    # 右侧详情标题是「精力饮料」（精力+20）；按误读纠正，不当新商品。
    ("精力料", "精力饮料"),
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


def _fix_name(s):
    for wrong, right in _OCR_NAME_FIXES:
        s = s.replace(wrong, right)
    return s


def _load():
    global _data, _by_name, _shop_windows
    if _by_name is None:
        items = []
        # 2026-12-30：按「训练代码」选清单 —— 雪原越冬 = 新赛季清单优先 + 旧清单
        # 只读兜底；东部大师 = 只用冬季前的旧清单。
        paths = ((*_winter_paths(), _PATH) if _season == season.WINTER
                 else (_PATH,))
        for path in paths:
            items.extend(_read(path))
        _data = {"items": items}
        _by_name = {}
        for item in items:
            name = item.get("name")
            if name and name not in _by_name:
                _by_name[name] = item
        # 商店滚动/裁切会把 7~8 字商品名截成 6 字片段，或把边缘左右结构字
        # 吃掉半边（弹→单、特→寺）：长名先建 6 字窗口索引，查询时滑窗 +
        # 1 字容错。只收 source=shop，避免扭蛋长名混入。
        _shop_windows = {}
        for item in _by_name.values():
            name = item.get("name") or ""
            if item.get("source") != "shop" or len(name) not in (7, 8):
                continue
            for i in range(len(name) - 5):
                window = name[i:i + 6]
                bucket = _shop_windows.setdefault(window, [])
                if item not in bucket:
                    bucket.append(item)


def reload():
    """测试/调试用：丢掉缓存，下次读取重新加载。"""
    global _data, _by_name, _shop_windows
    _data = None
    _by_name = None
    _shop_windows = None


def set_season(value):
    """切换图鉴清单对应的训练代码（东部大师只读旧清单 / 雪原越冬读冬+旧）。"""
    global _season
    value = value if value in season.OPTIONS else season.DEFAULT
    if value == _season:
        return
    _season = value
    reload()


def active_season():
    return _season


def _shop_fragment_candidates(s):
    """把滚动截断/半边字的商店名片段匹配到图鉴条目（精确窗口优先，再 1 字容错）。"""
    _load()
    if len(s) < 6 or not _shop_windows:
        return []
    subs = [s[i:i + 6] for i in range(len(s) - 5)]
    hits = []
    for sub in subs:
        hits.extend(_shop_windows.get(sub, ()))
    if not hits:
        for sub in subs:
            for window, bucket in _shop_windows.items():
                if labels.name_matches_loose(sub, window):
                    hits.extend(bucket)
    by_name = {}
    for item in hits:
        name = item.get("name")
        if name:
            by_name[name] = item
    return [by_name[name] for name in sorted(by_name)]


def shop_candidates(name):
    """返回该名字可能对应的商店图鉴条目（精确/OCR 纠错优先，其次窗口片段）。"""
    _load()
    s = (name or "").strip()
    fixed = _fix_name(s)
    for key in (s, fixed):
        item = _by_name.get(key)
        if item is not None:
            return [item]
    return _shop_fragment_candidates(fixed)


def lookup(name):
    """按卡名/商品名查一条；查不到返回 None。

    只认精确名和 `_OCR_NAME_FIXES`（按单个商品枚举的纠错）。
    2026-12-25 用户口径：不再做不按商品枚举的通用兜底（末尾「音」→ +、
    7/8 字长名窗口容错）——认不出就交给右侧详情面板二次确认
    （`read_shop_details` 点卡读大字标题/效果，再用标题精确归一）。
    """
    _load()
    s = (name or "").strip()
    item = _by_name.get(s)
    if item is not None:
        return item
    fixed = _fix_name(s)
    return _by_name.get(fixed)


def known(name):
    return lookup(name) is not None


def is_free(name):
    """图鉴登记为常客福利 0 元免费赠品的商品（卡片可能不显示价格）。"""
    item = lookup(name)
    return bool(item and item.get("free"))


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
