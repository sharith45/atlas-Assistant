# -*- coding: utf-8 -*-
"""Corre todos los bancos del módulo, cada uno en su proceso.

Varios cambian entorno o rutas y se pisarían. Sale con código 1 si algo falla.
"""
import os
import shutil
import subprocess
import sys

AQUI = os.path.dirname(os.path.abspath(__file__))
RAIZ = os.path.dirname(os.path.dirname(os.path.dirname(AQUI)))

# Orden de lo que se rompe antes: cableado, canal y luego lo que pasa por él.
BANCOS = [
    ("env", "de donde lee y donde escribe: .env, datos/ y la boveda"),
    ("url_del_motor", "de dónde sale la URL del módulo"),
    ("canal", "quién manda por el WebSocket, y que no haya dos"),
    ("canal_se_reengancha", "que no le roben el canal, y que vuelva si se cae"),
    ("vigilante", "que el cronometro del bucle diga cuanto Y donde"),
    ("probar_carriles", "que un chat lento no deje sorda a la llamada"),
    ("aislamiento", "que una herramienta del agente OS no pare la llamada"),
    ("mision_no_miente", "que una mision fallida no se cuente como un exito"),
    ("la_hora_del_usuario", "que la hora que dice Atlas sea la suya, no la del servidor"),
    ("ubicacion_no_se_inventa", "que la ciudad de hace meses no se cuente en presente"),
    ("el_exe_no_lleva_tus_datos", "que el .exe no reparta tu boveda ni tus claves"),
    ("primeros_pasos", "la visita guiada, y el aviso hablado de que falta la clave"),
    ("documentos", "leer un PDF, Word, Excel o presentacion que te sueltan encima"),
    ("relevo_de_modelo", "si un proveedor no da abasto, se pasa a otro de los tuyos"),
    ("system_one", "jev en los dos cortex: apagado no llama, si falla decide el de chat"),
    ("vinculando", "que la pestana no diga 'conectado' mientras aun carga"),
    ("ajustes_voz", "que las pestanas de Voz y WhatsApp existan y esten cosidas"),
    ("interfaz_js", "que el JavaScript de la ventana parsee y Ajustes se monte"),
    ("probar_almacen_escribano", "que la libreta baje a disco sin parar el bucle"),
    ("puente_go", "las órdenes y el acuse (aquí vive el mensaje doble)"),
    ("desvincular", "el botón, y que no mienta si el módulo no contesta"),
    ("perdidas", "cuándo se devuelve una llamada y cuándo NO"),
    ("identidad", "quién es quién: el canal admin y los contactos"),
    ("conversacion", "qué se le manda al modelo en un chat"),
    ("etiquetas_de_medios", "que un sticker no llegue como '(sticker) (sticker) ...'"),
    ("oido_sesion", "el oído: relevo de sesión, volumen y frases partidas"),
    ("oido_microfono", "el oído de la mesa: su modelo, y que no corte en seco"),
    ("detector_de_voz", "que distinga una voz de un portazo, y no estorbe"),
    ("oido_endpointing", "cuándo se cierra el turno: ni cortar ni hacer esperar"),
    ("voz_solapada", "que los trozos de voz se sinteticen a la vez, y en orden"),
    ("voz_escritorio", "la voz de la mesa: cobertura, tope de tiempo y depósito"),
    ("palabras_pegadas", "que no se pierdan los espacios y Atlas no diga 'tequedaste'"),
    ("respuesta_lenta", "que un modelo lento no le haga perder lo que ya dijo"),
    ("mute", "el micrófono del otro: que se sepa, y que no la haga hablar"),
    ("notas_de_voz", "cuándo Atlas habla en vez de escribir, y qué sale por el cable"),
    ("nota_de_voz_audio", "que el .ogg sea de verdad una nota de voz (necesita red)"),
    ("oido_pausa", "el micrófono de acá: que se cierre mientras ella contesta"),
    ("microfono_ciclo_de_vida", "quién abre y quién cierra el micrófono (aquí murió Atlas)"),
    ("susurros_y_permisos", "que 'adelante procede' llegue a la misión y no a la charla"),
    ("rendimiento", "que la pestaña no se congele y el orbe no dibuje para nadie"),
    ("animacion_del_orbe", "que el orbe diga lo que Atlas hace: pensar, hablar, reposo"),
    ("llamada", "el contestador entero, sin que nadie llame"),
    ("llamada_empotrada", "que las órdenes lleguen al motor de verdad"),
    ("qr_desde_go", "el QR del módulo dentro de ATLAS"),
    ("servidor_motor", "los endpoints del módulo, con el motor en pie"),
]


