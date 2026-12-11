using CuvetteStudio.Core.Models;
using CuvetteStudio.Core.Services;
using OpenCvSharp;
using Xunit;
using SD = System.Drawing;
using SDI = System.Drawing.Imaging;

namespace CuvetteStudio.Tests;

public sealed class CoreAlgorithmTests
{
    [Theory]
    [InlineData("15.mp4", 15.0)]
    [InlineData("06b74004_8.mp4", 8.0)]
    [InlineData("样品 7.5 μM.png", 7.5)]
    [InlineData("没有浓度.mp4", null)]
    public void Concentration_UsesLastNumber(string name, double? expected)
        => Assert.Equal(expected, ConcentrationParser.Parse(name));

    [Fact]
    public void Selector_ReturnsExactCount_AndNeverInventsFrames()
    {
        var temp = TestAssets.NewTemp("选帧");
        try
        {
            var frames = new List<FrameRef>();
            for (var i = 0; i < 30; i++)
            {
                using var image = new Mat(new OpenCvSharp.Size(96, 128), MatType.CV_8UC3, Scalar.All(10 + i));
                Cv2.Rectangle(image, new OpenCvSharp.Rect(10 + i % 5, 20, 35, 80), new Scalar(0, 200, 240), -1);
                Cv2.PutText(image, i.ToString(), new OpenCvSharp.Point(5, 115), HersheyFonts.HersheySimplex, .4, Scalar.All(255));
                var path = Path.Combine(temp, $"帧-{i:000}.jpg");
                ImageDetectionService.SaveJpeg(image, path);
                frames.Add(new FrameRef(i, i / 10.0, path, path));
            }
            var selector = new SmartFrameSelector();
            var seven = selector.Select(frames, 7);
            Assert.Equal(7, seven.Frames.Count);
            Assert.Equal(7, seven.Frames.Select(f => f.SourceIndex).Distinct().Count());
            Assert.Equal(seven.Frames.OrderBy(f => f.SourceIndex), seven.Frames);
            var thirty = selector.Select(frames, 40);
            Assert.Equal(30, thirty.Frames.Count);
            Assert.Contains(thirty.Warnings, w => w.Contains("无法补足"));
        }
        finally { TestAssets.Cleanup(temp); }
    }

    [Fact]
    public void YoloPostprocess_SupportsV8AndV5_AndNms()
    {
        const int n = 6;
        var v8 = new float[5 * n];
        void SetV8(int row, float cx, float cy, float w, float h, float score)
        { v8[row] = cx; v8[n + row] = cy; v8[2 * n + row] = w; v8[3 * n + row] = h; v8[4 * n + row] = score; }
        SetV8(0, 320, 320, 100, 200, .9f);
        SetV8(1, 322, 322, 100, 200, .8f);
        var d8 = YoloDetector.Postprocess(v8, new[] { 1, 5, n }, 1, 0, 0, 640, 640, .25, .45);
        Assert.Single(d8);
        Assert.Equal(.9, d8[0].Confidence, 3);
        Assert.Equal(200, d8[0].Height, 1);

        var v5 = new float[6 * n];
        void SetV5(int row, float score)
        { var o = row * 6; v5[o] = 320; v5[o + 1] = 320; v5[o + 2] = 100; v5[o + 3] = 200; v5[o + 4] = score; v5[o + 5] = 1; }
        SetV5(0, .85f); SetV5(1, .10f);
        var d5 = YoloDetector.Postprocess(v5, new[] { 1, n, 6 }, 1, 0, 0, 640, 640, .25, .45);
        Assert.Single(d5);
        Assert.Equal(.85, d5[0].Confidence, 3);
    }

    [Fact]
    public void CropRotation_PutsLiquidAtBottom()
    {
        using var upright = SyntheticCuvette(100, 240, new OpenCvSharp.Rect(30, 130, 40, 90));
        using var horizontal = YoloDetector.RotateImage(upright, 90);
        using var fixedCrop = OrientationService.EnsureUprightCrop(horizontal);
        Assert.True(fixedCrop.Height > fixedCrop.Width);
        using var mask = OrientationService.LiquidMask(fixedCrop, "warm");
        var moments = Cv2.Moments(mask, true);
        Assert.True(moments.M00 > 0);
        Assert.True(moments.M01 / moments.M00 / fixedCrop.Height > .5);
    }

