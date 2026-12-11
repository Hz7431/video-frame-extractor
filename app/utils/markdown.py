"""A very small, dependency-free Markdown renderer.

Only what the in-repo documentation uses is supported: ATX headings,
fenced code blocks (optionally indented inside list items), pipe tables,
ordered / unordered lists with two-space nesting, block quotes, horizontal
rules, and the usual inline spans (code, bold, italic, links).

The output is HTML that is safe to embed in a Jinja template: raw HTML in
the source is escaped, and only the generated tags are emitted.
"""
import html
import re
from typing import Any, Dict, List, Optional, Tuple

_FENCE_RE = re.compile(r'^(\s*)```\s*([\w+-]*)\s*$')
_HEADING_RE = re.compile(r'^(#{1,6})\s+(.*?)\s*#*\s*$')
_HR_RE = re.compile(r'^\s*(?:-\s*){3,}$|^\s*(?:\*\s*){3,}$|^\s*(?:_\s*){3,}$')
_UL_RE = re.compile(r'^(\s*)[-*+]\s+(.*)$')
_OL_RE = re.compile(r'^(\s*)(\d+)[.)]\s+(.*)$')
_QUOTE_RE = re.compile(r'^\s*>\s?(.*)$')
_TABLE_SEP_RE = re.compile(r'^\s*\|?\s*:?-{2,}:?\s*(\|\s*:?-{2,}:?\s*)*\|?\s*$')

_INLINE_CODE_RE = re.compile(r'`([^`]+)`')
_BOLD_RE = re.compile(r'\*\*([^*]+)\*\*')
_ITALIC_RE = re.compile(r'(?<![\*\w])\*([^*\n]+)\*(?![\*\w])')
_LINK_RE = re.compile(r'\[([^\]]+)\]\(([^)\s]+)(?:\s+"[^"]*")?\)')

#: Heading level in the Markdown source -> HTML tag used on the page.
#: The help page already owns ``<h3>`` for its sections, so the document
#: title (``#``) becomes ``<h3>`` and everything below shifts one level.
_HEADING_TAGS = {1: 'h3', 2: 'h4', 3: 'h5', 4: 'h6', 5: 'h6', 6: 'h6'}


def _slug(text: str, used: Dict[str, int]) -> str:
    base = re.sub(r'[^\w\u4e00-\u9fff-]+', '-', text.strip().lower()).strip('-')
    base = base or 'section'
    count = used.get(base, 0)
    used[base] = count + 1
    return base if not count else f'{base}-{count}'


def _inline(text: str) -> str:
    """Escape, then apply inline spans (code first so its content is safe)."""
    placeholders: List[str] = []

    def stash(markup: str) -> str:
        placeholders.append(markup)
        return f'\x00{len(placeholders) - 1}\x00'

    def code_sub(match) -> str:
        return stash(f'<code>{html.escape(match.group(1))}</code>')

    text = _INLINE_CODE_RE.sub(code_sub, text)
    text = html.escape(text, quote=False)
    text = _LINK_RE.sub(
        lambda m: f'<a href="{html.escape(m.group(2), quote=True)}" '
                  f'target="_blank" rel="noopener">{m.group(1)}</a>', text)
    text = _BOLD_RE.sub(lambda m: f'<strong>{m.group(1)}</strong>', text)
    text = _ITALIC_RE.sub(lambda m: f'<em>{m.group(1)}</em>', text)

    for index, markup in enumerate(placeholders):
        text = text.replace(f'\x00{index}\x00', markup)
    return text


def _split_row(line: str) -> List[str]:
    row = line.strip()
    if row.startswith('|'):
        row = row[1:]
    if row.endswith('|'):
        row = row[:-1]
    return [cell.strip() for cell in row.split('|')]


def _render_table(lines: List[str]) -> str:
    header = _split_row(lines[0])
    body = [_split_row(line) for line in lines[2:]]
    out = ['<div class="overflow-x-auto"><table class="fe-param-table"><thead><tr>']
    out.extend(f'<th>{_inline(cell)}</th>' for cell in header)
    out.append('</tr></thead><tbody>')
    for row in body:
        out.append('<tr>')
        for index, cell in enumerate(row):
            cls = ' class="pname"' if index == 0 else ''
            out.append(f'<td{cls}>{_inline(cell)}</td>')
        out.append('</tr>')
    out.append('</tbody></table></div>')
    return ''.join(out)


def _list_item_depth(indent: str) -> int:
    return len(indent.replace('\t', '  ')) // 2


