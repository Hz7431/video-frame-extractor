using CuvetteStudio.Core.Models;
using Microsoft.ML.OnnxRuntime;
using Microsoft.ML.OnnxRuntime.Tensors;
using OpenCvSharp;

namespace CuvetteStudio.Core.Services;

/// <summary>Lazy, thread-safe YOLOv5/v8 ONNX detector with rotation/scale rescue.</summary>
public sealed class YoloDetector : IDisposable
{
    private readonly string _modelPath;
    private bool _requestGpu;
    private readonly object _gate = new();
    private InferenceSession? _session;
    private string? _inputName;
    private bool _disposed;

    public int InputSize { get; }
    public string ActiveProvider { get; private set; }
    public string ProviderDetail { get; private set; } = "尚未加载模型";
    public static bool IsGpuBuild =>
#if DIRECTML
        true;
#else
        false;
#endif

    public YoloDetector(string modelPath, bool useGpu = false, int inputSize = 640)
    {
        _modelPath = modelPath;
        _requestGpu = useGpu;
        InputSize = inputSize;
        ActiveProvider = "CPU";
    }

    public bool RequestedGpu => _requestGpu;

    public void SetUseGpu(bool useGpu)
    {
        lock (_gate)
        {
            ObjectDisposedException.ThrowIf(_disposed, this);
            var requested = IsGpuBuild && useGpu;
            if (_requestGpu == requested) return;
            _requestGpu = requested;
            _session?.Dispose();
            _session = null;
            _inputName = null;
            ActiveProvider = "CPU";
            ProviderDetail = requested ? "DirectML 将在下一次识别时加载" : "已切换为 CPU，下一次识别生效";
        }
    }

    public void EnsureReady()
    {
        lock (_gate)
        {
            ObjectDisposedException.ThrowIf(_disposed, this);
            EnsureLoaded();
        }
    }
    private static SessionOptions CreateOptions() => new()
    {
        GraphOptimizationLevel = GraphOptimizationLevel.ORT_ENABLE_ALL,
        IntraOpNumThreads = Math.Max(1, Math.Min(4, Environment.ProcessorCount / 2)),
        InterOpNumThreads = 1,
        LogSeverityLevel = OrtLoggingLevel.ORT_LOGGING_LEVEL_WARNING
    };

    private void EnsureLoaded()
    {
        if (_session is not null) return;
        if (!File.Exists(_modelPath)) throw new FileNotFoundException("未找到比色皿模型，请确认程序 runtime 目录完整", _modelPath);
        using var options = CreateOptions();
        var gpuError = "";
#if DIRECTML
        if (_requestGpu)
        {
            try
            {
                var adapter = GraphicsAdapterService.SelectPreferredAdapter();
                using var gpuOptions = CreateOptions();
                gpuOptions.AppendExecutionProvider_DML(adapter?.Index ?? 0);
                _session = new InferenceSession(_modelPath, gpuOptions);
                ActiveProvider = "DirectML GPU";
                ProviderDetail = adapter is null
                    ? "ONNX Runtime · DirectML · 设备 0（未能读取显卡名称）"
                    : $"ONNX Runtime · DirectML · {adapter.Name} · 设备 {adapter.Index}";
            }
            catch (Exception ex)
            {
                _session?.Dispose();
                _session = null;
                gpuError = ex.Message;
            }
        }
#endif
        if (_session is null)
        {
            _session = new InferenceSession(_modelPath, options);
            ActiveProvider = "CPU";
            ProviderDetail = IsGpuBuild && _requestGpu
                ? "GPU 初始化失败，已自动回退 CPU：" + gpuError
                : $"ONNX Runtime · CPU · {options.IntraOpNumThreads} 线程";
        }
        _inputName = _session.InputMetadata.Keys.First();
    }

    public IReadOnlyList<Detection> Detect(Mat bgr, IReadOnlyList<int>? rotations = null,
        IReadOnlyList<double>? scales = null, double confidence = 0.35, double iou = 0.45)
    {
        if (bgr is null || bgr.Empty()) return Array.Empty<Detection>();
        rotations ??= new[] { 0 };
        scales ??= new[] { 1.0 };
        var found = new List<Detection>();
        lock (_gate)
        {
            ObjectDisposedException.ThrowIf(_disposed, this);
            EnsureLoaded();
            var stop = false;
            foreach (var rotation in rotations.OrderBy(r => r != 0).ThenBy(r => r))
            {
            foreach (var zoom in scales.OrderBy(s => s != 1.0).ThenBy(s => s))
            {
                using var scaled = ScaleImage(bgr, zoom, out var scaleInfo);
                using var view = RotateImage(scaled, rotation);
                var raw = Forward(view, out var scale, out var padX, out var padY);
                var detections = Postprocess(raw.Data, raw.Dimensions, scale, padX, padY,
                    view.Width, view.Height, confidence, iou);
                foreach (var det in detections)
                {
                    var inScaled = MapThroughScale(det, scaleInfo, bgr.Width, bgr.Height, zoom);
                    var inOriginal = MapBoxToOriginal(inScaled, rotation, bgr.Width, bgr.Height);
                    found.Add(inOriginal with { Rotation = rotation });
                }
                // Rescue passes stop as soon as a reliable result is available.
                if (rotations.Count * scales.Count > 1 && detections.Any(d => d.Confidence >= Math.Max(0.55, confidence)))
                { stop = true; break; }
            }
            if (stop) break;
            }
        }
        return Nms(found, confidence, iou);
    }

