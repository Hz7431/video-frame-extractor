/**
 * 历史记录页 —— 「在线识别记录」标签页
 *
 * 数据来自持久化的识别任务（data/detect_jobs）。这里负责列表 / 筛选 /
 * 备注 / 批量删除 / 下载；「查看结果」深链接到 /detect?job=<id>，
 * 直接复用完整的识别结果界面（大图预览、按置信度筛选、重新打包等）。
 */
document.addEventListener('DOMContentLoaded', () => {
    const $ = (id) => document.getElementById(id);

    const STATUS_LABEL = {
        completed: ['green', '全部成功'],
        partial: ['amber', '部分成功'],
        failed: ['red', '失败'],
        running: ['blue', '识别中'],
        interrupted: ['gray', '已中断'],
    };

    const els = {
        tabs: Array.from(document.querySelectorAll('#hist-tabs .fe-tab')),
        panelVideo: $('tab-video'), panelDetect: $('tab-detect'),
        list: $('dh-list'), stats: $('dh-stats'),
        q: $('dh-q'), status: $('dh-status'),
        from: $('dh-from'), to: $('dh-to'), refresh: $('dh-refresh'),
        exportCsv: $('dh-export-csv'),
        pager: $('dh-pager'), pageInfo: $('dh-pageinfo'),
        prev: $('dh-prev'), next: $('dh-next'),
        selectAll: $('dh-select-all'), selected: $('dh-selected'),
        batchDelete: $('dh-batch-delete'),
        batchDownload: $('dh-batch-download'),
    };

    if (!els.list) return;   // 不是历史页

    const detect = {
        page: 0,
        pageSize: (() => {
            try {
                const v = Number((JSON.parse(localStorage.getItem('fe.detect.prefs.v1') || '{}') || {}).histPageSize);
                return v > 0 ? v : 15;
            } catch (err) { return 15; }
        })(),
        total: 0, jobs: [], loaded: false,
        selected: new Set(),
    };

    /* ------------------------- 标签页切换 ------------------------- */
    function showTab(name) {
        if (name !== 'detect') name = 'video';
        els.tabs.forEach((t) => t.classList.toggle('active', t.dataset.tab === name));
        els.panelVideo.classList.toggle('hidden', name !== 'video');
        els.panelDetect.classList.toggle('hidden', name !== 'detect');
        if (name === 'detect' && !detect.loaded) detect.load();
    }

    els.tabs.forEach((t) => t.addEventListener('click', () => {
        history.replaceState(null, '', `#${t.dataset.tab}`);
        showTab(t.dataset.tab);
    }));

    /* ------------------------- 数据加载 ------------------------- */
    function query(page = detect.page) {
        const p = new URLSearchParams();
        p.set('limit', detect.pageSize);
        p.set('offset', page * detect.pageSize);
        if (els.q.value.trim()) p.set('q', els.q.value.trim());
        if (els.status.value) p.set('status', els.status.value);
        if (els.from.value) p.set('date_from', els.from.value);
        if (els.to.value) p.set('date_to', els.to.value);
        return p;
    }

    detect.load = async function load() {
        detect.loaded = true;
        try {
            const data = await apiFetch(`/api/detect/jobs?${query()}`);
            detect.jobs = data.jobs || [];
            detect.total = data.total || 0;
            detect.selected.clear();
            syncSelection();
            renderStats(data.stats || {});
            renderList();
            renderPager();
        } catch (err) {
            els.list.innerHTML = `
                <div class="text-center py-12 bg-white rounded-2xl border border-gray-200">
                    <i class="fas fa-triangle-exclamation text-red-400 text-2xl mb-2"></i>
                    <p class="text-gray-500 text-sm">加载失败：${escapeHtml(err.message || err)}</p>
                </div>`;
        }
    };

    const TONES = {
        green: 'text-green-600', amber: 'text-amber-600',
        blue: 'text-primary-600', '': 'text-gray-800',
    };

    function renderStats(s) {
        const cards = [
            ['任务总数', s.jobs, ''],
            ['全部成功', s.completed, 'green'],
            ['部分 / 失败', (s.partial || 0) + (s.failed || 0), 'amber'],
            ['累计图片', s.images, 'blue'],
            ['累计裁剪', s.crops, 'green'],
        ];
        els.stats.innerHTML = cards.map(([k, v, tone]) => `
            <div class="bg-white rounded-xl border border-gray-200 p-3 text-center">
                <div class="text-2xl font-bold ${TONES[tone]}">${v || 0}</div>
                <div class="text-xs text-gray-500">${k}</div>
            </div>`).join('');
    }

    const mediaUrl = (jobId, rel) =>
        apiUrl(`/api/detect/jobs/${jobId}/media/${rel}`);

    // 缩略图加载失败时替换为占位图标，而不是留下空白裂图。
    function thumbImg(src, cls, dataLb) {
        const s = escapeHtml(src);
        const lb = dataLb ? ` data-lb="${escapeHtml(dataLb)}"` : '';
        return `<img src="${s}" class="${cls}" loading="lazy" alt="${lb ? '点击查看大图' : ''}"${lb}
                 onerror="this.outerHTML='<div class=&quot;w-14 h-14 rounded-lg bg-gray-100 flex items-center justify-center text-gray-300&quot;><i class=&quot;fas fa-image&quot;></i></div>'">`;
    }

    function renderList() {
        if (!detect.jobs.length) {
            els.list.innerHTML = `
                <div class="text-center py-16 bg-white rounded-2xl border border-gray-200">
                    <div class="w-20 h-20 bg-gray-100 rounded-full flex items-center justify-center mx-auto mb-4">
                        <i class="fas fa-search-location text-gray-400 text-4xl"></i>
                    </div>
                    <h3 class="text-lg font-medium text-gray-700">暂无匹配的识别记录</h3>
                    <p class="text-gray-500 mt-1 mb-6">上传几张图片开始第一次在线识别吧</p>
                    <a href="${apiUrl('/detect')}"
                       class="inline-flex items-center space-x-2 bg-emerald-500 hover:bg-emerald-600 text-white px-6 py-2.5 rounded-lg font-medium transition-colors">
                        <i class="fas fa-search-location"></i><span>去在线识别</span>
                    </a>
                </div>`;
            return;
        }

        els.list.innerHTML = detect.jobs.map((job) => {
            const st = STATUS_LABEL[job.status] || ['gray', job.status];
            const s = job.summary || {};
            const p = job.params || {};
            const conf = (s.conf || {}).mean;
            const checked = detect.selected.has(job.job_id) ? 'checked' : '';
            const thumbs = (job.thumbs || []).slice(0, 5);
            const names = job.image_names || [];
            return `
            <div class="bg-white rounded-2xl border border-gray-200 p-4 hover:border-gray-300 transition-colors">
                <div class="flex flex-wrap items-start gap-4">
                    <input type="checkbox" class="mt-1 accent-primary-500 shrink-0"
                           data-pick="${job.job_id}" ${checked}>
                    <div class="flex gap-1.5 shrink-0 flex-wrap">
                        ${thumbs.length
                            ? thumbs.map((t) => `
                                ${thumbImg(mediaUrl(job.job_id, t), 'w-14 h-14 object-cover rounded-lg border border-gray-100 cursor-zoom-in', `${job.job_id}|${t}`)}`)
                            : `<div class="w-14 h-14 rounded-lg bg-gray-100 flex items-center justify-center text-gray-300">
                                   <i class="fas fa-image"></i></div>`}
                    </div>
                    <div class="flex-1 min-w-[220px]">
                        <div class="flex flex-wrap items-center gap-2 mb-1.5">
                            <span class="fe-badge ${st[0]}">${st[1]}</span>
                            <span class="text-xs text-gray-500">${formatDateTime(job.created_at)}</span>
                            <span class="text-[11px] text-gray-400 fe-mono">${job.job_id.slice(0, 8)}</span>
                            <span class="fe-chip"><i class="fas fa-brain text-violet-400"></i>${escapeHtml(job.model_name || '')}</span>
                            <span class="fe-chip">conf ${p.conf} · IoU ${p.iou} · 外扩 ${p.margin}${p.enhance ? ' · 增强' : ''}</span>
                        </div>
                        <p class="text-xs text-gray-500 truncate" title="${escapeHtml(names.join('、'))}">
                            ${escapeHtml(names.slice(0, 4).join('、') || '（无图片）')}
                            ${names.length > 4 ? ` 等 ${s.images || names.length} 张` : ''}
                        </p>
                        <div class="flex flex-wrap gap-x-3 gap-y-1 mt-1.5 text-[11.5px] text-gray-500">
                            <span><i class="fas fa-image text-gray-300 mr-1"></i>图片 ${s.images || 0}</span>
                            <span><i class="fas fa-bullseye text-blue-300 mr-1"></i>检出 ${s.total_detections || 0}</span>
                            <span><i class="fas fa-crop-simple text-emerald-300 mr-1"></i>裁剪 ${s.total_crops || 0}</span>
                            <span><i class="fas fa-star-half-stroke text-amber-300 mr-1"></i>平均置信度 ${conf != null ? conf : '-'}</span>
                        </div>
                        <input type="text" value="${escapeHtml(job.note || '')}"
                               placeholder="＋ 添加备注（自动保存）…"
                               class="mt-2 w-full px-2.5 py-1 border border-transparent hover:border-gray-200 rounded-md text-xs bg-transparent"
                               data-note="${job.job_id}">
                    </div>
                    <div class="flex flex-wrap gap-1.5 shrink-0">
                        <a class="fe-btn blue sm" href="${apiUrl('/detect')}?job=${job.job_id}">
                            <i class="fas fa-eye"></i>查看结果
                        </a>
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

        els.list.querySelectorAll('[data-note]').forEach((inp) => {
            inp.addEventListener('input', debounce(async () => {
                try {
                    await apiFetch(`/api/detect/jobs/${inp.dataset.note}`, {
                        method: 'PATCH',
                        headers: { 'Content-Type': 'application/json' },
                        body: JSON.stringify({ note: inp.value }),
                    });
                    Toast.success('备注已保存');
                } catch (err) { /* apiFetch 已提示 */ }
            }, 700));
        });

        els.list.querySelectorAll('[data-lb]').forEach((img) => {
            img.addEventListener('click', () => {
                const [jobId, rel] = img.dataset.lb.split('|');
                const job = detect.jobs.find((j) => j.job_id === jobId);
                const items = ((job && job.thumbs) || []).map((t) => ({
                    src: mediaUrl(jobId, t),
                    title: `识别任务 ${jobId.slice(0, 8)} · 标注预览`,
                }));
                const start = Math.max(0,
                    items.findIndex((it) => it.src.endsWith(rel)));
                Lightbox.open(items, start);
            });
        });

        els.list.querySelectorAll('[data-pick]').forEach((box) => {
            box.addEventListener('change', () => {
                if (box.checked) detect.selected.add(box.dataset.pick);
                else detect.selected.delete(box.dataset.pick);
                syncSelection();
            });
        });

        els.list.querySelectorAll('[data-del]').forEach((btn) => {
            btn.addEventListener('click', async () => {
                if (!await confirmAction('删除该识别记录？相关图片、裁剪图与导出文件都会被清理，且不可恢复。')) return;
                try {
                    await apiFetch(`/api/detect/jobs/${btn.dataset.del}`, { method: 'DELETE' });
                    Toast.success('已删除');
                    detect.load();
                } catch (err) { /* apiFetch 已提示 */ }
            });
        });
    }

    function syncSelection() {
        const n = detect.selected.size;
        els.selected.textContent = `已选 ${n} 项`;
        els.batchDelete.disabled = n === 0;
        els.batchDownload.disabled = n === 0;
        els.selectAll.checked = n > 0 && n === detect.jobs.length;
    }

    function renderPager() {
        const pages = Math.max(1, Math.ceil(detect.total / detect.pageSize));
        detect.page = Math.max(0, Math.min(detect.page, pages - 1));
        // 分页条常驻：只禁用按钮，绝不让「每页」等设置项跟着消失
        els.pageInfo.innerHTML =
            `第 <b>${detect.page + 1}</b> / ${pages} 页 · 共 <b>${detect.total}</b> 条记录`;
        els.prev.disabled = detect.page <= 0;
        els.next.disabled = detect.page >= pages - 1;
        const jump = $('dh-jump');
        if (jump) {
            jump.max = String(pages);
            jump.value = String(detect.page + 1);
        }
    }

    /* ------------------------- 事件绑定 ------------------------- */
    els.refresh.addEventListener('click', () => detect.load());
    els.prev.addEventListener('click', () => {
        if (detect.page > 0) { detect.page -= 1; detect.load(); }
    });
    els.next.addEventListener('click', () => { detect.page += 1; detect.load(); });
    const dhPageSize = $('dh-page-size');
    if (dhPageSize) {
        dhPageSize.value = String(detect.pageSize);
        dhPageSize.addEventListener('change', () => {
            detect.pageSize = Number(dhPageSize.value) || 15;
            detect.page = 0;
            try {
                const k = 'fe.detect.prefs.v1';
                const cur = JSON.parse(localStorage.getItem(k) || '{}') || {};
                localStorage.setItem(k, JSON.stringify({ ...cur, histPageSize: detect.pageSize }));
            } catch (err) { /* ignore */ }
            detect.load();
        });
    }
    const dhJump = $('dh-jump');
    if (dhJump) {
        const go = () => {
            const pages = Math.max(1, Math.ceil(detect.total / detect.pageSize));
            const v = parseInt(dhJump.value, 10);
            if (!Number.isFinite(v)) return;
            detect.page = Math.min(pages, Math.max(1, v)) - 1;
            detect.load();
        };
        dhJump.addEventListener('change', go);
        dhJump.addEventListener('keydown', (e) => {
            if (e.key === 'Enter') { e.preventDefault(); go(); }
        });
    }
    [els.status, els.from, els.to].forEach((el) => el.addEventListener('change', () => {
        detect.page = 0;
        detect.load();
    }));
    els.q.addEventListener('input', debounce(() => {
        detect.page = 0;
        detect.load();
    }, 400));

    els.selectAll.addEventListener('change', () => {
        detect.selected.clear();
        if (els.selectAll.checked) {
            detect.jobs.forEach((j) => detect.selected.add(j.job_id));
        }
        els.list.querySelectorAll('[data-pick]').forEach((b) => {
            b.checked = els.selectAll.checked;
        });
        syncSelection();
    });

    els.batchDelete.addEventListener('click', async () => {
        const ids = Array.from(detect.selected);
        if (!ids.length) return;
        if (!await confirmAction(
            `删除选中的 ${ids.length} 条识别记录？相关图片与导出文件都会被清理，且不可恢复。`)) return;
        try {
            const r = await apiFetch('/api/detect/jobs/batch-delete', {
                method: 'POST',
                headers: { 'Content-Type': 'application/json' },
                body: JSON.stringify({ ids }),
            });
            Toast.success(`已删除 ${r.deleted} 条记录`);
            detect.load();
        } catch (err) { /* apiFetch 已提示 */ }
    });

    // 批量下载（弹窗由 history.js 提供，两个标签页共用）
    els.batchDownload.addEventListener('click', () => {
        if (typeof window.openBatchDownload === 'function') {
            window.openBatchDownload('detect', Array.from(detect.selected));
        }
    });

    els.exportCsv.addEventListener('click', () => {
        const p = query(0);
        p.delete('limit');
        p.delete('offset');
        triggerDownload(apiUrl(`/api/detect/jobs/export-csv?${p}`));
    });

    /* ------------------------- 初始标签页 ------------------------- */
    showTab((location.hash || '').replace('#', ''));
});
