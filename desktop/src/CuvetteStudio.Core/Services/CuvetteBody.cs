using System.Runtime.InteropServices;
using OpenCvSharp;
using SD = System.Drawing;
using SD2 = System.Drawing.Drawing2D;
using SDI = System.Drawing.Imaging;

namespace CuvetteStudio.Core.Services;

/// <summary>One measured cuvette tube.</summary>
public sealed record BodyMeasure(SD.Rectangle Box, double Ratio, int TopGap,
    bool CutLeft, bool CutRight, bool CutTop, int Floor, double? AnchorX = null);

/// <summary>A measurement brought onto the batch geometry, ready to be drawn.</summary>
public sealed record BodyPlacement(SD.Rectangle Box, double Ratio, bool Estimated, string Mode);

/// <summary>Common geometry of a whole gradient strip: every tube the same size.</summary>
public sealed record BodyGeometry(double TargetWidth, double TargetHeight, int CellWidth,
    int CellHeight, int PadBottom, int PadTop, double MedianRatio);

/// <summary>
/// Whole-cuvette alignment.  Normalising on the liquid column left the glass body a
/// different size whenever the liquid filled it in a different proportion; measuring
/// by content density and drawing the whole crop painted the crop's dark margin into
/// every panel, so each cuvette sat inside a wide dark band and some tubes came out
/// narrower than others.
///
/// How this works now:
/// <list type="number">
/// <item><b>Width</b>: Otsu's threshold on the column brightness profile, then the two
/// glass walls are taken as the strongest enclosing <em>pair</em> of vertical edges.
/// A single snap onto "the nearest strong edge" was fooled by the sample's own border
/// when the liquid was much brighter than the glass; a pair that must also enclose the
/// brightest column stays on the glass.</item>
/// <item><b>Base</b>: the last row that still belongs to the body along the
/// column-mean profile.  Below it lies the stand plate, so every crop keeps a different
/// margin underneath -- anchoring on it puts all bases on one line.</item>
/// <item><b>Height</b>: the measured rim to the measured floor.  Nothing is invented
/// above the rim and nothing below the floor, so no empty band is drawn; the cell is
/// scaled to the batch size afterwards, which is what makes every tube identical.</item>
/// <item><b>Centre</b>: the sample's column centre, so a crop that kept extra margin on
/// one side cannot push the tube off the cell centre.</item>
/// <item><b>Drawing</b>: only the tube's own box is copied, resized to exactly
/// <see cref="BodyGeometry.TargetWidth"/> x <see cref="BodyGeometry.TargetHeight"/>,
/// and the stand pixels inside it are keyed out by brightness, so not one pixel of
/// crop margin reaches the figure.</item>
/// </list>
/// </summary>
public static class CuvetteBody
{
    /// <summary>Brightness above the sampled panel background that counts as cuvette.</summary>
    public const int BgMargin = 16;
    /// <summary>Minimum measured size as a fraction of the panel.</summary>
    public const double MinWidth = 0.15;
    public const double MinHeight = 0.25;
    /// <summary>Breathing space around the tube, as a fraction of its width / height.</summary>
    public const double PadX = 0.05;
    public const double PadTop = 0.025;
    /// <summary>A measured height differing from width x batch ratio by more than this only labels the panel.</summary>
    public const double RatioTolerance = 0.18;
    /// <summary>Largest vertical / horizontal correction applied to one panel.</summary>
    public const double StretchMax = 0.60;

    private const int WarmDefault = 40;
    private const int BrightDefault = 90;

    /// <summary>Median colour of a 2 % border frame -- the panel's own background.</summary>
    public static SD.Color SourceBackground(SD.Bitmap image)
    {
        if (image is null) return SD.Color.FromArgb(17, 24, 39);
        using var mat = GradientRenderer.ToBgrMat(image);
        if (mat.Empty()) return SD.Color.FromArgb(17, 24, 39);
        var px = BgrBytes(mat, out var w, out var h);
        if (w < 4 || h < 4) return SD.Color.FromArgb(17, 24, 39);
        var bw = Math.Max(2, (int)Math.Round(w * 0.02));
        var bh = Math.Max(2, (int)Math.Round(h * 0.02));
        var r = new List<int>(2 * bw * h + 2 * bh * w);
        var g = new List<int>(r.Capacity);
        var b = new List<int>(r.Capacity);
        void Add(int index)
        {
            b.Add(px[index * 3]);
            g.Add(px[index * 3 + 1]);
            r.Add(px[index * 3 + 2]);
        }
        for (var y = 0; y < bh; y++)
            for (var x = 0; x < w; x++) { Add(y * w + x); Add((h - 1 - y) * w + x); }
        for (var y = 0; y < h; y++)
            for (var x = 0; x < bw; x++) { Add(y * w + x); Add(y * w + (w - 1 - x)); }
        return SD.Color.FromArgb((int)Median(r), (int)Median(g), (int)Median(b));
    }

