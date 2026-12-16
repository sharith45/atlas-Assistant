# -*- coding: utf-8 -*-
"""Banco de pruebas del contestador de llamadas, sin llamada real ni red.

El motor se sustituye por un buzón que registra lo que Atlas diría.
"""
import ast, asyncio, contextlib, io, os, re, sys, time

# Raíz de Atlas, calculada desde aquí: este fichero está dos carpetas más abajo
# y necesita `modulos` y `core` en el path.
sys.path.insert(0, os.path.abspath(
    os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "..", "..")))

from modulos.whatsapp import almacen, llamadas
from modulos.whatsapp.llamadas_nucleo import Atendedora, FRECUENCIA

MODULO = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
MOTOR_GO = os.path.join(MODULO, "servidor", "whatsapp")
ROUTER_PY = os.path.join(MODULO, "router.py")

# Paquete de señalización del motor: ahí están el único invocador de `sendAccept` y sus tests.
MEOWCALLER = os.path.join(MODULO, "servidor", "meowcaller")

# Estos dos tests de Go no pueden desaparecer: son el único sitio que prueba que una oferta
# repetida no pise la llamada viva.
TESTS_DE_LA_LLAMADA_VIVA = ("TestAtlasOfertaRepetidaNoPisaLaLlamadaViva",
                            "TestAtlasOfertaDeFinCierraLaLlamadaViva")

# Segundo emisor de `entra`: `Servidor.avisarDelEstado` al reengancharse con una llamada viva. Hay
# que vigilarlo, o el protocolo se descuadra.
SEGUNDO_EMISOR = "servidor.go"

# Aquí está escrito el protocolo: la cabecera de `cabeza.go`.
# La documentación que no se verifica envejece igual que el código.
CONTRATO_ESCRITO = "cabeza.go"


# Desconocidos: respuesta al primer timbre; agenda: solo susurro salvo petición.
# El `<accept>` sale del primer `mute_v2`, no de `c.Answer()`.

# El aviso no ofrece contestar en cada timbre: solo si el usuario lo pide
# (`contestar_la_que_suena`).
_PIDE = ("dime", "dimelo", "dímelo", "avisame", "avísame", "contestame",
         "contéstame", "respondeme", "respóndeme", "si quieres que",
         "quieres que la", "la contesto?", "la cojo?")
_DESCUELGA = ("contest", "coj", "coge", "descuelg", "atiend")


def _go_en_limpio(src: str) -> str:
    """Devuelve el fuente de Go con los comentarios en blanco, sin mover ningún byte. Una búsqueda
    de texto no encuentra así patrones que solo están en comentarios.
    """
    fuera, i, n = [], 0, len(src)
    while i < n:
        c = src[i]
        if c == "/" and i + 1 < n and src[i + 1] == "/":
            j = src.find("\n", i)
            j = n if j < 0 else j
            fuera.append(" " * (j - i))
            i = j
        elif c == "/" and i + 1 < n and src[i + 1] == "*":
            j = src.find("*/", i + 2)
            j = n if j < 0 else j + 2
            fuera.append("".join(ch if ch == "\n" else " " for ch in src[i:j]))
            i = j
        elif c in "\"`'":
            # Las cadenas se dejan intactas: pueden contener `//` (una URL),
            # y un comentario puede contener comillas.
            cierre, j = c, i + 1
            while j < n:
                if src[j] == "\\" and cierre != "`":
                    j += 2
                    continue
                if src[j] == cierre:
                    j += 1
                    break
                if src[j] == "\n" and cierre != "`":
                    break
                j += 1
            fuera.append(src[i:j])
            i = j
        else:
            fuera.append(c)
            i += 1
    return "".join(fuera)


def _bloque_go(texto: str, desde: int) -> str:
    """Lo que hay entre las llaves del bloque que empieza en o tras `desde`."""
    a = texto.find("{", desde)
    if a < 0:
        return ""
    hondo, j = 0, a
    while j < len(texto):
        if texto[j] == "{":
            hondo += 1
        elif texto[j] == "}":
            hondo -= 1
            if hondo == 0:
                return texto[a + 1:j]
        j += 1
    return ""


def _cuerpo_go(src: str, firma: str) -> str:
    i = src.find(firma)
    return _bloque_go(src, i) if i >= 0 else ""


def _en_blanco(src: str, a: int, b: int) -> str:
    """Devuelve el texto con el trozo entre `a` y `b` en blanco, sin mover el resto.

    Los saltos de línea se respetan y las posiciones siguen valiendo.
    """
    return src[:a] + "".join("\n" if c == "\n" else " "
                             for c in src[a:b]) + src[b:]


def _sin_cierres(go: str) -> str:
    """Devuelve el código con el cuerpo de las funciones anónimas en blanco, sin mover bytes.

    Los cierres (`OnEnd`, `Receive`...) corren después de descolgar; no son código de ida.
    """
    fuera, i = go, 0
    while True:
        i = go.find("func(", i)
        if i < 0:
            return fuera
        j, hondo = i + 4, 0          # la lista de parametros, con sus parejas
        while j < len(go):
            if go[j] == "(":
                hondo += 1
            elif go[j] == ")":
                hondo -= 1
                if hondo == 0:
                    break
            j += 1
        a = go.find("{", j)
        if a < 0:
            return fuera
        hondo, k = 0, a
        while k < len(go):
            if go[k] == "{":
                hondo += 1
            elif go[k] == "}":
                hondo -= 1
                if hondo == 0:
                    break
            k += 1
        fuera = _en_blanco(fuera, a + 1, min(k, len(go)))
        i = max(k, i + 5)


def _campos_del_entra(main_go: str) -> dict:
    """Devuelve {campo: valor} del mensaje de llamada entrante; solo `avisoDeEntrante` escribe ese
    mensaje.
    """
    cuerpo = _cuerpo_go(main_go, "func (l *Llamada) avisoDeEntrante(")
    return dict(re.findall(r'"(\w+)"\s*:\s*([^,\n}]+)', cuerpo))


