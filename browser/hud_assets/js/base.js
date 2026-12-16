if (!window._antigravityHUDInjected && window.self === window.top) {
    window._antigravityHUDInjected = true;

    // Persiste el estado entre navegaciones completas y de otro origen.
    const getHUDState = (key) => {
        try {
            const val = sessionStorage.getItem(key);
            if (val !== null) return val;
        } catch (e) { }

        try {
            if (window.name && window.name.startsWith('{')) {
                const state = JSON.parse(window.name);
                return state[key];
            }
        } catch (e) { }
        return undefined;
    };

    const saveHUDState = (key, value) => {
        try { sessionStorage.setItem(key, String(value)); } catch (e) { }
        try {
            let state = {};
            if (window.name && window.name.startsWith('{')) {
                try { state = JSON.parse(window.name); } catch (e) { }
            }
            state[key] = value;
            window.name = JSON.stringify(state);
        } catch (e) { }
    };

    // Expone los helpers en window para los otros scripts del HUD.
    window._getAntigravityState = getHUDState;
    window._saveAntigravityState = saveHUDState;

    const esVerdad = (v) => v === true || v === 'true';

    // Estado del HUD. Se guarda en sessionStorage para que el aura no parpadee al
    // navegar: se recupera en cada documento nuevo.
    const estado = {
        activo: esVerdad(getHUDState('_ag_hud_active')),
        razona: getHUDState('_ag_hud_razona') === undefined ? true : esVerdad(getHUDState('_ag_hud_razona')),
        objetivo: getHUDState('_ag_hud_texto') || '',   // el pensamiento entero
        mostrado: '',                                    // lo ya tecleado
        pensando: false,
        actividad: 0.0,                                  // 0 reposo .. 1 tecleando
        etiqueta: getHUDState('_ag_hud_etiqueta') || '',
        onda: null,
        tecleo: null,
    };
    if (estado.objetivo) { estado.mostrado = estado.objetivo; estado.pensando = true; }

    // Hoja con new CSSStyleSheet, no <style> en línea: en una web con style-src estricto el <style>
    // se bloquea y el HUD perdería position fixed y z-index.
    const CSS_DEL_HUD = `__HUD_CSS_CONTENT__`;
    let hojaAdoptada = null;

    const estilosPuestos = () => {
        if (hojaAdoptada) return document.adoptedStyleSheets.includes(hojaAdoptada);
        const style = document.getElementById('atlas-cgi-style');
        return !!(style && style.isConnected && style.textContent);
    };

    const aplicarEstilos = () => {
        if (estilosPuestos()) return;
        try {
            if (!hojaAdoptada) {
                hojaAdoptada = new CSSStyleSheet();
                hojaAdoptada.replaceSync(CSS_DEL_HUD);
            }
            document.adoptedStyleSheets = [...document.adoptedStyleSheets, hojaAdoptada];
            return;
        } catch (e) {
            // Sin CSSStyleSheet construible se vuelve al <style> en línea, que sirve en cualquier
            // web sin style-src estricto.
            hojaAdoptada = null;
        }
        let style = document.getElementById('atlas-cgi-style');
        if (!style) {
            style = document.createElement('style');
            style.id = 'atlas-cgi-style';
            style.textContent = CSS_DEL_HUD;
        }
        if (!style.parentElement || !style.isConnected) {
            (document.head || document.documentElement).appendChild(style);
        }
    };

    // Aura y caja de pensamiento, creados una vez en el contenedor. Lo visible lo deciden
    // data-atlas-activo, data-atlas-pensando y el CSS.
    const elemento = (tag, clase, padre) => {
        const el = document.createElement(tag);
        if (clase) el.className = clase;
        padre.appendChild(el);
        return el;
    };

    const construir = (container) => {
        if (container.querySelector('.atlas-aura')) return;
        const aura = elemento('div', 'atlas-aura', container);
        elemento('div', 'atlas-aura-reposo', aura);
        elemento('div', 'atlas-aura-pico', aura);

        const caja = elemento('div', 'atlas-pensamiento', container);
        const cab = elemento('div', 'atlas-pensamiento-cabecera', caja);
        elemento('span', 'atlas-pensamiento-titulo', cab).textContent = 'ATLAS';
        elemento('span', 'atlas-pensamiento-estado', cab);
        elemento('span', 'atlas-dial', cab);
        // El texto va en un único bloque: el CSS lo ancla abajo y lo recorta por arriba,
        // así las últimas líneas se ven sin leer scrollHeight.
        const texto = elemento('div', 'atlas-pensamiento-texto', caja);
        const lineas = elemento('div', 'atlas-pensamiento-lineas', texto);
        elemento('span', 'atlas-pensamiento-cuerpo', lineas);
        elemento('span', 'atlas-cursor', lineas);
        const onda = elemento('canvas', 'atlas-onda', caja);
        onda.width = 317; onda.height = 32;
    };

    // Escribe el texto sin leer el layout: leer scrollHeight en cada letra fuerza a
    // recalcular la página entera.
    const escribirTexto = (container) => {
        const cuerpo = container.querySelector('.atlas-pensamiento-cuerpo');
        if (cuerpo && cuerpo.textContent !== estado.mostrado) cuerpo.textContent = estado.mostrado;
    };

    const pintarEstado = () => {
        const container = document.getElementById('atlas-cgi-container');
        if (!container) return;
        // Solo se escriben los atributos que cambian: cada escritura provoca un recálculo de
        // estilo.
        const activo = estado.activo ? '1' : '0';
        if (container.getAttribute('data-atlas-activo') !== activo) container.setAttribute('data-atlas-activo', activo);
        const mostrarCaja = estado.activo && estado.pensando && estado.razona && !!estado.objetivo;
        const pensando = mostrarCaja ? '1' : '0';
        if (container.getAttribute('data-atlas-pensando') !== pensando) container.setAttribute('data-atlas-pensando', pensando);
        escribirTexto(container);
        const etiqueta = container.querySelector('.atlas-pensamiento-estado');
        if (etiqueta && etiqueta.textContent !== estado.etiqueta) etiqueta.textContent = estado.etiqueta;
        if (mostrarCaja) arrancarOnda(container); else pararOnda();
    };

    // Tecleo por reloj: una letra cada MS_POR_LETRA (15 ms), solo en el nodo de texto.
    // Un cuadro retrasado recupera las letras pendientes.
    const MS_POR_LETRA = 15;
    const teclear = () => {
        if (estado.tecleo) return;
        estado.tecleoDesde = performance.now();
        estado.tecleoBase = estado.mostrado.length;
        const paso = (ahora) => {
            if (!estado.pensando || estado.mostrado.length >= estado.objetivo.length) {
                estado.tecleo = null;
                return;
            }
            const hasta = Math.min(estado.objetivo.length,
                estado.tecleoBase + Math.floor((ahora - estado.tecleoDesde) / MS_POR_LETRA));
            if (hasta > estado.mostrado.length) {
                estado.mostrado = estado.objetivo.slice(0, hasta);
                estado.actividad = Math.min(1.0, estado.actividad + 0.35);
                const container = document.getElementById('atlas-cgi-container');
                if (container) escribirTexto(container);
            }
            estado.tecleo = requestAnimationFrame(paso);
        };
        estado.tecleo = requestAnimationFrame(paso);
    };

    // Osciloscopio con las fórmulas de overlay.py.
    // Solo corre con la caja visible, a unos 30 cuadros por segundo.
    let anguloOnda = 0;
    const arrancarOnda = (container) => {
        if (estado.onda) return;
        const canvas = container.querySelector('.atlas-onda');
        if (!canvas || !canvas.getContext) return;
        const ctx = canvas.getContext('2d');
        let ultimo = 0;
        const cuadro = (t) => {
            if (!estado.onda) return;
            estado.onda = requestAnimationFrame(cuadro);
            if (t - ultimo < 33) return;
            ultimo = t;
            anguloOnda = (anguloOnda + 6) % 360;
            estado.actividad = Math.max(0.0, estado.actividad - 0.02 * 2);
            const w = canvas.width, h = canvas.height, act = estado.actividad;
            const freq = 0.05 + 0.13 * act, amp = 4.0 + 7.0 * act, vel = anguloOnda * (0.02 + 0.06 * act);
            ctx.clearRect(0, 0, w, h);
            ctx.beginPath();
            ctx.strokeStyle = 'rgba(0,255,255,0.10)';
            ctx.lineWidth = 1;
            ctx.moveTo(0, h / 2); ctx.lineTo(w, h / 2); ctx.stroke();
            ctx.beginPath();
            const puntos = 50, paso = w / puntos;
            for (let i = 0; i <= puntos; i++) {
                const y = h / 2 + Math.sin(i * freq + vel) * amp + Math.sin(i * freq * 2.3 - vel * 1.5) * amp * 0.35;
                if (i === 0) ctx.moveTo(0, y); else ctx.lineTo(i * paso, y);
            }
            ctx.strokeStyle = 'rgba(0,255,255,' + ((70 + 70 * act) / 255).toFixed(3) + ')';
            ctx.lineWidth = 1.8;
            ctx.stroke();
        };
        estado.onda = requestAnimationFrame(cuadro);
    };
    const pararOnda = () => {
        if (estado.onda) { cancelAnimationFrame(estado.onda); estado.onda = null; }
    };

    // Llamado desde browser/web_controller.py (set_hud_active, show_thought,
    // stream_thought_chunk, clear_thought) y browser/navigator.py (actualizar_hud).
    window.setAtlasHUDActive = (active, razona) => {
        estado.activo = !!active;
        if (razona !== undefined) { estado.razona = !!razona; saveHUDState('_ag_hud_razona', estado.razona); }
        saveHUDState('_ag_hud_active', estado.activo);
        if (!estado.activo) window.atlasHUDPensamiento('', 'limpiar');
        pintarEstado();
    };

    // modo: 'nuevo' teclea; 'sigue' continúa si el texto extiende al anterior;
    // 'restaurar' lo muestra ya escrito; 'limpiar' quita la caja sin fundido.
    window.atlasHUDPensamiento = (texto, modo) => {
        texto = String(texto || '');
        if (modo === 'limpiar' || !texto) {
            estado.pensando = false; estado.objetivo = ''; estado.mostrado = ''; estado.actividad = 0;
            saveHUDState('_ag_hud_texto', '');
            pintarEstado();
            return;
        }
        if (modo === 'restaurar') {
            // Documento nuevo (otro origen): el texto se pone entero, sin teclearlo.
            estado.objetivo = texto; estado.mostrado = texto; estado.pensando = true;
            saveHUDState('_ag_hud_texto', estado.objetivo);
            pintarEstado();
            return;
        }
        if (modo === 'sigue' && texto.startsWith(estado.objetivo)) {
            estado.objetivo = texto;
        } else {
            estado.objetivo = texto;
            estado.mostrado = '';
            estado.tecleoDesde = performance.now();   // texto nuevo: el reloj empieza aqui
            estado.tecleoBase = 0;
        }
        estado.pensando = true;
        saveHUDState('_ag_hud_texto', estado.objetivo);
        pintarEstado();
        teclear();
    };

    // Etiqueta de la cabecera de la caja, por ejemplo '2/17 · leyendo': turno y estado.
    // No lleva FPS ni URL.
    const ESTADOS = { 'LEYENDO DOM': 'leyendo', 'DECIDIENDO': 'pensando' };
    window.updateAtlasHUD = (modo, url, turno, estadoTxt) => {
        const palabra = ESTADOS[estadoTxt] || String(estadoTxt || '').toLowerCase();
        estado.etiqueta = [turno, palabra].filter(Boolean).join(' · ');
        saveHUDState('_ag_hud_etiqueta', estado.etiqueta);
        pintarEstado();
    };

    const injectCgi = () => {
        if (!document.documentElement) return;

        aplicarEstilos();

        let container = document.getElementById('atlas-cgi-container');
        if (!container || !container.isConnected) {
            if (container) container.remove();
            container = document.createElement('div');
            container.id = 'atlas-cgi-container';
            document.documentElement.appendChild(container);
        }
        construir(container);

        if (window._registerAntigravityInteractions) {
            window._registerAntigravityInteractions(container);
        }

        pintarEstado();
    };

    window._injectCgiFunc = injectCgi;

    if (document.documentElement) injectCgi();
    else document.addEventListener('DOMContentLoaded', injectCgi);

    setInterval(() => {
        const container = document.getElementById('atlas-cgi-container');

        if (!container || !container.isConnected || !estilosPuestos()) {
            injectCgi();
            return;
        }

        if (container && (container.parentElement !== document.documentElement || !container.isConnected)) {
            document.documentElement.appendChild(container);
        }
    }, 500);
}
