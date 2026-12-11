using System.IO;
using System.Windows;
using System.Windows.Controls;
using CuvetteStudio.Core.Services;

namespace CuvetteStudio.Views;

public partial class GuidePage : UserControl
{
    private const string QuickStart = """
        # 快速上手

        ## 1. 添加视频并开始一个批次

        在「视频帧提取」中添加一个或多个视频。一次提交始终只在历史中形成一条批次记录，展开后可以查看每个视频的阶段、帧数、裁剪数和错误详情。

        ## 2. 结果默认放在哪里

        **默认跟随源文件。** 视频结果位于各源视频目录下的 `CuvetteStudio输出` 文件夹；图片识别结果位于各原图目录下的 `CuvetteStudio识别` 文件夹。需要统一归档时，可以在提取页关闭“保存到源视频目录”，再手动选择目录。

        ## 3. 等待与暂停时看什么

        开始后会依次显示“创建批次”“初始化模型”“处理中 / 排队中”。界面每 200 ms 合并刷新进度，避免大量视频同时上报时卡顿。暂停会保留已完成文件，下次在「历史批次」继续即可。

        ## 4. 生成浓度梯度图

        在「浓度梯度对比」中选择批次和至少两个不同浓度。程序按浓度升序排列，以整支比色皿的皿体为基准统一宽度与高度、对齐底边；实时预览确认后再导出 PNG。

        ## 文档中心

        左侧可以阅读完整使用指南、算法说明、更新记录、第三方组件说明、真实功能验证、离线启动验证、版本校验和 FFmpeg 许可证。所有内容均随程序离线携带，不依赖浏览器或网络。

        ## 最重要的结果目标

        所有提取帧和 YOLO 裁剪图都以**比色皿竖直、溶液位于底部**为目标。无色透明液体、异常打光或源图已裁掉比色皿时，程序会提示或使用明确兜底，不能补回不存在的物理像素。
        """;

    private IReadOnlyList<AppDocument> _documents = Array.Empty<AppDocument>();

    public GuidePage()
    {
        InitializeComponent();
        _documents = DocumentationService.LoadDocuments();
        DocList.ItemsSource = _documents;
        DocCountText.Text = $"{_documents.Count} 份离线文档";
        DataPathText.Text = "任务与设置：" + AppPaths.DataRoot + "；输出默认跟随源文件。";
        if (_documents.Count > 0) DocList.SelectedIndex = 0;
    }

    private void DocList_SelectionChanged(object sender, SelectionChangedEventArgs e)
    {
        if (DocList.SelectedItem is not AppDocument document) return;
        try
        {
            var quick = document.FullPath == "quickstart";
            var content = quick ? QuickStart : File.ReadAllText(document.FullPath);
            DocumentViewer.Document = MarkdownFlowConverter.Create(content, document.PlainText);
            DocTitle.Text = document.Title;
            DocSourceText.Text = quick ? "软件内置入门说明" : document.FullPath;
        }
        catch (Exception ex)
        {
            App.Log(ex);
            DocumentViewer.Document = MarkdownFlowConverter.Create("# 文档暂时无法读取\n\n" + ex.Message);
            DocSourceText.Text = document.FullPath;
        }
    }

    private void OpenData_Click(object sender, RoutedEventArgs e) => MainWindow.OpenDirectory(AppPaths.DataRoot);

    private void OpenDocsFolder_Click(object sender, RoutedEventArgs e)
    {
        var document = DocList.SelectedItem as AppDocument;
        var path = document is not null && document.FullPath != "quickstart" && File.Exists(document.FullPath)
            ? Path.GetDirectoryName(document.FullPath)!
            : Path.Combine(AppContext.BaseDirectory, "docs");
        MainWindow.OpenDirectory(path);
    }
}
