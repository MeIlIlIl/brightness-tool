<#
.SYNOPSIS
    亮度调节器 —— WPF 原生外观版

.DESCRIPTION
    Windows 10 设置页风格的亮度面板。

    亮度原理：改显卡 gamma ramp 做线性缩放（等价 Linux xrandr --brightness），
    任何显示器都能用，不要求 DDC/CI。

    外观：自定义 ControlTemplate 复刻 Win10 Fluent 滑块
      - 圆角轨道 4px
      - 圆形手柄 18px，白描边，悬停放大
      - 强调色取自系统设置

.PARAMETER Test
    测试模式：固定位置显示，不因失焦关闭，便于截图验证
#>

param([switch]$Test)

Add-Type -AssemblyName PresentationFramework, PresentationCore, WindowsBase
Add-Type -AssemblyName System.Windows.Forms, System.Drawing

# ---------------------------------------------------------------------------
# P/Invoke（一个类型包含全部）
# ---------------------------------------------------------------------------

if (-not ('BrtNative' -as [type])) {
Add-Type -TypeDefinition @'
using System;
using System.Runtime.InteropServices;

public static class BrtNative
{
    [StructLayout(LayoutKind.Sequential, CharSet = CharSet.Unicode)]
    public struct DISPLAY_DEVICE
    {
        public int cb;
        [MarshalAs(UnmanagedType.ByValTStr, SizeConst = 32)] public string DeviceName;
        [MarshalAs(UnmanagedType.ByValTStr, SizeConst = 128)] public string DeviceString;
        public int StateFlags;
        [MarshalAs(UnmanagedType.ByValTStr, SizeConst = 128)] public string DeviceID;
        [MarshalAs(UnmanagedType.ByValTStr, SizeConst = 128)] public string DeviceKey;
    }

    [StructLayout(LayoutKind.Sequential)]
    public struct POINT { public int X; public int Y; }

    [DllImport("user32.dll", CharSet = CharSet.Unicode)]
    public static extern bool EnumDisplayDevices(string lpDevice, uint iDevNum,
        ref DISPLAY_DEVICE lpDisplayDevice, uint dwFlags);

    [DllImport("user32.dll")]
    public static extern bool SetProcessDpiAwarenessContext(IntPtr value);

    [DllImport("user32.dll")]
    public static extern int GetSystemMetrics(int index);

    [DllImport("user32.dll")]
    public static extern bool GetCursorPos(out POINT pt);

    [DllImport("gdi32.dll", CharSet = CharSet.Unicode)]
    public static extern IntPtr CreateDC(string driver, string device, string port, IntPtr pdm);

    [DllImport("gdi32.dll")]
    public static extern bool DeleteDC(IntPtr hdc);

    [DllImport("gdi32.dll")]
    public static extern bool GetDeviceGammaRamp(IntPtr hdc, ushort[] ramp);

    [DllImport("gdi32.dll")]
    public static extern bool SetDeviceGammaRamp(IntPtr hdc, ushort[] ramp);

    // 包装方法：PowerShell 直接传 ref 结构体不可靠，必须走 C# 内部
    public static DISPLAY_DEVICE? GetDevice(uint index)
    {
        DISPLAY_DEVICE dd = new DISPLAY_DEVICE();
        dd.cb = Marshal.SizeOf(typeof(DISPLAY_DEVICE));
        if (!EnumDisplayDevices(null, index, ref dd, 0)) return null;
        return dd;
    }

    public static DISPLAY_DEVICE? GetMonitor(string adapter, uint index)
    {
        DISPLAY_DEVICE md = new DISPLAY_DEVICE();
        md.cb = Marshal.SizeOf(typeof(DISPLAY_DEVICE));
        if (!EnumDisplayDevices(adapter, index, ref md, 0)) return null;
        return md;
    }
}
'@
}

# 每显示器 DPI 感知（必须在创建任何窗口之前）
try { [BrtNative]::SetProcessDpiAwarenessContext([IntPtr](-4)) | Out-Null } catch { }

# ---------------------------------------------------------------------------
# 配置
# ---------------------------------------------------------------------------

