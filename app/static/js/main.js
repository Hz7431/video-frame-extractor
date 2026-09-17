/**
 * Main page JavaScript - Upload and processing functionality
 */

document.addEventListener('DOMContentLoaded', () => {
    // DOM Elements
    const uploadZone = document.getElementById('upload-zone');
    const videoInput = document.getElementById('video-input');
    const uploadEmpty = document.getElementById('upload-empty');
    const fileSelected = document.getElementById('file-selected');
    const selectFileBtn = document.getElementById('select-file-btn');
    const changeFileBtn = document.getElementById('change-file-btn');
    const settingsPanel = document.getElementById('settings-panel');
    const selectedFilename = document.getElementById('selected-filename');
    const selectedFilesize = document.getElementById('selected-filesize');
    const frameCountSlider = document.getElementById('frame-count-slider');
    const frameCountInput = document.getElementById('frame-count-input');
    const smartSelection = document.getElementById('smart-selection');
    const startProcessingBtn = document.getElementById('start-processing-btn');
    const cancelProcessingBtn = document.getElementById('cancel-processing-btn');

    const uploadSection = document.getElementById('upload-section');
    const processingSection = document.getElementById('processing-section');
    const resultSection = document.getElementById('result-section');
    const errorSection = document.getElementById('error-section');

    const progressBar = document.getElementById('progress-bar');
    const progressPercent = document.getElementById('progress-percent');
    const progressEta = document.getElementById('progress-eta');
    const processingTitle = document.getElementById('processing-title');
    const processingStatus = document.getElementById('processing-status');
    const framesExtracted = document.getElementById('frames-extracted');
    const videoInfo = document.getElementById('video-info');

    const errorMessage = document.getElementById('error-message');
    const retryBtn = document.getElementById('retry-btn');

    const newExtractionBtn = document.getElementById('new-extraction-btn');
    const downloadBtn = document.getElementById('download-btn');
    const viewFramesBtn = document.getElementById('view-frames-btn');
    const resultThumbnail = document.getElementById('result-thumbnail');
    const resultSummary = document.getElementById('result-summary');

    const galleryModal = document.getElementById('gallery-modal');
    const closeGalleryBtn = document.getElementById('close-gallery-btn');
    const galleryGrid = document.getElementById('gallery-grid');

    // State
    let selectedFile = null;
    let currentTaskId = null;
    let pollInterval = null;
    let currentTaskResult = null;

    // Sync slider and number input
    frameCountSlider.addEventListener('input', () => {
        frameCountInput.value = frameCountSlider.value;
    });
    frameCountInput.addEventListener('input', () => {
        let val = parseInt(frameCountInput.value) || 20;
        val = Math.max(1, Math.min(500, val));
        frameCountSlider.value = Math.min(100, val);
    });

    // File selection
    selectFileBtn.addEventListener('click', () => videoInput.click());
    uploadZone.addEventListener('click', (e) => {
        if (e.target === uploadZone || uploadZone.contains(e.target) && !fileSelected.classList.contains('hidden')) {
            if (fileSelected.classList.contains('hidden')) {
                videoInput.click();
            }
        }
    });
    changeFileBtn.addEventListener('click', (e) => {
        e.stopPropagation();
        videoInput.click();
    });

    videoInput.addEventListener('change', (e) => {
        if (e.target.files && e.target.files.length > 0) {
            handleFileSelect(e.target.files[0]);
        }
    });

    // Drag and drop
    ['dragenter', 'dragover', 'dragleave', 'drop'].forEach(event => {
        uploadZone.addEventListener(event, preventDefaults, false);
    });

    function preventDefaults(e) {
        e.preventDefault();
        e.stopPropagation();
    }

    ['dragenter', 'dragover'].forEach(event => {
        uploadZone.addEventListener(event, () => uploadZone.classList.add('drag-over'));
    });

    ['dragleave', 'drop'].forEach(event => {
        uploadZone.addEventListener(event, () => uploadZone.classList.remove('drag-over'));
    });

    uploadZone.addEventListener('drop', (e) => {
        const dt = e.dataTransfer;
        if (dt.files && dt.files.length > 0) {
            const file = dt.files[0];
            if (file.type.startsWith('video/')) {
                handleFileSelect(file);
            } else {
                Toast.error('请上传视频文件');
            }
        }
    });

    function handleFileSelect(file) {
        // Validate file type
        const allowedExtensions = ['mp4', 'avi', 'mov', 'mkv', 'webm', 'flv', 'wmv'];
        const ext = file.name.split('.').pop().toLowerCase();
        if (!allowedExtensions.includes(ext) && !file.type.startsWith('video/')) {
            Toast.error(`不支持的文件格式，支持: ${allowedExtensions.join(', ')}`);
            return;
        }

        // Validate size (500MB)
        if (file.size > 500 * 1024 * 1024) {
            Toast.error('文件大小不能超过 500MB');
            return;
        }

        selectedFile = file;
        selectedFilename.textContent = file.name;
        selectedFilesize.textContent = formatFileSize(file.size);
        uploadEmpty.classList.add('hidden');
        fileSelected.classList.remove('hidden');
        settingsPanel.classList.remove('hidden');
    }

    // Start processing
    startProcessingBtn.addEventListener('click', startProcessing);

    async function startProcessing() {
        if (!selectedFile) return;

        const formData = new FormData();
        formData.append('video', selectedFile);
        formData.append('frame_count', frameCountInput.value);
        formData.append('smart_selection', smartSelection.checked ? 'true' : 'false');

        // Show processing UI
        showSection('processing');
        resetProgress();

        try {
            startProcessingBtn.disabled = true;
            const response = await fetch('/api/upload', {
                method: 'POST',
                body: formData
            });

            const data = await response.json();

            if (!response.ok) {
                throw new Error(data.error || '上传失败');
            }

            currentTaskId = data.task_id;
            startPolling();

        } catch (error) {
            showError(error.message);
        } finally {
            startProcessingBtn.disabled = false;
        }
    }

    // Cancel processing
    cancelProcessingBtn.addEventListener('click', async () => {
        if (!currentTaskId) return;
        if (!await confirmAction('确定要取消处理吗？已处理的部分将被丢弃。')) return;

        try {
            await apiFetch(`/api/task/${currentTaskId}/cancel`, { method: 'POST' });
            stopPolling();
            showError('处理已取消');
            cancelProcessingBtn.disabled = true;
        } catch (e) {
            // Error already shown by apiFetch
        }
    });

    // Progress polling
    function startPolling() {
        stopPolling();
        pollProgress();
        pollInterval = setInterval(pollProgress, 1000);
    }

    function stopPolling() {
        if (pollInterval) {
            clearInterval(pollInterval);
            pollInterval = null;
        }
    }

    async function pollProgress() {
        if (!currentTaskId) return;

        try {
            const task = await apiFetch(`/api/task/${currentTaskId}`);
            updateProgress(task);

            if (task.status === 'completed') {
                stopPolling();
                showResult(task);
            } else if (task.status === 'failed') {
                stopPolling();
                showError(task.error || '处理失败，请重试');
            } else if (task.status === 'cancelled') {
                stopPolling();
                showError('任务已取消');
            }
        } catch (e) {
            // Network error, continue polling
        }
    }

    function updateProgress(task) {
        const progress = Math.round(task.progress || 0);
        progressBar.style.width = `${progress}%`;
        progressPercent.textContent = `${progress}%`;
        processingStatus.textContent = task.message || '处理中...';

        if (task.eta_formatted && task.eta_seconds > 0) {
            progressEta.innerHTML = `<i class="fas fa-clock mr-1"></i>${task.eta_formatted}`;
        }

        if (task.frames_extracted) {
            framesExtracted.textContent = `${task.frames_extracted} 帧已提取`;
        }

        if (task.total_frames_in_video) {
            videoInfo.textContent = `视频总帧数: ${task.total_frames_in_video}`;
        }
    }

    function resetProgress() {
        progressBar.style.width = '0%';
        progressPercent.textContent = '0%';
        progressEta.innerHTML = '<i class="fas fa-clock mr-1"></i>计算中...';
        processingTitle.textContent = '正在处理视频...';
        processingStatus.textContent = '准备中';
        framesExtracted.textContent = '0 帧已提取';
        videoInfo.textContent = '';
        cancelProcessingBtn.disabled = false;
    }

    function showResult(task) {
        currentTaskResult = task;
        const result = task.result;

        resultSummary.textContent = `成功从 ${result.video_info.filename} 提取 ${result.frames.count} 张图片`;
        document.getElementById('stat-frames').textContent = result.frames.count;
        document.getElementById('stat-duration').textContent = formatDuration(result.video_info.duration);
        document.getElementById('stat-resolution').textContent = result.video_info.resolution;
        document.getElementById('stat-size').textContent = `${result.archive.size_mb} MB`;

        resultThumbnail.src = `/api/task/${task.task_id}/frame/${result.thumbnail}`;
        downloadBtn.href = `/api/task/${task.task_id}/download`;

        showSection('result');
        Toast.success(`成功提取 ${result.frames.count} 帧！`);
    }

    function showError(message) {
        errorMessage.textContent = message;
        showSection('error');
    }

    function showSection(name) {
        [uploadSection, processingSection, resultSection, errorSection].forEach(s => s.classList.add('hidden'));
        switch(name) {
            case 'upload': uploadSection.classList.remove('hidden'); break;
            case 'processing': processingSection.classList.remove('hidden'); break;
            case 'result': resultSection.classList.remove('hidden'); break;
            case 'error': errorSection.classList.remove('hidden'); break;
        }
    }

    // Reset for new extraction
    newExtractionBtn.addEventListener('click', resetUI);
    retryBtn.addEventListener('click', resetUI);

    function resetUI() {
        selectedFile = null;
        currentTaskId = null;
        stopPolling();
        videoInput.value = '';
        fileSelected.classList.add('hidden');
        uploadEmpty.classList.remove('hidden');
        settingsPanel.classList.add('hidden');
        showSection('upload');
    }

    // Frame gallery
    viewFramesBtn.addEventListener('click', openGallery);
    closeGalleryBtn.addEventListener('click', closeGallery);
    galleryModal.addEventListener('click', (e) => {
        if (e.target === galleryModal) closeGallery();
    });

    async function openGallery() {
        if (!currentTaskResult) return;

        galleryGrid.innerHTML = '<div class="col-span-full text-center py-8"><div class="spinner w-8 h-8 mx-auto mb-2"></div><p class="text-gray-500">加载中...</p></div>';
        galleryModal.classList.remove('hidden');

        try {
            const data = await apiFetch(`/api/task/${currentTaskId}/frames`);
            renderGallery(data);
        } catch (e) {
            galleryGrid.innerHTML = '<div class="col-span-full text-center py-8 text-red-500">加载失败</div>';
        }
    }

    function closeGallery() {
        galleryModal.classList.add('hidden');
    }

    function renderGallery(data) {
        galleryGrid.innerHTML = '';

        if (!data.files || data.files.length === 0) {
            galleryGrid.innerHTML = '<div class="col-span-full text-center py-8 text-gray-500">没有帧数据</div>';
            return;
        }

        data.files.forEach((filename, index) => {
            const timestamp = data.timestamps[index] || 0;
            const div = document.createElement('div');
            div.className = 'relative group rounded-lg overflow-hidden bg-gray-100 aspect-video cursor-pointer';
            div.innerHTML = `
                <img src="/api/task/${currentTaskId}/frame/${filename}"
                     alt="Frame ${index + 1}"
                     class="w-full h-full object-cover"
                     loading="lazy">
                <div class="absolute inset-0 bg-black bg-opacity-0 group-hover:bg-opacity-40 transition-all flex items-center justify-center">
                    <span class="opacity-0 group-hover:opacity-100 text-white text-sm font-medium transition-opacity">
                        #${index + 1} · ${formatDuration(timestamp)}
                    </span>
                </div>
                <a href="/api/task/${currentTaskId}/frame/${filename}" download="${filename}"
                   class="absolute top-1 right-1 w-7 h-7 bg-white bg-opacity-80 rounded-full flex items-center justify-center opacity-0 group-hover:opacity-100 transition-opacity hover:bg-opacity-100"
                   onclick="event.stopPropagation()">
                    <i class="fas fa-download text-xs text-gray-700"></i>
                </a>
            `;

            // Click to view full-size
            div.addEventListener('click', () => {
                window.open(`/api/task/${currentTaskId}/frame/${filename}`, '_blank');
            });

            galleryGrid.appendChild(div);
        });
    }

    // Keyboard shortcut for gallery
    document.addEventListener('keydown', (e) => {
        if (e.key === 'Escape' && !galleryModal.classList.contains('hidden')) {
            closeGallery();
        }
    });
});
