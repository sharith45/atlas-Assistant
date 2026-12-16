# -*- coding: utf-8 -*-
"""Banco de pruebas de formularios con patrones ARIA.

Ejercita las funciones de producción; ejecutar con `python -m browser.pruebas.formularios`.
"""
import asyncio
import os
import sys

if __name__ == "__main__" and __package__ is None:      # ejecutable a pelo
    sys.path.insert(0, os.path.abspath(os.path.join(os.path.dirname(__file__), "..", "..")))

from playwright.async_api import async_playwright

from browser.commands.dom import dom_extract
from browser.commands.interaction import (
    select_option, check_element, type_text, rellenar_formulario,
)


class _Controlador:
    """Campos mínimos del controlador real (ver `dom.py` y `core/registry.py`).
    Solo Playwright, sin GUI.
    """

    def __init__(self, page):
        self.page = page
        self.interactive_elements = {}
        self.last_dom_hash = None
        self._huella_dom_asentado = None
        self._last_interactions = []
        self.context = None


async def _id_de(ctrl: _Controlador, selector_css: str) -> str:
    """Devuelve el ID atlas de `selector_css`: el mismo `data-atlas-id="atlas-N"` que ve el modelo.
    """
    await dom_extract(ctrl)
    atributo = await ctrl.page.eval_on_selector(
        selector_css, "e => e.getAttribute('data-atlas-id')"
    )
    if not atributo:
        raise AssertionError(f"'{selector_css}' no salió como interactivo en dom_extract "
                              f"(revisa SELECTOR_PULSABLE en core/registry.py)")
    return atributo.split("-")[-1]


_CASOS = []


def caso(titulo):
    def envoltura(f):
        _CASOS.append((titulo, f))
        return f
    return envoltura


# Fixtures HTML con los patrones ARIA de los componentes reales.

_HTML_COMBOBOX_SIMPLE = """
<html><body>
<button id="mes" type="button" role="combobox" aria-haspopup="listbox" aria-expanded="false">Mes</button>
<div id="popup" role="listbox" style="display:none; position:absolute;">
  <div role="option">Enero</div>
  <div role="option">Febrero</div>
  <div role="option">Marzo</div>
  <div role="option">Septiembre</div>
</div>
<script>
document.getElementById('mes').addEventListener('click', () => {
  const p = document.getElementById('popup');
  const abierto = p.style.display !== 'none';
  p.style.display = abierto ? 'none' : 'block';
});
document.querySelectorAll('[role="option"]').forEach(o => {
  o.addEventListener('click', () => {
    document.getElementById('mes').textContent = o.textContent;
    document.getElementById('popup').style.display = 'none';
  });
});
</script>
</body></html>
"""

_HTML_COMBOBOX_CASCADA = """
<html><body>
<button id="depto" type="button" role="combobox" aria-haspopup="listbox">Departamento</button>
<div id="popup-depto" role="listbox" style="display:none; position:absolute;">
  <div role="option">Atlántico</div>
</div>
<button id="ciudad" type="button" role="combobox" aria-haspopup="listbox">Ciudad</button>
<div id="popup-ciudad" role="listbox" style="display:none; position:absolute;"></div>
<script>
document.getElementById('depto').addEventListener('click', () => {
  document.getElementById('popup-depto').style.display = 'block';
});
document.querySelector('#popup-depto [role="option"]').addEventListener('click', (ev) => {
  document.getElementById('depto').textContent = ev.target.textContent;
  document.getElementById('popup-depto').style.display = 'none';
  // Las ciudades tardan en llegar -- pide "al servidor", igual que un <select>
  // en cascada de verdad. `_seleccionar_personalizado` tiene que esperarlas.
  setTimeout(() => {
    const p = document.getElementById('popup-ciudad');
    p.innerHTML = '<div role="option">Barranquilla</div><div role="option">Soledad</div>';
    p.querySelectorAll('[role="option"]').forEach(o => o.addEventListener('click', () => {
      document.getElementById('ciudad').textContent = o.textContent;
      p.style.display = 'none';
    }));
  }, 1200);
});
document.getElementById('ciudad').addEventListener('click', () => {
  document.getElementById('popup-ciudad').style.display = 'block';
});
</script>
</body></html>
"""