$MIN_PCT = 30
$MAX_PCT = 100
$CONFIG_DIR = Join-Path $env:LOCALAPPDATA 'BrightnessTool'
$CONFIG_FILE = Join-Path $CONFIG_DIR 'config.json'

function Get-AccentHex {
    try {
        $a = Get-ItemProperty 'HKCU:\Software\Microsoft\Windows\CurrentVersion\Explorer\Accent' -ErrorAction Stop
        $v = $a.AccentColorMenu
        $r = $v -band 0xFF; $g = ($v -shr 8) -band 0xFF; $b = ($v -shr 16) -band 0xFF
        if (($r + $g + $b) -gt 0) { return '#{0:X2}{1:X2}{2:X2}' -f $r, $g, $b }
    } catch { }
    return '#0099BC'
}

# ---------------------------------------------------------------------------
# 显示器
# ---------------------------------------------------------------------------

function Get-DisplayList {
    $out = @()
    for ($i = 0; $i -lt 16; $i++) {
        $dd = [BrtNative]::GetDevice([uint32]$i)
        if ($null -eq $dd) { break }
        if (-not ($dd.StateFlags -band 1)) { continue }

        $monId = ''
        for ($j = 0; $j -lt 4; $j++) {
            $md = [BrtNative]::GetMonitor($dd.DeviceName, [uint32]$j)
            if ($null -eq $md) { break }
            if ($md.DeviceID) { $monId = $md.DeviceID; break }
        }

        $label = '显示器'
        if ($monId -match 'BOE') { $label = '笔记本内屏' }
        elseif ($monId -match 'SGT') { $label = '外接屏' }
        elseif ($monId) { $label = '显示器 ' + $monId.Substring([Math]::Min(8, $monId.Length)) }

        $out += [PSCustomObject]@{
            DeviceName = $dd.DeviceName
            Label      = $label
            Percent    = 100
            Hdc        = [IntPtr]::Zero
            Original   = $null
        }
    }
    return $out
}

function Set-DisplayBrightness {
    param($Display, [int]$Percent)
    $Percent = [Math]::Max($MIN_PCT, [Math]::Min($MAX_PCT, $Percent))

    if ($Display.Hdc -eq [IntPtr]::Zero) {
        $dc = [BrtNative]::CreateDC($Display.DeviceName, $null, $null, [IntPtr]::Zero)
        if ($dc -eq [IntPtr]::Zero) { return $false }
        $Display.Hdc = $dc
        $orig = New-Object 'UInt16[]' 768
        if ([BrtNative]::GetDeviceGammaRamp($dc, $orig)) { $Display.Original = $orig }
    }

    $scale = $Percent / 100.0
    $ramp = New-Object 'UInt16[]' 768

    if ($scale -ge 0.5) {
        # 线性缩放：末值 >= 32768，驱动接受，对比度不变
        for ($ch = 0; $ch -lt 3; $ch++) {
            $base = $ch * 256
            for ($k = 0; $k -lt 256; $k++) {
                $v = [int][Math]::Round($k * 257 * $scale)
                if ($v -gt 65535) { $v = 65535 }
                if ($v -lt 0) { $v = 0 }
                $ramp[$base + $k] = [UInt16]$v
            }
        }
    } else {
        # gamma 曲线：端点固定 0/65535，驱动接受，但对比度会加深
        $g = 1.0 / $scale
        for ($ch = 0; $ch -lt 3; $ch++) {
            $base = $ch * 256
            for ($k = 0; $k -lt 256; $k++) {
                $x = $k / 255.0
                $v = [int][Math]::Round(65535 * [Math]::Pow($x, $g))
                if ($v -gt 65535) { $v = 65535 }
                if ($v -lt 0) { $v = 0 }
                $ramp[$base + $k] = [UInt16]$v
            }
        }
    }

    $ok = [BrtNative]::SetDeviceGammaRamp($Display.Hdc, $ramp)
    if (-not $ok) { return $false }

    # 读回验证：确认驱动真的接受了
    $back = New-Object 'UInt16[]' 768
    if ([BrtNative]::GetDeviceGammaRamp($Display.Hdc, $back)) {
        if ([Math]::Abs($back[128] - $ramp[128]) -gt 300) { return $false }
    }
    return $true
}

