"""ADB 抓帧解码失败的多通道兜底与 MuMu 15 实例名。

2026-12-30 用户实报：MuMu 15（nx_device）adb 通、文本 shell 通，但 910 次
`screencap -p` 全部 `Screencap image decode error`，启动循环一直报未连接。
这里锁住：v1 解码失败依次试 shell,v2（分 stdout/stderr）和 exec:（无 PTY），
成功通道记住；全失败时每台设备只打一次诊断日志。

运行：
    .venv\\Scripts\\python.exe -m unittest tests.test_adb_screencap -v
"""

import os
import sys
import unittest
from types import SimpleNamespace
from unittest import mock

import cv2
import numpy as np

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)

from ok.alas.emulator_windows import EmulatorInstance  # noqa: E402
from ok.device.DeviceManager import DeviceManager  # noqa: E402
from src import config as cfg  # noqa: E402

GOOD_PNG = cv2.imencode('.png', np.zeros((8, 8, 3), dtype=np.uint8))[1].tobytes()
BAD_BYTES = b'<html>error: closed</html>'


class _FakeTransport:
    def __init__(self, data):
        self.data = data
        self.command = None
        self.closed = False

    def send_command(self, cmd):
        self.command = cmd

    def check_okay(self):
        pass

    def read_until_close(self, encoding=None):
        return self.data

    def close(self):
        self.closed = True


class _FakeDevice:
    def __init__(self, serial='127.0.0.1:16384', shell_results=None, v2=None, exec_data=None):
        self.serial = serial
        self.shell_results = list(shell_results if shell_results is not None else [BAD_BYTES])
        self.v2 = v2
        self.exec_data = exec_data
        self.shell_calls = 0
        self.shell2_calls = 0
        self.exec_calls = 0
        self.transport = None

    def shell(self, *args, **kwargs):
        self.shell_calls += 1
        result = self.shell_results.pop(0) if len(self.shell_results) > 1 else self.shell_results[0]
        if isinstance(result, Exception):
            raise result
        return result

    def shell2(self, *args, **kwargs):
        self.shell2_calls += 1
        if isinstance(self.v2, Exception):
            raise self.v2
        return self.v2

    def open_transport(self, timeout=None):
        self.exec_calls += 1
        if isinstance(self.exec_data, Exception):
            raise self.exec_data
        self.transport = _FakeTransport(self.exec_data)
        return self.transport


class _FakeDM:
    def shell_device(self, device, *args, **kwargs):
        return device.shell(*args, **kwargs)


def _v2(stdout=BAD_BYTES, stderr=b'', returncode=0, output=None):
    return SimpleNamespace(stdout=stdout, output=stdout if output is None else output,
                           stderr=stderr, returncode=returncode)


class ScreencapFallbackTest(unittest.TestCase):
    def setUp(self):
        cfg._screencap_channel.clear()
        cfg._screencap_warned.clear()
        self.dm = _FakeDM()

    def test_good_shell_stays_on_v1(self):
        device = _FakeDevice(shell_results=[GOOD_PNG])
        frame = cfg._do_screencap_with_fallback(self.dm, device)
        self.assertEqual(frame.shape, (8, 8, 3))
        self.assertEqual((device.shell2_calls, device.exec_calls), (0, 0))
        self.assertEqual(cfg._screencap_channel, {})

    def test_bad_shell_falls_back_to_shell_v2(self):
        device = _FakeDevice(v2=_v2(stdout=GOOD_PNG))
        frame = cfg._do_screencap_with_fallback(self.dm, device)
        self.assertIsNotNone(frame)
        self.assertEqual(device.exec_calls, 0)
        self.assertEqual(cfg._screencap_channel[device.serial], 'shell_v2')

    def test_bad_shell_and_v2_fall_back_to_exec(self):
        device = _FakeDevice(v2=_v2(stderr=b'boom', returncode=1), exec_data=GOOD_PNG)
        frame = cfg._do_screencap_with_fallback(self.dm, device)
        self.assertIsNotNone(frame)
        self.assertEqual(cfg._screencap_channel[device.serial], 'exec')
        self.assertEqual(device.transport.command, 'exec:screencap -p')
        self.assertTrue(device.transport.closed)

    def test_successful_channel_is_remembered(self):
        device = _FakeDevice(v2=_v2(stdout=GOOD_PNG))
        cfg._do_screencap_with_fallback(self.dm, device)
        cfg._do_screencap_with_fallback(self.dm, device)
        self.assertEqual(device.shell_calls, 1)
        self.assertEqual(device.shell2_calls, 2)

    def test_shell_failure_falls_through_to_exec(self):
        device = _FakeDevice(shell_results=[RuntimeError('device offline')], exec_data=GOOD_PNG)
        frame = cfg._do_screencap_with_fallback(self.dm, device)
        self.assertIsNotNone(frame)
        self.assertEqual(cfg._screencap_channel[device.serial], 'exec')

    def test_all_channels_fail_logs_diagnostic_once(self):
        device = _FakeDevice(v2=_v2(stderr=b'boom', returncode=1), exec_data=BAD_BYTES)
        with mock.patch.object(cfg._logger, 'error') as error:
            self.assertIsNone(cfg._do_screencap_with_fallback(self.dm, device))
            self.assertIsNone(cfg._do_screencap_with_fallback(self.dm, device))
        self.assertEqual(error.call_count, 1)
        message = error.call_args[0][0]
        self.assertIn('Screencap image decode error', message)
        self.assertIn("stderr=b'boom'", message)
        self.assertIn('rc=1', message)
        self.assertIn('head=', message)

    def test_device_none(self):
        self.assertIsNone(cfg._do_screencap_with_fallback(self.dm, None))

    def test_patch_wired_on_device_manager(self):
        self.assertIs(DeviceManager.do_screencap, cfg._do_screencap_with_fallback)


class MuMu15InstanceIdTest(unittest.TestCase):
    def test_mumu15_instance_name(self):
        instance = EmulatorInstance(serial='127.0.0.1:16384', name='MuMuPlayer-15.0-0',
                                    path='D:/MuMu/MuMuPlayer/nx_main/MuMuNxMain.exe')
        self.assertEqual(instance.MuMuPlayer12_id, 0)

    def test_mumu12_and_global_still_work(self):
        self.assertEqual(EmulatorInstance(serial='x', name='MuMuPlayer-12.0-3', path='p').MuMuPlayer12_id, 3)
        self.assertEqual(EmulatorInstance(serial='x', name='MuMuPlayerGlobal-12.0-1', path='p').MuMuPlayer12_id, 1)

    def test_unknown_name_is_none(self):
        self.assertIsNone(EmulatorInstance(serial='x', name='foo', path='p').MuMuPlayer12_id)


if __name__ == '__main__':
    unittest.main()
