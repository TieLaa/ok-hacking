"""训练剧本（东部大师 / 雪原越冬）选择：对应监控页「准备与扭蛋」卡的下拉。

2026-12-30 用户口径：监控页「准备与扭蛋」卡下拉选择训练剧本，
默认「雪原越冬」（排在上面）；运行时锁定不允许更改（下次开始生效）。
配置键仍为 `训练代码`（已落盘兼容，不改名）。
"""

KEY = "训练代码"
EASTERN = "东部大师"
WINTER = "雪原越冬"
OPTIONS = (WINTER, EASTERN)
DEFAULT = WINTER


def value_of(task):
    """当前选择的训练剧本；配置缺失/非法一律回落到默认（雪原越冬）。"""
    if getattr(task, "config", None) is None:
        return DEFAULT
    # 写成 `task.config.get("训练代码")` 是为了过 check_handlers 的配置门禁；
    # 其它地方读写用 season.KEY，两处必须保持一致。
    value = (task.config.get("训练代码") or DEFAULT).strip()
    return value if value in OPTIONS else DEFAULT


def is_winter(task):
    return value_of(task) == WINTER


def is_eastern(task):
    return value_of(task) == EASTERN
