# -*- coding: utf-8 -*-
"""Banco del endpointing: cuándo termina un turno de voz, midiendo espera y frase entera.

Una ventana corta espera menos pero corta más frases; se miran juntas.
"""
from __future__ import annotations

import os
import sys

AQUI = os.path.dirname(os.path.abspath(__file__))
RAIZ = os.path.dirname(os.path.dirname(os.path.dirname(AQUI)))
if RAIZ not in sys.path:
    sys.path.insert(0, RAIZ)

from core import oido as mod_oido        # noqa: E402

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
            print(f"        -> {detalle}")


# Reloj simulado.

# Retraso de la entrega final de Google (la corregida y puntuada) tras el último sonido.
# Es el valor del control.
RETRASO_ENTREGA_FINAL_MS = 2250

# Ventana del reloj antiguo, contada desde la entrega de Google.
VENTANA_VIEJA_MS = 1500

# Google repite el texto al corregir; cada repetición reinicia el reloj sin palabras nuevas.
# Sin ellas el control no reproduce el fallo.
MS_ENTRE_CORRECCIONES = 500

# Mismo paso que las tandas de `core/listen.py` (`MS_POR_TANDA`).
# Con uno más fino, el banco simularía más precisión que el bucle real.
PASO_MS = mod_oido.MS_POR_TANDA


def mismas_palabras(uno: str, otro: str) -> bool:
    """Dice si dos textos tienen las mismas palabras, sin mirar mayúsculas, comas ni tildes: la
    entrega corregida de Google las añade.
    """
    def _limpio(t):
        return [p.strip(",.;:¿?¡!…").lower() for p in t.split()]
    return _limpio(uno) == _limpio(otro)


def _ventana(texto: str, cerrada: bool, regla_colgada: bool) -> float:
    """Devuelve en ms el silencio que pide el texto antes de cerrar el turno.

    Con regla_colgada=False solo hay dos ventanas: la corta si Google puntuó, la normal si no.
    """
    if regla_colgada:
        return mod_oido.espera_segun_lo_dicho(texto, cerrada)
    return mod_oido.MS_SILENCIO_SI_CERRÓ if cerrada else mod_oido.MS_SILENCIO_COMO_MUCHO


def simular(entregas, sonidos, *, criterio: str, ventana_ms: float = VENTANA_VIEJA_MS,
            cerrada: bool = False, regla_colgada: bool = True,
            horizonte_ms: int = 15_000):
    """Simula un turno: `(espera_ms, texto_al_cerrar)` o `(None, texto)` si no cierra.
    `entregas`: pares `(ms, texto)`; `sonidos`: instantes con voz.
    «viejo»: un reloj por entrega; «nuevo»: silencio y gracia.
    """
    pendientes = sorted(entregas)
    i = 0
    ultimo = ""
    palabras_vistas = 0
    ms_entrega = None  # Última entrega de Google, tenga o no palabras nuevas.
    ms_palabras = None  # Última entrega que trajo palabras nuevas.

    t = 0
    while t <= horizonte_ms:
        while i < len(pendientes) and pendientes[i][0] <= t:
            ultimo = pendientes[i][1]
            i += 1
            ms_entrega = t
            # Se cuentan palabras, no mensajes: una entrega corregida repite lo mismo y no debe
            # reiniciar el reloj de palabras.
            cuantas = len(ultimo.split())
            if cuantas > palabras_vistas:
                palabras_vistas = cuantas
                ms_palabras = t

        oidos = [s for s in sonidos if s <= t]
        ms_sonido = oidos[-1] if oidos else None
        if ms_entrega is None or ms_sonido is None:
            t += PASO_MS
            continue

        espera_ms = t - ms_sonido  # Silencio percibido: desde el último sonido real.

        if criterio == "viejo":
            if t - ms_entrega >= ventana_ms:
                return espera_ms, ultimo
        else:
            sin_texto_ms = t - ms_palabras
            # El techo duro se aplica a los dos relojes.
            if (espera_ms >= mod_oido.MS_ESPERA_MAXIMA
                    or sin_texto_ms >= mod_oido.MS_ESPERA_MAXIMA):
                return espera_ms, ultimo
            if (espera_ms >= _ventana(ultimo, cerrada, regla_colgada)
                    and sin_texto_ms >= mod_oido.MS_GRACIA_TRANSCRIPCION):
                return espera_ms, ultimo

        t += PASO_MS
    return None, ultimo


