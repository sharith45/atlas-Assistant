# -*- coding: utf-8 -*-
"""Banco de las llamadas perdidas: cuándo se devuelven y cuándo no.

Sin filtro, las pérdidas reentregadas al conectar llamarían a media agenda.
"""
import asyncio
import os
import sys
import time

RAIZ = os.path.dirname(os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__)))))
sys.path.insert(0, RAIZ)

# Redirige los chats a una carpeta temporal: `Perdidas.anotar()` escribe en la libreta real.
import shutil                                                # noqa: E402
import tempfile                                              # noqa: E402

from modulos.whatsapp import rutas                            # noqa: E402

_temporal = tempfile.mkdtemp(prefix="atlas_wa_perdidas_")
_mensajes = os.path.join(_temporal, "chats")
os.makedirs(_mensajes, exist_ok=True)
rutas.almacen_dir = lambda: _temporal
rutas.mensajes_dir = lambda: _mensajes

# Aísla la configuración: `configuracion.modo()` lee de `datos_dir()`.
# El modo se fija aquí para no depender del configuracion.json de la máquina.
rutas.datos_dir = lambda: _temporal

from modulos.whatsapp import almacen                          # noqa: E402
from modulos.whatsapp import configuracion                    # noqa: E402
from modulos.whatsapp import perdidas as P                   # noqa: E402

configuracion.poner_modo("completo")

# Fuerza la devolución con `ATLAS_DEVOLVER_PERDIDAS=1`: el entorno gana sobre el .env.
# Con «0», `anotar()` frena todo y la prueba no comprueba nada.
os.environ["ATLAS_DEVOLVER_PERDIDAS"] = "1"


class PuenteFalso:
    def __init__(self):
        self.escritos = []

    async def send_text(self, chat, texto):
        self.escritos.append((chat, texto))
        return True


class RouterFalso:
    def __init__(self, se_puede_llamar=True):
        self.puente = PuenteFalso()
        self.llamados = []
        self.se_puede_llamar = se_puede_llamar

    def llamar_a(self, chat):
        self.llamados.append(chat)
        return self.se_puede_llamar


# Un contador, no el reloj: en Windows `time.time_ns()` puede repetir valores.
# Si se repiten, las pérdidas del tope se frenarían como duplicadas.
_SIGUIENTE_ID = 0


def perdida(de="573001112233@s.whatsapp.net", motivo="timeout",
            hace=30, call_id=None):
    global _SIGUIENTE_ID
    _SIGUIENTE_ID += 1
    return {"t": "perdida", "de": de, "motivo": motivo, "hace_seg": hace,
            "callId": call_id or f"ID{_SIGUIENTE_ID}"}


pruebas = []

# Caso: una pérdida reciente sí se devuelve.
p = P.Perdidas(RouterFalso())
pruebas.append(("una perdida reciente se devuelve",
                p.anotar(perdida()) is None, "sin motivo para no hacerlo"))

# Caso: avalancha de pérdidas viejas, como las que WhatsApp reentrega al conectar.
# Ninguna se devuelve.
p2 = P.Perdidas(RouterFalso())
viejas = [p2.anotar(perdida(de=f"5730011122{n:02d}@s.whatsapp.net",
                            hace=7200 + n)) for n in range(20)]
pruebas.append(("una avalancha de perdidas VIEJAS no llama a nadie",
                all(v for v in viejas),
                f"{sum(1 for v in viejas if v)}/20 frenadas"))

# Caso: tope de devoluciones por arranque.
p3 = P.Perdidas(RouterFalso())
recientes = [p3.anotar(perdida(de=f"5730022233{n:02d}@s.whatsapp.net", hace=10))
             for n in range(10)]
p3.cuantas_devueltas = 3
mas = p3.anotar(perdida(de="573009998877@s.whatsapp.net", hace=10))
pruebas.append(("hay un tope de devoluciones por arranque",
                mas is not None and "tope" in mas.lower() or "devolvieron" in (mas or ""),
                mas or "(no freno)"))

