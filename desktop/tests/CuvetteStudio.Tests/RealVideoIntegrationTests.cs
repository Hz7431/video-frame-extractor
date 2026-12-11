using System.Diagnostics;
using System.IO.Compression;
using CuvetteStudio.Core.Models;
using CuvetteStudio.Core.Services;
using OpenCvSharp;
using Xunit;

namespace CuvetteStudio.Tests;

public sealed class RealVideoIntegrationTests
{
    [Fact]
    public async Task TwoVideos_BatchDetectionCropGradientResumeAndZip()
    {
        Assert.True(File.Exists(TestAssets.Model), "测试模型不存在：" + TestAssets.Model);
        Assert.True(File.Exists(TestAssets.FFmpeg), "测试 ffmpeg 不存在");
        var temp = TestAssets.NewTemp("完整流程");
        try
        {
            var store = new WorkspaceStore(Path.Combine(temp, "workspace"));
            var ffmpeg = new FFmpegService(TestAssets.FFmpeg, TestAssets.FFprobe);
            using var detector = new YoloDetector(TestAssets.Model, YoloDetector.IsGpuBuild);
            var engine = new ExtractionEngine(store, ffmpeg, detector);
            var settings = new AppSettings
            {
                FrameCount = 3, CropEnabled = true, OutputRoot = Path.Combine(temp, "输出"),
                OutputBesideSource = false,
                CandidateFloor = 12, CandidateMultiplier = 3, CandidateCap = 60,
                MaxParallelVideos = 1, HardwareDecode = false, JpegQuality = 92
            };
            var sw = Stopwatch.StartNew();
            var batch = engine.CreateBatch(new[] { TestAssets.Asset("15.mp4"), TestAssets.Asset("150.mp4") }, settings);
            await engine.ProcessBatchAsync(batch.Id, settings);
            if (YoloDetector.IsGpuBuild)
            {
                var adapter = GraphicsAdapterService.SelectPreferredAdapter();
                Assert.NotNull(adapter);
                Assert.Equal("DirectML GPU", detector.ActiveProvider);
                Assert.Contains(adapter.Name, detector.ProviderDetail);
            }
            sw.Stop();
            var tasks = store.LoadTasks().Where(t => t.BatchId == batch.Id).OrderBy(t => t.Concentration).ToList();
            Assert.Equal(2, tasks.Count);
            Assert.Equal(new double?[] { 15, 150 }, tasks.Select(t => t.Concentration).ToArray());
            foreach (var task in tasks)
            {
                Assert.True(task.Status is VideoTaskStatus.Completed or VideoTaskStatus.CompletedWithWarnings,
                    $"{task.FileName}: {task.Status} {task.Error} {task.Warning}");
                Assert.Equal(3, task.FrameFiles.Count(File.Exists));
                Assert.Equal(3, task.CropFiles.Count(File.Exists));
                Assert.Equal(3, task.ExtractedFrames);
                Assert.Equal(3, task.CroppedFrames);
                foreach (var crop in task.CropFiles)
                {
                    using var image = Cv2.ImDecode(File.ReadAllBytes(crop), ImreadModes.Color);
                    Assert.False(image.Empty());
                    Assert.True(image.Height > image.Width, "裁剪图没有竖直放置：" + crop);
                }
            }

            // A representative full frame must also work in the standalone image recognizer.
            var imageService = new ImageDetectionService(detector);
            var detected = await imageService.ProcessAsync(tasks[0].FrameFiles[0], Path.Combine(temp, "单图识别"));
            Assert.True(detected.Detections.Count > 0, "完整帧没有识别出比色皿");
            Assert.True(detected.CropFiles.Count > 0);
            Assert.True(File.Exists(detected.AnnotatedPath));

            var selection = GradientItemFactory.Create(tasks, "crop", "μM");
            Assert.Equal(2, selection.Items.Count);
            var gradientPath = Path.Combine(temp, "梯度.png");
            var gradient = new GradientRenderer().Render(selection.Items, gradientPath,
                new GradientOptions { Scale = 1, Align = "cuvette" });
            Assert.Equal(2, gradient.ContentAligned);
            Assert.True(new FileInfo(gradientPath).Length > 1000);

            var firstWrite = tasks[0].FrameFiles.ToDictionary(p => p, p => File.GetLastWriteTimeUtc(p));
            tasks[0].Status = VideoTaskStatus.Interrupted;
            await engine.ProcessTaskAsync(tasks[0], settings);
            Assert.True(tasks[0].Status is VideoTaskStatus.Completed or VideoTaskStatus.CompletedWithWarnings);
            Assert.All(firstWrite, pair => Assert.Equal(pair.Value, File.GetLastWriteTimeUtc(pair.Key)));

            var zip = Path.Combine(temp, "导出.zip");
            ImageDetectionService.ExportZip(tasks.SelectMany(t => t.FrameFiles.Concat(t.CropFiles).Concat(t.LabelFiles)), zip);
            using var archive = ZipFile.OpenRead(zip);
            Assert.Equal(18, archive.Entries.Count);
            Assert.Equal(18, archive.Entries.Select(e => e.FullName).Distinct(StringComparer.OrdinalIgnoreCase).Count());
            Assert.Contains(archive.Entries, e => e.FullName.Contains("/frames/"));
            Assert.Contains(archive.Entries, e => e.FullName.Contains("/crops/"));
            Assert.Contains(archive.Entries, e => e.FullName.Contains("/labels/"));

            var reportDir = Path.Combine(TestAssets.DesktopRoot, "test-results");
            Directory.CreateDirectory(reportDir);
            var reportPath = Path.Combine(reportDir, YoloDetector.IsGpuBuild ? "integration-gpu.json" : "integration-cpu.json");
            JsonFile.SaveAtomic(reportPath, new
            {
                PassedAt = DateTime.Now, ElapsedSeconds = Math.Round(sw.Elapsed.TotalSeconds, 3),
                Provider = detector.ActiveProvider, ProviderDetail = detector.ProviderDetail,
                BatchCount = 1, VideoCount = tasks.Count,
                Videos = tasks.Select(t => new { t.FileName, Frames = t.ExtractedFrames, Crops = t.CroppedFrames, t.Status, t.Warning }),
                Gradient = new { gradient.Width, gradient.Height, gradient.ContentAligned },
                ResumeReusedFrames = true, ZipEntries = archive.Entries.Count
            });
        }
        finally
        {
            if (Environment.GetEnvironmentVariable("CUVETTE_KEEP_TEST_OUTPUT") == "1")
            {
                var reportDir = Path.Combine(TestAssets.DesktopRoot, "test-results");
                Directory.CreateDirectory(reportDir);
                File.WriteAllText(Path.Combine(reportDir, "ui-seed-root.txt"), Path.Combine(temp, "workspace"));
            }
            else TestAssets.Cleanup(temp);
        }
    }
}
