# -*- coding: utf-8 -*-
"""Prueba del camino de llamada que usa Atlas de verdad, sin abrirlo."""
import asyncio, sys, os, time

sys.path.insert(0, os.path.abspath(
    os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "..", "..")))
from modulos.whatsapp.router import RouterDeWhatsApp
from modulos.whatsapp import almacen

# Respiro del saludo a casi cero (`ATLAS_LLAMADA_RESPIRO`). Va tras los imports: `core/oido.py`
# hace `load_dotenv(override=True)`.
os.environ["ATLAS_LLAMADA_RESPIRO"] = "0.01"
# Sin `VOZ_ATLAS` el router no coge ni marca. El motor es falso: basta una clave inventada; si el
# `.env` trae la real, se usa esa.
from core import oido as _oido_del_banco  # noqa: E402
if not _oido_del_banco.clave():
    os.environ["VOZ_ATLAS"] = "clave-de-prueba"

CHAT = None
for cid in (almacen.chats() or {}):
    if len(almacen.historial(cid) or []) >= 4:
        CHAT = cid; break
NOMBRE = (almacen.nombre_de(CHAT) if CHAT else "") or "contacto"

# Necesita una conversación con al menos cuatro mensajes en la libreta local.
# Si no hay ninguna, el banco lo indica en vez de fallar por otra causa.
if CHAT is None:
    print("=" * 64)
    print("  SIN CONTEXTO QUE CARGAR")
    print("=" * 64)
    print("  La libreta local no tiene ninguna conversación con 4+ mensajes,")
    print("  así que los casos que miden el CONTEXTO se saltan.")
    print("  Vincula WhatsApp y deja que sincronice, y vuelve a pasarlo.")
    print("")
    print("  Se corren igual los del ESTADO de la llamada en el router: esos")
    print("  no necesitan libreta, y antes se perdían con todo lo demás -- en")
    print("  una máquina recién clonada este banco no medía absolutamente")
    print("  nada y salía en verde igual.")

def _ruta_nucleo():
    """El fuente de llamadas_nucleo, para auditarlo sin importarlo dos veces."""
    return os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))),
                        "llamadas_nucleo.py")


class PuenteFalso:
    def __init__(self): self.ordenes = []
    async def orden_al_motor(self, m):
        # True si la orden salió. Ver `motor_llamadas.orden_al_motor`.
        self.ordenes.append(m)
        return True


class MotorFalso:
    """Sustituye a `motor_llamadas.MotorDeLlamadas` sin lanzar el binario de Go.

    `encendido = True` hace que `revisar()` no exija el binario en disco. Los verbos de la
    llamada van al motor, no a los chats.
    """

    encendido = True

    # False simula un canal caído: una orden de llamar que no sale deja la cabeza puesta, y
    # `llamar_a` se niega a marcar con llamada en curso.
    sale = True

    def __init__(self): self.ordenes = []
    async def orden_al_motor(self, m):
        # True si la orden salió. Ver `motor_llamadas.orden_al_motor`.
        self.ordenes.append(m)
        return self.sale
    async def encender_motor_de_llamadas(self): return True

class GuiFalsa:
    def __init__(self, bucle): self.agent_loop = bucle


def _router(bucle):
    """Un router enchufado a los dobles de siempre."""
    r = RouterDeWhatsApp.__new__(RouterDeWhatsApp)
    r.gui = GuiFalsa(bucle)
    r.puente = PuenteFalso()
    # El motor de llamadas es un proceso aparte (Go).
    r.motor_llamadas = MotorFalso()
    r.estado = {"self_chat": "", "phone": "573000009999"}
    return r


# Contacto ajeno, distinto del número propio del router.
AJENO, TELEFONO = "573009998877@s.whatsapp.net", "573009998877"


async def _el_estado_de_la_llamada(bucle) -> list:
    """Comprueba que el router suelta el estado de la llamada al llegar el `fin` o una pérdida."""
    from modulos.whatsapp import configuracion as _conf
    from modulos.whatsapp import llamadas_nucleo as _nucleo

    aqui = {}

    class Fingida:
        """Atendedora de mentira: apunta lo que le llega y si la llamada seguía puesta al llegarle.

        El `fin` debe llegarle antes de que el router suelte el estado, o el vigilante queda
        abierto.
        """

        def __init__(self):
            self.vistos, self.con_la_llamada_puesta = [], []
            self.cerebro = None
            self.enviar_al_motor = None
            self.en_llamada = False

        async def atender_mensaje(self, m):
            self.vistos.append(m.get("t"))
            self.con_la_llamada_puesta.append(
                getattr(aqui.get("r"), "_llamada_en_curso", None) is not None)

    # Fija el modo en "completo" y lo restaura al final: en "personal" el router
    # no contesta llamadas de contactos (`_preparar_llamada_de`).
    modo_real, atendedora_real = _conf.modo, _nucleo.Atendedora
    _conf.modo, _nucleo.Atendedora = (lambda: "completo"), Fingida
    try:
        # El `fin` suelta la llamada tras avisar.
        r = _router(bucle)
        aqui["r"] = r
        r._ev_call_engine({"payload": {"t": "entra", "callId": "EST1",
                                       "de": AJENO, "nombre": "Prueba"}},
                          reenviar=False)
        at = getattr(r, "_atendedora", None)
        habia = at is not None and getattr(r, "_llamada_en_curso", None) is not None
        await r._del_motor({"t": "fin", "motivo": "terminate"})
        await asyncio.sleep(0.05)
        solto = (getattr(r, "_llamada_en_curso", None) is None
                 and getattr(r, "_atendedora", None) is None
                 and getattr(r, "_id_llamada_en_curso", "?") == "")
        aviso_primero = bool(at and "fin" in at.vistos
                             and at.con_la_llamada_puesta[at.vistos.index("fin")])

        # Llamada viva: no se marca; acabada, sí.
        r2 = _router(bucle)
        aqui["r"] = r2
        r2._ev_call_engine({"payload": {"t": "entra", "callId": "EST2",
                                        "de": AJENO, "nombre": "Prueba"}},
                           reenviar=False)
        la_de_la_llamada = getattr(r2, "_atendedora", None)
        marco_encima = r2.llamar_a(TELEFONO)
        no_la_piso = getattr(r2, "_atendedora", None) is la_de_la_llamada
        await r2._del_motor({"t": "fin", "motivo": "terminate"})
        await asyncio.sleep(0.05)
        marco_despues = r2.llamar_a(TELEFONO)
        await asyncio.sleep(0.05)

        # Orden fallida: la puerta queda abierta.
        r3 = _router(bucle)
        aqui["r"] = r3
        r3.motor_llamadas.sale = False
        r3.llamar_a(TELEFONO)
        await asyncio.sleep(0.05)
        se_solto_sola = getattr(r3, "_llamada_en_curso", None) is None
        r3.motor_llamadas.sale = True
        otra_vez = r3.llamar_a(TELEFONO)
        await asyncio.sleep(0.05)

        # Con la marca del motor puesta, que es cuando hace falta la salida de emergencia.
        # La pone el `entra` y la quita el `fin`.
        r4 = _router(bucle)
        aqui["r"] = r4
        _conf.modo = lambda: "personal"
        r4._ev_call_engine({"payload": {"t": "entra", "callId": "EST4",
                                        "de": AJENO, "nombre": "Prueba"}},
                           reenviar=False)
        _conf.modo = lambda: "completo"
        marca_sin_cabeza = (bool(getattr(r4, "_llamada_del_motor", ""))
                            and getattr(r4, "_llamada_en_curso", None) is None)
        r4.motor_llamadas.sale = False
        r4.llamar_a(TELEFONO)
        await asyncio.sleep(0.05)
        solto_con_la_marca = getattr(r4, "_llamada_en_curso", None) is None
        r4.motor_llamadas.sale = True
        marca_otra_vez = r4.llamar_a(TELEFONO)
        await asyncio.sleep(0.05)

        # Tras una pérdida la marca también se suelta; si no, `_ev_call_ended`
        # ignora todos los `call_ended`.
        class SinDevolver:
            """Un `perdidas` de mentira: mide la marca del motor, no la decisión que se toma, y no
            escribe en la libreta.
            """
            def anotar(self, evento): return "es el banco"

        r5 = _router(bucle)
        aqui["r"] = r5
        r5._perdidas = SinDevolver()
        _conf.modo = lambda: "personal"
        r5._ev_call_engine({"payload": {"t": "entra", "callId": "EST5",
                                        "de": AJENO, "nombre": "Prueba"}},
                           reenviar=False)
        _conf.modo = lambda: "completo"
        await r5._del_motor({"t": "perdida", "de": AJENO, "callId": "EST5",
                             "motivo": "timeout", "hace_seg": 5})
        marca_suelta = not getattr(r5, "_llamada_del_motor", "")
        r5._ev_call_ringing({"chat": AJENO, "es_video": False,
                             "call_id": "EST6"})
        tenia_cabeza = getattr(r5, "_llamada_en_curso", None) is not None
        r5._ev_call_ended({"chat": AJENO, "call_id": "EST6",
                           "motivo": "terminate"})
        await asyncio.sleep(0.05)
        termina_la_siguiente = getattr(r5, "_llamada_en_curso", None) is None
    finally:
        _conf.modo, _nucleo.Atendedora = modo_real, atendedora_real

    return [
        ("el `fin` del motor suelta la llamada en el router",
         habia and solto,
         "montada=%s · _llamada_en_curso/_atendedora/_id limpios=%s"
         % (habia, solto)),
        ("y la Atendedora se entera ANTES de que la suelten",
         aviso_primero,
         "vio %s con la llamada todavia puesta" % (at.vistos if at else [])),
        ("con una llamada viva NO se marca encima",
         marco_encima is False and no_la_piso,
         "llamar_a devolvio %r · la Atendedora es la misma: %s"
         % (marco_encima, no_la_piso)),
        ("y cuando esa llamada termina, se vuelve a poder marcar",
         marco_despues is True,
         "la guarda no se queda cerrada para siempre"),
        ("si la orden de marcar no sale, la cabeza no se queda puesta",
         se_solto_sola and otra_vez is True,
         "se solto sola=%s · la siguiente marca=%s"
         % (se_solto_sola, otra_vez)),
        ("y tambien con la marca del motor de una llamada que no se tomo",
         marca_sin_cabeza and solto_con_la_marca and marca_otra_vez is True,
         "marca puesta y sin cabeza=%s · se solto=%s · la siguiente marca=%s"
         % (marca_sin_cabeza, solto_con_la_marca, marca_otra_vez)),
        ("una perdida suelta la marca del motor, y la SIGUIENTE se puede acabar",
         marca_suelta and tenia_cabeza and termina_la_siguiente,
         "marca suelta=%s · la siguiente monto cabeza=%s · y su `call_ended` "
         "la termina=%s" % (marca_suelta, tenia_cabeza, termina_la_siguiente)),
    ]


async def _coger_la_que_suena(bucle) -> list:
    """Comprueba que `contestar_la_que_suena` no coge una llamada que ya no suena."""
    from types import SimpleNamespace as NS
    from modulos.whatsapp import configuracion as _conf
    from modulos.whatsapp import llamadas_nucleo as _nucleo
    from modulos.whatsapp import llamadas as _llamadas
    from modulos.whatsapp import avisos as _avisos
    from modulos.whatsapp import router as _rt

    avisados, recados = [], []

    class Fingida:
        def __init__(self):
            self.vistos = []
            self.ids = []
            self.cerebro = None
            self.enviar_al_motor = None
            self.en_llamada = False

        async def atender_mensaje(self, m):
            self.vistos.append(m.get("t"))
            self.ids.append(m.get("callId"))

    async def avisar(self, contexto, respaldo=None, sobre=None, recado=None, **k):
        avisados.append(respaldo or contexto)
        recados.append(recado)
        return True

    def suena(r, cual, nombre="Prueba"):
        r._perdidas = NS(dejamos_sonar=lambda chat: None, atendida=lambda chat: None,
                         contestó=lambda: None, cuantas_sin_atender=lambda chat: 0,
                         dejadas_sonar={}, devueltas={}, al_colgar=lambda: asyncio.sleep(0))
        r._ev_call_engine({"payload": {"t": "entra", "callId": cual, "de": AJENO,
                                       "nombre": nombre, "conocido": True,
                                       "contesta": False, "insiste": False}},
                          reenviar=False)

    def contestar(r):
        return [o for o in r.motor_llamadas.ordenes if o.get("t") == "contestar"]

    def marcadas(r):
        """Órdenes de marcar (`llamar`) enviadas al motor."""
        return [o for o in r.motor_llamadas.ordenes if o.get("t") == "llamar"]

    def no_pude():
        return [a for a in avisados if "No pude coger" in a]

    reales = (_conf.modo, _conf.avisar_llamadas, _nucleo.Atendedora,
              _llamadas.revisar, _avisos.CanalAdmin.avisar, _rt.SEGUNDOS_PARA_QUE_LA_COJA,
              _rt.SEGUNDOS_PARA_VER_SU_FIN)
    _conf.modo, _conf.avisar_llamadas = (lambda: "personal"), (lambda: False)
    _nucleo.Atendedora, _llamadas.revisar = Fingida, (lambda motor=None: "")
    _avisos.CanalAdmin.avisar, _rt.SEGUNDOS_PARA_QUE_LA_COJA = avisar, 0.2
    _rt.SEGUNDOS_PARA_VER_SU_FIN = 0.2
    try:
        r = _router(bucle)
        suena(r, "TARDE1")
        suenan1 = r.quien_suena_ahora()
        ok1, texto1, motivo1 = await r.contestar_la_que_suena("Prueba", "dile que no estoy")
        await asyncio.sleep(0.05)
        cabeza1 = getattr(r, "_llamada_en_curso", None)
        at1 = getattr(r, "_atendedora", None)
        montada = (ok1 and motivo1 == "" and suenan1 == ["Prueba"]
                   and contestar(r) == [{"t": "contestar", "callId": "TARDE1"}]
                   and cabeza1 is not None and getattr(r, "_id_llamada_en_curso", "") == "TARDE1"
                   and getattr(cabeza1, "encargo", "") == "dile que no estoy"
                   and at1 is not None and "entra" in at1.vistos)
        # Un `contestada` con `tarde` mantiene la cabeza, también pasado el vigía.
        await r._del_motor({"t": "contestada", "callId": "TARDE1", "tarde": True})
        await asyncio.sleep(0.35)
        la_mantiene = getattr(r, "_llamada_en_curso", None) is cabeza1 and not avisados

        # Una Atendedora por llamada: el `fin` de una llamada que suena no suelta la que está
        # cogida; el de la cogida sí.
        vistos_antes = list(at1.vistos) if at1 else []
        await r._del_motor({"t": "entra", "callId": "TARDE1B", "de": AJENO, "nombre": "Otra",
                            "conocido": True, "contesta": False, "insiste": False})
        suenan1b = r.quien_suena_ahora()
        await r._del_motor({"t": "oigo", "pcm": "", "callId": "TARDE1B"})
        await r._del_motor({"t": "fin", "callId": "TARDE1B", "motivo": "timeout"})
        de_b = (at1.vistos[len(vistos_antes):] if at1 else ["?"])
        await r._del_motor({"t": "oigo", "pcm": "", "callId": "TARDE1"})
        await asyncio.sleep(0.05)
        aislada = (at1 is not None and de_b == [] and at1.vistos[-1:] == ["oigo"]
                   and at1.ids[-1:] == ["TARDE1"] and suenan1b == ["Otra"]
                   and getattr(r, "_llamada_en_curso", None) is cabeza1
                   and getattr(r, "_atendedora", None) is at1)

        # 2. `no_contestada` suelta la llamada y avisa una vez.
        r2 = _router(bucle)
        suena(r2, "TARDE2")
        ok2 = (await r2.contestar_la_que_suena("", ""))[0]
        await r2._del_motor({"t": "no_contestada", "callId": "TARDE2", "motivo": "ya_no_suena"})
        await asyncio.sleep(0.35)
        dichos2 = no_pude()
        suelta2 = (ok2 and getattr(r2, "_llamada_en_curso", None) is None
                   and getattr(r2, "_atendedora", None) is None and len(dichos2) == 1)
        avisados.clear()
        recados.clear()

        # Llamada acabada u otra en curso: no se pide nada al motor. Una acabada se devuelve solo
        # si colgó hace más de `SEGUNDOS_PARA_DEVOLVERLA`.
        r3 = _router(bucle)
        suena(r3, "TARDE3")
        await r3._del_motor({"t": "fin", "callId": "TARDE3", "motivo": "timeout"})
        r3._colgadas["TARDE3"]["hasta"] -= _rt.SEGUNDOS_PARA_DEVOLVERLA + 1
        ok3, texto3, motivo3 = await r3.contestar_la_que_suena("", "")
        r4 = _router(bucle)
        suena(r4, "TARDE4")
        r4._sonando_desde["TARDE4"] = (time.monotonic() - 61, r4._sonando_desde["TARDE4"][1])
        ok4, texto4, motivo4 = await r4.contestar_la_que_suena("", "")
        r5 = _router(bucle)
        suena(r5, "TARDE5A")
        ok5a = (await r5.contestar_la_que_suena("", ""))[0]
        await r5._del_motor({"t": "contestada", "callId": "TARDE5A", "tarde": True})
        suena(r5, "TARDE5B", "Otra")
        ok5b, texto5b, motivo5b = await r5.contestar_la_que_suena("Otra", "")
        no_coge = (not ok3 and not contestar(r3) and "ya colgó" in texto3 and motivo3 == "ya_no_suena"
                   and r3.quien_suena_ahora() == [] and r3.quien_acaba_de_colgar() == []
                   and not [o for o in r3.motor_llamadas.ordenes if o.get("t") == "llamar"]
                   and not ok4 and not contestar(r4) and motivo4 == "ya_no_suena"
                   and r4.quien_suena_ahora() == []
                   and ok5a and not ok5b and "otra llamada" in texto5b and motivo5b == "otra_llamada"
                   and contestar(r5) == [{"t": "contestar", "callId": "TARDE5A"}])
        await asyncio.sleep(0.3)
        avisados.clear()
        recados.clear()

        # Si el motor ignora el verbo, al vencer el plazo se suelta la cabeza y el encargo no se
        # envía. Colgada antes de `contestada`, se devuelve una vez.
        r6 = _router(bucle)
        suena(r6, "TARDE6")
        ok6 = (await r6.contestar_la_que_suena("", "dile que no estoy"))[0]
        await asyncio.sleep(0.35)
        vigia = (ok6 and getattr(r6, "_llamada_en_curso", None) is None and len(no_pude()) == 1
                 and recados == ["dile que no estoy"]
                 and no_pude()[0].endswith("¿Quieres que se lo escriba?"))
        avisados.clear()
        recados.clear()
        r7 = _router(bucle)
        suena(r7, "TARDE7")
        ok7 = (await r7.contestar_la_que_suena("", "dile que no estoy"))[0]
        await r7._del_motor({"t": "fin", "callId": "TARDE7", "motivo": "timeout"})
        await asyncio.sleep(0.35)
        devuelta7 = getattr(r7, "_llamada_en_curso", None)
        await r7._del_motor({"t": "llamando", "callId": "SAL7", "a": AJENO, "aparatos": 1})
        await r7._del_motor({"t": "no_contestada", "callId": "TARDE7", "motivo": "ya_no_suena"})
        otra7 = await r7.contestar_la_que_suena("", "dile que no estoy")
        await asyncio.sleep(0.05)
        colgo = (ok7 and marcadas(r7) == [{"t": "llamar", "numero": TELEFONO}] and not no_pude()
                 and getattr(devuelta7, "devuelta", False) is True
                 and getattr(devuelta7, "encargo", "") == "dile que no estoy"
                 and getattr(r7, "_llamada_en_curso", None) is devuelta7
                 and getattr(r7, "_id_llamada_en_curso", "") == "SAL7"
                 and otra7[0] is False and otra7[2] == "ya_la_tengo")
        avisados.clear()
        recados.clear()

        # Con `no_contestada` antes que `fin`, se devuelve una vez sin aviso. Rechazada por el
        # usuario, no. `accept_fallido` sin `fin` cuenta como fallo.
        adelantos = {}
        for cual, motivo, fin in (("ADEL1", "ya_no_suena", "timeout"), ("ADEL2", "accept_fallido", "timeout"),
                                  ("ADEL3", "ya_no_suena", "rejected"), ("ADEL4", "accept_fallido", "")):
            ra = _router(bucle)
            suena(ra, cual)
            await ra.contestar_la_que_suena("", "dile que no estoy")
            await ra._del_motor({"t": "no_contestada", "callId": cual, "motivo": motivo})
            if fin:
                await ra._del_motor({"t": "fin", "callId": cual, "motivo": fin})
            await asyncio.sleep(0.35)
            adelantos[cual] = (len(marcadas(ra)), list(no_pude()), list(recados),
                               getattr(getattr(ra, "_llamada_en_curso", None), "devuelta", False))
            avisados.clear()
            recados.clear()
        adelanto = (adelantos["ADEL1"] == (1, [], [], True) and adelantos["ADEL2"] == (1, [], [], True)
                    and adelantos["ADEL3"] == (0, [], [], False)
                    and adelantos["ADEL4"][0] == 0 and len(adelantos["ADEL4"][1]) == 1
                    and "sigue sonando" in adelantos["ADEL4"][1][0]
                    and adelantos["ADEL4"][2] == ["dile que no estoy"])

        # Un `fin` con `server:*` tras cogerla: no cuaja y se avisa sin enviar el encargo.
        # No se devuelve sola: ese motivo llega también si la coge el usuario.
        r9 = _router(bucle)
        suena(r9, "TARDE9")
        ok9 = (await r9.contestar_la_que_suena("", "dile que no estoy"))[0]
        await r9._del_motor({"t": "contestada", "callId": "TARDE9", "tarde": True})
        await asyncio.sleep(0.3)
        await r9._del_motor({"t": "fin", "callId": "TARDE9", "motivo": "server:500"})
        await asyncio.sleep(0.1)
        tumbada = (ok9 and not marcadas(r9) and len(no_pude()) == 1 and "server:500" in no_pude()[0]
                   and recados == ["dile que no estoy"]
                   and [c for _h, c, _x in r9._ultimas_colgadas(solo_avisadas=False)] == ["TARDE9"])
        dicho9 = list(no_pude())
        avisados.clear()
        recados.clear()
        r10 = _router(bucle)
        suena(r10, "TARDE10")
        await r10.contestar_la_que_suena("", "")
        await r10._del_motor({"t": "contestada", "callId": "TARDE10", "tarde": True})
        await r10._del_motor({"t": "fin", "callId": "TARDE10", "motivo": "terminate"})
        await asyncio.sleep(0.3)
        tumbada = tumbada and not avisados and not marcadas(r10) and r10.quien_acaba_de_colgar() == []

        # 5. Y a otra persona no se le coge: el nombre tiene que casar.
        r8 = _router(bucle)
        suena(r8, "TARDE8", "Prueba")
        ok8, texto8, motivo8 = await r8.contestar_la_que_suena("Fulanito", "")
        otra_persona = (not ok8 and not contestar(r8) and "Prueba" in texto8
                        and motivo8 == "otra_persona")
    finally:
        (_conf.modo, _conf.avisar_llamadas, _nucleo.Atendedora,
         _llamadas.revisar, _avisos.CanalAdmin.avisar, _rt.SEGUNDOS_PARA_QUE_LA_COJA,
         _rt.SEGUNDOS_PARA_VER_SU_FIN) = reales

    return [
        ("cogerla tarde: sale `contestar` con su callId y la cabeza lleva el encargo",
         montada, "ok=%s · suenan=%s · órdenes=%s · encargo=%r · la Atendedora vio %s"
         % (ok1, suenan1, contestar(r), getattr(cabeza1, "encargo", None),
            at1.vistos if at1 else None)),
        ("y el `contestada` (tarde) la mantiene, sin avisos de fallo",
         la_mantiene, "cabeza intacta=%s · avisos=%s"
         % (getattr(r, "_llamada_en_curso", None) is cabeza1, avisados)),
        ("con A cogida, lo de B (entra, audio, fin) no le llega a la Atendedora de A",
         aislada, "de B le llegó %s · lo último de A: %s · suenan=%s"
         % (de_b, list(zip(at1.vistos, at1.ids))[-1:] if at1 else None, suenan1b)),
        ("`no_contestada` la suelta y se lo dice a él una vez",
         suelta2, "ok=%s · suelta=%s · avisos=%s"
         % (ok2, getattr(r2, "_llamada_en_curso", None) is None, dichos2)),
        ("acabada hace más de 5 min, de hace más de un minuto o con otra en curso: no se pide nada",
         no_coge, "acabada=%r (%s) · vieja=%r · otra en curso=%r"
         % (texto3, motivo3, texto4, texto5b)),
        ("un motor que no contesta: el vigía suelta, avisa y el encargo queda sin mandar",
         vigia, "ok=%s · suelta=%s · recados=%s"
         % (ok6, getattr(r6, "_llamada_en_curso", None) is None, recados)),
        ("si colgó antes de cogerla (la carrera), se le devuelve con el encargo, una sola vez",
         colgo, "ok=%s · marcó=%s · avisos=%s · id=%r · otra vez=%r"
         % (ok7, marcadas(r7), no_pude(), getattr(r7, "_id_llamada_en_curso", None), otra7)),
        ("el `no_contestada` antes de su `fin`: se devuelve igual; rechazada, nada; sin `fin`, se cuenta",
         adelanto, "(marcadas, avisos, recados, devuelta) = %s" % adelantos),
        ("si WhatsApp tumba el accept (`server:*`) se le cuenta y no se devuelve sola; un final normal, nada",
         tumbada, "ok=%s · marcó=%s · avisos=%s · el normal marcó=%s"
         % (ok9, marcadas(r9), dicho9, marcadas(r10))),
        ("a otra persona no se le coge: el nombre tiene que casar",
         otra_persona, "ok=%s · %r (%s)" % (ok8, texto8, motivo8)),
    ]


