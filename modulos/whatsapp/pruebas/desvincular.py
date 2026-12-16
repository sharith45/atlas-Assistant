# -*- coding: utf-8 -*-
"""Banco del botón «Desvincular número»: pide el logout, espera su acuse y aparta la libreta."""
import io
import json
import os
import shutil
import sys
import tempfile
import threading
from http.server import BaseHTTPRequestHandler, HTTPServer

RAIZ = os.path.dirname(os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__)))))
sys.path.insert(0, RAIZ)

pedidos = []


class ModuloFalso(BaseHTTPRequestHandler):
    respuesta = {"ok": True, "detalle": "sesión cerrada en WhatsApp; "
                                        "medios descargados borrados"}

    def do_POST(self):
        pedidos.append(("POST", self.path))
        cuerpo = json.dumps(self.respuesta).encode()
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(cuerpo)))
        self.end_headers()
        self.wfile.write(cuerpo)

    def do_GET(self):
        # Como el módulo real, responde 405 a GET: una petición GET no puede desvincular.
        pedidos.append(("GET", self.path))
        self.send_response(405)
        self.end_headers()

    def log_message(self, *a):
        pass


servidor = HTTPServer(("127.0.0.1", 0), ModuloFalso)
puerto = servidor.server_address[1]
threading.Thread(target=servidor.serve_forever, daemon=True).start()
os.environ["ATLAS_WHATSAPP_URL"] = f"http://127.0.0.1:{puerto}"

from modulos.whatsapp import motor_llamadas, rutas          # noqa: E402
from modulos.whatsapp.router import RouterDeWhatsApp        # noqa: E402

motor_llamadas.URL_DEL_MOTOR = f"http://127.0.0.1:{puerto}"

# Aparta `almacen_dir()` en una carpeta temporal, no `sesion_dir()`: `desvincular()`
# mueve la libreta de `almacen_dir()`.
temporal = tempfile.mkdtemp()
os.makedirs(os.path.join(temporal, "sesion"), exist_ok=True)
libreta = os.path.join(temporal, "almacen")
os.makedirs(libreta, exist_ok=True)
io.open(os.path.join(libreta, "chats.json"), "w", encoding="utf-8").write("{}")
rutas.sesion_dir = lambda: os.path.join(temporal, "sesion")
rutas.almacen_dir = lambda: libreta


class PuenteFalso:
    def __init__(self):
        self.parado = False

    def stop(self):
        self.parado = True


class GuiFalsa:
    agent_loop = None

    def schedule_whatsapp_view_update(self, ms=0):
        pass


# Comprueba que sin respuesta del módulo no se da por desvinculado. Va antes que el caso bueno, que
# deja la libreta apartada.
r2 = RouterDeWhatsApp.__new__(RouterDeWhatsApp)
r2.gui = GuiFalsa()
r2.puente = PuenteFalso()
r2.motor_llamadas = object()
r2.estado = {"status": "connected", "phone": "573000009999"}
motor_llamadas.URL_DEL_MOTOR = "http://127.0.0.1:1"      # ahi no hay nadie
r2.desvincular()
sin_apartar = not any(n.startswith("almacen-de-antes-") for n in os.listdir(temporal))
motor_llamadas.URL_DEL_MOTOR = f"http://127.0.0.1:{puerto}"

r = RouterDeWhatsApp.__new__(RouterDeWhatsApp)
r.gui = GuiFalsa()
r.puente = PuenteFalso()
r.motor_llamadas = object()
r.estado = {"status": "connected", "phone": "573000009999"}
_puente_de_antes, _motor_de_antes = r.puente, r.motor_llamadas

r.desvincular()

# Comprueba que volver a vincular no crea otro motor.
# Sin bucle de agente no se abre canal: el sondeo y el hilo se sustituyen por dobles.
_motores_nuevos = []
_motor_real = motor_llamadas.MotorDeLlamadas
_hilo_real = threading.Thread


class _MotorContado:
    def __init__(self, *a, **k):
        _motores_nuevos.append(self)


class _HiloQuieto:
    def __init__(self, *a, **k):
        pass

    def start(self):
        pass


motor_llamadas.MotorDeLlamadas = _MotorContado
threading.Thread = _HiloQuieto
try:
    r.seguir_el_motor = lambda url: None
    r.conectar()
finally:
    motor_llamadas.MotorDeLlamadas = _motor_real
    threading.Thread = _hilo_real
