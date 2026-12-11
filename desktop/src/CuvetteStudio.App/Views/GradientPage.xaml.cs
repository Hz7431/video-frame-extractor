using System.Collections.ObjectModel;
using System.ComponentModel;
using System.Globalization;
using System.IO;
using System.Runtime.CompilerServices;
using System.Windows;
using System.Windows.Controls;
using System.Windows.Media;
using System.Windows.Threading;
using CuvetteStudio.Core.Models;
using CuvetteStudio.Core.Services;
using Microsoft.Win32;

namespace CuvetteStudio.Views;

public sealed class GradientVideoView : INotifyPropertyChanged
{
    private bool _isSelected = true;
    private string _concentrationText;
    public VideoTask Task { get; init; }
    public ImageSource? Preview { get; init; }
    public string Name => Task.FileName;
    public bool IsSelected { get => _isSelected; set { _isSelected = value; OnPropertyChanged(); } }
    public string ConcentrationText { get => _concentrationText; set { _concentrationText = value; OnPropertyChanged(); } }
    public event PropertyChangedEventHandler? PropertyChanged;
    private void OnPropertyChanged([CallerMemberName] string? name = null) => PropertyChanged?.Invoke(this, new PropertyChangedEventArgs(name));

    public GradientVideoView(VideoTask task)
    {
        Task = task;
        _concentrationText = task.Concentration?.ToString("0.########", CultureInfo.InvariantCulture) ?? "";
        Preview = ImageLoader.Load(Path.Combine(task.OutputDirectory, "preview.jpg"), 160);
    }
}

public partial class GradientPage : UserControl
{
    private readonly ObservableCollection<GradientVideoView> _videos = new();
    private readonly DispatcherTimer _debounce;
    private List<BatchView> _allBatches = new();
    private List<BatchView> _batches = new();
    private bool _ready;
    private int _previewToken;
    private CancellationTokenSource? _previewCts;
    private string? _previewPath;

    public GradientPage()
    {
        InitializeComponent();
        VideoList.ItemsSource = _videos;
        _debounce = new DispatcherTimer { Interval = TimeSpan.FromMilliseconds(350) };
        _debounce.Tick += async (_, _) => { _debounce.Stop(); await RunPreviewAsync(); };
        _ready = true;
        Loaded += (_, _) => RefreshBatches();
        PreviewArea.SizeChanged += (_, _) => FitPreview();
    }

    public void RefreshBatches()
    {
        if (!_ready || App.CurrentApp?.Store is null) return;
        var tasks = App.CurrentApp.Store.LoadTasks();
        _allBatches = App.CurrentApp.Store.LoadBatches().Select(b => new BatchView
        {
            Batch = b,
            Tasks = tasks.Where(t => t.BatchId == b.Id && t.FrameFiles.Any(File.Exists)).OrderBy(t => t.Concentration).ToList()
        }).Where(b => b.Tasks.Count >= 2).ToList();
        ApplyBatchFilter();
    }

    private void ApplyBatchFilter()
    {
        var query = BatchSearch.Text?.Trim() ?? "";
        var selected = (BatchSelector.SelectedItem as BatchView)?.Id;
        _batches = _allBatches.Where(b => string.IsNullOrWhiteSpace(query) ||
            b.Id.Contains(query, StringComparison.OrdinalIgnoreCase) ||
            b.Tasks.Any(t => t.FileName.Contains(query, StringComparison.OrdinalIgnoreCase))).ToList();
        BatchSelector.ItemsSource = _batches;
        BatchSelector.SelectedItem = _batches.FirstOrDefault(b => b.Id == selected) ?? _batches.FirstOrDefault();
        if (BatchSelector.SelectedItem is null) _videos.Clear();
        if (_batches.Count == 0)
        {
            SelectionText.Text = "没有可用于梯度的批次：至少需要 2 个含有效图片的视频";
            PreviewEmpty.Visibility = Visibility.Visible;
            ClearPreview();
        }
    }

