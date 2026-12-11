using System.Diagnostics;
using System.Globalization;
using System.Text.Json;
using CuvetteStudio.Core.Models;
using OpenCvSharp;

namespace CuvetteStudio.Core.Services;

public sealed class FFmpegService
{
    public string FFmpegPath { get; }
    public string FFprobePath { get; }

    public FFmpegService(string ffmpegPath, string ffprobePath)
    {
        FFmpegPath = ffmpegPath;
        FFprobePath = ffprobePath;
    }

    public bool IsAvailable => File.Exists(FFmpegPath) && File.Exists(FFprobePath);

    public async Task<VideoInfo> ProbeAsync(string videoPath, CancellationToken ct = default)
    {
        if (!File.Exists(videoPath)) throw new FileNotFoundException("视频文件不存在", videoPath);
        if (!File.Exists(FFprobePath)) throw new FileNotFoundException("内置 ffprobe 未正确释放", FFprobePath);
        var args = new[]
        {
            "-v", "error", "-select_streams", "v:0", "-show_entries",
            "stream=codec_name,width,height,avg_frame_rate,r_frame_rate,nb_frames,duration:stream_side_data=rotation",
            "-of", "json", videoPath
        };
        var result = await RunCaptureAsync(FFprobePath, args, TimeSpan.FromSeconds(30), ct).ConfigureAwait(false);
        if (result.ExitCode != 0) throw new InvalidDataException("无法读取视频信息：" + Tail(result.Error));
        using var doc = JsonDocument.Parse(result.Output);
        var stream = doc.RootElement.GetProperty("streams").EnumerateArray().FirstOrDefault();
        if (stream.ValueKind != JsonValueKind.Object) throw new InvalidDataException("文件中没有视频轨道");
        var width = GetInt(stream, "width");
        var height = GetInt(stream, "height");
        var fps = ParseRate(GetString(stream, "avg_frame_rate"));
        if (fps <= 0) fps = ParseRate(GetString(stream, "r_frame_rate"));
        if (fps <= 0 || !double.IsFinite(fps)) fps = 25;
        var duration = GetDouble(stream, "duration");
        var total = GetInt(stream, "nb_frames");
        if (total <= 0 && duration > 0) total = (int)Math.Round(duration * fps);
        var rotation = 0;
        if (stream.TryGetProperty("side_data_list", out var sides))
            foreach (var side in sides.EnumerateArray())
                if (side.TryGetProperty("rotation", out var rot)) rotation = GetInt(side, "rotation");
        return new VideoInfo(width, height, Math.Max(0, total), fps, Math.Max(0, duration),
            GetString(stream, "codec_name"), rotation);
    }

    public async Task<IReadOnlyList<FrameRef>> ExtractCandidatesAsync(
        string videoPath, VideoInfo info, string fullDir, string thumbDir, int step,
        int quality, bool hardwareDecode, IProgress<double>? progress,
        CancellationToken ct)
    {
        Directory.CreateDirectory(fullDir);
        Directory.CreateDirectory(thumbDir);
        CleanJpegs(fullDir);
        CleanJpegs(thumbDir);
        step = Math.Max(1, step);
        var expected = info.TotalFrames > 0 ? (info.TotalFrames + step - 1) / step : 0;
        var (tw, th) = ThumbnailSize(info.Width, info.Height, 320);
        var codec = info.Codec.ToLowerInvariant();
        var hw = hardwareDecode && codec is "hevc" or "h264" ? codec + "_qsv" : null;
        Exception? last = null;
        // QSV is faster on long clips, but its one-off setup hurts short clips.
        var attempts = hw is not null && info.TotalFrames * (long)Math.Max(1, info.Width * info.Height) > 1_000_000_000L
            ? new[] { hw, null } : new[] { (string?)null, hw };
        foreach (var decoder in attempts.Where((v, i) => i == 0 || v is not null))
        {
            ct.ThrowIfCancellationRequested();
            try
            {
                await RunExtractionAsync(videoPath, fullDir, thumbDir, step, quality, decoder,
                    tw, th, expected, progress, ct).ConfigureAwait(false);
                var files = Directory.EnumerateFiles(fullDir, "c_*.jpg").OrderBy(x => x, StringComparer.Ordinal).ToList();
                if (files.Count == 0) throw new InvalidDataException("ffmpeg 没有输出候选帧");
                if (expected > 0 && files.Count < Math.Max(1, expected / 2))
                    throw new InvalidDataException($"候选帧输出不完整（{files.Count}/{expected}）");
                return EnsureThumbnailPairs(files, thumbDir, step, info.Fps);
            }
            catch (OperationCanceledException) { throw; }
            catch (Exception ex) { last = ex; CleanJpegs(fullDir); CleanJpegs(thumbDir); }
        }
        throw new InvalidOperationException("ffmpeg 采样失败：" + (last?.Message ?? "未知错误"));
    }

