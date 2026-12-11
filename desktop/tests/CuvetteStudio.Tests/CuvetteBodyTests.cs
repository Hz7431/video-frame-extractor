using CuvetteStudio.Core.Models;
using CuvetteStudio.Core.Services;
using OpenCvSharp;
using Xunit;
using SD = System.Drawing;

namespace CuvetteStudio.Tests;

/// <summary>
/// Whole-cuvette alignment: every panel must show a cuvette of the same width, the same height
/// and with its bottom on one line -- not merely a liquid column of equal width.
/// </summary>
public sealed class CuvetteBodyTests
{
    [Fact]
    public void Body_MeasuresTheGlassNotJustTheLiquid()
    {
        var temp = TestAssets.NewTemp("皿体检测");
        try
        {
            var path = Path.Combine(temp, "cuvette.png");
            using (var mat = SyntheticBody(240, 780, new OpenCvSharp.Rect(20, 20, 200, 740),
                       new OpenCvSharp.Rect(30, 400, 180, 355))) SavePng(mat, path);
            using var bitmap = LoadBitmap(path);
            var liquid = GradientRenderer.FindLiquid(bitmap, "warm");
            Assert.NotNull(liquid);
            var box = CuvetteBody.Box(bitmap, liquid);
            Assert.NotNull(box);
            Assert.InRange(box.Value.Left, 15, 25);
            Assert.InRange(box.Value.Top, 15, 25);
            Assert.InRange(box.Value.Width, 190, 210);
            Assert.InRange(box.Value.Height, 730, 750);
        }
        finally { TestAssets.Cleanup(temp); }
    }

    [Fact]
    public void Body_EveryCuvetteIsRenderedTheSameSize()
    {
        var temp = TestAssets.NewTemp("整皿对齐");
        try
        {
            var specs = new (int W, int H, OpenCvSharp.Rect Body, OpenCvSharp.Rect Liquid)[]
            {
                (240, 780, new OpenCvSharp.Rect(20, 20, 200, 740), new OpenCvSharp.Rect(30, 400, 180, 355)),
                (240, 780, new OpenCvSharp.Rect(20, 20, 200, 740), new OpenCvSharp.Rect(30, 300, 180, 455)),
                (260, 780, new OpenCvSharp.Rect(30, 60, 200, 700), new OpenCvSharp.Rect(40, 420, 180, 335)),
                (240, 520, new OpenCvSharp.Rect(20, 0, 200, 500), new OpenCvSharp.Rect(30, 200, 180, 295)),
            };
            var items = new List<GradientItem>();
            for (var i = 0; i < specs.Length; i++)
            {
                var path = Path.Combine(temp, $"p{i}.png");
                using (var mat = SyntheticBody(specs[i].W, specs[i].H, specs[i].Body, specs[i].Liquid))
                    SavePng(mat, path);
                items.Add(new GradientItem(path, i * 10, $"{i * 10}"));
            }

            var output = Path.Combine(temp, "strip.png");
            var result = new GradientRenderer().Render(items, output,
                new GradientOptions { Scale = 1, Gap = 14, LabelPosition = "below", Align = "cuvette" });
            Assert.Equal(4, result.BodyAligned);
            Assert.Equal(0, result.ContentFallback);
            // the rim-cut panel (last) is reported and still lands on the common
            // size: "padded" means background was added above it, not that it is
            // any smaller than the others
            Assert.Equal(1, result.BodyPadded);

            var sizes = MeasureCells(output, items.Count);
            foreach (var size in sizes)
            {
                Assert.InRange(Math.Abs(size.Width - sizes[0].Width), 0, 2);
                Assert.InRange(Math.Abs(size.Height - sizes[0].Height), 0, 2);
                Assert.InRange(Math.Abs(size.Bottom - sizes[0].Bottom), 0, 1);
            }
        }
        finally { TestAssets.Cleanup(temp); }
    }

