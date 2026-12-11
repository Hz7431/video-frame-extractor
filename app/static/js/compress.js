/**
 * Batch video compression page.
 *
 * Flow: pick preset + files -> POST /api/compress/jobs -> upload each video
 * sequentially -> poll job status every 1.5s -> per-item download / extract.
 * Session expiry is handled globally by apiFetch (redirects to /login).
 */
(function () {
    'use strict';

    const app = document.getElementById('compress-app');
    if (!app) return;

    const enabled = app.dataset.enabled === '1';
    const maxItems = parseInt(app.dataset.maxItems, 10) || 20;
    const maxMb = parseFloat(app.dataset.maxMb) || 0;

    const drop = document.getElementById('compress-drop');
    const input = document.getElementById('compress-input');
    const selectBtn = document.getElementById('compress-select');
    const filesWrap = document.getElementById('compress-files');
    const startBtn = document.getElementById('compress-start');
    const cancelBtn = document.getElementById('compress-cancel');
    const clearBtn = document.getElementById('compress-clear');
    const statusEl = document.getElementById('compress-status');
    const historyEl = document.getElementById('compress-history');
    const refreshBtn = document.getElementById('compress-refresh');

    const FILE_STATUS = {
        pending: '等待中', running: '压缩中', done: '已完成',
        failed: '失败', cancelled: '已取消',
    };
    const JOB_STATUS = {
        queued: { label: '排队中', cls: 'bg-blue-50 text-blue-600' },
        processing: { label: '压缩中', cls: 'bg-blue-50 text-blue-600' },
        completed: { label: '已完成', cls: 'bg-emerald-50 text-emerald-600' },
        partial: { label: '部分完成', cls: 'bg-amber-50 text-amber-600' },
        failed: { label: '失败', cls: 'bg-red-50 text-red-600' },
        cancelled: { label: '已取消', cls: 'bg-gray-100 text-gray-500' },
    };
    const TERMINAL = ['completed', 'partial', 'failed', 'cancelled'];

    let entries = [];        // {file, row, itemIndex, uploadFailed}
    let currentJobId = null;
    let pollTimer = null;
    let busy = false;
    let finished = false;

    // ------------------------------------------------------------ helpers
    function currentPreset() {
        const el = document.querySelector('input[name="preset"]:checked');
        return el ? el.value : 'balanced';
    }

    function setPresetsDisabled(disabled) {
        document.querySelectorAll('.preset-card').forEach((card) => {
            card.classList.toggle('opacity-60', disabled);
            card.classList.toggle('pointer-events-none', disabled);
        });
    }

    function fileName() {
        return entries.length === 1 ? entries[0].file.name
            : `${entries.length} 个视频`;
    }

    function refreshControls() {
        const hasFiles = entries.length > 0;
        startBtn.disabled = !enabled || busy || finished || !hasFiles;
        clearBtn.classList.toggle('hidden', busy || !hasFiles);
        cancelBtn.classList.toggle('hidden', !busy || !currentJobId);
        filesWrap.classList.toggle('hidden', !hasFiles);
        input.disabled = busy;
        selectBtn.disabled = busy;
        drop.classList.toggle('pointer-events-none', busy || !enabled);
        drop.classList.toggle('opacity-60', !enabled);
    }

    function setStatus(text) {
        statusEl.textContent = text || '';
        statusEl.classList.toggle('hidden', !text);
    }

    function makeRow() {
        const row = document.createElement('div');
        row.className = 'compress-item py-3';
        row.innerHTML = `
            <div class="flex items-start gap-3">
                <i class="fas fa-file-video text-primary-500 mt-1"></i>
                <div class="min-w-0 flex-1">
                    <div class="flex items-center justify-between gap-2">
                        <p class="c-name truncate text-sm font-medium text-gray-800"></p>
                        <span class="c-status text-xs text-gray-400 shrink-0">待上传</span>
                    </div>
                    <div class="mt-1.5 h-1.5 rounded-full bg-gray-100 overflow-hidden">
                        <div class="c-bar h-full bg-primary-500 transition-all" style="width:0%"></div>
                    </div>
                    <div class="mt-1 flex flex-wrap items-center justify-between gap-x-3 text-[11px] text-gray-400">
                        <span class="c-meta"></span>
                        <span class="c-extra"></span>
                    </div>
                </div>
                <div class="c-actions flex items-center gap-1 shrink-0"></div>
            </div>`;
        return row;
    }

    function paintRow(entry, opts) {
        const row = entry.row;
        row.querySelector('.c-name').textContent = entry.file.name;
        row.querySelector('.c-name').title = entry.file.name;
        const status = row.querySelector('.c-status');
        status.textContent = opts.status || '';
        status.className = 'c-status text-xs shrink-0 ' + (opts.statusClass || 'text-gray-400');
        const bar = row.querySelector('.c-bar');
        bar.style.width = `${Math.max(0, Math.min(100, opts.pct || 0))}%`;
        bar.className = 'c-bar h-full transition-all ' + (opts.barClass || 'bg-primary-500');
        if (opts.meta !== undefined) row.querySelector('.c-meta').textContent = opts.meta;
        if (opts.extra !== undefined) {
            const extra = row.querySelector('.c-extra');
            extra.textContent = opts.extra;
            extra.title = opts.extraTitle || '';
        }
    }

    function addActions(entry, jobId, item) {
        const actions = entry.row.querySelector('.c-actions');
        if (!actions || actions.dataset.added === '1') return;
        actions.dataset.added = '1';
        actions.innerHTML = `
            <button type="button" class="text-primary-600 hover:text-primary-700 px-1.5 py-1 text-xs" title="下载压缩结果">
                <i class="fas fa-download"></i>
            </button>
            <button type="button" class="text-emerald-600 hover:text-emerald-700 px-1.5 py-1 text-xs" title="用该视频提取帧">
                <i class="fas fa-images"></i>
            </button>`;
        actions.children[0].addEventListener('click', () => {
            triggerDownload(apiUrl(`/api/compress/jobs/${jobId}/items/${item.index}/download`));
        });
        actions.children[1].addEventListener('click', async (e) => {
            const btn = e.currentTarget;
            btn.disabled = true;
            try {
                const data = await apiFetch(`/api/compress/jobs/${jobId}/items/${item.index}/extract`, { method: 'POST' });
                Toast.success(data.message || '已开始提取帧');
            } finally {
                btn.disabled = false;
            }
        });
    }

    // ------------------------------------------------------------ file pick
    function addFiles(list) {
        if (busy || finished) return;
        const room = maxItems - entries.length;
        if (room <= 0) {
            Toast.warning(`每批最多 ${maxItems} 个视频`);
            return;
        }
        Array.from(list).slice(0, room).forEach((file) => {
            if (maxMb && file.size > maxMb * 1024 * 1024) {
                Toast.error(`${file.name} 超过单文件 ${maxMb}MB 限制`);
                return;
            }
            const row = makeRow();
            filesWrap.appendChild(row);
            const entry = { file, row, itemIndex: 0, uploadFailed: false };
            paintRow(entry, {
                status: '待上传',
                pct: 0,
                meta: formatFileSize(file.size),
            });
            entries.push(entry);
        });
        if (list.length > room) Toast.warning(`本批最多 ${maxItems} 个视频，多余的已忽略`);
        refreshControls();
    }

    function clearAll() {
        if (busy) return;
        entries = [];
        filesWrap.innerHTML = '';
        filesWrap.classList.add('hidden');
        finished = false;
        currentJobId = null;
        input.value = '';
        setStatus('');
        refreshControls();
    }

    // ------------------------------------------------------------ upload
    function uploadVideo(jobId, file, onProgress) {
        return new Promise((resolve, reject) => {
            const xhr = new XMLHttpRequest();
            xhr.open('POST', apiUrl(`/api/compress/jobs/${jobId}/videos`));
            xhr.upload.onprogress = (e) => {
                if (e.lengthComputable) onProgress(e.loaded / e.total);
            };
            xhr.onload = () => {
                let data = {};
                try { data = JSON.parse(xhr.responseText || '{}'); } catch (err) { /* ignore */ }
                if (xhr.status === 401) {
                    window.location.href = apiUrl('/login?next='
                        + encodeURIComponent(window.location.pathname));
                    return;
                }
                if (xhr.status >= 200 && xhr.status < 300) resolve(data);
                else reject(new Error(data.error || `上传失败 (${xhr.status})`));
            };
            xhr.onerror = () => reject(new Error('网络错误，上传失败'));
            const fd = new FormData();
            fd.append('video', file);
            xhr.send(fd);
        });
    }

    async function startCompression() {
        if (!enabled || busy || !entries.length) return;
        busy = true;
        finished = false;
        refreshControls();
        setPresetsDisabled(true);
        setStatus('正在创建压缩任务...');

        let job;
        try {
            const data = await apiFetch('/api/compress/jobs', {
                method: 'POST',
                headers: { 'Content-Type': 'application/json' },
                body: JSON.stringify({ preset: currentPreset() }),
            });
            job = data.job;
            currentJobId = job.job_id;
        } catch (err) {
            busy = false;
            setPresetsDisabled(false);
            setStatus('');
            refreshControls();
            return;
        }

        let uploaded = 0;
        for (const entry of entries) {
            if (entry.uploadFailed) continue;
            paintRow(entry, {
                status: '上传中 0%', pct: 0,
                barClass: 'bg-primary-500',
                extra: '',
            });
            try {
                const resp = await uploadVideo(job.job_id, entry.file, (ratio) => {
                    paintRow(entry, {
                        status: `上传中 ${Math.round(ratio * 100)}%`,
                        pct: ratio * 100,
                    });
                });
                entry.itemIndex = resp.item.index;
                paintRow(entry, {
                    status: '已上传，等待压缩', pct: 0,
                    meta: `${formatFileSize(resp.item.input_bytes)}`,
                    extra: '',
                });
                uploaded += 1;
            } catch (err) {
                entry.uploadFailed = true;
                paintRow(entry, {
                    status: '上传失败', pct: 100,
                    barClass: 'bar-failed',
                    extra: err.message,
                    extraTitle: err.message,
                });
                if (/配额|磁盘|登录/.test(err.message)) {
                    Toast.error(err.message);
                    break;
                }
            }
        }

        if (!uploaded) {
            busy = false;
            setPresetsDisabled(false);
            setStatus('');
            refreshControls();
            if (currentJobId) {
                try { await apiFetch(`/api/compress/jobs/${currentJobId}`, { method: 'DELETE' }); } catch (err) { /* ignore */ }
            }
            currentJobId = null;
            loadHistory();
            return;
        }

        setStatus(`已上传 ${uploaded} 个视频，正在压缩...`);
        Toast.success('上传完成，开始压缩');
        startPolling(job.job_id);
    }

    // ------------------------------------------------------------ polling
    function stopPolling() {
        if (pollTimer) {
            clearInterval(pollTimer);
            pollTimer = null;
        }
    }

    function startPolling(jobId) {
        stopPolling();
        pollTimer = setInterval(() => poll(jobId), 1500);
        poll(jobId);
    }

    function applyJob(job) {
        const items = job.items || [];
        const done = items.filter((i) => i.status === 'done').length;
        const total = items.length;
        entries.forEach((entry) => {
            if (!entry.itemIndex) return;
            const item = items.find((i) => i.index === entry.itemIndex);
            if (!item) return;
            if (item.status === 'done') {
                const ratio = item.input_bytes
                    ? Math.max(0, Math.round((1 - item.output_bytes / item.input_bytes) * 100))
                    : 0;
                paintRow(entry, {
                    status: '已完成', pct: 100, statusClass: 'text-emerald-600',
                    barClass: 'bar-done',
                    meta: `${formatFileSize(item.input_bytes)} → ${formatFileSize(item.output_bytes)}`,
                    extra: `节省 ${ratio}%`,
                });
                addActions(entry, job.job_id, item);
            } else if (item.status === 'failed') {
                paintRow(entry, {
                    status: '压缩失败', pct: 100, statusClass: 'text-red-500',
                    barClass: 'bar-failed',
                    extra: item.error || '',
                    extraTitle: item.error || '',
                });
            } else if (item.status === 'running') {
                paintRow(entry, {
                    status: `压缩中 ${Math.round(item.progress || 0)}%`,
                    pct: item.progress || 0,
                    meta: `${formatFileSize(item.input_bytes)} → 处理中`,
                });
            } else if (item.status === 'cancelled') {
                paintRow(entry, { status: '已取消', pct: 0, extra: '' });
            } else {
                paintRow(entry, { status: FILE_STATUS.pending, pct: 0 });
            }
        });
        if (job.status === 'processing' || job.status === 'queued') {
            setStatus(`${job.message || '正在压缩...'}（已完成 ${done}/${total}）`);
        }
    }

    async function poll(jobId) {
        let job;
        try {
            job = await apiFetch(`/api/compress/jobs/${jobId}`);
        } catch (err) {
            stopPolling();
            busy = false;
            setPresetsDisabled(false);
            refreshControls();
            return;
        }
        applyJob(job);
        if (TERMINAL.includes(job.status)) {
            stopPolling();
            busy = false;
            finished = true;
            setPresetsDisabled(false);
            setStatus(job.message || '压缩结束');
            refreshControls();
            if (job.status === 'completed') Toast.success(job.message || '压缩完成');
            else if (job.status === 'cancelled') Toast.info('压缩已取消');
            else Toast.warning(job.message || '部分视频压缩失败');
            loadHistory();
        }
    }

    // ------------------------------------------------------------ history
    function itemStatusHtml(item) {
        const map = {
            done: 'text-emerald-600', failed: 'text-red-500',
            running: 'text-blue-600', cancelled: 'text-gray-400',
        };
        return `<span class="text-[11px] ${map[item.status] || 'text-gray-400'}">${FILE_STATUS[item.status] || item.status}</span>`;
    }

    function renderHistory(jobs) {
        if (!jobs || !jobs.length) {
            historyEl.innerHTML = '<p class="text-sm text-gray-400">暂无压缩记录</p>';
            return;
        }
        historyEl.innerHTML = jobs.map((job) => {
            const items = job.items || [];
            const done = items.filter((i) => i.status === 'done').length;
            const failed = items.filter((i) => i.status === 'failed').length;
            const saved = items.reduce((sum, i) => sum
                + ((i.status === 'done' && i.input_bytes > i.output_bytes)
                    ? i.input_bytes - i.output_bytes : 0), 0);
            const active = job.status === 'processing' || job.status === 'queued';
            const badge = JOB_STATUS[job.status] || { label: job.status, cls: 'bg-gray-100 text-gray-500' };
            const total = items.length;
            const pct = total ? Math.round(((done + failed) / total) * 100) : 0;
            return `
            <div class="bg-white rounded-2xl border border-gray-200 p-4" data-job="${job.job_id}">
                <div class="flex flex-wrap items-center gap-2">
                    <span class="text-[11px] px-2 py-0.5 rounded-full ${badge.cls}">${badge.label}</span>
                    <span class="text-sm font-medium text-gray-800">${escapeHtml(job.preset_label || '')}</span>
                    <span class="text-xs text-gray-400">${formatDateTime(job.created_at)} · #${job.job_id.slice(0, 8)}</span>
                    <span class="flex-1"></span>
                    <span class="text-xs text-gray-500">${done}/${total} 完成${saved ? ` · 节省 ${formatFileSize(saved)}` : ''}</span>
                    ${done ? `<button type="button" data-act="download-job" class="text-xs text-primary-600 hover:text-primary-700 border border-primary-200 rounded-lg px-2 py-1"><i class="fas fa-file-zipper mr-1"></i>下载 ZIP</button>` : ''}
                    ${active ? `<button type="button" data-act="cancel-job" class="text-xs text-amber-600 hover:text-amber-700 border border-amber-200 rounded-lg px-2 py-1"><i class="fas fa-stop mr-1"></i>取消</button>` : ''}
                    <button type="button" data-act="delete-job" class="text-xs text-gray-400 hover:text-red-500 border border-gray-200 rounded-lg px-2 py-1"><i class="fas fa-trash-can"></i></button>
                </div>
                <p class="mt-1 text-xs ${job.status === 'failed' ? 'text-red-500' : 'text-gray-400'}">${escapeHtml(job.message || '')}</p>
                ${active ? `<div class="mt-2 h-1.5 rounded-full bg-gray-100 overflow-hidden"><div class="h-full bg-primary-500 transition-all" style="width:${pct}%"></div></div>` : ''}
                <div class="mt-3 grid sm:grid-cols-2 gap-2">
                    ${items.map((item) => `
                    <div class="rounded-lg border border-gray-100 bg-gray-50/60 px-3 py-2">
                        <div class="flex items-center justify-between gap-2">
                            <p class="truncate text-xs font-medium text-gray-700" title="${escapeHtml(item.name)}">${escapeHtml(item.name)}</p>
                            ${itemStatusHtml(item)}
                        </div>
                        <div class="mt-1 flex items-center justify-between gap-2 text-[11px] text-gray-400">
                            <span>${item.status === 'done'
                                ? `${formatFileSize(item.input_bytes)} → ${formatFileSize(item.output_bytes)}`
                                : formatFileSize(item.input_bytes)}</span>
                            <span class="flex gap-2">
                                ${item.status === 'done' ? `<button type="button" data-act="download-item" data-index="${item.index}" class="text-primary-600 hover:underline">下载</button>` : ''}
                                ${item.status === 'done' ? `<button type="button" data-act="extract-item" data-index="${item.index}" class="text-emerald-600 hover:underline">去提取帧</button>` : ''}
                            </span>
                        </div>
                        ${item.error ? `<p class="mt-1 text-[10px] text-red-400 truncate" title="${escapeHtml(item.error)}">${escapeHtml(item.error)}</p>` : ''}
                    </div>`).join('')}
                </div>
            </div>`;
        }).join('');
    }

    async function loadHistory() {
        try {
            const data = await apiFetch('/api/compress/jobs');
            renderHistory(data.jobs || []);
        } catch (err) {
            historyEl.innerHTML = '<p class="text-sm text-red-400">压缩记录加载失败</p>';
        }
    }

    historyEl.addEventListener('click', async (e) => {
        const btn = e.target.closest('[data-act]');
        if (!btn) return;
        const card = btn.closest('[data-job]');
        if (!card) return;
        const jobId = card.dataset.job;
        const act = btn.dataset.act;

        if (act === 'download-job') {
            triggerDownload(apiUrl(`/api/compress/jobs/${jobId}/download`));
            return;
        }
        if (act === 'download-item') {
            triggerDownload(apiUrl(`/api/compress/jobs/${jobId}/items/${btn.dataset.index}/download`));
            return;
        }
        if (act === 'extract-item') {
            btn.disabled = true;
            try {
                const data = await apiFetch(`/api/compress/jobs/${jobId}/items/${btn.dataset.index}/extract`, { method: 'POST' });
                Toast.success(data.message || '已开始提取帧，可在首页查看进度');
            } finally {
                btn.disabled = false;
            }
            return;
        }
        if (act === 'cancel-job') {
            try {
                await apiFetch(`/api/compress/jobs/${jobId}/cancel`, { method: 'POST' });
                Toast.info('正在取消压缩...');
                loadHistory();
            } catch (err) { /* apiFetch already reported */ }
            return;
        }
        if (act === 'delete-job') {
            if (!await confirmAction('删除该压缩任务及其全部文件？此操作不可撤销。')) return;
            try {
                await apiFetch(`/api/compress/jobs/${jobId}`, { method: 'DELETE' });
                Toast.success('已删除压缩任务');
                if (currentJobId === jobId && !busy) {
                    clearAll();
                }
                loadHistory();
            } catch (err) { /* apiFetch already reported */ }
        }
    });

    // ------------------------------------------------------------ events
    selectBtn.addEventListener('click', () => input.click());
    input.addEventListener('change', () => {
        addFiles(input.files);
        input.value = '';
    });

    ['dragenter', 'dragover'].forEach((name) => {
        drop.addEventListener(name, (e) => {
            e.preventDefault();
            if (!busy) drop.style.borderColor = '#60a5fa';
        });
    });
    ['dragleave', 'drop'].forEach((name) => {
        drop.addEventListener(name, (e) => {
            e.preventDefault();
            drop.style.borderColor = '';
        });
    });
    drop.addEventListener('drop', (e) => {
        if (busy || finished) return;
        if (e.dataTransfer && e.dataTransfer.files.length) addFiles(e.dataTransfer.files);
    });

    document.querySelectorAll('input[name="preset"]').forEach((radio) => {
        radio.addEventListener('change', () => {
            document.querySelectorAll('.preset-card').forEach((card) => {
                card.classList.toggle('on',
                    card.dataset.preset === currentPreset());
            });
        });
    });

    startBtn.addEventListener('click', startCompression);
    clearBtn.addEventListener('click', clearAll);
    cancelBtn.addEventListener('click', async () => {
        if (!currentJobId) return;
        cancelBtn.disabled = true;
        try {
            await apiFetch(`/api/compress/jobs/${currentJobId}/cancel`, { method: 'POST' });
            Toast.info('正在取消压缩...');
        } catch (err) { /* apiFetch already reported */ }
        cancelBtn.disabled = false;
    });
    refreshBtn.addEventListener('click', loadHistory);

    refreshControls();
    loadHistory();
})();