    /// <summary>Brightness of the panel's own background (max channel of its median colour).</summary>
    public static double BackgroundLevel(SD.Bitmap image)
    {
        var c = SourceBackground(image);
        return Math.Max(c.R, Math.Max(c.G, c.B));
    }

    /// <summary>
    /// Measure the cuvette tube: horizontal extent from the glass-wall pair, vertical
    /// extent from the content rows, plus the glass floor and the sample's centre.
    /// Returns <c>null</c> when the panel has no usable content.
    /// </summary>
    public static BodyMeasure? Measure(SD.Bitmap image, SD.Rectangle? liquid = null,
        int warm = WarmDefault, int bright = BrightDefault, string mode = "warm")
    {
        if (image is null) return null;
        using var mat = GradientRenderer.ToBgrMat(image);
        if (mat.Empty()) return null;
        var px = BgrBytes(mat, out var w, out var h);
        if (w < 5 || h < 5) return null;
        var count = w * h;

        var mx = new int[count];
        var mn = new int[count];
        for (var i = 0; i < count; i++)
        {
            var b = px[i * 3];
            var g = px[i * 3 + 1];
            var r = px[i * 3 + 2];
            mx[i] = Math.Max(r, Math.Max(g, b));
            mn[i] = Math.Min(r, Math.Min(g, b));
        }

        var bw = Math.Max(2, (int)Math.Round(w * 0.02));
        var bh = Math.Max(2, (int)Math.Round(h * 0.02));
        var border = new List<int>(2 * bw * h + 2 * bh * w);
        for (var y = 0; y < bh; y++)
            for (var x = 0; x < w; x++) { border.Add(mx[y * w + x]); border.Add(mx[(h - 1 - y) * w + x]); }
        for (var y = 0; y < h; y++)
            for (var x = 0; x < bw; x++) { border.Add(mx[y * w + x]); border.Add(mx[y * w + (w - 1 - x)]); }
        var bg = Median(border);

        var bandTop = (int)(h * 0.03);
        var bandBottom = Math.Max(bandTop + 1, (int)(h * 0.97));
        var profile = new double[w];
        var peak = 0.0;
        for (var x = 0; x < w; x++)
        {
            var sum = 0.0;
            for (var y = bandTop; y < bandBottom; y++) sum += mx[y * w + x];
            profile[x] = sum / (bandBottom - bandTop);
            if (profile[x] > peak) peak = profile[x];
        }
        if (peak <= 0) return null;

        var threshold = Otsu(profile);
        var runs = Runs(profile.Select(v => v > threshold).ToArray(), 6);
        if (runs.Count == 0) return null;
        var peakCol = Array.IndexOf(profile, peak);
        (int Start, int End)? run = null;
        foreach (var candidate in runs)
            if (candidate.Start <= peakCol && peakCol < candidate.End) { run = candidate; break; }
        run ??= runs.OrderByDescending(r => r.End - r.Start).First();
        var x1 = run.Value.Start;
        var x2 = run.Value.End;
        // Otsu splits the tube from the stand; when the liquid is much brighter than
        // the glass it can split the *walls* off as well, so grow over columns that
        // are still clearly brighter than the sampled background.
        var grow = bg + Math.Max(6.0, 0.15 * (peak - bg));
        while (x1 > 0 && profile[x1 - 1] > grow) x1--;
        while (x2 < w && profile[x2] > grow) x2++;

        var edges = VerticalEdges(mx, w, h);
        var pair = WallPair(edges, x1, x2, peakCol);
        if (pair is not null)
        {
            x1 = pair.Value.Left;
            x2 = pair.Value.Right;
        }
        else
        {
            var left = SnapEdge(edges, x1);
            var right = SnapEdge(edges, x2);
            if (right - left >= w * MinWidth) { x1 = left; x2 = right; }
        }

        var content = new bool[count];
        for (var i = 0; i < count; i++)
        {
            var isContent = mx[i] > bg + BgMargin;
            if (!isContent)
                isContent = mode == "saturated"
                    ? mx[i] - mn[i] > warm && mx[i] > bright
                    : px[i * 3 + 2] - px[i * 3] > warm && px[i * 3 + 2] > bright;
            content[i] = isContent;
        }

        var rows = new double[h];
        for (var y = 0; y < h; y++)
        {
            var c = 0;
            for (var x = x1; x < x2; x++) if (content[y * w + x]) c++;
            rows[y] = c;
        }
        var peakRow = rows.Length == 0 ? 0 : rows.Max();
        var y1 = 0;
        var y2 = h;
        if (peakRow >= 3)
        {
            var vruns = Runs(rows.Select(v => v > Math.Max(3.0, 0.08 * peakRow)).ToArray(), 6);
            if (vruns.Count > 0)
            {
                var v = vruns.OrderByDescending(r => r.End - r.Start).First();
                if (v.End - v.Start >= h * MinHeight)
                {
                    y1 = v.Start;
                    y2 = v.End;
                }
            }
        }
        if (x2 - x1 < w * MinWidth || y2 - y1 < h * MinHeight) return null;

        var columnMean = new double[h];
        for (var y = 0; y < h; y++)
        {
            var sum = 0.0;
            for (var x = x1; x < x2; x++) sum += mx[y * w + x];
            columnMean[y] = sum / Math.Max(1, x2 - x1);
        }
        var floor = FloorRow(columnMean, bg, y1, y2);
        if (floor < y1 + 2) floor = y2;

        // the sample's column centre: a crop carrying extra margin on one side moves
        // the box, never the liquid
        double? anchor = null;
        var need = Math.Max(3, (int)Math.Round((floor - y1) * 0.20));
        var counts = new int[Math.Max(1, x2 - x1)];
        for (var y = Math.Max(0, y1); y < Math.Max(1, floor); y++)
            for (var x = x1; x < x2; x++)
            {
                var i = y * w + x;
                var isSample = mode == "saturated"
                    ? mx[i] - mn[i] > warm && mx[i] > bg + 60
                    : px[i * 3 + 2] - px[i * 3] > warm && px[i * 3 + 2] > bg + 50;
                if (isSample) counts[x - x1]++;
            }
        var colourRuns = Runs(counts.Select(c => c >= need).ToArray(), 6);
        if (colourRuns.Count > 0)
        {
            var best = colourRuns.OrderByDescending(r => r.End - r.Start).First();
            if (best.End - best.Start >= (x2 - x1) * 0.35)
                anchor = x1 + (best.Start + best.End) / 2.0;
        }

        var box = new SD.Rectangle(x1, y1, x2 - x1, Math.Max(1, floor - y1));
        return new BodyMeasure(box, (floor - y1) / (double)Math.Max(1, x2 - x1), y1,
            x1 <= 1 && AnyContent(content, w, h, 0, Math.Min(2, w)),
            x2 >= w - 1 && AnyContent(content, w, h, Math.Max(0, w - 2), w),
            y1 <= Math.Max(1, (int)Math.Round(h * 0.01)),
            floor, anchor);
    }

