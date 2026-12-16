# -*- coding: utf-8 -*-
"""Canal web: maneja programas Chromium (Spotify, Discord, VS Code…) por DevTools, con pasos
seguidos.
"""

from __future__ import annotations

import json
import os

# Topes de lo que el modelo ve de una ventana: número de elementos y de texto.
TOPE_ELEMENTOS = 230
TOPE_TEXTO = 5000

_JS: dict = {}


def leer_js(nombre: str) -> str:
    """El JavaScript de `escritorio/js/`, releído si cambió en disco."""
    ruta = os.path.join(os.path.dirname(os.path.abspath(__file__)), "js", nombre)
    marca = os.path.getmtime(ruta)
    previo = _JS.get(nombre)
    if not previo or previo[0] != marca:
        with open(ruta, encoding="utf-8") as f:
            _JS[nombre] = previo = (marca, f.read().strip())
    return previo[1]


def js_extraer() -> str:
    return (leer_js("extraer.js").replace("__TOPE__", str(TOPE_ELEMENTOS))
            .replace("__TOPE_TEXTO__", str(TOPE_TEXTO)))


def _lit(valor) -> str:
    """Un valor de Python como literal de JavaScript."""
    return json.dumps(valor, ensure_ascii=False)


def _js_localizar(indice: int) -> str:
    """Busca ahora el elemento con ese índice, lo trae a la vista y devuelve el punto donde pulsar.
    """
    return ("(() => { const A = window.__atlasEsc || {}; const e = (A.els || [])[%d];"
            " if (!e || !e.isConnected) return {ok: false, motivo: 'ya_no_esta'};"
            " let r = e.getBoundingClientRect();"
            " if (r.top < 0 || r.bottom > innerHeight || r.left < 0 || r.right > innerWidth) {"
            " e.scrollIntoView({block: 'center', inline: 'nearest', behavior: 'instant'}); r = e.getBoundingClientRect(); }"
            " if (r.width < 1 || r.height < 1) return {ok: false, motivo: 'no_se_ve'};"
            " const x = Math.round(Math.min(Math.max(r.left + r.width / 2, 2), innerWidth - 3)),"
            " y = Math.round(Math.min(Math.max(r.top + r.height / 2, 2), innerHeight - 3));"
            " const t = document.elementFromPoint(x, y);"
            " if (!(t && (t === e || e.contains(t) || t.contains(e)))) {"
            " const q = t ? ((t.getAttribute('aria-label') || t.innerText || t.tagName || '') + '').trim().slice(0, 60) : '';"
            " return {ok: false, motivo: 'tapado', por: q}; }"
            " A.p = {x, y}; return {ok: true, x, y}; })()" % int(indice))


def _hud(llamada: str) -> dict:
    """Un paso que mueve el HUD de la página. Nunca rompe la orden: si el HUD no está, no pasa nada."""
    return {"js": "(async () => { try { const h = (window.__atlasEsc || {}).hud; if (h) await h.%s; } catch (e) {} return true; })()"
                  % llamada}


def _preparar(rotulo: str = "") -> list:
    """Pasos previos a toda orden: pone el HUD, enciende su marco y toma la firma de la página antes
    de tocarla.
    """
    return [{"js": leer_js("hud.js")}, _hud("marco(true, %s)" % _lit(rotulo or "Atlas está manejando esta ventana")),
            {"firma": 1, "en": "f0"}]


def _cierre(cambio: int = 1200, tope: int = 3500, quieto: int = 450) -> list:
    """Pasos finales de toda orden que actúa: esperan a que la página se asiente y la leen.

    Por defecto `cambio` 1200, `tope` 3500 y `quieto` 450 ms. Tras un Intro, más: los resultados
    llegan tras el título.
    """
    return [{"asentar": {"quieto": int(quieto), "tope": int(tope), "desde": "$f0", "cambio": int(cambio)}},
            {"js": js_extraer(), "en": "vista"}]


def pasos_ver(rotulo: str = "") -> list:
    return _preparar(rotulo) + [{"js": js_extraer(), "en": "vista"}]


def _clic_cdp(x, y, modo: str, mods: int = 0, ms: int = 0, si: str = "") -> list:
    """Clic por `Input.dispatchMouseEvent`: `mods` son los bits de CDP (Alt 1, Ctrl 2, Mayús 8) y
    `ms` el tiempo pulsado. En un doble, el segundo par lleva `clickCount` 2. `si` solo si `$p`
    está localizado.
    """
    boton = "right" if modo == "derecho" else "left"
    condicion = {"si": si} if si else {}

    def evento(tipo, botones, clics):
        return dict({"cdp": "Input.dispatchMouseEvent",
                     "params": {"type": tipo, "x": x, "y": y, "button": "none" if tipo == "mouseMoved" else boton,
                                "buttons": botones, "clickCount": clics, "modifiers": int(mods)}}, **condicion)
    pasos = [evento("mouseMoved", 0, 0)]
    for clics in ((1, 2) if modo == "doble" else (1,)):
        pasos.append(evento("mousePressed", 2 if boton == "right" else 1, clics))
        if ms:
            pasos.append(dict({"espera": int(ms)}, **condicion))
        pasos.append(evento("mouseReleased", 0, clics))
    return pasos


