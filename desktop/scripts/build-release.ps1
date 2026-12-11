#Requires -Version 7.0
param(
    [ValidateSet('Cpu', 'Gpu', 'Both')][string]$Configuration = 'Both',
    [switch]$SkipTests,
    [string]$DotNetPath,
    [string]$FFmpegBinDir = 'D:\Tool\ffmpeg\bin'
)

$ErrorActionPreference = 'Stop'
$desktop = Split-Path $PSScriptRoot -Parent
$project = Split-Path $desktop -Parent
$app = Join-Path $desktop 'src\CuvetteStudio.App\CuvetteStudio.App.csproj'
$tests = Join-Path $desktop 'tests\CuvetteStudio.Tests\CuvetteStudio.Tests.csproj'
$model = Join-Path $project 'app\models\item.onnx'
$dist = Join-Path $desktop 'dist'
$testResults = Join-Path $desktop 'test-results'
# 版本号只有一个真源：程序集工程里的 <Version>。避免脚本与界面再次不一致。
$version = '1.3.2'
if (Test-Path -LiteralPath $app) {
    $match = [regex]::Match((Get-Content -LiteralPath $app -Raw -Encoding UTF8), '<Version>([0-9.]+)</Version>')
    if ($match.Success) { $version = $match.Groups[1].Value }
}
$buildStarted = (Get-Date).AddMinutes(-2)
New-Item -ItemType Directory -Path $dist, $testResults -Force | Out-Null

