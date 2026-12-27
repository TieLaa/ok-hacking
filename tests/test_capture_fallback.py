"""模拟器默认抓帧回退：非 windows 设备不吃新装默认的 capture='windows'。

2026-12-26 用户实报：MuMu 模拟器点开始报 Capture failed，日志
`do_start use windows capture None` → WGC 无帧。根因是 ok-script 3.0.34 只要有
windows 段就把默认 capture 定成 'windows'，而 do_start 的非 windows 设备分支直接按它
走窗口抓帧。这里锁住：MuMu/ADB 设备回退到 adb，手动选过的 ipc 保留，PC 窗口设备不动。

运行：
    .venv\\Scripts\\python.exe -m unittest tests.test_capture_fallback -v
"""

import os
import sys
import unittest
from unittest import mock

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)

from ok.device.DeviceManager import DeviceManager  # noqa: E402
from src import config as cfg  # noqa: E402

ADB = {'imei': 'MuMuPlayer-12.0-0', 'device': 'adb'}
PC = {'imei': 'pc_123', 'device': 'windows'}


class _FakeDM:
    """只带 `_fix_device_capture` / 包装器用到的那几个成员。"""

    def __init__(self, preferred, capture, available):
        self.device_dict = {preferred['imei']: preferred} if preferred else {}
        self.config = {'preferred': preferred['imei'] if preferred else '', 'capture': capture}
        self.available = available
        self.prefer_calls = 0

    def get_preferred_device(self):
        return self.device_dict.get(self.config['preferred'])

    def set_preferred_device(self):
        self.prefer_calls += 1
        self.config['preferred'] = next(iter(self.device_dict))

    def available_capture_methods(self, device=None):
        return self.available


class FallbackCaptureTest(unittest.TestCase):
    def test_adb_device_windows_capture_falls_back_to_adb(self):
        dm = _FakeDM(ADB, 'windows', ['adb', 'ipc'])
        cfg._fix_device_capture(dm)
        self.assertEqual(dm.config['capture'], 'adb')

    def test_adb_device_keeps_manual_ipc(self):
        dm = _FakeDM(ADB, 'ipc', ['adb', 'ipc'])
        cfg._fix_device_capture(dm)
        self.assertEqual(dm.config['capture'], 'ipc')

    def test_phone_device_without_ipc_falls_back_to_adb(self):
        dm = _FakeDM(ADB, 'ipc', ['adb'])
        cfg._fix_device_capture(dm)
        self.assertEqual(dm.config['capture'], 'adb')

    def test_windows_device_untouched(self):
        dm = _FakeDM(PC, 'windows', ['WGC', 'BitBlt_RenderFull'])
        cfg._fix_device_capture(dm)
        self.assertEqual(dm.config['capture'], 'windows')
        self.assertEqual(dm.prefer_calls, 0)

    def test_empty_preferred_picks_device_first(self):
        dm = _FakeDM(ADB, 'windows', ['adb'])
        dm.config['preferred'] = ''
        cfg._fix_device_capture(dm)
        self.assertEqual(dm.config['preferred'], ADB['imei'])
        self.assertEqual(dm.config['capture'], 'adb')
        self.assertEqual(dm.prefer_calls, 1)

    def test_no_devices_is_noop(self):
        dm = _FakeDM(None, 'windows', ['adb'])
        cfg._fix_device_capture(dm)
        self.assertEqual(dm.config['capture'], 'windows')
        self.assertEqual(dm.prefer_calls, 0)

    def test_do_start_wrapper_normalizes_before_original(self):
        dm = _FakeDM(ADB, 'windows', ['adb', 'ipc'])
        seen = {}
        with mock.patch.object(cfg, '_orig_device_do_start',
                               lambda self, *a, **k: seen.setdefault('capture', self.config['capture'])):
            result = cfg._do_start_with_capture_fix(dm)
        self.assertEqual(seen['capture'], 'adb')
        self.assertEqual(result, 'adb')

    def test_patch_wired_on_device_manager(self):
        self.assertIs(DeviceManager.do_start, cfg._do_start_with_capture_fix)


if __name__ == '__main__':
    unittest.main()