def pasos_clic(indice: int, modo: str = "clic", rotulo: str = "", etiqueta: str = "", mods: int = 0,
               ms: int = 0) -> list:
    """Pulsa el elemento `indice` moviendo el puntero hasta él. Con `mods` o `ms` usa `_clic_cdp`;
    si no, el paso `raton`.
    """
    pasos = _preparar(rotulo) + [
        {"js": _js_localizar(indice), "en": "p"},
        dict(_hud("ir(window.__atlasEsc.p.x, window.__atlasEsc.p.y, %s)" % _lit(etiqueta or "Atlas")), si="$p.ok"),
        dict(_hud("clic(%s)" % ("true" if modo == "doble" else "false")), si="$p.ok"),
    ]
    if mods or ms:
        pasos += _clic_cdp("$p.x", "$p.y", modo, mods, ms, si="$p.ok")
    else:
        pasos.append({"raton": modo, "x": "$p.x", "y": "$p.y", "si": "$p.ok"})
    return pasos + _cierre()


def _js_cursor(indice: int, modo: str, buscar: str = "", primera: str = "", envia: bool = False) -> str:
    """Coloca el cursor de `indice`: reemplazar, añadir, insertar o cambiar (sobre `buscar`), o
    `auto`. Con `envia` no toca un cuadro multilínea con texto. Devuelve {ok, antes, sep, modo} o
    {ok: false, motivo}.
    """
    return ("(() => { const e = ((window.__atlasEsc || {}).els || [])[%d];"
            " if (!e || !e.isConnected) return {ok: false, motivo: 'ya_no_esta'};"
            " e.focus(); let m = %s; const b = %s, p0 = %s, envia = %s;"
            " const campo = typeof e.value === 'string' && typeof e.setSelectionRange === 'function';"
            " const am = e.getAttribute ? e.getAttribute('aria-multiline') : null;"
            " const t = campo ? e.value : (e.innerText || ''),"
            " multi = e.tagName === 'TEXTAREA' || am === 'true' || (!campo && am !== 'false');"
            " const marcar = r => { const s = getSelection(); s.removeAllRanges(); s.addRange(r); };"
            " if (m === 'auto') { if (!multi) m = 'reemplazar';"
            " else if (envia && t.trim()) return {ok: false, motivo: 'tenia_texto', antes: t.length}; else m = 'añadir'; }"
            " if (m === 'reemplazar') { if (campo) e.select(); else document.execCommand('selectAll', false, null);"
            " return {ok: true, antes: t.length, sep: '', modo: m}; }"
            " if (m === 'cambiar') { const i = b ? t.indexOf(b) : -1; if (i < 0) return {ok: false, motivo: 'no_esta'};"
            " if (campo) { e.setSelectionRange(i, i + b.length); return {ok: true, antes: t.length, sep: '', modo: m}; }"
            " const w = document.createTreeWalker(e, NodeFilter.SHOW_TEXT); let n;"
            " while ((n = w.nextNode())) { const j = n.data.indexOf(b); if (j >= 0) { const r = document.createRange();"
            " r.setStart(n, j); r.setEnd(n, j + b.length); marcar(r); return {ok: true, antes: t.length, sep: '', modo: m}; } }"
            " return {ok: false, motivo: 'no_esta'}; }"
            " if (m === 'añadir') { if (campo) e.setSelectionRange(t.length, t.length);"
            " else { const r = document.createRange(); r.selectNodeContents(e); r.collapse(false); marcar(r); }"
            " return {ok: true, antes: t.length, modo: m,"
            " sep: t.length && !/\\s$/.test(t) && p0 && !/^\\s/.test(p0) ? (multi ? '\\n' : ' ') : ''}; }"
            " try { if (campo) { const f = e.selectionEnd; if (typeof f === 'number') e.setSelectionRange(f, f); }"
            " else { const s = getSelection(); if (s && s.rangeCount && !s.isCollapsed && e.contains(s.focusNode)) s.collapseToEnd(); } }"
            " catch (x) {}"
            " return {ok: true, antes: t.length, sep: '', modo: m}; })()"
            % (int(indice), _lit(modo), _lit(buscar or ""), _lit(str(primera or "")[:1]), "true" if envia else "false"))


