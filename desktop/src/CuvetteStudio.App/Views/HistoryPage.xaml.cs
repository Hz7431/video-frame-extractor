using System.Collections.ObjectModel;
using System.IO;
using System.Windows;
using System.Windows.Controls;
using System.Windows.Media;
using CuvetteStudio.Core.Models;
using CuvetteStudio.Core.Services;
using Microsoft.Win32;

namespace CuvetteStudio.Views;

public sealed class BatchView
{
    public required BatchRecord Batch { get; init; }
    public required List<VideoTask> Tasks { get; init; }
    public string Id => Batch.Id;
    public string CreatedLocal => Batch.CreatedUtc.ToLocalTime().ToString("MM-dd HH:mm");
    public string Display => $"批次 {Batch.Id} · {Tasks.Count} 个视频 · {Batch.CreatedUtc.ToLocalTime():MM-dd HH:mm}";
    public string Title => $"{(string.IsNullOrWhiteSpace(Batch.Name) ? "提取批次" : Batch.Name)}\n{Batch.CreatedUtc.ToLocalTime():yyyy-MM-dd HH:mm}";
    public int TaskCount => Tasks.Count;
    public string State
    {
        get
        {
            var unfinished = Tasks.Count(t => t.CanResume);
            var failed = Tasks.Count(t => t.Status == VideoTaskStatus.Failed);
            if (unfinished > 0) return $"{unfinished} 个可继续";
            if (failed > 0) return $"{failed} 个失败";
            return Tasks.All(t => t.Status is VideoTaskStatus.Completed or VideoTaskStatus.CompletedWithWarnings) ? "全部完成" : "处理中";
        }
    }
}

public sealed class HistoryTaskView
{
    public required VideoTask Task { get; init; }
    public ImageSource? Preview { get; init; }
    public string FileName => Task.FileName;
    public string ConcentrationText => Task.DisplayConcentration;
    public string StatusText => Task.StatusText;
    public string FrameCropDisplay => Task.FrameCropDisplay;
    public string Stage => Task.Stage;
}

public partial class HistoryPage : UserControl
{
    private readonly ObservableCollection<BatchView> _batches = new();
    private readonly ObservableCollection<HistoryTaskView> _tasks = new();
    private List<BatchView> _all = new();
    private bool _resumeRunning;

    public HistoryPage()
    {
        InitializeComponent();
        BatchGrid.ItemsSource = _batches;
        TaskGrid.ItemsSource = _tasks;
        Loaded += (_, _) => Refresh();
    }

    public void Refresh()
    {
        if (App.CurrentApp?.Store is null) return;
        var tasks = App.CurrentApp.Store.LoadTasks();
        _all = App.CurrentApp.Store.LoadBatches().Select(b => new BatchView
        {
            Batch = b, Tasks = tasks.Where(t => t.BatchId == b.Id).OrderBy(t => t.FileName).ToList()
        }).Where(b => b.TaskCount > 0).ToList();
        ApplyFilter();
        if (_batches.Count > 0 && BatchGrid.SelectedItem is null) BatchGrid.SelectedIndex = 0;
        else if (_batches.Count == 0) ShowEmptyState();
    }

    private void ShowEmptyState()
    {
        _tasks.Clear();
        DetailTitle.Text = "还没有历史批次";
        DetailSubtitle.Text = "在「视频帧提取」中提交一次任务后，这里会出现批次记录；一次提交只占一行。";
    }

    private void ApplyFilter()
    {
        var query = BatchSearch?.Text?.Trim() ?? "";
        _batches.Clear();
        foreach (var batch in _all.Where(b => string.IsNullOrWhiteSpace(query) ||
                     b.Id.Contains(query, StringComparison.OrdinalIgnoreCase) ||
                     b.Title.Contains(query, StringComparison.OrdinalIgnoreCase) ||
                     b.Tasks.Any(t => t.FileName.Contains(query, StringComparison.OrdinalIgnoreCase)))) _batches.Add(batch);
    }

    private void BatchSearch_TextChanged(object sender, TextChangedEventArgs e) => ApplyFilter();

    private void BatchGrid_SelectionChanged(object sender, SelectionChangedEventArgs e)
    {
        _tasks.Clear();
        if (BatchGrid.SelectedItem is not BatchView batch)
        {
            ShowEmptyState();
            return;
        }
        foreach (var task in batch.Tasks)
            _tasks.Add(new HistoryTaskView
            {
                Task = task,
                Preview = ImageLoader.Load(Path.Combine(task.OutputDirectory, "preview.jpg"), 120)
            });
        DetailTitle.Text = batch.Title.Replace("\n", " · ");
        DetailSubtitle.Text = $"批次 ID：{batch.Id} · {batch.TaskCount} 个视频 · {batch.State} · 断点续做会复用已有帧和裁剪图";
        if (_tasks.Count > 0) TaskGrid.SelectedIndex = 0;
    }

    private void TaskGrid_SelectionChanged(object sender, SelectionChangedEventArgs e)
    {
        if (TaskGrid.SelectedItem is not HistoryTaskView view) return;
        var task = view.Task;
        DetailSubtitle.Text = $"{task.FileName} · {task.Stage} · 输出：{task.OutputDirectory}" +
            (string.IsNullOrWhiteSpace(task.Warning) ? "" : " · 警告：" + task.Warning) +
            (string.IsNullOrWhiteSpace(task.Error) ? "" : " · 错误：" + task.Error);
    }

