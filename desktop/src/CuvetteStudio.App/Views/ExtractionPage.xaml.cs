using System.Collections.Concurrent;
using System.Collections.ObjectModel;
using System.IO;
using System.Windows;
using System.Windows.Controls;
using System.Windows.Input;
using System.Windows.Threading;
using CuvetteStudio.Core.Models;
using CuvetteStudio.Core.Services;
using Microsoft.Win32;

namespace CuvetteStudio.Views;

public partial class ExtractionPage : UserControl
{
    private readonly ObservableCollection<string> _videos = new();
    private readonly ObservableCollection<VideoTask> _tasks = new();
    private readonly ConcurrentDictionary<string, VideoTask> _latestTasks = new();
    private readonly DispatcherTimer _refreshTimer;
    private CancellationTokenSource? _cts;
    private CancellationTokenSource? _runCts;
    private string? _activeBatch;
    private bool _acceptUpdates;
    private string _previewSignature = "";

    public ExtractionPage()
    {
        InitializeComponent();
        VideoList.ItemsSource = _videos;
        TaskGrid.ItemsSource = _tasks;
        _refreshTimer = new DispatcherTimer { Interval = TimeSpan.FromMilliseconds(200) };
        _refreshTimer.Tick += (_, _) => RefreshProgressOnUi();
        var settings = App.CurrentApp.Settings;
        FrameCountBox.Text = settings.FrameCount.ToString();
        CropCheck.IsChecked = settings.CropEnabled;
        HardwareCheck.IsChecked = settings.HardwareDecode;
        GpuCheck.IsEnabled = YoloDetector.IsGpuBuild;
        GpuCheck.IsChecked = YoloDetector.IsGpuBuild && settings.UseGpu;
        SourceOutputCheck.IsChecked = settings.OutputBesideSource;
        OutputBox.Text = settings.OutputRoot;
        EngineTag.Text = YoloDetector.IsGpuBuild ? "DirectML GPU 版" : "CPU 版";
        UpdateOutputMode();
    }

    private void AddVideos_Click(object sender, RoutedEventArgs e)
    {
        var dialog = new OpenFileDialog
        {
            Multiselect = true,
            Title = "选择一个或多个视频",
            Filter = "视频文件|*.mp4;*.avi;*.mov;*.mkv;*.webm;*.flv;*.wmv|所有文件|*.*"
        };
        if (dialog.ShowDialog() == true) AddFiles(dialog.FileNames);
    }

    private void AddFiles(IEnumerable<string> files)
    {
        foreach (var file in files.Where(File.Exists))
            if (!_videos.Contains(file, StringComparer.OrdinalIgnoreCase)) _videos.Add(Path.GetFullPath(file));
        UpdateOutputMode();
    }

    private void DropZone_DragEnter(object sender, DragEventArgs e)
    {
        e.Effects = _cts is null && e.Data.GetDataPresent(DataFormats.FileDrop) ? DragDropEffects.Copy : DragDropEffects.None;
        e.Handled = true;
    }

    private void DropZone_Drop(object sender, DragEventArgs e)
    {
        if (_cts is null && e.Data.GetData(DataFormats.FileDrop) is string[] files) AddFiles(files);
    }

    private void RemoveSelected_Click(object sender, RoutedEventArgs e)
    {
        foreach (var item in VideoList.SelectedItems.Cast<string>().ToList()) _videos.Remove(item);
        UpdateOutputMode();
    }

    private void ClearVideos_Click(object sender, RoutedEventArgs e)
    {
        _videos.Clear();
        UpdateOutputMode();
    }

    private void OutputMode_Changed(object sender, RoutedEventArgs e) => UpdateOutputMode();

    private void UpdateOutputMode()
    {
        // The Checked event can fire while XAML is still being parsed, before later controls exist.
        if (SourceOutputCheck is null || OutputBox is null || OutputHint is null || BrowseOutputButton is null) return;
        var besideSource = SourceOutputCheck.IsChecked == true;
        OutputBox.IsEnabled = !besideSource && _cts is null;
        BrowseOutputButton.IsEnabled = !besideSource && _cts is null;
        if (besideSource)
        {
            OutputHint.Text = _videos.Count > 0
                ? "默认保存到每个源视频所在目录下的“CuvetteStudio输出”文件夹。"
                : "添加视频后，结果自动放在各源视频所在目录，无需选择输出路径。";
        }
        else OutputHint.Text = "自定义模式下，本批次所有视频写入同一个输出根目录。";
    }

