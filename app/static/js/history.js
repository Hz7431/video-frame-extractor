/**
 * History page JavaScript
 */

document.addEventListener('DOMContentLoaded', () => {
    const historyList = document.getElementById('history-list');
    const emptyState = document.getElementById('empty-state');
    const refreshBtn = document.getElementById('refresh-btn');
    const detailModal = document.getElementById('detail-modal');
    const closeDetailBtn = document.getElementById('close-detail-btn');
    const detailContent = document.getElementById('detail-content');
    const detailTitle = document.getElementById('detail-title');
    const detailSubtitle = document.getElementById('detail-subtitle');
    const detailDownloadBtn = document.getElementById('detail-download-btn');
    const detailDeleteBtn = document.getElementById('detail-delete-btn');

    let currentDetailTaskId = null;

    // Load history on page load
    loadHistory();

    refreshBtn.addEventListener('click', loadHistory);

    async function loadHistory() {
        refreshBtn.disabled = true;
        refreshBtn.querySelector('i').classList.add('fa-spin');
        historyList.innerHTML = `
            <div class="text-center py-16">
                <div class="spinner w-10 h-10 mx-auto mb-4"></div>
                <p class="text-gray-500">加载中...</p>
            </div>
        `;
        emptyState.classList.add('hidden');

        try {
            const data = await apiFetch('/api/history?limit=50');
            renderHistory(data.tasks);
        } catch (e) {
            historyList.innerHTML = `
                <div class="text-center py-16">
                    <div class="w-16 h-16 bg-red-100 rounded-full flex items-center justify-center mx-auto mb-4">
                        <i class="fas fa-exclamation-triangle text-red-500 text-2xl"></i>
                    </div>
                    <p class="text-red-600">加载失败: ${e.message}</p>
                </div>
            `;
        } finally {
            refreshBtn.disabled = false;
            refreshBtn.querySelector('i').classList.remove('fa-spin');
        }
    }

    function renderHistory(tasks) {
        if (!tasks || tasks.length === 0) {
            historyList.innerHTML = '';
            emptyState.classList.remove('hidden');
            return;
        }

        emptyState.classList.add('hidden');
        historyList.innerHTML = '';

        tasks.forEach(task => {
            const card = document.createElement('div');
            card.className = 'bg-white rounded-xl shadow-sm border border-gray-200 overflow-hidden card-hover fade-in cursor-pointer';
            card.addEventListener('click', (e) => {
                if (e.target.closest('a,button')) return;
                openTaskDetail(task.task_id);
            });

            const videoInfo = task.video_info || {};
            const completedDate = task.completed_at ? formatDate(task.completed_at) : formatDate(task.created_at);

            card.innerHTML = `
                <div class="flex flex-col sm:flex-row">
                    <!-- Thumbnail -->
                    <div class="sm:w-48 h-32 sm:h-auto bg-gray-100 flex-shrink-0 relative">
                        ${task.has_thumbnail ?
                            `<img src="${apiUrl(`/api/task/${task.task_id}/thumbnail`)}" alt="thumbnail"
                                  class="w-full h-full object-cover" loading="lazy">` :
                            `<div class="w-full h-full flex items-center justify-center">
                                <i class="fas fa-film text-gray-300 text-3xl"></i>
                            </div>`
                        }
                        <div class="absolute top-2 left-2 text-white text-xs px-2 py-1 rounded ${
                            task.status === 'completed' ? 'bg-black bg-opacity-60'
                            : task.status === 'failed' ? 'bg-red-500' : 'bg-gray-500'}">
                            ${task.status === 'completed' ? task.frame_count_extracted + ' 帧'
                              : task.status === 'failed' ? '失败' : '已取消'}
                        </div>
                    </div>

                    <!-- Info -->
                    <div class="flex-1 p-4 sm:p-5">
                        <div class="flex items-start justify-between">
                            <div class="flex-1 min-w-0">
                                <h3 class="font-medium text-gray-900 truncate pr-2">
                                    ${escapeHtml(task.video_filename)}
                                </h3>
                                <p class="text-sm text-gray-500 mt-1">
                                    ${completedDate}
                                </p>
                            </div>
                        </div>

                        <div class="mt-3 flex flex-wrap gap-4 text-sm text-gray-600">
                            <span class="flex items-center" title="视频时长">
                                <i class="fas fa-clock mr-1.5 text-gray-400"></i>
                                ${formatDuration(videoInfo.duration)}
                            </span>
                            <span class="flex items-center" title="分辨率">
                                <i class="fas fa-expand mr-1.5 text-gray-400"></i>
                                ${videoInfo.resolution || '-'}
                            </span>
                            <span class="flex items-center" title="压缩包大小">
                                <i class="fas fa-file-archive mr-1.5 text-gray-400"></i>
                                ${task.archive_size_mb} MB
                            </span>
                            <span class="flex items-center" title="请求帧数">
                                <i class="fas fa-sliders-h mr-1.5 text-gray-400"></i>
                                请求 ${task.frame_count_requested} 帧
                            </span>
                        </div>

                        <div class="mt-4 flex flex-wrap gap-2">
                          ${task.status === 'completed' ? `
                            <button class="view-btn inline-flex items-center px-3 py-1.5 bg-primary-50 text-primary-700 hover:bg-primary-100 rounded-lg text-sm font-medium transition-colors">
                                <i class="fas fa-eye mr-1.5"></i>查看</button>
                            <a href="${apiUrl('/api/task/' + task.task_id + '/download')}"
                               class="inline-flex items-center px-3 py-1.5 bg-gray-100 text-gray-700 hover:bg-gray-200 rounded-lg text-sm font-medium transition-colors">
                                <i class="fas fa-download mr-1.5"></i>下载</a>` : `
                            <span class="inline-flex items-center px-3 py-1.5 text-red-600 text-sm" title="${escapeHtml(task.error || '')}">
                                <i class="fas fa-exclamation-circle mr-1.5"></i>${escapeHtml((task.error || '处理失败').slice(0, 30))}
                            </span>`}
                            <button class="delete-btn inline-flex items-center px-3 py-1.5 text-red-600 hover:bg-red-50 rounded-lg text-sm font-medium transition-colors">
                                <i class="fas fa-trash mr-1.5"></i>删除</button>
                        </div>
                    </div>
                </div>
            `;

            // Button events (failed/cancelled cards have no view button: null-check)
            const viewBtn = card.querySelector('.view-btn');
            if (viewBtn) {
                viewBtn.addEventListener('click', () => openTaskDetail(task.task_id));
            }
            card.querySelector('.delete-btn').addEventListener('click', () => deleteTask(task.task_id, card));

            historyList.appendChild(card);
        });
    }

    // Task detail modal
    async function openTaskDetail(taskId) {
        currentDetailTaskId = taskId;
        detailModal.classList.remove('hidden');
        detailContent.scrollTop = 0;
        detailContent.innerHTML = `
            <div class="text-center py-8">
                <div class="spinner w-8 h-8 mx-auto mb-2"></div>
                <p class="text-gray-500">加载中...</p>
            </div>
        `;

        try {
            const task = await apiFetch(`/api/task/${taskId}/details`);
            renderTaskDetail(task);
        } catch (e) {
            detailContent.innerHTML = `<div class="text-center py-8 text-red-500">加载失败: ${e.message}</div>`;
        }
    }

    function renderTaskDetail(task) {
        const result = task.result;
        const videoInfo = result.video_info;
        const frames = result.frames;

        detailTitle.textContent = task.video_filename;
        const requested = parseInt(task.frame_count, 10) || 0;
        const shortfall = requested && frames.count < requested;
        detailSubtitle.textContent = `提取于 ${formatDate(task.completed_at)} · ${frames.count} 帧`
            + (shortfall ? `（目标 ${requested} 张）` : '')
            + ` · ${result.archive.size_mb} MB`;
        detailDownloadBtn.onclick = () => {
            window.location.href = apiUrl(`/api/task/${currentDetailTaskId}/download`);
        };

        let html = `
            <!-- Video info -->
            <div class="grid grid-cols-2 md:grid-cols-4 gap-3 mb-6">
                <div class="text-center p-3 bg-gray-50 rounded-lg">
                    <div class="text-lg font-bold text-primary-600">${frames.count}${shortfall ? `/${requested}` : ''}</div>
                    <div class="text-xs text-gray-500">提取帧数${shortfall ? '（实际/目标）' : ''}</div>
                </div>
                <div class="text-center p-3 bg-gray-50 rounded-lg">
                    <div class="text-lg font-bold text-primary-600">${formatDuration(videoInfo.duration)}</div>
                    <div class="text-xs text-gray-500">视频时长</div>
                </div>
                <div class="text-center p-3 bg-gray-50 rounded-lg">
                    <div class="text-lg font-bold text-primary-600">${videoInfo.resolution}</div>
                    <div class="text-xs text-gray-500">分辨率</div>
                </div>
                <div class="text-center p-3 bg-gray-50 rounded-lg">
                    <div class="text-lg font-bold text-primary-600">${videoInfo.fps} fps</div>
                    <div class="text-xs text-gray-500">帧率</div>
                </div>
            </div>

            ${(result.warnings && result.warnings.length) ? `
            <div class="mb-6 p-3 rounded-lg bg-amber-50 border border-amber-200 text-sm text-amber-800">
                <i class="fas fa-exclamation-triangle mr-1"></i>
                ${result.warnings.map((w) => `<span class="mr-2">• ${escapeHtml(w)}</span>`).join('')}
            </div>` : ''}

            <!-- Frame gallery -->
            <h4 class="font-medium text-gray-800 mb-3">帧预览 (${frames.count} 张)</h4>
            <div class="frame-gallery grid grid-cols-3 sm:grid-cols-4 md:grid-cols-5 lg:grid-cols-6 gap-2">
        `;

        frames.files.forEach((filename, index) => {
            const timestamp = frames.timestamps[index] || 0;
            const src = apiUrl(`/api/task/${currentDetailTaskId}/frame/${encodeURIComponent(filename)}`);
            html += `
                <a href="${src}" target="_blank" title="${filename}"
                   class="relative rounded-lg overflow-hidden bg-neutral-900 aspect-video group block cursor-zoom-in">
                    <img src="${src}"
                         alt="Frame ${index + 1}"
                         class="w-full h-full object-contain"
                         loading="lazy">
                    <div class="absolute inset-x-0 bottom-0 bg-gradient-to-t from-black/70 to-transparent px-2 py-1 flex items-center justify-between">
                        <span class="text-white text-xs">#${index + 1}</span>
                        <span class="text-white text-xs">${formatDuration(timestamp)}</span>
                    </div>
                </a>
            `;
        });

        html += '</div>';
        detailContent.innerHTML = html;
    }

    closeDetailBtn.addEventListener('click', closeDetail);
    detailModal.addEventListener('click', (e) => {
        if (e.target === detailModal) closeDetail();
    });

    function closeDetail() {
        detailModal.classList.add('hidden');
        currentDetailTaskId = null;
    }

    // Delete task
    detailDeleteBtn.addEventListener('click', async () => {
        if (currentDetailTaskId) {
            await deleteTask(currentDetailTaskId);
            closeDetail();
        }
    });

    async function deleteTask(taskId, cardElement) {
        if (!await confirmAction('确定要删除这条记录吗？相关的所有图片和压缩包将被永久删除，无法恢复。')) {
            return;
        }

        try {
            await apiFetch(`/api/task/${taskId}`, { method: 'DELETE' });
            Toast.success('已删除');
            if (cardElement) {
                cardElement.style.animation = 'fadeOut 0.3s ease-out forwards';
                setTimeout(() => {
                    cardElement.remove();
                    if (historyList.children.length === 0) {
                        emptyState.classList.remove('hidden');
                    }
                }, 300);
            } else {
                loadHistory();
            }
        } catch (e) {
            // Error already shown
        }
    }

    // Helper
    function escapeHtml(str) {
        const div = document.createElement('div');
        div.textContent = str;
        return div.innerHTML;
    }

    // Keyboard shortcut
    document.addEventListener('keydown', (e) => {
        if (e.key === 'Escape' && !detailModal.classList.contains('hidden')) {
            closeDetail();
        }
    });
});
