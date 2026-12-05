"""显示器亮度调节（Gamma 方式）—— 托盘 + 弹出滑块面板。

原理
----
Windows 上没有 DDC/CI 时，等价于 Linux 桌面亮度滑块的方案是改显卡 gamma ramp：
把输出像素值整体线性缩放。

  * 任何显示器都能用（不要求支持 DDC/CI）
  * 代价：低于约 40% 时画面发灰、对比度下降
  * 下限锁在 30%

重要：不要设置 DPI 感知
----------------------
这个进程**必须保持 DPI 不感知**。因为：
  * 不感知时，GetCursorPos 和 Tk 都用"逻辑像素"，单位一致，定位准确
  * 一旦调用 SetProcessDpiAwareness(2)，Win32 返回物理像素，
    而 Tk 内部仍用逻辑像素，两者差缩放倍数（本机 2.33x），
    窗口会被推出屏幕，表现为"跑到左上角"
"""
from __future__ import annotations

import ctypes
import ctypes.wintypes as w
import json
import math
import os
import sys
import tkinter as tk
from pathlib import Path
from typing import Dict, List, Optional

gdi32 = ctypes.WinDLL("gdi32", use_last_error=True)
user32 = ctypes.WinDLL("user32", use_last_error=True)
shell32 = ctypes.WinDLL("shell32", use_last_error=True)
kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)

# ---------------------------------------------------------------------------
# 常量
# ---------------------------------------------------------------------------

RAMP_SIZE = 256 * 3
MIN_PERCENT = 30
MAX_PERCENT = 100
STEP = 5

WM_APP = 0x8000
WM_TRAY = WM_APP + 1
WM_DESTROY = 0x0002
WM_DISPLAYCHANGE = 0x007E
WM_HOTKEY = 0x0312
WM_LBUTTONUP = 0x0202
WM_RBUTTONUP = 0x0205
WM_CONTEXTMENU = 0x007B

NIM_ADD, NIM_MODIFY, NIM_DELETE, NIM_SETVERSION = 0, 1, 2, 4
NIF_MESSAGE, NIF_ICON, NIF_TIP = 0x01, 0x02, 0x04
NIF_GUID, NIF_SHOWTIP = 0x20, 0x80
NOTIFYICON_VERSION_4 = 4

MF_STRING, MF_SEPARATOR, MF_GRAYED, MF_POPUP = 0x0000, 0x0800, 0x0001, 0x0010
TPM_RIGHTBUTTON, TPM_RETURNCMD = 0x0002, 0x0100

MOD_CONTROL, MOD_ALT = 0x0002, 0x0001
VK_UP, VK_DOWN = 0x26, 0x28

CONFIG_DIR = Path(os.environ.get("LOCALAPPDATA", ".")) / "BrightnessTool"
CONFIG_FILE = CONFIG_DIR / "config.json"
TRAY_GUID = "{A7F3B2C1-8D4E-4F9A-B6C3-2E1D0A5F8B47}"

# ---------------------------------------------------------------------------
# Win32 绑定
# ---------------------------------------------------------------------------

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
user32.SetForegroundWindow.argtypes = (ctypes.c_void_p,)
user32.RegisterHotKey.argtypes = (ctypes.c_void_p, ctypes.c_int, w.UINT, w.UINT)
user32.RegisterHotKey.restype = w.BOOL
user32.UnregisterHotKey.argtypes = (ctypes.c_void_p, ctypes.c_int)
user32.GetMessageW.argtypes = (ctypes.POINTER(w.MSG), ctypes.c_void_p, w.UINT, w.UINT)
user32.GetMessageW.restype = w.BOOL
user32.TranslateMessage.argtypes = (ctypes.POINTER(w.MSG),)
user32.DispatchMessageW.argtypes = (ctypes.POINTER(w.MSG),)
user32.DispatchMessageW.restype = ctypes.c_ssize_t
user32.DefWindowProcW.argtypes = (ctypes.c_void_p, w.UINT, ctypes.c_size_t,
                                  ctypes.c_ssize_t)
user32.DefWindowProcW.restype = ctypes.c_ssize_t
user32.RegisterClassW.argtypes = (ctypes.c_void_p,)
user32.RegisterClassW.restype = w.ATOM
user32.CreateWindowExW.argtypes = (w.DWORD, w.LPCWSTR, w.LPCWSTR, w.DWORD,
                                   ctypes.c_int, ctypes.c_int, ctypes.c_int,
                                   ctypes.c_int, ctypes.c_void_p, ctypes.c_void_p,
                                   ctypes.c_void_p, ctypes.c_void_p)
user32.CreateWindowExW.restype = ctypes.c_void_p
user32.DestroyWindow.argtypes = (ctypes.c_void_p,)
user32.PostQuitMessage.argtypes = (ctypes.c_int,)