def _corrigiendo(texto: str, corregido: str, fin: int, retraso_ms: int):
    """Entrega de Google tras el silencio, con el mismo texto que la anterior: no mueve el reloj de
    palabras, sí el de entregas.
    """
    repeticiones = [(ms, texto) for ms in
                    range(fin + MS_ENTRE_CORRECCIONES, fin + retraso_ms,
                          MS_ENTRE_CORRECCIONES)]
    return repeticiones + [(fin + retraso_ms, corregido)]


def guion_colgado(retraso_ms: int = RETRASO_ENTREGA_FINAL_MS):
    """Frase que se corta en palabra colgada: «necesito que te comuniques con Chari para»."""
    fin = 1500
    a_medias = "necesito que te comuniques con Chari para"
    entregas = [
        (0,     "necesito"),
        (400,   "necesito que"),
        (800,   "necesito que te comuniques"),
        (1200,  "necesito que te comuniques con Chari"),
        (fin,   a_medias),
    ] + _corrigiendo(a_medias, "Necesito que te comuniques con Chari para",
                     fin, retraso_ms)
    return entregas, list(range(0, fin + 1, PASO_MS)), fin


def guion_normal(retraso_ms: int = RETRASO_ENTREGA_FINAL_MS):
    """Frase corriente, ni colgada ni puntuada."""
    fin = 1200
    entera = "hola buenas tardes Atlas"
    entregas = [
        (0,    "hola"),
        (400,  "hola buenas"),
        (800,  "hola buenas tardes"),
        (fin,  entera),
    ] + _corrigiendo(entera, "Hola, buenas tardes, Atlas", fin, retraso_ms)
    return entregas, list(range(0, fin + 1, PASO_MS)), fin


def guion_colgado_continua():
    """Frase colgada que la persona sigue: la pausa de 600 ms queda entre la ventana normal y la de
    colgada.

    Si se suben las ventanas desde el .env, la pausa tiene que subir con ellas.
    """
    fin_1 = 1500
    pausa = 600
    sigue = fin_1 + pausa
    entregas = [
        (0,     "necesito"),
        (800,   "necesito que te comuniques con Chari"),
        (fin_1, "necesito que te comuniques con Chari para"),
        (sigue, "necesito que te comuniques con Chari para que le digas"),
    ]
    sonidos = (list(range(0, fin_1 + 1, PASO_MS))
               + list(range(sigue, sigue + 301, PASO_MS)))
    return entregas, sonidos


def guion_estoy():
    """Frase en dos turnos: «estoy» y «probando».

    Google puntúa «Estoy.» como oración completa. Si se creyera ese punto,
    la ventana bajaría a MS_SILENCIO_SI_CERRÓ y la continuación llegaría tarde.
    """
    entregas = [(0, "estoy"), (650, "estoy probando")]
    sonidos = [0] + list(range(600, 901, PASO_MS))
    return entregas, sonidos


# Última palabra

# Palabras con las que nadie termina de hablar en español.
DEJAN_COLGADO = ["para", "que", "y", "porque", "de"]

# Palabras con las que sí se termina: «gracias» y «bien» son respuestas de una sola
# palabra. Si esperaran de más, se notaría en cada turno corto.
CIERRAN = ["haces", "gracias", "bien"]

# Solo la forma sin tilde va en la lista: «dime que» queda colgada; «dime qué» ya es pregunta.
# Con la acentuada, esperan de más las frases cortas.
PARES_CON_TILDE = [
    ("que", "qué"), ("como", "cómo"), ("cuando", "cuándo"), ("donde", "dónde"),
    ("si", "sí"), ("mas", "más"), ("cual", "cuál"), ("cuales", "cuáles"),
    ("quien", "quién"), ("quienes", "quiénes"),
    ("el", "él"), ("tu", "tú"), ("mi", "mí"), ("de", "dé"),
]


