"""金框判据的离线回归（不依赖游戏 / runtime）。

2026-12-10 起**不再自己抄一份公式**，直接调真正的 `has_gold_border`：
改动前这里复制了一份 ring_ratio，还因为 `os.path.join(ROOT, basename)` 把目录
丢掉，1242 个存证帧一个都没读进来，一直打印「全部通过 ✓」—— 判据漂了也没人拦。

判据背景（2026-12-10 三次修订，用户报「防守的金框没有被识别」「运控的金框没识别」）：
框边在行中心 cy-55 / cy+45，旧窗口 ±36~42px 量的是按钮内部的高光/发光，跟着动画抖
（同一行同一分钟 0.000~0.372），上下横边又会被邻居行冒充。现在在行中心 ±0.02h 窄带里
用「覆盖率 ≥0.55 的列」定左右两条框边，再看跨度 0.15~0.26w 且把本行文字夹在中间
（杂散金像素过不了覆盖率这一关，阳光地板 0.295w 过不了跨度上限）。人工看图核对过的
期望值见 `CASES`，标注帧放在 `tests/fixtures/gold_border/`（不会被 retention 删）。

跑法：
    .venv\\Scripts\\python.exe tools\\check_gold_border.py
"""
import glob
import os
import re
import sys

import cv2
import numpy as np

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
sys.path.insert(0, os.path.join(os.path.dirname(os.path.dirname(
    os.path.abspath(__file__))), "tools"))

from ok.feature.Box import Box  # noqa: E402
from src.tasks.BaseGirlsTask import BaseGirlsTask  # noqa: E402
from src.tasks.training.parsers import TrainingParsersMixin  # noqa: E402
from tools._logdirs import evidence_dirs  # noqa: E402

LINE = re.compile(r"^(.*)\t\((\d+),(\d+),(\d+),(\d+)\)$")
ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
LOGS = os.path.join(ROOT, "logs")
FIXTURES = os.path.join(ROOT, "tests", "fixtures", "gold_border")
SUBJ = ("投射", "弹跳", "防守", "体能", "运控", "意识")

# (帧文件名, 科目) -> 是不是金框。2026-12-10 二次修订后人工看图核对：
#   1210-145117_subject40：只有「防守」带真金框（用户报「防守的金框没有被识别」那一局，
#       14:52:12 那拍判无框，前后 3 秒的帧里框一直在）；
#   1210-145252_subject45：同一局里框转到「投射」（训练后器材经验清空又点亮别的科）；
#   1210-121742_candidate00：投射、防守两行同时有框，夹在中间的「弹跳」没有（旧判据在这里误报）；
#   1210-114615_candidate11：阳光地板误判现场，整页都无框；
#   1210-175714_subject47：17:57 那拍「运控」有框（用户报漏识别），其余五行没有；
#   1210-175749_subject52：同一天的下一拍，运控的框随器材经验清空而熄灭 → 六行全无框。
#
# 这些帧和 OCR 文本都拷进了 tests/fixtures/gold_border/ —— **别再只指 logs/**：
# 上次 CASES 指的 1207-140458_subject66 被 retention 删掉，回归改报「样本帧不在」，
# 等于没跑。
CASES = {
    ("1210-145117_subject40", "投射"): False,
    ("1210-145117_subject40", "弹跳"): False,
    ("1210-145117_subject40", "防守"): True,
    ("1210-145117_subject40", "体能"): False,
    ("1210-145117_subject40", "运控"): False,
    ("1210-145117_subject40", "意识"): False,
    ("1210-145252_subject45", "投射"): True,
    ("1210-145252_subject45", "弹跳"): False,
    ("1210-145252_subject45", "防守"): False,
    ("1210-145252_subject45", "体能"): False,
    ("1210-145252_subject45", "运控"): False,
    ("1210-145252_subject45", "意识"): False,
    ("1210-121742_candidate00", "投射"): True,
    ("1210-121742_candidate00", "弹跳"): False,
    ("1210-121742_candidate00", "防守"): True,
    ("1210-121742_candidate00", "体能"): False,
    ("1210-121742_candidate00", "运控"): False,
    ("1210-121742_candidate00", "意识"): False,
    ("1210-114615_candidate11", "投射"): False,
    ("1210-114615_candidate11", "弹跳"): False,
    ("1210-114615_candidate11", "防守"): False,
    ("1210-114615_candidate11", "体能"): False,
    ("1210-114615_candidate11", "运控"): False,
    ("1210-114615_candidate11", "意识"): False,
    ("1210-175714_subject47", "投射"): False,
    ("1210-175714_subject47", "弹跳"): False,
    ("1210-175714_subject47", "防守"): False,
    ("1210-175714_subject47", "体能"): False,
    ("1210-175714_subject47", "运控"): True,
    ("1210-175714_subject47", "意识"): False,
    ("1210-175749_subject52", "投射"): False,
    ("1210-175749_subject52", "弹跳"): False,
    ("1210-175749_subject52", "防守"): False,
    ("1210-175749_subject52", "体能"): False,
    ("1210-175749_subject52", "运控"): False,
    ("1210-175749_subject52", "意识"): False,
}


