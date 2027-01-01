"""选项页的**卡片实例化**：几何闸 + 卡片列表 + 效果分类 + 优先级选卡。

2026-12-29 用户口径（跑了几轮游戏后定的）：

1. **几何闸**：选项页 = **固定位置的两个黄色卡片**（左右并排，各自带一条效果条）。
   位置由实拍反推（主人给的参照帧 + 4 张回归图，跨 1307~1920 五种分辨率一致）：
   左卡中心 cx≈0.347、右卡 cx≈0.652、cy≈0.871、宽≈0.27w、高≈0.148h。
   旧判据（`_yellow_choice_group`：任何两个成行/成列的黄框都算选项）会把
   **状态播报页**（获得状态｜扎实训练）、**科目页属性面板**（体能｜意识）、
   **面板数字碎片**（722｜1,131）全当成选项页 —— 采集的 33 组里 28 组是误抓。

2. **效果分类**：效果文本 → 类别（技能 / 精力 / 属性 / 上限 / 状态 / 数值 / 其它）。
   「上限」并进「属性」（主人 2026-12-29 口径）。

3. **优先级**（主人 2026-12-29 拍板）：**技能 > 精力 > 属性**
   - 技能类直接选（随机比赛技能 / 获得剧本技能）；
   - 精力类看缺口：**精力+20 与技能互斥 → 直接排除**；
     精力+10 只有 **缺口（精力上限 − 当前精力）> 门槛** 才值得选，否则顺延到属性；
   - 属性类兜底。

4. **未识别复检**：动画没出来 / 进早了 → 这一拍可能认不出。
   所以几何不达标、内容缺失时要**等一拍再看**，等不到才放弃；等待期间
   挂起看门狗（不能被当成「点了没反应」而接管 —— 接管会点错）。

本模块只做「识别 + 分类 + 选哪个」，**不碰点击**；点击仍由 handler 调
`click_box`（点文字框中心，不点黄框中心 —— 外框可能横跨两卡）。
"""

import re

from src.tasks.training import params

#: 六维属性名（与 labels.TRAINING_SUBJECTS 同源；这里不 import labels 避免循环）
ATTR_NAMES = ("投射", "弹跳", "防守", "体能", "运控", "意识")


# ---------- 参数 ----------

def geom():
    """几何闸参数（来自 params.json 的 choice 节点）。"""
    return params.get("choice.geometry")


def _tol(key):
    return float(geom()[key])


# ---------- 几何闸 ----------

def is_choice_page(boxes, width, height):
    """这一帧是不是「固定位置的两个黄色卡片」选项页。

    返回 (是否通过, 诊断信息)。诊断信息记下实测几何，主人跑几局就能看出容差够不够宽。
    """
    cx_left = _tol("left_cx")
    cx_right = _tol("right_cx")
    tol_cx = _tol("cx_tol")
    tol_w = _tol("width_tol")
    tol_h = _tol("height_tol")
    tol_cy = _tol("cy_tol")

    info = {"rects": [], "reason": ""}
    if len(boxes) < 2:
        info["reason"] = f"黄框只有 {len(boxes)} 个"
        return False, info
    rects = [b["rect"] for b in boxes]
    info["rects"] = rects

    for r in rects:
        x, y, w, h = r
        rel_cx = (x + w / 2) / width
        rel_cy = (y + h / 2) / height
        rel_w = w / width
        rel_h = h / height
        if abs(rel_w - _tol("card_w")) > tol_w:
            info["reason"] = f"卡片宽 {rel_w:.3f} 偏离 {geom()['card_w']:.3f}"
            return False, info
        if abs(rel_h - _tol("card_h")) > tol_h:
            info["reason"] = f"卡片高 {rel_h:.3f} 偏离 {geom()['card_h']:.3f}"
            return False, info
        if abs(rel_cy - _tol("card_cy")) > tol_cy:
            info["reason"] = f"卡片纵位 {rel_cy:.3f} 偏离 {geom()['card_cy']:.3f}"
            return False, info

    # 左右各一个：中心必须对称地落在左右两个固定位置
    lefts = [r for r in rects
             if abs((r[0] + r[2] / 2) / width - cx_left) <= tol_cx]
    rights = [r for r in rects
              if abs((r[0] + r[2] / 2) / width - cx_right) <= tol_cx]
    if not lefts or not rights:
        info["reason"] = "左右卡片位置不对（没有分别落在左右固定位置）"
        return False, info
    if len(lefts) + len(rights) != len(rects):
        info["reason"] = "有多余黄框"
        return False, info
    # 两卡必须同一行
    cys = [(r[1] + r[3] / 2) / height for r in (lefts[0], rights[0])]
    if abs(cys[0] - cys[1]) > _tol("same_row_cy"):
        info["reason"] = "两卡不在同一行"
        return False, info
    info["reason"] = "ok"
    return True, info