function Restore-Display {
    param($Display)
    if ($Display.Hdc -ne [IntPtr]::Zero) {
        if ($Display.Original) {
            [BrtNative]::SetDeviceGammaRamp($Display.Hdc, $Display.Original) | Out-Null
        }
        [BrtNative]::DeleteDC($Display.Hdc) | Out-Null
        $Display.Hdc = [IntPtr]::Zero
    }
}

function Import-BrtConfig {
    $map = @{}
    try {
        if (Test-Path $CONFIG_FILE) {
            $data = Get-Content $CONFIG_FILE -Raw -Encoding UTF8 | ConvertFrom-Json
            foreach ($p in $data.PSObject.Properties) { $map[$p.Name] = [int]$p.Value }
        }
    } catch { }
    return $map
}

function Export-BrtConfig {
    param($Displays)
    try {
        if (-not (Test-Path $CONFIG_DIR)) {
            New-Item -ItemType Directory -Path $CONFIG_DIR -Force | Out-Null
        }
        $obj = [ordered]@{}
        foreach ($d in $Displays) { $obj[$d.DeviceName] = $d.Percent }
        $obj | ConvertTo-Json | Set-Content $CONFIG_FILE -Encoding UTF8
    } catch { }
}

# ---------------------------------------------------------------------------
# 初始化
# ---------------------------------------------------------------------------

$displays = @(Get-DisplayList)
$saved = Import-BrtConfig
foreach ($d in $displays) {
    $pct = 100
    if ($saved.ContainsKey($d.DeviceName)) { $pct = $saved[$d.DeviceName] }
    $d.Percent = [Math]::Max($MIN_PCT, [Math]::Min($MAX_PCT, $pct))
    Set-DisplayBrightness -Display $d -Percent $d.Percent | Out-Null
}

Write-Host ("显示器: " + (($displays | ForEach-Object { "$($_.Label)=$($_.Percent)%" }) -join ', '))

# ---------------------------------------------------------------------------
# XAML
# ---------------------------------------------------------------------------

$accentHex = Get-AccentHex

$rowsXml = ''
$idx = 0
foreach ($d in $displays) {
    $rowsXml += @"
      <Grid Margin="0,0,0,2">
        <TextBlock Text="$($d.Label)" FontSize="12"
                   Foreground="{StaticResource TextBrush}"/>
        <TextBlock x:Name="Pct$idx" Text="$($d.Percent)%" FontSize="12"
                   HorizontalAlignment="Right"
                   Foreground="{StaticResource TextDimBrush}"/>
      </Grid>
      <Slider x:Name="Slider$idx" Style="{StaticResource Win10Slider}"
              Minimum="$MIN_PCT" Maximum="$MAX_PCT"
              Value="$($d.Percent)" Margin="0,0,0,14"/>

"@
    $idx++
}