    private RawOutput Forward(Mat image, out double scale, out int padX, out int padY)
    {
        scale = Math.Min(InputSize / (double)image.Width, InputSize / (double)image.Height);
        var nw = Math.Max(1, (int)Math.Round(image.Width * scale));
        var nh = Math.Max(1, (int)Math.Round(image.Height * scale));
        using var resized = new Mat();
        Cv2.Resize(image, resized, new OpenCvSharp.Size(nw, nh), 0, 0, InterpolationFlags.Linear);
        using var canvas = new Mat(new OpenCvSharp.Size(InputSize, InputSize), MatType.CV_8UC3, new Scalar(114, 114, 114));
        padX = (InputSize - nw) / 2;
        padY = (InputSize - nh) / 2;
        using var roi = canvas[new OpenCvSharp.Rect(padX, padY, nw, nh)];
        resized.CopyTo(roi);
        using var blob = OpenCvSharp.Dnn.CvDnn.BlobFromImage(canvas, 1.0 / 255.0, new OpenCvSharp.Size(InputSize, InputSize), new Scalar(), true, false);
        var values = new float[3 * InputSize * InputSize];
        if (!blob.IsContinuous() || blob.Total() != values.Length)
            throw new InvalidOperationException("ONNX 输入 blob 不是预期的连续 CHW 浮点布局");
        System.Runtime.InteropServices.Marshal.Copy(blob.Data, values, 0, values.Length);
        var inputTensor = new DenseTensor<float>(values.AsMemory(), new[] { 1, 3, InputSize, InputSize }.AsSpan());
        var input = NamedOnnxValue.CreateFromTensor(_inputName!, inputTensor);
        using var results = _session!.Run(new[] { input });
        var first = results.First();
        var tensor = first.AsTensor<float>();
        return new RawOutput(tensor.ToArray(), tensor.Dimensions.ToArray());
    }

    public static IReadOnlyList<Detection> Postprocess(float[] raw, IReadOnlyList<int> dimensions,
        double scale, int padX, int padY, int imageWidth, int imageHeight,
        double confidence = 0.35, double iou = 0.45)
    {
        if (raw.Length == 0 || dimensions.Count < 2) return Array.Empty<Detection>();
        var d0 = dimensions[^2];
        var d1 = dimensions[^1];
        bool rowsMajor;
        int rows, cols;
        if (d0 <= 128 && d1 > d0) { rowsMajor = false; rows = d1; cols = d0; }
        else { rowsMajor = true; rows = d0; cols = d1; }
        if (cols < 5 || rows <= 0) return Array.Empty<Detection>();
        var candidates = new List<Detection>(Math.Min(rows, 128));
        for (var row = 0; row < rows; row++)
        {
            double best = 0;
            var classCount = rowsMajor ? cols - 5 : cols - 4;
            for (var c = 0; c < classCount; c++)
            {
                var score = Value(raw, rowsMajor, row, rows, cols, (rowsMajor ? 5 : 4) + c);
                if (rowsMajor) score *= Value(raw, true, row, rows, cols, 4);
                if (score > best) best = score;
            }
            if (best < confidence) continue;
            var cx = Value(raw, rowsMajor, row, rows, cols, 0);
            var cy = Value(raw, rowsMajor, row, rows, cols, 1);
            var w = Value(raw, rowsMajor, row, rows, cols, 2);
            var h = Value(raw, rowsMajor, row, rows, cols, 3);
            var x1 = Math.Clamp((cx - w / 2 - padX) / scale, 0, imageWidth);
            var y1 = Math.Clamp((cy - h / 2 - padY) / scale, 0, imageHeight);
            var x2 = Math.Clamp((cx + w / 2 - padX) / scale, 0, imageWidth);
            var y2 = Math.Clamp((cy + h / 2 - padY) / scale, 0, imageHeight);
            if (x2 - x1 >= 8 && y2 - y1 >= 8) candidates.Add(new Detection(x1, y1, x2, y2, best));
        }
        return Nms(candidates, confidence, iou);
    }

    private static double Value(float[] raw, bool rowsMajor, int row, int rows, int cols, int col)
        => rowsMajor ? raw[row * cols + col] : raw[col * rows + row];

