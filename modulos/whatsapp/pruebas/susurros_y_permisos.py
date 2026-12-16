# -*- coding: utf-8 -*-
"""Banco del traspaso entre Atlas y sus agentes de fondo.

Solo el bucle conversacional lee gui.input_queue.
"""
from __future__ import annotations

import ast
import asyncio
import contextlib
import inspect
import io
import os
import sys
import textwrap

AQUI = os.path.dirname(os.path.abspath(__file__))
RAIZ = os.path.dirname(os.path.dirname(os.path.dirname(AQUI)))
if RAIZ not in sys.path:
    sys.path.insert(0, RAIZ)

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


def _lee_la_cola(funcion) -> bool:
    """Indica si la función llama a `input_queue.get(...)`. Analiza el AST: un grep daría positivos
    en comentarios y cadenas.
    """
    arbol = ast.parse(textwrap.dedent(inspect.getsource(funcion)))
    for nodo in ast.walk(arbol):
        if not isinstance(nodo, ast.Call):
            continue
        f = nodo.func
        if not isinstance(f, ast.Attribute) or f.attr not in ("get", "get_nowait"):
            continue
        duenyo = f.value
        if isinstance(duenyo, ast.Attribute) and duenyo.attr == "input_queue":
            return True
        if isinstance(duenyo, ast.Name) and duenyo.id == "input_queue":
            return True
    return False


# Un solo lector de la cola de entrada

def caso_un_solo_lector():
    print("\n1) QUIEN LEE LA COLA DE ENTRADA")
    print("   Dos lectores = el mensaje se lo queda el que llegue primero.")
    from os_agent.orchestrator import OSDeveloperOrchestrator as OS

    comprobar("el permiso del Agente OS ya no lee la cola",
              not _lee_la_cola(OS.ask_user_permission),
              "aqui es donde se perdio el 'adelante procede'")
    comprobar("la pregunta del Agente OS tampoco",
              not _lee_la_cola(OS.ask_question))

    # El bucle conversacional sí debe leer la cola: es el único que lo hace.
    from core.conversational_loop import ConversationalLoop as CL
    comprobar("el bucle conversacional SI la lee (es el unico que debe)",
              _lee_la_cola(CL.run),
              "si esto sale en rojo, nadie lee la cola y Atlas se queda muda")


# La pregunta con filtro

def caso_pregunta_con_filtro():
    print("\n2) LA PREGUNTA QUE SOLO ACEPTA LO SUYO")
    from core.tareas import GestorDeTareas
    from os_agent.orchestrator import _suena_a_permiso

    async def prueba():
        g = GestorDeTareas()
        espera = asyncio.ensure_future(
            g.preguntar_al_usuario("¿autorizo?", sirve=_suena_a_permiso))
        await asyncio.sleep(0)

        # Una frase que no es respuesta de permiso no la consume la pregunta.
        tomado = g.entregar_respuesta("¿que hora es?")
        p = [("una pregunta cualquiera NO se la queda el permiso",
              tomado is False, "sigue su camino a la conversacion")]
        p.append(("y la pregunta sigue en pie esperando",
                  g.hay_pregunta_esperando() is True))

        # Una respuesta de permiso sí la consume la pregunta pendiente.
        tomado2 = g.entregar_respuesta("adelaante procede")
        await asyncio.sleep(0)
        p.append(("'adelaante procede' SI se lo lleva la mision",
                  tomado2 is True, "el caso exacto que fallo"))
        p.append(("y llega tal cual", espera.done() and espera.result() == "adelaante procede",
                  repr(espera.result() if espera.done() else None)))
        return p

    for nombre, ok, *det in asyncio.run(prueba()):
        comprobar(nombre, ok, det[0] if det else "")


# A quién llega el susurro

