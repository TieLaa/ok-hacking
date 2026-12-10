"""盯一次训练任务：终端里按「两次点击之间的停顿」逐块输出，超过阈值才打印。

为什么存在（2026-10-26 用户口径）：
    「超过 5 秒没推进说明卡住，立即 debug 并继续推进」。
    2026-12-10 起拆成两层：
    - `--idle`（默认 5 秒）：硬卡死兜底，写 timeline.log / summary.json；
    - `--pause`（默认 1 秒）：两次点击之间的空档超过阈值就打印一块，带
      「命中的 handler / 点了什么 / 页面有没有变 / 是否在让路」，
      用来回答「刚才那 2 秒在干什么」。

数据来源（只读，不点鼠标、不截图、不抢输入）：
    logs/clicks.jsonl   每次点击：时间、handler、目标（以它为分界点）
    logs/run.log        ok-script 日志（GUI 入口写 run.log；MCP/开发版可能写 ok-script.log）

用法：
    python tools/watch_run.py                # 终端里看，停顿阈值 1 秒
    python tools/watch_run.py --pause 0.5    # 更细
    python tools/watch_run.py --demo         # 只看样式，不读日志
    tools\\watch_run.cmd                     # 双击开一个终端窗口

产物（--out 目录）：
    timeline.log   心跳 + stall 记录（格式不变）
    summary.json   结束统计
"""

import argparse
import collections
import json
import os
import re
import shutil
import sys
import time

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)

from tools._console import utf8_stdout  # noqa: E402
from tools.run_timeline import EVENT_NAMES  # noqa: E402

# 这些日志行只是 OCR/等待噪声，不代表流程推进（硬卡死判据用）
NOISE = (
    "ocr_zone", "ocr result negative", "update_window_size", "StartTab",
    "DeviceManager", "hwnd_window", "gpu_driver", "Config:init",
    "removing duplicate", "Window geometry", "openvino", "FeatureSet",
    "本帧没有识别到文字", "ocr failed",
)

# 停顿块里保留的「能解释停顿」的日志行；其余（DEBUG 刷屏）丢掉
SIGNAL_KEYS = (
    "命中 handle_", "left_click ", "页面分类：", "检测到键鼠操作",
    "用户已停手", "准备页：", "开始训练（已扣专注", "进入训练剧本",
    "进入训练核心", "进入选择队友", "进入选择笔记", "没找到按钮",
    "没反应", "没变化", "未知页面", "停止任务", "紧急停止",
)

LOG_RE = re.compile(r"^(\d{4}-\d{2}-\d{2} \d{2}:\d{2}:\d{2}),(\d{3})\s+\w+\s+(.*)$")
OCR_TIME_RE = re.compile(r"\btime: ([\d.]+)")

_ANSI = {
    "dim": "\033[2m", "bold": "\033[1m", "red": "\033[31m",
    "green": "\033[32m", "yellow": "\033[33m", "cyan": "\033[36m",
    "magenta": "\033[35m",
}
_RESET = "\033[0m"

COLOR = False
STATUS_ON = False
_STATUS_LEN = 0


def paint(text, name):
    return f"{_ANSI[name]}{text}{_RESET}" if COLOR else text


def fmt_dur(sec):
    if sec < 10:
        return f"{sec:.2f}s"
    if sec < 60:
        return f"{sec:.1f}s"
    return f"{int(sec // 60)}m{sec % 60:04.1f}s"


def label(rec):
    """clicks.jsonl 一行 → 「handler · 点击目标」；handler 用 run_timeline 的中文表。"""
    state = rec.get("state") or "-"
    name = (rec.get("name") or "").strip()
    human = EVENT_NAMES.get(state) or state.replace("handle_", "")
    return f"{human} · {name}" if name else human


def parse_log(raw):
    """run.log 一行 → (epoch, 'YYYY-mm-dd HH:MM:SS.mmm', message)；认不出返回 None。"""
    m = LOG_RE.match(raw)
    if not m:
        return None
    try:
        epoch = time.mktime(time.strptime(m.group(1), "%Y-%m-%d %H:%M:%S"))
    except ValueError:
        return None
    epoch += int(m.group(2)) / 1000.0
    stamp = f"{m.group(1)}.{m.group(2)}"
    msg = m.group(3)
    if msg.startswith("TaskExecutor "):
        msg = msg[len("TaskExecutor "):]
    head, sep, tail = msg.partition(":")
    if sep and head and " " not in head and len(head) <= 32:
        msg = tail
    return epoch, stamp, msg.strip()


def is_signal(msg):
    return any(k in msg for k in SIGNAL_KEYS)


