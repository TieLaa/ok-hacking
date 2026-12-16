"""属性取向：一整局「练什么」的统一判断（纯函数，无状态）。

用户 2026-11-13 确认的最终口径：

  1. **位置优先属性**：按队长位置补短板（`POSITION_TARGETS`）；
  2. **缺口 < 阈值**：离上限不足 `缺口排除阈值`（默认 100）→ 排除；
  3. **过减半门槛**：当前值 ≥ `属性减半门槛`（默认 1200）→ score × 0.5；
  4. **优先属性加成**：最终分 ×1.1（2026-11-16 口径，替代旧的 +0.5），
     过 0.5 折扣时一起打折。

分工：
- 阈值从 `strategy/params.json` 的 `attributes` 段读（`soft_cap` / `gap_limit`），本模块只接收参数；
- 本模块不读帧、不碰 self —— 单测可以脱离游戏跑。
"""

from src.tasks.training import codex
from src.tasks.ui import labels

# 六维科目名的唯一来源在 labels（那是「界面上的文字」的家）。
# 监控页的显示顺序不一样（`MonitorTab.ATTR_PANEL_ORDER`），别合并。

# 位置 → 优先属性（用户 2026-11-13 确认；来源：多篇攻略交叉，见 docs/RULES.md）
POSITION_TARGETS = {
    "控卫": ("运控",),
    "分卫": ("运控", "防守"),
    "小前": ("弹跳", "运控"),
    "大前": ("弹跳", "防守"),
    "中锋": ("弹跳", "防守"),
}

# 当前值读不到时的垫底值（与旧 subject_rank 一致：不能靠「读不到」白捡便宜）
UNKNOWN_VALUE = 10 ** 6

# 默认阈值（调用方不传时用它；正常路径由调用方从 params.attributes 传入）
DEFAULT_SOFT_CAP = 1200
DEFAULT_GAP_LIMIT = 100


def priority_attrs(position):
    """位置 → 优先属性集合；查不到返回空集。"""
    return set(POSITION_TARGETS.get(position or "", ()))


def item_attr_target(name):
    """商品/卡片名加哪一项：

    - `ALL` = 全属性；
    - `PREFERRED` = 「两个推荐属性」（不指定具体属性）；
    - `CASH` = 纯零用钱卡（不涨六维）；
    - 属性名 = 专项；
    - None = 认不出。

    用户 2026-11-13：属性类内部顺序 **优先专项 > 推荐属性/专属 > 其他**；
    用户 2026-12-09：**全属性排到其他专项之后、随机效果之前**
    （商店在多档之间多一层「奇妙秘籍」，见 `places/shop.py`）。
    用户 2026-11-14：**增加零用钱的卡最高优先**（商店流/扭蛋流/小游戏流
    都要零用钱买牛奶/秘籍），所以单独给 `CASH` 一档，排在所有属性之前。

    商店（`places/shop.py`）和扭蛋（`places/street.py`）共用这一份分类，
    不再各写一套「认不认得出推荐属性」。

    2026-12-14 起优先读 `codex_catalog.json` 的 `attr_target`（唯一判据）；
    catalog 未收录的名字才走下面的名字/效果兜底。
    """
    name = name or ""
    item = codex.lookup(name)
    if item is not None:
        return item.get("attr_target") or None
    if "全能" in name or "全属性" in name:
        return "ALL"
    if "推荐属性" in name:
        return "PREFERRED"
    if is_money_card(name):
        return "CASH"
    for attr in labels.TRAINING_SUBJECTS:
        if attr in name:
            return attr
    return None


def effect_attr_target(effect):
    """**效果文本** → 属性类别（卡名认不出时的兜底）。

    2026-11-14：卡名里没有六维属性名，不代表这张卡不是属性卡 ——
    「延迟满足」的效果是「5天后，全队成员获得全属性+13」，实际是全属性卡
    （六项各 +13 = 78 点），但卡名认不出来 → 被归进「其他专项」，
    同品质里输给优先专项卡。

    这里只认**全属性**这一种（用户 2026-11-14：「那排 0 号可以」）：
    效果文本含「全属性 / 所有属性 / 全体」→ 按 `ALL` 处理。
    其它情况返回 None（不猜）。
    """
    text = (effect or "").replace(" ", "")
    if not text:
        return None
    if any(k in text for k in ("全属性", "所有属性", "全体")):
        return "ALL"
    return None


