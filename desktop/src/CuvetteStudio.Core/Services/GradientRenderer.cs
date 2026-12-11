using CuvetteStudio.Core.Models;
using OpenCvSharp;
using SD = System.Drawing;
using SD2 = System.Drawing.Drawing2D;
using SDI = System.Drawing.Imaging;
using SDT = System.Drawing.Text;

namespace CuvetteStudio.Core.Services;

/// <summary>
/// Gradient renderer.  <c>Align = "cuvette"</c> (the default) normalises the whole glass
/// body of every cuvette -- same width, same height, one bottom line -- via
/// <see cref="CuvetteBody"/>; <c>"liquid"</c> keeps the older liquid-column alignment.
/// </summary>
public sealed class GradientRenderer
{
    public const double ContentRatioCap = 1.2;
    public const int LiquidWarm = 40;
    public const int LiquidBright = 90;

    private sealed record Panel(SD.Bitmap Image, string Label, double Concentration, SD.Rectangle? Box,
        BodyMeasure? Measure = null, BodyPlacement? Placement = null);
    private sealed record Cell(SD.Bitmap Image, string Label);

    public GradientResult Render(IReadOnlyList<GradientItem> sourceItems, string outputPath,
        GradientOptions? options = null, int maxWidth = 0, CancellationToken ct = default)
    {
        options ??= new GradientOptions();
        var items = sourceItems.Where(i => File.Exists(i.ImagePath)).OrderBy(i => i.Concentration).ToList();
        if (items.Count < 2 || items.Select(i => i.Concentration).Distinct().Count() < 2)
            throw new InvalidOperationException("至少需要 2 个不同浓度的有效比色皿图片");
        var scale = Math.Clamp(options.Scale, 1, 4);
        var cellHeight = 400 * scale;
        var pad = 24 * scale;
        var gap = Math.Max(0, options.Gap) * scale;
        var panels = new List<Panel>();
        var cells = new List<Cell>();
        try
        {
        foreach (var item in items)
        {
            ct.ThrowIfCancellationRequested();
            var bitmap = LoadBitmap(item.ImagePath);
            if (item.Rotate != 0)
            {
                var rotated = Rotate(bitmap, item.Rotate);
                bitmap.Dispose();
                bitmap = rotated;
            }
            SD.Rectangle? box = null;
            BodyMeasure? measure = null;
            if (options.Align == "cuvette")
            {
                var liquid = FindLiquid(bitmap, options.LiquidMode);
                measure = CuvetteBody.Measure(bitmap, liquid, LiquidWarm, LiquidBright, options.LiquidMode);
                box = measure?.Box;
            }
            else if (options.Align == "liquid")
            {
                box = FindLiquid(bitmap, options.LiquidMode);
            }
            panels.Add(new Panel(bitmap, item.Label, item.Concentration, box, measure));
        }

        var background = options.Background == "white" ? SD.Color.FromArgb(250, 250, 250) : SD.Color.FromArgb(17, 24, 39);
        var foreground = options.Background == "white" ? SD.Color.FromArgb(17, 24, 39) : SD.Color.White;
        var cellWidth = 0;
        var aligned = 0;
        var fallback = 0;
        var bodyCropped = 0;
        var bodyPadded = 0;
        var bodyStretched = 0;
        var surfaceAligned = 0;
        var surfaceShiftMax = 0.0;
        if (options.Align == "cuvette")
        {
            // one physical invariant: the same cuvette appears in every panel of a
            // batch, so its height / width ratio is a property of the batch
            var ratioRef = CuvetteBody.ReferenceRatio(panels.Select(p => p.Measure));
            if (ratioRef <= 0) ratioRef = 3.6;
            var placements = new List<BodyPlacement>(panels.Count);
            for (var i = 0; i < panels.Count; i++)
            {
                var panel = panels[i];
                var placement = CuvetteBody.Resolve(panel.Measure, ratioRef, panel.Image.Size);
                placements.Add(placement);
                panels[i] = panel with { Placement = placement, Box = placement.Box };
                if (panel.Measure is null) fallback++;
                else aligned++;
            }
            var geometry = CuvetteBody.PlanGeometry(placements.Select(p => p.Ratio).ToList(), cellHeight);
            cellWidth = geometry.CellWidth;

            // Liquid level: each video was filled a little differently, and a reader
            // compares the surface line as much as the base line.  Measure every
            // surface inside its resolved box, then put them on the batch median by a
            // small vertical remap inside the tube (colours and the glass stay as
            // photographed).
            var surfaces = new int?[panels.Count];
            var surfaceRatios = new List<double>();
            for (var i = 0; i < panels.Count; i++)
            {
                var s = CuvetteBody.SurfaceRow(panels[i].Image, placements[i].Box);
                surfaces[i] = s;
                if (s is not null)
                {
                    var h = Math.Max(1, placements[i].Box.Height);
                    surfaceRatios.Add((s.Value - placements[i].Box.Top) / (double)h);
                }
            }
            var surfaceRef = options.SurfaceAlign && surfaceRatios.Count > 0
                ? Math.Clamp(Median(surfaceRatios), 0.10, 0.90)
                : 0.0;

            for (var i = 0; i < panels.Count; i++)
            {
                ct.ThrowIfCancellationRequested();
                var panel = panels[i];
                var info = new Dictionary<string, double>();
                var (cell, distortion) = CuvetteBody.BodyCell(panel.Image, placements[i].Box, geometry, background,
                    surfaces[i], surfaceRef > 0 ? surfaceRef : null, info);
                var shift = Math.Abs(info.TryGetValue("surface_shift", out var v) ? v : 0.0);
                if (shift > 0.002) surfaceAligned++;
                surfaceShiftMax = Math.Max(surfaceShiftMax, shift);
                switch (placements[i].Mode)
                {
                    case "cropped": bodyCropped++; break;
                    case "padded": bodyPadded++; break;
                }
                if (distortion > 0.01) bodyStretched++;
                cells.Add(new Cell(cell, panel.Label));
            }
        }
        else if (options.Align == "liquid")
        {
            var ratios = panels.Select(p =>
            {
                if (p.Box.HasValue) { aligned++; return p.Image.Height / (double)Math.Max(1, p.Box.Value.Width); }
                fallback++;
                return p.Image.Height / (double)p.Image.Width;
            }).ToArray();
            var ratioRef = Math.Min(ratios.Max(), Median(ratios) * ContentRatioCap);
            var targetWidth = cellHeight * 0.95 / Math.Max(1e-6, ratioRef);
            var padBottom = Math.Max(4, (int)Math.Round(cellHeight * 0.02));
            var padX = Math.Max(8, (int)Math.Round(targetWidth * 0.14));
            cellWidth = Math.Max(1, (int)Math.Round(targetWidth) + 2 * padX);
            foreach (var panel in panels)
            {
                ct.ThrowIfCancellationRequested();
                cells.Add(new Cell(ContentCell(panel.Image, panel.Box, targetWidth, cellWidth, cellHeight, padBottom, background), panel.Label));
            }
        }
        else if (options.Align == "fit" || options.Align == "fill")
        {
            var aspect = Math.Clamp(Median(panels.Select(p => p.Image.Width / (double)p.Image.Height).ToArray()), 0.2, 1.0);
            cellWidth = Math.Max(1, (int)Math.Round(cellHeight * aspect));
            foreach (var panel in panels)
                cells.Add(new Cell(GeometryCell(panel.Image, cellWidth, cellHeight, background, options.Align == "fill"), panel.Label));
        }
        else
        {
            foreach (var panel in panels)
            {
                var w = Math.Max(1, (int)Math.Round(cellHeight * panel.Image.Width / (double)panel.Image.Height));
                var resized = new SD.Bitmap(panel.Image, w, cellHeight);
                cells.Add(new Cell(resized, panel.Label));
            }
        }

        var fontSize = Math.Max(8, options.FontSize) * scale;
        var labelHeight = options.LabelPosition is "below" or "above" ? (int)(fontSize * 1.9) : 0;
        var totalWidth = pad * 2 + cells.Sum(c => c.Image.Width) + gap * (cells.Count - 1);
        var totalHeight = pad * 2 + cellHeight + labelHeight;
        if (totalWidth > 30000 || totalHeight > 10000)
            throw new InvalidOperationException("导出图尺寸过大，请减少视频数量或降低导出清晰度");
        using var canvas = new SD.Bitmap(totalWidth, totalHeight, SDI.PixelFormat.Format24bppRgb);
        using (var graphics = SD.Graphics.FromImage(canvas))
        {
            graphics.Clear(background);
            graphics.InterpolationMode = SD2.InterpolationMode.HighQualityBicubic;
            graphics.SmoothingMode = SD2.SmoothingMode.HighQuality;
            graphics.TextRenderingHint = SDT.TextRenderingHint.AntiAliasGridFit;
            var needsCjk = cells.Any(c => c.Label.Any(ch => ch >= 0x2E80));
            using var font = CreateFont(fontSize, needsCjk);
            using var brush = new SD.SolidBrush(foreground);
            var x = pad;
            foreach (var cell in cells)
            {
                ct.ThrowIfCancellationRequested();
                var y = options.LabelPosition == "above" ? pad + labelHeight : pad;
                graphics.DrawImage(cell.Image, x, y, cell.Image.Width, cell.Image.Height);
                var textWidth = graphics.MeasureString(cell.Label, font).Width;
                var tx = x + (cell.Image.Width - textWidth) / 2;
                var ty = options.LabelPosition switch
                {
                    "above" => pad + (labelHeight - font.Height) / 2f,
                    "middle" => pad + (cellHeight - font.Height) / 2f,
                    _ => pad + cellHeight + (labelHeight - font.Height) / 2f
                };
                if (options.LabelPosition == "middle")
                {
                    using var shade = new SD.SolidBrush(SD.Color.FromArgb(170, 0, 0, 0));
                    graphics.FillRectangle(shade, tx - 8, ty - 3, textWidth + 16, font.Height + 6);
                }
                graphics.DrawString(cell.Label, font, brush, tx, ty);
                x += cell.Image.Width + gap;
            }
        }

        ct.ThrowIfCancellationRequested();
        SD.Bitmap final = canvas;
        if (maxWidth > 0 && canvas.Width > maxWidth)
        {
            final = new SD.Bitmap(canvas, maxWidth, Math.Max(1, (int)Math.Round(canvas.Height * maxWidth / (double)canvas.Width)));
        }
        var resultWidth = final.Width;
        var resultHeight = final.Height;
        var temp = outputPath + ".tmp.png";
        try
        {
            Directory.CreateDirectory(Path.GetDirectoryName(Path.GetFullPath(outputPath))!);
            final.Save(temp, SDI.ImageFormat.Png);
            File.Move(temp, outputPath, true);
        }
        finally
        {
            try { if (File.Exists(temp)) File.Delete(temp); } catch { }
            if (!ReferenceEquals(final, canvas)) final.Dispose();
        }
        return new GradientResult(outputPath, resultWidth, resultHeight, aligned, fallback,
            options.Align == "cuvette" ? aligned : 0, bodyCropped, bodyPadded, bodyStretched,
            options.Align == "cuvette" ? surfaceAligned : 0, surfaceShiftMax);
        }
        finally
        {
            foreach (var cell in cells) cell.Image.Dispose();
            foreach (var panel in panels) panel.Image.Dispose();
        }
    }

