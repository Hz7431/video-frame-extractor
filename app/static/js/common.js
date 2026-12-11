/**
 * Common utilities for Video Frame Extractor
 */

// Resolve an API path under the (possibly prefixed) blueprint root.
function apiUrl(path) {
    const base = (window.FE_CONFIG && window.FE_CONFIG.base) || '/';
    return base.replace(/\/$/, '') + (path.startsWith('/') ? path : '/' + path);
}
window.apiUrl = apiUrl;

// HTML-escape untrusted text before injecting it into innerHTML.
function escapeHtml(s) {
    return String(s == null ? '' : s).replace(/[&<>"']/g, (c) => ({
        '&': '&amp;', '<': '&lt;', '>': '&gt;',
        '"': '&quot;', "'": '&#39;',
    }[c]));
}
window.escapeHtml = escapeHtml;

// Toast notification system
const Toast = {
    show(message, type = 'info', duration = 4000) {
        const container = document.getElementById('toast-container');
        const toast = document.createElement('div');

        const icons = {
            success: 'fa-check-circle text-green-500',
            error: 'fa-exclamation-circle text-red-500',
            warning: 'fa-exclamation-triangle text-yellow-500',
            info: 'fa-info-circle text-blue-500'
        };

        const bgColors = {
            success: 'bg-green-50 border-green-200',
            error: 'bg-red-50 border-red-200',
            warning: 'bg-yellow-50 border-yellow-200',
            info: 'bg-blue-50 border-blue-200'
        };

        toast.className = `toast flex items-center p-3 rounded-lg shadow-lg border ${bgColors[type]} max-w-sm`;
        toast.innerHTML = `
            <i class="fas ${icons[type]} mr-3 text-lg"></i>
            <span class="text-gray-800 text-sm flex-1">${escapeHtml(message)}</span>
            <button class="ml-2 text-gray-400 hover:text-gray-600 transition-colors" onclick="this.parentElement.remove()">
                <i class="fas fa-times"></i>
            </button>
        `;

        container.appendChild(toast);

        if (duration > 0) {
            setTimeout(() => {
                toast.classList.add('removing');
                setTimeout(() => toast.remove(), 300);
            }, duration);
        }

        return toast;
    },

    success(msg, duration) { return this.show(msg, 'success', duration); },
    error(msg, duration) { return this.show(msg, 'error', duration); },
    warning(msg, duration) { return this.show(msg, 'warning', duration); },
    info(msg, duration) { return this.show(msg, 'info', duration); }
};

// Format file size
function formatFileSize(bytes) {
    if (bytes === 0) return '0 B';
    const k = 1024;
    const sizes = ['B', 'KB', 'MB', 'GB'];
    const i = Math.floor(Math.log(bytes) / Math.log(k));
    return parseFloat((bytes / Math.pow(k, i)).toFixed(1)) + ' ' + sizes[i];
}

// Format duration
function formatDuration(seconds) {
    if (!seconds) return '--:--';
    const mins = Math.floor(seconds / 60);
    const secs = Math.floor(seconds % 60);
    if (mins < 60) {
        return `${mins}:${secs.toString().padStart(2, '0')}`;
    }
    const hours = Math.floor(mins / 60);
    const minsRemain = mins % 60;
    return `${hours}:${minsRemain.toString().padStart(2, '0')}:${secs.toString().padStart(2, '0')}`;
}

// Format date
function formatDate(isoString) {
    if (!isoString) return '';
    const date = new Date(isoString);
    const now = new Date();
    const diff = (now - date) / 1000;

    if (diff < 60) return '刚刚';
    if (diff < 3600) return `${Math.floor(diff / 60)} 分钟前`;
    if (diff < 86400) return `${Math.floor(diff / 3600)} 小时前`;
    if (diff < 604800) return `${Math.floor(diff / 86400)} 天前`;

    return date.toLocaleDateString('zh-CN', {
        year: 'numeric',
        month: '2-digit',
        day: '2-digit',
        hour: '2-digit',
        minute: '2-digit'
    });
}

