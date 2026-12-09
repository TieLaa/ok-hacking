"""科目页 OCR 全量回归 + 人工复核页。

扫描 `logs/**/debug/*subject*.jpg`（带同名 .txt），用当前解析器跑：
六维属性、失败率、队友小人、队友名字、器材数量。输出：
- `logs/reports/ocr_review_<时间>/report.json` 全量结果 + 汇总
- `logs/reports/ocr_review_<时间>/index.html` 随机抽样复核页（图片在 assets/）

用法：
    .venv\\Scripts\\python.exe tools\\ocr_regression.py
    .venv\\Scripts\\python.exe tools\\ocr_regression.py --limit 30 --sample 10
"""
import argparse
import collections
import glob
import json
import os
import random
import re
import shutil
import sys
import time

import cv2
import numpy as np
from ok.feature.Box import Box

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from src.tasks.training.parsers import TrainingParsersMixin  # noqa: E402
from src.tasks.ui import Defs, labels  # noqa: E402
from tools import _ocr  # noqa: E402

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
LINE = re.compile(r"^(.*)\t\((\d+),(\d+),(\d+),(\d+)\)$")
SUBJECTS = list(labels.TRAINING_SUBJECTS)
FLAG_ORDER = ("error", "attrs_missing", "page_partial", "fail_unread",
              "fail_high", "fail_conflict", "icons_zero", "icons_all",
              "names_empty", "equip_zero", "equip_high", "gain_high")


def load_texts(path):
    subject = ""
    texts = []
    with open(path, encoding="utf-8") as f:
        for raw in f:
            line = raw.rstrip("\n")
            if line.startswith("# subject="):
                subject = line.split("=", 1)[1].strip()
                continue
            m = LINE.match(line)
            if m:
                texts.append(Box(x=int(m.group(2)), y=int(m.group(3)),
                                 width=int(m.group(4)), height=int(m.group(5)),
                                 name=m.group(1)))
    return subject, texts


def imread(path):
    return cv2.imdecode(np.fromfile(path, dtype=np.uint8), cv2.IMREAD_COLOR)


class FrameTask(TrainingParsersMixin):
    """只带帧/OCR 的解析器任务；reread_names 控制窄窗重读（全量时关掉省时间）。"""

    def __init__(self, frame, reread_names=False):
        self.frame = frame
        self.width = frame.shape[1]
        self.height = frame.shape[0]
        self._reread_names = reread_names
        self.last_reread = []

    def ocr(self, box=None, frame=None, **kwargs):
        return _ocr.boxes(frame, min_score=0.3)

    def log_debug(self, *args, **kwargs):
        pass

    log_info = log_warning = log_error = log_debug

    def texts_in_region(self, texts, region_name):
        x1, y1, x2, y2 = Defs.region(region_name)
        out = []
        for t in texts or []:
            cx = (t.x + t.width / 2) / self.width
            cy = (t.y + t.height / 2) / self.height
            if x1 <= cx <= x2 and y1 <= cy <= y2:
                out.append(t)
        return out

    def reread_scene_names(self):
        if not self._reread_names:
            return []
        names = super().reread_scene_names()
        self.last_reread = list(names)
        return names


def text_fail_rate(texts):
    """存盘 OCR 文本里如果直接带数字，拿来当人工复核的第二意见。"""
    for t in texts:
        name = (t.name or "").replace(" ", "")
        if "败率" not in name:
            continue
        m = re.search(r"(\d{1,3})", name)
        if m and 0 <= int(m.group(1)) <= 100:
            return int(m.group(1))
    return None


