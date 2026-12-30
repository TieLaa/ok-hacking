import os
import re

import cv2
import numpy as np
from ok import ConfigOption, Logger

from src.interaction.GirlsInteraction import GirlsInteraction
from src.util.log_noise import install_quiet_filters
from src.util.openvino_telemetry import disable_openvino_telemetry

# ok 的 TaskExecutor 每个调度拍都打一行 `get_task_by_class ...`（整个任务列表的
# repr），debug 模式下会把控制台刷满。过滤器只丢这一行，见 src/util/log_noise.py。
# 落点放在这里：三个入口脚本和 `python -m ok ... --config src.config:config`
# 都会 import 本模块，是唯一能覆盖全部启动路径的单点（细节见该模块 docstring）。
install_quiet_filters()

# OpenVINO 遥测在国内网络下会把退出流程卡死（线程栈见 shutdown_thread_dumps.txt），
# 必须在 OCR 初始化前关掉。同样靠本模块的 import 时机覆盖所有启动路径。
disable_openvino_telemetry()

# ok-script 3.0.34 的 onnxocr 初始化仍不透传 det_limit_side_len（只传
# use_npu/use_openvino，可选透传 npu_short_lines/share_inputs）；
# `ocr.params.det_limit_side_len` 到不了引擎（引擎默认 960）。
# 这里在导入时给 ONNXPaddleOcr 补默认值，让 live 和离线工具用同一个缩放上限；
# 不改 ok-script 本体，换版本后这个补丁会自然失效（那时再看新版本是否已支持 params）。
from src.ocr_tuning import DET_LIMIT_SIDE_LEN  # noqa: E402

try:
    from onnxocr.onnx_paddleocr import ONNXPaddleOcr as _ONNXPaddleOcr  # noqa: E402

    _orig_ocr_init = _ONNXPaddleOcr.__init__

    def _ocr_init_with_det_limit(self, *args, **kwargs):
        kwargs.setdefault("det_limit_side_len", DET_LIMIT_SIDE_LEN)
        _orig_ocr_init(self, *args, **kwargs)

    _ONNXPaddleOcr.__init__ = _ocr_init_with_det_limit
except ImportError:
    pass

# ok-script 3.0.34（2026-12-27 核对上游 master 就是该 tag）未修：DeviceManager 只要有
# windows 段就把默认 capture 定成 'windows'，而 do_start 的非 windows 设备分支仍按
# capture == 'windows' 走窗口抓帧（WGC）。用 MuMu/ADB 模拟器的新装用户因此去抓模拟器窗口，
# 窗口没有新帧时启动报 `Capture failed`（2026-12-26 用户实报）。
# 这里在每次 do_start 前把不属于当前设备的 capture 回退成该设备可用列表的第一个
# （MuMu → adb；手动选过的 ipc 保留；PC 窗口设备不动）。上游修了以后可删。
from ok.device.DeviceManager import DeviceManager as _DeviceManager  # noqa: E402

_logger = Logger.get_logger(__name__)


def fallback_capture(preferred, capture, available):
    """非 windows 设备不接受别的设备残留的 capture 值（如新装默认的 windows）。"""
    if preferred and preferred.get('device') != 'windows' and available and capture not in available:
        return available[0]
    return capture


def _fix_device_capture(device_manager):
    preferred = device_manager.get_preferred_device()
    if preferred is None and device_manager.device_dict:
        device_manager.set_preferred_device()
        preferred = device_manager.get_preferred_device()
    if preferred is None or preferred.get('device') == 'windows':
        return
    current = device_manager.config.get('capture')
    fixed = fallback_capture(preferred, current, device_manager.available_capture_methods(preferred))
    if fixed != current:
        _logger.info(f'capture {current!r} -> {fixed!r} for {preferred.get("device")} device')
        device_manager.config['capture'] = fixed


_orig_device_do_start = _DeviceManager.do_start


def _do_start_with_capture_fix(self, *args, **kwargs):
    _fix_device_capture(self)
    return _orig_device_do_start(self, *args, **kwargs)


_DeviceManager.do_start = _do_start_with_capture_fix

