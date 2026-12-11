using CuvetteStudio.Core.Models;
using OpenCvSharp;

namespace CuvetteStudio.Core.Services;

public sealed class ExtractionEngine
{
    private readonly WorkspaceStore _store;
    private readonly FFmpegService _ffmpeg;
    private readonly YoloDetector _detector;
    private readonly SmartFrameSelector _selector = new();

    public ExtractionEngine(WorkspaceStore store, FFmpegService ffmpeg, YoloDetector detector)
    {
        _store = store;
        _ffmpeg = ffmpeg;
        _detector = detector;
    }

    public BatchRecord CreateBatch(IEnumerable<string> files, AppSettings settings)
    {
        var batch = new BatchRecord { Name = "提取批次 " + DateTime.Now.ToString("yyyy-MM-dd HH:mm") };
        var createdAt = DateTime.Now;
        var parallel = Math.Clamp(settings.MaxParallelVideos, 1, 4);
        foreach (var file in files.Where(File.Exists).Distinct(StringComparer.OrdinalIgnoreCase))
        {
            var id = Guid.NewGuid().ToString("N");
            var task = new VideoTask
            {
                Id = id, BatchId = batch.Id, SourcePath = Path.GetFullPath(file),
                FileName = Path.GetFileName(file), RequestedFrames = Math.Clamp(settings.FrameCount, 1, 500),
                CropEnabled = settings.CropEnabled, Concentration = ConcentrationParser.Parse(file),
                OutputDirectory = OutputPathResolver.ForVideo(file, batch.Id, id, settings, createdAt),
                Stage = $"排队中 · 最多同时处理 {parallel} 个视频"
            };
            Directory.CreateDirectory(task.OutputDirectory);
            _store.SaveTask(task);
            batch.TaskIds.Add(task.Id);
        }
        if (batch.TaskIds.Count == 0) throw new InvalidOperationException("没有可处理的视频文件");
        _store.SaveBatch(batch);
        return batch;
    }

    public async Task ProcessBatchAsync(string batchId, AppSettings settings,
        Action<VideoTask>? onUpdate = null, CancellationToken ct = default)
    {
        var tasks = _store.LoadTasks().Where(t => t.BatchId == batchId && !t.IsTerminal).ToList();
        using var semaphore = new SemaphoreSlim(Math.Clamp(settings.MaxParallelVideos, 1, 4));
        var jobs = tasks.Select(async task =>
        {
            await semaphore.WaitAsync(ct);
            try { await ProcessTaskAsync(task, settings, onUpdate, ct); }
            finally { semaphore.Release(); }
        });
        try
        {
            await Task.WhenAll(jobs);
        }
        catch (OperationCanceledException)
        {
            foreach (var task in tasks.Where(t => !t.IsTerminal && t.Status != VideoTaskStatus.Paused))
            {
                task.Status = VideoTaskStatus.Paused;
                task.Stage = "已暂停，可继续处理";
                _store.SaveTask(task);
                onUpdate?.Invoke(task);
            }
            throw;
        }
    }