def _lo_que_guarda_la_llamada(cablear: str) -> dict:
    """Devuelve {campo de la struct `Llamada`: variable de la que sale}, en `cablear`.

    Sin ese campo, el nombre no dice de qué lado cae la variable que deja pasar `Answer()`.
    """
    salen = {}
    for izq, der in re.findall(r"((?:l\.\w+\s*,\s*)*l\.\w+)\s*=\s*([^\n]+)",
                               cablear):
        campos = [x.strip()[2:] for x in izq.split(",")]
        valores = [x.strip() for x in der.split(",")]
        if len(campos) == len(valores):
            salen.update(zip(campos, valores))
    return salen


def _campos_del_contrato(cabeza_go: str) -> set:
    """Campos que la cabecera de `cabeza.go` declara para el `entra`."""
    i = cabeza_go.find("LA LLAMADA QUE ENTRA, CAMPO A CAMPO")
    if i < 0:
        return set()
    salen = set()
    for linea in cabeza_go[i:].split("\n")[1:]:
        if not linea.startswith("//"):
            break
        campo = re.match(r"//\t(\w+)\s\s", linea)
        if campo:
            salen.add(campo.group(1))
    return salen


def _router_por_dentro() -> tuple:
    """Devuelve los métodos del Router y la rama `entra`, leídos con `ast`.

    La rama es el `if tipo == "entra"` que monta la llamada, no el anterior que limpia los hitos
    del motor.
    """
    arbol = ast.parse(io.open(ROUTER_PY, encoding="utf-8", newline="").read())
    metodos = {}
    for clase in ast.walk(arbol):
        if isinstance(clase, ast.ClassDef):
            suyos = {n.name: n for n in clase.body
                     if isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef))}
            if "_ev_call_engine" in suyos:
                metodos = suyos
                break
    rama, fn = None, metodos.get("_ev_call_engine")
    for n in (ast.walk(fn) if fn else ()):
        if (isinstance(n, ast.If) and isinstance(n.test, ast.Compare)
                and isinstance(n.test.left, ast.Name)
                and isinstance(n.test.ops[0], ast.Eq)
                and getattr(n.test.comparators[0], "value", None) == "entra"
                and any("_preparar_llamada_de" in ast.dump(x) for x in n.body)):
            rama = n
    return metodos, rama


def _campos_que_lee(cuerpo: list, var: str) -> tuple:
    """Devuelve (campos que se leen de `var`, métodos a los que se pasa `var` entero).

    Solo reconoce `m.get("x")`, `m["x"]` y `_bandera(m, "x", ...)`.
    """
    campos, seguir = {}, []

    class Mirar(ast.NodeVisitor):
        def visit_Call(self, n):
            f = n.func
            if (isinstance(f, ast.Attribute) and f.attr == "get"
                    and isinstance(f.value, ast.Name) and f.value.id == var
                    and n.args and isinstance(n.args[0], ast.Constant)):
                campos.setdefault(n.args[0].value, n.lineno)
            if (isinstance(f, ast.Name) and f.id == "_bandera" and n.args
                    and isinstance(n.args[0], ast.Name) and n.args[0].id == var):
                for a in n.args[1:]:
                    if isinstance(a, ast.Constant):
                        campos.setdefault(a.value, n.lineno)
            if (isinstance(f, ast.Attribute) and isinstance(f.value, ast.Name)
                    and f.value.id == "self" and len(n.args) == 1
                    and isinstance(n.args[0], ast.Name) and n.args[0].id == var):
                seguir.append(f.attr)
            self.generic_visit(n)

        def visit_Subscript(self, n):
            if (isinstance(n.value, ast.Name) and n.value.id == var
                    and isinstance(n.slice, ast.Constant)):
                campos.setdefault(n.slice.value, n.lineno)
            self.generic_visit(n)

    for s in cuerpo:
        Mirar().visit(s)
    return campos, seguir


def _campos_que_lee_python(metodos: dict, rama) -> dict:
    """Devuelve {campo del `entra`: dónde se lee}, siguiendo a quien recibe el mensaje.

    Los campos que lee `_aprender_telefono_de_la_llamada` cuentan en la rama: recibe el mismo
    diccionario.
    """
    if rama is None:
        return {}
    campos, seguir = _campos_que_lee(rama.body, "m")
    donde = {c: "_ev_call_engine" for c in campos}
    for nombre in seguir:
        fn = metodos.get(nombre)
        if fn is None or len(fn.args.args) < 2:
            continue
        suyos, _ = _campos_que_lee(fn.body, fn.args.args[1].arg)
        for campo in suyos:
            donde.setdefault(campo, nombre)
    return donde


def _el_if_que_descuelga(rama):
    """El `if` de la rama `entra` del que cuelga montar la llamada."""
    decide = None
    for s in (rama.body if rama is not None else ()):
        for n in ast.walk(s):
            if isinstance(n, ast.If) and any(
                    "_preparar_llamada_de" in ast.dump(x) for x in n.body):
                decide = n
    return decide


def _donde_se_llama(cuerpo: list, nombre: str) -> tuple:
    """Devuelve (llamadas sin protección a `nombre`, llamadas bajo un `try`).

    Se recorre el árbol de `ast`: en texto, un `try` anidado y uno al lado salen igual. Un
    `try/finally` sin `except` no protege.
    """
    al_aire, a_cubierto = 0, 0

    def mirar(n, bajo_try):
        nonlocal al_aire, a_cubierto
        if isinstance(n, ast.Call):
            f = n.func
            como = getattr(f, "attr", None) or getattr(f, "id", None)
            if como == nombre:
                if bajo_try:
                    a_cubierto += 1
                else:
                    al_aire += 1
        if isinstance(n, ast.Try):
            for x in n.body:
                mirar(x, bajo_try or bool(n.handlers))
            for h in n.handlers:
                for x in h.body:
                    mirar(x, bajo_try)
            for x in n.orelse + n.finalbody:
                mirar(x, bajo_try)
            return
        for hijo in ast.iter_child_nodes(n):
            mirar(hijo, bajo_try)

    for s in cuerpo:
        mirar(s, False)
    return al_aire, a_cubierto