# Caso: `accepted_elsewhere` (la cogió otro dispositivo) no se devuelve.
p4 = P.Perdidas(RouterFalso())
razon = p4.anotar(perdida(motivo="accepted_elsewhere", hace=10))
pruebas.append(("si la cogio el dueño en su telefono, no se devuelve",
                razon is not None, razon or "(LA HABRIA DEVUELTO)"))

# Caso: rechazada a propósito.
p5 = P.Perdidas(RouterFalso())
razon5 = p5.anotar(perdida(motivo="rejected", hace=10))
pruebas.append(("una rechazada a proposito, tampoco",
                razon5 is not None, razon5 or "(LA HABRIA DEVUELTO)"))

# Caso: una pérdida repetida (WhatsApp la reenvía) cuenta una vez.
p6 = P.Perdidas(RouterFalso())
uno = perdida(call_id="MISMA", hace=10)
primera = p6.anotar(uno)
segunda = p6.anotar(dict(uno))
pruebas.append(("la misma perdida repetida no se devuelve dos veces",
                primera is None and segunda is not None,
                f"1a: {primera} · 2a: {segunda}"))

# Caso: no se vuelve a llamar seguido a la misma persona.
p7 = P.Perdidas(RouterFalso())
p7.anotar(perdida(hace=10))
p7.devueltas["573001112233@s.whatsapp.net"] = time.time()
otra = p7.anotar(perdida(hace=10))
pruebas.append(("no se le devuelve dos veces seguidas a la misma persona",
                otra is not None, otra or "(LA HABRIA LLAMADO OTRA VEZ)"))

# Caso: si no contestan se escribe; si contestan no.
async def _sin_contestar():
    r = RouterFalso()
    pp = P.Perdidas(r)
    pp.esperando, pp.contestaron = "573001112233@s.whatsapp.net", False
    await pp.al_colgar()
    return r.puente.escritos


async def _contestando():
    r = RouterFalso()
    pp = P.Perdidas(r)
    pp.esperando, pp.contestaron = "573001112233@s.whatsapp.net", False
    pp.contestó()
    await pp.al_colgar()
    return r.puente.escritos


sin_contestar = asyncio.run(_sin_contestar())
pruebas.append(("si no contestan, se les deja el recado escrito",
                len(sin_contestar) == 1,
                sin_contestar[0][1][:58] + "..." if sin_contestar else "NO ESCRIBIO"))

contestando = asyncio.run(_contestando())
pruebas.append(("y si contestan, NO se les escribe encima",
                not contestando, f"{len(contestando)} mensaje(s)"))

# Caso: solo una llamada devuelta deja recado al colgar.
async def _llamada_normal():
    r = RouterFalso()
    pp = P.Perdidas(r)  # Nadie espera: no devuelve nada.
    await pp.al_colgar()
    return r.puente.escritos


pruebas.append(("una llamada normal que se corta no lleva recado",
                not asyncio.run(_llamada_normal()), "no escribio nada"))

# `devolver()` llama de verdad; los demás casos solo prueban frenos.
# Si `ultimo_ts` falla, Atlas anunciaría una llamada que no hace.
os.environ["ATLAS_PERDIDA_ESPERA"] = "0.5"


async def _se_devuelve():
    r = RouterFalso()
    pp = P.Perdidas(r)
    ev = perdida(de="573007776655@s.whatsapp.net", hace=30)
    pp.anotar(ev)  # Escribe en la libreta, donde está el veto.
    await pp.devolver(ev)
    return r.llamados


llamados = asyncio.run(_se_devuelve())
pruebas.append(("una perdida limpia SI se devuelve: su propia anotacion no la veta",
                len(llamados) == 1, llamados or "(NO LLAMO A NADIE)"))