    public GradientResult Preview(IReadOnlyList<GradientItem> items, GradientOptions options, int maxWidth = 1400,
        CancellationToken ct = default)
    {
        var temp = Path.Combine(Path.GetTempPath(), "CuvetteStudio", "preview-" + Guid.NewGuid().ToString("N") + ".png");
        return Render(items, temp, options.withScale(1), maxWidth, ct);
    }

    public static SD.Rectangle? FindLiquid(SD.Bitmap bitmap, string mode)
    {
        using var mat = ToBgrMat(bitmap);
        if (mat.Empty()) return null;
        using var mask = OrientationService.LiquidMask(mat, mode, LiquidWarm, LiquidBright);
        mask.GetArray<byte>(out var pixels);
        var w = mat.Width;
        var h = mat.Height;
        var rows = new int[h];
        for (var y = 0; y < h; y++)
        {
            var count = 0;
            for (var x = 0; x < w; x++) if (pixels[y * w + x] != 0) count++;
            rows[y] = count;
        }
        var peak = rows.Max();
        if (peak < w * 0.2) return null;
        var yr = LongestRun(rows.Select(v => (double)v).ToArray(), peak * 0.35);
        if (yr is null) return null;
        var (y1, y2) = yr.Value;
        if (mode == "saturated")
        {
            var width = rows.Skip(y1).Take(y2 - y1).ToArray();
            var typical = Median(width.Select(v => (double)v).ToArray());
            while (y2 - y1 > 4 && rows[y2 - 1] > typical * 1.3) y2--;
            while (y2 - y1 > 4 && rows[y2 - 1] < peak * 0.35) y2--;
        }
        var cols = new int[w];
        for (var x = 0; x < w; x++)
        {
            var count = 0;
            for (var y = y1; y < y2; y++) if (pixels[y * w + x] != 0) count++;
            cols[x] = count;
        }
        var xr = LongestRun(cols.Select(v => (double)v).ToArray(), (y2 - y1) * 0.5);
        if (xr is null) return null;
        var (x1, x2) = xr.Value;
        if (x2 - x1 < w * 0.2 || y2 - y1 < h * 0.15) return null;
        return new SD.Rectangle(x1, y1, x2 - x1, y2 - y1);
    }