$xaml = @"
<Window xmlns="http://schemas.microsoft.com/winfx/2006/xaml/presentation"
        xmlns:x="http://schemas.microsoft.com/winfx/2006/xaml"
        Title="显示器亮度"
        Width="380"
        SizeToContent="Height"
        WindowStyle="None"
        ResizeMode="NoResize"
        AllowsTransparency="True"
        Background="Transparent"
        ShowInTaskbar="False"
        Topmost="True"
        UseLayoutRounding="True"
        SnapsToDevicePixels="True"
        TextOptions.TextFormattingMode="Display"
        FontFamily="Microsoft YaHei UI">
  <Window.Resources>
    <SolidColorBrush x:Key="AccentBrush" Color="$accentHex"/>
    <SolidColorBrush x:Key="TrackBrush" Color="#E6E6E6"/>
    <SolidColorBrush x:Key="TextBrush" Color="#1F1F1F"/>
    <SolidColorBrush x:Key="TextDimBrush" Color="#6E6E6E"/>
    <SolidColorBrush x:Key="LineBrush" Color="#E0E0E0"/>
    <SolidColorBrush x:Key="BtnBrush" Color="#F7F7F7"/>
    <SolidColorBrush x:Key="BtnHoverBrush" Color="#EDEDED"/>
    <SolidColorBrush x:Key="BtnPressBrush" Color="#DFDFDF"/>

    <Style x:Key="Win10Slider" TargetType="Slider">
      <Setter Property="Height" Value="32"/>
      <Setter Property="VerticalAlignment" Value="Center"/>
      <Setter Property="IsMoveToPointEnabled" Value="True"/>
      <Setter Property="Template">
        <Setter.Value>
          <ControlTemplate TargetType="Slider">
            <Grid Background="Transparent">
              <Border Height="4" CornerRadius="2"
                      Background="{StaticResource TrackBrush}"
                      VerticalAlignment="Center"/>
              <Track x:Name="PART_Track" VerticalAlignment="Center">
                <Track.DecreaseRepeatButton>
                  <RepeatButton Command="Slider.DecreaseLarge"
                                Focusable="False" Cursor="Hand">
                    <RepeatButton.Template>
                      <ControlTemplate TargetType="RepeatButton">
                        <Border Height="4" CornerRadius="2"
                                Background="{StaticResource AccentBrush}"
                                VerticalAlignment="Center"/>
                      </ControlTemplate>
                    </RepeatButton.Template>
                  </RepeatButton>
                </Track.DecreaseRepeatButton>
                <Track.IncreaseRepeatButton>
                  <RepeatButton Command="Slider.IncreaseLarge"
                                Focusable="False" Cursor="Hand">
                    <RepeatButton.Template>
                      <ControlTemplate TargetType="RepeatButton">
                        <Border Height="4" Background="Transparent"
                                VerticalAlignment="Center"/>
                      </ControlTemplate>
                    </RepeatButton.Template>
                  </RepeatButton>
                </Track.IncreaseRepeatButton>
                <Track.Thumb>
                  <Thumb Cursor="Hand">
                    <Thumb.Template>
                      <ControlTemplate TargetType="Thumb">
                        <Grid Width="24" Height="24" Background="Transparent">
                          <Ellipse x:Name="DotShadow" Width="18" Height="18"
                                   Fill="#26000000" Margin="0,2,0,0"/>
                          <Ellipse x:Name="Dot" Width="18" Height="18"
                                   Fill="{StaticResource AccentBrush}"
                                   Stroke="White" StrokeThickness="2"/>
                        </Grid>
                        <ControlTemplate.Triggers>
                          <Trigger Property="IsMouseOver" Value="True">
                            <Setter TargetName="Dot" Property="Width" Value="22"/>
                            <Setter TargetName="Dot" Property="Height" Value="22"/>
                            <Setter TargetName="DotShadow" Property="Width" Value="22"/>
                            <Setter TargetName="DotShadow" Property="Height" Value="22"/>
                          </Trigger>
                          <Trigger Property="IsDragging" Value="True">
                            <Setter TargetName="Dot" Property="Width" Value="22"/>
                            <Setter TargetName="Dot" Property="Height" Value="22"/>
                          </Trigger>
                        </ControlTemplate.Triggers>
                      </ControlTemplate>
                    </Thumb.Template>
                  </Thumb>
                </Track.Thumb>
              </Track>
            </Grid>
          </ControlTemplate>
        </Setter.Value>
      </Setter>
    </Style>

    <Style x:Key="Win10Button" TargetType="Button">
      <Setter Property="Height" Value="30"/>
      <Setter Property="Padding" Value="14,0"/>
      <Setter Property="FontSize" Value="12"/>
      <Setter Property="Foreground" Value="{StaticResource TextBrush}"/>
      <Setter Property="Background" Value="{StaticResource BtnBrush}"/>
      <Setter Property="BorderBrush" Value="{StaticResource LineBrush}"/>
      <Setter Property="BorderThickness" Value="1"/>
      <Setter Property="Cursor" Value="Hand"/>
      <Setter Property="Template">
        <Setter.Value>
          <ControlTemplate TargetType="Button">
            <Border x:Name="Bd"
                    Background="{TemplateBinding Background}"
                    BorderBrush="{TemplateBinding BorderBrush}"
                    BorderThickness="{TemplateBinding BorderThickness}"
                    CornerRadius="3">
              <ContentPresenter HorizontalAlignment="Center"
                                VerticalAlignment="Center"
                                Margin="{TemplateBinding Padding}"/>
            </Border>
            <ControlTemplate.Triggers>
              <Trigger Property="IsMouseOver" Value="True">
                <Setter TargetName="Bd" Property="Background"
                        Value="{StaticResource BtnHoverBrush}"/>
              </Trigger>
              <Trigger Property="IsPressed" Value="True">
                <Setter TargetName="Bd" Property="Background"
                        Value="{StaticResource BtnPressBrush}"/>
              </Trigger>
            </ControlTemplate.Triggers>
          </ControlTemplate>
        </Setter.Value>
      </Setter>
    </Style>
  </Window.Resources>

  <Border CornerRadius="8" Background="White"
          BorderBrush="{StaticResource LineBrush}"
          BorderThickness="1" Margin="10">
    <Border.Effect>
      <DropShadowEffect BlurRadius="14" ShadowDepth="3"
                        Opacity="0.16" Color="Black"/>
    </Border.Effect>
    <StackPanel Margin="20,18,20,18">
      <TextBlock Text="显示器亮度"
                 FontSize="15" FontWeight="SemiBold"
                 Foreground="{StaticResource TextBrush}"
                 Margin="0,0,0,16"/>
