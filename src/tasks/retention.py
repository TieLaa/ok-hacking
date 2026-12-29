"""日志保留策略的**唯一实现**：哪些算过期、怎么删，全在这里。

为什么单独一层（2026-11-10 用户口径：「你把这些清理挂在哪里了？归集到一起行不行」）：

    之前有两套：
      - 运行时 `EvidenceSink.prune()` 自己删局目录、裁 clicks、删按天日志、删连接记录；
      - 运维 `tools/prune_logs.py` 另写一套 `collect*`（平铺老目录、mcp run、总量兜底）。
    两套各自演化必然漂移 —— 改一条保留规则要记得改两处。

现在的分工：

    本模块：算「哪些算过期」+ 执行删除（`plan` → `apply`）
    `EvidenceSink.prune()`：每局开头调 `plan(kinds=RUNTIME)`，只要运行时该管的四类
    `tools/prune_logs.py`：`plan(kinds=ALL)` + `--apply`，多管平铺老目录/run 目录/总量

预算（`kinds`）按用途分组，谁该管什么一目了然：

    round       整局存证目录（logs/<局ID>/ 与 logs/mcp/<run_id>/<局ID>/）
    clicks      logs/clicks.jsonl 裁行（文件永不删）
    daily       ok-script.YYYY-MM-DD.log 整天文件
    connection  logs/mcp/connections/<pid>-<port>.json（进程已死的）
    legacy      2026-11-10 之前的平铺目录 logs/{events,unknown,unmark,debug}/
    cap         总量上限兜底（最老的截图先删）

落盘登记与开关：`LOG_NAMES` 记每个落盘名字的写入方、版本（`all`/`dev`）、默认开关
（`default` / `install_default`）、对应 GUI 配置键（`config`）和清理归属（`cleanup`）；
运行时写盘点统一查 `log_enabled()`，代码里出现没登记的路径由 `check_log_names()` 拦截。

`logs/mcp/<run_id>/` 整个 run 目录不在这里管：ok-script 3.0 起由框架按
`mcp.retention_days`（默认 7 天，仅终态 run）自行清理；本模块只负责它里面的
`<局ID>/` 存证目录（`round`）。

安全阀写在各函数里，共同原则：
    1. 局目录必须「名字像局ID + 里面有 events|unknown|unmark|debug 之一」；
    2. 活跃文件不删：`ok-script.log`（无日期）、正在跑的进程的连接记录；
    3. 文本保命：平铺老目录只删图片，OCR 文本（txt/json）保留；
    4. 永不碰 `docs/shots/`（判据回归语料）和局目录的 `meta.json`。
"""

import glob
import json
import os
import re
import shutil
import time

from src.tasks.training.constants import PROJECT_ROOT

LOG_ROOT = os.path.join(PROJECT_ROOT, "logs")
CLICK_LOG = "clicks.jsonl"
#: 图片扩展名：清理时只保留/统计这些（原来两个函数各写一份）
IMAGE_EXTS = (".jpg", ".jpeg", ".png")

#: 局目录名：`1110-091635[_接手][_第N局][_队长]`
ROUND_RE = re.compile(r"^\d{4}-\d{6}_")
#: 局目录里必然存在的子目录（安全阀：没有就不算局目录）
ROUND_SUBS = ("events", "unknown", "unmark", "debug")
#: 框架按天日志的文件名日期：ok-script.2026-11-03.log
DATE_RE = re.compile(r"(\d{4}-\d{2}-\d{2})")

#: 老平铺目录：(目录名, 保留天数, 是否保留非图片文件)
LEGACY = (("unknown", 3, True), ("unmark", 3, True),
          ("events", 2, False), ("debug", 3, True))

RUNTIME = ("round", "clicks", "daily", "connection")
ALL = RUNTIME + ("legacy", "cap")