    /// <summary>Backwards-compatible wrapper: just the measured box.</summary>
    public static SD.Rectangle? Box(SD.Bitmap image, SD.Rectangle? liquid = null,
        int warm = WarmDefault, int bright = BrightDefault, string mode = "warm")
        => Measure(image, liquid, warm, bright, mode)?.Box;

    /// <summary>Batch-median height / width of the tube, ignoring clipped panels.</summary>
    public static double ReferenceRatio(IEnumerable<BodyMeasure?> measures)
    {
        var all = measures.Where(m => m is not null).Select(m => m!).ToList();
        var clean = all.Where(m => !m.CutLeft && !m.CutRight).Select(m => m.Ratio).ToList();
        if (clean.Count == 0) clean = all.Select(m => m.Ratio).ToList();
        var mid = Median(clean);
        return mid > 0 ? mid : 3.6;
    }

    /// <summary>
    /// Bring one measurement to the batch geometry.  The box keeps the measured width,
    /// the measured floor and the sample's centre; nothing is invented above the rim
    /// and nothing below the floor, so no empty band is drawn over the glass.  A clipped
    /// tube keeps a trustworthy height but not a trustworthy width, so its width comes
    /// from the batch ratio instead.
    /// </summary>
    public static BodyPlacement Resolve(BodyMeasure? measure, double ratioRef, SD.Size size)
    {
        if (measure is null)
            return new BodyPlacement(new SD.Rectangle(0, 0, size.Width, size.Height), ratioRef, true, "padded");
        var box = measure.Box;
        var ratio = ratioRef > 0 ? ratioRef : 3.6;
        var floor = measure.Floor > 0 ? Math.Min(measure.Floor, size.Height) : box.Bottom;
        var clipped = measure.CutLeft || measure.CutRight;
        var want = (double)box.Width;
        var estimated = clipped;
        if (clipped)
        {
            want = Math.Max(1.0, (floor - box.Top) / ratio);
        }
        var centre = measure.AnchorX ?? (box.Left + box.Width / 2.0);
        var left = (int)Math.Round(centre - want / 2.0);
        var right = (int)Math.Round(centre + want / 2.0);
        if (left < 0) { right -= left; left = 0; }
        if (right > size.Width) { left -= right - size.Width; right = size.Width; left = Math.Max(0, left); }
        // never invent space above the tube and never cut its rim
        var top = Math.Min(box.Top, Math.Max(0, floor - 1));
        var placed = new SD.Rectangle(left, top, Math.Max(1, right - left), Math.Max(1, floor - top));
        var placedRatio = placed.Height / (double)Math.Max(1, placed.Width);
        var expected = placed.Width * ratio;
        var delta = expected > 0 ? (box.Height - expected) / expected : 0.0;
        var mode = delta > RatioTolerance ? "cropped" : delta < -RatioTolerance ? "padded" : "exact";
        return new BodyPlacement(placed, placedRatio, estimated, mode);
    }