def line_icon(msg):
    if "left_click" in msg:
        return "▸", "green"
    if "页面分类" in msg:
        return "◇", "cyan"
    if "检测到键鼠操作" in msg or "用户已停手" in msg:
        return "⏸", "magenta"
    if "准备页" in msg:
        return "⏳", "magenta"
    if ("没找到" in msg or "没反应" in msg or "没变化" in msg
            or "停止" in msg or "未知页面" in msg):
        return "!", "red"
    if "开始训练" in msg:
        return "▶", "green"
    return "·", "dim"


def explain(block):
    """从块内的日志行推测这段停顿花在哪：让路 / 等你选人 / 切页 / 识别。"""
    lines = block["lines"]
    for _e, _ts, msg in lines:
        m = re.search(r"本次让路 ([\d.]+) 秒", msg)
        if m:
            return f"让路 {float(m.group(1)):.1f}s（你动过鼠标/键盘）"
    if any("等待用户" in msg for _e, _ts, msg in lines):
        return "等你选人（半自动）"
    start, end = block["start"], block["end"]
    t_page = next((e for e, _ts, msg in lines if "页面分类" in msg), None)
    parts = []
    if t_page is not None and t_page <= end:
        if t_page - start >= 0.05:
            parts.append(f"切页/动画 {t_page - start:.1f}s")
        if end - t_page >= 0.05:
            parts.append(f"识别/决策 {end - t_page:.1f}s")
        if not parts:
            parts.append("点击后立即换页")
    elif t_page is not None:
        parts.append(f"点击→确认 {max(0.0, t_page - end):.1f}s")
    elif any("left_click" in msg for _e, _ts, msg in lines):
        parts.append(f"点击后 {block['gap']:.1f}s（无换页记录）")
    else:
        parts.append(f"识别/决策 {block['gap']:.1f}s")
    if block.get("ocr", 0) >= 0.25:
        parts.append(f"OCR 最长 {block['ocr']:.2f}s")
    return " + ".join(parts)


def clear_status():
    global _STATUS_LEN
    if not STATUS_ON or _STATUS_LEN == 0:
        return
    sys.stdout.write("\r" + " " * _STATUS_LEN + "\r")
    sys.stdout.flush()
    _STATUS_LEN = 0


def status(text):
    global _STATUS_LEN
    if not STATUS_ON:
        return
    width = max(40, shutil.get_terminal_size((100, 24)).columns - 1)
    text = text[:width]
    pad = " " * max(0, width - len(text))
    sys.stdout.write("\r" + text + pad)
    sys.stdout.flush()
    _STATUS_LEN = width


def emit(line=""):
    clear_status()
    print(line)


def short_ts(ts):
    """'YYYY-mm-dd HH:MM:SS.mmm' → 'HH:MM:SS.mmm'；演示数据已经是短格式。"""
    return ts[11:] if len(ts) > 12 else ts


def render_block(block):
    gap = block["gap"]
    hot = gap >= 2.0 or "让路" in explain(block)
    head = f' {block["start_iso"]} → {block["end_iso"]}   {fmt_dur(gap):>7}'
    if hot:
        head += "   " + paint("⚠", "yellow")
    emit(paint("─" * 68, "dim"))
    emit(paint(head, "bold"))
    emit(f'   {block["from"]} → {block["to"]}')
    for _epoch, ts, msg in block["lines"][:8]:
        icon, color = line_icon(msg)
        emit(f"   {short_ts(ts)}  {paint(icon, color)} {msg}")
    if len(block["lines"]) > 8:
        emit(paint(f'   … 另有 {len(block["lines"]) - 8} 行', "dim"))
    emit("   " + paint("拆解：", "dim") + explain(block))


def _secs(ts):
    """演示数据用：'HH:MM:SS.mmm' → 秒。"""
    h, m, s = ts.split(":")
    return int(h) * 3600 + int(m) * 60 + float(s)


