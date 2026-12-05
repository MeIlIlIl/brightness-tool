"""显示器亮度调节 —— 核心库（gamma 控制）。

关键发现（实测）
================

NVIDIA 驱动对 SetDeviceGammaRamp 有两个硬性约束：

1. **末值下限**：ramp[255] 不能低于约 32768，否则整个写入被拒绝
   （实测：50%/末值 32768 生效，40%/末值 26214 被拒绝）

2. **返回值必须检查**：写入失败时返回 0，且不抛异常。
   不检查就会误以为成功（这是我之前踩的坑）。

因此采用两条曲线：

  * 亮度 >= 50%：线性缩放。输出 = 输入 × scale。
    端点末值 = 65535 × scale >= 32768，驱动接受。
    效果：整体变暗，对比度不变。

  * 亮度 <  50%：gamma 曲线。输出 = 65535 × (输入/255)^g。
    端点固定 0/65535，驱动接受。
    效果：变暗，但对比度会加深（暗部压死）。

实测数据（DISPLAY1 / DISPLAY2 一致）
------------------------------------
    100%  端点 65535  写入=1  生效
     80%  端点 52428  写入=1  生效
     60%  端点 39321  写入=1  生效
     50%  端点 32768  写入=1  生效
     40%  端点 26214  写入=0  拒绝   ← 末值低于 32768
     30%  端点 19660  写入=0  拒绝
"""
from __future__ import annotations

import ctypes
import ctypes.wintypes as w
from typing import Optional, Tuple

gdi32 = ctypes.WinDLL("gdi32", use_last_error=True)

gdi32.CreateDCW.argtypes = (w.LPCWSTR, w.LPCWSTR, w.LPCWSTR, ctypes.c_void_p)
gdi32.CreateDCW.restype = w.HDC
gdi32.DeleteDC.argtypes = (w.HDC,)
gdi32.DeleteDC.restype = w.BOOL
gdi32.GetDeviceGammaRamp.argtypes = (w.HDC, ctypes.c_void_p)
gdi32.GetDeviceGammaRamp.restype = w.BOOL
gdi32.SetDeviceGammaRamp.argtypes = (w.HDC, ctypes.c_void_p)
gdi32.SetDeviceGammaRamp.restype = w.BOOL

RAMP_SIZE = 256 * 3

# 线性缩放的安全下限：末值必须 >= 32768，即 scale >= 0.5
LINEAR_MIN_SCALE = 0.5
# 亮度下限（百分比）
MIN_PERCENT = 20
MAX_PERCENT = 100
# 线性曲线可用的最低亮度
LINEAR_MIN_PERCENT = 50


def build_ramp(percent: int) -> ctypes.Array:
    """按亮度百分比生成 gamma ramp。

    >= 50% 用线性缩放（对比度不变）；
    <  50% 用 gamma 曲线（端点固定，但对比度会加深）。
    """
    percent = max(MIN_PERCENT, min(MAX_PERCENT, int(percent)))
    scale = percent / 100.0
    ramp = (ctypes.c_ushort * RAMP_SIZE)()

    if scale >= LINEAR_MIN_SCALE:
        # 线性缩放：末值 = 65535*scale >= 32768，驱动接受
        for ch in range(3):
            base = ch * 256
            for i in range(256):
                ramp[base + i] = max(0, min(65535, int(round(i * 257 * scale))))
    else:
        # gamma 曲线：端点固定 0/65535，驱动接受
        # 把 scale 映射成指数：scale=0.5 → g=2.0，scale=0.2 → g=5.0
        g = 1.0 / scale
        for ch in range(3):
            base = ch * 256
            for i in range(256):
                x = i / 255.0
                ramp[base + i] = max(0, min(65535, int(round(65535 * (x ** g)))))
    return ramp


def is_linear(percent: int) -> bool:
    """这个亮度是否走线性曲线（对比度不变）。"""
    return percent >= LINEAR_MIN_PERCENT


class GammaController:
    """单个显示器的 gamma 控制。"""

    def __init__(self, devname: str) -> None:
        self.devname = devname
        self.hdc: Optional[int] = None
        self.original: Optional[ctypes.Array] = None
        self.percent = 100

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

    def set_brightness(self, percent: int) -> Tuple[bool, str]:
        """设置亮度。返回 (是否成功, 说明)。"""
        if not self.open() or self.hdc is None:
            return False, "无法获取显示器 DC"

        percent = max(MIN_PERCENT, min(MAX_PERCENT, int(percent)))
        ramp = build_ramp(percent)

        ok = bool(gdi32.SetDeviceGammaRamp(self.hdc, ctypes.byref(ramp)))
        if not ok:
            return False, "驱动拒绝了写入"

        # 读回验证：确认真的生效
        back = (ctypes.c_ushort * RAMP_SIZE)()
        if gdi32.GetDeviceGammaRamp(self.hdc, ctypes.byref(back)):
            if abs(back[128] - ramp[128]) > 300:
                return False, "写入后读回值不符，驱动忽略了"

        self.percent = percent
        mode = "线性" if is_linear(percent) else "gamma"
        return True, f"{percent}% ({mode})"

    def restore(self) -> None:
        """恢复原始 gamma。"""
        if self.hdc and self.original is not None:
            gdi32.SetDeviceGammaRamp(self.hdc, ctypes.byref(self.original))

    def close(self) -> None:
        self.restore()
        if self.hdc:
            gdi32.DeleteDC(self.hdc)
            self.hdc = None


# ---------------------------------------------------------------------------
# 显示器枚举
# ---------------------------------------------------------------------------

user32 = ctypes.WinDLL("user32", use_last_error=True)


class DISPLAY_DEVICEW(ctypes.Structure):
    _fields_ = [
        ("cb", w.DWORD), ("DeviceName", w.WCHAR * 32),
        ("DeviceString", w.WCHAR * 128), ("StateFlags", w.DWORD),
        ("DeviceID", w.WCHAR * 128), ("DeviceKey", w.WCHAR * 128),
    ]


user32.EnumDisplayDevicesW.argtypes = (w.LPCWSTR, w.DWORD, ctypes.c_void_p, w.DWORD)
user32.EnumDisplayDevicesW.restype = w.BOOL


def enum_displays():
    """枚举已连接桌面的显示输出。"""
    out = []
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

        out.append({"devname": dd.DeviceName, "label": label, "mon_id": mon_id})
    return out


if __name__ == "__main__":
    import sys

    print("=== 显示器 ===")
    for d in enum_displays():
        print(f"  {d['label']:12s} {d['devname']}  {d['mon_id'][:45]}")

    print("\n=== 亮度曲线测试 ===")
    devs = enum_displays()
    if devs:
        c = GammaController(devs[0]["devname"])
        if c.open():
            print(f"  原始中点: {c.original[128] if c.original is not None else 'N/A'}")
            for pct in (100, 90, 80, 70, 60, 50, 40, 30, 20):
                ok, msg = c.set_brightness(pct)
                mark = "OK" if ok else "失败"
                print(f"  {pct:3d}%  {mark:4s}  {msg}")
            c.close()
            print("  已恢复")