kernel32.GetModuleHandleW.argtypes = (w.LPCWSTR,)
kernel32.GetModuleHandleW.restype = ctypes.c_void_p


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


shell32.Shell_NotifyIconW.argtypes = (w.DWORD, ctypes.POINTER(NOTIFYICONDATAW))
shell32.Shell_NotifyIconW.restype = w.BOOL


def guid_from_string(s: str) -> GUID:
    h = s.strip("{}").replace("-", "")
    return GUID(
        int(h[0:8], 16), int(h[8:12], 16), int(h[12:16], 16),
        (ctypes.c_ubyte * 8)(*[int(h[i:i + 2], 16) for i in range(16, 32, 2)]))


# ---------------------------------------------------------------------------
# 配色与字体
# ---------------------------------------------------------------------------

def load_accent() -> str:
    """读系统强调色，失败用默认青色。"""
    try:
        import winreg
        with winreg.OpenKey(
                winreg.HKEY_CURRENT_USER,
                r"Software\Microsoft\Windows\CurrentVersion\Explorer\Accent") as k:
            val, _ = winreg.QueryValueEx(k, "AccentColorMenu")
            r = val & 0xFF
            g = (val >> 8) & 0xFF
            b = (val >> 16) & 0xFF
            if (r, g, b) != (0, 0, 0):
                return f"#{r:02X}{g:02X}{b:02X}"
    except (OSError, ValueError):
        pass
    return "#0099BC"


ACCENT = load_accent()
BG = "#FFFFFF"
BORDER = "#E0E0E0"
TEXT = "#1F1F1F"
TEXT_DIM = "#6E6E6E"
TRACK = "#E4E4E4"
BTN_BG = "#F5F5F5"
BTN_HOVER = "#E9E9E9"
BTN_PRESS = "#DCDCDC"
FONT = "Microsoft YaHei UI"


# ---------------------------------------------------------------------------
# 托盘图标：太阳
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
# 滑块
# ---------------------------------------------------------------------------

class Slider(tk.Canvas):
    HEIGHT = 26
    PAD = 11

    def __init__(self, master, value: int, on_change, width: int = 240, **kw):
        super().__init__(master, width=width, height=self.HEIGHT,
                         highlightthickness=0, bd=0, bg=BG, **kw)
        # 注意：绝对不能用 self._w，那是 tkinter 内部的控件路径名
        self._width = width
        self._value = value
        self._on_change = on_change
        self._dragging = False
        self.bind("<Button-1>", self._press)
        self.bind("<B1-Motion>", self._drag)
        self.bind("<ButtonRelease-1>", self._release)
        self._draw()

    @property
    def value(self) -> int:
        return self._value

    def set_value(self, v: int, notify: bool = False) -> None:
        v = max(MIN_PERCENT, min(MAX_PERCENT, int(v)))
        if v == self._value:
            return
        self._value = v
        self._draw()
        if notify and self._on_change:
            self._on_change(v)

    def _x_of(self, v: int) -> float:
        ratio = (v - MIN_PERCENT) / (MAX_PERCENT - MIN_PERCENT)
        return self.PAD + ratio * (self._width - 2 * self.PAD)

    def _v_of(self, x: float) -> int:
        span = self._width - 2 * self.PAD
        ratio = (x - self.PAD) / span if span else 0
        ratio = max(0.0, min(1.0, ratio))
        return int(round(MIN_PERCENT + ratio * (MAX_PERCENT - MIN_PERCENT)))

    def _draw(self) -> None:
        self.delete("all")
        cy = self.HEIGHT / 2
        x0, x1 = self.PAD, self._width - self.PAD
        xv = self._x_of(self._value)

        self.create_line(x0, cy, x1, cy, width=6, fill=TRACK, capstyle="round")
        if xv > x0:
            self.create_line(x0, cy, xv, cy, width=6, fill=ACCENT,
                             capstyle="round")
        r = 8
        self.create_oval(xv - r, cy - r, xv + r, cy + r,
                         fill=BG, outline=ACCENT, width=2)

    def _press(self, ev) -> None:
        self._dragging = True
        self.set_value(self._v_of(ev.x), notify=True)

    def _drag(self, ev) -> None:
        if self._dragging:
            self.set_value(self._v_of(ev.x), notify=True)

    def _release(self, ev) -> None:
        self._dragging = False


class FlatButton(tk.Label):
    def __init__(self, master, text: str, command, **kw):
        super().__init__(master, text=text, bg=BTN_BG, fg=TEXT,
                         font=(FONT, 9), padx=12, pady=5, cursor="hand2", **kw)
        self._cmd = command
        self.bind("<Button-1>", lambda e: self.configure(bg=BTN_PRESS))
        self.bind("<ButtonRelease-1>", self._release)
        self.bind("<Enter>", lambda e: self.configure(bg=BTN_HOVER))
        self.bind("<Leave>", lambda e: self.configure(bg=BTN_BG))

    def _release(self, ev) -> None:
        self.configure(bg=BTN_HOVER)
        if self._cmd:
            self._cmd()