// Precise timestamp (YYYY-MM-DD HH:mm:ss) for tables.
function formatDateTime(isoString) {
    if (!isoString) return '';
    const d = new Date(isoString);
    if (Number.isNaN(d.getTime())) return String(isoString);
    const p = (n) => String(n).padStart(2, '0');
    return `${d.getFullYear()}-${p(d.getMonth() + 1)}-${p(d.getDate())} `
        + `${p(d.getHours())}:${p(d.getMinutes())}:${p(d.getSeconds())}`;
}

// API helper with error handling
async function apiFetch(url, options = {}) {
    try {
        // A string body is always JSON here.  fetch() would otherwise label it
        // text/plain, and Flask's request.get_json() then returns null -- the
        // server would see an EMPTY body and every JSON POST (gradient items,
        // saved concentrations, detect options...) would be silently ignored.
        const isJsonBody = typeof options.body === 'string';
        const headers = {
            'X-Requested-With': 'XMLHttpRequest',
            ...(isJsonBody ? { 'Content-Type': 'application/json' } : {}),
            ...options.headers
        };
        const response = await fetch(apiUrl(url), { ...options, headers });

        const data = await response.json().catch(() => ({}));

        if (response.status === 401) {
            // Session expired / not logged in: send the user to the login
            // page and come back here afterwards.  Mark the error silent so
            // we do not flash a toast on top of the redirect.
            const next = encodeURIComponent(
                window.location.pathname + window.location.search);
            window.location.href = apiUrl('/login?next=' + next);
            const authError = new Error(data.error || '请先登录');
            authError.silent = true;
            throw authError;
        }

        if (!response.ok) {
            throw new Error(data.error || `HTTP ${response.status}`);
        }

        return data;
    } catch (error) {
        if (error.name === 'AbortError' || error.silent) throw error;
        Toast.error(error.message || '请求失败，请重试');
        throw error;
    }
}

// Confirmation dialog helper
function confirmAction(message) {
    return new Promise((resolve) => {
        if (window.confirm(message)) {
            resolve(true);
        } else {
            resolve(false);
        }
    });
}

// Trigger a browser download for a URL (no navigation, keeps page state).
function triggerDownload(url, filename) {
    const a = document.createElement('a');
    a.href = url;
    a.download = filename || '';
    a.style.display = 'none';
    document.body.appendChild(a);
    a.click();
    setTimeout(() => a.remove(), 0);
}

// Copy text to the clipboard; resolves to a boolean.
async function copyText(text) {
    try {
        if (navigator.clipboard && window.isSecureContext) {
            await navigator.clipboard.writeText(text);
        } else {
            const ta = document.createElement('textarea');
            ta.value = text;
            ta.style.position = 'fixed';
            ta.style.opacity = '0';
            document.body.appendChild(ta);
            ta.select();
            document.execCommand('copy');
            ta.remove();
        }
        return true;
    } catch (err) {
        return false;
    }
}

function debounce(fn, wait = 300) {
    let t = null;
    return function (...args) {
        clearTimeout(t);
        t = setTimeout(() => fn.apply(this, args), wait);
    };
}

/* ====================================================================
 * 画廊分页挂载器
 *
 *   mountGallery(host, items, renderItem, pageSize, cols)
 *
 * 把任意图片列表切成若干页渲染到 host：
 *   - 网格列数用 .fe-grid.cN（小屏自动降列）
 *   - 底部自带常驻分页条（每页条数固定显示，不会被隐藏）
 * 返回 { redraw } 以便外部更新数据后重绘。
 * ==================================================================== */
function mountGallery(host, items, renderItem, pageSizeN, cols) {
    if (!host) return null;
    let page = 0;
    host.innerHTML = '';
    const wrap = document.createElement('div');
    host.appendChild(wrap);
    const list = items || [];
    const per = Math.max(1, pageSizeN || 24);
    const colN = Math.max(1, cols || 5);

    function draw() {
        const pages = Math.max(1, Math.ceil(list.length / per));
        page = Math.max(0, Math.min(page, pages - 1));
        const start = page * per;
        const slice = list.slice(start, start + per);
        wrap.innerHTML = `
            <div class="fe-grid c${colN}">${slice.map((it, k) => renderItem(it, start + k)).join('')}</div>
            <div class="fe-pager mt-3">
                <span class="grp text-[11px] text-gray-500">共 <b>${list.length}</b> 项 · 每页 ${per}</span>
                <span class="spacer"></span>
                <span class="info">第 <b>${page + 1}</b> / ${pages} 页</span>
                <div class="nav">
                    <button data-pg="prev">上一页</button>
                    <button data-pg="next">下一页</button>
                </div>
            </div>`;
        const prev = wrap.querySelector('[data-pg="prev"]');
        const next = wrap.querySelector('[data-pg="next"]');
        prev.disabled = page <= 0;
        next.disabled = page >= pages - 1;
        prev.addEventListener('click', () => { page -= 1; draw(); });
        next.addEventListener('click', () => { page += 1; draw(); });
    }
    draw();
    return { redraw: draw };
}