def _lo_que_pregunta(nodo) -> tuple:
    """(campo, lo que vale si no viene) del `_bandera(...)` que decide."""
    prueba = getattr(nodo, "test", None)
    if not (isinstance(prueba, ast.Call) and isinstance(prueba.func, ast.Name)
            and prueba.func.id == "_bandera" and len(prueba.args) > 1
            and isinstance(prueba.args[1], ast.Constant)):
        return "", False
    si_falta = next((k.value.value for k in prueba.keywords
                     if k.arg == "si_falta"
                     and isinstance(k.value, ast.Constant)), False)
    return prueba.args[1].value, bool(si_falta)


def _texto_pegado(n):
    """Devuelve el texto de una cadena, con sus trozos ya unidos, o None.

    Python une los literales adyacentes antes de que nadie los lea: un prompt partido en varias
    líneas hay que mirarlo entero.
    """
    if isinstance(n, ast.Constant):
        return n.value if isinstance(n.value, str) else None
    if isinstance(n, ast.JoinedStr):
        return "".join(_texto_pegado(v) or " " for v in n.values)
    if isinstance(n, ast.FormattedValue):
        return " "                   # lo interpolado no es texto escrito
    if isinstance(n, ast.BinOp) and isinstance(n.op, ast.Add):
        izq, der = _texto_pegado(n.left), _texto_pegado(n.right)
        return None if izq is None or der is None else izq + der
    if isinstance(n, ast.IfExp):
        si, no = _texto_pegado(n.body), _texto_pegado(n.orelse)
        return None if si is None or no is None else si + " " + no
    return None


def _textos_de(fn) -> list:
    """Devuelve cada cadena que escribe la función, cada una entera.

    El docstring queda fuera: describe lo que no se promete con las mismas palabras que se
    buscan.
    """
    salen = []
    cuerpo = fn.body[1:] if (fn.body and isinstance(fn.body[0], ast.Expr)
                             and isinstance(fn.body[0].value, ast.Constant)
                             ) else fn.body

    def mirar(n):
        texto = _texto_pegado(n)
        if texto is not None:
            salen.append(texto)  # el texto ya viene completo
            return
        for hijo in ast.iter_child_nodes(n):
            mirar(hijo)

    for s in cuerpo:
        mirar(s)
    return salen


def _promete_algo(texto: str) -> bool:
    bajo = texto.lower()
    return (any(p in bajo for p in _PIDE)
            and any(d in bajo for d in _DESCUELGA))


def _el_timbre_no_pisa_la_llamada_viva() -> tuple:
    """Comprueba que dejar sonar la segunda llamada no pisa la llamada en curso. Devuelve (ok,
    detalle).

    No escribe en el almacén: `configuracion.modo` y `llamadas.revisar` cambian solo en memoria.
    """
    from modulos.whatsapp import configuracion
    from modulos.whatsapp import router as _router

    class Falso(_router.RouterDeWhatsApp):
        def __init__(self):
            self.gui = None
            self.estado = {}
            self.puente = None
            self.motor_llamadas = None
            self._perdidas = None

        def _en_el_bucle(self, corrutina, que: str = ""):
            corrutina.close()

    A = "573001110001@s.whatsapp.net"        # desconocido: Atlas descuelga
    B = "573002220002:31@s.whatsapp.net"     # conocido, 1a vez: se deja sonar
    modo_real, revisar_real = configuracion.modo, llamadas.revisar
    configuracion.modo = lambda: "completo"
    llamadas.revisar = lambda motor=None: ""
    try:
        with contextlib.redirect_stdout(io.StringIO()):
            r = Falso()

            def ev(m):
                r._ev_call_engine({"payload": m}, reenviar=False)

            ev({"t": "entra", "de": A, "callId": "callA", "nombre": "Alguien",
                "conocido": False, "contesta": True, "insiste": False})
            ev({"t": "contestada", "callId": "callA"})
            montada = getattr(r, "_llamada_en_curso", None) is not None
            ev({"t": "entra", "de": B, "callId": "callB", "nombre": "Jasivis",
                "conocido": True, "contesta": False, "insiste": False})
            marca = getattr(r, "_llamada_del_motor", "")
            ev({"t": "fin", "callId": "callA", "motivo": "normal"})
            r._ev_call_ended({"call_id": "callA", "motivo": "normal"})
            suelta = getattr(r, "_llamada_en_curso", None) is None
    except Exception as e:
        return False, f"el router revento a media secuencia: {e!r}"
    finally:
        configuracion.modo, llamadas.revisar = modo_real, revisar_real
    if not montada:
        return False, ("el arnes no llego a montar la llamada de A: sin cabeza "
                       "puesta no hay nada que probar")
    if suelta:
        return True, ("con B sonando la marca del motor sigue en `callA`, y al "
                      "terminar A `_llamada_en_curso` se suelta")
    return False, (
        f"el `entra` de B (contesta=false) dejo `_llamada_del_motor` en "
        f"`{marca}` pisando a `callA`: el fin de A se ignoro (\"el motor la "
        f"tiene descolgada\") y `_llamada_en_curso` se queda puesta el resto "
        f"de la sesion -- `llamar_a` se niega para siempre, no se devuelve "
        f"ninguna perdida y no se cuentan recados")