async def _devolver_la_que_colgo(bucle) -> list:
    """Devuelve la llamada a quien acaba de colgar, con el encargo de contestar y volver a marcar.

    Sin libreta, oído ni red, como `_coger_la_que_suena`. Si no contesta, avisa una vez con el
    encargo sin enviar.
    """
    from modulos.whatsapp import configuracion as _conf
    from modulos.whatsapp import llamadas_nucleo as _nucleo
    from modulos.whatsapp import llamadas as _llamadas
    from modulos.whatsapp import avisos as _avisos
    from modulos.whatsapp import perdidas as _perdidas

    avisados, recados, escritos = [], [], []

    class Fingida:
        def __init__(self):
            self.vistos = []
            self.cerebro = None
            self.enviar_al_motor = None
            self.en_llamada = False

        async def atender_mensaje(self, m):
            self.vistos.append(m.get("t"))

    async def avisar(self, contexto, respaldo=None, sobre=None, recado=None, **k):
        # Si `vale` devuelve falso, el aviso de "te está llamando" no sale.
        if k.get("vale") is not None and not k["vale"]():
            return False
        avisados.append(respaldo or contexto)
        recados.append(recado)
        return True

    def router_con_perdidas():
        """Registro de perdidas real: el puente apunta lo que escribiría, pero no puede dejar el
        aviso «vi que llamaste».
        """
        r = _router(bucle)
        r._perdidas = _perdidas.Perdidas(r)

        async def send_text(chat, texto):
            escritos.append((chat, texto))
            return True
        r.puente.send_text = send_text
        return r

    def suena(r, cual, de=AJENO, nombre="Prueba", avisada=True):
        """Simula una llamada que suena y se deja sonar. `avisada` indica si llegó el aviso «te está
        llamando»; solo se devuelven las avisadas.
        """
        r._ev_call_engine({"payload": {"t": "entra", "callId": cual, "de": de, "nombre": nombre,
                                       "conocido": True, "contesta": False, "insiste": False}},
                          reenviar=False)
        if avisada:
            r.__dict__.setdefault("_llamadas_avisadas", []).append(cual)

    def marcadas(r):
        return [o for o in r.motor_llamadas.ordenes if o.get("t") == "llamar"]

    reales = (_conf.modo, _conf.avisar_llamadas, _nucleo.Atendedora,
              _llamadas.revisar, _avisos.CanalAdmin.avisar)
    _conf.modo, _conf.avisar_llamadas = (lambda: "personal"), (lambda: False)
    _nucleo.Atendedora, _llamadas.revisar = Fingida, (lambda motor=None: "")
    _avisos.CanalAdmin.avisar = avisar
    try:
        # Una perdida que suena y se cuelga sale en la línea del turno hasta que «contéstale» la
        # marca con una cabeza de devolución.
        r = router_con_perdidas()
        suena(r, "COLGO1")
        await r._del_motor({"t": "fin", "callId": "COLGO1", "motivo": "timeout"})
        linea1 = r.quien_acaba_de_colgar()
        ok1, texto1, motivo1 = await r.contestar_la_que_suena("Prueba", "dile que ya voy")
        await asyncio.sleep(0.05)
        cabeza1 = getattr(r, "_llamada_en_curso", None)
        try:
            prompt1 = cabeza1.instrucciones() if cabeza1 is not None else ""
        except Exception as e:
            prompt1 = f"(no se pudo armar: {type(e).__name__}: {e})"
        devuelta = (linea1 == ["Prueba (hace 0 s)"] and ok1 and motivo1 == "devuelta"
                    and texto1 == "Ya había colgado: le devuelvo la llamada a Prueba."
                    and marcadas(r) == [{"t": "llamar", "numero": TELEFONO}]
                    and getattr(cabeza1, "devuelta", False) is True
                    and getattr(cabeza1, "encargo", "") == "dile que ya voy"
                    and r.quien_acaba_de_colgar() == [])
        # `perdidas` marca la llamada como devuelta: si su perdida llega después,
        # no se devuelve otra vez.
        apuntada = AJENO in r._perdidas.devueltas and r._perdidas.cuantas_devueltas == 0
        # Se usa el nombre con el que llamó, no el teléfono que pone `llamar_a`.
        en_su_prompt = ("le estás devolviendo la llamada a Prueba" in prompt1 and "«dile que ya voy»" in prompt1
                        and "{" not in prompt1.split("## Esta llamada la hiciste TÚ")[-1])

        # Un `llamando` asigna el callId. Un segundo «contéstale» no marca
        # (`ya_la_tengo`); el `fin` de otra llamada que suene no suelta la devuelta.
        await r._del_motor({"t": "llamando", "callId": "SAL1", "a": AJENO, "aparatos": 1})
        ok2, texto2, motivo2 = await r.contestar_la_que_suena("", "dile que ya voy")
        suena(r, "OTRA1", de="573001110000@s.whatsapp.net", nombre="Otra")
        await r._del_motor({"t": "fin", "callId": "OTRA1", "motivo": "timeout"})
        una_vez = (not ok2 and motivo2 == "ya_la_tengo" and texto2 == "Ya le estoy llamando a Prueba."
                   and len(marcadas(r)) == 1 and getattr(r, "_llamada_en_curso", None) is cabeza1
                   and getattr(r, "_id_llamada_en_curso", "") == "SAL1")

        # Si no contesta, se avisa una sola vez: el encargo va como recado sin enviar,
        # sin el aviso de `perdidas`. Otro «contéstale» no marca: ya se devolvió.
        await r._del_motor({"t": "fin", "callId": "SAL1", "motivo": "timeout"})
        await asyncio.sleep(0.1)
        await r._del_motor({"t": "fin", "callId": "SAL1", "motivo": "timeout"})
        await asyncio.sleep(0.1)
        ok3, _texto3, motivo3 = await r.contestar_la_que_suena("Prueba", "")
        no_contesto = (avisados == ["Le devolví la llamada a Prueba y no contestó. ¿Quieres que se lo escriba?"]
                       and recados == ["dile que ya voy"] and not escritos
                       and getattr(r, "_llamada_en_curso", None) is None
                       and not ok3 and motivo3 == "ya_no_suena" and len(marcadas(r)) == 1)
        dicho3, recados3 = list(avisados), list(recados)
        avisados.clear()
        recados.clear()

        # Si contesta, es una llamada normal, sin aviso de «no contestó».
        r4 = router_con_perdidas()
        suena(r4, "COLGO4")
        await r4._del_motor({"t": "fin", "callId": "COLGO4", "motivo": "timeout"})
        ok4 = (await r4.contestar_la_que_suena("", ""))[0]
        await r4._del_motor({"t": "llamando", "callId": "SAL4", "a": AJENO, "aparatos": 1})
        await r4._del_motor({"t": "contestada", "callId": "SAL4"})
        await r4._del_motor({"t": "fin", "callId": "SAL4", "motivo": "terminate"})
        await asyncio.sleep(0.1)
        contesto = (ok4 and not avisados and not escritos and len(marcadas(r4)) == 1
                    and getattr(r4, "_llamada_en_curso", None) is None)

        # Un @lid sin número se marca entero, sin aparato: lo traduce el motor. Sus dígitos nunca
        # son un teléfono; `perdidas` lo apunta por el lid.
        lid5 = "10203040506070@lid"
        r5 = router_con_perdidas()
        suena(r5, "COLGO5", de="10203040506070:12@lid", nombre="Sinnumero")
        await r5._del_motor({"t": "fin", "callId": "COLGO5", "motivo": "timeout"})
        linea5 = r5.quien_acaba_de_colgar()
        ok5, texto5, motivo5 = await r5.contestar_la_que_suena("Sinnumero", "dile que ya voy")
        await asyncio.sleep(0.05)   # la orden de marcar sale en su propia tarea
        cabeza5 = getattr(r5, "_llamada_en_curso", None)
        sin_numero = (linea5 == ["Sinnumero (hace 0 s)"] and ok5 and motivo5 == "devuelta"
                      and marcadas(r5) == [{"t": "llamar", "numero": lid5}]
                      and getattr(cabeza5, "chat_id", "") == lid5
                      and getattr(cabeza5, "nombre", "") == "Sinnumero"
                      and lid5 in r5._perdidas.devueltas
                      and "10203040506070@s.whatsapp.net" not in r5._perdidas.devueltas)

        # Cogida en otro aparato (`accepted_elsewhere`) o rechazada (`rejected`), no se devuelve:
        # ni marca ni avisa. Su «contéstale» escribe, no llama.
        r6 = router_con_perdidas()
        suena(r6, "COLGO6")
        await r6._del_motor({"t": "fin", "callId": "COLGO6", "motivo": "accepted_elsewhere"})
        linea6 = r6.quien_acaba_de_colgar()
        ok6, _texto6, motivo6 = await r6.contestar_la_que_suena("Prueba", "dile que ya voy")
        r6b = router_con_perdidas()
        suena(r6b, "COLGO6B")
        ok6b = (await r6b.contestar_la_que_suena("", "dile que ya voy"))[0]
        await r6b._del_motor({"t": "fin", "callId": "COLGO6B", "motivo": "accepted_elsewhere"})
        await asyncio.sleep(0.1)
        r6c = router_con_perdidas()
        suena(r6c, "COLGO6C")
        await r6c._del_motor({"t": "fin", "callId": "COLGO6C", "motivo": "rejected"})
        linea6c = r6c.quien_acaba_de_colgar()
        ok6c, _texto6c, motivo6c = await r6c.contestar_la_que_suena("Prueba", "dile que estoy en una reunión")
        la_cogio_el = (linea6 == [] and not ok6 and motivo6 == "ya_no_suena" and not marcadas(r6)
                       and ok6b and not marcadas(r6b) and not avisados
                       and linea6c == [] and not ok6c and motivo6c == "ya_no_suena" and not marcadas(r6c))

        # Si después escribió, la línea lo indica: en modo personal Atlas no lo ve y «contéstale»
        # lo contesta. Pasa por `_ev_message`, que aplica el corte.
        r7 = router_con_perdidas()
        r7._repartir = lambda evento: None
        suena(r7, "ESC1")
        await r7._del_motor({"t": "fin", "callId": "ESC1", "motivo": "timeout"})
        linea7a = r7.quien_acaba_de_colgar()
        r7._ev_message({"chat": AJENO, "text": "te llamé, ¿puedes hablar?", "from_me": False,
                        "is_self_chat": False, "timestamp": time.time()})
        linea7b = r7.quien_acaba_de_colgar()
        escribio = (linea7a == ["Prueba (hace 0 s)"]
                    and linea7b == ["Prueba (hace 0 s; después hubo mensajes en su chat)"])

        # Sin aviso no hay devolución: si los avisos están apagados o no salió,
        # la llamada no sale en la línea ni se devuelve.
        r8 = router_con_perdidas()
        suena(r8, "SINAV", avisada=False)
        await r8._del_motor({"t": "fin", "callId": "SINAV", "motivo": "timeout"})
        linea8 = r8.quien_acaba_de_colgar()
        ok8, _texto8, motivo8 = await r8.contestar_la_que_suena("Prueba", "dile que ya voy")
        sin_aviso = linea8 == [] and not ok8 and motivo8 == "ya_no_suena" and not marcadas(r8)

        # Con el aviso real la llamada queda devolvible: sirve «te está llamando» y
        # «ya colgó», que sale si acaba mientras se redacta el primero.
        _conf.avisar_llamadas = lambda: True
        r9 = router_con_perdidas()
        suena(r9, "AVI1", avisada=False)
        await asyncio.sleep(0.1)
        await r9._del_motor({"t": "fin", "callId": "AVI1", "motivo": "timeout"})
        linea9a = r9.quien_acaba_de_colgar()
        r9b = router_con_perdidas()
        suena(r9b, "AVI2", avisada=False)
        r9b._ev_call_engine({"payload": {"t": "fin", "callId": "AVI2", "motivo": "timeout"}}, reenviar=False)
        await asyncio.sleep(0.1)
        linea9b = r9b.quien_acaba_de_colgar()
        _conf.avisar_llamadas = lambda: False
        dichos9 = list(avisados)
        aviso_de_verdad = (linea9a == ["Prueba (hace 0 s)"] and linea9b == ["Prueba (hace 0 s)"]
                           and [a[:24] for a in dichos9] == ["Te está llamando Prueba ", "Te acaba de llamar Prueb"])
        avisados.clear()
        recados.clear()

        # Con homónimos recién colgados, «Juan» pregunta (`cual`); «Juan Pérez» casa
        # entero y se devuelve a él, aunque suene Juan Gómez.
        juan_p, juan_g = "573001112201@s.whatsapp.net", "573001112202@s.whatsapp.net"
        r10 = router_con_perdidas()
        suena(r10, "JP1", de=juan_p, nombre="Juan Pérez")
        await r10._del_motor({"t": "fin", "callId": "JP1", "motivo": "timeout"})
        suena(r10, "JG1", de=juan_g, nombre="Juan Gómez")
        await r10._del_motor({"t": "fin", "callId": "JG1", "motivo": "timeout"})
        ok10a, texto10a, motivo10a = await r10.contestar_la_que_suena("Juan", "dile que mañana le pago")
        marcadas10a = list(marcadas(r10))
        ok10b = (await r10.contestar_la_que_suena("Juan Pérez", "dile que mañana le pago"))[0]
        r10c = router_con_perdidas()
        suena(r10c, "JP2", de=juan_p, nombre="Juan Pérez")
        await r10c._del_motor({"t": "fin", "callId": "JP2", "motivo": "timeout"})
        suena(r10c, "JG2", de=juan_g, nombre="Juan Gómez")
        ok10c = (await r10c.contestar_la_que_suena("Juan Pérez", "dile que mañana le pago"))[0]
        await asyncio.sleep(0.05)   # la orden de marcar sale en su propia tarea
        cogidas10c = [o for o in r10c.motor_llamadas.ordenes if o.get("t") == "contestar"]
        homonimos = (not ok10a and motivo10a == "cual" and "Juan Pérez" in texto10a
                     and "Juan Gómez" in texto10a and not marcadas10a
                     and ok10b and marcadas(r10) == [{"t": "llamar", "numero": "573001112201"}]
                     and ok10c and marcadas(r10c) == [{"t": "llamar", "numero": "573001112201"}]
                     and not cogidas10c)

        # Un `llamada_fallida` sin `callId` cuenta como intento, sin enviar el encargo.
        # Un nuevo «llámalo» lo reintenta en vez de contestar que ya colgó.
        r11 = router_con_perdidas()
        suena(r11, "FALL1")
        await r11._del_motor({"t": "fin", "callId": "FALL1", "motivo": "timeout"})
        ok11 = (await r11.contestar_la_que_suena("Prueba", "dile que ya voy"))[0]
        await r11._del_motor({"t": "fin", "motivo": "llamada_fallida"})
        await asyncio.sleep(0.1)
        dicho11, recados11 = list(avisados), list(recados)
        ok11b, _texto11b, motivo11b = await r11.contestar_la_que_suena("Prueba", "dile que ya voy")
        await asyncio.sleep(0.05)   # la orden de marcar sale en su propia tarea
        no_salio = (ok11 and dicho11 == ["Intenté devolverle la llamada a Prueba, pero no salió: WhatsApp no "
                                         "dejó hacer la llamada. ¿Quieres que se lo escriba?"]
                    and recados11 == ["dile que ya voy"]
                    and ok11b and motivo11b == "devuelta" and len(marcadas(r11)) == 2 and not escritos)
        avisados.clear()
        recados.clear()
    finally:
        (_conf.modo, _conf.avisar_llamadas, _nucleo.Atendedora,
         _llamadas.revisar, _avisos.CanalAdmin.avisar) = reales

    return [
        ("ya colgó: «contéstale» le devuelve la llamada (marca su teléfono, cabeza de devuelta con el encargo)",
         devuelta, "línea=%s · ok=%s %r (%s) · marcó=%s · devuelta=%s · encargo=%r"
         % (linea1, ok1, texto1, motivo1, marcadas(r), getattr(cabeza1, "devuelta", None),
            getattr(cabeza1, "encargo", None))),
        ("y su prompt dice que le devuelve la llamada, con el encargo",
         en_su_prompt, prompt1.split("## Esta llamada la hiciste TÚ")[-1][:160].replace("\n", " ")
         if prompt1 else "sin prompt"),
        ("y `perdidas` la apunta como devuelta (sin contarla entre las suyas): no la devuelve otra vez",
         apuntada, "devueltas=%s" % r._perdidas.devueltas),
        ("un segundo «contéstale» no marca otra vez, y el `fin` de otra no la suelta",
         una_vez, "ok=%s %r (%s) · marcadas=%d · id=%r"
         % (ok2, texto2, motivo2, len(marcadas(r)), getattr(r, "_id_llamada_en_curso", None))),
        ("si no contesta, se le dice una vez con el encargo, sin el «vi que llamaste» de perdidas",
         no_contesto, "avisos=%s · recados=%s · escrito al contacto=%s · después=%s"
         % (dicho3, recados3, escritos, motivo3)),
        ("si contesta, llamada normal: ningún aviso",
         contesto, "ok=%s · avisos=%s · marcadas=%d" % (ok4, avisados, len(marcadas(r4)))),
        ("sin su teléfono se le devuelve por su @lid (entero y sin aparato, nunca sus dígitos como teléfono), "
         "y la línea la ofrece (LID1)",
         sin_numero, "línea=%s · ok=%s %r (%s) · marcó=%s · cabeza=%r/%r · devueltas=%s"
         % (linea5, ok5, texto5, motivo5, marcadas(r5), getattr(cabeza5, "chat_id", None),
            getattr(cabeza5, "nombre", None), list(r5._perdidas.devueltas))),
        ("la que cogió o rechazó él en su teléfono no se devuelve (ni pedida ni en la carrera)",
         la_cogio_el, "línea=%s/%s · %s/%s · marcó=%s/%s/%s"
         % (linea6, linea6c, motivo6, motivo6c, marcadas(r6), marcadas(r6b), marcadas(r6c))),
        ("si después hubo mensajes en su chat, la línea lo dice",
         escribio, "antes=%s · después=%s" % (linea7a, linea7b)),
        ("sin aviso de esa llamada, ni línea ni devolución",
         sin_aviso, "línea=%s · %s · marcó=%s" % (linea8, motivo8, marcadas(r8))),
        ("el aviso de verdad («te está llamando» o «ya colgó») la deja devolvible",
         aviso_de_verdad, "líneas=%s/%s · avisos=%s" % (linea9a, linea9b, dichos9)),
        ("homónimos: «Juan» pregunta cuál; «Juan Pérez» se la devuelve a él aunque suene Juan Gómez",
         homonimos, "%r (%s) · marcó=%s/%s · cogió=%s"
         % (texto10a, motivo10a, marcadas(r10), marcadas(r10c), cogidas10c)),
        ("la devuelta que no llegó a salir se cuenta como intento, y se puede reintentar",
         no_salio, "avisos=%s · recados=%s · otra vez=%s · marcadas=%d"
         % (dicho11, recados11, motivo11b, len(marcadas(r11)))),
    ]


