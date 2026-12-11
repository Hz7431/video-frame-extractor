/**
 * 在线识别页：多图批量上传 → 逐张推理（边识别边保存）→ 结果浏览 / 统计 /
 * 打包下载 → 历史记录回看与再下载。
 */
document.addEventListener('DOMContentLoaded', () => {
    const $ = (id) => document.getElementById(id);

    const els = {
        drop: $('det-drop'), input: $('det-input'),
        model: $('det-model'), modelInfo: $('det-model-info'),
        conf: $('det-conf'), iou: $('det-iou'), margin: $('det-margin'),
        enhance: $('det-enhance'), dense: $('det-dense'),
        showConf: $('det-show-conf'),
        showConfVal: $('det-show-conf-val'), rotate: $('det-rotate'),
        filePanel: $('det-file-panel'), files: $('det-files'),
        fileSum: $('det-file-sum'), clear: $('det-clear'),
        start: $('det-start'), stop: $('det-stop'), estimate: $('det-estimate'),
        progressBox: $('det-progress-box'), progressBar: $('det-progress-bar'),
        progressLabel: $('det-progress-label'),
        progressCount: $('det-progress-count'),
        progressHint: $('det-progress-hint'),
        maxMb: $('det-max-mb'), maxCount: $('det-max-count'),
        result: $('det-result'), resultModel: $('det-result-model'),
        resultMeta: $('det-result-meta'), resultStatus: $('det-result-status'),
        resultClear: $('det-result-clear'),
        resultPager: $('det-result-pager'),
        resultPageSize: $('det-result-page-size'),
        resultCols: $('det-result-cols'),
        resultJump: $('det-result-jump'),
        resultPageInfo: $('det-result-pageinfo'),
        resultPrev: $('det-result-prev'), resultNext: $('det-result-next'),
        rerunMiss: $('det-rerun-miss'),
        presetList: $('det-preset-list'), presetSave: $('det-preset-save'),
        filePageInfo: $('det-file-pageinfo'),
        filePrev: $('det-file-prev'), fileNext: $('det-file-next'),
        stats: $('det-stats'), classbars: $('det-classbars'),
        images: $('det-images'), emptyResult: $('det-empty-result'),
        sort: $('det-sort'), filterTabs: $('det-filter-tabs'),
        viewTabs: $('det-view-tabs'),
        dlAll: $('det-download-all'), dlModal: $('det-dl-modal'),
        dlOnlyCurrent: $('det-dl-onlycurrent'), dlFilterInfo: $('det-dl-filterinfo'),
        dlOnlyPicked: $('det-dl-onlypicked'), dlPickInfo: $('det-dl-pickinfo'),
        exportCsv: $('det-export-csv'), copyYolo: $('det-copy-yolo'),
        accel: $('det-accel'), resetBtn: $('det-reset-btn'),
        back: $('det-back'),
        gradBtn: $('det-gradient'), gradModal: $('det-grad-modal'),
        gradClose: $('det-grad-close'), gradClear: $('det-grad-clear'),
        gradQ: $('det-grad-q'), gradOnlyPicked: $('det-grad-onlypicked'),
        gradCrops: $('det-grad-crops'), gradAdd: $('det-grad-add'),
        gradPickedCount: $('det-grad-pickedcount'), gradTotal: $('det-grad-total'),
        gradItems: $('det-grad-items'), gradSort: $('det-grad-sort'),
        gradPos: $('det-grad-pos'), gradFs: $('det-grad-fs'),
        gradFsVal: $('det-grad-fs-val'), gradFsSel: $('det-grad-fs-sel'),
        gradBg: $('det-grad-bg'), gradUnit: $('det-grad-unit'),
        gradScale: $('det-grad-scale'), gradLive: $('det-grad-live'),
        gradGap: $('det-grad-gap'), gradGapVal: $('det-grad-gap-val'),
        gradOffset: $('det-grad-offset'),
        gradOffsetReset: $('det-grad-offset-reset'),
        gradZoom: $('det-grad-zoom'), gradCsv: $('det-grad-csv'),
        gradCols: $('det-grad-cols'), gradPageSize: $('det-grad-page-size'),
        gradPrev: $('det-grad-prev'), gradNext: $('det-grad-next'),
        gradCropInfo: $('det-grad-cropinfo'),
        gradRun: $('det-grad-run'), gradResult: $('det-grad-result'),
        gradPreview: $('det-grad-preview'), gradImg: $('det-grad-img'),
        gradMeta: $('det-grad-meta'), gradDownload: $('det-grad-download'),
        gradNew: $('det-grad-new'), gradHistory: $('det-grad-history'),
        gradHistoryList: $('det-grad-history-list'),
        histList: $('det-hist-list'), histStats: $('det-hist-stats'),
        histPager: $('det-hist-pager'), histPageInfo: $('det-hist-pageinfo'),
        histPrev: $('det-hist-prev'), histNext: $('det-hist-next'),
        histViewTabs: $('det-hist-view-tabs'),
        histPageSize: $('det-hist-page-size'),
        histSimpleCols: $('det-hist-simple-cols'),
        histDetailCols: $('det-hist-detail-cols'),
        histQ: $('det-hist-q'), histStatus: $('det-hist-status'),
        histFrom: $('det-hist-from'), histTo: $('det-hist-to'),
        histRefresh: $('det-hist-refresh'),
    };

    /* ---------- 界面偏好（跨会话记忆，避免每次重设） ---------- */
    const PREF_KEY = 'fe.detect.prefs.v1';
    const PRESET_KEY = 'fe.detect.presets.v1';

    function loadPrefs() {
        try {
            return JSON.parse(localStorage.getItem(PREF_KEY) || '{}') || {};
        } catch (err) { return {}; }
    }

    function savePrefs(patch) {
        try {
            const cur = loadPrefs();
            localStorage.setItem(PREF_KEY, JSON.stringify({ ...cur, ...patch }));
        } catch (err) { /* 隐私模式下忽略 */ }
    }

    const prefs = loadPrefs();

    const state = {
        models: [], defaults: {}, limits: {},
        files: [],          // {key, file, status, record, error, url}
        jobId: null, job: null,
        running: false, stopRequested: false,
        filter: 'all', sort: 'index', showConf: 0,
        resultPage: 0,
        resultPageSize: Number(prefs.resultPageSize) || 15,
        resultCols: Number(prefs.resultCols) || 5,
        // 默认「简要平铺」，3 行 × 5 列 = 每页 15 张（用户可改）
        view: ['simple', 'detail', 'list'].includes(prefs.view) ? prefs.view : 'simple',
        filePage: 0, filePageSize: Number(prefs.filePageSize) || 12,
        gradPicked: new Map(),        // cropKey -> {imIndex, cropFile, conf, class}
        gradItems: [],                // {cropKey, label(数值), note, thumb}
        gradOffsetX: 0, gradOffsetY: 0,
        gradLastResult: null,
        gradPage: 0, gradPageSize: Number(prefs.gradPageSize) || 48,
        gradCols: Number(prefs.gradCols) || 6,
        gradZoom: prefs.gradZoom || 'fit',   // fit | big
        histPage: 0,
        histPageSize: Number(prefs.histPageSize) || 15,
        histTotal: 0,
        histView: ['list', 'simple', 'detail'].includes(prefs.histView) ? prefs.histView : 'list',
        histSimpleCols: Number(prefs.histSimpleCols) || 5,
        histDetailCols: Number(prefs.histDetailCols) || 3,
        histJobs: [], seq: 0,
    };

    /* 把状态回写到界面控件（分页/视图设置常驻可见，绝不被隐藏） */
    function syncPagerControls() {
        if (els.resultPageSize) els.resultPageSize.value = String(state.resultPageSize);
        if (els.resultCols) els.resultCols.value = String(state.resultCols);
        if (els.histPageSize) els.histPageSize.value = String(state.histPageSize);
        if (els.histSimpleCols) els.histSimpleCols.value = String(state.histSimpleCols);
        if (els.histDetailCols) els.histDetailCols.value = String(state.histDetailCols);
        if (els.gradCols) els.gradCols.value = String(state.gradCols);
        if (els.gradPageSize) els.gradPageSize.value = String(state.gradPageSize);
        els.viewTabs.querySelectorAll('.fe-tab').forEach((t) =>
            t.classList.toggle('active', t.dataset.view === state.view));
        els.histViewTabs.querySelectorAll('.fe-tab').forEach((t) =>
            t.classList.toggle('active', t.dataset.hview === state.histView));
    }


    const STATUS_LABEL = {
        completed: ['green', '全部成功'],
        partial: ['amber', '部分成功'],
        failed: ['red', '失败'],
        running: ['blue', '识别中'],
        interrupted: ['gray', '已中断'],
    };

    const blobUrls = [];
    function fileUrl(file) {
        const u = URL.createObjectURL(file);
        blobUrls.push(u);
        return u;
    }

    /* =========================== 初始化 =========================== */
    async function init() {
        try {
            const opt = await apiFetch('/api/detect/options');
            state.models = opt.models || [];
            state.defaults = opt.defaults || {};
            state.limits = opt.limits || {};
            fillModels(opt.default_model_id);
            els.conf.value = state.defaults.conf;
            els.iou.value = state.defaults.iou;
            els.margin.value = state.defaults.margin;
            els.maxMb.textContent = state.limits.max_image_mb;
            els.maxCount.textContent = state.limits.max_images;
        } catch (err) {
            Toast.error('无法读取识别配置：' + (err.message || err));
        }
        loadAccel();
        loadHistory();
        syncPagerControls();
        renderPresets();
        applyGradZoom();

        // 深链接：/detect?job=<id> 直接打开某条历史记录的结果
        //         附带 &grad=1 可再直接展开「浓度梯度图」面板
        const qs = new URLSearchParams(location.search);
        const deepJob = qs.get('job')
            || (location.hash.startsWith('#job=') ? location.hash.slice(5) : '');
        if (deepJob && /^[0-9a-f]{32}$/.test(deepJob)) {
            openJob(deepJob).then(() => {
                if (qs.get('grad') === '1') openGradPanel(null);
            });
        }
    }

    function fillModels(selectedId) {
        if (!state.models.length) {
            els.model.innerHTML = '<option value="">（无可用模型）</option>';
            return;
        }
        els.model.innerHTML = state.models.map((m) => `
            <option value="${escapeHtml(m.id)}" ${m.id === selectedId ? 'selected' : ''}>
                ${escapeHtml(m.name)}${m.default ? '（默认）' : ''}
            </option>`).join('');
        updateModelInfo();
    }

    function currentModel() {
        return state.models.find((m) => m.id === els.model.value) || null;
    }

    function updateModelInfo() {
        const m = currentModel();
        if (!m) { els.modelInfo.innerHTML = '&nbsp;'; return; }
        els.modelInfo.innerHTML =
            `${m.is_builtin ? '内置模型' : '自定义权重'} · ${m.format.toUpperCase()} 格式 · `
            + `${m.n_classes} 个类别：${escapeHtml((m.class_names || []).join('、') || '—')}`;
    }

    async function loadAccel() {
        try {
            const info = await (await fetch(apiUrl('/api/accel'))).json();
            if (!info || !info.ready) {
                els.accel.textContent = '引擎探测中…';
                return;
            }
            els.accel.innerHTML = `
                <div class="flex items-center gap-2 mb-1">
                    <span class="fe-badge ${info.provider === 'cv2.dnn' ? 'gray' : 'green'}">
                        <i class="fas fa-microchip"></i>${escapeHtml(info.provider_name || info.provider || '-')}
                    </span>
                </div>
                <div class="text-gray-500">${escapeHtml(info.detail || info.headline || '')}</div>`;
        } catch (err) {
            els.accel.textContent = '引擎信息不可用';
        }
    }

    /* =========================== 选择文件 =========================== */
    const ALLOWED = () => (state.limits.exts || ['jpg', 'png', 'bmp']);

    function acceptFile(file) {
        const name = file.name || '';
        const ext = (name.split('.').pop() || '').toLowerCase();
        if (!ALLOWED().includes(ext)) {
            return `不支持的格式 .${ext}`;
        }
        if (file.size > (state.limits.max_image_mb || 40) * 1024 * 1024) {
            return `超过 ${state.limits.max_image_mb}MB 上限`;
        }
        return null;
    }

    function addFiles(list) {
        const max = state.limits.max_images || 300;
        let rejected = 0, dup = 0, added = 0;
        Array.from(list).forEach((file) => {
            if (state.files.length >= max) { rejected += 1; return; }
            const err = acceptFile(file);
            const key = `${file.name}|${file.size}|${file.lastModified}`;
            if (state.files.some((f) => f.key === key)) { dup += 1; return; }
            state.files.push({
                key, file, status: err ? 'invalid' : 'pending',
                error: err, record: null, url: fileUrl(file),
            });
            added += 1;
        });
        if (rejected) Toast.warning(`超出单任务 ${max} 张上限，已忽略 ${rejected} 个文件`);
        if (dup) Toast.info(`已跳过 ${dup} 个重复文件`);
        // 新增的文件可能落在最后一页：自动翻过去，避免"加了却看不见"
        if (added && state.files.length > state.filePageSize) {
            state.filePage = Math.floor((state.files.length - 1) / state.filePageSize);
        }
        renderFiles();
    }

    function removeFile(i) {
        state.files.splice(i, 1);
        renderFiles();
    }

    function renderFiles() {
        const n = state.files.length;
        els.filePanel.classList.toggle('hidden', n === 0);
        const totalBytes = state.files.reduce((s, f) => s + f.file.size, 0);
        const bad = state.files.filter((f) => f.status === 'invalid').length;
        els.fileSum.textContent =
            `（共 ${n} 张 · ${formatFileSize(totalBytes)}${bad ? ` · ${bad} 张不可用` : ''}）`;

        // 清单分页：图片很多时不必长距离滚动
        const pages = Math.max(1, Math.ceil(n / state.filePageSize));
        state.filePage = Math.max(0, Math.min(state.filePage, pages - 1));
        const start = state.filePage * state.filePageSize;
        const pageFiles = state.files.slice(start, start + state.filePageSize);
        if (els.filePageInfo) {
            els.filePageInfo.textContent = n
                ? `第 ${state.filePage + 1} / ${pages} 页` : '';
        }
        if (els.filePrev) els.filePrev.disabled = state.filePage <= 0;
        if (els.fileNext) els.fileNext.disabled = state.filePage >= pages - 1;

        els.files.innerHTML = pageFiles.map((f, k) => {
            const i = start + k;
            const cls = f.status === 'done' ? 'done'
                : f.status === 'failed' || f.status === 'invalid' ? 'failed'
                    : f.status === 'active' ? 'active' : '';
            const icon = f.status === 'done'
                ? '<i class="fas fa-circle-check text-emerald-500"></i>'
                : f.status === 'failed' || f.status === 'invalid'
                    ? '<i class="fas fa-circle-exclamation text-red-500"></i>'
                    : f.status === 'active'
                        ? '<i class="fas fa-spinner fa-spin text-blue-500"></i>'
                        : '<i class="fas fa-image text-gray-300"></i>';
            const note = f.status === 'invalid' ? escapeHtml(f.error)
                : f.status === 'failed' ? escapeHtml(f.error || '识别失败')
                    : f.status === 'done'
                        ? `检出 ${f.record ? (f.record.total_detections || 0) : 0} 个 · 裁剪 ${f.record ? (f.record.count || 0) : 0} 张`
                        : '等待识别';
            return `
            <div class="fe-file-row ${cls}">
                <img class="fe-file-thumb" src="${f.url}" alt="">
                <span class="fe-file-name" title="${escapeHtml(f.file.name)}">${escapeHtml(f.file.name)}</span>
                <span class="text-[11px] text-gray-400 hidden sm:inline">${note}</span>
                <span class="fe-file-size">${formatFileSize(f.file.size)}</span>
                ${icon}
                <button class="text-gray-300 hover:text-red-500 px-1" data-remove="${i}" title="移除">
                    <i class="fas fa-times"></i>
                </button>
            </div>`;
        }).join('');
        els.files.querySelectorAll('[data-remove]').forEach((btn) => {
            btn.addEventListener('click', (e) => {
                e.stopPropagation();
                removeFile(Number(btn.dataset.remove));
            });
        });
        const runnable = state.files.filter((f) => f.status !== 'invalid').length;
        els.start.disabled = state.running || runnable === 0;
        els.estimate.textContent = runnable
            ? `待识别 ${runnable} 张${state.files.some((f) => f.status === 'done') ? '（已完成的可重新跑）' : ''}`
            : '';
        refreshRerun();
    }

    /* 未检出 / 失败的可重跑数量：决定「只重跑」按钮是否可用 */
    function rerunCandidates() {
        return state.files.filter((f) => {
            if (f.status === 'invalid') return false;
            if (f.status !== 'done' && f.status !== 'failed') return false;
            if (f.status === 'failed') return true;
            const r = f.record || {};
            return (r.count || 0) === 0;
        });
    }

    function refreshRerun() {
        if (!els.rerunMiss) return;
        const n = rerunCandidates().length;
        els.rerunMiss.disabled = state.running || n === 0;
        els.rerunMiss.innerHTML = n
            ? `<i class="fas fa-rotate"></i>重跑未检出/失败（${n}）`
            : '<i class="fas fa-rotate"></i>重跑未检出/失败';
    }

    els.drop.addEventListener('click', () => els.input.click());
    els.input.addEventListener('change', (e) => {
        addFiles(e.target.files);
        e.target.value = '';
    });
    ['dragenter', 'dragover', 'dragleave', 'drop'].forEach((ev) => {
        els.drop.addEventListener(ev, (e) => {
            e.preventDefault();
            e.stopPropagation();
            if (ev === 'dragenter' || ev === 'dragover') els.drop.classList.add('drag-over');
            else {
                els.drop.classList.remove('drag-over');
                if (ev === 'drop' && e.dataTransfer && e.dataTransfer.files.length) {
                    addFiles(e.dataTransfer.files);
                }
            }
        });
    });
    els.clear.addEventListener('click', () => {
        state.files = [];
        state.filePage = 0;
        renderFiles();
    });
    if (els.filePrev) els.filePrev.addEventListener('click', () => {
        if (state.filePage > 0) { state.filePage -= 1; renderFiles(); }
    });
    if (els.fileNext) els.fileNext.addEventListener('click', () => {
        state.filePage += 1;
        renderFiles();
    });
    els.model.addEventListener('change', updateModelInfo);
    els.showConf.addEventListener('input', () => {
        state.showConf = parseFloat(els.showConf.value) || 0;
        els.showConfVal.textContent = state.showConf.toFixed(2);
        renderImages();
    });

    // Ctrl+V 粘贴截图
    document.addEventListener('paste', (e) => {
        const items = (e.clipboardData && e.clipboardData.files) || [];
        if (!items.length) return;
        const imgs = Array.from(items).filter((f) => f.type.startsWith('image/'));
        if (!imgs.length) return;
        imgs.forEach((f, i) => {
            if (!f.name || f.name === 'image.png') {
                const stamp = new Date().toISOString().replace(/[:.]/g, '-').slice(0, 19);
                Object.defineProperty(f, 'name', {
                    value: `pasted_${stamp}${imgs.length > 1 ? `_${i + 1}` : ''}.png`,
                });
            }
        });
        addFiles(imgs);
        Toast.success(`已从剪贴板添加 ${imgs.length} 张图片`);
    });

    // Enter 开始识别；Shift+Enter 只重跑未检出/失败
    document.addEventListener('keydown', (e) => {
        if (e.key !== 'Enter' || state.running) return;
        const tag = (e.target.tagName || '').toLowerCase();
        if (tag === 'input' || tag === 'select' || tag === 'textarea') return;
        if (els.dlModal.classList.contains('hidden') === false) return;
        if (els.gradModal.classList.contains('hidden') === false) return;
        if (!state.files.some((f) => f.status !== 'invalid')) return;
        if (e.shiftKey) {
            if (rerunCandidates().length) startRun({ onlyRerun: true });
            return;
        }
        startRun();
    });

    els.resetBtn.addEventListener('click', () => {
        if (state.running) return;
        state.files = [];
        state.job = null;
        state.jobId = null;
        state.filePage = 0;
        state.gradPicked = new Map();
        state.gradItems = [];
        state.gradLastResult = null;
        renderFiles();
        els.result.classList.add('hidden');
        els.progressBox.classList.add('hidden');
        els.back.classList.add('hidden');
    });

    /* =========================== 参数预设 =========================== */
    /* 常用参数组合一键切换，保存在本机浏览器（不写服务器）。 */
    function readPresets() {
        try {
            const arr = JSON.parse(localStorage.getItem(PRESET_KEY) || '[]');
            return Array.isArray(arr) ? arr : [];
        } catch (err) { return []; }
    }

    function writePresets(list) {
        try {
            localStorage.setItem(PRESET_KEY, JSON.stringify(list.slice(0, 12)));
        } catch (err) { /* 忽略 */ }
    }

    function currentParams() {
        return {
            model_id: els.model.value,
            conf: els.conf.value,
            iou: els.iou.value,
            margin: els.margin.value,
            enhance: els.enhance.checked,
            dense: els.dense ? els.dense.checked : true,
            rotate: els.rotate.value,
        };
    }

    function renderPresets() {
        if (!els.presetList) return;
        const list = readPresets();
        els.presetList.innerHTML = list.length
            ? list.map((p, i) => `
                <span class="fe-preset-chip" data-preset="${i}" title="套用预设：conf ${escapeHtml(p.conf)} / IoU ${escapeHtml(p.iou)} / 外扩 ${escapeHtml(p.margin)}${p.enhance ? ' / 增强' : ''}">
                    <i class="fas fa-bookmark"></i>${escapeHtml(p.name)}
                    <button class="x" data-preset-del="${i}" title="删除该预设">✕</button>
                </span>`).join('')
            : '<span class="text-[11px] text-gray-400">（还没有预设）</span>';
        els.presetList.querySelectorAll('[data-preset]').forEach((chip) => {
            chip.addEventListener('click', (e) => {
                if (e.target.closest('[data-preset-del]')) return;
                const p = readPresets()[Number(chip.dataset.preset)];
                if (!p) return;
                if (p.model_id && state.models.some((m) => m.id === p.model_id)) {
                    els.model.value = p.model_id;
                    updateModelInfo();
                }
                els.conf.value = p.conf;
                els.iou.value = p.iou;
                els.margin.value = p.margin;
                els.enhance.checked = !!p.enhance;
                if (els.dense && p.dense !== undefined) els.dense.checked = !!p.dense;
                if (p.rotate) els.rotate.value = p.rotate;
                Toast.success(`已套用预设「${p.name}」`);
            });
        });
        els.presetList.querySelectorAll('[data-preset-del]').forEach((btn) => {
            btn.addEventListener('click', (e) => {
                e.stopPropagation();
                const list2 = readPresets();
                list2.splice(Number(btn.dataset.presetDel), 1);
                writePresets(list2);
                renderPresets();
            });
        });
    }

    if (els.presetSave) {
        els.presetSave.addEventListener('click', () => {
            const p = currentParams();
            const name = window.prompt(
                '预设名称（例如：比色皿-默认 / 弱光-高召回）',
                `conf ${p.conf}${p.enhance ? ' +增强' : ''}`);
            if (name === null) return;
            const trimmed = (name || '').trim().slice(0, 20) || `预设 ${readPresets().length + 1}`;
            const list = readPresets().filter((x) => x.name !== trimmed);
            list.unshift({ name: trimmed, ...p });
            writePresets(list);
            renderPresets();
            Toast.success(`已保存预设「${trimmed}」`);
        });
    }

    /* =========================== 执行识别 =========================== */
    els.start.addEventListener('click', () => startRun());
    if (els.rerunMiss) els.rerunMiss.addEventListener('click', () => startRun({ onlyRerun: true }));
    els.stop.addEventListener('click', () => {
        state.stopRequested = true;
        els.stop.disabled = true;
        els.progressLabel.innerHTML =
            '<i class="fas fa-circle-stop mr-1 text-amber-500"></i>正在停止，等待当前图片结束…';
    });

    async function startRun(opts) {
        const onlyRerun = !!(opts && opts.onlyRerun);
        const queue = onlyRerun
            ? rerunCandidates()
            : state.files.filter((f) => f.status !== 'invalid');
        if (!queue.length) {
            Toast.error(onlyRerun ? '没有需要重跑的图片（未检出 / 失败）' : '请先选择至少一张图片');
            return;
        }
        if (state.running) return;

        state.running = true;
        state.stopRequested = false;
        els.start.disabled = true;
        els.stop.classList.remove('hidden');
        els.stop.disabled = false;
        els.progressBox.classList.remove('hidden');
        els.progressBar.style.width = '0%';
        els.progressCount.textContent = `0 / ${queue.length}`;
        els.progressLabel.innerHTML = onlyRerun
            ? '<i class="fas fa-rotate fa-spin mr-1 text-amber-500"></i>正在重跑未检出 / 失败的图片…'
            : '<i class="fas fa-spinner fa-spin mr-1 text-emerald-500"></i>正在创建识别任务…';
        els.progressHint.textContent = '每识别完一张图片都会立刻写入历史记录，可随时中断。';

        // 只重置进入本次队列的图片，其余保持原结果（重跑模式的关键）
        queue.forEach((f) => { f.status = 'pending'; f.record = null; f.error = null; });
        renderFiles();
        if (onlyRerun) {
            Toast.info(`只重跑 ${queue.length} 张未检出 / 失败的图片，`
                + '已成功检出的会保留原结果；本次重跑会生成一条新的历史记录。');
        }

        const params = {
            model_id: els.model.value,
            conf: parseFloat(els.conf.value),
            iou: parseFloat(els.iou.value),
            margin: parseFloat(els.margin.value) || 0,
            enhance: els.enhance.checked,
            rotate: els.rotate.value,
        };

        let done = 0;
        const started = Date.now();
        try {
            const created = await apiFetch('/api/detect/jobs', {
                method: 'POST',
                headers: { 'Content-Type': 'application/json' },
                body: JSON.stringify(params),
            });
            state.jobId = created.job_id;
            state.mediaPrefix = created.media_prefix;
            els.progressLabel.innerHTML =
                '<i class="fas fa-spinner fa-spin mr-1 text-emerald-500"></i>识别中…';

            for (const item of queue) {
                if (state.stopRequested) break;
                item.status = 'active';
                renderFiles();
                try {
                    const form = new FormData();
                    form.append('image', item.file, item.file.name);
                    const res = await apiFetch(
                        `/api/detect/jobs/${state.jobId}/images`,
                        { method: 'POST', body: form });
                    item.record = res.image;
                    item.status = res.image.status === 'ok' ? 'done' : 'failed';
                    item.error = res.image.error || null;
                } catch (err) {
                    item.status = 'failed';
                    item.error = err.message || String(err);
                }
                done += 1;
                const pct = Math.round((done / queue.length) * 100);
                els.progressBar.style.width = `${pct}%`;
                els.progressCount.textContent = `${done} / ${queue.length}`;
                const secs = (Date.now() - started) / 1000;
                const eta = done < queue.length
                    ? Math.round((secs / done) * (queue.length - done)) : 0;
                els.progressHint.textContent = done < queue.length
                    ? `平均 ${(secs / done).toFixed(1)} 秒/张 · 预计还需 ${eta} 秒`
                    : `全部完成，用时 ${secs.toFixed(1)} 秒`;
                renderFiles();
                if (done % 3 === 0 || done === queue.length) {
                    await finalize(true).catch(() => {});
                }
            }

            const job = await finalize(false);
            state.job = job;
            renderResult(job);
            els.progressLabel.innerHTML = state.stopRequested
                ? '<i class="fas fa-circle-stop mr-1 text-amber-500"></i>已停止'
                : '<i class="fas fa-circle-check mr-1 text-emerald-500"></i>识别完成';
            Toast.success(state.stopRequested
                ? `已停止，已完成 ${done} 张并保存到历史`
                : `识别完成：${done} 张图片`);
            loadHistory();
        } catch (err) {
            Toast.error('识别失败：' + (err.message || err));
            els.progressLabel.innerHTML =
                '<i class="fas fa-circle-exclamation mr-1 text-red-500"></i>识别中断';
        } finally {
            state.running = false;
            state.stopRequested = false;
            els.stop.classList.add('hidden');
            renderFiles();
        }
    }

    async function finalize(silent) {
        if (!state.jobId) return null;
        const r = await apiFetch(`/api/detect/jobs/${state.jobId}/finalize`,
            { method: 'POST' });
        if (!silent) return r.job;
        return r.job;
    }

    /* =========================== 结果渲染 =========================== */
    function renderResult(job) {
        if (!job) return;
        els.result.classList.remove('hidden');
        els.result.dataset.jobId = job.job_id;
        const s = job.summary || {};
        const st = STATUS_LABEL[job.status] || ['gray', job.status];
        els.resultStatus.className = `fe-badge ${st[0]}`;
        els.resultStatus.innerHTML = `<i class="fas fa-circle"></i>${st[1]}`;
        els.resultModel.innerHTML = job.model_name
            ? `<span class="text-cyan-700 font-semibold">模型：</span>${escapeHtml(job.model_name)}`
            : '';
        els.resultMeta.innerHTML =
            `任务 <span class="fe-mono text-blue-600 font-semibold">${escapeHtml(job.job_id.slice(0, 8))}</span>`
            + `<span class="text-gray-400"> · </span>`
            + `<span class="text-gray-500">${formatDateTime(job.created_at)}</span>`
            + `<span class="text-gray-400"> · </span>`
            + `<span class="text-gray-400">参数：</span>`
            + `<span class="text-amber-600 font-medium">conf ${job.params.conf}</span>`
            + `<span class="text-gray-400"> / </span>`
            + `<span class="text-amber-600 font-medium">IoU ${job.params.iou}</span>`
            + `<span class="text-gray-400"> / </span>`
            + `<span class="text-amber-600 font-medium">外扩 ${job.params.margin}</span>`
            + `${job.params.enhance ? ' <span class="fe-chip">多角度增强</span>' : ''}`;

        state.resultPage = 0;

        const conf = s.conf || {};
        els.stats.innerHTML = [
            statCard(s.images || 0, '图片总数', 'blue'),
            statCard(s.images_detected || 0, '有检出的图片', 'green'),
            statCard(s.images_empty || 0, '未检出目标', 'gray'),
            statCard(s.total_detections || 0, '检出目标总数', 'blue'),
            statCard(s.total_crops || 0, '裁剪图片数', 'green'),
            statCard(conf.mean != null ? conf.mean : '-', '平均置信度', 'amber'),
        ].join('');

        const counts = s.class_crops || {};
        const maxCount = Math.max(1, ...Object.values(counts));
        els.classbars.innerHTML = Object.keys(counts).length
            ? `<p class="text-xs text-gray-500 mb-1.5"><i class="fas fa-chart-simple mr-1"></i>各类别裁剪数量</p>`
            + Object.entries(counts)
                .sort((a, b) => b[1] - a[1])
                .map(([name, n]) => `
                <div class="fe-bar-row">
                    <span class="n" title="${escapeHtml(name)}">${escapeHtml(name)}</span>
                    <span class="fe-bar-track"><i class="fe-bar-fill" style="width:${Math.round(n / maxCount * 100)}%"></i></span>
                    <span class="c">${n} 张</span>
                </div>`).join('')
            : '<p class="text-xs text-gray-400">本次没有裁剪出任何目标。</p>';

        state.filter = 'all';
        els.filterTabs.querySelectorAll('.fe-tab').forEach((t) =>
            t.classList.toggle('active', t.dataset.filter === 'all'));
        els.dlFilterInfo.textContent = '';
        renderImages();
        els.result.scrollIntoView({ behavior: 'smooth', block: 'start' });
    }

    function statCard(v, k, tone) {
        return `<div class="fe-stat"><div class="v ${tone || ''}">${escapeHtml(String(v))}</div>
                <div class="k">${escapeHtml(k)}</div></div>`;
    }

    function visibleImages() {
        const job = state.job;
        if (!job) return [];
        let imgs = (job.images || []).slice();
        if (state.showConf > 0) {
            imgs = imgs.map((im) => {
                const dets = (im.detections || []).filter((d) => d.conf >= state.showConf);
                const crops = (im.crops || []).filter((c) => c.conf >= state.showConf);
                return { ...im, detections: dets, crops, count: crops.length };
            });
        }
        imgs = imgs.filter((im) => {
            if (state.filter === 'hit') return (im.detections || []).length > 0;
            if (state.filter === 'miss') return im.status === 'ok' && !(im.detections || []).length;
            if (state.filter === 'fail') return im.status !== 'ok';
            return true;
        });
        const avgConf = (im) => {
            const dets = im.detections || [];
            return dets.length ? dets.reduce((a, d) => a + d.conf, 0) / dets.length : 0;
        };
        const sorters = {
            index: (a, b) => a.index - b.index,
            crops: (a, b) => (b.crops || []).length - (a.crops || []).length,
            conf: (a, b) => avgConf(b) - avgConf(a),
            name: (a, b) => String(a.name).localeCompare(String(b.name), 'zh-CN'),
        };
        imgs.sort(sorters[state.sort] || sorters.index);
        return imgs;
    }

    function media(rel) { return `${state.mediaPrefix}/${rel}`; }

    function lightboxItemsFor(image) {
        const items = [];
        if (image.image) {
            items.push({
                src: media(image.image), title: image.name,
                meta: `原图 · ${image.width}×${image.height}`,
                download: media(image.image), filename: image.name,
            });
        }
        if (image.annotated) {
            items.push({
                src: media(image.annotated), title: `${image.name}（标注预览）`,
                meta: `检出 ${(image.detections || []).length} 个目标`,
                download: media(image.annotated),
                filename: `${image.key}_annotated.jpg`,
            });
        }
        (image.crops || []).forEach((c) => {
            items.push({
                src: media(c.file), title: c.name || c.file,
                meta: `${c.class} · 置信度 ${c.conf} · ${c.w}×${c.h}px`,
                download: media(c.file), filename: c.name || 'crop.jpg',
            });
        });
        return items;
    }

    function renderImages() {
        const job = state.job;
        if (!job) return;
        const all = visibleImages();
        els.emptyResult.classList.toggle('hidden', all.length > 0);
        // 分页（默认每页 15 张 = 3 行 × 5 列，用户可在分页条上修改）
        const pages = Math.max(1, Math.ceil(all.length / state.resultPageSize));
        state.resultPage = Math.max(0, Math.min(state.resultPage, pages - 1));
        const start = state.resultPage * state.resultPageSize;
        const imgs = all.slice(start, start + state.resultPageSize);
        els.resultPageInfo.innerHTML =
            `第 <b>${state.resultPage + 1}</b> / ${pages} 页 · 共 <b>${all.length}</b> 张` +
            (state.view === 'simple' ? ` · 每行 ${state.resultCols} 张` : '');
        els.resultPrev.disabled = state.resultPage <= 0;
        els.resultNext.disabled = state.resultPage >= pages - 1;
        if (els.resultJump) {
            els.resultJump.max = String(pages);
            els.resultJump.value = String(state.resultPage + 1);
        }
        els.images.dataset.view = state.view;
        // 密度网格：简要平铺用用户选定的列数；详细/列表模式单列堆叠
        const gridCls = ['fe-grid'];
        if (state.view === 'simple') gridCls.push(`c${state.resultCols}`);
        else gridCls.push('c1');
        els.images.className = gridCls.join(' ');
        if (state.view === 'list') renderListView(imgs);
        else if (state.view === 'simple') renderSimpleGrid(imgs);
        else renderDetailGrid(imgs);
    }

    // 一张图的状态徽章 / 统计 chips，三种视图共用
    function imgBadge(im) {
        const dets = im.detections || [];
        const ok = im.status === 'ok';
        return !ok
            ? '<span class="fe-badge red"><i class="fas fa-triangle-exclamation"></i>识别失败</span>'
            : dets.length
                ? `<span class="fe-badge green"><i class="fas fa-check"></i>检出 ${dets.length}</span>`
                : '<span class="fe-badge amber"><i class="fas fa-minus"></i>未检出</span>';
    }

    function imgChips(im) {
        const dets = im.detections || [];
        const crops = im.crops || [];
        const avg = dets.length
            ? (dets.reduce((a, d) => a + d.conf, 0) / dets.length).toFixed(3) : '—';
        const splitInfo = im.dense_split || null;
        const splitChip = splitInfo && splitInfo.merged_boxes
            ? `<span class="text-emerald-600">合并框 ${splitInfo.before}→${splitInfo.detections}</span>`
            : '';
        return [
            `<span>目标 ${dets.length}</span>`,
            splitChip,
            `<span>裁剪 ${crops.length}</span>`,
            `<span>均值 ${avg}</span>`,
            `<span>${im.elapsed_ms} ms</span>`,
        ].filter(Boolean).join('<span class="dot">·</span>');
    }

    // 裁剪图：缩略图 + 勾选框（用于浓度梯度）
    function cropBox(im, c, globalIndex) {
        const checked = state.gradPicked.has(cropKeyOf(im, c)) ? 'checked' : '';
        return `
        <div class="fe-crop fe-zoomable" data-lb="${globalIndex}"
             data-lb-crop="${escapeHtml(c.file)}"
             data-pick-crop="${escapeHtml(c.file)}"
             title="${escapeHtml(c.class)} · ${c.conf} · ${c.w}×${c.h}px">
            <img src="${media(c.file)}" loading="lazy" alt="">
            <span class="conf">${c.conf}</span>
            <label class="fe-crop-pick" title="勾选后加入浓度梯度列表"
                   onclick="event.stopPropagation()">
                <input type="checkbox" class="crop-check accent-emerald-500"
                       data-crop-key="${escapeHtml(cropKeyOf(im, c))}" ${checked}>
            </label>
        </div>`;
    }

    function cropKeyOf(im, c) {
        return `${im.index}|${c.file}`;
    }

    // —— 详细平铺：每图一张大卡片（原图 + 标注 + 裁剪缩略图 + 明细）——
    function renderDetailGrid(imgs) {
        const job = state.job;
        const idxOf = (im) => (job.images || []).findIndex((x) => x.index === im.index);
        els.images.innerHTML = imgs.map((im) => {
            const dets = im.detections || [];
            const crops = im.crops || [];
            const avg = dets.length
                ? (dets.reduce((a, d) => a + d.conf, 0) / dets.length).toFixed(3) : '—';
            const ok = im.status === 'ok';
            const globalIndex = idxOf(im);
            const lb = lightboxItemsFor(im).length;
            return `
            <div class="fe-img-card" data-index="${im.index}">
                <div class="head">
                    <span class="fe-badge gray">#${im.index}</span>
                    <span class="name" title="${escapeHtml(im.name)}">${escapeHtml(im.name)}</span>
                    ${imgBadge(im)}
                </div>
                <div class="fe-img-media">
                    <div class="pane fe-zoomable" data-lb="${globalIndex}" data-lb-offset="0">
                        ${im.image ? `<img src="${media(im.image)}" loading="lazy" alt="原图">`
                                    : '<span class="text-gray-500 text-xs">无原图</span>'}
                        <span class="tag">原图 ${im.width}×${im.height}</span>
                    </div>
                    <div class="pane fe-zoomable" data-lb="${globalIndex}" data-lb-offset="1">
                        ${im.annotated ? `<img src="${media(im.thumb || im.annotated)}" loading="lazy" alt="标注"
                             onerror="this.src='${media(im.annotated)}'">`
                                       : '<span class="text-gray-500 text-xs">无标注图</span>'}
                        <span class="tag">标注预览</span>
                    </div>
                </div>
                <div class="body">
                    ${ok ? `
                    <div class="flex flex-wrap gap-1.5 mb-2.5">
                        <span class="fe-chip"><i class="fas fa-bullseye text-blue-400"></i>目标 ${dets.length}</span>
                        <span class="fe-chip"><i class="fas fa-crop-simple text-emerald-400"></i>裁剪 ${crops.length}</span>
                        <span class="fe-chip"><i class="fas fa-star-half-stroke text-amber-400"></i>均值 ${avg}</span>
                        <span class="fe-chip"><i class="fas fa-stopwatch text-gray-400"></i>${im.elapsed_ms} ms</span>
                        ${im.skipped_small ? `<span class="fe-chip" title="小于最小边长，已跳过">过小跳过 ${im.skipped_small}</span>` : ''}
                    </div>` : `
                    <div class="fe-hint warn mb-2.5"><i class="fas fa-circle-exclamation"></i>
                        <div>${escapeHtml(im.error || '识别失败')}</div></div>`}
                    ${crops.length ? `
                        <p class="text-[11px] text-gray-500 mb-1.5"><i class="fas fa-crop-simple mr-1"></i>裁剪区域（点击放大，勾选右上角加入浓度梯度）</p>
                        <div class="fe-crop-grid">${crops.map((c) => cropBox(im, c, globalIndex)).join('')}</div>` : ''}
                    ${dets.length ? `
                    <details class="fe-fold mt-3">
                        <summary><i class="fas fa-chevron-right caret"></i>检测明细（${dets.length}）</summary>
                        <div class="overflow-x-auto">
                        <table class="fe-table">
                            <thead><tr><th>#</th><th>类别</th><th>置信度</th>
                                <th>位置 x1,y1,x2,y2</th><th>尺寸</th></tr></thead>
                            <tbody>${dets.map((d, i) => `
                                <tr>
                                    <td>${i + 1}</td>
                                    <td>${escapeHtml(d.class)}</td>
                                    <td class="text-emerald-600 font-medium">${d.conf.toFixed(3)}</td>
                                    <td class="fe-mono text-[11px] text-gray-500">${d.box.join(', ')}</td>
                                    <td class="fe-mono text-[11px] text-gray-500">${d.box[2] - d.box[0]}×${d.box[3] - d.box[1]}</td>
                                </tr>`).join('')}</tbody>
                        </table></div>
                    </details>` : ''}
                </div>
                <div class="flex items-center gap-2 px-3 pb-3 pt-1">
                    <button class="fe-btn ghost sm" data-lb-open="${globalIndex}" data-lb-offset="0"
                            ${lb ? '' : 'disabled'}>
                        <i class="fas fa-up-right-and-down-left-from-center"></i>预览大图
                    </button>
                    <span class="flex-1"></span>
                    <button class="fe-btn ghost sm" data-copy-img="${im.index}"
                            title="复制该图的 YOLO 标签">
                        <i class="fas fa-clipboard"></i>
                    </button>
                    <a class="fe-btn ghost sm"
                       href="${apiUrl(`/api/detect/jobs/${job.job_id}/images/${im.index}/download`)}"
                       title="下载该图的 ZIP（原图＋标注＋裁剪）">
                        <i class="fas fa-download"></i>
                    </a>
                </div>
            </div>`;
        }).join('');
        bindImageEvents(imgs);
    }

    // —— 简要平铺：紧凑网格，每图一个缩略图单元格 ——
    function renderSimpleGrid(imgs) {
        const job = state.job;
        const idxOf = (im) => (job.images || []).findIndex((x) => x.index === im.index);
        els.images.innerHTML = imgs.map((im) => {
            const crops = im.crops || [];
            const globalIndex = idxOf(im);
            const lb = lightboxItemsFor(im).length;
            return `
            <div class="fe-simple-cell" data-index="${im.index}">
                <div class="fe-simple-media fe-zoomable" data-lb="${globalIndex}" data-lb-offset="${im.annotated ? 1 : 0}"
                     title="${escapeHtml(im.name)}">
                    ${im.annotated
                        ? `<img src="${media(im.thumb || im.annotated)}" loading="lazy" alt="标注"
                               onerror="this.src='${media(im.annotated)}'">`
                        : im.image ? `<img src="${media(im.image)}" loading="lazy" alt="原图">`
                                   : '<span class="text-gray-500 text-xs">无图</span>'}
                    <span class="fe-badge abs ${im.status !== 'ok' ? 'red' : crops.length ? 'green' : 'amber'}">
                        ${im.status !== 'ok' ? '失败' : crops.length ? `${crops.length} 裁剪` : '未检出'}</span>
                </div>
                <div class="fe-simple-body">
                    <div class="fe-simple-name" title="${escapeHtml(im.name)}">#${im.index} ${escapeHtml(im.name)}</div>
                    <div class="fe-simple-chips">${imgChips(im)}</div>
                    <div class="flex items-center gap-2 mt-1.5">
                        <button class="fe-btn ghost xs" data-lb-open="${globalIndex}" data-lb-offset="0"
                                ${lb ? '' : 'disabled'}>预览</button>
                        <a class="fe-btn ghost xs"
                           href="${apiUrl(`/api/detect/jobs/${job.job_id}/images/${im.index}/download`)}">下载</a>
                    </div>
                </div>
            </div>`;
        }).join('');
        bindImageEvents(imgs);
    }

    // —— 列表模式：一行一条，快速浏览 ——
    function renderListView(imgs) {
        const job = state.job;
        const idxOf = (im) => (job.images || []).findIndex((x) => x.index === im.index);
        els.images.innerHTML = `
            <div class="fe-list-header">
                <span class="idx">#</span>
                <span class="name">文件名</span>
                <span class="st">状态</span>
                <span class="nums">统计</span>
                <span class="ops">操作</span>
            </div>` + imgs.map((im) => {
            const crops = im.crops || [];
            const globalIndex = idxOf(im);
            const lb = lightboxItemsFor(im).length;
            return `
            <div class="fe-list-row" data-index="${im.index}">
                <span class="idx fe-mono">${im.index}</span>
                <span class="name" title="${escapeHtml(im.name)}">${escapeHtml(im.name)}</span>
                <span class="st">${imgBadge(im)}</span>
                <span class="nums fe-mono">${imgChips(im)}</span>
                <span class="ops">
                    <button class="fe-btn ghost xs" data-lb-open="${globalIndex}" data-lb-offset="0"
                            ${lb ? '' : 'disabled'}>预览大图</button>
                    <a class="fe-btn ghost xs"
                       href="${apiUrl(`/api/detect/jobs/${job.job_id}/images/${im.index}/download`)}">下载</a>
                    ${crops.length ? `<button class="fe-btn ghost xs" data-grad-quick="${globalIndex}">选裁剪</button>` : ''}
                </span>
            </div>`;
        }).join('');
        bindImageEvents(imgs);
        els.images.querySelectorAll('[data-grad-quick]').forEach((btn) => {
            btn.addEventListener('click', () => {
                const im = (state.job.images || [])[Number(btn.dataset.gradQuick)];
                if (!im) return;
                openGradPanel(im);
            });
        });
    }

    function bindImageEvents(imgs) {
        const job = state.job;
        // 预览大图 / 点击放大
        els.images.querySelectorAll('.fe-zoomable[data-lb]').forEach((node) => {
            node.addEventListener('click', () => openLb(node, imgs));
        });
        els.images.querySelectorAll('[data-lb-open]').forEach((btn) => {
            btn.addEventListener('click', () => openLb(btn, imgs));
        });
        // 复制 YOLO 标签
        els.images.querySelectorAll('[data-copy-img]').forEach((btn) => {
            btn.addEventListener('click', async () => {
                const im = (state.job.images || []).find((x) => String(x.index) === btn.dataset.copyImg);
                if (!im) return;
                const ok = await copyText(imageLabelText(im, state.job));
                ok ? Toast.success('已复制该图的 YOLO 标签') : Toast.error('复制失败');
            });
        });
        // 裁剪图勾选（浓度梯度）
        els.images.querySelectorAll('.crop-check').forEach((cb) => {
            cb.addEventListener('change', () => {
                const [imIndex, ...rest] = String(cb.dataset.cropKey).split('|');
                const cropFile = rest.join('|');
                const im = (state.job.images || []).find((x) => String(x.index) === imIndex);
                if (!im) return;
                const crop = (im.crops || []).find((c) => c.file === cropFile);
                if (!crop) return;
                if (cb.checked) {
                    state.gradPicked.set(cb.dataset.cropKey, {
                        imIndex, cropFile,
                        conf: crop.conf, class: crop.class,
                        name: im.name,
                    });
                } else {
                    state.gradPicked.delete(cb.dataset.cropKey);
                }
                refreshGradBadge();
            });
        });
    }

    function openLb(node, imgs) {
        // 按钮用 data-lb-open，图片/裁剪块用 data-lb；两者都兼容。
        const raw = node.dataset.lbOpen != null ? node.dataset.lbOpen : node.dataset.lb;
        const globalIndex = Number(raw);
        const im = (state.job.images || [])[globalIndex];
        if (!im) return;
        const items = lightboxItemsFor(im);
        if (!items.length) return;
        let start = 0;
        if (node.dataset.lbCrop) {
            start = items.findIndex((it) => String(it.src).endsWith(node.dataset.lbCrop));
            if (start < 0) start = 0;
        } else if (node.dataset.lbOffset === '1') {
            start = items.length > 1 ? 1 : 0;
        }
        Lightbox.open(items, start);
    }

    els.filterTabs.querySelectorAll('.fe-tab').forEach((tab) => {
        tab.addEventListener('click', () => {
            state.filter = tab.dataset.filter;
            els.filterTabs.querySelectorAll('.fe-tab').forEach((t) =>
                t.classList.toggle('active', t === tab));
            renderImages();
        });
    });
    els.sort.addEventListener('change', () => {
        state.sort = els.sort.value;
        renderImages();
    });

    // 视图切换：简要平铺（默认）/ 详细平铺 / 列表
    els.viewTabs.querySelectorAll('.fe-tab').forEach((tab) => {
        tab.addEventListener('click', () => {
            state.view = tab.dataset.view;
            els.viewTabs.querySelectorAll('.fe-tab').forEach((t) =>
                t.classList.toggle('active', t === tab));
            savePrefs({ view: state.view });
            renderImages();
        });
    });

    // 返回历史记录按钮：仅在载入某条历史记录时出现
    els.back.addEventListener('click', (e) => {
        e.preventDefault();
        location.href = apiUrl('/history#detect');
    });

    // 清除识别结果：回到默认空白状态（历史记录不受影响）
    els.resultClear.addEventListener('click', () => {
        state.job = null;
        state.jobId = null;
        state.resultPage = 0;
        els.result.classList.add('hidden');
        els.back.classList.add('hidden');
        els.resultModel.textContent = '';
        els.resultMeta.innerHTML = '';
        Toast.info('已清除识别结果');
    });

    /* ---- 识别结果分页（默认每页 15 张 / 每行 5 张，可随时修改并记忆） ---- */
    els.resultPageSize.addEventListener('change', () => {
        state.resultPageSize = parseInt(els.resultPageSize.value, 10) || 15;
        state.resultPage = 0;
        savePrefs({ resultPageSize: state.resultPageSize });
        renderImages();
    });
    if (els.resultCols) {
        els.resultCols.addEventListener('change', () => {
            state.resultCols = parseInt(els.resultCols.value, 10) || 5;
            savePrefs({ resultCols: state.resultCols });
            renderImages();
        });
    }
    if (els.resultJump) {
        const jump = () => {
            const v = parseInt(els.resultJump.value, 10);
            if (!Number.isFinite(v)) return;
            state.resultPage = Math.max(0, v - 1);
            renderImages();
        };
        els.resultJump.addEventListener('change', jump);
        els.resultJump.addEventListener('keydown', (e) => {
            if (e.key === 'Enter') { e.preventDefault(); jump(); }
        });
    }
    els.resultPrev.addEventListener('click', () => {
        if (state.resultPage > 0) { state.resultPage -= 1; renderImages(); }
    });
    els.resultNext.addEventListener('click', () => {
        state.resultPage += 1;
        renderImages();
    });
    // PgUp / PgDn 快速翻页（结果区可见时生效）
    document.addEventListener('keydown', (e) => {
        if (state.running) return;
        const tag = (e.target.tagName || '').toLowerCase();
        if (tag === 'input' || tag === 'select' || tag === 'textarea') return;
        if (!state.job || els.result.classList.contains('hidden')) return;
        if (e.key === 'PageDown') {
            e.preventDefault();
            state.resultPage += 1;
            renderImages();
        } else if (e.key === 'PageUp') {
            e.preventDefault();
            if (state.resultPage > 0) { state.resultPage -= 1; renderImages(); }
        }
    });

    /* =========================== 导出 =========================== */
    function imageLabelText(image, job) {
        const names = [...new Set((job.images || [])
            .flatMap((im) => (im.detections || []).map((d) => d.class)))];
        const lines = (image.detections || []).map((d) => {
            const cid = Math.max(0, names.indexOf(d.class));
            const cx = (d.box[0] + d.box[2]) / 2 / image.width;
            const cy = (d.box[1] + d.box[3]) / 2 / image.height;
            const bw = Math.abs(d.box[2] - d.box[0]) / image.width;
            const bh = Math.abs(d.box[3] - d.box[1]) / image.height;
            return `${cid} ${cx.toFixed(6)} ${cy.toFixed(6)} ${bw.toFixed(6)} ${bh.toFixed(6)}`;
        });
        return lines.join('\n');
    }

    /* =========================== 浓度梯度图 =========================== */
    // 当前 job 全部裁剪图（去重 key -> crop 元信息）
    function allCrops() {
        const out = [];
        (state.job.images || []).forEach((im) => {
            if (im.status !== 'ok') return;
            (im.crops || []).forEach((c) => {
                out.push({
                    key: cropKeyOf(im, c),
                    imIndex: im.index,
                    cropFile: c.file,
                    conf: c.conf, class: c.class,
                    src: media(c.file),
                    name: `${im.name} → ${c.class} ${c.conf}`,
                });
            });
        });
        return out;
    }

    function refreshGradBadge() {
        const n = state.gradPicked.size;
        els.gradPickedCount.textContent = String(n);
        // 同步页面里所有裁剪勾选框
        document.querySelectorAll('.crop-check').forEach((cb) => {
            cb.checked = state.gradPicked.has(cb.dataset.cropKey);
        });
    }

    function openGradPanel(focusIm) {
        if (!state.job) return;
        // Fresh state on every open: previous picks/labels/settings are NOT
        // carried over (only the generated-image history stays attached to
        // the job record, shown at the bottom of the panel).
        state.gradPicked = new Map();
        state.gradItems = [];
        state.gradLastResult = null;
        state.gradOffsetX = 0;
        state.gradOffsetY = 0;
        state.gradPage = 0;
        els.gradQ.value = '';
        els.gradOnlyPicked.checked = false;
        els.gradPos.value = 'below';
        els.gradFs.value = 30;
        els.gradFsVal.textContent = '30';
        els.gradFsSel.textContent = '30';
        els.gradBg.value = 'black';
        els.gradUnit.value = '';
        els.gradScale.value = '2';
        els.gradGap.value = 14;
        els.gradGapVal.textContent = '14';
        syncPagerControls();
        applyGradZoom();
        updateGradOffsetLabel();
        renderGradCrops();
        renderGradItems();
        els.gradResult.classList.add('hidden');
        els.gradModal.classList.remove('hidden');
        els.gradModal.classList.add('flex');
        if (focusIm) {
            els.gradQ.value = String(focusIm.index);
            els.gradOnlyPicked.checked = false;
            state.gradPage = 0;
            renderGradCrops();
        }
        loadGradHistory();
    }

    function applyGradZoom() {
        if (!els.gradLive) return;
        const big = state.gradZoom !== 'fit';
        els.gradLive.classList.toggle('fit', !big);
        els.gradLive.classList.toggle('big', big);
        if (els.gradZoom) {
            els.gradZoom.innerHTML = big
                ? '<i class="fas fa-compress"></i>完整可见'
                : '<i class="fas fa-up-right-and-down-left-from-center"></i>放大';
        }
        els.gradPreview.classList.toggle('big', big);
        els.gradPreview.classList.toggle('wide', !big);
    }

    function closeGradPanel() {
        els.gradModal.classList.add('hidden');
        els.gradModal.classList.remove('flex');
    }

    function renderGradCrops() {
        const all = allCrops();
        els.gradTotal.textContent = `（共 ${all.length} 张）`;
        const q = (els.gradQ.value || '').trim().toLowerCase();
        const only = els.gradOnlyPicked.checked;
        const list = all.filter((c) => {
            if (only && !state.gradPicked.has(c.key)) return false;
            if (!q) return true;
            return c.name.toLowerCase().includes(q) || c.cropFile.toLowerCase().includes(q);
        });
        // 网格列数 + 分页：裁剪图多时不再一条长列表滚到底
        els.gradCrops.className = `fe-grid c${state.gradCols}`;
        const pages = Math.max(1, Math.ceil(list.length / state.gradPageSize));
        state.gradPage = Math.max(0, Math.min(state.gradPage, pages - 1));
        const start = state.gradPage * state.gradPageSize;
        const pageList = list.slice(start, start + state.gradPageSize);
        if (els.gradCropInfo) {
            els.gradCropInfo.textContent =
                `第 ${state.gradPage + 1} / ${pages} 页 · 筛选后 ${list.length} 张`;
        }
        if (els.gradPrev) els.gradPrev.disabled = state.gradPage <= 0;
        if (els.gradNext) els.gradNext.disabled = state.gradPage >= pages - 1;

        els.gradCrops.innerHTML = pageList.length ? pageList.map((c) => {
            const picked = state.gradPicked.has(c.key);
            return `
            <label class="fe-grad-crop ${picked ? 'picked' : ''}" title="${escapeHtml(c.name)}">
                <img src="${c.src}" loading="lazy" alt="">
                <span class="nm">${escapeHtml(c.class)} ${c.conf}</span>
                <span class="chk"><i class="fas fa-check"></i></span>
                <input type="checkbox" class="grad-check accent-emerald-500"
                       data-crop-key="${escapeHtml(c.key)}" ${picked ? 'checked' : ''}>
            </label>`;
        }).join('')
            : '<p class="col-span-full text-center text-xs text-gray-400 py-6">没有可用的裁剪图（先完成识别并检出比色皿，或调整筛选条件）</p>';
        els.gradCrops.querySelectorAll('.grad-check').forEach((cb) => {
            cb.addEventListener('change', () => {
                if (cb.checked) {
                    const c = all.find((x) => x.key === cb.dataset.cropKey);
                    if (c) {
                        state.gradPicked.set(c.key, {
                            imIndex: c.imIndex, cropFile: c.cropFile,
                            conf: c.conf, class: c.class, name: c.name,
                        });
                    }
                } else {
                    state.gradPicked.delete(cb.dataset.cropKey);
                }
                refreshGradBadge();
                if (els.gradOnlyPicked.checked) renderGradCrops();
                else cb.closest('.fe-grad-crop').classList.toggle('picked', cb.checked);
            });
        });
        refreshGradBadge();
    }

    function renderGradItems() {
        if (!state.gradItems.length) {
            els.gradItems.innerHTML =
                '<p class="text-xs text-gray-400 py-4 text-center">还没有添加任何比色皿，先在上方勾选并加入</p>';
            return;
        }
        els.gradItems.innerHTML = state.gradItems.map((it, i) => `
            <div class="fe-grad-item" data-key="${escapeHtml(it.key)}">
                <img src="${it.src}" alt="">
                <span class="no fe-mono">#${i + 1}</span>
                <span class="nm" title="${escapeHtml(it.name || '')}">${escapeHtml(it.name || '')}</span>
                <select class="rot" title="该比色皿的旋转方向（自动=横图逆时针转正，溶液在下）">
                    <option value="auto" ${(it.rotate || 'auto') === 'auto' ? 'selected' : ''}>自动转正</option>
                    <option value="none" ${(it.rotate || '') === 'none' ? 'selected' : ''}>不旋转</option>
                    <option value="90" ${(it.rotate || '') === '90' ? 'selected' : ''}>旋转 90°</option>
                    <option value="180" ${(it.rotate || '') === '180' ? 'selected' : ''}>旋转 180°</option>
                    <option value="270" ${(it.rotate || '') === '270' ? 'selected' : ''}>旋转 270°</option>
                </select>
                <input type="text" class="conc" inputmode="decimal" autocomplete="off"
                       value="${it.label ?? ''}"
                       placeholder="浓度" title="填写该比色皿的浓度数值（纯数字）">
                <button class="rm" title="移除" data-rm="${escapeHtml(it.key)}">
                    <i class="fas fa-times"></i>
                </button>
            </div>`).join('');
        els.gradItems.querySelectorAll('.conc').forEach((inp, i) => {
            inp.addEventListener('input', () => {
                const v = inp.value.trim();
                if (v === '') {
                    state.gradItems[i].label = null;
                } else if (!Number.isNaN(Number(v))) {
                    state.gradItems[i].label = Number(v);
                } else {
                    state.gradItems[i].label = null;
                    inp.classList.add('err');
                    return;
                }
                inp.classList.remove('err');
                renderGradPreview();
            });
        });
        els.gradItems.querySelectorAll('.rot').forEach((sel, i) => {
            sel.addEventListener('change', () => {
                state.gradItems[i].rotate = sel.value;
                renderGradPreview();
            });
        });
        els.gradItems.querySelectorAll('[data-rm]').forEach((btn) => {
            btn.addEventListener('click', () => {
                state.gradItems = state.gradItems.filter((it) => it.key !== btn.dataset.rm);
                renderGradItems();
                renderGradPreview();
            });
        });
        renderGradPreview();
    }

    function sortGradItems() {
        const toNum = (v) => (v === null || v === undefined || v === '' || Number.isNaN(Number(v)) ? Infinity : Number(v));
        state.gradItems.sort((a, b) => toNum(a.label) - toNum(b.label));
        renderGradItems();
        Toast.info('已按浓度递增排序');
    }

    function loadGradHistory() {
        const grads = (state.job && state.job.gradients) || [];
        els.gradHistory.classList.toggle('hidden', !grads.length);
        els.gradHistoryList.innerHTML = grads.slice().reverse().map((g) => `
            <div class="fe-grad-hist">
                <div class="img">
                    <img src="${media(g.url)}" loading="lazy" alt="梯度图"
                         onclick="window.open('${media(g.url)}','_blank')">
                </div>
                <div class="meta">
                    <span class="fe-mono text-[10px]">${formatDateTime(g.created_at)}</span>
                    <span class="text-[10px] text-gray-400">${(g.items || 0)} 个${g.unit ? ' · ' + escapeHtml(g.unit) : ''} · ${g.width}×${g.height}</span>
                </div>
                <div class="ops">
                    <a class="fe-btn ghost xs" href="${media(g.url)}" download="gradient_${g.run_id}.png">
                        <i class="fas fa-download"></i>PNG</a>
                    <button class="fe-btn danger xs" data-grad-del="${g.run_id}">
                        <i class="fas fa-trash-alt"></i>删</button>
                </div>
            </div>`).join('');
        els.gradHistoryList.querySelectorAll('[data-grad-del]').forEach((btn) => {
            btn.addEventListener('click', async () => {
                if (!await confirmAction('删除这张梯度图？相关 PNG 文件会被清理，识别记录本身不受影响。')) return;
                try {
                    await apiFetch(`/api/detect/jobs/${state.job.job_id}/gradients/${btn.dataset.gradDel}`, {
                        method: 'DELETE',
                    });
                    if (state.job && state.job.gradients) {
                        state.job.gradients =
                            state.job.gradients.filter((g) => g.run_id !== btn.dataset.gradDel);
                    }
                    loadGradHistory();
                    Toast.success('梯度图已删除');
                } catch (err) { /* apiFetch 已提示 */ }
            });
        });
    }

    async function runGrad() {
        const valid = state.gradItems
            .filter((it) => it.label !== null && it.label !== undefined && it.label !== '' && !Number.isNaN(Number(it.label)));
        if (!valid.length) {
            Toast.warning('请先在浓度列表里为每个比色皿填写浓度');
            return;
        }
        const gv = els.gradGap.value;
        const gap = gv === '' ? 14 : Math.max(0, Number(gv));
        const body = {
            items: valid.map((it) => ({
                im_index: Number(it.imIndex),
                crop_file: it.cropFile,
                concentration: Number(it.label),
                rotate: it.rotate || 'auto',
            })),
            label_position: els.gradPos.value,
            font_size: Number(els.gradFs.value),
            background: els.gradBg.value,
            unit: els.gradUnit.value.trim(),
            scale: Number(els.gradScale.value),
            gap: gap,
            label_offset_x: state.gradOffsetX || 0,
            label_offset_y: state.gradOffsetY || 0,
        };
        els.gradRun.disabled = true;
        els.gradRun.innerHTML = '<i class="fas fa-spinner fa-spin"></i>正在生成…';
        try {
            const r = await apiFetch(`/api/detect/jobs/${state.job.job_id}/gradient`, {
                method: 'POST',
                headers: { 'Content-Type': 'application/json' },
                body: JSON.stringify(body),
            });
            state.gradLastResult = r;
            els.gradImg.src = media(r.url);
            els.gradResult.classList.remove('hidden');
            els.gradMeta.textContent =
                `已生成 ${r.width}×${r.height}px · ${r.items} 个浓度 · ${escapeHtml(r.unit)} · 位置：${r.label_position_label || r.label_position} · ${formatDateTime(r.created_at)}`;
            els.gradPreview.scrollIntoView({ behavior: 'smooth', block: 'nearest' });
            // 更新记录的梯度历史
            if (state.job.gradients) state.job.gradients.push(r);
            else state.job.gradients = [r];
            loadGradHistory();
            Toast.success('浓度梯度图已生成并保存到该识别记录');
        } catch (err) {
            Toast.error(err.message || '生成失败');
        } finally {
            els.gradRun.disabled = false;
            els.gradRun.innerHTML = '<i class="fas fa-wand-magic-sparkles"></i>生成浓度梯度图';
        }
    }

    els.gradBtn.addEventListener('click', () => openGradPanel(null));
    els.gradClose.addEventListener('click', closeGradPanel);
    els.gradModal.addEventListener('click', (e) => { if (e.target === els.gradModal) closeGradPanel(); });
    els.gradClear.addEventListener('click', () => {
        state.gradPicked = new Map();
        renderGradCrops();
        refreshGradBadge();
    });
    els.gradQ.addEventListener('input', debounce(() => {
        state.gradPage = 0;
        renderGradCrops();
    }, 200));
    els.gradOnlyPicked.addEventListener('change', () => {
        state.gradPage = 0;
        renderGradCrops();
    });
    // 可选裁剪图：每行 / 每页 / 翻页（设置项常驻不隐藏）
    if (els.gradCols) {
        els.gradCols.addEventListener('change', () => {
            state.gradCols = parseInt(els.gradCols.value, 10) || 6;
            savePrefs({ gradCols: state.gradCols });
            renderGradCrops();
        });
    }
    if (els.gradPageSize) {
        els.gradPageSize.addEventListener('change', () => {
            state.gradPageSize = parseInt(els.gradPageSize.value, 10) || 48;
            state.gradPage = 0;
            savePrefs({ gradPageSize: state.gradPageSize });
            renderGradCrops();
        });
    }
    if (els.gradPrev) els.gradPrev.addEventListener('click', () => {
        if (state.gradPage > 0) { state.gradPage -= 1; renderGradCrops(); }
    });
    if (els.gradNext) els.gradNext.addEventListener('click', () => {
        state.gradPage += 1;
        renderGradCrops();
    });
    // 预览大小切换：完整可见（默认，无需滚动）↔ 放大（看细节）
    if (els.gradZoom) {
        els.gradZoom.addEventListener('click', () => {
            state.gradZoom = state.gradZoom === 'fit' ? 'big' : 'fit';
            savePrefs({ gradZoom: state.gradZoom });
            applyGradZoom();
            renderGradPreview();
        });
    }
    // 浓度对照 CSV：浓度 ↔ 裁剪图文件 ↔ 置信度，可直接作为数据集索引
    if (els.gradCsv) {
        els.gradCsv.addEventListener('click', () => {
            const rows = state.gradItems.slice().sort((a, b) => {
                const toNum = (v) => (v === null || v === undefined || v === '' || Number.isNaN(Number(v)) ? Infinity : Number(v));
                return toNum(a.label) - toNum(b.label);
            });
            if (!rows.length) { Toast.warning('浓度列表还是空的，先勾选并加入'); return; }
            const unit = els.gradUnit.value.trim();
            const head = ['序号', '浓度', '单位', '类别', '置信度', '裁剪图文件', '来源图片', '旋转'];
            const esc = (v) => {
                const s = String(v == null ? '' : v);
                return /[",\n]/.test(s) ? `"${s.replace(/"/g, '""')}"` : s;
            };
            const body = rows.map((it, i) => [
                i + 1, it.label == null ? '' : it.label, unit, it.class || '',
                it.conf == null ? '' : it.conf, it.cropFile || '',
                (it.name || '').split(' → ')[0], it.rotate || 'auto',
            ].map(esc).join(','));
            const csv = '\uFEFF' + [head.join(','), ...body].join('\r\n');
            const blob = new Blob([csv], { type: 'text/csv;charset=utf-8' });
            const url = URL.createObjectURL(blob);
            triggerDownload(url, `concentration_${(state.job && state.job.job_id || 'job').slice(0, 8)}.csv`);
            setTimeout(() => URL.revokeObjectURL(url), 4000);
            Toast.success(`已导出 ${rows.length} 行浓度对照表`);
        });
    }
    els.gradAdd.addEventListener('click', () => {
        const all = allCrops();
        let added = 0;
        state.gradPicked.forEach((v, key) => {
            if (state.gradItems.some((it) => it.key === key)) return;
            const c = all.find((x) => x.key === key);
            state.gradItems.push({
                key, imIndex: v.imIndex, cropFile: v.cropFile,
                src: c ? c.src : media(v.cropFile),
                name: c ? c.name : v.name || '',
                label: null,
            });
            added += 1;
        });
        if (!added) { Toast.info('没有新的勾选项目（已在列表中的会自动跳过）'); return; }
        renderGradItems();
        renderGradPreview();
        Toast.success(`已加入 ${added} 个比色皿，请填写浓度`);
    });
    els.gradSort.addEventListener('click', sortGradItems);
    els.gradFs.addEventListener('input', () => {
        els.gradFsVal.textContent = els.gradFs.value;
        if (els.gradFsSel) els.gradFsSel.textContent = els.gradFs.value;
        renderGradPreview();
    });
    els.gradPos.addEventListener('change', renderGradPreview);
    els.gradBg.addEventListener('change', renderGradPreview);
    els.gradUnit.addEventListener('input', debounce(renderGradPreview, 200));
    els.gradScale.addEventListener('change', renderGradPreview);
    els.gradGap.addEventListener('input', () => {
        els.gradGapVal.textContent = els.gradGap.value;
        renderGradPreview();
    });
    els.gradOffsetReset.addEventListener('click', () => {
        state.gradOffsetX = 0;
        state.gradOffsetY = 0;
        updateGradOffsetLabel();
        renderGradPreview();
    });

    function updateGradOffsetLabel() {
        if (els.gradOffset) {
            els.gradOffset.textContent = `偏移 ${state.gradOffsetX}, ${state.gradOffsetY}`;
        }
    }

    /* ---- 梯度图实时预览（按当前设置渲染前 3 张已填浓度的图） ---- */
    async function renderGradPreview() {
        const box = els.gradLive;
        const items = state.gradItems.filter((it) =>
            it.label !== null && it.label !== undefined &&
            it.label !== '' && !Number.isNaN(Number(it.label)));
        if (!items.length) {
            box.innerHTML =
                '<p class="text-[11px] text-gray-500">先在下方勾选比色皿、加入浓度列表并填写浓度，这里会实时预览标注效果</p>';
            return;
        }
        const fs = Math.max(8, Number(els.gradFs.value) || 30);
        const dark = els.gradBg.value !== 'white';
        const unit = els.gradUnit.value.trim();
        const pos = els.gradPos.value;
        const gapPx = Math.max(0, Number(els.gradGap.value) || 0);
        const offX = state.gradOffsetX || 0;
        const offY = state.gradOffsetY || 0;
        const shown = items.slice().sort((a, b) => Number(a.label) - Number(b.label));
        try {
            const imgs = await Promise.all(shown.map((it) => new Promise((res) => {
                const img = new Image();
                img.onload = () => res(img);
                img.onerror = () => res(null);
                img.src = it.src;
            })));
            // Per-cuvette rotation before layout (same convention as the
            // generator: 90=clockwise, 270=counter-clockwise, auto=landscape->CCW).
            const rotateImg = (img, rot) => {
                if (!rot || rot === 'none') return img;
                const w = img.naturalWidth || 1, h = img.naturalHeight || 1;
                let eff = rot;
                if (eff === 'auto') eff = w > h ? '270' : 'none';
                if (eff === 'none') return img;
                const swap = (eff === '90' || eff === '270');
                const c = document.createElement('canvas');
                c.width = swap ? h : w;
                c.height = swap ? w : h;
                const ctx = c.getContext('2d');
                ctx.translate(c.width / 2, c.height / 2);
                ctx.rotate(eff === '90' ? Math.PI / 2
                           : eff === '270' ? -Math.PI / 2 : Math.PI);
                ctx.drawImage(img, -w / 2, -h / 2);
                return c;
            };
            // Layout constants MUST match app/services/gradient.py at scale=1
            // so the preview looks exactly like the generated figure:
            // cellH=400, pad=24, labelH=font*1.9, text height ~= font*1.19,
            // middle label vertically centred inside the cell.
            const cellH = 400, pad = 24;
            const labelH = (pos === 'below' || pos === 'above') ? Math.round(fs * 1.9) : 0;
            const th = Math.round(fs * 1.19);   // Times New Roman glyph block
            const cells = shown.map((it, i) => {
                const src = imgs[i];
                if (!src) return null;
                const img = rotateImg(src, it.rotate || 'auto');
                const w = img.width || 1, h = img.height || 1;
                return { img, item: it, tw: Math.max(20, Math.round(cellH * w / h)) };
            }).filter(Boolean);
            if (!cells.length) {
                box.innerHTML = '<p class="text-[11px] text-gray-500">裁剪图加载失败，无法预览（不影响生成）</p>';
                return;
            }
            const totalW = pad * 2 + cells.reduce((s, c) => s + c.tw, 0) + gapPx * (cells.length - 1);
            const totalH = pad * 2 + cellH + labelH;
            const K = 2; // 2x 内部分辨率，字更清晰
            const canvas = document.createElement('canvas');
            canvas.width = totalW * K;
            canvas.height = totalH * K;
            // 预览舞台自适应：默认整张图缩放到框内（无需滚动即可看全）；
            // 「放大」模式下按原始像素展示，可在框内平移查看细节。
            const big = state.gradZoom !== 'fit';
            canvas.style.maxWidth = big ? 'none' : '100%';
            canvas.style.maxHeight = big ? 'none' : '100%';
            canvas.style.width = 'auto';
            canvas.style.height = 'auto';
            canvas.style.cursor = 'grab';
            canvas.dataset.draggable = '1';
            canvas.title = '按住拖动可整体微调浓度文字位置';
            const ctx = canvas.getContext('2d');
            ctx.scale(K, K);
            // 预览背景与生成背景取反色：深色生成底 → 浅灰预览底，
            // 黑色比色皿在浅色预览里清晰可辨（生成底为浅色时反之）。
            ctx.fillStyle = dark ? '#e5e7eb' : '#1f2937';
            ctx.fillRect(0, 0, totalW, totalH);
            ctx.font = `${fs}px "Times New Roman", serif`;
            ctx.textAlign = 'center';
            ctx.textBaseline = 'top';
            ctx.fillStyle = dark ? '#111111' : '#f9fafb';
            let x = pad;
            for (const c of cells) {
                const imgY = pos === 'above' ? pad + labelH : pad;
                ctx.drawImage(c.img, x, imgY, c.tw, cellH);
                const cx = x + c.tw / 2 + offX;
                const text = `${Number(c.item.label) || ''}${unit ? ' ' + unit : ''}`;
                if (text) {
                    if (pos === 'below') {
                        ctx.fillText(text, cx, pad + cellH + Math.round((labelH - th) / 2) + offY);
                    } else if (pos === 'above') {
                        ctx.fillText(text, cx, Math.round((labelH - th) / 2) + offY);
                    } else { // middle
                        const ty = pad + Math.round((cellH - th) / 2) + offY;
                        const wpx = ctx.measureText(text).width;
                        ctx.fillStyle = 'rgba(0,0,0,0.47)';
                        if (typeof ctx.roundRect === 'function') {
                            ctx.beginPath();
                            ctx.roundRect(cx - wpx / 2 - 10, ty - 4, wpx + 20, th + 8, 6);
                            ctx.fill();
                        } else {
                            ctx.fillRect(cx - wpx / 2 - 10, ty - 4, wpx + 20, th + 8);
                        }
                        ctx.fillStyle = '#ffffff';
                        ctx.strokeStyle = '#000000';
                        ctx.lineWidth = 2;
                        ctx.strokeText(text, cx, ty);
                        ctx.fillText(text, cx, ty);
                    }
                }
                x += c.tw + gapPx;
            }
            box.innerHTML = '';
            box.appendChild(canvas);
            // 拖拽微调文字整体位置（逻辑像素，直接作为生成偏移）。
            const drag = { on: false, sx: 0, sy: 0, ox: 0, oy: 0 };
            const startDrag = (e) => {
                const rect = canvas.getBoundingClientRect();
                const kx = totalW / rect.width;
                drag.on = true;
                drag.sx = (e.clientX - rect.left) * kx;
                drag.sy = (e.clientY - rect.top) * (totalH / rect.height);
                drag.ox = offX; drag.oy = offY;
                canvas.style.cursor = 'grabbing';
                e.preventDefault();
            };
            const moveDrag = (e) => {
                if (!drag.on) return;
                const rect = canvas.getBoundingClientRect();
                const kx = totalW / rect.width;
                const cx = (e.clientX - rect.left) * kx;
                const cy = (e.clientY - rect.top) * (totalH / rect.height);
                state.gradOffsetX = Math.round(drag.ox + (cx - drag.sx));
                state.gradOffsetY = Math.round(drag.oy + (cy - drag.sy));
                updateGradOffsetLabel();
                renderGradPreview();
            };
            const endDrag = () => { drag.on = false; canvas.style.cursor = 'grab'; };
            canvas.addEventListener('mousedown', startDrag);
            canvas.addEventListener('mousemove', moveDrag);
            canvas.addEventListener('mouseup', endDrag);
            canvas.addEventListener('mouseleave', endDrag);
            canvas.addEventListener('touchstart', (e) => startDrag(e.touches[0]), { passive: false });
            canvas.addEventListener('touchmove', (e) => { moveDrag(e.touches[0]); e.preventDefault(); }, { passive: false });
            canvas.addEventListener('touchend', endDrag);
        } catch (err) {
            box.innerHTML = '<p class="text-[11px] text-gray-500">预览渲染失败（不影响生成）</p>';
        }
    }

    els.gradRun.addEventListener('click', runGrad);
    els.gradNew.addEventListener('click', () => {
        els.gradResult.classList.add('hidden');
        els.gradImg.removeAttribute('src');
    });
    els.gradDownload.addEventListener('click', () => {
        if (!state.gradLastResult) return;
        triggerDownload(media(state.gradLastResult.url));
    });

    els.copyYolo.addEventListener('click', async () => {
        const job = state.job;
        if (!job) return;
        const chunks = [];
        (job.images || []).forEach((im) => {
            const t = imageLabelText(im, job);
            if (t) chunks.push(`# ${im.name}\n${t}`);
        });
        if (!chunks.length) { Toast.warning('本次没有可导出的标注'); return; }
        const ok = await copyText(chunks.join('\n\n'));
        ok ? Toast.success('已复制全部 YOLO 标签') : Toast.error('复制失败');
    });

    els.exportCsv.addEventListener('click', () => {
        if (!state.job) return;
        triggerDownload(apiUrl(`/api/detect/jobs/${state.job.job_id}/detections.csv`));
    });

    els.dlAll.addEventListener('click', () => {
        if (!state.job) return;
        const imgs = visibleImages();
        els.dlOnlyCurrent.checked = false;
        els.dlOnlyCurrent.disabled = !imgs.length;
        els.dlFilterInfo.textContent =
            state.filter === 'all' && state.showConf === 0
                ? '' : `（当前视图 ${imgs.length} 张）`;
        // "只下载已勾选的裁剪图"：仅当有勾选裁剪图时可用。
        const nPicked = state.gradPicked.size;
        els.dlOnlyPicked.checked = false;
        els.dlOnlyPicked.disabled = !nPicked;
        els.dlPickInfo.textContent = nPicked
            ? `（已勾选 ${nPicked} 张裁剪图）` : '（未勾选裁剪图，将下载全部）';
        els.dlModal.classList.remove('hidden');
        els.dlModal.classList.add('flex');
    });

    function closeDlModal() {
        els.dlModal.classList.add('hidden');
        els.dlModal.classList.remove('flex');
    }
    $('det-dl-close').addEventListener('click', closeDlModal);
    $('det-dl-cancel').addEventListener('click', closeDlModal);
    els.dlModal.addEventListener('click', (e) => {
        if (e.target === els.dlModal) closeDlModal();
    });

    $('det-dl-ok').addEventListener('click', () => {
        if (!state.job) return;
        const layout = (document.querySelector('input[name="det-layout"]:checked') || {}).value || 'class';
        const qs = new URLSearchParams({
            layout,
            annotated: $('det-dl-annotated').checked ? '1' : '0',
            labels: $('det-dl-labels').checked ? '1' : '0',
        });
        if (els.dlOnlyCurrent.checked) {
            const idx = visibleImages().map((im) => im.index);
            if (!idx.length) { Toast.warning('当前筛选没有图片'); return; }
            qs.set('indices', idx.join(','));
        } else if (els.dlOnlyPicked.checked) {
            const files = [];
            state.gradPicked.forEach((v) => {
                if (v && v.cropFile) files.push(v.cropFile);
            });
            if (!files.length) { Toast.warning('没有勾选任何裁剪图'); return; }
            qs.set('crops', files.join(','));
            // 勾选子集下载时强制平铺到 crops/（所有图一个文件夹）。
            qs.set('layout', 'flat');
        }
        closeDlModal();
        Toast.info('正在打包，图片较多时需要几秒…');
        triggerDownload(apiUrl(`/api/detect/jobs/${state.job.job_id}/download?${qs}`));
    });

    /* =========================== 历史记录 =========================== */
    const histQuery = () => {
        const q = new URLSearchParams();
        q.set('limit', state.histPageSize);
        q.set('offset', state.histPage * state.histPageSize);
        if (els.histQ.value.trim()) q.set('q', els.histQ.value.trim());
        if (els.histStatus.value) q.set('status', els.histStatus.value);
        if (els.histFrom.value) q.set('date_from', els.histFrom.value);
        if (els.histTo.value) q.set('date_to', els.histTo.value);
        return q;
    };

    async function loadHistory() {
        try {
            const data = await apiFetch(`/api/detect/jobs?${histQuery()}`);
            state.histJobs = data.jobs || [];
            state.histTotal = data.total || 0;
            renderHistory(data);
        } catch (err) {
            els.histList.innerHTML =
                `<div class="text-center py-6 text-red-400 text-xs">加载失败：${escapeHtml(err.message || err)}</div>`;
        }
    }

    function renderHistory(data) {
        const s = data.stats || {};
        els.histStats.innerHTML = [
            ['任务', s.jobs], ['成功', s.completed], ['部分成功', s.partial],
            ['失败', s.failed], ['图片', s.images], ['裁剪', s.crops],
        ].map(([k, v]) =>
            `<span class="fe-chip">${k} <b class="text-gray-700 ml-1">${v || 0}</b></span>`).join('');

        if (!state.histJobs.length) {
            els.histList.innerHTML = `
                <div class="text-center py-10 text-gray-400 text-sm">
                    <i class="fas fa-folder-open text-2xl block mb-2"></i>
                    暂无识别记录，上传图片开始第一次识别吧
                </div>`;
            els.histPageInfo.textContent = '共 0 条记录';
            els.histPrev.disabled = true;
            els.histNext.disabled = true;
            return;
        }

        // 容器布局：列表（space-y-2）或密度网格（列数可调，小屏自动降列）
        els.histList.className = state.histView === 'list'
            ? 'space-y-2'
            : `fe-grid c${state.histView === 'simple'
                ? Math.min(6, Math.max(2, state.histSimpleCols))
                : Math.min(4, Math.max(2, state.histDetailCols))}`;

        els.histList.innerHTML = state.histJobs.map((job) => {
            const st = STATUS_LABEL[job.status] || ['gray', job.status];
            const s2 = job.summary || {};
            const thumbs = (job.thumbs || []).slice(0, 4);
            // 历史缩略图必须按 job 自己的 media 前缀拼接（media() 依赖
            // 当前打开任务的 mediaPrefix，历史场景下必然 404）。
            const jobMedia = (rel) =>
                apiUrl(`/api/detect/jobs/${job.job_id}/media/${rel}`);
            const thumbImgs = thumbs.length
                ? thumbs.map((t) => `<img src="${jobMedia(t)}" loading="lazy"
                       class="w-12 h-12 object-cover rounded-lg border border-gray-100"
                       alt="" onerror="this.style.display='none'">`).join('')
                : '<div class="w-12 h-12 rounded-lg bg-gray-100 flex items-center justify-center text-gray-300"><i class="fas fa-image"></i></div>';
            const meanConf = (s2.conf || {}).mean;
            const namesLine = `${escapeHtml((job.image_names || []).slice(0, 3).join('、') || '（无图片）')}${(job.image_names || []).length > 3 ? ` 等 ${s2.images} 张` : ''}`;

            if (state.histView === 'simple') {
                return `
                <div class="border border-gray-200 rounded-xl p-2.5 hover:border-gray-300 transition-colors" data-job="${job.job_id}">
                    <div class="flex gap-1.5 mb-1.5 flex-wrap">${thumbImgs}</div>
                    <div class="flex items-center gap-1.5 mb-1">
                        <span class="fe-badge ${st[0]}">${st[1]}</span>
                        <span class="text-[11px] text-gray-400 fe-mono">${job.job_id.slice(0, 8)}</span>
                    </div>
                    <p class="text-[11px] text-gray-500 truncate" title="${escapeHtml((job.image_names || []).join('、'))}">${namesLine}</p>
                    <p class="text-[11px] text-gray-400">${formatDate(job.created_at)} · 图片 ${s2.images || 0} · 裁剪 ${s2.total_crops || 0}</p>
                    <div class="flex gap-1 mt-1.5">
                        <button class="fe-btn blue xs" data-view="${job.job_id}">查看</button>
                        <a class="fe-btn ghost xs" href="${apiUrl(`/api/detect/jobs/${job.job_id}/download?layout=class`)}">ZIP</a>
                        <button class="fe-btn danger xs" data-del="${job.job_id}">删除</button>
                    </div>
                </div>`;
            }
            if (state.histView === 'detail') {
                return `
                <div class="border border-gray-200 rounded-xl p-3 hover:border-gray-300 transition-colors" data-job="${job.job_id}">
                    <div class="flex gap-1.5 mb-2 flex-wrap">${thumbImgs}</div>
                    <div class="flex flex-wrap items-center gap-1.5 mb-1">
                        <span class="fe-badge ${st[0]}">${st[1]}</span>
                        <span class="text-[11px] text-gray-400 fe-mono">${job.job_id.slice(0, 8)}</span>
                        <span class="fe-chip">${escapeHtml(job.model_name || '')}</span>
                    </div>
                    <p class="text-[11px] text-gray-500 truncate" title="${escapeHtml((job.image_names || []).join('、'))}">${namesLine}</p>
                    <div class="text-[11px] text-gray-500 mt-1">
                        图片 ${s2.images || 0} · 检出 ${s2.total_detections || 0} · 裁剪 ${s2.total_crops || 0} · 置信 ${meanConf != null ? meanConf : '-'}
                    </div>
                    <input type="text" value="${escapeHtml(job.note || '')}" placeholder="＋ 添加备注…"
                           class="mt-2 w-full px-2 py-1 border border-transparent hover:border-gray-200 focus:border-primary-400 rounded-md text-xs bg-transparent"
                           data-note="${job.job_id}">
                    <div class="flex gap-1 mt-1.5">
                        <button class="fe-btn blue xs" data-view="${job.job_id}">查看结果</button>
                        <a class="fe-btn ghost xs" href="${apiUrl(`/api/detect/jobs/${job.job_id}/download?layout=class`)}">下载 ZIP</a>
                        <button class="fe-btn danger xs" data-del="${job.job_id}">删除</button>
                    </div>
                </div>`;
            }
            // 列表视图（默认）
            return `
            <div class="border border-gray-200 rounded-xl p-3 hover:border-gray-300 transition-colors" data-job="${job.job_id}">
                <div class="flex flex-wrap items-start gap-3">
                    <div class="flex gap-1 shrink-0 flex-wrap">${thumbImgs}</div>
                    <div class="flex-1 min-w-0">
                        <div class="flex flex-wrap items-center gap-2 mb-1">
                            <span class="fe-badge ${st[0]}">${st[1]}</span>
                            <span class="text-xs text-gray-500">${formatDate(job.created_at)}</span>
                            <span class="text-[11px] text-gray-400 fe-mono">${job.job_id.slice(0, 8)}</span>
                            <span class="fe-chip">${escapeHtml(job.model_name || '')}</span>
                        </div>
                        <p class="text-xs text-gray-500 truncate" title="${escapeHtml((job.image_names || []).join('、'))}">${namesLine}</p>
                        <div class="flex flex-wrap gap-1.5 mt-1.5 text-[11px] text-gray-500">
                            <span>图片 ${s2.images || 0}</span><span class="text-gray-300">·</span>
                            <span>检出 ${s2.total_detections || 0}</span><span class="text-gray-300">·</span>
                            <span>裁剪 ${s2.total_crops || 0}</span><span class="text-gray-300">·</span>
                            <span>平均置信度 ${meanConf != null ? meanConf : '-'}</span>
                        </div>
                        <input type="text" value="${escapeHtml(job.note || '')}" placeholder="＋ 添加备注…"
                               class="mt-2 w-full px-2.5 py-1 border border-transparent hover:border-gray-200 focus:border-primary-400 rounded-md text-xs bg-transparent"
                               data-note="${job.job_id}">
                    </div>
                    <div class="flex flex-col gap-1.5 shrink-0">
                        <button class="fe-btn blue sm" data-view="${job.job_id}">
                            <i class="fas fa-eye"></i>查看结果
                        </button>
                        <a class="fe-btn ghost sm"
                           href="${apiUrl(`/api/detect/jobs/${job.job_id}/download?layout=class`)}">
                            <i class="fas fa-download"></i>下载 ZIP
                        </a>
                        <button class="fe-btn danger sm" data-del="${job.job_id}">
                            <i class="fas fa-trash-alt"></i>删除
                        </button>
                    </div>
                </div>
            </div>`;
        }).join('');

        els.histList.querySelectorAll('[data-note]').forEach((inp) => {
            const save = debounce(async () => {
                try {
                    await apiFetch(`/api/detect/jobs/${inp.dataset.note}`, {
                        method: 'PATCH',
                        headers: { 'Content-Type': 'application/json' },
                        body: JSON.stringify({ note: inp.value }),
                    });
                    Toast.success('备注已保存');
                } catch (err) { /* toast 已由 apiFetch 抛出 */ }
            }, 700);
            inp.addEventListener('input', save);
        });

        els.histList.querySelectorAll('[data-view]').forEach((btn) => {
            btn.addEventListener('click', () => openJob(btn.dataset.view));
        });
        els.histList.querySelectorAll('[data-del]').forEach((btn) => {
            btn.addEventListener('click', async () => {
                if (!await confirmAction('删除该识别记录？相关图片、裁剪图与导出文件都会被清理，且不可恢复。')) return;
                try {
                    await apiFetch(`/api/detect/jobs/${btn.dataset.del}`, { method: 'DELETE' });
                    Toast.success('已删除');
                    if (state.jobId === btn.dataset.del) {
                        state.job = null; state.jobId = null;
                        els.result.classList.add('hidden');
                    }
                    loadHistory();
                } catch (err) { /* ignore */ }
            });
        });

        const pages = Math.max(1, Math.ceil(state.histTotal / state.histPageSize));
        state.histPage = Math.max(0, Math.min(state.histPage, pages - 1));
        els.histPageInfo.innerHTML =
            `第 <b>${state.histPage + 1}</b> / ${pages} 页 · 共 <b>${state.histTotal}</b> 条记录`;
        els.histPrev.disabled = state.histPage <= 0;
        els.histNext.disabled = state.histPage >= pages - 1;
    }

    async function openJob(jobId) {
        try {
            const job = await apiFetch(`/api/detect/jobs/${jobId}`);
            state.job = job;
            state.jobId = jobId;
            state.mediaPrefix = job.media_prefix;
            // 同步文件清单视图：清单里的旧状态不再代表该任务
            els.progressBox.classList.add('hidden');
            renderResult(job);
            els.back.classList.remove('hidden');
            loadGradHistory();
            Toast.info(`已载入历史记录 ${jobId.slice(0, 8)}，可浏览与重新下载`);
        } catch (err) { /* toast 已处理 */ }
    }

    els.histPrev.addEventListener('click', () => {
        if (state.histPage > 0) { state.histPage -= 1; loadHistory(); }
    });
    els.histNext.addEventListener('click', () => {
        state.histPage += 1;
        loadHistory();
    });
    els.histRefresh.addEventListener('click', loadHistory);
    els.histStatus.addEventListener('change', () => { state.histPage = 0; loadHistory(); });
    els.histFrom.addEventListener('change', () => { state.histPage = 0; loadHistory(); });
    els.histTo.addEventListener('change', () => { state.histPage = 0; loadHistory(); });
    els.histQ.addEventListener('input', debounce(() => {
        state.histPage = 0;
        loadHistory();
    }, 400));

    // 历史视图 / 分页条数 / 平铺列数（选择会被记忆，且不会因为翻页而丢失）
    els.histViewTabs.querySelectorAll('.fe-tab').forEach((btn) => {
        btn.addEventListener('click', () => {
            els.histViewTabs.querySelectorAll('.fe-tab')
                .forEach((b) => b.classList.toggle('active', b === btn));
            state.histView = btn.dataset.hview;
            state.histPage = 0;
            savePrefs({ histView: state.histView });
            loadHistory();
        });
    });
    els.histPageSize.addEventListener('change', () => {
        state.histPageSize = parseInt(els.histPageSize.value, 10) || 15;
        state.histPage = 0;
        savePrefs({ histPageSize: state.histPageSize });
        loadHistory();
    });
    els.histSimpleCols.addEventListener('change', () => {
        state.histSimpleCols = parseInt(els.histSimpleCols.value, 10) || 5;
        savePrefs({ histSimpleCols: state.histSimpleCols });
        if (state.histView === 'simple') loadHistory();
    });
    els.histDetailCols.addEventListener('change', () => {
        state.histDetailCols = parseInt(els.histDetailCols.value, 10) || 3;
        savePrefs({ histDetailCols: state.histDetailCols });
        if (state.histView === 'detail') loadHistory();
    });

    init();
});