def probar_frase_colgada() -> None:
    print("\n  1. LA ÚLTIMA PALABRA: ¿había terminado o estaba cogiendo aire?")

    fallan = [p for p in DEJAN_COLGADO if not mod_oido.frase_colgada(p)]
    comprobar("Las que dejan colgado, colgado dejan", not fallan,
              f"{', '.join(DEJAN_COLGADO)} -> colgada" if not fallan
              else f"no la ven colgada: {', '.join(fallan)}")

    fallan = [p for p in CIERRAN if mod_oido.frase_colgada(p)]
    comprobar("Y con las que sí se termina, no se espera de más", not fallan,
              f"{', '.join(CIERRAN)} -> cierran" if not fallan
              else f"las da por colgadas: {', '.join(fallan)}")

    comprobar("Mira la última palabra, no la frase entera",
              mod_oido.frase_colgada("necesito que te comuniques con Chari para")
              and not mod_oido.frase_colgada("dime qué te dijo Chari"),
              "'...con Chari para' colgada, '...te dijo Chari' no")

    # Google entrega con puntuación y mayúscula inicial: la lista no se ve afectada.
    comprobar("Ni la coma ni la mayúscula la despistan",
              mod_oido.frase_colgada("Necesito hablar contigo Y,")
              and mod_oido.frase_colgada("dile a Chari, que"),
              "'...contigo Y,' y '...Chari, que' siguen colgadas")

    comprobar("Una transcripción vacía no cuenta como colgada",
              not mod_oido.frase_colgada("") and not mod_oido.frase_colgada("   "),
              "'' y '   ' -> no colgada")

    # `frase_colgada` compara en minúsculas: la lista tiene que estar en minúsculas.
    sueltas = [p for p in mod_oido.PALABRAS_QUE_DEJAN_COLGADO if p != p.lower()]
    comprobar("La lista está toda en minúsculas", not sueltas,
              f"{len(mod_oido.PALABRAS_QUE_DEJAN_COLGADO)} palabras"
              if not sueltas else f"con mayúsculas: {sueltas}")


def probar_tildes() -> None:
    print("\n  2. LAS TILDES: 'que' deja colgado, 'qué' es una frase entera")

    coladas = [con for _, con in PARES_CON_TILDE
               if con in mod_oido.PALABRAS_QUE_DEJAN_COLGADO]
    comprobar("Ninguna acentuada se ha colado en la lista", not coladas,
              f"{len(PARES_CON_TILDE)} pares mirados"
              if not coladas else f"COLADAS: {', '.join(coladas)}")

    faltan = [sin for sin, _ in PARES_CON_TILDE
              if sin not in mod_oido.PALABRAS_QUE_DEJAN_COLGADO]
    comprobar("Y ninguna sin acentuar se ha caído de ella", not faltan,
              f"{len(PARES_CON_TILDE)} pares mirados"
              if not faltan else f"FALTAN: {', '.join(faltan)}")

    rotos = [f"{sin}/{con}" for sin, con in PARES_CON_TILDE
             if not (mod_oido.frase_colgada(f"dime {sin}")
                     and not mod_oido.frase_colgada(f"dime {con}"))]
    comprobar("Y cada par se comporta al revés que su pareja", not rotos,
              "que/qué, como/cómo, cuando/cuándo, donde/dónde, si/sí..."
              if not rotos else f"iguales los dos lados: {', '.join(rotos)}")

    # `según` lleva tilde: no tiene pareja sin acentuar con la que confundirse.
    comprobar("'según' sigue con su tilde, que no tiene pareja",
              "según" in mod_oido.PALABRAS_QUE_DEJAN_COLGADO,
              "es preposición siempre, no hay 'segun' que valga")


# Tres ventanas

def probar_las_tres_ventanas() -> None:
    corta = mod_oido.MS_SILENCIO_SI_CERRÓ
    normal = mod_oido.MS_SILENCIO_COMO_MUCHO
    larga = mod_oido.MS_SILENCIO_SI_COLGADA

    print("\n  3. LAS TRES VENTANAS "
          f"(cerrada {corta:.0f} / normal {normal:.0f} / colgada {larga:.0f} ms)")

    comprobar("Una frase que sonó terminada corta ya",
              mod_oido.espera_segun_lo_dicho("Bien, ¿y tú qué haces?", True) == corta,
              f"'Bien, ¿y tú qué haces?' cerrada -> {corta:.0f} ms")

    # Frases de cuatro palabras: con menos, entraría la regla de «esto todavía no es una frase»
    # y daría la ventana larga.
    comprobar("Una corriente espera la de en medio",
              mod_oido.espera_segun_lo_dicho("estoy probando el micrófono", False) == normal,
              f"'estoy probando el micrófono' -> {normal:.0f} ms")

    comprobar("Una que quedó a medias espera la larga",
              mod_oido.espera_segun_lo_dicho(
                  "necesito que te comuniques con Chari para", False) == larga,
              f"'...con Chari para' -> {larga:.0f} ms")

    # Si la puntuación de Google mandara, «...para.» cortaría en la ventana corta.
    # La palabra colgada gana aunque Google la dé por cerrada.
    comprobar("La palabra colgada gana aunque Google la dé por cerrada",
              mod_oido.espera_segun_lo_dicho(
                  "necesito que te comuniques con Chari para", True) == larga,
              f"cerrada=True y aun así {larga:.0f} ms, no {corta:.0f}")

    # Una o dos palabras sin puntuar no son frase, aunque no acaben en palabra colgada:
    # esperan la ventana larga, como «podría».
    comprobar("Una o dos palabras sueltas todavía no son una frase",
              mod_oido.espera_segun_lo_dicho("estoy", False) == larga
              and mod_oido.espera_segun_lo_dicho("podría", False) == larga,
              f"'estoy' y 'podría' esperan {larga:.0f} ms: menos de "
              f"{mod_oido.PALABRAS_PARA_CREERSE_EL_PUNTO} palabras")

    comprobar("Y las tres son tres, no dos disfrazadas",
              corta < normal < larga,
              f"{corta:.0f} < {normal:.0f} < {larga:.0f} ms")

    # techo_de_espera() (core/listen.py) debe dejar sitio a la ventana y a la gracia:
    # si la ventana llega al techo, la gracia nunca se aplica.
    gracia = mod_oido.MS_GRACIA_TRANSCRIPCION
    sin_sitio = [v for v in (400, 900, 1600, 2000, 2500, 4000)
                 if mod_oido.techo_de_espera(v) < v + gracia]
    comprobar("El techo deja sitio a la ventana Y a la gracia, la pongan donde la pongan",
              not sin_sitio,
              f"se quedan sin sitio: {sin_sitio}" if sin_sitio else
              f"probado con 400..4000 ms, gracia {gracia:.0f} ms "
              f"(techo base {mod_oido.MS_ESPERA_MAXIMA:.0f} ms)")

    comprobar("Con una ventana corta, el techo sigue mandando",
              mod_oido.techo_de_espera(400) == mod_oido.MS_ESPERA_MAXIMA,
              f"ventana 400 ms -> techo {mod_oido.techo_de_espera(400):.0f} ms")