# Caso: si escribe durante la espera, no se llama a nadie.
async def _escribe_mientras():
    r = RouterFalso()
    pp = P.Perdidas(r)
    chat = "573006665544@s.whatsapp.net"
    ev = perdida(de=chat, hace=30)
    pp.anotar(ev)
    tarea = asyncio.ensure_future(pp.devolver(ev))
    await asyncio.sleep(0.15)
    almacen.anotar_mensaje(chat, almacen.AUTOR_CONTACTO, "perdona, ya te escribo")
    await tarea
    return r.llamados


escribio = asyncio.run(_escribe_mientras())
pruebas.append(("si escribe durante la espera, NO se le llama",
                not escribio, escribio or "no llamo"))


# Caso: si no se puede llamar, la pérdida queda escrita como recado.
async def _ni_se_pudo_marcar():
    r = RouterFalso(se_puede_llamar=False)
    pp = P.Perdidas(r)
    ev = perdida(de="573005554433@s.whatsapp.net", hace=30)
    pp.anotar(ev)
    await pp.devolver(ev)
    return r.puente.escritos


sin_poder_llamar = asyncio.run(_ni_se_pudo_marcar())
pruebas.append(("si no se pudo ni marcar, le queda el recado escrito",
                len(sin_poder_llamar) == 1,
                sin_poder_llamar[0][1][:58] + "..." if sin_poder_llamar else "NO ESCRIBIO"))


# Caso: con la línea ocupada, `devolver()` espera a que quede libre.
# Si no queda libre a tiempo, no llama ni escribe.
async def _con_la_linea_ocupada():
    os.environ["ATLAS_PERDIDA_ESPERA_VOZ"] = "1.5"
    try:
        libre = RouterFalso()
        libre._llamada_en_curso = object()
        pp = P.Perdidas(libre)
        ev = perdida(de="573005554411@s.whatsapp.net", hace=30)
        pp.anotar(ev)
        tarea = asyncio.ensure_future(pp.devolver(ev))
        await asyncio.sleep(0.8)
        antes_de_soltarla = list(libre.llamados)
        libre._llamada_en_curso = None
        await tarea
        sigue = RouterFalso(se_puede_llamar=False)
        sigue._llamada_en_curso = object()
        pp2 = P.Perdidas(sigue)
        ev2 = perdida(de="573005554422@s.whatsapp.net", hace=30)
        pp2.anotar(ev2)
        await pp2.devolver(ev2)
        return antes_de_soltarla, libre.llamados, sigue.llamados, sigue.puente.escritos
    finally:
        os.environ.pop("ATLAS_PERDIDA_ESPERA_VOZ", None)


antes_ocupada, tras_soltarla, ocupada_llamados, ocupada_escritos = asyncio.run(_con_la_linea_ocupada())
pruebas.append(("con la linea ocupada se espera a que quede libre; si no queda, ni llama ni escribe",
                not antes_ocupada and len(tras_soltarla) == 1 and not ocupada_llamados and not ocupada_escritos,
                f"antes de soltarla={antes_ocupada} · al soltarla={tras_soltarla} · "
                f"siempre ocupada: llamados={ocupada_llamados} escritos={len(ocupada_escritos)}"))

# Caso: una llamada que Atlas deja sonar a propósito no se devuelve.
# El banco marca el chat con `dejamos_sonar`, igual que el router.
p13 = P.Perdidas(RouterFalso())
chat_dejado = "573004443322@s.whatsapp.net"
p13.dejamos_sonar(chat_dejado)
razon13 = p13.anotar(perdida(de=chat_dejado, hace=5))
pruebas.append(("la que Atlas deja sonar a proposito no se devuelve sola",
                razon13 is not None,
                razon13 or "(LA DEVUELVE: al que llamo le suena el telefono "
                           "otra vez, y se la marca Atlas)"))
