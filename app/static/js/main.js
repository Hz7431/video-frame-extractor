/**
 * Main page: XHR upload with real progress, resumable polling, warnings.
 */
const ACTIVE_TASK_KEY = 'vfe.activeTask';

document.addEventListener('DOMContentLoaded', () => {
    const $ = (id) => document.getElementById(id);
    const els = {
        uploadZone: $('upload-zone'), videoInput: $('video-input'),
        uploadEmpty: $('upload-empty'), fileSelected: $('file-selected'),
        selectFileBtn: $('select-file-btn'), changeFileBtn: $('change-file-btn'),
        settingsPanel: $('settings-panel'), selectedFilename: $('selected-filename'),
        selectedFilesize: $('selected-filesize'),
        frameCountSlider: $('frame-count-slider'), frameCountInput: $('frame-count-input'),
        frameEstimate: $('frame-estimate'),
        smartSelection: $('smart-selection'), startBtn: $('start-processing-btn'),
        cancelBtn: $('cancel-processing-btn'),
        uploadSection: $('upload-section'), processingSection: $('processing-section'),
        resultSection: $('result-section'), errorSection: $('error-section'),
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

    let selectedFile = null;
    let currentTaskId = localStorage.getItem(ACTIVE_TASK_KEY);
    let pollTimer = null;
    let currentResult = null;
    let xhr = null;

    // ---- frame count sync ----
    els.frameCountSlider.addEventListener('input', () => {
        els.frameCountInput.value = els.frameCountSlider.value;
    });
    els.frameCountInput.addEventListener('input', () => {
        let v = parseInt(els.frameCountInput.value) || 20;
        v = Math.max(1, Math.min(
            parseInt(els.frameCountInput.max, 10) || HARD_MAX_FRAMES, v));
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
        if (e.target.files.length) handleFile(e.target.files[0]);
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
                    const f = e.dataTransfer.files[0];
                    if (f.type.startsWith('video/')) handleFile(f);
                    else Toast.error('请上传视频文件');
                }
            }
        });
    });

    function handleFile(file) {
        const allowed = ['mp4', 'avi', 'mov', 'mkv', 'webm', 'flv', 'wmv'];
        const ext = file.name.split('.').pop().toLowerCase();
        if (!allowed.includes(ext) && !file.type.startsWith('video/')) {
            Toast.error('不支持的文件格式');
            return;
        }
        if (file.size > 500 * 1024 * 1024) {
            Toast.error('文件大小不能超过 500MB');
            return;
        }
        selectedFile = file;
        els.selectedFilename.textContent = file.name;
        els.selectedFilesize.textContent = formatFileSize(file.size);
        els.uploadEmpty.classList.add('hidden');
        els.fileSelected.classList.remove('hidden');
        els.settingsPanel.classList.remove('hidden');
        // Estimate the maximum useful frame count from the video duration.
        probeVideoDuration(file).then(applyFrameEstimate);
    }

    // ---- duration-based frame count estimate (browser-side metadata) ----
    const HARD_MAX_FRAMES = 500;   // mirrors Settings.max_frames
    const MAX_FRAMES_PER_SECOND = 1; // adjacent frames within a second are near-duplicates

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
            els.frameCountSlider.min = 5;
            els.frameCountSlider.max = 100;
            els.frameCountInput.max = HARD_MAX_FRAMES;
            return;
        }
        const est = Math.max(1, Math.min(
            HARD_MAX_FRAMES, Math.floor(duration * MAX_FRAMES_PER_SECOND)));
        els.frameCountSlider.min = 1;
        els.frameCountSlider.max = est;
        els.frameCountInput.max = est;
        // Clamp the current choice if it exceeds what the duration allows.
        if (parseInt(els.frameCountInput.value, 10) > est) {
            els.frameCountInput.value = est;
            els.frameCountSlider.value = est;
        }
        span.textContent = `视频时长约 ${formatDuration(duration)}，按每秒最多 1 张估算，最多可生成 ${est} 张`;
        els.frameEstimate.classList.remove('hidden');
    }

    // ---- upload via XHR (real progress) ----
    els.startBtn.addEventListener('click', () => {
        if (!selectedFile) return;
        showSection('processing');
        resetProgress();
        els.uploadProgress.classList.remove('hidden');

        const form = new FormData();
        form.append('video', selectedFile);
        const maxAllowed = parseInt(els.frameCountInput.max, 10) || HARD_MAX_FRAMES;
        const frameCount = Math.max(1, Math.min(
            maxAllowed, parseInt(els.frameCountInput.value, 10) || 20));
        els.frameCountInput.value = frameCount;
        form.append('frame_count', frameCount);
        form.append('smart_selection', els.smartSelection.checked ? 'true' : 'false');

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
    });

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

    // ---- polling with backoff ----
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

    // ---- result / error sections ----
    function showResult(task) {
        currentResult = task;
        const r = task.result;
        els.resultSummary.textContent =
            `已从 ${task.video_filename} 提取 ${r.frames.count} 张图片`;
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
    function showError(message) {
        els.errorMessage.textContent = message;
        showSection('error');
    }
    function showSection(name) {
        ['uploadSection', 'processingSection', 'resultSection', 'errorSection']
            .forEach((k) => els[k].classList.add('hidden'));
        ({
            upload: els.uploadSection, processing: els.processingSection,
            result: els.resultSection, error: els.errorSection,
        })[name].classList.remove('hidden');
    }

    els.newExtractionBtn.addEventListener('click', resetUI);
    els.retryBtn.addEventListener('click', resetUI);
    function resetUI() {
        selectedFile = null;
        currentTaskId = null;
        localStorage.removeItem(ACTIVE_TASK_KEY);
        stopPolling();
        els.videoInput.value = '';
        els.fileSelected.classList.add('hidden');
        els.uploadEmpty.classList.remove('hidden');
        els.settingsPanel.classList.add('hidden');
        els.frameEstimate.classList.add('hidden');
        els.frameCountSlider.min = 5;
        els.frameCountSlider.max = 100;
        els.frameCountInput.max = HARD_MAX_FRAMES;
        els.frameCountSlider.value = 20;
        els.frameCountInput.value = 20;
        showSection('upload');
    }

    // ---- gallery ----
    els.viewFramesBtn.addEventListener('click', openGallery);
    els.closeGalleryBtn.addEventListener('click', () => els.galleryModal.classList.add('hidden'));
    els.galleryModal.addEventListener('click', (e) => {
        if (e.target === els.galleryModal) els.galleryModal.classList.add('hidden');
    });
    async function openGallery() {
        if (!currentResult) return;
        els.galleryGrid.innerHTML =
            '<div class="col-span-full text-center py-8"><div class="spinner w-8 h-8 mx-auto mb-2"></div>加载中...</div>';
        els.galleryModal.classList.remove('hidden');
        els.galleryContent.scrollTop = 0;
        try {
            const data = await apiFetch(`/api/task/${currentResult.task_id}/frames`);
            els.galleryGrid.innerHTML = '';
            els.galleryTitle.textContent = `提取的帧预览（共 ${data.count} 张）`;
            els.galleryCount.textContent = data.count;
            data.files.forEach((name, i) => {
                const src = apiUrl(`/api/task/${currentResult.task_id}/frame/${encodeURIComponent(name)}`);
                const div = document.createElement('div');
                div.className = 'relative group rounded-lg overflow-hidden bg-neutral-900 aspect-video cursor-zoom-in';
                div.title = name;
                div.innerHTML = `
                    <img src="${src}" class="w-full h-full object-contain" loading="lazy" alt="frame">
                    <div class="absolute inset-x-0 bottom-0 bg-gradient-to-t from-black/70 to-transparent px-2 py-1 flex items-center justify-between">
                        <span class="text-white text-xs">#${i + 1}</span>
                        <span class="text-white text-xs">${formatDuration(data.timestamps[i])}</span>
                    </div>
                    <div class="absolute inset-0 bg-black bg-opacity-0 group-hover:bg-opacity-30 flex items-center justify-center">
                        <i class="fas fa-search-plus text-white opacity-0 group-hover:opacity-100 text-xl"></i>
                    </div>`;
                div.addEventListener('click', () => window.open(src, '_blank'));
                els.galleryGrid.appendChild(div);
            });
        } catch (_) {
            els.galleryGrid.innerHTML =
                '<div class="col-span-full text-center py-8 text-red-500">加载失败</div>';
        }
    }
    document.addEventListener('keydown', (e) => {
        if (e.key === 'Escape') els.galleryModal.classList.add('hidden');
    });

    // ---- resume after page refresh ----
    if (currentTaskId) {
        apiFetch(`/api/task/${currentTaskId}`).then((task) => {
            if (task.status === 'completed') { currentTaskId = task.task_id; showResult(task); }
            else if (task.status === 'failed') { showError(task.error || '处理失败'); }
            else if (task.status === 'cancelled') { localStorage.removeItem(ACTIVE_TASK_KEY); }
            else { showSection('processing'); renderProgress(task); startPolling(); }
        }).catch(() => { currentTaskId = null; localStorage.removeItem(ACTIVE_TASK_KEY); });
    }
});