    [Fact]
    public void Workspace_RecoveryIsExplicit_AndUnicodeJsonSurvives()
    {
        var temp = TestAssets.NewTemp("记录");
        try
        {
            var store = new WorkspaceStore(temp);
            var task = new VideoTask { FileName = "样品 15 μM.mp4", Status = VideoTaskStatus.Processing, OutputDirectory = temp };
            store.SaveTask(task);
            Assert.Equal(VideoTaskStatus.Processing, store.LoadTasks().Single().Status);
            Assert.Equal(1, store.RecoverInterrupted());
            Assert.Equal(VideoTaskStatus.Interrupted, store.LoadTasks().Single().Status);
            Assert.Equal(0, store.RecoverInterrupted());
            var corrupt = Path.Combine(temp, "tasks", "broken.json");
            File.WriteAllText(corrupt, "{不是JSON");
            Assert.Null(JsonFile.Load<VideoTask?>(corrupt, null));
            Assert.True(Directory.EnumerateFiles(Path.GetDirectoryName(corrupt)!, "broken.json.broken-*").Any());
        }
        finally { TestAssets.Cleanup(temp); }
    }

    [Fact]
    public void Gradient_AlignsLiquidWidthAndBaseline_InPixels()
    {
        var temp = TestAssets.NewTemp("梯度");
        try
        {
            var p1 = Path.Combine(temp, "一.png");
            var p2 = Path.Combine(temp, "二.png");
            using (var a = SyntheticCuvette(180, 400, new OpenCvSharp.Rect(50, 80, 50, 280))) SavePng(a, p1);
            using (var b = SyntheticCuvette(180, 400, new OpenCvSharp.Rect(20, 150, 100, 180))) SavePng(b, p2);
            var output = Path.Combine(temp, "结果.png");
            var result = new GradientRenderer().Render(new[]
            {
                new GradientItem(p2, 20, "20 μM"), new GradientItem(p1, 5, "5 μM")
            }, output, new GradientOptions { Scale = 1, LabelPosition = "below", Align = "cuvette" });
            Assert.Equal(2, result.ContentAligned);
            using var image = Cv2.ImDecode(File.ReadAllBytes(output), ImreadModes.Color);
            using var mask = OrientationService.LiquidMask(image, "warm");
            mask.GetArray<byte>(out var pixels);
            var boxes = LiquidRuns(pixels, image.Width, image.Height);
            Assert.Equal(2, boxes.Count);
            Assert.InRange(Math.Abs(boxes[0].Width - boxes[1].Width), 0, 4);
            Assert.InRange(Math.Abs(boxes[0].Bottom - boxes[1].Bottom), 0, 4);
        }
        finally { TestAssets.Cleanup(temp); }
    }

    [Fact]
    public void FailedCleanup_RemovesOnlyFailedRecords_NotOutputs()
    {
        var temp = TestAssets.NewTemp("清理失败");
        try
        {
            var store = new WorkspaceStore(temp);
            var output = Path.Combine(temp, "结果.txt");
            File.WriteAllText(output, "保留");
            var batch = new BatchRecord { Name = "测试批次" };
            var failed = new VideoTask { BatchId = batch.Id, Status = VideoTaskStatus.Failed, OutputDirectory = temp };
            var success = new VideoTask { BatchId = batch.Id, Status = VideoTaskStatus.Completed, OutputDirectory = temp };
            batch.TaskIds.AddRange(new[] { failed.Id, success.Id });
            store.SaveTask(failed); store.SaveTask(success); store.SaveBatch(batch);
            Assert.Equal(1, store.ClearFailedRecords());
            var remaining = store.LoadTasks();
            Assert.Single(remaining);
            Assert.Equal(success.Id, remaining[0].Id);
            Assert.Equal(new[] { success.Id }, store.LoadBatches().Single().TaskIds);
            Assert.True(File.Exists(output));
        }
        finally { TestAssets.Cleanup(temp); }
    }