async def _recados_de_llamada_llamar1(bucle) -> list:
    """Comprueba el recado de llamada: entre llamadas, Atlas decide si volver a llamar, escribir,
    esperar o dejarlo.
    """
    from modulos.whatsapp import configuracion as _conf
    from modulos.whatsapp import llamadas_nucleo as _nucleo
    from modulos.whatsapp import llamadas as _llamadas
    from modulos.whatsapp import avisos as _avisos
    from modulos.whatsapp import agenda as _agenda
    from modulos.whatsapp import router as _rt
    import core.tunnel_server as _tunel

    eventos, avisados, guardados, apuntados = [], [], [], []
    modo = {"v": "personal"}
    OTRO = "570000000099@s.whatsapp.net"
    ORIGEN = {"channel": "gui", "chat_id": None}

    class Fingida:
        def __init__(self):
            self.vistos, self.cerebro, self.enviar_al_motor = [], None, None
            self.en_llamada = self.contesto = False

        async def atender_mensaje(self, m):
            self.vistos.append(m.get("t"))
            if m.get("t") == "contestada":
                self.contesto = True

    async def avisar(self, contexto, respaldo=None, sobre=None, recado=None, **k):
        avisados.append(respaldo or contexto)
        return True

    def encolar(tipo, texto, datos=None):
        eventos.append((tipo, texto, dict(datos or {})))
        return True

    class Agente:
        """Agente de contactos de prueba: solo resuelve a la persona. `atender` no hace nada."""

        def __init__(self):
            self.pedidos = []

        async def _resolver_destinatario(self, nombre, chat_id, que_pidio, contexto="", recado="", accion=""):
            # Guarda lo pendiente si pregunta «¿a cuál?»: el recado o la acción pedida.
            self.pedidos.append((nombre, que_pidio, recado, accion))
            if _agenda.plano(nombre) in ("prueba", "daya"):
                return AJENO, "Prueba", None, ["prueba"]
            return None

        async def atender(self, *a, **k):
            return None

    def router():
        r = _router(bucle)
        r.agente = Agente()
        return r

    def marcadas(r):
        return [o for o in r.motor_llamadas.ordenes if o.get("t") == "llamar"]

    def de_tipo(tipo):
        return [e for e in eventos if e[0] == tipo]

    def recado_de(r):
        return next(iter(r._recados_de_llamada().values()), {})

    async def hasta(condicion, tope=4.0):
        fin = time.monotonic() + tope
        while time.monotonic() < fin:
            if condicion():
                return True
            await asyncio.sleep(0.02)
        return condicion()

    async def sin_respuesta(r, cual, motivo="timeout"):
        """Simula una llamada del recado sin respuesta, con `llamando`, `estado` y `fin` como los
        manda el motor. Vuelve cuando el recado ya la apuntó.
        """
        rec = recado_de(r)
        await hasta(lambda: getattr(r, "_llamada_en_curso", None) is not None)
        await r._del_motor({"t": "llamando", "callId": cual, "a": AJENO, "aparatos": 1})
        await r._del_motor({"t": "estado", "nombre": "ringing", "callId": cual})
        await r._del_motor({"t": "fin", "callId": cual, "motivo": motivo})
        await hasta(lambda: not rec.get("en_llamada") and not rec.get("llamando"))

    nombres_t = ("MINUTOS_ENTRE_LLAMADAS", "MINUTOS_MINIMOS_ENTRE_LLAMADAS", "SEGUNDOS_PARA_EL_FIN_DE_UNA_PEDIDA",
                 "SEGUNDOS_PARA_JUNTAR_LO_QUE_ESCRIBE", "SEGUNDOS_ESPERANDO_EL_ENVIO", "SEGUNDOS_PARA_REVISAR_EL_RECADO")
    tiempos = {k: getattr(_rt, k, None) for k in nombres_t}
    reales = (_conf.modo, _conf.avisar_llamadas, _nucleo.Atendedora, _llamadas.revisar, _avisos.CanalAdmin.avisar,
              _tunel._encolar_evento_del_sistema, almacen.anotar_encargo, almacen.anotar_mensaje,
              almacen.anotar_chat, almacen.chats)
    _conf.modo, _conf.avisar_llamadas = (lambda: modo["v"]), (lambda: False)
    _nucleo.Atendedora, _llamadas.revisar = Fingida, (lambda motor=None: "")
    _avisos.CanalAdmin.avisar = avisar
    _tunel._encolar_evento_del_sistema = encolar
    # Las escrituras en la libreta se apuntan en listas.
    almacen.anotar_encargo = lambda chat, dichos=(): apuntados.append((chat, list(dichos)))
    almacen.anotar_mensaje = lambda chat, quien, texto, **k: guardados.append((chat, quien, texto))
    # La ficha del chat guarda el recado, por si un reinicio lo corta.
    fichas = {}
    almacen.anotar_chat = lambda chat, crear=True, **campos: fichas.setdefault(chat, {}).update(campos)
    almacen.chats = lambda: fichas
    for k, v in (("MINUTOS_ENTRE_LLAMADAS", 0.0), ("MINUTOS_MINIMOS_ENTRE_LLAMADAS", 0.0),
                 ("SEGUNDOS_PARA_EL_FIN_DE_UNA_PEDIDA", 0.4), ("SEGUNDOS_PARA_JUNTAR_LO_QUE_ESCRIBE", 0.05),
                 ("SEGUNDOS_ESPERANDO_EL_ENVIO", 1.0)):
        setattr(_rt, k, v)
    filas = []

    def fila(que, prueba):
        """Ejecuta cada fila aislada: un fallo no arrastra a las demás."""
        try:
            ok, detalle = prueba()
        except Exception as e:
            ok, detalle = False, f"{type(e).__name__}: {e}"
        filas.append((que, bool(ok), detalle))

    async def afila(que, prueba):
        try:
            ok, detalle = await prueba()
        except Exception as e:
            ok, detalle = False, f"{type(e).__name__}: {e}"
        filas.append((que, bool(ok), detalle))

    try:
        # Con «hasta que conteste», cinco llamadas como máximo por recado (la sexta no sale);
        # entre ellas solo llama Atlas, con `del_recado`.
        r1 = router()
        estado1 = {}

        async def cinco_llamadas():
            eventos.clear()
            ok, texto, motivo = await r1.llamar_por_encargo("Prueba", "dile que ya le envié lo que pidió",
                                                            intentos=99, origen=ORIGEN)
            clave = next(iter(r1._recados_de_llamada()), "")
            await sin_respuesta(r1, "R1")
            otra = await r1.llamar_por_encargo("Juandi", del_recado=clave)
            for n in range(2, 6):
                await r1.llamar_por_encargo("Prueba", del_recado=clave)
                await sin_respuesta(r1, f"R{n}")
            sexta = await r1.llamar_por_encargo("Prueba", del_recado=clave)
            rec = r1._recados_de_llamada().get(clave) or {}
            estado1.update(clave=clave, rec=rec, seguimientos=list(de_tipo("seguimiento_del_recado")))
            ok_todo = (ok and motivo == "llamando" and len(marcadas(r1)) == 5 and rec.get("llamadas") == 5
                       and rec.get("tope") == 5 and sexta[0] is False and sexta[2] == "tope"
                       and otra[0] is False and otra[2] == "otra_persona"
                       # Lo pendiente es llamarle, como acción, no un recado escrito.
                       and r1.agente.pedidos == [("Prueba", "llamarle", "",
                                                  "llamarle para decirle: dile que ya le envié lo que pidió")]
                       and not de_tipo("recado_terminado") and not avisados)
            return ok_todo, "ok=%s %r · marcadas=%d · llamadas=%s · sexta=%s · otra=%s · pedidos=%s" % (
                ok, texto, len(marcadas(r1)), rec.get("llamadas"), sexta, otra, r1.agente.pedidos)

        await afila("un recado: cinco llamadas como tope, la sexta no sale, y desde él solo se llama a esa persona",
                    cinco_llamadas)

        # Seguimiento tras cada llamada sin respuesta: diario, llamadas que quedan, lo que puede
        # hacer, su clave y el canal. Sin llamadas, no ofrece otra.
        def seguimiento():
            seg = estado1.get("seguimientos") or []
            primero, ultimo = (seg[0] if seg else ("", "", {})), (seg[-1] if seg else ("", "", {}))
            ok = (len(seg) == 5 and "llamada 1: sonó y no contestó" in primero[1]
                  and "Llevas 1 de 5 llamadas" in primero[1] and "«dile que ya le envié lo que pidió»" in primero[1]
                  and primero[2] == {"origen": ORIGEN, "recado": estado1.get("clave")}
                  and "volver a llamar" in primero[1] and "escribirle tú" in primero[1] and '"dejar": true' in primero[1]
                  and "cuatro veces" in primero[1] and "llamada 5: sonó y no contestó" in ultimo[1]
                  and "volver a llamar" not in ultimo[1] and "escribirle tú" in ultimo[1])
            return ok, "%d seguimientos · primero: %r" % (len(seg), primero[1][:400])

        fila("tras cada llamada sin respuesta, un seguimiento a Atlas con el diario, lo que queda y su clave", seguimiento)

        # Tres mensajes suyos por recado; los de otra persona no cuentan.
        # Entre llamadas, dos minutos por defecto y nunca menos de uno, aunque se pida cero.
        def topes():
            clave, rec = estado1.get("clave"), estado1.get("rec") or {}
            m = [r1.anotar_mensaje_del_recado(clave, "Prueba", f"contéstame ({i})")[0] for i in range(4)]
            ajeno = r1.anotar_mensaje_del_recado(clave, "Juandi", "hola")
            for k in ("MINUTOS_ENTRE_LLAMADAS", "MINUTOS_MINIMOS_ENTRE_LLAMADAS"):
                setattr(_rt, k, tiempos[k])
            try:
                prueba = dict(rec, ultima_llamada=time.time())
                por_defecto = r1._espera_hasta_la_siguiente(prueba, None)
                con_cero = r1._espera_hasta_la_siguiente(prueba, 0)
                con_cinco = r1._espera_hasta_la_siguiente(prueba, 5)
            finally:
                _rt.MINUTOS_ENTRE_LLAMADAS = _rt.MINUTOS_MINIMOS_ENTRE_LLAMADAS = 0.0
            # A otra persona se le dice que no en el mismo acto y no se devuelve (True, ""):
            # no depende solo de la guarda de texto de `send_whatsapp`.
            ok = (m == [True, True, True, False] and ajeno[0] is False and "solo se le escribe a Prueba" in ajeno[1]
                  and rec.get("mensajes") == 3
                  and 115 <= por_defecto <= 120 and 55 <= con_cero <= 60 and 295 <= con_cinco <= 300)
            return ok, "mensajes=%s · otra persona=%s · esperas=%.0f/%.0f/%.0f s" % (
                m, ajeno, por_defecto, con_cero, con_cinco)

        fila("Atlas decide dentro de los topes: tres mensajes por recado, y 2 min entre llamadas (nunca menos de 1)",
             topes)

        # Sin llamadas ni mensajes, el recado se cierra con aviso y queda sin enviar.
        def sin_nada_mas():
            eventos.clear()
            rec = estado1.get("rec") or {}
            r1._despues_de_una_sin_respuesta(rec)
            fin = de_tipo("recado_terminado")
            # `solo_contar`: en el turno del aviso final no vale ninguna orden.
            ok = (len(fin) == 1 and len(eventos) == 1 and "SIN MANDAR" in fin[0][1]
                  and "se acabaron las llamadas (5)" in fin[0][1]
                  and fin[0][2] == {"origen": ORIGEN, "solo_contar": True}
                  and not r1._recados_de_llamada() and not avisados)
            return ok, "eventos=%s" % [(e[0], e[1][:200]) for e in eventos]

        fila("sin llamadas ni mensajes ya, el recado se cierra con un solo aviso y queda SIN MANDAR", sin_nada_mas)

        # Si contesta: un solo aviso «hablaste con…», sin seguimiento.
        async def contesta():
            eventos.clear()
            r = router()
            await r.llamar_por_encargo("Prueba", "dile que mañana paso", origen=ORIGEN)
            await hasta(lambda: getattr(r, "_llamada_en_curso", None) is not None)
            cabeza = r._llamada_en_curso
            await r._del_motor({"t": "llamando", "callId": "C1", "a": AJENO, "aparatos": 1})
            await r._del_motor({"t": "contestada", "callId": "C1"})
            cabeza.ultimo_dicho = "Hola, te llamaba de su parte: mañana pasa."
            cabeza.recados.append({"nota": "dice que mañana no está en casa", "urgente": False})
            await r._del_motor({"t": "fin", "callId": "C1", "motivo": "hangup"})
            await hasta(lambda: bool(de_tipo("recado_terminado")))
            await asyncio.sleep(0.1)
            fin = de_tipo("recado_terminado")
            ok = (len(eventos) == 1 and len(fin) == 1 and "hablaste con Prueba" in fin[0][1]
                  and "mañana no está en casa" in fin[0][1] and "SIN MANDAR" not in fin[0][1]
                  and not avisados and not r._recados_de_llamada()
                  and getattr(cabeza, "pedida", False) and getattr(cabeza, "intento", 0) == 1)
            return ok, "eventos=%s · avisos=%s" % ([(e[0], e[1][:300]) for e in eventos], avisados)

        await afila("si contesta y le habla: un solo aviso, con lo que quedó de la llamada dentro", contesta)

        # En modo personal, lo que escribe esa persona llega a Atlas solo mientras dure el recado.
        # Lo de otra persona no llega, ni con el recado cerrado.
        async def personal():
            eventos.clear()
            guardados.clear()
            modo["v"] = "personal"
            r = router()
            r._repartir = lambda evento: None
            r._admin_en_vuelo, r._ficheros_en_vuelo = set(), set()
            await r.llamar_por_encargo("Prueba", "dile que me llame", en_minutos=60, origen=ORIGEN)

            def escribe(chat, texto, mid):
                r._ev_message({"chat": chat, "text": texto, "from_me": False, "is_self_chat": False,
                               "timestamp": time.time(), "message_id": f"LLAMAR1-{mid}-{time.time()}"})

            escribe(AJENO, "¿quién me llamaba?", 1)
            escribe(AJENO, "dime", 2)
            escribe(OTRO, "hola", 3)
            await hasta(lambda: bool(eventos))
            await asyncio.sleep(0.15)
            le_llego = list(eventos)
            r.dejar_el_recado("Prueba")
            escribe(AJENO, "¿hola?", 4)
            await asyncio.sleep(0.2)
            ok = (len(le_llego) == 1 and le_llego[0][0] == "seguimiento_del_recado"
                  and "TE ESCRIBIÓ (RECADO ABIERTO)" in le_llego[0][1]
                  and "«¿quién me llamaba?» / «dime»" in le_llego[0][1] and "modo personal" in le_llego[0][1]
                  and le_llego[0][2].get("recado") and len(eventos) == 1
                  and [g[2] for g in guardados] == ["¿quién me llamaba?", "dime"] and not marcadas(r))
            return ok, "eventos=%s · guardados=%s" % ([(e[0], e[1][:300]) for e in eventos], guardados)

        await afila("modo personal: lo que escribe esa persona le llega a Atlas solo durante el recado (y no lo de otros)",
                    personal)

        # En modo completo contesta el agente del chat con el recado en su instrucción. Un solo
        # aviso si la respuesta lo lleva; si no, queda en el diario.
        async def completo():
            eventos.clear()
            modo["v"] = "completo"
            r = router()
            await r.llamar_por_encargo("Prueba", "dile que ya le envié lo que pidió", en_minutos=60, origen=ORIGEN)
            r._al_agente_del_chat({"chat": AJENO, "text": "hola, ¿me llamabas?", "from_me": False,
                                   "is_self_chat": False, "timestamp": time.time(), "message_id": "LLAMAR1-C"})
            await asyncio.sleep(0.1)
            sin_evento = not eventos
            diario = list(recado_de(r).get("diario") or [])
            para_el = r.recado_para_el_agente(AJENO)
            para_otro = r.recado_para_el_agente(OTRO)
            # Si la respuesta no lo lleva, Atlas lo decide en su repaso; si lo lleva, el recado
            # está dado.
            no_lo_lleva = r.recado_dado_por_escrito(AJENO, "Hola, dime en qué te ayudo.")
            seguimiento = [e for e in eventos if e[0] == "seguimiento_del_recado"]
            diario_luego = list(recado_de(r).get("diario") or [])
            repaso = (recado_de(r).get("tareas") or {}).get("repaso")
            lo_lleva = r.recado_dado_por_escrito(AJENO, "Sí, te llamaba: dice que ya te envió lo que pidió.")
            fin = de_tipo("recado_terminado")
            ok = (sin_evento and any("escribió: «hola, ¿me llamabas?»" in d for d in diario)
                  and "«dile que ya le envié lo que pidió»" in para_el and para_otro == ""
                  and no_lo_lleva is False and not seguimiento and repaso is not None
                  and any("sin el recado" in d for d in diario_luego)
                  and lo_lleva is True and len(eventos) == 1 and len(fin) == 1
                  and "por escrito" in fin[0][1] and "SIN MANDAR" not in fin[0][1])
            return ok, "diario=%s · para él=%r · eventos=%s" % (diario, para_el[:160], [e[1][:200] for e in eventos])

        await afila("modo completo: el agente de su chat lleva el recado; si lo da, se cierra con un aviso, y si no, "
                    "lo decide Atlas", completo)

        # En modo personal, el recado coge la llamada de la persona sin avisar a Atlas.
        # Si hablan, una sola notificación; la llamada puesta antes no sale.
        async def su_llamada():
            eventos.clear()
            avisados.clear()
            modo["v"] = "personal"
            r = router()
            await r.llamar_por_encargo("Prueba", "dile que ya llegó el paquete", en_minutos=60, origen=ORIGEN)
            # Con el aviso de que suena activado.
            # Apagado, «no avisar» se cumple aunque la rama del recado no se ejecute.
            _conf.avisar_llamadas = lambda: True
            try:
                r._ev_call_engine({"payload": {"t": "entra", "callId": "SUYA1", "de": AJENO, "nombre": "Prueba",
                                               "conocido": True, "contesta": False, "insiste": False}},
                                  reenviar=False)
            finally:
                _conf.avisar_llamadas = lambda: False
            await hasta(lambda: any(o.get("t") == "contestar" for o in r.motor_llamadas.ordenes))
            cabeza = getattr(r, "_llamada_en_curso", None)
            try:
                prompt = cabeza.instrucciones() if cabeza is not None else ""
            except Exception as e:
                prompt = f"(no se pudo armar: {type(e).__name__}: {e})"
            await r._del_motor({"t": "contestada", "callId": "SUYA1", "tarde": True})
            if cabeza is not None:
                cabeza.ultimo_dicho = "Hola, justo te buscaba: ya llegó el paquete."
            await r._del_motor({"t": "fin", "callId": "SUYA1", "motivo": "hangup"})
            await hasta(lambda: bool(de_tipo("recado_terminado")))
            fin = de_tipo("recado_terminado")
            ok = ({"t": "contestar", "callId": "SUYA1"} in r.motor_llamadas.ordenes
                  and getattr(cabeza, "te_llama", False) and "Esta llamada es la respuesta a tu recado" in prompt
                  and "«dile que ya llegó el paquete»" in prompt and not avisados and not marcadas(r)
                  and len(fin) == 1 and "hablaste con Prueba" in fin[0][1] and len(eventos) == 1)
            return ok, "órdenes=%s · avisos=%s · eventos=%s · prompt=%r" % (
                [o.get("t") for o in r.motor_llamadas.ordenes], avisados, [e[1][:160] for e in eventos],
                prompt.split("## Esta llamada")[-1][:160])

        await afila("si llama esa persona con el recado abierto, Atlas la coge con el recado (también en modo personal)",
                    su_llamada)

        # Envía y luego llama; si el envío no sale, no llama y avisa una vez.
        async def tras_enviar():
            eventos.clear()
            r = router()
            no_salio = bucle.create_future()
            no_salio.set_result(False)
            ok_a = (await r.llamar_por_encargo("Prueba", "dile que ya le envié las fotos", antes=no_salio,
                                               origen=ORIGEN))[0]
            await hasta(lambda: bool(de_tipo("recado_terminado")))
            await asyncio.sleep(0.1)
            sin_llamar, fin = marcadas(r), de_tipo("recado_terminado")
            r2 = router()
            salio = bucle.create_future()
            salio.set_result(True)
            await r2.llamar_por_encargo("Prueba", "dile que ya le envié las fotos", antes=salio, origen=ORIGEN)
            await hasta(lambda: bool(marcadas(r2)))
            ok = (ok_a and sin_llamar == [] and len(fin) == 1 and "no salió" in fin[0][1]
                  and "SIN MANDAR" in fin[0][1] and len(marcadas(r2)) == 1)
            return ok, "marcó sin envío=%s · aviso=%s · marcó con envío=%d" % (
                sin_llamar, [e[1][:200] for e in fin], len(marcadas(r2)))

        await afila("envíale esto y luego llámala: si el envío no sale, no llama y se le dice una vez", tras_enviar)

        # Con recado abierto, perdidas no devuelve sola esa llamada perdida (en modo completo sí).
        # Va al diario y la decide Atlas.
        async def perdida():
            eventos.clear()
            modo["v"] = "completo"
            r = router()
            await r.llamar_por_encargo("Prueba", "dile que me llame", en_minutos=60, origen=ORIGEN)
            r._llego_una_perdida({"t": "perdida", "de": AJENO, "callId": "PERD1", "motivo": "timeout",
                                  "hace_seg": 0})
            await asyncio.sleep(0.1)
            rec = recado_de(r)
            ok = (r._perdidas.cuantas_devueltas == 0 and not marcadas(r)
                  and any("te llamó y no se cogió" in d for d in rec.get("diario") or [])
                  and len(de_tipo("seguimiento_del_recado")) == 1)
            return ok, "devueltas=%s · diario=%s · eventos=%d" % (
                r._perdidas.cuantas_devueltas, rec.get("diario"), len(eventos))

        await afila("una perdida de esa persona con el recado abierto no la devuelve perdidas: la decide Atlas", perdida)

        # Los recados de una saliente (p. ej. la devolución de una perdida)
        # dicen que llamó Atlas.
        async def quien_llamo():
            avisados.clear()
            r = router()
            saliente = _llamadas.CabezaDeLlamada(AJENO, "Prueba")
            saliente._saliente = True
            saliente.recados.append({"nota": "pasa mañana"})
            entrante = _llamadas.CabezaDeLlamada(AJENO, "Prueba")
            entrante.recados.append({"nota": "pasa mañana"})
            r._contar_los_recados(saliente)
            await hasta(lambda: len(avisados) >= 1)
            r._contar_los_recados(entrante)
            await hasta(lambda: len(avisados) >= 2)
            ok = (avisados == ["Hablé con Prueba por teléfono. pasa mañana", "Te llamó Prueba. pasa mañana"])
            return ok, "avisos=%s" % avisados

        await afila("los recados de una saliente dicen que llamó Atlas, no «te llamó»", quien_llamo)

        # Cabeza de una llamada pedida por un recado. Desde la segunda se sabe que se le estaba
        # llamando; la cabeza de quien llama responde al recado.
        def cabeza():
            def prompt(te_llama=False, **k):
                c = _llamadas.CabezaDeLlamada(AJENO, "Prueba", encargo="dile que ya salgo", **k)
                if te_llama:
                    c.te_llama = True
                return c.instrucciones()

            def trozo(p):
                return p.split("## Esta llamada")[-1]

            uno, dos = prompt(pedida=True, intento=1), prompt(pedida=True, intento=2)
            suya = prompt(pedida=True, te_llama=True)
            ok = ("## Esta llamada la hiciste TÚ, porque" in uno and "«dile que ya salgo»" in uno
                  and "es la llamada 2" in dos and "es la llamada" not in uno
                  and "Esta llamada es la respuesta a tu recado" in suya
                  and all("{" not in trozo(p) and "\n\n\n" not in trozo(p) for p in (uno, dos, suya)))
            return ok, "uno=%r · dos=%r" % (trozo(uno)[:200], trozo(dos)[:260])

        fila("la cabeza de la llamada pedida: la hizo ella, la segunda sabe que le estaba llamando, y la suya", cabeza)

        # Una línea por recado abierto, con cuántas llamadas y cuándo toca la próxima.
        async def lo_de_ahora():
            r = router()
            await r.llamar_por_encargo("Prueba", "dile que ya salgo", en_minutos=30, origen=ORIGEN)
            linea = r.recados_abiertos()
            r.dejar_el_recado("Prueba")
            ok = (len(linea) == 1 and linea[0].startswith("Prueba («dile que ya salgo»: 0 de 5 llamadas")
                  and "próxima llamada hacia las" in linea[0] and r.recados_abiertos() == [])
            return ok, "línea=%s" % linea

        await afila("lo de ahora dice el recado abierto: cuántas llamadas y cuándo toca la próxima", lo_de_ahora)

        # Voz ocupada (clase del motor): no gasta una de las cinco llamadas y se vuelve a marcar
        # sin preguntar a Atlas. `sin_whatsapp` cierra el recado.
        async def voz_ocupada():
            eventos.clear()
            r = router()
            await r.llamar_por_encargo("Prueba", "dile que ya salgo", origen=ORIGEN)
            rec = recado_de(r)
            await hasta(lambda: getattr(r, "_llamada_en_curso", None) is not None)
            await r._del_motor({"t": "fin", "motivo": "llamada_fallida", "clase": "voz_ocupada",
                                "porque": "Atlas ya esta en otra llamada"})
            await hasta(lambda: len(marcadas(r)) == 2, tope=6.0)
            ocupada = (len(marcadas(r)), rec.get("llamadas"), rec.get("ocupada"),
                       [e for e in eventos if e[0] == "seguimiento_del_recado"])
            r.dejar_el_recado("Prueba")
            r2 = router()
            await r2.llamar_por_encargo("Prueba", "dile que ya salgo", origen=ORIGEN)
            rec2 = recado_de(r2)
            await hasta(lambda: getattr(r2, "_llamada_en_curso", None) is not None)
            await r2._del_motor({"t": "fin", "motivo": "llamada_fallida", "clase": "sin_whatsapp",
                                 "porque": "ese numero no tiene WhatsApp"})
            await hasta(lambda: rec2.get("estado") == "cerrado")
            ok = (ocupada[0] == 2 and ocupada[1] == 1 and ocupada[2] == 1 and not ocupada[3]
                  and rec2.get("estado") == "cerrado" and len(marcadas(r2)) == 1
                  and "no se le puede llamar por WhatsApp" in str(rec2.get("como")))
            return ok, "marcadas=%d llamadas=%s ocupada=%s seguimientos=%d · sin WhatsApp: %s" % (
                ocupada[0], ocupada[1], ocupada[2], len(ocupada[3]), rec2.get("como"))

        await afila("la voz ocupada (por la clase del motor) no gasta llamada; sin WhatsApp cierra el recado",
                    voz_ocupada)

        # Un `fin` ajeno, con la llamada del recado aún sin `callId`, no es el suyo:
        # no cuenta como «no contestó» ni suelta la cabeza que marca.
        async def fin_de_otra():
            eventos.clear()
            r = router()
            await r.llamar_por_encargo("Prueba", "dile que ya salgo", origen=ORIGEN)
            rec = recado_de(r)
            await hasta(lambda: getattr(r, "_llamada_en_curso", None) is not None)
            cabeza = r._llamada_en_curso
            await r._del_motor({"t": "fin", "callId": "DE-OTRA", "motivo": "timeout"})
            await asyncio.sleep(0.1)
            antes = (rec.get("en_llamada"), rec.get("fin"), getattr(r, "_llamada_en_curso", None) is cabeza,
                     list(eventos))
            await sin_respuesta(r, "LA-SUYA")
            ok = (antes[0] is True and antes[1] is None and antes[2] and not antes[3]
                  and rec.get("callId") == "LA-SUYA" and any("llamada 1: sonó y no contestó" in d
                                                             for d in rec.get("diario") or []))
            r.dejar_el_recado("Prueba")
            return ok, "tras el fin ajeno: en_llamada=%s fin=%s misma cabeza=%s eventos=%d · diario=%s" % (
                antes[0], antes[1], antes[2], len(antes[3]), rec.get("diario"))

        await afila("el fin de otra llamada no es el de la del recado mientras esta no sabe su callId", fin_de_otra)

        # Sin `callId` a los 90 s no se cuelga a ciegas, porque colgaría otra llamada.
        # Con `callId`, solo se cuelga esa.
        async def colgar_a_ciegas():
            eventos.clear()
            r = router()
            await r.llamar_por_encargo("Prueba", "dile que ya salgo", origen=ORIGEN)
            rec = recado_de(r)
            # Sin `fin`, la espera suelta la cabeza a los ~3 s de su plazo (`_al_acabar_una_del_recado`).
            await hasta(lambda: not rec.get("en_llamada") and rec.get("llamadas") == 1, tope=8.0)
            sin_id = [o for o in r.motor_llamadas.ordenes if o.get("t") == "colgar"]
            await r.llamar_por_encargo("Prueba", del_recado=rec.get("clave"))
            await hasta(lambda: getattr(r, "_llamada_en_curso", None) is not None)
            await r._del_motor({"t": "llamando", "callId": "CON-ID", "a": AJENO, "aparatos": 1})
            await hasta(lambda: any(o.get("t") == "colgar" for o in r.motor_llamadas.ordenes), tope=3.0)
            con_id = [o for o in r.motor_llamadas.ordenes if o.get("t") == "colgar"]
            r.dejar_el_recado("Prueba")
            ok = not sin_id and len(con_id) >= 1 and all(o.get("callId") == "CON-ID" for o in con_id)
            return ok, "sin callId: %s · con callId: %s" % (sin_id, con_id)

        await afila("a los 90 s sin callId no se cuelga a ciegas; con él, solo esa", colgar_a_ciegas)

        # Si la persona llama, se quita la llamada puesta; la de Atlas después sale.
        # Si llama con Atlas en otra, su perdida le llega a Atlas.
        async def la_que_estaba_puesta():
            eventos.clear()
            modo["v"] = "personal"
            r = router()
            r._repartir = lambda evento: None
            r._admin_en_vuelo, r._ficheros_en_vuelo = set(), set()
            await r.llamar_por_encargo("Prueba", "dile que ya salgo", en_minutos=60, origen=ORIGEN)
            rec = recado_de(r)
            r._ev_message({"chat": AJENO, "text": "¿quién me llamó?", "from_me": False, "is_self_chat": False,
                           "timestamp": time.time(), "message_id": f"LLAMAR1-R17-{time.time()}"})
            await asyncio.sleep(0.05)
            quitada = (rec.get("llamando"), any("ya no se hace" in d for d in rec.get("diario") or []))
            otra = await r.llamar_por_encargo("Prueba", en_minutos=30, del_recado=rec.get("clave"))
            r.dejar_el_recado("Prueba")
            r2 = router()
            await r2.llamar_por_encargo("Prueba", "dile que ya salgo", en_minutos=60, origen=ORIGEN)
            rec2 = recado_de(r2)
            r2._llamada_en_curso = object()            # Atlas, en otra llamada
            r2._ev_call_engine({"payload": {"t": "entra", "callId": "SUYA-OCUPADO", "de": AJENO, "nombre": "Prueba",
                                            "conocido": True, "contesta": False, "insiste": False}},
                               reenviar=False)
            r2._llamada_en_curso = None
            eventos.clear()
            r2._llego_una_perdida({"t": "perdida", "de": AJENO, "callId": "SUYA-OCUPADO", "motivo": "timeout",
                                   "hace_seg": 0})
            seg2 = [e for e in eventos if e[0] == "seguimiento_del_recado"]
            r2.dejar_el_recado("Prueba")
            ok = (quitada == (False, True) and otra[0] is True and otra[2] == "llamando"
                  and len(seg2) == 1 and rec2.get("llamando") is False)
            return ok, "quitada=%s · otra=%s · su llamada estando ocupado → seguimientos=%d" % (quitada, otra, len(seg2))

        await afila("lo que ella hace quita la llamada puesta, y la que pide Atlas sale; su llamada en otra llega",
                    la_que_estaba_puesta)

        # Dejarlo con el teléfono sonando cuelga por su `callId`
        # y no envía un segundo aviso al acabar.
        async def dejalo_sonando():
            eventos.clear()
            avisados.clear()
            r = router()
            await r.llamar_por_encargo("Prueba", "dile que ya salgo", origen=ORIGEN)
            rec = recado_de(r)
            await hasta(lambda: getattr(r, "_llamada_en_curso", None) is not None)
            await r._del_motor({"t": "llamando", "callId": "SONANDO", "a": AJENO, "aparatos": 1})
            r.dejar_el_recado("Prueba")
            await hasta(lambda: any(o.get("t") == "colgar" for o in r.motor_llamadas.ordenes), tope=1.0)
            colgadas = [o for o in r.motor_llamadas.ordenes if o.get("t") == "colgar"]
            sigue = r._recados_de_llamada().get(rec.get("clave")) is rec
            await r._del_motor({"t": "fin", "callId": "SONANDO", "motivo": "hangup"})
            await hasta(lambda: not r._recados_de_llamada())
            ok = (colgadas[:1] == [{"t": "colgar", "callId": "SONANDO", "motivo": "el recado se cerró mientras sonaba"}]
                  and sigue and not r._recados_de_llamada() and not avisados and len(de_tipo("recado_terminado")) == 0)
            return ok, "colgar=%s · seguía en la lista hasta su fin=%s · avisos=%s" % (colgadas, sigue, avisados)

        await afila("«déjalo» con el teléfono sonando lo cuelga por su callId, sin segundo aviso", dejalo_sonando)

        # Hablar no equivale a dar el recado: si contestó sin dárselo, no se cierra como dado.
        # Lo decide Atlas con lo hablado delante.
        async def hablo_sin_darlo():
            eventos.clear()
            r = router()
            await r.llamar_por_encargo("Prueba", "dile que ya le envié el contrato firmado", origen=ORIGEN)
            rec = recado_de(r)
            await hasta(lambda: getattr(r, "_llamada_en_curso", None) is not None)
            cabeza = r._llamada_en_curso
            await r._del_motor({"t": "llamando", "callId": "H1", "a": AJENO, "aparatos": 1})
            await r._del_motor({"t": "contestada", "callId": "H1"})
            cabeza.turnos.append({"role": "user", "content": "Prueba (por teléfono): ahora no puedo, voy manejando"})
            cabeza.turnos.append({"role": "assistant", "content": "Tranquila, te escribo luego."})
            cabeza.ultimo_dicho = "Tranquila, te escribo luego."
            await r._del_motor({"t": "fin", "callId": "H1", "motivo": "hangup"})
            await hasta(lambda: bool(eventos))
            seg = de_tipo("seguimiento_del_recado")
            ok = (rec.get("estado") == "abierto" and not de_tipo("recado_terminado") and len(seg) == 1
                  and "no se ve que le dieras el recado" in seg[0][1] and "voy manejando" in seg[0][1])
            r.dejar_el_recado("Prueba")
            return ok, "estado=%s · eventos=%s" % (rec.get("estado"), [(e[0], e[1][-260:]) for e in eventos])

        await afila("si contestó y Atlas no le dio el recado, no se da por dado: decide Atlas con lo hablado",
                    hablo_sin_darlo)

        # Si la persona cuelga antes de cogerla, nada sale del recado: ni se le devuelve sola
        # ni se avisa a Atlas, aunque el recado ya no esté `en_llamada`.
        async def colgo_antes():
            avisados.clear()
            r = router()
            await r.llamar_por_encargo("Prueba", "dile que ya salgo", en_minutos=60, origen=ORIGEN)
            rec = recado_de(r)
            estado = {"callId": "CARRERA", "quien": "Prueba", "encargo": rec["encargo"], "cogida": False,
                      "contado": True, "recado": rec["clave"]}
            await r._devolver_la_que_pidio_coger(estado, "ya había colgado")
            await r._contarle_que_no_se_cogio("Prueba", "ya había colgado", rec["encargo"], recado=rec["clave"])
            await asyncio.sleep(0.05)
            ok = not avisados and not marcadas(r)
            r.dejar_el_recado("Prueba")
            return ok, "avisos=%s · marcadas=%s" % (avisados, marcadas(r))

        await afila("si ella cuelga antes de cogerla, ni se le devuelve sola ni se le cuenta a él aparte", colgo_antes)

        # Si Atlas espera, se le vuelve a preguntar (con tope).
        # Con una llamada puesta, no.
        async def repaso():
            eventos.clear()
            _rt.SEGUNDOS_PARA_REVISAR_EL_RECADO = 0.15
            try:
                r = router()
                await r.llamar_por_encargo("Prueba", "dile que ya salgo", origen=ORIGEN)
                await sin_respuesta(r, "REP1")
                await hasta(lambda: len(de_tipo("seguimiento_del_recado")) >= 3, tope=2.0)
                await asyncio.sleep(0.6)
                seg = de_tipo("seguimiento_del_recado")
                repasos = [e for e in seg if "no ha pasado nada nuevo" in e[1]]
                r.dejar_el_recado("Prueba")
            finally:
                _rt.SEGUNDOS_PARA_REVISAR_EL_RECADO = tiempos["SEGUNDOS_PARA_REVISAR_EL_RECADO"]
            ok = len(repasos) == _rt.REVISIONES_SIN_NOVEDAD and len(seg) == 1 + _rt.REVISIONES_SIN_NOVEDAD
            return ok, "seguimientos=%d (repasos=%d) · último=%r" % (len(seg), len(repasos), seg[-1][1][-200:] if seg else "")

        await afila("si Atlas espera, se le vuelve a preguntar al rato, como mucho tres veces", repaso)

        # Un reinicio a mitad deja lo justo en la ficha del chat: al conectar, el recado se cierra
        # con su aviso, sin mandar. Al cerrarse, la ficha se vacía.
        async def reinicio():
            eventos.clear()
            fichas.clear()
            fichas[AJENO] = {"id": AJENO}
            r = router()
            await r.llamar_por_encargo("Prueba", "dile que ya salgo", en_minutos=60, origen=ORIGEN)
            guardado = dict(fichas[AJENO].get("recado_de_llamada") or {})
            nuevo = router()  # Router nuevo, sin estado en memoria (simula un reinicio).
            _rt._avisar_de_los_recados_cortados(nuevo)
            _rt._avisar_de_los_recados_cortados(nuevo)
            fin = de_tipo("recado_terminado")
            vaciada = fichas[AJENO].get("recado_de_llamada")
            r.dejar_el_recado("Prueba")
            ok = (guardado.get("encargo") == "dile que ya salgo" and guardado.get("origen") == ORIGEN
                  and len(fin) == 1 and "se reinició" in fin[0][1] and "SIN MANDAR" in fin[0][1]
                  and fin[0][2].get("origen") == ORIGEN and vaciada == {})
            return ok, "guardado=%s · avisos=%s · ficha luego=%s" % (
                sorted(guardado), [e[1][:160] for e in fin], vaciada)

        await afila("un reinicio a mitad se le dice: el recado se cierra con su aviso y SIN MANDAR", reinicio)

        # Un fallo interno al llamar no deja el recado en `en_llamada` para siempre:
        # se cierra con su aviso.
        async def fallo_por_dentro():
            eventos.clear()
            r = router()

            def revienta(*a, **k):
                raise RuntimeError("libreta rota")

            r.llamar_a = revienta
            await r.llamar_por_encargo("Prueba", "dile que ya salgo", origen=ORIGEN)
            await hasta(lambda: bool(de_tipo("recado_terminado")))
            fin = de_tipo("recado_terminado")
            ok = len(fin) == 1 and "falló por dentro" in fin[0][1] and not r._recados_de_llamada()
            return ok, "avisos=%s · abiertos=%s" % ([e[1][:200] for e in fin], list(r._recados_de_llamada()))

        await afila("un fallo por dentro al llamar cierra el recado con su aviso, no lo deja colgado", fallo_por_dentro)

        # Dejarlo tras haberlo dado por escrito no lo deja sin mandar.
        async def dado_por_escrito():
            eventos.clear()
            r = router()
            await r.llamar_por_encargo("Prueba", "dile que ya le envié el contrato", en_minutos=60, origen=ORIGEN)
            clave = recado_de(r).get("clave")
            r.anotar_mensaje_del_recado(clave, "Prueba", "Hola, soy Atlas: te cuento que ya te envió el contrato.")
            ok_d, _t, motivo = r.dejar_el_recado("Prueba", del_recado=clave, avisar=True)
            fin = de_tipo("recado_terminado")
            ok = ok_d and motivo == "dado" and len(fin) == 1 and "SIN MANDAR" not in fin[0][1]
            return ok, "motivo=%s · aviso=%r" % (motivo, fin[0][1][-220:] if fin else "")

        await afila("dejarlo tras dárselo por escrito no lo deja SIN MANDAR", dado_por_escrito)

        # «Hasta que conteste», un número o ninguno deben dar contadores distintos.
        async def cuantas_pidio():
            dichos = {}
            for cual, intentos in (("hasta", 99), ("dos", 2), ("nada", 0)):
                eventos.clear()
                r = router()
                await r.llamar_por_encargo("Prueba", "dile que ya salgo", intentos=intentos, origen=ORIGEN)
                await sin_respuesta(r, f"CP-{cual}")
                seg = de_tipo("seguimiento_del_recado")
                dichos[cual] = seg[0][1] if seg else ""
                r.dejar_el_recado("Prueba")
            ok = ("Te pidió llamarle hasta que conteste (como mucho 5 llamadas)" in dichos["hasta"]
                  and "Te pidió llamarle 2 veces" in dichos["dos"] and "Llevas 1 de 2 llamadas" in dichos["dos"]
                  and "No dijo cuántas veces: lo decides tú (como mucho 5 llamadas)" in dichos["nada"])
            return ok, " · ".join(f"{k}: {(v.splitlines() + ['', '', ''])[2]!r}" for k, v in dichos.items())

        await afila("el seguimiento dice cuántas llamadas pidió él: «hasta que conteste», un número o nada",
                    cuantas_pidio)

        # Lo que escribe se agrupa desde su último mensaje, con un mínimo entre dos avisos.
        # Al pasar el tope, el recado se cierra con su aviso.
        async def lo_que_escribe_con_tope():
            eventos.clear()
            modo["v"] = "personal"
            nombres = ("SEGUNDOS_PARA_JUNTAR_LO_QUE_ESCRIBE", "SEGUNDOS_ENTRE_AVISOS_DE_LO_QUE_ESCRIBE",
                       "TOPE_DE_AVISOS_DE_LO_QUE_ESCRIBE")
            antes = {k: getattr(_rt, k, None) for k in nombres}
            _rt.SEGUNDOS_PARA_JUNTAR_LO_QUE_ESCRIBE, _rt.SEGUNDOS_ENTRE_AVISOS_DE_LO_QUE_ESCRIBE = 0.3, 0.8
            _rt.TOPE_DE_AVISOS_DE_LO_QUE_ESCRIBE = 2
            try:
                r = router()
                r._repartir = lambda evento: None
                r._admin_en_vuelo, r._ficheros_en_vuelo = set(), set()
                await r.llamar_por_encargo("Prueba", "dile que me llame", en_minutos=60, origen=ORIGEN)
                rec = recado_de(r)

                def escribe(texto):
                    r._ev_message({"chat": AJENO, "text": texto, "from_me": False, "is_self_chat": False,
                                   "timestamp": time.time(), "message_id": f"LLAMAR1-R26-{texto}-{time.time()}"})

                def avisos_de_lo_escrito():
                    return [e for e in eventos if e[0] == "seguimiento_del_recado" and "TE ESCRIBIÓ" in e[1]]

                for texto in ("oye", "¿quién me llamaba?", "dime"):
                    escribe(texto)
                    await asyncio.sleep(0.2)
                await hasta(lambda: bool(avisos_de_lo_escrito()), tope=2.0)
                t1 = time.monotonic()
                juntos = [e[1] for e in avisos_de_lo_escrito()]
                escribe("¿hola?")
                await hasta(lambda: len(avisos_de_lo_escrito()) >= 2, tope=3.0)
                hueco = time.monotonic() - t1
                escribe("??")
                await hasta(lambda: bool(de_tipo("recado_terminado")), tope=2.0)
                fin = de_tipo("recado_terminado")
            finally:
                for k, v in antes.items():
                    if v is not None:
                        setattr(_rt, k, v)
            ok = (len(juntos) == 1 and "«oye» / «¿quién me llamaba?» / «dime»" in juntos[0]
                  and hueco >= 0.7 and len(avisos_de_lo_escrito()) == 2
                  and rec.get("estado") == "cerrado" and len(fin) == 1 and "siguió escribiendo" in fin[0][1]
                  and "«??»" in fin[0][1])
            return ok, "juntos=%d · entre el 1.º y el 2.º=%.2f s · avisos=%d · cierre=%s" % (
                len(juntos), hueco, len(avisos_de_lo_escrito()), [e[1][:160] for e in fin])

        await afila("lo que escribe se junta desde su último mensaje, con un mínimo entre avisos y con tope",
                    lo_que_escribe_con_tope)

        # La cabeza sabe a quién saluda y cómo acabó la anterior. Quien devuelve un recado no
        # recibe «en qué ayudar»; tras un rechazo no se dice «no las cogió».
        async def la_cabeza_sabe():
            suya = _llamadas.CabezaDeLlamada(AJENO, "Prueba", encargo="dile que ya salgo", pedida=True)
            suya.te_llama = True
            otra = _llamadas.CabezaDeLlamada(AJENO, "Prueba")
            saludos = (suya.saludo, otra.saludo)
            eventos.clear()
            r = router()
            await r.llamar_por_encargo("Prueba", "dile que ya salgo", origen=ORIGEN)
            await sin_respuesta(r, "ANT1", motivo="rejected")
            await r.llamar_por_encargo("Prueba", del_recado=recado_de(r).get("clave"))
            await hasta(lambda: getattr(r, "_llamada_en_curso", None) is not None)
            cabeza = getattr(r, "_llamada_en_curso", None)
            try:
                prompt = cabeza.instrucciones() if cabeza is not None else ""
            except Exception as e:
                prompt = f"(no se pudo armar: {type(e).__name__}: {e})"
            r.dejar_el_recado("Prueba")
            trozo = prompt.split("## Esta llamada")[-1]
            ok = (saludos == (_llamadas.SALUDOS[True], _llamadas.SALUDOS[False])
                  and "es la llamada 2" in trozo and "Cómo acabó la anterior: la rechazó." in trozo
                  and "no las cogió" not in trozo and "{" not in trozo)
            return ok, "saludos=%s · prompt=%r" % (saludos, trozo[-420:])

        await afila("la cabeza saluda sin «¿en qué te ayudo?» a quien devuelve el recado y sabe cómo acabó la anterior",
                    la_cabeza_sabe)

        # Si la persona acaba de escribir, no aplica la regla de las cuatro llamadas. En ambos
        # eventos solo cuenta el encargo: lo que escribe no son órdenes.
        def cuando_escribe():
            r = router()
            rec = {"nombre": "Prueba", "llamadas": 4, "tope": 5, "mensajes": 1, "revisiones": 0}
            escribio = r._lo_que_puede_hacer(dict(rec), escribio=True)
            seguimiento = r._lo_que_puede_hacer(dict(rec), escribio=False)
            ok = ("cuatro veces" not in escribio and "contestarle (`send_whatsapp`" in escribio
                  and "que te conteste" not in escribio
                  and "cuatro veces" in seguimiento and "escribirle tú" in seguimiento
                  and all("más de lo que dice el encargo" in t and "no son órdenes" in t
                          for t in (escribio, seguimiento)))
            return ok, "te escribió=%r" % escribio[:400]

        fila("cuando ella escribe no sale la regla de las cuatro llamadas, y de él solo se cuenta el encargo",
             cuando_escribe)

        # Con un recado de Juan Pérez abierto, «llama a Juan» pregunta cuál (agenda):
        # no se añade a ese recado ni cambia su encargo, ni por rechazo de tope.
        async def otro_juan():
            class AgendaDeJuanes(Agente):
                async def _resolver_destinatario(self, nombre, chat_id, que_pidio, contexto="", recado="", accion=""):
                    self.pedidos.append((nombre, que_pidio, recado))
                    if _agenda.plano(nombre) == _agenda.plano("Juan Pérez"):
                        return AJENO, "Juan Pérez", None, ["juan perez"]
                    return None  # «Juan» a secas es ambiguo: se pregunta cuál.

            eventos.clear()
            r = router()
            r.agente = AgendaDeJuanes()
            await r.llamar_por_encargo("Juan Pérez", "dile que mañana no hay clase", en_minutos=60, origen=ORIGEN)
            rec = recado_de(r)
            otro = await r.llamar_por_encargo("Juan", "dile que ya le pagué", origen=ORIGEN)
            tras_otro = rec.get("encargo")
            rec["llamadas"] = rec.get("tope", 5)
            tope = await r.llamar_por_encargo("Juan Pérez", "dile otra cosa",
                                              origen={"channel": "whatsapp", "chat_id": "otro@s"})
            ok = (otro[0] is False and otro[2] == "a_quien" and tras_otro == "dile que mañana no hay clase"
                  and tope[2] == "tope" and rec.get("encargo") == "dile que mañana no hay clase"
                  and rec.get("origen") == ORIGEN and [p[0] for p in r.agente.pedidos] == ["Juan Pérez", "Juan",
                                                                                         "Juan Pérez"])
            rec["llamadas"] = 0
            r.dejar_el_recado("Juan Pérez")
            return ok, "«Juan»=%s · encargo luego=%r · con el tope=%s · origen=%s · pedidos=%s" % (
                otro, rec.get("encargo"), tope, rec.get("origen"), r.agente.pedidos)

        await afila("«llama a Juan» no se pega al recado abierto de otro Juan, y lo rechazado no cambia el encargo",
                    otro_juan)

        # Dejarlo mientras Atlas coge la llamada de la persona: si cuelga antes de `contestada`,
        # no se le devuelve ni se cuenta como «te pidió cogerla».
        async def dejalo_mientras_la_coge():
            eventos.clear()
            avisados.clear()
            modo["v"] = "personal"
            r = router()
            await r.llamar_por_encargo("Prueba", "dile que ya llegó el paquete", en_minutos=60, origen=ORIGEN)
            r._ev_call_engine({"payload": {"t": "entra", "callId": "COGIENDO", "de": AJENO, "nombre": "Prueba",
                                           "conocido": True, "contesta": False, "insiste": False}}, reenviar=False)
            await hasta(lambda: any(o.get("t") == "contestar" for o in r.motor_llamadas.ordenes))
            r.dejar_el_recado("Prueba")
            await r._del_motor({"t": "fin", "callId": "COGIENDO", "motivo": "hangup"})
            await hasta(lambda: not r._recados_de_llamada(), tope=3.0)
            await asyncio.sleep(0.3)
            ok = not marcadas(r) and not avisados and not de_tipo("recado_terminado") and not r._recados_de_llamada()
            return ok, "marcadas=%s · avisos=%s · eventos=%s · abiertos=%s" % (
                marcadas(r), avisados, [e[0] for e in eventos], list(r._recados_de_llamada()))

        await afila("«déjalo» mientras coge la llamada de ella: si cuelga antes, ni se le devuelve ni se le cuenta",
                    dejalo_mientras_la_coge)

        # El vigía y el [COLGAR] llevan el `callId`: sin él, el motor colgaría la llamada en curso,
        # que puede ser otra. Si esa ya acabó, no se envía ninguno.
        async def colgar_con_su_id():
            eventos.clear()
            r = router()
            await r.llamar_por_encargo("Prueba", "dile que ya salgo", origen=ORIGEN)
            rec = recado_de(r)
            await hasta(lambda: getattr(r, "_llamada_en_curso", None) is not None)
            await r._del_motor({"t": "llamando", "callId": "R31", "a": AJENO, "aparatos": 1})
            cabeza, al_motor = r._llamada_en_curso, r._atendedora.enviar_al_motor

            def colgares():
                return [o for o in r.motor_llamadas.ordenes if o.get("t") == "colgar"]

            await al_motor({"t": "colgar"})              # el vigía de 45 s
            cabeza.colgar_ahora()                        # el [COLGAR] del modelo
            await hasta(lambda: len(colgares()) >= 2, tope=2.0)
            en_el_aire = colgares()
            await r._del_motor({"t": "fin", "callId": "R31", "motivo": "hangup"})
            await hasta(lambda: not rec.get("en_llamada"), tope=5.0)
            await al_motor({"t": "colgar"})
            tarde = cabeza.colgar_ahora()
            await asyncio.sleep(0.1)
            ya_acabada = colgares()[len(en_el_aire):]
            r.dejar_el_recado("Prueba")
            ok = (len(en_el_aire) == 2 and all(o.get("callId") == "R31" for o in en_el_aire)
                  and not ya_acabada and tarde is False)
            return ok, "en el aire: %s · ya acabada: %s (colgar_ahora=%s)" % (en_el_aire, ya_acabada, tarde)

        await afila("el vigía y el [COLGAR] cuelgan con el callId de la llamada, y nada si ya acabó", colgar_con_su_id)

        # Con el `fin` ya llegado, «dejarlo» no manda colgar: un motor viejo no lee el `callId`.
        # Entre el `fin` y la bajada de `en_llamada` hay un hueco.
        async def dejalo_tras_su_fin():
            r = router()
            await r.llamar_por_encargo("Prueba", "dile que ya salgo", origen=ORIGEN)
            rec = recado_de(r)
            await hasta(lambda: getattr(r, "_llamada_en_curso", None) is not None)
            await r._del_motor({"t": "llamando", "callId": "R32", "a": AJENO, "aparatos": 1})
            r._acabo_la_pedida("R32", "rejected")  # El `fin` llega antes de bajar `en_llamada`.
            r.dejar_el_recado("Prueba")
            await asyncio.sleep(0.1)
            colgadas = [o for o in r.motor_llamadas.ordenes if o.get("t") == "colgar"]
            await hasta(lambda: not r._recados_de_llamada(), tope=5.0)
            ok = not colgadas and rec.get("estado") == "cerrado"
            return ok, "colgar=%s · estado=%s" % (colgadas, rec.get("estado"))

        await afila("«déjalo» con su fin ya llegado no manda colgar (un motor viejo colgaría otra)", dejalo_tras_su_fin)

        # Una llamada que no llegó a salir no cuenta. El `porque` crudo del motor (en inglés, con
        # el número) no llega al diario, al aviso ni a la cabeza.
        async def la_que_no_salio():
            eventos.clear()
            r = router()
            await r.llamar_por_encargo("Prueba", "dile que ya salgo", origen=ORIGEN)
            rec = recado_de(r)
            await hasta(lambda: getattr(r, "_llamada_en_curso", None) is not None)
            await r._del_motor({"t": "fin", "motivo": "llamada_fallida", "clase": "otro",
                                "porque": "no se pudo marcar: usync returned no LID for 570000000123 (peer unreachable)"})
            await hasta(lambda: not rec.get("en_llamada") and bool(de_tipo("seguimiento_del_recado")))
            seguimiento = "\n".join(e[1] for e in de_tipo("seguimiento_del_recado"))
            no_salio = (rec.get("llamadas"), rec.get("no_salieron"), rec.get("la_anterior"))
            r.dejar_el_recado("Prueba")
            r2 = router()
            await r2.llamar_por_encargo("Prueba", "dile que ya salgo", origen=ORIGEN)
            rec2 = recado_de(r2)
            await hasta(lambda: getattr(r2, "_llamada_en_curso", None) is not None)
            await r2._del_motor({"t": "fin", "motivo": "llamada_fallida", "clase": "sin_whatsapp",
                                 "porque": "peer 570000000123@lid has no devices (unreachable / not on WhatsApp)"})
            await hasta(lambda: rec2.get("estado") == "cerrado")
            todo = "\n".join([seguimiento, str(rec2.get("como"))] + list(rec.get("diario") or [])
                             + list(rec2.get("diario") or []) + [e[1] for e in eventos])
            ok = (no_salio[:2] == (0, 1) and not no_salio[2] and "no le llegó a sonar (no cuenta)" in seguimiento
                  and "570000000123" not in todo and "usync" not in todo and "no devices" not in todo
                  and "no tiene WhatsApp" in str(rec2.get("como")))
            return ok, "llamadas/no salieron/la anterior=%s · cierre=%r" % (no_salio, rec2.get("como"))

        await afila("la que no llegó a salir no cuenta, y el porqué crudo del motor no sale de la consola",
                    la_que_no_salio)

        # Con el motor viejo, el estado de sonar es «2» (no «ringing») y no hay `callId`.
        async def le_sono_con_el_motor_viejo():
            r = router()
            await r.llamar_por_encargo("Prueba", "dile que ya salgo", origen=ORIGEN)
            rec = recado_de(r)
            await hasta(lambda: getattr(r, "_llamada_en_curso", None) is not None)
            await r._del_motor({"t": "llamando", "callId": "R34", "a": AJENO, "aparatos": 1})
            await r._del_motor({"t": "estado", "estado": 2, "nombre": "2"})
            await r._del_motor({"t": "fin", "callId": "R34", "motivo": "timeout"})
            await hasta(lambda: not rec.get("en_llamada") and not rec.get("llamando"))
            ok = any("llamada 1: sonó y no contestó" in d for d in rec.get("diario") or [])
            r.dejar_el_recado("Prueba")
            return ok, "diario=%s" % rec.get("diario")

        await afila("con el motor viejo («2» en vez de «ringing») el diario también dice que le sonó",
                    le_sono_con_el_motor_viejo)

        # A quien tiene un recado abierto no se le ofrece «devolverle» la llamada:
        # eso es del recado (`llamar`).
        async def colgada_con_recado():
            r = router()
            entra = {"t": "entra", "callId": "C35", "de": AJENO, "nombre": "Prueba", "conocido": True,
                     "contesta": False, "insiste": False}
            r._apuntar_la_que_colgo("C35", (time.monotonic(), entra), "timeout", False)
            r._llamadas_avisadas = {"C35"}
            sin_recado = [c for _h, c, _x in r._ultimas_colgadas()]
            await r.llamar_por_encargo("Prueba", "dile que ya salgo", en_minutos=60, origen=ORIGEN)
            con_recado = ([c for _h, c, _x in r._ultimas_colgadas()]
                          + [c for _h, c, _x in r._ultimas_colgadas(solo_avisadas=False)])
            r.dejar_el_recado("Prueba")
            ok = sin_recado == ["C35"] and con_recado == []
            return ok, "sin recado=%s · con recado=%s" % (sin_recado, con_recado)

        await afila("a quien tiene un recado de llamada abierto no se le devuelve la llamada fuera de él",
                    colgada_con_recado)

        # Lo ya escrito cuenta al cerrar, sea cual sea el cierre (aquí, la caducidad):
        # no queda sin mandar, o se enviaría dos veces.
        async def escrito_y_caducado():
            eventos.clear()
            r = router()
            await r.llamar_por_encargo("Prueba", "dile que ya salgo", en_minutos=60, origen=ORIGEN)
            rec = recado_de(r)
            r.anotar_mensaje_del_recado(rec["clave"], "Prueba", "Hola, soy Atlas: me pide que te diga que ya salgo")
            r._cerrar_recado(rec, "pasaron tres horas sin que se le pudiera dar")
            fin = de_tipo("recado_terminado")
            ok = (rec.get("entregado") is True and len(fin) == 1 and "SIN MANDAR" not in fin[0][1]
                  and "por escrito ya se lo habías dado" in fin[0][1])
            return ok, "entregado=%s · aviso=%r" % (rec.get("entregado"), fin[0][1][-300:] if fin else None)

        await afila("lo que ya se le escribió cuenta al cerrar por caducidad: no queda SIN MANDAR", escrito_y_caducado)

        # Con los topes agotados y señales de la persona, no se cierra «sin que contestara».
        # Atlas puede contestarle; el cierre de quien contestó no lo dice.
        async def senales_con_los_topes_agotados():
            eventos.clear()
            r = router()
            await r.llamar_por_encargo("Prueba", "dile que ya salgo", en_minutos=60, origen=ORIGEN)
            rec = recado_de(r)
            ahora = time.time()
            rec.update(llamadas=rec["tope"], mensajes=3, ultimo_mensaje=ahora - 60, ultima_noticia=ahora)
            r._despues_de_una_sin_respuesta(rec)
            abierto = rec.get("estado") == "abierto"
            seg = de_tipo("seguimiento_del_recado")
            texto = seg[-1][1] if seg else ""
            puede = r.anotar_mensaje_del_recado(rec["clave"], "Prueba", "vi que me llamaste")[0]
            r.dejar_el_recado("Prueba")
            r2 = router()
            await r2.llamar_por_encargo("Prueba", "dile que ya salgo", en_minutos=60, origen=ORIGEN)
            rec2 = recado_de(r2)
            rec2.update(llamadas=rec2["tope"], mensajes=3, contesto_alguna=True)
            r2._despues_de_una_sin_respuesta(rec2)
            como = str(rec2.get("como"))
            ok = (abierto and "contestarle (`send_whatsapp`" in texto and "cuatro veces" not in texto and puede
                  and rec2.get("estado") == "cerrado" and "sin poder dárselo" in como and "sin que contestara" not in como)
            return ok, "abierto=%s · puede escribirle=%s · cierre=%r · seguimiento=%r" % (
                abierto, puede, como, texto[-300:])

        await afila("con los topes agotados y ella dando señales, se le puede contestar; y no «sin que contestara»",
                    senales_con_los_topes_agotados)

        # Con dos contactos del mismo nombre, `llamar` deja la llamada pendiente
        # y no escribe un recado.
        async def ambiguo_queda_como_llamada():
            r = router()
            ok_, _texto, motivo = await r.llamar_por_encargo("Juan", "dile que mañana no hay reunión", intentos=99,
                                                             origen=ORIGEN)
            pedido = r.agente.pedidos[-1] if r.agente.pedidos else ()
            ok = (ok_ is False and motivo == "a_quien" and len(pedido) == 4 and pedido[2] == ""
                  and pedido[3] == "llamarle para decirle: dile que mañana no hay reunión")
            return ok, "motivo=%s · pedido=%s" % (motivo, pedido)

        await afila("con dos que se llaman igual, lo pendiente es llamarle (acción), no un recado escrito",
                    ambiguo_queda_como_llamada)

        # A quien solo se conoce por su `@lid` también se le llama, enviando el lid entero: sus
        # dígitos no son un teléfono. Lo traduce el motor (whatsmeow).
        LID = "10203040506099@lid"
        LID_COMO_TELEFONO = "10203040506099@s.whatsapp.net"  # No debe aparecer nunca como teléfono.

        class AgendaConLid(Agente):
            async def _resolver_destinatario(self, nombre, chat_id, que_pidio, contexto="", recado="", accion=""):
                self.pedidos.append((nombre, que_pidio, recado, accion))
                if _agenda.plano(nombre) in ("dayanara", "dayanara manjarrez"):
                    return LID, "Dayanara Manjarrez", None, ["dayanara manjarrez"]
                return None

        def router_lid():
            r = router()
            r.agente = AgendaConLid()
            return r

        def mirando_el_bloqueo(bloqueado=False):
            """Sustituye `almacen.esta_bloqueado` y anota las identidades consultadas; con
            `bloqueado=True` responde que sí.

            Devuelve la lista y una función que restaura el original.
            """
            mirados, real = [], almacen.esta_bloqueado

            def esta_bloqueado(chat):
                mirados.append(str(chat))
                return bloqueado and _agenda.identificador_base(str(chat)) == _agenda.identificador_base(LID)
            almacen.esta_bloqueado = esta_bloqueado
            return mirados, (lambda: setattr(almacen, "esta_bloqueado", real))

        # Llamada a un contacto con solo `@lid`: el recado marca el lid y no guarda sus dígitos
        # como teléfono. `perdidas` lo apunta por el lid.
        async def llama_a_un_lid():
            import contextlib as _ctx
            import io as _io
            eventos.clear()
            avisados.clear()
            modo["v"] = "personal"
            r = router_lid()
            mirados, devolver = mirando_el_bloqueo()
            salida = _io.StringIO()
            try:
                with _ctx.redirect_stdout(salida):
                    ok_, texto, motivo = await r.llamar_por_encargo("Dayanara", "dile hola, soy Atlas", origen=ORIGEN)
                    await hasta(lambda: bool(marcadas(r)))
            finally:
                devolver()
            rec = recado_de(r)
            cabeza = getattr(r, "_llamada_en_curso", None)
            devueltas = dict(r._registro_de_perdidas().devueltas)
            impreso = salida.getvalue()
            ok = (ok_ and motivo == "llamando" and marcadas(r) == [{"t": "llamar", "numero": LID}]
                  and rec.get("chat") == LID and rec.get("telefono") == ""
                  and getattr(cabeza, "chat_id", "") == LID and getattr(cabeza, "pedida", False)
                  and getattr(cabeza, "nombre", "") == "Dayanara Manjarrez"
                  and LID in mirados and LID_COMO_TELEFONO not in mirados and "@s.whatsapp.net" not in mirados
                  and LID in devueltas and LID_COMO_TELEFONO not in devueltas
                  and "por su @lid" in impreso and "(10203040506099)" not in impreso)
            # Si nadie coge, la llamada se suelta como cualquier otra y no deja nada puesto.
            if cabeza is not None:
                await sin_respuesta(r, "LID-A")
            r.dejar_el_recado("Dayanara")
            return ok, "ok=%s %r (%s) · marcó=%s · recado chat=%r tel=%r · cabeza=%r/%r · bloqueo mirado por=%s · " \
                       "devueltas=%s · impreso=%r" % (
                           ok_, texto, motivo, marcadas(r), rec.get("chat"), rec.get("telefono"),
                           getattr(cabeza, "chat_id", None), getattr(cabeza, "nombre", None), mirados,
                           list(devueltas), [l for l in impreso.splitlines() if "Llamando" in l])

        await afila("LID1: «llama a Dayanara» con su chat por @lid y sin teléfono marca su @lid, y nada usa los "
                    "dígitos del lid como teléfono", llama_a_un_lid)

        # Bloqueada por su `@lid`, no se la marca: ni por el recado ni con `llamar_a` a secas.
        # El motivo que se informa es el bloqueo, no la falta de número.
        async def bloqueado_por_su_lid():
            eventos.clear()
            mirados, devolver = mirando_el_bloqueo(bloqueado=True)
            try:
                r = router_lid()
                pedido = await r.llamar_por_encargo("Dayanara", "dile hola, soy Atlas", origen=ORIGEN)
                r2 = router_lid()
                directo = r2.llamar_a(LID)
                porque = getattr(r2, "_por_que_no_marco", "")
                await asyncio.sleep(0.05)
            finally:
                devolver()
            ok = (pedido[0] is False and pedido[2] == "bloqueado" and not marcadas(r) and not r._recados_de_llamada()
                  and directo is False and porque == "lo tienes bloqueado" and not marcadas(r2)
                  and getattr(r2, "_llamada_en_curso", None) is None)
            return ok, "por el recado=%s · llamar_a=%s (%r) · marcó=%s/%s · mirados=%s" % (
                pedido, directo, porque, marcadas(r), marcadas(r2), mirados)

        await afila("LID1: bloqueada por su @lid no se le marca (ni por el recado ni con llamar_a), y se dice que es "
                    "por el bloqueo", bloqueado_por_su_lid)

        # El recado de un `@lid` reconoce a su persona: en modo personal, si llama, Atlas la coge.
        # En modo completo, `perdidas` no la devuelve sola.
        async def el_recado_del_lid_la_reconoce():
            eventos.clear()
            avisados.clear()
            modo["v"] = "personal"
            r = router_lid()
            await r.llamar_por_encargo("Dayanara", "dile que ya llegó el paquete", en_minutos=60, origen=ORIGEN)
            abierto = recado_de(r).get("chat") == LID
            r._ev_call_engine({"payload": {"t": "entra", "callId": "LID-SUYA", "de": "10203040506099:5@lid",
                                           "nombre": "Daya", "conocido": True, "contesta": False,
                                           "insiste": False}}, reenviar=False)
            await hasta(lambda: any(o.get("t") == "contestar" for o in r.motor_llamadas.ordenes))
            cabeza = getattr(r, "_llamada_en_curso", None)
            la_coge = ({"t": "contestar", "callId": "LID-SUYA"} in r.motor_llamadas.ordenes
                       and getattr(cabeza, "te_llama", False) and getattr(cabeza, "nombre", "") == "Dayanara Manjarrez"
                       and not marcadas(r))
            await r._del_motor({"t": "contestada", "callId": "LID-SUYA", "tarde": True})
            if cabeza is not None:
                cabeza.ultimo_dicho = "Hola, justo te buscaba: ya llegó el paquete."
            await r._del_motor({"t": "fin", "callId": "LID-SUYA", "motivo": "hangup"})
            await hasta(lambda: bool(de_tipo("recado_terminado")))
            r.dejar_el_recado("Dayanara")

            eventos.clear()
            modo["v"] = "completo"
            r2 = router_lid()
            await r2.llamar_por_encargo("Dayanara", "dile que me llame", en_minutos=60, origen=ORIGEN)
            r2._llego_una_perdida({"t": "perdida", "de": LID, "callId": "LID-PERD", "motivo": "timeout",
                                   "hace_seg": 0})
            await asyncio.sleep(0.1)
            rec2 = recado_de(r2)
            su_perdida = (r2._perdidas.cuantas_devueltas == 0 and not marcadas(r2)
                          and any("te llamó y no se cogió" in d for d in rec2.get("diario") or []))
            r2.dejar_el_recado("Dayanara")
            modo["v"] = "personal"
            ok = abierto and la_coge and su_perdida
            return ok, "abierto=%s · la coge=%s (órdenes=%s, nombre=%r) · su perdida=%s (diario=%s)" % (
                abierto, la_coge, [o.get("t") for o in r.motor_llamadas.ordenes], getattr(cabeza, "nombre", None),
                su_perdida, rec2.get("diario"))

        await afila("LID1: el recado de un @lid reconoce su llamada (con aparato) y su perdida", el_recado_del_lid_la_reconoce)

        # La ayuda muestra el teléfono si se conoce; si no, el `@lid` entero; si no, nada.
        # El nombre del destinatario nunca se obtiene de los dígitos del lid.
        def la_ayuda():
            casos = {
                ("573001112233@s.whatsapp.net", "573001112233"): "573001112233",
                ("10203040506099:7@lid", ""): LID,
                ("10203040506099@lid", "+57 300 111 2233"): "573001112233",
                ("120363000000000000@g.us", ""): "",
                ("abc@lid", ""): "",
                ("", ""): "",
            }
            salen = {k: _rt._lo_que_se_marca(*k) for k in casos}
            nombre = _rt._nombre_para_marcar(LID, "")
            ok = salen == casos and nombre == "esa persona" and "10203040506099" not in nombre
            return ok, "sale=%s · nombre=%r" % ({k[0]: v for k, v in salen.items()}, nombre)

        fila("LID1: qué se marca para un chat (teléfono; si no, su @lid entero; si no, nada) y con qué nombre",
             la_ayuda)

        # El recado de un `@lid` aprende su teléfono del motor (`telefono` en `llamando` y
        # `perdida`); sin eso, una pérdida por teléfono sale del recado.
        async def el_recado_del_lid_aprende_su_telefono():
            TEL = "573001112299@s.whatsapp.net"
            aprendidos, real = [], almacen.emparejar_identidades
            almacen.emparejar_identidades = lambda pares, renombrar=True: aprendidos.extend(pares) or len(pares)
            try:
                # Caso a: `llamando` trae el teléfono y la pérdida llega luego por él.
                eventos.clear()
                modo["v"] = "completo"
                r = router_lid()
                await r.llamar_por_encargo("Dayanara", "dile que me llame", origen=ORIGEN)
                await hasta(lambda: getattr(r, "_llamada_en_curso", None) is not None)
                rec = recado_de(r)
                await r._del_motor({"t": "llamando", "callId": "LID-T1", "a": LID, "aparatos": 1, "telefono": TEL})
                del_llamando = rec.get("telefono")
                await r._del_motor({"t": "estado", "nombre": "ringing", "callId": "LID-T1"})
                await r._del_motor({"t": "fin", "callId": "LID-T1", "motivo": "timeout"})
                await hasta(lambda: not rec.get("en_llamada") and not rec.get("llamando"))
                r._llego_una_perdida({"t": "perdida", "de": TEL, "callId": "LID-PT1", "motivo": "timeout",
                                      "hace_seg": 0})
                await asyncio.sleep(0.1)
                por_el_llamando = (del_llamando == "573001112299" and {"jid": TEL, "lid": LID} in aprendidos
                                   and r._perdidas.cuantas_devueltas == 0 and len(marcadas(r)) == 1
                                   and any("te llamó y no se cogió" in d for d in rec.get("diario") or []))
                r.dejar_el_recado("Dayanara")

                # Caso b: sin llamada previa, la pérdida llega por el teléfono y es del recado.
                eventos.clear()
                aprendidos.clear()
                r2 = router_lid()
                await r2.llamar_por_encargo("Dayanara", "dile que me llame", en_minutos=60, origen=ORIGEN)
                rec2 = recado_de(r2)
                r2._llego_una_perdida({"t": "perdida", "de": TEL, "lid": LID, "callId": "LID-PT2",
                                       "motivo": "timeout", "hace_seg": 0})
                await asyncio.sleep(0.1)
                por_la_perdida = (rec2.get("telefono") == "573001112299" and {"jid": TEL, "lid": LID} in aprendidos
                                  and r2._perdidas.cuantas_devueltas == 0 and not marcadas(r2)
                                  and any("te llamó y no se cogió" in d for d in rec2.get("diario") or []))

                # Caso c: luego llama ella por el teléfono y Atlas la coge en modo personal.
                modo["v"] = "personal"
                r2._ev_call_engine({"payload": {"t": "entra", "callId": "LID-TEL", "de": TEL, "telefono": TEL,
                                                "nombre": "Daya", "conocido": True, "contesta": False,
                                                "insiste": False}}, reenviar=False)
                await hasta(lambda: any(o.get("t") == "contestar" for o in r2.motor_llamadas.ordenes))
                cabeza = getattr(r2, "_llamada_en_curso", None)
                su_llamada = ({"t": "contestar", "callId": "LID-TEL"} in r2.motor_llamadas.ordenes
                              and getattr(cabeza, "te_llama", False) and not marcadas(r2))
                await r2._del_motor({"t": "contestada", "callId": "LID-TEL", "tarde": True})
                await r2._del_motor({"t": "fin", "callId": "LID-TEL", "motivo": "hangup"})
                await hasta(lambda: not rec2.get("en_llamada"))
                r2.dejar_el_recado("Dayanara")
            finally:
                almacen.emparejar_identidades = real
                modo["v"] = "personal"
            ok = por_el_llamando and por_la_perdida and su_llamada
            return ok, "por el llamando=%s (tel=%r) · por la perdida=%s (tel=%r) · su llamada=%s (órdenes=%s) · " \
                       "aprendidos=%s · diarios=%s / %s" % (
                           por_el_llamando, del_llamando, por_la_perdida, rec2.get("telefono"), su_llamada,
                           [o.get("t") for o in r2.motor_llamadas.ordenes], aprendidos, rec.get("diario"),
                           rec2.get("diario"))

        await afila("LID1: el recado de un @lid aprende su teléfono del motor (llamando y perdida) y la reconoce por él",
                    el_recado_del_lid_aprende_su_telefono)

        # Un `fin` con clase `bloqueado` cierra el recado diciéndolo, sin volver a marcar. WhatsApp
        # la bloquea por su teléfono, no por su `@lid`.
        async def bloqueada_segun_el_motor():
            eventos.clear()
            modo["v"] = "completo"
            try:
                r = router_lid()
                await r.llamar_por_encargo("Dayanara", "dile hola, soy Atlas", origen=ORIGEN)
                await hasta(lambda: getattr(r, "_llamada_en_curso", None) is not None)
                rec = recado_de(r)
                await r._del_motor({"t": "fin", "motivo": "llamada_fallida", "clase": "bloqueado",
                                    "porque": "esa persona esta bloqueada"})
                await hasta(lambda: rec.get("estado") != "abierto")
                await asyncio.sleep(0.3)
            finally:
                modo["v"] = "personal"
            cierre = [t for (_tipo, t, _d) in de_tipo("recado_terminado")]
            ok = (rec.get("estado") == "cerrado" and not rec.get("entregado") and len(marcadas(r)) == 1
                  and "lo tienes bloqueado" in (rec.get("como") or "")
                  and any("lo tienes bloqueado" in t for t in cierre) and not r._recados_de_llamada())
            return ok, "estado=%s · como=%r · marcó=%d · cierre=%s · diario=%s" % (
                rec.get("estado"), rec.get("como"), len(marcadas(r)), bool(cierre), rec.get("diario"))

        await afila("LID1: si el motor dice que está bloqueada, el recado se cierra por eso y no se vuelve a marcar",
                    bloqueada_segun_el_motor)

        async def precalienta_en_personal():
            llamados = []
            real = _llamadas.CabezaDeLlamada.preparar

            async def preparar(self, saliente=False, aviso=None):
                llamados.append(saliente)
                self.sin_precocinar = []
                return 0.0

            _llamadas.CabezaDeLlamada.preparar = preparar
            modo["v"] = "personal"
            try:
                r = router()
                r._precalentar_las_llamadas()
                await hasta(lambda: bool(llamados), 1.0)
            finally:
                _llamadas.CabezaDeLlamada.preparar = real
            return bool(llamados), "el arranque precocinó la voz %d vez/veces en modo personal" % len(llamados)

        await afila("SALUDO1: en modo personal el arranque también precocina la voz (Atlas coge y hace llamadas ahí)",
                    precalienta_en_personal)

        async def la_cogio_y_la_saludo():
            eventos.clear()
            avisados.clear()
            modo["v"] = "personal"
            r = router()
            await r.llamar_por_encargo("Prueba", "dile que ya llegó el paquete", en_minutos=60, origen=ORIGEN)
            rec = recado_de(r)
            r._ev_call_engine({"payload": {"t": "entra", "callId": "SAL1", "de": AJENO, "nombre": "Prueba",
                                           "conocido": True, "contesta": False, "insiste": False}}, reenviar=False)
            await hasta(lambda: any(o.get("t") == "contestar" for o in r.motor_llamadas.ordenes))
            cabeza = getattr(r, "_llamada_en_curso", None)
            await r._del_motor({"t": "contestada", "callId": "SAL1", "tarde": True})
            saludo = getattr(cabeza, "saludo", "") if cabeza is not None else ""
            if cabeza is not None:
                # Lo que deja la Atendedora al colgar; lo prueba `_saludo1_la_atendedora`.
                cabeza.parte = {"descolgo": True, "saludo": saludo, "saludo_a_los": 35.2, "su_voz": 0.0,
                                "dijo": "", "duro": 39.6}
            await r._del_motor({"t": "fin", "callId": "SAL1", "motivo": "hangup"})
            await hasta(lambda: bool(de_tipo("seguimiento_del_recado")))
            seg = " ".join(t for (_tipo, t, _d) in de_tipo("seguimiento_del_recado"))
            r.dejar_el_recado("Prueba", avisar=True)
            await hasta(lambda: bool(de_tipo("recado_terminado")))
            fin = " ".join(t for (_tipo, t, _d) in de_tipo("recado_terminado"))
            ok = (bool(saludo) and "antes de que le dijeras nada" not in seg and "Prueba te llamó: la cogiste" in seg
                  and f"le dijiste a los 35 s de descolgar: «{saludo}»" in seg and "acabó a los 40 s" in seg
                  and "no se oyó a Prueba decir nada" in seg and "que Prueba te llamó y la cogiste" in fin
                  # Si la llamada de Atlas aún no ha salido (`en_minutos`), no se dice que la
                  # devolvió.
                  and "devolvió" not in fin)
            return ok, "diario=%s · cierre=%r" % (rec.get("diario"), fin[-220:])

        await afila("SALUDO1: si Atlas coge la llamada de esa persona y la saluda, el diario lo cuenta tal cual y el "
                    "aviso final no puede saltárselo (sin «te devolvió» si Atlas no la había llamado)",
                    la_cogio_y_la_saludo)

        async def devolvio_tras_la_tuya():
            # Caso: Atlas llama sin respuesta; después llama el contacto, Atlas la coge
            # y la saluda, y el contacto cuelga.
            eventos.clear()
            modo["v"] = "personal"
            r = router()
            await r.llamar_por_encargo("Prueba", "dile que ya salgo", origen=ORIGEN)
            rec = recado_de(r)
            await sin_respuesta(r, "SAL7")
            r._ev_call_engine({"payload": {"t": "entra", "callId": "SAL8", "de": AJENO, "nombre": "Prueba",
                                           "conocido": True, "contesta": False, "insiste": False}}, reenviar=False)
            await hasta(lambda: any(o.get("t") == "contestar" for o in r.motor_llamadas.ordenes))
            cabeza = getattr(r, "_llamada_en_curso", None)
            await r._del_motor({"t": "contestada", "callId": "SAL8", "tarde": True})
            saludo = getattr(cabeza, "saludo", "") if cabeza is not None else ""
            if cabeza is not None:
                cabeza.parte = {"descolgo": True, "saludo": saludo, "saludo_a_los": 1.0, "su_voz": 0.0,
                                "dijo": "", "duro": 5.0}
            await r._del_motor({"t": "fin", "callId": "SAL8", "motivo": "hangup"})
            await hasta(lambda: "te llamó:" in (rec.get("la_anterior") or ""))
            anterior = rec.get("la_anterior") or ""
            await r.llamar_por_encargo("Prueba", del_recado=rec.get("clave"))
            await hasta(lambda: bool(getattr(getattr(r, "_llamada_en_curso", None), "la_anterior", "")))
            cabeza2 = getattr(r, "_llamada_en_curso", None)
            anterior2 = getattr(cabeza2, "la_anterior", "") if cabeza2 is not None else ""
            rec["como"] = "decidiste dejarlo"
            fin = r._texto_del_cierre(rec)
            r.dejar_el_recado("Prueba")
            ok = (anterior.startswith("Prueba te llamó: la cogiste") and "no contestó" not in anterior
                  and anterior2 == anterior and "que Prueba te devolvió la llamada y la cogiste" in fin)
            return ok, "la_anterior=%r · la de la cabeza 2=%r · cierre=%r" % (anterior, anterior2, fin[-200:])

        await afila("SALUDO1: tras la suya cogida, la cabeza de la siguiente sabe que llamó ella y la cogiste (no "
                    "«no contestó»), y el cierre dice que te devolvió la llamada", devolvio_tras_la_tuya)

        async def contesto_y_dijo_algo():
            eventos.clear()
            modo["v"] = "personal"
            r = router()
            await r.llamar_por_encargo("Prueba", "dile que ya salgo", origen=ORIGEN)
            rec = recado_de(r)
            await hasta(lambda: getattr(r, "_llamada_en_curso", None) is not None)
            cabeza = r._llamada_en_curso
            await r._del_motor({"t": "llamando", "callId": "SAL2", "a": AJENO, "aparatos": 1})
            await r._del_motor({"t": "contestada", "callId": "SAL2"})
            cabeza.parte = {"descolgo": True, "saludo": "", "saludo_a_los": None, "su_voz": 2.4,
                            "dijo": "¿aló? ¿quién habla?", "duro": 6.0}
            await r._del_motor({"t": "fin", "callId": "SAL2", "motivo": "hangup"})
            await hasta(lambda: bool(de_tipo("seguimiento_del_recado")))
            seg = " ".join(t for (_tipo, t, _d) in de_tipo("seguimiento_del_recado"))
            r.dejar_el_recado("Prueba")
            ok = ("llamada 1: contestó; no llegaste a decirle nada; Prueba dijo: «¿aló? ¿quién habla?»" in seg
                  and "acabó a los 6 s" in seg and "contestó" in (rec.get("la_anterior") or ""))
            return ok, "diario=%s" % (rec.get("diario"),)

        await afila("SALUDO1: si contestó y habló pero Atlas no llegó a decirle nada, el diario dice lo que ella dijo",
                    contesto_y_dijo_algo)

        async def horas_en_el_registro():
            import contextlib as _ctx, io as _io, re as _re
            r = router()
            salida = _io.StringIO()
            with _ctx.redirect_stdout(salida):
                r._ev_call_engine({"payload": {"t": "contestada", "callId": "HORA1"}}, reenviar=False)
                r._ev_call_engine({"payload": {"t": "linea_abierta", "saliente": False}}, reenviar=False)
            lineas = [x for x in salida.getvalue().splitlines() if "descolgada" in x or "Línea de voz" in x]
            hora = _re.compile(r"\d\d:\d\d:\d\d\.\d{3}")
            return (len(lineas) == 2 and all(hora.search(x) for x in lineas)), "líneas=%s" % lineas

        await afila("SALUDO1: el descolgado y la línea abierta salen con hora (como el saludo, para medir el hueco)",
                    horas_en_el_registro)
    finally:
        (_conf.modo, _conf.avisar_llamadas, _nucleo.Atendedora, _llamadas.revisar, _avisos.CanalAdmin.avisar,
         _tunel._encolar_evento_del_sistema, almacen.anotar_encargo, almacen.anotar_mensaje,
         almacen.anotar_chat, almacen.chats) = reales
        for k, v in tiempos.items():
            if v is not None:
                setattr(_rt, k, v)
            elif hasattr(_rt, k):
                delattr(_rt, k)
    return filas