    internal static Mat ToBgrMat(SD.Bitmap bitmap)
    {
        SD.Bitmap? converted = null;
        try
        {
            var source = bitmap;
            if (bitmap.PixelFormat != SDI.PixelFormat.Format24bppRgb)
            {
                converted = new SD.Bitmap(bitmap.Width, bitmap.Height, SDI.PixelFormat.Format24bppRgb);
                using (var graphics = SD.Graphics.FromImage(converted))
                    graphics.DrawImage(bitmap, 0, 0, bitmap.Width, bitmap.Height);
                source = converted;
            }
            var data = source.LockBits(new SD.Rectangle(0, 0, source.Width, source.Height),
                SDI.ImageLockMode.ReadOnly, SDI.PixelFormat.Format24bppRgb);
            try
            {
                if (data.Stride <= 0) throw new InvalidOperationException("不支持的位图行布局");
                // Both GDI+ Format24bppRgb and OpenCV's default color layout are B, G, R.
                // Clone owns the pixels after UnlockBits; no PNG round-trip is needed.
                using var view = Mat.FromPixelData(source.Height, source.Width, MatType.CV_8UC3,
                    data.Scan0, data.Stride);
                return view.Clone();
            }
            finally { source.UnlockBits(data); }
        }
        catch (Exception ex) when (ex is ArgumentException or InvalidOperationException
            or System.Runtime.InteropServices.ExternalException or OpenCVException or OpenCvSharpException)
        {
            // Rare third-party bitmap decoders can expose an unusual stride or pixel layout.
            using var stream = new MemoryStream();
            bitmap.Save(stream, SDI.ImageFormat.Png);
            return Cv2.ImDecode(stream.ToArray(), ImreadModes.Color);
        }
        finally { converted?.Dispose(); }
    }

