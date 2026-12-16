        __AYUDAS_DE_FORMULARIO__
        (args) => {
            const start_id = args.start_id;
            const is_scroll = args.is_scroll;

            // ---------- SELECTORES ----------
            // La misma familia de "esto se puede pulsar" que usan la búsqueda, la
            // espera de carga y la comprobación de IDs, escrita una sola vez en
            // core/registry.py.
            //
            // Antes aquí había una lista propia, más corta, y le faltaba justo lo
            // que sostiene una app de mensajería: `role="listitem"`, `[onclick]` y
            // `[tabindex]`. Esos estaban en la lista de ESTRUCTURA, así que las
            // filas de chat se recogían pero no recibían número: el agente veía
            // "Juandi" como texto suelto y no tenía nada que pulsar. De ahí salieron
            // el `CLICK target="Juandi"`, el clic a un emoji, y una misión dada por
            // cumplida habiendo escrito solo en el buscador.
            // La firma del contenido, con la MISMA funcion que usa el ejecutor
            // para saber si una accion cambio algo. La inyecta dom.py.
            __FIRMA_FN__
            const interactiveSelectors = '__SELECTOR_PULSABLE__, [role="combobox"], [draggable="true"], .dropzone';

            //: El texto de dentro de un elemento, juntando los trozos con un
            //: espacio y saltándose lo que no se pinta. `innerText` solo separa lo
            //: que el navegador dispone en bloques, así que pega los hermanos en
            //: línea; `textContent` además se trae lo oculto.
            const __textoVisible = (raiz) => {
                if (!raiz) return "";
                const trozos = [];
                try {
                    const paseo = document.createTreeWalker(raiz, NodeFilter.SHOW_TEXT, {
                        acceptNode: (n) => {
                            if (!n.textContent || !n.textContent.trim()) return NodeFilter.FILTER_REJECT;
                            const p = n.parentElement;
                            if (!p) return NodeFilter.FILTER_REJECT;
                            const s = window.getComputedStyle(p);
                            if (s.display === 'none' || s.visibility === 'hidden') return NodeFilter.FILTER_REJECT;
                            // `opacity: 0` aquí SÍ se descarta -- a diferencia del control
                            // de formulario que se desvanece (ver más abajo, `noSeRenderiza`
                            // / `seEstaDesvaneciendo`), esto no decide si algo se puede
                            // pulsar: decide qué ETIQUETA de texto lleva un elemento que ya
                            // se sabe visible. Muchos sitios usan un nodo a opacity 0 (o
                            // fuera de pantalla) para medir cuándo termina de cargar su
                            // tipografía -- una técnica real de "font loading detection" --
                            // y ese texto de prueba (p.ej. una cadena con "mmMwWLliI0fiflO&1"
                            // repetida) no es parte de lo que el usuario ve. Visto en vivo en
                            // una tarjeta de encuesta real: el texto de la encuesta llegaba
                            // pegado a cinco copias de esa cadena de prueba.
                            if (s.opacity === '0') return NodeFilter.FILTER_REJECT;
                            return NodeFilter.FILTER_ACCEPT;
                        }
                    });
                    let n;
                    while ((n = paseo.nextNode())) trozos.push(n.textContent.trim());
                } catch (e) {
                    return (raiz.innerText || raiz.textContent || "").trim();
                }
                return trozos.join(' ').replace(/\s+/g, ' ').trim();
            };

            //: Una etiqueta que no le dice nada a nadie: una hora suelta, un
            //: contador, o el nombre de la clase CSS de un icono que se ha colado
            //: como texto. Un elemento así no merece un número propio; lo suyo es
            //: viajar dentro de aquello a lo que pertenece.
            const __etiquetaVacia = (t) => {
                const s = (t || '').trim();
                if (!s) return true;
                if (/^ic-[a-z0-9-]+$/i.test(s)) return true;              // ic-expand-more
                if (/^[\d\s:.,\/-]+$/.test(s)) return true;               // 1 · 10:54 · 3/4
                if (/^[\d\s:.]+\s*(a\.?\s?m\.?|p\.?\s?m\.?|am|pm)$/i.test(s)) return true;
                return false;
            };

            //: De lo que no merece número propio, esto además no merece ni que se
            //: conserve el texto: el nombre de la clase CSS de un icono no dice
            //: nada de lo que hay en pantalla. Una hora sí se guarda -- sitúa el
            //: mensaje --, pero "ic-expand-more" solo ensucia la línea.
            const __etiquetaInutil = (t) => {
                const s = (t || '').trim();
                return !s || /^ic-[a-z0-9-]+$/i.test(s);
            };

            //: Lo que hay pero no se ve porque está plegado o porque su caja tiene
            //: scroll propio. No se puede enseñar -- no está pintado --, pero SÍ hay
            //: que decir que existe: si no, el agente busca algo que sí está en la
            //: página, no lo encuentra en el DOM, y concluye que no está.
            const __contenidoEscondido = () => {
                const partes = [];
                try {
                    const plegados = document.querySelectorAll('[aria-expanded="false"]');
                    if (plegados.length) {
                        const nombres = [];
                        plegados.forEach(n => {
                            const t = (n.getAttribute('aria-label') || __textoVisible(n) || '').trim();
                            if (t && t.length < 40 && nombres.length < 5) nombres.push(t);
                        });
                        partes.push(`${plegados.length} desplegable(s) sin abrir` +
                                    (nombres.length ? `: ${nombres.join(', ')}` : ''));
                    }
                    const detalles = document.querySelectorAll('details:not([open])');
                    if (detalles.length) partes.push(`${detalles.length} sección(es) plegada(s)`);

                    // Cajas con scroll propio a las que les queda contenido: listas
                    // laterales, chats, tablas largas. La página no las mueve.
                    let cajas = 0;
                    document.querySelectorAll('*').forEach(n => {
                        if (cajas >= 9) return;
                        if (n.scrollHeight - n.clientHeight < 80) return;
                        const s = window.getComputedStyle(n);
                        if (s.overflowY !== 'auto' && s.overflowY !== 'scroll') return;
                        const r = n.getBoundingClientRect();
                        if (r.width < 80 || r.height < 80) return;
                        cajas++;
                    });
                    if (cajas) partes.push(`${cajas} lista(s)/panel(es) con su propio scroll`);
                } catch (e) {}
                return partes;
            };
            const mediaSelectors = 'img, video, [role="img"]';
            const structureSelectors = 'table, tr, th, td, ul, ol, li, dl, dt, dd, [role="gridcell"], [role="row"], [role="listitem"]';
            const semanticContainers = 'header, nav, main, footer, aside, section, article, [role="banner"], [role="navigation"], [role="main"], [role="contentinfo"], [role="complementary"], [role="region"]';

            // ---------- LIMPIEZA DE URLs ----------
            const sanitizeUrl = (urlStr) => {
                if (!urlStr || urlStr.startsWith('#')) return urlStr;
                // MEJORA: URLs javascript: se convierten en un texto descriptivo
                if (urlStr.startsWith('javascript:')) return '> Acción sin enlace <';
                try {
                    const url = new URL(urlStr, window.location.href);
                    if (url.hostname.includes('google.com')) {
                        const params = new URLSearchParams(url.search);
                        const cleanParams = new URLSearchParams();
                        const keep = ['q', 'tbm', 'udm', 'start', 'hl', 'gl'];
                        keep.forEach(k => { if (params.has(k)) cleanParams.set(k, params.get(k)); });
                        url.search = cleanParams.toString();
                    } else if (url.hostname.includes('youtube.com') && url.pathname === '/watch') {
                        const videoId = new URLSearchParams(url.search).get('v');
                        if (videoId) return `https://www.youtube.com/watch?v=${videoId}`;
                    } else {
                        const params = new URLSearchParams(url.search);
                        let changed = false;
                        for (const [key] of params) {
                            if (key.startsWith('utm_') || key === 'fbclid' || key === 'gclid') {
                                params.delete(key); changed = true;
                            }
                        }
                        if (changed) url.search = params.toString();
                    }
                    let finalUrl = url.toString();
                    if (finalUrl.length > 120) return finalUrl.substring(0, 117) + '...';
                    return finalUrl;
                } catch (e) {
                    if (urlStr && urlStr.length > 120) return urlStr.substring(0, 117) + '...';
                    return urlStr;
                }
            };

            // ---------- ESTADOS ----------
            const getStates = (el) => {
                const states = [];
                const aria = (el.getAttribute('aria-label') || "").toLowerCase();
                const tag = el.tagName.toLowerCase();

                if (el.getAttribute('aria-selected') === 'true') states.push('Seleccionado');
                if (el.getAttribute('aria-expanded') === 'true') states.push('Expandido');
                if (el.getAttribute('aria-expanded') === 'false') states.push('Expandible');
                if (el.getAttribute('aria-checked') === 'true') states.push('Marcado');
                if (el.getAttribute('aria-checked') === 'false') states.push('Sin marcar');
                if (el.checked) states.push('Marcado');
                if (el.disabled || el.getAttribute('aria-disabled') === 'true' || el.classList.contains('disabled')) states.push('Deshabilitado');

                if (tag === 'video' || tag === 'audio') {
                    states.push(el.paused ? 'Pausado' : 'Reproduciendo');
                }
                // El estado de un boton de play/pausa se lee del TOOLTIP, no del
                // aria-label. En YouTube el aria-label dice siempre "Reproducir (k)"
                // (medido en el log: con el video sonando ponia aria-label=Reproducir
                // y data-title-no-tooltip=Pausa). El boton muestra la accion
                // CONTRARIA al estado: "Pausa" = esta sonando; "Reproducir" = parado.
                // Sin esto el boton llegaba al modelo sin estado y el agente pulso
                // play sobre un video que ya sonaba (lo pauso) y al turno siguiente
                // lo reanudo: dos turnos jugando consigo mismo.
                // Lo especifico ("paused") se mira ANTES que lo generico ("pause"),
                // porque "paused" contiene "pause".
                if (tag !== 'video' && tag !== 'audio') {
                    const etq = (el.getAttribute('data-title-no-tooltip') || el.getAttribute('title') || el.getAttribute('aria-label') || '').toLowerCase();
                    if (etq) {
                        if (etq.includes('pausado') || etq.includes('paused')) states.push('Pausado');
                        else if (/\bpausa/.test(etq) || /\bpause\b/.test(etq) || etq.includes('reproduciendo') || etq.includes('playing')) states.push('Reproduciendo');
                        else if (/\breproducir\b/.test(etq) || /\bplay\b/.test(etq)) states.push('Pausado');
                    }
                }
                return states.length > 0 ? ` (${states.join(', ')})` : '';
            };

            // ---------- TIPO AMIGABLE ----------
            const getFriendlyType = (el) => {
                const tag = el.tagName.toLowerCase();
                const role = el.getAttribute('role');
                const aria = (el.getAttribute('aria-label') || '').toLowerCase();

                // Enlaces
                if (tag === 'a') {
                    const href = el.getAttribute('href') || '';
                    if (href.includes('/watch?v=')) {
                        return el.closest('h1, h2, h3, h4, h5, h6') ? 'Enlace de Título' : 'Miniatura de Video';
                    }
                    if (href.includes('/@') || href.includes('/channel/') || href.includes('/c/')) return 'Canal';
                    if (!href || href === '#' || href.startsWith('javascript:')) return 'Botón (Link)';
                    if (el.closest('h1, h2, h3, h4, h5, h6')) return 'Enlace de Título';
                    return 'Enlace';
                }
                // Imagen / Video
                if (tag === 'img' || role === 'img') return 'Imagen';
                if (tag === 'video') return 'Reproductor de Video';

                // Roles explícitos
                if (role === 'link') return 'Enlace';
                if (tag === 'button' || role === 'button' || role === 'menuitem') return 'Botón';

                // Inputs y controles
                if (tag === 'input') {
                    const t = (el.type || 'text').toLowerCase();
                    if (['button', 'submit', 'reset'].includes(t)) return 'Botón';
                    if (t === 'checkbox') return ' Checkbox';
                    if (t === 'radio') return ' Radio';
                    if (t === 'file') return ' Subir archivo';
                    if (t === 'search' || t === 'text' || t === '') return '  CAMPO EDITABLE';
                    return ' Cuadro de texto';
                }
                if (tag === 'select' || (role === 'combobox' && tag !== 'input' && tag !== 'textarea')) return ' Selector (Dropdown)';
                if (tag === 'textarea' || el.getAttribute('contenteditable') === 'true' || role === 'textbox') return ' ÁREA DE TEXTO EDITABLE';
                if (role === 'tab') return 'Pestaña';
                return null;
            };

            // ---------- OBTENER OPCIONES DE SELECT ----------
            const getSelectOptions = (el) => {
                if (el.tagName.toLowerCase() !== 'select') return '';
                const opts = Array.from(el.options).map(o => o.text.trim()).filter(Boolean).slice(0, 8);
                return opts.length > 0 ? ` [Opciones: ${opts.join(' | ')}]` : '';
            };

            // ---------- LIMPIEZA DE TEXTO ----------
            const cleanContent = (text) => {
                if (!text) return "";
                return text.replace(/\n+/g, ' ').replace(/\s+/g, ' ').trim();
            };

            // ---------- SELECTOR DE RESPALDO ----------
            const getFallbackSelector = (el) => {
                const tag = el.tagName.toLowerCase();
                if (el.id) return `${tag}#${el.id}`;
                
                const title = el.getAttribute('title');
                if (title && title.trim().length > 0 && title.trim().length < 150) {
                    return `${tag}[title="${title.trim().replace(/"/g, '\\"')}"]`;
                }

                const ariaLabel = el.getAttribute('aria-label');
                if (ariaLabel && ariaLabel.trim().length > 0 && ariaLabel.trim().length < 150) {
                    return `${tag}[aria-label="${ariaLabel.trim().replace(/"/g, '\\"')}"]`;
                }

                const name = el.getAttribute('name');
                if (name) return `${tag}[name="${name}"]`;
                
                const type = el.getAttribute('type');
                const placeholder = el.getAttribute('placeholder');
                if (placeholder && name) return `${tag}[name="${name}"][placeholder="${placeholder}"]`;
                if (placeholder) return `${tag}[placeholder="${placeholder}"]`;
                
                const role = el.getAttribute('role');
                if (role) return `${tag}[role="${role}"]`;
                
                const text = el.innerText ? el.innerText.trim() : "";
                if (text && text.length > 0 && text.length < 150 && (tag === 'button' || tag === 'a' || tag === 'span' || tag === 'div')) {
                    const cleanText = text.replace(/\n/g, ' ').replace(/\s+/g, ' ').replace(/"/g, '\\"');
                    if (cleanText.length > 0) {
                        return `${tag}:has-text("${cleanText}")`;
                    }
                }
                
                if (el.classList.length > 0) {
                    const classes = Array.from(el.classList).filter(c => !c.startsWith('atlas-') && c !== 'disabled' && c !== 'style-scope');
                    if (classes.length > 0) {
                        if (text && text.length > 0) {
                            const cleanText = text.substring(0, 50).replace(/\n/g, ' ').replace(/\s+/g, ' ').replace(/"/g, '\\"');
                            return `${tag}.${classes.slice(0, 2).join('.')}:has-text("${cleanText}")`;
                        }
                        return `${tag}.${classes.slice(0, 2).join('.')}`;
                    }
                }
                return tag;
            };

            // ---------- RECORRIDO DEL DOM ----------
            const collectAllElementsRecursive = (root, selector) => {
                let elements = [];
                try {
                    elements = elements.concat(Array.from(root.querySelectorAll(selector)));
                } catch (e) {}
                try {
                    const allChildElements = root.querySelectorAll('*');
                    allChildElements.forEach(el => {
                        if (el.shadowRoot) {
                            elements = elements.concat(collectAllElementsRecursive(el.shadowRoot, selector));
                        }
                    });
                } catch (e) {}
                return elements;
            };

            const querySelector = `${interactiveSelectors}, ${mediaSelectors}, ${structureSelectors}, h1, h2, h3, h4, p, span, div`;
            const allElements = collectAllElementsRecursive(document, querySelector);
            const rawResults = [];
            const viewportWidth = window.innerWidth;
            const viewportHeight = window.innerHeight;
            //: Lo que queda fuera de la pantalla, para contárselo al agente.
            let fueraArriba = 0;
            let fueraAbajo = 0;
            const margenDeVista = viewportHeight * 0.25;

            //: Cuántos campos de fuera de la pantalla se dejan pasar. Los CAMPOS son
            //: la excepción a "solo lo visible": un formulario es una unidad de
            //: trabajo, y si se recorta por el borde de la pantalla hay que
            //: rellenarlo a trozos, bajando y releyendo. Eso costó diez turnos y
            //: 71.000 tokens en una oferta de empleo antes de que existiera
            //: FILL_FORM, y no se va a repetir por ahorrar unas líneas.
            //
            //: No se mira si están dentro de un <form>: media web moderna no lo usa
            //: -- el formulario de D1, sobre VTEX, no tiene ninguno --, así que
            //: colgar la regla de esa etiqueta la deja sin efecto justo donde hace
            //: falta. Un tope por si una tabla enorme trae una casilla por fila.
            const TOPE_CAMPOS_FUERA = 60;
            let camposFuera = 0;
            const isYouTube = window.location.hostname.includes('youtube.com');
            const isWikipedia = window.location.hostname.includes('wikipedia.org');

            //: Lo que pinta Atlas dentro de la página -- el aura y la caja de
            //: pensamiento del HUD (browser/hud_assets/js/base.js) -- no es la
            //: página, y se leía como si lo fuera. Medido con el HUD
            //: real inyectado: CADA lectura acababa con una línea "ATLAS" (el
            //: título de la caja: la caja está a opacity 0 pero sus hijos no), y con
            //: el modelo pensando, su propio pensamiento ("Voy a pulsar el botón de
            //: comprar") llegaba como texto de la página. Y al dejar entrar lo fijo
            //: (ver `capaFijaDe`), el HUD -- fijo y a pantalla completa -- habría
            //: salido como una capa encima de la página.
            const hudDeAtlas = document.getElementById('atlas-cgi-container');
            const delHud = hudDeAtlas ? new Set([hudDeAtlas, ...hudDeAtlas.querySelectorAll('*')]) : null;

            //: LO FIJO. `position: fixed` no tiene `offsetParent` (en Chromium es
            //: null), y esta lectura usaba `offsetParent === null` como "no se
            //: pinta": todo lo fijo se quedaba fuera de la lista. Medido
            //: en páginas de prueba: el texto de un aviso de cookies y el
            //: de un modal no salían (su botón sí, pero suelto: "Aceptar" sin decir
            //: de qué), y un botón flotante de chat o un enlace flotante de WhatsApp
            //: no existían. Ahora entran, y se sabe en qué CAPA fija vive cada cosa:
            //: se sube por la cadena de `offsetParent` -- que el navegador ya tiene
            //: calculada -- hasta <body> (página normal) o hasta un elemento fijo,
            //: que es donde la cadena acaba en null. Con memoria: cada nodo se
            //: pregunta una vez.
            const capaDe = new Map();
            const capaFijaDe = (el) => {
                const camino = [];
                let n = el, capa = null;
                while (n && n.nodeType === 1) {
                    if (capaDe.has(n)) { capa = capaDe.get(n); break; }
                    camino.push(n);
                    // Un SVG no tiene offsetParent: se sube por el padre.
                    const p = ('offsetParent' in n) ? n.offsetParent : n.parentElement;
                    if (p) { n = p; continue; }
                    if (n !== document.body && n !== document.documentElement
                            && window.getComputedStyle(n).position === 'fixed') capa = n;
                    break;
                }
                for (const c of camino) capaDe.set(c, capa);
                return capa;
            };
            //: Un elemento fijo se pinta si tiene caja y esa caja cae DENTRO de la
            //: ventana. Sin el margen de un cuarto de pantalla que se da a lo demás:
            //: lo fijo no se mueve con el scroll, así que lo que está fuera (un aviso
            //: aún sin entrar, un panel replegado) no se ve nunca, y contarlo como
            //: "más arriba"/"más abajo" mandaría al agente a un SCROLL que no lo trae.
            const __fijoALaVista = (el, estilo) => {
                if (estilo.position !== 'fixed') return false;
                const r = el.getBoundingClientRect();
                return r.width > 0 && r.height > 0 && r.bottom > 0 && r.right > 0
                    && r.top < viewportHeight && r.left < viewportWidth;
            };
            //: Los que se sabe que no tienen caja (ver la visibilidad, en el bucle).
            const sinCaja = new Set();

            //: ¿Esa capa fija TAPA la página? Un aviso de cookies o un modal son lo
            //: que hay que resolver antes de pulsar lo de debajo: el clic se lo
            //: queda la capa. No lo son una cabecera fija, un botón flotante ni una
            //: app montada entera en un contenedor fijo. Hace falta, en el centro de
            //: la capa, que lo de más arriba sea suyo (no está tapada a su vez ni es
            //: un adorno con pointer-events: none), y además que sea un aviso
            //: (diálogo, cookies) o que parezca una ventana (centrada, media pantalla
            //: o más, con un diálogo dentro) sin ser la página misma. Un solo
            //: `elementsFromPoint` por capa, dentro de esta misma lectura.
            //
            //: "La página misma" se decide contando nodos, no mirando qué hay debajo
            //: del centro: medido con el <body> bloqueado (fijo, como
            //: hacen las webs mientras enseñan un modal), el centro caía en el hueco
            //: entre dos párrafos, debajo solo quedaba <body>, y el modal no salía
            //: como encima.
            let __nodosDelCuerpo = -1;
            const nodosDelCuerpo = () => (__nodosDelCuerpo >= 0 ? __nodosDelCuerpo
                : (__nodosDelCuerpo = document.body ? document.body.getElementsByTagName('*').length : 0));
            //: ¿Hay, justo debajo de la capa, un FONDO que cubre la página? Es otra
            //: capa fija que ocupa casi toda la ventana (90 % o más) y que no es la
            //: página montada en un contenedor fijo (pocos nodos, como `capaTapa`).
            //: Se mira en la misma pila de `elementsFromPoint` que ya trae
            //: `capaTapa`, de arriba abajo: lo primero que no es de la capa, y si
            //: aparece la página normal antes que un fondo, no hay fondo.
            const hayFondo = (capa, pila) => {
                for (const el of pila) {
                    if (capa.contains(el) || (delHud && delHud.has(el))) continue;
                    if (el === document.body || el === document.documentElement) return false;
                    const f = capaFijaDe(el);
                    if (!f) return false;
                    if (f.contains(capa)) continue;
                    const r = f.getBoundingClientRect();
                    const cubre = Math.max(0, Math.min(r.right, viewportWidth) - Math.max(r.left, 0))
                        * Math.max(0, Math.min(r.bottom, viewportHeight) - Math.max(r.top, 0));
                    if (cubre >= viewportWidth * viewportHeight * 0.9
                            && f.getElementsByTagName('*').length * 2 < nodosDelCuerpo()) return true;
                }
                return false;
            };
            const capaTapa = (capa) => {
                try {
                    if (capa.matches('header, nav, footer, [role="banner"], [role="navigation"], [role="contentinfo"]')) return false;
                    const s = window.getComputedStyle(capa);
                    if (s.opacity === '0' || s.visibility === 'hidden') return false;
                    const r = capa.getBoundingClientRect();
                    const x0 = Math.max(r.left, 0), x1 = Math.min(r.right, viewportWidth);
                    const y0 = Math.max(r.top, 0), y1 = Math.min(r.bottom, viewportHeight);
                    if (x1 <= x0 || y1 <= y0) return false;
                    const cx = (x0 + x1) / 2, cy = (y0 + y1) / 2;
                    const raiz = capa.getRootNode();
                    const pila = (raiz && raiz.elementsFromPoint ? raiz : document).elementsFromPoint(cx, cy);
                    if (!pila.length || !capa.contains(pila[0])) return false;
                    const parte = ((x1 - x0) * (y1 - y0)) / (viewportWidth * viewportHeight);
                    const rol = (capa.getAttribute('role') || '').toLowerCase();
                    // Un aviso de cookies se reconoce por su texto VISIBLE (innerText:
                    // un menú plegado que nombra la política de cookies no cuenta), y
                    // solo en capas de menos de media pantalla: en una app entera
                    // leer todo su texto sería caro y no diría nada.
                    const aviso = rol === 'dialog' || rol === 'alertdialog' || capa.tagName === 'DIALOG'
                        || capa.getAttribute('aria-modal') === 'true'
                        || (parte < 0.5 && /cookie|consent|gdpr|rgpd/i.test(
                            capa.id + ' ' + (capa.getAttribute('aria-label') || '') + ' '
                            + (capa.innerText || '').slice(0, 600)));
                    if (aviso) return true;
                    // Una caja centrada a lo ancho que flota sin tocar el borde de
                    // arriba ni el de abajo (las barras, los avisos de abajo y los
                    // "toast" van pegados a uno), de al menos el 1 % de la ventana:
                    // un "¿seguro?" de 384x80 px se queda en el 3 %, y es tan modal
                    // como uno grande. No se pide centrada en alto:
                    // un modal a `top: 25%` tenía el centro 149 px por
                    // encima de la mitad y no contaba.
                    //
                    // Pero centrada y flotando no basta: una
                    // segunda barra de menú fija en `top: 44px` (1280x40), una de
                    // promoción a todo lo ancho en `top: 12%` y una barra de carrito
                    // "Total · Agregar al carrito" en `bottom: 60px` con 20 % a cada
                    // lado (768x56) salían como ventana que tapa, primeras y con el
                    // aviso de atenderlas antes. Una ventana no ocupa casi todo el
                    // ancho y no es una tira: menos del 90 % del ancho, 64 px de alto
                    // o más, y no más de seis veces más ancha que alta (el "¿seguro?"
                    // de 384x80 sigue dentro; la barra de carrito, 13,7 veces, no).
                    // O, si tiene esa forma de barra, que haya debajo una capa de
                    // fondo que cubra la página (ver `hayFondo`): así se ve también
                    // la ventana de móvil a todo lo ancho que oscurece lo de detrás.
                    const ancho = x1 - x0, alto = y1 - y0;
                    const centrada = parte >= 0.01 && Math.abs(cx - viewportWidth / 2) < viewportWidth * 0.2
                        && r.top > viewportHeight * 0.05 && r.bottom < viewportHeight * 0.95;
                    const formaDeVentana = ancho < viewportWidth * 0.9 && alto >= 64 && ancho <= alto * 6;
                    const ventana = parte >= 0.5
                        || (centrada && (formaDeVentana || hayFondo(capa, pila)))
                        || !!capa.querySelector('[role="dialog"], [role="alertdialog"], [aria-modal="true"]');
                    if (!ventana) return false;
                    // Una app entera en un contenedor fijo, o una página de acceso con
                    // su tarjeta fija, tiene dentro casi todo: esa capa ES la página.
                    return capa.getElementsByTagName('*').length * 2 < nodosDelCuerpo();
                } catch (err) {
                    return false;
                }
            };
            //: Si la cosa vive en una capa que tapa, o esa capa dentro de otra que
            //: tapa: un botón fijo dentro de un modal fijo es del modal.
            const tapaDe = new Map();
            const enCapaQueTapa = (el) => {
                const capa = capaFijaDe(el);
                if (!capa) return false;
                if (tapaDe.has(capa)) return tapaDe.get(capa);
                const raiz = capa.getRootNode();
                const fuera = capa.parentElement || (raiz instanceof ShadowRoot ? raiz.host : null);
                const tapa = capaTapa(capa) || (fuera ? enCapaQueTapa(fuera) : false);
                tapaDe.set(capa, tapa);
                return tapa;
            };

            for (let e of allElements) {
                if (is_scroll && e.hasAttribute('data-atlas-id')) continue;
                if (delHud && delHud.has(e)) continue;
                const tag = e.tagName.toLowerCase();
                if (tag === 'style' || tag === 'script') continue;

                // Filtrado YouTube
                if (isYouTube) {
                    const aria = (e.getAttribute('aria-label') || "").toLowerCase();
                    const text = (e.innerText || "").toLowerCase();
                    const noisyLabels = [
                        'guía', 'guide', 'configuración', 'settings', 
                        'notificaciones', 'notifications',
                        'haz búsquedas con la voz', 'search with your voice',
                        'crear', 'create', 'youtube apps', 'aplicaciones de youtube',
                        'historial', 'history', 'biblioteca', 'library', 'tus videos', 'your videos'
                    ];
                    if (noisyLabels.some(label => aria.includes(label) || (tag === 'button' && text === label))) continue;
                    if (e.id === 'ads' || e.classList.contains('ytd-ad-slot-renderer') || e.closest('.ad-container') || e.closest('#masthead-ad')) continue;
                    const href = e.getAttribute('href') || "";
                    if (tag === 'a' && (href.includes('/t/terms') || href.includes('/t/privacy') || href.includes('/about'))) continue;
                }

                // Filtrado Wikipedia
                if (isWikipedia) {
                    const hasWikiContainers = document.querySelector('#bodyContent, #mw-content-text, #p-search, .vector-search-box, #searchform');
                    if (hasWikiContainers) {
                        const isMainContent = e.closest('#bodyContent') || e.closest('#mw-content-text');
                        const isSearch = e.closest('#p-search') || e.closest('.vector-search-box') || e.closest('#searchform');
                        const isNavigationOrTOC = e.closest('#vector-toc') || e.closest('.toc') || e.closest('#mw-panel') || e.closest('#mw-navigation') || e.closest('.vector-toc');
                        if (!isMainContent && !isSearch && !isNavigationOrTOC) continue;
                        const text = (e.innerText || "").toLowerCase();
                        if (text === 'editar' || text === 'editar código' || text === 'ocultar') continue;
                    }
                }

                // Visibilidad
                const style = window.getComputedStyle(e);
                const isInShadowDOM = e.getRootNode() instanceof ShadowRoot;

                // `opacity: 0` se trata aparte de display/visibility. Es lo que usan
                // las animaciones de entrada al hacer scroll: el elemento existe,
                // ocupa su sitio en la página y responde a los clics; solo está a
                // mitad del desvanecido. Descartarlo por eso deja al agente sin ver
                // un control que sí puede usar.
                //
                // Medido en el formulario de empleo de d1.com.co: los <select> de
                // Departamento y Ciudad estaban a opacity 0 con 423x38 px y con
                // offsetParent. Nunca salían numerados, así que el agente no tenía a
                // qué apuntar y acabó haciendo SELECT sobre un campo de texto.
                //
                // La excepción `tag !== 'input'` ya reconocía este problema, pero solo
                // para los input. Se extiende al resto de controles de formulario.
                //
                // Lo FIJO tampoco tiene offsetParent (ver `capaFijaDe`, arriba), y
                // eso no quiere decir que no se pinte: se pinta si tiene caja DENTRO
                // de la ventana (`__fijoALaVista`). Lo que no es fijo se decide
                // exactamente como antes. Y el desvanecido no le vale a lo fijo: un
                // control fijo a opacity 0 es un "volver arriba" o un botón flotante
                // escondido, no una animación de entrada por scroll.
                //
                // Preguntar si es fijo cuesta: medido con un menú
                // plegado de 3.000 enlaces (15.000 nodos), +18 ms por lectura (un
                // 14 %). Pero el hijo de algo SIN CAJA tampoco la tiene, así que solo
                // paga la pregunta el primero de cada rama escondida (`sinCaja`): con
                // eso, +4,6 ms (3,5 %) con todo lo de lo fijo dentro. Menos
                // `display: contents`, que no tiene caja y sus hijos sí.
                //
                // Ni <body> ni <html>: su offsetParent es null SIEMPRE, tengan caja
                // o no. Medido con `<body onclick="">` (el truco de
                // iOS para que los clics lleguen): <body> entraba en la lectura,
                // acababa en `sinCaja` y con él todo lo fijo que cuelga de él -- un
                // enlace flotante de WhatsApp y el texto del aviso de cookies no
                // salían.
                let noSeRenderiza = style.display === 'none' || style.visibility === 'hidden';
                if (!noSeRenderiza && !isInShadowDOM && e.offsetParent === null) {
                    if (sinCaja.has(e.parentElement)) {
                        noSeRenderiza = true;
                        sinCaja.add(e);
                    } else if (!__fijoALaVista(e, style)) {
                        noSeRenderiza = true;
                        if (style.display !== 'contents' && style.position !== 'fixed'
                                && e !== document.body && e !== document.documentElement) sinCaja.add(e);
                    }
                } else if (style.display === 'none') {
                    sinCaja.add(e);
                }
                const seEstaDesvaneciendo = style.opacity === '0';
                const esControlDeFormulario = e.matches('input, select, textarea, button, [contenteditable="true"]');

                if (tag !== 'input') {
                    if (noSeRenderiza) continue;
                    if (seEstaDesvaneciendo && (!esControlDeFormulario || style.position === 'fixed')) continue;
                }

                // Lo que está EN PANTALLA, con un margen de un cuarto de pantalla
                // para no cortar lo que asoma por el borde.
                //
                // Antes el margen era de CUATRO pantallas hacia abajo: llegaba media
                // página por delante, con la mitad de las cosas fuera de la vista.
                // En una lista larga eso son miles de líneas y otros tantos tokens
                // por turno, y encima el agente decide sobre cosas que el usuario no
                // está viendo. Lo que queda fuera no se pierde: se cuenta al final
                // (cuánto hay arriba, cuánto abajo) y se llega con SCROLL.
                const rect = e.getBoundingClientRect();
                const margen = margenDeVista;
                const enPantalla = (rect.top < viewportHeight + margen && rect.bottom > -margen
                                    && rect.left < viewportWidth * 1.25 && rect.right > -viewportWidth * 0.25);

                // Excepción: los campos se quedan aunque caigan fuera (ver arriba).
                //
                // Campos que se RELLENAN, no cualquier control: `button` también es
                // un control, y colarlos todos devuelve la página entera en cuanto
                // hay una lista larga de botones. Un botón fuera de la vista se
                // alcanza con SCROLL; un formulario a medias no se rellena de una.
                const esCampoRellenable = e.matches('input:not([type="submit"]):not([type="button"]):not([type="reset"]), select, textarea, [contenteditable="true"]');
                let esCampoFueraDeVista = false;
                if (!enPantalla && esCampoRellenable && camposFuera < TOPE_CAMPOS_FUERA) {
                    esCampoFueraDeVista = true;
                    camposFuera++;
                }

                if (!enPantalla && !esCampoFueraDeVista) {
                    // Se cuenta lo que se deja fuera para poder decírselo al agente:
                    // saber que hay más, y hacia dónde, es lo que le permite decidir
                    // si scrollear en vez de darse por vencido.
                    if (rect.bottom <= -margen) fueraArriba++;
                    else if (rect.top >= viewportHeight + margen) fueraAbajo++;
                    continue;
                }

                // FILTRO MEJORADO: Elementos con tamaño muy pequeño (colapsados)
                // Para elementos interactivos, requieren al menos 15x15 píxeles.
                //
                // Menos las casillas y los radios. Un <input type="checkbox"> nativo
                // mide 13x13 px en Chromium, justo por debajo de este umbral, así que
                // TODAS las casillas de la web desaparecían del DOM que ve el agente:
                // no salían numeradas y por tanto no existían. Sin ellas no se puede
                // aceptar unos términos, marcar "recordarme" ni responder un
                // formulario con opciones. Medido en un alta de cuenta: el resto del
                // formulario se rellenaba entero y se enviaba sin la casilla marcada.
                // Para estos dos vale el filtro de colapso de verdad, el de 0.5 px.
                const isInteractivePrecheck = e.matches(interactiveSelectors);
                const esCasillaORadio = e.matches('input[type="checkbox"], input[type="radio"], [role="checkbox"], [role="radio"], [role="switch"]');
                const ladoMinimo = esCasillaORadio ? 0.5 : 15;
                if (isInteractivePrecheck && (rect.width < ladoMinimo || rect.height < ladoMinimo)) {
                    // Log para debugging
                    console.debug(`[DOM] Elemento interactivo colapsado filtrado: ${e.tagName} ${e.className} (${Math.round(rect.width)}x${Math.round(rect.height)}px)`);
                    continue;
                }

                // Para elementos no interactivos, filtro menos estricto
                if (!isInteractivePrecheck && (rect.width < 0.5 || rect.height < 0.5)) continue;

                const isInteractive = e.matches(interactiveSelectors);
                const isMedia = e.matches(mediaSelectors);
                const isStructure = e.matches(structureSelectors);
                let type = getFriendlyType(e);

                let content = "";
                let href = "";
                if (tag === 'a') href = sanitizeUrl(e.getAttribute('href') || "");

                // Extraer contenido
                if (isMedia) {
                    content = (e.getAttribute('alt') || e.getAttribute('title') || e.ariaLabel || "").trim();
                    if (!content && tag === 'video') content = "Reproductor de vídeo";
                    if (!content) continue;
                    if (content.match(/^\d+\s+(minutos|segundos|horas)/i) || content.match(/^\d+:\d+/)) {
                        type = 'Duración/Miniatura';
                    }
                } else {
                    let rawText = "";
                    const isTextContainer = ['p', 'h1', 'h2', 'h3', 'h4', 'h5', 'h6', 'li', 'article', 'section'].includes(tag);
                    if (!isInteractive && isTextContainer) {
                        rawText = (e.innerText || e.textContent || "").trim();
                    } else if (!isInteractive && e.children.length > 0) {
                        rawText = Array.from(e.childNodes).filter(n => n.nodeType === 3).map(n => n.textContent.trim()).join(' ');
                    } else if (isInteractive) {
                        // Para lo que se puede pulsar se juntan los textos de dentro
                        // con un espacio, en vez de fiarse de `innerText`.
                        //
                        // `innerText` solo separa lo que el navegador pinta en
                        // bloques: si la fila coloca el nombre y la fecha como
                        // hermanos en línea -- que es lo normal en una lista --, los
                        // pega. Medido en una lista de chats real: "@lauraM0508martes",
                        // "javiercitodomingo", "+57 323 8107151lunes". Ni se lee ni
                        // se puede buscar por el nombre.
                        rawText = __textoVisible(e);
                    } else {
                        rawText = (e.innerText || e.textContent || "").trim();
                    }
                    const value = e.value !== undefined ? String(e.value).trim() : "";

                    // Descartar texto no útil (solo contenedores no interactivos)
                    if (!isInteractive && !isMedia && !e.getAttribute('role')) {
                        // HEURÍSTICA: Fusión de fragmentos de texto para evitar ruido y no perder código
                        const isCode = style.fontFamily && (style.fontFamily.includes('monospace') || style.fontFamily.includes('Consolas'));
                        
                        if (rawText.length < 1) continue;
                        if (rawText.length < 2 && !isCode && !isInteractive) continue; // Saltar fragmentos mínimos no-código

                        if (['div', 'span', 'section', 'p'].includes(tag)) {
                            const children = Array.from(e.childNodes);
                            const hasDirectText = children.some(n => n.nodeType === 3 && n.textContent.trim().length >= 1);
                            const isLeafWithText = e.children.length === 0 && rawText.length > 0;
                            
                            // Si es un contenedor de texto con muchos hijos (como un editor), 
                            // preferimos extraer el texto de los hijos para mantener el orden, 
                            // pero si el hijo es muy pequeño y no es código, lo saltamos.
                            if (!hasDirectText && !isLeafWithText && !isCode && rawText.length < 50) {
                                if (!isInteractive && parseFloat(style.fontSize) <= 18) continue;
                            }
                        }
                    }

                    const aria = (e.getAttribute('aria-label') || e.ariaLabel || "").trim();
                    if (isInteractive) {
                        if (type === 'Enlace de Título' || type === 'Miniatura de Video') {
                            content = rawText;
                        } else if (tag === 'input' || tag === 'textarea' || tag === 'select') {
                            const placeholder = e.getAttribute('placeholder') || '';
                            let labelText = "";
                            if (e.id) {
                                const label = document.querySelector(`label[for="${e.id}"]`);
                                if (label) labelText = label.innerText.trim();
                            }
                            if (!labelText) {
                                const parentLabel = e.closest('label');
                                if (parentLabel) labelText = parentLabel.innerText.trim();
                            }
                            if (!labelText && !aria && !placeholder) {
                                let prev = e.previousElementSibling;
                                if (prev && prev.innerText) labelText = prev.innerText.trim();
                            }

                            let visualHint = "";
                            if (tag === 'input' || tag === 'textarea') {
                                const t = (e.getAttribute('type') || '').toLowerCase();
                                if (t === 'radio') visualHint = "( ) ";
                                else if (t === 'checkbox') visualHint = "[ ] ";
                                else if (t === 'file') visualHint = "[  ] ";
                                else visualHint = "[____] ";
                            } else if (tag === 'select') {
                                visualHint = "[ v ] ";
                            }
                            content = visualHint + (aria ? `${aria}: ` : (labelText ? `${labelText}: ` : (placeholder ? `${placeholder}: ` : ""))) + (value || rawText);
                            if (tag === 'input' && (e.id === 'search' || e.name === 'search_query' || aria.toLowerCase().includes('buscar') || placeholder.toLowerCase().includes('buscar'))) {
                                content = " CAMPO DE BÚSQUEDA: " + content;
                            }
                        } else if (e.querySelector(interactiveSelectors)) {
                            content = aria || Array.from(e.childNodes).filter(n => n.nodeType === 3).map(n => n.textContent.trim()).join(' ') || (rawText.length > 150 ? rawText.substring(0, 150) + '...' : rawText);
                        } else {
                            content = (aria.length > 0 && aria !== rawText) ? aria : rawText;
                            if (value && !content.includes(value)) content += `: ${value}`;
                        }
                        if (tag === 'select') content += getSelectOptions(e);
                    } else {
                        content = (aria.length > 0 && aria !== rawText) ? aria : rawText;
                    }
                }

                content = cleanContent(content);
                if (isInteractive || tag === 'video') content += getStates(e);
                if (content.length === 0 && !isInteractive && !isMedia && !isStructure) continue;

                // Un interactivo con más de 300 caracteres suele ser un contenedor
                // gigante que envuelve media página, y por eso se tira. Pero un
                // <select> con muchas opciones da largo de forma legítima: la etiqueta
                // se calcula con closest('label'), y ese <label> envuelve al <select>,
                // así que su innerText arrastra el texto de TODAS las opciones.
                //
                // Medido en el formulario de empleo de d1.com.co: el desplegable de
                // Departamento (34 opciones) daba ~500 caracteres y desaparecía entero
                // del DOM. El agente no tenía a qué apuntar y acabó haciendo SELECT
                // sobre un campo de texto. Le pasa a cualquier selector de país,
                // provincia, ciudad o categoría, que son los que más opciones tienen.
                //
                // A un control de formulario se le recorta el texto, no se le tira. Y
                // se recorta por el medio: al principio está la etiqueta y al final la
                // lista de opciones, que es justo lo que hay que poder elegir.
                if (content.length > 300 && !href && isInteractive) {
                    const esControlDeFormulario = e.matches('input, select, textarea, [contenteditable="true"]');
                    if (!esControlDeFormulario) continue;
                    content = content.substring(0, 150) + ' […] ' + content.substring(content.length - 130);
                }

                // Clasificación como landmark tipográfico
                const fontSize = parseFloat(style.fontSize);
                const fontWeight = style.fontWeight;
                const isLandmark = fontSize > 20 || (fontSize > 16 && (fontWeight === 'bold' || parseInt(fontWeight) >= 600));
                const isParagraph = tag === 'p';
                if (!isParagraph && content.length > 2000 && !isInteractive && !isLandmark) continue;

                // Enlace a sitio externo
                let isResultLink = false;
                try {
                    if (tag === 'a' && href && !href.startsWith('/') && !href.includes(window.location.hostname) && !href.startsWith('#') && !href.startsWith('javascript:')) {
                        isResultLink = true;
                    }
                } catch(err) {}

                // Sección semántica
                let section = 'main';
                const semanticParent = e.closest(semanticContainers);
                if (semanticParent) {
                    const role = semanticParent.getAttribute('role');
                    const parentTag = semanticParent.tagName.toLowerCase();
                    if (role === 'banner' || parentTag === 'header') section = 'header';
                    else if (role === 'navigation' || parentTag === 'nav') section = 'nav';
                    else if (role === 'main' || parentTag === 'main') section = 'main';
                    else if (role === 'contentinfo' || parentTag === 'footer') section = 'footer';
                    else if (role === 'complementary' || parentTag === 'aside') section = 'aside';
                    else if (role === 'region' || parentTag === 'section') section = 'section';
                    else if (parentTag === 'article') section = 'article';
                }
                // Lo que vive en una capa fija que TAPA la página -- un aviso de
                // cookies, un modal -- va en su propia sección, y sale delante de
                // todo (ver el `return`): ver `capaTapa`, arriba.
                if (enCapaQueTapa(e)) section = 'encima';

                // Detección de formulario padre
                let formName = '';
                const form = e.closest('form');
                if (form) {
                    formName = form.getAttribute('name') || form.getAttribute('id') || form.getAttribute('aria-label') || '';
                    if (!formName) {
                        const heading = form.querySelector('h1, h2, h3, h4, h5, h6');
                        if (heading) formName = heading.innerText.trim();
                    }
                    if (formName.length > 30) formName = formName.substring(0, 27) + '...';
                }

                // Anotación de rol ARIA
                let roleAnnotation = '';
                const explicitRole = e.getAttribute('role');
                if (explicitRole && explicitRole !== '') {
                    const tagBased = (type || '').toLowerCase();
                    const roleToTypeMap = {
                        'button': 'BOTÓN',
                        'link': 'ENLACE',
                        'checkbox': 'CHECKBOX',
                        'radio': 'RADIO',
                        'textbox': 'CAMPO DE TEXTO',
                        'searchbox': 'CAMPO DE BÚSQUEDA',
                        'search': 'BÚSQUEDA',
                        'combobox': 'SELECTOR/LISTA',
                        'menuitem': 'ITEM DE MENÚ',
                        'tab': 'PESTAÑA',
                        'img': 'IMAGEN'
                    };
                    const mapped = roleToTypeMap[explicitRole] || explicitRole.toUpperCase();
                    roleAnnotation = ` [ROL: ${mapped}]`;
                }

                rawResults.push({
                    el: e, tag, type: type || (isInteractive ? 'Botón' : 'Texto'),
                    content, href, is_interactive: isInteractive,
                    is_media: isMedia, is_landmark: isLandmark,
                    is_structure: isStructure, is_result: isResultLink, rect,
                    depth: ((el) => { let d = 0; while (el.parentElement) { el = el.parentElement; d++; } return d; })(e),
                    section, formName, roleAnnotation,
                    fallback_selector: isInteractive ? getFallbackSelector(e) : null
                });
            }

            // ---------- FUSIÓN DE ÍCONOS ----------
            const finalRaw = [];
            for (let i = 0; i < rawResults.length; i++) {
                const current = rawResults[i];
                if (current.is_media && current.type === 'Imagen' && current.content.length < 35) {
                    let fused = false;
                    for (let j = Math.max(0, i - 5); j < Math.min(rawResults.length, i + 6); j++) {
                        if (i === j) continue;
                        const other = rawResults[j];
                        if (!other.is_media && (other.is_interactive || other.tag.startsWith('h'))) {
                            if (Math.abs(current.rect.top - other.rect.top) < 40 && Math.abs(current.rect.left - other.rect.left) < 30) {
                                other.content += ` [Ícono: ${current.content}]`;
                                fused = true; break;
                            }
                        }
                    }
                    if (!fused) finalRaw.push(current);
                } else {
                    finalRaw.push(current);
                }
            }

            // ---------- FUSIÓN DE MINIATURA + TÍTULO EN YOUTUBE ----------
            if (isYouTube) {
                const merged = [];
                const used = new Set();
                for (let i = 0; i < finalRaw.length; i++) {
                    if (used.has(i)) continue;
                    const a = finalRaw[i];
                    if (a.type === 'Miniatura de Video' && a.href && a.tag === 'a') {
                        let found = false;
                        for (let j = 0; j < finalRaw.length; j++) {
                            if (i === j || used.has(j)) continue;
                            const b = finalRaw[j];
                            if (b.type === 'Enlace de Título' && b.href === a.href && Math.abs(a.rect.top - b.rect.top) < 100 && Math.abs(a.rect.left - b.rect.left) < 100) {
                                // Combinar: título como contenido principal, miniatura como extra
                                b.content = b.content + ` [Miniatura: ${a.content}]`;
                                b.is_media = false; // ya no es media puro
                                merged.push(b);
                                used.add(i);
                                used.add(j);
                                found = true;
                                break;
                            }
                        }
                        if (!found) merged.push(a);
                    } else {
                        merged.push(a);
                    }
                }
                // Reconstruir finalRaw
                finalRaw.length = 0;
                finalRaw.push(...merged);
            }

            // ---------- FUSIÓN DE TEXTO ADYACENTE ----------
            const mergedResults = [];
            for (let item of finalRaw) {
                if (mergedResults.length > 0) {
                    const last = mergedResults[mergedResults.length - 1];
                    const isBothText = !item.is_interactive && !item.is_media && !last.is_interactive && !last.is_media;
                    const sameLine = Math.abs(item.rect.top - last.rect.top) < 5;
                    const closeHorizontal = Math.abs(item.rect.left - (last.rect.left + last.rect.width)) < 50;

                    if (isBothText && sameLine && closeHorizontal && item.section === last.section) {
                        last.content += " " + item.content;
                        last.rect.width = Math.max(last.rect.width, item.rect.left + item.rect.width - last.rect.left);
                        continue;
                    }
                }
                mergedResults.push(item);
            }
            finalRaw.length = 0;
            finalRaw.push(...mergedResults);

            // ---------- DEDUPLICACIÓN ----------
            const filtered = [];
            for (let current of finalRaw) {
                if (current.type === 'Enlace de Título') {
                    filtered.push(current);
                    continue;
                }
                let isDuplicate = false;
                for (let i = 0; i < filtered.length; i++) {
                    let other = filtered[i];
                    const rolesDistintos = (other.type === 'Miniatura de Video' && current.type === 'Enlace de Título') ||
                                           (other.type === 'Enlace de Título' && current.type === 'Miniatura de Video');
                    if (rolesDistintos) continue;

                    if (other.content === current.content && Math.abs(other.rect.top - current.rect.top) < 15 && Math.abs(other.rect.left - current.rect.left) < 50) {
                        isDuplicate = true; break;
                    }
                    if (other.el.contains(current.el) || current.el.contains(other.el)) {
                        const parent = other.el.contains(current.el) ? other : current;
                        const child = parent === other ? current : other;
                        const isWikipedia = window.location.hostname.includes('wikipedia.org');
                        const isLongText = parent.content.length > (child.content.length + 20);

                        if (isWikipedia && isLongText && !parent.is_interactive && child.is_interactive) continue;

                        // Un texto CORTO que vive dentro de algo que se puede pulsar
                        // no merece una línea suelta: es parte de esa cosa. Se pliega
                        // en su contenedor, que es quien tiene el ID.
                        //
                        // Sin esto, en una lista de chats la fila salía como
                        // "Juandi 10:54 p.m." y la vista previa del mensaje quedaba
                        // flotando aparte, sin dueño: 48 líneas de conversaciones
                        // privadas que el agente no puede tocar, que no se sabe de
                        // quién son, y que viajan al proveedor del modelo en cada
                        // turno. No bastaba el descarte de abajo porque exige que uno
                        // contenga al texto del otro, y la etiqueta de la fila no
                        // contiene la vista previa.
                        //
                        // Corto, no cualquiera: un texto largo dentro de un contenedor
                        // pulsable suele ser contenido para leer (un comentario, un
                        // artículo dentro de una tarjeta), y plegarlo lo perdería.
                        // También se pliega un hijo que SÍ se puede pulsar pero cuya
                        // etiqueta no dice nada: la hora de un mensaje, un contador
                        // de no leídos, el nombre de la clase CSS de un icono. Tener
                        // su propio número no le sirve de nada al agente -- pulsar
                        // una hora no hace nada -- y en una conversación larga son
                        // decenas de líneas. Visto en vivo: quince "BOTÓN: 11:07
                        // p.m." sueltos entre los mensajes a los que pertenecen.
                        const hijoMudo = child.is_interactive && __etiquetaVacia(child.content);

                        if (parent.is_interactive && (!child.is_interactive || hijoMudo)
                                && child.content.length <= 120) {
                            if (!__etiquetaInutil(child.content)
                                    && !parent.content.includes(child.content)) {
                                // Sin separador delante si el contenedor aún no tiene
                                // texto: si no, la línea empieza por " · ".
                                const base = (parent.content || '').trim();
                                parent.content = (base ? base + ' · ' + child.content
                                                       : child.content).substring(0, 250);
                            }
                            if (child === current) { isDuplicate = true; break; }
                            filtered.splice(i, 1); i--; continue;
                        }

                        if (other.content.includes(current.content) || current.content.includes(other.content)) {
                            if (current.is_interactive && !other.is_interactive) {
                                if (!isLongText) { filtered[i] = current; isDuplicate = true; break; }
                            }
                            if (!current.is_interactive && other.is_interactive) {
                                if (!isLongText) { isDuplicate = true; break; }
                            }
                            if (current.is_interactive && other.is_interactive && current.depth > other.depth) {
                                filtered[i] = current; isDuplicate = true; break;
                            }
                            if (!current.is_interactive && !other.is_interactive && current.depth > other.depth) {
                                if (!isLongText) { filtered[i] = current; isDuplicate = true; break; }
                                else { isDuplicate = true; break; }
                            }
                        }
                    }
                }
                if (!isDuplicate) filtered.push(current);
            }

            // ---------- ASIGNACIÓN DE IDs ----------
            const idMap = new Map();
            
            // Escanear el DOM completo para encontrar el valor máximo existente de data-atlas-id.
            // TAMBIÉN dentro de los shadow root: la recogida de arriba entra en
            // ellos y les pone número, y contando solo con `document.querySelectorAll` un
            // elemento nuevo del DOM normal recibía el número que ya llevaba uno de la sombra:
            // dos elementos con el mismo ID, y el clic iba al primero que casara.
            let maxExistingId = start_id - 1;
            collectAllElementsRecursive(document, '[data-atlas-id]').forEach(el => {
                const attr = el.getAttribute('data-atlas-id');
                if (attr && attr.startsWith('atlas-')) {
                    const num = parseInt(attr.split('-')[1]);
                    if (!isNaN(num) && num > maxExistingId) {
                        maxExistingId = num;
                    }
                }
            });
            
            let atlasCounter = maxExistingId + 1;
            
            const processedElements = filtered.map(item => {
                let selector = null;
                let id = null;
                if (item.is_interactive || item.is_media) {
                    const el = item.el;
                    let uniqueId = el.getAttribute('data-atlas-id');
                    
                    if (uniqueId && uniqueId.startsWith('atlas-')) {
                        // Reutilizar ID existente para evitar desplazamiento de IDs (shifting)
                        selector = `[data-atlas-id="${uniqueId}"]`;
                        id = parseInt(uniqueId.split('-')[1]);
                        if (id >= atlasCounter) {
                            atlasCounter = id + 1;
                        }
                    } else {
                        // Elemento nuevo, asignar un nuevo ID secuencial
                        uniqueId = `atlas-${atlasCounter}`;
                        el.setAttribute('data-atlas-id', uniqueId);
                        selector = `[data-atlas-id="${uniqueId}"]`;
                        id = atlasCounter++;
                    }
                    idMap.set(el, id);
                }
                let val = null;
                let sugerencia = null;
                // `item.type` es el tipo amigable que se calcula más arriba (' Radio',
                // 'Botón'...), no el atributo del input, así que esta rama no entraba
                // nunca: un radio caía en la de abajo y se anunciaba con su atributo
                // value ("VALOR: 'si'") estuviera marcado o no. El agente no podía
                // saber qué había elegido, y las casillas marcadas jamás salían como
                // seleccionadas. El tipo real se pregunta al elemento.
                // Marcar los campos obligatorios: es lo que impide enviar el
                // formulario, y sin saberlo el agente daba misiones por cumplidas con
                // medio formulario vacío. El criterio vive en form_utils.py, compartido
                // con FILL_FORM (ver __esObligatorio más arriba en este guión).
                const obligatorio = (item.tag === 'input' || item.tag === 'select' ||
                                     item.tag === 'textarea') ? __esObligatorio(item.el) : false;
                // Una contraseña: lo que se le escriba no se enseña en el log
                // (ver es_campo_de_clave en core/registry.py).
                const clave = item.tag === 'input' && __esCampoDeClave(item.el);

                const tipoReal = item.el.type;
                if (item.tag === 'input' && (tipoReal === 'radio' || tipoReal === 'checkbox')) {
                    val = item.el.checked ? 'CHECKED' : null;
                } else if (item.tag === 'input' || item.tag === 'textarea' || item.tag === 'select') {
                    // Lo escrito y el placeholder son cosas distintas. Estaban fundidos
                    // en `value || placeholder`, así que un campo VACÍO se anunciaba
                    // como "VALOR: 'Ej: 3001234567'", indistinguible de uno ya relleno.
                    // El agente no podía saber qué le faltaba: rellenaba dos veces el
                    // mismo campo y acababa en el bloqueo de bucle.
                    val = item.el.value || "";
                    sugerencia = item.el.placeholder || null;
                    if (val && val.length > 1000) val = val.substring(0, 997) + '...';
                    if (item.tag === 'select' && (val === '' || val === '---' || val === '0')) val = null;
                }
                return { ...item, id, selector, value: val, placeholder: sugerencia, obligatorio, clave };
            });

            // ---------- TEXTO ENRIQUECIDO PARA WIKIPEDIA ----------
            const includedLinksMap = new Map();
            const getRichText = (containerEl) => {
                let text = "";
                containerEl.childNodes.forEach(node => {
                    if (node.nodeType === 3) {
                        text += node.textContent;
                    } else if (node.nodeType === 1) {
                        const id = idMap.get(node);
                        if (id) {
                            text += ` ${node.innerText.trim()} [ID:${id}] `;
                        } else {
                            text += node.innerText;
                        }
                    }
                });
                return text.replace(/\s+/g, ' ').trim();
            };
            processedElements.forEach(item => {
                if (isWikipedia && item.tag === 'p' && !item.is_interactive) {
                    item.content = getRichText(item.el);
                    item.el.querySelectorAll('a, button').forEach(el => {
                        if (idMap.has(el)) includedLinksMap.set(el, true);
                    });
                }
            });

            const body = document.body;
            const docEl = document.documentElement;
            const maxScroll = Math.max(
                body ? body.scrollHeight : 0, 
                body ? body.offsetHeight : 0, 
                docEl ? docEl.clientHeight : 0, 
                docEl ? docEl.scrollHeight : 0, 
                docEl ? docEl.offsetHeight : 0
            );
            const currentScroll = window.scrollY + (window.innerHeight || (docEl ? docEl.clientHeight : 0));
            const canScrollDown = currentScroll < maxScroll - 150;

            // Lo que TAPA la página sale lo primero: es lo que hay que atender antes
            // de pulsar nada de debajo, y así no lo corta el tope de 250 (un aviso
            // de cookies suele ir al final del <body>). Los números ya están puestos
            // en el orden de la página: aquí solo cambia el orden de la lista.
            const delante = processedElements.filter(item => item.section === 'encima');
            const enOrden = delante.length
                ? delante.concat(processedElements.filter(item => item.section !== 'encima'))
                : processedElements;

            return {
                elements: enOrden.filter(item => !(isWikipedia && includedLinksMap.has(item.el)))
                    .map(item => ({
                        tag: item.tag, type: item.type, content: item.content, href: item.href,
                        is_interactive: item.is_interactive, is_media: item.is_media,
                        is_landmark: item.is_landmark, is_structure: item.is_structure,
                        is_result: item.is_result, value: item.value,
                        placeholder: item.placeholder, obligatorio: item.obligatorio, clave: item.clave,
                        selector: item.selector, id: item.id,
                        fallback_selector: item.fallback_selector,
                        top: item.rect.top, left: item.rect.left,
                        section: item.section, formName: item.formName, roleAnnotation: item.roleAnnotation
                    })).slice(0, 250),
                cleanUrl: sanitizeUrl(window.location.href),
                canScrollDown: canScrollDown,
                // El titulo y la firma viajan con la lectura: dom.py los pedia en
                // viajes aparte (el titulo agotaba 2 s en una pagina ocupada).
                title: document.title || '',
                firma: __atlasFirma('__SELECTOR_HUELLA__'),
                fueraArriba: fueraArriba,
                fueraAbajo: fueraAbajo,
                escondido: __contenidoEscondido()
            };
        }
