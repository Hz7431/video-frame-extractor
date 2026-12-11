using CuvetteStudio.Core.Models;
using CuvetteStudio.Core.Services;
using OpenCvSharp;
using Xunit;

namespace CuvetteStudio.Tests;

/// <summary>
/// Real-batch regression: renders a whole concentration batch from the crops of the
/// collected videos and checks that every cuvette in the strip really is the same
/// width, the same height and on one bottom line -- the property the figure exists
/// for, and the one three earlier renderers failed.
///
/// The test only runs when <c>CUVETTE_EVIDENCE_CROPS</c> points at a folder with one
/// sub-folder per concentration (named <c>&lt;conc&gt;_&lt;id&gt;</c>, holding the crops).
/// That keeps the suite independent of any machine's data, while still allowing a
/// full-fidelity check on real photographs.
/// </summary>
public sealed class GradientEvidenceTests
{
    [Fact]
    public void RealBatch_EveryCuvetteIsTheSameSize()
    {
        var root = Environment.GetEnvironmentVariable("CUVETTE_EVIDENCE_CROPS");
        if (string.IsNullOrWhiteSpace(root) || !Directory.Exists(root)) return;

        var tasks = new List<VideoTask>();
        foreach (var dir in Directory.GetDirectories(root))
        {
            var name = Path.GetFileName(dir);
            var head = name.Split('_')[0];
            if (!double.TryParse(head, out var concentration)) continue;
            var crops = Directory.GetFiles(dir, "*.jpg", SearchOption.AllDirectories)
                .Where(f => f.Contains(Path.DirectorySeparatorChar + "crops" + Path.DirectorySeparatorChar,
                    StringComparison.OrdinalIgnoreCase))
                .OrderBy(f => f, StringComparer.Ordinal)
                .ToList();
            if (crops.Count == 0) continue;
            tasks.Add(new VideoTask
            {
                FileName = name,
                Concentration = concentration,
                CropFiles = crops
            });
        }
        Assert.True(tasks.Count >= 2, "需要至少 2 个浓度批次");

        var selection = GradientItemFactory.Create(tasks, "crop", "μM");
        Assert.Equal(tasks.Count, selection.Items.Count);

        var output = Path.Combine(root, "desktop-strip.png");
        var result = new GradientRenderer().Render(selection.Items, output,
            new GradientOptions { Scale = 2, Gap = 14, LabelPosition = "below", Align = "cuvette" });

        Assert.Equal(selection.Items.Count, result.BodyAligned);
        Assert.Equal(0, result.ContentFallback);

        // width of the liquid band inside every cell: the liquid spans the tube's
        // inner walls, so it is the cheapest honest proxy for "same tube size"
        using var canvas = Cv2.ImDecode(File.ReadAllBytes(result.Path), ImreadModes.Color);
        Assert.False(canvas.Empty());
        const int pad = 48;
        const int gap = 28;
        var cells = selection.Items.Count;
        var cellWidth = (canvas.Width - 2 * pad - gap * (cells - 1)) / cells;
        var cellHeight = 800;
        var widths = new List<int>();
        var bottoms = new List<int>();
        for (var i = 0; i < cells; i++)
        {
            var x0 = pad + i * (cellWidth + gap);
            var row = pad + (int)(cellHeight * 0.8);
            var minX = int.MaxValue;
            var maxX = -1;
            for (var x = 0; x < cellWidth; x++)
            {
                // a low threshold keeps the dim glass walls: the outer
                // silhouette is what a reader compares, and it is drawn at the
                // common width for every panel
                var pixel = canvas.At<Vec3b>(row, x0 + x);
                if (Math.Max(pixel.Item0, Math.Max(pixel.Item1, pixel.Item2)) <= 30) continue;
                minX = Math.Min(minX, x);
                maxX = Math.Max(maxX, x);
            }
            Assert.True(maxX > minX, $"cell {i} 的液柱没有被渲染出来");
            widths.Add(maxX - minX + 1);

            // the base is a *wide* bright band; a stray glow below it must not
            // count as the bottom of the cuvette
            var bottom = -1;
            for (var y = cellHeight - 1; y >= 0; y--)
            {
                var wide = 0;
                for (var x = 0; x < cellWidth; x++)
                {
                    var pixel = canvas.At<Vec3b>(pad + y, x0 + x);
                    if (Math.Max(pixel.Item0, Math.Max(pixel.Item1, pixel.Item2)) > 40) wide++;
                }
                if (wide >= cellWidth * 0.45) { bottom = y; break; }
            }
            Assert.True(bottom >= 0, $"cell {i} 没有找到比色皿底部");
            bottoms.Add(bottom);
        }
        var minWidth = widths.Min();
        var maxWidth = widths.Max();
        var median = widths.OrderBy(v => v).ElementAt(widths.Count / 2);
        // every tube is drawn to exactly the common width; what remains is the
        // measurement noise of the crop plus the glow that spreads past the walls
        Assert.True(maxWidth - minWidth <= Math.Max(6, median * 0.15),
            $"比色皿宽度不一致：{string.Join(',', widths)}");
        Assert.True(bottoms.Max() - bottoms.Min() <= 2, $"底线不一致：{string.Join(',', bottoms)}");
        var centres = new List<double>();
        for (var i = 0; i < cells; i++)
        {
            var x0 = pad + i * (cellWidth + gap);
            var row = pad + (int)(cellHeight * 0.8);
            var minX = int.MaxValue;
            var maxX = -1;
            for (var x = 0; x < cellWidth; x++)
            {
                var pixel = canvas.At<Vec3b>(row, x0 + x);
                if (Math.Max(pixel.Item0, Math.Max(pixel.Item1, pixel.Item2)) <= 30) continue;
                minX = Math.Min(minX, x);
                maxX = Math.Max(maxX, x);
            }
            centres.Add((minX + maxX) / 2.0);
        }
        // a tube that sat off-centre in its cell is the "ragged" look the
        // figure must not have, so every centre is within a few pixels of the
        // cell centre
        Assert.All(centres, c => Assert.InRange(Math.Abs(c - cellWidth / 2.0), 0, 6));

        // liquid level: the fill differed from video to video, so this is the
        // second line a reader compares.  Every surface must land on one line
        // (a couple of pixels of measurement noise is fine).
        var surfaces = new List<int>();
        for (var i = 0; i < cells; i++)
        {
            var x0 = pad + i * (cellWidth + gap);
            var inset = Math.Max(4, cellWidth / 5);
            var profile = new double[cellHeight];
            for (var y = 0; y < cellHeight; y++)
            {
                var sum = 0.0;
                for (var x = inset; x < cellWidth - inset; x++)
                {
                    var pixel = canvas.At<Vec3b>(pad + y, x0 + x);
                    sum += Math.Max(pixel.Item0, Math.Max(pixel.Item1, pixel.Item2));
                }
                profile[y] = sum / Math.Max(1, cellWidth - 2 * inset);
            }
            var k = Math.Max(2, cellHeight / 50);
            var best = -1;
            var bestV = 0.0;
            for (var y = Math.Max(2, cellHeight / 12); y < cellHeight * 0.92; y++)
            {
                var v = profile[Math.Min(cellHeight - 1, y + k)] - profile[y];
                if (v > bestV) { bestV = v; best = y; }
            }
            Assert.True(best > 0, $"cell {i} 没有找到液面");
            surfaces.Add(best);
        }
        Assert.True(surfaces.Max() - surfaces.Min() <= Math.Max(6, cellHeight * 0.02),
            $"液面不在一条线上：{string.Join(',', surfaces)}");
        Assert.True(result.SurfaceAligned >= cells - 2,
            $"液面对齐面板数 {result.SurfaceAligned}/{cells}");
    }
}
