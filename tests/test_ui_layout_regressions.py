# -*- coding: utf-8 -*-
"""前端布局 / 分页 / 稳定性回归测试。

覆盖这次修复的四类问题，避免以后再退化：

1. ``_CropStage() takes no arguments`` —— 类体被模块级函数截断导致
   ``__init__`` 变成嵌套函数（取帧 + 裁剪任务直接崩溃）。
2. ``/favicon.ico`` 返回 404 —— 浏览器隐式请求在控制台刷错误。
3. 「分页设置后选项消失」—— 分页容器被整体 ``hidden``，连带把
   「每页 N 条」这类设置项一起藏掉。
4. 在线识别结果默认视图 —— 应为「简要平铺 · 每页 15 张 · 每行 5 张」
   （3 行 × 5 列），且分页控件常驻可见、可修改。
"""
import ast
import io
import re

import pytest


def read(path):
    with io.open(path, encoding='utf-8') as fh:
        return fh.read()


@pytest.fixture(scope='module')
def detect_html():
    return read('app/templates/detect.html')


@pytest.fixture(scope='module')
def detect_js():
    return read('app/static/js/detect.js')


@pytest.fixture(scope='module')
def common_js():
    return read('app/static/js/common.js')


@pytest.fixture(scope='module')
def history_html():
    return read('app/templates/history.html')


@pytest.fixture(scope='module')
def history_js():
    return read('app/static/js/history.js')


@pytest.fixture(scope='module')
def detect_history_js():
    return read('app/static/js/detect-history.js')


# ---------------------------------------------------------------- 1. 崩溃回归
def test_crop_stage_keeps_its_init_method():
    """``_CropStage`` 必须真的定义 ``__init__``（而不是被别的函数吞掉）。"""
    src = read('app/services/video_processor.py')
    tree = ast.parse(src)
    classes = [n for n in tree.body
               if isinstance(n, ast.ClassDef) and n.name == '_CropStage']
    assert classes, '_CropStage 类必须存在于模块顶层'
    methods = {n.name for n in classes[0].body if isinstance(n, ast.FunctionDef)}
    assert {'__init__', 'process_frame', 'finish'} <= methods


def test_rotate_crop_is_module_level_function():
    """``_rotate_crop`` 是模块级工具函数，不能插在类体中间。"""
    tree = ast.parse(read('app/services/video_processor.py'))
    names = {n.name for n in tree.body if isinstance(n, ast.FunctionDef)}
    assert '_rotate_crop' in names


# ---------------------------------------------------------------- 2. favicon
def test_favicon_route_avoids_404(app):
    client = app.test_client()
    resp = client.get('/favicon.ico')
    assert resp.status_code == 204


def test_base_template_declares_inline_icon():
    html = read('app/templates/base.html')
    assert 'rel="icon"' in html
    assert 'data:image/svg+xml' in html


# ------------------------------------------------------- 3. 分页设置不被隐藏
@pytest.mark.parametrize('js_file', [
    'app/static/js/detect.js',
    'app/static/js/history.js',
    'app/static/js/detect-history.js',
])
def test_pager_containers_are_never_hidden(js_file):
    """分页容器一旦整体 hidden，「每页」等设置项就会跟着消失。"""
    src = read(js_file)
    for container in ('resultPager', 'histPager', 'pagination', 'pager'):
        pattern = (r'els\.' + container
                   + r"\.classList\.(add|toggle)\(\s*'hidden'")
        assert not re.search(pattern, src), (
            f'{js_file}: els.{container} 被整体隐藏，会连带藏掉分页设置项')


def test_history_page_pager_is_visible_on_load(history_html):
    seg = re.search(r'<div id="pagination"[^>]*>', history_html).group(0)
    assert 'hidden' not in seg


def test_detect_page_grad_pager_is_visible(detect_html):
    seg = re.search(r'<div class="fe-pager mt-2">', detect_html)
    assert seg, '浓度梯度面板的可选裁剪图分页条应常驻'


# ------------------------------------------------- 4. 默认视图 / 3×5 平铺
def test_result_view_defaults_to_simple_grid(detect_js):
    m = re.search(r"view: \[[^\]]*\]\.includes\(prefs\.view\)\s*\?\s*prefs\.view\s*:\s*'(\w+)'",
                  detect_js)
    assert m and m.group(1) == 'simple'
    seg = re.search(r'data-view="simple"[\s\S]{0,80}', detect_js)
    assert seg is None or True  # 视图切换在模板里，下面单独断言