    [Fact]
    public void Body_TallestCuvetteIsCroppedNotPadded()
    {
        var temp = TestAssets.NewTemp("裁顶");
        try
        {
            var tall = Path.Combine(temp, "tall.png");
            using (var mat = SyntheticBody(240, 1100, new OpenCvSharp.Rect(20, 20, 200, 1060),
                       new OpenCvSharp.Rect(30, 700, 180, 355))) SavePng(mat, tall);
            var normal = new List<string>();
            for (var i = 0; i < 3; i++)
            {
                var path = Path.Combine(temp, $"short{i}.png");
                using (var mat = SyntheticBody(240, 780, new OpenCvSharp.Rect(20, 20, 200, 740),
                           new OpenCvSharp.Rect(30, 380 + i * 40, 180, 355))) SavePng(mat, path);
                normal.Add(path);
            }
            var output = Path.Combine(temp, "strip.png");
            var result = new GradientRenderer().Render(new[]
            {
                new GradientItem(tall, 5, "5"), new GradientItem(normal[0], 10, "10"),
                new GradientItem(normal[1], 20, "20"), new GradientItem(normal[2], 30, "30")
            }, output, new GradientOptions { Scale = 1, Gap = 14, LabelPosition = "below", Align = "cuvette" });

            Assert.Equal(1, result.BodyCropped);
            Assert.Equal(0, result.ContentFallback);
            var sizes = MeasureCells(output, 4);
            Assert.InRange(Math.Abs(sizes[0].Height - sizes[1].Height), 0, 2);
            Assert.InRange(Math.Abs(sizes[0].Width - sizes[1].Width), 0, 2);
            Assert.InRange(Math.Abs(sizes[0].Bottom - sizes[1].Bottom), 0, 1);
        }
        finally { TestAssets.Cleanup(temp); }
    }

    [Fact]
    public void Body_LiquidModeKeepsTheOldColumnAlignment()
    {
        var temp = TestAssets.NewTemp("液柱模式");
        try
        {
            var p1 = Path.Combine(temp, "a.png");
            var p2 = Path.Combine(temp, "b.png");
            using (var mat = SyntheticBody(240, 780, new OpenCvSharp.Rect(20, 20, 200, 740),
                       new OpenCvSharp.Rect(30, 400, 180, 355))) SavePng(mat, p1);
            using (var mat = SyntheticBody(240, 780, new OpenCvSharp.Rect(20, 20, 200, 740),
                       new OpenCvSharp.Rect(30, 300, 180, 455))) SavePng(mat, p2);
            var output = Path.Combine(temp, "strip.png");
            var result = new GradientRenderer().Render(new[]
            {
                new GradientItem(p1, 5, "5"), new GradientItem(p2, 10, "10")
            }, output, new GradientOptions { Scale = 1, LabelPosition = "below", Align = "liquid" });

            Assert.Equal(2, result.ContentAligned);
            Assert.Equal(0, result.BodyAligned);
        }
        finally { TestAssets.Cleanup(temp); }
    }

    [Fact]
    public void Selection_PrefersTheCropThatShowsACompleteCuvette()
    {
        var temp = TestAssets.NewTemp("选图");
        try
        {
            var full = Path.Combine(temp, "a-full.png");
            var cut = Path.Combine(temp, "b-cut.png");
            using (var mat = SyntheticBody(240, 780, new OpenCvSharp.Rect(20, 20, 200, 740),
                       new OpenCvSharp.Rect(30, 400, 180, 355))) SavePng(mat, full);
            using (var mat = SyntheticBody(240, 520, new OpenCvSharp.Rect(20, 0, 200, 500),
                       new OpenCvSharp.Rect(30, 200, 180, 295))) SavePng(mat, cut);
            // crops are sorted by name and "middle" of two files is index 1, i.e. the cut crop --
            // the body rule must override that pick
            var task = new VideoTask
            {
                FileName = "15.mp4",
                Concentration = 15,
                CropFiles = new List<string> { full, cut }
            };

            var selection = GradientItemFactory.Create(new[] { task }, "crop", "μM");
            Assert.Single(selection.Items);
            Assert.Equal(full, selection.Items[0].ImagePath);
            Assert.Equal(1, selection.Rescued);

            var candidates = GradientItemFactory.BodyCandidates(new[] { cut, full });
            Assert.Equal(2, candidates.Count);
            Assert.True(candidates.Single(c => c.Path == cut).Cut);
            Assert.False(candidates.Single(c => c.Path == full).Cut);
            Assert.True(candidates.Single(c => c.Path == full).Aspect >
                        candidates.Single(c => c.Path == cut).Aspect);
        }
        finally { TestAssets.Cleanup(temp); }
    }