# ---------------------------------------------------------------------------
# 弹出面板
# ---------------------------------------------------------------------------

class Popup:
    def __init__(self, app: "App") -> None:
        self.app = app
        self.win: Optional[tk.Toplevel] = None
        self.sliders: List[Slider] = []
        self.texts: List[tk.StringVar] = []

    def show(self, x: int, y: int) -> None:
        if self.win is not None:
            self.hide()
            return
        self._build()
        self._place(x, y)

    def hide(self) -> None:
        if self.win is not None:
            self.win.destroy()
            self.win = None
            self.sliders.clear()
            self.texts.clear()

    def _build(self) -> None:
        win = tk.Toplevel(self.app.root)
        win.overrideredirect(True)
        win.configure(bg=BORDER)
        win.attributes("-topmost", True)
        self.win = win

        outer = tk.Frame(win, bg=BORDER)
        outer.pack(fill="both", expand=True)
        inner = tk.Frame(outer, bg=BG)
        inner.pack(fill="both", expand=True, padx=1, pady=1)

        tk.Label(inner, text="显示器亮度", bg=BG, fg=TEXT,
                 font=(FONT, 9, "bold"),
                 anchor="w").pack(fill="x", padx=14, pady=(12, 6))

        for d in self.app.displays:
            block = tk.Frame(inner, bg=BG)
            block.pack(fill="x", padx=14, pady=(0, 4))

            head = tk.Frame(block, bg=BG)
            head.pack(fill="x")
            tk.Label(head, text=d.label, bg=BG, fg=TEXT,
                     font=(FONT, 9), anchor="w").pack(side="left")
            txt = tk.StringVar(value=f"{d.percent}%")
            tk.Label(head, textvariable=txt, bg=BG, fg=TEXT_DIM,
                     font=(FONT, 9), anchor="e").pack(side="right")
            self.texts.append(txt)

            sl = Slider(block, d.percent, self._make_cb(d, txt), width=240)
            sl.pack(pady=(2, 0))
            self.sliders.append(sl)

        btns = tk.Frame(inner, bg=BG)
        btns.pack(fill="x", padx=14, pady=(8, 12))
        FlatButton(btns, "全部 100%", self._reset).pack(side="left")
        FlatButton(btns, "关闭", self.hide).pack(side="right")

        win.bind("<FocusOut>", lambda e: self._on_focus_out())
        win.bind("<Escape>", lambda e: self.hide())
        win.update_idletasks()

    def _on_focus_out(self) -> None:
        if self.win is not None:
            self.win.after(200, self._check_focus)

    def _check_focus(self) -> None:
        if self.win is None:
            return
        try:
            if self.win.focus_get() is None:
                self.hide()
        except (KeyError, tk.TclError):
            self.hide()

    def _place(self, x: int, y: int) -> None:
        """用 Tk 自己的逻辑坐标系定位（进程不感知 DPI，单位一致）。"""
        if self.win is None:
            return
        self.win.update_idletasks()
        ww = self.win.winfo_width()
        wh = self.win.winfo_height()
        sw = self.win.winfo_screenwidth()
        sh = self.win.winfo_screenheight()
        px = max(8, min(x - ww // 2, sw - ww - 8))
        py = max(8, min(y - wh - 12, sh - wh - 8))
        self.win.geometry(f"+{px}+{py}")
        self.win.lift()
        self.win.focus_force()

    def _make_cb(self, d: Display, txt: tk.StringVar):
        def cb(v: int) -> None:
            d.percent = v
            d.apply()
            txt.set(f"{v}%")
            self.app.save()
            self.app.update_icon()
        return cb

    def _reset(self) -> None:
        for i, d in enumerate(self.app.displays):
            d.percent = 100
            d.apply()
            if i < len(self.sliders):
                self.sliders[i].set_value(100)
            if i < len(self.texts):
                self.texts[i].set("100%")
        self.app.save()
        self.app.update_icon()


# ---------------------------------------------------------------------------
# 主应用
# ---------------------------------------------------------------------------

class App:
    ID_QUIT = 1001
    ID_RESET = 1002

    def __init__(self) -> None:
        self.displays: List[Display] = []
        self.hwnd: Optional[int] = None
        self.nid: Optional[NOTIFYICONDATAW] = None
        self._guid = guid_from_string(TRAY_GUID)
        self._hicon: Optional[int] = None
        self._proc = ctypes.WINFUNCTYPE(ctypes.c_ssize_t, ctypes.c_void_p,
                                        w.UINT, ctypes.c_size_t,
                                        ctypes.c_ssize_t)(self._wndproc)
        self.root = tk.Tk()
        self.root.withdraw()
        self.popup = Popup(self)

    def refresh(self) -> None:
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

    def _add_icon(self) -> bool:
        nid = NOTIFYICONDATAW()
        nid.cbSize = ctypes.sizeof(NOTIFYICONDATAW)
        nid.hWnd = self.hwnd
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

    def update_icon(self) -> None:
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

    def _show_right_menu(self) -> None:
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
            user32.AppendMenuW(menu, MF_STRING, self.ID_RESET, "全部恢复 100%")
            user32.AppendMenuW(menu, MF_STRING, self.ID_QUIT, "退出")
            pt = w.POINT()
            user32.GetCursorPos(ctypes.byref(pt))
            user32.SetForegroundWindow(self.hwnd)
            cmd = user32.TrackPopupMenu(menu, TPM_RIGHTBUTTON | TPM_RETURNCMD,
                                        pt.x, pt.y, 0, self.hwnd, None)
            if cmd == self.ID_QUIT:
                self.quit()
            elif cmd == self.ID_RESET:
                for d in self.displays:
                    d.percent = 100
                    d.apply()
                self.save()
                self.update_icon()
        finally:
            user32.DestroyMenu(menu)

    def _on_hotkey(self, hid: int) -> None:
        if not self.displays:
            return
        target = self.displays[0]
        delta = STEP if hid == 1 else -STEP
        target.percent = max(MIN_PERCENT,
                             min(MAX_PERCENT, target.percent + delta))
        target.apply()
        self.save()
        self.update_icon()

    def _wndproc(self, hwnd, msg, wparam, lparam):
        try:
            if msg == WM_TRAY:
                event = lparam & 0xFFFF
                pt = w.POINT()
                user32.GetCursorPos(ctypes.byref(pt))
                if event == WM_LBUTTONUP:
                    self.root.after(0, lambda: self.popup.show(pt.x, pt.y))
                elif event in (WM_RBUTTONUP, WM_CONTEXTMENU):
                    self.root.after(0, self._show_right_menu)
                return 0
            if msg == WM_HOTKEY:
                self._on_hotkey(wparam)
                return 0
            if msg == WM_DISPLAYCHANGE:
                self.refresh()
                self.update_icon()
                return 0
            if msg == WM_DESTROY:
                user32.PostQuitMessage(0)
                return 0
            return user32.DefWindowProcW(hwnd, msg, wparam, lparam)
        except Exception as exc:  # noqa: BLE001
            print(f"[wndproc] {exc}", flush=True)
            return 0

    def quit(self) -> None:
        self.popup.hide()
        user32.DestroyWindow(self.hwnd)

    def _run_win_loop(self) -> None:
        hinst = kernel32.GetModuleHandleW(None)
        wc = WNDCLASSW()
        wc.lpfnWndProc = ctypes.cast(self._proc, ctypes.c_void_p)
        wc.hInstance = hinst
        wc.lpszClassName = "BrightnessToolTray"
        user32.RegisterClassW(ctypes.byref(wc))
        self.hwnd = user32.CreateWindowExW(
            0, "BrightnessToolTray", "BrightnessTool", 0, 0, 0, 0, 0,
            None, None, hinst, None)
        if not self.hwnd:
            print("创建窗口失败:", ctypes.get_last_error())
            return
        self.refresh()
        if not self._add_icon():
            print("托盘图标注册失败")
        user32.RegisterHotKey(self.hwnd, 1, MOD_CONTROL | MOD_ALT, VK_UP)
        user32.RegisterHotKey(self.hwnd, 2, MOD_CONTROL | MOD_ALT, VK_DOWN)

        print("=" * 46)
        print("  亮度工具已启动")
        print("=" * 46)
        for d in self.displays:
            print(f"  {d.label}: {d.percent}%")
        print()
        print("  左键点托盘图标 → 滑块面板")
        print("  右键点托盘图标 → 菜单")
        print(f"  强调色: {ACCENT}")
        print()

        msg = w.MSG()
        while user32.GetMessageW(ctypes.byref(msg), None, 0, 0) > 0:
            user32.TranslateMessage(ctypes.byref(msg))
            user32.DispatchMessageW(ctypes.byref(msg))
        user32.UnregisterHotKey(self.hwnd, 1)
        user32.UnregisterHotKey(self.hwnd, 2)
        if self.nid:
            shell32.Shell_NotifyIconW(NIM_DELETE, ctypes.byref(self.nid))
        for d in self.displays:
            d.close()

    def run(self) -> int:
        import threading
        threading.Thread(target=self._run_win_loop, daemon=True,
                         name="win-loop").start()
        self.root.mainloop()
        return 0


def main() -> int:
    return App().run()


if __name__ == "__main__":
    sys.exit(main())