    public async Task ProcessTaskAsync(VideoTask task, AppSettings settings,
        Action<VideoTask>? onUpdate = null, CancellationToken ct = default)
    {
        var updateGate = new object();
        var lastSavedStage = "";
        var lastSavedProgress = -1.0;
        var lastSavedAt = DateTime.UtcNow;
        void Update(string stage, double progress)
        {
            lock (updateGate)
            {
                task.Stage = stage;
                task.Progress = Math.Clamp(progress, 0, 1);
                var now = DateTime.UtcNow;
                var stageChanged = !string.Equals(stage, lastSavedStage, StringComparison.Ordinal);
                var important = task.Progress >= 1 || task.Status is VideoTaskStatus.Paused or VideoTaskStatus.Failed;
                // FFmpeg can report several times per second. Avoid rewriting JSON and refreshing
                // the DataGrid for every tiny delta while still saving every stage transition.
                if (!stageChanged && !important && task.Progress - lastSavedProgress < 0.01 &&
                    now - lastSavedAt < TimeSpan.FromMilliseconds(750)) return;
                _store.SaveTask(task);
                lastSavedStage = stage;
                lastSavedProgress = task.Progress;
                lastSavedAt = now;
                onUpdate?.Invoke(task);
            }
        }
        task.Status = VideoTaskStatus.Processing;
        task.Error = "";
        Update("读取视频信息", 0.01);
        try
        {
            if (!File.Exists(task.SourcePath)) throw new FileNotFoundException("源视频已移动或删除，请重新选择该文件", task.SourcePath);
            Directory.CreateDirectory(task.FramesDirectory);
            if (task.CropEnabled)
            {
                Directory.CreateDirectory(task.CropsDirectory);
                Directory.CreateDirectory(task.LabelsDirectory);
            }
            var existingFrames = task.FrameFiles.Where(File.Exists).ToList();
            if (existingFrames.Count < task.RequestedFrames)
            {
                var info = await _ffmpeg.ProbeAsync(task.SourcePath, ct);
                var candidateTarget = Math.Clamp(Math.Max(task.RequestedFrames * settings.CandidateMultiplier,
                    settings.CandidateFloor), task.RequestedFrames, settings.CandidateCap);
                if (info.TotalFrames > 0) candidateTarget = Math.Min(candidateTarget, info.TotalFrames);
                var step = Math.Max(1, info.TotalFrames > 0 ? info.TotalFrames / Math.Max(1, candidateTarget) : 1);
                Update($"单遍解码候选帧（步长 {step}）", 0.04);
                IReadOnlyList<FrameRef> candidates;
                try
                {
                    candidates = await _ffmpeg.ExtractCandidatesAsync(task.SourcePath, info,
                        task.CandidatesDirectory, task.ThumbnailsDirectory, step, settings.JpegQuality,
                        settings.HardwareDecode, new Progress<double>(p => Update("单遍解码候选帧", 0.04 + p)), ct);
                }
                catch (OperationCanceledException) { throw; }
                catch (Exception ex)
                {
                    Update("ffmpeg 不可用，改用兼容解码", 0.06);
                    candidates = await ExtractWithOpenCvAsync(task.SourcePath, info, task.CandidatesDirectory,
                        task.ThumbnailsDirectory, step, ct);
                    task.Warning = "ffmpeg 采样失败后已使用兼容解码：" + ex.Message;
                }
                Update($"质量评分与稳定选帧（{candidates.Count} 个候选）", 0.60);
                var selection = await Task.Run(() => _selector.Select(candidates, task.RequestedFrames, ct: ct), ct);
                if (selection.Frames.Count == 0) throw new InvalidOperationException("没有选到有效帧，请检查视频内容");
                task.Warning = JoinWarnings(task.Warning, string.Join("；", selection.Warnings));
                var byIndex = candidates.GroupBy(c => c.SourceIndex).ToDictionary(g => g.Key, g => g.First());
                var middle = byIndex[selection.Frames[selection.Frames.Count / 2].SourceIndex];
                using (var sample = Cv2.ImDecode(await File.ReadAllBytesAsync(middle.FullPath, ct), ImreadModes.Color))
                {
                    if (!sample.Empty())
                    {
                        var orientation = OrientationService.ChooseRotation(sample, _detector, settings.Confidence);
                        task.ContentRotation = orientation.Rotation;
                        if (orientation.Detection is null)
                            task.Warning = JoinWarnings(task.Warning, orientation.Reason);
                    }
                }
                task.FrameFiles = new List<string>();
                task.CropFiles = new List<string>();
                task.LabelFiles = new List<string>();
                task.CropConsensus = null;
                var ordered = selection.Frames.OrderBy(f => f.SourceIndex).ToList();
                for (var i = 0; i < ordered.Count; i++)
                {
                    ct.ThrowIfCancellationRequested();
                    var selected = ordered[i];
                    var source = byIndex[selected.SourceIndex];
                    using var raw = Cv2.ImDecode(await File.ReadAllBytesAsync(source.FullPath, ct), ImreadModes.Color);
                    if (raw.Empty()) continue;
                    using var upright = YoloDetector.RotateImage(raw, task.ContentRotation);
                    var name = $"{OutputPathResolver.SafeName(Path.GetFileNameWithoutExtension(task.FileName))}_{selected.TimestampSeconds:000.000}s{selected.SourceIndex}f_{i + 1:000}.jpg";
                    var framePath = Path.Combine(task.FramesDirectory, name);
                    ImageDetectionService.SaveJpeg(upright, framePath, settings.JpegQuality);
                    task.FrameFiles.Add(framePath);
                    task.ExtractedFrames = task.FrameFiles.Count;
                    Update($"保存竖直帧 {i + 1}/{ordered.Count}", 0.62 + 0.18 * (i + 1) / ordered.Count);
                }
            }
            else
            {
                task.FrameFiles = existingFrames;
                task.ExtractedFrames = existingFrames.Count;
                Update("复用已提取帧，继续未完成的裁剪", 0.78);
            }

            if (task.CropEnabled)
                await CropFramesAsync(task, settings, Update, ct);
            task.ExtractedFrames = task.FrameFiles.Count;
            task.CroppedFrames = task.CropFiles.Count;
            CreateThumbnail(task);
            task.Status = string.IsNullOrWhiteSpace(task.Warning) ? VideoTaskStatus.Completed : VideoTaskStatus.CompletedWithWarnings;
            Update("处理完成", 1);
            CleanupCandidates(task);
        }
        catch (OperationCanceledException)
        {
            task.Status = VideoTaskStatus.Paused;
            Update("已暂停，可继续处理", task.Progress);
        }
        catch (Exception ex)
        {
            task.Status = VideoTaskStatus.Failed;
            task.Error = ex.Message;
            Update("处理失败，可修复后重试（无需重新上传）", task.Progress);
        }
    }