    private void BatchSearch_TextChanged(object sender, TextChangedEventArgs e) { if (_ready) ApplyBatchFilter(); }

    private void BatchSelector_SelectionChanged(object sender, SelectionChangedEventArgs e)
    {
        foreach (var view in _videos) view.PropertyChanged -= VideoView_PropertyChanged;
        _videos.Clear();
        if (BatchSelector.SelectedItem is BatchView batch)
            foreach (var task in batch.Tasks)
            {
                var view = new GradientVideoView(task);
                view.PropertyChanged += VideoView_PropertyChanged;
                _videos.Add(view);
            }
        SchedulePreview(0);
    }

    private void VideoView_PropertyChanged(object? sender, PropertyChangedEventArgs e)
    {
        if (e.PropertyName is nameof(GradientVideoView.IsSelected) or nameof(GradientVideoView.ConcentrationText)) SchedulePreview();
    }

    private void Option_Changed(object sender, RoutedEventArgs e) { if (_ready) SchedulePreview(); }
    private void OptionText_Changed(object sender, TextChangedEventArgs e) { if (_ready) SchedulePreview(); }
    private void VideoCheck_Click(object sender, RoutedEventArgs e) => SchedulePreview(0);
    private void Refresh_Click(object sender, RoutedEventArgs e) => RefreshBatches();

    private void SchedulePreview(int delay = 350)
    {
        if (!_ready) return;
        _debounce.Stop();
        _debounce.Interval = TimeSpan.FromMilliseconds(delay);
        _debounce.Start();
    }

    private List<VideoTask> SelectedTasks()
    {
        var result = new List<VideoTask>();
        foreach (var view in _videos.Where(v => v.IsSelected))
        {
            var text = view.ConcentrationText.Trim().Replace('，', '.').Replace(',', '.');
            if (!double.TryParse(text, NumberStyles.Float, CultureInfo.InvariantCulture, out var concentration) &&
                !double.TryParse(text, NumberStyles.Float, CultureInfo.CurrentCulture, out concentration)) continue;
            view.Task.Concentration = concentration;
            result.Add(view.Task);
        }
        SelectionText.Text = $"已选 {result.Count} / {_videos.Count} 个视频";
        return result;
    }

    private GradientOptions ReadOptions()
    {
        int.TryParse(FontBox.Text, out var font);
        int.TryParse(GapBox.Text, out var gap);
        return new GradientOptions
        {
            Unit = UnitBox.Text.Trim(),
            LabelPosition = PositionBox.SelectedIndex switch { 1 => "above", 2 => "middle", _ => "below" },
            Background = BackgroundBox.SelectedIndex == 1 ? "white" : "dark",
            LiquidMode = LiquidBox.SelectedIndex == 1 ? "saturated" : "warm",
            Align = AlignCheck.IsChecked == true ? "cuvette" : "none",
            SurfaceAlign = SurfaceCheck.IsChecked != false,
            FontSize = font > 0 ? font : 30,
            Gap = gap >= 0 ? gap : 14,
            Scale = Math.Clamp(ScaleBox.SelectedIndex + 1, 1, 4)
        };
    }

    private async Task<GradientSelection?> BuildSelectionAsync(CancellationToken ct)
    {
        var tasks = SelectedTasks();
        if (tasks.Select(t => t.Concentration).Distinct().Count() < 2)
        {
            DetailText.Text = "至少需要 2 个已填写且不同的浓度";
            return null;
        }
        var source = SourceBox.SelectedIndex == 1 ? "frame" : "crop";
        var pick = PickBox.SelectedIndex switch { 0 => "first", 2 => "last", _ => "middle" };
        var liquidMode = LiquidBox.SelectedIndex == 1 ? "saturated" : "warm";
        var unit = UnitBox.Text.Trim();
        // measuring the cuvette body decodes a few crops per video, so it must never run on the UI thread
        return await Task.Run(() => GradientItemFactory.Create(tasks, source, unit, pick, liquidMode, ct), ct);
    }