    [Fact]
    public async Task CorruptImage_ReturnsPerImageError_WithoutLoadingModel()
    {
        var temp = TestAssets.NewTemp("坏图片");
        try
        {
            var source = Path.Combine(temp, "损坏.png");
            File.WriteAllBytes(source, new byte[] { 1, 2, 3, 4 });
            using var detector = new YoloDetector(Path.Combine(temp, "不存在的模型.onnx"));
            var result = await new ImageDetectionService(detector).ProcessAsync(source, Path.Combine(temp, "输出"));
            Assert.NotEqual("", result.Error);
            Assert.Empty(result.Detections);
            Assert.Empty(result.CropFiles);
        }
        finally { TestAssets.Cleanup(temp); }
    }

    [Fact]
    public void Selector_ObservesCancellationBeforeReadingFrames()
    {
        using var cts = new CancellationTokenSource();
        cts.Cancel();
        Assert.Throws<OperationCanceledException>(() =>
            new SmartFrameSelector().Select(Array.Empty<FrameRef>(), 5, ct: cts.Token));
    }

    [Fact]
    public void FFmpeg_RepairsMissingThumbnails_InsteadOfScoringFullFrames()
    {
        var temp = TestAssets.NewTemp("缩略图修复");
        try
        {
            var fullDir = Path.Combine(temp, "full");
            var thumbDir = Path.Combine(temp, "thumb");
            Directory.CreateDirectory(fullDir);
            Directory.CreateDirectory(thumbDir);
            var files = new List<string>();
            for (var i = 0; i < 2; i++)
            {
                using var image = new Mat(new OpenCvSharp.Size(i == 0 ? 1000 : 300, i == 0 ? 500 : 600),
                    MatType.CV_8UC3, new Scalar(20, 100 + i * 30, 200));
                var path = Path.Combine(fullDir, $"c_{i + 1:00000}.jpg");
                ImageDetectionService.SaveJpeg(image, path);
                files.Add(path);
            }
            File.WriteAllText(Path.Combine(thumbDir, "stale.jpg"), "不匹配的旧文件");
            var refs = FFmpegService.EnsureThumbnailPairs(files, thumbDir, 5, 25);
            Assert.Equal(2, refs.Count);
            Assert.Equal(new[] { 0, 5 }, refs.Select(r => r.SourceIndex));
            Assert.Equal(.2, refs[1].TimestampSeconds, 5);
            foreach (var frame in refs)
            {
                Assert.NotEqual(frame.FullPath, frame.ThumbPath);
                using var thumb = Cv2.ImDecode(File.ReadAllBytes(frame.ThumbPath), ImreadModes.Color);
                Assert.Equal(320, Math.Max(thumb.Width, thumb.Height));
            }
        }
        finally { TestAssets.Cleanup(temp); }
    }

    [Fact]
    public void Gradient_FindsLiquid_In32BitBitmapWithoutPngRoundTrip()
    {
        using var bitmap = new SD.Bitmap(180, 400, SDI.PixelFormat.Format32bppArgb);
        using (var graphics = SD.Graphics.FromImage(bitmap))
        {
            graphics.Clear(SD.Color.Black);
            using var brush = new SD.SolidBrush(SD.Color.FromArgb(255, 240, 220, 0));
            graphics.FillRectangle(brush, 50, 80, 50, 280);
        }
        var box = GradientRenderer.FindLiquid(bitmap, "warm");
        Assert.NotNull(box);
        Assert.InRange(box.Value.Width, 45, 55);
        Assert.InRange(box.Value.Height, 270, 285);
    }

