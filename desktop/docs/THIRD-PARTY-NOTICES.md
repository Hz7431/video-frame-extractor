# 第三方组件说明

CuvetteStudio 是离线单机软件。安装包内包含以下运行组件；用户的数据、模型和任务记录不会被这些组件上传到本程序的服务器。

## FFmpeg 6.0 full build

- 文件：程序内嵌 `ffmpeg.exe`、`ffprobe.exe`，首次启动释放到当前用户的运行目录。
- 用途：视频信息读取、候选帧解码、缩略图生成。
- 当前二进制来源：gyan.dev 的 `ffmpeg-6.0-full_build-www.gyan.dev` Windows x64 构建。
- 许可证：**GNU GPL v3**。完整许可证随包放在 `LICENSE-FFmpeg.txt`，原构建说明随包放在 `README-FFmpeg.txt`。
- 对应 FFmpeg 源码版本：https://github.com/FFmpeg/FFmpeg/commit/ea3d24bbe3
- 构建项目与外部库说明：https://github.com/FFmpeg/FFmpeg 及随包 README 中列出的各组件地址。
- 本程序通过独立进程和命令行参数调用 FFmpeg，不修改其源代码。

## .NET 8 / WPF / Windows Forms 文件夹选择器

- 用途：自包含运行时、桌面界面、JSON、ZIP 等基础功能。
- 许可证：MIT。
- 项目与许可：https://github.com/dotnet/runtime 、https://github.com/dotnet/wpf

## ONNX Runtime 1.20.1

- CPU 版：`Microsoft.ML.OnnxRuntime`。
- GPU 版：`Microsoft.ML.OnnxRuntime.DirectML`，通过 DirectML 使用 DirectX 12 兼容显卡；失败时回退 CPU。
- 许可证：MIT。
- 项目与许可：https://github.com/microsoft/onnxruntime

## OpenCvSharp 4.10.0.20241108 / OpenCV

- 用途：图像解码、质量评分、旋转、裁剪、掩膜与标注。
- OpenCvSharp 许可证：Apache License 2.0。
- OpenCV 4.x 许可证：Apache License 2.0。
- 项目与许可：https://github.com/shimat/opencvsharp 、https://github.com/opencv/opencv

## System.Drawing.Common 8.0.10

- 用途：梯度图高质量缩放、文字与 PNG 导出，仅用于 Windows。
- 许可证：MIT（.NET 运行时组件）。
- 项目与许可：https://github.com/dotnet/runtime

## 比色皿模型

`item.onnx` 来自本工作项目的 `app/models/item.onnx`，随应用内嵌以支持完全离线识别。模型本身的训练数据、权属和再分发范围由项目使用者确认；本说明不替模型额外授予许可证。

## 构建与验证依赖

开发时使用 xUnit、Microsoft.NET.Test.Sdk 和 .NET SDK 8.0。它们不属于运行时 exe 的必需组件，最终用户不需要安装。
