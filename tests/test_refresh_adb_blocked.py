"""adb 不可用时 do_refresh 仍要把 PC 窗口收进设备列表。

2026-12-28 用户实报：Windows PC 客户端用户，127.0.0.1:5037 没有监听、也不在系统保留段，
SYN 被本机过滤层静默丢弃，`adb.exe start-server` 卡到 subprocess.TimeoutExpired。上游
DeviceManager.do_refresh 把「模拟器 / 手机 / PC 窗口 / 浏览器」四步塞进同一个 try，刷新手机
一抛异常，后面的 update_pc_device 永远跑不到：游戏窗口开着，设备下拉框却是空的。

用户那台机器的过滤层我们改不了，这里锁住兜底行为：窗口先收、adb 失败后本次运行熔断。

运行：
    .venv\\Scripts\\python.exe -m unittest tests.test_refresh_adb_blocked -v
"""

import os
import subprocess
import sys
import unittest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)

from src import config as cfg  # noqa: E402

TIMEOUT = subprocess.TimeoutExpired('adb.exe start-server', 20.0)
MUMU = 'MuMuPlayer-12.0-0'


class _AliveEvent:
    def is_set(self):
        return False


class _FakeDM:
    """按框架真实语义模拟 `_do_refresh_with_fast_pc` 用到的成员。

    refresh_emulators / refresh_phones 在 current=True 且首选是别的设备时会跳过，
    这正是「先收 PC 窗口再扫 adb」会踩到的坑，必须模拟出来。
    """

    def __init__(self, preferred='', phones_error=None):
        self.adb_capture_config = {}
        self.device_dict = {}
        self.config = {'preferred': preferred}
        self.exit_event = _AliveEvent()
        self.phones_error = phones_error
        self.calls = []

    def get_preferred_device(self):
        return self.device_dict.get(self.config['preferred'])

    def set_preferred_device(self):
        self.config['preferred'] = next(iter(self.device_dict))

    def update_pc_device(self):
        self.calls.append('pc')
        self.device_dict['pc'] = {'imei': 'pc', 'device': 'windows', 'connected': False}

    def update_browser_device(self):
        self.calls.append('browser')

    def _skip_other(self, current, imei):
        preferred = self.get_preferred_device()
        return current and preferred is not None and preferred['imei'] != imei

    def refresh_emulators(self, current=False):
        self.calls.append(('emulators', current))
        if not self._skip_other(current, MUMU):
            self.device_dict[MUMU] = {'imei': MUMU, 'device': 'adb', 'connected': True}

    def refresh_phones(self, current=False):
        self.calls.append(('phones', current))
        if self._skip_other(current, MUMU):
            return
        if self.phones_error:
            raise self.phones_error

    def do_start(self, notify=True):
        self.calls.append('do_start')
        if self.get_preferred_device() is None and self.device_dict:
            self.set_preferred_device()


def _scans(dm, name):
    return [call for call in dm.calls if isinstance(call, tuple) and call[0] == name]


class RefreshAdbBlockedTest(unittest.TestCase):
    def setUp(self):
        cfg._adb_scan_failed = False

    def tearDown(self):
        cfg._adb_scan_failed = False

    def test_pc_window_found_before_adb_finishes(self):
        dm = _FakeDM(phones_error=TIMEOUT)
        cfg._do_refresh_with_fast_pc(dm)
        self.assertIn('pc', dm.calls)
        self.assertIn('do_start', dm.calls, '窗口收进来后必须同步 do_start，否则下拉框还是空')
        self.assertLess(dm.calls.index('pc'), dm.calls.index('do_start'))

    def test_adb_scan_stops_after_first_timeout(self):
        dm = _FakeDM(phones_error=TIMEOUT)
        cfg._do_refresh_with_fast_pc(dm)
        cfg._do_refresh_with_fast_pc(dm)
        self.assertEqual(len(_scans(dm, 'phones')), 1, '熔断后本次运行不再等 20 秒')

    def test_empty_preferred_still_scans_adb_on_current_refresh(self):
        dm = _FakeDM()
        cfg._do_refresh_with_fast_pc(dm, current=True)
        self.assertIn(MUMU, dm.device_dict,
                      '首选为空时框架原本会全量扫 adb，不能因为先收了 PC 占位符就跳过')
        self.assertEqual(_scans(dm, 'emulators'), [('emulators', False)])

    def test_emulator_found_before_phone_timeout_notifies_ui(self):
        dm = _FakeDM(phones_error=TIMEOUT)
        cfg._do_refresh_with_fast_pc(dm)
        self.assertEqual(dm.calls.count('do_start'), 2,
                         '模拟器已进表、手机扫描才超时，仍要再收尾一次推给 UI')

    def test_saved_emulator_still_scans_adb_first(self):
        dm = _FakeDM(preferred=MUMU)
        cfg._do_refresh_with_fast_pc(dm)
        self.assertLess(dm.calls.index(('emulators', False)), dm.calls.index('do_start'),
                        '首选是模拟器时要等 adb 扫完，不能被 PC 窗口占位符顶掉')

    def test_placeholder_pc_yields_to_connected_adb(self):
        dm = _FakeDM(preferred='pc')
        dm.device_dict = {
            'pc': {'imei': 'pc', 'device': 'windows', 'connected': False},
            MUMU: {'imei': MUMU, 'device': 'adb', 'connected': True},
        }
        self.assertTrue(cfg._pc_pick_is_placeholder(dm))

    def test_connected_pc_keeps_itself(self):
        dm = _FakeDM(preferred='pc_1')
        dm.device_dict = {
            'pc_1': {'imei': 'pc_1', 'device': 'windows', 'connected': True},
            MUMU: {'imei': MUMU, 'device': 'adb', 'connected': True},
        }
        self.assertFalse(cfg._pc_pick_is_placeholder(dm))


if __name__ == '__main__':
    unittest.main()