def render_markdown(text: str) -> Tuple[str, List[Dict[str, Any]]]:
    """Return ``(html, toc)``; ``toc`` lists the ``##`` headings."""
    lines = (text or '').replace('\r\n', '\n').replace('\r', '\n').split('\n')
    out: List[str] = []
    toc: List[Dict[str, Any]] = []
    used_slugs: Dict[str, int] = {}
    i = 0
    n = len(lines)

    def close_list(stack: List[str]) -> None:
        while stack:
            out.append(f'</{stack.pop()}>')

    list_stack: List[str] = []

    while i < n:
        line = lines[i]

        # ---- fenced code (may be indented inside a list item) ----
        fence = _FENCE_RE.match(line)
        if fence:
            indent = fence.group(1)
            lang = fence.group(2)
            body: List[str] = []
            i += 1
            while i < n and not _FENCE_RE.match(lines[i]):
                raw = lines[i]
                if indent and raw.startswith(indent):
                    raw = raw[len(indent):]
                body.append(raw)
                i += 1
            i += 1  # closing fence
            close_list(list_stack)
            cls = f' class="language-{html.escape(lang)}"' if lang else ''
            out.append(f'<pre class="fe-md-code"><code{cls}>'
                       + html.escape('\n'.join(body)) + '</code></pre>')
            continue

        # ---- blank ----
        if not line.strip():
            close_list(list_stack)
            i += 1
            continue

        # ---- horizontal rule ----
        if _HR_RE.match(line):
            close_list(list_stack)
            out.append('<hr class="fe-md-hr">')
            i += 1
            continue

        # ---- heading ----
        heading = _HEADING_RE.match(line)
        if heading:
            close_list(list_stack)
            level = len(heading.group(1))
            content = heading.group(2)
            tag = _HEADING_TAGS.get(level, 'h6')
            slug = _slug(re.sub(r'`|\*', '', content), used_slugs)
            if level == 2:
                toc.append({'id': slug, 'text': re.sub(r'`|\*', '', content)})
            out.append(f'<{tag} id="{slug}">{_inline(content)}</{tag}>')
            i += 1
            continue

        # ---- table ----
        if '|' in line and i + 1 < n and _TABLE_SEP_RE.match(lines[i + 1]):
            close_list(list_stack)
            block = [line, lines[i + 1]]
            i += 2
            while i < n and '|' in lines[i] and lines[i].strip():
                block.append(lines[i])
                i += 1
            out.append(_render_table(block))
            continue

        # ---- block quote ----
        quote = _QUOTE_RE.match(line)
        if quote:
            close_list(list_stack)
            block = []
            while i < n and _QUOTE_RE.match(lines[i]):
                block.append(_QUOTE_RE.match(lines[i]).group(1))
                i += 1
            out.append('<blockquote class="fe-md-quote">'
                       + '<br>'.join(_inline(b) for b in block if b.strip())
                       + '</blockquote>')
            continue

        # ---- lists ----
        ul = _UL_RE.match(line)
        ol = _OL_RE.match(line)
        if ul or ol:
            indent = (ul or ol).group(1)
            depth = _list_item_depth(indent)
            tag = 'ul' if ul else 'ol'
            while len(list_stack) > depth:
                out.append(f'</{list_stack.pop()}>')
            while len(list_stack) < depth:
                out.append(f'<{tag}>')
                list_stack.append(tag)
            if list_stack and list_stack[-1] != tag:
                out.append(f'</{list_stack.pop()}>')
            if not list_stack:
                out.append(f'<{tag}>')
                list_stack.append(tag)
            content = ul.group(2) if ul else ol.group(3)
            out.append(f'<li>{_inline(content)}</li>')
            i += 1
            continue

        # ---- paragraph ----
        close_list(list_stack)
        block = []
        while i < n and lines[i].strip() and not (
                _FENCE_RE.match(lines[i]) or _HEADING_RE.match(lines[i])
                or _HR_RE.match(lines[i]) or _UL_RE.match(lines[i])
                or _OL_RE.match(lines[i]) or _QUOTE_RE.match(lines[i])):
            block.append(lines[i].strip())
            i += 1
        out.append('<p>' + '<br>'.join(_inline(b) for b in block) + '</p>')

    close_list(list_stack)
    return '\n'.join(out), toc


def load_markdown_file(paths: List[str]) -> Optional[str]:
    """First readable file among ``paths`` (used for docs shipped with the app)."""
    for path in paths:
        try:
            with open(path, encoding='utf-8') as fh:
                text = fh.read()
        except (OSError, UnicodeDecodeError):
            continue
        if text.strip():
            return text
    return None
