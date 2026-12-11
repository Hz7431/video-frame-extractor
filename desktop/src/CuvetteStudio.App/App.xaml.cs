using System.IO;
using System.Windows;
using System.Windows.Threading;
using CuvetteStudio.Core.Models;
using CuvetteStudio.Core.Services;

namespace CuvetteStudio;

public partial class App : Application
{
    private Mutex? _singleInstance;
    private bool _ownsMutex;
    private static readonly object LogGate = new();
    public CancellationTokenSource Lifetime { get; } = new();
    public WorkspaceStore Store { get; private set; } = null!;
    public AppSettings Settings { get; private set; } = null!;
    public FFmpegService FFmpeg { get; private set; } = null!;
    public YoloDetector Detector { get; private set; } = null!;
    public ExtractionEngine Engine { get; private set; } = null!;
    public ImageDetectionService ImageDetection { get; private set; } = null!;
    public GradientRenderer Gradients { get; } = new();

    public static App CurrentApp => (App)Current;

    protected override void OnStartup(StartupEventArgs e)
    {
        base.OnStartup(e);
        _singleInstance = new Mutex(true, @"Local\CuvetteStudio.SingleInstance", out var created);
        _ownsMutex = created;
        if (!created)
        {
            MessageBox.Show("比色皿工作台已经在运行，请切换到已打开的窗口。", "CuvetteStudio",
                MessageBoxButton.OK, MessageBoxImage.Information);
            Shutdown();
            return;
        }
        AppPaths.EnsureCreated();
        DispatcherUnhandledException += OnDispatcherException;
        AppDomain.CurrentDomain.UnhandledException += (_, args) => Log(args.ExceptionObject as Exception);
        TaskScheduler.UnobservedTaskException += (_, args) => { Log(args.Exception); args.SetObserved(); };
        try
        {
            var runtime = RuntimeExtractor.EnsureRuntime();
            Store = new WorkspaceStore();
            Store.RecoverInterrupted();
            Settings = JsonFile.Load(AppPaths.SettingsPath, new AppSettings());
            Settings.UseGpu = YoloDetector.IsGpuBuild && Settings.UseGpu || (YoloDetector.IsGpuBuild && !File.Exists(AppPaths.SettingsPath));
            FFmpeg = new FFmpegService(runtime.FFmpeg, runtime.FFprobe);
            Detector = new YoloDetector(runtime.Model, Settings.UseGpu);
            Engine = new ExtractionEngine(Store, FFmpeg, Detector);
            ImageDetection = new ImageDetectionService(Detector);
            MainWindow = new MainWindow();
            MainWindow.Show();
        }
        catch (Exception ex)
        {
            Log(ex);
            MessageBox.Show("程序启动失败：\n" + ex.Message + "\n\n日志位置：" + AppPaths.LogRoot,
                "CuvetteStudio 启动错误", MessageBoxButton.OK, MessageBoxImage.Error);
            Shutdown(1);
        }
    }

    public void SaveSettings() => JsonFile.SaveAtomic(AppPaths.SettingsPath, Settings);

    private void OnDispatcherException(object sender, DispatcherUnhandledExceptionEventArgs e)
    {
        Log(e.Exception);
        e.Handled = true;
        MessageBox.Show("操作未完成：" + e.Exception.Message + "\n\n已记录日志，程序数据不会丢失。",
            "CuvetteStudio", MessageBoxButton.OK, MessageBoxImage.Warning);
    }

    public static void Log(Exception? ex)
    {
        if (ex is null) return;
        try
        {
            lock (LogGate)
            {
                Directory.CreateDirectory(AppPaths.LogRoot);
                File.AppendAllText(Path.Combine(AppPaths.LogRoot, "app-" + DateTime.Now.ToString("yyyyMMdd") + ".log"),
                    $"[{DateTime.Now:yyyy-MM-dd HH:mm:ss.fff}] {ex}\r\n", new System.Text.UTF8Encoding(false));
            }
        }
        catch { }
    }

    protected override void OnExit(ExitEventArgs e)
    {
        try { Lifetime.Cancel(); SaveSettings(); } catch { }
        try { System.Threading.Thread.Sleep(300); Detector?.Dispose(); } catch { }
        if (_ownsMutex)
        {
            try { _singleInstance?.ReleaseMutex(); } catch { }
        }
        _singleInstance?.Dispose();
        base.OnExit(e);
    }
}
