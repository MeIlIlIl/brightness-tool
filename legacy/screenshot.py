"""用 GDI BitBlt 截屏，存成 PNG。纯 ctypes，不依赖第三方库。"""
from __future__ import annotations

import ctypes
import ctypes.wintypes as w
import struct
import sys
import zlib
from pathlib import Path

user32 = ctypes.WinDLL("user32", use_last_error=True)
gdi32 = ctypes.WinDLL("gdi32", use_last_error=True)

user32.GetDC.argtypes = (ctypes.c_void_p,)
user32.GetDC.restype = w.HDC
user32.ReleaseDC.argtypes = (ctypes.c_void_p, w.HDC)
user32.ReleaseDC.restype = ctypes.c_int
user32.GetSystemMetrics.argtypes = (ctypes.c_int,)
user32.GetSystemMetrics.restype = ctypes.c_int

gdi32.CreateCompatibleDC.argtypes = (w.HDC,)
gdi32.CreateCompatibleDC.restype = w.HDC
gdi32.CreateCompatibleBitmap.argtypes = (w.HDC, ctypes.c_int, ctypes.c_int)
gdi32.CreateCompatibleBitmap.restype = ctypes.c_void_p
gdi32.SelectObject.argtypes = (w.HDC, ctypes.c_void_p)
gdi32.SelectObject.restype = ctypes.c_void_p
gdi32.BitBlt.argtypes = (w.HDC, ctypes.c_int, ctypes.c_int, ctypes.c_int,
                         ctypes.c_int, w.HDC, ctypes.c_int, ctypes.c_int, w.DWORD)
gdi32.BitBlt.restype = w.BOOL
gdi32.DeleteObject.argtypes = (ctypes.c_void_p,)
gdi32.DeleteObject.restype = w.BOOL
gdi32.DeleteDC.argtypes = (w.HDC,)
gdi32.DeleteDC.restype = w.BOOL
gdi32.GetDIBits.argtypes = (w.HDC, ctypes.c_void_p, w.UINT, w.UINT,
                            ctypes.c_void_p, ctypes.c_void_p, w.UINT)
gdi32.GetDIBits.restype = ctypes.c_int

SRCCOPY = 0x00CC0020
BI_RGB = 0
DIB_RGB_COLORS = 0


class BITMAPINFOHEADER(ctypes.Structure):
    _fields_ = [("biSize", w.DWORD), ("biWidth", w.LONG), ("biHeight", w.LONG),
                ("biPlanes", w.WORD), ("biBitCount", w.WORD),
                ("biCompression", w.DWORD), ("biSizeImage", w.DWORD),
                ("biXPelsPerMeter", w.LONG), ("biYPelsPerMeter", w.LONG),
                ("biClrUsed", w.DWORD), ("biClrImportant", w.DWORD)]


class BITMAPINFO(ctypes.Structure):
    _fields_ = [("bmiHeader", BITMAPINFOHEADER),
                ("bmiColors", w.DWORD * 3)]


def capture(x: int, y: int, width: int, height: int) -> bytes:
    """返回 BGRA 像素（自上而下）。"""
    hdc_screen = user32.GetDC(None)
    hdc_mem = gdi32.CreateCompatibleDC(hdc_screen)
    hbmp = gdi32.CreateCompatibleBitmap(hdc_screen, width, height)
    old = gdi32.SelectObject(hdc_mem, hbmp)

    gdi32.BitBlt(hdc_mem, 0, 0, width, height, hdc_screen, x, y, SRCCOPY)

    bmi = BITMAPINFO()
    bmi.bmiHeader.biSize = ctypes.sizeof(BITMAPINFOHEADER)
    bmi.bmiHeader.biWidth = width
    bmi.bmiHeader.biHeight = -height        # 负数 = 自上而下
    bmi.bmiHeader.biPlanes = 1
    bmi.bmiHeader.biBitCount = 32
    bmi.bmiHeader.biCompression = BI_RGB

    buf = (ctypes.c_ubyte * (width * height * 4))()
    gdi32.GetDIBits(hdc_mem, hbmp, 0, height, ctypes.byref(buf),
                    ctypes.byref(bmi), DIB_RGB_COLORS)

    gdi32.SelectObject(hdc_mem, old)
    gdi32.DeleteObject(hbmp)
    gdi32.DeleteDC(hdc_mem)
    user32.ReleaseDC(None, hdc_screen)
    return bytes(buf)


