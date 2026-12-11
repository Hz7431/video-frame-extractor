using System.Collections.ObjectModel;
using System.Globalization;
using System.IO;
using System.Windows;
using System.Windows.Controls;
using CuvetteStudio.Core.Models;
using CuvetteStudio.Core.Services;
using Microsoft.Win32;

namespace CuvetteStudio.Views;

public partial class DetectionPage : UserControl
{
    private readonly ObservableCollection<string> _files = new();
    private readonly ObservableCollection<DetectImageResult> _results = new();
    private string _outputRoot = "";
    private readonly List<string> _outputRoots = new();
    private CancellationTokenSource? _runCts;

    public DetectionPage()
    {
        InitializeComponent();
        ImageList.ItemsSource = _files;
        ResultGrid.ItemsSource = _results;
    }

    private void AddImages_Click(object sender, RoutedEventArgs e)
    {
        var dialog = new OpenFileDialog { Multiselect = true, Filter = "图片文件|*.jpg;*.jpeg;*.png;*.bmp;*.webp;*.tif;*.tiff|所有文件|*.*" };
        if (dialog.ShowDialog() == true) AddFiles(dialog.FileNames);
    }

    private void AddFiles(IEnumerable<string> files)
    {
        if (_runCts is not null) return;
        foreach (var file in files.Where(File.Exists)) if (!_files.Contains(file, StringComparer.OrdinalIgnoreCase)) _files.Add(Path.GetFullPath(file));
    }

    private void Images_DragEnter(object sender, DragEventArgs e) { e.Effects = _runCts is null && e.Data.GetDataPresent(DataFormats.FileDrop) ? DragDropEffects.Copy : DragDropEffects.None; e.Handled = true; }
    private void Images_Drop(object sender, DragEventArgs e) { if (_runCts is null && e.Data.GetData(DataFormats.FileDrop) is string[] files) AddFiles(files); }
    private void Clear_Click(object sender, RoutedEventArgs e)
    {
        if (_runCts is not null) return;
        _files.Clear(); _results.Clear(); ExportButton.IsEnabled = false; AnnotatedImage.Source = null;
    }

    private async void Start_Click(object sender, RoutedEventArgs e)
    {
        if (_runCts is not null) return;
        if (_files.Count == 0) { MessageBox.Show("请先添加图片。"); return; }
        if (!double.TryParse(ConfidenceBox.Text, NumberStyles.Float, CultureInfo.InvariantCulture, out var confidence) || confidence is <= 0 or >= 1)
        { MessageBox.Show("置信度阈值应为 0–1 之间的小数，例如 0.35。"); return; }
        var files = _files.ToList(); // The visible list can never change halfway through this run.
        var app = App.CurrentApp;
        _runCts = CancellationTokenSource.CreateLinkedTokenSource(app.Lifetime.Token);
        _results.Clear();
        AnnotatedImage.Source = null;
        DetailText.Text = "结果分别保存到各原图所在目录；识别中不能修改图片列表，取消会保留已完成结果。";
        var sessionId = DateTime.Now.ToString("yyyyMMdd_HHmmss_fff") + "_" + Guid.NewGuid().ToString("N")[..6];
        _outputRoots.Clear();
        _outputRoot = OutputPathResolver.ForImage(files[0], sessionId);
        SetRunning(true);
        try
        {
            for (var i = 0; i < files.Count; i++)
            {
                _runCts.Token.ThrowIfCancellationRequested();
                var file = files[i];
                SummaryText.Text = $"正在识别 {i + 1}/{files.Count}：{Path.GetFileName(file)} · {app.Detector.ProviderDetail}";
                var sessionRoot = OutputPathResolver.ForImage(file, sessionId);
                if (!_outputRoots.Contains(sessionRoot, StringComparer.OrdinalIgnoreCase)) _outputRoots.Add(sessionRoot);
                var output = Path.Combine(sessionRoot, i.ToString("000") + "_" + Path.GetFileNameWithoutExtension(file));
                DetectImageResult result;
                try
                {
                    result = await app.ImageDetection.ProcessAsync(file, output, confidence, app.Settings.Iou,
                        _runCts.Token, DenseCheck.IsChecked != false);
                }
                catch (OperationCanceledException) { throw; }
                catch (Exception ex)
                {
                    App.Log(ex);
                    result = new DetectImageResult(file, "", Array.Empty<Detection>(), Array.Empty<string>(), ex.Message);
                }
                _results.Add(result);
                ResultGrid.Items.Refresh();
            }
            var merged = _results.Sum(r => r.MergedBoxes);
            var splitNote = merged > 0 ? $" 合并框切分 {merged} 处。" : "";
            SummaryText.Text = $"识别完成：{_results.Count} 张图片，共检出 {_results.Sum(r => r.Detections.Count)} 个目标，失败 {_results.Count(r => !string.IsNullOrWhiteSpace(r.Error))} 张。{splitNote}{app.Detector.ProviderDetail}";
            if (_results.Count > 0) ResultGrid.SelectedIndex = 0;
        }
        catch (OperationCanceledException)
        {
            SummaryText.Text = $"已取消：保留已完成的 {_results.Count} 张结果，可导出或重新识别。";
        }
        catch (Exception ex) { App.Log(ex); MessageBox.Show("识别未完成：" + ex.Message); }
        finally
        {
            _runCts.Dispose(); _runCts = null;
            SetRunning(false);
        }
    }

