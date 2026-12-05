<#
.SYNOPSIS
    WPF 亮度调节面板 —— Windows 10 原生外观

.DESCRIPTION
    用 WPF + XAML 复刻 Windows 10 设置页的滑块：
      * 圆角矩形轨道（4px，圆头）
      * 圆形手柄（20px，白色描边，带阴影）
      * 强调色填充已选部分
      * 悬停手柄放大
      * 拖动跟手

    滑块模板采用 WPF 标准 Track 结构，手柄位置由 Track 自动计算。
#>

Add-Type -AssemblyName PresentationFramework, PresentationCore, WindowsBase, System.Windows.Forms

# ---------------------------------------------------------------------------
# 系统强调色
# ---------------------------------------------------------------------------

function Get-SystemAccentColor {
    try {
        $accent = Get-ItemProperty -Path 'HKCU:\Software\Microsoft\Windows\CurrentVersion\Explorer\Accent' -ErrorAction Stop
        $v = $accent.AccentColorMenu
        $r = $v -band 0xFF
        $g = ($v -shr 8) -band 0xFF
        $b = ($v -shr 16) -band 0xFF
        if (($r + $g + $b) -gt 0) {
            return [System.Windows.Media.Color]::FromRgb($r, $g, $b)
        }
    } catch { }
    return [System.Windows.Media.Color]::FromRgb(0, 153, 188)
}

$accentColor = Get-SystemAccentColor
$accentHex = '#{0:X2}{1:X2}{2:X2}' -f $accentColor.R, $accentColor.G, $accentColor.B
Write-Host "强调色: $accentHex"

# ---------------------------------------------------------------------------
# XAML
# ---------------------------------------------------------------------------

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

    <!-- ============ Win10 滑块 ============ -->
    <Style x:Key="Win10Slider" TargetType="Slider">
      <Setter Property="Height" Value="32"/>
      <Setter Property="VerticalAlignment" Value="Center"/>
      <Setter Property="IsMoveToPointEnabled" Value="True"/>
      <Setter Property="Template">
        <Setter.Value>
          <ControlTemplate TargetType="Slider">
            <Grid x:Name="Root" Background="Transparent">
              <!-- 轨道底 -->
              <Border x:Name="TrackBg"
                      Height="4" CornerRadius="2"
                      Background="{StaticResource TrackBrush}"
                      VerticalAlignment="Center"/>

              <!-- 交互层 -->
              <Track x:Name="PART_Track" VerticalAlignment="Center">
                <!-- 已选部分（左侧） -->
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

                <!-- 未选部分（右侧，透明） -->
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

                <!-- 手柄 -->
                <Track.Thumb>
                  <Thumb x:Name="ThumbCtrl" Cursor="Hand">
                    <Thumb.Template>
                      <ControlTemplate TargetType="Thumb">
                        <Grid Width="22" Height="22" Background="Transparent">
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

    <!-- ============ Win10 按钮 ============ -->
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

  <!-- 圆角卡片 -->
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

      <!-- 显示器 1 -->
      <Grid Margin="0,0,0,2">
        <TextBlock Text="笔记本内屏" FontSize="12"
                   Foreground="{StaticResource TextBrush}"/>
        <TextBlock x:Name="Pct1" Text="57%" FontSize="12"
                   HorizontalAlignment="Right"
                   Foreground="{StaticResource TextDimBrush}"/>
      </Grid>
      <Slider x:Name="Slider1" Style="{StaticResource Win10Slider}"
              Minimum="30" Maximum="100" Value="57"
              Margin="0,0,0,14"/>

      <!-- 显示器 2 -->
      <Grid Margin="0,0,0,2">
        <TextBlock Text="外接屏" FontSize="12"
                   Foreground="{StaticResource TextBrush}"/>
        <TextBlock x:Name="Pct2" Text="84%" FontSize="12"
                   HorizontalAlignment="Right"
                   Foreground="{StaticResource TextDimBrush}"/>
      </Grid>
      <Slider x:Name="Slider2" Style="{StaticResource Win10Slider}"
              Minimum="30" Maximum="100" Value="84"
              Margin="0,0,0,18"/>

      <!-- 按钮 -->
      <Grid>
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

# ---------------------------------------------------------------------------
# 加载
# ---------------------------------------------------------------------------

$reader = [System.Xml.XmlNodeReader]::new([xml]$xaml)
$window = [Windows.Markup.XamlReader]::Load($reader)

# 滑块联动百分比文字
$slider1 = $window.FindName("Slider1")
$slider2 = $window.FindName("Slider2")
$pct1 = $window.FindName("Pct1")
$pct2 = $window.FindName("Pct2")

$slider1.Add_ValueChanged({
    $pct1.Text = "{0}%" -f [int]$slider1.Value
})
$slider2.Add_ValueChanged({
    $pct2.Text = "{0}%" -f [int]$slider2.Value
})

# 关闭
$window.FindName("CloseBtn").Add_Click({ $window.Close() })

# 重置
$window.FindName("ResetBtn").Add_Click({
    $slider1.Value = 100
    $slider2.Value = 100
})

# 定位：鼠标上方居中
$window.Add_SourceInitialized({
    $window.UpdateLayout()
    $pos = [System.Windows.Forms.Cursor]::Position
    # 测试时固定到右侧空白区，便于截图验证
    if ($env:BRT_TEST_POS -eq '1') {
        $window.Left = 2100
        $window.Top = 150
        return
    }
    $window.Left = $pos.X - $window.ActualWidth / 2
    $window.Top = $pos.Y - $window.ActualHeight - 12
    if ($window.Left -lt 0) { $window.Left = 8 }
    if ($window.Top -lt 0) { $window.Top = 8 }
})

Write-Host "窗口已加载"
$window.ShowDialog() | Out-Null
