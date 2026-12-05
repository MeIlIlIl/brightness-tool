"""显示器亮度调节 —— Win32 原生控件版。

为什么用原生控件
----------------
Tk 自绘的滑块很难做到 100% 原生观感，而且会和 DPI 感知打架。
改用系统自带的控件类：

  msctls_trackbar32  → 原生滑块（跟系统音量/亮度滑块一模一样）
  BUTTON             → 原生按钮
  STATIC             → 原生文本

这些控件由 comctl32 渲染，自带主题、悬停效果、键盘支持，
外观与 Windows 设置里的滑块完全一致。

窗口结构
--------
  ┌─ 弹出窗口（WS_POPUP，无边框）──────────┐
  │  显示器亮度                             │
  │  笔记本内屏              100%           │
  │  [══════════════●═══]                   │
  │  外接屏                   66%           │
  │  [════════●═════════]                   │
  │  [全部 100%]                  [关闭]    │
  └─────────────────────────────────────────┘

定位：鼠标上方居中，不感知 DPI（保持逻辑像素一致）

亮度原理
--------
改显卡 gamma ramp 做线性缩放，任何显示器都能用，不要求 DDC/CI。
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

# ---------------------------------------------------------------------------
# DLL
# ---------------------------------------------------------------------------

gdi32 = ctypes.WinDLL("gdi32", use_last_error=True)
user32 = ctypes.WinDLL("user32", use_last_error=True)
shell32 = ctypes.WinDLL("shell32", use_last_error=True)
kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
comctl32 = ctypes.WinDLL("comctl32", use_last_error=True)

# ---------------------------------------------------------------------------
# 常量
# ---------------------------------------------------------------------------

RAMP_SIZE = 256 * 3
MIN_PERCENT = 30
MAX_PERCENT = 100
STEP = 5

# 窗口消息
WM_CREATE = 0x0001
WM_DESTROY = 0x0002
WM_CLOSE = 0x0010
WM_PAINT = 0x000F
WM_COMMAND = 0x0111
WM_CTLCOLORSTATIC = 0x0138
WM_CTLCOLORBTN = 0x0135
WM_HSCROLL = 0x0114
WM_DISPLAYCHANGE = 0x007E
WM_HOTKEY = 0x0312
WM_APP = 0x8000
WM_TRAY = WM_APP + 1
WM_LBUTTONUP = 0x0202
WM_RBUTTONUP = 0x0205
WM_CONTEXTMENU = 0x007B
WM_ACTIVATE = 0x0006
WM_KILLFOCUS = 0x0008
WM_SETFONT = 0x0030
WM_GETFONT = 0x0031
WM_SETFOCUS = 0x0007
WM_KEYDOWN = 0x0100
WM_KEYUP = 0x0101
VK_ESCAPE = 0x1B

WA_INACTIVE = 0

# 窗口样式
WS_POPUP = 0x80000000
WS_CHILD = 0x40000000
WS_VISIBLE = 0x10000000
WS_TABSTOP = 0x00010000
WS_BORDER = 0x00800000
WS_EX_TOPMOST = 0x00000008
WS_EX_TOOLWINDOW = 0x00000080
WS_EX_NOACTIVATE = 0x08000000
WS_CLIPCHILDREN = 0x02000000
WS_CLIPSIBLINGS = 0x04000000
SS_LEFT = 0x0000
SS_RIGHT = 0x0002
SS_CENTER = 0x0001
SS_NOPREFIX = 0x0080
BS_PUSHBUTTON = 0x00000000
BS_DEFPUSHBUTTON = 0x00000001
TBS_HORZ = 0x0000
TBS_NOTICKS = 0x0010
TBS_BOTH = 0x0008
TBS_AUTOTICKS = 0x0001

SW_HIDE = 0
SW_SHOW = 5
SW_SHOWNA = 8
SWP_NOSIZE = 0x0001
SWP_NOMOVE = 0x0002
SWP_NOZORDER = 0x0004
SWP_NOACTIVATE = 0x0010

MF_STRING = 0x0000
MF_SEPARATOR = 0x0800
MF_GRAYED = 0x0001
MF_POPUP = 0x0010
TPM_RIGHTBUTTON = 0x0002
TPM_RETURNCMD = 0x0100
TPM_LEFTALIGN = 0x0000

NIM_ADD, NIM_MODIFY, NIM_DELETE, NIM_SETVERSION = 0, 1, 2, 4
NIF_MESSAGE, NIF_ICON, NIF_TIP = 0x01, 0x02, 0x04
NIF_GUID, NIF_SHOWTIP = 0x20, 0x80
NOTIFYICON_VERSION_4 = 4

MOD_CONTROL, MOD_ALT = 0x0002, 0x0001
VK_UP, VK_DOWN = 0x26, 0x28

IDC_STATIC = -1

# 控件 ID
ID_TITLE = 100
ID_LABEL_BASE = 200        # 每个显示器: +0 名称, +1 百分比, +2 滑块
ID_BTN_RESET = 900
ID_BTN_CLOSE = 901

# 菜单 ID
IDM_QUIT = 1001
IDM_RESET = 1002

CONFIG_DIR = Path(os.environ.get("LOCALAPPDATA", ".")) / "BrightnessTool"
CONFIG_FILE = CONFIG_DIR / "config.json"
TRAY_GUID = "{A7F3B2C1-8D4E-4F9A-B6C3-2E1D0A5F8B47}"

# ---------------------------------------------------------------------------
# Win32 绑定
# ---------------------------------------------------------------------------

LRESULT = ctypes.c_ssize_t
WNDPROC = ctypes.WINFUNCTYPE(LRESULT, ctypes.c_void_p, w.UINT,
                             ctypes.c_size_t, ctypes.c_ssize_t)

gdi32.CreateDCW.argtypes = (w.LPCWSTR, w.LPCWSTR, w.LPCWSTR, ctypes.c_void_p)
gdi32.CreateDCW.restype = w.HDC
gdi32.DeleteDC.argtypes = (w.HDC,)
gdi32.DeleteDC.restype = w.BOOL
gdi32.GetDeviceGammaRamp.argtypes = (w.HDC, ctypes.c_void_p)
gdi32.GetDeviceGammaRamp.restype = w.BOOL
gdi32.SetDeviceGammaRamp.argtypes = (w.HDC, ctypes.c_void_p)
gdi32.SetDeviceGammaRamp.restype = w.BOOL
gdi32.CreateBitmap.argtypes = (ctypes.c_int, ctypes.c_int, w.UINT, w.UINT, ctypes.c_void_p)
gdi32.CreateBitmap.restype = ctypes.c_void_p
gdi32.DeleteObject.argtypes = (ctypes.c_void_p,)
gdi32.DeleteObject.restype = w.BOOL
gdi32.CreateSolidBrush.argtypes = (w.COLORREF,)
gdi32.CreateSolidBrush.restype = ctypes.c_void_p
gdi32.CreateFontW.argtypes = (ctypes.c_int, ctypes.c_int, ctypes.c_int,
                              ctypes.c_int, ctypes.c_int, w.DWORD, w.DWORD,
                              w.DWORD, w.DWORD, w.DWORD, w.DWORD, w.DWORD,
                              w.DWORD, w.LPCWSTR)
gdi32.CreateFontW.restype = ctypes.c_void_p
gdi32.SetTextColor.argtypes = (w.HDC, w.COLORREF)
gdi32.SetTextColor.restype = w.COLORREF
gdi32.SetBkMode.argtypes = (w.HDC, ctypes.c_int)
gdi32.SetBkMode.restype = ctypes.c_int

# FillRect 在 user32，不在 gdi32
user32.FillRect.argtypes = (w.HDC, ctypes.POINTER(w.RECT), ctypes.c_void_p)
user32.FillRect.restype = ctypes.c_int

user32.CreateIconIndirect.argtypes = (ctypes.c_void_p,)
user32.CreateIconIndirect.restype = ctypes.c_void_p
user32.DestroyIcon.argtypes = (ctypes.c_void_p,)
user32.DestroyIcon.restype = w.BOOL
user32.EnumDisplayDevicesW.argtypes = (w.LPCWSTR, w.DWORD, ctypes.c_void_p, w.DWORD)
user32.EnumDisplayDevicesW.restype = w.BOOL
user32.CreatePopupMenu.restype = w.HMENU
user32.AppendMenuW.argtypes = (w.HMENU, w.UINT, ctypes.c_size_t, w.LPCWSTR)
user32.AppendMenuW.restype = w.BOOL
user32.TrackPopupMenu.argtypes = (w.HMENU, w.UINT, ctypes.c_int, ctypes.c_int,
                                  ctypes.c_int, ctypes.c_void_p, ctypes.c_void_p)
user32.TrackPopupMenu.restype = ctypes.c_int
user32.DestroyMenu.argtypes = (w.HMENU,)
user32.GetCursorPos.argtypes = (ctypes.POINTER(w.POINT),)
user32.GetCursorPos.restype = w.BOOL
user32.SetForegroundWindow.argtypes = (ctypes.c_void_p,)
user32.SetForegroundWindow.restype = w.BOOL
user32.RegisterHotKey.argtypes = (ctypes.c_void_p, ctypes.c_int, w.UINT, w.UINT)
user32.RegisterHotKey.restype = w.BOOL
user32.UnregisterHotKey.argtypes = (ctypes.c_void_p, ctypes.c_int)
user32.UnregisterHotKey.restype = w.BOOL
user32.GetMessageW.argtypes = (ctypes.POINTER(w.MSG), ctypes.c_void_p, w.UINT, w.UINT)
user32.GetMessageW.restype = w.BOOL
user32.TranslateMessage.argtypes = (ctypes.POINTER(w.MSG),)
user32.TranslateMessage.restype = w.BOOL
user32.DispatchMessageW.argtypes = (ctypes.POINTER(w.MSG),)
user32.DispatchMessageW.restype = LRESULT
user32.DefWindowProcW.argtypes = (ctypes.c_void_p, w.UINT, ctypes.c_size_t, ctypes.c_ssize_t)
user32.DefWindowProcW.restype = LRESULT
user32.RegisterClassW.argtypes = (ctypes.c_void_p,)
user32.RegisterClassW.restype = w.ATOM
user32.CreateWindowExW.argtypes = (w.DWORD, w.LPCWSTR, w.LPCWSTR, w.DWORD,
                                   ctypes.c_int, ctypes.c_int, ctypes.c_int,
                                   ctypes.c_int, ctypes.c_void_p, ctypes.c_void_p,
                                   ctypes.c_void_p, ctypes.c_void_p)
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
user32.SetWindowTextW.argtypes = (ctypes.c_void_p, w.LPCWSTR)
user32.SetWindowTextW.restype = w.BOOL
user32.GetWindowTextW.argtypes = (ctypes.c_void_p, w.LPCWSTR, ctypes.c_int)
user32.GetWindowTextW.restype = ctypes.c_int
user32.PostQuitMessage.argtypes = (ctypes.c_int,)
user32.SendMessageW.argtypes = (ctypes.c_void_p, w.UINT, ctypes.c_size_t,
                                ctypes.c_ssize_t)
user32.SendMessageW.restype = LRESULT
user32.SetFocus.argtypes = (ctypes.c_void_p,)
user32.SetFocus.restype = ctypes.c_void_p
user32.GetSystemMetrics.argtypes = (ctypes.c_int,)
user32.GetSystemMetrics.restype = ctypes.c_int
user32.IsWindow.argtypes = (ctypes.c_void_p,)
user32.IsWindow.restype = w.BOOL
user32.GetClientRect.argtypes = (ctypes.c_void_p, ctypes.POINTER(w.RECT))
user32.GetClientRect.restype = w.BOOL
user32.UpdateWindow.argtypes = (ctypes.c_void_p,)
user32.UpdateWindow.restype = w.BOOL
user32.InvalidateRect.argtypes = (ctypes.c_void_p, ctypes.POINTER(w.RECT), w.BOOL)
user32.InvalidateRect.restype = w.BOOL
user32.EnableWindow.argtypes = (ctypes.c_void_p, w.BOOL)
user32.EnableWindow.restype = w.BOOL

kernel32.GetModuleHandleW.argtypes = (w.LPCWSTR,)
kernel32.GetModuleHandleW.restype = ctypes.c_void_p

comctl32.InitCommonControls.argtypes = ()
comctl32.InitCommonControls.restype = None
comctl32.InitCommonControlsEx.argtypes = (ctypes.c_void_p,)
comctl32.InitCommonControlsEx.restype = w.BOOL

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


class INITCOMMONCONTROLSEX(ctypes.Structure):
    _fields_ = [("dwSize", w.DWORD), ("dwICC", w.DWORD)]


def guid_from_string(s: str) -> GUID:
    h = s.strip("{}").replace("-", "")
    return GUID(
        int(h[0:8], 16), int(h[8:12], 16), int(h[12:16], 16),
        (ctypes.c_ubyte * 8)(*[int(h[i:i + 2], 16) for i in range(16, 32, 2)]))


# ---------------------------------------------------------------------------
# 图标
# ---------------------------------------------------------------------------

def make_sun_icon(size: int = 32, level: int = 100) -> int:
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
            alpha = 0
            if d <= r_core:
                alpha = 255
            elif r_ray_in <= d <= r_ray_out:
                ang = math.atan2(py, px)
                seg = math.pi / 4.0
                a = (ang % seg) / seg
                if abs(a - 0.5) < 0.15:
                    alpha = 255
            i = (y * size + x) * 4
            if alpha:
                buf[i] = cb
                buf[i + 1] = cg
                buf[i + 2] = cr
                buf[i + 3] = alpha

    hbm_color = gdi32.CreateBitmap(size, size, 1, 32, ctypes.byref(buf))
    hbm_mask = gdi32.CreateBitmap(size, size, 1, 1, None)
    ii = ICONINFO()
    ii.fIcon = True
    ii.hbmMask = hbm_mask
    ii.hbmColor = hbm_color
    hicon = user32.CreateIconIndirect(ctypes.byref(ii))
    gdi32.DeleteObject(hbm_color)
    gdi32.DeleteObject(hbm_mask)
    return hicon


# ---------------------------------------------------------------------------
# 显示器
# ---------------------------------------------------------------------------

class Display:
    def __init__(self, devname: str, desc: str, mon_id: str) -> None:
        self.devname = devname
        self.desc = desc
        self.mon_id = mon_id
        self.percent = 100
        self.original: Optional[ctypes.Array] = None
        self.hdc: Optional[int] = None

    @property
    def label(self) -> str:
        mid = (self.mon_id or "").upper()
        if "BOE" in mid:
            return "笔记本内屏"
        if "SGT" in mid:
            return "外接屏"
        if mid:
            return f"显示器 {mid[8:16]}"
        return self.devname.replace("\\\\.\\", "")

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

    def close(self) -> None:
        if self.hdc:
            self.restore()
            gdi32.DeleteDC(self.hdc)
            self.hdc = None

    def apply(self) -> bool:
        if not self.open() or self.hdc is None:
            return False
        scale = self.percent / 100.0
        ramp = (ctypes.c_ushort * RAMP_SIZE)()
        for ch in range(3):
            base = ch * 256
            for i in range(256):
                ramp[base + i] = max(0, min(65535, int(round(i * 257 * scale))))
        return bool(gdi32.SetDeviceGammaRamp(self.hdc, ctypes.byref(ramp)))

    def restore(self) -> None:
        if self.hdc and self.original is not None:
            gdi32.SetDeviceGammaRamp(self.hdc, ctypes.byref(self.original))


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
        out.append(Display(dd.DeviceName, dd.DeviceString, mon_id))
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
# 主程序
# ---------------------------------------------------------------------------

class BrightnessApp:
    def __init__(self) -> None:
        self.displays: List[Display] = []
        self.hwnd_main: Optional[int] = None      # 隐藏的消息窗口
        self.hwnd_popup: Optional[int] = None     # 弹出面板
        self.nid: Optional[NOTIFYICONDATAW] = None
        self._guid = guid_from_string(TRAY_GUID)
        self._hicon: Optional[int] = None
        self._font_title: Optional[int] = None
        self._font_text: Optional[int] = None
        self._brush_bg: Optional[int] = None
        self._sliders: List[int] = []
        self._labels: List[int] = []
        self._pcts: List[int] = []
        self._proc_main = WNDPROC(self._wndproc_main)
        self._proc_popup = WNDPROC(self._wndproc_popup)
        self._closing = False

    # -- 初始化 ------------------------------------------------------
    def _init_common(self) -> None:
        icc = INITCOMMONCONTROLSEX()
        icc.dwSize = ctypes.sizeof(INITCOMMONCONTROLSEX)
        icc.dwICC = 0x0000FFFF          # ICC_WIN95_CLASSES 等全部
        comctl32.InitCommonControlsEx(ctypes.byref(icc))

    def _create_fonts(self) -> None:
        # 微软雅黑 UI，标题稍大
        self._font_text = gdi32.CreateFontW(
            -12, 0, 0, 0, 400, 0, 0, 0, 0x86, 0, 0, 0, 0, "Microsoft YaHei UI")
        self._font_title = gdi32.CreateFontW(
            -14, 0, 0, 0, 700, 0, 0, 0, 0x86, 0, 0, 0, 0, "Microsoft YaHei UI")
        self._brush_bg = gdi32.CreateSolidBrush(0x00FFFFFF)  # COLORREF: BGR

    def _register_classes(self) -> None:
        hinst = kernel32.GetModuleHandleW(None)
        for name, proc in (("BrtMain", self._proc_main),
                           ("BrtPopup", self._proc_popup)):
            wc = WNDCLASSW()
            wc.lpfnWndProc = ctypes.cast(proc, ctypes.c_void_p)
            wc.hInstance = hinst
            wc.lpszClassName = name
            wc.hbrBackground = self._brush_bg
            user32.RegisterClassW(ctypes.byref(wc))

    # -- 显示器 ------------------------------------------------------
    def refresh_displays(self) -> None:
        for d in self.displays:
            d.close()
        saved = load_config()
        self.displays = enum_displays()
        for d in self.displays:
            d.percent = max(MIN_PERCENT,
                            min(MAX_PERCENT, saved.get(d.devname, 100)))
            d.open()
            d.apply()

    def save(self) -> None:
        save_config(self.displays)

    # -- 托盘 --------------------------------------------------------
    def _add_tray(self) -> bool:
        nid = NOTIFYICONDATAW()
        nid.cbSize = ctypes.sizeof(NOTIFYICONDATAW)
        nid.hWnd = self.hwnd_main
        nid.uID = 0
        nid.uFlags = NIF_MESSAGE | NIF_ICON | NIF_TIP | NIF_GUID | NIF_SHOWTIP
        nid.uCallbackMessage = WM_TRAY
        nid.guidItem = self._guid
        self._hicon = make_sun_icon(32, 100)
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

    def update_tray(self) -> None:
        if not self.nid:
            return
        avg = (sum(d.percent for d in self.displays) // len(self.displays)
               if self.displays else 100)
        new = make_sun_icon(32, avg)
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

    # -- 弹出面板 ----------------------------------------------------
    def toggle_popup(self, x: int, y: int) -> None:
        if self.hwnd_popup and user32.IsWindow(ctypes.c_void_p(self.hwnd_popup)):
            self._destroy_popup()
            return
        self._create_popup(x, y)

    def _create_popup(self, x: int, y: int) -> None:
        hinst = kernel32.GetModuleHandleW(None)

        # 先创建，再按实际尺寸定位
        hwnd = user32.CreateWindowExW(
            WS_EX_TOPMOST | WS_EX_TOOLWINDOW,
            "BrtPopup", "显示器亮度",
            WS_POPUP | WS_BORDER | WS_CLIPCHILDREN,
            0, 0, 340, 240,
            None, None, hinst, None)
        if not hwnd:
            print("创建面板失败:", ctypes.get_last_error())
            return
        self.hwnd_popup = hwnd

        self._build_children(hwnd)

        # 按内容计算高度
        n = max(1, len(self.displays))
        height = 40 + n * 56 + 44
        width = 340

        # 定位：鼠标上方居中，不超出屏幕
        sw = user32.GetSystemMetrics(0)
        sh = user32.GetSystemMetrics(1)
        px = x - width // 2
        py = y - height - 12
        if px + width > sw:
            px = sw - width - 8
        if px < 0:
            px = 8
        if py + height > sh:
            py = sh - height - 8
        if py < 0:
            py = 8

        user32.SetWindowPos(ctypes.c_void_p(hwnd), None, px, py,
                            width, height, SWP_NOZORDER)
        user32.ShowWindow(ctypes.c_void_p(hwnd), SW_SHOW)
        user32.SetForegroundWindow(ctypes.c_void_p(hwnd))
        user32.UpdateWindow(ctypes.c_void_p(hwnd))

    def _build_children(self, hwnd: int) -> None:
        hinst = kernel32.GetModuleHandleW(None)
        self._sliders.clear()
        self._labels.clear()
        self._pcts.clear()

        # 标题
        h = user32.CreateWindowExW(
            0, "STATIC", "显示器亮度",
            WS_CHILD | WS_VISIBLE | SS_LEFT,
            16, 12, 200, 20, ctypes.c_void_p(hwnd), ctypes.c_void_p(ID_TITLE),
            hinst, None)
        user32.SendMessageW(ctypes.c_void_p(h), WM_SETFONT,
                            ctypes.c_size_t(self._font_title), 1)

        top = 44
        for i, d in enumerate(self.displays):
            base = ID_LABEL_BASE + i * 3

            # 名称
            lb = user32.CreateWindowExW(
                0, "STATIC", d.label,
                WS_CHILD | WS_VISIBLE | SS_LEFT,
                16, top, 160, 18, ctypes.c_void_p(hwnd),
                ctypes.c_void_p(base), hinst, None)
            user32.SendMessageW(ctypes.c_void_p(lb), WM_SETFONT,
                                ctypes.c_size_t(self._font_text), 1)
            self._labels.append(lb)

            # 百分比
            pc = user32.CreateWindowExW(
                0, "STATIC", f"{d.percent}%",
                WS_CHILD | WS_VISIBLE | SS_RIGHT,
                200, top, 120, 18, ctypes.c_void_p(hwnd),
                ctypes.c_void_p(base + 1), hinst, None)
            user32.SendMessageW(ctypes.c_void_p(pc), WM_SETFONT,
                                ctypes.c_size_t(self._font_text), 1)
            self._pcts.append(pc)

            # 原生滑块
            sl = user32.CreateWindowExW(
                0, "msctls_trackbar32", "",
                WS_CHILD | WS_VISIBLE | WS_TABSTOP | TBS_HORZ | TBS_NOTICKS,
                16, top + 20, 308, 28, ctypes.c_void_p(hwnd),
                ctypes.c_void_p(base + 2), hinst, None)
            user32.SendMessageW(ctypes.c_void_p(sl), 0x0401,   # TBM_SETRANGE
                                1, ctypes.c_ssize_t((MAX_PERCENT << 16) | MIN_PERCENT))
            user32.SendMessageW(ctypes.c_void_p(sl), 0x0405,   # TBM_SETPOS
                                1, ctypes.c_ssize_t(d.percent))
            self._sliders.append(sl)

            top += 56

        # 按钮
        by = top + 4
        btn_reset = user32.CreateWindowExW(
            0, "BUTTON", "全部 100%",
            WS_CHILD | WS_VISIBLE | WS_TABSTOP | BS_PUSHBUTTON,
            16, by, 100, 28, ctypes.c_void_p(hwnd),
            ctypes.c_void_p(ID_BTN_RESET), hinst, None)
        user32.SendMessageW(ctypes.c_void_p(btn_reset), WM_SETFONT,
                            ctypes.c_size_t(self._font_text), 1)

        btn_close = user32.CreateWindowExW(
            0, "BUTTON", "关闭",
            WS_CHILD | WS_VISIBLE | WS_TABSTOP | BS_PUSHBUTTON,
            240, by, 84, 28, ctypes.c_void_p(hwnd),
            ctypes.c_void_p(ID_BTN_CLOSE), hinst, None)
        user32.SendMessageW(ctypes.c_void_p(btn_close), WM_SETFONT,
                            ctypes.c_size_t(self._font_text), 1)

    def _destroy_popup(self) -> None:
        if self.hwnd_popup and user32.IsWindow(ctypes.c_void_p(self.hwnd_popup)):
            user32.DestroyWindow(ctypes.c_void_p(self.hwnd_popup))
        self.hwnd_popup = None
        self._sliders.clear()
        self._labels.clear()
        self._pcts.clear()

    def _on_slider(self, ctrl_id: int) -> None:
        idx = (ctrl_id - ID_LABEL_BASE) // 3
        if not (0 <= idx < len(self.displays)):
            return
        d = self.displays[idx]
        val = int(user32.SendMessageW(ctypes.c_void_p(self._sliders[idx]),
                                      0x0400, 0, 0))   # TBM_GETPOS
        val = max(MIN_PERCENT, min(MAX_PERCENT, val))
        if val == d.percent:
            return
        d.percent = val
        d.apply()
        user32.SetWindowTextW(ctypes.c_void_p(self._pcts[idx]),
                              f"{val}%")
        self.save()
        self.update_tray()

    def _reset_all(self) -> None:
        for i, d in enumerate(self.displays):
            d.percent = 100
            d.apply()
            if i < len(self._sliders):
                user32.SendMessageW(ctypes.c_void_p(self._sliders[i]),
                                    0x0405, 1, 100)     # TBM_SETPOS
            if i < len(self._pcts):
                user32.SetWindowTextW(ctypes.c_void_p(self._pcts[i]), "100%")
        self.save()
        self.update_tray()

    # -- 窗口过程：弹出面板 ------------------------------------------
    def _wndproc_popup(self, hwnd, msg, wparam, lparam):
        try:
            # STATIC 控件默认用系统灰底，必须返回白刷子才能和窗口背景一致
            if msg == WM_CTLCOLORSTATIC:
                hdc = wparam
                gdi32.SetBkMode(hdc, 1)              # TRANSPARENT
                gdi32.SetTextColor(hdc, 0x001F1F1F)  # COLORREF BGR
                return self._brush_bg or 0
            if msg == WM_COMMAND:
                cid = wparam & 0xFFFF
                code = (wparam >> 16) & 0xFFFF
                if cid == ID_BTN_CLOSE:
                    self._destroy_popup()
                    return 0
                if cid == ID_BTN_RESET:
                    self._reset_all()
                    return 0
                if ID_LABEL_BASE <= cid < ID_LABEL_BASE + 100 and code == 0:
                    self._on_slider(cid)
                    return 0
            if msg == WM_HSCROLL:
                # 滑块拖动/点击
                hctl = lparam
                for i, sl in enumerate(self._sliders):
                    if sl == hctl:
                        self._on_slider(ID_LABEL_BASE + i * 3)
                        break
                return 0
            if msg == WM_ACTIVATE:
                if (wparam & 0xFFFF) == WA_INACTIVE:
                    # 失焦自动关闭
                    if not self._closing:
                        self._closing = True
                        try:
                            self._destroy_popup()
                        finally:
                            self._closing = False
                    return 0
            if msg == WM_KEYDOWN:
                if wparam == VK_ESCAPE:
                    self._destroy_popup()
                    return 0
            if msg == WM_CLOSE:
                self._destroy_popup()
                return 0
            if msg == WM_DESTROY:
                self.hwnd_popup = None
                return 0
            return user32.DefWindowProcW(hwnd, msg, wparam, lparam)
        except Exception as exc:  # noqa: BLE001
            print(f"[popup] {exc}", flush=True)
            return 0

    # -- 窗口过程：主窗口 --------------------------------------------
    def _wndproc_main(self, hwnd, msg, wparam, lparam):
        try:
            if msg == WM_TRAY:
                event = lparam & 0xFFFF
                pt = w.POINT()
                user32.GetCursorPos(ctypes.byref(pt))
                if event == WM_LBUTTONUP:
                    self.toggle_popup(pt.x, pt.y)
                elif event in (WM_RBUTTONUP, WM_CONTEXTMENU):
                    self._show_menu()
                return 0
            if msg == WM_HOTKEY:
                self._on_hotkey(wparam)
                return 0
            if msg == WM_DISPLAYCHANGE:
                self.refresh_displays()
                self.update_tray()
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
            for d in self.displays:
                sub = user32.CreatePopupMenu()
                user32.AppendMenuW(sub, MF_STRING | MF_GRAYED, 0,
                                   f"当前 {d.percent}%")
                user32.AppendMenuW(sub, MF_SEPARATOR, 0, None)
                user32.AppendMenuW(sub, MF_STRING, 0, "（左键打开滑块）")
                user32.AppendMenuW(menu, MF_POPUP, sub, d.label)
            user32.AppendMenuW(menu, MF_SEPARATOR, 0, None)
            user32.AppendMenuW(menu, MF_STRING, IDM_RESET, "全部恢复 100%")
            user32.AppendMenuW(menu, MF_STRING, IDM_QUIT, "退出")
            pt = w.POINT()
            user32.GetCursorPos(ctypes.byref(pt))
            user32.SetForegroundWindow(ctypes.c_void_p(self.hwnd_main))
            cmd = user32.TrackPopupMenu(menu, TPM_RIGHTBUTTON | TPM_RETURNCMD,
                                        pt.x, pt.y, 0,
                                        ctypes.c_void_p(self.hwnd_main), None)
            if cmd == IDM_QUIT:
                self.quit()
            elif cmd == IDM_RESET:
                self._reset_all()
        finally:
            user32.DestroyMenu(menu)

    def _on_hotkey(self, hid: int) -> None:
        if not self.displays:
            return
        d = self.displays[0]
        delta = STEP if hid == 1 else -STEP
        d.percent = max(MIN_PERCENT, min(MAX_PERCENT, d.percent + delta))
        d.apply()
        self.save()
        self.update_tray()
        if self.hwnd_popup:
            for i, dd in enumerate(self.displays):
                if i < len(self._sliders):
                    user32.SendMessageW(ctypes.c_void_p(self._sliders[i]),
                                        0x0405, 1, dd.percent)
                if i < len(self._pcts):
                    user32.SetWindowTextW(ctypes.c_void_p(self._pcts[i]),
                                          f"{dd.percent}%")

    # -- 生命周期 ----------------------------------------------------
    def quit(self) -> None:
        self._destroy_popup()
        if self.hwnd_main:
            user32.DestroyWindow(ctypes.c_void_p(self.hwnd_main))

    def run(self) -> int:
        self._init_common()
        self._create_fonts()
        self._register_classes()

        hinst = kernel32.GetModuleHandleW(None)
        self.hwnd_main = user32.CreateWindowExW(
            WS_EX_TOOLWINDOW, "BrtMain", "BrightnessTool", WS_POPUP,
            0, 0, 0, 0, None, None, hinst, None)
        if not self.hwnd_main:
            print("创建主窗口失败:", ctypes.get_last_error())
            return 1

        self.refresh_displays()
        if not self._add_tray():
            print("托盘图标注册失败")
        user32.RegisterHotKey(ctypes.c_void_p(self.hwnd_main), 1,
                              MOD_CONTROL | MOD_ALT, VK_UP)
        user32.RegisterHotKey(ctypes.c_void_p(self.hwnd_main), 2,
                              MOD_CONTROL | MOD_ALT, VK_DOWN)

        print("=" * 46)
        print("  亮度工具（Win32 原生控件版）")
        print("=" * 46)
        for d in self.displays:
            print(f"  {d.label}: {d.percent}%")
        print()
        print("  左键托盘图标 → 原生滑块面板")
        print("  右键托盘图标 → 菜单")
        print("  快捷键：Ctrl+Alt+↑ 变亮  Ctrl+Alt+↓ 变暗")
        print()

        msg = w.MSG()
        while user32.GetMessageW(ctypes.byref(msg), None, 0, 0) > 0:
            user32.TranslateMessage(ctypes.byref(msg))
            user32.DispatchMessageW(ctypes.byref(msg))

        user32.UnregisterHotKey(ctypes.c_void_p(self.hwnd_main), 1)
        user32.UnregisterHotKey(ctypes.c_void_p(self.hwnd_main), 2)
        if self.nid:
            shell32.Shell_NotifyIconW(NIM_DELETE, ctypes.byref(self.nid))
        for d in self.displays:
            d.close()
        return 0


def main() -> int:
    return BrightnessApp().run()


if __name__ == "__main__":
    sys.exit(main())