#: 落盘登记表：`logs/` 顶层名字、`<局ID>/...` 局内目录及 `newrecord`/`screenshots` 的开关家。
#:   writer          谁写（历史残留注明来源与停用时间）
#:   build           all = 两版都可能写；dev = 只有开发版写，安装版永不写（开关也打不开）
#:   default         开发版默认开关
#:   install_default 安装版默认开关
#:   config          覆盖开关的 GUI 配置键（None = 不绑 GUI 键，只看上面两个默认值）
#:   cleanup         `plan(kinds=...)` 类别名；framework = 框架自清；manual = 不自动清
#: 新增落盘点**先在这里登记再写代码**：`tools/check_handlers.py` 的
#: `check_log_names()` 用 AST 扫 `src/` + `tools/`，没登记就让回归失败。
LOG_NAMES = {
    # 运行期局内存证（EvidenceSink 各方法真正查询 log_enabled）
    "<局ID>": {
        "writer": "evidence.EvidenceSink.begin_round（局目录容器与 meta.json）",
        "build": "all", "default": True, "install_default": False,
        "config": "保存调试存证", "cleanup": "round",
    },
    "<局ID>/events": {
        "writer": "evidence.EvidenceSink.snap_event（事件截图 + json）",
        "build": "all", "default": True, "install_default": False,
        "config": "保存调试存证", "cleanup": "round",
    },
    "<局ID>/unknown": {
        "writer": "evidence.EvidenceSink.dump_unknown（未识别界面 jpg + txt）",
        "build": "all", "default": True, "install_default": False,
        "config": "保存调试存证", "cleanup": "round",
    },
    "<局ID>/unmark": {
        "writer": "evidence.EvidenceSink.dump_unmark（未标注样本 jpg + txt + json）",
        "build": "all", "default": True, "install_default": False,
        "config": "保存调试存证", "cleanup": "round",
    },
    "<局ID>/debug": {
        "writer": "evidence.EvidenceSink.dump_debug / dump_frame（调试包与校准帧）",
        "build": "all", "default": True, "install_default": False,
        "config": "保存调试存证", "cleanup": "round",
    },
    "pre": {
        "writer": "evidence.EvidenceSink.dir（局还没开始时的存证兜底目录）",
        "build": "all", "default": True, "install_default": False,
        "config": "保存调试存证", "cleanup": "manual",
    },
    "clicks.jsonl": {
        "writer": "evidence.EvidenceSink.click（全局点击流水，按保留期裁行）",
        "build": "all", "default": True, "install_default": False,
        "config": "保存调试存证", "cleanup": "clicks",
    },
    # 报告与冬季审查
    "reports": {
        "writer": "training.results / winter_review / tools._console / ocr_regression / report_web",
        "build": "all", "default": True, "install_default": True,
        "config": None, "cleanup": "manual",
    },
    "screenshots/winter_*": {
        "writer": "training.winter_review（winter_* PNG 对，及审查包 shots/ 里的对应副本）",
        "build": "all", "default": True, "install_default": False,
        "config": None, "cleanup": "manual",
    },
    "winter_pending.json": {
        "writer": "training.winter_review._write_pending（开发版挂起等待推理标记）",
        "build": "dev", "default": True, "install_default": False,
        "config": None, "cleanup": "manual",
    },
    "winter_resume.json": {
        "writer": "外部放行信号（人工/agent 推理后写入），winter_review.clear_resume 删",
        "build": "dev", "default": True, "install_default": False,
        "config": None, "cleanup": "manual",
    },
    # 框架与历史日志
    "mcp": {
        "writer": "ok-script MCP runner（<run_id>/）+ tools/mcp（next_captain.json 等）",
        "build": "all", "default": True, "install_default": True,
        "config": None, "cleanup": "framework",
    },
    "ok-script.log": {
        "writer": "ok-script 框架日志（活跃文件永不删；带日期的按天日志归 daily）",
        "build": "all", "default": True, "install_default": True,
        "config": None, "cleanup": "daily",
    },
    "run.log": {
        "writer": "历史框架兜底日志（2026-12-23 起停用，含 run.log.1~.3 轮转残留）",
        "build": "all", "default": False, "install_default": False,
        "config": None, "cleanup": "manual",
    },
    # 开发版专属（运行期裁图 + 手动工具输出）
    "subject_panels": {
        "writer": "training.parsers.dump_panel_crop（开发版 + 保存调试存证才写）",
        "build": "dev", "default": True, "install_default": False,
        "config": None, "cleanup": "manual",
    },
    "choice_samples": {
        "writer": "training.handlers.match.collect_choice_samples（黄框选项页采集：整帧+卡片裁图+OCR+几何）",
        "build": "dev", "default": True, "install_default": False,
        "config": None, "cleanup": "manual",
    },
    "dev": {
        "writer": "tools/check_pages / replay_frames / check_behavior / mcp/shot / mcp/diag",
        "build": "dev", "default": True, "install_default": False,
        "config": None, "cleanup": "manual",
    },
    "captures": {
        "writer": "tools/codex_catalog_build / tools/mcp/codex_harvest",
        "build": "dev", "default": True, "install_default": False,
        "config": None, "cleanup": "manual",
    },
    "history": {
        "writer": "tools/probe_history",
        "build": "dev", "default": True, "install_default": False,
        "config": None, "cleanup": "manual",
    },
    "topbar": {
        "writer": "tools/probe_topbar",
        "build": "dev", "default": True, "install_default": False,
        "config": None, "cleanup": "manual",
    },
    "subject_stamina": {
        "writer": "tools/probe_subject_stamina",
        "build": "dev", "default": True, "install_default": False,
        "config": None, "cleanup": "manual",
    },
    "manual_review": {
        "writer": "tools/manual_record（manual_review_page 读取/导出）",
        "build": "dev", "default": True, "install_default": False,
        "config": None, "cleanup": "manual",
    },
    "mate_ocr": {
        "writer": "tools/mate_label / mate_box_label",
        "build": "dev", "default": True, "install_default": False,
        "config": None, "cleanup": "manual",
    },
    "ocr_review": {
        "writer": "tools/ocr_review_page（写 index.html；目录内历史原图来自已移除的探针）",
        "build": "dev", "default": True, "install_default": False,
        "config": None, "cleanup": "manual",
    },
    "shop_card_probe": {
        "writer": "tools/shop_card_probe",
        "build": "dev", "default": True, "install_default": False,
        "config": None, "cleanup": "manual",
    },
    "run_session": {
        "writer": "tools/watch_run（--out 默认目录及历史 run_session* 输出）",
        "build": "dev", "default": True, "install_default": False,
        "config": None, "cleanup": "manual",
    },
    # 2026-11-10 之前的顶层平铺老目录（当前代码不写顶层，仅 legacy 清理认领；
    # 现役局内同名子目录见上面的 <局ID>/events 等）
    "events": {
        "writer": "legacy 顶层平铺目录（2026-11-10 前，当前代码不再写）",
        "build": "all", "default": False, "install_default": False,
        "config": None, "cleanup": "legacy",
    },
    "unknown": {
        "writer": "legacy 顶层平铺目录（2026-11-10 前，当前代码不再写）",
        "build": "all", "default": False, "install_default": False,
        "config": None, "cleanup": "legacy",
    },
    "unmark": {
        "writer": "legacy 顶层平铺目录（2026-11-10 前，当前代码不再写）",
        "build": "all", "default": False, "install_default": False,
        "config": None, "cleanup": "legacy",
    },
    "debug": {
        "writer": "legacy 顶层平铺目录（2026-11-10 前，当前代码不再写）",
        "build": "all", "default": False, "install_default": False,
        "config": None, "cleanup": "legacy",
    },
    # logs/ 之外的存证根
    "newrecord": {
        "writer": "training.records（boost_records.json 数字始终写；破纪录 jpg 由「自动存图」控制）",
        "build": "all", "default": True, "install_default": True,
        "config": "自动存图", "cleanup": "manual",
    },
    "screenshots": {
        "writer": "ok-script 诊断页截图目录（框架按 7 天/体积上限清；winter_* 开关见 screenshots/winter_*）",
        "build": "all", "default": True, "install_default": True,
        "config": None, "cleanup": "framework",
    },
}