    private async Task CropFramesAsync(VideoTask task, AppSettings settings,
        Action<string, double> update, CancellationToken ct)
    {
        update("计算统一裁剪框", 0.80);
        var consensus = task.CropConsensus;
        var reliableConsensus = consensus is not null;
        if (consensus is null)
        {
            var sampleCount = Math.Min(5, task.FrameFiles.Count);
            var samples = Enumerable.Range(0, sampleCount).Select(i => task.FrameFiles[
                (int)Math.Round(i * (task.FrameFiles.Count - 1) / (double)Math.Max(1, sampleCount - 1))]).Distinct().ToList();
            var sampleBoxes = new List<Detection>();
            var sampleWidth = 0;
            var sampleHeight = 0;
            foreach (var path in samples)
            {
                ct.ThrowIfCancellationRequested();
                using var image = Cv2.ImDecode(await File.ReadAllBytesAsync(path, ct), ImreadModes.Color);
                if (image.Empty()) continue;
                sampleWidth = image.Width; sampleHeight = image.Height;
                var detections = _detector.Detect(image, new[] { 0 }, new[] { 1.0 }, settings.Confidence, settings.Iou);
                if (detections.Count == 0)
                    detections = _detector.Detect(image, new[] { 0, 90, 180, 270 }, new[] { 1.0, 0.75, 1.3 }, settings.Confidence, settings.Iou);
                var best = detections.OrderByDescending(d => d.Confidence).FirstOrDefault();
                if (best is not null) sampleBoxes.Add(best);
            }
            consensus = OrientationService.ConsensusBox(sampleBoxes, sampleWidth, sampleHeight);
            reliableConsensus = consensus is not null && sampleBoxes.Count >= Math.Min(2, samples.Count);
            task.CropConsensus = reliableConsensus ? consensus : null;
            update(reliableConsensus ? "统一裁剪框已保存" : "统一框不可用，将逐帧识别", 0.81);
        }

        task.CropFiles = task.CropFiles.Where(File.Exists).Distinct(StringComparer.OrdinalIgnoreCase).ToList();
        task.LabelFiles = task.LabelFiles.Where(File.Exists).Distinct(StringComparer.OrdinalIgnoreCase).ToList();
        var existingCrops = task.CropFiles.ToHashSet(StringComparer.OrdinalIgnoreCase);
        var existingLabels = task.LabelFiles.ToHashSet(StringComparer.OrdinalIgnoreCase);
        for (var i = 0; i < task.FrameFiles.Count; i++)
        {
            ct.ThrowIfCancellationRequested();
            var path = task.FrameFiles[i];
            var cropPath = Path.Combine(task.CropsDirectory, Path.GetFileName(path));
            var labelPath = Path.Combine(task.LabelsDirectory, Path.GetFileNameWithoutExtension(path) + ".txt");
            if (existingCrops.Contains(cropPath) && existingLabels.Contains(labelPath)) continue;
            using var image = Cv2.ImDecode(await File.ReadAllBytesAsync(path, ct), ImreadModes.Color);
            if (image.Empty()) continue;
            Detection? box = reliableConsensus ? consensus : null;
            if (box is null)
            {
                var detections = _detector.Detect(image, new[] { 0 }, new[] { 1.0 }, settings.Confidence, settings.Iou);
                if (detections.Count == 0)
                    detections = _detector.Detect(image, new[] { 0, 90, 180, 270 }, new[] { 1.0, 0.75, 1.3 }, settings.Confidence, settings.Iou);
                box = detections.OrderByDescending(d => d.Confidence).FirstOrDefault();
            }
            if (box is null)
            {
                task.Warning = JoinWarnings(task.Warning, $"{Path.GetFileName(path)} 未检出比色皿");
                continue;
            }
            var rect = ImageDetectionService.RectFromDetection(box, image.Width, image.Height);
            if (rect.Width < 32 || rect.Height < 32) continue;
            if (!existingCrops.Contains(cropPath))
            {
                using var raw = new Mat(image, rect);
                using var upright = OrientationService.EnsureUprightCrop(raw);
                ImageDetectionService.SaveJpeg(upright, cropPath, settings.JpegQuality);
                task.CropFiles.Add(cropPath);
                existingCrops.Add(cropPath);
            }
            if (!existingLabels.Contains(labelPath))
            {
                var cx = (rect.X + rect.Width / 2.0) / image.Width;
                var cy = (rect.Y + rect.Height / 2.0) / image.Height;
                var label = FormattableString.Invariant($"0 {cx:0.########} {cy:0.########} {rect.Width / (double)image.Width:0.########} {rect.Height / (double)image.Height:0.########}");
                File.WriteAllText(labelPath, label + Environment.NewLine, new System.Text.UTF8Encoding(false));
                task.LabelFiles.Add(labelPath);
                existingLabels.Add(labelPath);
            }
            task.CroppedFrames = task.CropFiles.Count;
            update($"YOLO 裁剪 {i + 1}/{task.FrameFiles.Count}", 0.82 + 0.16 * (i + 1) / task.FrameFiles.Count);
        }
        if (task.CropFiles.Count == 0) task.Warning = JoinWarnings(task.Warning, "未生成 YOLO 裁剪图，已保留提取帧");
    }

