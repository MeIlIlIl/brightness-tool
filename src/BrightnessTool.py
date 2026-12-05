"""显示器亮度调节 —— 纯 Win32 自绘，模仿系统音量面板外观。

设计（对照系统音量面板）
------------------------
  * 细线轨道（2px 灰色）
  * 已选部分用系统强调色
  * 圆形手柄（强调色，白描边）
  * 右侧大号数值
  * 左侧图标
  * 面板从任务栏向上弹出

为什么自绘
----------
  * msctls_trackbar32 是 Win95 时代的老控件，默认主题下是三角形手柄
  * Tk / WPF 在 DPI 和外观上都不符合要求
  * GDI 自绘能精确控制每个像素

DPI
---
  必须声明 DPI 感知，否则 Win32 返回物理像素而窗口用逻辑像素，位置会错。
  这里声明 PER_MONITOR_AWARE_V2，全程用物理像素。

亮度原理
--------
  改显卡 gamma ramp：
    >= 50%  线性缩放（末值 >= 32768，驱动接受，对比度不变）
    <  50%  gamma 曲线（端点固定 0/65535，驱动接受，对比度会加深）
  必须检查 SetDeviceGammaRamp 返回值并读回验证。
"""
from __future__ import annotations

import ctypes
import ctypes.wintypes as w
import json
import math
import os
import sys
import time
from pathlib import Path
from typing import Dict, List, Optional, Tuple

user32 = ctypes.WinDLL("user32", use_last_error=True)
gdi32 = ctypes.WinDLL("gdi32", use_last_error=True)
shell32 = ctypes.WinDLL("shell32", use_last_error=True)
kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)

# ---------------------------------------------------------------------------
# DPI 感知（必须在创建任何窗口前）
# ---------------------------------------------------------------------------

try:
    _shcore = ctypes.WinDLL("shcore", use_last_error=True)
    _shcore.SetProcessDpiAwarenessContext.argtypes = (ctypes.c_void_p,)
    _shcore.SetProcessDpiAwarenessContext.restype = w.BOOL
    # PER_MONITOR_AWARE_V2 = -4
    _shcore.SetProcessDpiAwarenessContext(ctypes.c_void_p(-4))
except (OSError, AttributeError):
    try:
        user32.SetProcessDPIAware()
    except AttributeError:
        pass

# ---------------------------------------------------------------------------
# 常量
# ---------------------------------------------------------------------------

RAMP_SIZE = 256 * 3
MIN_PCT = 50          # 驱动要求白点 >= 32768，即亮度 >= 50%
MAX_PCT = 100
LINEAR_MIN_PCT = 50          # 驱动要求白点 >= 32768，即亮度 >= 50%

WM_CREATE = 0x0001
WM_DESTROY = 0x0002
WM_CLOSE = 0x0010
WM_PAINT = 0x000F
WM_ERASEBKGND = 0x0014
WM_COMMAND = 0x0111
WM_CTLCOLORSTATIC = 0x0138
WM_DISPLAYCHANGE = 0x007E
WM_HOTKEY = 0x0312
WM_APP = 0x8000
WM_TRAY = WM_APP + 1
WM_LBUTTONDOWN = 0x0201
WM_LBUTTONUP = 0x0202
WM_MOUSEMOVE = 0x0200
WM_RBUTTONUP = 0x0205
WM_CONTEXTMENU = 0x007B
WM_ACTIVATE = 0x0006
WM_KEYDOWN = 0x0100
WM_SETFONT = 0x0030
WM_TIMER = 0x0113

WA_INACTIVE = 0
VK_ESCAPE = 0x1B

WS_POPUP = 0x80000000
WS_CHILD = 0x40000000
WS_VISIBLE = 0x10000000
WS_CLIPCHILDREN = 0x02000000
WS_EX_TOPMOST = 0x00000008
WS_EX_TOOLWINDOW = 0x00000080
SS_LEFT = 0x0000
SS_RIGHT = 0x0002
SS_CENTER = 0x0001
SS_NOPREFIX = 0x0080
BS_PUSHBUTTON = 0x0000

SW_HIDE = 0
SW_SHOW = 5
SWP_NOSIZE = 0x0001
SWP_NOMOVE = 0x0002
SWP_NOZORDER = 0x0004
SWP_NOACTIVATE = 0x0010

MF_STRING = 0x0000
MF_SEPARATOR = 0x0800
MF_GRAYED = 0x0001
TPM_RIGHTBUTTON = 0x0002
TPM_RETURNCMD = 0x0100

NIM_ADD, NIM_MODIFY, NIM_DELETE, NIM_SETVERSION = 0, 1, 2, 4
NIF_MESSAGE, NIF_ICON, NIF_TIP = 0x01, 0x02, 0x04
NIF_GUID, NIF_SHOWTIP = 0x20, 0x80
NOTIFYICON_VERSION_4 = 4

MOD_CONTROL, MOD_ALT = 0x0002, 0x0001
VK_UP, VK_DOWN = 0x26, 0x28

TRANSPARENT = 1
OPAQUE = 2

CONFIG_DIR = Path(os.environ.get("LOCALAPPDATA", ".")) / "BrightnessTool"
CONFIG_FILE = CONFIG_DIR / "config.json"
TRAY_GUID = "{A7F3B2C1-8D4E-4F9A-B6C3-2E1D0A5F8B47}"

# 面板尺寸（物理像素）
PANEL_W = 400
ROW_H = 56
TITLE_H = 44
BOTTOM_PAD = 10

# 滑块几何
SLIDER_ICON_W = 40
SLIDER_VALUE_W = 64
SLIDER_PAD = 14
TRACK_H = 2
THUMB_R = 9

LRESULT = ctypes.c_ssize_t
WNDPROC = ctypes.WINFUNCTYPE(LRESULT, ctypes.c_void_p, w.UINT,
                             ctypes.c_size_t, ctypes.c_ssize_t)