    [Fact]
    public void Body_LiquidSurfacesLandOnOneLine()
    {
        // The same tube filled to slightly different heights -- what a hand-filled
        // batch really looks like.  The figure must still put every surface on one
        // line, because a reader compares the columns, not the air gap.
        var temp = TestAssets.NewTemp("液面对齐");
        try
        {
            var tops = new[] { 400, 450, 500, 550 };
            var items = new List<GradientItem>();
            for (var i = 0; i < tops.Length; i++)
            {
                var path = Path.Combine(temp, $"s{i}.png");
                using (var mat = SyntheticBody(240, 780,
                           new OpenCvSharp.Rect(20, 20, 200, 740),
                           new OpenCvSharp.Rect(30, tops[i], 180, 755 - tops[i])))
                    SavePng(mat, path);
                items.Add(new GradientItem(path, i * 10, $"{i * 10}"));
            }

            var output = Path.Combine(temp, "strip.png");
            var result = new GradientRenderer().Render(items, output,
                new GradientOptions { Scale = 1, Gap = 14, Align = "cuvette" });

            Assert.Equal(4, result.BodyAligned);
            Assert.True(result.SurfaceAligned >= 3, $"对齐面板数 {result.SurfaceAligned}");
            Assert.True(result.SurfaceShiftMax <= 0.13, $"最大移动 {result.SurfaceShiftMax}");

            var surfaces = MeasureSurfaces(output, items.Count);
            Assert.True(surfaces.Max() - surfaces.Min() <= 4,
                $"液面不在一条线上：{string.Join(',', surfaces)}");

            var sizes = MeasureCells(output, items.Count);
            var heights = sizes.Select(v => v.Height).ToList();
            var bottoms = sizes.Select(v => v.Bottom).ToList();
            Assert.True(heights.Max() - heights.Min() <= 2, $"高度不一致：{string.Join(',', heights)}");
            Assert.True(bottoms.Max() - bottoms.Min() <= 1, $"底线不一致：{string.Join(',', bottoms)}");
        }
        finally { TestAssets.Cleanup(temp); }
    }

    [Fact]
    public void Body_SurfaceAlignmentCanBeSwitchedOff()
    {
        var temp = TestAssets.NewTemp("液面关闭");
        try
        {
            var tops = new[] { 400, 450, 500, 550 };
            var items = new List<GradientItem>();
            for (var i = 0; i < tops.Length; i++)
            {
                var path = Path.Combine(temp, $"o{i}.png");
                using (var mat = SyntheticBody(240, 780,
                           new OpenCvSharp.Rect(20, 20, 200, 740),
                           new OpenCvSharp.Rect(30, tops[i], 180, 755 - tops[i])))
                    SavePng(mat, path);
                items.Add(new GradientItem(path, i * 10, $"{i * 10}"));
            }
            var output = Path.Combine(temp, "strip.png");
            var result = new GradientRenderer().Render(items, output,
                new GradientOptions { Scale = 1, Gap = 14, Align = "cuvette", SurfaceAlign = false });

            Assert.Equal(0, result.SurfaceAligned);
            var surfaces = MeasureSurfaces(output, items.Count);
            Assert.True(surfaces.Max() - surfaces.Min() > 10,
                $"关掉后液面应保留原始高度：{string.Join(',', surfaces)}");
        }
        finally { TestAssets.Cleanup(temp); }
    }