# ---------- 卡片实例 ----------

def build_cards(boxes, texts, width, height):
    """把黄框 + OCR 文本组成卡片实例列表。

    每张卡：矩形、标题、效果文本、效果类别、精力档位。

    **归属规则（实拍反推）**：标题在卡片框内的相对 y ≈ 0.29、效果在 ≈ 0.71
    （5 张真帧跨 1307~1920 五种分辨率实测都是这个比例）。所以：
      - 标题 = 框内**上半部**（相对 y < 0.5）里最高的那个框；
      - 效果 = 框内**下半部**（相对 y ≥ 0.5）、水平中心与卡片中心对齐的文字。
    效果**不一定带数字**（「获得防守」就没有），所以不能按「含数字」筛。
    """
    cards = []
    for b in boxes:
        x, y, w, h = b["rect"]
        cx = x + w / 2                       # 像素（与 texts 里的 cx 同一单位）
        inside = [t for t in texts
                  if x <= t["cx"] <= x + w and y <= t["cy"] <= y + h]
        # 标题：框内上半部最高的框
        upper = [t for t in inside if (t["cy"] - y) < h * 0.5]
        title_box = None
        for t in upper:
            if title_box is None or t["h"] > title_box["h"]:
                title_box = t
        # 效果：框内下半部、与卡片中心水平对齐（cx 是像素，阈值也是像素）
        effects = [t for t in inside
                   if (t["cy"] - y) >= h * 0.5
                   and abs(t["cx"] - cx) < _tol("effect_cx") * width]
        cards.append({
            "rect": [x, y, w, h],
            "name": (title_box["text"].strip() if title_box else ""),
            "name_rect": ([title_box["x"], title_box["y"], title_box["w"], title_box["h"]]
                          if title_box else None),
            "effect_texts": [t["text"].strip() for t in effects],
            "effect_rects": [[t["x"], t["y"], t["w"], t["h"]] for t in effects],
        })
    return cards


# ---------- 效果分类 ----------

def classify_effect(text):
    """效果文本 → 类别。

    技能 / 精力 / 属性 / 状态 / 数值 / 其它。
    「上限」（获得体能上限 / 体能上限）**并入属性**（2026-12-30 用户口径）。
    """
    s = (text or "").strip()
    if not s:
        return "空"
    joined = "".join(text)
    # 状态说明：「获得了…状态…」或长句里带「状态」
    if joined.startswith("获得了") or ("状态" in joined and len(joined) > 12):
        return "状态"
    # 技能（除「技能」字样外，「获得踏雪游龙Ⅱ」这类直写技能名的也算技能；
    # 排除属性/精力/零用钱，防止「获得体能」「获得投射上限」误判）
    if "技能" in joined or (
            joined.startswith("获得")
            and not any(k in joined for k in (
                "属性", "上限", "精力", "体力", "零用钱", "金钱", "状态", "熟练度",
                *ATTR_NAMES))):
        return "技能"
    # 精力（精力+10 / 精力+20 / 恢复精力）
    if re.search(r"(精力|体力)\s*\+\s*\d+", joined) or "恢复精力" in joined:
        return "精力"
    # 属性（含上限：获得体能上限 / 体能上限）
    if "上限" in joined:
        return "属性"
    if any(a in joined for a in ATTR_NAMES) and (
            "+" in joined or "获得" in joined):
        return "属性"
    # 数值碎片：没有收益词
    if not any(k in joined for k in ("获得", "提升", "增加", "恢复", "回复",
                                      "上限", "技能", "状态", "训练", "商店",
                                      "扭蛋", "小游戏", "出游", "等级")):
        return "数值"
    return "其它"


