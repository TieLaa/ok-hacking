"""让 pyappify 的「更新成功」提示只显示一次。

pyappify 启动器只在更新时写 ``app_starting_version``，之后不会清空；于是每次
启动都被 ok-script 当成「刚更新过」，250ms 后强制切到「关于」页。这里在
``import ok`` 之前把已经提示过的版本对齐，ok-script 就不会再切页。

依赖的是 pyappify 的环境变量契约，不是 ok-script 的内部实现；上方框架升级
不需要改这里。上游修好 ``app_starting_version`` 的清理后，这段会自然失效。
"""

import os
from pathlib import Path

_MARKER = Path(__file__).resolve().parents[1] / "configs" / "pyappify_notice_seen.txt"


def _marker_path(marker_path=None):
    return Path(marker_path) if marker_path is not None else _MARKER


def _env(env):
    return os.environ if env is None else env


def _versions(env):
    app = env.get("PYAPPIFY_APP_VERSION") or ""
    starting = env.get("PYAPPIFY_APP_STARTING_VERSION") or ""
    return app, starting


def _write_marker(version, marker_path=None):
    path = _marker_path(marker_path)
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(version, encoding="utf-8")
        return True
    except OSError:
        return False


def prepare_pyappify_notice(env=None, marker_path=None):
    """当前版本已提示过 → 把 starting 对齐到当前版本；须在 import ok 之前调用。

    首次看到新版本时也会立刻记下标记：提示可能只显示一次，但进程未必能
    “正常退出”到 ``mark_pyappify_notice``（启动器可能直接结束它）。
    """
    env = _env(env)
    app, starting = _versions(env)
    if not app or not starting or app == starting:
        return False
    try:
        seen = _marker_path(marker_path).read_text(encoding="utf-8").strip()
    except OSError:
        seen = ""
    if seen == app:
        env["PYAPPIFY_APP_STARTING_VERSION"] = app
        return True
    _write_marker(app, marker_path)
    return False


def mark_pyappify_notice(env=None, marker_path=None):
    """App 正常退出后记下本次版本，下次启动不再重复提示。"""
    env = _env(env)
    app, starting = _versions(env)
    if not app or not starting:
        return False
    return _write_marker(app, marker_path)
