# BrightnessTool

Windows 双屏亮度调节工具，外观模仿系统音量面板。

因为外接屏不支持 DDC/CI，只能用 gamma ramp 做软件亮度调节。

![界面](docs/screenshot.png)

## 下载

**[BrightnessTool-v1.0.0-x64.zip](https://github.com/MeIlIlIl/brightness-tool/releases/download/v1.0.0/BrightnessTool-v1.0.0-x64.zip)** — 解压后双击 `BrightnessTool.exe` 即可，无需安装 Python。

- 系统要求：Windows 10 / 11（64 位）
- 单文件，7.1 MB，无第三方依赖

## 功能

- 两块屏独立调节亮度
- 托盘图标，左键弹面板，右键菜单
- 快捷键 `Ctrl+Alt+↑` / `Ctrl+Alt+↓`
- 亮度记忆，重启恢复
- 纯 ctypes + Win32，无第三方依赖

## 关键限制

**亮度范围只能是 50%~100%。**

这是 NVIDIA 驱动的硬限制：`SetDeviceGammaRamp` 要求 ramp 末值（白点）必须 >= 32768，
否则整个写入被拒绝。实测数据：

| 亮度 | 白点 | 结果 |
|---|---|---|
| 100% | 65535 | ✅ |
| 70% | 45874 | ✅ |
| **50%** | **32768** | ✅ 下限 |
| **49%** | **32112** | ❌ 拒绝 |
| 30% | 19660 | ❌ 拒绝 |

需要更暗只能用显示器物理按键。

## 原理

### 亮度 vs 对比度

这是两种不同的 gamma 曲线，容易搞混：

```
亮度调节：输出 = 输入 × scale
    黑点 0（黑仍是黑）
    白点 65535×scale（白变暗）
    → 整幅画面按比例变暗

对比度调节：输出 = 65535 × (输入/255)^k
    黑点 0
    白点 65535（白不变）
    → 只压中间调，暗部更暗
```

本工具用的是**亮度调节**（纯线性缩放）。

### 为什么不用 DDC/CI

外接屏（LGAO，EDID 厂商码 `SGT`）不支持 DDC/CI，
`GetMonitorBrightness` 返回 `0xC0262582`（I2C 传输错误）。

## 用法

### 直接运行 exe

下载 `BrightnessTool.exe`，双击运行。托盘出现太阳图标。

### 从源码运行

```bash
python src/BrightnessTool.py
```

### 打包

```bash
python -m pip install pyinstaller
python -m PyInstaller --onefile --noconsole --name BrightnessTool src/BrightnessTool.py
```

### 开机自启

```powershell
$exe = "$env:LOCALAPPDATA\BrightnessTool\BrightnessTool.exe"
Set-ItemProperty -Path 'HKCU:\Software\Microsoft\Windows\CurrentVersion\Run' `
                 -Name 'BrightnessTool' -Value "`"$exe`""
```

## 配置

`%LOCALAPPDATA%\BrightnessTool\config.json`

```json
{
  "\\\\.\\DISPLAY1": 80,
  "\\\\.\\DISPLAY2": 60
}
```

## 踩过的坑

| 问题 | 现象 | 正确做法 |
|---|---|---|
| `SetDeviceGammaRamp` 返回值 | 返回 0 是失败，不检查会误以为成功 | 必须检查返回值 + 读回验证 |
| 白点下限 | 49% 被拒绝 | 白点 >= 32768，即亮度 >= 50% |
| 曲线分段 | 50% 上下用不同曲线，跨点时画面突变 | 用单条曲线 |
| `self._w` 覆盖 | tkinter 内部属性被覆盖，控件创建失败 | 用 `self._width` |
| `WM_INPUT` 的 hRawInput | 在 lParam，不在 wParam | `ctypes.c_void_p(lparam)` |
| `DrawTextW`/`FillRect` | 在 user32，不在 gdi32 | 查清归属再声明 |
| DPI 感知 | 加了之后坐标错乱 | Win32 面板必须声明，且全程用物理像素 |

## 目录

```
src/BrightnessTool.py   主程序（Win32 自绘）
legacy/                 历史版本
  brightness_native.py  Win32 原生控件版
  brightness_tk.py      Tk 版
  brightness_wpf.ps1    WPF 版
  wpf_prototype.ps1     WPF 原型
  screenshot.py         截屏工具
docs/                   截图
```

## 环境

- Windows 10/11
- Python 3.8+（仅源码运行需要）
- .NET Framework 4.8（仅 WPF 版需要）

## 许可证

MIT