    public static (int Start, int End)? LongestRun(IReadOnlyList<double> profile, double threshold, int maxGap = 4)
    {
        (int Start, int End)? best = null;
        var start = -1;
        var last = -1;
        var gap = 0;
        for (var i = 0; i < profile.Count; i++)
        {
            if (profile[i] >= threshold) { if (start < 0) start = i; last = i; gap = 0; }
            else if (start >= 0 && ++gap > maxGap)
            {
                if (best is null || last + 1 - start > best.Value.End - best.Value.Start) best = (start, last + 1);
                start = -1; gap = 0;
            }
        }
        if (start >= 0 && (best is null || last + 1 - start > best.Value.End - best.Value.Start)) best = (start, last + 1);
        return best;
    }

    private static SD.Bitmap ContentCell(SD.Bitmap image, SD.Rectangle? liquid, double targetWidth,
        int cellWidth, int cellHeight, int padBottom, SD.Color background)
    {
        var box = liquid ?? new SD.Rectangle(0, 0, image.Width, image.Height);
        var s = targetWidth / Math.Max(1, box.Width);
        var nw = Math.Max(1, (int)Math.Round(image.Width * s));
        var nh = Math.Max(1, (int)Math.Round(image.Height * s));
        var x = (int)Math.Round(cellWidth / 2.0 - (box.X + box.Width / 2.0) * s);
        var y = (int)Math.Round(cellHeight - padBottom - box.Bottom * s);
        var cell = new SD.Bitmap(cellWidth, cellHeight);
        using var g = SD.Graphics.FromImage(cell);
        g.Clear(background);
        g.InterpolationMode = SD2.InterpolationMode.HighQualityBicubic;
        g.DrawImage(image, new SD.Rectangle(x, y, nw, nh));
        return cell;
    }