# ---------------------------------------------------------------------------
# Win32 绑定
# ---------------------------------------------------------------------------

user32.CreateWindowExW.argtypes = (
    w.DWORD, w.LPCWSTR, w.LPCWSTR, w.DWORD,
    ctypes.c_int, ctypes.c_int, ctypes.c_int, ctypes.c_int,
    ctypes.c_void_p, ctypes.c_void_p, ctypes.c_void_p, ctypes.c_void_p)
user32.CreateWindowExW.restype = ctypes.c_void_p
user32.DestroyWindow.argtypes = (ctypes.c_void_p,)
user32.DestroyWindow.restype = w.BOOL
user32.ShowWindow.argtypes = (ctypes.c_void_p, ctypes.c_int)
user32.ShowWindow.restype = w.BOOL
user32.SetWindowPos.argtypes = (ctypes.c_void_p, ctypes.c_void_p,
                                ctypes.c_int, ctypes.c_int,
                                ctypes.c_int, ctypes.c_int, w.UINT)
user32.SetWindowPos.restype = w.BOOL
user32.GetWindowRect.argtypes = (ctypes.c_void_p, ctypes.POINTER(w.RECT))
user32.GetWindowRect.restype = w.BOOL
user32.GetClientRect.argtypes = (ctypes.c_void_p, ctypes.POINTER(w.RECT))
user32.GetClientRect.restype = w.BOOL
user32.SetWindowTextW.argtypes = (ctypes.c_void_p, w.LPCWSTR)
user32.SetWindowTextW.restype = w.BOOL
user32.GetWindowTextW.argtypes = (ctypes.c_void_p, w.LPCWSTR, ctypes.c_int)
user32.GetWindowTextW.restype = ctypes.c_int
user32.PostQuitMessage.argtypes = (ctypes.c_int,)
user32.SendMessageW.argtypes = (ctypes.c_void_p, w.UINT, ctypes.c_size_t,
                                ctypes.c_ssize_t)
user32.SendMessageW.restype = LRESULT
user32.DefWindowProcW.argtypes = (ctypes.c_void_p, w.UINT, ctypes.c_size_t,
                                  ctypes.c_ssize_t)
user32.DefWindowProcW.restype = LRESULT
user32.RegisterClassW.argtypes = (ctypes.c_void_p,)
user32.RegisterClassW.restype = w.ATOM
user32.GetMessageW.argtypes = (ctypes.POINTER(w.MSG), ctypes.c_void_p,
                               w.UINT, w.UINT)
user32.GetMessageW.restype = w.BOOL
user32.TranslateMessage.argtypes = (ctypes.POINTER(w.MSG),)
user32.DispatchMessageW.argtypes = (ctypes.POINTER(w.MSG),)
user32.DispatchMessageW.restype = LRESULT
user32.GetCursorPos.argtypes = (ctypes.POINTER(w.POINT),)
user32.GetCursorPos.restype = w.BOOL
user32.SetForegroundWindow.argtypes = (ctypes.c_void_p,)
user32.SetForegroundWindow.restype = w.BOOL
user32.GetSystemMetrics.argtypes = (ctypes.c_int,)
user32.GetSystemMetrics.restype = ctypes.c_int
user32.IsWindow.argtypes = (ctypes.c_void_p,)
user32.IsWindow.restype = w.BOOL
user32.InvalidateRect.argtypes = (ctypes.c_void_p, ctypes.POINTER(w.RECT), w.BOOL)
user32.InvalidateRect.restype = w.BOOL
user32.UpdateWindow.argtypes = (ctypes.c_void_p,)
user32.UpdateWindow.restype = w.BOOL
user32.SetCapture.argtypes = (ctypes.c_void_p,)
user32.SetCapture.restype = ctypes.c_void_p
user32.ReleaseCapture.argtypes = ()
user32.ReleaseCapture.restype = w.BOOL
user32.CreatePopupMenu.restype = w.HMENU
user32.AppendMenuW.argtypes = (w.HMENU, w.UINT, ctypes.c_size_t, w.LPCWSTR)
user32.AppendMenuW.restype = w.BOOL
user32.TrackPopupMenu.argtypes = (w.HMENU, w.UINT, ctypes.c_int, ctypes.c_int,
                                  ctypes.c_int, ctypes.c_void_p, ctypes.c_void_p)
user32.TrackPopupMenu.restype = ctypes.c_int
user32.DestroyMenu.argtypes = (w.HMENU,)
user32.RegisterHotKey.argtypes = (ctypes.c_void_p, ctypes.c_int, w.UINT, w.UINT)
user32.RegisterHotKey.restype = w.BOOL
user32.UnregisterHotKey.argtypes = (ctypes.c_void_p, ctypes.c_int)
user32.EnumDisplayDevicesW.argtypes = (w.LPCWSTR, w.DWORD, ctypes.c_void_p, w.DWORD)
user32.EnumDisplayDevicesW.restype = w.BOOL
user32.CreateIconIndirect.argtypes = (ctypes.c_void_p,)
user32.CreateIconIndirect.restype = ctypes.c_void_p
user32.DestroyIcon.argtypes = (ctypes.c_void_p,)
user32.DestroyIcon.restype = w.BOOL
user32.BeginPaint.argtypes = (ctypes.c_void_p, ctypes.c_void_p)
user32.BeginPaint.restype = w.HDC
user32.EndPaint.argtypes = (ctypes.c_void_p, ctypes.c_void_p)
user32.EndPaint.restype = w.BOOL
user32.FillRect.argtypes = (w.HDC, ctypes.POINTER(w.RECT), ctypes.c_void_p)
user32.FillRect.restype = ctypes.c_int
user32.GetDC.argtypes = (ctypes.c_void_p,)
user32.GetDC.restype = w.HDC
user32.ReleaseDC.argtypes = (ctypes.c_void_p, w.HDC)
user32.ReleaseDC.restype = ctypes.c_int

