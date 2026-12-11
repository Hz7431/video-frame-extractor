using System;
using System.Collections.Generic;
using System.Linq;
using System.Runtime.InteropServices;
using CuvetteStudio.Core.Models;
using OpenCvSharp;

namespace CuvetteStudio.Core.Services;

/// <summary>
/// Cuts one detector box that covers several side-by-side cuvettes into one
/// box per cuvette.
///
/// <para>Why: the model was trained on frames where a single cuvette fills the
/// 640 px network canvas.  On a composed strip of a dozen cuvettes each
/// cuvette is only ~50 px wide inside that canvas, so the network returns
/// merged boxes of 2-6 cuvettes.  This class repairs the result afterwards
/// from the image itself: cuvettes are bright bands, the seams between them
/// are background, so the column-brightness profile can be thresholded.</para>
///
/// <para>This is the exact counterpart of <c>app/services/dense_split.py</c>
/// in the web build; both use the same constants and the same two-threshold
/// run detection, so the two apps produce identical boxes.</para>
/// </summary>
public static class DenseSplit
{
    /// <summary>A box wider (w/h) than this is "more than one cuvette".</summary>
    public const double MergeAspect = 0.72;

    /// <summary>Single-cuvette w/h used when no clean single box exists.</summary>
    public const double AspectPrior = 0.46;

    private const double PitchPerBody = 1.20;
    private const double MinRunFrac = 0.45;
    private const double ColThresh = 0.28;
    private const double ColWeak = 0.10;
    private const double RowThresh = 0.26;

    /// <summary>One output box plus provenance.</summary>
    public sealed record Cell(Rect Box, int Source, int Index, int Total)
    {
        public bool Split => Total > 1;
    }

    /// <summary>What was cut: how many merged boxes, before/after counts.</summary>
    public sealed record Info(int MergedBoxes, int Before, int After);

    /// <summary>
    /// Split merged boxes.  Detections that already describe a single
    /// cuvette are returned untouched; <c>Info</c> is <c>null</c> when
    /// nothing had to be cut.
    /// </summary>
    public static (IReadOnlyList<Detection> Detections, Info? Info) Split(
        Mat bgr, IReadOnlyList<Detection> detections,
        double aspectPrior = AspectPrior, double mergeAspect = MergeAspect)
    {
        if (bgr is null || bgr.Empty() || detections is null || detections.Count == 0)
            return (detections ?? Array.Empty<Detection>(), null);

        using var gray = bgr.Channels() == 1 ? bgr.Clone() : new Mat();
        if (bgr.Channels() != 1) Cv2.CvtColor(bgr, gray, ColorConversionCodes.BGR2GRAY);

        var rects = detections.Select(d => RectFromDetection(d, gray.Width, gray.Height)).ToArray();
        var cells = SplitRects(gray, rects, aspectPrior, mergeAspect, out var cutGroups);
        if (cells.Count == rects.Length && cutGroups == 0)
            return (detections, null);

        var output = new List<Detection>(cells.Count);
        foreach (var cell in cells)
        {
            var src = detections[Math.Min(cell.Source, detections.Count - 1)];
            output.Add(new Detection(cell.Box.X, cell.Box.Y,
                cell.Box.X + cell.Box.Width, cell.Box.Y + cell.Box.Height,
                src.Confidence, src.Rotation));
        }
        output.Sort((a, b) => a.X1 < b.X1 ? -1 : a.X1 > b.X1 ? 1 : a.Y1 < b.Y1 ? -1 : 1);
        return (output, new Info(cutGroups, detections.Count, output.Count));
    }

    /// <summary>Geometry only: cut the rects, ignore anything model-specific.</summary>
    public static List<Cell> SplitRects(Mat gray, IReadOnlyList<Rect> boxes,
        double aspectPrior = AspectPrior, double mergeAspect = MergeAspect)
        => SplitRects(gray, boxes, aspectPrior, mergeAspect, out _);