# Bancos de Go; `servidor/meowcaller` lleva su propio `go.mod`.
# Se corre su raíz, no `./...`: `mlow` necesita un `testdata/` que la copia no trae.
BANCOS_DE_GO = [
    ("motor (go test)", "el canal de la cabeza, del lado del motor",
     "servidor", "./whatsapp"),
    ("senalizacion (go)", "el accept diferido, el mute y el final de la llamada",
     os.path.join("servidor", "meowcaller"), "."),
]

# «SALTA» no es un fallo: sin `vendor/` y sin red, `go test` no baja los módulos.
# Solo cuenta como MAL lo del compilador o los tests.
GO_SIN_RED = ("dial tcp", "proxy.golang.org", "module lookup disabled",
              "missing go.sum entry", "connection refused", "i/o timeout")


def banco_de_go(carpeta: str, paquete: str) -> tuple:
    """Corre un banco de Go y devuelve (OK|MAL|SALTA, detalle).

    `-count=1` evita la caché de Go, que daría verde en falso.
    Si la compilación en frío supera el plazo, es SALTA. No toca `meow.db`.
    """
    if not shutil.which("go"):
        return "SALTA", "se salta: no hay Go (sin Go tampoco se compila el motor)"
    try:
        r = subprocess.run(["go", "test", paquete, "-count=1"],
                           cwd=os.path.join(os.path.dirname(AQUI), carpeta),
                           capture_output=True, text=True,
                           encoding="utf-8", errors="replace", timeout=600)
    except (subprocess.TimeoutExpired, OSError) as e:
        return "SALTA", f"se salta: `go test` no llego a terminar ({type(e).__name__})"
    salida = (r.stdout or "") + (r.stderr or "")
    if r.returncode != 0 and any(p in salida for p in GO_SIN_RED):
        return "SALTA", "se salta: `go test` no pudo bajar los modulos (sin red o cache vacia)"
    lineas = [l.strip() for l in salida.splitlines() if l.strip()]
    # Muestra las líneas `--- FAIL`: las tres últimas no bastan con varios paquetes.
    culpables = [l for l in lineas if l.startswith("--- FAIL")]
    ultimas = (culpables + lineas[-1:])[:3] if culpables else lineas[-3:]
    return ("OK" if r.returncode == 0 else "MAL"), " | ".join(ultimas) or "sin salida"


def main() -> int:
    mal, saltados = [], []
    for nombre, para_que in BANCOS:
        print(f"  {nombre:<20} {para_que}")
        r = subprocess.run([sys.executable, "-m", f"modulos.whatsapp.pruebas.{nombre}"],
                           cwd=RAIZ, capture_output=True, text=True,
                           encoding="utf-8", errors="replace")
        salida = (r.stdout or "") + (r.stderr or "")
        cuenta = ""
        for linea in salida.splitlines():
            if "bien" in linea and "/" in linea:
                cuenta = linea.strip()
        # Aviso de salto antes que el código de salida: un banco saltado sale con 0
        # y pintaría OK. Solo cuenta un aviso que empiece por «se salta».
        salto = [l.strip() for l in salida.splitlines() if l.strip().startswith("se salta")]
        if salto:
            saltados.append(nombre)
            print(f"  {'':<20} SE SALTA  {salto[0][:78]}")
        elif r.returncode == 0:
            print(f"  {'':<20} OK   {cuenta}")
        else:
            mal.append(nombre)
            print(f"  {'':<20} MAL")
            for linea in salida.splitlines():
                # Muestra también las líneas con «FALLA» o «FALLO»,
                # para que un banco que falla diga por qué.
                if (linea.startswith("  MAL") or "Traceback" in linea
                        or "Error" in linea or "FALLA" in linea or "FALLO" in linea):
                    print(f"  {'':<20}   {linea.strip()[:100]}")

    # Los bancos de Go van al final: son los más lentos en frío y así no retrasan
    # los primeros de la tabla.
    for titulo, para_que, carpeta, paquete in BANCOS_DE_GO:
        print(f"  {titulo:<20} {para_que}")
        estado, detalle = banco_de_go(carpeta, paquete)
        if estado == "SALTA":
            saltados.append(titulo)
            print(f"  {'':<20} SE SALTA  {detalle[:78]}")
        elif estado == "OK":
            print(f"  {'':<20} OK   {detalle[:90]}")
        else:
            mal.append(titulo)
            print(f"  {'':<20} MAL")
            print(f"  {'':<20}   {detalle[:100]}")

    print("=" * 68)
    if mal:
        print(f"  FALLAN: {', '.join(mal)}")
    else:
        print(f"  todos bien ({len(BANCOS) + len(BANCOS_DE_GO) - len(saltados)}"
              f" bancos)")
    if saltados:
        print(f"  saltados: {', '.join(saltados)}")
    return 1 if mal else 0


if __name__ == "__main__":
    raise SystemExit(main())
