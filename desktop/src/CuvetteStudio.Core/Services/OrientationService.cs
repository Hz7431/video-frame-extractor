using CuvetteStudio.Core.Models;
using OpenCvSharp;

namespace CuvetteStudio.Core.Services;

public static class OrientationService
{
    /// <summary>Pick one content rotation for the whole video (0/90/180/270 CCW degrees).</summary>
    public static (int Rotation, Detection? Detection, string Reason) ChooseRotation(
        Mat frame, YoloDetector detector, double confidence)
    {
        var candidates = new List<(int Rotation, Detection Detection)>();
        var zeroBest = detector.Detect(frame, new[] { 0 }, new[] { 1.0 }, confidence)
            .OrderByDescending(d => d.Confidence).FirstOrDefault();
        if (zeroBest is not null)
        {
            candidates.Add((0, zeroBest));
            if (zeroBest.Height >= zeroBest.Width && zeroBest.Confidence >= Math.Max(0.55, confidence) &&
                LiquidCenterY(frame, 0, zeroBest) >= 0.42)
                return (0, zeroBest, "比色皿已竖直，溶液在底部");
        }
        foreach (var rotation in new[] { 90, 180, 270 })
        {
            using var view = YoloDetector.RotateImage(frame, rotation);
            var best = detector.Detect(view, new[] { 0 }, new[] { 1.0 }, confidence)
                .OrderByDescending(d => d.Confidence).FirstOrDefault();
            if (best is not null) candidates.Add((rotation, best));
        }
        if (candidates.Count == 0) return (0, null, "未检测到比色皿，保留 ffmpeg 自动方向");
        var upright = candidates.Where(c => c.Detection.Height >= c.Detection.Width)
            .OrderByDescending(c => c.Detection.Confidence).ToList();
        if (upright.Count > 0)
        {
            var scored = upright.Select(c => new
            {
                c.Rotation,
                c.Detection,
                LiquidY = LiquidCenterY(frame, c.Rotation, c.Detection)
            }).ToList();
            var bottom = scored.Where(c => c.LiquidY >= 0.45)
                .OrderByDescending(c => c.Detection.Confidence).FirstOrDefault();
            if (bottom is not null)
                return (bottom.Rotation, bottom.Detection, "按液柱位置将比色皿转正，溶液在底部");
            var zero = scored.FirstOrDefault(c => c.Rotation == 0);
            if (zero is not null) return (0, zero.Detection, "比色皿已竖直，但液柱方向不明确");
            var best = scored[0];
            return (best.Rotation, best.Detection, "按检测结果将比色皿转正");
        }
        var fallback = candidates.OrderByDescending(c => c.Detection.Confidence).First();
        return (fallback.Rotation, null, "未能确认竖直检测框，请检查提取帧方向");
    }

    public static Mat EnsureUprightCrop(Mat crop)
    {
        if (crop.Height >= crop.Width) return crop.Clone();
        using var ccw = YoloDetector.RotateImage(crop, 90);
        using var cw = YoloDetector.RotateImage(crop, 270);
        var ccwY = LiquidCenterY(ccw);
        var cwY = LiquidCenterY(cw);
        return cwY > ccwY ? cw.Clone() : ccw.Clone();
    }

    private static double LiquidCenterY(Mat original, int rotation, Detection box)
    {
        using var view = YoloDetector.RotateImage(original, rotation);
        var x = Math.Clamp((int)box.X1, 0, Math.Max(0, view.Width - 1));
        var y = Math.Clamp((int)box.Y1, 0, Math.Max(0, view.Height - 1));
        var w = Math.Clamp((int)box.Width, 1, view.Width - x);
        var h = Math.Clamp((int)box.Height, 1, view.Height - y);
        using var roi = new Mat(view, new OpenCvSharp.Rect(x, y, w, h));
        return LiquidCenterY(roi);
    }

    private static double LiquidCenterY(Mat image)
    {
        using var mask = LiquidMask(image, "warm");
        if (Cv2.CountNonZero(mask) < 16)
        {
            using var gray = new Mat();
            Cv2.CvtColor(image, gray, ColorConversionCodes.BGR2GRAY);
            Cv2.Threshold(gray, mask, 0, 255, ThresholdTypes.Binary | ThresholdTypes.Otsu);
        }
        var moments = Cv2.Moments(mask, true);
        return moments.M00 > 0 ? moments.M01 / moments.M00 / Math.Max(1, image.Height) : 0.5;
    }

    public static Mat LiquidMask(Mat bgr, string mode, int warm = 40, int bright = 90)
    {
        var channels = bgr.Split();
        try
        {
            using var diff = new Mat();
            using var max = new Mat();
            using var min = new Mat();
            using var brightMask = new Mat();
            var mask = new Mat();
            if (mode == "saturated")
            {
                Cv2.Max(channels[0], channels[1], max); Cv2.Max(max, channels[2], max);
                Cv2.Min(channels[0], channels[1], min); Cv2.Min(min, channels[2], min);
                Cv2.Subtract(max, min, diff);
                Cv2.Threshold(diff, mask, warm, 255, ThresholdTypes.Binary);
                Cv2.Threshold(max, brightMask, bright, 255, ThresholdTypes.Binary);
            }
            else
            {
                // BGR: R - B = channel 2 - channel 0.
                Cv2.Subtract(channels[2], channels[0], diff);
                Cv2.Threshold(diff, mask, warm, 255, ThresholdTypes.Binary);
                Cv2.Threshold(channels[2], brightMask, bright, 255, ThresholdTypes.Binary);
            }
            Cv2.BitwiseAnd(mask, brightMask, mask);
            return mask;
        }
        finally { foreach (var channel in channels) channel.Dispose(); }
    }

    public static Detection? ConsensusBox(IEnumerable<Detection> boxes, int width, int height)
    {
        var list = boxes.Where(b => b.Area > 0).ToList();
        if (list.Count == 0) return null;
        var median = new Detection(Median(list.Select(b => b.X1)), Median(list.Select(b => b.Y1)),
            Median(list.Select(b => b.X2)), Median(list.Select(b => b.Y2)), 1);
        var agreeing = list.Where(b => YoloDetector.Iou(b, median) >= 0.15).ToList();
        if (agreeing.Count == 0) agreeing = list;
        return new Detection(Math.Clamp(agreeing.Min(b => b.X1), 0, width),
            Math.Clamp(agreeing.Min(b => b.Y1), 0, height),
            Math.Clamp(agreeing.Max(b => b.X2), 0, width),
            Math.Clamp(agreeing.Max(b => b.Y2), 0, height),
            agreeing.Average(b => b.Confidence));
    }

    private static double Median(IEnumerable<double> values)
    {
        var a = values.OrderBy(v => v).ToArray();
        return a.Length % 2 == 1 ? a[a.Length / 2] : (a[a.Length / 2 - 1] + a[a.Length / 2]) / 2;
    }
}
