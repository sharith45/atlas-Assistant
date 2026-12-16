# -*- coding: utf-8 -*-
"""Comprueba que el JavaScript del panel parsea y que Ajustes se monta.
Script y comprobaciones van juntos: un eval indirecto pierde los `const` de nivel superior.
"""
from __future__ import annotations

import ast
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile

AQUI = os.path.dirname(os.path.abspath(__file__))
RAIZ = os.path.dirname(os.path.dirname(os.path.dirname(AQUI)))
if RAIZ not in sys.path:
    sys.path.insert(0, RAIZ)

# Ficheros de la interfaz: el panel HTML y el servidor web que lo sirve.
PANEL = os.path.join(RAIZ, "web", "panel.html")
SERVIDOR = os.path.join(RAIZ, "core", "web_server.py")

bien = 0
mal = 0


def comprobar(nombre: str, condicion: bool, detalle: str = "") -> None:
    global bien, mal
    if condicion:
        bien += 1
        print(f"  [OK ] {nombre}" + (f" -> {detalle}" if detalle else ""))
    else:
        mal += 1
        print(f"  [MAL] {nombre}")
        if detalle:
            print(f"         {detalle}")


def _sacar_el_html() -> str | None:
    """Devuelve el HTML del panel (`web/panel.html`) tal cual lo recibe el navegador."""
    try:
        with open(PANEL, "r", encoding="utf-8") as f:
            return f.read()
    except OSError:
        return None


def _bloque(texto: str, cabecera: str) -> str:
    """Devuelve el bloque que abre `cabecera`, con las llaves balanceadas.

    Una cadena suelta puede aparecer en muchos sitios y dar verde aunque se quite lo vigilado.
    """
    i = texto.find(cabecera + " {")
    if i < 0:
        return ""
    j = i + len(cabecera) + 2
    nivel = 1
    while j < len(texto) and nivel:
        if texto[j] == "{":
            nivel += 1
        elif texto[j] == "}":
            nivel -= 1
        j += 1
    return texto[i:j]


def _funcion_js(texto: str, nombre: str) -> str:
    """Devuelve el cuerpo de la función JavaScript `nombre`."""
    i = texto.find("function " + nombre + "(")
    if i < 0:
        return ""
    llave = texto.find("{", i)
    return _bloque(texto, texto[i:llave].rstrip()) if llave > 0 else ""


# El DOM mínimo. Solo lo que la interfaz toca al cargar y al pintar Ajustes.
_ANTES = r"""
function nuevoNodo(tag) {
  const n = {
    tagName: (tag || 'div').toUpperCase(), style: {}, children: [], value: '',
    innerHTML: '', textContent: '', label: '', selected: false, className: '',
    checked: false, disabled: false, scrollTop: 0, scrollHeight: 0,
    offsetWidth: 100, offsetHeight: 100, parentNode: null, firstChild: null,
    options: [], selectedIndex: 0, dataset: {}, width: 300, height: 300,
    appendChild(c) { this.children.push(c); return c; },
    querySelector() { return nuevoNodo('div'); },
    querySelectorAll() { return []; },
    addEventListener() {}, removeEventListener() {}, focus() {}, blur() {},
    click() {}, remove() {}, contains() { return false; },
    closest() { return null; }, cloneNode() { return nuevoNodo(tag); },
    setAttribute() {}, getAttribute() { return null; },
    removeAttribute() {}, hasAttribute() { return false; },
    classList: { add() {}, remove() {}, toggle() {}, contains() { return false; } },
    getBoundingClientRect() { return {top:0,left:0,width:100,height:100,bottom:100,right:100}; },
    scrollTo() {}, insertAdjacentHTML() {},
    // El orbe pinta en un <canvas> nada más cargar. Sin esto el script muere
    // antes de llegar a Ajustes, que es lo que se venía a probar.
    getContext() { return new Proxy({}, { get: (_, p) =>
      (p === 'canvas' ? n
       : (p === 'createLinearGradient' || p === 'createRadialGradient')
         ? () => ({ addColorStop() {} })
       : p === 'measureText' ? () => ({ width: 10 })
       : () => undefined) }); },
  };
  // `<template>.content`. El limpiador de HTML del panel mete el texto en una
  // plantilla y recorre su contenido para quitar etiquetas y atributos
  // peligrosos; sin esto muere ahí y no se llega a mirar el chat. Devuelve
  // vacío a propósito: aquí no se prueba el limpiador, se prueba el chat, y el
  // `innerHTML` que sale es el que entró.
  if ((tag || '') === 'template') {
    n.content = { querySelectorAll: () => [], querySelector: () => null };
  }
  return n;
}
const porId = {};
globalThis.document = {
  getElementById(id) { return (porId[id] = porId[id] || nuevoNodo('div')); },
  createElement: nuevoNodo,
  querySelector() { return nuevoNodo('div'); },
  querySelectorAll() { return []; },
  addEventListener() {}, removeEventListener() {},
  body: nuevoNodo('body'), head: nuevoNodo('head'),
  documentElement: nuevoNodo('html'),
  createTextNode: (t) => ({ textContent: t }),
  execCommand() { return true; },
};
globalThis.window = globalThis;
globalThis.addEventListener = () => {};
globalThis.removeEventListener = () => {};
globalThis.matchMedia = () => ({ matches: false, addEventListener() {}, addListener() {} });
globalThis.requestAnimationFrame = () => 0;
globalThis.setInterval = () => 0;
globalThis.innerWidth = 1280; globalThis.innerHeight = 800;
globalThis.devicePixelRatio = 1;
globalThis.getComputedStyle = () => ({ getPropertyValue: () => '' });
globalThis.localStorage = { getItem: () => null, setItem: () => {}, removeItem: () => {} };
// La ventana ES una página web desde que se migró el panel: al cargar mira el
// protocolo para decidir si abre el WebSocket, y la sección activa sale de la
// ruta. En Node no hay `location`, así que se le da una de mentira.
globalThis.location = { protocol: 'http:', host: 'localhost:8000',
                        hostname: 'localhost', port: '8000',
                        pathname: '/', search: '', hash: '',
                        href: 'http://localhost:8000/', origin: 'http://localhost:8000',
                        assign() {}, replace() {}, reload() {} };
globalThis.WebSocket = function () {
  return { readyState: 0, send() {}, close() {}, addEventListener() {} };
};
// Diálogos nativos del navegador: no existen en Node. `true` en confirm()
// para poder ejercitar de verdad los botones "Eliminar" que preguntan antes.
globalThis.confirm = () => true;
globalThis.alert = () => {};
try { Object.defineProperty(globalThis, 'navigator',
      { value: { platform: 'Win32', userAgent: 'node' }, configurable: true }); } catch (e) {}
"""