    public static IReadOnlyList<FrameRef> EnsureThumbnailPairs(IReadOnlyList<string> files,
        string thumbDir, int step, double fps)
    {
        var orderedFiles = files.OrderBy(x => x, StringComparer.Ordinal).ToList();
        var thumbs = Directory.Exists(thumbDir)
            ? Directory.EnumerateFiles(thumbDir, "c_*.jpg").OrderBy(x => x, StringComparer.Ordinal).ToList()
            : new List<string>();
        var matching = thumbs.Count == orderedFiles.Count && orderedFiles
            .Select((file, i) => string.Equals(Path.GetFileName(file), Path.GetFileName(thumbs[i]), StringComparison.OrdinalIgnoreCase))
            .All(match => match);
        if (!matching)
        {
            Directory.CreateDirectory(thumbDir);
            CleanJpegs(thumbDir);
            thumbs = new List<string>(orderedFiles.Count);
            foreach (var file in orderedFiles)
            {
                using var image = Cv2.ImDecode(File.ReadAllBytes(file), ImreadModes.Color);
                if (image.Empty()) throw new InvalidDataException("候选帧无法解码：" + Path.GetFileName(file));
                var size = ThumbnailSize(image.Width, image.Height, 320);
                using var small = new Mat();
                Cv2.Resize(image, small, new OpenCvSharp.Size(size.Width, size.Height), 0, 0, InterpolationFlags.Area);
                var thumb = Path.Combine(thumbDir, Path.GetFileName(file));
                ImageDetectionService.SaveJpeg(small, thumb, 85);
                thumbs.Add(thumb);
            }
        }
        return orderedFiles.Select((file, i) => new FrameRef(i * step,
            i * step / Math.Max(1, fps), file, thumbs[i])).ToList();
    }

    private async Task RunExtractionAsync(string videoPath, string fullDir, string thumbDir,
        int step, int quality, string? decoder, int tw, int th, int expected,
        IProgress<double>? progress, CancellationToken ct)
    {
        var args = new List<string> { "-hide_banner", "-loglevel", "error", "-y" };
        if (decoder is not null) { args.AddRange(new[] { "-c:v", decoder }); if (decoder.EndsWith("_qsv")) args.AddRange(new[] { "-async_depth", "4" }); }
        args.AddRange(new[] { "-i", videoPath, "-filter_complex",
            $"[0:v]select='not(mod(n\\,{step}))',split=2[full][sm];[sm]scale={tw}:{th}:flags=area[small]",
            "-map", "[full]", "-fps_mode", "passthrough", "-q:v", QScale(quality).ToString(CultureInfo.InvariantCulture),
            Path.Combine(fullDir, "c_%05d.jpg"),
            "-map", "[small]", "-fps_mode", "passthrough", "-q:v", "3", Path.Combine(thumbDir, "c_%05d.jpg") });
        using var process = Start(FFmpegPath, args);
        using var registration = ct.Register(() => TryKill(process));
        var errorTask = process.StandardError.ReadToEndAsync(ct);
        var lastCount = -1;
        var lastActivity = DateTime.UtcNow;
        while (!process.HasExited)
        {
            await Task.Delay(250, ct).ConfigureAwait(false);
            var count = CountJpegs(fullDir);
            if (count != lastCount) { lastCount = count; lastActivity = DateTime.UtcNow; }
            if (DateTime.UtcNow - lastActivity > TimeSpan.FromMinutes(2))
            {
                TryKill(process);
                throw new TimeoutException("ffmpeg 超过 2 分钟没有输出新帧，已终止卡住的解码进程");
            }
            if (expected > 0) progress?.Report(Math.Clamp(count / (double)expected * 0.55, 0, 0.55));
        }
        await process.WaitForExitAsync(ct).ConfigureAwait(false);
        var error = await errorTask.ConfigureAwait(false);
        if (ct.IsCancellationRequested) throw new OperationCanceledException(ct);
        if (process.ExitCode != 0) throw new InvalidOperationException($"ffmpeg 退出码 {process.ExitCode}: {Tail(error)}");
    }