_HTML_CHECKBOX_TAPADO = """
<html><body>
<div style="position:relative; width:20px; height:20px;">
  <input type="checkbox" id="terms" name="terms"
         style="position:absolute; top:0; left:0; width:20px; height:20px; margin:0; opacity:0.01;">
  <label for="terms" style="position:absolute; top:0; left:0; width:20px; height:20px;
                display:block; background:#eee;"></label>
</div>
</body></html>
"""

_HTML_TEXTAREA_GRANDE = """
<html><body>
<textarea id="comentario" rows="6" cols="40"></textarea>
</body></html>
"""

_HTML_PERFIL_COMPLETO = """
<html><body>
<form>
  <label for="nombre">Nombre completo</label>
  <input type="text" id="nombre" name="nombre">

  <span id="lbl-mes">Mes de nacimiento</span>
  <button id="mes" type="button" role="combobox" aria-haspopup="listbox"
          aria-labelledby="lbl-mes">Seleccionar</button>
  <div role="listbox" style="display:none; position:absolute;" id="popup-mes">
    <div role="option">Enero</div><div role="option">Febrero</div>
    <div role="option">Marzo</div><div role="option">Abril</div>
  </div>

  <div style="position:relative; width:20px; height:20px;">
    <input type="checkbox" id="terms2" name="terms2"
           style="position:absolute; opacity:0.01; width:20px; height:20px;">
    <label for="terms2" style="position:absolute; width:20px; height:20px; background:#eee;"></label>
  </div>
</form>
<script>
document.getElementById('mes').addEventListener('click', () => {
  document.getElementById('popup-mes').style.display = 'block';
});
document.querySelectorAll('#popup-mes [role="option"]').forEach(o => {
  o.addEventListener('click', () => {
    document.getElementById('mes').textContent = o.textContent;
    document.getElementById('popup-mes').style.display = 'none';
  });
});
</script>
</body></html>
"""


@caso("Un <select> nativo de toda la vida sigue funcionando igual (sin regresión)")
async def _(ctrl):
    await ctrl.page.set_content(
        '<html><body><select id="pais">'
        '<option value="">--</option><option value="co">Colombia</option>'
        '<option value="mx">México</option></select></body></html>'
    )
    tid = await _id_de(ctrl, "#pais")
    resultado = await select_option(ctrl, tid, "mexico")  # sin tilde, a propósito
    valor = await ctrl.page.eval_on_selector("#pais", "e => e.value")
    ok = valor == "mx" and resultado.startswith("✅")
    return ok, f"resultado={resultado!r} valor={valor!r}"


@caso("Un combobox ARIA (patrón MUI/Ant Design/Radix) se clasifica como 'select'")
async def _(ctrl):
    await ctrl.page.set_content(_HTML_COMBOBOX_SIMPLE)
    from browser.commands.interaction import _inspeccionar_control
    tid = await _id_de(ctrl, "#mes")
    control = await _inspeccionar_control(ctrl, tid)
    ok = control is not None and control.get("clase") == "select"
    return ok, repr(control)


@caso("Ese mismo combobox: pedir 'sep' encuentra y marca 'Septiembre'")
async def _(ctrl):
    await ctrl.page.set_content(_HTML_COMBOBOX_SIMPLE)
    tid = await _id_de(ctrl, "#mes")
    resultado = await select_option(ctrl, tid, "sep")
    texto = await ctrl.page.eval_on_selector("#mes", "e => e.textContent")
    ok = texto == "Septiembre" and resultado.startswith("✅")
    return ok, f"resultado={resultado!r} texto_final={texto!r}"