    /// <summary>
    /// One geometry for the whole strip.  The <b>median</b> ratio sets the cell aspect:
    /// a single bad measurement used to widen every cell, which is what produced the
    /// dark bands on both sides of each cuvette.
    /// </summary>
    public static BodyGeometry PlanGeometry(IReadOnlyList<double> ratios, int cellHeight)
    {
        var values = ratios.Where(a => a > 0).ToList();
        var median = values.Count == 0 ? 3.6 : Median(values);
        if (median <= 0) median = 3.6;
        var padBottom = Math.Max(4, (int)Math.Round(cellHeight * 0.02));
        var padTop = Math.Max(4, (int)Math.Round(cellHeight * PadTop));
        var targetH = Math.Max(1, cellHeight - padBottom - padTop);
        var targetW = Math.Max(1.0, targetH / median);
        var padX = Math.Max(5, (int)Math.Round(targetW * PadX));
        var cellW = Math.Max(1, (int)Math.Round(targetW) + 2 * padX);
        return new BodyGeometry(targetW, targetH, cellW, cellHeight, padBottom, padTop, median);
    }

    /// <summary>
    /// One cell holding the tube and nothing else.  Only the tube's own box is copied
    /// and resized to exactly <see cref="BodyGeometry.TargetWidth"/> x
    /// <see cref="BodyGeometry.TargetHeight"/>, so every panel holds the same body; the
    /// stand pixels the box still carries are keyed out by brightness so no dark frame
    /// surrounds the glass on a differently coloured background.
    /// </summary>
    public static (SD.Bitmap Cell, double Distortion) BodyCell(SD.Bitmap image, SD.Rectangle box,
        BodyGeometry geometry, SD.Color cellBackground, int? surface = null,
        double? surfaceRef = null, IDictionary<string, double>? info = null)
    {
        var bw = Math.Max(1.0, box.Width);
        var bh = Math.Max(1.0, box.Height);
        var sx = geometry.TargetWidth / bw;
        var sy = geometry.TargetHeight / bh;
        if (sx > 0 && sy > 0)
        {
            var factor = sy / sx;
            if (factor > 1.0 + StretchMax) sy = sx * (1.0 + StretchMax);
            else if (factor < 1.0 - StretchMax) sy = sx * (1.0 - StretchMax);
        }
        sx = Math.Max(sx, 1e-6);
        sy = Math.Max(sy, 1e-6);

        var drawW = Math.Max(1, (int)Math.Round(geometry.TargetWidth));
        var drawH = Math.Max(1, (int)Math.Round(bh * sy));
        var cell = new SD.Bitmap(geometry.CellWidth, geometry.CellHeight, SDI.PixelFormat.Format32bppArgb);
        using (var g = SD.Graphics.FromImage(cell))
        {
            g.Clear(cellBackground);
            g.InterpolationMode = SD2.InterpolationMode.HighQualityBicubic;
            g.PixelOffsetMode = SD2.PixelOffsetMode.HighQuality;
            var keyed = KeyedRegion(image, box, drawW, drawH, BackgroundLevel(image), cellBackground);
            if (keyed is not null && surface is not null && surfaceRef is not null && surfaceRef > 0)
            {
                // the base and the rim are fixed by the box; the surface is what still
                // differs from panel to panel, so it is moved onto the batch line here
                var surfaceScaled = (surface.Value - box.Top) * (drawH / bh);
                var want = surfaceRef.Value * drawH;
                if (surfaceScaled >= 1.0 && surfaceScaled <= drawH - 2.0)
                {
                    var moved = Math.Clamp(want - surfaceScaled, -drawH * 0.12, drawH * 0.12);
                    if (Math.Abs(moved) > 1.0)
                    {
                        keyed = WarpSurface(keyed, surfaceScaled, surfaceScaled + moved,
                            Math.Max(4.0, drawH * 0.12));
                        if (info is not null) info["surface_shift"] = moved / drawH;
                    }
                }
            }
            if (keyed is not null)
            {
                var left = (int)Math.Round((geometry.CellWidth - drawW) / 2.0);
                var top = geometry.CellHeight - geometry.PadBottom - drawH;
                g.DrawImage(keyed, left, top, drawW, drawH);
                keyed.Dispose();
            }
        }
        var distortion = Math.Abs(sy / sx - 1.0);
        return (cell, distortion);
    }

