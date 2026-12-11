using System.IO;
using CuvetteStudio.Core.Services;

namespace CuvetteStudio;

public sealed record RuntimePaths(string FFmpeg, string FFprobe, string Model);

public static class RuntimeExtractor
{
    public static RuntimePaths EnsureRuntime()
    {
#if DEBUG
        // Development reuses the isolated data cache; release files stay beside the app.
        var root = AppPaths.RuntimeRoot;
        Directory.CreateDirectory(root);
        var paths = new RuntimePaths(Path.Combine(root, "ffmpeg.exe"), Path.Combine(root, "ffprobe.exe"), Path.Combine(root, "item.onnx"));
        var model = Environment.GetEnvironmentVariable("CUVETTE_STUDIO_MODEL") ?? @"G:\训练数据\video-frame-extractor\app\models\item.onnx";
        var ffmpeg = Environment.GetEnvironmentVariable("CUVETTE_STUDIO_FFMPEG") ?? @"D:\Tool\ffmpeg\bin\ffmpeg.exe";
        var ffprobe = Environment.GetEnvironmentVariable("CUVETTE_STUDIO_FFPROBE") ?? @"D:\Tool\ffmpeg\bin\ffprobe.exe";
        CopyIfChanged(Require(model, "开发模型"), paths.Model);
        CopyIfChanged(Require(ffmpeg, "开发 FFmpeg"), paths.FFmpeg);
        CopyIfChanged(Require(ffprobe, "开发 ffprobe"), paths.FFprobe);
        return paths;
#else
        // Portable release: small apphost EXE + DLLs + runtime/models + runtime/tools.
        // No embedded 140 MB payload and no first-start resource extraction.
        var runtimeRoot = Path.Combine(AppContext.BaseDirectory, "runtime");
        var paths = new RuntimePaths(
            Path.Combine(runtimeRoot, "tools", "ffmpeg.exe"),
            Path.Combine(runtimeRoot, "tools", "ffprobe.exe"),
            Path.Combine(runtimeRoot, "models", "item.onnx"));
        foreach (var file in new[] { paths.Model, paths.FFmpeg, paths.FFprobe })
            Require(file, "程序运行文件；请完整解压 ZIP，不要只复制 EXE");
        return paths;
#endif
    }

    private static string Require(string path, string description)
    {
        if (!File.Exists(path)) throw new FileNotFoundException(description + "未找到，请确认程序目录完整。", path);
        return path;
    }

#if DEBUG
    private static void CopyIfChanged(string source, string target)
    {
        var sourceInfo = new FileInfo(source);
        var targetInfo = new FileInfo(target);
        if (targetInfo.Exists && targetInfo.Length == sourceInfo.Length) return;
        Directory.CreateDirectory(Path.GetDirectoryName(target)!);
        var temp = target + ".tmp-" + Guid.NewGuid().ToString("N");
        try { File.Copy(source, temp, true); File.Move(temp, target, true); }
        finally { try { if (File.Exists(temp)) File.Delete(temp); } catch { } }
    }
#endif
}
