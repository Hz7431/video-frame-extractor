/**
 * History page: filtered list, pagination, stats bar, batch ops,
 * note editing, crop gallery and online re-detect / reprocess.
 */
document.addEventListener('DOMContentLoaded', () => {
    const $ = (id) => document.getElementById(id);
    const els = {
        list: $('history-list'), empty: $('empty-state'),
        refreshBtn: $('refresh-btn'), exportCsv: $('export-csv-btn'),
        exportCropStats: $('export-cropstats-btn'),
        stTotal: $('st-total'), stCompleted: $('st-completed'),
        stFailed: $('st-failed'), stFrames: $('st-frames'), stSize: $('st-size'),
        q: $('filter-q'), status: $('filter-status'),
        dateFrom: $('filter-date-from'), dateTo: $('filter-date-to'),
        applyFilter: $('apply-filter-btn'), selectAll: $('select-all'),
        selectedCount: $('selected-count'), batchDelete: $('batch-delete-btn'),
        batchDownload: $('batch-download-btn'),
        pageInfo: $('page-info'), pagination: $('pagination'),
        pagePrev: $('page-prev'), pageNext: $('page-next'),
        detailModal: $('detail-modal'), closeDetailBtn: $('close-detail-btn'),
        detailTitle: $('detail-title'), detailSubtitle: $('detail-subtitle'),
        detailContent: $('detail-content'), detailDownload: $('detail-download-btn'),
        detailDelete: $('detail-delete-btn'), detailCropsBtn: $('detail-crops-btn'),
        detailReprocessBtn: $('detail-reprocess-btn'),
        cropsGalleryModal: $('crops-gallery-modal'),
        closeCropsGalleryBtn: $('close-crops-gallery-btn'),
        cropsGalleryTitle: $('crops-gallery-title'),
        cropsGalleryContent: $('crops-gallery-content'),
        cropsGalleryGrid: $('crops-gallery-grid'),
        cropsGalleryCount: $('crops-gallery-count'),
        reprocessModal: $('reprocess-modal'), closeReprocessBtn: $('close-reprocess-btn'),
        reprocessModel: $('reprocess-model'), reprocessMode: $('reprocess-mode'),
        reprocessClasses: $('reprocess-classes'), reprocessMargin: $('reprocess-margin'),
        reprocessConf: $('reprocess-conf'), reprocessMaxFrames: $('reprocess-maxframes'),
        reprocessAnnotate: $('reprocess-annotate'), reprocessEnhance: $('reprocess-enhance'),
        reprocessRunBtn: $('reprocess-run-btn'), reprocessProgress: $('reprocess-progress'),
        reprocessStatus: $('reprocess-status'), reprocessResult: $('reprocess-result'),
        reprocessStats: $('reprocess-stats'), reprocessDownload: $('reprocess-download'),
        reprocessPreview: $('reprocess-preview'),
    };

    const PAGE_SIZE = 12;
    const HD_PREF_KEY = 'fe.history.prefs.v1';
    function readHdPrefs() {
        try { return JSON.parse(localStorage.getItem(HD_PREF_KEY) || '{}') || {}; }
        catch (err) { return {}; }
    }
    function writeHdPrefs(patch) {
        try {
            localStorage.setItem(HD_PREF_KEY,
                JSON.stringify({ ...readHdPrefs(), ...patch }));
        } catch (err) { /* ignore */ }
    }
    let pageSize = Number(readHdPrefs().pageSize) || PAGE_SIZE;
    let state = { q: '', status: '', dateFrom: '', dateTo: '', offset: 0, total: 0 };
    let selected = new Set();
    let currentDetailTaskId = null;
    let modelsCache = null;

    function escapeHtml(s) {
        return String(s).replace(/[&<>"']/g, (c) => ({
            '&': '&amp;', '<': '&lt;', '>': '&gt;',
            '"': '&quot;', "'": '&#39;',
        }[c]));
    }

    /* 画廊分页统一走 common.js 的 mountGallery（小屏自动降列 + 常驻分页条） */

    function statusBadge(status) {
        const map = {
            completed: ['bg-green-100 text-green-700', '成功'],
            failed: ['bg-red-100 text-red-600', '失败'],
            cancelled: ['bg-gray-100 text-gray-600', '已取消'],
            running: ['bg-blue-100 text-blue-700', '进行中'],
            pending: ['bg-gray-100 text-gray-600', '排队中'],
        };
        const [cls, label] = map[status] || ['bg-gray-100 text-gray-600', status];
        return `<span class="px-2 py-0.5 rounded-full text-xs ${cls}">${label}</span>`;
    }

    // ---- load ----
    async function load(keepOffset = true) {
        els.refreshBtn.disabled = true;
        els.refreshBtn.querySelector('i').classList.add('fa-spin');
        els.list.innerHTML =
            '<div class="text-center py-16"><div class="spinner w-10 h-10 mx-auto mb-4"></div><p class="text-gray-500">加载中...</p></div>';
        els.empty.classList.add('hidden');
        try {
            const params = new URLSearchParams({
                limit: pageSize, offset: state.offset,
            });
            if (state.q) params.set('q', state.q);
            if (state.status) params.set('status', state.status);
            if (state.dateFrom) params.set('date_from', state.dateFrom);
            if (state.dateTo) params.set('date_to', state.dateTo);
            const data = await apiFetch('/api/history?' + params.toString());
            // Batch view: ONE row per upload batch, drill down for the
            // individual videos.  Falls back to the flat task list when the
            // server does not return groups (older builds).
            const groups = Array.isArray(data.groups) ? data.groups : null;
            state.groups = groups;
            state.total = groups
                ? (typeof data.group_total === 'number' ? data.group_total : groups.length)
                : data.total;
            renderStats(data.stats);
            if (groups) renderGroups(groups);
            else renderTasks(data.tasks);
            renderPagination();
        } catch (e) {
            els.list.innerHTML =
                `<div class="text-center py-16"><p class="text-red-600">加载失败: ${escapeHtml(e.message || e)}</p></div>`;
        } finally {
            els.refreshBtn.disabled = false;
            els.refreshBtn.querySelector('i').classList.remove('fa-spin');
        }
    }

    function renderStats(st) {
        els.stTotal.textContent = st.total;
        els.stCompleted.textContent = st.completed;
        els.stFailed.textContent = st.failed;
        els.stFrames.textContent = st.frames_extracted;
        els.stSize.textContent = st.size_mb;
    }

    function renderPagination() {
        const pages = Math.max(1, Math.ceil(state.total / pageSize));
        const cur = Math.min(pages, Math.floor(state.offset / pageSize) + 1);
        // 分页条常驻：只禁用按钮，绝不隐藏（否则「每页」设置项会一起消失）
        els.pageInfo.innerHTML = `第 <b>${cur}</b> / ${pages} 页 · 共 <b>${state.total}</b> 条`;
        els.pagePrev.disabled = cur <= 1;
        els.pageNext.disabled = cur >= pages;
        const jump = $('page-jump');
        if (jump) {
            jump.max = String(pages);
            jump.value = String(cur);
        }
    }

    function renderTasks(tasks) {
        selected.clear();
        updateBatchBar();
        if (!tasks.length) {
            els.list.innerHTML = '';
            els.empty.classList.remove('hidden');
            return;
        }
        els.empty.classList.add('hidden');
        els.list.innerHTML = '';
        tasks.forEach((task) => renderTaskCard(task));
    }

    /* ---------------- batch rows ---------------- */

    function groupStatusBadge(group) {
        const map = {
            completed: ['bg-green-100 text-green-700', '全部成功'],
            failed: ['bg-red-100 text-red-600', '失败'],
            cancelled: ['bg-gray-100 text-gray-600', '已取消'],
            running: ['bg-blue-100 text-blue-700', '进行中'],
            partial: ['bg-amber-100 text-amber-700', '部分成功'],
            pending: ['bg-gray-100 text-gray-600', '排队中'],
        };
        const [cls, label] = map[group.status] || ['bg-gray-100 text-gray-600', group.status];
        return `<span class="px-2 py-0.5 rounded-full text-xs ${cls}">${label}</span>`;
    }

    function concChips(group) {
        const concs = group.concentrations || [];
        if (!concs.length) {
            return `<span class="fe-badge gray" title="文件名里没有数字时无法自动识别浓度">浓度未识别</span>`;
        }
        const shown = concs.slice(0, 8).map((c) =>
            `<span class="fe-badge violet">${c}</span>`).join('');
        const more = concs.length > 8
            ? `<span class="fe-badge gray">+${concs.length - 8}</span>` : '';
        return shown + more;
    }

    function renderGroups(groups) {
        selected.clear();
        updateBatchBar();
        if (!groups.length) {
            els.list.innerHTML = '';
            els.empty.classList.remove('hidden');
            return;
        }
        els.empty.classList.add('hidden');
        els.list.innerHTML = '';
        groups.forEach((group) => els.list.appendChild(renderGroupCard(group)));
    }

    function renderGroupCard(group) {
        const card = document.createElement('div');
        card.className = 'bg-white rounded-xl shadow-sm border border-gray-200 overflow-hidden card-hover fade-in';
        card.dataset.groupId = group.group_id || '';
        const ids = (group.videos || []).map((v) => v.task_id);
        const date = group.completed_at
            ? formatDate(group.completed_at) : formatDate(group.created_at);
        const isBatch = group.video_count > 1 || !!group.batch_id;
        const thumbId = group.thumbnail_task_id;
        const pills = (group.videos || []).slice(0, 12).map((v) => {
            const conc = (v.concentration !== null && v.concentration !== undefined)
                ? `<b class="text-violet-600">${v.concentration}</b>` : '';
            const dot = v.status === 'completed' ? 'text-green-500'
                : (v.status === 'failed' ? 'text-red-500' : 'text-gray-400');
            return `<button type="button" class="video-pill inline-flex items-center gap-1.5 px-2.5 py-1 rounded-lg
                        border border-gray-200 hover:border-primary-300 hover:bg-primary-50 text-xs text-gray-700"
                        data-task-id="${v.task_id}" title="点击查看这个视频的拆分详情">
                        <i class="fas fa-film ${dot}"></i>
                        <span class="truncate max-w-[140px]">${escapeHtml(v.video_filename)}</span>
                        ${conc}
                        <span class="text-gray-400">${v.frame_count_extracted}帧</span>
                    </button>`;
        }).join('');
        const morePill = (group.videos || []).length > 12
            ? `<span class="text-xs text-gray-400 self-center">…共 ${group.video_count} 个视频</span>` : '';

        card.innerHTML = `
            <div class="flex flex-col sm:flex-row">
                <div class="sm:w-52 h-32 sm:h-auto bg-gray-100 flex-shrink-0 relative">
                    ${thumbId
                        ? `<img src="${apiUrl(`/api/task/${thumbId}/thumbnail`)}" alt="thumbnail"
                               class="w-full h-full object-cover" loading="lazy">`
                        : `<div class="w-full h-full flex items-center justify-center">
                               <i class="fas fa-layer-group text-gray-300 text-3xl"></i>
                           </div>`}
                    <div class="absolute top-2 left-2 flex gap-1">
                        ${groupStatusBadge(group)}
                        ${isBatch ? `<span class="px-2 py-0.5 rounded-full text-xs bg-primary-100 text-primary-700">
                            <i class="fas fa-layer-group mr-1"></i>${group.video_count} 个视频</span>` : ''}
                    </div>
                    <label class="absolute top-2 right-2 bg-white/90 rounded p-1 cursor-pointer"
                           title="选择整批（批量下载 / 删除 / 合并）" onclick="event.stopPropagation()">
                        <input type="checkbox" class="group-check accent-primary-500">
                    </label>
                </div>
                <div class="flex-1 p-4 sm:p-5 min-w-0">
                    <div class="flex items-start justify-between gap-2">
                        <h3 class="font-medium text-gray-900 truncate">
                            ${escapeHtml(group.name)}
                        </h3>
                        <span class="text-xs text-gray-400 shrink-0">${date}</span>
                    </div>
                    <div class="mt-2 flex flex-wrap gap-4 text-sm text-gray-600">
                        <span title="成功 / 失败 / 进行中"><i class="fas fa-check-double mr-1.5 text-gray-400"></i>成功 ${group.completed} / ${group.video_count}</span>
                        <span title="整批累计提取帧数"><i class="fas fa-images mr-1.5 text-gray-400"></i>${group.frames_extracted} 帧</span>
                        <span title="整批压缩包大小"><i class="fas fa-file-archive mr-1.5 text-gray-400"></i>${group.size_mb} MB</span>
                        ${group.crops ? `<span title="整批裁剪图数量"><i class="fas fa-crop-alt mr-1.5 text-gray-400"></i>裁剪 ${group.crops}</span>` : ''}
                    </div>
                    <div class="mt-2 flex flex-wrap items-center gap-1.5">
                        <span class="text-xs text-gray-400 mr-1">浓度：</span>${concChips(group)}
                    </div>
                    <div class="mt-2 flex flex-wrap gap-1.5">${pills}${morePill}</div>
                    <div class="mt-3 flex flex-wrap gap-2">
                        <button type="button" class="batch-open-btn inline-flex items-center px-3 py-1.5 bg-primary-50 text-primary-700 hover:bg-primary-100 rounded-lg text-sm font-medium">
                            <i class="fas fa-list-ul mr-1.5"></i>查看批次详情</button>
                        ${group.completed ? `
                        <button type="button" class="batch-dl-btn inline-flex items-center px-3 py-1.5 bg-gray-100 text-gray-700 hover:bg-gray-200 rounded-lg text-sm font-medium">
                            <i class="fas fa-download mr-1.5"></i>下载整批</button>` : ''}
                        ${group.has_concentration ? `
                        <a href="/detect?gradient=${encodeURIComponent(group.batch_id || '')}"
                           class="batch-grad-btn inline-flex items-center px-3 py-1.5 bg-emerald-50 text-emerald-700 hover:bg-emerald-100 rounded-lg text-sm font-medium"
                           title="按浓度从低到高排成一张对比图">
                            <i class="fas fa-chart-simple mr-1.5"></i>浓度梯度</a>` : ''}
                        ${group.retryable ? `
                        <button type="button" class="batch-retry-btn inline-flex items-center px-3 py-1.5 bg-amber-50 text-amber-700 hover:bg-amber-100 rounded-lg text-sm font-medium"
                                title="源视频还在，直接重新处理失败的视频，无需重新上传">
                            <i class="fas fa-rotate-right mr-1.5"></i>重新处理失败的 ${group.retryable} 个</button>` : ''}
                        ${isBatch ? `
                        <button type="button" class="batch-ungroup-btn inline-flex items-center px-3 py-1.5 border border-gray-200 text-gray-600 hover:bg-gray-50 rounded-lg text-sm font-medium">
                            <i class="fas fa-link-slash mr-1.5"></i>拆分为单个</button>` : ''}
                        <button type="button" class="batch-del-btn inline-flex items-center px-3 py-1.5 text-red-600 hover:bg-red-50 rounded-lg text-sm font-medium">
                            <i class="fas fa-trash mr-1.5"></i>删除整批</button>
                    </div>
                </div>
            </div>`;

        card.addEventListener('click', (e) => {
            if (e.target.closest('a,button,input,label')) return;
            openBatchModal(group);
        });
        card.querySelector('.batch-open-btn').addEventListener('click', () => openBatchModal(group));
        card.querySelectorAll('.video-pill').forEach((pill) => {
            pill.addEventListener('click', () => openTaskDetail(pill.dataset.taskId));
        });
        const dl = card.querySelector('.batch-dl-btn');
        if (dl) dl.addEventListener('click', () => {
            window.openBatchDownload('video', ids.filter((id) => {
                const v = (group.videos || []).find((x) => x.task_id === id);
                return v && v.status === 'completed';
            }));
        });
        const retryBtn = card.querySelector('.batch-retry-btn');
        if (retryBtn) retryBtn.addEventListener('click', async () => {
            if (!group.batch_id) return;
            retryBtn.disabled = true;
            try {
                const r = await apiFetch(`/api/batch/${encodeURIComponent(group.batch_id)}/retry`,
                    { method: 'POST' });
                Toast.success(`已重新开始处理 ${r.retried} 个视频`);
                if (r.skipped && r.skipped.length) {
                    Toast.error(`${r.skipped.length} 个视频无法重试：${r.skipped[0].reason}`);
                }
                load(false);
            } catch (e) {
                Toast.error(e.message || '重新处理失败');
            } finally {
                retryBtn.disabled = false;
            }
        });
        const ungroup = card.querySelector('.batch-ungroup-btn');
        if (ungroup) ungroup.addEventListener('click', async () => {
            if (!await confirmAction('拆分后这批视频会各自恢复成一条记录，确定继续吗？')) return;
            try {
                await apiFetch('/api/batch/ungroup', {
                    method: 'POST', body: JSON.stringify({ task_ids: ids }),
                });
                Toast.success('已拆分为单个任务');
                load(false);
            } catch (e) { Toast.error(e.message || '拆分失败'); }
        });
        card.querySelector('.batch-del-btn').addEventListener('click', async () => {
            if (!await confirmAction(`确定删除这批的 ${ids.length} 个视频任务吗？相关文件将被永久删除。`)) return;
            try {
                const r = await apiFetch('/api/tasks/batch-delete', {
                    method: 'POST', body: JSON.stringify({ ids }),
                });
                Toast.success(`已删除 ${r.deleted} 条`);
                load(false);
            } catch (e) { Toast.error(e.message || '删除失败'); }
        });
        const check = card.querySelector('.group-check');
        check.addEventListener('change', (e) => {
            e.stopPropagation();
            ids.forEach((id) => {
                if (e.target.checked) selected.add(id);
                else selected.delete(id);
            });
            card.classList.toggle('ring-2', e.target.checked);
            card.classList.toggle('ring-primary-200', e.target.checked);
            updateBatchBar();
        });
        return card;
    }

    function renderTaskCard(task, host = els.list) {
        const card = document.createElement('div');
        card.className =
            'bg-white rounded-xl shadow-sm border border-gray-200 overflow-hidden card-hover fade-in';
        card.addEventListener('click', (e) => {
            if (e.target.closest('a,button,input,label')) return;
            openTaskDetail(task.task_id);
        });
        const videoInfo = task.video_info || {};
        const date = task.completed_at ? formatDate(task.completed_at) : formatDate(task.created_at);
        const cropBadge = task.crop_count > 0
            ? `<span class="inline-flex items-center px-2 py-0.5 rounded-full text-xs bg-emerald-100 text-emerald-700">
                 <i class="fas fa-crop-alt mr-1"></i>裁剪 ${task.crop_count}</span>` : '';
        const note = task.note
            ? `<p class="text-xs text-gray-500 mt-1 truncate" title="${escapeHtml(task.note)}"><i class="fas fa-sticky-note mr-1 text-amber-400"></i>${escapeHtml(task.note)}</p>` : '';
        card.innerHTML = `
            <div class="flex flex-col sm:flex-row">
                <div class="sm:w-48 h-32 sm:h-auto bg-gray-100 flex-shrink-0 relative">
                    ${task.has_thumbnail
                        ? `<img src="${apiUrl(`/api/task/${task.task_id}/thumbnail`)}" alt="thumbnail"
                               class="w-full h-full object-cover" loading="lazy">`
                        : `<div class="w-full h-full flex items-center justify-center">
                               <i class="fas fa-film text-gray-300 text-3xl"></i>
                           </div>`}
                    <div class="absolute top-2 left-2 flex gap-1">
                        ${statusBadge(task.status)}
                    </div>
                    <label class="absolute top-2 right-2 bg-white/90 rounded p-1 cursor-pointer"
                           title="选择后批量删除" onclick="event.stopPropagation()">
                        <input type="checkbox" class="task-check accent-primary-500" value="${task.task_id}">
                    </label>
                </div>
                <div class="flex-1 p-4 sm:p-5 min-w-0">
                    <div class="flex items-start justify-between gap-2">
                        <h3 class="font-medium text-gray-900 truncate">${escapeHtml(task.video_filename)}</h3>
                        <span class="text-xs text-gray-400 shrink-0">${date}</span>
                    </div>
                    ${note}
                    <div class="mt-2 flex flex-wrap gap-4 text-sm text-gray-600">
                        <span title="视频时长"><i class="fas fa-clock mr-1.5 text-gray-400"></i>${formatDuration(videoInfo.duration)}</span>
                        <span title="分辨率"><i class="fas fa-expand mr-1.5 text-gray-400"></i>${videoInfo.resolution || '-'}</span>
                        <span title="压缩包大小"><i class="fas fa-file-archive mr-1.5 text-gray-400"></i>${task.archive_size_mb} MB</span>
                        <span title="请求/提取帧数"><i class="fas fa-sliders-h mr-1.5 text-gray-400"></i>${task.frame_count_requested} 请求 · ${task.frame_count_extracted} 提取</span>
                        ${task.crop_stats ? `<span title="裁剪检出率"><i class="fas fa-chart-line mr-1.5 text-gray-400"></i>检出率 ${((task.crop_stats.detection_rate || 0) * 100).toFixed(1)}%</span>` : ''}
                    </div>
                    <div class="mt-3 flex flex-wrap gap-2">
                        ${cropBadge}
                        ${task.status === 'completed' ? `
                            <button class="view-btn inline-flex items-center px-3 py-1.5 bg-primary-50 text-primary-700 hover:bg-primary-100 rounded-lg text-sm font-medium">
                                <i class="fas fa-eye mr-1.5"></i>查看</button>
                            <a href="${apiUrl('/api/task/' + task.task_id + '/download')}"
                               class="inline-flex items-center px-3 py-1.5 bg-gray-100 text-gray-700 hover:bg-gray-200 rounded-lg text-sm font-medium">
                                <i class="fas fa-download mr-1.5"></i>下载</a>
                            ${task.crop_count > 0 ? `
                            <button class="crops-btn inline-flex items-center px-3 py-1.5 bg-emerald-50 text-emerald-700 hover:bg-emerald-100 rounded-lg text-sm font-medium">
                                <i class="fas fa-crop-alt mr-1.5"></i>裁剪图</button>
                            <button class="reprocess-btn inline-flex items-center px-3 py-1.5 border border-gray-200 text-gray-600 hover:bg-gray-50 rounded-lg text-sm font-medium">
                                <i class="fas fa-sync-alt mr-1.5"></i>重新识别导出</button>` : ''}
                        ` : `
                            <span class="inline-flex items-center px-3 py-1.5 text-red-600 text-sm"
                                  title="${escapeHtml(task.error || '')}">
                                <i class="fas fa-exclamation-circle mr-1.5"></i>${escapeHtml((task.error || '处理失败').slice(0, 40))}
                            </span>
                            ${task.can_retry ? `
                            <button class="retry-btn inline-flex items-center px-3 py-1.5 bg-amber-50 text-amber-700 hover:bg-amber-100 rounded-lg text-sm font-medium"
                                    title="源视频还在，直接重新处理，无需重新上传">
                                <i class="fas fa-rotate-right mr-1.5"></i>重新处理</button>` : ''}
                        `}
                        <button class="delete-btn inline-flex items-center px-3 py-1.5 text-red-600 hover:bg-red-50 rounded-lg text-sm font-medium">
                            <i class="fas fa-trash mr-1.5"></i>删除</button>
                    </div>
                </div>
            </div>`;
        card.querySelector('.delete-btn').addEventListener('click', () => deleteTask(task.task_id, card));
        const view = card.querySelector('.view-btn');
        if (view) view.addEventListener('click', () => openTaskDetail(task.task_id));
        const crops = card.querySelector('.crops-btn');
        if (crops) crops.addEventListener('click', () => openCropsGallery(task.task_id));
        const reprocess = card.querySelector('.reprocess-btn');
        if (reprocess) reprocess.addEventListener('click', () => openReprocess(task.task_id));
        const retry = card.querySelector('.retry-btn');
        if (retry) retry.addEventListener('click', async () => {
            retry.disabled = true;
            try {
                await apiFetch(`/api/task/${task.task_id}/retry`, { method: 'POST' });
                Toast.success('已重新开始处理');
                load(false);
            } catch (e) {
                Toast.error(e.message || '重新处理失败');
                retry.disabled = false;
            }
        });
        card.querySelector('.task-check').addEventListener('change', (e) => {
            e.stopPropagation();
            if (e.target.checked) selected.add(task.task_id);
            else selected.delete(task.task_id);
            updateBatchBar();
        });
        host.appendChild(card);
    }

    function updateBatchBar() {
        els.selectedCount.textContent = `已选 ${selected.size} 项`;
        els.batchDelete.disabled = selected.size === 0;
        els.batchDownload.disabled = selected.size === 0;
        els.selectAll.checked = false;
        const merge = $('batch-merge-btn');
        if (merge) merge.disabled = selected.size < 2;
    }

    /* ---------------- batch detail modal ---------------- */

    const batchModal = $('batch-modal');
    const batchModalTitle = $('batch-modal-title');
    const batchModalSub = $('batch-modal-subtitle');
    const batchModalBody = $('batch-modal-body');
    let currentBatchGroup = null;

    function openBatchModal(group) {
        currentBatchGroup = group;
        batchModalTitle.textContent = group.name || '批次详情';
        const concs = group.concentrations || [];
        batchModalSub.innerHTML = `${group.video_count} 个视频 · 成功 ${group.completed}`
            + (group.failed ? ` · 失败 ${group.failed}` : '')
            + ` · 共 ${group.frames_extracted} 帧 · ${group.size_mb} MB`
            + (concs.length ? ` · 浓度 ${concs.join(' / ')}` : '');
        batchModalBody.innerHTML = '';
        (group.videos || []).forEach((video) => {
            renderTaskCard(video, batchModalBody);
        });
        batchModal.classList.remove('hidden');
        batchModal.classList.add('flex');
        batchModalBody.scrollTop = 0;
    }

    function closeBatchModal() {
        batchModal.classList.add('hidden');
        batchModal.classList.remove('flex');
        currentBatchGroup = null;
    }

    if (batchModal) {
        $('batch-modal-close').addEventListener('click', closeBatchModal);
        $('batch-modal-close2').addEventListener('click', closeBatchModal);
        batchModal.addEventListener('click', (e) => {
            if (e.target === batchModal) closeBatchModal();
        });
        $('batch-modal-download').addEventListener('click', () => {
            if (!currentBatchGroup) return;
            const ids = (currentBatchGroup.videos || [])
                .filter((v) => v.status === 'completed')
                .map((v) => v.task_id);
            window.openBatchDownload('video', ids);
        });
        const grad = $('batch-modal-gradient');
        if (grad) grad.addEventListener('click', () => {
            if (!currentBatchGroup) return;
            const bid = currentBatchGroup.batch_id || '';
            window.location.href = '/detect?gradient=' + encodeURIComponent(bid);
        });
    }

    // Merge selected rows into one batch (retro-active grouping).
    const mergeBtn = $('batch-merge-btn');
    if (mergeBtn) {
        mergeBtn.addEventListener('click', async () => {
            if (selected.size < 2) return;
            const name = window.prompt('给这批任务起个名字（可留空）', '') || '';
            try {
                await apiFetch('/api/batch/group', {
                    method: 'POST',
                    body: JSON.stringify({ task_ids: Array.from(selected), name }),
                });
                Toast.success('已合并为一个批次');
                load(false);
            } catch (e) { Toast.error(e.message || '合并失败'); }
        });
    }

    // ---- filters / pagination ----
    els.applyFilter.addEventListener('click', () => {
        state.q = els.q.value.trim();
        state.status = els.status.value;
        state.dateFrom = els.dateFrom.value;
        state.dateTo = els.dateTo.value;
        state.offset = 0;
        load(false);
    });
    els.q.addEventListener('keydown', (e) => {
        if (e.key === 'Enter') els.applyFilter.click();
    });
    els.pagePrev.addEventListener('click', () => {
        if (state.offset >= pageSize) {
            state.offset -= pageSize;
            load();
        }
    });
    els.pageNext.addEventListener('click', () => {
        if (state.offset + pageSize < state.total) {
            state.offset += pageSize;
            load();
        }
    });
    const pageSizeSel = $('page-size');
    if (pageSizeSel) {
        pageSizeSel.value = String(pageSize);
        pageSizeSel.addEventListener('change', () => {
            pageSize = Number(pageSizeSel.value) || PAGE_SIZE;
            state.offset = 0;
            writeHdPrefs({ pageSize });
            load();
        });
    }
    const pageJump = $('page-jump');
    if (pageJump) {
        const go = () => {
            const pages = Math.max(1, Math.ceil(state.total / pageSize));
            const v = parseInt(pageJump.value, 10);
            if (!Number.isFinite(v)) return;
            const target = Math.min(pages, Math.max(1, v));
            state.offset = (target - 1) * pageSize;
            load();
        };
        pageJump.addEventListener('change', go);
        pageJump.addEventListener('keydown', (e) => {
            if (e.key === 'Enter') { e.preventDefault(); go(); }
        });
    }
    els.refreshBtn.addEventListener('click', () => load(false));

    // ---- batch select / delete / download ----
    els.selectAll.addEventListener('change', (e) => {
        selected.clear();
        const on = e.target.checked;
        // batch rows: ticking a row selects every video inside it
        document.querySelectorAll('#history-list .group-check')
            .forEach((c) => { c.checked = on; });
        if (on) {
            (state.groups || []).forEach((g) => (g.videos || [])
                .forEach((v) => selected.add(v.task_id)));
        }
        // flat task cards (fallback / single-video rows)
        document.querySelectorAll('#history-list .task-check').forEach((c) => {
            c.checked = on;
            if (on) selected.add(c.value);
        });
        updateBatchBar();
    });

    /* ---- 批量下载（视频任务 / 识别记录共用弹窗） ---- */
    const dlBatchModal = $('dl-batch-modal');
    const dlBatchBody = $('dl-batch-body');
    let dlBatchMode = 'video';
    let dlBatchIds = [];

    function renderDlBatch() {
        const n = dlBatchIds.length;
        if (dlBatchMode === 'video') {
            dlBatchBody.innerHTML = `
                <div class="fe-hint"><i class="fas fa-circle-info"></i>
                    <div>将选中的 <b>${n}</b> 个视频任务打包成一个 ZIP，JPEG 帧与裁剪图可直接使用。</div></div>
                <div class="space-y-1.5">
                    <label class="flex items-center gap-2 cursor-pointer">
                        <input type="radio" name="dl-batch-layout" value="grouped" class="accent-emerald-500" checked>
                        <span class="text-xs">每个视频一个文件夹（帧 + 裁剪 + 元数据）</span>
                    </label>
                    <label class="flex items-center gap-2 cursor-pointer">
                        <input type="radio" name="dl-batch-layout" value="flat" class="accent-emerald-500">
                        <span class="text-xs">全部平铺在一个文件夹</span>
                    </label>
                </div>
                <label class="flex items-center gap-2 text-xs cursor-pointer">
                    <input type="checkbox" id="dl-batch-cropclass" class="accent-emerald-500">
                    裁剪图按类别分文件夹（不勾选则与帧一起平铺）
                </label>`;
        } else {
            dlBatchBody.innerHTML = `
                <div class="fe-hint"><i class="fas fa-circle-info"></i>
                    <div>将选中的 <b>${n}</b> 条识别记录打包成一个 ZIP。</div></div>
                <div class="space-y-1.5">
                    <label class="flex items-center gap-2 cursor-pointer">
                        <input type="radio" name="dl-batch-mode" value="crops" class="accent-emerald-500" checked>
                        <span class="text-xs">仅裁剪图（<b>全部平铺</b>在一个 crops/ 文件夹，重名自动加后缀）</span>
                    </label>
                    <label class="flex items-center gap-2 cursor-pointer">
                        <input type="radio" name="dl-batch-mode" value="all" class="accent-emerald-500">
                        <span class="text-xs">全部内容（每条记录一个文件夹：裁剪按类别 + 标注 + YOLO 标签）</span>
                    </label>
                </div>`;
        }
    }

    window.openBatchDownload = function openBatchDownload(mode, ids) {
        if (!ids || !ids.length) return;
        dlBatchMode = mode === 'detect' ? 'detect' : 'video';
        dlBatchIds = ids;
        renderDlBatch();
        dlBatchModal.classList.remove('hidden');
        dlBatchModal.classList.add('flex');
    };

    $('dl-batch-close').addEventListener('click', () => {
        dlBatchModal.classList.add('hidden');
        dlBatchModal.classList.remove('flex');
    });
    $('dl-batch-cancel').addEventListener('click', () => {
        dlBatchModal.classList.add('hidden');
        dlBatchModal.classList.remove('flex');
    });
    dlBatchModal.addEventListener('click', (e) => {
        if (e.target === dlBatchModal) {
            dlBatchModal.classList.add('hidden');
            dlBatchModal.classList.remove('flex');
        }
    });
    $('dl-batch-ok').addEventListener('click', () => {
        if (!dlBatchIds.length) return;
        if (dlBatchMode === 'video') {
            const flat = (document.querySelector('input[name="dl-batch-layout"]:checked') || {}).value === 'flat';
            const ccEl = $('dl-batch-cropclass');
            const qs = new URLSearchParams({
                task_ids: dlBatchIds.join(','),
                flat: flat ? '1' : '0',
                crop_classify: ccEl && ccEl.checked ? '1' : '0',
            });
            triggerDownload(apiUrl('/api/batch/download?' + qs.toString()));
        } else {
            const mode = (document.querySelector('input[name="dl-batch-mode"]:checked') || {}).value || 'crops';
            const qs = new URLSearchParams({
                ids: dlBatchIds.join(','),
                mode,
                layout: mode === 'all' ? 'class' : 'flat',
            });
            triggerDownload(apiUrl('/api/detect/jobs/batch-download?' + qs.toString()));
        }
        dlBatchModal.classList.add('hidden');
        dlBatchModal.classList.remove('flex');
        Toast.info('开始打包，记录较多时需要几秒…');
    });

    els.batchDownload.addEventListener('click', () => {
        window.openBatchDownload('video', Array.from(selected));
    });
    els.batchDelete.addEventListener('click', async () => {
        if (!selected.size) return;
        if (!await confirmAction(`确定删除选中的 ${selected.size} 条记录吗？相关文件将被永久删除。`)) return;
        try {
            const r = await apiFetch('/api/tasks/batch-delete', {
                method: 'POST',
                body: JSON.stringify({ ids: Array.from(selected) }),
            });
            Toast.success(`已删除 ${r.deleted} 条`);
            load(false);
        } catch (e) {
            Toast.error(e.message || '删除失败');
        }
    });

    // ---- exports ----
    function exportWithFilters(path) {
        const params = new URLSearchParams();
        if (state.q) params.set('q', state.q);
        if (state.status) params.set('status', state.status);
        if (state.dateFrom) params.set('date_from', state.dateFrom);
        if (state.dateTo) params.set('date_to', state.dateTo);
        window.location.href = apiUrl(path + (params.toString() ? '?' + params.toString() : ''));
    }
    els.exportCsv.addEventListener('click', () => exportWithFilters('/api/history/export-csv'));
    els.exportCropStats.addEventListener('click', () => exportWithFilters('/api/history/crop-stats-csv'));

    // ---- detail modal ----
    async function openTaskDetail(taskId) {
        currentDetailTaskId = taskId;
        els.detailModal.classList.remove('hidden');
        els.detailContent.scrollTop = 0;
        els.detailContent.innerHTML =
            '<div class="text-center py-8"><div class="spinner w-8 h-8 mx-auto mb-2"></div><p class="text-gray-500">加载中...</p></div>';
        try {
            const task = await apiFetch(`/api/task/${taskId}/details`);
            renderTaskDetail(task);
        } catch (e) {
            els.detailContent.innerHTML =
                `<div class="text-center py-8 text-red-500">加载失败: ${escapeHtml(e.message || e)}</div>`;
        }
    }

    function renderTaskDetail(task) {
        const result = task.result || {};
        const videoInfo = result.video_info || {};
        const frames = result.frames || { files: [], count: 0, timestamps: [] };
        const crops = result.crops || {};
        const cropMeta = result.crop || {};
        const stats = crops.stats || cropMeta.stats;

        els.detailTitle.textContent = task.video_filename;
        els.detailSubtitle.textContent =
            `提取于 ${formatDate(task.completed_at || task.created_at)} · ${frames.count} 帧`
            + ` · ${(result.archive || {}).size_mb || 0} MB`;
        els.detailDownload.onclick = () => {
            window.location.href = apiUrl(`/api/task/${currentDetailTaskId}/download`);
        };
        els.detailCropsBtn.classList.toggle('hidden', !(crops.count > 0));
        els.detailCropsBtn.onclick = () => openCropsGallery(currentDetailTaskId);
        els.detailReprocessBtn.classList.toggle('hidden', task.status !== 'completed');
        els.detailReprocessBtn.onclick = () => openReprocess(currentDetailTaskId);

        let html = `
            <!-- stats -->
            <div class="grid grid-cols-2 md:grid-cols-4 gap-3 mb-4">
                <div class="text-center p-3 bg-gray-50 rounded-lg">
                    <div class="text-lg font-bold text-primary-600">${frames.count}</div>
                    <div class="text-xs text-gray-500">提取帧数</div>
                </div>
                <div class="text-center p-3 bg-gray-50 rounded-lg">
                    <div class="text-lg font-bold text-primary-600">${formatDuration(videoInfo.duration)}</div>
                    <div class="text-xs text-gray-500">视频时长</div>
                </div>
                <div class="text-center p-3 bg-gray-50 rounded-lg">
                    <div class="text-lg font-bold text-primary-600">${videoInfo.resolution || '-'}</div>
                    <div class="text-xs text-gray-500">分辨率</div>
                </div>
                <div class="text-center p-3 bg-gray-50 rounded-lg">
                    <div class="text-lg font-bold text-primary-600">${videoInfo.fps || '-'} fps</div>
                    <div class="text-xs text-gray-500">帧率</div>
                </div>
            </div>

            <!-- note editor -->
            <div class="mb-4 p-3 bg-amber-50 border border-amber-200 rounded-lg">
                <label class="text-xs font-medium text-amber-800">备注（≤500 字）</label>
                <div class="flex gap-2 mt-1">
                    <input type="text" id="note-input" maxlength="500" value="${escapeHtml(task.note || '')}"
                           placeholder="给这个任务加个备注..."
                           class="flex-1 px-3 py-1.5 border border-amber-300 rounded-lg text-sm bg-white">
                    <button id="note-save" class="px-3 py-1.5 bg-amber-500 hover:bg-amber-600 text-white rounded-lg text-sm">保存</button>
                </div>
            </div>

            ${stats ? `
            <div class="mb-4 p-3 bg-emerald-50 border border-emerald-200 rounded-lg">
                <h4 class="text-sm font-semibold text-emerald-800 mb-2">
                    <i class="fas fa-chart-bar mr-1"></i>裁剪统计${stats.model ? ` · ${escapeHtml(stats.model)}` : ''}
                </h4>
                <div class="grid grid-cols-2 md:grid-cols-4 gap-2 text-sm text-emerald-800">
                    <div>检出率 <b>${((stats.detection_rate || 0) * 100).toFixed(1)}%</b></div>
                    <div>裁剪 <b>${stats.total_crops}</b> 张</div>
                    <div>平均置信度 <b>${stats.conf ? stats.conf.mean.toFixed(3) : '--'}</b></div>
                    <div>未检出帧 <b>${stats.frames_missed}</b></div>
                </div>
                <p class="text-xs text-emerald-700 mt-1">
                    ${Object.entries(stats.per_class || {})
                        .map(([k, v]) => `${escapeHtml(k)}：${v.count} 张`).join('；') || '无类别明细'}
                </p>
            </div>` : ''}

            ${(result.warnings && result.warnings.length) ? `
            <div class="mb-4 p-3 rounded-lg bg-amber-50 border border-amber-200 text-sm text-amber-800">
                <i class="fas fa-exclamation-triangle mr-1"></i>
                ${result.warnings.map((w) => `<span class="mr-2">• ${escapeHtml(w)}</span>`).join('')}
            </div>` : ''}

            <h4 class="font-medium text-gray-800 mb-3">帧预览 (${frames.count} 张)
                <span class="text-xs font-normal text-gray-400 ml-1">点击任意帧可放大 / 左右切换</span>
            </h4>
            <div id="detail-frames-host"></div>`;

        els.detailContent.innerHTML = html;

        // 帧预览分页（默认每页 24 张 · 每行 6 列，避免长列表滚动）
        const frameItems = (frames.files || []).map((filename, index) => ({
            filename, index, timestamp: (frames.timestamps || [])[index] || 0,
        }));
        const frameHost = $('detail-frames-host');
        if (frameHost) {
            if (!frameItems.length) {
                frameHost.innerHTML =
                    '<p class="text-sm text-gray-400 py-4 text-center">该任务没有已提取的帧</p>';
            } else {
                const srcOf = (it) => apiUrl(`/api/task/${currentDetailTaskId}/frame/${encodeURIComponent(it.filename)}`);
                const lbItems = frameItems.map((it) => ({
                    src: srcOf(it), title: it.filename,
                    meta: `#${it.index + 1} · ${formatDuration(it.timestamp)}`,
                    download: srcOf(it), filename: it.filename,
                }));
                mountGallery(frameHost, frameItems, (it) => `
                    <div class="relative rounded-lg overflow-hidden bg-neutral-900 aspect-video group cursor-zoom-in"
                         data-frame-lb="${it.index}" title="${escapeHtml(it.filename)}">
                        <img src="${srcOf(it)}" alt="Frame ${it.index + 1}"
                             class="w-full h-full object-contain" loading="lazy">
                        <div class="absolute inset-x-0 bottom-0 bg-gradient-to-t from-black/70 to-transparent px-2 py-1 flex items-center justify-between">
                            <span class="text-white text-xs">#${it.index + 1}</span>
                            <span class="text-white text-xs">${formatDuration(it.timestamp)}</span>
                        </div>
                    </div>`, 24, 6);
                frameHost.addEventListener('click', (e) => {
                    const cell = e.target.closest('[data-frame-lb]');
                    if (!cell) return;
                    Lightbox.open(lbItems, Number(cell.dataset.frameLb));
                });
            }
        }
        $('note-save').addEventListener('click', async () => {
            const note = $('note-input').value;
            try {
                await apiFetch(`/api/task/${currentDetailTaskId}`, {
                    method: 'PATCH',
                    body: JSON.stringify({ note }),
                });
                Toast.success('备注已保存');
                $('note-input').value = note;
            } catch (e) {
                Toast.error(e.message || '保存失败');
            }
        });
    }

    els.closeDetailBtn.addEventListener('click', closeDetail);
    els.detailModal.addEventListener('click', (e) => {
        if (e.target === els.detailModal) closeDetail();
    });
    els.detailDelete.addEventListener('click', async () => {
        if (currentDetailTaskId) {
            await deleteTask(currentDetailTaskId);
            closeDetail();
        }
    });

    function closeDetail() {
        els.detailModal.classList.add('hidden');
        currentDetailTaskId = null;
    }

    async function deleteTask(taskId, cardElement) {
        if (!await confirmAction('确定要删除这条记录吗？相关的所有图片和压缩包将被永久删除，无法恢复。')) return;
        try {
            await apiFetch(`/api/task/${taskId}`, { method: 'DELETE' });
            Toast.success('已删除');
            if (cardElement) {
                cardElement.remove();
                // a card inside the batch modal does not empty the main list
                const inModal = batchModal && batchModal.contains(cardElement);
                if (inModal) {
                    if (!batchModalBody.children.length) closeBatchModal();
                    load(false);
                } else if (!els.list.children.length) {
                    load(false);
                }
            } else {
                load(false);
            }
        } catch (e) { /* error toast already shown */ }
    }

    // ---- crops gallery ----
    async function openCropsGallery(taskId) {
        els.cropsGalleryGrid.innerHTML =
            '<div class="text-center py-8"><div class="spinner w-8 h-8 mx-auto mb-2"></div>加载中...</div>';
        els.cropsGalleryModal.classList.remove('hidden');
        els.cropsGalleryContent.scrollTop = 0;
        try {
            const data = await apiFetch(`/api/task/${taskId}/crops`);
            els.cropsGalleryTitle.textContent =
                `裁剪图预览（共 ${data.count} 张${data.model ? ' · ' + data.model : ''}）`;
            els.cropsGalleryCount.textContent = data.count;
            const files = data.files || [];
            if (!files.length) {
                els.cropsGalleryGrid.className = '';
                els.cropsGalleryGrid.innerHTML =
                    '<div class="text-center py-8 text-gray-500">没有裁剪图（未检出目标区域）</div>';
                return;
            }
            const srcOf = (name) => apiUrl(`/api/task/${taskId}/crop-file/`
                + name.split('/').map(encodeURIComponent).join('/'));
            const lbItems = files.map((name) => ({
                src: srcOf(name), title: name, meta: '裁剪图',
                download: srcOf(name), filename: name.split('/').pop(),
            }));
            // 分页渲染，避免几百张裁剪图一次全塞进弹窗
            els.cropsGalleryGrid.className = '';
            mountGallery(els.cropsGalleryGrid, files, (name, k) => `
                <div class="relative group rounded-lg overflow-hidden bg-neutral-900 cursor-zoom-in"
                     data-crop-lb="${k}" title="${escapeHtml(name)}">
                    <img src="${srcOf(name)}" class="w-full h-auto object-contain" loading="lazy" alt="crop">
                    <div class="absolute inset-x-0 bottom-0 bg-gradient-to-t from-black/70 to-transparent px-2 py-1">
                        <span class="text-white text-xs">${escapeHtml(name)}</span>
                    </div>
                </div>`, 24, 4);
            els.cropsGalleryGrid.addEventListener('click', (e) => {
                const cell = e.target.closest('[data-crop-lb]');
                if (!cell) return;
                Lightbox.open(lbItems, Number(cell.dataset.cropLb));
            });
        } catch (_) {
            els.cropsGalleryGrid.className = '';
            els.cropsGalleryGrid.innerHTML =
                '<div class="text-center py-8 text-red-500">加载失败</div>';
        }
    }
    els.closeCropsGalleryBtn.addEventListener('click',
        () => els.cropsGalleryModal.classList.add('hidden'));
    els.cropsGalleryModal.addEventListener('click', (e) => {
        if (e.target === els.cropsGalleryModal) els.cropsGalleryModal.classList.add('hidden');
    });

    // ---- reprocess (online re-detect) ----
    async function loadModels() {
        if (!modelsCache) modelsCache = await apiFetch('/api/models');
        return modelsCache;
    }
    function renderClassChecks(container, model) {
        container.innerHTML = (model.class_names || []).map((c, i) => `
            <label class="inline-flex items-center px-2.5 py-1 bg-white border border-gray-200 rounded-full text-sm cursor-pointer">
                <input type="checkbox" value="${escapeHtml(c)}" ${i === 0 ? 'checked' : ''}
                       class="mr-1.5 accent-emerald-500">${escapeHtml(c)}
            </label>`).join('');
    }
    let reprocessTaskId = null;
    async function openReprocess(taskId) {
        reprocessTaskId = taskId;
        els.reprocessResult.classList.add('hidden');
        els.reprocessProgress.classList.add('hidden');
        els.reprocessPreview.innerHTML = '';
        els.reprocessModal.classList.remove('hidden');
        try {
            const data = await loadModels();
            els.reprocessModel.innerHTML = data.models.map((m) => `
                <option value="${m.id}" ${m.default ? 'selected' : ''}>
                    ${escapeHtml(m.name)}${m.default ? '（默认）' : ''}
                </option>`).join('');
            const m = data.models.find((x) => x.id === els.reprocessModel.value) || data.models[0];
            renderClassChecks(els.reprocessClasses, m);
        } catch (_) {
            Toast.error('加载模型列表失败');
        }
    }
    els.reprocessModel.addEventListener('change', () => {
        if (modelsCache) {
            const m = modelsCache.models.find((x) => x.id === els.reprocessModel.value) || modelsCache.models[0];
            renderClassChecks(els.reprocessClasses, m);
        }
    });
    els.closeReprocessBtn.addEventListener('click',
        () => els.reprocessModal.classList.add('hidden'));
    els.reprocessModal.addEventListener('click', (e) => {
        if (e.target === els.reprocessModal) els.reprocessModal.classList.add('hidden');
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
                classes: Array.from(els.reprocessClasses.querySelectorAll('input:checked'))
                    .map((c) => c.value).join(','),
                mode: els.reprocessMode.value,
                margin: toNumber(els.reprocessMargin.value, 0),
                conf: parseFloat(els.reprocessConf.value) || 0.35,
                annotate: els.reprocessAnnotate.checked,
                enhance: els.reprocessEnhance.checked,
                max_frames: parseInt(els.reprocessMaxFrames.value, 10) || 100,
            };
            const r = await apiFetch(`/api/task/${reprocessTaskId}/reprocess-crop`, {
                method: 'POST', body: JSON.stringify(body),
            });
            renderReprocessResult(r);
        } catch (err) {
            els.reprocessStatus.textContent = '识别失败：' + (err.message || err);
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

    // ---- data backup / restore ----
    const backupModal = $('backup-modal');
    const backupList = $('backup-list');
    const backupCreate = $('backup-create');
    const backupCreateState = $('backup-create-state');

    function openBackup() {
        backupModal.classList.remove('hidden');
        loadBackups();
    }
    function closeBackup() {
        backupModal.classList.add('hidden');
    }
    $('backup-btn').addEventListener('click', openBackup);
    $('backup-close').addEventListener('click', closeBackup);
    $('backup-close2').addEventListener('click', closeBackup);
    backupModal.addEventListener('click', (e) => {
        if (e.target === backupModal) closeBackup();
    });

    async function loadBackups() {
        try {
            const r = await apiFetch('/api/backup/list');
            const list = r.backups || [];
            if (!list.length) {
                backupList.innerHTML =
                    '<p class="text-xs text-gray-400 py-3 text-center">还没有备份，点击上方「立即创建备份」</p>';
                return;
            }
            backupList.innerHTML = list.map((b) => `
                <div class="flex items-center gap-2 border border-gray-200 rounded-lg px-3 py-2">
                    <i class="fas fa-file-zipper text-gray-400"></i>
                    <div class="flex-1 min-w-0">
                        <p class="text-xs fe-mono truncate">${escapeHtml(b.name)}</p>
                        <p class="text-[10px] text-gray-400">${escapeHtml(b.created_at)} · ${b.size_mb} MB</p>
                    </div>
                    <a class="fe-btn ghost xs" href="${apiUrl('/api/backup/' + encodeURIComponent(b.name) + '/download')}">
                        <i class="fas fa-download"></i>下载</a>
                    <button class="fe-btn ghost xs" data-restore="${escapeHtml(b.name)}">
                        <i class="fas fa-rotate-left"></i>恢复</button>
                    <button class="fe-btn danger xs" data-del-bk="${escapeHtml(b.name)}">
                        <i class="fas fa-trash-alt"></i></button>
                </div>`).join('');
            backupList.querySelectorAll('[data-restore]').forEach((btn) => {
                btn.addEventListener('click', async () => {
                    if (!await confirmAction(
                        `确定用备份「${btn.dataset.restore}」恢复当前数据吗？\n\n`
                        + '恢复前会自动把当前数据再备份一次（pre_restore_*.zip），误恢复也能找回。')) return;
                    try {
                        const r = await apiFetch(`/api/backup/${encodeURIComponent(btn.dataset.restore)}/restore`, {
                            method: 'POST',
                        });
                        Toast.success(r.message || '恢复完成');
                        loadBackups();
                    } catch (err) { /* apiFetch 已提示 */ }
                });
            });
            backupList.querySelectorAll('[data-del-bk]').forEach((btn) => {
                btn.addEventListener('click', async () => {
                    if (!await confirmAction(`删除备份文件「${btn.dataset.delBk}」？`)) return;
                    try {
                        await apiFetch(`/api/backup/${encodeURIComponent(btn.dataset.delBk)}`, {
                            method: 'DELETE',
                        });
                        Toast.success('已删除备份');
                        loadBackups();
                    } catch (err) { /* apiFetch 已提示 */ }
                });
            });
        } catch (err) {
            backupList.innerHTML =
                `<p class="text-xs text-red-400 py-3 text-center">加载备份列表失败：${escapeHtml(err.message || err)}</p>`;
        }
    }

    backupCreate.addEventListener('click', async () => {
        backupCreate.disabled = true;
        backupCreateState.textContent = '正在打包…';
        const t0 = Date.now();
        try {
            await apiFetch('/api/backup', { method: 'POST' });
            // 大目录打包需要一点时间，轮询后台状态直到完成
            for (;;) {
                await new Promise((r) => setTimeout(r, 1200));
                const st = await apiFetch('/api/backup/status');
                const secs = Math.round((Date.now() - t0) / 1000);
                if (!st.running) {
                    if (st.error) throw new Error(st.error);
                    backupCreateState.textContent = st.files
                        ? `打包完成，共 ${st.files} 个文件`
                        : '打包完成';
                    break;
                }
                backupCreateState.textContent = `正在打包… ${secs}s`
                    + (st.files ? `（已写入 ${st.files} 个文件）` : '');
            }
            Toast.success('备份创建完成，可点击「下载」保存到任意位置');
            loadBackups();
        } catch (err) {
            backupCreateState.textContent = '';
            Toast.error(err.message || '备份失败');
        } finally {
            backupCreate.disabled = false;
        }
    });

    // ---- keyboard ----
    document.addEventListener('keydown', (e) => {
        if (e.key !== 'Escape') return;
        if (batchModal && !batchModal.classList.contains('hidden')) closeBatchModal();
        if (!els.detailModal.classList.contains('hidden')) closeDetail();
        if (!els.cropsGalleryModal.classList.contains('hidden')) els.cropsGalleryModal.classList.add('hidden');
        if (!els.reprocessModal.classList.contains('hidden')) els.reprocessModal.classList.add('hidden');
    });

    // Deep link from the upload page: /history?batch=<id> opens that batch.
    load().then(() => {
        const wanted = new URLSearchParams(window.location.search).get('batch');
        if (!wanted) return;
        const group = (state.groups || []).find((g) => g.batch_id === wanted);
        if (group) openBatchModal(group);
        else apiFetch('/api/batch/' + encodeURIComponent(wanted))
            .then((g) => openBatchModal(g))
            .catch(() => { /* batch gone */ });
    });
});
