"""扭蛋卡片的**字段规范**（2026-12-31 用户口径）。

主人定的规矩：**必须有字段和可选字段**——
- **必须字段**缺了 → **影响训练效果**（买错卡）→ **停下来等识别**；
- **可选字段**缺了 → 不影响决策 → **不停**，但**存证**下来等补。

「必须/可选」的划分依据是**决策依赖**：`places/street.py: gacha_candidates`
读哪些字段来决定买哪张。读不到的字段如果会让它「买错」或「买贵」，就是必须的。

## 字段清单

### 必须字段（缺 → 停下来等识别）

| 字段 | 为什么必须 | 读不到的后果 |
|---|---|---|
| `name` | 分类判据的唯一入口（`codex.lookup`） | 认不出是哪张卡 → 可能买错 |
| `price` | 买不起就不能点「确定」 | 读到 None 时旧代码会反复「选卡→确定→没反应」 |
| `quality` | 品质白名单（彩>金>紫，蓝平时不买） | 买错品质 = 白花钱 |
| `effect` | 负面判据（清空/降上限/降失败率）、恢复量、抵消说明 | 买到带真负面的卡（上限-20 / 失败率+15%） |

### 可选字段（缺 → 不停，但存证）

| 字段 | 用途 | 缺了会怎样 |
|---|---|---|
| `enhance` | 增强档位（none/normal/super） | 分不出普通增强/超增强；抵消判据失准 |
| `enhance_note` | 增强说明原文（标签框后面那句） | 判不出「抵消了什么」 |
| `temp_bonus` | 温度增益（+N，雪原赛季卡面的第二个数字） | 收益少算一截（不同量纲，不能当属性算） |
| `tier` | 卡面档位（""/「+」/「++」） | 只能靠 catalog 查表才知道是几档 |
| `mate` | 队友加成标记 | 同品质少一个比较维度 |
| `hue` / `sat` | 品质色的原始色相/饱和度 | 品质判据出问题时没法复查 |

## 增强档位

卡头右上角的斜标签（`y ≈ 0.24~0.35`）分三档（实跑日志统计）：
「超增强款」104 次 / 「增强款」225 次 / 无。**超增强是更高一档**
（和歌「扭蛋升级」还能概率超增强，属额外收益）。

**注意**：卡名里的「+」是**卡面档位**，跟增强是两回事
（冰湖冬钓=蓝60 / 冰湖冬钓+=紫80**无增强** / 冰湖冬钓++=金100**有增强**）。
"""

import re

# 必须字段（顺序 = 检查顺序）
REQUIRED_FIELDS = ("name", "price", "quality", "effect")

# 可选字段
OPTIONAL_FIELDS = ("enhance", "enhance_note", "temp_bonus", "tier",
                   "mate", "hue", "sat")

# 增强档位
ENHANCE_NONE = "none"       # 没有增强
ENHANCE_NORMAL = "normal"   # 增强款
ENHANCE_SUPER = "super"     # 超增强款

# 卡名尾部的档位（+/++）；注意这跟增强无关
_TIER_RE = re.compile(r"(?:\+\+|\+)$")


def tier_of(name):
    """卡面档位：""/「+」/「++」（从卡名尾部取）。

    「+」是**同名卡之间的档位差**（用户 2026-11-02：名字里的「+」不进分，
    品质才体现档位）。这里只是把它结构化出来，便于查表和显示。
    """
    m = _TIER_RE.search((name or "").strip())
    return m.group(0) if m else ""


def enhance_level(text):
    """卡头斜标签文字 → 增强档位（none/normal/super）。

    实跑读到的三种字样：「超增强款」「增强款↑」「增强款个」（OCR 吞字）。
    判据：先找「超增强」，再找「增强」。
    """
    s = (text or "").replace(" ", "")
    if "超增强" in s:
        return ENHANCE_SUPER
    if "增强" in s:
        return ENHANCE_NORMAL
    return ENHANCE_NONE


# 温度增益：雪原赛季卡面在属性收益后面跟一个温度数字
# （实测「+15~55+12」「+36~128+59」里的 +12/+59 是温度增益，不是属性）。
#
# **只认「区间 + 第二个 +N」这一种形状**（实跑日志里带温度增益的样本全是
# 这个形状：+15~55+12 / +36~128+59 / +24~88+17）。别的形状不猜 ——
# 「主力两项推荐属性各+52」里的 +52 是**属性**，不是温度。
_TEMP_RE = re.compile(r"\+\d+(?:~\d+)+\+(\d+)")


def temp_bonus_of(effect):
    """卡面效果文本 → 温度增益点数（没有 → None）。

    只认「属性区间 + 第二个 +N」的形状（`+15~55+12`）—— 雪原卡面的温度
    数字紧跟在属性区间后面。其它形状不猜（读不到就当没有）。
    """
    m = _TEMP_RE.search((effect or "").replace(" ", ""))
    return int(m.group(1)) if m else None


# ---------- 字段检查（主人口径：必须字段缺 → 停；可选字段缺 → 存证） ----------

def missing_required(card):
    """这张卡缺了哪些**必须字段**（空列表 = 齐全）。

    「缺」的判定：字段不在、值为 None、或值为空串。
    `price` 特殊：0 是合法值（0 元卡），不能当缺。
    """
    missing = []
    for key in REQUIRED_FIELDS:
        if key not in card:
            missing.append(key)
            continue
        val = card.get(key)
        if key == "price":
            if val is None:
                missing.append(key)
        elif val is None or (isinstance(val, str) and not val.strip()):
            missing.append(key)
    return missing


def missing_optional(card):
    """这张卡缺了哪些**可选字段**（空列表 = 齐全）。

    可选字段缺失**不停**，只是存证等补 —— 例如增强说明没渲染出来时，
    `enhance` 会是 none（读到了「没有增强」），`enhance_note` 是空串。

    「字段本来就不存在」和「字段该有却没读到」要分开：
    - `enhance="none"` = 读到了「没有增强」→ **不是缺**；
    - `enhance_note=""` 而 `enhance != "none"` = 有增强但说明没读到 → **是缺**；
    - `temp_bonus=None` = 这张卡**本来就没有**温度增益 → **不是缺**；
    - `tier=""` = 卡名尾部没有档位 → **不是缺**（本来就没有）；
    - `mate=False` / `hue` / `sat` = 读到了「没有」→ **不是缺**。

    所以只有「该有却没读到」才算缺 —— 否则每张普通卡都会误报一串缺失。
    """
    missing = []
    for key in OPTIONAL_FIELDS:
        if key not in card:
            missing.append(key)
            continue
        val = card.get(key)
        empty = val is None or (isinstance(val, str) and not val.strip())
        if not empty:
            continue
        # 「本来就没有」的三种，不算缺。
        if key == "temp_bonus" and "temp_bonus" in card:
            continue
        if key == "tier" and "tier" in card:
            continue
        if key == "enhance_note" and card.get("enhance") == ENHANCE_NONE:
            continue
        missing.append(key)
    return missing


def check_card(card):
    """一张卡的字段体检 → (缺必须字段, 缺可选字段)。

    用法：
      - 缺必须字段 → **停下来等识别**（影响买哪张卡）；
      - 缺可选字段 → **不停**，但存证等补。
    """
    return missing_required(card), missing_optional(card)