    /// <summary>
    /// Row where the liquid starts inside <paramref name="box"/> (source pixels).
    /// A strip is read along two lines -- the base and the liquid surface; the base
    /// comes from the measured floor, the surface from the one step between dark air
    /// and bright liquid on the box's inner columns.  Returns <c>null</c> when there
    /// is no honest step (empty tube, dark liquid, or a crop holding only liquid).
    /// </summary>
    public static int? SurfaceRow(SD.Bitmap image, SD.Rectangle box)
    {
        if (image is null) return null;
        var x1 = Math.Max(0, box.Left);
        var y1 = Math.Max(0, box.Top);
        var x2 = Math.Min(image.Width, box.Right);
        var y2 = Math.Min(image.Height, box.Bottom);
        if (x2 - x1 < 8 || y2 - y1 < 16) return null;
        using var mat = GradientRenderer.ToBgrMat(image);
        if (mat.Empty()) return null;
        var px = BgrBytes(mat, out var w, out var h);
        var inset = Math.Max(2, (int)Math.Round((x2 - x1) * 0.22));
        var fromX = x1 + inset;
        var toX = x2 - inset;
        if (toX <= fromX) return null;
        var rows = y2 - y1;
        var prof = new double[rows];
        var sorted = new List<double>(rows * Math.Max(1, toX - fromX));
        for (var y = 0; y < rows; y++)
        {
            var sum = 0.0;
            for (var x = fromX; x < toX; x++)
            {
                var i = ((y1 + y) * w + x) * 3;
                var b = px[i]; var g = px[i + 1]; var r = px[i + 2];
                var v = Math.Max(r, Math.Max(g, b));
                sum += v;
                sorted.Add(v);
            }
            prof[y] = sum / (toX - fromX);
        }
        // moving average: a single bright meniscus row must not be read as the step
        var k = Math.Max(2, (int)Math.Round(rows * 0.02));
        var smooth = new double[rows];
        for (var y = 0; y < rows; y++)
        {
            var from = Math.Max(0, y - k);
            var to = Math.Min(rows, y + k);
            var acc = 0.0;
            for (var j = from; j < to; j++) acc += prof[j];
            smooth[y] = acc / (to - from);
        }
        var lo = Math.Max(2, (int)Math.Round(rows * 0.08));
        var hi = Math.Min(rows - 3, (int)Math.Round(rows * 0.94));
        var bestY = -1;
        var bestV = 0.0;
        for (var y = lo; y < hi; y++)
        {
            var v = smooth[Math.Min(rows - 1, y + k)] - smooth[y];
            if (v > bestV) { bestV = v; bestY = y; }
        }
        if (bestY < 0) return null;
        sorted.Sort();
        var p10 = sorted[(int)Math.Floor((sorted.Count - 1) * 0.10)];
        var p90 = sorted[(int)Math.Floor((sorted.Count - 1) * 0.90)];
        var span = p90 - p10;
        if (span <= 0 || bestV < 0.18 * span) return null;
        return y1 + bestY;
    }