def caso_susurro_a_los_dos():
    print("\n3) EL SUSURRO LLEGA A LOS QUE SABEN ESCUCHARLO")
    from core.conversational_loop import ConversationalLoop as CL

    # Se analiza el fichero entero, no un método concreto: atarse al nombre de una función
    # rompería el banco al moverla.
    fuente = io.open(os.path.join(RAIZ, "core", "conversational_loop.py"),
                     encoding="utf-8").read()
    arbol = ast.parse(fuente)
    carriles = set()
    por_variable = False
    for nodo in ast.walk(arbol):
        if isinstance(nodo, ast.Call) and isinstance(nodo.func, ast.Attribute) \
                and nodo.func.attr == "susurrar":
            for arg in nodo.args:
                if isinstance(arg, ast.Constant):
                    carriles.add(arg.value)
                elif isinstance(arg, ast.Name):
                    por_variable = True
    if por_variable:
        for nodo in ast.walk(arbol):
            if not isinstance(nodo, ast.For) or not isinstance(nodo.iter, ast.Tuple):
                continue
            dentro = any(isinstance(n, ast.Call) and isinstance(n.func, ast.Attribute)
                         and n.func.attr == "susurrar"
                         for n in ast.walk(nodo))
            if dentro:
                for e in nodo.iter.elts:
                    if isinstance(e, ast.Constant):
                        carriles.add(e.value)

    comprobar("se le susurra al Agente OS", "os_agent" in carriles, str(sorted(carriles)))
    comprobar("y a la navegacion grafica", "navegacion_grafica" in carriles,
              "con el navegador abierto, 'mira en otra pagina' sirve AHORA")
    comprobar("a la busqueda por API no (es una sola llamada, sin turnos)",
              "busqueda_api" not in carriles)

    # Navegación debe aceptar el canal de susurros (`obtener_susurros`).
    from core.orchestrator import NavigationOrchestrator as NO
    firma = inspect.signature(NO.run_navigation_mode).parameters
    comprobar("navegacion acepta el canal de susurros",
              "obtener_susurros" in firma, str(list(firma)[-3:]))
    cuerpo = inspect.getsource(NO.run_navigation_mode)
    comprobar("y lo vacia en cada turno", "obtener_susurros()" in cuerpo)
    comprobar("metiendolo DELANTE del volcado del DOM",
              "EL USUARIO TE DICE" in cuerpo,
              "detras se lee como un detalle mas")


# El filtro y el intérprete usan las mismas palabras

def caso_sin_dos_listas():
    print("\n4) UNA SOLA LISTA DE PALABRAS")
    from os_agent import orchestrator as og

    todas = set(og.PALABRAS_DE_SIEMPRE) | set(og.PALABRAS_DE_SI) | set(og.PALABRAS_DE_NO)
    comprobar("el filtro conoce todo lo que el interprete entiende",
              todas <= set(og.PALABRAS_DE_PERMISO),
              f"faltarian: {sorted(todas - set(og.PALABRAS_DE_PERMISO))}")

    # Frases de permiso reales y variantes.
    for frase, esperado in (
        ("adelaante procede", True),
        ("si", True),
        ("sí", True),  # con tilde: se normaliza como el resto
        ("no", True),              # denegar tambien es contestar
        ("dale", True),
        ("siempre", True),
        ("¿que hora es?", False),
        ("como vas", False),
        ("listo me avisas", False),
        ("preguntale como va", False),
    ):
        comprobar(f"{'contesta' if esperado else 'NO contesta'}: {frase!r}",
                  og._suena_a_permiso(frase) is esperado)

    # Las frases hechas, como «autoriza todo», deben estar en las listas de palabras:
    # si no, el filtro no las reconoce.
    for frase, esperado in (
        ("autoriza todo", True),
        ("de ahora en adelante", True),
        ("ni de broma", True),
        ("de acuerdo", True),
        ("no te he entendido nada", True),   # lleva un "no": es contestar
        ("te dejo el enlace de la reunion", False),
        ("espera y te digo", False),         # la "y" suelta no es un "si"
    ):
        comprobar(f"{'contesta' if esperado else 'NO contesta'}: {frase!r}",
                  og._suena_a_permiso(frase) is esperado)

    # El intérprete debe usar las mismas constantes, no una copia de las listas.
    cuerpo = inspect.getsource(og._leer_respuesta_de_permiso)
    comprobar("el interprete usa las constantes, no una copia suya",
              "PALABRAS_DE_SI" in cuerpo and "PALABRAS_DE_NO" in cuerpo,
              "dos listas es una que se queda atras")
    pide = inspect.getsource(og.OSDeveloperOrchestrator.ask_user_permission)
    comprobar("y quien pregunta no se trae su propia lectura",
              "_leer_respuesta_de_permiso(" in pide
              and "is_always" not in pide and "always_words" not in pide,
              "la lectura vive en un sitio, pegada a las palabras que usa")