    private void BrowseOutput_Click(object sender, RoutedEventArgs e)
    {
        using var dialog = new System.Windows.Forms.FolderBrowserDialog
        {
            Description = "选择提取结果输出目录",
            SelectedPath = Directory.Exists(OutputBox.Text) ? OutputBox.Text : AppPaths.DefaultOutputRoot,
            ShowNewFolderButton = true
        };
        if (dialog.ShowDialog() == System.Windows.Forms.DialogResult.OK) OutputBox.Text = dialog.SelectedPath;
    }

    private async void Start_Click(object sender, RoutedEventArgs e)
    {
        if (_cts is not null) return;
        if (_videos.Count == 0) { MessageBox.Show("请先添加至少一个视频。", "视频帧提取"); return; }
        if (!int.TryParse(FrameCountBox.Text, out var count) || count is < 1 or > 500)
        { MessageBox.Show("提取帧数应为 1–500 之间的整数。", "参数错误"); return; }
        var besideSource = SourceOutputCheck.IsChecked == true;
        if (!besideSource && string.IsNullOrWhiteSpace(OutputBox.Text))
        { MessageBox.Show("请选择输出目录，或改回“保存到源视频目录”。"); return; }

        var app = App.CurrentApp;
        app.Settings.FrameCount = count;
        app.Settings.CropEnabled = CropCheck.IsChecked == true;
        app.Settings.HardwareDecode = HardwareCheck.IsChecked == true;
        app.Settings.UseGpu = YoloDetector.IsGpuBuild && GpuCheck.IsChecked == true;
        app.Settings.OutputBesideSource = besideSource;
        app.Settings.OutputRoot = besideSource ? "" : OutputBox.Text.Trim();
        app.Detector.SetUseGpu(app.Settings.UseGpu);
        app.SaveSettings();
        EngineTag.Text = app.Settings.UseGpu ? "DirectML GPU（本次）" : "CPU（本次）";

        var videos = _videos.ToList();
        _cts = new CancellationTokenSource();
        _runCts = CancellationTokenSource.CreateLinkedTokenSource(_cts.Token, app.Lifetime.Token);
        SetRunning(true);
        try
        {
            RunStateText.Text = "正在创建批次并写入任务清单…";
            TaskSummary.Text = $"正在准备 {_videos.Count} 个视频，请稍候";
            BatchProgress.IsIndeterminate = true;
            var batch = await Task.Run(() => app.Engine.CreateBatch(videos, app.Settings), _runCts.Token);
            _activeBatch = batch.Id;
            _acceptUpdates = true;
            RefreshTasks(app.Store.LoadTasks().Where(t => t.BatchId == batch.Id));

            if (app.Settings.CropEnabled)
            {
                RunStateText.Text = "正在初始化识别模型；首次加载 DirectML 可能需要数秒，界面仍可操作。";
                TaskSummary.Text = "模型初始化中 · 视频已排队，不会丢失";
                await Task.Run(() => app.Detector.EnsureReady(), _runCts.Token);
            }
            EngineTag.Text = "识别后端：" + app.Detector.ActiveProvider;
            EngineTag.ToolTip = app.Detector.ProviderDetail;
            BatchProgress.IsIndeterminate = false;
            RunStateText.Text = $"开始处理 · 最多同时运行 {Math.Clamp(app.Settings.MaxParallelVideos, 1, 4)} 个视频，其余任务排队";
            _refreshTimer.Start();
            await Task.Run(() => app.Engine.ProcessBatchAsync(batch.Id, app.Settings, OnTaskUpdate, _runCts.Token), _runCts.Token);

            var wasCancelled = _runCts.IsCancellationRequested;
            var latest = app.Store.LoadTasks().Where(t => t.BatchId == batch.Id).ToList();
            RefreshTasks(latest);
            UpdateSummary();
            var success = latest.Count(t => t.Status is VideoTaskStatus.Completed or VideoTaskStatus.CompletedWithWarnings);
            var failed = latest.Count(t => t.Status == VideoTaskStatus.Failed);
            var paused = latest.Count(t => t.Status == VideoTaskStatus.Paused);
            if (wasCancelled)
            {
                RunStateText.Text = "已安全暂停，所有已完成文件均已保留";
                TaskSummary.Text = $"成功 {success} · 暂停 {paused} · 失败 {failed}；可从历史批次继续";
            }
            else
            {
                RunStateText.Text = failed == 0 ? "本批次全部处理完成" : "本批次已结束，部分视频需要检查";
                TaskSummary.Text = $"完成 {success} / {latest.Count} · 失败 {failed}";
                MessageBox.Show($"本批次处理结束。\n成功 {success} 个，失败 {failed} 个。\n\n结果默认位于各源视频目录，也可在「历史批次」中查看。",
                    "提取完成", MessageBoxButton.OK, MessageBoxImage.Information);
            }
        }
        catch (OperationCanceledException)
        {
            RunStateText.Text = "已安全暂停";
            TaskSummary.Text = "下次可从历史批次继续，无需重新添加视频";
        }
        catch (Exception ex)
        {
            App.Log(ex);
            RunStateText.Text = "处理未完成，请查看错误提示或运行日志";
            MessageBox.Show("批量处理未完成：" + ex.Message, "处理错误");
        }
        finally
        {
            _refreshTimer.Stop();
            BatchProgress.IsIndeterminate = false;
            _acceptUpdates = false;
            _runCts?.Dispose(); _runCts = null;
            _cts?.Dispose(); _cts = null;
            SetRunning(false);
        }
    }

