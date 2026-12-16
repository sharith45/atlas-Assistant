(() => {
    /*
     * Los elementos quedan en `window.__atlasEsc.els`: la acción siguiente los busca por su número.
     * Se devuelve por valor (returnByValue).
     */
    const A = window.__atlasEsc = window.__atlasEsc || {};
    const TOPE = __TOPE__, TOPE_TEXTO = __TOPE_TEXTO__;
    const SEL = 'a[href],button,input,textarea,select,summary,[role="button"],[role="link"],[role="tab"],' +
        '[role="menuitem"],[role="menuitemcheckbox"],[role="menuitemradio"],[role="option"],[role="row"],' +
        '[role="checkbox"],[role="radio"],[role="switch"],[role="slider"],[role="combobox"],[role="searchbox"],' +
        '[role="textbox"],[role="treeitem"],[role="gridcell"],[contenteditable=""],[contenteditable="true"],' +
        '[tabindex]:not([tabindex="-1"]),[onclick],label[for]';
    /* Contenedores: no se pulsan; si tienen nombre, sirven de rótulo de lo que llevan dentro. */
    const CAJAS = new Set(['grid', 'list', 'listbox', 'tree', 'treegrid', 'table', 'tablist', 'toolbar', 'menu', 'menubar',
        'navigation', 'region', 'group', 'rowgroup', 'main', 'banner', 'contentinfo', 'complementary', 'presentation', 'none',
        'dialog', 'alertdialog', 'application', 'document', 'feed', 'form', 'search', 'radiogroup']);
    const corto = (t, n) => String(t || '').replace(/\s+/g, ' ').trim().slice(0, n);
    const llano = (t) => String(t || '').toLowerCase().normalize('NFD').replace(/[^a-z0-9]/g, '');
    const W = innerWidth, H = innerHeight;

    const seVe = (e, r) => {
        if (r.width < 4 || r.height < 4) return false;
        if (r.bottom <= 0 || r.right <= 0 || r.top >= H || r.left >= W) return false;
        if (e.checkVisibility) {
            if (!e.checkVisibility({ checkOpacity: true, checkVisibilityCSS: true })) return false;
        } else {
            const s = getComputedStyle(e);
            if (s.visibility === 'hidden' || s.display === 'none' || s.opacity === '0') return false;
        }
        return getComputedStyle(e).pointerEvents !== 'none';
    };
    /*
     * Un elemento tapado por otra capa no admite clic: caería en lo que tiene encima.
     * Se prueba el centro y, si falla, un punto cerca de la esquina.
     */
    const alcanzable = (e, r) => {
        const pruebas = [[r.left + r.width / 2, r.top + r.height / 2], [r.left + Math.min(r.width / 2, 12), r.top + Math.min(r.height / 2, 12)]];
        for (const [px, py] of pruebas) {
            const x = Math.min(Math.max(px, 1), W - 2), y = Math.min(Math.max(py, 1), H - 2);
            const t = document.elementFromPoint(x, y);
            if (t && (t === e || e.contains(t) || t.contains(e))) return true;
        }
        return false;
    };
    const rolDe = (e) => {
        const r = e.getAttribute('role');
        if (r) return r;
        const t = e.tagName.toLowerCase();
        if (t === 'a') return 'link';
        if (t === 'input') {
            const tipo = (e.getAttribute('type') || 'text').toLowerCase();
            return ({ checkbox: 'checkbox', radio: 'radio', range: 'slider', button: 'button', submit: 'button', password: 'password' })[tipo] || 'textbox';
        }
        if (t === 'textarea' || e.isContentEditable) return 'textbox';
        if (t === 'select') return 'combobox';
        if (t === 'summary' || t === 'label') return 'button';
        return t;
    };
    const nombreDe = (e, rol) => {
        const directo = e.getAttribute('aria-label') || e.getAttribute('alt') || e.getAttribute('title') || e.getAttribute('placeholder');
        if (directo) return corto(directo, 110);
        const porId = e.getAttribute('aria-labelledby');
        if (porId) {
            const t = porId.split(/\s+/).map(i => (document.getElementById(i) || {}).innerText || '').join(' ');
            if (t.trim()) return corto(t, 110);
        }
        if (e.id) { const l = document.querySelector('label[for="' + CSS.escape(e.id) + '"]'); if (l && l.innerText.trim()) return corto(l.innerText, 110); }
        const texto = (e.innerText || '').trim();
        if (texto) return corto(texto.split('\n').map(s => s.trim()).filter(Boolean).join(' · '), 110);
        const img = e.querySelector && e.querySelector('img[alt],svg[aria-label]');
        if (img && (img.getAttribute('alt') || img.getAttribute('aria-label'))) return corto(img.getAttribute('alt') || img.getAttribute('aria-label'), 110);
        /* Un enlace vacío que cubre una tarjeta: su nombre es el texto de la tarjeta. */
        const caja = e.parentElement, cerca = caja && (caja.innerText || '').trim().split('\n').map(s => s.trim()).filter(Boolean);
        if (cerca && cerca.length && cerca.length <= 4 && cerca[0].length <= 90) return corto(cerca.join(' · '), 110);
        return '';
    };
    const estadoDe = (e) => {
        const m = [];
        if (e.disabled || e.getAttribute('aria-disabled') === 'true') m.push('desactivado');
        const c = e.getAttribute('aria-checked'); if (c === 'true' || e.checked === true) m.push('marcado');
        if (e.getAttribute('aria-selected') === 'true') m.push('elegido');
        if (e.getAttribute('aria-pressed') === 'true') m.push('pulsado');
        const x = e.getAttribute('aria-expanded'); if (x === 'true') m.push('abierto'); else if (x === 'false') m.push('cerrado');
        if (e.getAttribute('aria-current') && e.getAttribute('aria-current') !== 'false') m.push('actual');
        if (e === document.activeElement) m.push('con el cursor');
        return m;
    };

    const candidatos = new Set(document.querySelectorAll(SEL));
    const orden = [], pos = new Map();
    let fuera = 0, tapados = 0;
    const w = document.createTreeWalker(document.body || document.documentElement, NodeFilter.SHOW_ELEMENT | NodeFilter.SHOW_TEXT);
    for (let n = w.nextNode(); n; n = w.nextNode()) {
        if (n.nodeType === 1) {
            if (n.id === '__atlas_esc_hud' || !candidatos.has(n)) continue;
            const r = n.getBoundingClientRect();
            if (!seVe(n, r)) { if (r.width >= 4 && r.height >= 4 && (r.top >= H || r.bottom <= 0)) fuera++; continue; }
            const rol = rolDe(n);
            if (CAJAS.has(rol)) { const nombre = nombreDe({ getAttribute: (a) => n.getAttribute(a), id: '', innerText: '' }, rol); if (nombre) orden.push({ t: '▸ ' + nombre }); continue; }
            if (!alcanzable(n, r)) { tapados++; continue; }
            pos.set(n, orden.length);
            orden.push({ e: n, rol, r, n: rol === 'password' ? corto(n.getAttribute('aria-label') || n.getAttribute('placeholder') || 'contraseña', 60) : nombreDe(n, rol) });
        } else {
            const t = n.nodeValue; if (!t || t.trim().length < 2) continue;
            const padre = n.parentElement; if (!padre || padre.closest('#__atlas_esc_hud,script,style,noscript')) continue;
            const dentro = padre.closest(SEL);
            /* El texto de dentro de un botón ya es su nombre; el de una fila se da entero en la fila. */
            if (dentro && pos.has(dentro)) continue;
            const r = padre.getBoundingClientRect(); if (!seVe(padre, r)) continue;
            orden.push({ t: corto(t, 160) });
        }
    }
    /*
     * Quita lo repetido: se queda el elemento más interno de una fila o celda.
     * Un envoltorio sin nombre que solo contiene otros se descarta.
     */
    const sobra = new Set();
    for (const [e, i] of pos) {
        const mio = llano(orden[i].n);
        let p = e.parentElement;
        while (p) {
            if (pos.has(p)) {
                const j = pos.get(p), suyo = llano(orden[j].n);
                if (!suyo || suyo === mio || orden[j].rol === 'gridcell') sobra.add(j);
            }
            p = p.parentElement;
        }
    }
    const els = [], lista = [], vistos = new Set();
    let largo = 0, cortado = false;
    for (let k = 0; k < orden.length; k++) {
        const o = orden[k];
        if (o.t !== undefined) {
            if (vistos.has(o.t)) continue; vistos.add(o.t);
            if (largo + o.t.length > TOPE_TEXTO) { cortado = true; continue; }
            largo += o.t.length; lista.push({ t: o.t });
            continue;
        }
        if (sobra.has(k)) continue;
        if (els.length >= TOPE) { cortado = true; continue; }
        const n = o.e, item = { i: els.length, rol: o.rol, n: o.n, x: Math.round(o.r.left), y: Math.round(o.r.top), w: Math.round(o.r.width), h: Math.round(o.r.height) };
        if (o.rol !== 'password') {
            if ('value' in n && typeof n.value === 'string' && o.rol !== 'button' && n.value !== '') item.v = corto(n.value, 80);
            else if (n.isContentEditable && n.innerText.trim()) item.v = corto(n.innerText, 80);
        }
        const est = estadoDe(n); if (est.length) item.e = est;
        els.push(n); lista.push(item);
    }
    A.els = els;
    A.leido = Date.now();
    const d = document.scrollingElement || document.documentElement;
    return {
        titulo: document.title, url: location.href, ancho: W, alto: H, dpr: devicePixelRatio,
        visible: document.visibilityState === 'visible', lista, fuera, tapados, cortado,
        mas_abajo: d.scrollHeight - d.scrollTop - d.clientHeight > 40, mas_arriba: d.scrollTop > 40,
        dialogo: (() => {
            /*
             * Un diálogo real tapa el centro de la ventana. Un panel con aria-modal no impide
             * tocar lo demás.
             */
            const centro = document.elementFromPoint(W / 2, H / 2);
            return !!centro && [...document.querySelectorAll('[aria-modal="true"],dialog[open]')].some(m => m.contains(centro));
        })()
    };
})()