class FrameTask(TrainingParsersMixin):
    """只带帧的解析器任务，和 tools/ocr_regression.py 的用法一致。"""

    match_text = staticmethod(BaseGirlsTask.match_text)

    def __init__(self, frame):
        self.frame = frame
        self.width = frame.shape[1]
        self.height = frame.shape[0]

    def log_debug(self, *args, **kwargs):
        pass


def read(txt):
    img = cv2.imdecode(np.fromfile(txt[:-4] + ".jpg", dtype=np.uint8),
                       cv2.IMREAD_COLOR) if os.path.exists(txt[:-4] + ".jpg") else None
    texts = []
    for line in open(txt, encoding="utf-8"):
        m = LINE.match(line.strip())
        if m:
            texts.append(Box(x=int(m.group(2)), y=int(m.group(3)),
                             width=int(m.group(4)), height=int(m.group(5)),
                             name=m.group(1)))
    return img, texts


def main():
    files = sorted(p for base in evidence_dirs(LOGS, ("debug",))
                   for pat in ("*subject*.txt", "*candidate*.txt")
                   for p in glob.glob(os.path.join(base, pat)))
    files += sorted(glob.glob(os.path.join(FIXTURES, "*.txt")))
    if not files:
        print(f"跳过：没找到科目页存证帧（扫过 {LOGS} 下的 debug/）")
        return 0
    seen, fails, checked, hit_rows = set(), [], 0, 0
    for txt in files:
        try:
            img, texts = read(txt)
        except FileNotFoundError:
            continue
        if img is None:
            continue
        if len([t for t in texts if t.name.strip() in SUBJ]) < 2:
            continue
        task = FrameTask(img)
        stem = os.path.basename(txt)[:-4]
        for name in SUBJ:
            got = task.has_gold_border(texts, subject=name, quiet=True)
            checked += 1
            hit_rows += int(got)
            want = CASES.get((stem, name))
            if want is not None:
                seen.add((stem, name))
                if got != want:
                    fails.append(f"{stem} {name}: 期望 {want} 实得 {got}")
    missing = [k for k in CASES if k not in seen]
    print(f"检查 {checked} 个科目行（{len(files)} 个存证帧），判为金框 {hit_rows} 行")
    print(f"人工核对样本: {len(CASES) - len(missing)}/{len(CASES)} 帧内命中")
    if missing:
        fails.append("核对样本帧不在 logs 里了（回归等于没跑）："
                     + "、".join(f"{f} {n}" for f, n in missing))
    if fails:
        print("\n失败：")
        for x in fails:
            print("  " + x)
        return 1
    print("\n全部通过 ✓")
    return 0


if __name__ == "__main__":
    sys.exit(main())