    private static List<Cell> SplitRects(Mat gray, IReadOnlyList<Rect> boxes,
        double aspectPrior, double mergeAspect, out int cutGroups)
    {
        cutGroups = 0;
        var outCells = new List<Cell>();
        if (boxes.Count == 0) return outCells;

        var ratios = boxes.Select(b => b.Width / Math.Max(1.0, b.Height)).ToArray();
        var singles = boxes.Where((b, i) => ratios[i] <= mergeAspect)
            .Select(b => (double)b.Width).ToArray();
        var refW = singles.Length > 0 ? Median(singles) : 0.0;
        if (refW <= 0)
        {
            var refH = Median(boxes.Select(b => (double)b.Height).ToArray());
            refW = Math.Max(8.0, refH * aspectPrior);
        }

        var dense = new List<int>();
        for (var i = 0; i < boxes.Count; i++)
            if (ratios[i] > mergeAspect || boxes[i].Width > refW * 1.45)
                dense.Add(i);
        if (dense.Count == 0)
        {
            for (var i = 0; i < boxes.Count; i++) outCells.Add(new Cell(boxes[i], i, 1, 1));
            cutGroups = 0;
            return outCells;
        }

        var groups = Cluster(boxes);
        var done = new HashSet<int>();
        foreach (var members in groups)
        {
            if (!members.Any(dense.Contains)) continue;
            foreach (var m in members) done.Add(m);

            var gx1 = Math.Max(0, members.Min(i => boxes[i].X));
            var gy1 = Math.Max(0, members.Min(i => boxes[i].Y));
            var gx2 = Math.Min(gray.Width, members.Max(i => boxes[i].X + boxes[i].Width));
            var gy2 = Math.Min(gray.Height, members.Max(i => boxes[i].Y + boxes[i].Height));
            if (gx2 - gx1 < 8 || gy2 - gy1 < 8) continue;

            var cells = ColumnCells(gray, gx1, gx2, gy1, gy2, refW);
            if (cells.Count < 2)
            {
                var pitch = refW * PitchPerBody;
                var expect = pitch > 0 ? (int)Math.Round((gx2 - gx1) / pitch) : 1;
                if (expect < 2) continue;            // genuine single cuvette
                var step = (gx2 - gx1) / (double)expect;
                cells = Enumerable.Range(0, expect)
                    .Select(k => new Rect(gx1 + (int)Math.Round(k * step), gy1,
                        (int)Math.Round(step), gy2 - gy1)).ToList();
            }

            var bands = new List<(int Top, int Bottom)>();
            foreach (var c in cells)
            {
                var band = RowBand(gray, c.X + 2, Math.Max(1, c.Width - 4), gy1, gy2 - gy1);
                if (band.HasValue) bands.Add(band.Value);
            }
            int top, bottom;
            if (bands.Count > 0)
            {
                top = (int)Math.Round(Median(bands.Select(b => (double)b.Top).ToArray()));
                bottom = (int)Math.Round(Median(bands.Select(b => (double)b.Bottom).ToArray()));
                var padY = Math.Max(2, (int)Math.Round((bottom - top) * 0.015));
                top = Math.Max(0, top - padY);
                bottom = Math.Min(gray.Height, bottom + padY);
            }
            else { top = gy1; bottom = gy2; }
            if (bottom - top < 8) { top = gy1; bottom = gy2; }

            // Cuvettes are identical objects: pull cells that disagree by
            // more than 10% to the median width around their own centre.
            var widths = cells.Select(c => c.Width).ToArray();
            var medW = Median(widths.Select(w => (double)w).ToArray());
            if (cells.Count >= 3 && medW > 0 && widths.Max() > medW * 1.10)
            {
                var fixedRects = new List<Rect>(cells.Count);
                foreach (var c in cells)
                {
                    var centre = c.X + c.Width / 2.0;
                    var left = (int)Math.Round(centre - medW / 2.0);
                    var right = (int)Math.Round(centre + medW / 2.0);
                    if (left < gx1) { left = gx1; right = Math.Min(gx2, gx1 + (int)Math.Round(medW)); }
                    if (right > gx2) { right = gx2; left = Math.Max(gx1, gx2 - (int)Math.Round(medW)); }
                    var x = Math.Max(gx1, left);
                    fixedRects.Add(new Rect(x, top, Math.Max(3, right - x), Math.Max(3, bottom - top)));
                }
                cells = fixedRects;
            }

            var src = members[0];
            for (var k = 0; k < cells.Count; k++)
            {
                var c = cells[k];
                var padX = Math.Max(1, (int)Math.Round(c.Width * 0.02));
                var x1 = Math.Max(0, c.X - padX);
                var x2 = Math.Min(gray.Width, c.X + c.Width + padX);
                outCells.Add(new Cell(
                    new Rect(x1, top, Math.Max(3, x2 - x1), Math.Max(3, bottom - top)),
                    src, k + 1, cells.Count));
            }
            if (cells.Count > 1) cutGroups++;
        }

        for (var i = 0; i < boxes.Count; i++)
            if (!done.Contains(i)) outCells.Add(new Cell(boxes[i], i, 1, 1));

        outCells.Sort((a, b) => a.Box.X < b.Box.X ? -1 : a.Box.X > b.Box.X ? 1 : a.Box.Y < b.Box.Y ? -1 : 1);
        return outCells;
    }