# 增加零用钱的卡名（2026-11-14 实跑）：
#   额外零用钱+  → 「接下来每个周六开始前，获得80零用钱。」
#   额外零用钱++ → 「获得110零用钱。」
#   超前消费     → 「立刻获取300零用钱。所有打工的基础零用钱-60。」
# 「超可消费」是同一族（OCR 变体）。
EXTRA_ALLOWANCE_NAME = "额外零用钱"
MONEY_CARD_NAMES = (EXTRA_ALLOWANCE_NAME, "超前消费", "超可消费")


def is_extra_allowance(name):
    """是不是每周六发钱的「额外零用钱」系列（不含超前消费）。

    2026-12-16 用户口径：蓝卡品质白名单只给这一族开例外（零用钱卡最高优先）；
    超前消费是立刻拿钱、打工收入打折，不在此列。
    """
    return EXTRA_ALLOWANCE_NAME in (name or "")


def extra_allowance_tier(name):
    """「额外零用钱」档位：0=无印(蓝/40)、1=+(紫/80)、2=++(金/110)；

    不是这一族返回 None。周数回本门槛按档位判「增强版」（tier > 0）。
    """
    if not is_extra_allowance(name):
        return None
    return (name or "").count("+")


def is_money_card(name):
    """这张卡/商品是不是「增加零用钱」的（不涨六维）。

    只认卡名（catalog 的 `money` 字段是唯一判据；未收录时按名字兜底）。
    """
    name = name or ""
    m = codex.money(name)
    if m is not None:
        return m
    return any(k in name for k in MONEY_CARD_NAMES)


# ---------- 随机效果商品/卡（2026-11-14 用户口径） ----------
#
# 「偶然饮料」的效果是**随机一个属性+N** —— 加哪个属性不确定，
# 期望值只有 N/6，比确定属性的 N 差得多，而且可能加到不需要的属性上。
# 「专属饮料」（两个推荐属性+N）是**确定的**（队长的两个推荐属性），
# 不算随机，保持原有档位。
#
# 商店（`places/shop.py`）和扭蛋（`places/street.py`）共用这一份判据。
RANDOM_EFFECT_NAMES = ("偶然", "随机")


def is_random_effect(name):
    """这个商品/卡的效果是不是随机的（期望值打折）？

    只认**名字**里的「偶然 / 随机」——效果文本会混在别的说明里，
    按效果判容易误伤。catalog 收录的名字以 `attr_kind == "random"` 为准。
    """
    name = name or ""
    item = codex.lookup(name)
    if item is not None:
        return item.get("attr_kind") == "random"
    return any(k in name for k in RANDOM_EFFECT_NAMES)


# ---------- 流派专属卡（2026-12-14 群友口径，catalog 为准） ----------
#
# 判据在 `codex_catalog.json`：`layer=style` + `styles` + `exclusive`。
#   - 训练流独占：器材暴击 / 器材熟练度 / 训练增强（探卡池和正常模式都买）；
#   - 小游戏流独占：小游戏强化；
#   - 必定成功 / 熟练度暴涨 / 升级包：layer=never（所有流派都不买）。
# 这里不再写卡名表；catalog 未收录的卡返回 None（由调用方按未知卡处理）。


def card_style_target(name, effect=None):
    """这张卡属于哪个流派？返回 styles 的第一个，非流派卡/未收录返回 None。

    `effect` 参数保留只为兼容旧调用点；判据已经全部在 catalog。
    """
    item = codex.lookup(name)
    if not item or item.get("layer") != "style":
        return None
    styles = item.get("styles") or []
    return styles[0] if styles else None


def is_other_style_card(name, effect, style):
    """这张卡是不是「别的流派独占」？是 → 本流派跳过（不买）。

    只看 catalog 的 `exclusive`：非独占的流派卡（优先但不独占）不算别家专属。
    """
    item = codex.lookup(name)
    if not item or not item.get("exclusive"):
        return False
    styles = item.get("styles") or []
    return bool(styles) and (style or "") not in styles


def subject_priority(score, value=None, cap=None, y=0,
                     soft_cap=DEFAULT_SOFT_CAP, gap_limit=DEFAULT_GAP_LIMIT):
    """科目排序键（越大越优先）；返回 None = 排除。

      - 缺口（上限−当前值）< `gap_limit` → 排除：接近上限，继续练会溢出；
      - 当前值 ≥ `soft_cap` → score × 0.5：超过门槛收益减半；
      - 其余按 score → 当前值低 → 屏幕靠上。

    上限或当前值读不到时，对应的判断跳过（读不到就不拦）。
    """
    if cap is not None and value is not None and cap - value < gap_limit:
        return None
    if value is not None and value >= soft_cap:
        score *= 0.5
    v = value if value is not None else UNKNOWN_VALUE
    return (score, -v, -y)
