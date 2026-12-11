using System.IO.Compression;
using CuvetteStudio.Core.Models;
using OpenCvSharp;

namespace CuvetteStudio.Core.Services;

public sealed class ImageDetectionService
{
    private readonly YoloDetector _detector;

    public ImageDetectionService(YoloDetector detector) => _detector = detector;

    public async Task<DetectImageResult> ProcessAsync(string imagePath, string outputDirectory,
        double confidence = 0.35, double iou = 0.45, CancellationToken ct = default,
        bool dense = true)
    {
        ct.ThrowIfCancellationRequested();
        Directory.CreateDirectory(outputDirectory);
        var cropsDir = Path.Combine(outputDirectory, "crops");
        Directory.CreateDirectory(cropsDir);
        return await Task.Run(() =>
        {
            using var image = DecodeImage(imagePath);
            if (image is null || image.Empty()) return new DetectImageResult(imagePath, "", Array.Empty<Detection>(), Array.Empty<string>(), "图片无法解码或文件不可读");
            var detections = _detector.Detect(image, new[] { 0 }, new[] { 1.0 }, confidence, iou);
            if (detections.Count == 0)
                detections = _detector.Detect(image, new[] { 0, 90, 180, 270 }, new[] { 1.0, 0.75, 1.3 }, confidence, iou);
            // A strip of side-by-side cuvettes comes back as merged boxes
            // (2-6 cuvettes each); cut them on the dark seams between cuvettes.
            var merged = 0;
            if (dense)
            {
                var (cells, info) = DenseSplit.Split(image, detections);
                detections = cells;
                merged = info?.MergedBoxes ?? 0;
            }
            using var annotated = image.Clone();
            var crops = new List<string>();
            var labels = new List<string>();
            for (var i = 0; i < detections.Count; i++)
            {
                var d = detections[i];
                var rect = RectFromDetection(d, image.Width, image.Height);
                if (rect.Width < 2 || rect.Height < 2) continue;
                Cv2.Rectangle(annotated, rect, new Scalar(40, 220, 120), Math.Max(2, image.Width / 500));
                Cv2.PutText(annotated, $"item {d.Confidence:0.00}", new OpenCvSharp.Point(rect.X, Math.Max(20, rect.Y - 8)),
                    HersheyFonts.HersheySimplex, 0.65, new Scalar(40, 220, 120), 2, LineTypes.AntiAlias);
                using var rawCrop = new Mat(image, rect);
                using var upright = OrientationService.EnsureUprightCrop(rawCrop);
                var cropPath = Path.Combine(cropsDir, $"{Path.GetFileNameWithoutExtension(imagePath)}_{i + 1:000}.jpg");
                SaveJpeg(upright, cropPath, 95);
                crops.Add(cropPath);
                var cx = ((d.X1 + d.X2) / 2) / image.Width;
                var cy = ((d.Y1 + d.Y2) / 2) / image.Height;
                labels.Add(FormattableString.Invariant($"0 {cx:0.########} {cy:0.########} {d.Width / image.Width:0.########} {d.Height / image.Height:0.########}"));
            }
            var annotatedPath = Path.Combine(outputDirectory, Path.GetFileNameWithoutExtension(imagePath) + "_annotated.jpg");
            SaveJpeg(annotated, annotatedPath, 95);
            if (labels.Count > 0) File.WriteAllLines(Path.Combine(outputDirectory, Path.GetFileNameWithoutExtension(imagePath) + ".txt"), labels);
            return new DetectImageResult(imagePath, annotatedPath, detections, crops, MergedBoxes: merged);
        }, ct).ConfigureAwait(false);
    }

    private static Mat? DecodeImage(string path)
    {
        try
        {
            if (!File.Exists(path)) return null;
            return Cv2.ImDecode(File.ReadAllBytes(path), ImreadModes.Color);
        }
        catch (Exception ex) when (ex is IOException or UnauthorizedAccessException or OpenCVException or OpenCvSharpException) { return null; }
    }