    private void OnTaskUpdate(VideoTask task)
    {
        // Worker threads only publish immutable-by-reference snapshots. The UI coalesces
        // all videos into one refresh every 200 ms instead of re-laying out per event.
        if (_acceptUpdates && task.BatchId == _activeBatch) _latestTasks[task.Id] = task;
    }

    private void RefreshProgressOnUi()
    {
        if (!_acceptUpdates) return;
        var changed = false;
        foreach (var pair in _latestTasks)
        {
            var existing = _tasks.FirstOrDefault(t => t.Id == pair.Key);
            if (existing is null) continue;
            var incoming = pair.Value;
            if (existing.Status != incoming.Status || existing.Stage != incoming.Stage ||
                Math.Abs(existing.Progress - incoming.Progress) > 0.0001 ||
                existing.ExtractedFrames != incoming.ExtractedFrames || existing.CroppedFrames != incoming.CroppedFrames)
                changed = true;
            CopyProgress(incoming, existing);
        }
        if (changed) TaskGrid.Items.Refresh();
        EngineTag.Text = "识别后端：" + App.CurrentApp.Detector.ActiveProvider;
        EngineTag.ToolTip = App.CurrentApp.Detector.ProviderDetail;
        UpdateSummary();
        if (TaskGrid.SelectedItem is VideoTask selected && _latestTasks.TryGetValue(selected.Id, out var latest))
        {
            CopyProgress(latest, selected);
            ShowPreview(selected);
        }
    }

    private static void CopyProgress(VideoTask source, VideoTask target)
    {
        target.Status = source.Status;
        target.Stage = source.Stage;
        target.Progress = source.Progress;
        target.ExtractedFrames = source.ExtractedFrames;
        target.CroppedFrames = source.CroppedFrames;
        target.FrameFiles = source.FrameFiles;
        target.CropFiles = source.CropFiles;
        target.LabelFiles = source.LabelFiles;
        target.Warning = source.Warning;
        target.Error = source.Error;
    }