if razon13 is None:
    # Lleva «FALLA» porque `todos.py` solo muestra las líneas con esa palabra.
    # Indica un fallo de producción, no del banco.
    print("  FALLA: esto no es el banco, es produccion. Desde el 19/09/2026 "
          "Atlas deja sonar a proposito la primera llamada de un conocido; esa "
          "llamada acaba aqui como perdida y `anotar()` no tiene con que "
          "distinguirla, asi que se la devuelve sola al minuto. Ni el motor la "
          "marca ni el router se lo dice al registro.")

# Caso: el timbre trae el sufijo de dispositivo (`:31`) y la pérdida no.
# La clave de la marca usa `agenda.identificador_base` para compararlos.
p13b = P.Perdidas(RouterFalso())
p13b.dejamos_sonar("573004443311:31@s.whatsapp.net")  # Formato del timbre
razon13b = p13b.anotar(perdida(de="573004443311@s.whatsapp.net", hace=5))
pruebas.append(("y la reconoce aunque el timbre traiga el dispositivo pegado",
                razon13b is not None,
                razon13b or "(LA DEVUELVE: `...:31@` y `...@` se estan "
                            "tomando por dos personas distintas)"))

# La marca es de una llamada, no de la persona: se gasta al usarla.
# Si quedara puesta, una pérdida posterior de esa persona no se devolvería.
p13c = P.Perdidas(RouterFalso())
chat13c = "573004443300@s.whatsapp.net"
p13c.dejamos_sonar(chat13c)
gastada = p13c.anotar(perdida(de=chat13c, hace=5))
siguiente = p13c.anotar(perdida(de=chat13c, hace=5))
pruebas.append(("la marca se gasta: la SIGUIENTE perdida suya se devuelve",
                gastada is not None and siguiente is None,
                f"la de la marca: {gastada} · la siguiente: "
                + (siguiente or "se devuelve, que es lo correcto")))

# La marca caduca: si la pérdida que la gasta no llega, no queda puesta para siempre.
p13d = P.Perdidas(RouterFalso())
chat13d = "573004443344@s.whatsapp.net"
p13d.dejamos_sonar(chat13d)
for quien in list(p13d.dejadas_sonar):
    p13d.dejadas_sonar[quien] -= P.SEGUNDOS_DE_LA_MARCA_DE_DEJADA_SONAR + 1
caducada = p13d.anotar(perdida(de=chat13d, hace=5))
pruebas.append(("y una marca vieja ya no frena nada",
                caducada is None,
                caducada or "caduca sola y la perdida vuelve a devolverse"))

# La marca solo corta la devolución: la pérdida sigue contando en `sin_atender`.
# Ese contador alimenta el aviso de `router._avisar_que_esta_sonando`.
p13e = P.Perdidas(RouterFalso())
chat13e = "573004443355@s.whatsapp.net"
p13e.dejamos_sonar(chat13e)
p13e.anotar(perdida(de=chat13e, hace=5))
pruebas.append(("aunque no se devuelva, esa llamada cuenta como sin coger",
                p13e.cuantas_sin_atender(chat13e) == 1,
                f"{p13e.cuantas_sin_atender(chat13e)} de 1"))

# Caso: `devolver(` solo se llama desde un sitio, con `anotar(` antes y una salida.
# Se lee el fuente: un Router trae la GUI, el puente y el motor.
_ROUTER = os.path.join(RAIZ, "modulos", "whatsapp", "router.py")
with open(_ROUTER, encoding="utf-8", newline="") as _f:
    _fuente_router = _f.read()
_i = _fuente_router.find("def _llego_una_perdida(")
_lineas = _fuente_router[_i:].split("\n") if _i >= 0 else []
_cuerpo = []
for _n, _l in enumerate(_lineas):
    if _n and _l.strip() and not _l.startswith("        "):
        break
    _cuerpo.append(_l)
_cuerpo = "\n".join(_cuerpo)
_i_anotar, _i_return, _i_devolver = (_cuerpo.find(".anotar("),
                                     _cuerpo.find("return"),
                                     _cuerpo.find(".devolver("))
