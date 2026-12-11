param(
    [Parameter(Mandatory = $true)][string]$ExePath,
    [Parameter(Mandatory = $true)][string]$FFmpegPath,
    [Parameter(Mandatory = $true)][string]$FfprobePath,
    [Parameter(Mandatory = $true)][string]$ModelPath,
    [string]$OutputDir = (Join-Path $env:TEMP 'cuvette-package-check'),
    [int]$LaunchTimeoutSeconds = 90
)

$ErrorActionPreference = 'Stop'
$sourceExe = (Resolve-Path -LiteralPath $ExePath).Path
$sourceRoot = Split-Path -Parent $sourceExe
$isolated = Join-Path $OutputDir 'program'
$data = Join-Path $OutputDir 'data'
$logs = Join-Path $OutputDir 'logs'
foreach ($directory in @($isolated, $data, $logs)) { New-Item -ItemType Directory -Force -Path $directory | Out-Null }
Copy-Item -Path (Join-Path $sourceRoot '*') -Destination $isolated -Recurse -Force
$exe = Join-Path $isolated 'CuvetteStudio.exe'
$required = @(
    'CuvetteStudio.exe', 'CuvetteStudio.dll', 'CuvetteStudio.Core.dll',
    'runtime\tools\ffmpeg.exe', 'runtime\tools\ffprobe.exe', 'runtime\models\item.onnx',
    'docs\使用说明.md', 'docs\算法说明.md', 'docs\更新记录.md', 'docs\第三方组件说明.md',
    'licenses\LICENSE-FFmpeg.txt', 'licenses\README-FFmpeg.txt'
)
$missing = @($required | Where-Object { -not (Test-Path -LiteralPath (Join-Path $isolated $_) -PathType Leaf) })
if ($missing.Count) { throw "便携目录缺少文件：$($missing -join ', ')" }
$exeBytes = (Get-Item -LiteralPath $exe).Length
if ($exeBytes -gt 2MB) { throw "入口 EXE 体积异常：$exeBytes bytes" }
$ffmpegMatch = (Get-FileHash -LiteralPath (Join-Path $isolated 'runtime\tools\ffmpeg.exe')).Hash -eq (Get-FileHash -LiteralPath $FFmpegPath).Hash
$ffprobeMatch = (Get-FileHash -LiteralPath (Join-Path $isolated 'runtime\tools\ffprobe.exe')).Hash -eq (Get-FileHash -LiteralPath $FfprobePath).Hash
$modelMatch = (Get-FileHash -LiteralPath (Join-Path $isolated 'runtime\models\item.onnx')).Hash -eq (Get-FileHash -LiteralPath $ModelPath).Hash
$hashMatches = $ffmpegMatch -and $ffprobeMatch -and $modelMatch
if (-not $hashMatches) { throw "随包模型或 FFmpeg 与指定源文件不一致（ffmpeg=$ffmpegMatch ffprobe=$ffprobeMatch model=$modelMatch）" }