# Control A/B: reloj viejo frente a reloj nuevo.

def probar_ab() -> None:
    print("\n  4. A/B DEL RELOJ  (retraso de entrega medido: "
          f"{RETRASO_ENTREGA_FINAL_MS} ms)")

    casos = [
        ("frase colgada  '...con Chari para'", guion_colgado()),
        ("frase corriente '...buenas tardes'", guion_normal()),
    ]

    def _ms(v):
        return f"{v:5.0f} ms" if v is not None else "no cerró"

    mejoras = []
    for nombre, (entregas, sonidos, _fin) in casos:
        viejo, texto_v = simular(entregas, sonidos, criterio="viejo")
        nuevo, texto_n = simular(entregas, sonidos, criterio="nuevo")
        etiqueta = nombre.split()[1]
        print(f"      {nombre}")
        print(f"        A) un reloj, ventana desde la entrega : {_ms(viejo)}")
        print(f"        B) dos relojes, desde el silencio real: {_ms(nuevo)}")

        # Un turno que no cierra es un fallo, igual que uno lento. Se comprueba primero,
        # porque las comprobaciones siguientes dependen de él.
        cerraron = viejo is not None and nuevo is not None
        comprobar(f"Ninguno de los dos se queda sin cerrar ({etiqueta})",
                  cerraron, f"viejo {_ms(viejo)}, nuevo {_ms(nuevo)}")
        if not cerraron:
            continue
        mejoras.append((etiqueta, viejo, nuevo))
        comprobar(f"Y ninguno de los dos corta la frase ({etiqueta})",
                  mismas_palabras(texto_v, texto_n),
                  f"{texto_n!r}")

    # Control: el reloj viejo debe reproducir el fallo (retraso de entrega más ventana vieja).
    # Si no, las comprobaciones de abajo no sirven.
    esperado = RETRASO_ENTREGA_FINAL_MS + VENTANA_VIEJA_MS
    viejos = [v for _, v, _ in mejoras]
    comprobar("El control reproduce el fallo viejo",
              all(abs(v - esperado) <= PASO_MS for v in viejos),
              f"{', '.join(f'{v:.0f}' for v in viejos)} ms, esperado ~{esperado} ms")

    for etiqueta, viejo, nuevo in mejoras:
        comprobar(f"Con dos relojes se espera bastante menos ({etiqueta})",
                  nuevo < viejo * 0.7,
                  f"{nuevo:.0f} ms frente a {viejo:.0f} ms ({viejo / nuevo:.1f}x)")

    # El reloj viejo paga el retraso de entrega además de la ventana: al quitarle el retraso
    # al guion, solo baja el retraso.
    entregas, sonidos, _ = guion_colgado()
    con_retraso, _ = simular(entregas, sonidos, criterio="viejo")
    entregas, sonidos, _ = guion_colgado(retraso_ms=0)
    sin_retraso, _ = simular(entregas, sonidos, criterio="viejo")
    comprobar("El reloj viejo pagaba el retraso de entrega Y la ventana",
              abs((con_retraso - sin_retraso) - RETRASO_ENTREGA_FINAL_MS) <= PASO_MS,
              f"{con_retraso:.0f} ms con retraso, {sin_retraso:.0f} sin él: "
              f"{con_retraso - sin_retraso:.0f} ms de más")

    # El reloj nuevo no depende de cuánto tarde la entrega corregida, que no trae palabras
    # nuevas.
    entregas, sonidos, _ = guion_colgado()
    normal_, _ = simular(entregas, sonidos, criterio="nuevo")
    entregas, sonidos, _ = guion_colgado(retraso_ms=RETRASO_ENTREGA_FINAL_MS * 3)
    lento, _ = simular(entregas, sonidos, criterio="nuevo")
    comprobar("Y al nuevo le da igual lo que tarde la corregida",
              normal_ == lento,
              f"{normal_:.0f} ms con la corregida a {RETRASO_ENTREGA_FINAL_MS} ms "
              f"y {lento:.0f} ms con ella a {RETRASO_ENTREGA_FINAL_MS * 3} ms")