def log_enabled(name, config=None, dev=None):
    """登记表开关的唯一运行时查询口。

    优先级：安装版对 `build="dev"` 一律 False → `config` 里显式存在的 `entry["config"]` 键
    → 按开发版/安装版取 `default` / `install_default`。`dev` 参数只给测试注入用。
    """
    entry = LOG_NAMES[name]
    if dev is None:
        from src.tasks.training import config_spec
        dev = config_spec.is_dev_build()
    if entry["build"] == "dev" and not dev:
        return False
    key = entry["config"]
    if config is not None and key and key in config:
        return bool(config[key])
    return bool(entry["default"] if dev else entry["install_default"])


# ---------- 通用 ----------

def _act(kind, path, size, reason, mode, **extra):
    item = {"kind": kind, "path": path, "size": int(size),
            "reason": reason, "mode": mode}
    item.update(extra)
    return item


def _size_of(path):
    if os.path.isfile(path):
        try:
            return os.path.getsize(path)
        except OSError:
            return 0
    total = 0
    for dirpath, _dirs, files in os.walk(path):
        for name in files:
            try:
                total += os.path.getsize(os.path.join(dirpath, name))
            except OSError:
                pass
    return total


def total_size(log_dir=None):
    """整个 logs/ 的体积（打印/门禁用）。"""
    return _size_of(log_dir or LOG_ROOT)