# ok-script 3.0.35（2026-12-28 核对上游 master）未修：DeviceManager.do_refresh 把「扫模拟器、
# 扫手机、扫 PC 窗口、扫浏览器」四步塞进同一个 try，且 adb 排在 PC 窗口之前。adb 不可用时
# （连不上的 127.0.0.1:5037 会被本机过滤层静默丢弃 SYN，adb start-server 卡到超时，抛的是
# subprocess.TimeoutExpired 而不是 AdbError）refresh_phones 直接把异常抛出来，后面的
# update_pc_device 永远跑不到 —— 游戏窗口开着，设备下拉框却是空的，点开始报「未选择游戏窗口」
# （2026-12-28 用户实报）。这里把不吃 adb 的窗口/浏览器提前先收尾一次，adb 失败后本次运行
# 熔断；保存的首选是模拟器/手机时仍先扫 adb，避免首选被 PC 窗口占位符顶掉。上游修了以后可删。
from ok.core.events import communicate as _communicate  # noqa: E402

_adb_scan_failed = False


def _refresh_finish(device_manager):
    """do_refresh 原来的收尾：同步设备状态并通知 UI 重读设备列表。"""
    if device_manager.exit_event.is_set():
        return
    try:
        device_manager.do_start(notify=False)
    finally:
        _communicate.adb_devices.emit(True)


def _scan_adb(device_manager, current):
    """扫模拟器和手机，返回是否扫到了新的 adb 设备；失败一次就本轮运行不再碰 adb。"""
    global _adb_scan_failed
    if _adb_scan_failed:
        return False

    def adb_imeis():
        return {imei for imei, device in device_manager.device_dict.items()
                if device.get('device') == 'adb'}

    before = adb_imeis()
    try:
        device_manager.refresh_emulators(current)
        device_manager.refresh_phones(current)
    except Exception as e:
        _adb_scan_failed = True
        _logger.warning(f'adb scan failed, skip adb until restart: {e}')
    # 模拟器可能已经进表、手机扫描才超时：仍要按增量报 found，收尾才能把新设备推给 UI
    return bool(adb_imeis() - before)


def _pc_pick_is_placeholder(device_manager):
    """首选是没连上的 PC 窗口占位符、但有 adb 设备连着：该交还自动选择。

    原来 adb 设备先入表、PC 占位符最后入表，set_preferred_device 的「最后一个
    connected 胜出」会选中模拟器；这里调了顺序，补一次等价选择。
    """
    preferred = device_manager.get_preferred_device()
    if preferred is None or preferred.get('device') != 'windows' or preferred.get('connected'):
        return False
    return any(device.get('connected') for device in device_manager.device_dict.values()
               if device.get('device') == 'adb')


_orig_device_do_refresh = _DeviceManager.do_refresh


def _do_refresh_with_fast_pc(self, current=False):
    if self.adb_capture_config is None:
        return _orig_device_do_refresh(self, current)
    try:
        self.update_pc_device()
        self.update_browser_device()
    except Exception as e:
        _logger.error(f'window refresh error {e}')
    preferred_before = self.config.get('preferred') or ''
    adb_preferred = bool(preferred_before) and preferred_before != 'browser' \
        and preferred_before != 'pc' and not preferred_before.startswith('pc_')
    if not adb_preferred:
        _refresh_finish(self)
    # 首选为空时框架原本会全量扫 adb（还没有首选可跳过）；上面的收尾已经把 PC 占位符
    # 设成首选，若继续透传 current 会把这些扫描全部跳过，模拟器就再也进不了设备表。
    found = _scan_adb(self, current if preferred_before else False)
    if found and _pc_pick_is_placeholder(self):
        self.config['preferred'] = ''
    if adb_preferred or found:
        _refresh_finish(self)


_DeviceManager.do_refresh = _do_refresh_with_fast_pc