_una_sola_puerta = (_fuente_router.count(".devolver(") == 1
                    and _cuerpo.count(".devolver(") == 1
                    and 0 <= _i_anotar < _i_return < _i_devolver)
pruebas.append(("no hay forma de devolver una llamada sin pasar por los frenos",
                _una_sola_puerta,
                "`devolver()` sale de un solo sitio, y detras de `anotar()`"
                if _una_sola_puerta else
                f"`.devolver(` aparece {_fuente_router.count('.devolver(')} "
                f"vez(ces) en el router y el orden anotar/return/devolver es "
                f"{_i_anotar}/{_i_return}/{_i_devolver}: alguna devolucion se "
                f"salta los frenos"))

# Caso: cuenta las llamadas sin coger, para el aviso de llamada repetida.
# Si se queda corta no avisa; si se pasa, miente.
p15 = P.Perdidas(RouterFalso())
chat15 = "573005551111@s.whatsapp.net"
for _ in range(3):
    p15.anotar(perdida(de=chat15, hace=10))
pruebas.append(("se cuenta cuantas llamadas suyas quedaron sin coger",
                p15.cuantas_sin_atender(chat15) == 3,
                f"{p15.cuantas_sin_atender(chat15)} de 3"))

# Dos formas del JID, como en producción: pérdida sin sufijo, timbre con él.
# Con una sola, el caso pasaría con el código roto.
p15b = P.Perdidas(RouterFalso())
de_la_perdida = "573005554444@s.whatsapp.net"      # como llega la perdida
del_timbre = "573005554444:31@s.whatsapp.net"      # como llega el `entra`
p15b.anotar(perdida(de=de_la_perdida, hace=10))
p15b.anotar(perdida(de=de_la_perdida, hace=10))
antes15b = p15b.cuantas_sin_atender(del_timbre)
p15b.atendida(del_timbre)
pruebas.append(("la cuenta se escribe con el JID de la perdida y se lee con el "
                "del timbre",
                antes15b == 2 and p15b.cuantas_sin_atender(del_timbre) == 0,
                f"{antes15b} de 2 · y tras hablar con esa persona: "
                f"{p15b.cuantas_sin_atender(del_timbre)}"))

# Comprueba que las llamadas atendidas desde otro dispositivo o rechazadas no
# cuentan como sin atender.
p16 = P.Perdidas(RouterFalso())
chat16 = "573005552222@s.whatsapp.net"
p16.anotar(perdida(de=chat16, motivo="accepted_elsewhere", hace=10))
p16.anotar(perdida(de=chat16, motivo="rejected", hace=10))
pruebas.append(("y la que cogio el dueño, o rechazo, no cuenta como sin coger",
                p16.cuantas_sin_atender(chat16) == 0,
                f"{p16.cuantas_sin_atender(chat16)} (tendria que ser 0)"))

# Comprueba que la cuenta de llamadas sin atender se cierra al hablar con esa
# persona. Cuenta lo pendiente, no el historial.
p17 = P.Perdidas(RouterFalso())
chat17 = "573005553333@s.whatsapp.net"
p17.anotar(perdida(de=chat17, hace=10))
p17.anotar(perdida(de=chat17, hace=10))
antes17 = p17.cuantas_sin_atender(chat17)
p17.atendida(chat17)
pruebas.append(("y la cuenta se cierra en cuanto se habla con esa persona",
                antes17 == 2 and p17.cuantas_sin_atender(chat17) == 0,
                f"{antes17} -> {p17.cuantas_sin_atender(chat17)}"))