def _insertar(texto: str, si: str = "", pegar: bool = True) -> list:
    """Escribe `texto` donde esté el cursor. Con `pegar`, entra por `Input.insertText`; si no, por
    el paso `texto`. Si empieza por «$», va siempre por `insertText`, que no lo toma por
    variable.
    """
    texto = str(texto)
    pasos, cabeza = [], len(texto) - len(texto.lstrip("$"))
    if cabeza:
        pasos.append({"js": "document.execCommand('insertText', false, %s)" % _lit(texto[:cabeza])})
        texto = texto[cabeza:]
    if texto:
        pasos.append({"cdp": "Input.insertText", "params": {"text": texto}} if pegar else {"texto": texto})
    return [dict(p, si=si) for p in pasos] if si else pasos


def pasos_escribir(indice: int, texto: str, enter: bool = False, vaciar: bool = True, rotulo: str = "",
                   modo: str = "", buscar: str = "", pegar: bool = False) -> list:
    """Escribe en el campo `indice`; `vaciar` sustituye lo que hay y `enter` envía. Con `modo` (ver
    `_js_cursor`) `vaciar` no cuenta. Insertar no pulsa el campo (movería el cursor); Intro solo
    si `$c.ok`.
    """
    visto = " ".join(str(texto).split())
    visto = ("pega: «" if pegar else "escribe: «") + (visto[:38] + "…" if len(visto) > 38 else visto) + "»"
    if not modo and vaciar:
        modo = "auto"
    if modo == "auto" and str(texto) == "":
        modo = "reemplazar"  # TYPE con texto vacío vacía el campo.
    pasos = _preparar(rotulo) + [
        {"js": _js_localizar(indice), "en": "p"},
        dict(_hud("ir(window.__atlasEsc.p.x, window.__atlasEsc.p.y, %s)" % _lit(visto)), si="$p.ok"),
        dict(_hud("clic(false)"), si="$p.ok"),
    ]
    if modo != "insertar":
        pasos += [{"raton": "clic", "x": "$p.x", "y": "$p.y", "si": "$p.ok"}, {"espera": 90, "si": "$p.ok"}]
    if modo:
        pasos.append({"js": _js_cursor(indice, modo, buscar, str(texto)[:1], envia=enter), "en": "c", "si": "$p.ok"})
        pasos.append({"cdp": "Input.insertText", "params": {"text": "$c.sep"}, "si": "$c.sep"})
        pasos += _insertar(texto, si="$c.ok", pegar=pegar)
        if str(texto) == "" and modo in ("reemplazar", "cambiar"):
            pasos.append({"tecla": TECLAS["backspace"], "si": "$c.ok"})
    else:
        if texto != "":
            pasos.append({"texto": str(texto), "si": "$p.ok"})
    if enter:
        # Un Intro suele pedir algo a internet (una búsqueda, un envío): se espera más a que la página cambie.
        listo = "$c.ok" if modo else "$p.ok"
        pasos += [{"espera": 120, "si": listo}, {"firma": 1, "en": "f0"}, {"tecla": TECLAS["enter"], "si": listo}]
        return pasos + _cierre(cambio=3000, tope=7000, quieto=900)
    return pasos + _cierre()


def pasos_clic_en(x: float, y: float, modo: str = "clic", rotulo: str = "", mods: int = 0, ms: int = 0) -> list:
    """Pulsa en un punto de la página, en sus píxeles, para lienzos, juegos o mapas. Con `mods` o
    `ms` usa `_clic_cdp` sin `si`, porque no hay elemento localizado.
    """
    x, y = int(round(float(x))), int(round(float(y)))
    pasos = _preparar(rotulo) + [
        _hud("ir(%d, %d, %s)" % (x, y, _lit("Atlas"))), _hud("clic(%s)" % ("true" if modo == "doble" else "false"))]
    pasos += _clic_cdp(x, y, modo, mods, ms) if (mods or ms) else [{"raton": modo, "x": x, "y": y}]
    return pasos + _cierre()


def pasos_escribir_en(x, y, texto: str, enter: bool = False, rotulo: str = "") -> list:
    """Escribe en el punto (x, y) de la página o, sin punto, donde esté el cursor. No usa elementos
    de la lista.
    """
    pasos = _preparar(rotulo)
    if x is not None and y is not None:
        x, y = int(round(float(x))), int(round(float(y)))
        pasos += [_hud("ir(%d, %d, %s)" % (x, y, _lit("escribe"))), _hud("clic(false)"),
                  {"raton": "clic", "x": x, "y": y}, {"espera": 90}]
    if str(texto) != "":
        pasos.append({"texto": str(texto)})
    if enter:
        pasos += [{"espera": 120}, {"firma": 1, "en": "f0"}, {"tecla": TECLAS["enter"]}]
        return pasos + _cierre(cambio=3000, tope=7000, quieto=900)
    return pasos + _cierre()