    [Fact]
    public void Gradient_CancellationLeavesNoOutputOrTemporaryFile()
    {
        var temp = TestAssets.NewTemp("梯度取消");
        try
        {
            var p1 = Path.Combine(temp, "一.png");
            var p2 = Path.Combine(temp, "二.png");
            using (var a = SyntheticCuvette(100, 240, new OpenCvSharp.Rect(30, 130, 40, 90))) SavePng(a, p1);
            using (var b = SyntheticCuvette(100, 240, new OpenCvSharp.Rect(20, 100, 50, 120))) SavePng(b, p2);
            using var cts = new CancellationTokenSource();
            cts.Cancel();
            var output = Path.Combine(temp, "取消.png");
            Assert.Throws<OperationCanceledException>(() => new GradientRenderer().Render(new[]
            {
                new GradientItem(p1, 5, "5"), new GradientItem(p2, 10, "10")
            }, output, ct: cts.Token));
            Assert.False(File.Exists(output));
            Assert.False(File.Exists(output + ".tmp.png"));
        }
        finally { TestAssets.Cleanup(temp); }
    }

    [Fact]
    public void GradientAspectCache_InvalidatesWhenFileIsReplaced()
    {
        var temp = TestAssets.NewTemp("比例缓存");
        try
        {
            var path = Path.Combine(temp, "替换.png");
            using (var portrait = new Mat(new OpenCvSharp.Size(100, 200), MatType.CV_8UC3, Scalar.All(20))) SavePng(portrait, path);
            Assert.Equal(.5, GradientItemFactory.Aspect(path), 3);
            using (var landscape = new Mat(new OpenCvSharp.Size(200, 100), MatType.CV_8UC3, Scalar.All(30))) SavePng(landscape, path);
            File.SetLastWriteTimeUtc(path, DateTime.UtcNow.AddSeconds(2));
            Assert.Equal(2, GradientItemFactory.Aspect(path), 3);
        }
        finally { TestAssets.Cleanup(temp); }
    }

    [Fact]
    public void JpegSave_ReplacesExistingFile_WithoutTemporaryLeftovers()
    {
        var temp = TestAssets.NewTemp("原子图片");
        try
        {
            var path = Path.Combine(temp, "结果.jpg");
            using (var black = new Mat(new OpenCvSharp.Size(20, 20), MatType.CV_8UC3, Scalar.All(0)))
                ImageDetectionService.SaveJpeg(black, path);
            using (var red = new Mat(new OpenCvSharp.Size(20, 20), MatType.CV_8UC3, new Scalar(0, 0, 255)))
                ImageDetectionService.SaveJpeg(red, path);
            using var decoded = Cv2.ImDecode(File.ReadAllBytes(path), ImreadModes.Color);
            Assert.True(decoded.At<Vec3b>(0, 0)[2] > 200);
            Assert.Empty(Directory.EnumerateFiles(temp, "*.tmp-*"));
        }
        finally { TestAssets.Cleanup(temp); }
    }

    [Fact]
    public void GraphicsAdapterPreference_PrefersNvidiaWhenPresent()
    {
        var adapters = GraphicsAdapterService.GetHardwareAdapters();
        if (adapters.Count == 0) return; // A machine without a DXGI hardware adapter has nothing to select.
        var selected = GraphicsAdapterService.SelectPreferredAdapter();
        Assert.NotNull(selected);
        Assert.Contains(selected, adapters);
        if (adapters.Any(a => a.VendorId == 0x10DE)) Assert.Equal(0x10DEu, selected.VendorId);
    }