    private async void ResumeTasks_Click(object sender, RoutedEventArgs e)
    {
        if (BatchGrid.SelectedItem is not BatchView batch) { MessageBox.Show("请先选择批次。"); return; }
        await ResumeTasksAsync(batch.Tasks.Where(t => t.CanResume).ToList());
    }

    public async Task ResumeTasksAsync(List<VideoTask> tasks)
    {
        if (_resumeRunning) { MessageBox.Show("已有续做任务正在运行，请等待完成。", "历史批次"); return; }
        if (tasks.Count == 0) { MessageBox.Show("这个批次没有需要继续的任务。", "历史批次"); return; }
        _resumeRunning = true;
        var app = App.CurrentApp;
        DetailSubtitle.Text = $"正在继续 {tasks.Count} 个视频；已提取文件会被复用…";
        try
        {
            foreach (var task in tasks)
            {
                await Task.Run(() => app.Engine.ProcessTaskAsync(task, app.Settings, t =>
                    Dispatcher.BeginInvoke(System.Windows.Threading.DispatcherPriority.Background, () =>
                    {
                        DetailSubtitle.Text = $"{t.FileName}：{t.Stage}（{t.Progress:P0}）";
                    }), app.Lifetime.Token), app.Lifetime.Token);
            }
            Refresh();
            MessageBox.Show("继续处理已结束，请查看各视频状态。", "断点续做");
        }
        catch (OperationCanceledException) { DetailSubtitle.Text = "续做已暂停，可稍后继续。"; }
        catch (Exception ex) { App.Log(ex); MessageBox.Show("续做未完成：" + ex.Message, "断点续做"); }
        finally { _resumeRunning = false; }
    }

    private void ExportBatch_Click(object sender, RoutedEventArgs e)
    {
        if (BatchGrid.SelectedItem is not BatchView batch) { MessageBox.Show("请先选择批次。"); return; }
        var dialog = new SaveFileDialog
        {
            Filter = "ZIP 压缩包|*.zip",
            FileName = $"批次_{batch.Id}.zip",
            InitialDirectory = batch.Tasks.Count > 0 ? OutputPathResolver.SourceDirectory(batch.Tasks[0].SourcePath) : ""
        };
        if (dialog.ShowDialog() != true) return;
        ExportFiles(batch.Tasks.SelectMany(TaskFiles), dialog.FileName);
    }

    private void ExportTask_Click(object sender, RoutedEventArgs e)
    {
        if (TaskGrid.SelectedItem is not HistoryTaskView view) { MessageBox.Show("请先选择一个视频。"); return; }
        var task = view.Task;
        var dialog = new SaveFileDialog
        {
            Filter = "ZIP 压缩包|*.zip",
            FileName = Path.GetFileNameWithoutExtension(task.FileName) + "_结果.zip",
            InitialDirectory = OutputPathResolver.SourceDirectory(task.SourcePath)
        };
        if (dialog.ShowDialog() == true) ExportFiles(TaskFiles(task), dialog.FileName);
    }

    private static IEnumerable<string> TaskFiles(VideoTask task) => task.FrameFiles.Concat(task.CropFiles).Concat(task.LabelFiles)
        .Append(Path.Combine(task.OutputDirectory, "preview.jpg"));

    private static void ExportFiles(IEnumerable<string> files, string path)
    {
        try { ImageDetectionService.ExportZip(files, path); MessageBox.Show("导出完成：" + path); }
        catch (Exception ex) { MessageBox.Show("导出失败：" + ex.Message); }
    }

    private void OpenBatchDirectory_Click(object sender, RoutedEventArgs e)
    {
        if (BatchGrid.SelectedItem is not BatchView batch || batch.Tasks.Count == 0)
        { MessageBox.Show("请先选择批次。"); return; }
        MainWindow.OpenDirectory(Directory.GetParent(batch.Tasks[0].OutputDirectory)?.FullName ?? batch.Tasks[0].OutputDirectory);
    }

    private void ClearFailed_Click(object sender, RoutedEventArgs e)
    {
        if (MessageBox.Show("只清理失败任务记录，不删除任何输出图片。继续吗？", "清理失败记录",
                MessageBoxButton.YesNo, MessageBoxImage.Question) != MessageBoxResult.Yes) return;
        var count = App.CurrentApp.Store.ClearFailedRecords();
        Refresh();
        MessageBox.Show($"已清理 {count} 条失败记录，输出文件未删除。");
    }

    private void DeleteBatch_Click(object sender, RoutedEventArgs e)
    {
        if (BatchGrid.SelectedItem is not BatchView batch) { MessageBox.Show("请先选择批次。"); return; }
        if (MessageBox.Show("只删除这个批次及其任务记录，不删除输出目录和图片。继续吗？", "删除批次记录",
                MessageBoxButton.YesNo, MessageBoxImage.Warning) != MessageBoxResult.Yes) return;
        App.CurrentApp.Store.DeleteBatch(batch.Id);
        BatchGrid.SelectedItem = null;
        Refresh();
    }

    private void Refresh_Click(object sender, RoutedEventArgs e) => Refresh();
}
