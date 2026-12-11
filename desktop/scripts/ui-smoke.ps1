#Requires -Version 7.0
param(
    [string]$ExePath,
    [string]$DataDir,
    [string]$OutputDir
)
$ErrorActionPreference = 'Stop'
$desktop = Split-Path $PSScriptRoot -Parent
if (-not $ExePath) { $ExePath = Join-Path $desktop 'src\CuvetteStudio.App\bin\Debug\net8.0-windows10.0.19041.0\CuvetteStudio.exe' }
$exe = (Resolve-Path -LiteralPath $ExePath).Path
if (-not $OutputDir) { $OutputDir = Join-Path $desktop 'test-results\ui' }
New-Item -ItemType Directory -Path $OutputDir -Force | Out-Null
$isolated = Join-Path $env:TEMP ('CuvetteStudio-ui-' + [guid]::NewGuid().ToString('N'))
if (-not $DataDir) { $DataDir = Join-Path $isolated 'data' }
New-Item -ItemType Directory -Path $DataDir -Force | Out-Null
Add-Type -AssemblyName UIAutomationClient
Add-Type -AssemblyName UIAutomationTypes
Add-Type -AssemblyName System.Drawing
Add-Type @'
using System;
using System.Runtime.InteropServices;
public static class CuvetteWindowNative {
    [StructLayout(LayoutKind.Sequential)] public struct RECT { public int Left, Top, Right, Bottom; }
    [DllImport("user32.dll")] public static extern bool GetWindowRect(IntPtr hWnd, out RECT rect);
    [DllImport("user32.dll")] public static extern bool SetForegroundWindow(IntPtr hWnd);
    [DllImport("user32.dll")] public static extern bool PrintWindow(IntPtr hwnd, IntPtr hdcBlt, uint nFlags);
}
'@
$psi = [Diagnostics.ProcessStartInfo]::new()
$psi.FileName = $exe
$psi.WorkingDirectory = $isolated
$psi.UseShellExecute = $false
$psi.Environment['CUVETTE_DATA_DIR'] = $DataDir
$psi.Environment['CUVETTE_OUTPUT_DIR'] = Join-Path $DataDir 'output'
New-Item -ItemType Directory -Path $isolated -Force | Out-Null
$process = [Diagnostics.Process]::Start($psi)
try {
    New-Item -ItemType Directory -Path $isolated -Force | Out-Null
    $root = $null
    $handle = [IntPtr]::Zero
    $desktopRoot = [System.Windows.Automation.AutomationElement]::RootElement
    for ($i = 0; $i -lt 100; $i++) {
        Start-Sleep -Milliseconds 300
        $process.Refresh()
        if ($process.HasExited) { throw "UI 启动退出：$($process.ExitCode)" }
        # Match the real main window by title: an input-method status window can briefly own MainWindowHandle.
        $pidCondition = [System.Windows.Automation.PropertyCondition]::new(
            [System.Windows.Automation.AutomationElement]::ProcessIdProperty, $process.Id)
        foreach ($candidate in $desktopRoot.FindAll([System.Windows.Automation.TreeScope]::Children, $pidCondition)) {
            if ($candidate.Current.Name -eq 'CuvetteStudio · 比色皿工作台') { $root = $candidate; break }
        }
        if ($null -ne $root) { break }
    }
    if ($null -eq $root) { throw '未找到应用主窗口' }
    $handle = [IntPtr]$root.Current.NativeWindowHandle
    $pages = @(
        @{ Nav = '视频帧提取'; Expected = '视频帧提取'; File = '01-extract.png' },
        @{ Nav = '图片识别裁剪'; Expected = '图片识别裁剪'; File = '02-detect.png' },
        @{ Nav = '历史批次'; Expected = '批次'; File = '03-history.png' },
        @{ Nav = '浓度梯度对比'; Expected = '浓度梯度对比'; File = '04-gradient.png' },
        @{ Nav = '使用指南与文档'; Expected = '先看这里：四步上手'; File = '05-guide.png' }
    )
    $results = @()
    foreach ($page in $pages) {
        $process.Refresh()
        if ($process.HasExited) { throw "页面 $($page.Nav) 导航前程序退出" }
        $condition = [System.Windows.Automation.PropertyCondition]::new(
            [System.Windows.Automation.AutomationElement]::ControlTypeProperty,
            [System.Windows.Automation.ControlType]::Button)
        $buttons = $root.FindAll([System.Windows.Automation.TreeScope]::Descendants, $condition)
        $target = $null
        foreach ($button in $buttons) { if ($button.Current.Name.EndsWith($page.Nav, [StringComparison]::Ordinal)) { $target = $button; break } }
        if (-not $target) { throw "找不到导航按钮：$($page.Nav)" }
        $invoke = $target.GetCurrentPattern([System.Windows.Automation.InvokePattern]::Pattern)
        $invoke.Invoke()
        Start-Sleep -Milliseconds ($page.Nav -eq '浓度梯度对比' ? 8000 : 900)
        $textCondition = [System.Windows.Automation.PropertyCondition]::new(
            [System.Windows.Automation.AutomationElement]::ControlTypeProperty,
            [System.Windows.Automation.ControlType]::Text)
        $texts = $root.FindAll([System.Windows.Automation.TreeScope]::Descendants, $textCondition)
        $allText = ($texts | ForEach-Object { $_.Current.Name }) -join "`n"
        if (-not $allText.Contains($page.Expected)) { throw "页面 $($page.Nav) 未显示预期文本：$($page.Expected)" }
        [void][CuvetteWindowNative]::SetForegroundWindow($handle)
        Start-Sleep -Milliseconds 250
        $rect = New-Object CuvetteWindowNative+RECT
        [void][CuvetteWindowNative]::GetWindowRect($handle, [ref]$rect)
        $width = $rect.Right - $rect.Left; $height = $rect.Bottom - $rect.Top
        $bitmap = New-Object System.Drawing.Bitmap $width, $height
        $graphics = [System.Drawing.Graphics]::FromImage($bitmap)
        $hdc = $graphics.GetHdc()
        try {
            $printed = [CuvetteWindowNative]::PrintWindow($handle, $hdc, 2)
            if (-not $printed) { throw "PrintWindow 无法捕获页面：$($page.Nav)" }
        }
        finally { $graphics.ReleaseHdc($hdc) }
        $shot = Join-Path $OutputDir $page.File
        $bitmap.Save($shot, [System.Drawing.Imaging.ImageFormat]::Png)
        $graphics.Dispose(); $bitmap.Dispose()
        $results += @{ Page = $page.Nav; ExpectedTextFound = $true; Screenshot = $shot }
    }
    $null = $process.CloseMainWindow()
    if (-not $process.WaitForExit(10000)) { throw 'UI 未在 10 秒内安全关闭' }
    $report = @{ PassedAt = (Get-Date).ToString('o'); Exe = $exe; DataDir = $DataDir; Pages = $results; ExitCode = $process.ExitCode }
    $reportPath = Join-Path $OutputDir 'ui-smoke.json'
    $report | ConvertTo-Json -Depth 6 | Set-Content -LiteralPath $reportPath -Encoding utf8
    Write-Output "PASS: 5 个页面均完成导航、文本检查与截图 · $reportPath"
}
finally {
    if (-not $process.HasExited) { try { $process.Kill($true) } catch {} }
    $process.Dispose()
    if (-not $DataDir.StartsWith($isolated, [StringComparison]::OrdinalIgnoreCase)) {
        # Seeded integration data is intentionally retained for inspection.
    } else { try { Remove-Item -LiteralPath $isolated -Recurse -Force } catch {} }
}