# Un contacto bloqueado no recibe devolución ni anotación «(llamada perdida)»:
# ese turno sería un mensaje suyo y provocaría un recado.
chat17b = "573005557777@s.whatsapp.net"
almacen.marcar_bloqueado(chat17b, True, por="atlas")
p17b = P.Perdidas(RouterFalso())
razon17b = p17b.anotar(perdida(de=chat17b, hace=10))
anotada17b = [m.get("texto") for m in almacen.historial(chat17b)]
pruebas.append(("a un bloqueado ni se le devuelve la llamada ni se le reabre el chat",
                razon17b is not None and not anotada17b
                and p17b.cuantas_sin_atender(chat17b) == 0,
                f"por qué no: {razon17b} · anotado en su chat: {anotada17b}"))


# Comprueba que un bloqueo puesto durante la espera de devolver() impide llamar
# y escribir al contacto.
async def _bloqueado_en_la_espera():
    r = RouterFalso()
    pp = P.Perdidas(r)
    chat = "573005556666@s.whatsapp.net"
    ev = perdida(de=chat, hace=30)
    pp.anotar(ev)
    tarea = asyncio.ensure_future(pp.devolver(ev))
    await asyncio.sleep(0.15)
    almacen.marcar_bloqueado(chat, True, por="usuario")
    await tarea
    return r.llamados, r.puente.escritos


llamados17c, escritos17c = asyncio.run(_bloqueado_en_la_espera())
pruebas.append(("bloqueado mientras se esperaba: ni se le llama ni se le escribe",
                not llamados17c and not escritos17c,
                f"llamados={llamados17c} · escritos={escritos17c}"))


# Comprueba que `_escribirle` no escribe a un contacto bloqueado, aunque el
# bloqueo llegue entre marcar y colgar.
async def _recado_a_un_bloqueado():
    r = RouterFalso()
    pp = P.Perdidas(r)
    chat = "573005556677@s.whatsapp.net"
    almacen.marcar_bloqueado(chat, True, por="usuario")
    pp.esperando, pp.contestaron = chat, False
    await pp.al_colgar()
    return r.puente.escritos


escritos17d = asyncio.run(_recado_a_un_bloqueado())
pruebas.append(("a un bloqueado no se le deja el recado al colgar",
                not escritos17d, f"escritos={escritos17d}"))


# Comprueba que `router.llamar_a` no marca a un contacto bloqueado: no llega al
# motor de llamadas.
def _llamar_a_un_bloqueado():
    from modulos.whatsapp import llamadas as _llamadas
    from modulos.whatsapp.router import RouterDeWhatsApp
    revisadas = []

    class _Gui:
        agent_loop = object()

    class _Armazon:
        gui = _Gui()
        puente = object()
        motor_llamadas = None
        _llamada_en_curso = None
        _a_quien_llamamos = RouterDeWhatsApp._a_quien_llamamos

    chat = "573005556688@s.whatsapp.net"
    almacen.marcar_bloqueado(chat, True, por="usuario")
    real = _llamadas.revisar
    _llamadas.revisar = lambda motor: revisadas.append(motor) or "sin motor (banco)"
    try:
        marco = RouterDeWhatsApp.llamar_a(_Armazon(), chat)
    finally:
        _llamadas.revisar = real
    return marco, revisadas


marco17e, revisadas17e = _llamar_a_un_bloqueado()
pruebas.append(("el router no marca a un bloqueado",
                marco17e is False and not revisadas17e,
                f"marcó={marco17e} · llegó a mirar el motor={bool(revisadas17e)}"))