def _ages(path):
    try:
        return os.path.getmtime(path)
    except OSError:
        return time.time()


# ---------- round：整局存证目录 ----------

def round_parents(log_dir):
    """局目录挂在两处：`logs/`（GUI）和 `logs/mcp/<run_id>/`（MCP）。"""
    parents = [log_dir]
    mcp = os.path.join(log_dir, "mcp")
    try:
        for name in os.listdir(mcp):
            sub = os.path.join(mcp, name)
            if os.path.isdir(sub) and name not in ("connections", "observations"):
                parents.append(sub)
    except OSError:
        pass
    return parents


def is_round_dir(path):
    return (os.path.isdir(path) and ROUND_RE.match(os.path.basename(path))
            and any(os.path.isdir(os.path.join(path, sub)) for sub in ROUND_SUBS))


def round_actions(keep_days, log_dir):
    cutoff = time.time() - keep_days * 86400
    out = []
    for base in round_parents(log_dir):
        try:
            names = os.listdir(base)
        except OSError:
            continue
        for name in names:
            if not ROUND_RE.match(name):
                continue
            path = os.path.join(base, name)
            if not is_round_dir(path) or _ages(path) >= cutoff:
                continue
            out.append(_act("round", path, _size_of(path),
                            f"局目录: 超过 {keep_days} 天", "rmtree"))
    return out


# ---------- clicks：裁行，文件永不删 ----------

def trim_clicks(keep_days, path, cutoff=None):
    """裁掉 `at` 超期的行（写 tmp 再 os.replace）。返回 (删掉行数, 保留行数)。

    `keep_days <= 0` = 不清理（直接返回，别把整份流水删光）。
    """
    if cutoff is None:
        if int(keep_days or 0) <= 0:
            return (0, 0)
        cutoff = time.time() - keep_days * 86400
    try:
        with open(path, encoding="utf-8") as f:
            lines = f.readlines()
    except OSError:
        return (0, 0)
    if not lines:
        return (0, 0)

    def fresh(line):
        try:
            at = json.loads(line).get("at")
        except ValueError:
            return True                      # 解析不了的行保留，别顺手毁证据
        return not isinstance(at, (int, float)) or at >= cutoff

    try:
        oldest = json.loads(lines[0]).get("at")
    except ValueError:
        oldest = None
    if isinstance(oldest, (int, float)) and oldest >= cutoff:
        return (0, len(lines))               # 第一行都没超期 → 不重写

    kept = [line for line in lines if fresh(line)]
    if len(kept) == len(lines):
        return (0, len(lines))
    tmp = path + ".tmp"
    try:
        with open(tmp, "w", encoding="utf-8") as f:
            f.writelines(kept)
        os.replace(tmp, path)
    except OSError:
        try:
            os.remove(tmp)
        except OSError:
            pass
        return (0, len(lines))
    return (len(lines) - len(kept), len(kept))


