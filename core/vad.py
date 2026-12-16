# -*- coding: utf-8 -*-
"""Detección de voz con Silero VAD (sin torch): probabilidad de voz por trozo de 32 ms.
Sin modelo u onnxruntime, `hay_voz()` devuelve None.
"""
from __future__ import annotations

import logging
import os
import threading
from typing import Optional

logger = logging.getLogger("AtlasVAD")

# Probabilidad a partir de la que hay voz; 0,5 es el valor recomendado por Silero.
# Bajarla ayuda con micrófonos lejanos o salas muy vivas.
UMBRAL = float(os.getenv("ATLAS_VOZ_UMBRAL_VAD") or "0.5")

# Con 0 se apaga y todo vuelve al criterio de energía.
ENCENDIDO = (os.getenv("ATLAS_VAD") or "1").strip() not in ("0", "no", "off")

# El modelo espera exactamente esta cantidad de muestras por pasada, a 16 kHz:
# es la ventana con la que se entrenó.
MUESTRAS_POR_PASADA = 512

# El modelo necesita 576 muestras: 64 de la ventana anterior y 512 nuevas. Con solo 512 no falla,
# pero da valores casi nulos aunque haya voz.
MUESTRAS_DE_CONTEXTO = 64


# Sesión de onnxruntime compartida por todo el proceso: cargar el modelo es caro.
# El estado de la secuencia vive en cada DetectorDeVoz.
_SESION_COMPARTIDA = None
_CANDADO = threading.Lock()


def _ruta_del_modelo() -> Optional[str]:
    """Ruta del `.onnx`: primero `assets/` (el del ejecutable); después, el del paquete, para
    desarrollo.
    """
    try:
        from core.paths import app_root
        propio = os.path.join(app_root(), "assets", "silero_vad.onnx")
        if os.path.exists(propio):
            return propio
    except Exception:
        pass
    try:
        import silero_vad
        del silero_vad
        import importlib.util
        spec = importlib.util.find_spec("silero_vad")
        if spec and spec.origin:
            carpeta = os.path.join(os.path.dirname(spec.origin), "data")
            for nombre in ("silero_vad_16k_op15.onnx", "silero_vad.onnx"):
                ruta = os.path.join(carpeta, nombre)
                if os.path.exists(ruta):
                    return ruta
    except Exception:
        pass
    return None


class DetectorDeVoz:
    """Detecta si un trozo de audio trae voz humana.

    El modelo guarda estado: cada fuente necesita su propio detector; `reiniciar()` lo olvida
    entre intervenciones.
    """

    def __init__(self) -> None:
        self._sesion = None
        self._estado = None
        self._sobrante = None
        self._contexto = None
        self._np = None
        self._roto = False
        self._lock = threading.Lock()

    # Arranque
    @property
    def listo(self) -> bool:
        return self._sesion is not None

    def preparar(self) -> bool:
        """Carga el modelo; no lanza excepciones: si falla, se sigue sin él. Puede llamarse desde el
        hilo de calentamiento, para no pagar la carga en la primera frase.
        """
        if self._sesion is not None or self._roto or not ENCENDIDO:
            return self._sesion is not None
        try:
            import numpy as np
            import onnxruntime as ort
        except ImportError as e:
            logger.info(f"Sin detector de voz ({e}); se usa el nivel de audio.")
            self._roto = True
            return False

        ruta = _ruta_del_modelo()
        if not ruta:
            logger.info("No encuentro silero_vad.onnx; se usa el nivel de audio.")
            self._roto = True
            return False
        global _SESION_COMPARTIDA
        try:
            with _CANDADO:
                if _SESION_COMPARTIDA is None:
                    opciones = ort.SessionOptions()
                    # Un solo hilo por sesión: la inferencia es corta y repartirla cuesta más en
                    # sincronización de lo que ahorra, y quita CPU a Atlas.
                    opciones.inter_op_num_threads = 1
                    opciones.intra_op_num_threads = 1
                    _SESION_COMPARTIDA = ort.InferenceSession(
                        ruta, sess_options=opciones,
                        providers=["CPUExecutionProvider"])
                self._sesion = _SESION_COMPARTIDA
            self._np = np
            self.reiniciar()
            logger.info(f"Detector de voz listo ({os.path.basename(ruta)}).")
            return True
        except Exception as e:
            logger.warning(f"No pude cargar el detector de voz: {e}")
            self._roto = True
            return False

    def reiniciar(self) -> None:
        """Intervención nueva: se olvida lo que venía oyendo."""
        if self._np is None:
            return
        with self._lock:
            self._estado = self._np.zeros((2, 1, 128), dtype=self._np.float32)
            self._sobrante = self._np.zeros(0, dtype=self._np.float32)
            self._contexto = self._np.zeros(MUESTRAS_DE_CONTEXTO,
                                            dtype=self._np.float32)

    # Preparación del audio
    def probabilidad(self, pcm: bytes) -> Optional[float]:
        """Devuelve la probabilidad máxima de voz del trozo, o None.

        El máximo, no la media: promediar con el silencio borraría el arranque de una palabra.
        """
        if not self.listo:
            return None
        np = self._np
        try:
            muestras = np.frombuffer(pcm, dtype="<i2").astype(np.float32) / 32768.0
        except Exception:
            return None

        with self._lock:
            if self._sobrante is None:
                self.reiniciar()
            datos = np.concatenate([self._sobrante, muestras])
            n = (len(datos) // MUESTRAS_POR_PASADA) * MUESTRAS_POR_PASADA
            self._sobrante = datos[n:]
            if n == 0:
                return None

            mejor = 0.0
            sr = np.array(16000, dtype=np.int64)
            for i in range(0, n, MUESTRAS_POR_PASADA):
                cruda = datos[i:i + MUESTRAS_POR_PASADA]
                # Antepone la cola de la ventana anterior: sin ese contexto el modelo no detecta
                # bien la voz. Ver `MUESTRAS_DE_CONTEXTO`.
                ventana = np.concatenate([self._contexto, cruda]).reshape(1, -1)
                try:
                    salida, self._estado = self._sesion.run(
                        None, {"input": ventana, "state": self._estado, "sr": sr})
                except Exception as e:
                    logger.warning(f"El detector de voz falló: {e}")
                    self._sesion = None
                    self._roto = True
                    return None
                self._contexto = cruda[-MUESTRAS_DE_CONTEXTO:]
                mejor = max(mejor, float(salida[0][0]))
            return mejor

    def hay_voz(self, pcm: bytes) -> Optional[bool]:
        """Devuelve True o False según el detector; None si no hay detector y toca usar el nivel de
        audio.
        """
        p = self.probabilidad(pcm)
        return None if p is None else p >= UMBRAL