_DESPUES = r"""
const problemas = [];
// Se miran los IDENTIFICADORES, no `globalThis`: ver el docstring del banco.
const _funciones = {
  renderSettings, switchSettingsSubTab, montarAjustesDeVoz,
  montarPromptDeWhatsapp, guardarLaVoz, probarLaVoz,
  guardarLaEscucha, guardarElPromptDeWhatsapp, llenarSelect,
  renderMCP, toggleMcpActive, deleteMcpEntry,
  openMcpInstallerModal, closeMcpInstallerModal, submitMcpInstallation,
};
for (const [n, f] of Object.entries(_funciones)) {
  if (typeof f !== 'function') problemas.push('falta ' + n + '()');
}

const vozEstado = {
  voces: [
    { id: 'es-CO-SalomeNeural',  nombre: 'Salome',  pais: 'Colombia', genero: 'mujer'  },
    { id: 'es-CO-GonzaloNeural', nombre: 'Gonzalo', pais: 'Colombia', genero: 'hombre' },
    { id: 'es-MX-JorgeNeural',   nombre: 'Jorge',   pais: 'Mexico',   genero: 'hombre' },
  ],
  // LA PUESTA NO ES LA PRIMERA, A PROPOSITO (29/11/2026). Siendolo, esto pasaba
  // igual con el selector sin marcar nada: el navegador ensena la primera. Y la
  // clave es la del servidor: que sea la misma lo vigila system_one.py, que
  // cruza lo que lee `montarAjustesDeVoz` con lo que manda `_estado_de_la_voz`
  // (aqui ponia `voz` y el servidor mandaba `voz_actual`).
  voz: 'es-CO-GonzaloNeural', velocidad: '+12%', tono: '+0Hz',
  silencio: '900', colgada: '1600',
};
try {
  renderSettings('medium', '100000', [], 'Sharith', '', [], [], vozEstado, '# hola');
} catch (e) { problemas.push('renderSettings lanzó: ' + e.message); }

const salida = { problemas };
try {
  salida.subtabs = (typeof SUBTABS_AJUSTES !== 'undefined') ? SUBTABS_AJUSTES : null;
  const sel = porId['voz-nombre'];
  salida.paises = sel ? sel.children.length : 0;
  salida.voces = sel ? sel.children.reduce((n, g) => n + (g.children ? g.children.length : 0), 0) : 0;
  salida.velocidades = (porId['voz-velocidad'] || {}).children.length;
  salida.pausas = (porId['voz-silencio'] || {}).children.length;
  salida.prompt_wa = (porId['wa-prompt'] || {}).value;
  // Lo marcado en el selector: el DOM de mentira no calcula `value`.
  const marcadas = () => porId['voz-nombre'].children
    .flatMap(g => [g].concat(g.children || [])).filter(o => o.selected).map(o => o.value);
  salida.voz_marcada = marcadas();
  // Y una que no esta en el catalogo (retirada, o de otro idioma).
  porId['voz-nombre'] = nuevoNodo('select');
  window.vozEstado = Object.assign({}, vozEstado, { voz: 'en-US-EmmaMultilingualNeural' });
  montarAjustesDeVoz();
  salida.voz_de_fuera = marcadas();
  switchSettingsSubTab('voz');
  salida.al_pulsar_voz = {
    voz:      (porId['settings-section-voz'] || {}).style.display,
    perfil:   (porId['settings-section-perfil'] || {}).style.display,
    whatsapp: (porId['settings-section-whatsapp'] || {}).style.display,
  };
} catch (e) { salida.problemas.push('al mirar el DOM: ' + e.message); }

// ── La lista de tareas se pinta como HTML, no como markdown ──────────────
//
// `core/todo_store.py` manda la burbuja YA MONTADA. Si pasa por
// `formatMarkdown`, su `<div ...>[\s\S]*?</div>` NO CODICIOSO parte el HTML
// anidado por el sitio equivocado y las filas acaban DENTRO de la barra de
// progreso, que mide 4 px con el desbordamiento oculto: se veia la cabecera,
// el "0/3", y debajo nada. Ver el comentario de `addChatMessage`.
try {
  const TODO = '<div style="padding:10px;">'
             + '<div style="font-weight:600;">Tareas de la mision - 0/3</div>'
             + '<div style="height:4px;overflow:hidden;"><div style="width:0%;"></div></div>'
             + '<div style="padding:2px 0;"><span>o</span><span>Descargar</span></div>'
             + '<div style="padding:2px 0;"><span>o</span><span>Instalar</span></div>'
             + '</div>';
  const antes = porId['chat-container'].children.length;
  addChatMessage('system_todo', TODO);
  const burbuja = porId['chat-container'].children[antes];
  salida.todo_intacto = burbuja ? (burbuja.innerHTML === TODO) : null;
  // Y EL CONTROL: que el camino viejo de verdad lo rompia. Si esto sale
  // false, el banco no esta midiendo nada.
  const roto = formatMarkdown(TODO);
  salida.markdown_lo_rompia = (roto !== TODO) && roto.includes('&lt;/div&gt;');
  // Un mensaje normal SI tiene que seguir pasando por el formateador.
  const antes2 = porId['chat-container'].children.length;
  addChatMessage('atlas', 'esto es **negrita**');
  const b2 = porId['chat-container'].children[antes2];
  salida.markdown_sigue_vivo = b2 ? b2.innerHTML.includes('<strong>') : null;
} catch (e) { salida.problemas.push('al probar la lista de tareas: ' + e.message); }

// ── La pestaña MCP corre sin lanzar, vacía y con datos ───────────────────
try {
  renderMCP([]);
  renderMCP([
    { nombre: 'packet-tracer', origen_url: 'https://github.com/x/y', activo: true },
    { nombre: 'otro-mcp', origen_url: '', activo: false },
  ]);
  toggleMcpActive('packet-tracer', false);
  deleteMcpEntry('packet-tracer');
  openMcpInstallerModal();
  closeMcpInstallerModal();
  salida.mcp_ok = true;
} catch (e) { salida.problemas.push('MCP lanzó: ' + e.message); }

// ── La tabla de dispositivos (28/09: varios equipos, apodo y principal) ──
//
// Se pinta con `fetch` de mentira y se mira el HTML que sale. El nombre del
// primer equipo lleva una comilla a propósito: el botón «Desvincular» metía el
// nombre, escapado para HTML, dentro de su `onclick`, y el navegador deshace el
// `&#39;` ANTES de correr el JavaScript: `x');alert(1);//` se ejecutaba.
async function probarDispositivos() {
  const peticiones = [];
  const nodosFalsos = [
    { node_id: 'node_aaaaaaaaaa', name: "x');alert(1);//", apodo: 'Proyector <b>',
      hostname: 'SALA-3', tipo: 'temporal', online: true, es_activo: false,
      principal: false, pantallas: 2, confinado: false, software_detectado: [] },
    { node_id: 'node_bbbbbbbbbb', name: 'Mi-PC', apodo: '', hostname: 'SHARITH-PC',
      tipo: 'permanente', online: true, es_activo: true, principal: true,
      pantallas: 1, confinado: false, software_detectado: [] },
  ];
  globalThis.fetch = async (url, opts) => {
    peticiones.push({ url, body: opts && opts.body ? JSON.parse(opts.body) : null });
    const cuerpo = url === '/api/nodes' ? { ok: true, nodos: nodosFalsos } : { ok: true };
    return { ok: true, status: 200, json: async () => cuerpo };
  };
  const r = {};
  await cargarDispositivos();
  const html = porId['lista-dispositivos-container'].innerHTML;
  r.apodo_manda = html.includes('Proyector &lt;b&gt;') && !html.includes('Proyector <b>');
  r.red_debajo = html.includes('SALA-3');
  r.principal = html.includes('uppercase;">Principal</span>') && !html.includes('>Activa</span>');
  r.hacer_principal = html.includes('Hacer principal');
  r.nombrar = html.includes("nombrarNodo('node_aaaaaaaaaa')");
  r.chips = html.includes('sin encierro') && html.includes('2 pantallas');
  r.pie = html.includes('te pregunta');
  // El `onclick` tal como lo ejecuta el navegador: con las entidades deshechas.
  r.onclicks = [...html.matchAll(/onclick="([^"]*)"/g)].map(m => m[1]
    .replace(/&#39;/g, "'").replace(/&quot;/g, '"').replace(/&#96;/g, '`').replace(/&amp;/g, '&'));
  r.onclick_limpio = r.onclicks.length > 0 && r.onclicks.every(o => !o.includes('alert('));

  globalThis.prompt = () => 'Proyector sala';
  await nombrarNodo('node_aaaaaaaaaa');
  const ren = peticiones.find(p => p.url === '/api/nodes/rename');
  r.rename = ren ? ren.body : null;

  // Temporal: 6 horas, apodo "Proyector" y Cancelar en «¿Encerrado?».
  const respuestas = ['6', 'Proyector'];
  globalThis.prompt = () => respuestas.shift();
  globalThis.confirm = () => false;
  await generarSentinelDesdeWeb('temporal');
  globalThis.confirm = () => true;
  const gen = peticiones.find(p => p.url === '/api/sentinels/generate');
  r.generate = gen ? gen.body : null;

  // «PC Principal» es la que marca el servidor, y nada más (28/09/2026). Sin
  // ella se pintaba el primero en línea -- el proyector --, que no es la que
  // usa Atlas.
  const metrica = porId['metric-nodos-activa'];
  r.metrica_con_principal = String(metrica.innerHTML).includes('Mi-PC');
  nodosFalsos.forEach(n => { n.principal = false; n.es_activo = false; });
  metrica.innerHTML = '';
  metrica.textContent = '';
  await cargarDispositivos();
  r.metrica_sin_principal = [metrica.textContent, metrica.innerHTML];
  return r;
}

// ── La tarjeta del proxy de Antigravity en Ajustes (01/12/2026, PANEL1) ──
//
// Se pinta con lo que manda el servidor: sin usar, compacta; con cuentas, una
// con un correo que lleva comillas y etiquetas. Lo que viene del servidor sale
// escapado, el id va en `data-cuenta` y nunca dentro de un onclick, la cuota
// null es «sin dato» y el 0 es «0 %», y «Quitar» pregunta antes de mandar nada.
function probarProxy() {
  const r = {};
  renderProxy({ se_usa: false, pildora: { texto: 'No se usa', nivel: 'info' }, cuentas: [],
                que_pasa: [{ texto: 'No se usa: ningún agente tiene un modelo de Antigravity.', nivel: 'info' }] });
  r.no_se_usa = {
    pill: porId['proxy-estado-pill'].innerHTML, dice: porId['proxy-que-pasa'].innerHTML,
    lista: porId['proxy-cuentas-list'].innerHTML, botones: porId['proxy-acciones'].innerHTML,
    visible: porId['proxy-cuentas-list'].style.display,
  };
  const malo = "x');alert(1);//<b>@x";
  const estadoCon = {
    se_usa: true, vivo: true, principal: 'gemini', pildora: { texto: 'En uso', nivel: 'ok' },
    que_pasa: [{ texto: 'Todas las cuentas vivas, sin cuota: la primera vuelve {hora}.', nivel: 'warn', hora: '2026-12-01T20:00:00Z' }],
    cuentas: [
      { id: 'c0@x', email: 'c0@x', activa: true, deshabilitada: false, se_puede_quitar: false,
        porque_no_se_quita: 'Es la activa: pasa antes a otra con «Usar esta».',
        cuota: { claude: { fraccion: null, reinicio: null }, gemini: { fraccion: 0, reinicio: '2026-12-01T20:00:00Z' } } },
      { id: malo, email: malo, activa: false, deshabilitada: false, se_puede_quitar: true, ultima_viva: true,
        cuota: null, cuota_motivo: 'Sin leer: pulsa «Actualizar cuota».' },
      { id: 'c2@x', email: 'c2@x', activa: false, deshabilitada: true, motivo_deshabilitada: 'TOS_VIOLATION <i>',
        se_puede_quitar: true, cuota: null },
    ],
  };
  renderProxy(estadoCon);
  const html = porId['proxy-cuentas-list'].innerHTML;
  r.escapado = html.includes('x&#39;') || (html.includes("x');alert(1);//&lt;b&gt;@x") && !html.includes('<b>@x'));
  r.motivo_escapado = html.includes('TOS_VIOLATION &lt;i&gt;') && !html.includes('TOS_VIOLATION <i>');
  r.onclicks = [...html.matchAll(/onclick="([^"]*)"/g)].map(m => m[1]
    .replace(/&#39;/g, "'").replace(/&quot;/g, '"').replace(/&amp;/g, '&'));
  r.usar = (html.match(/>Usar esta</g) || []).length;
  r.quitar = (html.match(/>Quitar</g) || []).length;
  r.cero = html.includes('>0 %<');
  r.sin_dato = html.includes('Claude: sin dato');
  r.gemini_primero = html.indexOf('Gemini') > -1 && html.indexOf('Gemini') < html.indexOf('Claude');
  r.clases = html.includes('settings-btn-secondary') && html.includes('status-pill ok')
          && html.includes('status-pill warn') && html.includes('status-pill info');
  r.hora_local = !porId['proxy-que-pasa'].innerHTML.includes('{hora}');
  // Segunda revisión: en español aunque el navegador no lo esté («a las 15:00», «el 1 dic a las 15:00»).
  r.hora_es = /vuelve (el \d+ [a-z]+ )?a las \d\d:\d\d\./.test(porId['proxy-que-pasa'].innerHTML);
  r.botones_abajo = porId['proxy-acciones'].innerHTML;

  const enviados = [];
  const enviarDeVerdad = window.enviarAlPuente;
  window.enviarAlPuente = (m) => enviados.push(m);
  const confirmar = globalThis.confirm;
  let preguntado = '';
  globalThis.confirm = (t) => { preguntado = t; return false; };
  quitarCuentaDelProxy(malo);
  r.cancelar_no_manda = enviados.length === 0 && preguntado.includes('última cuenta viva');
  globalThis.confirm = () => true;
  quitarCuentaDelProxy(malo);
  // Segunda revisión: con la orden en camino, la tarjeta se queda quieta hasta el pintado `tras_orden`;
  // un sondeo que llega antes no la suelta, y un segundo clic no manda nada.
  const quieta = porId['proxy-cuentas-list'].innerHTML + porId['proxy-acciones'].innerHTML;
  r.quieta_mientras_va = quieta.includes('Quitando…') && (quieta.match(/ disabled /g) || []).length >= 4;
  quitarCuentaDelProxy('c0@x');
  usarCuentaDelProxy('c2@x');
  renderProxy(estadoCon);
  rotarCuentaDelProxy();
  r.bloqueada_hasta_que_acaba = enviados.length === 1;
  renderProxy(Object.assign({}, estadoCon, { tras_orden: true }));
  r.suelta_al_acabar = !porId['proxy-cuentas-list'].innerHTML.includes(' disabled ');
  usarCuentaDelProxy('c2@x');
  renderProxy(Object.assign({}, estadoCon, { tras_orden: true }));
  rotarCuentaDelProxy();
  rotarCuentaDelProxy();
  globalThis.confirm = confirmar;

  // Nadie mira, nada se pide: oculta, ni el sondeo; sin gestos en 10 min, tampoco; al volver, sí.
  // En su propio try: si falta algo de aquí, se pone roja SU fila y no la tarjeta entera.
  const pedidos = () => enviados.filter(m => m === 'REQUEST_PROXY').length;
  const intervaloDeVerdad = globalThis.setInterval;
  try {
    const antesDeOcultar = pedidos();
    document.visibilityState = 'hidden';
    pedirEstadoDelProxy(true);
    r.oculta_no_pide = pedidos() === antesDeOcultar;
    document.visibilityState = 'visible';
    let tic = null;
    globalThis.setInterval = (f) => { tic = f; return 7; };
    proxyRefrescoAutomatico(true);
    globalThis.setInterval = intervaloDeVerdad;
    _proxyVuelveAMirar();
    r.al_volver_pide = pedidos() === antesDeOcultar + 1;
    window._proxyUltimoGesto = Date.now() - 11 * 60 * 1000;
    if (tic) tic();
    r.sin_nadie_delante_no_pide = !!tic && pedidos() === antesDeOcultar + 1;
    _proxyVuelveAMirar();
    r.con_un_gesto_vuelve = pedidos() === antesDeOcultar + 2;
  } catch (e) { r.sin_mirar_lanzo = e.message; }
  globalThis.setInterval = intervaloDeVerdad;
  document.visibilityState = 'visible';
  proxyRefrescoAutomatico(false);
  window.enviarAlPuente = enviarDeVerdad;
  r.enviados = enviados.filter(m => m !== 'REQUEST_PROXY');

  // La cuota que no miente: 0,3 % no es «0 %» ni ámbar; lo renovado después de leerlo dice que se renovó;
  // lo leído hace rato lo dice; y sin ninguna viva no se ofrece «Actualizar cuota».
  renderProxy({
    se_usa: true, vivo: true, principal: 'gemini', pildora: { texto: 'En uso', nivel: 'ok' }, que_pasa: [],
    cuentas: [
      { id: 'c0@x', email: 'c0@x', activa: true, cuota_leida_hace_s: 600,
        cuota: { gemini: { fraccion: 0.003, reinicio: null } } },
      { id: 'c3@x', email: 'c3@x', cuota_leida_hace_s: 30,
        cuota: { gemini: { fraccion: null, reinicio: '2026-12-01T20:00:00Z', renovada: true } } },
    ],
  });
  const cuotas = porId['proxy-cuentas-list'].innerHTML;
  r.casi_nada = cuotas.includes('&lt;1 %') && !cuotas.includes('>0 %<') && !cuotas.includes('#d97706');
  r.renovada = cuotas.includes('se renovó') && cuotas.includes('Actualizar cuota');
  r.leida_hace = cuotas.includes('Leída hace 10 min.') && (cuotas.match(/Leída hace/g) || []).length === 1;
  renderProxy({
    se_usa: true, vivo: true, pildora: { texto: 'Sin cuentas vivas', nivel: 'warn' }, que_pasa: [],
    cuentas: [{ id: 'c0@x', email: 'c0@x', activa: true, deshabilitada: true, cuota: null }],
  });
  r.sin_vivas_sin_actualizar = !porId['proxy-acciones'].innerHTML.includes('Actualizar cuota')
                            && porId['proxy-acciones'].innerHTML.includes('--login');

  // «Claves de Proveedores»: Antigravity ya no ofrece pegar una clave que el proxy no lee.
  window.allProvidersCached = [
    { id: 'antigravity', name: 'Google Antigravity', has_key: true, key_preview: '••••••••ocal' },
    { id: 'nvidia', name: 'NVIDIA', has_key: false, key_preview: null },
  ];
  window.rolesStateCached = [];
  buildProviderKeysList();
  const k = porId['provider-keys-list'].innerHTML;
  r.claves = !k.includes('data-provider="antigravity"') && !k.includes('ocal') && k.includes('data-provider="nvidia"')
          && k.includes('Proxy de Antigravity');
  return r;
}

try { salida.proxy = probarProxy(); }
catch (e) { salida.problemas.push('la tarjeta del proxy lanzó: ' + e.message); }

// ── «Vincular cuenta de Google» en la tarjeta del proxy (01/12/2026, VINCULAR1) ──
//
// Sale también sin ninguna cuenta (es cuando más falta); lo que viene del
// servidor va escapado; el clic sale UNA vez por el puente (la lista blanca
// del console.log lo deja pasar); con una esperando a Google se ofrece
// cancelarla; sin PC con el Sentinel nuevo se dice y se ofrece generarlo con
// el generador de Dispositivos; y sin proxy en uso, nada.
function probarVincular() {
  const r = {};
  const enviados = [];
  const enviarDeVerdad = window.enviarAlPuente;
  window.enviarAlPuente = (m) => enviados.push(m);
  try {
    window._proxyOcupadoCon = null;
    renderProxy({ se_usa: true, vivo: true, pildora: { texto: 'Sin cuentas', nivel: 'warn' }, que_pasa: [], cuentas: [],
                  vincular: { puede: true, motivo: 'ok', equipo: 'PC <b>de casa</b>', en_curso: null, ultima: null } });
    const a1 = porId['proxy-acciones'];
    r.sin_cuentas_con_boton = a1.style.display === 'flex' && a1.innerHTML.includes('>Vincular cuenta de Google<')
                              && a1.innerHTML.includes('--login') && a1.innerHTML.includes('PC &lt;b&gt;de casa')
                              && !a1.innerHTML.includes('<b>de casa');
    vincularCuentaDelProxy();
    vincularCuentaDelProxy();
    r.una_vez = enviados.filter(m => m === 'PROXY_VINCULAR').length === 1
                && porId['proxy-acciones'].innerHTML.includes('Abriendo Google');
    renderProxy({ se_usa: true, vivo: true, tras_orden: true, pildora: { texto: 'En uso', nivel: 'ok' }, que_pasa: [],
                  cuentas: [{ id: 'c0@x', email: 'c0@x', activa: true, cuota: null }],
                  vincular: { puede: true, equipo: 'PC', ultima: null,
                              en_curso: { equipo: 'PC', caduca_en: Date.now() / 1000 + 300, canjeando: false } } });
    const a2 = porId['proxy-acciones'].innerHTML;
    r.esperando = a2.includes('Esperando a que elijas la cuenta') && a2.includes('Cancelar la vinculación')
                  && !a2.includes('>Vincular cuenta de Google<') && a2.includes('--login');
    cancelarVinculacionDelProxy();
    r.cancela = enviados.includes('PROXY_VINCULAR_CANCELAR');
    renderProxy({ se_usa: true, vivo: true, tras_orden: true, pildora: { texto: 'Sin cuentas vivas', nivel: 'warn' },
                  que_pasa: [], cuentas: [{ id: 'c0@x', email: 'c0@x', activa: true, deshabilitada: true, cuota: null }],
                  vincular: { puede: false, motivo: 'sentinel_viejo', ofrecer_sentinel: true,
                              texto: 'El Atlas Sentinel de «PC» es de una versión anterior',
                              ultima: { ok: false, motivo: 'Cancelaste <i>el permiso</i>' } } });
    const a3 = porId['proxy-acciones'].innerHTML;
    r.ofrece_sentinel = a3.includes("generarSentinelDesdeWeb('permanente')") && a3.includes('data-sentinel-btn')
                        && a3.includes('versión anterior') && !a3.includes('vincularCuentaDelProxy')
                        && a3.includes('Cancelaste &lt;i&gt;') && !a3.includes('<i>el permiso');
    renderProxy({ se_usa: false, pildora: { texto: 'No se usa', nivel: 'info' }, que_pasa: [], cuentas: [],
                  vincular: { puede: true, equipo: 'PC' } });
    r.sin_uso_nada = porId['proxy-acciones'].innerHTML === '' && porId['proxy-acciones'].style.display === 'none';
  } finally {
    window.enviarAlPuente = enviarDeVerdad;
    window._proxyOcupadoCon = null;
  }
  return r;
}

try { salida.vincular = probarVincular(); }
catch (e) { salida.problemas.push('«Vincular cuenta de Google» lanzó: ' + e.message); }

// ── Google pide verificar una cuenta (07/12/2026, CUENTAS1) ──
//
// La fila lo dice (desde cuándo y qué dijo Google, escapado), el enlace «Verificar en Google» abre la dirección de
// Google en otra pestaña y SOLO si es de Google (ni un `javascript:` ni otra web), «Ya la verifiqué: probar ahora»
// va por el camino de «Actualizar cuota» (PROXY_CUOTA), una cuenta por verificar no ofrece «Usar esta», «sin cuota
// hasta» se ve, y abajo se dice la verdad: Atlas cambia sola de cuenta.
function probarVerificar() {
  const r = {};
  const enviados = [];
  const enviarDeVerdad = window.enviarAlPuente;
  window.enviarAlPuente = (m) => enviados.push(m);
  try {
    window._proxyOcupadoCon = null;
    window._proxyLeyendo = false;
    renderProxy({ se_usa: true, vivo: true, tras_orden: true, principal: 'gemini', pildora: { texto: 'En uso', nivel: 'ok' },
                  que_pasa: [], cuentas: [
      { id: 'c0@x', email: 'c0@x', activa: true, cuota: null },
      { id: 'c1@x', email: 'c1@x', activa: false, por_verificar: true, por_verificar_desde: Date.now() / 1000 - 3600,
        motivo_verificacion: 'VALIDATION_REQUIRED <b>x</b>', cuota: null,
        url_verificacion: 'https://accounts.google.com/v3/signin/continue?plt=T&x="><img src=y>' },
      { id: 'c2@x', email: 'c2@x', activa: false, por_verificar: true, url_verificacion: 'javascript:alert(1)//google.com/',
        sin_cuota_hasta: Date.now() / 1000 + 86400, cuota: null },
    ] });
    const html = porId['proxy-cuentas-list'].innerHTML;
    const abajo = porId['proxy-acciones'].innerHTML;
    r.lo_dice = (html.match(/Google pide verificar esta cuenta/g) || []).length >= 2 && html.includes('(desde ');
    r.enlace_solo_de_google = (html.match(/>Verificar en Google</g) || []).length === 1 && html.includes('target="_blank"')
                              && html.includes('rel="noopener noreferrer"') && !html.includes('javascript:')
                              && !html.includes('"><img') && html.includes('href="https://accounts.google.com/');
    r.probar_ahora = (html.match(/>Ya la verifiqué: probar ahora</g) || []).length === 2;
    r.sin_usar_esta = !html.includes('>Usar esta<');
    r.escapado = html.includes('&lt;b&gt;x') && !html.includes('<b>x');
    r.sin_cuota_hasta = html.includes('Sin cuota hasta ');
    // BARRAS1 (14/12/2026): aquí solo c0 se puede usar (las otras dos esperan verificación), así que el aviso de
    // cambio de cuenta ya no sale: no hay a cuál cambiar. Con dos usables sí (fila [barras1]).
    r.la_verdad = !abajo.includes('Atlas cambia sola de cuenta') && !abajo.includes('Pasar a la siguiente');
    actualizarCuotaDelProxy();
    r.probar_va_por_actualizar_cuota = enviados.includes('PROXY_CUOTA');
  } finally {
    window.enviarAlPuente = enviarDeVerdad;
    window._proxyOcupadoCon = null;
    window._proxyLeyendo = false;
  }
  return r;
}

try { salida.verificar = probarVerificar(); }
catch (e) { salida.problemas.push('la cuenta por verificar lanzó: ' + e.message); }

// ── ORBE1 (14/12/2026): la esfera nueva, corrida de verdad ───────────────
//
// El orbe 2D se cambió por una esfera en WebGL («Aurora»). Aquí no hay
// gráfica, así que se le da a la clase DE VERDAD un WebGL de mentira que dice
// que sí a todo y cuenta los `drawArrays`: con eso se puede correr el bucle
// con el reloj que se quiera y mirar qué hace, en vez de leer cómo está escrito.
function probarOrbe1() {
  const r = {};
  // Al cargar, este panel NO tenía WebGL (el `getContext` de `_ANTES` no
  // compila nada): tiene que haber arrancado igual, sin esfera y sin lanzar.
  r.sin_webgl = { sin_esfera: orbe === null, motivo: typeof window.__orbeSinWebGL };
  setState('thinking');
  r.sin_webgl.estado_del_sustituto = porId['orbCanvas'].dataset.estado;
  setState('idle');

  let pintados = 0;
  const glFalso = new Proxy({ ACTIVE_UNIFORMS: 'AU' }, { get(o, p) {
    if (p in o) return o[p];
    if (p === 'getShaderParameter') return () => true;
    if (p === 'getProgramParameter') return (_, q) => (q === 'AU' ? 0 : true);
    if (p === 'isContextLost') return () => false;
    if (p === 'drawArrays') return () => { pintados++; };
    return () => 0;
  } });
  const lienzo = nuevoNodo('canvas');
  lienzo.clientWidth = 460; lienzo.clientHeight = 420;
  const pedidos = [];
  lienzo.getContext = (tipo) => { pedidos.push(tipo); return glFalso; };
  let seVe = true, ritmo = 60, quietas = [], niveles = 0;
  const o = new OrbeAurora(lienzo, {
    seVe: () => seVe,
    ritmo: (quieta) => { quietas.push(quieta); return ritmo; },
    antesDePintar: () => { niveles++; },
  });
  r.contextos = pedidos;

  // Se ve: pinta. No se ve: ni pinta, ni pide nivel, ni avanza.
  pintados = 0; o._ultimo = 0;
  o._tic(1000); o._tic(1016.7);
  r.pinta_si_se_ve = pintados;
  seVe = false; pintados = 0; niveles = 0;
  const t0 = o.t;
  o._tic(2000); o._tic(30000); o._tic(60000);
  r.escondida = { pinta: pintados, nivel: niveles, avanza: o.t - t0 };
  // 58 segundos después vuelve: tiene que avanzar UN fotograma, no 58 s.
  seVe = true; o._tic(60016);
  r.al_volver = +(o.t - t0).toFixed(4);
  // Y un fotograma que llega tardísimo (la pestaña dormida) tiene tope.
  const t1 = o.t; o._tic(120000);
  r.tardio = +(o.t - t1).toFixed(4);

  // El ritmo: dos segundos de pantalla a 60 Hz, pintando a lo que toque.
  const cuenta = (fps) => {
    ritmo = fps; pintados = 0; o._ultimo = 0;
    let ts = 500000;
    for (let i = 0; i < 120; i++) { o._tic(ts); ts += 1000 / 60; }
    return pintados;
  };
  r.ritmos = { a60: cuenta(60), a30: cuenta(30), a20: cuenta(20) };
  ritmo = 60;
  // «Quieta» es reposo CON la transición acabada.
  quietas = []; o._tic(900000); r.quieta_en_reposo = quietas[0];
  o.setState('thinking'); quietas = []; o._tic(900017); r.quieta_pensando = quietas[0];
  o.setState('idle'); quietas = []; o._tic(900034); r.quieta_volviendo = quietas[0];

  // Los estados se mezclan: de uno a otro no hay corte.
  for (let i = 0; i < 300; i++) o._avanzar(1 / 60);
  o.setState('speaking'); o._avanzar(1 / 60);
  r.tras_un_fotograma = +o.w[3].toFixed(3);
  for (let i = 0; i < 300; i++) o._avanzar(1 / 60);
  r.asentado = +o.w[3].toFixed(3);
  o.setState('working'); r.inventado = o.estado;
  o.setState('idle'); r.alias = o.estado;
  o.setLevel(5); const alto = o._nivelPedido;
  o.setLevel(NaN); const raro = o._nivelPedido;
  o.setLevel(-2); r.nivel_acotado = [alto, raro, o._nivelPedido];

  // EL GUARDIA DEL PANEL, preguntado de verdad. Leerlo no basta: se puede
  // dejar calculado `enSuPestana` y quitarlo del `return`, y sigue pareciendo
  // que mira la pestaña.
  const inicio = porId['tab-inicio-content'] || document.getElementById('tab-inicio-content');
  const antesVentana = window.__atlasVentana;
  inicio.offsetParent = {}; window.__atlasVentana = 'activa'; document.hidden = false;
  const g = { a_la_vista: orbeSeVe() };
  inicio.offsetParent = null;        g.en_otra_pestana = orbeSeVe();
  inicio.offsetParent = {};
  window.__atlasVentana = 'oculta';  g.ventana_oculta = orbeSeVe();
  window.__atlasVentana = 'inactiva'; g.ventana_detras = orbeSeVe();
  g.ritmo_detras = [orbeRitmo(true), orbeRitmo(false)];
  window.__atlasVentana = 'activa';
  g.ritmo_delante = [orbeRitmo(true), orbeRitmo(false)];
  document.hidden = true;            g.documento_oculto = orbeSeVe();
  document.hidden = false;
  window.__atlasVentana = antesVentana;
  r.guardia = g;

  // Y ahora, esa esfera puesta en el panel: el pegamento de verdad.
  const deVerdad = orbe;
  orbe = o;
  try {
    // «Escuchando» sale de las tres banderas del micrófono; `agentState` no cambia.
    setState('idle');
    setMicEstado(true);   const soloEncendido = o.estado;
    setMicListo(true);    const oyendo = o.estado, agente = agentState;
    setMicPausado(true);  const enPausa = o.estado;
    setMicPausado(false);
    setState('thinking'); const pensando = o.estado;
    setState('idle');     const deVuelta = o.estado;
    setMicEstado(false); setMicListo(false);
    r.escucha = { soloEncendido, oyendo, agente, enPausa, pensando, deVuelta, apagado: o.estado };

    // La voz: la de verdad si suena, callada entre dos trozos, simulada si no hay.
    setState('speaking');
    window._audioActualWeb = { paused: false, currentTime: 0.25,
                               _envolvente: new Float32Array(50).fill(0.8) };
    nivelDelOrbe(1 / 60); const real = +o._nivelPedido.toFixed(2);
    window._audioActualWeb = null;
    nivelDelOrbe(1 / 60); const hueco = o._nivelPedido;
    orbeUltimoAudio = -1e9;
    let tope = 0;
    for (let i = 0; i < 240; i++) { nivelDelOrbe(1 / 60); tope = Math.max(tope, o._nivelPedido); }
    window._audioActualWeb = { paused: false, currentTime: 0.1, _envolvente: null };
    let topeIlegible = 0;
    for (let i = 0; i < 240; i++) { nivelDelOrbe(1 / 60); topeIlegible = Math.max(topeIlegible, o._nivelPedido); }
    window._audioActualWeb = null;
    setState('idle'); nivelDelOrbe(1 / 60);
    r.voz = { real, hueco, simulada: tope > 0.2, ilegible_simulada: topeIlegible > 0.2,
              en_reposo: o._nivelPedido };

    // El tema: claro al cargar (de golpe) y oscuro al pulsar (con transición).
    sincronizarTemaDelOrbe(true); const claro = o._claro;
    const eraOscuro = document.body.classList.contains;
    document.body.classList.contains = () => true;
    sincronizarTemaDelOrbe();
    document.body.classList.contains = eraOscuro;
    r.tema = { claro, pedido_oscuro: o._claroPedido, aun_en_transito: o._claro };

    // El modo Atlas no escribe la resolución a mano: se la deja a la esfera.
    const cv = porId['orbCanvas']; cv.width = 111; cv.height = 222;
    enfocarEnAtlas(true);
    r.enfoca = { radio: o._encPedido.r === OrbeAurora.RADIO, canvas: [cv.width, cv.height] };
  } finally {
    orbe = deVerdad;
  }
  // Destruida, no vuelve a pintar.
  o.destroy(); pintados = 0; o._tic(999999);
  r.destruida_pinta = pintados;
  return r;
}

try { salida.orbe1 = probarOrbe1(); }
catch (e) { salida.problemas.push('la esfera lanzó: ' + e.message); }

// ── La cuota por modelo y quién contesta (14/12/2026, BARRAS1) ──
//
// Con un proxy que da la cuota de cada modelo, la cuenta activa enseña su barra «Cuenta» en tramos (uno por modelo que
// usa Atlas, con «3 de 5 modelos con cuota» en palabras), «Contestando ahora» con SU barra y, si es de reserva, por
// qué, y el detalle plegado. Una cuenta por verificar no enseña ninguna barra (ni el 100 % de hace cinco días), y el
// aviso «Atlas cambia sola de cuenta» solo sale con dos cuentas que se puedan usar.
function probarBarras() {
  const r = {};
  const enviarDeVerdad = window.enviarAlPuente;
  window.enviarAlPuente = () => {};
  try {
    window._proxyOcupadoCon = null;
    window._proxyLeyendo = false;
    // Hoy a las 23:59, hora local: futura salvo el último minuto y siempre del mismo día, así que
    // la tarjeta dice «a las …» sin fecha.
    const finDeHoy = new Date();
    finDeHoy.setHours(23, 59, 0, 0);
    const vuelve = finDeHoy.toISOString();
    const cadena = ['gemini-4-hydrogen-high', 'gemini-3.8-flash-tiered', 'gemini-3-flash', 'gemini-3.5-flash-lite',
                    'gemini-3.1-flash-lite'];
    const nombres = ['Gemini 4 Hydrogen (alto)', 'Gemini 3.8 Flash tiered', 'Gemini 3 Flash', 'Gemini 3.5 Flash Lite',
                     'Gemini 3.1 Flash Lite'];
    const fila = (fs) => cadena.map((m, i) => ({ modelo: m, nombre: nombres[i], fraccion: fs[i], reinicio: vuelve,
                                               renovada: false, listado: true }));
    const hoy = fila([0, 0, 0.62, 1, 1]);
    renderProxy({ se_usa: true, vivo: true, tras_orden: true, principal: 'gemini', pildora: { texto: 'En uso', nivel: 'ok' },
                  que_pasa: [], cadena: cadena, usables: 1,
                  contesta: { modelo: 'gemini-3-flash', nombre: 'Gemini 3 Flash', elegido: cadena[0],
                              nombre_elegido: nombres[0], relevo: true, por: 'cuota', hace_s: 120,
                              fraccion: 0.62, reinicio: vuelve, elegido_fraccion: 0, elegido_reinicio: vuelve },
                  cuentas: [
      { id: 'c0@x', email: 'c0@x', activa: true, cuota_leida_hace_s: 30,
        cuota: { gemini: { fraccion: 0, reinicio: vuelve } }, modelos: hoy,
        otros_modelos: [{ modelo: 'raro', nombre: 'Raro <b>x</b>', fraccion: null, reinicio: null, renovada: false, listado: true }],
        resumen_modelos: { total: 5, con_cuota: 3, sin_dato: 0, media: 0.524 } },
      { id: 'c1@x', email: 'c1@x', activa: false, por_verificar: true, cuota_leida_hace_s: 432000,
        cuota: { gemini: { fraccion: 1, reinicio: null } }, modelos: fila([1, 1, 1, 1, 1]),
        resumen_modelos: { total: 5, con_cuota: 5, sin_dato: 0, media: 1 } },
      { id: 'c2@x', email: 'c2@x', activa: false, deshabilitada: true, motivo_deshabilitada: 'TOS_VIOLATION', cuota: null },
    ] });
    const html = porId['proxy-cuentas-list'].innerHTML;
    const abajo = porId['proxy-acciones'].innerHTML;
    const activa = html.split('c1@x')[0];
    const porVerificar = html.split('c1@x')[1].split('c2@x')[0];
    const tramos = (activa.split('data-proxy="cuenta"')[1] || '').split('data-proxy="en-uso"')[0];
    r.cuenta_en_tramos = (html.match(/data-proxy="cuenta"/g) || []).length === 1
                         && (tramos.match(/<span title="/g) || []).length === 5
                         && activa.includes('3 de 5 modelos con cuota') && activa.includes('Google no da un total de la cuenta')
                         && activa.includes('Media de 5 modelos que usa Atlas: 52 %');
    r.en_uso_con_su_barra = (html.match(/data-proxy="en-uso"/g) || []).length === 1
                            && activa.includes('Contestando ahora:</span> Gemini 3 Flash · se renueva a las ')
                            && /data-proxy="en-uso"[\s\S]*>62 %</.test(activa);
    r.la_reserva_sin_tecnicismos = activa.includes('El elegido, Gemini 4 Hydrogen (alto), está sin cuota hasta las ')
                                   && activa.includes('; mientras tanto contesta Gemini 3 Flash.')
                                   && !activa.includes('429') && !activa.includes('RESOURCE_EXHAUSTED');
    r.detalle_plegado = activa.includes('<details data-proxy="detalle">') && activa.includes('Ver todos los modelos (6)')
                        && activa.includes('(elegido)') && activa.includes('(reserva 2, contestando)')
                        && activa.includes('Otros que Google ofrece a esta cuenta')
                        && activa.includes('Raro &lt;b&gt;x') && !activa.includes('<b>x');
    r.sin_color_solo = activa.includes('role="img" aria-label="3 de 5 modelos con cuota"') && activa.includes('>0 %<');
    r.por_verificar_sin_barras = !porVerificar.includes('100 %') && !porVerificar.includes('data-proxy=')
                                 && porVerificar.includes('Su cuota no se enseña mientras Google pida verificarla (la última lectura es de hace 120 h).')
                                 && !porVerificar.includes('Leída hace');
    r.una_usable_sin_aviso = !abajo.includes('Atlas cambia sola de cuenta') && !abajo.includes('Pasar a la siguiente');

    // Lo normal: dos cuentas sanas y contesta el elegido. Una barra, sin frase de más; el aviso sí.
    renderProxy({ se_usa: true, vivo: true, tras_orden: true, principal: 'gemini', pildora: { texto: 'En uso', nivel: 'ok' },
                  que_pasa: [], cadena: cadena, usables: 2,
                  contesta: { modelo: cadena[0], nombre: nombres[0], elegido: cadena[0], nombre_elegido: nombres[0],
                              relevo: false, por: '', hace_s: 30, fraccion: 0.42, reinicio: vuelve },
                  cuentas: [
      { id: 'c0@x', email: 'c0@x', activa: true, cuota_leida_hace_s: 30, cuota: { gemini: { fraccion: 0.42, reinicio: vuelve } },
        modelos: fila([0.42, 0.42, 0.9, 1, 1]), resumen_modelos: { total: 5, con_cuota: 5, sin_dato: 0, media: 0.748 } },
      { id: 'c1@x', email: 'c1@x', activa: false, cuota_leida_hace_s: 30, cuota: { gemini: { fraccion: 0.9, reinicio: vuelve } },
        modelos: fila([0.9, 0.9, 1, 1, 1]), resumen_modelos: { total: 5, con_cuota: 5, sin_dato: 0, media: 0.96 } },
    ] });
    const html2 = porId['proxy-cuentas-list'].innerHTML;
    const abajo2 = porId['proxy-acciones'].innerHTML;
    r.normal_una_barra_sin_frase = (html2.match(/data-proxy="en-uso"/g) || []).length === 1
                                   && (html2.match(/data-proxy="cuenta"/g) || []).length === 2
                                   && html2.includes('Contestando ahora:</span> Gemini 4 Hydrogen (alto)')
                                   && !html2.includes('El elegido,') && !html2.includes('mientras tanto')
                                   && html2.includes('5 de 5 modelos con cuota');
    r.dos_usables_con_aviso = abajo2.includes('Atlas cambia sola de cuenta') && abajo2.includes('Pasar a la siguiente');
    r.normal_sin_lo_nuevo = !html2.includes('repeating-linear-gradient') && !html2.includes('según Google')
                            && !html2.includes('contestará un modelo de reserva');

    // Sin ningún turno todavía: el elegido, rotulado como tal.
    renderProxy({ se_usa: true, vivo: true, tras_orden: true, principal: 'gemini', pildora: { texto: 'En uso', nivel: 'ok' },
                  que_pasa: [], cadena: cadena, usables: 1, contesta: null,
                  cuentas: [{ id: 'c0@x', email: 'c0@x', activa: true, cuota: { gemini: { fraccion: 0.42, reinicio: null } },
                              modelos: fila([0.42, null, 0.9, 1, 1]),
                              resumen_modelos: { total: 5, con_cuota: 4, sin_dato: 1, media: 0.83 } }] });
    const html3 = porId['proxy-cuentas-list'].innerHTML;
    r.sin_turno_el_elegido = html3.includes('Modelo elegido:</span> Gemini 4 Hydrogen (alto)')
                             && html3.includes('4 de 5 modelos con cuota (1 sin dato)')
                             && html3.includes('Media de 4 modelos que usa Atlas: 83 %')
                             && !html3.includes('contestará un modelo de reserva');

    // Google marca 0 % a todos y aun así contesta la reserva: se dice, sin barra de agotado.
    const aCero = fila([0, 0, 0, 0, 0]);
    renderProxy({ se_usa: true, vivo: true, tras_orden: true, principal: 'gemini', pildora: { texto: 'En uso', nivel: 'ok' },
                  que_pasa: [], cadena: cadena, usables: 1,
                  contesta: { modelo: 'gemini-3-flash', nombre: 'Gemini 3 Flash', elegido: cadena[0],
                              nombre_elegido: nombres[0], relevo: true, por: 'cuota', hace_s: 60,
                              fraccion: 0, reinicio: vuelve, elegido_fraccion: 0, elegido_reinicio: vuelve },
                  cuentas: [{ id: 'c0@x', email: 'c0@x', activa: true, cuota_leida_hace_s: 30,
                              cuota: { gemini: { fraccion: 0, reinicio: vuelve } }, modelos: aCero,
                              resumen_modelos: { total: 5, con_cuota: 0, sin_dato: 0, media: 0 } }] });
    const html4 = porId['proxy-cuentas-list'].innerHTML;
    const cuenta4 = (html4.split('data-proxy="cuenta"')[1] || '').split('data-proxy="en-uso"')[0];
    const enUso4 = (html4.split('data-proxy="en-uso"')[1] || '').split('data-proxy="detalle"')[0];
    const detalle4 = html4.split('data-proxy="detalle"')[1] || '';
    const filaDe = (txt, nombre) => (txt.split(nombre)[1] || '').split('</div>')[0];
    r.vivo_en_uso = enUso4.includes('Contestando ahora:</span> Gemini 3 Flash</span>')
                    && enUso4.includes('>0 % según Google<')
                    && enUso4.includes('Google lo marca en 0 % pero sigue contestando; Google no informa cuánto le queda. '
                                       + 'La cuota se renueva a las ')
                    && enUso4.includes('repeating-linear-gradient') && !enUso4.includes('#d97706')
                    && enUso4.includes('El elegido, Gemini 4 Hydrogen (alto), está sin cuota hasta las ');
    r.vivo_resumen = cuenta4.includes('>0 de 5 modelos con cuota según Google; contesta Gemini 3 Flash<')
                     && cuenta4.includes('aria-label="0 de 5 modelos con cuota según Google; contesta Gemini 3 Flash"')
                     && cuenta4.includes('Media de 5 modelos que usa Atlas, según Google: 0 %; aun así, Gemini 3 Flash contesta.')
                     && (cuenta4.match(/repeating-linear-gradient/g) || []).length === 1
                     && (cuenta4.match(/#d97706/g) || []).length === 4;
    r.vivo_detalle = filaDe(detalle4, 'Gemini 3 Flash').includes('(reserva 2, contestando)')
                     && filaDe(detalle4, 'Gemini 3 Flash').includes('repeating-linear-gradient')
                     && detalle4.includes('Google lo marca en 0 % pero sigue contestando; no informa cuánto le queda')
                     && (detalle4.match(/repeating-linear-gradient/g) || []).length === 1
                     && (detalle4.match(/sigue contestando/g) || []).length === 1;

    // Recién reiniciado: nadie ha contestado aún y el elegido está sin cuota.
    renderProxy({ se_usa: true, vivo: true, tras_orden: true, principal: 'gemini', pildora: { texto: 'En uso', nivel: 'ok' },
                  que_pasa: [], cadena: cadena, usables: 1, contesta: null,
                  cuentas: [{ id: 'c0@x', email: 'c0@x', activa: true, cuota_leida_hace_s: 30,
                              cuota: { gemini: { fraccion: 0, reinicio: vuelve } }, modelos: aCero,
                              resumen_modelos: { total: 5, con_cuota: 0, sin_dato: 0, media: 0 } }] });
    const html5 = porId['proxy-cuentas-list'].innerHTML;
    r.sin_contesta_reserva = html5.includes('Modelo elegido:</span> Gemini 4 Hydrogen (alto)')
                             && html5.includes('Mientras no tenga cuota contestará un modelo de reserva; cuál, se sabrá tras el primer mensaje.')
                             && !html5.includes('según Google') && !html5.includes('repeating-linear-gradient')
                             && !html5.includes('contesta Gemini');
  } finally {
    window.enviarAlPuente = enviarDeVerdad;
    window._proxyOcupadoCon = null;
    window._proxyLeyendo = false;
  }
  return r;
}

try { salida.barras = probarBarras(); }
catch (e) { salida.problemas.push('las barras de la cuota por modelo lanzaron: ' + e.message); }

// ── CUOTA2 (14/12/2026): lo que dijo Google en su 429 se ve por modelo, sin pulsar «Actualizar cuota» ──
try {
  const m = { modelo: 'gemini-4-hydrogen-high', nombre: 'Gemini 4 Hydrogen (alto)', fraccion: 0, reinicio: '2026-12-21T19:37:00Z',
              sin_cuota_hasta: '2026-12-21T19:37:00Z', renovada: false, listado: null };
  const fila = _filaDeModelo(m, 'elegido');
  salida.cuota2 = { sin_cuota_hasta: /sin cuota hasta (el \d+ [a-z]+ a )?las \d\d:\d\d/.test(fila) && fila.includes('>0 %<')
                    && !fila.includes('Google no lo ofrece') };
} catch (e) { salida.problemas.push('la fila de un modelo sin cuota lanzó: ' + e.message); }

// El banner de arranque pasa por el terminal del panel sin juntar líneas ni perder sangría.
try {
  inThinkingBlock = false;
  const visible = (h) => h.replace(/<[^>]*>/g, '').replace(/&lt;/g, '<').replace(/&gt;/g, '>')
                          .replace(/&quot;/g, '"').replace(/&#39;/g, "'").replace(/&amp;/g, '&');
  const T = globalThis.__bannerDeArranque || '';
  const esperadas = T.replace(/\n$/, '').split('\n');
  const pintadas = processLogLines(T).map(l => visible(formatTerminalLogLine(l)));
  salida.banner = {
    lineas: esperadas.length,
    iguales: T !== '' && JSON.stringify(pintadas) === JSON.stringify(esperadas),
    distintas: pintadas.filter((l, i) => l !== esperadas[i]).slice(0, 2),
    // Lo de antes sigue: la prosa partida se junta y un recuadro de rich queda pegado al margen.
    prosa: processLogLines('una frase partida\nque sigue aquí\n'),
    rich: visible(formatTerminalLogLine('│ hola │')),
  };
} catch (e) { salida.problemas.push('el banner en el terminal lanzó: ' + e.message); }

// ── SO1: la fila de un rol System One dice en letras pequeñas quién decide si jev no está activo ──
function probarSystemOneEnLaFila() {
  const r = {};
  const buscarDeVerdad = document.querySelector;
  const hijos = {};
  const fila = nuevoNodo('div');
  fila.querySelector = (sel) => (hijos[sel] = hijos[sel] || nuevoNodo('div'));
  document.querySelector = () => fila;
  try {
    window.allModelsCached = [{ id: 'jev-1.13.0', provider: 'typesafe', supports_chat: false },
                              { id: 'deepseek-v4-pro', provider: 'nvidia' }];
    window.allProvidersCached = [{ id: 'typesafe', name: 'TypeSafe', has_key: false }];
    const pintar = (so, elegido) => {
      hijos['.row-model-select'] = Object.assign(nuevoNodo('select'), { value: elegido || 'jev-1.13.0' });
      hijos['.row-system-one'] = nuevoNodo('div');
      window.rolesStateCached = [{ id: 'memory_cortex', model: 'jev-1.13.0', system_one: so }];
      pintarEstadoDeLaFila('memory_cortex', 'typesafe');
      return hijos['.row-system-one'].innerHTML;
    };
    const sinClave = { activo: false, motivo: 'sin_clave', respaldo: 'x',
                       texto: 'System One no tiene clave: mientras tanto decide <b>x</b>.' };
    r.sin_clave = pintar(sinClave);
    r.apartado = pintar({ activo: false, motivo: 'apartado', respaldo: 'y',
                          texto: 'System One no responde ahora: mientras tanto decide y. Se vuelve a probar en 5 min.' });
    r.activo = pintar({ activo: true, motivo: '', respaldo: 'y', texto: '' });
    r.sin_dato = pintar(undefined);
    r.otro_modelo = pintar(sinClave, 'deepseek-v4-pro');
  } finally {
    document.querySelector = buscarDeVerdad;
  }
  window.rolesStateCached = [{ id: 'memory_cortex', name: 'Córtex', provider: 'typesafe', model: 'jev-1.13.0' }];
  buildAgentsTable();
  r.hueco = porId['agents-table-body'].innerHTML.includes('<div class="row-system-one"></div>');
  return r;
}

try { salida.so1 = probarSystemOneEnLaFila(); }
catch (e) { salida.problemas.push('la línea de System One en la fila lanzó: ' + e.message); }

(async () => {
  try { salida.dispositivos = await probarDispositivos(); }
  catch (e) { salida.problemas.push('la tabla de dispositivos lanzó: ' + e.message); }
  console.log('___RESULTADO___' + JSON.stringify(salida));
})();
"""