def demo():
    """只打印样式，不读日志。块里的数据是 2026-12-10 00:31 实跑抄出来的。"""
    emit(paint("═" * 68, "cyan"))
    emit(paint(" ok-hacking 停顿监控   样式预览（--demo）", "bold"))
    emit(paint(" 日志 run.log · 点击 clicks.jsonl · 停顿阈值 1.0s", "dim"))
    emit(paint("═" * 68, "cyan"))
    blocks = [
        {
            "start": _secs("00:31:20.059"), "end": _secs("00:31:21.521"),
            "start_iso": "00:31:20.059", "end_iso": "00:31:21.521",
            "gap": 1.462, "ocr": 0.20,
            "from": "启动", "to": "大厅 · 训练",
            "lines": [
                (_secs("00:31:20.949"), "00:31:20.949", "页面分类：? → lobby"),
                (_secs("00:31:21.147"), "00:31:21.147", "命中 handle_lobby（第 1 步）"),
                (_secs("00:31:21.147"), "00:31:21.147", "进入训练剧本"),
            ],
        },
        {
            "start": _secs("00:31:28.025"), "end": _secs("00:31:32.040"),
            "start_iso": "00:31:28.025", "end_iso": "00:31:32.040",
            "gap": 4.015, "ocr": 0.0,
            "from": "选队长筛选 · 确定", "to": "选队长 · 和歌初咲",
            "lines": [
                (_secs("00:31:28.026"), "00:31:28.026",
                 "检测到键鼠操作 → 暂停，等你停手 3.0 秒后继续"),
                (_secs("00:31:30.936"), "00:31:30.936",
                 "用户已停手 3.0 秒 → 恢复挂机（本次让路 2.9 秒）"),
            ],
        },
        {
            "start": _secs("00:31:36.058"), "end": _secs("00:31:37.581"),
            "start_iso": "00:31:36.058", "end_iso": "00:31:37.581",
            "gap": 1.523, "ocr": 0.31,
            "from": "选队长 · 下一步", "to": "选队友 · 下一步",
            "lines": [
                (_secs("00:31:37.062"), "00:31:37.062", "命中 handle_team（第 9 步）"),
                (_secs("00:31:37.062"), "00:31:37.062", "进入选择笔记/器材"),
                (_secs("00:31:37.574"), "00:31:37.574", "页面分类：team → note_study"),
            ],
        },
        {
            "start": _secs("00:31:39.039"), "end": _secs("00:31:40.388"),
            "start_iso": "00:31:39.039", "end_iso": "00:31:40.388",
            "gap": 1.349, "ocr": 0.23,
            "from": "选笔记 · 下一步", "to": "选器材 · 下一步",
            "lines": [
                (_secs("00:31:39.963"), "00:31:39.963", "命中 handle_equipment（第 11 步）"),
                (_secs("00:31:39.963"), "00:31:39.963", "器材：下一步"),
                (_secs("00:31:40.382"), "00:31:40.382", "页面分类：equipment → story_arrow"),
            ],
        },
    ]
    for block in blocks:
        render_block(block)
    status(" 点击 12 · 停顿 4 · 最后 00:31:41 handle_confirm_team · 距上次点击 0.4s")
    print()


def read_new(path, offset):
    """从 offset 往后读新内容，返回 (新行列表, 新 offset)。"""
    try:
        size = os.path.getsize(path)
    except OSError:
        return [], offset
    # 日志轮转/截断：新文件比 offset 小 → 回到文件头重读。
    # 2026-11-13 17:04 run.log 轮转（run.log → run.log.1，新文件从 0 写），
    # watch_run 继续用旧偏移 seek，永远读不到新日志 → 误报 hard stall。
    if size < offset:
        offset = 0
    try:
        with open(path, "rb") as f:
            f.seek(offset)
            data = f.read()
    except OSError:
        return [], offset
    if not data:
        return [], offset
    return data.decode("utf-8", "replace").splitlines(), offset + len(data)