# Casos de turnos partidos

def probar_casos_del_log() -> None:
    print("\n  5. LOS DOS TURNOS PARTIDOS DEL LOG REAL")

    entregas, sonidos = guion_colgado_continua()
    espera, texto = simular(entregas, sonidos, criterio="nuevo")
    comprobar("'...con Chari para' aguanta hasta que remata la idea",
              texto.endswith("que le digas"),
              f"cerró en {espera:.0f} ms con {texto!r}")

    # Sin la regla de la palabra colgada, el turno se cortaría aunque los relojes estén bien.
    # La lista aporta tiempo que los relojes no dan.
    espera_c, texto_c = simular(entregas, sonidos, criterio="nuevo",
                                regla_colgada=False)
    comprobar("Y sin la regla de la palabra colgada se cortaría igual",
              not texto_c.endswith("que le digas"),
              f"sin la regla cerró en {espera_c:.0f} ms con {texto_c!r}")

    # Una palabra no basta para creer el punto: lo filtra PALABRAS_PARA_CREERSE_EL_PUNTO.
    # `estoy` no va en PALABRAS_QUE_DEJAN_COLGADO: «aquí estoy» es frase
    comprobar("'estoy' no se finge colgada, que no lo está",
              not mod_oido.frase_colgada("estoy"),
              "'aquí estoy' es una frase entera; lo protege el otro listón")

    comprobar("Una palabra suelta no basta para creerse el punto de Google",
              len("estoy".split()) < mod_oido.PALABRAS_PARA_CREERSE_EL_PUNTO,
              f"1 palabra, hacen falta {mod_oido.PALABRAS_PARA_CREERSE_EL_PUNTO}")

    comprobar("Y por eso 'estoy' suelto espera lo mismo que una colgada",
              mod_oido.espera_segun_lo_dicho("estoy", False)
              == mod_oido.MS_SILENCIO_SI_COLGADA,
              f"{mod_oido.espera_segun_lo_dicho('estoy', False):.0f} ms, "
              f"no los {mod_oido.MS_SILENCIO_COMO_MUCHO:.0f} de una frase corriente")

    entregas, sonidos = guion_estoy()
    espera, texto = simular(entregas, sonidos, criterio="nuevo", cerrada=False)
    comprobar("Así que 'estoy' espera y se lleva el 'probando'",
              texto == "estoy probando",
              f"cerró en {espera:.0f} ms con {texto!r}")

    # Control: con el criterio viejo, que se cree el punto de una palabra suelta,
    # la ventana corta cierra antes de que llegue la continuación.
    espera_c, texto_c = simular(entregas, sonidos, criterio="viejo",
                                ventana_ms=mod_oido.MS_SILENCIO_SI_CERRÓ)
    comprobar("Y creyéndose el punto, se partía en dos turnos",
              texto_c == "estoy",
              f"cerró en {espera_c:.0f} ms con {texto_c!r}, "
              f"y 'probando' se quedó fuera")


def main() -> int:
    print("\nBanco del endpointing del oído")
    print("=" * 66)
    print(f"  Reloj simulado, paso de {PASO_MS} ms. Sin red y sin micrófono.")

    probar_frase_colgada()
    probar_tildes()
    probar_las_tres_ventanas()
    probar_ab()
    probar_casos_del_log()

    print()
    print(f"{bien}/{bien + mal} bien.")
    return 1 if mal else 0


if __name__ == "__main__":
    sys.exit(main())
