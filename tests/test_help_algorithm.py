"""Help page renders the in-repo algorithm notes (docs/algorithm.md)."""
import os

from app.utils.markdown import load_markdown_file, render_markdown

SAMPLE = """# 标题

段落里有 `code`、**粗体**、*斜体* 与 [链接](https://example.com)。

---

## 1. 小节

> 对应实现：`app/services/orientation.py`

- 第一条
- 第二条
  - 嵌套一条

1. 步骤一
2. 步骤二

```
k = min(total, max(requested, 120))
```

| 分量 | 权重 |
| --- | --- |
| 清晰度 | 0.60 |
"""


def test_render_markdown_basics():
    html, toc = render_markdown(SAMPLE)
    assert '<h3 id=' in html            # '#' becomes h3 on the help page
    assert '<h4 id=' in html            # '##' becomes h4
    assert [t['text'] for t in toc] == ['1. 小节']
    assert '<code>code</code>' in html
    assert '<strong>粗体</strong>' in html
    assert '<em>斜体</em>' in html
    assert 'href="https://example.com"' in html
    assert '<blockquote' in html
    assert '<pre class="fe-md-code">' in html
    assert 'k = min(total' in html
    assert '<table class="fe-param-table">' in html
    assert '<li>嵌套一条</li>' in html
    assert '<ol>' in html and '<ul>' in html
    assert '<hr class="fe-md-hr">' in html
    # raw HTML in the source must never survive
    assert '<script>' not in render_markdown('<script>alert(1)</script>')[0]


def test_render_markdown_escapes_html():
    html, _ = render_markdown('正文 <img src=x onerror=alert(1)> 结束')
    assert '<img' not in html
    assert '&lt;img' in html


def test_load_markdown_file_missing(tmp_path):
    assert load_markdown_file([str(tmp_path / 'nope.md')]) is None


def test_help_page_includes_algorithm_notes(app):
    client = app.test_client()
    resp = client.get('/help')
    assert resp.status_code == 200
    body = resp.get_data(as_text=True)
    assert '算法细节' in body
    assert '先看这里' in body
    assert '批次' in body
    assert '浓度梯度' in body
    # rendered from docs/algorithm.md
    assert '方向校正' in body
    assert 'probe_video_rotation' in body


def test_algorithm_doc_exists_in_repo():
    here = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
    path = os.path.join(here, 'docs', 'algorithm.md')
    assert os.path.isfile(path)
    text = load_markdown_file([path])
    assert text and '方向校正' in text