@caso("Combobox en cascada: Ciudad espera a que Departamento la pueble (1.2s)")
async def _(ctrl):
    await ctrl.page.set_content(_HTML_COMBOBOX_CASCADA)
    tid_depto = await _id_de(ctrl, "#depto")
    r1 = await select_option(ctrl, tid_depto, "Atlántico")
    tid_ciudad = await _id_de(ctrl, "#ciudad")
    r2 = await select_option(ctrl, tid_ciudad, "Soledad")
    texto = await ctrl.page.eval_on_selector("#ciudad", "e => e.textContent")
    ok = texto == "Soledad"
    return ok, f"depto={r1!r} ciudad={r2!r} texto_final={texto!r}"


@caso("Checkbox tapado por su <label>: CHECK no se cuelga y marca de verdad")
async def _(ctrl):
    await ctrl.page.set_content(_HTML_CHECKBOX_TAPADO)
    tid = await _id_de(ctrl, "#terms")
    resultado = await check_element(ctrl, tid)
    marcado = await ctrl.page.eval_on_selector("#terms", "e => e.checked")
    ok = marcado is True and resultado.startswith("✅")
    return ok, f"resultado={resultado!r} marcado={marcado}"


@caso("Textarea grande (726 caracteres): TYPE no lo trunca")
async def _(ctrl):
    await ctrl.page.set_content(_HTML_TEXTAREA_GRANDE)
    tid = await _id_de(ctrl, "#comentario")
    texto = (
        "Quiero comentar que la experiencia con el servicio ha sido en general "
        "positiva, aunque hay varios puntos que creo que podrian mejorar bastante. "
        "Primero, el tiempo de respuesta del equipo de soporte a veces es mas largo "
        "de lo que uno esperaria, sobre todo en horarios de alta demanda durante la "
        "semana. Segundo, la interfaz del panel de control podria ser mas intuitiva "
        "para usuarios nuevos que no estan familiarizados con este tipo de "
        "herramientas. Tercero, seria excelente si pudieran anadir mas opciones de "
        "personalizacion en los reportes que se generan mensualmente."
    )
    resultado = await type_text(ctrl, tid, texto, press_enter=False)
    valor = await ctrl.page.eval_on_selector("#comentario", "e => e.value")
    ok = valor == texto
    return ok, f"pedido={len(texto)} chars, quedo={len(valor or '')} chars"


@caso("FILL_FORM en un perfil real: texto + combobox ARIA + checkbox tapado, TODO en un turno")
async def _(ctrl):
    await ctrl.page.set_content(_HTML_PERFIL_COMPLETO)
    await dom_extract(ctrl)
    id_nombre = await _id_de(ctrl, "#nombre")
    id_mes = await _id_de(ctrl, "#mes")
    id_terms = await _id_de(ctrl, "#terms2")

    reporte = await rellenar_formulario(ctrl, [
        {"target_id": id_nombre, "valor": "Carlos Perez"},
        {"target_id": id_mes, "valor": "Marzo"},
        {"target_id": id_terms, "valor": "si"},
    ])

    nombre = await ctrl.page.eval_on_selector("#nombre", "e => e.value")
    mes = await ctrl.page.eval_on_selector("#mes", "e => e.textContent")
    marcado = await ctrl.page.eval_on_selector("#terms2", "e => e.checked")
    ok = nombre == "Carlos Perez" and mes == "Marzo" and marcado is True
    return ok, f"nombre={nombre!r} mes={mes!r} marcado={marcado}\n        reporte: {reporte}"


async def _correr():
    print("Banco de pruebas: rellenar cualquier formulario\n" + "=" * 48)
    fallos = 0
    async with async_playwright() as p:
        browser = await p.chromium.launch()
        page = await browser.new_page()
        ctrl = _Controlador(page)
        for titulo, prueba in _CASOS:
            try:
                ok, detalle = await prueba(ctrl)
            except Exception as e:
                ok, detalle = False, f"{type(e).__name__}: {e}"
            print(f"  [{'OK ' if ok else 'MAL'}] {titulo}")
            if not ok:
                fallos += 1
                print(f"        -> {detalle}")
        await browser.close()
    print(f"\n{len(_CASOS) - fallos}/{len(_CASOS)} casos bien.")
    return 1 if fallos else 0


def main() -> int:
    return asyncio.run(_correr())


if __name__ == "__main__":
    sys.exit(main())