_una_cabeza = not _motores_nuevos and r.motor_llamadas is _motor_de_antes

# Comprueba el aviso en `renderWhatsappState()` de `web/panel.html`, que solo lee `state.error`. Se
# recorta la función para no leer otras pestañas.
_panel = io.open(os.path.join(RAIZ, "web", "panel.html"), encoding="utf-8").read()
_ini = _panel.find("function renderWhatsappState(")
_fin = _panel.find("\n        function ", _ini + 1) if _ini >= 0 else -1
_vista = _panel[_ini:_fin] if _ini >= 0 and _fin > _ini else _panel[_ini:] if _ini >= 0 else ""

pruebas = [
    ("el aviso va a un campo que la pestaña sí pinta",
     "state.error" in _vista, "renderWhatsappState() lee state.error"),
    ("si el módulo no contesta, NO dice que desvinculó",
     r2.estado.get("status") == "error", str(r2.estado.get("status"))),
    ("y lo dice claro: el número sigue vinculado",
     "sigue vinculado" in str(r2.estado.get("error") or ""),
     str(r2.estado.get("error"))[:60]),
    ("y NO aparta la libreta de un número que sigue vinculado",
     sin_apartar, "la libreta se quedó donde estaba"),
]
pruebas += [
    ("le pide al módulo que desvincule, por POST",
     ("POST", "/desvincular") in pedidos, str(pedidos)),
    ("y NO por GET, que lo dispararía cualquiera",
     not any(m == "GET" for m, _ in pedidos), "solo POST"),
    # Volver a vincular reutiliza el puente y el motor: no crea un segundo motor.
    ("conserva el puente y el motor: volver a vincular los reutiliza",
     r.puente is _puente_de_antes and r.motor_llamadas is _motor_de_antes,
     "puente y motor de antes" if r.puente is _puente_de_antes else "los soltó"),
    ("y volver a vincular en el mismo arranque deja UN solo motor",
     _una_cabeza, "motores nuevos: %d" % len(_motores_nuevos)),
    ("la pestaña queda desconectada",
     r.estado.get("status") == "desconectado" and not r.estado.get("phone"),
     str(r.estado.get("status"))),
    # El aviso va en `error`, el único campo que pinta la pestaña: `error_detalle` no
    # existe en la vista y el aviso no se vería.
    ("y dice qué hay que hacer ahora",
     "QR" in str(r.estado.get("error") or ""),
     str(r.estado.get("error"))[:56]),
    # La libreta se aparta, no se borra: guarda las conversaciones del número, y un
    # botón pulsado por error no debe llevárselas.
    ("la libreta anterior se aparta, no se pierde",
     any(n.startswith("almacen-de-antes-") for n in os.listdir(temporal)),
     " · ".join(os.listdir(temporal))),
    ("y queda una libreta vacía lista para el número nuevo",
     os.path.isdir(libreta) and not os.listdir(libreta), "vacía"),
]


# Con `device_removed` el módulo responde `sesion_perdida`; a `POST /vincular` contesta que se
# reinicia y calla. Vincular debe pedir QR nuevo.
class ModuloSinSesion(BaseHTTPRequestHandler):
    vivo = True
    perdida = True
    pedidos = []

    def _json(self, codigo, datos):
        cuerpo = json.dumps(datos).encode()
        self.send_response(codigo)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(cuerpo)))
        self.end_headers()
        self.wfile.write(cuerpo)

    def do_GET(self):
        ModuloSinSesion.pedidos.append(("GET", self.path))
        if self.path == "/estado" and ModuloSinSesion.vivo:
            self._json(200, {"vinculado": not ModuloSinSesion.perdida, "numero": "",
                             "sesion_perdida": ModuloSinSesion.perdida,
                             "motivo_sesion": "device_removed" if ModuloSinSesion.perdida else "",
                             "en_pie_segundos": 500})
        else:
            self._json(503, {"ok": False})

    def do_POST(self):
        ModuloSinSesion.pedidos.append(("POST", self.path))
        if self.path == "/vincular":
            self._json(200, {"ok": True, "reinicia": True})
            ModuloSinSesion.vivo = False     # se cierra para arrancar en modo QR
        else:
            self._json(404, {"ok": False, "error": "no existe"})

    def log_message(self, *a):
        pass


sin_sesion = HTTPServer(("127.0.0.1", 0), ModuloSinSesion)
threading.Thread(target=sin_sesion.serve_forever, daemon=True).start()
motor_llamadas.URL_DEL_MOTOR = "http://127.0.0.1:%d" % sin_sesion.server_address[1]

