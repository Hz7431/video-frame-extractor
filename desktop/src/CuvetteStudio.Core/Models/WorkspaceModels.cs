namespace CuvetteStudio.Core.Models;

public enum VideoTaskStatus
{
    Queued,
    Processing,
    Paused,
    Interrupted,
    Completed,
    CompletedWithWarnings,
    Failed,
    Cancelled
}

public sealed class VideoTask
{
    public string Id { get; set; } = Guid.NewGuid().ToString("N");
    public string BatchId { get; set; } = "";
    public string SourcePath { get; set; } = "";
    public string FileName { get; set; } = "";
    public string OutputDirectory { get; set; } = "";
    public VideoTaskStatus Status { get; set; } = VideoTaskStatus.Queued;
    public int RequestedFrames { get; set; } = 20;
    public int ExtractedFrames { get; set; }
    public int CroppedFrames { get; set; }
    public double Progress { get; set; }
    public string Stage { get; set; } = "等待处理";
    public string Error { get; set; } = "";
    public string Warning { get; set; } = "";
    public double? Concentration { get; set; }
    public bool CropEnabled { get; set; } = true;
    public int ContentRotation { get; set; }
    public long DurationMs { get; set; }
    public DateTime CreatedUtc { get; set; } = DateTime.UtcNow;
    public DateTime UpdatedUtc { get; set; } = DateTime.UtcNow;
    public List<string> FrameFiles { get; set; } = new();
    public List<string> CropFiles { get; set; } = new();
    public List<string> LabelFiles { get; set; } = new();
    public Detection? CropConsensus { get; set; }

    public string DisplayConcentration => Concentration.HasValue
        ? Concentration.Value.ToString("0.########", System.Globalization.CultureInfo.InvariantCulture)
        : "未识别";

    public string StatusText => Status switch
    {
        VideoTaskStatus.Queued => "等待中",
        VideoTaskStatus.Processing => "处理中",
        VideoTaskStatus.Paused => "已暂停",
        VideoTaskStatus.Interrupted => "可继续",
        VideoTaskStatus.Completed => "成功",
        VideoTaskStatus.CompletedWithWarnings => "成功（有警告）",
        VideoTaskStatus.Failed => "失败",
        VideoTaskStatus.Cancelled => "已取消",
        _ => Status.ToString()
    };

    public string FrameCropDisplay => CropEnabled ? $"{ExtractedFrames} / {CroppedFrames}" : ExtractedFrames.ToString();

    public string FramesDirectory => Path.Combine(OutputDirectory, "frames");
    public string CropsDirectory => Path.Combine(OutputDirectory, "crops");
    public string LabelsDirectory => Path.Combine(OutputDirectory, "labels");
    public string CandidatesDirectory => Path.Combine(OutputDirectory, ".candidates");
    public string ThumbnailsDirectory => Path.Combine(OutputDirectory, ".thumbnails");

    public bool IsTerminal => Status is VideoTaskStatus.Completed
        or VideoTaskStatus.CompletedWithWarnings or VideoTaskStatus.Failed
        or VideoTaskStatus.Cancelled;

    public bool CanResume => Status is VideoTaskStatus.Paused
        or VideoTaskStatus.Interrupted or VideoTaskStatus.Failed;
}

public sealed class BatchRecord
{
    public string Id { get; set; } = Guid.NewGuid().ToString("N")[..16];
    public string Name { get; set; } = "";
    public DateTime CreatedUtc { get; set; } = DateTime.UtcNow;
    public DateTime UpdatedUtc { get; set; } = DateTime.UtcNow;
    public List<string> TaskIds { get; set; } = new();
}

public sealed class AppSettings
{
    public int FrameCount { get; set; } = 20;
    public bool CropEnabled { get; set; } = true;
    public bool UseGpu { get; set; }
    public bool HardwareDecode { get; set; } = true;
    public int JpegQuality { get; set; } = 95;
    public int CandidateFloor { get; set; } = 120;
    public int CandidateMultiplier { get; set; } = 10;
    public int CandidateCap { get; set; } = 600;
    public int MaxParallelVideos { get; set; } = 2;
    public double Confidence { get; set; } = 0.35;
    public double Iou { get; set; } = 0.45;
    public string OutputRoot { get; set; } = "";
    public bool OutputBesideSource { get; set; } = true;
    public string LiquidMode { get; set; } = "warm";
    public string GradientBackground { get; set; } = "dark";
    public int GradientScale { get; set; } = 2;
}

public sealed record VideoInfo(
    int Width,
    int Height,
    int TotalFrames,
    double Fps,
    double DurationSeconds,
    string Codec,
    int Rotation);

public sealed record FrameRef(int SourceIndex, double TimestampSeconds, string FullPath, string ThumbPath);

public sealed record SelectedFrame(int SourceIndex, double TimestampSeconds, double Quality, double Similarity);

public sealed record Detection(double X1, double Y1, double X2, double Y2, double Confidence, int Rotation = 0)
{
    public double Width => Math.Max(0, X2 - X1);
    public double Height => Math.Max(0, Y2 - Y1);
    public double Area => Width * Height;
    public double Aspect => Height > 0 ? Width / Height : 0;
}

public sealed class GradientOptions
{
    public string Unit { get; set; } = "μM";
    public string LabelPosition { get; set; } = "below";
    public string Background { get; set; } = "dark";
    public string LiquidMode { get; set; } = "warm";
    public string Align { get; set; } = "cuvette";
    /// <summary>Move every liquid surface onto one line (layout only).</summary>
    public bool SurfaceAlign { get; set; } = true;
    public int FontSize { get; set; } = 30;
    public int Scale { get; set; } = 2;
    public int Gap { get; set; } = 14;
}

public sealed record GradientItem(string ImagePath, double Concentration, string Label, int Rotate = 0);

/// <summary>
/// Render outcome.  <c>ContentAligned</c> / <c>ContentFallback</c> count the panels whose
/// reference (body or liquid column) could be measured; the <c>Body*</c> counters describe how
/// the whole-cuvette alignment treated them (cropped at the top, stretched, or padded because
/// the source crop never contained the rest of the cuvette).
/// </summary>
public sealed record GradientResult(string Path, int Width, int Height, int ContentAligned, int ContentFallback,
    int BodyAligned = 0, int BodyCropped = 0, int BodyPadded = 0, int BodyStretched = 0,
    int SurfaceAligned = 0, double SurfaceShiftMax = 0);

public sealed record DetectImageResult(
    string SourcePath,
    string AnnotatedPath,
    IReadOnlyList<Detection> Detections,
    IReadOnlyList<string> CropFiles,
    string Error = "",
    int MergedBoxes = 0);
