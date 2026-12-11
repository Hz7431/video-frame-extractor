/**
 * 视频批次浓度梯度：把一次任务里提取过帧的多个视频（不同浓度）
 * 按浓度从低到高排成一张对比图。
 *
 * 数据来源：/api/gradient/batches（批次 + 每个视频的代表图与浓度）
 * 生成：POST /api/gradient/from-tasks
 * 历史：/api/gradients
 */
document.addEventListener('DOMContentLoaded', () => {
    const $ = (id) => document.getElementById(id);
    const modal = $('vgrad-modal');
    if (!modal) return;

    const els = {
        open: $('det-vgrad-open'), close: $('vgrad-close'),
        batch: $('vgrad-batch'), source: $('vgrad-source'), pick: $('vgrad-pick'),
        refresh: $('vgrad-refresh'), all: $('vgrad-all'), none: $('vgrad-none'),
        count: $('vgrad-count'), videos: $('vgrad-videos'), empty: $('vgrad-empty'),
        unit: $('vgrad-unit'), pos: $('vgrad-pos'), bg: $('vgrad-bg'),
        fs: $('vgrad-fs'), gap: $('vgrad-gap'), scale: $('vgrad-scale'),
        name: $('vgrad-name'), run: $('vgrad-run'), status: $('vgrad-status'),
        result: $('vgrad-result'), img: $('vgrad-img'), meta: $('vgrad-meta'),
        download: $('vgrad-download'),
        align: $('vgrad-align'), liquid: $('vgrad-liquid'), surface: $('vgrad-surface'),
        previewWrap: $('vgrad-preview-wrap'), preview: $('vgrad-preview'),
        previewState: $('vgrad-preview-state'),
        historyWrap: $('vgrad-history-wrap'), history: $('vgrad-history'),
    };

    let groups = [];
    let sources = [];
    let picked = new Set();      // task ids currently ticked
    let concentrationDraft = {}; // task id -> manual value being edited
    let renderedGroupId = null;  // group the cards currently belong to
    let busy = false;

    const esc = (s) => String(s == null ? '' : s).replace(/[&<>"']/g, (c) => ({
        '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;',
    }[c]));

    function show(on) {
        modal.classList.toggle('hidden', !on);
        modal.classList.toggle('flex', on);
    }

    function currentGroup() {
        const id = els.batch.value;
        return groups.find((g) => (g.batch_id || g.group_id) === id) || null;
    }

    async function loadBatches(preferBatchId) {
        els.status.textContent = '正在读取批次…';
        try {
            const qs = new URLSearchParams({
                source: els.source.value || 'auto',
                pick: els.pick.value || 'middle',
            });
            const data = await apiFetch('/api/gradient/batches?' + qs.toString());
            groups = data.groups || [];
            sources = data.sources || [];
            renderSources();
            renderBatchSelect(preferBatchId);
            renderVideos();
            els.status.textContent = groups.length
                ? '' : '没有可用批次：先在「提取帧」页一次上传多个视频。';
        } catch (e) {
            els.status.textContent = '读取批次失败：' + (e.message || e);
        }
    }

    function renderSources() {
        if (!sources.length) return;
        const cur = els.source.value || 'auto';
        els.source.innerHTML = sources.map((s) =>
            `<option value="${esc(s.value)}">${esc(s.label)}</option>`).join('');
        els.source.value = sources.some((s) => s.value === cur) ? cur : 'auto';
    }

    function renderBatchSelect(preferBatchId) {
        const prev = preferBatchId || els.batch.value;
        els.batch.innerHTML = groups.map((g) => {
            const concs = (g.concentrations || []).join(' / ');
            const label = `${g.name || '未命名批次'}（${g.video_count} 个视频`
                + (concs ? `，浓度 ${concs}` : '') + '）';
            return `<option value="${esc(g.batch_id || g.group_id)}">${esc(label)}</option>`;
        }).join('');
        if (prev && groups.some((g) => (g.batch_id || g.group_id) === prev)) {
            els.batch.value = prev;
        }
        els.empty.classList.toggle('hidden', groups.length > 0);
    }

    function renderVideos() {
        const group = currentGroup();
        const groupId = group ? (group.batch_id || group.group_id) : null;
        // Re-rendering the SAME batch (source / pick changed) must keep the
        // user's ticks; only a different batch starts from scratch.
        const sameGroup = groupId !== null && groupId === renderedGroupId;
        const prevPicked = picked;
        els.videos.innerHTML = '';
        picked = new Set();
        if (!group) { els.count.textContent = ''; renderedGroupId = null; return; }
        const videos = group.videos || [];
        videos.forEach((v) => {
            const card = document.createElement('div');
            card.className = 'border border-gray-200 rounded-xl p-2 space-y-1.5 bg-white';
            const usable = v.has_image;
            const conc = concentrationDraft[v.task_id] !== undefined
                ? concentrationDraft[v.task_id]
                : (v.concentration !== null && v.concentration !== undefined ? v.concentration : '');
            card.innerHTML = `
                <label class="block relative rounded-lg overflow-hidden bg-gray-900 aspect-[3/4] cursor-pointer">
                    ${usable
                        ? `<img src="${esc(v.image_url)}" alt="" class="w-full h-full object-contain" loading="lazy">`
                        : `<div class="w-full h-full flex items-center justify-center text-gray-500 text-xs">无代表图</div>`}
                    <input type="checkbox" class="vgrad-check absolute top-2 left-2 w-4 h-4 accent-emerald-500"
                           ${usable ? '' : 'disabled'}>
                    <span class="vgrad-rescued hidden absolute top-2 right-2 text-[10px] px-1.5 py-0.5 rounded bg-emerald-600/90 text-white"
                          title="这张代表图只框到液面，生成时已自动换成框到整支比色皿的裁剪图">已自动补全</span>
                    <span class="absolute bottom-1.5 right-1.5 text-[10px] px-1.5 py-0.5 rounded bg-black/60 text-white">
                        ${v.crops ? `裁剪 ${v.crops}` : `帧 ${v.frames}`}
                    </span>
                </label>
                <p class="text-xs text-gray-700 truncate" title="${esc(v.video_filename)}">${esc(v.video_filename)}</p>
                <div class="flex items-center gap-1">
                    <input type="number" step="any" min="0" value="${esc(conc)}"
                           class="vgrad-conc w-full px-2 py-1 border border-gray-300 rounded-lg text-xs"
                           placeholder="浓度">
                    <span class="text-[10px] text-gray-400 shrink-0">${esc(v.concentration_source === 'manual' ? '手动' : (v.concentration_source === 'filename' ? '文件名' : ''))}</span>
                </div>`;
            card.dataset.taskId = v.task_id;
            const check = card.querySelector('.vgrad-check');
            const input = card.querySelector('.vgrad-conc');
            const auto = usable && v.concentration !== null
                && v.concentration !== undefined;
            const keep = sameGroup && usable && prevPicked.has(v.task_id);
            if (auto || keep) {
                picked.add(v.task_id);
                check.checked = true;
            }
            check.addEventListener('change', () => {
                if (check.checked) picked.add(v.task_id);
                else picked.delete(v.task_id);
                updateCount();
                schedulePreview();
            });
            input.addEventListener('input', () => {
                concentrationDraft[v.task_id] = input.value;
                schedulePreview();
            });
            input.addEventListener('change', async () => {
                concentrationDraft[v.task_id] = input.value;
                try {
                    await apiFetch(`/api/task/${v.task_id}/concentration`, {
                        method: 'POST',
                        body: JSON.stringify({ concentration: input.value }),
                    });
                    v.concentration = input.value === '' ? null : Number(input.value);
                    v.concentration_source = 'manual';
                } catch (e) { /* apiFetch already toasted */ }
            });
            els.videos.appendChild(card);
        });
        renderedGroupId = groupId;
        updateCount();
        schedulePreview();
    }

    function updateCount() {
        const group = currentGroup();
        const total = group ? (group.videos || []).length : 0;
        els.count.textContent = `已选 ${picked.size} / ${total} 个视频`
            + (picked.size < 2 ? '（至少 2 个）' : '');
    }

    function collectItems() {
        const group = currentGroup();
        if (!group) return [];
        const items = [];
        (group.videos || []).forEach((v) => {
            if (!picked.has(v.task_id)) return;
            const draft = concentrationDraft[v.task_id];
            const concentration = draft !== undefined ? draft : v.concentration;
            items.push({
                task_id: v.task_id,
                concentration: concentration === '' ? null : concentration,
                source: els.source.value || 'auto',
                pick: els.pick.value || 'middle',
            });
        });
        return items;
    }

    function figureOptions() {
        return {
            unit: els.unit.value.trim(),
            label_position: els.pos.value,
            background: els.bg.value,
            font_size: Number(els.fs.value) || 30,
            gap: Number(els.gap.value) || 0,
            scale: Number(els.scale.value) || 2,
            align: els.align && !els.align.checked ? 'none' : 'cuvette',
            surface: els.surface ? !!els.surface.checked : true,
            liquid_mode: (els.liquid && els.liquid.value) || 'warm',
        };
    }

    // ---- live preview -------------------------------------------------
    let previewTimer = null;
    let previewToken = 0;

    function schedulePreview(delay) {
        clearTimeout(previewTimer);
        previewTimer = setTimeout(runPreview, delay == null ? 350 : delay);
    }

    function markRescued(upgraded) {
        const ids = new Set((upgraded || []).map((u) => u.task_id));
        els.videos.querySelectorAll('[data-task-id]').forEach((card) => {
            const badge = card.querySelector('.vgrad-rescued');
            if (badge) badge.classList.toggle('hidden', !ids.has(card.dataset.taskId));
        });
    }

    async function runPreview() {
        const items = collectItems();
        if (items.length < 2) {
            els.previewWrap.classList.add('hidden');
            els.previewState.textContent = '';
            markRescued([]);
            return;
        }
        const missing = items.filter((it) => it.concentration === null
            || it.concentration === undefined || it.concentration === '');
        if (missing.length) {
            els.previewWrap.classList.add('hidden');
            els.previewState.textContent = `还有 ${missing.length} 个视频没填浓度`;
            markRescued([]);
            return;
        }
        const token = ++previewToken;
        els.previewState.textContent = '预览中…';
        try {
            const data = await apiFetch('/api/gradient/preview', {
                method: 'POST',
                body: JSON.stringify({ items, ...figureOptions() }),
            });
            if (token !== previewToken) return;      // a newer preview won
            els.previewWrap.classList.remove('hidden');
            els.preview.src = data.url;
            markRescued(data.upgraded);
            const skipped = (data.skipped || []).length;
            let alignNote;
            if (data.align === 'none') {
                alignNote = ' · 未统一尺寸';
            } else if (data.align === 'cuvette') {
                const fb = Number(data.content_fallback) || 0;
                const cropped = Number(data.body_cropped) || 0;
                const padded = Number(data.body_padded) || 0;
                const notes = ['整支比色皿等宽等高、底边同线'];
                if (cropped) notes.push(`${cropped} 个略高已裁齐`);
                if (padded) notes.push(`${padded} 个源图缺皿口已补背景`);
                if (fb) notes.push(`${fb} 个未识别到比色皿，按整图对齐`);
                const surfaces = Number(data.surface_aligned) || 0;
                if (surfaces) notes.push(`液面已对齐 ${surfaces} 个`);
                alignNote = ' · ' + notes.join('，');
            } else {
                alignNote = ' · 面板尺寸已统一';
            }
            els.previewState.textContent =
                `${data.items} 个浓度 · ${data.width}×${data.height}px`
                + alignNote
                + ((data.upgraded || []).length
                    ? ` · ${data.upgraded.length} 个已改用完整比色皿的裁剪图` : '')
                + (skipped ? ` · 跳过 ${skipped}` : '');
        } catch (e) {
            if (token !== previewToken) return;
            els.previewState.textContent = '预览失败：' + (e.message || e);
        }
    }

    async function run() {
        const items = collectItems();
        if (items.length < 2) {
            els.status.textContent = '请至少勾选 2 个视频。';
            return;
        }
        const missing = items.filter((it) => it.concentration === null
            || it.concentration === undefined || it.concentration === '');
        if (missing.length) {
            els.status.textContent = '有视频还没填浓度，请先补上（或修改文件名后重新上传）。';
            return;
        }
        const group = currentGroup();
        busy = true;
        els.run.disabled = true;
        els.status.textContent = '正在生成梯度图，图片较多时需要几秒…';
        try {
            const body = {
                items,
                ...figureOptions(),
                name: els.name.value.trim(),
                batch_id: group ? (group.batch_id || null) : null,
            };
            const data = await apiFetch('/api/gradient/from-tasks', {
                method: 'POST', body: JSON.stringify(body),
            });
            els.result.classList.remove('hidden');
            els.img.src = apiUrl(data.url);
            els.download.href = apiUrl(data.url);
            els.download.setAttribute('download', `gradient_${data.run_id}.png`);
            const skipped = (data.skipped || []).length;
            els.meta.textContent = `${data.items} 个浓度 · ${data.width}×${data.height}px`
                + ` · 字号 ${data.font_size} · ${data.background === 'white' ? '白底' : '深色底'}`
                + (skipped ? ` · 跳过 ${skipped} 个视频` : '');
            els.status.textContent = skipped
                ? '部分视频未能参与：' + (data.skipped || [])
                    .map((s) => `${s.video_filename || s.task_id}（${s.reason}）`).join('；')
                : '生成完成';
            Toast.success('浓度梯度图已生成');
            loadHistory();
        } catch (e) {
            els.status.textContent = '生成失败：' + (e.message || e);
        } finally {
            busy = false;
            els.run.disabled = false;
        }
    }

    async function loadHistory() {
        try {
            const data = await apiFetch('/api/gradients');
            const runs = data.gradients || [];
            els.historyWrap.classList.toggle('hidden', !runs.length);
            els.history.innerHTML = runs.slice(0, 12).map((r) => `
                <div class="border border-gray-200 rounded-lg overflow-hidden">
                    <a href="${esc(apiUrl(r.url))}" target="_blank" class="block bg-gray-900 aspect-[16/6]">
                        <img src="${esc(apiUrl(r.url))}" alt="" class="w-full h-full object-contain" loading="lazy">
                    </a>
                    <div class="p-1.5 flex items-center justify-between gap-1">
                        <span class="text-[10px] text-gray-500 truncate" title="${esc(r.name || '')}">
                            ${esc(r.name || (r.created_at || ''))}
                        </span>
                        <button class="fe-btn danger xs" data-del="${esc(r.run_id)}">
                            <i class="fas fa-trash"></i>
                        </button>
                    </div>
                </div>`).join('');
            els.history.querySelectorAll('[data-del]').forEach((btn) => {
                btn.addEventListener('click', async () => {
                    if (!await confirmAction('删除这张梯度图？')) return;
                    try {
                        await apiFetch('/api/gradients/' + btn.dataset.del, { method: 'DELETE' });
                        Toast.success('已删除');
                        loadHistory();
                    } catch (e) { /* toasted */ }
                });
            });
        } catch (e) { /* history is optional */ }
    }

    // ---- events ----
    els.open.addEventListener('click', () => {
        show(true);
        loadBatches().then(loadHistory);
    });
    els.close.addEventListener('click', () => show(false));
    modal.addEventListener('click', (e) => { if (e.target === modal) show(false); });
    document.addEventListener('keydown', (e) => {
        if (e.key === 'Escape' && !modal.classList.contains('hidden')) show(false);
    });
    els.batch.addEventListener('change', renderVideos);
    els.source.addEventListener('change', () => loadBatches(els.batch.value));
    els.pick.addEventListener('change', () => loadBatches(els.batch.value));
    els.refresh.addEventListener('click', () => loadBatches(els.batch.value));
    // every figure option re-renders the preview
    [els.unit, els.fs, els.gap].forEach((el) => {
        if (el) el.addEventListener('input', () => schedulePreview());
    });
    [els.pos, els.bg, els.scale, els.liquid].forEach((el) => {
        if (el) el.addEventListener('change', () => schedulePreview());
    });
    if (els.align) {
        els.align.addEventListener('change', () => schedulePreview(0));
    }
    if (els.surface) {
        els.surface.addEventListener('change', () => schedulePreview(0));
    }
    els.all.addEventListener('click', () => {
        const group = currentGroup();
        if (!group) return;
        (group.videos || []).forEach((v) => { if (v.has_image) picked.add(v.task_id); });
        els.videos.querySelectorAll('.vgrad-check').forEach((c) => {
            if (!c.disabled) c.checked = true;
        });
        updateCount();
        schedulePreview(0);
    });
    els.none.addEventListener('click', () => {
        picked.clear();
        els.videos.querySelectorAll('.vgrad-check').forEach((c) => { c.checked = false; });
        updateCount();
        schedulePreview(0);
    });
    els.run.addEventListener('click', () => { if (!busy) run(); });

    // Deep link: /detect?gradient=<batch_id> (from the upload / history pages)
    const wanted = new URLSearchParams(window.location.search).get('gradient');
    if (wanted) {
        show(true);
        loadBatches(wanted).then(loadHistory);
    }
});
