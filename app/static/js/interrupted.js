/**
 * Startup prompt for work interrupted by a server restart.
 *
 * The recovery pass marks such tasks `interrupted` (source video kept) and
 * the history page already offers per-task 「重新处理」 buttons.  This banner
 * makes the choice explicit the first time the user comes back: continue
 * everything, look at the details, or postpone (the prompt then stays
 * hidden, tasks stay retryable).
 */
(function () {
    'use strict';

    const banner = document.getElementById('interrupted-banner');
    if (!banner) return;

    const countEl = document.getElementById('interrupted-count');
    const listEl = document.getElementById('interrupted-list');
    const retryAllBtn = document.getElementById('interrupted-retry-all');
    const toggleBtn = document.getElementById('interrupted-toggle');
    const dismissBtn = document.getElementById('interrupted-dismiss');
    const historyLink = document.getElementById('interrupted-history');

    let payload = null;

    function renderList(tasks) {
        const rows = tasks.slice(0, 12).map((t) => {
            const batch = t.batch_name ? ` · ${escapeHtml(t.batch_name)}` : '';
            const conc = (t.concentration !== null && t.concentration !== undefined)
                ? ` · 浓度 ${escapeHtml(t.concentration)}` : '';
            return `<li class="truncate">${escapeHtml(t.video_filename)}${batch}${conc}</li>`;
        });
        if (tasks.length > 12) {
            rows.push(`<li class="text-amber-600">…以及另外 ${tasks.length - 12} 个</li>`);
        }
        listEl.innerHTML = rows.join('');
    }

    function show(data) {
        payload = data;
        countEl.textContent = String(data.count);
        renderList(data.tasks || []);
        banner.classList.remove('hidden');
    }

    function hide() {
        banner.classList.add('hidden');
    }

    async function post(url, body) {
        return apiFetch(url, {
            method: 'POST',
            headers: { 'Content-Type': 'application/json' },
            body: JSON.stringify(body || {}),
        });
    }

    retryAllBtn.addEventListener('click', async () => {
        retryAllBtn.disabled = true;
        const label = retryAllBtn.innerHTML;
        retryAllBtn.innerHTML = '<i class="fas fa-spinner fa-spin mr-1"></i>正在恢复…';
        try {
            const res = await post('/api/tasks/interrupted/retry', {});
            const skipped = (res.skipped || []).length;
            Toast.success(`已重新开始处理 ${res.retried} 个任务`
                + (skipped ? `，${skipped} 个无法恢复` : ''));
            hide();
            if (historyLink) {
                window.location.href = historyLink.href;
            } else {
                window.location.reload();
            }
        } catch (err) {
            retryAllBtn.disabled = false;
            retryAllBtn.innerHTML = label;
        }
    });

    toggleBtn.addEventListener('click', () => {
        const open = listEl.classList.toggle('hidden');
        toggleBtn.textContent = open ? '查看明细' : '收起明细';
    });

    dismissBtn.addEventListener('click', async () => {
        hide();
        try {
            await post('/api/tasks/interrupted/dismiss', {});
            Toast.info('已隐藏提示；这些任务仍可在历史记录中点「重新处理」继续');
        } catch (err) {
            // Already hidden - nothing else to do.
        }
    });

    // Skip the probe on the login / register pages (no session yet).
    if (document.body.dataset.feAuth === '0') return;

    apiFetch('/api/tasks/interrupted')
        .then((data) => { if (data && data.count > 0) show(data); })
        .catch(() => { /* silent: the banner is a convenience only */ });
}());