    public static IReadOnlyList<Detection> Nms(IEnumerable<Detection> source, double confidence, double iou)
    {
        var remaining = source.Where(d => d.Confidence >= confidence && d.Area > 0)
            .OrderByDescending(d => d.Confidence).ToList();
        var kept = new List<Detection>();
        while (remaining.Count > 0)
        {
            var best = remaining[0];
            kept.Add(best);
            remaining.RemoveAt(0);
            remaining.RemoveAll(d => Iou(best, d) > iou);
        }
        return kept;
    }

    public static double Iou(Detection a, Detection b)
    {
        var w = Math.Max(0, Math.Min(a.X2, b.X2) - Math.Max(a.X1, b.X1));
        var h = Math.Max(0, Math.Min(a.Y2, b.Y2) - Math.Max(a.Y1, b.Y1));
        var inter = w * h;
        return inter / Math.Max(1e-9, a.Area + b.Area - inter);
    }

    public static Mat RotateImage(Mat source, int rotation)
    {
        rotation = ((rotation % 360) + 360) % 360;
        if (rotation == 0) return source.Clone();
        var dest = new Mat();
        Cv2.Rotate(source, dest, rotation switch
        {
            90 => RotateFlags.Rotate90Counterclockwise,
            180 => RotateFlags.Rotate180,
            270 => RotateFlags.Rotate90Clockwise,
            _ => throw new ArgumentOutOfRangeException(nameof(rotation))
        });
        return dest;
    }

    private sealed record ScaleInfo(double Factor, int X, int Y, int ViewWidth, int ViewHeight);

    private static Mat ScaleImage(Mat source, double factor, out ScaleInfo info)
    {
        if (Math.Abs(factor - 1) < 1e-6) { info = new ScaleInfo(1, 0, 0, source.Width, source.Height); return source.Clone(); }
        if (factor > 1)
        {
            var cw = (int)Math.Round(source.Width / factor);
            var ch = (int)Math.Round(source.Height / factor);
            if (cw < 16 || ch < 16) { info = new ScaleInfo(1, 0, 0, source.Width, source.Height); return source.Clone(); }
            var x = (source.Width - cw) / 2;
            var y = (source.Height - ch) / 2;
            var dest = new Mat();
            using var roi = source[new OpenCvSharp.Rect(x, y, cw, ch)];
            Cv2.Resize(roi, dest, source.Size(), 0, 0, InterpolationFlags.Linear);
            info = new ScaleInfo(factor, x, y, source.Width, source.Height);
            return dest;
        }
        var bx = (int)Math.Round(source.Width * (1 / factor - 1) / 2);
        var by = (int)Math.Round(source.Height * (1 / factor - 1) / 2);
        var padded = new Mat();
        Cv2.CopyMakeBorder(source, padded, by, by, bx, bx, BorderTypes.Constant, Scalar.All(0));
        info = new ScaleInfo(factor, -bx, -by, padded.Width, padded.Height);
        return padded;
    }

    private static Detection MapThroughScale(Detection box, ScaleInfo info, int width, int height, double requestedFactor)
    {
        if (Math.Abs(info.Factor - 1) < 1e-6) return box;
        if (info.Factor > 1)
        {
            var f = info.Factor;
            return Clip(new Detection((box.X1 / f) + info.X, (box.Y1 / f) + info.Y,
                (box.X2 / f) + info.X, (box.Y2 / f) + info.Y, box.Confidence), width, height);
        }
        return Clip(new Detection(box.X1 + info.X, box.Y1 + info.Y,
            box.X2 + info.X, box.Y2 + info.Y, box.Confidence), width, height);
    }

    public static Detection MapBoxToOriginal(Detection box, int rotation, int width, int height)
    {
        rotation = ((rotation % 360) + 360) % 360;
        return rotation switch
        {
            0 => Clip(box, width, height),
            90 => Clip(new Detection(width - 1 - box.Y2, box.X1, width - 1 - box.Y1, box.X2, box.Confidence), width, height),
            180 => Clip(new Detection(width - 1 - box.X2, height - 1 - box.Y2, width - 1 - box.X1, height - 1 - box.Y1, box.Confidence), width, height),
            270 => Clip(new Detection(box.Y1, height - 1 - box.X2, box.Y2, height - 1 - box.X1, box.Confidence), width, height),
            _ => box
        };
    }

    private static Detection Clip(Detection b, int w, int h) => new(
        Math.Clamp(Math.Min(b.X1, b.X2), 0, w), Math.Clamp(Math.Min(b.Y1, b.Y2), 0, h),
        Math.Clamp(Math.Max(b.X1, b.X2), 0, w), Math.Clamp(Math.Max(b.Y1, b.Y2), 0, h), b.Confidence, b.Rotation);

    public void Dispose()
    {
        lock (_gate) { _session?.Dispose(); _session = null; _disposed = true; }
    }

    private sealed record RawOutput(float[] Data, int[] Dimensions);
}