gdi32.CreateDCW.argtypes = (w.LPCWSTR, w.LPCWSTR, w.LPCWSTR, ctypes.c_void_p)
gdi32.CreateDCW.restype = w.HDC
gdi32.DeleteDC.argtypes = (w.HDC,)
gdi32.DeleteDC.restype = w.BOOL
gdi32.GetDeviceGammaRamp.argtypes = (w.HDC, ctypes.c_void_p)
gdi32.GetDeviceGammaRamp.restype = w.BOOL
gdi32.SetDeviceGammaRamp.argtypes = (w.HDC, ctypes.c_void_p)
gdi32.SetDeviceGammaRamp.restype = w.BOOL
gdi32.CreateSolidBrush.argtypes = (w.COLORREF,)
gdi32.CreateSolidBrush.restype = ctypes.c_void_p
gdi32.CreatePen.argtypes = (ctypes.c_int, ctypes.c_int, w.COLORREF)
gdi32.CreatePen.restype = ctypes.c_void_p
gdi32.SelectObject.argtypes = (w.HDC, ctypes.c_void_p)
gdi32.SelectObject.restype = ctypes.c_void_p
gdi32.DeleteObject.argtypes = (ctypes.c_void_p,)
gdi32.DeleteObject.restype = w.BOOL
gdi32.Ellipse.argtypes = (w.HDC, ctypes.c_int, ctypes.c_int,
                          ctypes.c_int, ctypes.c_int)
gdi32.Ellipse.restype = w.BOOL
gdi32.Rectangle.argtypes = (w.HDC, ctypes.c_int, ctypes.c_int,
                            ctypes.c_int, ctypes.c_int)
gdi32.Rectangle.restype = w.BOOL
gdi32.MoveToEx.argtypes = (w.HDC, ctypes.c_int, ctypes.c_int, ctypes.c_void_p)
gdi32.MoveToEx.restype = w.BOOL
gdi32.LineTo.argtypes = (w.HDC, ctypes.c_int, ctypes.c_int)
gdi32.LineTo.restype = w.BOOL
gdi32.CreateFontW.argtypes = (ctypes.c_int, ctypes.c_int, ctypes.c_int,
                              ctypes.c_int, ctypes.c_int, w.DWORD, w.DWORD,
                              w.DWORD, w.DWORD, w.DWORD, w.DWORD, w.DWORD,
                              w.DWORD, w.LPCWSTR)
gdi32.CreateFontW.restype = ctypes.c_void_p
gdi32.SetTextColor.argtypes = (w.HDC, w.COLORREF)
gdi32.SetTextColor.restype = w.COLORREF
gdi32.SetBkMode.argtypes = (w.HDC, ctypes.c_int)
gdi32.SetBkMode.restype = ctypes.c_int

# DrawTextW 在 user32，不在 gdi32
user32.DrawTextW.argtypes = (w.HDC, w.LPCWSTR, ctypes.c_int,
                             ctypes.POINTER(w.RECT), w.UINT)
user32.DrawTextW.restype = ctypes.c_int

gdi32.CreateBitmap.argtypes = (ctypes.c_int, ctypes.c_int, w.UINT, w.UINT,
                               ctypes.c_void_p)
gdi32.CreateBitmap.restype = ctypes.c_void_p
gdi32.GetStockObject.argtypes = (ctypes.c_int,)
gdi32.GetStockObject.restype = ctypes.c_void_p

kernel32.GetModuleHandleW.argtypes = (w.LPCWSTR,)
kernel32.GetModuleHandleW.restype = ctypes.c_void_p

shell32.Shell_NotifyIconW.argtypes = (w.DWORD, ctypes.c_void_p)
shell32.Shell_NotifyIconW.restype = w.BOOL


# ---------------------------------------------------------------------------
# 结构体
# ---------------------------------------------------------------------------

class WNDCLASSW(ctypes.Structure):
    _fields_ = [
        ("style", w.UINT), ("lpfnWndProc", ctypes.c_void_p),
        ("cbClsExtra", ctypes.c_int), ("cbWndExtra", ctypes.c_int),
        ("hInstance", ctypes.c_void_p), ("hIcon", ctypes.c_void_p),
        ("hCursor", ctypes.c_void_p), ("hbrBackground", ctypes.c_void_p),
        ("lpszMenuName", w.LPCWSTR), ("lpszClassName", w.LPCWSTR),
    ]


class PAINTSTRUCT(ctypes.Structure):
    _fields_ = [("hdc", w.HDC), ("fErase", w.BOOL),
                ("rcPaint", w.RECT), ("fRestore", w.BOOL),
                ("fIncUpdate", w.BOOL), ("rgbReserved", ctypes.c_byte * 32)]


class DISPLAY_DEVICEW(ctypes.Structure):
    _fields_ = [
        ("cb", w.DWORD), ("DeviceName", w.WCHAR * 32),
        ("DeviceString", w.WCHAR * 128), ("StateFlags", w.DWORD),
        ("DeviceID", w.WCHAR * 128), ("DeviceKey", w.WCHAR * 128),
    ]


class GUID(ctypes.Structure):
    _fields_ = [("Data1", w.DWORD), ("Data2", w.WORD), ("Data3", w.WORD),
                ("Data4", ctypes.c_ubyte * 8)]


class NOTIFYICONDATAW(ctypes.Structure):
    _fields_ = [
        ("cbSize", w.DWORD), ("hWnd", ctypes.c_void_p), ("uID", w.UINT),
        ("uFlags", w.UINT), ("uCallbackMessage", w.UINT),
        ("hIcon", ctypes.c_void_p), ("szTip", w.WCHAR * 128),
        ("dwState", w.DWORD), ("dwStateMask", w.DWORD),
        ("szInfo", w.WCHAR * 256), ("uVersion", w.UINT),
        ("szInfoTitle", w.WCHAR * 64), ("dwInfoFlags", w.DWORD),
        ("guidItem", GUID), ("hBalloonIcon", ctypes.c_void_p),
    ]