# Llamar a un @lid no inventa un número: el registro nombra a «esa persona».
# Los frenos de bloqueo siguen delante.
def _devolver_a_un_lid():
    import contextlib
    import io
    from modulos.whatsapp import llamadas as _llamadas
    from modulos.whatsapp.router import RouterDeWhatsApp
    ordenes, corrutinas = [], []

    class _Gui:
        agent_loop = object()

    class _Armazon:
        gui = _Gui()
        motor_llamadas = None
        _llamada_en_curso = None
        _a_quien_llamamos = RouterDeWhatsApp._a_quien_llamamos
        llamar_a = RouterDeWhatsApp.llamar_a

        def __init__(self):
            self.puente = PuenteFalso()

        def _entregar_recado_ya(self, recado):
            pass

        def _preparar_para_hablar(self, cabeza):
            pass

        def _en_el_bucle(self, corrutina, que=""):
            corrutinas.append(corrutina)

        async def _orden_al_motor(self, orden):
            ordenes.append(orden)
            return True

    lid = "10203040506088@lid"
    armazon = _Armazon()
    pp = P.Perdidas(armazon)
    ev = perdida(de=lid, hace=30)
    real = _llamadas.revisar
    _llamadas.revisar = lambda motor=None: ""

    async def _todo():
        await pp.devolver(ev)
        for corrutina in corrutinas:
            await corrutina

    salida = io.StringIO()
    try:
        with contextlib.redirect_stdout(salida):
            porque = pp.anotar(ev)
            asyncio.run(_todo())
            escritos = list(armazon.puente.escritos)
            # Caso sin contestar: el registro dice «No contestó…».
            pp.esperando, pp.contestaron = lid, False
            asyncio.run(pp.al_colgar())
    finally:
        _llamadas.revisar = real
        for corrutina in corrutinas:
            corrutina.close()
    return porque, ordenes, escritos, list(pp.devueltas), salida.getvalue()


porque17f, ordenes17f, escritos17f, devueltas17f, impreso17f = _devolver_a_un_lid()
pruebas.append(("a quien solo se conoce por su @lid se le devuelve por su @lid, entero (LID1)",
                porque17f is None and ordenes17f == [{"t": "llamar", "numero": "10203040506088@lid"}]
                and not escritos17f and devueltas17f == ["10203040506088@lid"],
                f"anotar={porque17f!r} · órdenes={ordenes17f} · escrito={escritos17f} · devueltas={devueltas17f}"))
pruebas.append(("y el registro no la nombra por los dígitos de su @lid, como si fueran un número (LID1)",
                "10203040506088" not in impreso17f
                and "Llamada perdida de esa persona" in impreso17f
                and "Devolveré la llamada a esa persona" in impreso17f
                and "No contestó esa persona" in impreso17f,
                "líneas=%s" % [l for l in impreso17f.splitlines()
                               if "esa persona" in l or "10203040506088" in l]))

# En modo personal `anotar()` no devuelve llamadas. El modo se restaura en un `finally`,
# para que los casos siguientes no se midan en personal.
try:
    configuracion.poner_modo("personal")
    p18 = P.Perdidas(RouterFalso())
    en_personal = [p18.anotar(perdida(de=f"5730033344{n:02d}@s.whatsapp.net",
                                      hace=10)) for n in range(5)]
    pruebas.append(("en modo personal no se devuelve NINGUNA llamada",
                    all(v for v in en_personal),
                    f"{sum(1 for v in en_personal if v)}/5 frenadas · "
                    + (en_personal[0] or "(LA HABRIA DEVUELTO)")))

    # En modo personal la perdida sí se cuenta: contar no administra el WhatsApp;
    # lo vetado es devolverla.
    p19 = P.Perdidas(RouterFalso())
    chat19 = "573003334444@s.whatsapp.net"
    p19.anotar(perdida(de=chat19, hace=10))
    pruebas.append(("y aun asi se cuentan: en personal es cuando mas se pierden",
                    p19.cuantas_sin_atender(chat19) == 1,
                    f"{p19.cuantas_sin_atender(chat19)} de 1"))
finally:
    configuracion.poner_modo("completo")

shutil.rmtree(_temporal, ignore_errors=True)

print("=" * 68)
mal = 0
for que, ok, det in pruebas:
    mal += (not ok)
    print("  " + ("OK " if ok else "MAL") + "  " + que + "\n         " + str(det))
print("=" * 68)
print("  " + str(len(pruebas) - mal) + "/" + str(len(pruebas)) + " bien")
raise SystemExit(1 if mal else 0)
