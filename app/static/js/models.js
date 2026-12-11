/**
 * Model library: upload/list/delete/set-default YOLO weights.
 */
document.addEventListener('DOMContentLoaded', () => {
    const $ = (id) => document.getElementById(id);
    const els = {
        file: $('model-file'), name: $('model-name'), classes: $('model-classes'),
        imgsz: $('model-imgsz'), uploadBtn: $('model-upload-btn'),
        list: $('model-list'),
    };

    function escapeHtml(s) {
        return String(s).replace(/[&<>"']/g, (c) => ({
            '&': '&amp;', '<': '&lt;', '>': '&gt;',
            '"': '&quot;', "'": '&#39;',
        }[c]));
    }

    async function load() {
        els.list.innerHTML =
            '<div class="text-center py-6 text-gray-400"><div class="spinner w-6 h-6 mx-auto mb-2"></div>加载中...</div>';
        try {
            const data = await apiFetch('/api/models');
            if (data.pt_supported === false) {
                els.list.innerHTML = `
                    <div class="fe-hint warn mb-3"><i class="fas fa-triangle-exclamation"></i>
                        <div>当前为<b>小体积纯 CPU 版</b>：未内置 .pt 转换引擎。
                            请直接上传 <b>.onnx</b> 权重文件（.pt 转 .onnx 请在完整版或开发机完成后再上传）。</div>
                    </div>`;
            }
            render(data.models);
        } catch (err) {
            els.list.innerHTML =
                `<div class="text-center py-6 text-red-500">加载失败：${escapeHtml(err.message || err)}</div>`;
        }
    }

    function render(models) {
        if (!models.length) {
            els.list.innerHTML = '<div class="text-center py-6 text-gray-400">暂无模型</div>';
            return;
        }
        els.list.innerHTML = models.map((m) => {
            const badge = m.is_builtin
                ? '<span class="fe-badge gray">内置</span>'
                : '<span class="fe-badge green">自定义</span>';
            const def = m.default
                ? '<span class="fe-badge blue">默认使用</span>' : '';
            const warn = m.warning
                ? `<p class="text-xs text-amber-600 mt-1"><i class="fas fa-exclamation-triangle mr-1"></i>${escapeHtml(m.warning)}</p>` : '';
            return `
            <div class="border border-gray-200 rounded-xl p-4 hover:border-gray-300 transition-colors">
                <div class="flex items-center justify-between gap-2 flex-wrap">
                    <span class="text-sm font-medium text-gray-800 truncate flex items-center gap-2">
                        ${badge}<span>${escapeHtml(m.name)}</span>${def}
                    </span>
                    <span class="text-xs text-gray-400 shrink-0">${m.size_mb || '--'} MB</span>
                </div>
                <div class="mt-2 flex flex-wrap gap-2">
                    <span class="fe-chip">类别：${escapeHtml((m.class_names || []).join(' / '))}</span>
                    <span class="fe-chip">格式：${m.format}</span>
                    <span class="fe-chip">输入：${m.imgsz}</span>
                    <span class="fe-chip">创建：${escapeHtml(m.created_at || '')}</span>
                </div>
                ${warn}
                <div class="mt-3 flex gap-2">
                    ${m.is_builtin ? `
                        <span class="text-xs text-gray-400 flex items-center gap-1">
                            <i class="fas fa-lock"></i>内置模型不可删除；若要换模型请上传自定义权重后设为默认
                        </span>
                    ` : `
                        <button type="button" class="m-set-default fe-btn ghost sm"
                                data-id="${m.id}"
                                data-tip-title="设为默认"
                                data-tip="设为默认后，「提取帧」与「在线识别」在不手动选择模型时都会使用它。">设为默认</button>
                        <button type="button" class="m-delete fe-btn danger sm"
                                data-id="${m.id}" data-name="${escapeHtml(m.name)}"
                                data-tip-title="删除模型"
                                data-tip="会同时删除权重文件。已经用该模型跑过的历史记录不受影响（结果已保存）。">删除</button>
                    `}
                </div>
            </div>`;
        }).join('');
        // 新插入的节点需要重新绑定参数提示气泡
        Tooltip.bind(els.list);
    }

    els.uploadBtn.addEventListener('click', async () => {
        if (!els.file.files.length) {
            Toast.error('请先选择权重文件');
            return;
        }
        els.uploadBtn.disabled = true;
        els.uploadBtn.innerHTML = '<i class="fas fa-spinner fa-spin mr-1"></i>上传中...';
        try {
            const form = new FormData();
            form.append('model', els.file.files[0]);
            form.append('name', els.name.value.trim());
            form.append('class_names', els.classes.value.trim());
            form.append('imgsz', els.imgsz.value);
            const r = await apiFetch('/api/models/upload', { method: 'POST', body: form });
            Toast.success(`模型「${r.model.name}」注册成功（${r.model.format}，${r.model.n_classes} 类）`);
            els.file.value = '';
            els.name.value = '';
            els.classes.value = '';
            await load();
        } catch (err) {
            Toast.error('上传失败：' + (err.message || err));
        } finally {
            els.uploadBtn.disabled = false;
            els.uploadBtn.innerHTML = '<i class="fas fa-upload mr-1"></i>上传并注册模型';
        }
    });

    els.list.addEventListener('click', async (e) => {
        const setBtn = e.target.closest('.m-set-default');
        if (setBtn) {
            try {
                await apiFetch(`/api/models/${setBtn.dataset.id}/default`, { method: 'POST' });
                Toast.success('已设为默认模型');
                await load();
            } catch (err) {
                Toast.error(err.message || '操作失败');
            }
            return;
        }
        const delBtn = e.target.closest('.m-delete');
        if (delBtn) {
            if (!await confirmAction(`确定删除模型「${delBtn.dataset.name}」吗？模型文件将被删除。`)) return;
            try {
                await apiFetch(`/api/models/${delBtn.dataset.id}`, { method: 'DELETE' });
                Toast.success('模型已删除');
                await load();
            } catch (err) {
                Toast.error(err.message || '删除失败');
            }
        }
    });

    load();
});
