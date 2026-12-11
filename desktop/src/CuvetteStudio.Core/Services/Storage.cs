using System.Text.Json;
using System.Text.Json.Serialization;

namespace CuvetteStudio.Core.Services;

public static class AppPaths
{
    public const string ProductName = "CuvetteStudio";

    public static string DataRoot { get; } = Path.GetFullPath(
        Environment.GetEnvironmentVariable("CUVETTE_DATA_DIR") ?? Path.Combine(
        Environment.GetFolderPath(Environment.SpecialFolder.LocalApplicationData),
        ProductName));

    public static string RuntimeRoot => Path.Combine(DataRoot, "runtime");
    public static string TasksRoot => Path.Combine(DataRoot, "tasks");
    public static string BatchesRoot => Path.Combine(DataRoot, "batches");
    public static string GradientsRoot => Path.Combine(DataRoot, "gradients");
    public static string DetectRoot => Path.Combine(DataRoot, "detect");
    public static string SettingsPath => Path.Combine(DataRoot, "settings.json");
    public static string LogRoot => Path.Combine(DataRoot, "logs");

    public static string DefaultOutputRoot => Path.GetFullPath(
        Environment.GetEnvironmentVariable("CUVETTE_OUTPUT_DIR") ?? Path.Combine(
        Environment.GetFolderPath(Environment.SpecialFolder.MyDocuments),
        "CuvetteStudio", "output"));

    public static void EnsureCreated()
    {
        foreach (var path in new[] { DataRoot, RuntimeRoot, TasksRoot, BatchesRoot,
                     GradientsRoot, DetectRoot, LogRoot, DefaultOutputRoot })
            Directory.CreateDirectory(path);
    }
}

public static class JsonFile
{
    public static readonly JsonSerializerOptions Options = new()
    {
        WriteIndented = true,
        PropertyNameCaseInsensitive = true,
        Encoder = System.Text.Encodings.Web.JavaScriptEncoder.UnsafeRelaxedJsonEscaping,
        Converters = { new JsonStringEnumConverter() }
    };

    public static T Load<T>(string path, T fallback)
    {
        try
        {
            if (!File.Exists(path)) return fallback;
            using var stream = new FileStream(path, FileMode.Open, FileAccess.Read, FileShare.ReadWrite);
            return JsonSerializer.Deserialize<T>(stream, Options) ?? fallback;
        }
        catch (Exception ex) when (ex is IOException or JsonException or UnauthorizedAccessException)
        {
            // Keep a corrupted record for diagnosis instead of crashing startup.
            TryCopy(path, path + ".broken-" + DateTime.Now.ToString("yyyyMMddHHmmss"));
            return fallback;
        }
    }

    public static void SaveAtomic<T>(string path, T value)
    {
        var full = Path.GetFullPath(path);
        Directory.CreateDirectory(Path.GetDirectoryName(full)!);
        var temp = full + ".tmp-" + Guid.NewGuid().ToString("N");
        try
        {
            using (var stream = new FileStream(temp, FileMode.CreateNew, FileAccess.Write, FileShare.None))
                JsonSerializer.Serialize(stream, value, Options);
            if (File.Exists(full))
            {
                var backup = full + ".bak";
                try { File.Replace(temp, full, backup, true); }
                catch (PlatformNotSupportedException) { File.Move(temp, full, true); }
                catch (IOException) { File.Move(temp, full, true); }
                TryDelete(backup);
            }
            else File.Move(temp, full);
        }
        finally { TryDelete(temp); }
    }

    private static void TryCopy(string source, string dest)
    {
        try { if (File.Exists(source)) File.Copy(source, dest, false); } catch { /* best effort */ }
    }

    private static void TryDelete(string path)
    {
        try { if (File.Exists(path)) File.Delete(path); } catch { /* best effort */ }
    }
}
