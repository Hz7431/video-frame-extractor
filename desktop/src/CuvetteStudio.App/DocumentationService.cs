using System.IO;
using CuvetteStudio.Core.Services;

namespace CuvetteStudio;

public sealed record AppDocument(string Title, string Category, string FullPath, bool PlainText = false);

public static class DocumentationService
{
    public static IReadOnlyList<AppDocument> LoadDocuments()
    {
        var result = new List<AppDocument>
        {
            new("快速上手", "开始使用", "quickstart")
        };
        var appRoot = AppContext.BaseDirectory;
        var packagedDocs = Path.Combine(appRoot, "docs");
        var desktop = FindDesktopRoot(appRoot);
        var devDocs = desktop is null ? "" : Path.Combine(desktop, "docs");
        var testResults = desktop is null ? "" : Path.Combine(desktop, "test-results");

        Add(result, "完整使用指南", "操作文档", Path.Combine(packagedDocs, "使用说明.md"), Path.Combine(devDocs, "desktop-user-guide.md"));
        Add(result, "算法与对齐原理", "操作文档", Path.Combine(packagedDocs, "算法说明.md"), Path.Combine(devDocs, "desktop-algorithm.md"));
        Add(result, "更新记录", "项目文档", Path.Combine(packagedDocs, "更新记录.md"), desktop is null ? "" : Path.Combine(desktop, "CHANGELOG.md"));
        Add(result, "第三方组件说明", "项目文档", Path.Combine(packagedDocs, "第三方组件说明.md"), Path.Combine(devDocs, "THIRD-PARTY-NOTICES.md"));
        Add(result, "交付与验证说明", "验证报告", Path.Combine(packagedDocs, "交付与验证说明.md"), Path.Combine(devDocs, "release-verification.md"));

        var integrationName = YoloDetector.IsGpuBuild ? "integration-gpu.json" : "integration-cpu.json";
        var startupName = YoloDetector.IsGpuBuild ? "startup-Gpu.json" : "startup-Cpu.json";
        Add(result, "真实功能验证", "验证报告", Path.Combine(packagedDocs, "功能验证.json"), Path.Combine(testResults, integrationName), true);
        Add(result, "离线启动验证", "验证报告", Path.Combine(packagedDocs, "启动验证.json"), Path.Combine(testResults, startupName), true);
        Add(result, "版本与文件校验", "验证报告", Path.Combine(packagedDocs, "版本与校验.json"), "", true);

        var licenses = Path.Combine(appRoot, "licenses");
        Add(result, "FFmpeg 许可证", "许可文件", Path.Combine(licenses, "LICENSE-FFmpeg.txt"), @"D:\Tool\ffmpeg\LICENSE", true);
        Add(result, "FFmpeg 构建说明", "许可文件", Path.Combine(licenses, "README-FFmpeg.txt"), @"D:\Tool\ffmpeg\README.txt", true);
        return result;
    }

    private static void Add(List<AppDocument> documents, string title, string category,
        string packagePath, string developmentPath, bool plainText = false)
    {
        var path = File.Exists(packagePath) ? packagePath : developmentPath;
        if (!string.IsNullOrWhiteSpace(path) && File.Exists(path))
            documents.Add(new AppDocument(title, category, path, plainText));
    }

    private static string? FindDesktopRoot(string start)
    {
        try
        {
            var directory = new DirectoryInfo(start);
            for (var i = 0; i < 9 && directory is not null; i++, directory = directory.Parent)
                if (File.Exists(Path.Combine(directory.FullName, "docs", "desktop-user-guide.md"))) return directory.FullName;
        }
        catch { }
        return null;
    }
}