# Prueba la pantalla de entrada (`web/login.html`) con tres casos: rechazo del servidor, sin red y
# entrada correcta.
LOGIN = os.path.join(RAIZ, "web", "login.html")

_DESPUES_LOGIN = r"""
(async () => {
  const r = { problemas: [] };
  const valor = (id) => document.getElementById(id);
  const entrar = async (u, c) => {
    valor('username').value = u; valor('password').value = c;
    await ejecutarLogin({ preventDefault() {} });
  };
  try {
    r.sin_esfera = (orbe === null) && typeof window.__orbeSinWebGL === 'string';
    // 1 · El servidor bloquea por intentos y lo dice con SU texto.
    let visto = null, durante = null;
    globalThis.fetch = async (url, o) => {
      visto = { url, metodo: o.method, cuerpo: JSON.parse(o.body) };
      durante = { boton: valor('btnText').textContent, parado: valor('submitBtn').disabled,
                  esfera: estadoDelAcceso() };
      return { ok: false, status: 429, json: async () => ({ detail: 'TEXTO-DEL-SERVIDOR: espera 15 minutos' }) };
    };
    await entrar('  alguien  ', 'clave');
    r.bloqueo = { texto: valor('alertText').textContent, clase: valor('alertBanner').className,
                  peticion: visto, durante, clave_borrada: valor('password').value === '',
                  boton: valor('btnText').textContent, esfera: estadoDelAcceso() };
    // 2 · Sin red.
    globalThis.fetch = async () => { throw new Error('caída'); };
    await entrar('alguien', 'clave');
    r.sin_red = { texto: valor('alertText').textContent, boton_libre: valor('submitBtn').disabled === false };
    // 3 · Campos vacíos: ni se pregunta al servidor.
    let preguntas = 0;
    globalThis.fetch = async () => { preguntas++; return { ok: false, json: async () => ({}) }; };
    await entrar('', '');
    r.vacio = { texto: valor('alertText').textContent, preguntas };
    // 4 · Entra: guarda la ficha y se va al chat.
    const guardado = {};
    localStorage.setItem = (k, v) => { guardado[k] = v; };
    globalThis.fetch = async () => ({ ok: true, status: 200, json: async () => ({ token: 'ficha-de-prueba' }) });
    await entrar('alguien', 'clave');
    r.entra = { guardado, clase: valor('alertBanner').className, esfera: estadoDelAcceso() };
    await new Promise((ok) => setTimeout(ok, 450));
    r.entra.destino = String(location.href);
    // Y el ojo de la contraseña.
    valor('password').type = 'password';
    togglePasswordVis(); const visto1 = valor('password').type;
    togglePasswordVis();
    r.ojo = [visto1, valor('password').type];
  } catch (e) { r.problemas.push(e.message); }
  console.log('___LOGIN___' + JSON.stringify(r));
})();
"""