    [Fact]
    public void OutputPath_FollowsSourceDirectoryByDefault()
    {
        var temp = TestAssets.NewTemp("输出路径");
        try
        {
            var source = Path.Combine(temp, "样品", "15.mp4");
            Directory.CreateDirectory(Path.GetDirectoryName(source)!);
            File.WriteAllText(source, "x");
            var now = new DateTime(2026, 12, 9, 10, 30, 0);
            var beside = OutputPathResolver.ForVideo(source, "abc123", "0123456789abcdef", new AppSettings(), now);
            Assert.StartsWith(Path.Combine(temp, "样品", OutputPathResolver.VideoFolderName), beside, StringComparison.Ordinal);
            Assert.Contains("20261209_103000_abc123", beside, StringComparison.Ordinal);
            Assert.EndsWith("15_012345", beside, StringComparison.Ordinal);

            var custom = OutputPathResolver.ForVideo(source, "abc123", "0123456789abcdef",
                new AppSettings { OutputBesideSource = false, OutputRoot = Path.Combine(temp, "统一") }, now);
            Assert.StartsWith(Path.Combine(temp, "统一"), custom, StringComparison.Ordinal);

            var image = OutputPathResolver.ForImage(source, "session1");
            Assert.Equal(Path.Combine(temp, "样品", OutputPathResolver.ImageFolderName, "session1"), image);
            Assert.Equal("a_b", OutputPathResolver.SafeName("a:b"));
        }
        finally { TestAssets.Cleanup(temp); }
    }

    [Fact]
    public void CreateBatch_WritesOutputsBesideEachSourceVideo()
    {
        var temp = TestAssets.NewTemp("批次路径");
        try
        {
            var store = new WorkspaceStore(Path.Combine(temp, "workspace"));
            var engine = new ExtractionEngine(store, new FFmpegService(TestAssets.FFmpeg, TestAssets.FFprobe),
                new YoloDetector(TestAssets.Model));
            var sources = new[] { "15.mp4", "150.mp4" }.Select(name =>
            {
                var dir = Path.Combine(temp, name);
                Directory.CreateDirectory(dir);
                var path = Path.Combine(dir, name);
                File.Copy(TestAssets.Asset(name), path, true);
                return path;
            }).ToArray();
            var batch = engine.CreateBatch(sources, new AppSettings { OutputBesideSource = true });
            var tasks = store.LoadTasks().Where(t => t.BatchId == batch.Id).ToList();
            Assert.Equal(2, tasks.Count);
            foreach (var task in tasks)
            {
                Assert.StartsWith(Path.Combine(Path.GetDirectoryName(task.SourcePath)!, OutputPathResolver.VideoFolderName),
                    task.OutputDirectory, StringComparison.Ordinal);
                Assert.True(Directory.Exists(task.OutputDirectory));
            }
            // One submission must stay a single batch row even when videos live in different folders.
            Assert.Single(store.LoadBatches());
        }
        finally { TestAssets.Cleanup(temp); }
    }

    private static Mat SyntheticCuvette(int width, int height, OpenCvSharp.Rect liquid)
    {
        var image = new Mat(new OpenCvSharp.Size(width, height), MatType.CV_8UC3, Scalar.All(0));
        Cv2.Rectangle(image, liquid, new Scalar(0, 220, 240), -1);
        return image;
    }

    private static void SavePng(Mat image, string path)
    {
        Cv2.ImEncode(".png", image, out var bytes);
        File.WriteAllBytes(path, bytes);
    }

    private static List<(int Width, int Bottom)> LiquidRuns(byte[] pixels, int width, int height)
    {
        var active = new bool[width];
        for (var x = 0; x < width; x++)
            for (var y = 0; y < height; y++)
                if (pixels[y * width + x] != 0) { active[x] = true; break; }
        var runs = new List<(int Start, int End)>();
        var start = -1;
        for (var x = 0; x <= width; x++)
        {
            if (x < width && active[x]) { if (start < 0) start = x; }
            else if (start >= 0) { runs.Add((start, x - 1)); start = -1; }
        }
        var result = new List<(int Width, int Bottom)>();
        foreach (var run in runs.Where(r => r.End - r.Start > 5))
        {
            var minX = width; var maxX = -1; var maxY = -1;
            for (var x = run.Start; x <= run.End; x++)
            for (var y = 0; y < height; y++)
                if (pixels[y * width + x] != 0) { minX = Math.Min(minX, x); maxX = Math.Max(maxX, x); maxY = Math.Max(maxY, y); }
            if (maxX >= 0) result.Add((maxX - minX + 1, maxY));
        }
        return result;
    }
}