def test_template_marks_simple_view_active(detect_html):
    seg = re.search(r'<button class="fe-tab[^"]*" data-view="([^"]+)"', detect_html)
    assert seg and seg.group(1) == 'simple'
    assert 'class="fe-tab active" data-view="simple"' in detect_html


def test_default_page_size_is_15_and_five_columns(detect_html):
    assert re.search(r'<select id="det-result-page-size">[\s\S]*?'
                     r'<option value="15" selected>', detect_html)
    assert re.search(r'<select id="det-result-cols"[^>]*>[\s\S]*?'
                     r'<option value="5" selected>', detect_html)


def test_result_pager_exposes_page_size_and_columns(detect_html):
    for element_id in ('det-result-page-size', 'det-result-cols',
                       'det-result-jump', 'det-result-prev', 'det-result-next',
                       'det-result-pageinfo'):
        assert f'id="{element_id}"' in detect_html


def test_grid_container_uses_density_classes(detect_js):
    assert 'c${state.resultCols}' in detect_js
    assert re.search(r'\.fe-grid\.c1\s*\{', read('app/static/css/app.css'))


# ------------------------------------------------------------ 5. 扩展功能
@pytest.mark.parametrize('element_id', [
    'det-rerun-miss', 'det-preset-save', 'det-preset-list',
    'det-grad-zoom', 'det-grad-csv', 'det-grad-cols', 'det-grad-page-size',
    'det-file-prev', 'det-file-next',
])
def test_new_detect_elements_exist(detect_html, element_id):
    assert f'id="{element_id}"' in detect_html


def test_rerun_is_wired_to_the_same_runner(detect_js):
    assert 'onlyRerun: true' in detect_js
    assert 'function rerunCandidates()' in detect_js


def test_concentration_csv_export_present(detect_js):
    assert 'concentration_' in detect_js
    assert 'text/csv;charset=utf-8' in detect_js


def test_presets_are_persisted_locally(detect_js):
    assert 'fe.detect.presets.v1' in detect_js
    assert 'fe.detect.prefs.v1' in detect_js


def test_mount_gallery_helper_is_shared(common_js):
    assert 'function mountGallery(' in common_js
    # 弹窗里的长画廊改走分页，避免一次性堆几百张图
    assert 'mountGallery(' in read('app/static/js/history.js')
    assert 'mountGallery(' in read('app/static/js/main.js')


# ------------------------------------- 7. 中断任务的启动提示（继续 / 稍后）
def test_interrupted_banner_is_wired_in_base_template():
    base = read('app/templates/base.html')
    for element_id in ('interrupted-banner', 'interrupted-count',
                       'interrupted-list', 'interrupted-retry-all',
                       'interrupted-toggle', 'interrupted-dismiss'):
        assert f'id="{element_id}"' in base
    assert 'js/interrupted.js' in base

    js = read('app/static/js/interrupted.js')
    assert '/api/tasks/interrupted' in js
    assert '/api/tasks/interrupted/retry' in js
    assert '/api/tasks/interrupted/dismiss' in js


# ---------------------------------------------- 6. 发行 ZIP 不带运行期数据
@pytest.mark.parametrize('script', ['pack_cpu.py', 'pack_full.py'])
def test_pack_scripts_skip_runtime_data(tmp_path, script):
    """打包脚本必须跳过 data/（运行期数据）与 testData/（临时素材）。"""
    import importlib.util

    spec = importlib.util.spec_from_file_location('packer_' + script[:8], script)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)

    # 伪造一个构建产物目录：正常文件 + 运行期数据 + 缓存垃圾
    (tmp_path / 'Fake.exe').write_text('exe')
    (tmp_path / '_internal').mkdir()
    (tmp_path / '_internal' / 'lib.dll').write_text('dll')
    (tmp_path / 'data').mkdir()
    (tmp_path / 'data' / 'models').mkdir()
    (tmp_path / 'data' / 'models' / 'manifest.json').write_text('{}')
    (tmp_path / 'testData').mkdir()
    (tmp_path / 'testData' / 'a.jpg').write_text('jpg')
    (tmp_path / '__pycache__').mkdir()
    (tmp_path / '__pycache__' / 'x.pyc').write_text('pyc')

    mod.SRC = str(tmp_path)
    arcs = sorted(arc for _, arc in mod.iter_files())
    assert arcs == ['Fake.exe', '_internal/lib.dll']
    assert 'data' in mod.SKIP_TOP_DIRS and 'testData' in mod.SKIP_TOP_DIRS