    /// <summary>
    /// Move the liquid surface of an already scaled panel to <paramref name="wantRow"/>
    /// by a piecewise vertical resample: air above the surface and liquid below it are
    /// each remapped linearly, so the rim and the base keep their rows while the surface
    /// lands on the batch line.  Only the layout moves -- no colour changes, no liquid
    /// added or removed -- and the shift is capped at <paramref name="maxShift"/> so one
    /// odd panel cannot visibly stretch the glass.
    /// </summary>
    public static SD.Bitmap WarpSurface(SD.Bitmap region, double surfaceRow, double wantRow, double maxShift)
    {
        var h = region.Height;
        var w = region.Width;
        if (h < 8 || w < 2) return region;
        var s = surfaceRow;
        var t = wantRow;
        var shift = t - s;
        if (Math.Abs(shift) < 1.0) return region;
        if (Math.Abs(shift) > maxShift) { shift = shift > 0 ? maxShift : -maxShift; t = s + shift; }
        if (s < 1.0 || s > h - 2.0 || t < 1.0 || t > h - 2.0) return region;

        var src = new SD.Bitmap(w, h, SDI.PixelFormat.Format32bppArgb);
        var bounds = new SD.Rectangle(0, 0, w, h);
        var from = region.LockBits(bounds, SDI.ImageLockMode.ReadOnly, SDI.PixelFormat.Format32bppArgb);
        var to = src.LockBits(bounds, SDI.ImageLockMode.WriteOnly, SDI.PixelFormat.Format32bppArgb);
        try
        {
            var stride = Math.Abs(from.Stride);
            var srcBytes = new byte[stride * h];
            var dstBytes = new byte[stride * h];
            Marshal.Copy(from.Scan0, srcBytes, 0, srcBytes.Length);
            var rows = new double[h];
            for (var y = 0; y < h; y++)
            {
                if (y <= t) rows[y] = t <= 0 ? 0 : y * s / t;
                else rows[y] = h - 1 <= t ? s : s + (y - t) * (h - 1 - s) / (h - 1 - t);
            }
            var strideTo = Math.Abs(to.Stride);
            for (var y = 0; y < h; y++)
            {
                var yy = Math.Clamp(rows[y], 0, h - 1);
                var lo = (int)Math.Floor(yy);
                var hiRow = Math.Min(lo + 1, h - 1);
                var frac = yy - lo;
                var loOff = lo * stride;
                var hiOff = hiRow * stride;
                var dstOff = y * strideTo;
                for (var x = 0; x < w * 4; x++)
                {
                    var a = srcBytes[loOff + x];
                    var b = srcBytes[hiOff + x];
                    dstBytes[dstOff + x] = (byte)Math.Clamp((int)Math.Round(a * (1 - frac) + b * frac), 0, 255);
                }
            }
            Marshal.Copy(dstBytes, 0, to.Scan0, dstBytes.Length);
        }
        finally
        {
            region.UnlockBits(from);
            src.UnlockBits(to);
        }
        region.Dispose();
        return src;
    }

    /// <summary>
    /// Crop the tube's box, scale it to the drawn size and give it an alpha channel:
    /// the stand ring around the glass becomes transparent, the inside of the glass
    /// stays opaque (its dark interior and faint rim belong to the object, not to the
    /// background), and a small blur keeps the border soft.
    /// </summary>
    private static SD.Bitmap? KeyedRegion(SD.Bitmap image, SD.Rectangle box, int drawW, int drawH,
        double bgLevel, SD.Color fill)
    {
        if (box.Width < 2 || box.Height < 2) return null;
        var crop = new SD.Bitmap(box.Width, box.Height, SDI.PixelFormat.Format32bppArgb);
        using (var g = SD.Graphics.FromImage(crop))
        {
            g.Clear(fill);
            var src = SD.Rectangle.Intersect(box, new SD.Rectangle(0, 0, image.Width, image.Height));
            if (src.Width <= 0 || src.Height <= 0) { crop.Dispose(); return null; }
            g.InterpolationMode = SD2.InterpolationMode.NearestNeighbor;
            g.DrawImage(image, new SD.Rectangle(0, 0, src.Width, src.Height), src, SD.GraphicsUnit.Pixel);
        }

        var scaled = new SD.Bitmap(drawW, drawH, SDI.PixelFormat.Format32bppArgb);
        using (var g = SD.Graphics.FromImage(scaled))
        {
            g.Clear(fill);
            g.InterpolationMode = SD2.InterpolationMode.HighQualityBicubic;
            g.PixelOffsetMode = SD2.PixelOffsetMode.HighQuality;
            g.DrawImage(crop, new SD.Rectangle(0, 0, drawW, drawH));
        }
        crop.Dispose();

        var rect = new SD.Rectangle(0, 0, drawW, drawH);
        var data = scaled.LockBits(rect, SDI.ImageLockMode.ReadWrite, SDI.PixelFormat.Format32bppArgb);
        try
        {
            var stride = data.Stride;
            var bytes = new byte[stride * drawH];
            Marshal.Copy(data.Scan0, bytes, 0, bytes.Length);
            var mx = new byte[drawW * drawH];
            var hi = 0;
            for (var y = 0; y < drawH; y++)
                for (var x = 0; x < drawW; x++)
                {
                    var i = y * stride + x * 4;
                    var m = Math.Max(bytes[i + 2], Math.Max(bytes[i + 1], bytes[i]));
                    mx[y * drawW + x] = m;
                    if (m > hi) hi = m;
                }
            var span = Math.Max(14.0, 0.30 * (hi - bgLevel));
            var alpha = new double[drawW * drawH];
            for (var i = 0; i < alpha.Length; i++)
                alpha[i] = Math.Clamp((mx[i] - bgLevel - 4.0) / span, 0.0, 1.0);
            var edgeX = Math.Max(2, (int)Math.Round(drawW * 0.06));
            var edgeY = Math.Max(2, (int)Math.Round(drawH * 0.02));
            for (var y = edgeY; y < drawH - 1; y++)
                for (var x = edgeX; x < drawW - edgeX; x++)
                    alpha[y * drawW + x] = 1.0;
            BlurAlpha(alpha, drawW, drawH);
            for (var y = 0; y < drawH; y++)
                for (var x = 0; x < drawW; x++)
                    bytes[y * stride + x * 4 + 3] = (byte)Math.Round(alpha[y * drawW + x] * 255.0);
            Marshal.Copy(bytes, 0, data.Scan0, bytes.Length);
        }
        finally
        {
            scaled.UnlockBits(data);
        }
        return scaled;
    }