def clicks_action(keep_days, log_dir):
    path = os.path.join(log_dir, CLICK_LOG)
    if not os.path.isfile(path):
        return []
    cutoff = time.time() - keep_days * 86400
    expiring = 0
    size = 0
    try:
        with open(path, encoding="utf-8", errors="replace") as f:
            for line in f:
                try:
                    at = json.loads(line).get("at")
                except ValueError:
                    continue
                if isinstance(at, (int, float)) and at < cutoff:
                    expiring += 1
                    size += len(line.encode("utf-8"))
    except OSError:
        return []
    if not expiring:
        return []
    return [_act("clicks", path, size,
                 f"点击流水: 超过 {keep_days} 天的行", "trim_lines",
                 keep_days=keep_days, cutoff=cutoff, lines=expiring)]


# ---------- daily：框架按天日志 ----------

def daily_log_actions(keep_days, log_dir):
    cutoff = time.time() - keep_days * 86400
    out = []
    try:
        names = os.listdir(log_dir)
    except OSError:
        return out
    for name in names:
        if not (name.startswith("ok-script") and name.endswith(".log")):
            continue
        match = DATE_RE.search(name)
        if not match:
            continue                          # ok-script.log = 活跃文件，永不删
        try:
            stamp = time.mktime(time.strptime(match.group(1), "%Y-%m-%d"))
        except ValueError:
            continue
        if stamp >= cutoff:
            continue
        path = os.path.join(log_dir, name)
        if not os.path.isfile(path):
            continue
        out.append(_act("daily", path, _size_of(path),
                        f"按天日志: 超过 {keep_days} 天", "remove"))
    return out


# ---------- connection：MCP 连接记录 ----------

def pid_alive(pid, start_time=None):
    """进程还在不在（最好还是同一个实例）；判断不了就当活着，不删。"""
    if not isinstance(pid, int) or pid <= 0:
        return False
    try:
        import psutil
    except ImportError:
        return True
    try:
        proc = psutil.Process(pid)
        if start_time and abs(proc.create_time() - float(start_time)) > 5:
            return False                      # pid 被复用了，旧记录作废
        return True
    except Exception:                         # noqa: BLE001
        return False


def connection_actions(keep_days, log_dir):
    folder = os.path.join(log_dir, "mcp", "connections")
    cutoff = time.time() - keep_days * 86400
    out = []
    try:
        names = os.listdir(folder)
    except OSError:
        return out
    for name in names:
        if not name.endswith(".json"):
            continue
        path = os.path.join(folder, name)
        if _ages(path) >= cutoff:
            continue
        size = _size_of(path)
        try:
            with open(path, encoding="utf-8") as f:
                meta = json.load(f)
            if pid_alive(meta.get("pid"), meta.get("process_start_time")):
                continue
        except (OSError, ValueError):
            pass                              # 读不出来 + 已超期：连接记录不是证据
        out.append(_act("connection", path, size,
                        f"连接记录: 超过 {keep_days} 天且进程已不在", "remove"))
    return out


# ---------- legacy：2026-11-10 之前的平铺目录 ----------

