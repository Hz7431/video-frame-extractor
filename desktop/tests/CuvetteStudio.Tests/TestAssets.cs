namespace CuvetteStudio.Tests;

public static class TestAssets
{
    public static string DesktopRoot => Path.GetFullPath(Path.Combine(AppContext.BaseDirectory, "..", "..", "..", "..", ".."));
    public static string ProjectRoot => Directory.GetParent(DesktopRoot)!.FullName;
    public static string Asset(string name) => Path.Combine(AppContext.BaseDirectory, "Assets", name);
    public static string Model => Environment.GetEnvironmentVariable("CUVETTE_TEST_MODEL") ?? Path.Combine(ProjectRoot, "app", "models", "item.onnx");
    public static string FFmpeg => Environment.GetEnvironmentVariable("CUVETTE_TEST_FFMPEG") ?? @"D:\Tool\ffmpeg\bin\ffmpeg.exe";
    public static string FFprobe => Environment.GetEnvironmentVariable("CUVETTE_TEST_FFPROBE") ?? @"D:\Tool\ffmpeg\bin\ffprobe.exe";

    public static string NewTemp(string name)
    {
        var path = Path.Combine(Path.GetTempPath(), "CuvetteStudioTests", name + "-" + Guid.NewGuid().ToString("N"), "中文路径");
        Directory.CreateDirectory(path);
        return path;
    }

    public static void Cleanup(string path)
    {
        try { if (Directory.Exists(path)) Directory.Delete(Path.GetDirectoryName(path)!, true); } catch { }
    }
}