def _banner_js() -> str:
    """Deja en `__bannerDeArranque` el banner que imprime `atlas.py`, sin color, a 80 columnas."""
    ruta = os.path.join(RAIZ, "atlas.py")
    try:
        with open(ruta, encoding="utf-8") as f:
            arbol = ast.parse(f.read())
        nodos = [n for n in arbol.body
                 if isinstance(n, ast.FunctionDef) and n.name == "_banner_de_arranque_texto"]
        espacio = {"os": os, "sys": sys}
        exec(compile(ast.Module(body=nodos, type_ignores=[]), ruta, "exec"), espacio)
        datos = {"urls": [("Local", "http://localhost:8000"), ("Red local", "http://172.31.15.164:8000")],
                 "usuario": "admin", "clave_puesta": True, "env": "/srv/atlas/.env",
                 "modelo": "gemini-4-hydrogen-high", "pc": "SHARITH-PC"}
        texto = espacio["_banner_de_arranque_texto"](datos, 80, "", True) + "\n"
    except Exception:
        texto = ""
    return "globalThis.__bannerDeArranque = " + json.dumps(texto) + ";"


def _probar_el_login(node: str, tmp: str) -> None:
    """Parsea y ejecuta el JavaScript de `web/login.html`."""
    print("\n== ORBE1: la pantalla de entrada, corrida de verdad ==")
    try:
        with open(LOGIN, encoding="utf-8") as fh:
            pagina = fh.read()
    except OSError:
        comprobar("[orbe1] encuentro web/login.html", False, LOGIN)
        return
    trozos = re.findall(r"<script[^>]*>(.*?)</script>", pagina, re.S | re.I)
    limpio = True
    for i, js in enumerate(trozos):
        f = os.path.join(tmp, f"login_{i}.js")
        with open(f, "w", encoding="utf-8") as fh:
            fh.write(js)
        r = subprocess.run([node, "--check", f], capture_output=True, text=True,
                           encoding="utf-8", errors="replace")
        limpio = limpio and r.returncode == 0
    comprobar("[orbe1] el JavaScript del login parsea",
              bool(trozos) and limpio, f"{len(trozos)} bloque(s)")
    guion = os.path.join(tmp, "login_junto.js")
    with open(guion, "w", encoding="utf-8") as fh:
        fh.write(_ANTES + "\n" + "\n".join(trozos) + "\n" + _DESPUES_LOGIN)
    r = subprocess.run([node, guion], capture_output=True, text=True,
                       encoding="utf-8", errors="replace")
    if "___LOGIN___" not in (r.stdout or ""):
        comprobar("[orbe1] el login corre hasta el final", False,
                  (r.stderr or r.stdout or "").strip()[:400])
        return
    d = json.loads(r.stdout.split("___LOGIN___", 1)[1].strip())
    comprobar("[orbe1] el login corre entero sin lanzar, y sin WebGL también",
              not d["problemas"] and d.get("sin_esfera") is True,
              "; ".join(d["problemas"]) or f'sin_esfera={d.get("sin_esfera")}')
    b = d.get("bloqueo") or {}
    comprobar("[orbe1] el bloqueo por intentos enseña el texto DEL SERVIDOR, tal cual",
              b.get("texto") == "TEXTO-DEL-SERVIDOR: espera 15 minutos"
              and b.get("clase") == "banner-alert error" and b.get("clave_borrada") is True,
              str(b.get("texto")))
    comprobar("[orbe1] manda usuario y clave a /api/auth/login, el usuario sin espacios",
              b.get("peticion") == {"url": "/api/auth/login", "metodo": "POST",
                                    "cuerpo": {"username": "alguien", "password": "clave"}},
              str(b.get("peticion")))
    dur = b.get("durante") or {}
    comprobar("[orbe1] mientras comprueba: botón parado, «Verificando...» y la esfera pensando",
              dur == {"boton": "Verificando...", "parado": True, "esfera": "thinking"}
              and b.get("boton") == "Entrar" and b.get("esfera") == "idle", str(dur))
    comprobar("[orbe1] sin red lo dice y deja volver a intentarlo",
              "No se pudo contactar" in ((d.get("sin_red") or {}).get("texto") or "")
              and (d.get("sin_red") or {}).get("boton_libre") is True, str(d.get("sin_red")))
    comprobar("[orbe1] con los campos vacíos avisa y ni pregunta al servidor",
              (d.get("vacio") or {}).get("preguntas") == 0
              and "usuario y contraseña" in ((d.get("vacio") or {}).get("texto") or ""),
              str(d.get("vacio")))
    e = d.get("entra") or {}
    comprobar("[orbe1] al entrar guarda la ficha y se va al chat",
              e.get("guardado") == {"atlas_token": "ficha-de-prueba"}
              and str(e.get("destino", "")).startswith("/chat/")
              and e.get("clase") == "banner-alert info" and e.get("esfera") == "speaking",
              str(e))
    comprobar("[orbe1] el ojo enseña y vuelve a esconder la contraseña",
              d.get("ojo") == ["text", "password"], str(d.get("ojo")))