def legacy_actions(legacy_days, log_dir):
    now = time.time()
    out = []
    for name, days, keep_txt in LEGACY:
        keep_days = int(legacy_days.get(name, days) or 0)
        if keep_days <= 0:
            continue
        base = os.path.join(log_dir, name)
        if not os.path.isdir(base):
            continue
        cutoff = now - keep_days * 86400
        patterns = (tuple("*" + ext for ext in IMAGE_EXTS)
                    if keep_txt else ("*",))
        for pattern in patterns:
            for path in glob.glob(os.path.join(base, pattern)):
                if not os.path.isfile(path):
                    continue
                if keep_txt and not path.lower().endswith(IMAGE_EXTS):
                    continue
                if _ages(path) >= cutoff:
                    continue
                out.append(_act("legacy", path, _size_of(path),
                                f"{name}: 超过 {keep_days} 天", "remove"))
    return out


# ---------- cap：总量上限兜底 ----------

#: cap 只管这些顶层存证目录里的图片。reports（冬季/OCR 审查包）和
#: ocr_review / manual_review / mate_ocr（图与同名 json / jsonl 标注配对）
#: 永不进 cap：只删图会毁掉审查包和人工标注，且违反「永不删 logs/reports/」。
CAP_DIRS = ("pre", "subject_panels")


def cap_actions(planned, max_bytes, log_dir):
    """存证截图总量超 `max_bytes` 时，从最老的存证截图开始删到预算内。

    预算只算存证截图本身（不含报告、标注集、txt/json），否则 reports/ 变大
    会把局内存证图 100% 清空也凑不够预算。
    """
    if not max_bytes:
        return []
    picked = {a["path"] for a in planned}
    picked_dirs = tuple(p + os.sep for p in picked if os.path.isdir(p))
    try:
        roots = [os.path.join(log_dir, n) for n in os.listdir(log_dir)
                 if is_round_dir(os.path.join(log_dir, n)) or n in CAP_DIRS]
    except OSError:
        return []
    images = []
    for root in roots:
        for dirpath, _dirs, files in os.walk(root):
            for name in files:
                if not name.lower().endswith(IMAGE_EXTS):
                    continue
                path = os.path.join(dirpath, name)
                if path in picked or (picked_dirs and path.startswith(picked_dirs)):
                    continue
                images.append((_ages(path), path, _size_of(path)))
    have = sum(size for _mtime, _path, size in images)
    if have <= max_bytes:
        return []
    images.sort()
    out = []
    freed = 0
    for _mtime, path, size in images:
        if have - freed <= max_bytes:
            break
        out.append(_act("cap", path, size, "总量上限：最老的存证截图先删", "remove"))
        freed += size
    return out


# ---------- 入口 ----------

def plan(keep_days=3, log_dir=None, *, kinds=ALL,
         legacy_days=None, max_bytes=None):
    """算出「哪些该删」。只读，不改文件。"""
    keep_days = int(keep_days or 0)
    log_dir = log_dir or LOG_ROOT
    if keep_days <= 0:
        return []
    kinds = tuple(kinds)
    actions = []
    if "round" in kinds:
        actions += round_actions(keep_days, log_dir)
    if "clicks" in kinds:
        actions += clicks_action(keep_days, log_dir)
    if "daily" in kinds:
        actions += daily_log_actions(keep_days, log_dir)
    if "connection" in kinds:
        actions += connection_actions(keep_days, log_dir)
    if "legacy" in kinds:
        actions += legacy_actions(legacy_days or {}, log_dir)
    if "cap" in kinds:
        actions += cap_actions(actions, max_bytes, log_dir)
    return actions


def apply(actions):
    """执行 `plan()` 的结果。返回 {"removed": 项数, "freed": 字节, "lines": 裁掉行数}。"""
    removed = 0
    freed = 0
    lines = 0
    for item in actions:
        mode = item["mode"]
        path = item["path"]
        try:
            if mode == "rmtree":
                shutil.rmtree(path)
            elif mode == "trim_lines":
                cut, _kept = trim_clicks(item["keep_days"], path,
                                         item.get("cutoff"))
                lines += cut
            else:
                os.remove(path)
        except OSError:
            continue
        removed += 1
        freed += item["size"]
    return {"removed": removed, "freed": freed, "lines": lines}