// Parse a numeric form value, falling back only when it is really empty.
// (Never use `parseFloat(x) || default`: 0 is a valid, meaningful value —
// e.g. "no extra crop margin" — and must not be replaced by the default.)
function toNumber(raw, fallback) {
    if (raw === '' || raw === null || raw === undefined) return fallback;
    const v = Number(raw);
    return Number.isFinite(v) ? v : fallback;
}

/* ====================================================================
 * 参数提示气泡 (Tooltip)
 *
 * 模板里任何带 data-tip 的元素都会自动获得悬浮/聚焦提示：
 *
 *   <span class="fe-tip-host" data-tip-title="置信度"
 *         data-tip="只保留得分高于该值的目标">?</span>
 *
 * - data-tip-title  标题（可选）
 * - data-tip        正文（必填，支持 \n 换行）
 * - data-tip-extra  底部补充小字（可选）
 * - .fe-tip-host 内部若为空，会自动补一个 "?" 圆圈图标
 * ==================================================================== */
const Tooltip = (() => {
    let pop = null;
    let current = null;

    function ensure() {
        if (pop && document.body.contains(pop)) return pop;
        pop = document.createElement('div');
        pop.id = 'fe-tip-pop';
        pop.setAttribute('role', 'tooltip');
        document.body.appendChild(pop);
        return pop;
    }

    function build(el) {
        const title = el.getAttribute('data-tip-title') || '';
        const body = el.getAttribute('data-tip') || '';
        const extra = el.getAttribute('data-tip-extra') || '';
        if (!body && !title) return false;
        ensure();
        pop.innerHTML =
            (title ? `<span class="fe-tip-title">${escapeHtml(title)}</span>` : '')
            + (body ? `<span class="fe-tip-body">${escapeHtml(body)}</span>` : '')
            + (extra ? `<span class="fe-tip-extra">${escapeHtml(extra)}</span>` : '');
        return true;
    }

    function place(el) {
        const rect = el.getBoundingClientRect();
        const box = pop.getBoundingClientRect();
        const gap = 10;
        const vw = window.innerWidth;
        const vh = window.innerHeight;

        let placement = 'bottom';
        let top = rect.bottom + gap;
        if (top + box.height > vh - 8 && rect.top - gap - box.height > 8) {
            placement = 'top';
            top = rect.top - gap - box.height;
        }
        top = Math.max(8, Math.min(top, vh - box.height - 8));

        let left = rect.left + rect.width / 2 - box.width / 2;
        left = Math.max(10, Math.min(left, vw - box.width - 10));

        pop.style.top = `${Math.round(top)}px`;
        pop.style.left = `${Math.round(left)}px`;
        pop.dataset.placement = placement;

        const arrowX = Math.max(12, Math.min(rect.left + rect.width / 2 - left,
                                              box.width - 12));
        pop.style.setProperty('--fe-arrow', `${Math.round(arrowX)}px`);
    }

    function show(el) {
        if (!build(el)) return;
        current = el;
        place(el);
        requestAnimationFrame(() => {
            if (current === el) pop.classList.add('visible');
        });
    }

    function hide() {
        current = null;
        if (pop) pop.classList.remove('visible');
    }

    function decorate(el) {
        if (!el.classList.contains('fe-tip-host')) return;
        if (el.querySelector('.fe-tip-icon')) return;
        if (el.textContent.trim() === '' || el.dataset.tipIcon === 'always') {
            const icon = document.createElement('i');
            icon.className = 'fe-tip-icon';
            icon.textContent = '?';
            el.appendChild(icon);
        }
    }

    function bind(root = document) {
        root.querySelectorAll('[data-tip]').forEach((el) => {
            decorate(el);
            if (el.dataset.tipBound === '1') return;
            el.dataset.tipBound = '1';
            el.addEventListener('mouseenter', () => show(el));
            el.addEventListener('mouseleave', hide);
            el.addEventListener('focusin', () => show(el));
            el.addEventListener('focusout', hide);
            el.addEventListener('click', (e) => {
                // Touch devices have no hover: tap toggles the bubble.
                if (current === el) { hide(); return; }
                e.preventDefault();
                show(el);
            });
            el.setAttribute('tabindex', el.getAttribute('tabindex') || '0');
        });
    }

    document.addEventListener('scroll', hide, true);
    window.addEventListener('resize', hide);

    return { bind, show, hide };
})();