$rowsXml      <Grid>
        <Button x:Name="ResetBtn" Content="全部 100%"
                Style="{StaticResource Win10Button}"
                HorizontalAlignment="Left" Width="106"/>
        <Button x:Name="CloseBtn" Content="关闭"
                Style="{StaticResource Win10Button}"
                HorizontalAlignment="Right" Width="80"/>
      </Grid>
    </StackPanel>
  </Border>
</Window>
"@

$reader = [System.Xml.XmlNodeReader]::new([xml]$xaml)
$window = [Windows.Markup.XamlReader]::Load($reader)

# ---------------------------------------------------------------------------
# 事件绑定
# ---------------------------------------------------------------------------

for ($i = 0; $i -lt $displays.Count; $i++) {
    $sl = $window.FindName("Slider$i")
    $pct = $window.FindName("Pct$i")
    $d = $displays[$i]

    $handler = {
        param($sender, $args)
        $val = [int][Math]::Round($sender.Value)
        $pctBlock.Text = "$val%"
        Set-DisplayBrightness -Display $target -Percent $val | Out-Null
        $target.Percent = $val
        Export-BrtConfig -Displays $allDisplays
    }.GetNewClosure()

    # GetNewClosure 无法直接引用 $d/$pct，改用脚本作用域变量
    $script:pctBlock = $pct
    $script:target = $d
    $script:allDisplays = $displays
    $sl.Add_ValueChanged($handler)
}

$window.FindName('ResetBtn').Add_Click({
    for ($i = 0; $i -lt $script:allDisplays.Count; $i++) {
        $window.FindName("Slider$i").Value = 100
    }
})

$window.FindName('CloseBtn').Add_Click({ $window.Close() })

# ---------------------------------------------------------------------------
# 定位
# ---------------------------------------------------------------------------

$window.Add_SourceInitialized({
    $window.UpdateLayout()
    if ($Test) {
        $window.Left = 2100
        $window.Top = 200
        return
    }
    $pt = New-Object BrtNative+POINT
    [BrtNative]::GetCursorPos([ref]$pt) | Out-Null
    $w = $window.ActualWidth
    $h = $window.ActualHeight
    $vw = [BrtNative]::GetSystemMetrics(78)
    $vh = [BrtNative]::GetSystemMetrics(79)

    $left = $pt.X - $w / 2
    $top = $pt.Y - $h - 12
    if ($left + $w -gt $vw) { $left = $vw - $w - 8 }
    if ($left -lt 0) { $left = 8 }
    if ($top -lt 0) { $top = 8 }
    $window.Left = $left
    $window.Top = $top
})

if (-not $Test) {
    $window.Add_Deactivated({ $window.Close() })
}

Write-Host "面板已加载"
$window.ShowDialog() | Out-Null

foreach ($d in $displays) { Restore-Display -Display $d }
Write-Host "已退出，gamma 已恢复"