    public async Task<ProcessResult> RunCaptureAsync(string fileName, IEnumerable<string> args,
        TimeSpan timeout, CancellationToken ct = default)
    {
        using var process = Start(fileName, args);
        using var linked = CancellationTokenSource.CreateLinkedTokenSource(ct);
        linked.CancelAfter(timeout);
        using var registration = linked.Token.Register(() => TryKill(process));
        var outputTask = process.StandardOutput.ReadToEndAsync(linked.Token);
        var errorTask = process.StandardError.ReadToEndAsync(linked.Token);
        try { await process.WaitForExitAsync(linked.Token).ConfigureAwait(false); }
        catch (OperationCanceledException) when (!ct.IsCancellationRequested)
        { throw new TimeoutException(Path.GetFileName(fileName) + " 执行超时"); }
        return new ProcessResult(process.ExitCode, await outputTask, await errorTask);
    }

    private static Process Start(string fileName, IEnumerable<string> args)
    {
        var psi = new ProcessStartInfo { FileName = fileName, UseShellExecute = false,
            RedirectStandardOutput = true, RedirectStandardError = true,
            CreateNoWindow = true, StandardOutputEncoding = System.Text.Encoding.UTF8,
            StandardErrorEncoding = System.Text.Encoding.UTF8 };
        foreach (var arg in args) psi.ArgumentList.Add(arg);
        var process = new Process { StartInfo = psi, EnableRaisingEvents = true };
        if (!process.Start()) throw new InvalidOperationException("无法启动 " + fileName);
        return process;
    }

    public static (int Width, int Height) ThumbnailSize(int width, int height, int longest)
    {
        var side = Math.Max(1, Math.Max(width, height));
        if (side <= longest) return (Math.Max(2, width), Math.Max(2, height));
        var scale = longest / (double)side;
        return (Math.Max(2, (int)Math.Round(width * scale)), Math.Max(2, (int)Math.Round(height * scale)));
    }

    public static int QScale(int quality) => quality >= 92 ? 2 : Math.Clamp((int)Math.Round(31 - (quality - 40) * 0.55), 2, 31);
    private static void CleanJpegs(string dir) { foreach (var f in Directory.EnumerateFiles(dir, "*.jpg")) try { File.Delete(f); } catch { } }
    private static int CountJpegs(string dir) => Directory.Exists(dir) ? Directory.EnumerateFiles(dir, "*.jpg").Count() : 0;
    private static void TryKill(Process p) { try { if (!p.HasExited) p.Kill(true); } catch { } }
    private static string Tail(string? text) => string.IsNullOrWhiteSpace(text) ? "无详细输出" : text.Trim()[Math.Max(0, text.Trim().Length - 500)..];
    private static string GetString(JsonElement e, string name) => e.TryGetProperty(name, out var p) ? p.ToString() : "";
    private static int GetInt(JsonElement e, string name) => e.TryGetProperty(name, out var p) && int.TryParse(p.ToString(), out var v) ? v : 0;
    private static double GetDouble(JsonElement e, string name) => e.TryGetProperty(name, out var p) && double.TryParse(p.ToString(), NumberStyles.Float, CultureInfo.InvariantCulture, out var v) ? v : 0;
    private static double ParseRate(string value) { var parts = value.Split('/'); if (parts.Length == 2 && double.TryParse(parts[0], NumberStyles.Float, CultureInfo.InvariantCulture, out var a) && double.TryParse(parts[1], NumberStyles.Float, CultureInfo.InvariantCulture, out var b) && b != 0) return a / b; return double.TryParse(value, NumberStyles.Float, CultureInfo.InvariantCulture, out var one) ? one : 0; }
}

public sealed record ProcessResult(int ExitCode, string Output, string Error);