    private static async Task<IReadOnlyList<FrameRef>> ExtractWithOpenCvAsync(string path, VideoInfo info,
        string fullDir, string thumbDir, int step, CancellationToken ct)
    {
        Directory.CreateDirectory(fullDir); Directory.CreateDirectory(thumbDir);
        return await Task.Run(() =>
        {
            var result = new List<FrameRef>();
            using var capture = new VideoCapture(path);
            if (!capture.IsOpened()) throw new InvalidOperationException("OpenCV 也无法打开视频");
            var index = 0;
            var candidate = 0;
            while (!ct.IsCancellationRequested)
            {
                if (!capture.Grab()) break;
                if (index++ % step != 0) continue;
                using var frame = new Mat();
                if (!capture.Retrieve(frame) || frame.Empty()) continue;
                var name = $"c_{candidate + 1:00000}.jpg";
                var full = Path.Combine(fullDir, name);
                var thumb = Path.Combine(thumbDir, name);
                ImageDetectionService.SaveJpeg(frame, full, 92);
                using var small = new Mat();
                var size = FFmpegService.ThumbnailSize(frame.Width, frame.Height, 320);
                Cv2.Resize(frame, small, new OpenCvSharp.Size(size.Width, size.Height), 0, 0, InterpolationFlags.Area);
                ImageDetectionService.SaveJpeg(small, thumb, 85);
                result.Add(new FrameRef(index - 1, (index - 1) / Math.Max(1, info.Fps), full, thumb));
                candidate++;
            }
            ct.ThrowIfCancellationRequested();
            return (IReadOnlyList<FrameRef>)result;
        }, ct);
    }

    private static void CreateThumbnail(VideoTask task)
    {
        var source = task.CropFiles.FirstOrDefault(File.Exists) ?? task.FrameFiles.FirstOrDefault(File.Exists);
        if (source is null) return;
        using var image = Cv2.ImDecode(File.ReadAllBytes(source), ImreadModes.Color);
        if (image.Empty()) return;
        using var small = new Mat();
        var scale = Math.Min(1, 480 / (double)Math.Max(image.Width, image.Height));
        Cv2.Resize(image, small, new OpenCvSharp.Size(Math.Max(1, (int)(image.Width * scale)), Math.Max(1, (int)(image.Height * scale))), 0, 0, InterpolationFlags.Area);
        ImageDetectionService.SaveJpeg(small, Path.Combine(task.OutputDirectory, "preview.jpg"), 90);
    }

    private static void CleanupCandidates(VideoTask task)
    {
        foreach (var dir in new[] { task.CandidatesDirectory, task.ThumbnailsDirectory })
            try { if (Directory.Exists(dir)) Directory.Delete(dir, true); } catch { /* retain for manual recovery */ }
    }

    private static string JoinWarnings(string old, string addition)
    {
        if (string.IsNullOrWhiteSpace(addition)) return old;
        return string.Join("；", (old + "；" + addition).Split('；',
            StringSplitOptions.RemoveEmptyEntries | StringSplitOptions.TrimEntries).Distinct());
    }
}