class ICONINFO(ctypes.Structure):
    _fields_ = [("fIcon", w.BOOL), ("xHotspot", w.DWORD), ("yHotspot", w.DWORD),
                ("hbmMask", ctypes.c_void_p), ("hbmColor", ctypes.c_void_p)]


def guid_from_string(s: str) -> GUID:
    h = s.strip("{}").replace("-", "")
    return GUID(
        int(h[0:8], 16), int(h[8:12], 16), int(h[12:16], 16),
        (ctypes.c_ubyte * 8)(*[int(h[i:i + 2], 16) for i in range(16, 32, 2)]))


def rgb(r: int, g: int, b: int) -> int:
    """COLORREF = 0x00BBGGRR"""
    return (b << 16) | (g << 8) | r


# ---------------------------------------------------------------------------
# 主题色
# ---------------------------------------------------------------------------

def load_accent() -> Tuple[int, int, int]:
    try:
        import winreg
        with winreg.OpenKey(
                winreg.HKEY_CURRENT_USER,
                r"Software\Microsoft\Windows\CurrentVersion\Explorer\Accent") as k:
            val, _ = winreg.QueryValueEx(k, "AccentColorMenu")
            r = val & 0xFF
            g = (val >> 8) & 0xFF
            b = (val >> 16) & 0xFF
            if r + g + b > 0:
                return (r, g, b)
    except (OSError, ValueError):
        pass
    return (0, 153, 188)


ACCENT = load_accent()
C_BG = rgb(245, 245, 245)
C_BG_CARD = rgb(255, 255, 255)
C_TRACK = rgb(200, 200, 200)
C_TEXT = rgb(31, 31, 31)
C_TEXT_DIM = rgb(110, 110, 110)
C_LINE = rgb(225, 225, 225)

# ---------------------------------------------------------------------------
# 字体
# ---------------------------------------------------------------------------

FONT_TITLE: Optional[int] = None
FONT_TEXT: Optional[int] = None
FONT_VALUE: Optional[int] = None
BRUSH_BG: Optional[int] = None


def create_fonts() -> None:
    global FONT_TITLE, FONT_TEXT, FONT_VALUE, BRUSH_BG
    # DPI 缩放后的字号：系统 DPI / 96
    dpi = 96
    try:
        hdc = user32.GetDC(None)
        if hdc:
            dpi = gdi32.GetDeviceCaps(hdc, 88)   # LOGPIXELSX
            user32.ReleaseDC(None, hdc)
    except Exception:  # noqa: BLE001
        pass
    s = dpi / 96.0

    FONT_TITLE = gdi32.CreateFontW(int(-13 * s), 0, 0, 0, 400, 0, 0, 0,
                                  0x86, 0, 0, 0, 0, "Microsoft YaHei UI")
    FONT_TEXT = gdi32.CreateFontW(int(-12 * s), 0, 0, 0, 400, 0, 0, 0,
                                 0x86, 0, 0, 0, 0, "Microsoft YaHei UI")
    FONT_VALUE = gdi32.CreateFontW(int(-20 * s), 0, 0, 0, 300, 0, 0, 0,
                                  0x86, 0, 0, 0, 0, "Segoe UI")
    BRUSH_BG = gdi32.CreateSolidBrush(C_BG)


gdi32.GetDeviceCaps.argtypes = (w.HDC, ctypes.c_int)
gdi32.GetDeviceCaps.restype = ctypes.c_int


# ---------------------------------------------------------------------------
# gamma
# ---------------------------------------------------------------------------

def build_ramp(percent: int) -> ctypes.Array:
    """按亮度生成 gamma ramp —— 真正的亮度调节（降低白点）。

    纯线性缩放：
        输出 = 输入 × (亮度/100)
        黑点保持 0，白点 = 65535 × 亮度/100

    这是亮度调节，不是对比度调节：
      * 亮度：黑仍是黑，白变暗 → 整幅画面按比例变暗
      * 对比度：黑白都不变，只有中间调变化（我之前的错误实现）

    驱动限制（实测精确测定）
    ----------------------
    NVIDIA 驱动要求 ramp 末值（白点）**必须 >= 32768**，否则整个写入被拒绝：

        100%  白点 65535  生效
         70%  白点 45874  生效
         50%  白点 32768  生效    ← 下限
         49%  白点 32112  拒绝
         30%  白点 19660  拒绝

    因此亮度下限锁定在 50%。这是驱动限制，无法绕过。
    """
    percent = max(MIN_PCT, min(MAX_PCT, int(percent)))
    scale = percent / 100.0
    ramp = (ctypes.c_ushort * RAMP_SIZE)()
    for ch in range(3):
        base = ch * 256
        for i in range(256):
            ramp[base + i] = max(0, min(65535, int(round(i * 257 * scale))))
    return ramp


class Display:
    def __init__(self, devname: str, label: str) -> None:
        self.devname = devname
        self.label = label
        self.percent = 100
        self.hdc: Optional[int] = None
        self.original: Optional[ctypes.Array] = None

    def open(self) -> bool:
        if self.hdc:
            return True
        h = gdi32.CreateDCW(self.devname, None, None, None)
        if not h:
            return False
        self.hdc = h
        buf = (ctypes.c_ushort * RAMP_SIZE)()
        if gdi32.GetDeviceGammaRamp(h, ctypes.byref(buf)):
            self.original = buf
        return True

    def set_brightness(self, percent: int) -> bool:
        if not self.open() or self.hdc is None:
            return False
        ramp = build_ramp(percent)
        if not gdi32.SetDeviceGammaRamp(self.hdc, ctypes.byref(ramp)):
            return False
        back = (ctypes.c_ushort * RAMP_SIZE)()
        if gdi32.GetDeviceGammaRamp(self.hdc, ctypes.byref(back)):
            if abs(back[128] - ramp[128]) > 300:
                return False
        self.percent = percent
        return True

    def close(self) -> None:
        if self.hdc:
            if self.original is not None:
                gdi32.SetDeviceGammaRamp(self.hdc, ctypes.byref(self.original))
            gdi32.DeleteDC(self.hdc)
            self.hdc = None


