/**
 * Main page: single-video and batch (multi-video) XHR upload,
 * per-task progress polling, aggregated results, resumable after refresh.
 */
const ACTIVE_TASK_KEY = 'vfe.activeTask';
const BATCH_TASKS_KEY = 'vfe.batchTasks';

document.addEventListener('DOMContentLoaded', () => {
    const $ = (id) => document.getElementById(id);

    // Acceleration banner: GPU via DirectML, or CPU INT8 (probed at startup).
    (function initAccelBanner() {
        const banner = $('accel-banner');
        if (!banner) return;
        let tries = 0;
        function render(info) {
            const isGpu = info.engine === 'gpu';
            const icon = isGpu ? 'fa-rocket' : 'fa-microchip';
            const cls = isGpu
                ? 'bg-green-50 border-green-200 text-green-800'
                : 'bg-blue-50 border-blue-200 text-blue-800';
            banner.className = 'mb-6 rounded-xl px-4 py-3 text-sm flex ' +
                'items-start space-x-3 slide-up border ' + cls;
            banner.innerHTML =
                '<i class="fas ' + icon + ' mt-0.5"></i>' +
                '<div><p class="font-medium">' + info.headline + '</p>' +
                '<p class="opacity-80 mt-0.5">' + info.detail + '</p></div>';
        }
        function poll() {
            fetch('/api/accel').then(r => r.json()).then(info => {
                if (info.ready) {
                    render(info);
                } else if (tries++ < 10) {
                    setTimeout(poll, 600);
                }
            }).catch(() => {});
        }
        poll();
    })();

    const els = {
        uploadZone: $('upload-zone'), videoInput: $('video-input'),
        uploadEmpty: $('upload-empty'), fileSelected: $('file-selected'),
        selectFileBtn: $('select-file-btn'), changeFileBtn: $('change-file-btn'),
        settingsPanel: $('settings-panel'),
        singleFileInfo: $('single-file-info'), multiFileInfo: $('multi-file-info'),
        selectedFilename: $('selected-filename'), selectedFilesize: $('selected-filesize'),
        selectedFileSummary: $('selected-file-summary'), selectedFileList: $('selected-file-list'),
        frameCountSlider: $('frame-count-slider'), frameCountInput: $('frame-count-input'),
        frameEstimate: $('frame-estimate'),
        smartSelection: $('smart-selection'), startBtn: $('start-processing-btn'),
        cropCuvette: $('crop-cuvette'), cropOptions: $('crop-options'),
        cropModel: $('crop-model'), cropClasses: $('crop-classes'),
        cropMode: $('crop-mode'), cropMargin: $('crop-margin'),
        cropConf: $('crop-conf'), cropAnnotate: $('crop-annotate'),
        cropEnhance: $('crop-enhance'), cropRotate: $('crop-rotate'),
        cropStatsSection: $('crop-stats-section'), cropStatsModel: $('crop-stats-model'),
        cropStatsDetail: $('crop-stats-detail'),
        cropsGalleryBtn: $('crops-gallery-btn'), reprocessBtn: $('reprocess-btn'),
        cropsGalleryModal: $('crops-gallery-modal'),
        closeCropsGalleryBtn: $('close-crops-gallery-btn'),
        cropsGalleryContent: $('crops-gallery-content'),
        cropsGalleryGrid: $('crops-gallery-grid'), cropsGalleryTitle: $('crops-gallery-title'),
        cropsGalleryCount: $('crops-gallery-count'),
        reprocessModal: $('reprocess-modal'), closeReprocessBtn: $('close-reprocess-btn'),
        reprocessModel: $('reprocess-model'), reprocessMode: $('reprocess-mode'),
        reprocessClasses: $('reprocess-classes'), reprocessMargin: $('reprocess-margin'),
        reprocessConf: $('reprocess-conf'), reprocessMaxFrames: $('reprocess-maxframes'),
        reprocessAnnotate: $('reprocess-annotate'), reprocessEnhance: $('reprocess-enhance'),
        reprocessRotate: $('reprocess-rotate'),
        reprocessRunBtn: $('reprocess-run-btn'), reprocessProgress: $('reprocess-progress'),
        reprocessStatus: $('reprocess-status'), reprocessResult: $('reprocess-result'),
        reprocessStats: $('reprocess-stats'), reprocessDownload: $('reprocess-download'),
        reprocessPreview: $('reprocess-preview'),
        cancelBtn: $('cancel-processing-btn'),
        uploadSection: $('upload-section'), processingSection: $('processing-section'),
        resultSection: $('result-section'), errorSection: $('error-section'),
        batchProcessingSection: $('batch-processing-section'),
        batchResultSection: $('batch-result-section'),
        batchProcessingSummary: $('batch-processing-summary'),
        batchProcessingList: $('batch-processing-list'), batchCancelBtn: $('batch-cancel-btn'),
        batchResultSummary: $('batch-result-summary'), batchResultList: $('batch-result-list'),
        batchDownloadAllBtn: $('batch-download-all-btn'),
        batchFlat: $('batch-flat'),
        batchCropClassify: $('batch-crop-classify'),
        batchPackProgress: $('batch-pack-progress'),
        batchPackMessage: $('batch-pack-message'),
        batchPackPercent: $('batch-pack-percent'),
        batchPackBar: $('batch-pack-bar'),
        batchDownloadAllLabel: $('batch-download-all-label'),
        batchNewBtn: $('batch-new-btn'),
        batchHistoryBtn: $('batch-history-btn'),
        batchGradientBtn: $('batch-gradient-btn'),
        batchNameLabel: $('batch-name-label'),
        progressBar: $('progress-bar'), progressPercent: $('progress-percent'),
        progressEta: $('progress-eta'), processingTitle: $('processing-title'),
        processingStatus: $('processing-status'), framesExtracted: $('frames-extracted'),
        videoInfo: $('video-info'), errorMessage: $('error-message'),
        retryBtn: $('retry-btn'), newExtractionBtn: $('new-extraction-btn'),
        downloadBtn: $('download-btn'), viewFramesBtn: $('view-frames-btn'),
        resultThumbnail: $('result-thumbnail'), resultSummary: $('result-summary'),
        uploadProgress: $('upload-progress'), uploadBar: $('upload-bar'),
        uploadPercent: $('upload-percent'),
        warningsBox: $('result-warnings'), warningList: $('result-warning-list'),
        galleryModal: $('gallery-modal'), closeGalleryBtn: $('close-gallery-btn'),
        galleryGrid: $('gallery-grid'), galleryTitle: $('gallery-title'),
        galleryCount: $('gallery-count'), galleryContent: $('gallery-content'),
    };

    // ---- shared state ----
    let selectedFiles = [];
    // single-video flow
    let selectedFile = null;
    let currentTaskId = localStorage.getItem(ACTIVE_TASK_KEY);
    let pollTimer = null;
    let currentResult = null;
    let xhr = null;
    // batch flow
    let batchItems = [];  // {file,name,taskId,status,progress,message,error,result}
    let currentBatch = null;  // {id, name, size} — one server-side batch row
    let batchPollTimer = null;
    let batchXhr = null;
    let batchCancelled = false;

    // Server-side batch identity: one user action = one row in the history
    // list, so the client mints an id and sends it with every upload.
    function makeBatchId() {
        let raw = '';
        try {
            raw = (window.crypto && crypto.randomUUID)
                ? crypto.randomUUID().replace(/-/g, '')
                : '';
        } catch (_) { raw = ''; }
        if (!raw) raw = Date.now().toString(36) + Math.random().toString(36).slice(2, 12);
        return 'b' + raw.slice(0, 30);
    }

    function defaultBatchName(files) {
        if (!files || !files.length) return '未命名批次';
        const first = String(files[0].name || 'video').replace(/\.[^.]+$/, '');
        return files.length > 1 ? `${first} 等 ${files.length} 个视频` : first;
    }

    function parseConcentration(name) {
        const stem = String(name || '').replace(/\.[^.]+$/, '');
        const found = stem.match(/\d+(?:\.\d+)?/g);
        return found ? parseFloat(found[found.length - 1]) : null;
    }

    const HARD_MAX_FRAMES = 500;   // mirrors Settings.max_frames
    const ALLOWED_EXT = ['mp4', 'avi', 'mov', 'mkv', 'webm', 'flv', 'wmv'];
    const MAX_SIZE = 500 * 1024 * 1024;
    const TERMINAL = ['completed', 'failed', 'cancelled'];

    function escapeHtml(s) {
        return String(s).replace(/[&<>"']/g, (c) => ({
            '&': '&amp;', '<': '&lt;', '>': '&gt;',
            '"': '&quot;', "'": '&#39;',
        }[c]));
    }

    // ---- frame count sync ----
    els.frameCountSlider.addEventListener('input', () => {
        els.frameCountInput.value = els.frameCountSlider.value;
    });

    // ---- export layout toggle (flat folder vs grouped by video) ----
    function syncBatchLabel() {
        els.batchDownloadAllLabel.textContent = els.batchFlat.checked
            ? '\u4e00\u952e\u4e0b\u8f7d\u5168\u90e8\uff08\u5408\u5e76 ZIP\uff0c\u56fe\u7247\u5168\u90e8\u653e\u5728\u540c\u4e00\u4e2a\u6587\u4ef6\u5939\uff09'
            : '\u4e00\u952e\u4e0b\u8f7d\u5168\u90e8\uff08\u5408\u5e76 ZIP\uff0c\u6309\u89c6\u9891\u5206\u5b50\u6587\u4ef6\u5939\uff09';
    }
    els.batchFlat.addEventListener('change', syncBatchLabel);
    syncBatchLabel();

    // ---- YOLO crop: model library, class multi-select, options ----
    let modelsCache = null;
    async function loadModels() {
        if (!modelsCache) modelsCache = await apiFetch('/api/models');
        return modelsCache;
    }
    function renderClassChecks(container, model) {
        container.innerHTML = (model.class_names || []).map((c, i) => `
            <label class="inline-flex items-center px-2.5 py-1 bg-white border border-gray-200 rounded-full text-sm cursor-pointer hover:border-emerald-400">
                <input type="checkbox" value="${escapeHtml(c)}" ${i === 0 ? 'checked' : ''}
                       class="mr-1.5 accent-emerald-500">${escapeHtml(c)}
            </label>`).join('');
    }
    function selectedClasses(container) {
        return Array.from(container.querySelectorAll('input:checked')).map((c) => c.value);
    }
    function modelById(data, id) {
        return data.models.find((m) => m.id === id) || data.models[0];
    }
    async function syncModelPanel(modelSel, classesContainer, keepClasses) {
        const data = await loadModels();
        const prev = keepClasses ? modelSel.value : '';
        modelSel.innerHTML = data.models.map((m) => `
            <option value="${m.id}" ${m.default ? 'selected' : ''}>
                ${escapeHtml(m.name)}${m.default ? '（默认）' : ''}${m.is_builtin ? '' : ` · ${m.format} · ${m.n_classes}类`}
            </option>`).join('');
        const chosen = prev && data.models.some((m) => m.id === prev) ? prev : (modelSel.value || data.default_id);
        modelSel.value = chosen;
        renderClassChecks(classesContainer, modelById(data, chosen));
    }
    els.cropModel.addEventListener('change', () => {
        if (modelsCache) renderClassChecks(els.cropClasses, modelById(modelsCache, els.cropModel.value));
    });
    els.cropCuvette.addEventListener('change', async () => {
        els.cropOptions.classList.toggle('hidden', !els.cropCuvette.checked);
        if (els.cropCuvette.checked && !els.cropModel.options.length) {
            try { await syncModelPanel(els.cropModel, els.cropClasses, false); }
            catch (_) { Toast.error('加载模型列表失败，请刷新重试'); }
        }
    });
    function cropFormFields(form) {
        const on = els.cropCuvette.checked;
        form.append('crop_cuvette', on ? 'true' : 'false');
        if (on) {
            form.append('model_id', els.cropModel.value || '');
            const classes = selectedClasses(els.cropClasses);
            if (classes.length) form.append('crop_classes', classes.join(','));
            form.append('crop_mode', els.cropMode.value);
            form.append('crop_margin', els.cropMargin.value);
            form.append('crop_conf', els.cropConf.value);
            form.append('annotate', els.cropAnnotate.value);
            form.append('enhance', els.cropEnhance.value);
            form.append('crop_rotate', els.cropRotate ? els.cropRotate.value : 'auto');
        }
    }
    els.frameCountInput.addEventListener('input', () => {
        let v = parseInt(els.frameCountInput.value, 10) || 20;
        v = Math.max(1, Math.min(HARD_MAX_FRAMES, v));
        els.frameCountInput.value = v;
        els.frameCountSlider.value = Math.min(
            parseInt(els.frameCountSlider.max, 10) || 100, v);
    });

    // ---- file picking / drag-drop ----
    els.selectFileBtn.addEventListener('click', () => els.videoInput.click());
    els.changeFileBtn.addEventListener('click', (e) => {
        e.stopPropagation();
        els.videoInput.click();
    });
    els.uploadZone.addEventListener('click', () => {
        if (els.fileSelected.classList.contains('hidden')) els.videoInput.click();
    });
    els.videoInput.addEventListener('change', (e) => {
        if (e.target.files.length) handleFiles(Array.from(e.target.files));
    });
    ['dragenter', 'dragover', 'dragleave', 'drop'].forEach((ev) => {
        els.uploadZone.addEventListener(ev, (e) => {
            e.preventDefault();
            e.stopPropagation();
            if (ev === 'dragenter' || ev === 'dragover') {
                els.uploadZone.classList.add('drag-over');
            } else {
                els.uploadZone.classList.remove('drag-over');
                if (ev === 'drop' && e.dataTransfer.files.length) {
                    const dropped = Array.from(e.dataTransfer.files)
                        .filter((f) => f.type.startsWith('video/'));
                    if (dropped.length) handleFiles(dropped);
                    else Toast.error('请上传视频文件');
                }
            }
        });
    });

    function validateFiles(files) {
        const valid = [];
        const bad = [];
        files.forEach((file) => {
            const ext = file.name.split('.').pop().toLowerCase();
            if (!ALLOWED_EXT.includes(ext) && !file.type.startsWith('video/')) {
                bad.push(`${file.name}（格式不支持）`);
            } else if (file.size === 0) {
                bad.push(`${file.name}（空文件）`);
            } else if (file.size > MAX_SIZE) {
                bad.push(`${file.name}（超过 500MB）`);
            } else {
                valid.push(file);
            }
        });
        if (bad.length) {
            Toast.error(bad.slice(0, 3).join('；') + (bad.length > 3 ? ' 等' : ''));
        }
        return valid;
    }

    function handleFiles(files) {
        const valid = validateFiles(files);
        if (!valid.length) return;
        selectedFiles = valid;
        els.uploadEmpty.classList.add('hidden');
        els.fileSelected.classList.remove('hidden');
        els.settingsPanel.classList.remove('hidden');
        if (valid.length === 1) renderSingleSelection(valid[0]);
        else renderMultiSelection(valid);
    }

    function setStartLabel(multi, n) {
        els.startBtn.querySelector('span').textContent =
            multi ? `开始批量提取（${n} 个视频）` : '开始提取帧';
    }

    function renderSingleSelection(file) {
        els.singleFileInfo.classList.remove('hidden');
        els.multiFileInfo.classList.add('hidden');
        els.selectedFilename.textContent = file.name;
        els.selectedFilesize.textContent = formatFileSize(file.size);
        setStartLabel(false);
        probeVideoDuration(file).then(applyFrameEstimate);
    }

    function renderMultiSelection(files) {
        els.singleFileInfo.classList.add('hidden');
        els.multiFileInfo.classList.remove('hidden');
        const total = files.reduce((s, f) => s + f.size, 0);
        els.selectedFileSummary.textContent =
            `已选择 ${files.length} 个视频，共 ${formatFileSize(total)}`;
        els.selectedFileList.innerHTML = files.map((f, i) => `
            <div class="flex items-center justify-between px-3 py-2 text-sm">
                <span class="truncate pr-2">
                    <i class="fas fa-file-video text-gray-400 mr-2"></i>${escapeHtml(f.name)}
                </span>
                <span class="text-gray-400 shrink-0" id="sf-meta-${i}">${formatFileSize(f.size)}</span>
            </div>`).join('');
        setStartLabel(true, files.length);
        const span = els.frameEstimate.querySelector('span');
        span.textContent = `每个视频都将按下方帧数提取（共 ${files.length} 个任务，服务器自动排队处理）；合格画面不足时按实际数量生成`;
        els.frameEstimate.classList.remove('hidden');
        files.forEach((f, i) => probeVideoDuration(f).then((d) => {
            const cell = $(`sf-meta-${i}`);
            if (cell && Number.isFinite(d)) {
                cell.textContent = `${formatFileSize(f.size)} · ${formatDuration(d)}`;
            }
        }));
    }

    // ---- duration probe (browser-side metadata; never hard-caps input) ----
    function probeVideoDuration(file) {
        return new Promise((resolve) => {
            const url = URL.createObjectURL(file);
            const video = document.createElement('video');
            video.preload = 'metadata';
            const done = (value) => { URL.revokeObjectURL(url); resolve(value); };
            video.onloadedmetadata = () => done(video.duration);
            video.onerror = () => done(NaN);
            video.src = url;
        });
    }

    function applyFrameEstimate(duration) {
        const span = els.frameEstimate.querySelector('span');
        if (!Number.isFinite(duration) || duration <= 0) {
            els.frameEstimate.classList.add('hidden');
            return;
        }
        span.textContent = `视频时长约 ${formatDuration(duration)}，可设置 1-500 张；若合格帧不足，将按实际能筛选出的数量生成`;
        els.frameEstimate.classList.remove('hidden');
    }

    // ---- shared start ----
    els.startBtn.addEventListener('click', () => {
        if (!selectedFiles.length) return;
        let frameCount = parseInt(els.frameCountInput.value, 10) || 20;
        frameCount = Math.max(1, Math.min(HARD_MAX_FRAMES, frameCount));
        els.frameCountInput.value = frameCount;
        const smart = els.smartSelection.checked;
        if (selectedFiles.length === 1) {
            startSingle(selectedFiles[0], frameCount, smart);
        } else {
            startBatch(frameCount, smart);
        }
    });

    // =================================================================
    // Single-video flow (unchanged behavior)
    // =================================================================
    function startSingle(file, frameCount, smart) {
        selectedFile = file;
        showSection('processing');
        resetProgress();
        els.uploadProgress.classList.remove('hidden');

        const form = new FormData();
        form.append('video', file);
        form.append('frame_count', frameCount);
        form.append('smart_selection', smart ? 'true' : 'false');
        cropFormFields(form);

        xhr = new XMLHttpRequest();
        xhr.open('POST', apiUrl('/api/upload'));
        xhr.setRequestHeader('X-Requested-With', 'XMLHttpRequest');
        xhr.upload.onprogress = (e) => {
            if (!e.lengthComputable) return;
            const pct = Math.round(e.loaded / e.total * 100);
            els.uploadBar.style.width = pct + '%';
            els.uploadPercent.textContent = pct + '%';
            els.processingStatus.textContent = '正在上传视频...';
        };
        xhr.onload = () => {
            let data = {};
            try { data = JSON.parse(xhr.responseText); } catch (_) { /* */ }
            if (xhr.status === 202) {
                currentTaskId = data.task_id;
                localStorage.setItem(ACTIVE_TASK_KEY, currentTaskId);
                els.uploadProgress.classList.add('hidden');
                startPolling();
            } else {
                showError(data.error || '上传失败，请重试');
            }
        };
        xhr.onerror = () => showError('网络错误，上传中断，请重试');
        xhr.send(form);
    }

    els.cancelBtn.addEventListener('click', async () => {
        if (!await confirmAction('确定取消处理吗？已上传和已处理的内容都会被清除。')) return;
        if (xhr && xhr.readyState !== 4) {
            xhr.abort();
            showError('上传已取消');
            return;
        }
        if (currentTaskId) {
            try {
                await apiFetch(`/api/task/${currentTaskId}/cancel`, {method: 'POST'});
            } catch (_) { /* shown already */ }
        }
    });

    function startPolling() {
        stopPolling();
        let staleTicks = 0;
        const tick = async () => {
            if (!currentTaskId) return;
            try {
                const task = await apiFetch(`/api/task/${currentTaskId}`);
                staleTicks = 0;
                renderProgress(task);
                if (task.status === 'completed') return finishPolling(() => showResult(task));
                if (task.status === 'failed') return finishPolling(() => showError(task.error || '处理失败'));
                if (task.status === 'cancelled') return finishPolling(() => showError('任务已取消'));
            } catch (_) {
                staleTicks += 1;
            }
            const delay = staleTicks >= 10 ? 3000 : 1000;
            pollTimer = setTimeout(tick, delay);
        };
        tick();
        function finishPolling(then) { stopPolling(); then(); }
    }
    function stopPolling() {
        if (pollTimer) { clearTimeout(pollTimer); pollTimer = null; }
    }

    function renderProgress(task) {
        const pct = Math.round(task.progress || 0);
        els.progressBar.style.width = pct + '%';
        els.progressPercent.textContent = pct + '%';
        els.processingStatus.textContent = task.message || '处理中...';
        if (task.eta_formatted) {
            els.progressEta.innerHTML = `<i class="fas fa-clock mr-1"></i>${task.eta_formatted}`;
        }
        if (task.frames_extracted) {
            els.framesExtracted.textContent = `${task.frames_extracted} 帧已导出`;
        }
        if (task.total_frames_in_video) {
            els.videoInfo.textContent = `视频总帧数：${task.total_frames_in_video}`;
        }
    }
    function resetProgress() {
        els.progressBar.style.width = '0%';
        els.progressPercent.textContent = '0%';
        els.uploadBar.style.width = '0%';
        els.uploadPercent.textContent = '0%';
        els.uploadProgress.classList.add('hidden');
        els.progressEta.innerHTML = '<i class="fas fa-clock mr-1"></i>计算中...';
        els.processingTitle.textContent = '正在处理视频...';
        els.processingStatus.textContent = '准备中';
        els.framesExtracted.textContent = '0 帧已导出';
        els.videoInfo.textContent = '';
        els.cancelBtn.disabled = false;
    }

    function showResult(task) {
        currentResult = task;
        const r = task.result;
        const requested = parseInt(task.frame_count, 10) || 0;
        if (requested && r.frames.count < requested) {
            els.resultSummary.textContent =
                `目标 ${requested} 张，视频中最多筛选出 ${r.frames.count} 张清晰稳定的画面，已生成 ${r.frames.count} 张（来源：${task.video_filename}）`;
        } else {
            els.resultSummary.textContent =
                `已从 ${task.video_filename} 提取 ${r.frames.count} 张图片`;
        }
        els.cropsGalleryBtn.classList.add('hidden');
        els.reprocessBtn.classList.add('hidden');
        els.cropStatsSection.classList.add('hidden');
        if (r.crops) {
            const labels = (r.crops.classes && r.crops.classes.length)
                ? r.crops.classes.join('/') : (r.crops.class || '目标');
            if (r.crops.count > 0) {
                els.resultSummary.textContent +=
                    `，其中 ${r.crops.count} 张已自动裁剪${labels}区域（ZIP 内 crops/ 文件夹）`;
            }
            const st = r.crops.stats;
            if (st) {
                els.cropStatsSection.classList.remove('hidden');
                els.cropStatsModel.textContent =
                    `模型：${st.model || ''} · ${st.mode === 'multi' ? '全部目标' : '每帧最优目标'}`;
                $('cs-rate').textContent = ((st.detection_rate || 0) * 100).toFixed(1) + '%';
                $('cs-total').textContent = st.total_crops;
                $('cs-conf').textContent = st.conf ? st.conf.mean.toFixed(3) : '--';
                $('cs-missed').textContent = st.frames_missed;
                const pc = st.per_class || {};
                const parts = Object.entries(pc).map(([k, v]) =>
                    `${k}：${v.count} 张（检出帧 ${v.frames}/${st.frames_processed || 0}）`);
                if (st.conf) parts.push(`置信度范围 ${st.conf.min} ~ ${st.conf.max}`);
                if (st.box_size_px) parts.push(`平均裁剪尺寸 ${st.box_size_px.mean_w}×${st.box_size_px.mean_h}px`);
                els.cropStatsDetail.textContent = parts.join('；');
            }
            els.cropsGalleryBtn.classList.remove('hidden');
            els.reprocessBtn.classList.remove('hidden');
        }
        $('stat-frames').textContent = r.frames.count;
        $('stat-duration').textContent = formatDuration(r.video_info.duration);
        $('stat-resolution').textContent = r.video_info.resolution;
        $('stat-size').textContent = `${r.archive.size_mb} MB`;
        els.resultThumbnail.src = apiUrl(`/api/task/${task.task_id}/frame/${r.thumbnail}`);
        els.downloadBtn.href = apiUrl(`/api/task/${task.task_id}/download`);

        if (r.warnings && r.warnings.length) {
            els.warningList.innerHTML = r.warnings.map((w) => `<li>• ${w}</li>`).join('');
            els.warningsBox.classList.remove('hidden');
        } else {
            els.warningsBox.classList.add('hidden');
        }
        showSection('result');
        Toast.success(`成功提取 ${r.frames.count} 帧`);
    }

    // =================================================================
    // Batch (multi-video) flow
    // =================================================================
    function startBatch(frameCount, smart) {
        batchCancelled = false;
        currentBatch = {
            id: makeBatchId(),
            name: defaultBatchName(selectedFiles),
            size: selectedFiles.length,
        };
        batchItems = selectedFiles.map((f, i) => ({
            file: f, name: f.name, taskId: null,
            status: 'pending', progress: 0, message: '等待上传...',
            error: null, result: null,
            batchIndex: i + 1,
            concentration: parseConcentration(f.name),
        }));
        showSection('batchProcessing');
        renderBatchProcessing();
        uploadBatch(frameCount, smart);
    }

    async function uploadBatch(frameCount, smart) {
        for (let i = 0; i < batchItems.length; i++) {
            if (batchCancelled) break;
            const item = batchItems[i];
            item.status = 'uploading';
            item.message = '准备上传...';
            item.progress = 0;
            renderBatchProcessing();
            try {
                const taskId = await uploadOne(item, i, frameCount, smart);
                item.taskId = taskId;
                item.status = 'queued';
                item.message = '已上传，等待处理...';
                item.progress = 1;
                persistBatch();
            } catch (err) {
                if (batchCancelled) {
                    item.status = 'cancelled';
                    item.message = '已取消';
                } else {
                    item.status = 'failed';
                    item.message = '上传失败';
                    item.error = err.message || '上传失败';
                }
            }
            renderBatchProcessing();
        }
        persistBatch();
        startBatchPolling();
    }

    function uploadOne(item, index, frameCount, smart) {
        return new Promise((resolve, reject) => {
            const form = new FormData();
            form.append('video', item.file);
            form.append('frame_count', frameCount);
            form.append('smart_selection', smart ? 'true' : 'false');
            if (currentBatch) {
                form.append('batch_id', currentBatch.id);
                form.append('batch_index', String(item.batchIndex || index + 1));
                form.append('batch_size', String(currentBatch.size));
                form.append('batch_name', currentBatch.name);
            }
            cropFormFields(form);
            batchXhr = new XMLHttpRequest();
            batchXhr.open('POST', apiUrl('/api/upload'));
            batchXhr.setRequestHeader('X-Requested-With', 'XMLHttpRequest');
            batchXhr.upload.onprogress = (e) => {
                if (!e.lengthComputable) return;
                const pct = Math.round(e.loaded / e.total * 100);
                item.progress = pct;
                item.message = `正在上传 ${pct}%`;
                renderBatchProcessing();
            };
            batchXhr.onload = () => {
                let data = {};
                try { data = JSON.parse(batchXhr.responseText); } catch (_) { /* */ }
                if (batchXhr.status === 202) {
                    if (data.concentration !== undefined) {
                        item.concentration = data.concentration;
                    }
                    resolve(data.task_id);
                } else reject(new Error(data.error || '上传失败'));
            };
            batchXhr.onerror = () => reject(new Error('网络错误，上传中断'));
            batchXhr.onabort = () => reject(new Error('已取消'));
            batchXhr.send(form);
        });
    }

    function startBatchPolling() {
        stopBatchPolling();
        const tick = async () => {
            await Promise.all(batchItems.map(async (it) => {
                if (!it.taskId || TERMINAL.includes(it.status)) return;
                try {
                    const task = await apiFetch(`/api/task/${it.taskId}`);
                    it.status = task.status;
                    it.progress = task.progress;
                    it.message = task.message || '';
                    if (task.status === 'completed') it.result = task.result;
                    if (task.status === 'failed') it.error = task.error || '处理失败';
                } catch (_) { /* retry on next tick */ }
            }));
            renderBatchProcessing();
            const allDone = batchItems.every(
                (it) => !it.taskId || TERMINAL.includes(it.status));
            if (allDone) {
                stopBatchPolling();
                showBatchResult();
            } else {
                batchPollTimer = setTimeout(tick, 1000);
            }
        };
        tick();
    }
    function stopBatchPolling() {
        if (batchPollTimer) { clearTimeout(batchPollTimer); batchPollTimer = null; }
    }

    function statusIcon(status) {
        return ({
            pending: '<i class="fas fa-hourglass-half text-gray-400"></i>',
            uploading: '<i class="fas fa-cloud-upload-alt text-blue-400"></i>',
            queued: '<i class="fas fa-hourglass-half text-amber-400"></i>',
            processing: '<span class="spinner w-3.5 h-3.5 inline-block align-middle"></span>',
            analyzing: '<span class="spinner w-3.5 h-3.5 inline-block align-middle"></span>',
            extracting: '<span class="spinner w-3.5 h-3.5 inline-block align-middle"></span>',
            packaging: '<span class="spinner w-3.5 h-3.5 inline-block align-middle"></span>',
            completed: '<i class="fas fa-check-circle text-green-500"></i>',
            failed: '<i class="fas fa-times-circle text-red-500"></i>',
            cancelled: '<i class="fas fa-ban text-gray-400"></i>',
        })[status] || '';
    }

    function renderBatchProcessing() {
        els.batchProcessingList.innerHTML = batchItems.map((it, i) => {
            const pct = it.status === 'uploading'
                ? Math.round(it.progress || 0)
                : Math.round(it.progress || 0);
            const barColor = it.status === 'failed' ? 'bg-red-500'
                : it.status === 'cancelled' ? 'bg-gray-400'
                : it.status === 'completed' ? 'bg-green-500' : 'bg-primary-500';
            const active = it.taskId && !TERMINAL.includes(it.status);
            const uploadingNow = it.status === 'uploading';
            return `
            <div class="border border-gray-200 rounded-xl p-4">
                <div class="flex items-center justify-between mb-2 gap-2">
                    <span class="text-sm font-medium text-gray-700 truncate">
                        ${statusIcon(it.status)}
                        <span class="ml-2">${escapeHtml(it.name)}</span>
                    </span>
                    <span class="text-xs text-gray-400 shrink-0">
                        ${escapeHtml(it.message || '')} · ${pct}%
                    </span>
                </div>
                <div class="w-full bg-gray-100 rounded-full h-2 overflow-hidden">
                    <div class="${barColor} h-full rounded-full transition-all"
                         style="width:${Math.max(2, pct)}%"></div>
                </div>
                ${(active || uploadingNow) ? `
                <div class="mt-2 flex justify-end">
                    <button type="button" class="bp-cancel text-xs text-red-500 hover:text-red-700"
                            data-index="${i}">
                        <i class="fas fa-times mr-1"></i>取消此视频
                    </button>
                </div>` : ''}
            </div>`;
        }).join('');
        updateBatchSummary();
    }

    function updateBatchSummary() {
        const done = batchItems.filter((it) => TERMINAL.includes(it.status)).length;
        const completed = batchItems.filter((it) => it.status === 'completed').length;
        const failed = batchItems.filter((it) => it.status === 'failed').length;
        const uploading = batchItems.some((it) => it.status === 'uploading');
        els.batchProcessingSummary.textContent =
            `共 ${batchItems.length} 个视频 · 已结束 ${done}（成功 ${completed}，失败 ${failed}）`
            + (uploading ? ' · 正在依次上传，上传后服务器自动排队处理（最多 3 个并行）' : '');
    }

    // Per-row cancel (delegated).
    els.batchProcessingList.addEventListener('click', (e) => {
        const btn = e.target.closest('.bp-cancel');
        if (!btn) return;
        cancelBatchItem(parseInt(btn.dataset.index, 10));
    });
    async function cancelBatchItem(i) {
        const it = batchItems[i];
        if (it.status === 'uploading' && batchXhr && batchXhr.readyState !== 4) {
            batchXhr.abort();
        }
        if (it.taskId && !TERMINAL.includes(it.status)) {
            try {
                await apiFetch(`/api/task/${it.taskId}/cancel`, {method: 'POST'});
            } catch (_) { /* shown already */ }
        }
    }

    // Cancel everything.
    els.batchCancelBtn.addEventListener('click', async () => {
        if (!await confirmAction('确定取消全部任务吗？未上传的将停止，已提交的会请求取消，已完成的不受影响。')) return;
        batchCancelled = true;
        if (batchXhr && batchXhr.readyState !== 4) batchXhr.abort();
        batchItems.forEach((it) => {
            if (!it.taskId && (it.status === 'pending' || it.status === 'uploading')) {
                it.status = 'cancelled';
                it.message = '已取消';
            }
            if (it.taskId && !TERMINAL.includes(it.status)) {
                apiFetch(`/api/task/${it.taskId}/cancel`, {method: 'POST'}).catch(() => {});
            }
        });
        renderBatchProcessing();
    });

    function showBatchResult() {
        const completed = batchItems.filter((it) => it.status === 'completed');
        const failed = batchItems.filter((it) => it.status === 'failed');
        const cancelled = batchItems.filter((it) => it.status === 'cancelled');
        const totalFrames = completed.reduce(
            (s, it) => s + (it.result ? it.result.frames.count : 0), 0);
        const concs = batchItems
            .map((it) => it.concentration)
            .filter((c) => c !== null && c !== undefined)
            .sort((a, b) => a - b);
        els.batchResultSummary.textContent =
            `共 ${batchItems.length} 个视频：成功 ${completed.length}，失败 ${failed.length}，取消 ${cancelled.length}；共提取 ${totalFrames} 张图片`
            + (concs.length ? `；识别到浓度 ${concs.join(' / ')}` : '');
        if (els.batchNameLabel) {
            els.batchNameLabel.textContent = currentBatch ? currentBatch.name : '';
        }
        els.batchResultList.innerHTML = batchItems.map((it, i) => resultRow(it, i)).join('');
        els.batchDownloadAllBtn.classList.toggle('hidden', completed.length === 0);
        // Batch-level follow-ups: the history page keeps this batch as ONE
        // row, and the detect page can sort it into a concentration gradient.
        const hasBatch = !!(currentBatch && currentBatch.id && completed.length);
        if (els.batchHistoryBtn) {
            els.batchHistoryBtn.classList.toggle('hidden', !hasBatch);
            els.batchHistoryBtn.href = hasBatch
                ? `/history?batch=${encodeURIComponent(currentBatch.id)}` : '#';
        }
        if (els.batchGradientBtn) {
            els.batchGradientBtn.classList.toggle('hidden', !hasBatch);
            els.batchGradientBtn.href = hasBatch
                ? `/detect?gradient=${encodeURIComponent(currentBatch.id)}` : '#';
        }
        localStorage.removeItem(BATCH_TASKS_KEY);
        showSection('batchResult');
        window.scrollTo({top: 0});
        if (completed.length) Toast.success(`批量处理结束，共提取 ${totalFrames} 帧`);
    }

    function resultRow(it, i) {
        const concChip = (it.concentration !== null && it.concentration !== undefined)
            ? `<span class="fe-badge violet ml-2" title="从文件名解析出的浓度，可在梯度图中修改">浓度 ${it.concentration}</span>`
            : `<span class="fe-badge gray ml-2" title="文件名里没有数字，可稍后手动填写">浓度未识别</span>`;
        if (it.status === 'completed') {
            const r = it.result;
            const warn = (r.warnings && r.warnings.length)
                ? `<p class="text-xs text-amber-600 mt-2">
                       <i class="fas fa-bell mr-1"></i>${escapeHtml(r.warnings[0])}
                   </p>` : '';
            return `
            <div class="border border-gray-200 rounded-xl p-4">
                <div class="flex items-center justify-between gap-2">
                    <span class="text-sm font-medium text-gray-700 truncate">
                        <i class="fas fa-check-circle text-green-500"></i>
                        <span class="ml-2">${escapeHtml(it.name)}</span>
                        ${concChip}
                    </span>
                    <span class="text-xs text-gray-400 shrink-0">
                        ${r.frames.count} 张 · ${r.archive.size_mb} MB
                    </span>
                </div>
                ${warn}
                <div class="grid grid-cols-2 gap-2 mt-3">
                    <button type="button" class="br-view border border-gray-300 hover:bg-gray-50
                            text-gray-700 py-2 rounded-lg text-sm flex items-center justify-center"
                            data-index="${i}">
                        <i class="fas fa-images mr-1"></i>查看帧
                    </button>
                    <a href="${apiUrl(`/api/task/${it.taskId}/download`)}"
                       class="bg-primary-500 hover:bg-primary-600 text-white py-2 rounded-lg
                              text-sm flex items-center justify-center">
                        <i class="fas fa-download mr-1"></i>下载 ZIP
                    </a>
                </div>
            </div>`;
        }
        if (it.status === 'cancelled') {
            return `
            <div class="border border-gray-200 rounded-xl p-4 flex items-center justify-between gap-2">
                <span class="text-sm text-gray-500 truncate">
                    <i class="fas fa-ban text-gray-400"></i>
                    <span class="ml-2">${escapeHtml(it.name)}</span>
                </span>
                <span class="text-xs text-gray-400 shrink-0">已取消</span>
            </div>`;
        }
        return `
        <div class="border border-red-200 rounded-xl p-4">
            <div class="flex items-center justify-between gap-2">
                <span class="text-sm font-medium text-red-600 truncate">
                    <i class="fas fa-times-circle text-red-500"></i>
                    <span class="ml-2">${escapeHtml(it.name)}</span>
                </span>
                <span class="text-xs text-red-400 shrink-0">失败</span>
            </div>
            <p class="text-xs text-red-500 mt-2">${escapeHtml(it.error || '处理失败')}</p>
        </div>`;
    }

    // "View frames" from a batch row (delegated).
    els.batchResultList.addEventListener('click', (e) => {
        const btn = e.target.closest('.br-view');
        if (!btn) return;
        const it = batchItems[parseInt(btn.dataset.index, 10)];
        if (it && it.taskId) openGallery(it.taskId);
    });

    // ---- One-click download: background ZIP job with progress --------
    // Repeat clicks cannot create duplicate zips: the button is disabled
    // while a job is live, and the server also dedupes by task id set.
    let packJobId = null;
    let packPollTimer = null;

    function packBusy(on) {
        els.batchDownloadAllBtn.disabled = on;
        els.batchFlat.disabled = on;
    }

    function renderPackProgress(st) {
        els.batchPackMessage.textContent = st.message || '正在打包...';
        const pct = st.percent || 0;
        els.batchPackPercent.textContent = Math.round(pct) + '%';
        els.batchPackBar.style.width = pct + '%';
    }

    async function pollPack(jobId) {
        for (;;) {
            let st;
            try {
                st = await apiFetch('/api/batch/pack/' + jobId);
            } catch (err) {
                els.batchPackProgress.classList.add('hidden');
                packBusy(false);
                Toast.error('打包状态查询失败：' + (err.message || err));
                return;
            }
            renderPackProgress(st);
            if (st.status === 'done') {
                clearInterval(packPollTimer);
                packPollTimer = null;
                els.batchPackPercent.textContent = '100%';
                const a = document.createElement('a');
                a.href = apiUrl(st.download_url);
                a.rel = 'noopener';
                document.body.appendChild(a);
                a.click();
                a.remove();
                Toast.success(st.message || '打包完成，已开始下载');
                setTimeout(() => {
                    els.batchPackProgress.classList.add('hidden');
                    packBusy(false);
                }, 1500);
                return;
            }
            if (st.status === 'error' || st.status === 'cancelled') {
                clearInterval(packPollTimer);
                packPollTimer = null;
                els.batchPackProgress.classList.add('hidden');
                packBusy(false);
                Toast.error(st.error || '打包失败');
                return;
            }
            await new Promise((r) => setTimeout(r, 600));
        }
    }

    async function startPack(ids) {
        packBusy(true);
        els.batchPackProgress.classList.remove('hidden');
        els.batchPackBar.style.width = '0%';
        els.batchPackPercent.textContent = '0%';
        els.batchPackMessage.textContent = '正在提交打包任务...';
        const flat = els.batchFlat.checked ? '1' : '0';
        const cropClassify = els.batchCropClassify.checked ? '1' : '0';
        try {
            const r = await apiFetch('/api/batch/pack?task_ids=' + ids.join(',')
                + '&flat=' + flat + '&crop_classify=' + cropClassify, { method: 'GET' });
            packJobId = r.job_id;
            renderPackProgress({ percent: 0, message: '开始打包...' });
            if (packPollTimer) clearInterval(packPollTimer);
            packPollTimer = setInterval(() => pollPack(packJobId), 400);
        } catch (err) {
            els.batchPackProgress.classList.add('hidden');
            packBusy(false);
            Toast.error('打包失败：' + (err.message || err));
        }
    }

    els.batchDownloadAllBtn.addEventListener('click', () => {
        if (packJobId && packPollTimer) {
            Toast.info('正在打包中，请稍候（不会重复生成压缩包）');
            return;
        }
        const ids = batchItems
            .filter((it) => it.status === 'completed' && it.taskId)
            .map((it) => it.taskId);
        if (!ids.length) {
            Toast.error('没有可下载的成功任务');
            return;
        }
        startPack(ids);
    });

    function persistBatch() {
        const rows = batchItems
            .filter((it) => it.taskId)
            .map((it) => ({taskId: it.taskId, name: it.name,
                           concentration: it.concentration ?? null}));
        if (rows.length) {
            localStorage.setItem(BATCH_TASKS_KEY, JSON.stringify({
                batchId: currentBatch ? currentBatch.id : null,
                batchName: currentBatch ? currentBatch.name : '',
                rows,
            }));
        } else localStorage.removeItem(BATCH_TASKS_KEY);
    }

    async function resumeBatch(stored) {
        // Backwards compatible: older builds stored a bare array of rows.
        const rows = Array.isArray(stored) ? stored : (stored.rows || []);
        currentBatch = {
            id: (stored && stored.batchId) || makeBatchId(),
            name: (stored && stored.batchName) || defaultBatchName(
                rows.map((r) => ({name: r.name}))),
            size: rows.length,
        };
        showSection('batchProcessing');
        batchItems = rows.map((r, i) => ({
            file: null, name: r.name, taskId: r.taskId,
            status: 'pending', progress: 0, message: '恢复中...',
            error: null, result: null,
            batchIndex: i + 1,
            concentration: r.concentration ?? parseConcentration(r.name),
        }));
        await Promise.all(batchItems.map(async (it) => {
            try {
                const task = await apiFetch(`/api/task/${it.taskId}`);
                it.status = task.status;
                it.progress = task.progress;
                it.message = task.message || '';
                if (task.status === 'completed') it.result = task.result;
                if (task.status === 'failed') it.error = task.error || '处理失败';
                if (task.concentration !== undefined) {
                    it.concentration = task.concentration;
                }
            } catch (_) {
                it.status = 'failed';
                it.error = '任务不可用（可能已被删除）';
                it.message = '任务不可用';
            }
        }));
        const allDone = batchItems.every((it) => TERMINAL.includes(it.status));
        renderBatchProcessing();
        if (allDone) showBatchResult();
        else startBatchPolling();
    }

    // =================================================================
    // Shared: sections, reset, gallery, resume
    // =================================================================
    function showError(message) {
        els.errorMessage.textContent = message;
        showSection('error');
    }
    function showSection(name) {
        ['uploadSection', 'processingSection', 'resultSection', 'errorSection',
         'batchProcessingSection', 'batchResultSection']
            .forEach((k) => els[k].classList.add('hidden'));
        ({
            upload: els.uploadSection, processing: els.processingSection,
            result: els.resultSection, error: els.errorSection,
            batchProcessing: els.batchProcessingSection,
            batchResult: els.batchResultSection,
        })[name].classList.remove('hidden');
    }

    function resetUI() {
        selectedFiles = [];
        selectedFile = null;
        currentTaskId = null;
        batchItems = [];
        batchCancelled = false;
        if (packPollTimer) { clearInterval(packPollTimer); packPollTimer = null; }
        packJobId = null;
        if (els.batchPackProgress) els.batchPackProgress.classList.add('hidden');
        packBusy(false);
        localStorage.removeItem(ACTIVE_TASK_KEY);
        localStorage.removeItem(BATCH_TASKS_KEY);
        stopPolling();
        stopBatchPolling();
        els.videoInput.value = '';
        els.fileSelected.classList.add('hidden');
        els.uploadEmpty.classList.remove('hidden');
        els.settingsPanel.classList.add('hidden');
        els.frameEstimate.classList.add('hidden');
        els.multiFileInfo.classList.add('hidden');
        els.singleFileInfo.classList.remove('hidden');
        els.cropStatsSection.classList.add('hidden');
        els.cropsGalleryBtn.classList.add('hidden');
        els.reprocessBtn.classList.add('hidden');
        els.frameCountSlider.value = 20;
        els.frameCountInput.value = 20;
        setStartLabel(false);
        showSection('upload');
    }
    els.newExtractionBtn.addEventListener('click', resetUI);
    els.retryBtn.addEventListener('click', resetUI);
    els.batchNewBtn.addEventListener('click', resetUI);

    // ---- gallery (works for any task id) ----
    els.viewFramesBtn.addEventListener('click', () => {
        if (currentResult) openGallery(currentResult.task_id);
    });
    els.closeGalleryBtn.addEventListener('click', () => els.galleryModal.classList.add('hidden'));
    els.galleryModal.addEventListener('click', (e) => {
        if (e.target === els.galleryModal) els.galleryModal.classList.add('hidden');
    });
    async function openGallery(taskId) {
        els.galleryGrid.className = '';
        els.galleryGrid.innerHTML =
            '<div class="text-center py-8"><div class="spinner w-8 h-8 mx-auto mb-2"></div>加载中...</div>';
        els.galleryModal.classList.remove('hidden');
        els.galleryContent.scrollTop = 0;
        try {
            const data = await apiFetch(`/api/task/${taskId}/frames`);
            els.galleryTitle.textContent = `提取的帧预览（共 ${data.count} 张）`;
            els.galleryCount.textContent = data.count;
            const files = data.files || [];
            const ts = data.timestamps || [];
            const srcOf = (name) => apiUrl(`/api/task/${taskId}/frame/${encodeURIComponent(name)}`);
            const lbItems = files.map((name, i) => ({
                src: srcOf(name), title: name,
                meta: `#${i + 1} · ${formatDuration(ts[i])}`,
                download: srcOf(name), filename: name,
            }));
            // 分页渲染：几百帧也不会在弹窗里堆成一长条
            mountGallery(els.galleryGrid, files, (name, i) => `
                <div class="relative group rounded-lg overflow-hidden bg-neutral-900 aspect-video cursor-zoom-in"
                     data-frame-lb="${i}" title="${escapeHtml(name)}">
                    <img src="${srcOf(name)}" class="w-full h-full object-contain" loading="lazy" alt="frame">
                    <div class="absolute inset-x-0 bottom-0 bg-gradient-to-t from-black/70 to-transparent px-2 py-1 flex items-center justify-between">
                        <span class="text-white text-xs">#${i + 1}</span>
                        <span class="text-white text-xs">${formatDuration(ts[i])}</span>
                    </div>
                    <div class="absolute inset-0 bg-black bg-opacity-0 group-hover:bg-opacity-30 flex items-center justify-center">
                        <i class="fas fa-search-plus text-white opacity-0 group-hover:opacity-100 text-xl"></i>
                    </div>
                </div>`, 24, 5);
            els.galleryGrid.addEventListener('click', (e) => {
                const cell = e.target.closest('[data-frame-lb]');
                if (!cell) return;
                Lightbox.open(lbItems, Number(cell.dataset.frameLb));
            });
        } catch (_) {
            els.galleryGrid.className = '';
            els.galleryGrid.innerHTML =
                '<div class="text-center py-8 text-red-500">加载失败</div>';
        }
    }
    document.addEventListener('keydown', (e) => {
        if (e.key === 'Escape') els.galleryModal.classList.add('hidden');
    });

    // ---- crops gallery + online re-detect / reprocess ----
    els.cropsGalleryBtn.addEventListener('click', () => {
        if (currentResult) openCropsGallery(currentResult.task_id);
    });
    els.closeCropsGalleryBtn.addEventListener('click',
        () => els.cropsGalleryModal.classList.add('hidden'));
    els.cropsGalleryModal.addEventListener('click', (e) => {
        if (e.target === els.cropsGalleryModal) els.cropsGalleryModal.classList.add('hidden');
    });

    async function openCropsGallery(taskId) {
        els.cropsGalleryGrid.innerHTML =
            '<div class="col-span-full text-center py-8"><div class="spinner w-8 h-8 mx-auto mb-2"></div>加载中...</div>';
        els.cropsGalleryModal.classList.remove('hidden');
        els.cropsGalleryContent.scrollTop = 0;
        try {
            const data = await apiFetch(`/api/task/${taskId}/crops`);
            els.cropsGalleryGrid.innerHTML = '';
            els.cropsGalleryTitle.textContent =
                `裁剪图预览（共 ${data.count} 张${data.model ? ' · ' + data.model : ''}）`;
            els.cropsGalleryCount.textContent = data.count;
            const files = data.files || [];
            if (!files.length) {
                els.cropsGalleryGrid.innerHTML =
                    '<div class="col-span-full text-center py-8 text-gray-500">没有裁剪图（未检出目标区域）</div>';
                return;
            }
            files.forEach((name) => {
                const src = apiUrl(`/api/task/${taskId}/crop-file/`
                    + name.split('/').map(encodeURIComponent).join('/'));
                const div = document.createElement('div');
                div.className = 'relative group rounded-lg overflow-hidden bg-neutral-900 cursor-zoom-in';
                div.title = name;
                div.innerHTML = `
                    <img src="${src}" class="w-full h-auto object-contain" loading="lazy" alt="crop">
                    <div class="absolute inset-x-0 bottom-0 bg-gradient-to-t from-black/70 to-transparent px-2 py-1">
                        <span class="text-white text-xs">${escapeHtml(name)}</span>
                    </div>`;
                div.addEventListener('click', () => window.open(src, '_blank'));
                els.cropsGalleryGrid.appendChild(div);
            });
        } catch (_) {
            els.cropsGalleryGrid.innerHTML =
                '<div class="col-span-full text-center py-8 text-red-500">加载失败</div>';
        }
    }

    let reprocessTaskId = null;
    els.reprocessBtn.addEventListener('click', async () => {
        if (!currentResult) return;
        reprocessTaskId = currentResult.task_id;
        els.reprocessResult.classList.add('hidden');
        els.reprocessProgress.classList.add('hidden');
        els.reprocessPreview.innerHTML = '';
        els.reprocessModal.classList.remove('hidden');
        try {
            await syncModelPanel(els.reprocessModel, els.reprocessClasses, true);
        } catch (_) { Toast.error('加载模型列表失败'); }
    });
    els.closeReprocessBtn.addEventListener('click',
        () => els.reprocessModal.classList.add('hidden'));
    els.reprocessModal.addEventListener('click', (e) => {
        if (e.target === els.reprocessModal) els.reprocessModal.classList.add('hidden');
    });
    els.reprocessModel.addEventListener('change', () => {
        if (modelsCache) renderClassChecks(els.reprocessClasses,
            modelById(modelsCache, els.reprocessModel.value));
    });
    els.reprocessRunBtn.addEventListener('click', async () => {
        if (!reprocessTaskId) return;
        els.reprocessRunBtn.disabled = true;
        els.reprocessProgress.classList.remove('hidden');
        els.reprocessResult.classList.add('hidden');
        els.reprocessStatus.textContent = '正在识别并裁剪...';
        try {
            const body = {
                model_id: els.reprocessModel.value || '',
                classes: selectedClasses(els.reprocessClasses).join(','),
                mode: els.reprocessMode.value,
                margin: toNumber(els.reprocessMargin.value, 0),
                conf: parseFloat(els.reprocessConf.value) || 0.35,
                annotate: els.reprocessAnnotate.checked,
                enhance: els.reprocessEnhance.checked,
                rotate: els.reprocessRotate ? els.reprocessRotate.value : 'auto',
                max_frames: parseInt(els.reprocessMaxFrames.value, 10) || 100,
            };
            const r = await apiFetch(
                `/api/task/${reprocessTaskId}/reprocess-crop`,
                { method: 'POST', body: JSON.stringify(body) });
            renderReprocessResult(r);
        } catch (err) {
            els.reprocessStatus.textContent = '识别失败：' + (err.message || err);
            els.reprocessProgress.classList.remove('hidden');
        } finally {
            els.reprocessRunBtn.disabled = false;
        }
    });

    function renderReprocessResult(r) {
        const st = r.stats || {};
        const pc = st.per_class || {};
        els.reprocessProgress.classList.add('hidden');
        els.reprocessResult.classList.remove('hidden');
        els.reprocessStats.innerHTML = `
            <div class="flex items-center justify-between flex-wrap gap-2">
                <span>处理帧 <b>${st.frames_processed}</b> · 检出率 <b>${((st.detection_rate || 0) * 100).toFixed(1)}%</b></span>
                <span>裁剪 <b>${st.total_crops}</b> 张 · 平均置信度 <b>${st.conf ? st.conf.mean.toFixed(3) : '--'}</b></span>
            </div>
            <div class="text-xs mt-1">各类别：${Object.entries(pc).map(([k, v]) => `${k} ${v.count} 张`).join('；') || '--'}</div>`;
        els.reprocessDownload.href = apiUrl(r.download_url);
        els.reprocessPreview.innerHTML = '';
        (r.crop_files || []).slice(0, 8).forEach((name) => {
            const src = apiUrl(`${r.media_prefix}/crops/`
                + name.split('/').map(encodeURIComponent).join('/'));
            const img = document.createElement('img');
            img.src = src;
            img.className = 'w-full h-auto rounded-lg border border-emerald-200 cursor-pointer';
            img.title = name;
            img.loading = 'lazy';
            img.addEventListener('click', () => window.open(src, '_blank'));
            els.reprocessPreview.appendChild(img);
        });
        Toast.success(`识别完成，导出 ${st.total_crops || 0} 张裁剪图`);
    }

    // ---- resume after page refresh (batch takes precedence) ----
    let batchStored = null;
    try {
        batchStored = JSON.parse(localStorage.getItem(BATCH_TASKS_KEY) || 'null');
    } catch (_) { batchStored = null; }
    if (batchStored && (Array.isArray(batchStored)
            ? batchStored.length
            : (batchStored.rows || []).length)) {
        resumeBatch(batchStored);
    } else if (currentTaskId) {
        apiFetch(`/api/task/${currentTaskId}`).then((task) => {
            if (task.status === 'completed') { currentTaskId = task.task_id; showResult(task); }
            else if (task.status === 'failed') { showError(task.error || '处理失败'); }
            else if (task.status === 'cancelled') { localStorage.removeItem(ACTIVE_TASK_KEY); }
            else { showSection('processing'); renderProgress(task); startPolling(); }
        }).catch(() => { currentTaskId = null; localStorage.removeItem(ACTIVE_TASK_KEY); });
    }
});