    private static SD.Bitmap GeometryCell(SD.Bitmap image, int width, int height, SD.Color background, bool cover)
    {
        var scale = cover ? Math.Max(width / (double)image.Width, height / (double)image.Height)
            : Math.Min(width / (double)image.Width, height / (double)image.Height);
        var w = Math.Max(1, (int)Math.Round(image.Width * scale));
        var h = Math.Max(1, (int)Math.Round(image.Height * scale));
        var cell = new SD.Bitmap(width, height);
        using var g = SD.Graphics.FromImage(cell);
        g.Clear(background);
        g.InterpolationMode = SD2.InterpolationMode.HighQualityBicubic;
        g.DrawImage(image, new SD.Rectangle((width - w) / 2, (height - h) / 2, w, h));
        return cell;
    }

    private static SD.Bitmap LoadBitmap(string path)
    {
        using var stream = new FileStream(path, FileMode.Open, FileAccess.Read, FileShare.ReadWrite);
        using var source = new SD.Bitmap(stream);
        return new SD.Bitmap(source);
    }

    private static SD.Bitmap Rotate(SD.Bitmap source, int rotation)
    {
        var clone = new SD.Bitmap(source);
        clone.RotateFlip((((rotation % 360) + 360) % 360) switch
        {
            90 => SD.RotateFlipType.Rotate270FlipNone, // System.Drawing rotates clockwise
            180 => SD.RotateFlipType.Rotate180FlipNone,
            270 => SD.RotateFlipType.Rotate90FlipNone,
            _ => SD.RotateFlipType.RotateNoneFlipNone
        });
        return clone;
    }

    private static SD.Font CreateFont(float size, bool needsCjk = false)
    {
        var preferred = needsCjk ? "Microsoft YaHei UI" : "Times New Roman";
        try { return new SD.Font(preferred, size, SD.FontStyle.Bold, SD.GraphicsUnit.Pixel); }
        catch { return new SD.Font(SD.FontFamily.GenericSansSerif, size, SD.FontStyle.Bold, SD.GraphicsUnit.Pixel); }
    }

    private static double Median(IReadOnlyList<double> values)
    {
        if (values.Count == 0) return 1;
        var a = values.OrderBy(v => v).ToArray();
        return a.Length % 2 == 1 ? a[a.Length / 2] : (a[a.Length / 2 - 1] + a[a.Length / 2]) / 2;
    }
}

internal static class GradientOptionsExtensions
{
    public static GradientOptions withScale(this GradientOptions source, int scale) => new()
    {
        Unit = source.Unit, LabelPosition = source.LabelPosition, Background = source.Background,
        LiquidMode = source.LiquidMode, Align = source.Align, FontSize = source.FontSize,
        Scale = scale, Gap = source.Gap
    };
}