    private async Task RunPreviewAsync()
    {
        var token = ++_previewToken;
        _previewCts?.Cancel();
        _previewCts?.Dispose();
        var cts = CancellationTokenSource.CreateLinkedTokenSource(App.CurrentApp.Lifetime.Token);
        _previewCts = cts;
        var cancellationToken = cts.Token;
        DetailText.Text = "正在生成预览…";
        PreviewProgress.IsIndeterminate = true;
        var options = ReadOptions();
        GradientSelection? selection;
        try
        {
            selection = await BuildSelectionAsync(cancellationToken);
        }
        catch (OperationCanceledException) when (cancellationToken.IsCancellationRequested)
        {
            return;                     // a newer selection owns the preview
        }
        catch (Exception ex)
        {
            if (token != _previewToken) return;
            DetailText.Text = "预览失败：" + ex.Message;
            App.Log(ex);
            PreviewProgress.IsIndeterminate = false;
            return;
        }
        if (selection is null || selection.Items.Count < 2)
        {
            ClearPreview();
            PreviewEmpty.Visibility = Visibility.Visible;
            PreviewProgress.IsIndeterminate = false;
            if (selection is not null) DetailText.Text = "有效图片不足 2 张，无法生成梯度图";
            cts.Dispose();
            if (ReferenceEquals(_previewCts, cts)) _previewCts = null;
            return;
        }
        try
        {
            var result = await Task.Run(() => App.CurrentApp.Gradients.Preview(selection.Items, options, 1400, cancellationToken), cancellationToken);
            if (token != _previewToken) { TryDelete(result.Path); return; }
            PreviewImage.Source = ImageLoader.Load(result.Path, 1600);
            PreviewEmpty.Visibility = Visibility.Collapsed;
            TryDelete(_previewPath);
            _previewPath = result.Path;
            FitPreview();
            var fallback = result.ContentFallback > 0 ? $" · {result.ContentFallback} 个按整图兜底" : "";
            var cropped = result.BodyCropped > 0 ? $" · {result.BodyCropped} 个略高已裁齐" : "";
            var padded = result.BodyPadded > 0 ? $" · {result.BodyPadded} 个源图缺皿口已补背景" : "";
            var rescued = selection.Rescued > 0 ? $" · {selection.Rescued} 个已改用完整比色皿的裁剪图" : "";
            var surface = result.SurfaceAligned > 0
                ? $" · 液面对齐 {result.SurfaceAligned} 个（最大移动 {result.SurfaceShiftMax * 100:0.0}%）"
                : " · 液面保持原始高度";
            DetailText.Text = $"{result.Width}×{result.Height}px · 整支比色皿同尺寸对齐 {result.ContentAligned}/{selection.Items.Count}{fallback}{cropped}{padded}{rescued}{surface} · 按浓度升序 · 预览 1× / 导出 {options.Scale}×";
            foreach (var task in SelectedTasks()) App.CurrentApp.Store.SaveTask(task);
        }
        catch (OperationCanceledException) when (cancellationToken.IsCancellationRequested)
        {
            // A newer selection owns the status text and preview; cancellation is expected.
        }
        catch (Exception ex)
        {
            if (token != _previewToken) return;
            DetailText.Text = "预览失败：" + ex.Message;
            App.Log(ex);
        }
        finally
        {
            PreviewProgress.IsIndeterminate = false;
            cts.Dispose();
            if (ReferenceEquals(_previewCts, cts)) _previewCts = null;
        }
    }

