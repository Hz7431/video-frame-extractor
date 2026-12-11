using CuvetteStudio.Core.Models;
using CuvetteStudio.Core.Services;
using OpenCvSharp;
using Xunit;

namespace CuvetteStudio.Tests;

/// <summary>
/// Cutting merged boxes: a strip of side-by-side cuvettes must come back as
/// one box per cuvette, all the same width and on one baseline.
/// </summary>
public sealed class DenseSplitTests
{
    private const byte Bg = 24;
    private const byte Body = 120;

    private static Mat Strip(int count, int cellW = 60, int gap = 14, int height = 200,
        int extra = 30, int top = 40)
    {
        var pitch = cellW + gap;
        var w = pitch * count + extra;
        var h = height + top + 30;
        var img = new Mat(h, w, MatType.CV_8UC3, new Scalar(Bg, Bg, Bg));
        for (var i = 0; i < count; i++)
        {
            var x1 = 10 + i * pitch;
            Cv2.Rectangle(img, new OpenCvSharp.Rect(x1, top, cellW, height),
                new Scalar(Body, Body, Body), -1);
            Cv2.Line(img, new Point(x1, top + 30), new Point(x1 + cellW, top + 30),
                new Scalar(60, 60, 60), 3);
        }
        return img;
    }

    private static IReadOnlyList<Detection> Merge(IEnumerable<OpenCvSharp.Rect> cells)
    {
        var list = cells.ToList();
        var first = list[0];
        var last = list[^1];
        return new[]
        {
            new Detection(first.X, first.Y, last.X + last.Width, last.Y + last.Height, 0.6),
        };
    }

    private static List<OpenCvSharp.Rect> CellRects(int count, int cellW = 60, int gap = 14,
        int height = 200, int top = 40)
    {
        var pitch = cellW + gap;
        return Enumerable.Range(0, count)
            .Select(i => new OpenCvSharp.Rect(10 + i * pitch, top, cellW, height)).ToList();
    }

    [Fact]
    public void Strip_IsCutIntoOneBoxPerCuvette()
    {
        using var img = Strip(7);
        var dets = Merge(CellRects(7));
        var (cells, info) = DenseSplit.Split(img, dets);

        Assert.Equal(7, cells.Count);
        Assert.NotNull(info);
        Assert.Equal(1, info!.MergedBoxes);
        var widths = cells.Select(c => c.Width).ToArray();
        var tops = cells.Select(c => c.Y1).ToArray();
        var bottoms = cells.Select(c => c.Y2).ToArray();
        Assert.True(widths.Max() - widths.Min() <= 6, string.Join(",", widths));
        Assert.True(tops.Max() - tops.Min() <= 2, string.Join(",", tops));
        Assert.True(bottoms.Max() - bottoms.Min() <= 2, string.Join(",", bottoms));
    }

    [Fact]
    public void SingleCuvette_IsNeverCut()
    {
        using var img = Strip(1);
        var dets = new[] { new Detection(10, 40, 70, 240, 0.8) };
        var (cells, info) = DenseSplit.Split(img, dets);
        Assert.Single(cells);
        Assert.Null(info);
        Assert.Equal(10, cells[0].X1, 0);
    }

    [Fact]
    public void OverlappingMerges_CollapseToOneCellPerCuvette()
    {
        using var img = Strip(6);
        var rects = CellRects(6);
        var dets = new[]
        {
            new Detection(rects[0].X, rects[0].Y, rects[0].X + rects[0].Width,
                rects[0].Y + rects[0].Height, 0.7),
            new Detection(rects[0].X, rects[0].Y, rects[2].X + rects[2].Width,
                rects[2].Y + rects[2].Height, 0.5),
            new Detection(rects[2].X, rects[2].Y, rects[5].X + rects[5].Width,
                rects[5].Y + rects[5].Height, 0.4),
        };
        var (cells, _) = DenseSplit.Split(img, dets);
        Assert.Equal(6, cells.Count);
    }

    [Fact]
    public void SeparateSingleBoxes_AreLeftAlone()
    {
        using var img = Strip(2);
        var rects = CellRects(2);
        var dets = rects.Select(r => new Detection(r.X, r.Y, r.X + r.Width,
            r.Y + r.Height, 0.8)).ToArray();
        var (cells, info) = DenseSplit.Split(img, dets);
        Assert.Equal(2, cells.Count);
        Assert.Null(info);
    }

    private const string RealStrip = @"G:\数据\26\11-17\滴定视频\浓度梯度对比.png";

    [Fact]
    public void RealElevenCuvetteStrip_IsCutIntoElevenEqualBoxes()
    {
        if (!File.Exists(RealStrip)) return;

        using var img = Cv2.ImRead(RealStrip, ImreadModes.Color);
        Assert.False(img.Empty());
        var dets = new[]
        {
            new Detection(49, 336, 265, 839, 0.67),
            new Detection(59, 332, 742, 872, 0.53),
            new Detection(240, 327, 1451, 945, 0.38),
            new Detection(1237, 330, 2747, 941, 0.37),
        };
        var (cells, info) = DenseSplit.Split(img, dets);
        Assert.Equal(11, cells.Count);
        Assert.NotNull(info);
        var widths = cells.Select(c => c.Width).ToArray();
        var tops = cells.Select(c => c.Y1).ToArray();
        var bottoms = cells.Select(c => c.Y2).ToArray();
        Assert.True(widths.Max() - widths.Min() <= 6, string.Join(",", widths));
        Assert.True(tops.Max() - tops.Min() <= 3, string.Join(",", tops));
        Assert.True(bottoms.Max() - bottoms.Min() <= 3, string.Join(",", bottoms));
        Assert.All(cells, c => Assert.True(c.Width > 150, c.Width.ToString()));
    }
}