Add-Type -AssemblyName UIAutomationClient
Add-Type -AssemblyName UIAutomationTypes
Add-Type -AssemblyName System.Drawing
Add-Type @'
using System;
using System.Runtime.InteropServices;
public static class CuvettePackageNative {
    [StructLayout(LayoutKind.Sequential)] public struct RECT { public int Left, Top, Right, Bottom; }
    [DllImport("user32.dll")] public static extern bool GetWindowRect(IntPtr hWnd, out RECT rect);
    [DllImport("user32.dll")] public static extern bool SetForegroundWindow(IntPtr hWnd);
    [DllImport("user32.dll")] public static extern bool PrintWindow(IntPtr hwnd, IntPtr hdcBlt, uint nFlags);
}
'@
$oldData = [Environment]::GetEnvironmentVariable('CUVETTE_DATA_DIR', 'Process')
$oldPath = [Environment]::GetEnvironmentVariable('PATH', 'Process')
$process = $null
$started = $false
$windowVerified = $false
$contentVerified = $false
$processId = $null
$launchError = ''
$sw = [System.Diagnostics.Stopwatch]::StartNew()
try {
    [Environment]::SetEnvironmentVariable('CUVETTE_DATA_DIR', $data, 'Process')
    [Environment]::SetEnvironmentVariable('PATH', 'C:\Windows\System32;C:\Windows', 'Process')
    $process = Start-Process -FilePath $exe -WorkingDirectory $isolated -PassThru
    $processId = $process.Id
    $root = [System.Windows.Automation.AutomationElement]::RootElement
    $processCondition = [System.Windows.Automation.PropertyCondition]::new(
        [System.Windows.Automation.AutomationElement]::ProcessIdProperty, $processId)
    $window = $null
    $deadline = [DateTime]::UtcNow.AddSeconds($LaunchTimeoutSeconds)
    while ([DateTime]::UtcNow -lt $deadline) {
        $process.Refresh()
        if ($process.HasExited) { $launchError = "程序提前退出，ExitCode=$($process.ExitCode)"; break }
        foreach ($candidate in $root.FindAll([System.Windows.Automation.TreeScope]::Children, $processCondition)) {
            if ($candidate.Current.Name -eq 'CuvetteStudio · 比色皿工作台') { $window = $candidate; break }
        }
        if ($null -ne $window) { $started = $true; break }
        Start-Sleep -Milliseconds 400
    }
    if (-not $started) { if (-not $launchError) { $launchError = '主窗口启动超时' }; throw $launchError }
    if ($null -ne $window) {
        $windowVerified = $window.Current.Name -eq 'CuvetteStudio · 比色皿工作台'
        $textCondition = [System.Windows.Automation.PropertyCondition]::new(
            [System.Windows.Automation.AutomationElement]::ControlTypeProperty,
            [System.Windows.Automation.ControlType]::Text)
        # 机器忙的时候（并发打包、跑测试）首帧可能还没画完，UIA 一时找不到文字。
        # 这里等到 20 秒再从“没找到”下结论，避免把“慢”报成“坏”。
        $contentDeadline = [DateTime]::UtcNow.AddSeconds(20)
        $allText = ''
        while ([DateTime]::UtcNow -lt $contentDeadline) {
            try {
                $texts = $window.FindAll([System.Windows.Automation.TreeScope]::Descendants, $textCondition)
                $allText = ($texts | ForEach-Object { $_.Current.Name }) -join "`n"
            } catch { $allText = '' }
            if ($allText.Contains('视频帧提取')) { break }
            Start-Sleep -Milliseconds 500
        }
        $contentVerified = $allText.Contains('视频帧提取')
        try { $window.SetForeground() } catch { }
        $handle = [IntPtr]$window.Current.NativeWindowHandle
        [void][CuvettePackageNative]::SetForegroundWindow($handle)
        Start-Sleep -Milliseconds 400
        $nativeRect = New-Object CuvettePackageNative+RECT
        [void][CuvettePackageNative]::GetWindowRect($handle, [ref]$nativeRect)
        $width = $nativeRect.Right - $nativeRect.Left
        $height = $nativeRect.Bottom - $nativeRect.Top
        if ($width -gt 20 -and $height -gt 20) {
            $bitmap = New-Object System.Drawing.Bitmap($width, $height)
            $graphics = [System.Drawing.Graphics]::FromImage($bitmap)
            $hdc = $graphics.GetHdc()
            try { $printed = [CuvettePackageNative]::PrintWindow($handle, $hdc, 2) } finally { $graphics.ReleaseHdc($hdc) }
            try {
                if ($printed) { $bitmap.Save((Join-Path $logs 'package-startup.png'), [System.Drawing.Imaging.ImageFormat]::Png) }
            } finally { $bitmap.Dispose() }
        }
        $windowPattern = $window.GetCurrentPattern([System.Windows.Automation.WindowPattern]::Pattern)
        $windowPattern.Close()
        Start-Sleep -Milliseconds 500
        for ($i = 0; $i -lt 10; $i++) {
            $dialog = $root.FindFirst([System.Windows.Automation.TreeScope]::Children, $processCondition)
            if ($null -eq $dialog) { break }
            $namedButtons = $dialog.FindAll([System.Windows.Automation.TreeScope]::Descendants,
                [System.Windows.Automation.PropertyCondition]::new(
                    [System.Windows.Automation.AutomationElement]::ControlTypeProperty,
                    [System.Windows.Automation.ControlType]::Button))
            $close = $namedButtons | Where-Object { $_.Current.Name -match '取消|Close|关闭' } | Select-Object -First 1
            if ($null -ne $close) {
                $invoke = $close.GetCurrentPattern([System.Windows.Automation.InvokePattern]::Pattern)
                $invoke.Invoke()
            } else {
                $wp = $dialog.GetCurrentPattern([System.Windows.Automation.WindowPattern]::Pattern)
                $wp.Close()
            }
            Start-Sleep -Milliseconds 200
        }
    }
} finally {
    if ($null -ne $process) {
        $process.Refresh()
        if (-not $process.HasExited) { $process.Kill($true); $process.WaitForExit(10000) | Out-Null }
    }
    [Environment]::SetEnvironmentVariable('CUVETTE_DATA_DIR', $oldData, 'Process')
    [Environment]::SetEnvironmentVariable('PATH', $oldPath, 'Process')
}
$sw.Stop()
if (-not $windowVerified) { throw '便携包未能验证主窗口' }
if (-not $contentVerified) { throw '便携包主界面未渲染预期内容（未找到“视频帧提取”）' }
$extractedRuntimeFiles = @(Get-ChildItem -LiteralPath (Join-Path $data 'runtime') -File -ErrorAction SilentlyContinue)
if ($extractedRuntimeFiles.Count -gt 0) { throw "便携包不应再解包资源到数据目录，但发现 $($extractedRuntimeFiles.Count) 个文件" }
$report = [ordered]@{
    ExePath = $exe
    Layout = 'Self-contained portable folder (non-single-file)'
    ExeBytes = $exeBytes
    SmallExeVerified = $exeBytes -lt 2MB
    DllCount = @(Get-ChildItem -LiteralPath $isolated -Filter '*.dll' -File -Recurse).Count
    RuntimeHashesVerified = $hashMatches
    EmbeddedResourceExtractionUsed = $extractedRuntimeFiles.Count -gt 0
    IsolatedWorkCopy = $isolated
    RestrictedPATH = 'C:\Windows\System32;C:\Windows'
    DataDir = $data
    StartedWithCleanData = $started
    MainWindowVerified = $windowVerified
    MainContentVerified = $contentVerified
    LaunchError = $launchError
    ElapsedSeconds = [Math]::Round($sw.Elapsed.TotalSeconds, 3)
    Screenshot = Join-Path $logs 'package-startup.png'
    VerifiedAt = [DateTime]::Now.ToString('yyyy-MM-dd HH:mm:ss zzz')
}
$reportPath = Join-Path $OutputDir 'startup-report.json'
$report | ConvertTo-Json -Depth 5 | Set-Content -LiteralPath $reportPath -Encoding utf8
$report | ConvertTo-Json -Depth 5
