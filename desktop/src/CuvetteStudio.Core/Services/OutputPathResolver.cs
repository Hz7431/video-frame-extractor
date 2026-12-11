using CuvetteStudio.Core.Models;

namespace CuvetteStudio.Core.Services;

/// <summary>Centralizes output placement so every page follows the same source-first rule.</summary>
public static class OutputPathResolver
{
    public const string VideoFolderName = "CuvetteStudio输出";
    public const string ImageFolderName = "CuvetteStudio识别";

    public static string ForVideo(string sourcePath, string batchId, string taskId,
        AppSettings settings, DateTime? now = null)
    {
        var fullSource = Path.GetFullPath(sourcePath);
        var timestamp = (now ?? DateTime.Now).ToString("yyyyMMdd_HHmmss");
        var batchFolder = $"{timestamp}_{batchId}";
        var root = settings.OutputBesideSource
            ? Path.Combine(SourceDirectory(fullSource), VideoFolderName)
            : string.IsNullOrWhiteSpace(settings.OutputRoot)
                ? AppPaths.DefaultOutputRoot
                : Path.GetFullPath(settings.OutputRoot);
        var taskFolder = $"{SafeName(Path.GetFileNameWithoutExtension(fullSource))}_{taskId[..Math.Min(6, taskId.Length)]}";
        return Path.Combine(root, batchFolder, taskFolder);
    }

    public static string ForImage(string sourcePath, string sessionId)
    {
        var fullSource = Path.GetFullPath(sourcePath);
        return Path.Combine(SourceDirectory(fullSource), ImageFolderName, sessionId);
    }

    public static string SourceDirectory(string sourcePath, string? fallback = null)
    {
        try
        {
            var directory = Path.GetDirectoryName(Path.GetFullPath(sourcePath));
            if (!string.IsNullOrWhiteSpace(directory)) return directory;
        }
        catch { }
        return string.IsNullOrWhiteSpace(fallback) ? AppPaths.DefaultOutputRoot : fallback;
    }

    public static string SafeName(string name)
    {
        var invalid = Path.GetInvalidFileNameChars();
        var clean = new string(name.Select(c => invalid.Contains(c) || char.IsControl(c) ? '_' : c).ToArray()).Trim();
        return string.IsNullOrWhiteSpace(clean) ? "video" : clean[..Math.Min(80, clean.Length)];
    }
}
