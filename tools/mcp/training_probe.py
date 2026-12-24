"""MCP：雪原越冬（winter）测试版自动训练探针。

和 `training.py` 同一套业务代码（回大厅 → 校验 → 训练），区别：
- 流程运行中开启冬季未知拦截：未识别商品/扭蛋/页面写入诊断页截图与
  `winter_pending`、`winter_review` 审查包；
- 结束时把本次发现汇总到返回结果。
MCP 跑单次不能停着等人，遇到未知只记录并跳过（计划确认）；界面版开发版会
原地等待推理。
"""

import os

from ok import BaseTask

from src.tasks.TrainingTask import TrainingTask
from src.tasks.training import winter_review

from _harness import borrow, run_registered

STEPS = os.environ.get("OK_MCP_STEPS")
CAPTAIN_FILE = os.path.join("logs", "mcp", "next_captain.json")


def _next_captain():
    try:
        import json
        with open(CAPTAIN_FILE, encoding="utf-8") as f:
            return json.load(f)
    except Exception:                                # noqa: BLE001
        return {}


class Task(BaseTask):

    def reset_to_start(self):
        with borrow(self, TrainingTask, self.artifact_directory) as task:
            return task.reset_to_start()

    def verify_start_state(self):
        with borrow(self, TrainingTask, self.artifact_directory) as task:
            return task.verify_start_state()

    def run(self):
        overrides = {"_winter_probe": True}
        if STEPS:
            overrides["单局最大操作数"] = int(STEPS)
        wanted = _next_captain()
        if wanted.get("captain"):
            overrides["指定队长"] = wanted["captain"]
            self.log_info(f"本次指定队长：{wanted['captain']}")
        task, result = run_registered(self, TrainingTask, overrides)
        findings = list(getattr(task, "_winter_findings", []) or [])
        shelves = list(getattr(task, "_winter_shelves", []) or [])
        report = {
            "steps": task._steps,
            "last_handler": task._last_state,
            "style": task.style,
            "run_returned": result,
            "winter_findings": [(e.get("kind"), e.get("name")) for e in findings],
            "winter_shelves": len(shelves),
            "winter_review": winter_review.write_round_report(task),
        }
        self.log_info(f"冬季探针结果：{report}")
        return report
