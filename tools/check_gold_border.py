"""金框判据的离线回归（不依赖游戏 / runtime）。

2026-12-10 起**不再自己抄一份公式**，直接调真正的 `has_gold_border`：
改动前这里复制了一份 ring_ratio，还因为 `os.path.join(ROOT, basename)` 把目录
丢掉，1242 个存证帧一个都没读进来，一直打印「全部通过 ✓」—— 判据漂了也没人拦。

判据背景（2026-12-10 用户报「运控无框无队友还被列入备选」）：旧环带比按钮大，
越出去的那两条边吃到体育馆阳光地板 RGB≈(254,208,135)，无框行拿到 0.319。
现在环带贴按钮外侧，且上下两条边都要亮。人工核对过的期望值见 `CASES`。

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
SUBJ = ("投射", "弹跳", "防守", "体能", "运控", "意识")

# (帧文件名, 科目) -> 是不是金框。2026-12-10 人工看图核对：
#   1207-140458_subject66：投射、防守 带真金环；另外四行没有；
#   1210-114615_candidate11：运控 无框无队友（阳光地板误判现场），整页都无框。
CASES = {
    ("1207-140458_subject66", "投射"): True,
    ("1207-140458_subject66", "防守"): True,
    ("1207-140458_subject66", "弹跳"): False,
    ("1207-140458_subject66", "体能"): False,
    ("1207-140458_subject66", "运控"): False,
    ("1207-140458_subject66", "意识"): False,
    ("1210-114615_candidate11", "投射"): False,
    ("1210-114615_candidate11", "弹跳"): False,
    ("1210-114615_candidate11", "防守"): False,
    ("1210-114615_candidate11", "体能"): False,
    ("1210-114615_candidate11", "运控"): False,
    ("1210-114615_candidate11", "意识"): False,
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