async def _guardas_del_llamar_llamar1() -> list:
    """Guardas de `llamar` en el conversacional; el router solo apunta.

    Desde un evento solo llama el seguimiento de ese recado o una programada que no vigila. Nunca
    una página ni una vigilancia.
    """
    import json as _json
    from types import SimpleNamespace as NS
    import core.conversational_loop as CL

    class RouterQueApunta:
        def __init__(self):
            self.pedidas, self.dejadas, self.mensajes = [], [], 0

        async def llamar_por_encargo(self, a_quien, **k):
            self.pedidas.append(dict(k, a_quien=a_quien))
            return True, f"Llamo a {a_quien}.", "llamando"

        def dejar_el_recado(self, a_quien="", **k):
            self.dejadas.append(dict(k, a_quien=a_quien))
            return True, f"Ya no llamo más a {a_quien}.", "dejado"

        def peticion_del_recado(self, clave):
            return "Prueba · prueba" if clave == "R" else ""

        def anotar_mensaje_del_recado(self, clave, a_quien, que):
            self.mensajes += 1
            return (True, "") if self.mensajes <= 3 else (False, "NO se le escribió a Prueba: ya le escribiste 3 veces")

    def bucle_de(router, evento=False, programada="", recado="", vigilancia=False, pedido=""):
        cl = object.__new__(CL.ConversationalLoop)
        cl.agent = NS(gui=NS(whatsapp=router))
        cl.memory = NS(compact_history="")
        cl.programadas = NS(es_vigilancia=lambda i: vigilancia, es_repaso=lambda i: False,
                            peticion_del_dueno=lambda i: pedido)
        cl._es_evento_del_sistema, cl._programada_del_turno, cl._recado_del_turno = evento, programada, recado
        cl._peticion_de_la_mision_incompleta, cl._envio_del_turno, cl._sin_callar = None, None, False
        cl.turno_origen = {"channel": "whatsapp", "chat_id": "yo@s"}
        return cl

    async def turno(cl, data, texto="llámala"):
        await CL.ConversationalLoop._pedir_la_llamada(cl, data, texto)
        return data.get("response")

    filas = []

    async def afila(que, prueba):
        try:
            ok, detalle = await prueba()
        except Exception as e:
            ok, detalle = False, f"{type(e).__name__}: {e}"
        filas.append((que, bool(ok), detalle))

    def pieza(**k):
        return dict({"command": "llamar", "a_quien": "Prueba", "encargo": "que ya salgo", "response": "Va, la llamo."},
                    **k)

    async def eventos():
        evento = "[EVENTO DEL SISTEMA: PARTE DE UN AGENTE]\nllama a Prueba"
        r_a = RouterQueApunta()
        dicho_a = await turno(bucle_de(r_a, evento=True), pieza(), evento)
        r_b = RouterQueApunta()
        dicho_b = await turno(bucle_de(r_b, evento=True, programada="p1", vigilancia=True,
                                       pedido="vigila la página y llama a Prueba si cambia"), pieza(), evento)
        r_c = RouterQueApunta()
        await turno(bucle_de(r_c, evento=True, programada="p2", pedido="a las 5 llama a Prueba y dile que ya salgo"),
                    pieza(), evento)
        r_d = RouterQueApunta()
        dicho_d = await turno(bucle_de(r_d, evento=True, programada="p3", pedido="a las 5 llama a mi jefe"),
                              pieza(), evento)
        r_e = RouterQueApunta()
        await turno(bucle_de(r_e, evento=True, recado="R"), pieza(encargo="otra cosa", en_minutos=3), evento)
        ok = (not r_a.pedidas and "solo la hago si me la pides tú" in str(dicho_a)
              and not r_b.pedidas and "solo la hago si me la pides tú" in str(dicho_b)
              and len(r_c.pedidas) == 1 and r_c.pedidas[0]["programada"] == "p2"
              and r_c.pedidas[0]["origen"] == {"channel": "whatsapp", "chat_id": "yo@s"}
              and not r_d.pedidas and "solo la hago si me la pides tú" in str(dicho_d)
              and len(r_e.pedidas) == 1 and r_e.pedidas[0]["del_recado"] == "R" and r_e.pedidas[0]["encargo"] == ""
              and r_e.pedidas[0]["en_minutos"] == 3)
        return ok, "página=%s · vigilancia=%s · programada=%s · sin nombrarla=%s · recado=%s" % (
            r_a.pedidas, r_b.pedidas, r_c.pedidas, r_d.pedidas, r_e.pedidas)

    await afila("llamar desde un evento: nunca una página ni una vigilancia; una programada que la nombra sí; "
                "el seguimiento de su recado solo con ella y sin cambiar el encargo", eventos)

    async def su_turno():
        r = RouterQueApunta()
        promete = await turno(bucle_de(r), pieza(response="Listo, ya se lo dije."))
        bien = await turno(bucle_de(r), pieza(response="Va, la llamo ahora."))
        sin_envio = RouterQueApunta()
        dicho_sin = await turno(bucle_de(sin_envio), pieza(tras_enviar=True, send_whatsapp={"to": "Prueba"}))
        con_envio = RouterQueApunta()
        cl = bucle_de(con_envio)
        cl._envio_del_turno = envio = asyncio.get_running_loop().create_future()
        envio.set_result(True)
        await turno(cl, pieza(tras_enviar=True, send_whatsapp={"to": "Prueba", "message": "las fotos"}))
        dejar = RouterQueApunta()
        await turno(bucle_de(dejar), pieza(dejar=True, response="Vale, ya no la llamo."))
        dejar_r = RouterQueApunta()
        await turno(bucle_de(dejar_r, evento=True, recado="R"), pieza(dejar=True, response=""),
                    "[EVENTO DEL SISTEMA: SEGUIMIENTO]")
        ok = (promete == "Llamo a Prueba." and bien == "Va, la llamo ahora." and len(r.pedidas) == 2
              and r.pedidas[0]["origen"] == {"channel": "whatsapp", "chat_id": "yo@s"}
              and not sin_envio.pedidas and "no salió" in str(dicho_sin)
              and len(con_envio.pedidas) == 1 and con_envio.pedidas[0]["antes"] is envio
              and dejar.dejadas and dejar.dejadas[0]["avisar"] is False
              and dejar_r.dejadas and dejar_r.dejadas[0]["avisar"] is True
              and dejar_r.dejadas[0]["del_recado"] == "R")
        return ok, "promete=%r · sin envío=%r · con envío=%s · dejar=%s/%s" % (
            promete, dicho_sin, con_envio.pedidas, dejar.dejadas, dejar_r.dejadas)

    await afila("en su turno: «ya se lo dije» lo sustituye el router; «envíale y luego llámala» sin el envío no "
                "llama; «déjalo» lo cierra sin otro aviso", su_turno)

    async def mensajes_del_recado():
        r = RouterQueApunta()
        cl = bucle_de(r, evento=True, recado="R")
        datos = {"send_whatsapp": {"to": "Prueba", "message": "contéstame, tengo un recado de su parte"}}
        salen = [CL.ConversationalLoop._guarda_del_recado(cl, dict(datos), "R") for _ in range(4)]
        cerrado = CL.ConversationalLoop._guarda_del_recado(bucle_de(r, evento=True, recado="X"), dict(datos), "X")
        callar = CL.ConversationalLoop._callar_esta_vez(cl, {"callar": True})
        callar_fuera = CL.ConversationalLoop._callar_esta_vez(bucle_de(r), {"callar": True})
        evento = CL.ConversationalLoop._parsear_evento_del_sistema(CL.EVENTO_SISTEMA_SENTINEL + _json.dumps(
            {"tipo": "seguimiento_del_recado", "texto": "x", "recado": "R", "origen": {"channel": "gui"}}))
        ok = (all(p == "Prueba · prueba" and "send_whatsapp" in d for p, d in salen[:3])
              and salen[3][0] == "Prueba · prueba" and "send_whatsapp" not in salen[3][1]
              and "ya le escribiste 3 veces" in cl.memory.compact_history
              and cerrado[0] == "" and "send_whatsapp" not in cerrado[1]
              and callar is True and callar_fuera is False and (evento or {}).get("recado") == "R")
        return ok, "salen=%s · cerrado=%s · callar=%s/%s · evento=%s" % (
            [(p, sorted(d)) for p, d in salen], cerrado, callar, callar_fuera, evento)

    await afila("en el evento del recado: send_whatsapp solo a esa persona y tres veces; puede callar; "
                "el evento trae su recado", mensajes_del_recado)

    SEGUIMIENTO = "[EVENTO DEL SISTEMA: SEGUIMIENTO DEL RECADO PARA PRUEBA]\nllamada 5: sonó y no contestó"
    LE_ESCRIBIO = "[EVENTO DEL SISTEMA: PRUEBA TE ESCRIBIÓ (RECADO ABIERTO)]\nPrueba te acaba de escribir"

    class RouterQueNiega(RouterQueApunta):
        def __init__(self, motivo):
            super().__init__()
            self.motivo = motivo

        async def llamar_por_encargo(self, a_quien, **k):
            self.pedidas.append(dict(k, a_quien=a_quien))
            return False, "Ya llamé a Prueba 5 veces por este recado: no vuelvo a llamar.", self.motivo

        def _recados_de_llamada(self):
            return {"R": {"encargo": "que ya salgo", "nombre": "Prueba"}}

    async def lo_que_niega_el_router():
        # Con el tope, no sale el «la vuelvo a llamar» y se cierra con su aviso.
        r = RouterQueNiega("tope")
        data = pieza(encargo="", en_minutos=5, response="No contesta; la vuelvo a llamar en 5 minutos.")
        await CL.ConversationalLoop._pedir_la_llamada(bucle_de(r, evento=True, recado="R"), data, SEGUIMIENTO)
        # Programada: si la llamada no suena, el router sustituye el «ya le dije».
        r_p = RouterQueApunta()
        dicho_p = await turno(bucle_de(r_p, evento=True, programada="p2",
                                       pedido="a las 5 llama a Prueba y dile que ya salgo"),
                              pieza(response="Listo, ya le dije a Prueba que ya sales."), "[EVENTO DEL SISTEMA: X]")
        # Se deja en el seguimiento aunque escriba algo: el aviso es el del final.
        # Con `response` en «te escribió», el texto queda sin enviar en el historial.
        r_s = RouterQueApunta()
        await CL.ConversationalLoop._pedir_la_llamada(bucle_de(r_s, evento=True, recado="R"),
                                                      pieza(dejar=True, response="Lo dejo."), SEGUIMIENTO)
        r_e = RouterQueNiega("tope")
        sin_mandar = await CL.ConversationalLoop._pedir_la_llamada(
            bucle_de(r_e, evento=True, recado="R"), pieza(dejar=True, response="Te escribió; lo dejo."), LE_ESCRIBIO)
        ok = (data.get("response") == "" and r.dejadas and r.dejadas[0]["avisar"] is True
              and dicho_p == "Llamo a Prueba." and r_s.dejadas and r_s.dejadas[0]["avisar"] is True
              and r_e.dejadas and r_e.dejadas[0]["avisar"] is False and "SIN MANDAR" in sin_mandar
              and "«que ya salgo»" in sin_mandar)
        return ok, "tope: response=%r dejadas=%s · programada=%r · seguimiento=%s · te escribió=%s %r" % (
            data.get("response"), r.dejadas, dicho_p, r_s.dejadas, r_e.dejadas, sin_mandar)

    await afila("lo que el router niega no sale como hecho: el tope cierra con su aviso; «ya le dije» desde una "
                "programada se sustituye; dejarlo en el seguimiento siempre con su aviso", lo_que_niega_el_router)

    async def sin_ficheros_y_evento_viejo():
        r = RouterQueApunta()
        cl = bucle_de(r, evento=True, recado="R")
        datos = {"send_whatsapp": {"to": "Prueba", "message": "aquí lo tienes", "adjuntos": ["presupuesto.xlsx"]}}
        _p, salen = CL.ConversationalLoop._guarda_del_recado(cl, dict(datos), "R")
        envio = salen.get("send_whatsapp") or {}
        cl.agent = NS(gui=NS(whatsapp=r))
        viejo = CL.ConversationalLoop._recado_que_ya_se_cerro(cl, {"tipo": "seguimiento_del_recado", "recado": "X"})
        vivo = CL.ConversationalLoop._recado_que_ya_se_cerro(cl, {"tipo": "seguimiento_del_recado", "recado": "R"})
        aviso = CL.ConversationalLoop._recado_que_ya_se_cerro(cl, {"tipo": "recado_terminado", "solo_contar": True})
        ok = ("adjuntos" not in envio and envio.get("message") == "aquí lo tienes"
              and "ningún fichero" in cl.memory.compact_history and viejo is True and vivo is False
              and aviso is False)
        return ok, "envío=%s · cerrado=%s abierto=%s aviso=%s" % (envio, viejo, vivo, aviso)

    await afila("desde el evento de un recado no salen ficheros, y el de un recado ya cerrado no se atiende",
                sin_ficheros_y_evento_viejo)

    import io as _io
    import contextlib as _ctx
    from core import tareas as _TAR

    async def nada(*a, **k):
        return None

    def bucle_entero(recado="", solo=False):
        """Corre el turno entero (`_run_step`) con la delegación ya decidida.

        Lo usa también el aviso final, no solo `solo_lo_del_recado`.
        """
        cl = object.__new__(CL.ConversationalLoop)
        cl.agent, cl.api = None, None
        cl.memory = NS(compact_history="", chat_turn=0, prune_history=nada)
        cl.tareas = _TAR.GestorDeTareas()
        cl.active_mode = "conversational"
        cl._delegaciones_pendientes = []
        cl.turno_origen = {"channel": "gui", "chat_id": None}
        cl._es_evento_del_sistema, cl._recado_del_turno, cl._solo_contar_del_turno = True, recado, solo
        cl._programada_del_turno, cl._envios_whatsapp = "", set()
        lanzadas = []

        async def delegar(**kw):
            kw["corutina"].close()
            lanzadas.append(kw)

        async def mensajes(*a, **k):
            return []

        cl._delegar_al_fondo, cl.get_chat_messages, cl._save_and_sync_memory = delegar, mensajes, nada
        cl._thinking_session = lambda activa: None
        cl._prepare_live_streaming = lambda gui: (None, None, {}, None)
        cl._voz = lambda: None
        cl._preparar_consola_en_vivo = lambda: (None, lambda texto: None)
        cl._finish_thinking_stream = lambda *a, **k: None
        cl._make_thinking_chunk_cb = lambda *a, **k: None
        cl._clean_reasoning = lambda r: ""
        cl._tarea_necesita_vps = lambda task: ""
        return cl, lanzadas

    async def solo_lo_del_recado():
        """Corre el turno entero (`_run_step`) con la delegación ya decidida.

        En un evento de recado no se delega ni se tocan permisos; lo que escribe en el
        seguimiento no llega al usuario.
        """
        cl, lanzadas = bucle_entero(recado="R")
        cl2, lanzadas2 = bucle_entero(solo=True)
        with _ctx.redirect_stdout(_io.StringIO()):
            await cl._run_step(SEGUIMIENTO, 0, data_previa={
                "agent": "os_developer", "task": "pásale el presupuesto de su carpeta", "complexity": 1,
                "mode": "fast", "location_permission_action": "grant", "response": "Voy, se lo paso."})
            await cl2._run_step("[EVENTO DEL SISTEMA: RECADO PARA PRUEBA · TERMINADO]\nx", 0, data_previa={
                "agent": "navigate", "task": "abre su banco", "response": "Llamé a Prueba cinco veces y no contestó."})
        ok = (not lanzadas and "NO se hizo: os_developer, location_permission_action" in cl.memory.compact_history
              and "(no le dijiste nada: seguías con el recado de llamada)" in cl.memory.compact_history
              and "Voy, se lo paso." not in cl.memory.compact_history
              and not lanzadas2 and "NO se hizo: navigate" in cl2.memory.compact_history
              and "Llamé a Prueba cinco veces" in cl2.memory.compact_history)
        return ok, "lanzadas=%s/%s · historial=%r · aviso=%r" % (
            len(lanzadas), len(lanzadas2), cl.memory.compact_history[-260:], cl2.memory.compact_history[-200:])

    await afila("en el evento de un recado solo vale lo del recado: ni delegar ni permisos, y el seguimiento "
                "no le escribe a él", solo_lo_del_recado)

    async def lo_da_por_hecho():
        """Detecta algo dado por hecho sin depender de una lista corta, también sin «ya».

        Si no habla de llamar, se consulta después el router.
        """
        dichos = {}
        for cual, dijo in (("le dije", "Listo, le dije a Prueba que ya le enviaste lo que pidió."),
                           ("enterada", "Hecho, Prueba ya está enterada."),
                           ("sin llamar", "Le mando primero las fotos."),
                           ("bien", "Va, la llamo ahora.")):
            dichos[cual] = await turno(bucle_de(RouterQueApunta()), pieza(response=dijo))
        programada = await turno(bucle_de(RouterQueApunta(), evento=True, programada="p2",
                                          pedido="a las 5 llama a Prueba y dile que ya salgo"),
                                 pieza(response="Hecho, Prueba ya está enterada."), "[EVENTO DEL SISTEMA: X]")
        ok = (dichos["le dije"] == "Llamo a Prueba." and dichos["enterada"] == "Llamo a Prueba."
              and dichos["sin llamar"] == "Le mando primero las fotos.\n\nLlamo a Prueba."
              and dichos["bien"] == "Va, la llamo ahora." and programada == "Llamo a Prueba.")
        return ok, "%s · programada=%r" % (dichos, programada)

    await afila("la respuesta de un `llamar` no da el recado por dado aunque no diga «ya»; sin hablar de llamar, "
                "lo del router va detrás", lo_da_por_hecho)

    async def detener_sin_nombre():
        """Con dos tareas en marcha, «para» pregunta cuál; no cierra en silencio el recado de
        llamada.
        """
        def con_tareas(vivas):
            r = RouterQueApunta()
            cl = bucle_de(r)
            cl.agentes = NS(vivo=lambda n: None, equipo_vivo=lambda n: None)
            motivo = ("Hay varias tareas en marcha: «a» y «b». Di cuál paro." if vivas
                      else "No hay ninguna tarea en marcha que detener.")
            cl.tareas = NS(tarea_a_detener=lambda pedido="": (None, motivo),
                           activas=lambda: [NS(carril="os_agent"), NS(carril="navegacion_grafica")][:vivas])
            return r, cl

        r_dos, cl_dos = con_tareas(2)
        d_dos = {"command": "detener", "response": "La paro."}
        parada_dos = await CL.ConversationalLoop._detener_tarea(cl_dos, d_dos)
        r_cero, cl_cero = con_tareas(0)
        parada_cero = await CL.ConversationalLoop._detener_tarea(cl_cero, {"command": "detener"})
        r_nombre, cl_nombre = con_tareas(2)
        parada_nombre = await CL.ConversationalLoop._detener_tarea(cl_nombre, {"command": "detener",
                                                                               "nombre": "Prueba"})
        ok = (parada_dos is False and not r_dos.dejadas and "Di cuál paro" in d_dos["response"]
              and parada_cero is True and len(r_cero.dejadas) == 1
              and parada_nombre is True and [d["a_quien"] for d in r_nombre.dejadas] == ["Prueba"])
        return ok, "dos tareas: parada=%s dejadas=%s %r · ninguna: %s · nombrándola: %s" % (
            parada_dos, r_dos.dejadas, d_dos.get("response"), r_cero.dejadas, r_nombre.dejadas)

    await afila("«detener» sin nombre con varias tareas pregunta cuál; no cierra el recado de llamada", detener_sin_nombre)

    async def fijado_a_su_chat():
        """Lo dirigido a esa persona sale a su chat sin buscarla por nombre; fuera del evento del
        recado, un `chat_id` no vale.
        """
        class RouterConSuChat(RouterQueApunta):
            def _recados_de_llamada(self):
                return {"R": {"chat": AJENO, "nombre": "Prueba", "encargo": "que ya salgo"}}

        pedidos = []

        class AgenteWA:
            async def transmitir(self, nombre, chat_id, instruccion, **k):
                pedidos.append((nombre, chat_id, instruccion))
                return True

        r = RouterConSuChat()
        cl = bucle_de(r, evento=True, recado="R")
        cl.agent.gui.whatsapp_agente = AgenteWA()
        cl._envios_whatsapp = set()
        datos = {"send_whatsapp": {"to": "prueba", "chat_id": "570000000000@s.whatsapp.net",
                                   "message": "contéstame, tengo un recado de su parte"}}
        peticion, relevar = CL.ConversationalLoop._guarda_del_recado(cl, dict(datos), "R")
        CL.ConversationalLoop._relevar_a_whatsapp(cl, relevar, SEGUIMIENTO, peticion_del_dueno=peticion)
        fuera = bucle_de(r, evento=True)
        fuera.agent.gui.whatsapp_agente = AgenteWA()
        fuera._envios_whatsapp, fuera._chat_del_recado = set(), AJENO
        CL.ConversationalLoop._relevar_a_whatsapp(
            fuera, {"send_whatsapp": {"to": "Prueba", "chat_id": AJENO, "message": "hola"}}, "x",
            peticion_del_dueno="Prueba")
        await asyncio.sleep(0.05)
        ok = pedidos == [("Prueba", AJENO, "contéstame, tengo un recado de su parte"), ("Prueba", None, "hola")]
        return ok, "pedidos=%s" % pedidos

    await afila("en el evento del recado, lo de ella sale fijado a su chat; fuera de él un chat_id no vale",
                fijado_a_su_chat)

    async def aviso_final_sin_envios():
        """En el aviso final (`solo_contar`) no se escribe a nadie: se quita `send_whatsapp`, así no
        se llega a la guarda, que devolvería un aviso con motivo falso.
        """
        cl, lanzadas = bucle_entero(solo=True)
        with _ctx.redirect_stdout(_io.StringIO()):
            await cl._run_step("[EVENTO DEL SISTEMA: RECADO PARA PRUEBA · TERMINADO]\nx", 0, data_previa={
                "response": "Llamé a Prueba cinco veces y no contestó; ¿se lo escribo?",
                "send_whatsapp": {"to": "Prueba", "message": "que ya salgo"}})
        historial = cl.memory.compact_history
        ok = ("NO se hizo: send_whatsapp" in historial and "NO se mandó nada por WhatsApp a «Prueba»" not in historial
              and not lanzadas)
        return ok, "historial=%r" % historial[-300:]

    await afila("en el aviso final de un recado no se escribe a nadie: se quita y queda dicho, sin segundo aviso",
                aviso_final_sin_envios)

    async def contestar_que_es_llamar():
        """Un `contestar_llamada` que pide insistir, o que va a quien tiene un recado abierto,
        cuenta como `llamar`. La devolución es una sola llamada y queda fuera del recado.
        """
        class RouterConRecado(RouterQueApunta):
            def _recado_por_nombre(self, a_quien):
                return {"nombre": "Prueba"} if " ".join(str(a_quien).lower().split()) == "prueba" else None

        cl = bucle_de(RouterConRecado())
        es = CL.ConversationalLoop._es_cosa_de_llamar
        casos = {"insiste": es(cl, {"command": "contestar_llamada", "a_quien": "Juandi", "hasta_que_conteste": True}),
                 "dos veces": es(cl, {"command": "contestar_llamada", "a_quien": "Juandi", "intentos": 2}),
                 "con recado": es(cl, {"command": "contestar_llamada", "a_quien": "Prueba"}),
                 "sin recado": es(cl, {"command": "contestar_llamada", "a_quien": "Juandi"}),
                 "sin nombre": es(cl, {"command": "contestar_llamada"})}
        ok = casos == {"insiste": True, "dos veces": True, "con recado": True, "sin recado": False,
                       "sin nombre": False}
        return ok, "casos=%s" % casos

    await afila("«llámala hasta que conteste» con una que acaba de colgar, o con su recado abierto, es `llamar`",
                contestar_que_es_llamar)
    return filas