def flags_for(attrs, fail, fail_text, icon_map, scene, gains, equip, errors):
    flags = []
    if errors:
        flags.append("error")
    if len(attrs) < len(SUBJECTS):
        flags.append("attrs_missing")
    if fail is None:
        flags.append("fail_unread")
    else:
        if fail > 20:
            flags.append("fail_high")
        if fail_text is not None and fail != fail_text:
            flags.append("fail_conflict")
    if not icon_map:
        flags.append("page_partial")
    if icon_map and not any(icon_map.values()):
        flags.append("icons_zero")
    if icon_map and all(icon_map.values()):
        flags.append("icons_all")
    if not scene.get("names"):
        flags.append("names_empty")
    if equip == 0:
        flags.append("equip_zero")
    elif equip > 8:
        flags.append("equip_high")
    if gains and max(gains) > 100:
        flags.append("gain_high")
    return flags


def read_frame(jpg, txt, full=True):
    subject, texts = load_texts(txt)
    img = imread(jpg)
    if img is None:
        return None
    task = FrameTask(img, reread_names=not full)
    errors = []
    attrs = {}
    caps = {}
    fail = None
    fail_text = text_fail_rate(texts)
    gains = None
    scene = {"names": [], "mates": 0, "manager": 0}
    icon_map = {}
    icon_points = []
    equip = full_count = 0
    try:
        attrs = task.read_attribute_values(texts)
        caps = dict(getattr(task, "_attr_caps", {}) or {})
    except Exception as e:                                  # noqa: BLE001
        errors.append(f"attrs:{e}")
    try:
        if subject in labels.TRAINING_SUBJECTS:
            fail = task.read_fail_rate(texts, subject=subject)
    except Exception as e:                                  # noqa: BLE001
        errors.append(f"fail:{e}")
    try:
        icons = task.find_teammate_icons()
        boxes = task.subjects_from_texts(texts)
        icon_map = {name: task.has_teammate_icon(boxes[name], icons)
                    for name in SUBJECTS if name in boxes}
        icon_points = [[round(x / img.shape[1], 4), round(y / img.shape[0], 4)]
                       for x, y in icons]
    except Exception as e:                                  # noqa: BLE001
        errors.append(f"icons:{e}")
    try:
        scene = task.read_scene(texts)
    except Exception as e:                                  # noqa: BLE001
        errors.append(f"names:{e}")
    try:
        equip, full_count = task.read_equipment(texts)
    except Exception as e:                                  # noqa: BLE001
        errors.append(f"equip:{e}")
    if not full:
        try:
            if subject in labels.TRAINING_SUBJECTS:
                gains = task.read_panel_gains(texts, subject)
        except Exception as e:                              # noqa: BLE001
            errors.append(f"gains:{e}")
    flags = flags_for(attrs, fail, fail_text, icon_map, scene, gains, equip, errors)
    return {
        "id": os.path.splitext(os.path.basename(jpg))[0],
        "run": os.path.basename(os.path.dirname(os.path.dirname(jpg))),
        "source": os.path.abspath(jpg),
        "subject": subject,
        "attrs": {n: [attrs.get(n), caps.get(n)] for n in SUBJECTS},
        "gains": list(gains) if gains else None,
        "fail": fail,
        "fail_text": fail_text,
        "icons": icon_map,
        "icon_points": icon_points,
        "scene": scene,
        "scene_reread": list(getattr(task, "last_reread", []) or []),
        "equip": equip,
        "full": full_count,
        "flags": flags,
        "errors": errors,
    }


