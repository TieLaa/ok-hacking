"""pyappify 的更新成功提示只显示一次：环境变量 bootstrap 的行为（2026-12-11）。"""

import os
import tempfile
import unittest

from src.pyappify_notice import mark_pyappify_notice, prepare_pyappify_notice


class PyappifyNotice(unittest.TestCase):

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.marker = os.path.join(self.tmp.name, "seen.txt")
        self.addCleanup(self.tmp.cleanup)

    @staticmethod
    def _env(starting="v0.2.16", app="v0.3.2"):
        return {
            "PYAPPIFY_APP_STARTING_VERSION": starting,
            "PYAPPIFY_APP_VERSION": app,
        }

    def _write_seen(self, version):
        with open(self.marker, "w", encoding="utf-8") as f:
            f.write(version)

    def test_first_launch_shows_then_is_marked(self):
        """第一次更新后照常提示；看到新版本就先记标记，进程被强杀也不会重复提示。"""
        env = self._env()
        self.assertFalse(prepare_pyappify_notice(env, self.marker))
        self.assertEqual(env["PYAPPIFY_APP_STARTING_VERSION"], "v0.2.16")
        self.assertTrue(os.path.exists(self.marker))

        self.assertTrue(mark_pyappify_notice(env, self.marker))

        self.assertTrue(prepare_pyappify_notice(env, self.marker))
        self.assertEqual(env["PYAPPIFY_APP_STARTING_VERSION"], "v0.3.2")

    def test_seen_version_suppresses_notice(self):
        self._write_seen("v0.3.2")
        env = self._env()
        self.assertTrue(prepare_pyappify_notice(env, self.marker))
        self.assertEqual(env["PYAPPIFY_APP_STARTING_VERSION"], "v0.3.2")

    def test_other_version_still_shows(self):
        self._write_seen("v0.3.2")
        env = self._env(starting="v0.3.2", app="v0.3.3")
        self.assertFalse(prepare_pyappify_notice(env, self.marker))
        self.assertEqual(env["PYAPPIFY_APP_STARTING_VERSION"], "v0.3.2")

    def test_no_launcher_environment_is_noop(self):
        env = {}
        self.assertFalse(prepare_pyappify_notice(env, self.marker))
        self.assertFalse(mark_pyappify_notice(env, self.marker))
        self.assertFalse(os.path.exists(self.marker))


if __name__ == "__main__":
    unittest.main()
