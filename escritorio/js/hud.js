(() => {
    /*
     * Puntero de Atlas: dónde actúa y quién maneja. No recibe eventos; solo CSSOM, sin innerHTML ni
     * etiquetas style, por la política de contenido.
     */
    const A = window.__atlasEsc = window.__atlasEsc || {};
    if (A.hud && document.getElementById('__atlas_esc_hud')) return true;
    const AZUL = '#38bdf8', FONDO = 'rgba(15,23,42,.92)';
    const poner = (e, estilos) => { for (const k in estilos) e.style[k] = estilos[k]; return e; };
    const raiz = poner(document.createElement('div'), { position: 'fixed', left: '0', top: '0', right: '0', bottom: '0', zIndex: '2147483647', pointerEvents: 'none', contain: 'layout style' });
    raiz.id = '__atlas_esc_hud';
    raiz.setAttribute('aria-hidden', 'true');

    const marco = poner(document.createElement('div'), { position: 'absolute', left: '0', top: '0', right: '0', bottom: '0', border: '2px solid ' + AZUL, boxShadow: 'inset 0 0 22px rgba(56,189,248,.35)', opacity: '0', transition: 'opacity .25s' });
    const rotulo = poner(document.createElement('div'), { position: 'absolute', right: '14px', bottom: '12px', padding: '5px 10px', borderRadius: '999px', background: FONDO, color: '#e0f2fe', font: '600 12px/1.2 "Segoe UI",system-ui,sans-serif', border: '1px solid rgba(56,189,248,.55)', opacity: '0', transition: 'opacity .25s', maxWidth: '60%', whiteSpace: 'nowrap', overflow: 'hidden', textOverflow: 'ellipsis' });

    const puntero = poner(document.createElement('div'), { position: 'absolute', left: '0', top: '0', width: '26px', height: '30px', transform: 'translate(-200px,-200px)', opacity: '0', willChange: 'transform' });
    const svg = document.createElementNS('http://www.w3.org/2000/svg', 'svg');
    svg.setAttribute('viewBox', '0 0 26 30'); svg.setAttribute('width', '26'); svg.setAttribute('height', '30');
    const flecha = document.createElementNS('http://www.w3.org/2000/svg', 'path');
    flecha.setAttribute('d', 'M2 2 L2 23 L8 18 L12 27 L16 25 L12 16 L20 16 Z');
    flecha.setAttribute('fill', '#0ea5e9'); flecha.setAttribute('stroke', '#fff'); flecha.setAttribute('stroke-width', '1.6'); flecha.setAttribute('stroke-linejoin', 'round');
    svg.appendChild(flecha); puntero.appendChild(svg);
    const etiqueta = poner(document.createElement('div'), { position: 'absolute', left: '22px', top: '22px', padding: '3px 8px', borderRadius: '6px', background: FONDO, color: '#e0f2fe', font: '600 11px/1.3 "Segoe UI",system-ui,sans-serif', whiteSpace: 'nowrap', maxWidth: '340px', overflow: 'hidden', textOverflow: 'ellipsis' });
    etiqueta.textContent = 'Atlas';
    puntero.appendChild(etiqueta);
    raiz.appendChild(marco); raiz.appendChild(rotulo); raiz.appendChild(puntero);
    (document.body || document.documentElement).appendChild(raiz);

    let x = Math.round(innerWidth * 0.6), y = Math.round(innerHeight * 0.55), apagar = 0;
    const seVe = () => document.visibilityState === 'visible';
    const despertar = () => {
        puntero.style.opacity = '1';
        clearTimeout(apagar);
        apagar = setTimeout(() => { puntero.style.opacity = '0'; }, 7000);
    };
    A.hud = {
        /* Lleva el puntero hasta (nx, ny) y resuelve cuando llega. Con la ventana oculta no se anima: se coloca. */
        ir(nx, ny, texto) {
            if (!raiz.isConnected) (document.body || document.documentElement).appendChild(raiz);
            etiqueta.textContent = texto || 'Atlas';
            despertar();
            const de = 'translate(' + x + 'px,' + y + 'px)', a = 'translate(' + nx + 'px,' + ny + 'px)';
            const dist = Math.hypot(nx - x, ny - y), ms = Math.round(Math.min(420, 140 + dist * 0.45));
            x = nx; y = ny;
            puntero.style.transform = a;
            if (!seVe() || !puntero.animate) return Promise.resolve(false);
            try { puntero.animate([{ transform: de }, { transform: a }], { duration: ms, easing: 'cubic-bezier(.2,.8,.2,1)' }); } catch (e) { }
            return new Promise(r => setTimeout(() => r(true), ms + 30));
        },
        clic(doble) {
            despertar();
            const onda = poner(document.createElement('div'), { position: 'absolute', left: (x - 6) + 'px', top: (y - 6) + 'px', width: '12px', height: '12px', borderRadius: '50%', border: '2px solid ' + AZUL, background: 'rgba(56,189,248,.35)' });
            raiz.appendChild(onda);
            let fin = 450;
            try { onda.animate([{ transform: 'scale(1)', opacity: 1 }, { transform: 'scale(' + (doble ? 6 : 4.2) + ')', opacity: 0 }], { duration: fin, easing: 'ease-out' }); } catch (e) { fin = 0; }
            setTimeout(() => onda.remove(), fin + 40);
            return true;
        },
        decir(texto) { etiqueta.textContent = texto || 'Atlas'; despertar(); return true; },
        /* Marco que indica que Atlas maneja la ventana. Se apaga solo si nadie lo renueva. */
        marco(encendido, texto) {
            marco.style.opacity = encendido ? '1' : '0';
            rotulo.style.opacity = encendido ? '1' : '0';
            rotulo.textContent = texto || 'Atlas está manejando esta ventana';
            clearTimeout(A.hud._m);
            if (encendido) A.hud._m = setTimeout(() => A.hud.marco(false), 90000);
            else { puntero.style.opacity = '0'; }
            return true;
        }
    };
    return true;
})()