# ok-script 3.0.35 的 DeviceManager.do_screencap 只走 shell:（v1）一条通道，stdout/stderr
# 混在一起且受设备端 PTY 换行影响；解码失败只打一行 "Screencap image decode error" 就把
# 字节丢了。2026-12-30 用户实报 MuMu 15（nx_device）：adb_imei 取得出、910 次 screencap
# 全解码失败，启动循环一直报「MuMu安卓设备未连接」。这里在 v1 失败后依次用 shell,v2
# （stdout/stderr 分离 + returncode）和 exec:（等价 adb exec-out，无 PTY）重试，成功的
# 通道记住，之后直接走它；全失败时每台设备只打一次诊断（长度 / 头部 / stderr / rc）。
# 上游修了以后可删。
_screencap_channel = {}   # device.serial -> 上次成功的通道（'shell_v2' / 'exec'）
_screencap_warned = set()  # 已打过全通道失败诊断的 serial
_SCREENCAP_CHANNELS = ('shell', 'shell_v2', 'exec')


def _decode_screencap(data):
    if not data:
        return None
    return cv2.imdecode(np.frombuffer(data, dtype=np.uint8), cv2.IMREAD_COLOR)


def _screencap_diag(data, stderr=b'', returncode=None):
    data = data or b''
    stderr = stderr or b''
    return f'len={len(data)} head={data[:16].hex()} stderr={stderr[:200]!r} rc={returncode}'


def _exec_out_screencap(device):
    """adb exec-out 等价：exec: 服务不分配 PTY（避开换行转换），超时与 v1 一致 10s。"""
    transport = device.open_transport(timeout=10)
    try:
        transport.send_command('exec:screencap -p')
        transport.check_okay()
        return transport.read_until_close(encoding=None)
    finally:
        transport.close()


def _screencap_once(device_manager, device, channel):
    """返回 (data, stderr, returncode)，异常留给调用方记录。"""
    if channel == 'shell':
        return device_manager.shell_device(device, 'screencap -p', encoding=None, timeout=10), b'', None
    if channel == 'shell_v2':
        result = device.shell2('screencap -p', encoding=None, timeout=10, v2=True)
        # 设备不支持 shell_v2 时 adbutils 会退回 v1：此时只有 output（混流），stdout 为空
        return (result.stdout or result.output or b''), (result.stderr or b''), result.returncode
    return _exec_out_screencap(device), b'', None


def _do_screencap_with_fallback(self, device):
    if device is None:
        return None
    serial = getattr(device, 'serial', None)
    preferred = _screencap_channel.get(serial)
    channels = ([preferred] + [c for c in _SCREENCAP_CHANNELS if c != preferred]
                if preferred else list(_SCREENCAP_CHANNELS))
    failures = []
    for channel in channels:
        try:
            data, stderr, returncode = _screencap_once(self, device, channel)
        except Exception as e:  # noqa: BLE001
            failures.append(f'{channel}: error={str(e)[:200]!r}')
            continue
        frame = _decode_screencap(data)
        if frame is not None:
            if channel == 'shell':
                _screencap_channel.pop(serial, None)
            else:
                _screencap_channel[serial] = channel
            return frame
        failures.append(f'{channel}: {_screencap_diag(data, stderr, returncode)}')
    if serial not in _screencap_warned:
        _screencap_warned.add(serial)
        _logger.error('Screencap image decode error, probably disconnected: ' + ' | '.join(failures))
    return None


_DeviceManager.do_screencap = _do_screencap_with_fallback

# ok-script 3.0.35 的 MuMuPlayer12_id 只认实例名 `MuMuPlayer-12.0-N`（含 Global / 方舟特供），
# MuMu 15（nx_device，实例名 MuMuPlayer-15.0-0）返回 None → get_emulator_exe 拼 `-v None`，
# 且在打包版无控制台时 print 抛 OSError [Errno 22]（2026-12-30 用户实报，日志
# `Cannot get MuMu instance index from name MuMuPlayer-15.0-0`）。这里放宽版本号段。
from ok.alas import emulator_base as _emulator_base  # noqa: E402

_orig_mumu_instance_id = _emulator_base.EmulatorInstanceBase.MuMuPlayer12_id


def _mumu_instance_id(self):
    value = _orig_mumu_instance_id.__get__(self, type(self))
    if value is not None:
        return value
    match = re.search(r'MuMuPlayer(?:Global)?-[\d.]+-(\d+)', self.name)
    return int(match.group(1)) if match else None