    public static OpenCvSharp.Rect RectFromDetection(Detection d, int width, int height)
    {
        var x1 = Math.Clamp((int)Math.Floor(Math.Min(d.X1, d.X2)), 0, Math.Max(0, width - 1));
        var y1 = Math.Clamp((int)Math.Floor(Math.Min(d.Y1, d.Y2)), 0, Math.Max(0, height - 1));
        var x2 = Math.Clamp((int)Math.Ceiling(Math.Max(d.X1, d.X2)), x1 + 1, width);
        var y2 = Math.Clamp((int)Math.Ceiling(Math.Max(d.Y1, d.Y2)), y1 + 1, height);
        return new OpenCvSharp.Rect(x1, y1, Math.Max(1, x2 - x1), Math.Max(1, y2 - y1));
    }

    public static void SaveJpeg(Mat image, string path, int quality = 95)
    {
        var fullPath = Path.GetFullPath(path);
        Directory.CreateDirectory(Path.GetDirectoryName(fullPath)!);
        Cv2.ImEncode(".jpg", image, out var bytes, new ImageEncodingParam(ImwriteFlags.JpegQuality, Math.Clamp(quality, 1, 100)));
        if (bytes is null || bytes.Length == 0)
            throw new InvalidOperationException("JPEG 编码失败");
        var temp = fullPath + ".tmp-" + Guid.NewGuid().ToString("N");
        try
        {
            File.WriteAllBytes(temp, bytes);
            File.Move(temp, fullPath, true);
        }
        finally { try { if (File.Exists(temp)) File.Delete(temp); } catch { } }
    }

    public static string ExportZip(IEnumerable<string> files, string zipPath)
    {
        var list = files.Where(File.Exists).Select(Path.GetFullPath)
            .Distinct(StringComparer.OrdinalIgnoreCase).ToList();
        if (list.Count == 0) throw new InvalidOperationException("没有可导出的有效文件");
        Directory.CreateDirectory(Path.GetDirectoryName(Path.GetFullPath(zipPath))!);
        string? root = Path.GetDirectoryName(list[0]);
        while (root is not null && list.Any(f => !IsUnder(root, f))) root = Directory.GetParent(root)?.FullName;
        var temp = Path.GetFullPath(zipPath) + ".tmp-" + Guid.NewGuid().ToString("N");
        try
        {
            var usedNames = new HashSet<string>(StringComparer.OrdinalIgnoreCase);
            using (var stream = new FileStream(temp, FileMode.CreateNew, FileAccess.Write, FileShare.None))
            using (var archive = new ZipArchive(stream, ZipArchiveMode.Create))
            foreach (var file in list)
            {
                var entry = (root is null ? Path.GetFileName(file) : Path.GetRelativePath(root, file)).Replace('\\', '/');
                if (string.IsNullOrWhiteSpace(entry) || entry.StartsWith("../")) entry = Path.GetFileName(file);
                var original = entry;
                var suffix = 2;
                while (!usedNames.Add(entry))
                {
                    entry = Path.Combine(Path.GetDirectoryName(original) ?? "",
                        Path.GetFileNameWithoutExtension(original) + "_" + suffix++ + Path.GetExtension(original)).Replace('\\', '/');
                }
                archive.CreateEntryFromFile(file, entry, CompressionLevel.Fastest);
            }
            File.Move(temp, zipPath, true);
            return zipPath;
        }
        finally { try { if (File.Exists(temp)) File.Delete(temp); } catch { } }
    }

    private static bool IsUnder(string root, string file)
    {
        var prefix = Path.GetFullPath(root).TrimEnd(Path.DirectorySeparatorChar, Path.AltDirectorySeparatorChar) + Path.DirectorySeparatorChar;
        return Path.GetFullPath(file).StartsWith(prefix, StringComparison.OrdinalIgnoreCase);
    }
}
