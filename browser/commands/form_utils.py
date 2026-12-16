"""Criterios de formulario compartidos: campo obligatorio y campo de contraseña.

Lo usan dom.py e interaction.py; no duplicar el criterio en otro sitio.
"""

# Texto propio, sin el de los controles que envuelve. Con un select dentro, sus opciones pueden
# meter un «*» que no dice si es obligatorio.
JS_TEXTO_PROPIO = r"""
    const __textoPropio = (nodo) => {
        if (!nodo) return '';
        return Array.from(nodo.childNodes)
            .filter(n => {
                if (n.nodeType === 3) return true;              // texto suelto: vale
                if (n.nodeType !== 1) return false;
                // Fuera cualquier rama que contenga un control. No basta con mirar
                // el hijo directo: en VTEX y en media web el <select> va envuelto en
                // un <div>, y sin esto la etiqueta "Departamento" se lleva detrás el
                // texto de sus 34 opciones.
                if (['SELECT', 'INPUT', 'TEXTAREA', 'OPTION', 'BUTTON'].includes(n.tagName)) return false;
                return !n.querySelector('select, input, textarea, button');
            })
            .map(n => n.textContent || '').join(' ');
    };
"""

# Texto que describe a un campo: su etiqueta y, en un radio o una casilla, también el
# título de su grupo.
JS_ETIQUETA_DE_CAMPO = r"""
    const __etiquetaDeCampo = (e) => {
        let propia = '';
        let nodo = e.id ? document.querySelector(`label[for="${e.id}"]`) : null;
        if (!nodo) nodo = e.closest('label');
        propia = __textoPropio(nodo);

        let grupo = '';
        const tipo = (e.type || '').toLowerCase();
        if (tipo === 'radio' || tipo === 'checkbox') {
            // Un radio casi nunca lleva el asterisco: lo lleva el título del
            // grupo. "Disponibilidad para trasladarse*" con dos radios "Sí"/"No"
            // debajo es la forma normal de escribirlo.
            const conjunto = e.closest('fieldset');
            if (conjunto) {
                const leyenda = conjunto.querySelector('legend');
                if (leyenda) grupo = __textoPropio(leyenda);
            }
            if (!grupo) {
                const etiquetado = e.getAttribute('aria-labelledby');
                if (etiquetado) {
                    const ref = document.getElementById(etiquetado.split(/\s+/)[0]);
                    if (ref) grupo = __textoPropio(ref);
                }
            }
            if (!grupo) {
                // Sin fieldset: el título suele ser el hermano anterior del
                // contenedor que agrupa los radios. Se sube como mucho tres
                // niveles para no acabar leyendo media página.
                let sube = e.parentElement;
                for (let i = 0; i < 3 && sube && !grupo; i++) {
                    let previo = sube.previousElementSibling;
                    while (previo && !grupo) {
                        const t = (previo.innerText || '').trim();
                        if (t && t.length < 120) grupo = t;
                        previo = previo.previousElementSibling;
                    }
                    sube = sube.parentElement;
                }
            }
        }
        return {propia, grupo, todo: (propia + ' ' + grupo)};
    };
"""

# El asterisco puede estar solo en CSS (`::after` o `::before`): mirar solo el HTML daría un falso
# «opcional».
JS_ASTERISCO_PINTADO = r"""
    const __asteriscoPintado = (nodo) => {
        if (!nodo) return false;
        const mira = (el) => {
            for (const donde of ['::after', '::before']) {
                try {
                    const c = window.getComputedStyle(el, donde).content || '';
                    if (c.includes('*')) return true;
                } catch (err) { /* algunos navegadores se quejan; da igual */ }
            }
            return false;
        };
        if (mira(nodo)) return true;
        // Y en sus hijos directos, que es donde suele ir el <span> del asterisco.
        for (const hijo of Array.from(nodo.children).slice(0, 6)) {
            if (mira(hijo)) return true;
        }
        return false;
    };
"""

JS_ES_OBLIGATORIO = r"""
    const __esObligatorio = (e) => {
        if (e.required === true) return true;
        if (e.getAttribute('aria-required') === 'true') return true;

        const partes = __etiquetaDeCampo(e);
        if (partes.todo.includes('*')) return true;

        // El asterisco puede estar pintado con CSS en vez de escrito en el HTML.
        let nodo = e.id ? document.querySelector(`label[for="${e.id}"]`) : null;
        if (!nodo) nodo = e.closest('label');
        if (__asteriscoPintado(nodo)) return true;

        const tipo = (e.type || '').toLowerCase();
        if (tipo === 'radio' || tipo === 'checkbox') {
            const conjunto = e.closest('fieldset');
            if (conjunto && __asteriscoPintado(conjunto.querySelector('legend'))) return true;
        }
        return false;
    };
"""

# Por tipo o `autocomplete`. Verlo con el botón no lo vuelve público: nunca sale en un log
# (`es_campo_de_clave`, core/registry.py).
JS_ES_CAMPO_DE_CLAVE = r"""
    const __esCampoDeClave = (e) => {
        if (!e || !e.getAttribute) return false;
        if ((e.getAttribute('type') || '').toLowerCase() === 'password') return true;
        const auto = (e.getAttribute('autocomplete') || '').toLowerCase().split(/\s+/);
        return auto.includes('current-password') || auto.includes('new-password');
    };
"""

# Todas juntas, para inyectarlas de una vez en un `page.evaluate`.
JS_AYUDAS_DE_FORMULARIO = (JS_TEXTO_PROPIO + JS_ETIQUETA_DE_CAMPO +
                           JS_ASTERISCO_PINTADO + JS_ES_OBLIGATORIO +
                           JS_ES_CAMPO_DE_CLAVE)

# Marcador que se sustituye por las ayudas de formulario en los guiones que las necesitan.
MARCA_AYUDAS = "__AYUDAS_DE_FORMULARIO__"


def con_ayudas(js: str) -> str:
    """Devuelve el guión con las ayudas de formulario ya inyectadas."""
    return js.replace(MARCA_AYUDAS, JS_AYUDAS_DE_FORMULARIO)