def quien_descuelga() -> list:
    """Devuelve filas (que, ok, detalle) de la decisión de descolgar del motor.

    Cada detalle dice qué se esperaba encontrar, para distinguir un motor roto de un código
    movido.
    """
    filas = []

    def anota(que, ok, detalle):
        filas.append((que, bool(ok), detalle))

    # `crudos` guarda el texto con comentarios: el contrato del `entra` está en la cabecera de
    # `cabeza.go`, y es lo único que los lee.
    fuentes, crudos = {}, {}
    for f in sorted(os.listdir(MOTOR_GO)):
        if f.endswith(".go") and not f.endswith("_test.go"):
            crudos[f] = io.open(os.path.join(MOTOR_GO, f), encoding="utf-8",
                                newline="").read()
            fuentes[f] = _go_en_limpio(crudos[f])
    main_go = fuentes.get("main.go", "")
    cablear = _cuerpo_go(main_go, "func cablear(")

    # La decision: el primer `if entrante {` de `cablear` que lee el modo.
    decision, pos = "", 0
    while True:
        pos = cablear.find("if entrante {", pos)
        if pos < 0:
            break
        trozo = _bloque_go(cablear, pos)
        if "esModoPersonal()" in trozo:
            decision = trozo
            break
        pos += 5

    m_rama = re.search(r"if [^\n{]*!\s*descuelga[^\n{]*\{", cablear)
    deja_sonar = _bloque_go(cablear, m_rama.start()) if m_rama else ""
    m_pers = re.search(r"if [^\n{]*\bpersonal\b[^\n{]*\{", cablear)
    rama_personal = _bloque_go(cablear, m_pers.start()) if m_pers else ""

    if not (cablear and decision):
        # Si no se encuentra `func cablear(` o su `if entrante {` con `esModoPersonal()`,
        # la comprobación sale en rojo en vez de callarse.
        anota("el banco sabe leer la decision del motor", False,
              "no encuentro `func cablear(` o su `if entrante {` con "
              "`esModoPersonal()`: si se reescribio, hay que reescribir esto")
        return filas

    # Un desconocido se descuelga a la primera: quien no está en la agenda no tiene
    # otra forma de llegar.
    unicos = [m for m in re.finditer(r"descuelga\s*=\s*true", decision)]
    bajo_desconocido = all(
        "!conocido" in decision[max(0, m.start() - 160):m.start()]
        for m in unicos)
    anota("un desconocido se contesta a la primera",
          len(unicos) == 1 and bajo_desconocido,
          "un solo `descuelga = true`, y bajo `!conocido`"
          if len(unicos) == 1 and bajo_desconocido else
          f"{len(unicos)} sitios ponen `descuelga = true` y no todos cuelgan "
          f"de `!conocido`: alguien mas se estaria contestando -- o nadie")

    anota("un conocido no se descuelga a la primera",
          bool(deja_sonar) and "Answer(" not in deja_sonar
          and deja_sonar.rstrip().endswith("return"),
          "hay una rama `!descuelga` que retorna sin `Answer(`"
          if deja_sonar else
          "no encuentro la rama `!descuelga` de `cablear`: sin ella Atlas "
          "descuelga a todo el mundo a la primera")

    # `Reject()` corta la llamada en todos los dispositivos vinculados: el teléfono ni suena.
    # Usarlo en la rama que deja sonar rompe la comprobación.
    con_reject = {f for f, s in fuentes.items() if re.search(r"\bReject\s*\(", s)}
    anota("dejar sonar no es rechazar: `Reject(` no existe en el motor",
          not con_reject,
          "ni una llamada a `Reject(` en el paquete"
          if not con_reject else
          f"la hay en {', '.join(sorted(con_reject))}: eso le apaga el timbre "
          f"al propio Sharith, no solo a Atlas")

    # La llamada no se cuelga ni se termina: se agota sola mientras suena.
    mata = [p for p in (r"\bReject\s*\(", r"\bHangup\s*\(", r"\bTerminate",
                        r"\bfinishCall\s*\(", r"\.End\s*\(")
            if deja_sonar and re.search(p, deja_sonar)]
    anota("y el telefono sigue sonando: no se cuelga ni se termina",
          bool(deja_sonar) and not mata,
          "la rama solo avisa y retorna" if deja_sonar and not mata else
          f"la rama llama a {mata}: la llamada dejaria de sonar en el "
          f"telefono de Sharith")

    i_def = decision.find("default:")
    por_defecto = decision[i_def:] if i_def >= 0 else ""
    anota("la segunda de esa persona se descuelga en cuanto suene",
          "esLaSegundaLlamada(" in por_defecto
          and re.search(r"descuelga\s*=\s*(?!false)", por_defecto) is not None,
          "el caso del conocido saca `descuelga` de la marca anterior"
          if "esLaSegundaLlamada(" in por_defecto else
          "el caso por defecto (conocido) no mira ninguna marca: su segunda "
          "llamada se quedaria sonando igual que la primera")

    # Sin esperas antes de `c.Answer()`: solo arma el accept, que sale con el primer `mute_v2`. Una
    # espera llega tarde y la llamada queda muda.
    de_ida = _sin_cierres(cablear)
    i_answer = de_ida.find("c.Answer()")
    esperar = {"time.Sleep(": r"time\.Sleep\s*\(",
               "time.After(": r"time\.After\s*\(",
               "time.Tick(": r"time\.Tick\s*\(",
               "time.NewTimer(": r"time\.NewTimer\s*\(",
               "time.NewTicker(": r"time\.NewTicker\s*\(",
               ".Wait(": r"\.Wait\s*\(",
               "<- (recibir de un canal)": r"<-",
               "select {": r"select\s*\{"}
    esperas = [c for c, patron in esperar.items()
               if i_answer > 0 and re.search(patron, de_ida[:i_answer])]
    anota("y se descuelga sin esperar nada: el accept no admite demoras",
          i_answer > 0 and not esperas,
          "de la oferta al `c.Answer()` no hay una sola espera"
          if i_answer > 0 and not esperas else
          (f"antes del `c.Answer()` hay {', '.join(esperas)}: el `<accept>` llegaria "
           f"tarde al apreton de manos y Atlas se quedaria en la llamada, muda"
           if i_answer > 0 else
           "no encuentro el `c.Answer()` de `cablear`"))

    # La marca se gasta: `esLaSegundaLlamada` debe borrarla antes de `return true`. El `delete` del
    # barrido de caducadas no cuenta.
    segunda = _cuerpo_go(main_go, "func esLaSegundaLlamada(")
    mapas = set(re.findall(r"delete\(\s*(\w+)\s*,", segunda))
    registro = mapas.pop() if len(mapas) == 1 else ""
    m_barrido = (re.search(r"for\s[^\n{]*\brange\s+" + registro + r"\b[^\n{]*\{",
                           segunda) if registro else None)
    barrido = _bloque_go(segunda, m_barrido.start()) if m_barrido else ""
    abre = segunda.find("{", m_barrido.start()) + 1 if m_barrido else 0
    sin_barrido = (_en_blanco(segunda, abre, abre + len(barrido)) if barrido
                   else segunda)
    m_gasta = (re.search(r"delete\(\s*" + registro + r"\s*,", sin_barrido)
               if registro else None)
    i_true = sin_barrido.find("return true")
    gasta = m_gasta is not None and 0 <= m_gasta.start() < i_true
    anota("la marca se gasta al usarla, no se queda puesta",
          gasta,
          f"se borra de `{registro}` justo antes de decir que si" if gasta else
          ("`esLaSegundaLlamada` dice que si sin borrar la marca: a partir de "
           "ahi TODAS las de esa persona se descuelgan solas" if registro else
           "no encuentro `esLaSegundaLlamada` ni un solo `delete(` suyo sobre "
           "un unico registro: si se reescribio, hay que reescribir esto"))

    # La marca caduca: su plazo debe estar entre 10 min y 24 h. Menos no llega viva a la segunda
    # llamada; más no la relaciona con la siguiente.
    UN_DIA = 24 * 3600
    unidades = {"Nanosecond": 1e-9, "Microsecond": 1e-6, "Millisecond": 1e-3,
                "Second": 1, "Minute": 60, "Hour": 3600}
    plazos = {n: int(v) * unidades.get(u, 0) for n, v, u in re.findall(
        r"const\s+(\w+)\s*=\s*(\d+)\s*\*\s*time\.(\w+)", main_go)}
    usados = {n: s for n, s in plazos.items() if n in barrido}
    humano = bool(usados) and all(600 <= s <= UN_DIA for s in usados.values())
    caduca = humano and "delete(" in barrido
    cuanto = ", ".join(f"`{n}` = {s / 3600:.1f} h" for n, s in usados.items())
    anota("la marca caduca en un plazo de persona, no vive para siempre",
          caduca,
          f"el barrido de `{registro}` tira las de mas de {cuanto}" if caduca
          else ("nadie barre las marcas viejas: no hay un bucle sobre el "
                "registro, asi que las de los demas se quedan para siempre"
                if not barrido else
                ("el barrido esta pero no borra nada" if "delete(" not in barrido
                 else f"el plazo con el que barre no es de persona: "
                      f"{cuanto or 'no usa ninguna duracion declarada'} -- se "
                      f"pide entre 10 min y 24 h")))

    # En modo personal el caso `personal` no descuelga ni apunta llamadas pendientes, o al volver a
    # completo se descolgarían llamadas no contestadas.
    i_cp = decision.find("case personal:")
    siguiente = [x for x in (decision.find("case ", i_cp + 5),
                             decision.find("default:", i_cp)) if x > 0]
    caso_personal = decision[i_cp:min(siguiente)] if i_cp >= 0 and siguiente else ""
    limpio = (bool(caso_personal) and "descuelga" not in caso_personal
              and "esLaSegundaLlamada" not in caso_personal
              and bool(rama_personal) and "Answer(" not in rama_personal
              and rama_personal.rstrip().endswith("return"))
    anota("en modo personal ni se descuelga ni se apunta la marca",
          limpio,
          "el caso `personal` no toca `descuelga` ni la marca, y su rama "
          "retorna sin `Answer(`" if limpio else
          "el modo personal ya no es lo primero que se mira, o toca la marca: "
          "en personal Atlas no administra ese WhatsApp")

    # `c.OnEnd(` debe engancharse antes de la rama que deja sonar: si esa rama retorna antes, la
    # llamada queda puesta y la segunda se pierde.
    i_onend = cablear.find("c.OnEnd(")
    anota("se deja sonar despues de enganchar el final de la llamada",
          i_onend >= 0 and m_rama is not None and i_onend < m_rama.start(),
          "`c.OnEnd(` queda enganchado antes de la rama que deja sonar"
          if i_onend >= 0 and m_rama and i_onend < m_rama.start() else
          "la rama que deja sonar retorna antes del `c.OnEnd(`: `enCurso` se "
          "quedaria puesta y la SEGUNDA llamada se la comeria el guardia")

    # Los tests de Go de `meowcaller` que cubren la llamada viva deben existir: sin ellos el
    # paquete pasa igual.
    de_go = (sorted(f for f in os.listdir(MEOWCALLER) if f.endswith("_test.go"))
             if os.path.isdir(MEOWCALLER) else [])
    tests = "".join(io.open(os.path.join(MEOWCALLER, f), encoding="utf-8",
                            newline="").read() for f in de_go)
    sin_test = [x for x in TESTS_DE_LA_LLAMADA_VIVA if f"func {x}(" not in tests]
    anota("y el motor trae los tests que cazan la llamada huerfana",
          bool(de_go) and not sin_test,
          f"`meowcaller` declara los {len(TESTS_DE_LA_LLAMADA_VIVA)} tests y "
          f"`todos.py` los corre" if de_go and not sin_test else
          f"ya no esta(n) {', '.join(sin_test) or 'ningun _test.go'}: es el "
          f"unico sitio donde se prueba que una oferta repetida no pise la "
          f"llamada viva, y sin ellos `go test` sale verde igual")

    # Contrato Go-Python: los campos que Python lee del `entra` deben salir de `avisoDeEntrante` en
    # el fuente de Go.
    campos_go = _campos_del_entra(main_go)
    metodos_py, rama_py = _router_por_dentro()
    campos_py = _campos_que_lee_python(metodos_py, rama_py)
    if not (campos_go and rama_py):
        # Si no se puede leer el contrato, se anota un único fallo y se detiene la comprobación.
        anota("el banco sabe leer el contrato del `entra`", False,
              "no encuentro el mapa de `avisoDeEntrante` o la rama `entra` de "
              "`_ev_call_engine`: si se reescribieron, hay que reescribir esto")
        return filas

    # Python no pregunta por campos que el motor no manda; un campo extra del motor no rompe nada.
    # El `entra` completo cuenta, no solo la rama.
    huerfanos = sorted(c for c in campos_py if c not in campos_go)
    anota("Python no pregunta por ningun campo que el motor no mande",
          not huerfanos,
          f"los {len(campos_py)} campos que lee el router los manda "
          f"`avisoDeEntrante`: {', '.join(sorted(campos_py))}"
          if not huerfanos else
          " · ".join(f"`{c}` se lee en `{campos_py[c]}` y no lo manda NADIE"
                     for c in huerfanos)
          + f" -- el `entra` trae: {', '.join(sorted(campos_go))}")

    # Importa el significado: `contesta` y `dejar_sonar` son opuestos. Se sigue `Answer()` por el
    # campo del `entra` hasta el `if` de Python.
    guardado = _lo_que_guarda_la_llamada(cablear)
    m_guarda = re.search(r"if\s+entrante\s*&&\s*!\s*(\w+)\s*\{", cablear)
    var_del_answer = m_guarda.group(1) if m_guarda else ""
    campo_que_decide = ""
    for campo, valor in campos_go.items():
        de_la_llamada = valor.strip()[2:] if valor.strip().startswith("l.") else ""
        if de_la_llamada and guardado.get(de_la_llamada) == var_del_answer:
            campo_que_decide = campo
    decide_py = _el_if_que_descuelga(rama_py)
    campo_py, si_falta = _lo_que_pregunta(decide_py)
    monta_en_el_no = decide_py is not None and any(
        "_preparar_llamada_de" in ast.dump(x) for x in decide_py.orelse)
    cuadran = (bool(campo_que_decide) and campo_py == campo_que_decide
               and not monta_en_el_no)
    anota("y significan lo mismo: ese campo en true = Atlas descuelga",
          cuadran,
          f"en Go `{campo_que_decide}` sale de `{var_del_answer}`, la que deja "
          f"pasar el `c.Answer()`; en Python ese mismo campo en true monta la "
          f"llamada y en false se deja sonar" if cuadran else
          f"Go manda la decision en `{campo_que_decide or '???'}` (de "
          f"`{var_del_answer or '???'}`) y Python descuelga segun "
          f"`{campo_py or '???'}`"
          + (", y la Atendedora se monta en la rama del NO" if monta_en_el_no
             else ""))

    # Un motor más viejo puede no mandar las banderas nuevas. Si falta una, debe
    # significar contestar a la primera.
    try:
        from modulos.whatsapp.router import _bandera
        pelado = _bandera({}, campo_py, si_falta=si_falta) is True
        puesta = _bandera({campo_py: True}, campo_py, si_falta=si_falta) is True
        apagada = _bandera({campo_py: False}, campo_py, si_falta=si_falta) is False
        anota("un motor viejo sigue contestando a la primera",
              bool(campo_py) and pelado and puesta and apagada,
              f"`entra` sin `{campo_py}` -> {'contesta' if pelado else 'DEJA SONAR'}"
              f" · con `{campo_py}` en true -> "
              f"{'contesta' if puesta else 'DEJA SONAR'}"
              f" · en false -> {'deja sonar' if apagada else 'CONTESTA IGUAL'}"
              if campo_py else
              "el `if` que descuelga ya no cuelga de un `_bandera(m, \"...\")`: "
              "sin saber de que campo cuelga no puedo probar el motor viejo")
    except Exception as e:
        anota("un motor viejo sigue contestando a la primera", False,
              f"no pude preguntarle a `router._bandera`: {e!r}")

    # El segundo emisor (`avisarDelEstado`) manda el mismo `entra` que el primero,
    # no un mapa propio.
    segundo = fuentes.get(SEGUNDO_EMISOR, "")
    veces = main_go.count('"entra"')
    a_mano = sorted(f for f, s in fuentes.items()
                    if f != "main.go" and ('"entra"' in s
                                           or "nombreSegunModo(" in s))
    una_redaccion = (veces == 1 and not a_mano
                     and "avisoDeEntrante()" in segundo)
    anota("el aviso de una entrante se escribe en un solo sitio",
          una_redaccion,
          f"`{SEGUNDO_EMISOR}` copia `avisoDeEntrante()`, el unico sitio donde "
          f"se nombra ese mensaje" if una_redaccion else
          (f"`{SEGUNDO_EMISOR}` ya no llama a `avisoDeEntrante()`: si arma el "
           f"mapa por su cuenta, volvera a descuadrarse"
           if "avisoDeEntrante()" not in segundo else
           f"el mensaje se nombra {veces} vez(ces) en main.go y ademas en "
           f"{', '.join(a_mano) or 'ningun sitio mas'}"))

    # La cabecera de `cabeza.go` es el único contrato escrito y debe listar los
    # campos que se mandan. `t` no es un dato: es el nombre del mensaje.
    escritos = _campos_del_contrato(crudos.get(CONTRATO_ESCRITO, ""))
    deberian = set(campos_go) - {"t"}
    sin_papel = sorted(deberian - escritos)
    de_papel = sorted(escritos - deberian)
    al_dia = bool(escritos) and not sin_papel and not de_papel
    anota("el contrato escrito dice exactamente los campos que se mandan",
          al_dia,
          f"los {len(escritos)} campos del `entra` estan explicados en "
          f"`{CONTRATO_ESCRITO}`" if al_dia else
          (f"la cabecera de `{CONTRATO_ESCRITO}` no menciona {sin_papel}"
           if sin_papel else "") +
          (f"; y explica {de_papel}, que ya no se manda" if de_papel else "")
          or f"no encuentro la tabla de campos en `{CONTRATO_ESCRITO}`")

    # Al dejar sonar no se monta la Atendedora, porque no llegará ningún audio.
    # Aun así la rama tiene que avisar al usuario de la llamada perdida.
    del_no = decide_py.orelse if decide_py is not None else []
    susurra = _donde_se_llama(del_no, "_avisar_que_esta_sonando")
    apunta = _donde_se_llama(del_no, "dejamos_sonar")
    anota("cuando se deja sonar no se monta la Atendedora, se avisa",
          not monta_en_el_no and sum(susurra) > 0,
          "la rama que deja sonar susurra y no monta nada"
          if not monta_en_el_no and sum(susurra) else
          ("la rama que deja sonar monta la Atendedora igual" if monta_en_el_no
           else "la rama que deja sonar no llama a `_avisar_que_esta_sonando`: "
                "a Sharith no le llegaria nada"))

    # La rama que deja sonar marca la llamada en el registro de perdidas. Sin esa
    # marca, Atlas la devuelve sola al minuto.
    anota("y apunta la marca, o esa llamada se la devuelve Atlas al minuto",
          sum(apunta) > 0,
          "la rama que deja sonar se lo dice al registro de perdidas"
          if sum(apunta) else
          "la rama que deja sonar no llama a `dejamos_sonar`: esa perdida "
          "llegara a `perdidas.anotar` sin nada que la distinga de una "
          "cualquiera, y se devuelve sola")

    # Cada una de las dos llamadas del aviso va bajo su propio try/except: un fallo
    # del aviso no debe tirar la llamada de la que avisa.
    sueltas = [n for n, (al_aire, _) in (("`dejamos_sonar`", apunta),
                                         ("`_avisar_que_esta_sonando`", susurra))
               if al_aire]
    bajo_try = not sueltas and (apunta[1] + susurra[1]) > 0
    anota("y un fallo del aviso no se lleva por delante la llamada",
          bajo_try,
          "la marca y el susurro van dentro de un `try/except`"
          if bajo_try else
          (f"{' y '.join(sueltas)} corre(n) fuera del `try`: lo que salte ahi "
           f"sube por `_ev_call_engine` y tira la llamada entera" if sueltas
           else "en esa rama ya no queda ni marca ni susurro que proteger"))

    # _llamada_del_motor indica que el motor tiene esta llamada descolgada. Un timbre
    # que se deja sonar no debe marcarla.
    ok_timbre, detalle_timbre = _el_timbre_no_pisa_la_llamada_viva()
    anota("y el timbre que se deja sonar no pisa la llamada que Atlas atiende",
          ok_timbre, detalle_timbre)

    # El aviso no promete coger la llamada: Atlas no la coge por su cuenta. Las frases se buscan
    # con los literales ya unidos.
    susurro = metodos_py.get("_avisar_que_esta_sonando")
    textos = _textos_de(susurro) if susurro else []
    promesas = [s for s in textos if _promete_algo(s)]
    bajos = [t.lower() for t in textos]
    no_sola = any("no voy a coger esta por mi cuenta" in t for t in bajos)
    no_ofrece = any("no le ofrezcas" in t for t in bajos)
    se_niega = [t for t in bajos if "ya no la puedo coger" in t]
    ensena = [t for t in bajos if "te pide que la cojas" in t or "la puedes coger" in t]
    bien_17 = (bool(textos) and not promesas and no_sola and no_ofrece
               and not se_niega and not ensena)
    anota("el aviso no promete que la coge sola, ni se lo ofrece ni le ensena a pedirlo",
          bien_17,
          f"{len(textos)} textos del susurro: no la coge por su cuenta y no se lo ofrece"
          if bien_17 else
          (f"se lo ofrece en el aviso: {promesas[0][:80]}" if promesas
           else "no encuentro `_avisar_que_esta_sonando` en el router" if not textos
           else "vuelve a decir que no la puede coger (\"ya no la puedo coger\")"
           if se_niega
           else f"le explica al redactor como pedirla: {ensena[0][:80]}" if ensena
           else "no dice que esta no la coge por su cuenta" if not no_sola
           else "no le prohibe al redactor ofrecerla"))

    # La guarda de `avisar_llamadas()` va antes de leer el mensaje. En personal, el aviso no
    # promete coger la siguiente llamada.
    corta_si_apagado = vuelve_en_personal = False
    for s in (susurro.body if susurro else []):
        if isinstance(s, ast.If) and "personal" in ast.unparse(s.test) \
                and any(isinstance(x, ast.Return) for x in s.body):
            vuelve_en_personal = True
        if (isinstance(s, ast.If) and "avisar_llamadas()" in ast.unparse(s.test)
                and any(isinstance(x, ast.Return) for x in s.body)):
            corta_si_apagado = True
            break
    dice_personal = any("modo personal" in t for t in textos)
    anota("en modo personal tambien se avisa, salvo con avisar_llamadas apagado",
          corta_si_apagado and not vuelve_en_personal and dice_personal,
          "el susurro solo corta por el interruptor y en personal no promete la siguiente"
          if corta_si_apagado and not vuelve_en_personal and dice_personal else
          ("el susurro vuelve a cortar en personal" if vuelve_en_personal else
           "falta la guarda de `avisar_llamadas()` antes de leer el mensaje" if not corta_si_apagado else
           "en personal el aviso no dice que Atlas no coge llamadas"))

    # `contestarLaQueSuena` busca la llamada por `callId`, no con `laDeAhora()`: pueden sonar
    # varias. Si descolgar falla, la llamada sigue sonando.
    coger = _cuerpo_go(main_go, "func contestarLaQueSuena(")
    buscar = _cuerpo_go(main_go, "func laLlamadaDe(")
    responde = _cuerpo_go(main_go, "func avisarNoContestada(")
    por_id = ("laLlamadaDe(callId)" in coger and "laDeAhora()" not in coger
              and re.search(r"\.c\.ID\(\)\s*==\s*callId", buscar) is not None)
    la_mata = [p for p in (r"\bReject\s*\(", r"\bHangup\s*\(", r"\bTerminate",
                           r"\bfinishCall\s*\(", r"\.End\s*\(")
               if re.search(p, coger)]
    lineas = [x.strip() for x in coger.split("\n") if x.strip()]
    mudas = [lineas[i - 1] for i, x in enumerate(lineas)
             if x == "return" and (i == 0 or not (
                 "avisarNoContestada(" in lineas[i - 1]
                 or '"contestada"' in lineas[i - 1]))]
    contesta_bien = '"no_contestada"' in responde and re.search(
        r'"t":\s*"contestada"[^}\n]*"tarde":\s*true', coger) is not None
    bien = (bool(coger) and por_id and not la_mata and not mudas
            and contesta_bien and "Answer()" in coger)
    anota("cogerla tarde: por su callId, sin colgar a nadie y contestando siempre",
          bien,
          "`contestarLaQueSuena` busca por `callId`, no termina la llamada, y "
          "cada salida manda `no_contestada` o `contestada` con `tarde`" if bien else
          ("no encuentro `func contestarLaQueSuena(` en main.go" if not coger
           else "no busca la llamada por su `callId` con `laLlamadaDe`" if not por_id
           else f"termina la llamada ({la_mata}): le apagaria el timbre al dueno"
           if la_mata
           else f"hay un `return` sin respuesta a la cabeza (tras «{mudas[0][:60]}»)"
           if mudas
           else "no manda `no_contestada`, o su `contestada` no lleva `tarde`"
           if not contesta_bien else "no descuelga con `Answer()`"))

    return filas