    private static List<Rect> ColumnCells(Mat gray, int x1, int x2, int y1, int y2, double refW)
    {
        var cells = new List<Rect>();
        var h = Math.Max(1, y2 - y1);
        var ty0 = y1 + (int)Math.Round(h * 0.18);
        var ty1 = y2 - (int)Math.Round(h * 0.12);
        if (ty1 <= ty0) { ty0 = y1; ty1 = y2; }
        var bandH = ty1 - ty0;
        if (bandH < 2 || x2 - x1 < 4) return cells;

        var col = ColumnProfile(gray, x1, ty0, x2 - x1, bandH);
        var radius = refW > 0 ? Math.Max(1, (int)Math.Round(refW * 0.015)) : 1;
        col = Smooth(col, radius);
        var bg = Percentile(col, 5);
        var peak = Percentile(col, 92);
        if (peak - bg < 6.0) return cells;

        var strong = CloseSmallGaps(col.Select(v => v > bg + ColThresh * (peak - bg)).ToArray(),
            Math.Max(2, (int)Math.Round(refW * 0.06)));
        var weak = col.Select(v => v > bg + ColWeak * (peak - bg)).ToArray();
        var runs = Runs(strong, Math.Max(6, (int)Math.Round(refW * MinRunFrac)));
        if (runs.Count == 0) return cells;

        for (var i = 0; i < runs.Count; i++)
        {
            var (a, b) = runs[i];
            var lo = i == 0 ? 0 : runs[i - 1].End;
            var hi = i == runs.Count - 1 ? col.Length : runs[i + 1].Start;
            var left = a;
            var right = b;
            while (left > lo && weak[left - 1]) left--;
            while (right < hi && weak[right]) right++;
            if (right - left > 3)
                cells.Add(new Rect(x1 + left, y1, right - left, y2 - y1));
        }
        return cells;
    }

    private static (int Top, int Bottom)? RowBand(Mat gray, int x, int w, int y, int h)
    {
        if (w < 2 || h < 2) return null;
        var row = RowProfile(gray, x, y, w, h);
        row = Smooth(row, 2);
        var bg = Percentile(row, 8);
        var peak = Percentile(row, 92);
        if (peak - bg < 6.0) return null;
        var mask = CloseSmallGaps(row.Select(v => v > bg + RowThresh * (peak - bg)).ToArray(), 3);
        var runs = Runs(mask, Math.Max(6, (int)Math.Round(h * 0.15)));
        if (runs.Count == 0) return null;
        var best = runs.OrderByDescending(r => r.End - r.Start).First();
        return (y + best.Start, y + best.End);
    }

    private static float[] ColumnProfile(Mat gray, int x, int y, int w, int h)
        => Profile(gray, new Rect(x, y, w, h), true);

    private static float[] RowProfile(Mat gray, int x, int y, int w, int h)
        => Profile(gray, new Rect(x, y, w, h), false);

    /// <summary>
    /// Mean brightness of every column (``alongColumns``) or row of a region.
    /// One bulk copy of the region beats 1e6 per-pixel mat.At() calls.
    /// </summary>
    private static float[] Profile(Mat gray, Rect roi, bool alongColumns)
    {
        var w = roi.Width;
        var h = roi.Height;
        var buffer = new float[w * h];
        using (var sub = new Mat(gray, roi))
        using (var f = new Mat())
        {
            sub.ConvertTo(f, MatType.CV_32FC1);
            if (f.IsContinuous())
            {
                Marshal.Copy(f.Data, buffer, 0, buffer.Length);
            }
            else
            {
                using var contiguous = f.Clone();
                Marshal.Copy(contiguous.Data, buffer, 0, buffer.Length);
            }
        }
        if (alongColumns)
        {
            var col = new float[w];
            for (var x = 0; x < w; x++)
            {
                var sum = 0.0;
                for (var y = 0; y < h; y++) sum += buffer[y * w + x];
                col[x] = (float)(sum / h);
            }
            return col;
        }
        var rows = new float[h];
        for (var y = 0; y < h; y++)
        {
            var sum = 0.0;
            var offset = y * w;
            for (var x = 0; x < w; x++) sum += buffer[offset + x];
            rows[y] = (float)(sum / w);
        }
        return rows;
    }