def enum_displays() -> List[Display]:
    out: List[Display] = []
    i = 0
    while True:
        dd = DISPLAY_DEVICEW()
        dd.cb = ctypes.sizeof(DISPLAY_DEVICEW)
        if not user32.EnumDisplayDevicesW(None, i, ctypes.byref(dd), 0):
            break
        i += 1
        if not (dd.StateFlags & 0x1):
            continue
        mon_id = ""
        j = 0
        while True:
            md = DISPLAY_DEVICEW()
            md.cb = ctypes.sizeof(DISPLAY_DEVICEW)
            if not user32.EnumDisplayDevicesW(dd.DeviceName, j, ctypes.byref(md), 0):
                break
            j += 1
            if md.DeviceID:
                mon_id = md.DeviceID
                break
        mid = (mon_id or "").upper()
        if "BOE" in mid:
            label = "笔记本内屏"
        elif "SGT" in mid:
            label = "外接屏"
        elif mid:
            label = f"显示器 {mid[8:16]}"
        else:
            label = dd.DeviceName.replace("\\\\.\\", "")
        out.append(Display(dd.DeviceName, label))
    return out


def load_config() -> Dict[str, int]:
    try:
        data = json.loads(CONFIG_FILE.read_text(encoding="utf-8"))
        if isinstance(data, dict):
            return {str(k): int(v) for k, v in data.items()
                    if isinstance(v, (int, float))}
    except (OSError, ValueError):
        pass
    return {}


def save_config(displays: List[Display]) -> None:
    try:
        CONFIG_DIR.mkdir(parents=True, exist_ok=True)
        CONFIG_FILE.write_text(
            json.dumps({d.devname: d.percent for d in displays}, indent=2),
            encoding="utf-8")
    except OSError:
        pass


# ---------------------------------------------------------------------------
# 自绘滑块窗口类
# ---------------------------------------------------------------------------

class SliderState:
    """单个滑块的状态。"""

    def __init__(self, hwnd: int, display: Display, on_change) -> None:
        self.hwnd = hwnd
        self.display = display
        self.on_change = on_change
        self.dragging = False
        self.hover = False


SLIDERS: Dict[int, SliderState] = {}
SLIDER_CLASS = "BrtSlider"
PANEL_CLASS = "BrtPanel"
MAIN_CLASS = "BrtMain"

_proc_slider = WNDPROC(lambda h, m, wp, lp: 0)


def _slider_x_from_value(st: SliderState, value: int, width: int) -> int:
    span = width - 2 * SLIDER_PAD
    ratio = (value - MIN_PCT) / (MAX_PCT - MIN_PCT)
    return SLIDER_PAD + int(ratio * span)


def _slider_value_from_x(st: SliderState, x: int, width: int) -> int:
    span = width - 2 * SLIDER_PAD
    ratio = (x - SLIDER_PAD) / span if span else 0.0
    ratio = max(0.0, min(1.0, ratio))
    return int(round(MIN_PCT + ratio * (MAX_PCT - MIN_PCT)))


def slider_wndproc(hwnd, msg, wparam, lparam):
    try:
        st = SLIDERS.get(hwnd)
        if st is None:
            return user32.DefWindowProcW(hwnd, msg, wparam, lparam)

        if msg == WM_PAINT:
            ps = PAINTSTRUCT()
            hdc = user32.BeginPaint(hwnd, ctypes.byref(ps))
            rc = w.RECT()
            user32.GetClientRect(hwnd, ctypes.byref(rc))
            width = rc.right
            cy = (rc.bottom - rc.top) // 2

            # 背景
            br = gdi32.CreateSolidBrush(C_BG)
            user32.FillRect(hdc, ctypes.byref(rc), br)
            gdi32.DeleteObject(br)

            x0 = SLIDER_PAD
            x1 = width - SLIDER_PAD
            xv = _slider_x_from_value(st, st.display.percent, width)

            # 轨道（细线）
            pen = gdi32.CreatePen(0, TRACK_H, C_TRACK)
            old = gdi32.SelectObject(hdc, pen)
            gdi32.MoveToEx(hdc, x0, cy, None)
            gdi32.LineTo(hdc, x1, cy)
            gdi32.SelectObject(hdc, old)
            gdi32.DeleteObject(pen)

            # 已选部分（强调色，稍粗）
            if xv > x0:
                pen = gdi32.CreatePen(0, TRACK_H + 2, rgb(*ACCENT))
                old = gdi32.SelectObject(hdc, pen)
                gdi32.MoveToEx(hdc, x0, cy, None)
                gdi32.LineTo(hdc, xv, cy)
                gdi32.SelectObject(hdc, old)
                gdi32.DeleteObject(pen)

            # 手柄（圆形，强调色 + 白描边）
            r = THUMB_R + (2 if (st.dragging or st.hover) else 0)
            br = gdi32.CreateSolidBrush(rgb(*ACCENT))
            old = gdi32.SelectObject(hdc, br)
            pen = gdi32.CreatePen(0, 2, rgb(255, 255, 255))
            oldp = gdi32.SelectObject(hdc, pen)
            gdi32.Ellipse(hdc, xv - r, cy - r, xv + r, cy + r)
            gdi32.SelectObject(hdc, old)
            gdi32.SelectObject(hdc, oldp)
            gdi32.DeleteObject(br)
            gdi32.DeleteObject(pen)

            user32.EndPaint(hwnd, ctypes.byref(ps))
            return 0

        if msg == WM_ERASEBKGND:
            return 1

        if msg == WM_LBUTTONDOWN:
            st.dragging = True
            user32.SetCapture(hwnd)
            x = lparam & 0xFFFF
            if x > 0x7FFF:
                x -= 0x10000
            rc = w.RECT()
            user32.GetClientRect(hwnd, ctypes.byref(rc))
            v = _slider_value_from_x(st, x, rc.right)
            st.on_change(st, v)
            user32.InvalidateRect(hwnd, None, False)
            return 0

        if msg == WM_MOUSEMOVE:
            x = lparam & 0xFFFF
            if x > 0x7FFF:
                x -= 0x10000
            if st.dragging:
                rc = w.RECT()
                user32.GetClientRect(hwnd, ctypes.byref(rc))
                v = _slider_value_from_x(st, x, rc.right)
                st.on_change(st, v)
                user32.InvalidateRect(hwnd, None, False)
            else:
                if not st.hover:
                    st.hover = True
                    user32.InvalidateRect(hwnd, None, False)
            return 0

        if msg == WM_LBUTTONUP:
            if st.dragging:
                st.dragging = False
                user32.ReleaseCapture()
                user32.InvalidateRect(hwnd, None, False)
            return 0

        return user32.DefWindowProcW(hwnd, msg, wparam, lparam)
    except Exception as exc:  # noqa: BLE001
        print(f"[slider] {exc}", flush=True)
        return 0


