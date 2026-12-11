using CuvetteStudio.Core.Models;
using OpenCvSharp;

namespace CuvetteStudio.Core.Services;

public sealed record SelectionOutput(IReadOnlyList<SelectedFrame> Frames, string Mode, int EligibleCount, IReadOnlyList<string> Warnings);

/// <summary>Bounded-memory, quality-aware temporal selection. Never invents frames.</summary>
public sealed class SmartFrameSelector
{
    private sealed record Candidate(FrameRef Frame, double Quality, double Similarity, double Sharpness, double Contrast, double Clipped);

    public SelectionOutput Select(IReadOnlyList<FrameRef> frames, int requested, double motionPenalty = 0.35,
        CancellationToken ct = default)
    {
        ct.ThrowIfCancellationRequested();
        if (frames.Count == 0 || requested <= 0) return new SelectionOutput(Array.Empty<SelectedFrame>(), "empty", 0, new[] { "没有可用候选帧" });
        var candidates = new List<Candidate>(frames.Count);
        Mat? previous = null;
        try
        {
            foreach (var frame in frames)
            {
                ct.ThrowIfCancellationRequested();
                using var image = Cv2.ImDecode(File.ReadAllBytes(frame.ThumbPath), ImreadModes.Color);
                if (image.Empty()) continue;
                using var gray = new Mat();
                Cv2.CvtColor(image, gray, ColorConversionCodes.BGR2GRAY);
                using var lap = new Mat();
                Cv2.Laplacian(gray, lap, MatType.CV_32F);
                Cv2.MeanStdDev(lap, out _, out var lapStd);
                var sharpness = lapStd.Val0 * lapStd.Val0;
                Cv2.MeanStdDev(gray, out var mean, out var std);
                using var clippedMask = gray.Threshold(249, 255, ThresholdTypes.Binary);
                var clipped = Cv2.CountNonZero(clippedMask) / (double)Math.Max(1, gray.Rows * gray.Cols);
                using var small = new Mat();
                Cv2.Resize(gray, small, new OpenCvSharp.Size(64, 64), 0, 0, InterpolationFlags.Area);
                var similarity = 1.0;
                if (previous is not null)
                {
                    using var diff = new Mat();
                    Cv2.Absdiff(small, previous, diff);
                    similarity = Math.Clamp(1.0 - Cv2.Mean(diff).Val0 / 255.0, 0, 1);
                }
                previous?.Dispose();
                previous = small.Clone();
                candidates.Add(new Candidate(frame, 0, similarity, sharpness, std.Val0, clipped));
            }
        }
        finally { previous?.Dispose(); }
        if (candidates.Count == 0) return new SelectionOutput(Array.Empty<SelectedFrame>(), "empty", 0, new[] { "候选帧均无法解码" });

        var minSharp = candidates.Min(c => c.Sharpness);
        var maxSharp = candidates.Max(c => c.Sharpness);
        var minContrast = candidates.Min(c => c.Contrast);
        var maxContrast = candidates.Max(c => c.Contrast);
        var clipMedian = Median(candidates.Select(c => c.Clipped).ToArray());
        var clipTolerance = Math.Max(0.02, clipMedian * 3);
        var scored = candidates.Select(c =>
        {
            var blur = (c.Sharpness - minSharp) / Math.Max(1e-6, maxSharp - minSharp);
            var contrast = (c.Contrast - minContrast) / Math.Max(1e-6, maxContrast - minContrast);
            var quality = 0.6 * blur + 0.25 * contrast + 0.15 * 0.75;
            if (c.Clipped > clipTolerance)
                quality *= 1 - 0.5 * Math.Min(1, (c.Clipped - clipTolerance) / Math.Max(1e-6, 1 - clipTolerance));
            return c with { Quality = quality };
        }).ToList();

        var take = Math.Min(requested, scored.Count);
        var selected = new List<SelectedFrame>(take);
        if (take == scored.Count)
            selected.AddRange(scored.Select(c => new SelectedFrame(c.Frame.SourceIndex, c.Frame.TimestampSeconds, c.Quality, c.Similarity)));
        else
        {
            // One best frame per temporal window; remaining duplicate slots are backfilled.
            for (var slot = 0; slot < take; slot++)
            {
                var lo = (int)Math.Floor(slot * scored.Count / (double)take);
                var hi = (int)Math.Floor((slot + 1) * scored.Count / (double)take);
                hi = Math.Max(lo + 1, hi);
                Candidate? best = null;
                var bestScore = double.NegativeInfinity;
                for (var i = lo; i < hi && i < scored.Count; i++)
                {
                    var c = scored[i];
                    var nextSimilarity = i + 1 < scored.Count ? scored[i + 1].Similarity : c.Similarity;
                    var motion = (2 - c.Similarity - nextSimilarity) / 2;
                    var value = c.Quality - motionPenalty * motion;
                    if (value > bestScore) { bestScore = value; best = c; }
                }
                if (best is not null) selected.Add(new SelectedFrame(best.Frame.SourceIndex, best.Frame.TimestampSeconds, best.Quality, best.Similarity));
            }
            var used = selected.Select(s => s.SourceIndex).ToHashSet();
            foreach (var c in scored.OrderByDescending(c => c.Quality))
            {
                if (selected.Count >= take) break;
                if (used.Add(c.Frame.SourceIndex)) selected.Add(new SelectedFrame(c.Frame.SourceIndex, c.Frame.TimestampSeconds, c.Quality, c.Similarity));
            }
        }
        var result = selected.OrderBy(s => s.SourceIndex).ToList();
        var warnings = new List<string>();
        if (result.Count < requested) warnings.Add($"视频只有 {result.Count} 个有效候选帧，无法补足请求的 {requested} 张");
        return new SelectionOutput(result, "smart", result.Count, warnings);
    }

    private static double Median(IReadOnlyList<double> values)
    {
        if (values.Count == 0) return 0;
        var sorted = values.OrderBy(v => v).ToArray();
        return sorted.Length % 2 == 1 ? sorted[sorted.Length / 2] : (sorted[sorted.Length / 2 - 1] + sorted[sorted.Length / 2]) / 2;
    }
}