def pasos_pegar(indice, texto: str, modo: str = "", buscar: str = "", rotulo: str = "") -> list:
    """Escribe `texto` con `Input.insertText`. Con `indice`, en ese campo según `modo` (por defecto
    `auto`, lo decide la página). Sin `indice`, donde esté el cursor.
    """
    if indice is None:
        return _preparar(rotulo) + [_hud("decir(%s)" % _lit("pega"))] + _insertar(texto) + _cierre()
    return pasos_escribir(int(indice), texto, rotulo=rotulo, modo=modo or "auto", buscar=buscar, pegar=True)


def pasos_copiar(indice=None, seleccion: bool = False, desde: int = 0, tope: int = 200000) -> list:
    """Copia el valor o texto de `indice`, sus filas si es tabla, `seleccion` o la página; nunca
    contraseñas. Desde `desde` (en tabla, la fila), máximo `tope`. Devuelve en `p`: {ok, texto,
    total, desde, filas, que}.
    """
    js = ("/*__atlas_copia*/ (() => { const A = window.__atlasEsc || {}, i = %s, tope = %d, D = %d;"
          " const e = i === null ? null : (A.els || [])[i];"
          " if (i !== null && (!e || !e.isConnected)) return {ok: false, motivo: 'ya_no_esta'};"
          " if (e && (e.type === 'password' || (e.closest && e.closest('input[type=password]')))) return {ok: false, motivo: 'contrasena'};"
          " let texto = '', filas = null, que = 'pagina';"
          " const tabla = e && e.closest ? (e.closest('table') || (e.querySelector ? e.querySelector('table') : null)) : null;"
          " if (%s) { const s = getSelection(); texto = s ? String(s) : ''; que = 'seleccion'; }"
          " else if (tabla) { const todas = tabla.rows, d0 = Math.min(D, todas.length); let n = 0, cortado = false; filas = [];"
          " for (let k = d0; k < todas.length; k++) { const f = Array.from(todas[k].cells).map(c => (c.innerText || '').trim());"
          " n += f.join('\\t').length + 1; if (n > tope && filas.length) { cortado = true; break; } filas.push(f); }"
          " texto = filas.map(f => f.join('\\t')).join('\\n');"
          " return {ok: true, texto, total: texto.length, desde: 0, filas, que: 'tabla', filas_total: todas.length,"
          " desde_fila: d0, hasta_fila: d0 + filas.length, cortado}; }"
          " else if (e) { texto = (typeof e.value === 'string' && e.value) ? e.value : (e.innerText || e.textContent || ''); que = 'elemento'; }"
          " else { texto = document.body ? document.body.innerText : ''; }"
          " const total = texto.length, d = Math.min(D, total);"
          " return {ok: true, texto: texto.slice(d, d + tope), total, desde: d, filas, que}; })()"
          % ("null" if indice is None else int(indice), int(tope), max(0, int(desde)), "true" if seleccion else "false"))
    return [{"js": js, "en": "p"}]


def _js_dos_puntos(desde: dict, hasta: dict) -> str:
    """Los dos extremos de un arrastre (un elemento por `el` o un punto `x`,`y`) y tres puntos
    intermedios: un salto directo no lo ven los programas.
    """
    return ("(() => { const A = window.__atlasEsc || {}; const a0 = %s, b0 = %s;"
            " const el = q => q.el === undefined ? null : (A.els || [])[q.el];"
            " for (const q of [a0, b0]) { const e = el(q); if (q.el !== undefined && (!e || !e.isConnected)) return {ok: false, motivo: 'ya_no_esta'};"
            " if (e) e.scrollIntoView({block: 'nearest', inline: 'nearest', behavior: 'instant'}); }"
            " const pt = q => { const e = el(q); if (!e) return {x: q.x, y: q.y}; const r = e.getBoundingClientRect();"
            " return r.width < 1 || r.height < 1 ? null : {x: Math.round(r.left + r.width / 2), y: Math.round(r.top + r.height / 2)}; };"
            " const a = pt(a0), b = pt(b0); if (!a || !b) return {ok: false, motivo: 'no_se_ve'};"
            " const m = k => ({x: Math.round(a.x + (b.x - a.x) * k), y: Math.round(a.y + (b.y - a.y) * k)});"
            " A.p = a; A.q = b;"
            " return {ok: true, x: a.x, y: a.y, bx: b.x, by: b.y, m1: m(0.2), m2: m(0.5), m3: m(0.8)}; })()"
            % (_lit(desde), _lit(hasta)))