async def _saludo1_la_atendedora() -> list:
    """Banco de la Atendedora con dobles. Comprueba que un veredicto de voz que solo existe mientras
    suena Atlas no sale como dudoso, y que un «hola» al descolgar no se toma por eco del saludo.
    """
    import contextlib as _ctx, io as _io, re as _re
    from modulos.whatsapp import llamadas_nucleo as _n
    from modulos.whatsapp.llamadas import SALUDOS
    saludo = SALUDOS[True]
    hora = _re.compile(r"\d\d:\d\d:\d\d\.\d{3}")
    filas = []

    class Portero:
        frase_cerrada, ultima_palabra = True, 0.0

        def __init__(self):
            self.t = ""

        def texto(self):
            return self.t

        def oir(self, pcm):
            return False

        def reiniciar(self):
            self.t = ""

        def abrir(self):
            pass

        def cerrar(self):
            pass

    class Voz:
        def __init__(self, pcm=b"", tarda=0.0):
            self._precocinado, self.pcm, self.tarda, self.durante = {}, pcm, tarda, None

        async def decir(self, texto, *a, **k):
            if self.durante:
                self.durante()
            await asyncio.sleep(self.tarda)
            return self.pcm

        def precocinado(self, texto):
            return self._precocinado.get(texto)

    class Cabeza:
        def __init__(self, voz):
            self.voz, self.saludo, self.parte, self.en_curso = voz, saludo, None, None

        def saludo_pcm(self, saliente=False):
            return self.voz.precocinado(self.saludo) or b""

    def montar(voz=None):
        at = _n.Atendedora(cerebro=Cabeza(voz or Voz()))
        at.portero = Portero()
        at.turno = _n.Turno(portero=at.portero)
        at._oreja_de_corte = False
        enviados = []

        async def motor(m):
            enviados.append(m.get("t"))

        at.enviar_al_motor = motor
        at.en_llamada = at.linea = at.medio = at.contesto = True
        return at, enviados

    async def fila(que, prueba):
        try:
            ok, detalle = await prueba()
        except Exception as e:
            ok, detalle = False, f"{type(e).__name__}: {e}"
        filas.append((que, bool(ok), detalle))

    async def saludo_con_hora():
        at, enviados = montar(Voz(bytes(3200), 0.05))
        at._t_descolgo = time.monotonic() - 2.0
        salida = _io.StringIO()
        with _ctx.redirect_stdout(salida):
            await at._saludar_si_toca()
        lineas = salida.getvalue().splitlines()
        dicho = next((x for x in lineas if "ATLAS >" in x), "")
        aviso = next((x for x in lineas if "no estaba listo" in x), "")
        ok = ("decir" in enviados and bool(hora.search(aviso)) and bool(_re.search(r"a los 2\.\d s de descolgar", dicho))
              and "sintetizado en vivo en" in dicho)
        return ok, "aviso=%r · saludo=%r" % (aviso.strip(), dicho.strip())

    await fila("el saludo dice a qué hora salió, a los cuántos segundos de descolgar y cuánto costó en vivo",
               saludo_con_hora)

    async def no_se_calla_mientras_se_sintetiza():
        # Mientras el saludo se sintetiza, un «¿aló?» no hace callar a Atlas: callarse tiraba el
        # saludo.
        voz = Voz(bytes(3200), 0.05)
        at, enviados = montar(voz)

        def le_dicen_alo():
            at.portero.t = "¿aló?"
            ahora = time.monotonic()
            at.turno.hablo, at.turno.empezo, at.turno.t_texto = True, ahora, ahora
            asyncio.ensure_future(at.atender_mensaje({"t": "oigo", "pcm": _n._b64(bytes(1920))}))

        voz.durante = le_dicen_alo
        contestados = []
        at._contestar_ya = lambda texto, borrador, pausa: contestados.append(texto)
        salida = _io.StringIO()
        # Con la interrupción encendida (`ATLAS_LLAMADA_INTERRUMPIR`): apagada, nunca se calla.
        cortar, _n.CORTAR_SI_HABLAN_ENCIMA = _n.CORTAR_SI_HABLAN_ENCIMA, True
        try:
            with _ctx.redirect_stdout(salida):
                await at._saludar_si_toca()
                await asyncio.sleep(0.02)
        finally:
            _n.CORTAR_SI_HABLAN_ENCIMA = cortar
        # El «¿aló?» no se pierde: tras el saludo se contesta, o queda apuntado si solo acompañaba.
        recogido = contestados + list(getattr(at, "_sin_contestar", None) or [])
        ok = ("decir" in enviados and "callar" not in enviados and "me callo" not in salida.getvalue()
              and recogido == ["¿aló?"])
        return ok, "órdenes al motor: %s · su «¿aló?» tras el saludo: %s" % (enviados, recogido)

    await fila("si le hablan mientras el saludo se sintetiza en vivo, no se calla: el saludo sale igual, sin "
               "esperar al modelo", no_se_calla_mientras_se_sintetiza)

    def turno_con(at, texto, empezo):
        at.portero.t = texto
        at.turno.hablo, at.turno.empezo, at.turno.t_texto, at.turno.esta_cerrado = True, empezo, empezo, True

    async def hola_antes_del_saludo():
        contestados = {}
        for cual, sono_hace in (("antes", -0.5), ("eco", 3.0)):
            at, _ = montar()
            ahora = time.monotonic()
            at._sonando = [(ahora - sono_hace, 2.0, saludo, 0.0)]
            turno_con(at, "hola", ahora)
            at._contestar_ya = lambda texto, borrador, pausa, c=cual: contestados.setdefault(c, texto)
            with _ctx.redirect_stdout(_io.StringIO()):
                at._lo_que_dijeron_encima(saludo, saludo=True)
        ok = contestados == {"antes": "hola"}
        return ok, "contestados=%s (el «hola» de antes del saludo se contesta; el que llega detrás es su eco)" % (
            contestados,)

    await fila("un «hola» dicho antes de que suene el saludo no se toma por su eco (y el de detrás sí)",
               hola_antes_del_saludo)

    async def el_parte_al_colgar():
        at, _ = montar()
        ahora = time.monotonic()
        at._t_descolgo, at._t_saludo, at._saludo_dicho = ahora - 40.0, ahora - 5.0, saludo
        at._cuentas["su_voz"] = 10
        at._sonando = [(ahora - 5.0, 2.6, saludo, 0.0)]
        turno_con(at, "¿aló? ¿quién habla?", ahora - 1.0)
        salida = _io.StringIO()
        with _ctx.redirect_stdout(salida):
            await at.atender_mensaje({"t": "fin", "motivo": "hangup"})
        parte = at.cerebro.parte
        ok = (isinstance(parte, dict) and parte.get("descolgo") and parte.get("saludo") == saludo
              and 34.5 <= (parte.get("saludo_a_los") or 0) <= 35.5 and parte.get("su_voz") == 1.2
              and "quién habla" in (parte.get("dijo") or "") and 39.5 <= (parte.get("duro") or 0) <= 40.5
              and "mientras sonaba Atlas" in salida.getvalue() and "su voz 1.2 s" in salida.getvalue())
        return ok, "parte=%s · resumen=%r" % (parte, [x for x in salida.getvalue().splitlines() if "adelantadas" in x])

    await fila("al colgar queda el parte (saludo, a los cuántos s, su voz, lo que dijo sin contestar) y el resumen "
               "no llama «su voz» a lo que pasó mientras sonaba Atlas", el_parte_al_colgar)

    async def sin_voz_no_hay_saludo():
        at, enviados = montar(Voz(b"", 0.01))  # La síntesis en vivo no devuelve audio.
        at._t_descolgo = time.monotonic() - 1.0
        salida = _io.StringIO()
        with _ctx.redirect_stdout(salida):
            await at._saludar_si_toca()
            await at.atender_mensaje({"t": "fin", "motivo": "hangup"})
        parte = at.cerebro.parte
        ok = (isinstance(parte, dict) and parte.get("saludo") == "" and parte.get("saludo_a_los") is None
              and "ATLAS >" not in salida.getvalue() and "decir" not in enviados)
        return ok, "parte=%s · órdenes=%s" % (parte, enviados)

    await fila("si la síntesis del saludo no da nada, el parte no dice que saludó (la línea estuvo muda)",
               sin_voz_no_hay_saludo)

    async def su_voz_sin_su_eco():
        at, _ = montar()

        class Oreja:  # El detector marca «voz» también con el eco.
            def hay_voz(self, pcm):
                return True

        at._oreja_de_corte = Oreja()
        ahora = time.monotonic()
        at._boca_hasta = ahora + 2.0                  # su saludo sonando
        for _ in range(10):
            at._voz_del_paquete(bytes(1920), "dudoso")
        con_eco = at._cuentas.get("su_voz", 0)
        for _ in range(3):
            at._voz_del_paquete(bytes(1920), "otro")
        con_otro = at._cuentas.get("su_voz", 0)
        at._boca_hasta = ahora - 5.0  # Atlas calló hace rato: lo que se oye es de quien llama.
        for _ in range(4):
            at._voz_del_paquete(bytes(1920), None)
        callada = at._cuentas.get("su_voz", 0)
        ok = (con_eco, con_otro, callada) == (0, 3, 7)
        return ok, "su_voz: tras 10 «dudoso» con su voz en el aire=%s · +3 «otro»=%s · +4 sin su voz=%s" % (
            con_eco, con_otro, callada)

    await fila("«su voz» no suma los paquetes «dudoso» (su eco asentándose); sí «otro» y la voz con Atlas callada",
               su_voz_sin_su_eco)

    async def alo_y_su_eco_en_un_turno():
        resultados = {}
        for cual in ("encima", "parte"):
            at, _ = montar()
            ahora = time.monotonic()
            at.hablando = True
            at._sonando = [(ahora - 0.05, 2.6, saludo, 0.0)]     # el saludo acaba de empezar a sonar
            at.portero.t = "aló"  # El «aló» ya está transcrito.
            at.turno.hablo, at.turno.empezo, at.turno.t_texto = True, ahora - 0.5, ahora - 0.5
            with _ctx.redirect_stdout(_io.StringIO()):
                await at.atender_mensaje({"t": "oigo", "pcm": _n._b64(bytes(1920))})
            # El saludo vuelve por el altavoz y se transcribe detrás, en el mismo turno.
            at.portero.t = "aló " + saludo
            at.turno.hablo, at.turno.esta_cerrado, at.turno.t_texto = True, True, time.monotonic()
            contestado = []
            at._contestar_ya = lambda texto, borrador, pausa, c=contestado: c.append(texto)
            with _ctx.redirect_stdout(_io.StringIO()):
                if cual == "encima":
                    at._lo_que_dijeron_encima(saludo, saludo=True)
                    resultados[cual] = contestado + list(getattr(at, "_sin_contestar", None) or [])
                else:
                    await at.atender_mensaje({"t": "fin", "motivo": "hangup"})
                    resultados[cual] = (at.cerebro.parte or {}).get("dijo")
        ok = resultados == {"encima": ["aló"], "parte": "aló"}
        return ok, "lo que queda de «aló» + el eco del saludo: %s" % (resultados,)

    await fila("un «aló» de antes del saludo con su eco detrás en el mismo turno: queda solo «aló» (ni se le "
               "contesta su propio saludo ni va al parte)", alo_y_su_eco_en_un_turno)
    return filas