# Una negativa nunca autoriza

def caso_la_negacion_va_primero():
    print("\n5) LA NEGACION SE LEE PRIMERO")
    print("   'no, siempre no' llevaba 'siempre' dentro: devolvia 'auto'.")
    from os_agent import orchestrator as og

    for frase, esperado in (
        # Las frases con una negación y «siempre» deben denegar, nunca conceder «auto».
        ("no, siempre no", "deny"),
        ("siempre que no sea destructivo", "deny"),
        ("nunca autorices siempre", "deny"),
        ("no, ahora no; luego siempre", "deny"),
        ("para nada, siempre pregunta", "deny"),
        # Negativas habituales.
        ("no", "deny"),
        ("no lo hagas", "deny"),
        ("nunca", "deny"),
        ("ni de broma", "deny"),
        ("cancelar", "deny"),
        # Un sí puntual: concede solo esta vez, nunca «auto».
        ("si pero solo esta vez", "allow"),
        ("sí", "allow"),
        ("dale", "allow"),
        ("si claro", "allow"),
        ("adelaante procede", "allow"),  # variante con error de tecleo
        ("ok", "allow"),
        ("vale, de acuerdo", "allow"),
        # Las frases de «sí a todo» deben seguir concediendo «auto».
        ("siempre", "auto"),
        ("de ahora en adelante", "auto"),
        ("autoriza todo", "auto"),
        ("hazlo siempre sin preguntarme", "auto"),
        # Lo que no dice ni si ni no no autoriza nada.
        ("espera y te digo", "confuso"),
        ("como vas", "confuso"),
        ("", "confuso"),
    ):
        dio = og._leer_respuesta_de_permiso(frase)
        comprobar(f"{frase!r} -> {esperado}", dio == esperado, f"dio {dio!r}")

    # Las letras sueltas son atajos: valen solo si son toda la respuesta.
    # Dentro de una frase, «y», «s» y «n» no cuentan.
    for frase, esperado in (("a", "auto"), ("s", "allow"), ("y", "allow"),
                            ("n", "deny"), ("  S  ", "allow")):
        dio = og._leer_respuesta_de_permiso(frase)
        comprobar(f"atajo {frase!r} -> {esperado}", dio == esperado, f"dio {dio!r}")


# Lo mismo, pasando por ask_user_permission

def caso_el_permiso_de_punta_a_punta():
    print("\n6) Y POR ask_user_permission ENTERA")
    import types
    from os_agent.orchestrator import OSDeveloperOrchestrator as OS

    # Se sustituye win32com para que la prueba no hable por los altavoces.
    guardado = {k: sys.modules.get(k) for k in ("win32com", "win32com.client")}
    falso = types.ModuleType("win32com")
    falso.client = types.ModuleType("win32com.client")
    falso.client.Dispatch = lambda *a, **k: (_ for _ in ()).throw(RuntimeError("sin voz"))
    sys.modules["win32com"] = falso
    sys.modules["win32com.client"] = falso.client

    class BuzonDeMentira:
        def __init__(self, respuesta):
            self.respuesta = respuesta
            self.paso_el_filtro = None

        async def preguntar_al_usuario(self, pregunta, sirve=None):
            self.paso_el_filtro = sirve is None or bool(sirve(self.respuesta))
            return self.respuesta

    def veredicto(respuesta):
        o = object.__new__(OS)
        o.controller = types.SimpleNamespace(gui=None, loop=None)
        o.headless = False  # con interfaz: en headless la pregunta se aparca
        o._buzon = BuzonDeMentira(respuesta)
        with contextlib.redirect_stdout(io.StringIO()):
            dado = asyncio.run(o.ask_user_permission(
                "Ejecutar comando en consola: rm -rf datos"))
        return dado, o._buzon.paso_el_filtro

    try:
        for frase, esperado in (("no, siempre no", "deny"),
                                ("siempre que no sea destructivo", "deny"),
                                ("siempre", "auto"),
                                ("autoriza todo", "auto"),
                                ("dale", "allow")):
            dado, llego = veredicto(frase)
            comprobar(f"{frase!r} acaba en {esperado!r}", dado == esperado, f"dio {dado!r}")
            comprobar(f"   y la respuesta llega a la mision: {frase!r}", llego is True,
                      "si el filtro no la deja pasar, la mision espera a nadie")
    finally:
        for k, v in guardado.items():
            if v is None:
                sys.modules.pop(k, None)
            else:
                sys.modules[k] = v