def stamina_gain_of(effect_texts):
    """效果里的精力点数（0 = 没有回精力）。"""
    joined = "".join(effect_texts).replace(" ", "")
    if "消耗" in joined or "清空" in joined:
        return 0
    total = 0
    for m in re.finditer(r"(?:精力|体力)([^+\d]{0,6})\+(\d{1,3})", joined):
        if "上限" in m.group(1):
            continue
        total += int(m.group(2))
    return total


def effect_category(card):
    """一张卡的效果类别（多段效果时取「最有价值」的那个：技能 > 属性 > 精力）。"""
    cats = [classify_effect(t) for t in (card.get("effect_texts") or [])]
    for want in ("技能", "属性", "精力"):
        if want in cats:
            return want
    return cats[0] if cats else "空"


# ---------- 优先级选卡 ----------

def _ev_of(card):
    """一张卡的**属性数学期望**（读不出 → None）。

    「50%概率体能+40」= 40 × 0.5 = **20**，「体能+10」= **10** ——
    两张都是属性类时按期望高的选（2026-12-30 用户口径：「篮球周刊」那个事件
    两张卡都是属性，所以要加数学期望的判断）。

    口径与 `scoring.effect_value` 同一份（那边是事件选项和加强训练共用的老实现），
    这里显式写一遍是为了让「期望」这件事在本模块里看得见。
    """
    from src.tasks.training.scoring import TrainingScoringMixin
    ev, _flat = TrainingScoringMixin.effect_value(
        [type("T", (), {"name": t})() for t in card.get("effect_texts") or []])
    return ev


def pick_card(cards, gap, order, stamina_gate):
    """按优先级表选卡，返回 (选中的卡, 理由)。

    `order`        类别顺序（主人拍板：技能 > 精力 > 属性），来自配置项
    `gap`          精力缺口（精力上限 − 当前精力），None = 读不到顶栏
    `stamina_gate` 精力缺口门槛：缺口不大于它就不值得为那点精力放弃属性

    **这一整套替换掉旧的「排除纯回精力 → 按属性期望最高」**（2026-12-30 用户口径：
    「我做这个事情的目的就是替换掉当前排除纯回精力的代码」）：
      - 技能类直接选（优先级最高，精力再高也不换）；
      - 精力类：缺口 > 门槛才选，否则**顺延**到下一类；
      - 属性类（含上限）兜底。
    """
    if not cards:
        return None, "没有卡片"

    for want in order:
        cands = [c for c in cards if effect_category(c) == want]
        if not cands:
            continue
        if want == "精力":
            # 缺口**读得到且**不大 → 不为这 10 点精力放弃属性，顺延到下一类。
            # 读不到缺口（顶栏没有精力数据，如合宿事件页）→ 不猜，但也不主动
            # 丢掉这一档：能不能用上由后面「能用上的精力」决定。
            if gap is not None and gap <= stamina_gate:
                continue
            # 同类里取回精力最多的
            best = max(cands, key=lambda c: stamina_gain_of(c["effect_texts"]))
            why = (f"{want} 优先（缺口 {gap} > {stamina_gate}）" if gap is not None
                   else f"{want} 优先（缺口读不到，不猜）")
            return best, why
        if want == "技能":
            return cands[0], "技能 优先"
        # 属性（含上限）：同类里取属性期望最高的
        best = max(cands, key=lambda c: _ev_of(c))
        return best, f"{want} 优先（同类取期望最高）"
    # 优先级表里没有任何一类有候选 → 退回按属性期望最高（不排除纯回精力：
    # 已经是最后兜底，不能不选）
    scored = [(c, _ev_of(c)) for c in cards]
    if scored:
        best = max(scored, key=lambda it: (it[1] if it[1] is not None else -1))
        return best[0], "优先级表无匹配 → 按属性期望最高"
    return cards[0], "只有一张可点"