def write_png(path: Path, width: int, height: int, bgra: bytes) -> None:
    """把 BGRA 写成 PNG（RGB 顺序）。"""
    rows = []
    for y in range(height):
        row = bytearray(b"\x00")            # filter type 0
        base = y * width * 4
        for x in range(width):
            i = base + x * 4
            row += bytes((bgra[i + 2], bgra[i + 1], bgra[i + 0]))
        rows.append(bytes(row))
    raw = b"".join(rows)

    def chunk(tag: bytes, data: bytes) -> bytes:
        c = struct.pack(">I", len(data)) + tag + data
        return c + struct.pack(">I", zlib.crc32(tag + data) & 0xFFFFFFFF)

    ihdr = struct.pack(">IIBBBBB", width, height, 8, 2, 0, 0, 0)
    png = (b"\x89PNG\r\n\x1a\n"
           + chunk(b"IHDR", ihdr)
           + chunk(b"IDAT", zlib.compress(raw, 6))
           + chunk(b"IEND", b""))
    path.write_bytes(png)


def main() -> int:
    args = sys.argv[1:]
    if args and args[0] == "all":
        x = user32.GetSystemMetrics(76)
        y = user32.GetSystemMetrics(77)
        width = user32.GetSystemMetrics(78)
        height = user32.GetSystemMetrics(79)
        out = Path(args[1]) if len(args) > 1 else Path("screen_all.png")
    elif len(args) >= 5:
        x, y, width, height = (int(v) for v in args[:4])
        out = Path(args[4])
    else:
        x = y = 0
        width = user32.GetSystemMetrics(0)
        height = user32.GetSystemMetrics(1)
        out = Path("screen.png")

    print(f"截屏区域: ({x},{y}) {width}x{height}")
    bgra = capture(x, y, width, height)
    write_png(out, width, height, bgra)
    print(f"已保存: {out.resolve()}  ({out.stat().st_size} 字节)")
    return 0


if __name__ == "__main__":
    sys.exit(main())


def capture_window(hwnd: int, out: Path) -> bool:
    """用 PrintWindow 抓指定窗口（含 DWM 合成内容）。"""
    user32.GetWindowRect.argtypes = (ctypes.c_void_p, ctypes.POINTER(w.RECT))
    user32.GetWindowRect.restype = w.BOOL
    user32.PrintWindow.argtypes = (ctypes.c_void_p, w.HDC, w.UINT)
    user32.PrintWindow.restype = w.BOOL

    r = w.RECT()
    if not user32.GetWindowRect(ctypes.c_void_p(hwnd), ctypes.byref(r)):
        return False
    width = r.right - r.left
    height = r.bottom - r.top
    if width <= 0 or height <= 0:
        return False

    hdc_screen = user32.GetDC(None)
    hdc_mem = gdi32.CreateCompatibleDC(hdc_screen)
    hbmp = gdi32.CreateCompatibleBitmap(hdc_screen, width, height)
    old = gdi32.SelectObject(hdc_mem, hbmp)

    # PW_RENDERFULLCONTENT = 0x00000002
    ok = user32.PrintWindow(ctypes.c_void_p(hwnd), hdc_mem, 0x00000002)

    bmi = BITMAPINFO()
    bmi.bmiHeader.biSize = ctypes.sizeof(BITMAPINFOHEADER)
    bmi.bmiHeader.biWidth = width
    bmi.bmiHeader.biHeight = -height
    bmi.bmiHeader.biPlanes = 1
    bmi.bmiHeader.biBitCount = 32
    bmi.bmiHeader.biCompression = BI_RGB
    buf = (ctypes.c_ubyte * (width * height * 4))()
    gdi32.GetDIBits(hdc_mem, hbmp, 0, height, ctypes.byref(buf),
                    ctypes.byref(bmi), DIB_RGB_COLORS)

    gdi32.SelectObject(hdc_mem, old)
    gdi32.DeleteObject(hbmp)
    gdi32.DeleteDC(hdc_mem)
    user32.ReleaseDC(None, hdc_screen)

    if ok:
        write_png(out, width, height, bytes(buf))
    return bool(ok)