def caso_modo_en_caliente_a_todos():
    print("\n7) EL MODO EN CALIENTE LLEGA A TODAS LAS MISIONES")
    print("   Cambiar a Automático a mitad tiene que llegar también a otro equipo.")
    from core.conversational_loop import ConversationalLoop as CL
    from os_agent.permissions import PermissionPolicy, PermissionMode

    class _Orq:
        def __init__(self):
            self.permissions = PermissionPolicy(PermissionMode.MANUAL)
            self.permission_mode_pinned = False

    def _loop(principal, equipos):
        loop = CL.__new__(CL)
        loop.os_orchestrator = principal
        loop._orquestadores_por_equipo = equipos
        loop._emit_permission_mode = lambda *a, **k: None
        return loop

    # Comprueba que /mode auto deja en AUTO y fijados la principal y la del otro equipo.
    principal, equipo = _Orq(), _Orq()
    loop = _loop(principal, {"node_x": equipo})
    with contextlib.redirect_stdout(io.StringIO()):
        loop.handle_cmd_mode("auto")
    comprobar("la misión de OTRO equipo también pasa a Automático en caliente",
              equipo.permissions.mode is PermissionMode.AUTO and equipo.permission_mode_pinned,
              f"equipo quedó en {equipo.permissions.mode.value}, fijado={equipo.permission_mode_pinned}")
    comprobar("y la principal igual",
              principal.permissions.mode is PermissionMode.AUTO and principal.permission_mode_pinned)

    # Comprueba que «automático» activa el modo AUTO y no hace un reset.
    for palabra in ("automatico", "automático", "Automatico"):
        principal, equipo = _Orq(), _Orq()
        loop = _loop(principal, {"node_x": equipo})
        with contextlib.redirect_stdout(io.StringIO()):
            loop.handle_cmd_mode(palabra)
        comprobar(f"/mode {palabra} pone AUTO (no libera los permisos)",
                  principal.permissions.mode is PermissionMode.AUTO and principal.permission_mode_pinned
                  and equipo.permissions.mode is PermissionMode.AUTO and equipo.permission_mode_pinned,
                  f"quedó {principal.permissions.mode.value}, fijado={principal.permission_mode_pinned}")

    # Reset libera a todos.
    principal, equipo = _Orq(), _Orq()
    principal.permission_mode_pinned = equipo.permission_mode_pinned = True
    loop = _loop(principal, {"node_x": equipo})
    with contextlib.redirect_stdout(io.StringIO()):
        loop.handle_cmd_mode("reset")
    comprobar("/mode reset libera los permisos en todos los equipos",
              not principal.permission_mode_pinned and not equipo.permission_mode_pinned)


def main() -> int:
    print("=" * 70)
    print("EL TRASPASO ENTRE ATLAS Y SUS AGENTES DE FONDO")
    print("=" * 70)
    caso_un_solo_lector()
    caso_pregunta_con_filtro()
    caso_susurro_a_los_dos()
    caso_sin_dos_listas()
    caso_la_negacion_va_primero()
    caso_el_permiso_de_punta_a_punta()
    caso_modo_en_caliente_a_todos()
    print()
    print("=" * 70)
    if mal:
        print(f"  {mal} MAL de {bien + mal}")
        return 1
    print(f"  todo bien ({bien} comprobaciones)")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
