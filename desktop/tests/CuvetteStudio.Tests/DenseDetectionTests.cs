using CuvetteStudio.Core.Services;
using OpenCvSharp;
using Xunit;

namespace CuvetteStudio.Tests;

/// <summary>
/// End-to-end: the real 11-cuvette strip image must be recognised as 11
/// separate targets by the shipped detector + the shipped splitter, and the
/// 11 crops must be the same size as each other.
/// </summary>
public sealed class DenseDetectionTests
{
    private const string RealStrip = @"G:\数据\26\11-17\滴定视频\浓度梯度对比.png";

    [Fact]
    public async Task RealStrip_ProducesElevenEqualCrops()
    {
        if (!File.Exists(RealStrip) || !File.Exists(TestAssets.Model)) return;

        var temp = TestAssets.NewTemp("并排识别");
        try
        {
            using var detector = new YoloDetector(TestAssets.Model, YoloDetector.IsGpuBuild);
            var service = new ImageDetectionService(detector);
            var result = await service.ProcessAsync(RealStrip, Path.Combine(temp, "识别"), 0.35, 0.45);

            Assert.Equal("", result.Error);
            Assert.Equal(11, result.Detections.Count);
            Assert.Equal(11, result.CropFiles.Count);
            Assert.Equal(1, result.MergedBoxes);

            var widths = result.Detections.Select(d => d.Width).ToArray();
            var tops = result.Detections.Select(d => d.Y1).ToArray();
            var bottoms = result.Detections.Select(d => d.Y2).ToArray();
            Assert.True(widths.Max() - widths.Min() <= 6, string.Join(",", widths));
            Assert.True(tops.Max() - tops.Min() <= 3, string.Join(",", tops));
            Assert.True(bottoms.Max() - bottoms.Min() <= 3, string.Join(",", bottoms));
            Assert.All(result.CropFiles, f => Assert.True(new FileInfo(f).Length > 5000, f));

            // Keep the visual evidence for the release notes.
            var evidence = Path.Combine(TestAssets.DesktopRoot, "test-results", "gradient-body", "v7");
            Directory.CreateDirectory(evidence);
            if (File.Exists(result.AnnotatedPath))
                File.Copy(result.AnnotatedPath, Path.Combine(evidence, "desktop-detect-11.jpg"), true);
            var sheet = Path.Combine(evidence, "desktop-detect-11-crops.png");
            using (var first = Cv2.ImRead(result.CropFiles[0], ImreadModes.Color))
            {
                var h = first.Height;
                var tileW = first.Width;
                var crops = result.CropFiles.Select(f => Cv2.ImRead(f, ImreadModes.Color)).ToList();
                using var canvas = new Mat(h + 20, crops.Count * (tileW + 6) + 6,
                    MatType.CV_8UC3, new Scalar(245, 245, 245));
                var x = 6;
                foreach (var c in crops)
                {
                    using var tile = new Mat(canvas, new OpenCvSharp.Rect(x, 10, tileW, h));
                    c.CopyTo(tile);
                    x += tileW + 6;
                    c.Dispose();
                }
                Cv2.ImWrite(sheet, canvas);
            }
            Assert.True(File.Exists(sheet));
        }
        finally
        {
            TestAssets.Cleanup(temp);
        }
    }
}