/* ====================================================================
 * 图片灯箱 (Lightbox)
 *
 *   Lightbox.open([{src, title, meta, download}], startIndex)
 *
 * 支持：滚轮缩放 / 按钮缩放 / 拖拽平移 / 旋转 / 方向键切换 /
 *       Esc 关闭 / 缩略图跳转 / 一键下载当前图。
 * ==================================================================== */
const Lightbox = (() => {
    let root = null;
    let items = [];
    let index = 0;
    let scale = 1;
    let rotation = 0;
    let offsetX = 0;
    let offsetY = 0;
    let dragging = false;
    let dragStart = null;

    const MIN_SCALE = 0.2;
    const MAX_SCALE = 8;

    function build() {
        if (root && document.body.contains(root)) return root;
        root = document.createElement('div');
        root.id = 'fe-lightbox';
        root.innerHTML = `
            <div class="fe-lb-bar">
                <span class="fe-lb-title"></span>
                <span class="fe-lb-meta"></span>
                <span style="flex:1"></span>
                <button class="fe-lb-btn" data-act="zoom-out" title="缩小 (-)"><i class="fas fa-search-minus"></i></button>
                <span class="fe-lb-btn wide" data-act="reset" title="适应窗口 (0)" style="min-width:58px"><span class="fe-lb-zoom">100%</span></span>
                <button class="fe-lb-btn" data-act="zoom-in" title="放大 (+)"><i class="fas fa-search-plus"></i></button>
                <button class="fe-lb-btn" data-act="rotate" title="旋转 90° (R)"><i class="fas fa-rotate-right"></i></button>
                <button class="fe-lb-btn" data-act="download" title="下载原图"><i class="fas fa-download"></i></button>
                <button class="fe-lb-btn" data-act="close" title="关闭 (Esc)"><i class="fas fa-times"></i></button>
            </div>
            <div class="fe-lb-stage">
                <img alt="预览" draggable="false">
                <button class="fe-lb-btn" data-act="prev" title="上一张 (←)"
                        style="position:absolute;left:14px;top:50%;transform:translateY(-50%)">
                    <i class="fas fa-chevron-left"></i></button>
                <button class="fe-lb-btn" data-act="next" title="下一张 (→)"
                        style="position:absolute;right:14px;top:50%;transform:translateY(-50%)">
                    <i class="fas fa-chevron-right"></i></button>
            </div>
            <div class="fe-lb-strip"></div>`;
        document.body.appendChild(root);

        root.querySelectorAll('[data-act]').forEach((btn) => {
            btn.addEventListener('click', (e) => {
                e.stopPropagation();
                action(btn.dataset.act);
            });
        });

        const stage = root.querySelector('.fe-lb-stage');
        const img = root.querySelector('.fe-lb-stage img');

        stage.addEventListener('wheel', (e) => {
            e.preventDefault();
            zoomAt(e.deltaY < 0 ? 1.15 : 1 / 1.15);
        }, { passive: false });

        stage.addEventListener('mousedown', (e) => {
            if (e.target.closest('button')) return;
            dragging = true;
            dragStart = { x: e.clientX - offsetX, y: e.clientY - offsetY };
            stage.classList.add('dragging');
        });
        window.addEventListener('mousemove', (e) => {
            if (!dragging) return;
            offsetX = e.clientX - dragStart.x;
            offsetY = e.clientY - dragStart.y;
            paint();
        });
        window.addEventListener('mouseup', () => {
            dragging = false;
            stage.classList.remove('dragging');
        });

        stage.addEventListener('dblclick', () => {
            scale = scale > 1.2 ? 1 : 2.4;
            offsetX = offsetY = 0;
            paint();
        });

        stage.addEventListener('click', (e) => {
            if (e.target === stage) action('close');
        });

        document.addEventListener('keydown', (e) => {
            if (!root.classList.contains('open')) return;
            const keys = {
                Escape: 'close', ArrowLeft: 'prev', ArrowRight: 'next',
                '+': 'zoom-in', '=': 'zoom-in', '-': 'zoom-out',
                '0': 'reset', r: 'rotate', R: 'rotate',
            };
            const act = keys[e.key];
            if (act) {
                e.preventDefault();
                action(act);
            }
        });

        return root;
    }

    function paint() {
        const img = root.querySelector('.fe-lb-stage img');
        img.style.transform =
            `translate(${offsetX}px, ${offsetY}px) scale(${scale}) rotate(${rotation}deg)`;
        root.querySelector('.fe-lb-zoom').textContent =
            `${Math.round(scale * 100)}%`;
    }

    function zoomAt(factor) {
        scale = Math.max(MIN_SCALE, Math.min(MAX_SCALE, scale * factor));
        paint();
    }

    function currentItem() { return items[index] || {}; }

    function show(i) {
        if (!items.length) return;
        index = (i + items.length) % items.length;
        const item = currentItem();
        const img = root.querySelector('.fe-lb-stage img');
        img.src = item.src;
        scale = 1; rotation = 0; offsetX = 0; offsetY = 0;
        paint();
        root.querySelector('.fe-lb-title').textContent = item.title || '';
        root.querySelector('.fe-lb-meta').textContent = item.meta || '';
        const strip = root.querySelector('.fe-lb-strip');
        strip.style.display = items.length > 1 ? '' : 'none';
        strip.querySelectorAll('img').forEach((el, k) => {
            el.classList.toggle('active', k === index);
            if (k === index) el.scrollIntoView({ block: 'nearest', inline: 'center' });
        });
        root.querySelector('[data-act="prev"]').disabled = items.length < 2;
        root.querySelector('[data-act="next"]').disabled = items.length < 2;
    }

    function action(act) {
        switch (act) {
            case 'close': close(); break;
            case 'prev': show(index - 1); break;
            case 'next': show(index + 1); break;
            case 'zoom-in': zoomAt(1.25); break;
            case 'zoom-out': zoomAt(1 / 1.25); break;
            case 'reset': scale = 1; rotation = 0; offsetX = 0; offsetY = 0; paint(); break;
            case 'rotate': rotation = (rotation + 90) % 360; paint(); break;
            case 'download': {
                const item = currentItem();
                if (item.download || item.src) {
                    triggerDownload(item.download || item.src, item.filename);
                }
                break;
            }
            default: break;
        }
    }

    function open(list, startIndex = 0) {
        build();
        items = (list || []).filter((it) => it && it.src);
        if (!items.length) return;
        const strip = root.querySelector('.fe-lb-strip');
        strip.innerHTML = items.map((it, i) =>
            `<img src="${escapeHtml(it.src)}" data-i="${i}" alt="">`).join('');
        strip.querySelectorAll('img').forEach((el) => {
            el.addEventListener('click', () => show(Number(el.dataset.i)));
        });
        root.classList.add('open');
        document.body.style.overflow = 'hidden';
        show(startIndex);
    }

    function close() {
        if (!root) return;
        root.classList.remove('open');
        document.body.style.overflow = '';
        root.querySelector('.fe-lb-stage img').src = '';
    }

    return { open, close };
})();

// Auto-decorate tooltips on every page.
document.addEventListener('DOMContentLoaded', () => {
    Tooltip.bind(document);
    // Late-injected nodes (AJAX rendered cards) can call Tooltip.bind(node).
});

// Export for global use
window.Toast = Toast;
window.formatFileSize = formatFileSize;
window.formatDuration = formatDuration;
window.formatDate = formatDate;
window.formatDateTime = formatDateTime;
window.apiFetch = apiFetch;
window.confirmAction = confirmAction;
window.triggerDownload = triggerDownload;
window.copyText = copyText;
window.debounce = debounce;
window.toNumber = toNumber;
window.Tooltip = Tooltip;
window.Lightbox = Lightbox;