def summarize(results):
    total = len(results)
    runs = collections.Counter(r["run"] for r in results)
    six = sum(1 for r in results if all(v[0] is not None for v in r["attrs"].values()))
    missing = collections.Counter()
    for r in results:
        for n in SUBJECTS:
            if r["attrs"][n][0] is None:
                missing[n] += 1
    fail_dist = collections.Counter("未读" if r["fail"] is None else str(r["fail"])
                                    for r in results)
    subject_rows = sum(len(r["icons"]) for r in results)
    with_icons = sum(sum(1 for v in r["icons"].values() if v) for r in results)
    frames_icons_zero = sum(1 for r in results if r["icons"] and not any(r["icons"].values()))
    frames_icons_all = sum(1 for r in results if r["icons"] and all(r["icons"].values()))
    names_frames = sum(1 for r in results if r["scene"]["names"])
    names_total = sum(len(r["scene"]["names"]) for r in results)
    mates_dist = collections.Counter(r["scene"]["mates"] for r in results)
    equip_dist = collections.Counter(r["equip"] for r in results)
    flag_counts = collections.Counter(f for r in results for f in r["flags"])
    return {
        "frames": total,
        "runs": len(runs),
        "run_counts": dict(runs.most_common()),
        "attrs": {"six": six, "missing": dict(missing)},
        "fail": {"read": total - fail_dist.get("未读", 0),
                 "unread": fail_dist.get("未读", 0),
                 "conflict": sum(1 for r in results if "fail_conflict" in r["flags"]),
                 "dist": dict(fail_dist.most_common(15))},
        "icons": {"subject_rows": subject_rows, "with_icons": with_icons,
                  "frames_zero": frames_icons_zero, "frames_all": frames_icons_all},
        "names": {"frames": names_frames, "total": names_total,
                  "mates_dist": dict(sorted(mates_dist.items()))},
        "equip": {"dist": dict(sorted(equip_dist.items())),
                  "full_total": sum(r["full"] for r in results)},
        "flags": dict(flag_counts),
    }


def pick_sample(results, n, seed, include_ids=()):
    rng = random.Random(seed)
    # 页面没展开的帧（科目列表都没读到）不进人工样本；全量汇总仍统计。
    complete = [r for r in results if "page_partial" not in r["flags"]]
    pool = complete or results
    by_id = {r["id"]: r for r in results}
    must = [by_id[i] for i in include_ids
            if i in by_id and "page_partial" not in by_id[i]["flags"]]
    for flag in ("fail_unread", "fail_conflict", "attrs_missing",
                 "icons_zero", "icons_all", "names_empty", "equip_zero", "error"):
        for r in pool:
            if flag in r["flags"] and r not in must:
                must.append(r)
                break
    rest = [r for r in pool if r not in must]
    k = max(0, n - len(must))
    return must + rng.sample(rest, min(k, len(rest)))


def prepare_sample(results, out_dir, n, seed, include_ids=()):
    sample = pick_sample(results, n, seed, include_ids)
    assets = os.path.join(out_dir, "assets")
    os.makedirs(assets, exist_ok=True)
    for i, r in enumerate(sample, 1):
        name = "s%04d.jpg" % i
        shutil.copyfile(r["source"], os.path.join(assets, name))
        r["image"] = "assets/" + name
        txt = os.path.splitext(r["source"])[0] + ".txt"
        with open(txt, encoding="utf-8") as f:
            r["ocr_text"] = f.read()
        # 抽样帧额外跑窄窗补名字和面板增量（全量时关掉省时间）
        img = imread(r["source"])
        subject, texts = load_texts(txt)
        task = FrameTask(img, reread_names=True)
        try:
            r["scene_reread"] = task.reread_scene_names()
        except Exception:                                  # noqa: BLE001
            r["scene_reread"] = []
        # 页面主名字用「全帧 + 窄窗重读」的最终结果（和线上 read_scene 一致）；
        # 不把 reread 只放在旁边，否则人工复核会把已补回的名字当成漏读。
        base = dict(r.get("scene") or {})
        merged = list(dict.fromkeys((base.get("names") or [])
                                    + (r.get("scene_reread") or [])))
        manager = 1 if any(any(m in n for m in labels.MANAGER_TEXTS)
                           for n in merged) else 0
        mates = [n for n in merged
                 if not any(m in n for m in labels.MANAGER_TEXTS)]
        r["scene"] = {"names": merged, "manager": manager,
                      "mates": max(0, len(mates) - 1)}
        try:
            all_gains = task.panel_gains_all(texts)
            if all_gains is None:
                r["gains_all"] = None
                r["gains"] = None
            else:
                r["gains_all"] = {n: all_gains.get(n) for n in SUBJECTS}
                if subject in labels.TRAINING_SUBJECTS:
                    main = all_gains.get(subject)
                    others = [v for k, v in all_gains.items() if k != subject]
                    r["gains"] = [main, max(others) if others else 0]
                else:
                    r["gains"] = None
        except Exception:                                  # noqa: BLE001
            r["gains_all"] = None
            r["gains"] = None
        print("sample %d/%d %s" % (i, len(sample), r["id"]))
    return sample