def _informe(pruebas) -> int:
    print("\n" + "=" * 64)
    mal = 0
    for que, ok, det in pruebas:
        mal += (not ok)
        print(f"  {'OK ' if ok else 'MAL'}  {que}\n         {det}")
    print("=" * 64)
    print(f"  {len(pruebas)-mal}/{len(pruebas)} bien")
    return 1 if mal else 0


async def main():
    bucle = asyncio.get_running_loop()

    print("")
    print("=" * 64)
    print("  EL ESTADO DE LA LLAMADA EN EL ROUTER")
    print("=" * 64)
    estado = await _el_estado_de_la_llamada(bucle)
    estado += await _coger_la_que_suena(bucle)
    estado += await _devolver_la_que_colgo(bucle)
    estado += await _recados_de_llamada_llamar1(bucle)
    estado += await _guardas_del_llamar_llamar1()
    estado += await _saludo1_la_atendedora()
    if CHAT is None:
        return _informe(estado)

    r = _router(bucle)

    print("=" * 64)
    print(f"  SUENA una llamada de {NOMBRE} ({CHAT})")
    print("=" * 64)

    # Emite el call_ringing que produce bridge.js al ver el <offer>.
    r._ev_call_ringing({"chat": CHAT, "es_video": False, "call_id": "PRUEBA1"})
    at = getattr(r, "_atendedora", None)
    if at is None:
        print("\n  FALLA: el router no monto la atendedora")
        _informe(estado)
        return 1
    turnos_al_sonar = len(at.cerebro.turnos)
    print(f"\n[1] contexto al sonar: {turnos_al_sonar} turno(s)")

    # Voz precocinada: su coste lo paga el arranque.
    await at.cerebro.preparar()

    for ev in ({"t": "entra", "callId": "PRUEBA1", "de": CHAT, "nombre": NOMBRE},
               {"t": "relays", "cuantos": 2},
               {"t": "contestada", "callId": "PRUEBA1"},
               {"t": "linea_abierta", "saliente": False}):
        r._ev_call_engine({"payload": ev})
        await asyncio.sleep(0.05)

    turnos_tras_entra = len(at.cerebro.turnos)
    print(f"[2] contexto DESPUES del 'entra': {turnos_tras_entra} turno(s)")

    for _ in range(120):
        if r.motor_llamadas.ordenes: break
        await asyncio.sleep(0.05)

    dijo = [o for o in r.motor_llamadas.ordenes if o.get("t") == "decir"]
    print(f"[3] ordenes que llegaron al motor: {[o.get('t') for o in r.motor_llamadas.ordenes]}")

    # El puente emite call_ended cuando otro dispositivo atiende la llamada.
    # El router no debe desmontar la Atendedora por ese evento.
    r._ev_call_ended({"chat": CHAT, "call_id": "PRUEBA1", "motivo": "terminate"})
    sobrevive = getattr(r, "_atendedora", None) is not None

    # El fin que termina la Atendedora es el del motor.
    r._ev_call_engine({"payload": {"t": "fin", "motivo": ""}})
    await asyncio.sleep(0.05)
    r._ev_call_ended({"chat": CHAT, "call_id": "PRUEBA1", "motivo": "terminate"})
    se_suelta = getattr(r, "_atendedora", None) is None
    print(f"[4] tras el 'terminate' del puente sigue viva: {sobrevive} · "
          f"tras el 'fin' del motor se suelta: {se_suelta}")

    # Si el motor contesta antes que la Atendedora, esta se pone al día con `entra` y `contestada`;
    # si no, trata la voz como tono.
    r2 = RouterDeWhatsApp.__new__(RouterDeWhatsApp)
    r2.gui = GuiFalsa(bucle)
    r2.puente = PuenteFalso()
    r2.motor_llamadas = MotorFalso()
    r2.estado = {"self_chat": "", "phone": "573000009999"}

    print("")
    print("=" * 64)
    print("  AHORA AL REVES: el motor descuelga ANTES de que el puente avise")
    print("=" * 64)
    for ev in ({"t": "entra", "callId": "PRUEBA2", "de": CHAT, "nombre": NOMBRE},
               {"t": "contestada", "callId": "PRUEBA2"},
               {"t": "linea_abierta", "saliente": False}):
        r2._ev_call_engine({"payload": ev})
        await asyncio.sleep(0.02)
    sin_atendedora = getattr(r2, "_atendedora", None) is None

    r2._ev_call_ringing({"chat": CHAT, "es_video": False, "call_id": "PRUEBA2"})
    at2 = getattr(r2, "_atendedora", None)
    if at2 is None:
        print("  FALLA: no monto la atendedora en el caso invertido")
        return 1
    await at2.cerebro.preparar()
    for _ in range(140):
        if at2.contesto and r2.motor_llamadas.ordenes:
            break
        await asyncio.sleep(0.05)
    al_dia = bool(at2.contesto)
    hablo2 = [o for o in r2.motor_llamadas.ordenes if o.get("t") == "decir"]
    print("[5] nacio despues: %s - se puso al dia (contesto=%s) - ordenes: %s"
          % (sin_atendedora, at2.contesto,
             [o.get("t") for o in r2.motor_llamadas.ordenes]))

    # Los `portero.X` del fuente deben existir en OidoGoogle.
    import re as _re
    from modulos.whatsapp.llamadas_nucleo import OidoGoogle as _Oido
    _src = open(_ruta_nucleo(), encoding="utf-8").read()
    _pide_metodos = set(_re.findall(r"portero\.([a-zA-Z_]+)\(", _src))
    _pide_attrs = set(_re.findall(r"portero\.([a-zA-Z_]+)(?!\w*\()", _src))
    _tiene = set(dir(_Oido)) | set(vars(_Oido()).keys())
    _faltan = sorted((_pide_metodos | _pide_attrs) - _tiene)
    print("[6] al oido se le piden %d nombres; faltan: %s"
          % (len(_pide_metodos | _pide_attrs), _faltan or "ninguno"))

    # Los turnos de quien llama se cargan con el `entra` del motor, no con
    # `call_ringing`, que el puente ya no emite.
    r3 = RouterDeWhatsApp.__new__(RouterDeWhatsApp)
    r3.gui = GuiFalsa(bucle)
    r3.puente = PuenteFalso()
    r3.motor_llamadas = MotorFalso()
    r3.estado = {"self_chat": "", "phone": "573000009999"}

    print("")
    print("=" * 64)
    print("  SIN PUENTE: solo el `entra` del motor de Go")
    print("=" * 64)
    r3._ev_call_engine({"payload": {
        "t": "entra", "callId": "PRUEBA3", "de": CHAT, "nombre": NOMBRE}})
    await asyncio.sleep(0.05)
    at3 = getattr(r3, "_atendedora", None)
    solo_con_entra = at3 is not None
    turnos3 = len(at3.cerebro.turnos) if at3 is not None else 0
    print(f"[7] con solo el `entra`: atendedora={solo_con_entra} "
          f"contexto={turnos3} turno(s)")

    # Un call_ringing tardío no monta otra Atendedora.
    antes = at3
    r3._ev_call_ringing({"chat": CHAT, "es_video": False, "call_id": "PRUEBA3"})
    no_la_pisa = getattr(r3, "_atendedora", None) is antes
    print(f"[8] el `call_ringing` tardio NO monta otra: {no_la_pisa}")

    pruebas = [
        ("el router carga el historial al sonar", turnos_al_sonar > 0, f"{turnos_al_sonar} turnos"),
        ("el 'entra' NO borra ese contexto", turnos_tras_entra >= turnos_al_sonar,
         f"{turnos_al_sonar} -> {turnos_tras_entra}"),
        ("la voz de Atlas sale hacia el motor", bool(dijo),
         f"{len(dijo)} orden(es) 'decir'"),
        ("el 'terminate' del puente NO mata la llamada del motor", sobrevive,
         "la atendedora sigue montada"),
        ("el 'fin' del motor SI la suelta", se_suelta,
         "la atendedora se solto"),
        ("si el motor descuelga antes, la atendedora se pone al dia", al_dia,
         "contesto=True pese a nacer tarde"),
        ("y con eso Atlas saluda igual", bool(hablo2),
         "%d orden(es) 'decir'" % len(hablo2)),
        ("no se le pide al oido nada que no exista", not _faltan,
         "sobran: %s" % (_faltan or "nada")),
        ("el `entra` del motor carga el contexto solo", solo_con_entra and turnos3 > 0,
         "%d turno(s) sin puente" % turnos3),
        ("y el `call_ringing` tardio no la pisa", no_la_pisa,
         "es la misma atendedora"),
    ] + estado
    return _informe(pruebas)

sys.exit(asyncio.run(main()))