def elegir_chat():
    if len(sys.argv) > 1 and sys.argv[1]:
        return sys.argv[1]
    for cid in (almacen.chats() or {}):
        if len(almacen.historial(cid) or []) >= 2:
            return cid
    return ""


async def main():
    print("=" * 64)
    print("  [0] QUIEN DESCUELGA Y QUIEN NO")
    print("=" * 64)
    filas = quien_descuelga()
    for que, ok, detalle in filas:
        print(f"  {'OK ' if ok else 'MAL'}  {que}\n         {detalle}")

    print("\n" + "=" * 64)
    chat_id = elegir_chat()
    nombre = almacen.nombre_de(chat_id) or "un contacto"
    print(f"  CONTACTO: {nombre}  ({chat_id or 'sin chat previo'})")
    print("=" * 64)

    cabeza = llamadas.CabezaDeLlamada(chat_id, nombre)

    # Desactiva la constancia en el historial: una prueba no debe añadir
    # conversaciones falsas al chat del contacto.
    cabeza._dejar_constancia = lambda dijo, contesto: None

    cuantos = cabeza.cargar_historial()
    print("\n[1] HISTORIAL EN EL CONTEXTO DE LA LLAMADA")
    print(f"    turnos cargados: {cuantos}")
    if cuantos:
        for t in cabeza.turnos[-3:]:
            # Los turnos son dicts de la API (`role`/`content`), no objetos con `.parts`.
            if isinstance(t, dict):
                papel, txt = t.get("role", "?"), str(t.get("content", ""))
            else:
                partes = getattr(t, "parts", [])
                papel = getattr(t, "role", "?")
                txt = getattr(partes[0], "text", "") if partes else ""
            print(f"      [{papel:9}] {txt[:70].strip()}")
    print(f"    -> {'OK' if cuantos else 'SIN historial (contacto nuevo: es correcto)'}")

    print("\n[2] PRECOCINADO DE LA VOZ (lo que hace el saludo instantaneo)")
    tarda = await cabeza.preparar()
    # El número se toma de la lista de frases, no se escribe a mano.
    print(f"    sintetizadas {len(llamadas.FRASES_FIJAS)} frases fijas"
          f" en {tarda:.1f}s")
    faltan = getattr(cabeza, "sin_precocinar", [])
    print(f"    sin precocinar: {faltan or 'ninguna'}")
    saludo = cabeza.saludo_pcm(False)
    print(f"    saludo entrante: '{cabeza.saludo}' -> {len(saludo)} bytes"
          f" ({len(saludo)/2/FRECUENCIA:.1f}s de audio)")
    print(f"    -> {'OK' if saludo else 'FALLA: el saludo NO esta listo'}")

    dicho = []

    at = Atendedora()
    at.cerebro = cabeza
    at.saliente = False

    async def buzon(mensaje):
        if mensaje.get("t") == "decir":
            import base64
            pcm = base64.b64decode(mensaje["pcm"])
            dicho.append((time.perf_counter(), len(pcm)))
    at.enviar_al_motor = buzon

    print("\n[3] LA LLAMADA, EVENTO A EVENTO (como la manda el motor)")
    guion = [
        {"t": "entra", "callId": "PRUEBA", "de": chat_id, "nombre": nombre},
        {"t": "relays", "cuantos": 2},
        {"t": "contestada", "callId": "PRUEBA", "argumentos": 2},
        {"t": "linea_abierta", "saliente": False},
    ]
    for ev in guion:
        print(f"    -> {ev['t']}")
        await at.atender_mensaje(ev)

    t_descuelgue = time.perf_counter()
    for _ in range(100):                 # hasta 5 s esperando el saludo
        if dicho:
            break
        await asyncio.sleep(0.05)

    if dicho:
        demora = dicho[0][0] - t_descuelgue
        print(f"\n    SALUDO: salio a los {demora*1000:.0f} ms de abrir la linea"
              f" ({dicho[0][1]} bytes)")
        print(f"    -> {'OK, instantaneo' if demora < 0.5 else 'LENTO: se sintetizo en vivo'}")
    else:
        print("\n    -> FALLA: Atlas no dijo NADA al descolgar.")

    print("\n[4] TURNO DE VOZ: le 'hablan' y tiene que contestar")
    antes = len(dicho)
    t1 = time.perf_counter()
    await at.contestar_a_lo_oido("Hola, ¿me escuchas?")
    nuevos = dicho[antes:]
    total = sum(n for _, n in nuevos)
    print(f"    respondio con {total} bytes ({total/2/FRECUENCIA:.1f}s de voz)"
          f" en {time.perf_counter()-t1:.1f}s")
    print(f"    -> {'OK' if total else 'FALLA: no contesto nada'}")

    filas.append(("el saludo esta listo antes de descolgar", bool(saludo),
                  f"{len(saludo)} bytes precocinados"))
    filas.append(("y sale en cuanto se abre la linea", bool(dicho),
                  f"{len(dicho)} envio(s) al motor"))
    filas.append(("lo que oye se convierte en turno y contesta", bool(total),
                  f"{total} bytes de respuesta"))

    print("\n" + "=" * 64)
    mal = sum(1 for _, ok, _ in filas if not ok)
    for que, ok, detalle in filas:
        if not ok:
            print(f"  MAL  {que}\n         FALLA: {detalle}")
    print("  RESULTADO:", "TODO EL CAMINO FUNCIONA" if not mal
          else "HAY UN ESLABON ROTO")
    print("=" * 64)
    print(f"  {len(filas) - mal}/{len(filas)} bien")
    return 1 if mal else 0


sys.exit(asyncio.run(main()))