def render_html(out_dir, results, sample, summary, seed):
    payload = {"generated_at": time.strftime("%Y-%m-%d %H:%M:%S"),
               "seed": seed, "subjects": SUBJECTS,
               "corpus": {"frames": len(results), "summary": summary},
               "sample": sample}
    data = json.dumps(payload, ensure_ascii=False).replace("</", "<\\/")
    html = open(os.path.join(os.path.dirname(os.path.abspath(__file__)),
                             "ocr_review_template.html"), encoding="utf-8").read()
    html = html.replace("__DATA__", data)
    path = os.path.join(out_dir, "index.html")
    with open(path, "w", encoding="utf-8", newline="\n") as f:
        f.write(html)
    return path


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--limit", type=int, default=0, help="只跑前 N 帧（调试用）")
    ap.add_argument("--sample", type=int, default=40, help="随机抽样帧数")
    ap.add_argument("--seed", type=int, default=20261209)
    ap.add_argument("--out", default="")
    ap.add_argument("--include-marks", default="",
                    help="把上一次导出的 marks.json 里标记过的帧强制放进样本")
    ap.add_argument("--no-page", action="store_true")
    args = ap.parse_args()

    jpgs = sorted(glob.glob(os.path.join(ROOT, "logs", "**", "debug",
                                         "*subject*.jpg"), recursive=True))
    pairs = [(p, os.path.splitext(p)[0] + ".txt") for p in jpgs
             if os.path.exists(os.path.splitext(p)[0] + ".txt")]
    if args.limit:
        pairs = pairs[:args.limit]
    if not pairs:
        raise SystemExit("没有找到带 .txt 的 subject 帧")
    stamp = time.strftime("%Y%m%d-%H%M%S")
    out_dir = args.out or os.path.join(ROOT, "logs", "reports",
                                       "ocr_review_" + stamp)
    os.makedirs(out_dir, exist_ok=True)
    print("frames=%d out=%s" % (len(pairs), out_dir))

    results = []
    started = time.time()
    for i, (jpg, txt) in enumerate(pairs, 1):
        r = read_frame(jpg, txt, full=True)
        if r:
            results.append(r)
        if i % 25 == 0 or i == len(pairs):
            print("progress %d/%d elapsed=%.0fs" % (i, len(pairs),
                                                    time.time() - started))
    summary = summarize(results)
    report = {"generated_at": time.strftime("%Y-%m-%d %H:%M:%S"),
              "seed": args.seed, "summary": summary, "frames": results}
    with open(os.path.join(out_dir, "report.json"), "w", encoding="utf-8",
              newline="\n") as f:
        json.dump(report, f, ensure_ascii=False, indent=1)
    print("summary:", json.dumps(summary, ensure_ascii=False))
    if args.no_page:
        return
    include_ids = []
    if args.include_marks:
        try:
            old_marks = json.load(open(args.include_marks, encoding="utf-8"))
            include_ids = list(old_marks.get("marks", {}).keys())
        except Exception as e:                              # noqa: BLE001
            print("include-marks 读取失败:", e)
    sample = prepare_sample(results, out_dir, args.sample, args.seed,
                            include_ids)
    page = render_html(out_dir, results, sample, summary, args.seed)
    print("page=%s" % page)


if __name__ == "__main__":
    main()
