(args) => {
    __AYUDAS_DE_FORMULARIO__

    const normalizeText = (text) => {
        return (text || "")
            .normalize("NFD")
            .replace(/[\u0300-\u036f]/g, "")
            .toLowerCase()
            .trim();
    };

    const rawQuery = args.query || "";
    const queryNorm = normalizeText(rawQuery);
    if (!queryNorm) return [];

    // Selector de lo pulsable (core/registry.py). Incluye `cursor: pointer` para
    // botones con <div>. Comillas simples: el selector usa dobles.
    const PULSABLE = '__SELECTOR_PULSABLE__';

    // Con control real (<a>, <button>, role=...) gana el más cercano; con solo
    // `cursor: pointer`, el ancestro más alto, porque `cursor` se hereda.
    const anchoUtil = Math.min(window.innerWidth * 0.9, 900);
    const altoUtil = Math.min(window.innerHeight * 0.9, 700);
    const dianaDelClick = (el) => {
        let n = el;
        let porCursor = null;
        for (let i = 0; n && n.nodeType === 1 && i < 6; i++, n = n.parentElement) {
            const r = n.getBoundingClientRect();
            if (r.width > anchoUtil && r.height > altoUtil) break;
            let semantico = false;
            let manita = false;
            try {
                semantico = n.matches(PULSABLE);
                manita = window.getComputedStyle(n).cursor === 'pointer';
            } catch (e) {}
            if (semantico) return n;
            if (manita) porCursor = n;
        }
        return porCursor;
    };

    const stopWords = new Set(["de", "la", "el", "y", "en", "con", "a", "para", "del", "lo", "los", "las", "un", "una", "unos", "unas", "of", "the", "and", "in", "to", "for", "with", "a", "an"]);
    const queryWords = queryNorm.split(/\s+/).filter(w => w && w.length > 1 && !stopWords.has(w));

    const all = Array.from(document.querySelectorAll('button, a, input, textarea, select, [role="button"], [role="link"], p, span, div, h1, h2, h3, h4, h5, h6, li, td'));
    const matches = [];

    // maxId parte de start_id - 1 y cuenta también los shadow root abiertos, donde
    // extraer_dom.js numera; si no, un ID podría repetirse.
    let maxId = Math.max(0, (args.start_id || 1) - 1);
    const raicesConId = [document];
    for (let r = 0; r < raicesConId.length; r++) {
        let todos = [];
        try { todos = raicesConId[r].querySelectorAll('*'); } catch (e) { continue; }
        for (const el of todos) {
            if (el.shadowRoot) raicesConId.push(el.shadowRoot);
            const attr = el.getAttribute('data-atlas-id');
            if (attr && attr.startsWith('atlas-')) {
                const num = parseInt(attr.split('-')[1]);
                if (!isNaN(num) && num > maxId) {
                    maxId = num;
                }
            }
        }
    }

    let nextId = maxId + 1;

    // Se excluye el HUD de Atlas (#atlas-cgi-container): no es la página, y
    // buscar dentro de él devolvería su propio texto.
    const hudDeAtlas = document.getElementById('atlas-cgi-container');
    const delHud = hudDeAtlas ? new Set([hudDeAtlas, ...hudDeAtlas.querySelectorAll('*')]) : null;

    for (const el of all) {
        const tag = el.tagName.toLowerCase();
        if (tag === 'body' || tag === 'html') {
            continue;
        }
        if (delHud && delHud.has(el)) continue;

        const isContainer = ['div', 'section', 'article', 'aside', 'header', 'footer', 'nav', 'form', 'main'].includes(tag);
        if (isContainer && (el.offsetWidth > 1200 || el.offsetHeight > 1200)) {
            continue;
        }

        const style = window.getComputedStyle(el);
        const rect = el.getBoundingClientRect();
        if (style.display === 'none' || style.visibility === 'hidden' || style.opacity === '0' || rect.width === 0 || rect.height === 0) {
            continue;
        }

        let elText = "";
        let type = "Texto";

        // El nombre accesible (aria-label, title, alt, name) cuenta siempre, tenga
        // o no texto visible: muchos botones son solo iconos.
        const nombreAccesible = [
            el.getAttribute('aria-label') || "",
            el.getAttribute('title') || "",
            el.getAttribute('alt') || "",
            el.getAttribute('name') || ""
        ].join(" ");

        if (tag === 'input' || tag === 'textarea') {
            // No se incluye el valor de un campo de contraseña: el resultado de SEARCH
            // llega a la consola y de ahí al log.
            const escrito = __esCampoDeClave(el) ? "" : (el.value || "");
            elText = escrito + " " + (el.placeholder || "") + " " + nombreAccesible;
            type = "Campo de entrada";
        } else if (tag === 'select') {
            elText = Array.from(el.options).map(o => o.text).join(" ") + " " + nombreAccesible;
            type = "Selector / Dropdown";
        } else {
            elText = (el.innerText || el.textContent || "") + " " + nombreAccesible;
            if (tag === 'a') {
                type = "Enlace";
            } else if (tag === 'button' || el.getAttribute('role') === 'button') {
                type = "Botón";
            } else if (tag.startsWith('h')) {
                type = "Cabecera (" + tag.toUpperCase() + ")";
            }
        }

        const norm = normalizeText(elText);

        let exactMatch = norm.includes(queryNorm);
        let score = 0.0;

        if (exactMatch) {
            score = 1.0;
        } else if (queryWords.length > 0) {
            let matchedWords = 0;
            for (const qw of queryWords) {
                if (norm.includes(qw)) {
                    matchedWords++;
                }
            }
            score = matchedWords / queryWords.length;
        }

        const isMatch = exactMatch || (score >= 0.3) || (queryWords.length > 0 && norm.includes(queryWords[0]));

        if (isMatch) {
            // Si el texto casa en un nodo mudo, el ID se le pone al ancestro
            // pulsable; si ya venía numerado del DOM, se respeta ese número.
            const objetivo = dianaDelClick(el) ||
                (el.getAttribute('data-atlas-id') ? el : null);

            let uniqueId = objetivo ? objetivo.getAttribute('data-atlas-id') : null;
            let assignedNew = false;
            const isInteractive = !!objetivo;

            if (objetivo) {
                if (!uniqueId || !uniqueId.startsWith('atlas-')) {
                    uniqueId = `atlas-${nextId}`;
                    objetivo.setAttribute('data-atlas-id', uniqueId);
                    nextId++;
                    assignedNew = true;
                }
            }

            // Mide el elemento que se va a pulsar, no el nodo de su texto.
            // Si el ID está en un ancestro, importa su posición.
            let tagFinal = tag;
            if (objetivo) {
                tagFinal = objetivo.tagName.toLowerCase();
                if (tagFinal === 'a') type = "Enlace";
                else if (tagFinal === 'button' || objetivo.getAttribute('role') === 'button') type = "Botón";
                else if (type === "Texto") type = "Pulsable";
            }

            const rect = (objetivo || el).getBoundingClientRect();
            const inViewport = (
                rect.top >= 0 &&
                rect.bottom <= (window.innerHeight || document.documentElement.clientHeight) &&
                rect.left >= 0 &&
                rect.right <= (window.innerWidth || document.documentElement.clientWidth)
            );

            let cleanVal = elText.replace(/\s+/g, ' ').trim();
            if (cleanVal.length > 150) {
                cleanVal = cleanVal.substring(0, 147) + "...";
            }

            matches.push({
                id: uniqueId ? parseInt(uniqueId.split('-')[1]) : null,
                selector: uniqueId ? `[data-atlas-id="${uniqueId}"]` : null,
                fallback_selector: isInteractive ? `[data-atlas-id="${uniqueId}"]` : null,
                tag: tagFinal,
                type: type,
                content: cleanVal,
                in_viewport: inViewport,
                rect_top: rect.top,
                rect_bottom: rect.bottom,
                assigned_new: assignedNew,
                clave: !!objetivo && __esCampoDeClave(objetivo),
                score: score
            });
        }
    }

    return matches;
}