_proc_slider = WNDPROC(slider_wndproc)

# ---------------------------------------------------------------------------
# 主应用
# ---------------------------------------------------------------------------

class App:
    def __init__(self) -> None:
        self.displays: List[Display] = []
        self.hwnd_main: Optional[int] = None
        self.hwnd_panel: Optional[int] = None
        self.nid: Optional[NOTIFYICONDATAW] = None
        self._guid = guid_from_string(TRAY_GUID)
        self._hicon: Optional[int] = None
        self._value_labels: List[int] = []
        self._slider_hwnds: List[int] = []
        self._closing = False
        self._proc_main = WNDPROC(self._wndproc_main)
        self._proc_panel = WNDPROC(self._wndproc_panel)

    # -- 初始化 ------------------------------------------------------
    def _register_classes(self) -> None:
        hinst = kernel32.GetModuleHandleW(None)
        for name, proc in ((MAIN_CLASS, self._proc_main),
                           (PANEL_CLASS, self._proc_panel),
                           (SLIDER_CLASS, _proc_slider)):
            wc = WNDCLASSW()
            wc.lpfnWndProc = ctypes.cast(proc, ctypes.c_void_p)
            wc.hInstance = hinst
            wc.lpszClassName = name
            wc.hbrBackground = BRUSH_BG
            user32.RegisterClassW(ctypes.byref(wc))

    def _refresh(self) -> None:
        for d in self.displays:
            d.close()
        saved = load_config()
        self.displays = enum_displays()
        for d in self.displays:
            pct = saved.get(d.devname, 100)
            d.percent = max(MIN_PCT, min(MAX_PCT, pct))
            d.set_brightness(d.percent)

    # -- 托盘 --------------------------------------------------------
    def _add_tray(self) -> bool:
        nid = NOTIFYICONDATAW()
        nid.cbSize = ctypes.sizeof(NOTIFYICONDATAW)
        nid.hWnd = self.hwnd_main
        nid.uID = 0
        nid.uFlags = NIF_MESSAGE | NIF_ICON | NIF_TIP | NIF_GUID | NIF_SHOWTIP
        nid.uCallbackMessage = WM_TRAY
        nid.guidItem = self._guid
        self._hicon = self._make_icon(32, 100)
        nid.hIcon = self._hicon
        nid.szTip = "显示器亮度"
        self.nid = nid
        ok = shell32.Shell_NotifyIconW(NIM_ADD, ctypes.byref(nid))
        if not ok:
            nid.uFlags = NIF_MESSAGE | NIF_ICON | NIF_TIP
            nid.uID = 1
            ok = shell32.Shell_NotifyIconW(NIM_ADD, ctypes.byref(nid))
            self.nid = nid
        if ok:
            nid.uVersion = NOTIFYICON_VERSION_4
            shell32.Shell_NotifyIconW(NIM_SETVERSION, ctypes.byref(nid))
        return bool(ok)

    def _make_icon(self, size: int, level: int) -> int:
        buf = (ctypes.c_ubyte * (size * size * 4))()
        cx = cy = size / 2.0
        r_core = size * 0.19
        r_ray_in = size * 0.29
        r_ray_out = size * 0.45
        t = max(0.0, min(1.0, level / 100.0))
        cr = int(120 + 135 * t)
        cg = int(90 + 145 * t)
        cb = int(20 + 60 * t)
        for y in range(size):
            for x in range(size):
                px = x + 0.5 - cx
                py = y + 0.5 - cy
                d = math.hypot(px, py)
                a = 0
                if d <= r_core:
                    a = 255
                elif r_ray_in <= d <= r_ray_out:
                    ang = math.atan2(py, px)
                    seg = math.pi / 4.0
                    if abs(((ang % seg) / seg) - 0.5) < 0.15:
                        a = 255
                i = (y * size + x) * 4
                if a:
                    buf[i] = cb
                    buf[i + 1] = cg
                    buf[i + 2] = cr
                    buf[i + 3] = a
        hbm_c = gdi32.CreateBitmap(size, size, 1, 32, ctypes.byref(buf))
        hbm_m = gdi32.CreateBitmap(size, size, 1, 1, None)
        ii = ICONINFO()
        ii.fIcon = True
        ii.hbmMask = hbm_m
        ii.hbmColor = hbm_c
        hi = user32.CreateIconIndirect(ctypes.byref(ii))
        gdi32.DeleteObject(hbm_c)
        gdi32.DeleteObject(hbm_m)
        return hi

    def _update_tray(self) -> None:
        if not self.nid:
            return
        avg = (sum(d.percent for d in self.displays) // len(self.displays)
               if self.displays else 100)
        new = self._make_icon(32, avg)
        if new:
            old = self._hicon
            self._hicon = new
            self.nid.hIcon = new
            shell32.Shell_NotifyIconW(NIM_MODIFY, ctypes.byref(self.nid))
            if old:
                user32.DestroyIcon(ctypes.c_void_p(old))
        parts = [f"{d.label} {d.percent}%" for d in self.displays]
        self.nid.szTip = ("亮度：" + " / ".join(parts))[:127]
        shell32.Shell_NotifyIconW(NIM_MODIFY, ctypes.byref(self.nid))

    # -- 面板 --------------------------------------------------------
    def _toggle_panel(self, x: int, y: int) -> None:
        if self.hwnd_panel and user32.IsWindow(ctypes.c_void_p(self.hwnd_panel)):
            self._destroy_panel()
            return
        self._create_panel(x, y)

    def _create_panel(self, x: int, y: int) -> None:
        hinst = kernel32.GetModuleHandleW(None)
        n = max(1, len(self.displays))
        height = TITLE_H + n * ROW_H + BOTTOM_PAD

        hwnd = user32.CreateWindowExW(
            WS_EX_TOPMOST | WS_EX_TOOLWINDOW,
            PANEL_CLASS, "显示器亮度",
            WS_POPUP | WS_CLIPCHILDREN,
            0, 0, PANEL_W, height,
            None, None, hinst, None)
        if not hwnd:
            print("创建面板失败:", ctypes.get_last_error())
            return
        self.hwnd_panel = hwnd

        # 标题
        t = user32.CreateWindowExW(
            0, "STATIC", "显示器亮度",
            WS_CHILD | WS_VISIBLE | SS_LEFT,
            16, 12, 300, 22,
            ctypes.c_void_p(hwnd), None, hinst, None)
        user32.SendMessageW(ctypes.c_void_p(t), WM_SETFONT,
                            ctypes.c_size_t(FONT_TITLE), 1)

        # 分隔线
        user32.CreateWindowExW(
            0, "STATIC", "",
            WS_CHILD | WS_VISIBLE,
            0, TITLE_H - 6, PANEL_W, 1,
            ctypes.c_void_p(hwnd), None, hinst, None)

        self._slider_hwnds.clear()
        self._value_labels.clear()

        for i, d in enumerate(self.displays):
            top = TITLE_H + i * ROW_H

            # 名称
            lb = user32.CreateWindowExW(
                0, "STATIC", d.label,
                WS_CHILD | WS_VISIBLE | SS_LEFT,
                16, top + 4, 200, 18,
                ctypes.c_void_p(hwnd), None, hinst, None)
            user32.SendMessageW(ctypes.c_void_p(lb), WM_SETFONT,
                                ctypes.c_size_t(FONT_TEXT), 1)

            # 自绘滑块
            sl = user32.CreateWindowExW(
                0, SLIDER_CLASS, "",
                WS_CHILD | WS_VISIBLE,
                8, top + 22,
                PANEL_W - 16 - SLIDER_VALUE_W - 8, 28,
                ctypes.c_void_p(hwnd), None, hinst, None)
            st = SliderState(sl, d, self._on_slider_change)
            SLIDERS[sl] = st
            self._slider_hwnds.append(sl)

            # 大号数值
            vc = user32.CreateWindowExW(
                0, "STATIC", f"{d.percent}",
                WS_CHILD | WS_VISIBLE | SS_RIGHT,
                PANEL_W - SLIDER_VALUE_W - 8, top + 16,
                SLIDER_VALUE_W - 8, 34,
                ctypes.c_void_p(hwnd), None, hinst, None)
            user32.SendMessageW(ctypes.c_void_p(vc), WM_SETFONT,
                                ctypes.c_size_t(FONT_VALUE), 1)
            self._value_labels.append(vc)

        # 定位：鼠标上方居中
        vw = user32.GetSystemMetrics(78)
        vh = user32.GetSystemMetrics(79)
        px = x - PANEL_W // 2
        py = y - height - 12
        if px + PANEL_W > vw:
            px = vw - PANEL_W - 8
        if px < 0:
            px = 8
        if py + height > vh:
            py = vh - height - 8
        if py < 0:
            py = 8

        user32.SetWindowPos(ctypes.c_void_p(hwnd), None, px, py,
                            PANEL_W, height, SWP_NOZORDER)
        user32.ShowWindow(ctypes.c_void_p(hwnd), SW_SHOW)
        user32.SetForegroundWindow(ctypes.c_void_p(hwnd))
        user32.UpdateWindow(ctypes.c_void_p(hwnd))

    def _destroy_panel(self) -> None:
        for sl in self._slider_hwnds:
            SLIDERS.pop(sl, None)
        if self.hwnd_panel and user32.IsWindow(ctypes.c_void_p(self.hwnd_panel)):
            user32.DestroyWindow(ctypes.c_void_p(self.hwnd_panel))
        self.hwnd_panel = None
        self._slider_hwnds.clear()
        self._value_labels.clear()

    def _on_slider_change(self, st: SliderState, value: int) -> None:
        value = max(MIN_PCT, min(MAX_PCT, value))
        if value == st.display.percent:
            return
        if st.display.set_brightness(value):
            save_config(self.displays)
            self._update_tray()
            # 同步数值标签
            try:
                idx = self._slider_hwnds.index(st.hwnd)
                if idx < len(self._value_labels):
                    user32.SetWindowTextW(
                        ctypes.c_void_p(self._value_labels[idx]),
                        f"{value}")
            except ValueError:
                pass

    def _reset_all(self) -> None:
        for i, d in enumerate(self.displays):
            d.set_brightness(100)
            if i < len(self._slider_hwnds):
                user32.InvalidateRect(
                    ctypes.c_void_p(self._slider_hwnds[i]), None, False)
            if i < len(self._value_labels):
                user32.SetWindowTextW(
                    ctypes.c_void_p(self._value_labels[i]), "100")
        save_config(self.displays)
        self._update_tray()

    # -- 窗口过程：面板 ----------------------------------------------
    def _wndproc_panel(self, hwnd, msg, wparam, lparam):
        try:
            if msg == WM_CTLCOLORSTATIC:
                gdi32.SetBkMode(wparam, TRANSPARENT)
                gdi32.SetTextColor(wparam, C_TEXT)
                return BRUSH_BG or 0
            if msg == WM_ACTIVATE:
                if (wparam & 0xFFFF) == WA_INACTIVE and not self._closing:
                    self._closing = True
                    try:
                        self._destroy_panel()
                    finally:
                        self._closing = False
                    return 0
            if msg == WM_KEYDOWN:
                if wparam == VK_ESCAPE:
                    self._destroy_panel()
                    return 0
            if msg == WM_CLOSE:
                self._destroy_panel()
                return 0
            if msg == WM_DESTROY:
                self.hwnd_panel = None
                return 0
            return user32.DefWindowProcW(hwnd, msg, wparam, lparam)
        except Exception as exc:  # noqa: BLE001
            print(f"[panel] {exc}", flush=True)
            return 0

    # -- 窗口过程：主窗口 --------------------------------------------
    def _wndproc_main(self, hwnd, msg, wparam, lparam):
        try:
            if msg == WM_TRAY:
                ev = lparam & 0xFFFF
                pt = w.POINT()
                user32.GetCursorPos(ctypes.byref(pt))
                if ev == WM_LBUTTONUP:
                    self._toggle_panel(pt.x, pt.y)
                elif ev in (WM_RBUTTONUP, WM_CONTEXTMENU):
                    self._show_menu()
                return 0
            if msg == WM_HOTKEY:
                self._on_hotkey(wparam)
                return 0
            if msg == WM_DISPLAYCHANGE:
                self._refresh()
                self._update_tray()
                return 0
            if msg == WM_DESTROY:
                user32.PostQuitMessage(0)
                return 0
            return user32.DefWindowProcW(hwnd, msg, wparam, lparam)
        except Exception as exc:  # noqa: BLE001
            print(f"[main] {exc}", flush=True)
            return 0

    def _show_menu(self) -> None:
        menu = user32.CreatePopupMenu()
        if not menu:
            return
        try:
            user32.AppendMenuW(menu, MF_STRING, 2001, "全部恢复 100%")
            user32.AppendMenuW(menu, MF_SEPARATOR, 0, None)
            user32.AppendMenuW(menu, MF_STRING, 2002, "退出")
            pt = w.POINT()
            user32.GetCursorPos(ctypes.byref(pt))
            user32.SetForegroundWindow(ctypes.c_void_p(self.hwnd_main))
            cmd = user32.TrackPopupMenu(menu, TPM_RIGHTBUTTON | TPM_RETURNCMD,
                                        pt.x, pt.y, 0,
                                        ctypes.c_void_p(self.hwnd_main), None)
            if cmd == 2001:
                self._reset_all()
            elif cmd == 2002:
                self.quit()
        finally:
            user32.DestroyMenu(menu)

    def _on_hotkey(self, hid: int) -> None:
        if not self.displays:
            return
        d = self.displays[0]
        delta = 5 if hid == 1 else -5
        v = max(MIN_PCT, min(MAX_PCT, d.percent + delta))
        if d.set_brightness(v):
            save_config(self.displays)
            self._update_tray()

    def quit(self) -> None:
        self._destroy_panel()
        if self.hwnd_main:
            user32.DestroyWindow(ctypes.c_void_p(self.hwnd_main))

    # -- 启动 --------------------------------------------------------
    def run(self) -> int:
        create_fonts()
        self._register_classes()

        hinst = kernel32.GetModuleHandleW(None)
        self.hwnd_main = user32.CreateWindowExW(
            WS_EX_TOOLWINDOW, MAIN_CLASS, "BrightnessTool", WS_POPUP,
            0, 0, 0, 0, None, None, hinst, None)
        if not self.hwnd_main:
            print("创建主窗口失败:", ctypes.get_last_error())
            return 1

        self._refresh()
        if not self._add_tray():
            print("托盘图标注册失败")

        user32.RegisterHotKey(ctypes.c_void_p(self.hwnd_main), 1,
                              MOD_CONTROL | MOD_ALT, VK_UP)
        user32.RegisterHotKey(ctypes.c_void_p(self.hwnd_main), 2,
                              MOD_CONTROL | MOD_ALT, VK_DOWN)

        print("=" * 50)
        print("  亮度工具（Win32 自绘版）")
        print("=" * 50)
        for d in self.displays:
            print(f"  {d.label}: {d.percent}%")
        print()
        print(f"  强调色: RGB{ACCENT}")
        print("  左键托盘图标 → 面板")
        print("  右键托盘图标 → 菜单")
        print("  快捷键：Ctrl+Alt+↑ 变亮  Ctrl+Alt+↓ 变暗")
        print()

        msg = w.MSG()
        while user32.GetMessageW(ctypes.byref(msg), None, 0, 0) > 0:
            user32.TranslateMessage(ctypes.byref(msg))
            user32.DispatchMessageW(ctypes.byref(msg))

        if self.nid:
            shell32.Shell_NotifyIconW(NIM_DELETE, ctypes.byref(self.nid))
        for d in self.displays:
            d.close()
        return 0


def main() -> int:
    return App().run()


if __name__ == "__main__":
    sys.exit(main())