    private static float[] Smooth(float[] profile, int radius)
    {
        if (radius <= 0 || profile.Length < 3) return profile;
        var k = radius * 2 + 1;
        var padded = new float[profile.Length + 2 * radius];
        for (var i = 0; i < padded.Length; i++)
            padded[i] = profile[Math.Clamp(i - radius, 0, profile.Length - 1)];
        var result = new float[profile.Length];
        // running sum for O(n)
        double acc = 0;
        for (var i = 0; i < k; i++) acc += padded[i];
        result[0] = (float)(acc / k);
        for (var i = 1; i < profile.Length; i++)
        {
            acc += padded[i + k - 1] - padded[i - 1];
            result[i] = (float)(acc / k);
        }
        return result;
    }

    private static bool[] CloseSmallGaps(bool[] mask, int maxGap)
    {
        if (maxGap <= 0 || mask.Length == 0) return mask;
        var result = (bool[])mask.Clone();
        var i = 0;
        while (i < mask.Length)
        {
            if (mask[i]) { i++; continue; }
            var start = i;
            while (i < mask.Length && !mask[i]) i++;
            if (start > 0 && i < mask.Length && i - start <= maxGap)
                for (var j = start; j < i; j++) result[j] = true;
        }
        return result;
    }

    private sealed record Run(int Start, int End);

    private static List<Run> Runs(bool[] mask, int minLen)
    {
        var runs = new List<Run>();
        var i = 0;
        while (i < mask.Length)
        {
            if (!mask[i]) { i++; continue; }
            var start = i;
            while (i < mask.Length && mask[i]) i++;
            if (i - start >= minLen) runs.Add(new Run(start, i));
        }
        return runs;
    }

    private static double Percentile(float[] values, double pct)
    {
        if (values.Length == 0) return 0;
        var sorted = (float[])values.Clone();
        Array.Sort(sorted);
        var idx = (int)Math.Round((pct / 100.0) * (sorted.Length - 1));
        return sorted[Math.Clamp(idx, 0, sorted.Length - 1)];
    }

    private static double Median(double[] values)
    {
        if (values.Length == 0) return 0;
        var sorted = (double[])values.Clone();
        Array.Sort(sorted);
        var mid = sorted.Length / 2;
        return sorted.Length % 2 == 1 ? sorted[mid] : (sorted[mid - 1] + sorted[mid]) / 2.0;
    }

    private static IEnumerable<List<int>> Cluster(IReadOnlyList<Rect> boxes,
        double minArea = 0.06, double maxGapFrac = 0.20)
    {
        var n = boxes.Count;
        var parent = Enumerable.Range(0, n).ToArray();
        int Find(int i) { while (parent[i] != i) { parent[i] = parent[parent[i]]; i = parent[i]; } return i; }
        void Union(int i, int j) { var a = Find(i); var b = Find(j); if (a != b) parent[b] = a; }

        for (var i = 0; i < n; i++)
        {
            for (var j = i + 1; j < n; j++)
            {
                var a = boxes[i];
                var b = boxes[j];
                var iy = Math.Min(a.Y + a.Height, b.Y + b.Height) - Math.Max(a.Y, b.Y);
                if (iy <= 0 || iy < 0.5 * Math.Min(a.Height, b.Height)) continue;
                var ix = Math.Min(a.X + a.Width, b.X + b.Width) - Math.Max(a.X, b.X);
                if (ix > 0)
                {
                    var small = Math.Min((double)a.Width * a.Height, (double)b.Width * b.Height);
                    if (small > 0 && (ix * iy) / small >= minArea) Union(i, j);
                }
                else if (-ix <= maxGapFrac * Math.Min(a.Width, b.Width)) Union(i, j);
            }
        }

        var groups = new Dictionary<int, List<int>>();
        for (var i = 0; i < n; i++)
        {
            var root = Find(i);
            if (!groups.TryGetValue(root, out var list)) groups[root] = list = new List<int>();
            list.Add(i);
        }
        return groups.Values;
    }

    public static Rect RectFromDetection(Detection d, int width, int height)
    {
        var x1 = Math.Clamp((int)Math.Floor(Math.Min(d.X1, d.X2)), 0, Math.Max(0, width - 1));
        var y1 = Math.Clamp((int)Math.Floor(Math.Min(d.Y1, d.Y2)), 0, Math.Max(0, height - 1));
        var x2 = Math.Clamp((int)Math.Ceiling(Math.Max(d.X1, d.X2)), x1 + 1, width);
        var y2 = Math.Clamp((int)Math.Ceiling(Math.Max(d.Y1, d.Y2)), y1 + 1, height);
        return new Rect(x1, y1, Math.Max(1, x2 - x1), Math.Max(1, y2 - y1));
    }
}
