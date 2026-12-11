using System.Collections.Concurrent;
using CuvetteStudio.Core.Models;
using SD = System.Drawing;

namespace CuvetteStudio.Core.Services;

public sealed record GradientSelection(IReadOnlyList<GradientItem> Items, int Rescued, IReadOnlyList<string> Skipped);

/// <summary>One stored crop with the cuvette body measured inside it.</summary>
/// <param name="Path">Crop file.</param>
/// <param name="Index">Position in the task's crop list.</param>
/// <param name="Aspect">Body height / body width.</param>
/// <param name="TopGap">Rows between the top of the crop and the top of the body.</param>
/// <param name="Cut">True when the crop stops below the rim, so the cuvette can never be shown whole.</param>
public sealed record BodyCandidate(string Path, int Index, double Aspect, int TopGap, bool Cut);

/// <summary>
/// Chooses the representative crop of every video.  "Pick the middle crop" is a lottery: tasks
/// extracted before the consensus box went live contain a mix of full-cuvette crops and
/// liquid-only crops.  Instead the cuvette body is measured in a few crops of each video and the
/// crop that shows a <i>complete</i> cuvette with proportions closest to the batch median wins,
/// which is what lets the renderer draw every cuvette at exactly the same size.
/// </summary>
public static class GradientItemFactory
{
    private static readonly ConcurrentDictionary<string, (long Length, long WriteTicks, double Aspect)> AspectCache = new();
    private static readonly ConcurrentDictionary<string, (long Length, long WriteTicks, BodyCandidate? Candidate)> BodyCache = new();

    public static GradientSelection Create(IEnumerable<VideoTask> tasks, string source, string unit,
        string pick = "middle", string liquidMode = "warm", CancellationToken ct = default)
    {
        var chosen = new List<(VideoTask Task, List<string> Files, int Index)>();
        var skipped = new List<string>();
        foreach (var task in tasks.OrderBy(t => t.Concentration ?? double.MaxValue))
        {
            var files = (source == "frame" ? task.FrameFiles : task.CropFiles).Where(File.Exists)
                .OrderBy(x => x, StringComparer.Ordinal).ToList();
            if (files.Count == 0 && source != "frame")
                files = task.FrameFiles.Where(File.Exists).OrderBy(x => x, StringComparer.Ordinal).ToList();
            if (files.Count == 0) { skipped.Add(task.FileName); continue; }
            var index = pick == "first" ? 0 : pick == "last" ? files.Count - 1 : files.Count / 2;
            chosen.Add((task, files, index));
        }
        if (chosen.Count == 0) return new GradientSelection(Array.Empty<GradientItem>(), 0, skipped);

        // measure the body in a few crops of every video, then pick per video the complete cuvette
        // whose proportions are closest to the batch median
        var measured = new Dictionary<VideoTask, List<BodyCandidate>>();
        var aspects = new List<double>();
        foreach (var (task, files, _) in chosen)
        {
            ct.ThrowIfCancellationRequested();
            var candidates = source == "frame" ? new List<BodyCandidate>() : BodyCandidates(files, liquidMode, ct);
            measured[task] = candidates;
            aspects.AddRange(candidates.Where(c => !c.Cut).Select(c => c.Aspect));
        }
        if (aspects.Count == 0)
            aspects.AddRange(measured.Values.SelectMany(c => c).Select(c => c.Aspect));
        var reference = Median(aspects.ToArray());

        var rescued = 0;
        var items = new List<GradientItem>();
        foreach (var (task, files, index) in chosen)
        {
            var path = files[index];
            var candidates = measured[task];
            if (candidates.Count > 0)
            {
                var pool = candidates.Where(c => !c.Cut).ToList();
                if (pool.Count == 0) pool = candidates;
                var best = pool
                    .OrderBy(c => Math.Round(Math.Abs(c.Aspect - reference), 3))
                    .ThenBy(c => Math.Abs(c.Index - index))
                    .First();
                if (!string.Equals(best.Path, path, StringComparison.OrdinalIgnoreCase)) rescued++;
                path = best.Path;
            }
            var concentration = task.Concentration ?? 0;
            items.Add(new GradientItem(path, concentration, ConcentrationParser.Format(concentration, unit)));
        }
        return new GradientSelection(items.OrderBy(i => i.Concentration).ToList(), rescued, skipped);
    }

    /// <summary>Measured cuvette bodies of up to <paramref name="samples"/> evenly spaced crops.</summary>
    public static List<BodyCandidate> BodyCandidates(IReadOnlyList<string> files, string liquidMode = "warm",
        CancellationToken ct = default, int samples = 12)
    {
        var result = new List<BodyCandidate>();
        if (files.Count == 0) return result;
        var n = files.Count;
        samples = Math.Max(1, Math.Min(samples, n));
        var indices = new SortedSet<int>();
        for (var i = 0; i < samples; i++)
            indices.Add((int)Math.Round(i * (n - 1) / (double)Math.Max(1, samples - 1)));
        foreach (var index in indices)
        {
            ct.ThrowIfCancellationRequested();
            var candidate = Measure(files[index], index, liquidMode);
            if (candidate is not null) result.Add(candidate);
        }
        return result;
    }

    private static BodyCandidate? Measure(string path, int index, string liquidMode)
    {
        try
        {
            var info = new FileInfo(path);
            var length = info.Length;
            var ticks = info.LastWriteTimeUtc.Ticks;
            if (BodyCache.TryGetValue(path, out var cached) && cached.Length == length && cached.WriteTicks == ticks)
                return cached.Candidate;
            using var stream = new FileStream(path, FileMode.Open, FileAccess.Read, FileShare.ReadWrite);
            using var bitmap = new SD.Bitmap(stream);
            var liquid = GradientRenderer.FindLiquid(bitmap, liquidMode);
            var measure = CuvetteBody.Measure(bitmap, liquid, GradientRenderer.LiquidWarm,
                GradientRenderer.LiquidBright, liquidMode);
            BodyCandidate? candidate = null;
            if (measure is not null)
            {
                var b = measure.Box;
                candidate = new BodyCandidate(path, index, b.Height / (double)Math.Max(1, b.Width),
                    measure.TopGap, measure.CutLeft || measure.CutRight || measure.CutTop);
            }
            BodyCache[path] = (length, ticks, candidate);
            if (BodyCache.Count > 4096) BodyCache.Clear();
            return candidate;
        }
        catch { return null; }
    }

    public static double Aspect(string path)
    {
        try
        {
            var info = new FileInfo(path);
            var length = info.Length;
            var writeTicks = info.LastWriteTimeUtc.Ticks;
            if (AspectCache.TryGetValue(path, out var cached) && cached.Length == length && cached.WriteTicks == writeTicks)
                return cached.Aspect;
            using var stream = new FileStream(path, FileMode.Open, FileAccess.Read, FileShare.ReadWrite);
            using var image = SD.Image.FromStream(stream, false, false);
            var aspect = image.Width / (double)image.Height;
            AspectCache[path] = (length, writeTicks, aspect);
            if (AspectCache.Count > 2048) AspectCache.Clear();
            return aspect;
        }
        catch { return 0; }
    }

    private static double Median(IReadOnlyList<double> values)
    {
        if (values.Count == 0) return 0.45;
        var a = values.OrderBy(v => v).ToArray();
        return a.Length % 2 == 1 ? a[a.Length / 2] : (a[a.Length / 2 - 1] + a[a.Length / 2]) / 2;
    }
}