_emulator_base.EmulatorInstanceBase.MuMuPlayer12_id = property(_mumu_instance_id)

version = "dev"
#不需要修改version, Github Action打包会自动修改

gui_config = {
    'type': 'qt',
    'window_size': {
        'width': 1200,
        'height': 800,
        'min_width': 600,
        'min_height': 450,
    },
}

key_config_option = ConfigOption('Game Hotkey Config', { #全局配置示例
    'Echo Key': 'q',
    'Liberation Key': 'r',
    'Resonance Key': 'e',
    'Tool Key': 't',
}, description='In Game Hotkey for Skills')


def make_bottom_right_black(frame): #可选. 某些游戏截图时遮挡UID使用
    """
    Changes a portion of the frame's pixels at the bottom right to black.

    Args:
        frame: The input frame (NumPy array) from OpenCV.

    Returns:
        The modified frame with the bottom-right corner blackened.  Returns the original frame
        if there's an error (e.g., invalid frame).
    """
    try:
        height, width = frame.shape[:2]  # Get height and width

        # Calculate the size of the black rectangle
        black_width = int(0.13 * width)
        black_height = int(0.025 * height)

        # Calculate the starting coordinates of the rectangle
        start_x = width - black_width
        start_y = height - black_height

        # Create a black rectangle (NumPy array of zeros)
        black_rect = np.zeros((black_height, black_width, frame.shape[2]), dtype=frame.dtype)  # Ensure same dtype

        # Replace the bottom-right portion of the frame with the black rectangle
        frame[start_y:height, start_x:width] = black_rect

        return frame
    except Exception as e:
        print(f"Error processing frame: {e}")
        return frame

