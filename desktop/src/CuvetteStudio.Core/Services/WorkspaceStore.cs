using System.Globalization;
using System.Text.RegularExpressions;
using CuvetteStudio.Core.Models;

namespace CuvetteStudio.Core.Services;

public static partial class ConcentrationParser
{
    // The final number wins: "06b74004_8.mp4" -> 8, "样品 7.5 μM" -> 7.5.
    [GeneratedRegex(@"(?<![\d.])(\d+(?:\.\d+)?)(?![\d.])", RegexOptions.CultureInvariant)]
    private static partial Regex NumberRegex();

    public static double? Parse(string? text)
    {
        if (string.IsNullOrWhiteSpace(text)) return null;
        var stem = Path.GetFileNameWithoutExtension(text.Trim());
        var matches = NumberRegex().Matches(stem);
        for (var i = matches.Count - 1; i >= 0; i--)
        {
            if (double.TryParse(matches[i].Value, NumberStyles.Float,
                    CultureInfo.InvariantCulture, out var value) && double.IsFinite(value))
                return value;
        }
        return null;
    }

    public static string Format(double? value, string unit = "")
    {
        if (!value.HasValue) return "浓度未识别";
        var number = value.Value.ToString("0.########", CultureInfo.InvariantCulture);
        return string.IsNullOrWhiteSpace(unit) ? number : $"{number} {unit.Trim()}";
    }
}

public sealed class WorkspaceStore
{
    private readonly string _root;
    private readonly string _tasksDir;
    private readonly string _batchesDir;
    private readonly object _gate = new();

    public WorkspaceStore(string? root = null)
    {
        _root = root ?? AppPaths.DataRoot;
        _tasksDir = Path.Combine(_root, "tasks");
        _batchesDir = Path.Combine(_root, "batches");
        Directory.CreateDirectory(_tasksDir);
        Directory.CreateDirectory(_batchesDir);
    }

    public List<VideoTask> LoadTasks()
    {
        lock (_gate)
        {
            var result = new List<VideoTask>();
            foreach (var file in Directory.EnumerateFiles(_tasksDir, "*.json"))
            {
                var task = JsonFile.Load<VideoTask?>(file, null);
                if (task is null || string.IsNullOrWhiteSpace(task.Id)) continue;
                result.Add(task);
            }
            return result.OrderByDescending(t => t.CreatedUtc).ToList();
        }
    }

    /// <summary>Run once at process startup. Ordinary reads never mutate task state.</summary>
    public int RecoverInterrupted()
    {
        var interrupted = LoadTasks().Where(t => t.Status is VideoTaskStatus.Processing or VideoTaskStatus.Queued).ToList();
        foreach (var task in interrupted)
        {
            task.Status = VideoTaskStatus.Interrupted;
            task.Stage = "上次程序退出，可继续处理";
            task.Error = "";
            SaveTask(task);
        }
        return interrupted.Count;
    }

    public List<BatchRecord> LoadBatches()
    {
        lock (_gate)
            return Directory.EnumerateFiles(_batchesDir, "*.json")
                .Select(f => JsonFile.Load<BatchRecord?>(f, null))
                .Where(b => b is not null).Cast<BatchRecord>()
                .OrderByDescending(b => b.UpdatedUtc).ToList();
    }

    public void SaveTask(VideoTask task)
    {
        lock (_gate)
        {
            task.UpdatedUtc = DateTime.UtcNow;
            JsonFile.SaveAtomic(Path.Combine(_tasksDir, task.Id + ".json"), task);
        }
    }

    public void SaveBatch(BatchRecord batch)
    {
        lock (_gate)
        {
            batch.UpdatedUtc = DateTime.UtcNow;
            JsonFile.SaveAtomic(Path.Combine(_batchesDir, batch.Id + ".json"), batch);
        }
    }

    public VideoTask? FindTask(string id) => LoadTasks().FirstOrDefault(t => t.Id == id);

    public void DeleteTask(string id, bool deleteOutputs = false)
    {
        lock (_gate)
        {
            var task = JsonFile.Load<VideoTask?>(Path.Combine(_tasksDir, id + ".json"), null);
            if (deleteOutputs && task is not null && SafeIsUnderOutput(task.OutputDirectory))
                try { if (Directory.Exists(task.OutputDirectory)) Directory.Delete(task.OutputDirectory, true); } catch { /* UI reports remaining files */ }
            try { File.Delete(Path.Combine(_tasksDir, id + ".json")); } catch { }
            foreach (var batch in LoadBatches())
            {
                if (batch.TaskIds.Remove(id)) SaveBatch(batch);
            }
        }
    }

    public int ClearFailedRecords()
    {
        var failed = LoadTasks().Where(t => t.Status == VideoTaskStatus.Failed).Select(t => t.Id).ToList();
        foreach (var id in failed) DeleteTask(id, false);
        foreach (var empty in LoadBatches().Where(b => b.TaskIds.Count == 0).ToList()) DeleteBatch(empty.Id);
        return failed.Count;
    }

    public void DeleteBatch(string id, bool deleteOutputs = false)
    {
        lock (_gate)
        {
            foreach (var task in LoadTasks().Where(t => t.BatchId == id).ToList()) DeleteTask(task.Id, deleteOutputs);
            try { File.Delete(Path.Combine(_batchesDir, id + ".json")); } catch { }
        }
    }

    private static bool SafeIsUnderOutput(string path)
        => !string.IsNullOrWhiteSpace(path) && Path.GetFullPath(path).Length > 12
           && !Path.GetPathRoot(path)!.Equals(Path.GetFullPath(path), StringComparison.OrdinalIgnoreCase);
}