    private void Cancel_Click(object sender, RoutedEventArgs e)
    {
        _runCts?.Cancel();
        CancelButton.IsEnabled = false;
        SummaryText.Text = "正在取消：当前图片完成后停止，已生成结果会保留。";
    }

    private void SetRunning(bool running)
    {
        StartButton.IsEnabled = !running;
        CancelButton.IsEnabled = running;
        BrowseImagesButton.IsEnabled = !running;
        ClearImagesButton.IsEnabled = !running;
        ConfidenceBox.IsEnabled = !running;
        ExportButton.IsEnabled = !running && _results.Count > 0;
    }

    private void ResultGrid_SelectionChanged(object sender, SelectionChangedEventArgs e)
    {
        if (ResultGrid.SelectedItem is not DetectImageResult result) return;
        AnnotatedImage.Source = ImageLoader.Load(result.AnnotatedPath, 1000);
        DetailText.Text = $"{Path.GetFileName(result.SourcePath)}\n检出 {result.Detections.Count} 个目标，导出 {result.CropFiles.Count} 张裁剪图。" +
            (result.Detections.Count == 0 ? "\n已自动尝试旋转与多尺度，仍未检出；可适当降低置信度。" : "") +
            (string.IsNullOrWhiteSpace(result.Error) ? "" : "\n" + result.Error);
    }

    private void OpenResult_Click(object sender, RoutedEventArgs e)
    {
        if (!string.IsNullOrWhiteSpace(_outputRoot)) MainWindow.OpenDirectory(_outputRoot);
    }

    private void Export_Click(object sender, RoutedEventArgs e)
    {
        var dialog = new SaveFileDialog
        {
            Filter = "ZIP 压缩包|*.zip",
            FileName = "图片识别结果.zip",
            InitialDirectory = _files.Count > 0 ? OutputPathResolver.SourceDirectory(_files[0]) : AppPaths.DefaultOutputRoot
        };
        if (dialog.ShowDialog() != true) return;
        try
        {
            var labelFiles = _outputRoots.Where(Directory.Exists)
                .SelectMany(root => Directory.EnumerateFiles(root, "*.txt", SearchOption.AllDirectories));
            var files = _results.SelectMany(r => new[] { r.AnnotatedPath }
                .Concat(r.CropFiles)).Concat(labelFiles);
            ImageDetectionService.ExportZip(files, dialog.FileName);
            MessageBox.Show("导出完成：" + dialog.FileName);
        }
        catch (Exception ex) { MessageBox.Show("导出失败：" + ex.Message); }
    }
}
