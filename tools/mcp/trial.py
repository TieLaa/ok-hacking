"""MCP 入口：试炼赛（TrialTask，从当前关卡连刷）。

一次性任务**不回大厅**（比赛打到一半点返回会毁局），所以 reset 只确认采集可用。
正常跑到「回到活动地图页」自己停；开发验证用 OK_MCP_TICKS 限制最多拍数
（默认 10，防止当前不在比赛流程时一直转）。
"""

import os

from ok import BaseTask

from src.tasks.TrialTask import TrialTask

from _harness import borrow, run_registered

TICKS = int(os.environ.get("OK_MCP_TICKS", "10"))


class Task(BaseTask):

    def reset_to_start(self):
        with borrow(self, TrialTask, self.artifact_directory) as task:
            return task.reset_to_start()

    def verify_start_state(self):
        with borrow(self, TrialTask, self.artifact_directory) as task:
            return task.verify_start_state()

    def run(self):
        task, result = run_registered(self, TrialTask, {"_max_steps": TICKS})
        assert task._steps >= 1, "试炼赛一拍都没跑起来"
        report = {
            "steps": task._steps,
            "result": result,
            "in_lobby": task.is_lobby(),
            "attempt_dir": getattr(task, "attempt_dir", None) or task.evidence.root,
        }
        self.log_info(f"试炼赛结果：{report}")
        return report
