# CuvetteStudio 离线桌面版

C# / WPF / .NET 8，核心业务位于独立 Core 库。CPU 版使用 ONNX Runtime CPU，GPU 版使用 ONNX Runtime DirectML；不包含账户、管理员安装器或云端服务。

## 目录

- `src/CuvetteStudio.Core`：视频、选帧、ONNX、方向、裁剪、梯度、存储和导出。
- `src/CuvetteStudio.App`：中文 WPF 界面、资源释放和程序生命周期。
- `tests/CuvetteStudio.Tests`：算法单元测试与真实视频端到端测试。
- `scripts/build-release.ps1`：测试、发布、独立启动验证和 ZIP 打包。
- `scripts/verify-package.ps1`：在干净工作目录与受限 PATH 下启动 exe。
- `docs`：用户指南、算法与第三方组件说明。
- `dist`：最终 CPU / GPU 包（构建生成，不纳入源码版本管理）。

文档入口：[使用指南](docs/desktop-user-guide.md) · [算法说明](docs/desktop-algorithm.md) · [交付与验证报告](docs/release-verification.md) · [更新记录](CHANGELOG.md) · [第三方组件说明](docs/THIRD-PARTY-NOTICES.md)。

## 开发环境

构建需要 Windows x64、.NET SDK 8.0、FFmpeg 和项目中的 `app/models/item.onnx`。最终用户运行发布版不需要这些开发依赖。

```powershell
# 编译
 dotnet build .\CuvetteStudio.sln -c Debug

# 全部测试（包含真实 15 / 150 视频流程）
 dotnet test .\tests\CuvetteStudio.Tests\CuvetteStudio.Tests.csproj -c Debug

# 只跑快速算法测试
 dotnet test .\tests\CuvetteStudio.Tests\CuvetteStudio.Tests.csproj -c Debug --filter FullyQualifiedName~CoreAlgorithmTests
```

测试可用环境变量覆盖依赖路径：

- `CUVETTE_TEST_MODEL`
- `CUVETTE_TEST_FFMPEG`
- `CUVETTE_TEST_FFPROBE`

## 发布

```powershell
# 两个版本：测试 → 发布 → 离线启动验证 → ZIP
 .\scripts\build-release.ps1 -Configuration Both

# 只构建 CPU，或指定 SDK 和 FFmpeg
 .\scripts\build-release.ps1 -Configuration Cpu -DotNetPath "C:\path\to\dotnet.exe" -FFmpegBinDir "D:\Tool\ffmpeg\bin"
```

`SkipTests` 仅供明确需要跳过验证的构建使用，不作为正常发布流程。

## 运行数据

默认位于 `%LocalAppData%\CuvetteStudio`，默认输出位于 `文档\CuvetteStudio\output`。自动化验证可通过 `CUVETTE_DATA_DIR` 和 `CUVETTE_OUTPUT_DIR` 使用隔离目录，不触碰真实任务记录。
