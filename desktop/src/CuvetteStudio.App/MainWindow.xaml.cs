using System.Diagnostics;
using System.IO;
using System.Windows;
using System.Windows.Controls;
using CuvetteStudio.Core.Models;
using CuvetteStudio.Core.Services;
using CuvetteStudio.Views;

namespace CuvetteStudio;

public partial class MainWindow : Window
{
    private readonly ExtractionPage _extract;
    private readonly DetectionPage _detect;
    private readonly HistoryPage _history;
    private readonly GradientPage _gradient;
    private readonly GuidePage _guide;

    public MainWindow()
    {
        InitializeComponent();
        var app = App.CurrentApp;
        _extract = new ExtractionPage();
        _detect = new DetectionPage();
        _history = new HistoryPage();
        _gradient = new GradientPage();
        _guide = new GuidePage();
        PageHost.Content = _extract;
        ProviderText.Text = YoloDetector.IsGpuBuild ? "GPU 版 · DirectML（不可用时自动回退 CPU）" : "CPU 版 · 无需独立显卡";
        var assemblyVersion = typeof(MainWindow).Assembly.GetName().Version?.ToString(3);
        if (!string.IsNullOrWhiteSpace(assemblyVersion)) VersionText.Text = $"v{assemblyVersion}  |  Windows x64";
        Loaded += MainWindow_Loaded;
    }

    private async void MainWindow_Loaded(object sender, RoutedEventArgs e)
    {
        var interrupted = App.CurrentApp.Store.LoadTasks()
            .Where(t => t.Status is VideoTaskStatus.Interrupted or VideoTaskStatus.Paused).ToList();
        if (interrupted.Count == 0) return;
        var answer = MessageBox.Show($"发现 {interrupted.Count} 个上次未完成的视频。\n现在继续处理吗？源视频和已提取结果都会复用。",
            "继续上次任务", MessageBoxButton.YesNo, MessageBoxImage.Question);
        if (answer == MessageBoxResult.Yes)
        {
            Navigate("history");
            await _history.ResumeTasksAsync(interrupted);
        }
    }

    private void Navigate_Click(object sender, RoutedEventArgs e)
        => Navigate((sender as Button)?.Tag as string ?? "extract");

    public void Navigate(string page)
    {
        PageHost.Content = page switch
        {
            "detect" => _detect,
            "history" => _history,
            "gradient" => _gradient,
            "guide" => _guide,
            _ => _extract
        };
        if (page == "history") _history.Refresh();
        if (page == "gradient") _gradient.RefreshBatches();
        foreach (var (button, name) in new[] { (NavExtract, "extract"), (NavDetect, "detect"),
                     (NavHistory, "history"), (NavGradient, "gradient"), (NavGuide, "guide") })
            button.Style = FindResource(page == name ? "NavButtonActive" : "NavButton") as Style;
        StatusText.Text = page switch
        {
            "extract" => "选择多个视频后一次提交；历史记录中一个批次只占一行。",
            "detect" => "支持 JPG / PNG / BMP / WebP；无检出时自动旋转与多尺度重试。",
            "history" => "点击批次查看每个视频的帧、裁剪图、状态和导出操作。",
        "gradient" => "以整支比色皿的皿体为基准统一宽度与高度，并将底边对齐到同一条线。",
            _ => "离线运行 · 无账户 · 无管理员权限要求"
        };
    }

    private void OpenData_Click(object sender, RoutedEventArgs e) => OpenDirectory(AppPaths.DataRoot);
    private void OpenLogs_Click(object sender, RoutedEventArgs e) => OpenDirectory(AppPaths.LogRoot);

    public static void OpenDirectory(string path)
    {
        try { Directory.CreateDirectory(path); Process.Start(new ProcessStartInfo("explorer.exe", path) { UseShellExecute = true }); }
        catch (Exception ex) { MessageBox.Show("无法打开目录：" + ex.Message); }
    }
}