function Resolve-DotNet {
    if ($DotNetPath -and (Test-Path -LiteralPath $DotNetPath)) { return (Resolve-Path -LiteralPath $DotNetPath).Path }
    $command = Get-Command dotnet -ErrorAction SilentlyContinue
    if ($command) { return $command.Source }
    $local = Join-Path $env:TEMP 'cuvette-dotnet-sdk\dotnet.exe'
    if (Test-Path -LiteralPath $local) { return $local }
    throw '未找到 .NET 8 SDK。请安装 SDK，或用 -DotNetPath 指定 dotnet.exe。目标电脑运行 exe 不需要此 SDK。'
}
$dotnet = Resolve-DotNet
if (-not (Test-Path -LiteralPath $model)) { throw "模型不存在：$model" }
foreach ($name in 'ffmpeg.exe', 'ffprobe.exe') {
    if (-not (Test-Path -LiteralPath (Join-Path $FFmpegBinDir $name))) { throw "FFmpeg 工具不存在：$(Join-Path $FFmpegBinDir $name)" }
}
$env:DOTNET_CLI_TELEMETRY_OPTOUT = '1'
$env:CUVETTE_TEST_MODEL = $model
$env:CUVETTE_TEST_FFMPEG = Join-Path $FFmpegBinDir 'ffmpeg.exe'
$env:CUVETTE_TEST_FFPROBE = Join-Path $FFmpegBinDir 'ffprobe.exe'
$targets = $Configuration -eq 'Both' ? @('Cpu', 'Gpu') : @($Configuration)
$reports = @()
foreach ($target in $targets) {
    $label = $target -eq 'Cpu' ? 'CPU' : 'GPU-DirectML'
    Write-Host "===== $label：编译与测试 ====="
    if (-not $SkipTests) {
        & $dotnet test $tests -c $target --logger "trx;LogFileName=$target-tests.trx" --results-directory $testResults -v minimal
        if ($LASTEXITCODE -ne 0) { throw "$label 测试失败，已停止打包" }
    }
    $out = Join-Path $dist "CuvetteStudio-$label"
    if (Test-Path -LiteralPath $out) { Remove-Item -LiteralPath $out -Recurse -Force }
    $args = @('publish', $app, '-c', $target, '-r', 'win-x64', '--self-contained', 'true',
        '-p:PublishSingleFile=false', '-o', $out, "-p:FFmpegBinDir=$FFmpegBinDir", "-p:CuvetteModelPath=$model", '-v', 'minimal')
    & $dotnet @args
    if ($LASTEXITCODE -ne 0) { throw "$label 发布失败" }
    $exe = Join-Path $out 'CuvetteStudio.exe'
    if (-not (Test-Path -LiteralPath $exe)) { throw "$label 未生成 exe" }
    Get-ChildItem -LiteralPath $out -Filter '*.lib' -File -Recurse | Remove-Item -Force

    # Portable layout: small apphost EXE + DLLs + runtime/models + runtime/tools + docs + licenses.
    $runtimeTools = Join-Path $out 'runtime\tools'
    $runtimeModels = Join-Path $out 'runtime\models'
    $docsOut = Join-Path $out 'docs'
    $licensesOut = Join-Path $out 'licenses'
    foreach ($directory in @($runtimeTools, $runtimeModels, $docsOut, $licensesOut)) { New-Item -ItemType Directory -Force -Path $directory | Out-Null }
    Copy-Item -LiteralPath $model -Destination (Join-Path $runtimeModels 'item.onnx') -Force
    Copy-Item -LiteralPath (Join-Path $FFmpegBinDir 'ffmpeg.exe') -Destination (Join-Path $runtimeTools 'ffmpeg.exe') -Force
    Copy-Item -LiteralPath (Join-Path $FFmpegBinDir 'ffprobe.exe') -Destination (Join-Path $runtimeTools 'ffprobe.exe') -Force
    Copy-Item -LiteralPath (Join-Path $desktop 'docs\desktop-user-guide.md') -Destination (Join-Path $docsOut '使用说明.md') -Force
    Copy-Item -LiteralPath (Join-Path $desktop 'docs\desktop-algorithm.md') -Destination (Join-Path $docsOut '算法说明.md') -Force
    Copy-Item -LiteralPath (Join-Path $desktop 'docs\THIRD-PARTY-NOTICES.md') -Destination (Join-Path $docsOut '第三方组件说明.md') -Force
    Copy-Item -LiteralPath (Join-Path $desktop 'CHANGELOG.md') -Destination (Join-Path $docsOut '更新记录.md') -Force
    $ffmpegRoot = Split-Path $FFmpegBinDir -Parent
    if (Test-Path -LiteralPath (Join-Path $ffmpegRoot 'LICENSE')) { Copy-Item -LiteralPath (Join-Path $ffmpegRoot 'LICENSE') -Destination (Join-Path $licensesOut 'LICENSE-FFmpeg.txt') -Force }
    if (Test-Path -LiteralPath (Join-Path $ffmpegRoot 'README.txt')) { Copy-Item -LiteralPath (Join-Path $ffmpegRoot 'README.txt') -Destination (Join-Path $licensesOut 'README-FFmpeg.txt') -Force }
    if (-not (Test-Path -LiteralPath (Join-Path $licensesOut 'LICENSE-FFmpeg.txt'))) { throw "$label 缺少 FFmpeg 许可证" }

    $startupRoot = Join-Path $testResults "startup-$target"
    if (Test-Path -LiteralPath $startupRoot) { Remove-Item -LiteralPath $startupRoot -Recurse -Force }
    & (Join-Path $PSScriptRoot 'verify-package.ps1') -ExePath $exe -FFmpegPath (Join-Path $FFmpegBinDir 'ffmpeg.exe') `
        -FfprobePath (Join-Path $FFmpegBinDir 'ffprobe.exe') -ModelPath $model -OutputDir $startupRoot
    if ($LASTEXITCODE -ne 0) { throw "$label 离线启动验证失败" }
    $startupReport = Join-Path $startupRoot 'startup-report.json'
    Copy-Item -LiteralPath $startupReport -Destination (Join-Path $docsOut '启动验证.json') -Force
    Copy-Item -LiteralPath $startupReport -Destination (Join-Path $testResults "startup-$target.json") -Force
    if (-not $SkipTests) {
        $integrationName = $target -eq 'Cpu' ? 'integration-cpu.json' : 'integration-gpu.json'
        $integrationReport = Join-Path $testResults $integrationName
        if (-not (Test-Path -LiteralPath $integrationReport)) { throw "$label 缺少真实双视频集成测试报告" }
        $integration = Get-Content -LiteralPath $integrationReport -Raw | ConvertFrom-Json
        $passedAt = [DateTimeOffset]::Parse($integration.PassedAt).LocalDateTime
        if ($passedAt -lt $buildStarted) { throw "$label 集成报告早于本次构建，请重新运行测试" }
        Copy-Item -LiteralPath $integrationReport -Destination (Join-Path $docsOut '功能验证.json') -Force
    }
    $hash = (Get-FileHash -LiteralPath $exe -Algorithm SHA256).Hash
    $size = (Get-Item -LiteralPath $exe).Length
    $manifest = [ordered]@{
        Product = 'CuvetteStudio 比色皿工作台'
        Version = $version
        Variant = $label
        OS = 'Windows 10/11 x64'
        Layout = '自包含便携目录：小体积入口 EXE + DLL + runtime + docs + licenses（不可只复制 EXE）'
        Offline = $true
        AccountsRequired = $false
        AdministratorRequired = $false
        ExeBytes = $size
        ExeSHA256 = $hash
        ModelSHA256 = (Get-FileHash -LiteralPath (Join-Path $runtimeModels 'item.onnx') -Algorithm SHA256).Hash
        FFmpegSHA256 = (Get-FileHash -LiteralPath (Join-Path $runtimeTools 'ffmpeg.exe') -Algorithm SHA256).Hash
        Tests = $SkipTests ? 'Skipped by explicit build parameter' : "Passed ($target configuration; see test-results)"
        StartupVerification = 'Passed in clean isolated copy with restricted PATH'
        BuiltAt = (Get-Date).ToString('o')
    }
    $manifestPath = Join-Path $docsOut '版本与校验.json'
    $manifest | ConvertTo-Json -Depth 4 | Set-Content -LiteralPath $manifestPath -Encoding utf8
    $zip = Join-Path $dist "CuvetteStudio-$label-win-x64.zip"
    if (Test-Path -LiteralPath $zip) { Remove-Item -LiteralPath $zip -Force }
    Compress-Archive -Path (Join-Path $out '*') -DestinationPath $zip -CompressionLevel Optimal
    $reports += [ordered]@{ Variant = $label; Exe = $exe; Zip = $zip; ExeBytes = $size; SHA256 = $hash; ZipBytes = (Get-Item -LiteralPath $zip).Length; ZipSHA256 = (Get-FileHash -LiteralPath $zip -Algorithm SHA256).Hash }
}
$reports | ConvertTo-Json -Depth 4 | Set-Content -LiteralPath (Join-Path $dist 'release-manifest.json') -Encoding utf8
Write-Host '===== 发布完成 ====='
$reports | ForEach-Object { Write-Host "$($_.Variant): $($_.Zip) ($($_.ExeBytes) bytes exe)" }