    /// <summary>Separable 3x3 box blur on a float alpha mask.</summary>
    private static void BlurAlpha(double[] alpha, int w, int h)
    {
        var tmp = new double[alpha.Length];
        for (var y = 0; y < h; y++)
            for (var x = 0; x < w; x++)
            {
                var x0 = Math.Max(0, x - 1);
                var x1 = Math.Min(w - 1, x + 1);
                var i = y * w;
                tmp[i + x] = (alpha[i + x0] + alpha[i + x] + alpha[i + x1]) / 3.0;
            }
        for (var y = 0; y < h; y++)
            for (var x = 0; x < w; x++)
            {
                var y0 = Math.Max(0, y - 1);
                var y1 = Math.Min(h - 1, y + 1);
                alpha[y * w + x] = (tmp[y0 * w + x] + tmp[y * w + x] + tmp[y1 * w + x]) / 3.0;
            }
    }

    private static double[] VerticalEdges(int[] mx, int w, int h)
    {
        var y0 = Math.Max(2, (int)(h * 0.04));
        var y1 = Math.Max(y0 + 8, (int)(h * 0.84));
        var edge = new double[w];
        for (var x = 0; x < w; x++)
        {
            var xa = Math.Max(0, x - 1);
            var xb = Math.Min(w - 1, x + 1);
            var sum = 0.0;
            for (var y = y0; y < y1; y++)
            {
                var row = y * w;
                var sa = mx[row + xa];
                var sc = mx[row + x];
                var sb = mx[row + xb];
                var smoothA = (sa + 2.0 * sc + sb) / 4.0;
                var smoothB = x + 1 < w
                    ? (sc + 2.0 * mx[row + x + 1] + (x + 2 < w ? mx[row + x + 2] : mx[row + x + 1])) / 4.0
                    : smoothA;
                sum += Math.Abs(smoothB - smoothA);
            }
            edge[x] = sum / Math.Max(1, y1 - y0);
        }
        return edge;
    }

    private static (int Left, int Right)? WallPair(double[] edge, int x1, int x2, int peakCol)
    {
        if (edge.Length < 8) return null;
        var width = edge.Length;
        var rough = Math.Max(1, x2 - x1);
        var top = edge.Max();
        if (top <= 0) return null;
        var floor = 0.12 * top;
        var peaks = new List<int>();
        for (var x = 3; x < width - 3; x++)
            if (edge[x] >= edge[x - 1] && edge[x] >= edge[x + 1] && edge[x] >= floor)
                peaks.Add(x);
        if (peaks.Count < 2) return null;
        var bestScore = 0.0;
        int? bestLeft = null;
        int? bestRight = null;
        foreach (var left in peaks)
        {
            if (left >= peakCol) continue;
            foreach (var right in peaks)
            {
                if (right <= peakCol) continue;
                var want = right - left;
                if (want < 0.55 * rough || want > 1.10 * rough) continue;
                var score = edge[left] + edge[right];
                if (bestLeft is null || score > bestScore)
                {
                    bestScore = score;
                    bestLeft = left;
                    bestRight = right;
                }
            }
        }
        if (bestLeft is null || bestRight is null) return null;
        return (bestLeft.Value, bestRight.Value);
    }