levantados = []
motor_llamadas.asegurar_servidor_en_marcha = lambda *a, **k: (levantados.append(1) or (True, ""))
el_mando = {"se_puede": True}
try:
    import core.instancia as _instancia
    _instancia.puede_con_whatsapp = lambda: (el_mando["se_puede"],
                                             "" if el_mando["se_puede"] else "la otra Atlas tiene el mando")
except Exception:
    _instancia = None
from modulos.whatsapp import configuracion as _config_wa   # noqa: E402
_config_wa.poner_quedarse_desconectado = lambda *a, **k: None   # no tocar el disco real


def _router_sin_sesion():
    rs = RouterDeWhatsApp.__new__(RouterDeWhatsApp)
    rs.gui = GuiFalsa()
    rs.puente = PuenteFalso()
    rs.motor_llamadas = object()
    rs.estado = {"status": "desconectado"}
    return rs


def _reponer(perdida=True):
    ModuloSinSesion.vivo, ModuloSinSesion.perdida = True, perdida
    del ModuloSinSesion.pedidos[:]
    del levantados[:]


# Sesión perdida y «Vincular» pulsado: se pide el QR nuevo y se levanta el módulo.
_reponer()
rs1 = _router_sin_sesion()
rs1._vincular_de_nuevo_si_hace_falta()
pide_qr = ("POST", "/vincular") in ModuloSinSesion.pedidos
levanto = len(levantados) == 1
estado_tras = rs1.estado.get("status")

# Sin sesión perdida, «Vincular» no reinicia nada: no pide el QR ni levanta el módulo.
_reponer(perdida=False)
rs2 = _router_sin_sesion()
rs2._vincular_de_nuevo_si_hace_falta()
sin_perdida_no_toca = ("POST", "/vincular") not in ModuloSinSesion.pedidos and not levantados

# Sin permiso de mando, «Vincular» pide el QR pero no levanta el módulo.
_reponer()
el_mando["se_puede"] = False
rs3 = _router_sin_sesion()
rs3._vincular_de_nuevo_si_hace_falta()
sin_mando_no_levanta = ("POST", "/vincular") in ModuloSinSesion.pedidos and not levantados
el_mando["se_puede"] = True

# «Reconectar» sobre una sesión perdida no insiste: pasa al camino del QR.
_reponer()
rs4 = _router_sin_sesion()
rs4.estado = {"status": "desconectado_manual"}
rs4.reconectar()
for _ in range(60):                    # el QR se pide en un hilo
    if levantados:
        break
    import time as _t
    _t.sleep(0.1)
reconectar_no_insiste = ("POST", "/reconectar") not in ModuloSinSesion.pedidos
reconectar_va_al_qr = ("POST", "/vincular") in ModuloSinSesion.pedidos and len(levantados) == 1

sin_sesion.shutdown()

pruebas += [
    ("sesión cerrada desde el teléfono: 'Vincular' le pide un QR nuevo al módulo",
     pide_qr, str(ModuloSinSesion.pedidos[:4]) if not pide_qr else "POST /vincular"),
    ("y lo vuelve a levantar, una sola vez",
     levanto, "levantado %d vez/veces" % len(levantados) if not levanto else "1 vez"),
    ("y la pestaña enseña que está conectando, no 'desconectado'",
     estado_tras == "connecting", str(estado_tras)),
    ("sin sesión perdida, 'Vincular' no reinicia nada",
     sin_perdida_no_toca, "ni /vincular ni levantamiento"),
    ("en la Atlas sin el mando de WhatsApp no levanta el módulo",
     sin_mando_no_levanta, "lo levanta la que tiene el mando"),
    ("'Reconectar' sobre una sesión perdida no insiste con /reconectar",
     reconectar_no_insiste, "no pide /reconectar"),
    ("sino que va al camino del QR",
     reconectar_va_al_qr, "POST /vincular + levantar"),
]

servidor.shutdown()
shutil.rmtree(temporal, ignore_errors=True)

print("=" * 68)
mal = 0
for que, ok, det in pruebas:
    mal += (not ok)
    print("  " + ("OK " if ok else "MAL") + "  " + que + "\n         " + str(det))
print("=" * 68)
print("  " + str(len(pruebas) - mal) + "/" + str(len(pruebas)) + " bien")
raise SystemExit(1 if mal else 0)