    private async void Export_Click(object sender, RoutedEventArgs e)
    {
        GradientSelection? selection;
        try
        {
            selection = await BuildSelectionAsync(App.CurrentApp.Lifetime.Token);
        }
        catch (OperationCanceledException) { return; }
        catch (Exception ex) { App.Log(ex); MessageBox.Show("准备导出失败：" + ex.Message); return; }
        if (selection is null || selection.Items.Count < 2) { MessageBox.Show("请至少选择 2 个不同浓度且图片有效的视频。"); return; }
        var dialog = new SaveFileDialog
        {
            Filter = "PNG 图片|*.png",
            FileName = "浓度梯度对比.png",
            InitialDirectory = _videos.FirstOrDefault(v => v.IsSelected)?.Task.SourcePath is { } source
                ? OutputPathResolver.SourceDirectory(source)
                : AppPaths.DefaultOutputRoot
        };
        if (dialog.ShowDialog() != true) return;
        ExportButton.IsEnabled = false;
        try
        {
            var options = ReadOptions();
            var result = await Task.Run(() => App.CurrentApp.Gradients.Render(selection.Items, dialog.FileName, options, ct: App.CurrentApp.Lifetime.Token));
            var metadataPath = Path.ChangeExtension(dialog.FileName, ".json");
            JsonFile.SaveAtomic(metadataPath, new
            {
                CreatedAt = DateTime.Now, Options = options, result.Width, result.Height,
                result.ContentAligned, result.ContentFallback,
                result.BodyAligned, result.BodyCropped, result.BodyPadded, result.BodyStretched,
                Items = selection.Items.Select(i => new { i.Label, i.Concentration, File = Path.GetFileName(i.ImagePath) })
            });
            MessageBox.Show($"导出完成：{result.Width}×{result.Height}px\n{dialog.FileName}", "浓度梯度图");
        }
        catch (Exception ex) { App.Log(ex); MessageBox.Show("导出失败：" + ex.Message); }
        finally { ExportButton.IsEnabled = true; }
    }

    private static void TryDelete(string? path) { try { if (!string.IsNullOrWhiteSpace(path) && File.Exists(path)) File.Delete(path); } catch { } }

    /// <summary>Clears the preview and shrinks the dark frame back to its placeholder size.</summary>
    private void ClearPreview()
    {
        PreviewImage.Source = null;
        PreviewImage.Width = double.NaN;
        PreviewImage.Height = double.NaN;
        OpenPreviewButton.IsEnabled = false;
    }

    /// <summary>
    /// Makes the dark frame hug the rendered gradient instead of leaving empty bands above and below:
    /// the image is scaled to the largest size that fits the preview area while keeping its aspect ratio.
    /// </summary>
    private void FitPreview()
    {
        if (PreviewImage.Source is not System.Windows.Media.Imaging.BitmapSource bitmap ||
            bitmap.PixelWidth <= 0 || bitmap.PixelHeight <= 0)
        {
            PreviewImage.Width = double.NaN;
            PreviewImage.Height = double.NaN;
            OpenPreviewButton.IsEnabled = _previewPath is not null && File.Exists(_previewPath);
            return;
        }
        var availableWidth = PreviewArea.ActualWidth;
        var availableHeight = PreviewArea.ActualHeight;
        if (availableWidth <= 1 || availableHeight <= 1) return;
        var scale = Math.Min(availableWidth / bitmap.PixelWidth, availableHeight / bitmap.PixelHeight);
        PreviewImage.Width = Math.Max(1, Math.Floor(bitmap.PixelWidth * scale));
        PreviewImage.Height = Math.Max(1, Math.Floor(bitmap.PixelHeight * scale));
        OpenPreviewButton.IsEnabled = _previewPath is not null && File.Exists(_previewPath);
    }

    private void OpenPreview_Click(object sender, RoutedEventArgs e)
    {
        if (_previewPath is null || !File.Exists(_previewPath))
        {
            MessageBox.Show("当前没有可查看的预览图，请先生成预览。", "查看大图");
            return;
        }
        try
        {
            System.Diagnostics.Process.Start(new System.Diagnostics.ProcessStartInfo(_previewPath) { UseShellExecute = true });
        }
        catch (Exception ex)
        {
            App.Log(ex);
            MessageBox.Show("无法打开预览图：" + ex.Message, "查看大图");
        }
    }
}