def main() -> int:
    node = shutil.which("node")
    if not node:
        print("\n  [ .. ] Node no está instalado: este banco necesita su parser")
        print("         de JavaScript. Atlas no lo necesita para funcionar.\n")
        return 0

    doc = _sacar_el_html()
    if doc is None:
        comprobar("encuentro web/panel.html", False, PANEL)
        return 1

    trozos = re.findall(r"<script[^>]*>(.*?)</script>", doc, re.S | re.I)
    print(f"\n== El JavaScript parsea ==  "
          f"({len(trozos)} bloque(s), {sum(len(t) for t in trozos)} caracteres)")
    tmp = tempfile.mkdtemp()
    for i, js in enumerate(trozos):
        f = os.path.join(tmp, f"bloque_{i}.js")
        with open(f, "w", encoding="utf-8") as fh:
            fh.write(js)
        r = subprocess.run([node, "--check", f], capture_output=True, text=True,
                           encoding="utf-8", errors="replace")
        detalle = ""
        if r.returncode != 0:
            lineas = (r.stderr or "").strip().splitlines()
            detalle = lineas[0][:180] if lineas else "sin mensaje"
        comprobar(f"bloque {i} ({len(js)} car.)", r.returncode == 0, detalle)
    if mal:
        print(f"\n  {bien} bien, {mal} mal\n")
        return 1

    print("\n== Ajustes se monta de verdad ==")
    guion = os.path.join(tmp, "todo_junto.js")
    with open(guion, "w", encoding="utf-8") as fh:
        fh.write(_ANTES + "\n" + _banner_js() + "\n" + "\n".join(trozos) + "\n" + _DESPUES)
    r = subprocess.run([node, guion], capture_output=True, text=True,
                       encoding="utf-8", errors="replace")
    if "___RESULTADO___" not in (r.stdout or ""):
        comprobar("el script llega hasta el final", False,
                  (r.stderr or r.stdout or "").strip()[:400])
        print(f"\n  {bien} bien, {mal} mal\n")
        return 1

    d = json.loads(r.stdout.split("___RESULTADO___", 1)[1].strip())
    comprobar("el script corre entero sin lanzar", not d["problemas"],
              "; ".join(d["problemas"]))
    comprobar("las cuatro pestañas están declaradas",
              d.get("subtabs") == ["perfil", "modelo", "voz", "whatsapp"],
              str(d.get("subtabs")))
    comprobar("el selector de voces se llena y va agrupado por país",
              d.get("paises") == 2 and d.get("voces") == 3,
              f"{d.get('paises')} países, {d.get('voces')} voces")
    comprobar("sale marcada la voz puesta, aunque no sea la primera de la lista",
              d.get("voz_marcada") == ["es-CO-GonzaloNeural"], str(d.get("voz_marcada")))
    comprobar("y una que no está en el catálogo se enseña y se marca: «Guardar» no la cambia por la primera",
              d.get("voz_de_fuera") == ["en-US-EmmaMultilingualNeural"], str(d.get("voz_de_fuera")))
    comprobar("velocidad y pausa tienen opciones",
              d.get("velocidades", 0) >= 4 and d.get("pausas", 0) >= 3,
              f"{d.get('velocidades')} velocidades, {d.get('pausas')} pausas")
    comprobar("el prompt de WhatsApp llega al cuadro de texto",
              d.get("prompt_wa") == "# hola", repr(d.get("prompt_wa")))
    vista = d.get("al_pulsar_voz") or {}
    comprobar("cambiar de pestaña enseña una y esconde las otras",
              vista.get("voz") == "flex" and vista.get("perfil") == "none"
              and vista.get("whatsapp") == "none", str(vista))

    print("\n== La lista de tareas llega entera al chat ==")
    comprobar("el HTML del TODO se pinta TAL CUAL",
              d.get("todo_intacto") is True,
              "si pasa por formatMarkdown, las filas acaban dentro de la "
              "barra de progreso (4 px, overflow oculto) y no se ven")
    comprobar("y el control reproduce el fallo: markdown lo rompía",
              d.get("markdown_lo_rompia") is True,
              "deja `</div>` escapado como texto y el HTML desbalanceado")
    comprobar("un mensaje normal SIGUE formateándose",
              d.get("markdown_sigue_vivo") is True,
              "**negrita** -> <strong>")

    # Se mira el texto del HTML, no el DOM: el navegador inventa un `<body>` que falte. Las
    # etiquetas de estructura deben seguir en el fichero.
    servidor_py = open(SERVIDOR, encoding="utf-8").read()
    print("\n== El esqueleto del HTML sigue entero ==")
    for etiqueta in ("<html>", "</html>", "<head>", "</head>",
                     '<body class="theme-light">', "</body>"):
        veces = doc.count(etiqueta)
        comprobar(f"lleva su `{etiqueta}`", veces == 1,
                  "" if veces == 1 else f"aparece {veces} veces")

    print("\n== La pantalla de Habilidades ==")
    # Comprueba que la pantalla de Habilidades usa clases `hab-*`, no estilos escritos
    # a mano en el JavaScript.
    comprobar("se pinta con clases, no con estilos a mano",
              doc.count('class="hab-') >= 6 and ".hab-tarjeta {" in doc,
              f'{doc.count("hab-")} usos de las clases `hab-*`')
    # Sin emojis en `renderSkills`: no encajan con los iconos de trazo del resto de la
    # interfaz.
    trozo = doc[doc.find("function renderSkills("):]
    corte = trozo.find("function openSkillInstallerModal")
    trozo = trozo[:corte] if corte > 0 else trozo[:9000]
    emojis = sorted({c for c in trozo if ord(c) > 0x2500})
    comprobar("y sin un solo emoji", not emojis,
              "".join(emojis) if emojis else "solo iconos de trazo (SVG)")
    # El nombre y la descripción vienen de un archivo escrito a mano: se escapan al pintarlos, o un
    # script se ejecutaría en la ventana.
    comprobar("el nombre y la descripción se escapan antes de pintarlos",
              "function escaparHtml(" in doc
              and "escaparHtml(skill.name)" in doc
              and "escaparHtml(skill.description)" in doc)
    # Se busca `flex-wrap` dentro del `@media`: fuera de él aparece en otras reglas del panel.
    comprobar("y aguanta la ventana estrecha",
              "flex-wrap: wrap" in _bloque(doc, "@media (max-width: 720px)"))
    # Los botones del editor de skills deben verse siempre: el pie usa `position: sticky`
    # para quedarse a la vista aunque el diálogo desborde.
    comprobar("el pie del editor de skills se queda a la vista",
              "position: sticky" in _bloque(doc, ".hab-pie"),
              "si no, Guardar queda cortado y hay que bajar con la rueda")

    print("\n== La pestaña MCP ==")
    # Comprueba que renderMCP y sus botones corren sin lanzar, con lista vacía y con datos.
    comprobar("renderMCP y sus botones corren sin lanzar",
              d.get("mcp_ok") is True, "; ".join(d["problemas"]))

    print("\n== La tabla de dispositivos ==")
    # Cada equipo tiene apodo; el principal recibe lo que se pide sin decir dónde.
    # El temporal del proyector sale sin encierro salvo que se pida.
    disp = d.get("dispositivos") or {}
    comprobar("el apodo es el nombre que se ve, y escapado",
              disp.get("apodo_manda") is True, "«Proyector <b>» sale como texto")
    comprobar("y debajo va el nombre de red del equipo", disp.get("red_debajo") is True)
    comprobar("el distintivo dice «Principal» y el botón «Hacer principal»",
              disp.get("principal") is True and disp.get("hacer_principal") is True,
              "antes «Activa» y «Usar»")
    comprobar("cada equipo tiene su botón «Nombrar»", disp.get("nombrar") is True)
    comprobar("el temporal dice si va encerrado, y cuántas pantallas tiene",
              disp.get("chips") is True)
    comprobar("el pie explica que, si duda, pregunta", disp.get("pie") is True)
    comprobar("ningún texto del equipo acaba dentro de un onclick",
              disp.get("onclick_limpio") is True,
              " | ".join(o for o in disp.get("onclicks") or [] if "alert(" in o)
              or f'{len(disp.get("onclicks") or [])} onclick, solo con el node_id')
    comprobar("«Nombrar» manda el apodo a /api/nodes/rename",
              disp.get("rename") == {"node_id": "node_aaaaaaaaaa", "apodo": "Proyector sala"},
              str(disp.get("rename")))
    comprobar("el temporal pide apodo y encierro, y Cancelar lo deja SIN encierro",
              disp.get("generate") == {"tipo": "temporal", "ttl_horas": 6,
                                       "apodo": "Proyector", "encerrado": False},
              str(disp.get("generate")))
    comprobar("«PC Principal» es la que marca el servidor; sin ella, «Ninguna elegida» y no el que esté en línea",
              disp.get("metrica_con_principal") is True
              and disp.get("metrica_sin_principal") == ["Ninguna elegida", ""],
              str(disp.get("metrica_sin_principal")))

    print("\n== La tarjeta del proxy de Antigravity (Ajustes → Modelos) ==")
    # Tarjeta del proxy de Antigravity: quién lo usa, sus cuentas, la cuota de cada una
    # y los botones. Se pinta con datos falsos.
    px = d.get("proxy") or {}
    sin = px.get("no_se_usa") or {}
    comprobar("si el proxy no se usa lo dice, sin cuentas ni botones",
              "status-pill info" in (sin.get("pill") or "") and "No se usa" in (sin.get("pill") or "")
              and "ningún agente" in (sin.get("dice") or "") and sin.get("lista") == "" and sin.get("botones") == ""
              and sin.get("visible") == "none", str(sin))
    comprobar("lo que viene del servidor sale escapado (el correo y el motivo de Google)",
              px.get("escapado") is True and px.get("motivo_escapado") is True)
    comprobar("el id de la cuenta nunca va dentro de un onclick",
              bool(px.get("onclicks")) and all("alert(" not in o and "@x" not in o for o in px.get("onclicks") or []),
              " | ".join(px.get("onclicks") or []))
    comprobar("«Usar esta» solo en la viva que no es la activa, «Quitar» donde el servidor lo deja",
              px.get("usar") == 1 and px.get("quitar") == 2, f"usar {px.get('usar')}, quitar {px.get('quitar')}")
    comprobar("la cuota: el 0 es «0 %» y lo que Google no dice es «sin dato», con la familia del chat primero",
              px.get("cero") is True and px.get("sin_dato") is True and px.get("gemini_primero") is True)
    comprobar("con las píldoras y botones de Ajustes de siempre", px.get("clases") is True)
    comprobar("la hora de «sin cuota» la pone el navegador, y en español («a las 15:00», «el 1 dic a las 15:00»)",
              px.get("hora_local") is True and px.get("hora_es") is True)
    abajo = px.get("botones_abajo") or ""
    comprobar("abajo, «Pasar a la siguiente», «Actualizar cuota» y cómo vincular otra",
              "Pasar a la siguiente" in abajo and "Actualizar cuota" in abajo and "--login" in abajo)
    comprobar("«Quitar» pregunta antes, avisa si es la última viva, y Cancelar no manda nada",
              px.get("cancelar_no_manda") is True)
    import urllib.parse as _up
    enviados = px.get("enviados") or []
    quitar = [m for m in enviados if m.startswith("PROXY_QUITAR:")]
    comprobar("las órdenes salen por el puente: quitar (con la última confirmada), usar y rotar; la activa no se manda",
              len(quitar) == 1 and json.loads(_up.unquote(quitar[0][len("PROXY_QUITAR:"):]))
              == {"cuenta": "x');alert(1);//<b>@x", "ultima": True}
              and "PROXY_USAR:" + _up.quote("c2@x", safe="") in enviados and "PROXY_ROTAR" in enviados,
              str(enviados))
    comprobar("con una orden en camino la tarjeta se queda quieta (botones apagados, «Quitando…») y un segundo clic "
              "no manda nada hasta el pintado que la cierra; un doble «Pasar a la siguiente» sale una vez",
              px.get("quieta_mientras_va") is True and px.get("bloqueada_hasta_que_acaba") is True
              and px.get("suelta_al_acabar") is True and enviados.count("PROXY_ROTAR") == 1 and len(enviados) == 3,
              str(enviados))
    comprobar("nadie mira, nada se pide: oculta no pide, sin gestos en 10 min el sondeo calla, y al volver pide ya",
              px.get("oculta_no_pide") is True and px.get("al_volver_pide") is True
              and px.get("sin_nadie_delante_no_pide") is True and px.get("con_un_gesto_vuelve") is True)
    comprobar("la cuota no miente: 0,3 % es «<1 %» y no ámbar, lo renovado después de leerlo lo dice, lo leído hace "
              "rato también, y sin ninguna cuenta viva no se ofrece «Actualizar cuota»",
              px.get("casi_nada") is True and px.get("renovada") is True and px.get("leida_hace") is True
              and px.get("sin_vivas_sin_actualizar") is True)
    comprobar("en «Claves de Proveedores» Antigravity ya no pide una clave que el proxy no lee",
              px.get("claves") is True)
    # Botón que abre Google en la PC del usuario, con su Atlas Sentinel, para vincular la cuenta.
    vi = d.get("vincular") or {}
    comprobar("«Vincular cuenta de Google» sale también sin ninguna cuenta, con el equipo escapado y el --login de siempre",
              vi.get("sin_cuentas_con_boton") is True, str(vi))
    comprobar("y su clic sale UNA vez por el puente (la lista blanca lo deja pasar), con la tarjeta quieta mientras va",
              vi.get("una_vez") is True)
    comprobar("con una esperando a Google lo dice y deja cancelarla (PROXY_VINCULAR_CANCELAR)",
              vi.get("esperando") is True and vi.get("cancela") is True)
    comprobar("sin PC con el Sentinel nuevo lo dice y ofrece generarlo con el generador de Dispositivos; la última "
              "vinculación sale escapada",
              vi.get("ofrece_sentinel") is True)
    comprobar("y si el proxy no se usa, ni botón ni nada", vi.get("sin_uso_nada") is True)
    # Cuenta que Google pide verificar: la fila lo indica y desde cuándo, sin «Usar esta».
    ve = d.get("verificar") or {}
    comprobar("[cuentas1] la fila dice «Google pide verificar esta cuenta» y desde cuándo, con lo de Google escapado, "
              "y sin «Usar esta»",
              ve.get("lo_dice") is True and ve.get("escapado") is True and ve.get("sin_usar_esta") is True, str(ve))
    comprobar("[cuentas1] «Verificar en Google» abre en otra pestaña SOLO una dirección de Google (ni `javascript:` ni "
              "comillas que rompan el enlace)",
              ve.get("enlace_solo_de_google") is True)
    comprobar("[cuentas1] «Ya la verifiqué: probar ahora» va por el camino de «Actualizar cuota» (PROXY_CUOTA), y "
              "«sin cuota hasta» se ve",
              ve.get("probar_ahora") is True and ve.get("probar_va_por_actualizar_cuota") is True
              and ve.get("sin_cuota_hasta") is True)
    comprobar("[cuentas1] sin otra cuenta que se pueda usar, abajo ni «Pasar a la siguiente» ni el aviso de que Atlas "
              "cambia sola de cuenta (desde BARRAS1, solo con dos usables)",
              ve.get("la_verdad") is True)
    # Barra de cuota de la cuenta que contesta: un tramo por modelo que usa Atlas.
    ba = d.get("barras") or {}
    comprobar("[barras1] la activa enseña su barra «Cuenta» en tramos (uno por modelo que usa Atlas) con «3 de 5 "
              "modelos con cuota» en palabras y la media rotulada como media de modelos, no de la cuenta",
              ba.get("cuenta_en_tramos") is True and ba.get("sin_color_solo") is True, str(ba))
    comprobar("[barras1] «Contestando ahora» con SU barra y SU hora; si es de reserva, por qué y sin códigos de Google",
              ba.get("en_uso_con_su_barra") is True and ba.get("la_reserva_sin_tecnicismos") is True)
    comprobar("[barras1] el detalle va plegado («Ver todos los modelos»), con el elegido, la reserva que contesta y "
              "los demás que ofrece Google, escapados",
              ba.get("detalle_plegado") is True)
    comprobar("[barras1] una cuenta por verificar no enseña barras (ni el 100 % de hace cinco días), solo de cuándo es "
              "la última lectura",
              ba.get("por_verificar_sin_barras") is True)
    comprobar("[barras1] con el elegido contestando, una barra y ninguna frase de más; sin turno aún, «Modelo elegido»",
              ba.get("normal_una_barra_sin_frase") is True and ba.get("sin_turno_el_elegido") is True)
    comprobar("[barras1] «Atlas cambia sola de cuenta» solo con dos cuentas que se puedan usar",
              ba.get("una_usable_sin_aviso") is True and ba.get("dos_usables_con_aviso") is True)
    comprobar("[cuota2] un modelo apuntado sin cuota por su 429 dice «sin cuota hasta …» con su 0 %, aunque nadie haya "
              "leído la cuota", (d.get("cuota2") or {}).get("sin_cuota_hasta") is True, str(d.get("cuota2")))
    comprobar("[tarjeta1] el modelo que contesta con 0 % según Google no se pinta agotado: lo dice, sin barra vacía, "
              "y en «Ver todos los modelos» igual",
              ba.get("vivo_en_uso") is True and ba.get("vivo_detalle") is True)
    comprobar("[tarjeta1] y el resumen de la cuenta cuenta aparte al que contesta, también en la media",
              ba.get("vivo_resumen") is True)
    comprobar("[tarjeta1] recién reiniciado y con el elegido sin cuota: contestará uno de reserva, sin inventar cuál",
              ba.get("sin_contesta_reserva") is True)
    comprobar("[tarjeta1] con el elegido con cuota no cambia nada",
              ba.get("normal_sin_lo_nuevo") is True)

    print("\n== El banner de arranque en el terminal del panel ==")
    bn = d.get("banner") or {}
    comprobar("[tarjeta1] el banner sale línea a línea, con su sangría y sus espacios",
              bn.get("iguales") is True and (bn.get("lineas") or 0) > 15,
              f'{bn.get("lineas")} líneas; distintas: {bn.get("distintas")}')
    comprobar("[tarjeta1] y lo de antes sigue: la prosa partida se junta y un recuadro de rich queda pegado al margen",
              bn.get("prosa") == ["una frase partida que sigue aquí"] and bn.get("rich") == "│ hola │",
              f'{bn.get("prosa")} · {bn.get("rich")!r}')

    print("\n== Callar a Atlas desde la ventana ==")
    # Callar a Atlas debe poder hacerse desde la ventana principal, sin entrar en
    # Ajustes → Voz.
    comprobar("hay un botón en la ventana principal",
              'id="voz-toggle-btn"' in doc and "function alternarLaVoz(" in doc)
    # Guarda por el mismo camino que Ajustes (`GUARDAR_VOZ:`): dos caminos pueden dar estados
    # distintos. Busca dentro de cada función.
    comprobar("y guarda por el mismo camino que Ajustes",
              '"GUARDAR_VOZ:"' in _funcion_js(doc, "guardarLaVoz")
              and '"GUARDAR_VOZ:"' in _funcion_js(doc, "alternarLaVoz"),
              "no hay un segundo interruptor")
    comprobar("los dos sitios enseñan el mismo estado",
              "pintarBotonDeVoz()" in doc and "getElementById('voz-encendida')" in doc)
    # El estado callado se ve apagado, no solo con otro icono: un icono tachado del
    # mismo color se confunde con el de al lado.
    comprobar("y se ve de un vistazo si está callada o no",
              "#voz-toggle-btn.callada" in doc and "voz-icono-callada" in doc)

    print("\n== La barra lateral encogida ==")
    comprobar("hay un botón, dentro de la propia barra",
              'id="barra-encoger"' in doc and "function alternarLaBarra(" in doc)
    # Se encoge la columna del grid, no solo el contenido: con el texto escondido y la
    # columna a 200px quedaría una franja vacía.
    comprobar("encoge el carril del grid, no solo el texto",
              "#container.barra-encogida" in doc
              and "grid-template-columns: 62px 1fr 270px" in doc)
    # El panel también necesita `width` explícito y `min-width: 0`: un elemento de rejilla
    # no baja de su contenido, y sin ellos la barra no encoge.
    comprobar("y el panel también, que si no no baja",
              "min-width: 0;" in _bloque(doc, ".barra-encogida #left-pane"),
              "un elemento de rejilla no baja de su contenido")
    # Encogida, la barra solo muestra iconos, así que el nombre va en un globo propio:
    # el `title` del navegador tarda demasiado en aparecer.
    comprobar("cada icono dice su nombre al pasar por encima",
              "attr(data-nombre)" in doc and "data-nombre" in doc)
    # El nombre del globo se copia del texto del enlace, no de una lista aparte: dos
    # listas del mismo nombre acabarían separándose.
    comprobar("y ese nombre sale del texto que ya había, no de una lista aparte",
              "s.textContent.trim()" in doc)
    # Los iconos no se comprimen: por defecto un hijo de flex puede encogerse, y
    # `flex-shrink: 0` lo impide.
    comprobar("los iconos no se aplastan mientras encoge",
              ".nav-icon { flex-shrink: 0; }" in doc,
              "por defecto un hijo de flex se deja comprimir")
    # El estado encogido se recuerda entre arranques (`BARRA_ENCOGIDA:`).
    comprobar("y la decisión se recuerda entre arranques",
              "console.log('BARRA_ENCOGIDA:'" in doc
              and 'startswith("BARRA_ENCOGIDA:")' in servidor_py
              and "def guardar_la_barra(" in servidor_py)

    print("\n== El aviso de que el micrófono está abierto ==")
    # Aviso de micrófono abierto: arriba, con un punto verde que late.
    comprobar("existe el aviso, y arriba",
              'id="mic-aviso"' in doc
              and "top: 14px;" in _bloque(doc, "#mic-aviso"))
    comprobar("es verde y late",
              "#16a34a" in _bloque(doc, "#mic-aviso .punto")
              and "mic-latido" in _bloque(doc, "#mic-aviso .punto")
              and "@keyframes mic-latido" in doc)
    # El aviso se pinta desde un único sitio, `pintarAvisoDelMicrofono()`, a partir de
    # dos banderas independientes: encendido y en pausa.
    comprobar("lo pintan las DOS funciones de estado, desde un solo sitio",
              doc.count("pintarAvisoDelMicrofono()") >= 3,
              f'{doc.count("pintarAvisoDelMicrofono()")} llamadas')
    comprobar("y distingue «te escucho» de «en pausa mientras hablo»",
              "en-pausa" in doc and "Atlas está hablando" in doc)
    # El aviso solo pasa a verde cuando el micrófono y el reconocedor ya están listos,
    # no al pulsar el botón.
    comprobar("y no dice «te escucho» hasta estarlo de verdad",
              "function setMicListo(" in doc and "Preparando el micrófono" in doc
              and "window.micListo" in doc)

    # Mira método a método: un `in` sobre el fichero daría verde aunque las líneas cambien de
    # sitio.
    metodos = {}
    for _n in ast.walk(ast.parse(servidor_py)):
        if isinstance(_n, (ast.FunctionDef, ast.AsyncFunctionDef)):
            metodos[_n.name] = ast.get_source_segment(servidor_py, _n) or ""
    boton = metodos.get("_iniciar_escucha", "")
    bucle = metodos.get("_bucle_escucha", "")
    comprobar("el «listo» lo manda el bucle de escucha, no el botón",
              "setMicEstado(true)" in boton
              and "setMicListo(true)" not in boton
              and "setMicListo(true)" in bucle,
              "entre pulsar y oír hay que abrir el micrófono y el reconocedor")

    # Esfera del panel con WebGL simulado y reloj manual (`probarOrbe1`).
    print("\n== ORBE1: la esfera, corrida de verdad ==")
    o1 = d.get("orbe1") or {}
    sw = o1.get("sin_webgl") or {}
    comprobar("[orbe1] sin WebGL el panel carga igual: sin esfera, sin lanzar, con sustituto",
              sw.get("sin_esfera") is True and sw.get("motivo") == "string"
              and sw.get("estado_del_sustituto") == "thinking", str(sw))
    comprobar("[orbe1] la esfera pide WebGL y solo WebGL (nunca el contexto 2D)",
              o1.get("contextos") == ["webgl"], str(o1.get("contextos")))
    gd = o1.get("guardia") or {}
    comprobar("[orbe1] el guardia del panel: en otra pestaña, con la ventana oculta o el documento oculto, NO se ve",
              gd.get("a_la_vista") is True and gd.get("en_otra_pestana") is False
              and gd.get("ventana_oculta") is False and gd.get("documento_oculto") is False
              and gd.get("ventana_detras") is True, str(gd))
    comprobar("[orbe1] y el ritmo del panel: 20 con la ventana detrás; delante, 30 quieta y 60 si no",
              gd.get("ritmo_detras") == [20, 20] and gd.get("ritmo_delante") == [30, 60],
              f'{gd.get("ritmo_detras")} · {gd.get("ritmo_delante")}')
    esc = o1.get("escondida") or {}
    comprobar("[orbe1] se ve: pinta. No se ve: ni pinta, ni pide nivel, ni avanza",
              o1.get("pinta_si_se_ve") == 2
              and esc == {"pinta": 0, "nivel": 0, "avanza": 0}, f'{o1.get("pinta_si_se_ve")} · {esc}')
    comprobar("[orbe1] tras 58 s escondida vuelve SIN salto: avanza un fotograma",
              0.015 < (o1.get("al_volver") or 0) < 0.02, f'{o1.get("al_volver")} s')
    comprobar("[orbe1] y un fotograma tardío tiene tope (0,1 s)",
              o1.get("tardio") == 0.1, f'{o1.get("tardio")} s')
    rit = o1.get("ritmos") or {}
    comprobar("[orbe1] dos segundos de pantalla: 120 fotogramas a 60, 60 a 30 y 40 a 20",
              rit == {"a60": 120, "a30": 60, "a20": 40}, str(rit))
    comprobar("[orbe1] «quieta» es reposo con la transición acabada, no un estado suelto",
              o1.get("quieta_en_reposo") is True and o1.get("quieta_pensando") is False
              and o1.get("quieta_volviendo") is False,
              f'{o1.get("quieta_en_reposo")} · {o1.get("quieta_pensando")} · {o1.get("quieta_volviendo")}')
    comprobar("[orbe1] de un estado a otro no hay corte: un fotograma mueve poco, y acaba llegando",
              0 < (o1.get("tras_un_fotograma") or 0) < 0.1 and (o1.get("asentado") or 0) > 0.99,
              f'{o1.get("tras_un_fotograma")} -> {o1.get("asentado")}')
    comprobar("[orbe1] un estado inventado no la mueve, y entiende idle/thinking/speaking",
              o1.get("inventado") == "hablando" and o1.get("alias") == "reposo"
              and o1.get("nivel_acotado") == [1, 0, 0],
              f'{o1.get("inventado")} · {o1.get("alias")} · {o1.get("nivel_acotado")}')
    oy = o1.get("escucha") or {}
    comprobar("[orbe1] escucha solo con el micrófono OYENDO de verdad, y `agentState` sigue en idle",
              oy == {"soloEncendido": "reposo", "oyendo": "escuchando", "agente": "idle",
                     "enPausa": "reposo", "pensando": "pensando", "deVuelta": "escuchando",
                     "apagado": "reposo"}, str(oy))
    vz = o1.get("voz") or {}
    comprobar("[orbe1] hablando: el nivel REAL si suena, callada entre trozos, simulada si no hay audio",
              vz == {"real": 0.8, "hueco": 0, "simulada": True, "ilegible_simulada": True,
                     "en_reposo": 0}, str(vz))
    tm = o1.get("tema") or {}
    comprobar("[orbe1] el tema llega a la esfera: claro de golpe al cargar, oscuro con transición",
              tm.get("claro") == 1 and tm.get("pedido_oscuro") == 0 and tm.get("aun_en_transito") == 1,
              str(tm))
    en = o1.get("enfoca") or {}
    comprobar("[orbe1] el modo Atlas no escribe la resolución del canvas a mano",
              en == {"radio": True, "canvas": [111, 222]}, str(en))
    comprobar("[orbe1] destruida, no vuelve a pintar",
              o1.get("destruida_pinta") == 0, str(o1.get("destruida_pinta")))

    so1 = d.get("so1") or {}
    comprobar("[so1] sin clave, la fila del rol dice en letras pequeñas quién decide mientras tanto, escapado",
              so1.get("sin_clave") == '<div class="settings-hint">System One no tiene clave: mientras tanto '
                                      'decide &lt;b&gt;x&lt;/b&gt;.</div>', str(so1.get("sin_clave")))
    comprobar("[so1] apartado por fallos, dice que no responde ahora",
              so1.get("apartado") == '<div class="settings-hint">System One no responde ahora: mientras tanto '
                                     'decide y. Se vuelve a probar en 5 min.</div>', str(so1.get("apartado")))
    comprobar("[so1] con System One activo, sin dato o con otro modelo elegido en la fila, no sale nada",
              so1.get("activo") == "" and so1.get("sin_dato") == "" and so1.get("otro_modelo") == "",
              f'{so1.get("activo")!r} · {so1.get("sin_dato")!r} · {so1.get("otro_modelo")!r}')
    comprobar("[so1] cada fila de rol trae el hueco de esa línea, vacío",
              so1.get("hueco") is True, str(so1.get("hueco")))

    _probar_el_login(node, tmp)

    print(f"\n  {bien} bien, {mal} mal\n")
    return 1 if mal else 0


if __name__ == "__main__":
    sys.exit(main())