    private void UpdateSummary()
    {
        if (_activeBatch is null) return;
        var processing = _tasks.Count(t => t.Status == VideoTaskStatus.Processing);
        var queued = _tasks.Count(t => t.Status == VideoTaskStatus.Queued);
        var completed = _tasks.Count(t => t.Status is VideoTaskStatus.Completed or VideoTaskStatus.CompletedWithWarnings);
        var failed = _tasks.Count(t => t.Status == VideoTaskStatus.Failed);
        BatchProgress.Value = _tasks.Count == 0 ? 0 : _tasks.Average(t => t.Progress) * 100;
        TaskSummary.Text = $"批次 {_activeBatch} · 处理中 {processing} · 排队 {queued} · 完成 {completed} · 失败 {failed}";
        if (_cts is not null && !BatchProgress.IsIndeterminate)
            RunStateText.Text = processing > 0 || queued > 0
                ? $"正在处理 {processing} 个，排队 {queued} 个；可随时暂停，已完成文件不会重做"
                : "正在汇总任务状态…";
    }

    private void RefreshTasks(IEnumerable<VideoTask> tasks)
    {
        _tasks.Clear();
        _latestTasks.Clear();
        foreach (var task in tasks.OrderBy(t => t.FileName, StringComparer.CurrentCultureIgnoreCase))
        {
            _tasks.Add(task);
            _latestTasks[task.Id] = task;
        }
        TaskGrid.Items.Refresh();
        UpdateSummary();
    }

    private void SetRunning(bool running)
    {
        StartButton.IsEnabled = !running;
        StartButton.Content = running ? "正在处理…" : "开始批量提取";
        CancelButton.IsEnabled = running;
        AddVideosButton.IsEnabled = !running;
        RemoveVideosButton.IsEnabled = !running;
        ClearVideosButton.IsEnabled = !running;
        VideoList.IsEnabled = !running;
        FrameCountBox.IsEnabled = !running;
        CropCheck.IsEnabled = !running;
        HardwareCheck.IsEnabled = !running;
        GpuCheck.IsEnabled = !running && YoloDetector.IsGpuBuild;
        SourceOutputCheck.IsEnabled = !running;
        UpdateOutputMode();
    }

    private void Cancel_Click(object sender, RoutedEventArgs e)
    {
        _cts?.Cancel();
        RunStateText.Text = "正在安全暂停并保存进度；当前解码步骤结束后停止";
        CancelButton.IsEnabled = false;
    }

    private void OpenOutput_Click(object sender, RoutedEventArgs e)
    {
        if (SourceOutputCheck.IsChecked == true)
        {
            if (_videos.Count > 0) MainWindow.OpenDirectory(OutputPathResolver.SourceDirectory(_videos[0]));
            else MessageBox.Show("请先添加视频。结果会保存在各源视频所在目录。");
        }
        else MainWindow.OpenDirectory(string.IsNullOrWhiteSpace(OutputBox.Text) ? AppPaths.DefaultOutputRoot : OutputBox.Text);
    }

    private void TaskGrid_SelectionChanged(object sender, SelectionChangedEventArgs e)
    {
        _previewSignature = "";
        if (TaskGrid.SelectedItem is VideoTask task) ShowPreview(task);
    }

    private void ShowPreview(VideoTask task)
    {
        var signature = $"{task.Id}|{task.Stage}|{task.ExtractedFrames}|{task.CroppedFrames}";
        if (signature == _previewSignature) return;
        _previewSignature = signature;
        var path = task.CropFiles.FirstOrDefault(File.Exists) ?? task.FrameFiles.FirstOrDefault(File.Exists);
        PreviewImage.Source = ImageLoader.Load(path, 480);
        PreviewInfo.Text = $"{task.FileName}\n{task.Stage}\n提取 {task.ExtractedFrames} 帧，裁剪 {task.CroppedFrames} 张" +
            (string.IsNullOrWhiteSpace(task.Error) ? "" : "\n" + task.Error) +
            (string.IsNullOrWhiteSpace(task.Warning) ? "" : "\n提示：" + task.Warning) +
            $"\n输出：{task.OutputDirectory}";
    }

    private void OpenTask_Click(object sender, RoutedEventArgs e)
    {
        if (TaskGrid.SelectedItem is VideoTask task) MainWindow.OpenDirectory(task.OutputDirectory);
        else MessageBox.Show("请先选择一个任务。");
    }
}