    private static int SnapEdge(double[] edge, int x, int limit = 8)
    {
        if (edge.Length == 0) return x;
        var a = Math.Max(0, x - limit);
        var b = Math.Min(edge.Length, x + limit + 1);
        if (b - a < 3) return x;
        var peak = 0.0;
        var mean = 0.0;
        var best = a;
        for (var i = a; i < b; i++)
        {
            mean += edge[i];
            if (edge[i] > peak) { peak = edge[i]; best = i; }
        }
        mean /= b - a;
        if (peak <= 0 || peak < 1.6 * mean) return x;
        return best;
    }

    private static int FloorRow(double[] prof, double bg, int top, int bottom)
    {
        top = Math.Max(0, top);
        bottom = Math.Min(prof.Length, bottom);
        if (bottom - top < 8) return bottom;
        var span = bottom - top;
        var body = Median(Slice(prof, top + span * 2 / 5, top + span * 3 / 5));
        if (body <= bg) return bottom;
        var cut = bg + 0.45 * (body - bg);
        var last = -1;
        for (var y = top; y < bottom; y++)
            if (prof[y] > cut) last = y;
        return last < 0 ? bottom : last + 1;
    }

    private static List<double> Slice(double[] values, int from, int to)
    {
        from = Math.Max(0, from);
        to = Math.Min(values.Length, Math.Max(from, to));
        var list = new List<double>(to - from);
        for (var i = from; i < to; i++) list.Add(values[i]);
        return list;
    }

    private static bool AnyContent(bool[] content, int w, int h, int fromX, int toX)
    {
        for (var x = fromX; x < toX; x++)
            for (var y = 0; y < h; y++)
                if (content[y * w + x]) return true;
        return false;
    }

    /// <summary>Otsu's threshold of a 1-D profile (64 bins).</summary>
    private static double Otsu(IReadOnlyList<double> values)
    {
        var lo = values.Min();
        var hi = values.Max();
        if (hi - lo < 1e-6) return hi;
        const int bins = 64;
        var hist = new int[bins];
        var step = (hi - lo) / bins;
        foreach (var v in values)
        {
            var index = (int)((v - lo) / step);
            if (index >= bins) index = bins - 1;
            hist[index]++;
        }
        var total = values.Count;
        var sumAll = 0.0;
        for (var i = 0; i < bins; i++) sumAll += hist[i] * (lo + (i + 0.5) * step);
        var w0 = 0.0;
        var sum0 = 0.0;
        var best = -1.0;
        var bestT = lo;
        for (var i = 0; i < bins; i++)
        {
            w0 += hist[i];
            if (w0 <= 0) continue;
            var w1 = total - w0;
            if (w1 <= 0) break;
            sum0 += hist[i] * (lo + (i + 0.5) * step);
            var m0 = sum0 / w0;
            var m1 = (sumAll - sum0) / w1;
            var between = w0 * w1 * (m0 - m1) * (m0 - m1);
            if (between > best) { best = between; bestT = lo + (i + 1) * step; }
        }
        return bestT;
    }

    private static byte[] BgrBytes(Mat mat, out int width, out int height)
    {
        width = mat.Width;
        height = mat.Height;
        var bytes = new byte[width * height * 3];
        if (mat.IsContinuous())
        {
            Marshal.Copy(mat.Data, bytes, 0, bytes.Length);
        }
        else
        {
            for (var y = 0; y < height; y++)
                Marshal.Copy(mat.Ptr(y), bytes, y * width * 3, width * 3);
        }
        return bytes;
    }

    private static List<(int Start, int End)> Runs(IReadOnlyList<bool> mask, int maxGap = 6)
    {
        var runs = new List<(int Start, int End)>();
        int? start = null;
        var last = 0;
        var gap = 0;
        for (var i = 0; i < mask.Count; i++)
        {
            if (mask[i])
            {
                start ??= i;
                last = i;
                gap = 0;
            }
            else if (start is not null)
            {
                gap++;
                if (gap > maxGap)
                {
                    runs.Add((start.Value, last + 1));
                    start = null;
                    gap = 0;
                }
            }
        }
        if (start is not null) runs.Add((start.Value, last + 1));
        return runs;
    }

    private static double Median(IReadOnlyList<int> values)
    {
        if (values.Count == 0) return 0;
        var a = values.OrderBy(v => v).ToArray();
        return a.Length % 2 == 1 ? a[a.Length / 2] : (a[a.Length / 2 - 1] + a[a.Length / 2]) / 2.0;
    }

    private static double Median(IReadOnlyList<double> values)
    {
        if (values.Count == 0) return 0;
        var a = values.OrderBy(v => v).ToArray();
        return a.Length % 2 == 1 ? a[a.Length / 2] : (a[a.Length / 2 - 1] + a[a.Length / 2]) / 2.0;
    }
}