    /// <summary>Top row of the warm liquid inside every rendered cell.</summary>
    private static List<int> MeasureSurfaces(string path, int cells)
    {
        const int pad = 24;
        const int gap = 14;
        const int cellHeight = 400;
        using var canvas = Cv2.ImDecode(File.ReadAllBytes(path), ImreadModes.Color);
        var cellWidth = (canvas.Width - 2 * pad - gap * (cells - 1)) / cells;
        var rows = new List<int>();
        for (var i = 0; i < cells; i++)
        {
            var x0 = pad + i * (cellWidth + gap);
            var found = -1;
            for (var y = 0; y < cellHeight && found < 0; y++)
            {
                var warm = 0;
                for (var x = 0; x < cellWidth; x++)
                {
                    var pixel = canvas.At<Vec3b>(pad + y, x0 + x);
                    if (pixel.Item2 > 150 && pixel.Item0 < 140) warm++;   // R high, B low
                }
                if (warm > cellWidth * 0.30) found = y;
            }
            Assert.True(found >= 0, $"cell {i} 没有检测到液面");
            rows.Add(found);
        }
        return rows;
    }

    private static Mat SyntheticBody(int width, int height, OpenCvSharp.Rect body, OpenCvSharp.Rect liquid)
    {
        var image = new Mat(new OpenCvSharp.Size(width, height), MatType.CV_8UC3, new Scalar(14, 12, 12));
        Cv2.Rectangle(image, body, new Scalar(78, 70, 70), -1);      // glass, BGR
        Cv2.Rectangle(image, liquid, new Scalar(60, 200, 220), -1);  // warm sample, BGR
        return image;
    }

    private static void SavePng(Mat image, string path)
    {
        Cv2.ImEncode(".png", image, out var bytes);
        File.WriteAllBytes(path, bytes);
    }

    private static SD.Bitmap LoadBitmap(string path)
    {
        using var stream = new FileStream(path, FileMode.Open, FileAccess.Read, FileShare.ReadWrite);
        using var source = SD.Image.FromStream(stream);
        return new SD.Bitmap(source);
    }

    /// <summary>Width, height and bottom row of the bright cuvette inside every rendered cell.</summary>
    private static List<(int Width, int Height, int Bottom)> MeasureCells(string path, int cells)
    {
        const int pad = 24;
        const int gap = 14;
        const int cellHeight = 400;
        using var canvas = Cv2.ImDecode(File.ReadAllBytes(path), ImreadModes.Color);
        var cellWidth = (canvas.Width - 2 * pad - gap * (cells - 1)) / cells;
        var result = new List<(int Width, int Height, int Bottom)>();
        for (var i = 0; i < cells; i++)
        {
            var x0 = pad + i * (cellWidth + gap);
            int minX = int.MaxValue, maxX = -1, minY = int.MaxValue, maxY = -1;
            for (var y = 0; y < cellHeight; y++)
            {
                for (var x = 0; x < cellWidth; x++)
                {
                    var pixel = canvas.At<Vec3b>(pad + y, x0 + x);
                    if (Math.Max(pixel.Item0, Math.Max(pixel.Item1, pixel.Item2)) <= 40) continue;
                    minX = Math.Min(minX, x); maxX = Math.Max(maxX, x);
                    minY = Math.Min(minY, y); maxY = Math.Max(maxY, y);
                }
            }
            Assert.True(maxX >= 0, $"cell {i} shows no cuvette");
            result.Add((maxX - minX + 1, maxY - minY + 1, maxY + pad));
        }
        return result;
    }
}