config = {
    'custom_tasks':True, # enable creating and editing custom tasks
    'debug': False,  # Optional, default: False
    'gui': gui_config,
    # 「监控」页：自定义 Tab，布局在 configs/monitor_layout.json；
    # 数据/动作在 MonitorTab，渲染层是 kit 版（2026-12-08 起唯一监控页）。
    'custom_tabs': [["src.ui.MonitorKitTab", "MonitorKitTab"]],
    'mcp': {'enabled': False, 'port': 8765, 'artifact_directory': 'logs/mcp'}, # MCP 开发服务器, GUI 内默认关闭, 用 python -m ok mcp 单独起
    'config_folder': 'configs', #最好不要修改
    'global_configs': [key_config_option],
    # 'screenshot_processor': make_bottom_right_black, # 可选：截图时修改 frame（本游戏暂不需要）
    'gui_icon': 'icons/icon.png', #窗口图标, 最好不需要修改文件名
    'wait_until_before_delay': 0,   # 框架不读（3.0.34 仍未引用）；实际生效的是下面的 wait_until_settle_time
    'wait_until_check_delay': 0,    # 框架不读（同上）
    'wait_until_settle_time': 0, #调用 wait_until时候, 在第一次满足条件的时候, 会等待再次检测, 以避免某些滑动动画没到预定位置就在动画路径中被检测到
    'ocr': { #可选, 使用的OCR库
        'lib': 'onnxocr',
        'auto_simplify': True, #自动繁体转简体, 需要 ppocrv6 等可以识别繁体的库
        'params': {
            'use_openvino': True,
            # ok-script 的 OCR 初始化只传 use_npu / use_openvino，这个键对本程序运行期无效。
            # （改用 PP-OCRv6 后也不影响；若要真生效得在离线工具里显式传参，例如
            #  ONNXPaddleOcr(det_limit_side_len=...)，不能靠这里。）
            # 整帧 1463 宽默认会缩到 960，训练场景的小字名字（约 20px→13px）检测常漏。
            # 2026-12-07 离线 72 帧实测（走离线工具手动传参）：名字命中 95.7% → 96.7%
            # （1536 为 98.9%），见 logs/mate_ocr。
            # ok-script 的 OCR 初始化只传 use_npu / use_openvino，这个键本身
            # 到不了引擎；上面的 ONNXPaddleOcr 补丁会把它补成默认值。
            # 离线工具 tools/_ocr.py 读同一个常量（src/ocr_tuning.py）。
            'det_limit_side_len': DET_LIMIT_SIDE_LEN,
        }
    },
    'windows': {  # Windows游戏请填写此设置
        'exe': ['k3_windows_ob.exe'],
        # optional, if set, will search the exe only
        'hwnd_class': 'UnityWndClass', #增加重名检查准确度
        'interaction': [GirlsInteraction], # 只保留实测可用的真鼠标后端（2026-10-29）：PostMessage 对本游戏完全无效，Pynput/PyDirect 需要前台且不能配合 GirlsInteraction 的置前逻辑，列在首页只会让人选错
        # WGC 首选（Win11 build 20348+）；Win10 上 ok-script 的 windows_graphics_available()
        # 直接判不可用，自动回退 BitBlt_RenderFull（PrintWindow + PW_RENDERFULLCONTENT，
        # 2026-11-10 实测与 WGC 逐像素一致、完全遮挡也能抓、13.6ms/帧）。
        # 2026-10-29 收窄成只有 WGC 时误伤了这条回退，导致 Win10 用户报
        # `cant find a usable windows capture`。
        'capture_method': ['WGC', 'BitBlt_RenderFull'],
        'check_hdr': False, # 框架不读（3.0.34 仍未引用）
        'force_no_hdr': False, # 框架不读（同上）
        'require_bg': True # 框架不读（同上）；后台截图实际由上面的 capture_method 顺序保证
    },
    'adb': {  # 模拟器或Android设备请填写此设置, mumu模拟器使用原生截图和input,速度极快. 其他模拟器和真机使用adb,截图速度较慢
        # optional, if set, will start the pacakge and ensure installed
        #'packages': ['com.abc.efg1', 'com.abc.efg1']
    },
    # 'browser': {  # 浏览器游戏请填写此设置；windows、adb、browser 至少配置一个，也可以同时配置多个
    #     'url': 'https://example.com/game',
    #     'nick': 'Browser',
    #     'resolution': (1280, 720),
    # },
    'start_timeout': 120,  # default 60
    'supported_resolution': {
        'ratio': '16:9', #支持的游戏分辨率
        'min_size': (1280, 720), #支持的最低游戏分辨率
        'resize_to': [(2560, 1440), (1920, 1080), (1600, 900), (1280, 720)], #可选, 如果非16:9自动缩放为 resize_to
    },
    'links': {  # 「关于」页与更新卡片里显示的链接
        'default': {
            'github': 'https://github.com/TieLaa/ok-hacking',
            'download': 'https://github.com/TieLaa/ok-hacking/releases',
        }
    },
    'screenshots_folder': "screenshots", #截图存放目录, 每次重新启动会清空目录
    'gui_title': 'ok-hacking',  #窗口标题；实际显示 <gui_title> <version>，version 由 CI 按 tag 注入
    'template_matching': { # 可选, 如使用OpenCV的模板匹配
        'coco_feature_json': os.path.join('assets', 'coco_annotations.json'), #coco格式标记, 需要png图片, 在debug模式运行后, 会对进行切图仅保留被标记部分以减少图片大小
        'default_horizontal_variance': 0.002, #默认x偏移, 查找不传box的时候, 会根据coco坐标, match偏移box内的
        'default_vertical_variance': 0.002, #默认y偏移
        'default_threshold': 0.8, #默认threshold
    },
    'version': version, #版本
    'my_app': ['src.globals', 'Globals'], #可选. 全局单例对象, 可以存放加载的模型, 使用og.my_app调用
    'onetime_tasks': [  # 用户点击触发的任务
        ["src.tasks.TrainingTask", "TrainingTask"],
        ["src.tasks.NationalCupTask", "NationalCupTask"],
        ["src.tasks.TrialTask", "TrialTask"],
        ["src.tasks.InputTestTask", "InputTestTask"],
        ["ok", "DiagnosisTask"],
    ],
    'trigger_tasks': [  # 后台常驻、按间隔自动触发的任务
    ],
}