def main():
    global COLOR, STATUS_ON
    utf8_stdout()

    ap = argparse.ArgumentParser()
    ap.add_argument("--out", default=os.path.join(ROOT, "logs", "run_session"))
    # GUI 入口写 logs/ok-script.log，但 ok 自己的 FileHandler 缺席时由
    # src/util/log_fallback.py 接管写 logs/run.log（2026-11-13 实跑就是这种）。
    ap.add_argument("--log", default=None,
                    help="日志文件；默认取 run.log / ok-script.log 里更新的那个")
    # 安装版的运行目录在 %LOCALAPPDATA% 旁边（D:\\ok-hacking\\data\\...\\working），
    # 点击流水不在仓库 logs/ 下；外部观察安装版时要显式指过来。
    ap.add_argument("--clicks", default=None,
                    help="点击流水；默认 logs/clicks.jsonl（安装版在 working/logs 下）")
    ap.add_argument("--idle", type=float, default=5.0,
                    help="硬卡死：这么久没有点击/非噪声日志就记一条 stall")
    ap.add_argument("--pause", type=float, default=1.0,
                    help="两次点击间隔超过这么多秒就打印一个停顿块")
    ap.add_argument("--heartbeat", type=float, default=30.0)
    # 断流兜底：日志和点击同时停了这么久 → 判「彻底卡死」，主动退出叫醒盯的人
    # （锁屏/游戏被全遮挡时 WGC 收不到新帧，任务不会报错，只会安静冻结）。
    ap.add_argument("--max-stall", type=float, default=600.0)
    # MCP 入口跑的任务没有「主动停止」日志？有；但**失败**只写 status.json，
    # 所以额外盯这个文件，到终态就退出（2026-11-13 夜间用）。
    ap.add_argument("--status", default=None, help="MCP run 的 status.json 路径")
    ap.add_argument("--timeout", type=float, default=4 * 3600)
    ap.add_argument("--demo", action="store_true", help="只打印样式，不读日志")
    ap.add_argument("--no-color", action="store_true")
    args = ap.parse_args()

    COLOR = (sys.stdout.isatty() and not args.no_color
             and not os.environ.get("NO_COLOR"))
    STATUS_ON = sys.stdout.isatty()

    if args.demo:
        demo()
        return 0

    os.makedirs(args.out, exist_ok=True)
    candidates = [os.path.join(ROOT, "logs", "run.log"),
                  os.path.join(ROOT, "logs", "ok-script.log")]
    existing = [p for p in candidates if os.path.exists(p)]
    log_path = args.log or (max(existing, key=os.path.getmtime) if existing else candidates[1])
    click_path = args.clicks or os.path.join(ROOT, "logs", "clicks.jsonl")
    timeline_path = os.path.join(args.out, "timeline.log")
    summary_path = os.path.join(args.out, "summary.json")

    log_off = os.path.getsize(log_path) if os.path.exists(log_path) else 0
    click_off = os.path.getsize(click_path) if os.path.exists(click_path) else 0

    started = time.time()
    last_progress = started
    last_beat = 0.0
    last_line = ""
    last_state = ""
    clicks = 0
    pauses = 0
    stalls = []
    stall_open = False
    reason = "unknown"
    finished = False
    prev_click = None
    recent = collections.deque(maxlen=800)   # (epoch, 时间戳, 消息)
    ocr_recent = collections.deque(maxlen=400)  # (epoch, OCR 秒)

    def write(line):
        with open(timeline_path, "a", encoding="utf-8") as f:
            f.write(line + "\n")

    write(f"# watch start {time.strftime('%Y-%m-%d %H:%M:%S')} idle={args.idle}s")

    emit(paint("═" * 68, "cyan"))
    emit(paint(" ok-hacking 停顿监控", "bold")
         + paint(f"   {time.strftime('%H:%M')} 开始", "dim"))
    emit(paint(f" 日志 {log_path}", "dim"))
    emit(paint(f" 点击 {click_path} · 停顿阈值 {args.pause}s · Ctrl+C 退出", "dim"))
    emit(paint("═" * 68, "cyan"))

    try:
        while time.time() - started < args.timeout:
            now = time.time()

            new_clicks, click_off = read_new(click_path, click_off)
            for raw in new_clicks:
                raw = raw.strip()
                if not raw:
                    continue
                try:
                    rec = json.loads(raw)
                except json.JSONDecodeError:
                    continue
                clicks += 1
                last_state = f"{rec.get('state') or '-'} ({rec.get('x')},{rec.get('y')})"
                last_progress = now
                stall_open = False
                click = {
                    "at": float(rec.get("at") or now),
                    "iso": rec.get("iso") or time.strftime("%H:%M:%S"),
                    "state": rec.get("state") or "",
                    "name": rec.get("name") or "",
                }
                if prev_click is not None:
                    gap = click["at"] - prev_click["at"]
                    if gap >= args.pause:
                        lo, hi = prev_click["at"] - 0.02, click["at"] + 0.02
                        lines = [(e, ts, msg) for e, ts, msg in recent
                                 if lo <= e <= hi]
                        ocr = max((v for e, v in ocr_recent if lo <= e <= hi),
                                  default=0.0)
                        pauses += 1
                        render_block({
                            "start": prev_click["at"], "end": click["at"],
                            "start_iso": prev_click["iso"], "end_iso": click["iso"],
                            "gap": gap, "ocr": ocr,
                            "from": label(prev_click), "to": label(click),
                            "lines": lines,
                        })
                prev_click = click

            new_logs, log_off = read_new(log_path, log_off)
            for raw in new_logs:
                if "ocr_zone" in raw:
                    parsed = parse_log(raw)
                    m = OCR_TIME_RE.search(raw)
                    if parsed and m:
                        try:
                            ocr_recent.append((parsed[0], float(m.group(1))))
                        except ValueError:
                            pass
                    continue
                if any(n in raw for n in NOISE):
                    continue
                last_line = raw.rstrip()
                last_progress = now
                stall_open = False
                parsed = parse_log(raw)
                if parsed and is_signal(parsed[2]):
                    recent.append(parsed)
                if "task finished without ui" in raw:
                    finished = True
                    reason = "task finished"
                elif "达到最大操作数" in raw:
                    reason = "max steps"
                elif "连续 3 轮" in raw or "已经 3 轮" in raw:
                    reason = "stuck 3 rounds"
                elif "紧急停止" in raw:
                    reason = "emergency stop"
                elif "主动停止" in raw:
                    # 任务自己判定危险并停下（如「队长池里没有 X」）：GUI 不会自动重启，
                    # 必须立刻让外部知道，不能等到 --timeout 才发现（2026-11-13 实跑）。
                    reason = "task self-stopped"
                    finished = True
                elif "ok:quit app" in raw:
                    # App 被关掉：日志不会再长，继续等只会误报 hard stall（2026-11-15 实跑）。
                    reason = "app quit"
                    finished = True

            idle = now - last_progress
            if idle > args.idle and not stall_open:
                stall_open = True
                stalls.append({"at": time.strftime("%H:%M:%S"), "idle": round(idle, 1),
                               "last": last_line[-160:]})
                write(f"[{time.strftime('%H:%M:%S')}] STALL idle={idle:.1f}s 最后一行: {last_line[-160:]}")
                emit(paint(f"[{time.strftime('%H:%M:%S')}] STALL {idle:.1f}s 无推进  "
                           f"最后一行: {last_line[-160:]}", "red"))

            if idle >= args.max_stall:
                reason = f"hard stall {int(idle)}s"
                write(f"[{time.strftime('%H:%M:%S')}] HARD STALL idle={idle:.1f}s "
                      f"最后一行: {last_line[-160:]}")
                finished = True
                break

            if now - last_beat >= args.heartbeat:
                last_beat = now
                write(f"[{time.strftime('%H:%M:%S')}] alive step_state={last_state} "
                      f"clicks={clicks} idle={idle:.1f}s stalls={len(stalls)}")

            if args.status:
                try:
                    with open(args.status, encoding="utf-8") as f:
                        state = json.load(f).get("state") or ""
                except (OSError, ValueError):
                    state = ""
                if state in ("succeeded", "failed", "cancelled"):
                    reason = f"mcp run {state}"
                    write(f"[{time.strftime('%H:%M:%S')}] MCP RUN {state}")
                    finished = True
                    break

            if finished:
                break

            since_click = now - (prev_click["at"] if prev_click else started)
            status(f" 点击 {clicks} · 停顿 {pauses} · 最后 {last_state or '-'} "
                   f"· 距上次点击 {since_click:.1f}s")
            time.sleep(1.0)
    except KeyboardInterrupt:
        reason = "interrupted"

    # 退出时最后一段还没等到下一次点击：也打出来（卡死/超时最该看的就是它）
    if prev_click is not None:
        now = time.time()
        gap = now - prev_click["at"]
        if gap >= args.pause:
            lo, hi = prev_click["at"] - 0.02, now + 0.02
            lines = [(e, ts, msg) for e, ts, msg in recent if lo <= e <= hi]
            ocr = max((v for e, v in ocr_recent if lo <= e <= hi), default=0.0)
            pauses += 1
            render_block({
                "start": prev_click["at"], "end": now,
                "start_iso": prev_click["iso"], "end_iso": "现在",
                "gap": gap, "ocr": ocr,
                "from": label(prev_click), "to": "（未点击）",
                "lines": lines,
            })

    summary = {
        "started": time.strftime("%Y-%m-%d %H:%M:%S", time.localtime(started)),
        "ended": time.strftime("%Y-%m-%d %H:%M:%S"),
        "seconds": round(time.time() - started, 1),
        "clicks": clicks,
        "pauses": pauses,
        "stalls": stalls,
        "stall_count": len(stalls),
        "last_state": last_state,
        "last_line": last_line[-200:],
        "reason": reason if finished or reason == "interrupted" else "timeout",
    }
    with open(summary_path, "w", encoding="utf-8") as f:
        json.dump(summary, f, ensure_ascii=False, indent=2)
    write(f"# watch end {summary['ended']} clicks={clicks} pauses={pauses} "
          f"stalls={len(stalls)} reason={summary['reason']}")
    emit(paint(f" 结束：{summary['reason']} · 点击 {clicks} · 停顿 {pauses} "
               f"· 硬卡死 {len(stalls)}", "bold"))
    print(json.dumps(summary, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    sys.exit(main())
