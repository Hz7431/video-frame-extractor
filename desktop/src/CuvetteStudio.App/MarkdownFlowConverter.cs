using System.Text.RegularExpressions;
using System.Windows;
using System.Windows.Controls;
using System.Windows.Documents;
using System.Windows.Media;

namespace CuvetteStudio;

/// <summary>Small offline Markdown reader for the bundled guides; no network or browser control.</summary>
public static class MarkdownFlowConverter
{
    private static readonly System.Windows.Media.Brush TextBrush = new SolidColorBrush(System.Windows.Media.Color.FromRgb(35, 45, 65));
    private static readonly System.Windows.Media.Brush MutedBrush = new SolidColorBrush(System.Windows.Media.Color.FromRgb(94, 107, 130));
    private static readonly System.Windows.Media.Brush PrimaryBrush = new SolidColorBrush(System.Windows.Media.Color.FromRgb(68, 83, 220));
    private static readonly System.Windows.Media.Brush CodeBrush = new SolidColorBrush(System.Windows.Media.Color.FromRgb(246, 248, 252));

    public static FlowDocument Create(string content, bool plainText = false)
    {
        var document = new FlowDocument
        {
            FontFamily = new System.Windows.Media.FontFamily("Microsoft YaHei UI, Segoe UI"),
            FontSize = 14,
            Foreground = TextBrush,
            PagePadding = new Thickness(30, 24, 30, 30),
            ColumnWidth = double.MaxValue,
            LineHeight = 23
        };
        if (plainText)
        {
            document.Blocks.Add(new Paragraph(new Run(content))
            {
                FontFamily = new System.Windows.Media.FontFamily("Consolas, Microsoft YaHei UI"),
                FontSize = 12,
                Foreground = MutedBrush,
                Background = CodeBrush,
                Margin = new Thickness(0),
                Padding = new Thickness(14)
            });
            return document;
        }

        var lines = content.Replace("\r\n", "\n").Split('\n');
        var inCode = false;
        var code = new List<string>();
        foreach (var raw in lines)
        {
            var line = raw.TrimEnd();
            if (line.TrimStart().StartsWith("```", StringComparison.Ordinal))
            {
                if (inCode) AddCode(document, string.Join('\n', code));
                inCode = !inCode;
                code.Clear();
                continue;
            }
            if (inCode) { code.Add(line); continue; }
            if (string.IsNullOrWhiteSpace(line)) continue;
            var trimmed = line.Trim();
            if (Regex.IsMatch(trimmed, @"^[-|:\s]+$") && trimmed.Contains('|')) continue;
            if (trimmed.StartsWith("#")) { AddHeading(document, trimmed); continue; }
            if (trimmed.StartsWith("|") && trimmed.EndsWith("|")) { AddCode(document, trimmed, false); continue; }
            if (trimmed.StartsWith("- ") || trimmed.StartsWith("* "))
            {
                AddInlineParagraph(document, "•  " + trimmed[2..], new Thickness(14, 4, 0, 4), 14, TextBrush);
                continue;
            }
            if (Regex.IsMatch(trimmed, @"^\d+\.\s"))
            {
                AddInlineParagraph(document, trimmed, new Thickness(12, 4, 0, 4), 14, TextBrush);
                continue;
            }
            if (trimmed.StartsWith(">"))
            {
                AddInlineParagraph(document, trimmed.TrimStart('>', ' '), new Thickness(16, 5, 0, 5), 13, MutedBrush);
                continue;
            }
            AddInlineParagraph(document, trimmed, new Thickness(0, 4, 0, 4), 14, TextBrush);
        }
        if (code.Count > 0) AddCode(document, string.Join('\n', code));
        return document;
    }

    private static void AddHeading(FlowDocument document, string line)
    {
        var level = line.TakeWhile(c => c == '#').Count();
        var text = line[level..].Trim();
        var size = level <= 1 ? 25.0 : level == 2 ? 19.0 : 16.0;
        AddInlineParagraph(document, text,
            new Thickness(0, document.Blocks.Count == 0 ? 0 : level <= 2 ? 18 : 10, 0, 8),
            size, level <= 2 ? PrimaryBrush : TextBrush, FontWeights.SemiBold);
    }

    private static void AddCode(FlowDocument document, string text, bool padded = true)
    {
        document.Blocks.Add(new Paragraph(new Run(text))
        {
            FontFamily = new System.Windows.Media.FontFamily("Consolas, Microsoft YaHei UI"),
            FontSize = 12,
            Foreground = MutedBrush,
            Background = CodeBrush,
            Padding = padded ? new Thickness(12) : new Thickness(4),
            Margin = new Thickness(0, 4, 0, 4),
            LineHeight = 19
        });
    }

    private static void AddInlineParagraph(FlowDocument document, string text, Thickness margin,
        double size, System.Windows.Media.Brush foreground, FontWeight? weight = null)
    {
        var paragraph = new Paragraph { Margin = margin, FontSize = size, Foreground = foreground, LineHeight = size * 1.65 };
        if (weight.HasValue) paragraph.FontWeight = weight.Value;
        var parts = Regex.Split(text, @"(\*\*.*?\*\*|`.*?`)");
        foreach (var part in parts.Where(p => !string.IsNullOrEmpty(p)))
        {
            if (part.StartsWith("**") && part.EndsWith("**") && part.Length >= 4)
                paragraph.Inlines.Add(new Bold(new Run(part[2..^2])));
            else if (part.StartsWith('`') && part.EndsWith('`') && part.Length >= 2)
                paragraph.Inlines.Add(new Run(part[1..^1])
                {
                    FontFamily = new System.Windows.Media.FontFamily("Consolas, Microsoft YaHei UI"),
                    Background = CodeBrush,
                    Foreground = PrimaryBrush
                });
            else paragraph.Inlines.Add(new Run(part));
        }
        document.Blocks.Add(paragraph);
    }
}