def pasos_arrastrar(desde: dict, hasta: dict, rotulo: str = "", derecho: bool = False, mods: int = 0,
                    ms: int = 0) -> list:
    """Arrastra de un punto a otro: pulsa, mueve por pasos y suelta. El arrastre nativo HTML5 puede
    no detectarse. Con `mods`, cada evento lleva sus `modifiers`; `ms` fija la duración.
    """
    def raton(tipo, x, y, botones):
        paso = {"cdp": "Input.dispatchMouseEvent", "si": "$p.ok",
                "params": {"type": tipo, "x": x, "y": y, "button": "right" if derecho else "left",
                           "buttons": botones * (2 if derecho else 1), "clickCount": 1}}
        if mods:
            paso["params"]["modifiers"] = int(mods)
        return paso
    tramos = [max(20, int(ms) // 4)] * 4 if ms else [60, 60, 60, 140]
    return _preparar(rotulo) + [
        {"js": _js_dos_puntos(desde, hasta), "en": "p"},
        dict(_hud("ir(window.__atlasEsc.p.x, window.__atlasEsc.p.y, %s)" % _lit("arrastra desde aquí")), si="$p.ok"),
        raton("mouseMoved", "$p.x", "$p.y", 0), raton("mousePressed", "$p.x", "$p.y", 1), {"espera": 140, "si": "$p.ok"},
        dict(_hud("ir(window.__atlasEsc.q.x, window.__atlasEsc.q.y, %s)" % _lit("hasta aquí")), si="$p.ok"),
        raton("mouseMoved", "$p.m1.x", "$p.m1.y", 1), {"espera": tramos[0], "si": "$p.ok"},
        raton("mouseMoved", "$p.m2.x", "$p.m2.y", 1), {"espera": tramos[1], "si": "$p.ok"},
        raton("mouseMoved", "$p.m3.x", "$p.m3.y", 1), {"espera": tramos[2], "si": "$p.ok"},
        raton("mouseMoved", "$p.bx", "$p.by", 1), {"espera": tramos[3], "si": "$p.ok"},
        raton("mouseReleased", "$p.bx", "$p.by", 0),
    ] + _cierre(cambio=900, tope=3000)


_JS_SELECTOR_DE_FICHEROS = (
    "(() => { const e = ((window.__atlasEsc || {}).els || [])[%d]; if (!e) return null;"
    " if (e.matches && e.matches('input[type=file]')) return e;"
    " const d = e.querySelector ? e.querySelector('input[type=file]') : null; if (d) return d;"
    " const l = e.closest ? e.closest('label') : null;"
    " return l && l.control && l.control.type === 'file' ? l.control : null; })()")


def pasos_soltar_ficheros(rutas: list, indice=None, rotulo: str = "") -> list:
    """Suelta ficheros de la PC en la página, sin tocar el foco. Sobre `indice`: si es o contiene un
    selector de ficheros, se le dan a él; si no, se sueltan encima. Sin él, en el centro.
    """
    rutas = [str(r) for r in rutas]
    datos = {"items": [], "files": rutas, "dragOperationsMask": 1}
    pasos = _preparar(rotulo)
    if indice is not None:
        pasos += [
            {"js": _js_localizar(int(indice)), "en": "p"},
            {"cdp": "Runtime.evaluate", "en": "campo", "si": "$p.ok",
             "params": {"expression": _JS_SELECTOR_DE_FICHEROS % int(indice), "returnByValue": False}},
            {"cdp": "DOM.setFileInputFiles", "si": "$campo.result.objectId",
             "params": {"files": rutas, "objectId": "$campo.result.objectId"}},
        ]
    else:
        pasos.append({"js": "({ok: true, x: Math.round(innerWidth / 2), y: Math.round(innerHeight / 2)})", "en": "p"})
    for tipo in ("dragEnter", "dragOver", "drop"):
        paso = {"cdp": "Input.dispatchDragEvent", "si": "$p.ok",
                "params": {"type": tipo, "x": "$p.x", "y": "$p.y", "data": datos}}
        if indice is not None:
            paso["no"] = "$campo.result.objectId"
        pasos.append(paso)
    return pasos + [{"espera": 300}] + _cierre(cambio=2500, tope=6000, quieto=600)


def _js_guarda_intro(guarda) -> str:
    """Devuelve {ok, motivo}: ok es false con 'tenia_texto_intro' si el campo con el cursor tiene
    texto que no escribió la misión (`guarda`); sin campo, ok es true. Con saltos de línea,
    `varias: true`.
    """
    return ("(() => { try { let e = document.activeElement;"
            " while (e && e.shadowRoot && e.shadowRoot.activeElement) e = e.shadowRoot.activeElement;"
            " if (!e || e === document.body || e === document.documentElement) return {ok: true};"
            " const tipo = String(e.type || '').toLowerCase();"
            " const campo = e.tagName === 'TEXTAREA' || (e.tagName === 'INPUT'"
            " && ['', 'text', 'search', 'email', 'url', 'tel', 'number', 'password'].indexOf(tipo) >= 0);"
            " if (!campo && !e.isContentEditable) return {ok: true};"
            " const t = campo ? String(e.value || '') : String(e.innerText || '');"
            " const llano = s => String(s || '').normalize('NFD').toLowerCase().replace(/[^\\p{L}\\p{N}]/gu, '');"
            " const v = llano(t); if (!v) return {ok: true};"
            " const ys = (%s).map(llano).filter(y => y);"
            " for (const y of ys) { if (y === v || y.indexOf(v) >= 0) return {ok: true}; }"
            " let resto = v; for (const y of ys.filter(y => y.length >= 3).sort((a, b) => b.length - a.length))"
            " resto = resto.split(y).join('');"
            " if (!resto) return {ok: true};"
            " const r = {ok: false, motivo: 'tenia_texto_intro', antes: t.length};"
            " if (/\\n/.test(t)) r.varias = true; return r; } catch (x) { return {ok: true}; } })()"
            % _lit([str(x) for x in (guarda or [])]))


def pasos_tecla(combinacion: str, indice=None, rotulo: str = "", ms: int = 0, guarda=None) -> list:
    """Pulsa una tecla o atajo; `indice` da antes el foco a ese elemento, `ms` la mantiene pulsada.
    Con `guarda` no pulsa si el campo con el cursor tiene texto ajeno; solo para un Intro suelto.
    """
    tecla = tecla_cdp(combinacion)
    if tecla is None:
        return []
    pasos = _preparar(rotulo)
    if indice is not None:
        pasos += [{"js": _js_localizar(int(indice)), "en": "p"},
                  {"raton": "clic", "x": "$p.x", "y": "$p.y", "si": "$p.ok"}, {"espera": 80, "si": "$p.ok"}]
    if guarda is not None:
        pasos.append({"js": _js_guarda_intro(guarda), "en": "g"})
    pasos.append(_hud("decir(%s)" % _lit("tecla: " + combinacion)))
    if ms and int(ms) > 0:
        def evento(tipo):
            return {"cdp": "Input.dispatchKeyEvent",
                    "params": {"type": tipo, "key": tecla["key"], "code": tecla["code"], "modifiers": tecla["mod"],
                               "windowsVirtualKeyCode": tecla["vk"], "nativeVirtualKeyCode": tecla["vk"]}}
        return pasos + [evento("rawKeyDown"), {"espera": min(10000, int(ms))}, evento("keyUp")] + _cierre(cambio=900, tope=3000)
    return (pasos + [dict({"tecla": tecla}, **({"si": "$g.ok"} if guarda is not None else {}))]
            + (_cierre(cambio=3000, tope=7000, quieto=900) if tecla.get("key") == "Enter" else _cierre(cambio=900, tope=3000)))


def pasos_desplazar(indice=None, abajo: bool = True, cuanto: int = 600, rotulo: str = "") -> list:
    """La rueda sobre el elemento `indice` (o en el centro de la ventana)."""
    dy = int(cuanto) if abajo else -int(cuanto)
    pasos = _preparar(rotulo)
    if indice is not None:
        pasos += [{"js": _js_localizar(int(indice)), "en": "p"},
                  {"raton": "rueda", "x": "$p.x", "y": "$p.y", "dy": dy, "si": "$p.ok"}]
    else:
        pasos += [{"js": "({ok: true, x: Math.round(innerWidth / 2), y: Math.round(innerHeight / 2)})", "en": "p"},
                  {"raton": "rueda", "x": "$p.x", "y": "$p.y", "dy": dy}]
    return pasos + [{"espera": 250}] + _cierre(cambio=700, tope=2500, quieto=300)


def pasos_captura(ruta_en_la_pc: str) -> list:
    """Una foto de la página tal como está, sin el HUD encima. Sale aunque la ventana esté tapada."""
    return [{"js": "(() => { const h = document.getElementById('__atlas_esc_hud'); if (h) h.style.display = 'none'; return true; })()"},
            {"captura": ruta_en_la_pc, "en": "foto"},
            {"js": "(() => { const h = document.getElementById('__atlas_esc_hud'); if (h) h.style.display = ''; return true; })()"}]


def pasos_soltar() -> list:
    """Al acabar la misión: el marco se apaga."""
    return [_hud("marco(false)")]


def carga(puerto: int, pasos: list, titulo: str = "", plazo_ms: int = 15000) -> dict:
    """La carga de la orden `web` del ayudante."""
    return {"puerto": int(puerto), "titulo": titulo or "", "pasos": pasos, "plazo": int(plazo_ms)}


# Teclas

def _t(key, code, vk, text=""):
    return {"key": key, "code": code, "vk": vk, "mod": 0, "text": text}


TECLAS = {
    "enter": _t("Enter", "Enter", 13, "\r"), "tab": _t("Tab", "Tab", 9), "escape": _t("Escape", "Escape", 27),
    "backspace": _t("Backspace", "Backspace", 8), "delete": _t("Delete", "Delete", 46),
    "space": _t(" ", "Space", 32, " "), "up": _t("ArrowUp", "ArrowUp", 38), "down": _t("ArrowDown", "ArrowDown", 40),
    "left": _t("ArrowLeft", "ArrowLeft", 37), "right": _t("ArrowRight", "ArrowRight", 39),
    "home": _t("Home", "Home", 36), "end": _t("End", "End", 35), "pageup": _t("PageUp", "PageUp", 33),
    "pagedown": _t("PageDown", "PageDown", 34), "insert": _t("Insert", "Insert", 45),
}
TECLAS.update({f"f{n}": _t(f"F{n}", f"F{n}", 111 + n) for n in range(1, 13)})
_ALIAS = {"return": "enter", "intro": "enter", "esc": "escape", "supr": "delete", "del": "delete",
          "retroceso": "backspace", "espacio": "space", "arriba": "up", "abajo": "down", "izquierda": "left",
          "derecha": "right", "inicio": "home", "fin": "end", "repag": "pageup", "avpag": "pagedown",
          "arrowup": "up", "arrowdown": "down", "arrowleft": "left", "arrowright": "right"}
_MODIFICADORES = {"alt": 1, "ctrl": 2, "control": 2, "cmd": 4, "meta": 4, "win": 4, "shift": 8, "mayus": 8,
                  "mayús": 8}


def tecla_cdp(combinacion: str):
    """Convierte una combinación (`ctrl+a`, `Enter`, `shift+tab`) al formato del canal; None si no
    se entiende.
    """
    partes = [p.strip().lower() for p in str(combinacion or "").replace(" ", "").split("+") if p.strip()]
    if not partes:
        return None
    mod = 0
    for p in partes[:-1]:
        if p not in _MODIFICADORES:
            return None
        mod |= _MODIFICADORES[p]
    ultima = _ALIAS.get(partes[-1], partes[-1])
    if ultima in TECLAS:
        tecla = dict(TECLAS[ultima])
    elif len(ultima) == 1 and ultima.isalnum():
        letra = ultima.upper() if (mod & 8) else ultima
        tecla = _t(letra, ("Key" + ultima.upper()) if ultima.isalpha() else ("Digit" + ultima), ord(ultima.upper()), letra)
    else:
        return None
    tecla["mod"] = mod
    return tecla


# Motivos de error

MOTIVOS = {
    "ya_no_esta": "ese elemento ya no está en la ventana (cambió al actuar): usa los números de la lista nueva",
    "no_se_ve": "ese elemento no se ve ahora mismo: desplaza la ventana o abre lo que lo contiene",
    "tapado": "ese elemento está tapado por otra cosa (un diálogo o un menú abierto): atiende primero lo que lo tapa",
    "no_esta": "el trozo de `buscar` no está en ese campo tal como está ahora: no se cambió nada (mira lo que tiene)",
    "contrasena": "ese campo es de contraseña: no se copia ni se lee",
    "tenia_texto": ("ese cuadro de varias líneas ya tiene texto escrito (puede ser un borrador suyo): no se escribió ni se "
                    "envió nada. Si lo tuyo va solo, TYPE con `modo: reemplazar` (lo sustituye y se dice); si va detrás de "
                    "lo que hay, `modo: añadir`"),
    "tenia_texto_intro": ("ese campo tiene texto que no escribió esta misión (puede ser un borrador suyo): no se pulsó "
                          "Intro. Si el Intro tiene que ir igualmente (aceptar lo que ya pone, o enviar lo que él dejó "
                          "escrito), KEY con `modo: enviar_lo_suyo`; si lo tuyo va solo, TYPE con `modo: reemplazar` y "
                          "enter"),
    "tenia_texto_intro_varias": ("ese cuadro tiene varias líneas que no escribió esta misión (una nota, un documento o un "
                                 "borrador suyo): no se pulsó Intro. Si el Intro tiene que ir igualmente (un salto de línea "
                                 "en un editor, o enviar lo que él dejó escrito), KEY con `modo: enviar_lo_suyo`; para "
                                 "poner lo tuyo detrás de lo que hay, TYPE con `modo: añadir`"),
}


def leer_respuesta(dicho: dict) -> dict:
    """Convierte la respuesta del ayudante en `{ok, vista, p, error}`; `ok` solo si la orden se
    ejecutó entera. Si el elemento ya no estaba, se saltan los pasos del clic y `error` lo dice
    al agente.
    """
    if not isinstance(dicho, dict) or not dicho:
        return {"ok": False, "error": "el ayudante de la PC no contestó", "vista": None, "caido": True}
    vars_ = dicho.get("vars") if isinstance(dicho.get("vars"), dict) else {}
    vista = vars_.get("vista") if isinstance(vars_.get("vista"), dict) else None
    if not dicho.get("ok"):
        error = str(dicho.get("error") or "la orden no se completó")
        # Un socket cerrado o una conexión rechazada también cuentan como canal caído.
        caido = (error == "sin_pagina" or "WebException" in error or "WebSocket" in error or "conectar" in error
                 or "SocketException" in error or "IOException" in error)
        return {"ok": False, "error": error, "vista": vista, "caido": caido}
    p = vars_.get("p")
    # `c`: posición del cursor antes de escribir con `modo`; si falla, no se escribe.
    # `g`: guarda del Intro de KEY; si dice que no, no se pulsa.
    c = vars_.get("c")
    for paso in (p, c, vars_.get("g")):
        if isinstance(paso, dict) and not paso.get("ok"):
            motivo = MOTIVOS.get(str(paso.get("motivo")) + ("_varias" if paso.get("motivo") == "tenia_texto_intro"
                                                            and paso.get("varias") else ""),
                                 str(paso.get("motivo") or "no se pudo localizar"))
            if paso.get("por"):
                motivo += f" (encima hay: «{paso['por']}»)"
            if paso.get("motivo") == "tenia_texto" and isinstance(paso.get("antes"), int):
                motivo = motivo.replace("ya tiene texto escrito", f"ya tiene {paso['antes']} caracteres escritos", 1)
            return {"ok": False, "error": motivo, "vista": vista, "caido": False}
    return {"ok": True, "vista": vista, "p": p, "foto": vars_.get("foto"), "error": "",
            "cambio": vars_.get("cambio"), "c": c if isinstance(c, dict) else None}


def _una_linea(texto, tope: int) -> str:
    texto = " ".join(str(texto if texto is not None else "").split()).replace("❌", "✖")
    return texto if len(texto) <= tope else texto[:tope - 1] + "…"


def redactar(vista: dict) -> tuple:
    """`(texto, elementos)` de lo que dio `extraer.js`.
    `elementos` es `{número: {rol, n, x, y, w, h}}`: sirve para nombrar lo que se toca
    y para negarse a escribir una contraseña.
    """
    if not isinstance(vista, dict):
        return "(la ventana no devolvió nada)", {}
    lineas, elementos = [], {}
    for item in vista.get("lista") or []:
        if not isinstance(item, dict):
            continue
        if "t" in item:
            lineas.append("    " + _una_linea(item["t"], 160))
            continue
        try:
            numero = int(item.get("i"))
        except (TypeError, ValueError):
            continue
        rol = str(item.get("rol") or "?")
        partes = [f"[{numero}] {rol}"]
        if item.get("n"):
            partes.append(f"«{_una_linea(item['n'], 110)}»")
        if item.get("v") not in (None, "") and rol != "password":
            partes.append(f"= «{_una_linea(item['v'], 80)}»")
        if item.get("e"):
            partes.append("(" + ", ".join(str(e) for e in item["e"]) + ")")
        lineas.append(" ".join(partes))
        elementos[numero] = {"rol": rol, "n": str(item.get("n") or ""), "x": item.get("x"), "y": item.get("y"),
                             "w": item.get("w"), "h": item.get("h")}
    # Los avisos solo nombran los comandos que el agente tiene y no sugieren pasos innecesarios.
    pie = []
    if vista.get("dialogo"):
        pie.append("Hay un diálogo abierto ENCIMA: atiéndelo antes de tocar lo de detrás"
                   + (f" ({vista['tapados']} elementos de detrás no se enumeran)." if vista.get("tapados") else "."))
    if vista.get("cortado"):
        pie.append("La lista se cortó por larga: usa el buscador del propio programa, o SCROLL.")
    elif vista.get("mas_abajo") or vista.get("fuera"):
        pie.append("La ventana sigue más abajo: SCROLL solo si lo que buscas no está en esta lista.")
    if vista.get("visible") is False:
        pie.append("La ventana está minimizada u oculta: se puede manejar igual, pero el usuario no lo ve.")
    return "\n".join(lineas + (["— " + " ".join(pie)] if pie else [])), elementos
