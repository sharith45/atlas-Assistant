"""Registro de modelos de IA por proveedor, con su configuración y sus capacidades."""

from typing import Optional

# Registro global de modelos por id.
MODEL_REGISTRY = {}

# `IDS_PISADOS`: ids declarados más de una vez, {id: (proveedor_pisado,
# proveedor_que_manda)}. Se indexa solo por id; la última gana sin aviso.
IDS_PISADOS = {}

# Fuente única de base_url y variable de entorno por proveedor.
# `ModelConfig.provider` indica el proveedor de cada modelo.
PROVIDERS = {
    "nvidia": {
        "name": "NVIDIA NIM",
        "base_url": "https://integrate.api.nvidia.com/v1/",
        "env_key": "NVIDIA_API_KEY",
        # NIM hospedado no documenta caché de prompt: no se renueva nada.
        "cache": {"tipo": "desconocida", "renovar_cada_s": 0},
    },
    "deepseek": {
        "name": "DeepSeek (API oficial)",
        "base_url": "https://api.deepseek.com",
        "env_key": "DEEPSEEK_API_KEY",
        # Sola, en disco, y dura de horas a días: no hace falta renovarla.
        "cache": {"tipo": "automatica", "renovar_cada_s": 0},
    },
    "google": {
        "name": "Google (Gemini)",
        # Endpoint de compatibilidad OpenAI de Google: AsyncOpenAI funciona sin cambios.
        "base_url": "https://generativelanguage.googleapis.com/v1beta/openai/",
        "env_key": "GOOGLE_API_KEY",
        # Caché implícita de Gemini 2.5 y posteriores: caduca a los pocos minutos.
        # No se renueva, porque cada renovación gasta cuota gratuita.
        "cache": {"tipo": "implicita", "renovar_cada_s": 0, "minimo_tokens": 4096},
    },
    "antigravity": {
        "name": "Google Antigravity ",
        "base_url": "http://127.0.0.1:8088/v1/",
        "env_key": "ANTIGRAVITY_API_KEY",
        # Caché en bloques de 4.096 tokens. Un mensaje que cambia al final se parte
        # en `cortes_de_cache`. Solo probada con Gemini.
        "cache": {"tipo": "implicita", "renovar_cada_s": 120, "minimo_tokens": 4096,
                  "modelos": ("gemini-",), "por_turnos": True},
    },
    "typesafe": {
        "name": "TypeSafe (System One)",
        # No es protocolo OpenAI: solo `POST /v1/systemone`, con `{state, questions}`.
        # No genera texto; lo usa solo `TypeSafeAPI`.
        "base_url": "https://api.typesafe.ai/v1/",
        "env_key": "TYPESAFE_API_KEY",
        "openai_compatible": False,
        "cache": {"tipo": "ninguna", "renovar_cada_s": 0},
    },
}


def _compute_default_max_output(context_window: int) -> int:
    """Máximo de tokens de salida por defecto, según la ventana de contexto:
    65536 desde 512k; 32768 desde 256k; 16384 desde 128k; 8192 desde 64k;
    4096 desde 32k; 2048 desde 8k; 1024 por debajo.
    """
    if context_window >= 512_000:
        return 65536
    elif context_window >= 256_000:
        return 32768
    elif context_window >= 128_000:
        return 16384
    elif context_window >= 64_000:
        return 8192
    elif context_window >= 32_000:
        return 4096
    elif context_window >= 8_000:
        return 2048
    else:
        return 1024

class ModelConfig:
    """Configuración de un modelo de la API: ventanas, capacidades y proveedor."""
    def __init__(
        self,
        id: str,
        family: str,
        has_reasoning: bool = False,
        default_effort: str = "high",
        context_window: int = 4096,
        max_output_tokens: int = None,
        supports_system: bool = True,
        supports_json_object: bool = True,
        input_limit: int = None,
        provider: str = "nvidia",
        supports_chat: bool = True,
        al_vuelo: bool = False
    ):
        self.id = id
        self.family = family
        self.has_reasoning = has_reasoning
        self.default_effort = default_effort
        self.context_window = context_window
        self.supports_system = supports_system
        self.supports_json_object = supports_json_object
        self.input_limit = input_limit
        # True si el modelo redacta texto (`NvidiaAPI.chat_completion`); los de
        # TypeSafe no. Evita asignar un modelo mudo a un rol que habla.
        self.supports_chat = supports_chat
        # Clave de PROVIDERS. Por defecto "nvidia"; solo las clases con API propia
        # de un tercero, como DeepSeekDirect, la sobrescriben.
        self.provider = provider
        # True si `get_model_config` lo armó para un id fuera del catálogo.
        # Ventana y proveedor son heurísticas por el nombre.
        self.al_vuelo = al_vuelo
        
        if max_output_tokens is not None:
            self.max_output_tokens = max_output_tokens
        else:
            self.max_output_tokens = _compute_default_max_output(self.context_window)
        # Solo se registra en MODEL_REGISTRY si tiene id; uno vacío aparecería en el
        # selector de Ajustes.
        if id:
            if id in MODEL_REGISTRY:
                IDS_PISADOS[id] = (MODEL_REGISTRY[id].provider, provider)
            MODEL_REGISTRY[id] = self

class Models:
    """Modelos agrupados por familia, en clases anidadas."""
    
    # Familia Qwen (Alibaba).
    class Qwen:
        QWEN3_NEXT_80B = ModelConfig(
            id="qwen/qwen3-next-80b-a3b-instruct",
            family="qwen",
            has_reasoning=False,
            context_window=131072,
            supports_system=True,
            supports_json_object=True
        )
        QWEN3_5_122B = ModelConfig(
            id="qwen/qwen3.5-122b-a10b",
            family="qwen",
            has_reasoning=True,
            context_window=262144,
            supports_system=True,
            supports_json_object=False
        )
        QWEN3_5_397B = ModelConfig(
            id="qwen/qwen3.5-397b-a17b",
            family="qwen",
            has_reasoning=True,
            context_window=262144,
            supports_system=True,
            supports_json_object=False
        )

    # Familia Gemma (Google).
    class Gemma:
        GEMMA_2_2B_IT = ModelConfig(
            id="google/gemma-2-2b-it",
            family="gemma",
            has_reasoning=False,
            context_window=8192,
            supports_system=False, # Gemma no soporta el rol 'system' directamente en NVIDIA
            supports_json_object=False # Requiere esquema obligatorio en vLLM
        )
        GEMMA_2B = ModelConfig(
            id="google/gemma-2b",
            family="gemma",
            has_reasoning=False,
            context_window=4096,
            supports_system=False,
            supports_json_object=False
        )
        GEMMA_3_12B_IT = ModelConfig(
            id="google/gemma-3-12b-it",
            family="gemma",
            has_reasoning=True,
            default_effort="high",
            context_window=32768,
            supports_system=False,
            supports_json_object=False
        )
        GEMMA_3_4B_IT = ModelConfig(
            id="google/gemma-3-4b-it",
            family="gemma",
            has_reasoning=True,
            default_effort="high",
            context_window=32768,
            supports_system=False,
            supports_json_object=False
        )
        GEMMA_3N_E2B_IT = ModelConfig(
            id="google/gemma-3n-e2b-it",
            family="gemma",
            has_reasoning=True,
            default_effort="high",
            context_window=32768,
            supports_system=False,
            supports_json_object=False
        )
        GEMMA_3N_E4B_IT = ModelConfig(
            id="google/gemma-3n-e4b-it",
            family="gemma",
            has_reasoning=True,
            default_effort="high",
            context_window=32768,
            supports_system=False,
            supports_json_object=False
        )
        GEMMA_4_31B_IT = ModelConfig(
            id="google/gemma-4-31b-it",
            family="gemma",
            has_reasoning=True,
            default_effort="high",
            context_window=262144,
            supports_system=False,
            supports_json_object=False
        )
        RECURRENT_GEMMA_2B = ModelConfig(
            id="google/recurrentgemma-2b",
            family="gemma",
            has_reasoning=False,
            context_window=4096,
            supports_system=False,
            supports_json_object=False
        )
        CODEGEMMA_1_1_7B = ModelConfig(
            id="google/codegemma-1.1-7b",
            family="gemma",
            has_reasoning=False,
            context_window=4096,
            supports_system=False,
            supports_json_object=False
        )
        CODEGEMMA_7B = ModelConfig(
            id="google/codegemma-7b",
            family="gemma",
            has_reasoning=False,
            context_window=4096,
            supports_system=False,
            supports_json_object=False
        )
        DIFFUSIONGEMMA_26B = ModelConfig(
            id="google/diffusiongemma-26b-a4b-it",
            family="gemma",
            has_reasoning=True,
            default_effort="high",
            context_window=256000,
            supports_system=False,
            supports_json_object=False
        )

    # Familia DeepSeek (vía NVIDIA NIM).
    class DeepSeek:
        DEEPSEEK_CODER_6_7B = ModelConfig(
            id="deepseek-ai/deepseek-coder-6.7b-instruct",
            family="deepseek",
            has_reasoning=False,
            context_window=16384,
            supports_system=True,
            supports_json_object=True
        )
        DEEPSEEK_V4_FLASH = ModelConfig(
            id="deepseek-ai/deepseek-v4-flash",
            family="deepseek",
            has_reasoning=True,
            default_effort="high",
            context_window=1000000,
            supports_system=True,
            supports_json_object=False
        )
        DEEPSEEK_V4_PRO = ModelConfig(
            id="deepseek-ai/deepseek-v4-pro",
            family="deepseek",
            has_reasoning=True,
            default_effort="high",
            context_window=1000000,
            supports_system=True,
            supports_json_object=False
        )

    # DeepSeek: solo IDs V4 (`deepseek-chat` y `deepseek-reasoner`, de baja).
    # TypeSafe: tokens, no bytes: 64k por petición; 32k state + pregunta mayor.
    class TypeSafe:
        JEV_LATEST = ModelConfig(
            id="jev-latest",
            family="typesafe",
            provider="typesafe",
            has_reasoning=False,
            context_window=65536,
            # La salida no se factura; el valor existe para que ningún lector de este campo
            # reciba None.
            max_output_tokens=4096,
            supports_system=False,
            supports_json_object=False,
            supports_chat=False
        )
        # `jev-latest` cambia con cada versión de TypeSafe. Los umbrales de
        # `core/obsidian_memory.py` están calibrados con la 1.13; si no valen, fijar el ID.
        JEV_1_13_0 = ModelConfig(
            id="jev-1.13.0",
            family="typesafe",
            provider="typesafe",
            has_reasoning=False,
            context_window=65536,
            max_output_tokens=4096,
            supports_system=False,
            supports_json_object=False,
            supports_chat=False
        )

    class DeepSeekDirect:
        DEEPSEEK_V4_PRO = ModelConfig(
            id="deepseek-v4-pro",
            family="deepseek",
            provider="deepseek",
            has_reasoning=True,
            default_effort="high",
            context_window=1_000_000,
            max_output_tokens=384_000,
            supports_system=True,
            supports_json_object=True
        )
        DEEPSEEK_V4_FLASH = ModelConfig(
            id="deepseek-v4-flash",
            family="deepseek",
            provider="deepseek",
            has_reasoning=True,
            default_effort="high",
            context_window=1_000_000,
            max_output_tokens=384_000,
            supports_system=True,
            supports_json_object=True
        )

    # Google directo por el endpoint de compatibilidad con OpenAI.
    # Gemini 2.5 Pro, Flash y Flash-Lite están en baja: no usarlos para algo nuevo.
    class GoogleDirect:
        # Solo modelos que responden con la clave de la API: los Pro dan 429 en el
        # nivel gratuito.
        GEMINI_FLASH_LITE_LATEST = ModelConfig(
            id="gemini-flash-lite-latest",
            family="gemini",
            provider="google",
            has_reasoning=False,
            context_window=1_000_000,
            max_output_tokens=64_000,
            supports_system=True,
            supports_json_object=True
        )
        GEMINI_3_1_FLASH_LITE = ModelConfig(
            id="gemini-3.1-flash-lite",
            family="gemini",
            provider="google",
            has_reasoning=True,
            default_effort="low",
            context_window=1_000_000,
            max_output_tokens=64_000,
            supports_system=True,
            supports_json_object=True
        )
        GEMINI_3_5_FLASH_LITE = ModelConfig(
            id="gemini-3.5-flash-lite",
            family="gemini",
            provider="google",
            has_reasoning=False,
            context_window=1_000_000,
            max_output_tokens=64_000,
            supports_system=True,
            supports_json_object=True
        )
        GEMINI_FLASH_LATEST = ModelConfig(
            id="gemini-flash-latest",
            family="gemini",
            provider="google",
            has_reasoning=False,
            context_window=1_000_000,
            max_output_tokens=64_000,
            supports_system=True,
            supports_json_object=True
        )
        GEMINI_3_5_FLASH = ModelConfig(
            id="gemini-3.5-flash",
            family="gemini",
            provider="google",
            has_reasoning=False,
            context_window=1_000_000,
            max_output_tokens=64_000,
            supports_system=True,
            supports_json_object=True
        )
        GEMINI_3_6_FLASH = ModelConfig(
            id="gemini-3.6-flash",
            family="gemini",
            provider="google",
            has_reasoning=True,
            default_effort="high",
            context_window=1_000_000,
            max_output_tokens=64_000,
            supports_system=True,
            supports_json_object=True
        )
        GEMINI_3_1_PRO_PREVIEW = ModelConfig(
            id="gemini-3.1-pro-preview",
            family="gemini",
            provider="google",
            has_reasoning=True,
            default_effort="high",
            context_window=1_000_000,
            max_output_tokens=64_000,
            supports_system=True,
            supports_json_object=True
        )
        GEMINI_2_5_PRO = ModelConfig(
            id="gemini-2.5-pro",
            family="gemini",
            provider="google",
            has_reasoning=True,
            default_effort="high",
            context_window=1_000_000,
            max_output_tokens=65_536,
            supports_system=True,
            supports_json_object=True
        )

    # Modelos de Antigravity, servidos por el puente local (puerto 8088).
    # Única fuente del catálogo del proxy (`MODELOS_INFO`); los límites van por
    # backend.
    class Antigravity:
        # Los low, medium y high están retirados por Google: el cliente los sirve con
        # `gemini-3.8-flash-tiered` (`SUCESOR_DEL_3_8`).
        GEMINI_3_8_FLASH = ModelConfig(
            id="gemini-3.8-flash",
            family="gemini",
            provider="antigravity",
            has_reasoning=True,
            default_effort="high",
            context_window=1_048_576,
            max_output_tokens=65_536,
            supports_system=True,
            supports_json_object=True
        )
        GEMINI_3_8_FLASH_HIGH = ModelConfig(
            id="gemini-3.8-flash-high",
            family="gemini",
            provider="antigravity",
            has_reasoning=True,
            default_effort="high",
            context_window=1_048_576,
            max_output_tokens=65_536,
            supports_system=True,
            supports_json_object=True
        )
        GEMINI_3_8_FLASH_MEDIUM = ModelConfig(
            id="gemini-3.8-flash-medium",
            family="gemini",
            provider="antigravity",
            has_reasoning=True,
            default_effort="medium",
            context_window=1_048_576,
            max_output_tokens=65_536,
            supports_system=True,
            supports_json_object=True
        )
        GEMINI_3_8_FLASH_LOW = ModelConfig(
            id="gemini-3.8-flash-low",
            family="gemini",
            provider="antigravity",
            has_reasoning=True,
            default_effort="low",
            context_window=1_048_576,
            max_output_tokens=65_536,
            supports_system=True,
            supports_json_object=True
        )
        # Es el modelo que el IDE usa para sus niveles «flash» y «pro» (`tieredModelIds`).
        # Piensa alto por defecto (`thinkingLevel: 3`).
        GEMINI_3_8_FLASH_TIERED = ModelConfig(
            id="gemini-3.8-flash-tiered",
            family="gemini",
            provider="antigravity",
            has_reasoning=True,
            default_effort="high",
            context_window=1_048_576,
            max_output_tokens=65_536,
            supports_system=True,
            supports_json_object=True
        )

        # Piensa mucho incluso con `low`, y ese pensamiento cuenta dentro del tope:
        # con topes cortos la respuesta puede salir vacía. Se elige a mano.
        GEMINI_4_HYDROGEN_HIGH = ModelConfig(
            id="gemini-4-hydrogen-high",
            family="gemini",
            provider="antigravity",
            has_reasoning=True,
            default_effort="high",
            context_window=1_048_576,
            max_output_tokens=65_536,
            supports_system=True,
            supports_json_object=True
        )
        GEMINI_4_HYDROGEN_MEDIUM = ModelConfig(
            id="gemini-4-hydrogen-medium",
            family="gemini",
            provider="antigravity",
            has_reasoning=True,
            default_effort="medium",
            context_window=1_048_576,
            max_output_tokens=65_536,
            supports_system=True,
            supports_json_object=True
        )
        GEMINI_4_HYDROGEN_LOW = ModelConfig(
            id="gemini-4-hydrogen-low",
            family="gemini",
            provider="antigravity",
            has_reasoning=True,
            default_effort="low",
            context_window=1_048_576,
            max_output_tokens=65_536,
            supports_system=True,
            supports_json_object=True
        )
        # El xhigh no tiene `thinking_level` propio: se pide "high" con este
        # nombre (`_nivel_de_hydrogen`).
        GEMINI_4_HYDROGEN_XHIGH = ModelConfig(
            id="gemini-4-hydrogen-xhigh",
            family="gemini",
            provider="antigravity",
            has_reasoning=True,
            default_effort="high",
            context_window=1_048_576,
            max_output_tokens=65_536,
            supports_system=True,
            supports_json_object=True
        )

        # Gemini 3.7 Flash, retirado por Google: se sirve con el 3.8 Flash del mismo nivel
        # (`resolver_nombre_backend`).
        GEMINI_3_7_FLASH = ModelConfig(
            id="gemini-3.7-flash",
            family="gemini",
            provider="antigravity",
            has_reasoning=True,
            default_effort="medium",
            context_window=1_048_576,
            max_output_tokens=65_536,
            supports_system=True,
            supports_json_object=True
        )
        GEMINI_3_7_FLASH_HIGH = ModelConfig(
            id="gemini-3.7-flash-high",
            family="gemini",
            provider="antigravity",
            has_reasoning=True,
            default_effort="high",
            context_window=1_048_576,
            max_output_tokens=65_536,
            supports_system=True,
            supports_json_object=True
        )
        GEMINI_3_7_FLASH_MEDIUM = ModelConfig(
            id="gemini-3.7-flash-medium",
            family="gemini",
            provider="antigravity",
            has_reasoning=True,
            default_effort="medium",
            context_window=1_048_576,
            max_output_tokens=65_536,
            supports_system=True,
            supports_json_object=True
        )
        GEMINI_3_7_FLASH_LOW = ModelConfig(
            id="gemini-3.7-flash-low",
            family="gemini",
            provider="antigravity",
            has_reasoning=True,
            default_effort="low",
            context_window=1_048_576,
            max_output_tokens=65_536,
            supports_system=True,
            supports_json_object=True
        )

        # Gemini 3.6 Flash, retirado: se sirve con el 3.8.
        GEMINI_3_6_FLASH = ModelConfig(
            id="gemini-3.6-flash",
            family="gemini",
            provider="antigravity",
            has_reasoning=True,
            default_effort="medium",
            context_window=1_048_576,
            max_output_tokens=65_536,
            supports_system=True,
            supports_json_object=True
        )
        GEMINI_3_6_FLASH_HIGH = ModelConfig(
            id="gemini-3.6-flash-high",
            family="gemini",
            provider="antigravity",
            has_reasoning=True,
            default_effort="high",
            context_window=1_048_576,
            max_output_tokens=65_536,
            supports_system=True,
            supports_json_object=True
        )
        GEMINI_3_6_FLASH_MEDIUM = ModelConfig(
            id="gemini-3.6-flash-medium",
            family="gemini",
            provider="antigravity",
            has_reasoning=True,
            default_effort="medium",
            context_window=1_048_576,
            max_output_tokens=65_536,
            supports_system=True,
            supports_json_object=True
        )
        GEMINI_3_6_FLASH_LOW = ModelConfig(
            id="gemini-3.6-flash-low",
            family="gemini",
            provider="antigravity",
            has_reasoning=True,
            default_effort="low",
            context_window=1_048_576,
            max_output_tokens=65_536,
            supports_system=True,
            supports_json_object=True
        )

        # Retirado: se sirve con el 3.8 Flash del mismo nivel; su techo de salida es el del 3.8
        # (65,536).
        GEMINI_3_1_PRO = ModelConfig(
            id="gemini-3.1-pro",
            family="gemini",
            provider="antigravity",
            has_reasoning=True,
            default_effort="low",
            context_window=1_048_576,
            max_output_tokens=65_536,
            supports_system=True,
            supports_json_object=True
        )
        GEMINI_3_1_PRO_LOW = ModelConfig(
            id="gemini-3.1-pro-low",
            family="gemini",
            provider="antigravity",
            has_reasoning=True,
            default_effort="low",
            context_window=1_048_576,
            max_output_tokens=65_536,
            supports_system=True,
            supports_json_object=True
        )
        GEMINI_3_1_PRO_HIGH = ModelConfig(
            id="gemini-3.1-pro-high",
            family="gemini",
            provider="antigravity",
            has_reasoning=True,
            default_effort="high",
            context_window=1_048_576,
            max_output_tokens=65_536,
            supports_system=True,
            supports_json_object=True
        )

        # Ya no existen en Google (responden 404). Se mantienen para los roles que
        # los tienen elegidos; su 404 pasa el relevo a `PRIORIDAD_DE_RELEVO`.
        CLAUDE_SONNET_4_6 = ModelConfig(
            id="claude-sonnet-4-6",
            family="claude",
            provider="antigravity",
            has_reasoning=True,
            default_effort="high",
            context_window=250_000,
            max_output_tokens=64_000,
            supports_system=True,
            supports_json_object=True
        )
        CLAUDE_OPUS_4_6_THINKING = ModelConfig(
            id="claude-opus-4-6-thinking",
            family="claude",
            provider="antigravity",
            has_reasoning=True,
            default_effort="high",
            context_window=250_000,
            max_output_tokens=64_000,
            supports_system=True,
            supports_json_object=True
        )

        # GPT OSS: 131.072 de contexto y 32k de salida, según `fetchAvailableModels`.
        GPT_OSS_120B_MEDIUM = ModelConfig(
            id="gpt-oss-120b-medium",
            family="gpt-oss",
            provider="antigravity",
            has_reasoning=True,
            default_effort="medium",
            context_window=131_072,
            max_output_tokens=32_768,
            supports_system=True,
            supports_json_object=True
        )

        # Agentes retirados: `gemini-pro-agent` da 404 y va a `gemini-3.8-flash-high`.
        # `gemini-3-flash-agent` va a `gemini-3-flash`, que sigue activo.
        GEMINI_PRO_AGENT = ModelConfig(
            id="gemini-pro-agent",
            family="gemini",
            provider="antigravity",
            has_reasoning=True,
            default_effort="high",
            context_window=1_048_576,
            max_output_tokens=65_536,
            supports_system=True,
            supports_json_object=True
        )
        GEMINI_3_FLASH_AGENT = ModelConfig(
            id="gemini-3-flash-agent",
            family="gemini",
            provider="antigravity",
            has_reasoning=True,
            default_effort="low",
            context_window=1_048_576,
            max_output_tokens=65_536,
            supports_system=True,
            supports_json_object=True
        )
        # Según la lista de Google: 1,048,576 de contexto y 65,536 de salida. Piensa alto por
        # defecto y acepta `thinking_level`.
        GEMINI_3_FLASH = ModelConfig(
            id="gemini-3-flash",
            family="gemini",
            provider="antigravity",
            has_reasoning=True,
            default_effort="high",
            context_window=1_048_576,
            max_output_tokens=65_536,
            supports_system=True,
            supports_json_object=True
        )
        # Contexto y salida de 65,536, según declara `fetchAvailableModels`.
        GEMINI_3_1_FLASH_IMAGE = ModelConfig(
            id="gemini-3.1-flash-image",
            family="gemini",
            provider="antigravity",
            has_reasoning=False,
            default_effort="none",
            context_window=65_536,
            max_output_tokens=65_536,
            supports_system=True,
            supports_json_object=False
        )
        GEMINI_3_1_FLASH_LITE = ModelConfig(
            id="gemini-3.1-flash-lite",
            family="gemini",
            provider="antigravity",
            has_reasoning=True,
            default_effort="low",
            context_window=1_048_576,
            max_output_tokens=8_192,
            supports_system=True,
            supports_json_object=True
        )
        # Flash-Lite que usa el IDE para búsqueda, consultas y commits. Comparte id
        # con Google directo, y gana este: el registro va por id.
        GEMINI_3_5_FLASH_LITE = ModelConfig(
            id="gemini-3.5-flash-lite",
            family="gemini",
            provider="antigravity",
            has_reasoning=True,
            default_effort="low",
            context_window=1_048_576,
            max_output_tokens=65_535,
            supports_system=True,
            supports_json_object=True
        )
        # Gemini 3.5 Flash low y extra-low, retirados: se sirven con gemini-3.8-flash-low.
        GEMINI_3_5_FLASH_LOW = ModelConfig(
            id="gemini-3.5-flash-low",
            family="gemini",
            provider="antigravity",
            has_reasoning=True,
            default_effort="low",
            context_window=1_048_576,
            max_output_tokens=65_536,
            supports_system=True,
            supports_json_object=True
        )
        GEMINI_3_5_FLASH_EXTRA_LOW = ModelConfig(
            id="gemini-3.5-flash-extra-low",
            family="gemini",
            provider="antigravity",
            has_reasoning=True,
            default_effort="low",
            context_window=1_048_576,
            max_output_tokens=65_536,
            supports_system=True,
            supports_json_object=True
        )
        # Va con su propio nombre; el antiguo gemini-3.1-pro-low ya da 404.
        GEMINI_2_5_PRO = ModelConfig(
            id="gemini-2.5-pro",
            family="gemini",
            provider="antigravity",
            has_reasoning=True,
            default_effort="high",
            context_window=1_048_576,
            max_output_tokens=32_768,
            supports_system=True,
            supports_json_object=True
        )
        # Se sirve con el backend de Flash-Lite (`resolver_nombre_backend`), así que
        # su salida llega solo a 8.192.
        GEMINI_2_5_FLASH = ModelConfig(
            id="gemini-2.5-flash",
            family="gemini",
            provider="antigravity",
            has_reasoning=True,
            default_effort="low",
            context_window=1_048_576,
            max_output_tokens=8_192,
            supports_system=True,
            supports_json_object=True
        )

    # Familia Mistral (Mistral/Mixtral).
    class Mistral:
        MISTRAL_SMALL_4_119B = ModelConfig(
            id="mistralai/mistral-small-4-119b-2603",
            family="mistral",
            has_reasoning=True,
            default_effort="high",
            context_window=256000,
            supports_system=True,
            supports_json_object=False
        )
        MISTRAL_LARGE_3_675B = ModelConfig(
            id="mistralai/mistral-large-3-675b-instruct-2512",
            family="mistral",
            has_reasoning=True,
            default_effort="high",
            context_window=128000,
            supports_system=True,
            supports_json_object=False
        )
        MISTRAL_LARGE = ModelConfig(
            id="mistralai/mistral-large",
            family="mistral",
            has_reasoning=False,
            context_window=128000,
            supports_system=True,
            supports_json_object=True
        )
        MISTRAL_LARGE_2 = ModelConfig(
            id="mistralai/mistral-large-2-instruct",
            family="mistral",
            has_reasoning=False,
            context_window=128000,
            supports_system=True,
            supports_json_object=True
        )
        MISTRAL_MEDIUM = ModelConfig(
            id="mistralai/mistral-medium-3.5-128b",
            family="mistral",
            has_reasoning=True,
            default_effort="high",
            context_window=256000,
            supports_system=True,
            supports_json_object=False
        )
        MISTRAL_NEMOTRON = ModelConfig(
            id="mistralai/mistral-nemotron",
            family="mistral",
            has_reasoning=False,
            context_window=128000,
            supports_system=True,
            supports_json_object=True
        )
        MISTRAL_7B_V03 = ModelConfig(
            id="mistralai/mistral-7b-instruct-v0.3",
            family="mistral",
            has_reasoning=False,
            context_window=32768,
            supports_system=True,
            supports_json_object=True
        )
        MINISTRAL_14B = ModelConfig(
            id="mistralai/ministral-14b-instruct-2512",
            family="mistral",
            has_reasoning=False,
            context_window=256000,
            supports_system=True,
            supports_json_object=True
        )
        MIXTRAL_8X22B = ModelConfig(
            id="mistralai/mixtral-8x22b-v0.1",
            family="mistral",
            has_reasoning=True,
            default_effort="high",
            context_window=64000,
            supports_system=True,
            supports_json_object=False
        )
        MIXTRAL_8X7B = ModelConfig(
            id="mistralai/mixtral-8x7b-instruct-v0.1",
            family="mistral",
            has_reasoning=False,
            context_window=32768,
            supports_system=True,
            supports_json_object=True
        )
        CODESTRAL_22B = ModelConfig(
            id="mistralai/codestral-22b-instruct-v0.1",
            family="mistral",
            has_reasoning=False,
            context_window=32768,
            supports_system=True,
            supports_json_object=True
        )
        NV_MISTRAL_NEMO = ModelConfig(
            id="nv-mistralai/mistral-nemo-12b-instruct",
            family="mistral",
            has_reasoning=False,
            context_window=128000,
            supports_system=True,
            supports_json_object=True
        )

    # Familia Llama.
    class Llama:
        LLAMA_3_1_70B = ModelConfig(
            id="meta/llama-3.1-70b-instruct",
            family="llama",
            has_reasoning=False,
            context_window=131072,
            supports_system=True,
            supports_json_object=True
        )
        LLAMA_3_1_8B = ModelConfig(
            id="meta/llama-3.1-8b-instruct",
            family="llama",
            has_reasoning=False,
            context_window=131072,
            supports_system=True,
            supports_json_object=True
        )
        LLAMA_3_2_11B = ModelConfig(
            id="meta/llama-3.2-11b-vision-instruct",
            family="llama",
            has_reasoning=False,
            context_window=131072,
            supports_system=True,
            supports_json_object=True
        )
        LLAMA_3_2_1B = ModelConfig(
            id="meta/llama-3.2-1b-instruct",
            family="llama",
            has_reasoning=False,
            context_window=131072,
            supports_system=True,
            supports_json_object=True
        )
        LLAMA_3_2_3B = ModelConfig(
            id="meta/llama-3.2-3b-instruct",
            family="llama",
            has_reasoning=False,
            context_window=131072,
            supports_system=True,
            supports_json_object=True
        )
        LLAMA_3_2_90B = ModelConfig(
            id="meta/llama-3.2-90b-vision-instruct",
            family="llama",
            has_reasoning=False,
            context_window=131072,
            supports_system=True,
            supports_json_object=True
        )
        LLAMA_3_3_70B = ModelConfig(
            id="meta/llama-3.3-70b-instruct",
            family="llama",
            has_reasoning=False,
            context_window=128000,
            supports_system=True,
            supports_json_object=True
        )
        LLAMA_4_MAVERICK = ModelConfig(
            id="meta/llama-4-maverick-17b-128e-instruct",
            family="llama",
            has_reasoning=False,
            context_window=131072,
            supports_system=True,
            supports_json_object=True
        )
        LLAMA_GUARD_4 = ModelConfig(
            id="meta/llama-guard-4-12b",
            family="llama",
            has_reasoning=False,
            context_window=163840,
            supports_system=True,
            supports_json_object=True
        )
        LLAMA2_70B = ModelConfig(
            id="meta/llama2-70b",
            family="llama",
            has_reasoning=False,
            context_window=4096,
            supports_system=True,
            supports_json_object=True
        )
        CODELLAMA_70B = ModelConfig(
            id="meta/codellama-70b",
            family="llama",
            has_reasoning=False,
            context_window=100000,
            supports_system=True,
            supports_json_object=True
        )
        LLAMA3_CHATQA = ModelConfig(
            id="nvidia/llama3-chatqa-1.5-70b",
            family="llama",
            has_reasoning=False,
            context_window=131072,
            supports_system=True,
            supports_json_object=True
        )

    # Familia Nemotron (NVIDIA).
    class Nemotron:
        NEMOTRON_51B = ModelConfig(
            id="nvidia/llama-3.1-nemotron-51b-instruct",
            family="nemotron",
            has_reasoning=False,
            context_window=131072,
            supports_system=True,
            supports_json_object=True
        )
        NEMOTRON_70B = ModelConfig(
            id="nvidia/llama-3.1-nemotron-70b-instruct",
            family="nemotron",
            has_reasoning=False,
            context_window=128000,
            supports_system=True,
            supports_json_object=True
        )
        NEMOTRON_NANO_8B = ModelConfig(
            id="nvidia/llama-3.1-nemotron-nano-8b-v1",
            family="nemotron",
            has_reasoning=False,
            context_window=131072,
            supports_system=True,
            supports_json_object=True
        )
        NEMOTRON_NANO_VL = ModelConfig(
            id="nvidia/llama-3.1-nemotron-nano-vl-8b-v1",
            family="nemotron",
            has_reasoning=False,
            context_window=131072,
            supports_system=True,
            supports_json_object=True
        )
        NEMOTRON_SAFETY_GUARD = ModelConfig(
            id="nvidia/llama-3.1-nemotron-safety-guard-8b-v3",
            family="nemotron",
            has_reasoning=False,
            context_window=128000,
            supports_system=True,
            supports_json_object=True
        )
        NEMOTRON_ULTRA = ModelConfig(
            id="nvidia/llama-3.1-nemotron-ultra-253b-v1",
            family="nemotron",
            has_reasoning=False,
            context_window=131072,
            supports_system=True,
            supports_json_object=True
        )
        NEMOTRON_SUPER_49B_V1 = ModelConfig(
            id="nvidia/llama-3.3-nemotron-super-49b-v1",
            family="nemotron",
            has_reasoning=False,
            context_window=131072,
            supports_system=True,
            supports_json_object=True
        )
        NEMOTRON_SUPER_49B_V15 = ModelConfig(
            id="nvidia/llama-3.3-nemotron-super-49b-v1.5",
            family="nemotron",
            has_reasoning=False,
            context_window=131072,
            supports_system=True,
            supports_json_object=True
        )
        NEMOTRON_EMBED_1B = ModelConfig(
            id="nvidia/llama-nemotron-embed-1b-v2",
            family="nemotron",
            has_reasoning=False,
            context_window=8192,
            supports_system=True,
            supports_json_object=True
        )
        NEMOTRON_EMBED_VL = ModelConfig(
            id="nvidia/llama-nemotron-embed-vl-1b-v2",
            family="nemotron",
            has_reasoning=False,
            context_window=32768,
            supports_system=True,
            supports_json_object=True
        )
        NEMOTRON_3_NANO_OMNI = ModelConfig(
            id="nvidia/nemotron-3-nano-omni-30b-a3b-reasoning",
            family="nemotron",
            has_reasoning=True,
            default_effort="high",
            context_window=256000,
            supports_system=True,
            supports_json_object=False
        )
        NEMOTRON_CONTENT_SAFETY_REASONING = ModelConfig(
            id="nvidia/nemotron-content-safety-reasoning-4b",
            family="nemotron",
            has_reasoning=True,
            default_effort="high",
            context_window=128000,
            supports_system=True,
            supports_json_object=False
        )
        NEMOTRON_MINI_4B = ModelConfig(
            id="nvidia/nemotron-mini-4b-instruct",
            family="nemotron",
            has_reasoning=False,
            context_window=128000,
            supports_system=True,
            supports_json_object=True
        )
        NEMOTRON_NANO_3_30B = ModelConfig(
            id="nvidia/nemotron-nano-3-30b-a3b",
            family="nemotron",
            has_reasoning=False,
            context_window=262144,
            supports_system=True,
            supports_json_object=True
        )
        NEMOTRON_SUPER_120B = ModelConfig(
            id="nvidia/nemotron-3-super-120b-a12b",
            family="nemotron",
            has_reasoning=False,
            context_window=262144,
            supports_system=True,
            supports_json_object=True
        )
        NEMOTRON_ULTRA_550B = ModelConfig(
            id="nvidia/nemotron-3-ultra-550b-a55b",
            family="nemotron",
            has_reasoning=True,
            default_effort="high",
            context_window=1000000,
            supports_system=True,
            supports_json_object=False
        )
        NEMOTRON_4_340B = ModelConfig(
            id="nvidia/nemotron-4-340b-instruct",
            family="nemotron",
            has_reasoning=False,
            context_window=4096,
            supports_system=True,
            supports_json_object=True
        )
        NEMOTRON_NANO_9B_V2 = ModelConfig(
            id="nvidia/nvidia-nemotron-nano-9b-v2",
            family="nemotron",
            has_reasoning=False,
            context_window=4096,
            supports_system=True,
            supports_json_object=True
        )
        AI_SYNTHETIC_VIDEO_DETECTOR = ModelConfig(
            id="nvidia/ai-synthetic-video-detector",
            family="nemotron",
            has_reasoning=False,
            context_window=4096
        )
        COSMOS_REASON2_8B = ModelConfig(
            id="nvidia/cosmos-reason2-8b",
            family="nemotron",
            has_reasoning=True,
            default_effort="high",
            context_window=4096,
            supports_json_object=False
        )
        EMBED_QA_4 = ModelConfig(
            id="nvidia/embed-qa-4",
            family="nemotron",
            has_reasoning=False,
            context_window=4096
        )
        GLINER_PII = ModelConfig(
            id="nvidia/gliner-pii",
            family="nemotron",
            has_reasoning=False,
            context_window=4096
        )
        ISING_CALIBRATION = ModelConfig(
            id="nvidia/ising-calibration-1-35b-a3b",
            family="nemotron",
            has_reasoning=False,
            context_window=4096
        )
        LLAMA_3_1_NEMOGUARD_SAFETY = ModelConfig(
            id="nvidia/llama-3.1-nemoguard-8b-content-safety",
            family="nemotron",
            has_reasoning=False,
            context_window=131072
        )
        LLAMA_3_1_NEMOGUARD_TOPIC = ModelConfig(
            id="nvidia/llama-3.1-nemoguard-8b-topic-control",
            family="nemotron",
            has_reasoning=False,
            context_window=131072
        )
        LLAMA_3_2_NEMORETRIEVER_EMBED = ModelConfig(
            id="nvidia/llama-3.2-nemoretriever-1b-vlm-embed-v1",
            family="nemotron",
            has_reasoning=False,
            context_window=131072
        )
        LLAMA_3_2_NV_EMBEDQA = ModelConfig(
            id="nvidia/llama-3.2-nv-embedqa-1b-v1",
            family="nemotron",
            has_reasoning=False,
            context_window=131072
        )
        NEMORETRIEVER_PARSE = ModelConfig(
            id="nvidia/nemoretriever-parse",
            family="nemotron",
            has_reasoning=False,
            context_window=4096
        )
        NEMOTRON_3_CONTENT_SAFETY = ModelConfig(
            id="nvidia/nemotron-3-content-safety",
            family="nemotron",
            has_reasoning=False,
            context_window=128000
        )
        NEMOTRON_3_NANO_30B = ModelConfig(
            id="nvidia/nemotron-3-nano-30b-a3b",
            family="nemotron",
            has_reasoning=False,
            context_window=262144
        )
        NEMOTRON_3_5_CONTENT_SAFETY = ModelConfig(
            id="nvidia/nemotron-3.5-content-safety",
            family="nemotron",
            has_reasoning=False,
            context_window=128000
        )
        NEMOTRON_4_340B_REWARD = ModelConfig(
            id="nvidia/nemotron-4-340b-reward",
            family="nemotron",
            has_reasoning=False,
            context_window=4096
        )
        NEMOTRON_NANO_12B_V2_VL = ModelConfig(
            id="nvidia/nemotron-nano-12b-v2-vl",
            family="nemotron",
            has_reasoning=False,
            context_window=128000
        )
        NEVA_22B = ModelConfig(
            id="nvidia/neva-22b",
            family="nemotron",
            has_reasoning=False,
            context_window=4096
        )
        NV_EMBED_V1 = ModelConfig(
            id="nvidia/nv-embed-v1",
            family="nemotron",
            has_reasoning=False,
            context_window=4096
        )
        NV_EMBEDCODE_7B = ModelConfig(
            id="nvidia/nv-embedcode-7b-v1",
            family="nemotron",
            has_reasoning=False,
            context_window=4096
        )
        NV_EMBEDQA_E5 = ModelConfig(
            id="nvidia/nv-embedqa-e5-v5",
            family="nemotron",
            has_reasoning=False,
            context_window=4096
        )
        NV_EMBEDQA_MISTRAL = ModelConfig(
            id="nvidia/nv-embedqa-mistral-7b-v2",
            family="nemotron",
            has_reasoning=False,
            context_window=32768
        )
        NVCLIP = ModelConfig(
            id="nvidia/nvclip",
            family="nemotron",
            has_reasoning=False,
            context_window=4096
        )
        RIVA_TRANSLATE = ModelConfig(
            id="nvidia/riva-translate-4b-instruct",
            family="nemotron",
            has_reasoning=False,
            context_window=4096
        )
        RIVA_TRANSLATE_V11 = ModelConfig(
            id="nvidia/riva-translate-4b-instruct-v1.1",
            family="nemotron",
            has_reasoning=False,
            context_window=4096
        )
        VILA = ModelConfig(
            id="nvidia/vila",
            family="nemotron",
            has_reasoning=False,
            context_window=4096
        )

    # Familia GLM (Zhipu).
    class GLM:
        GLM_5_1 = ModelConfig(
            id="z-ai/glm-5.1",
            family="glm",
            has_reasoning=True,
            default_effort="high",
            context_window=200000,
            supports_system=True,
            supports_json_object=False
        )

    # Familia Step (Stepfun).
    class Step:
        STEP_3_5_FLASH = ModelConfig(
            id="stepfun-ai/step-3.5-flash",
            family="step",
            has_reasoning=True,
            default_effort="high",
            context_window=256000,
            supports_system=True,
            supports_json_object=False
        )
        STEP_3_7_FLASH = ModelConfig(
            id="stepfun-ai/step-3.7-flash",
            family="step",
            has_reasoning=True,
            default_effort="high",
            context_window=256000,
            supports_system=True,
            supports_json_object=False
        )

    # Familia Kimi (Moonshot).
    class Kimi:
        KIMI_K2_6 = ModelConfig(
            id="moonshotai/kimi-k2.6",
            family="kimi",
            has_reasoning=True,
            default_effort="high",
            context_window=262144,
            supports_system=True,
            supports_json_object=False
        )

    # Otras familias.
    class Other:
        YI_LARGE = ModelConfig(
            id="01-ai/yi-large",
            family="yi",
            has_reasoning=False,
            context_window=32768,
            supports_system=True,
            supports_json_object=True
        )
        DRACARYS_LLAMA = ModelConfig(
            id="abacusai/dracarys-llama-3.1-70b-instruct",
            family="llama",
            has_reasoning=False,
            context_window=131072,
            supports_system=True,
            supports_json_object=True
        )
        FUYU_8B = ModelConfig(
            id="adept/fuyu-8b",
            family="fuyu",
            has_reasoning=False,
            context_window=4096,
            supports_system=True,
            supports_json_object=True
        )
        JAMBA_1_5 = ModelConfig(
            id="ai21labs/jamba-1.5-large-instruct",
            family="jamba",
            has_reasoning=False,
            context_window=262144,
            supports_system=True,
            supports_json_object=True
        )
        SEA_LION_7B = ModelConfig(
            id="aisingapore/sea-lion-7b-instruct",
            family="sea-lion",
            has_reasoning=False,
            context_window=4096,
            supports_system=True,
            supports_json_object=True
        )
        BGE_M3 = ModelConfig(
            id="baai/bge-m3",
            family="bge",
            has_reasoning=False,
            context_window=8192
        )
        STARCODER2 = ModelConfig(
            id="bigcode/starcoder2-15b",
            family="starcoder",
            has_reasoning=False,
            context_window=16384
        )
        SEED_OSS = ModelConfig(
            id="bytedance/seed-oss-36b-instruct",
            family="seed",
            has_reasoning=False,
            context_window=512000
        )
        DBRX = ModelConfig(
            id="databricks/dbrx-instruct",
            family="dbrx",
            has_reasoning=False,
            context_window=32768,
            supports_system=True,
            supports_json_object=True
        )
        GRANITE_3_0_3B = ModelConfig(
            id="ibm/granite-3.0-3b-a800m-instruct",
            family="granite",
            has_reasoning=False,
            context_window=131072,
            supports_system=True,
            supports_json_object=True
        )
        GRANITE_3_0_8B = ModelConfig(
            id="ibm/granite-3.0-8b-instruct",
            family="granite",
            has_reasoning=False,
            context_window=131072,
            supports_system=True,
            supports_json_object=True
        )
        GRANITE_34B_CODE = ModelConfig(
            id="ibm/granite-34b-code-instruct",
            family="granite",
            has_reasoning=False,
            context_window=8192,
            supports_system=True,
            supports_json_object=True
        )
        GRANITE_8B_CODE = ModelConfig(
            id="ibm/granite-8b-code-instruct",
            family="granite",
            has_reasoning=False,
            context_window=8192,
            supports_system=True,
            supports_json_object=True
        )
        KOSMOS_2 = ModelConfig(
            id="microsoft/kosmos-2",
            family="kosmos",
            has_reasoning=False,
            context_window=4096,
            supports_system=True,
            supports_json_object=True
        )
        PHI_3_VISION = ModelConfig(
            id="microsoft/phi-3-vision-128k-instruct",
            family="phi",
            has_reasoning=False,
            context_window=128000,
            supports_system=True,
            supports_json_object=True
        )
        PHI_3_5_MOE = ModelConfig(
            id="microsoft/phi-3.5-moe-instruct",
            family="phi",
            has_reasoning=False,
            context_window=128000,
            supports_system=True,
            supports_json_object=True
        )
        PHI_4_MINI = ModelConfig(
            id="microsoft/phi-4-mini-instruct",
            family="phi",
            has_reasoning=False,
            context_window=128000,
            supports_system=True,
            supports_json_object=True
        )
        PHI_4_MULTIMODAL = ModelConfig(
            id="microsoft/phi-4-multimodal-instruct",
            family="phi",
            has_reasoning=False,
            context_window=128000,
            supports_system=True,
            supports_json_object=True
        )
        MINIMAX_2_7 = ModelConfig(
            id="minimaxai/minimax-m2.7",
            family="minimax",
            has_reasoning=False,
            context_window=204800,
            supports_system=True,
            supports_json_object=True
        )
        MINIMAX_3 = ModelConfig(
            id="minimaxai/minimax-m3",
            family="minimax",
            has_reasoning=False,
            context_window=1000000,
            supports_system=True,
            supports_json_object=True
        )
        GPT_OSS_120B = ModelConfig(
            id="openai/gpt-oss-120b",
            family="gpt-oss",
            has_reasoning=True,
            default_effort="high",
            context_window=128000,
            supports_json_object=False
        )
        GPT_OSS_20B = ModelConfig(
            id="openai/gpt-oss-20b",
            family="gpt-oss",
            has_reasoning=True,
            default_effort="high",
            context_window=128000,
            max_output_tokens=32768,
            supports_json_object=False
        )
        SARVAM_M = ModelConfig(
            id="sarvamai/sarvam-m",
            family="sarvam",
            has_reasoning=False,
            context_window=4096
        )
        ARCTIC_EMBED = ModelConfig(
            id="snowflake/arctic-embed-l",
            family="arctic",
            has_reasoning=False,
            context_window=4096
        )
        STOCKMARK = ModelConfig(
            id="stockmark/stockmark-2-100b-instruct",
            family="stockmark",
            has_reasoning=False,
            context_window=32000
        )
        SOLAR_10B = ModelConfig(
            id="upstage/solar-10.7b-instruct",
            family="solar",
            has_reasoning=False,
            context_window=4096,
            supports_system=True,
            supports_json_object=True
        )
        PALMYRA_CREATIVE = ModelConfig(
            id="writer/palmyra-creative-122b",
            family="palmyra",
            has_reasoning=False,
            context_window=32768,
            supports_system=True,
            supports_json_object=True
        )
        PALMYRA_FIN = ModelConfig(
            id="writer/palmyra-fin-70b-32k",
            family="palmyra",
            has_reasoning=False,
            context_window=32768,
            supports_system=True,
            supports_json_object=True
        )
        PALMYRA_MED = ModelConfig(
            id="writer/palmyra-med-70b",
            family="palmyra",
            has_reasoning=False,
            context_window=8192,
            supports_system=True,
            supports_json_object=True
        )
        PALMYRA_MED_32K = ModelConfig(
            id="writer/palmyra-med-70b-32k",
            family="palmyra",
            has_reasoning=False,
            context_window=32768,
            supports_system=True,
            supports_json_object=True
        )
        ZAMBA2 = ModelConfig(
            id="zyphra/zamba2-7b-instruct",
            family="zamba",
            has_reasoning=False,
            context_window=4096,
            supports_system=True,
            supports_json_object=True
        )

NVIDIA_MODELS = list(MODEL_REGISTRY.keys())

# Familias que miran imágenes (bloques `image_url`) y las que solo leen texto; la decisión es por
# familia, no por modelo.
_FAMILIAS_CON_OJOS = ("gemini", "claude", "gpt-4o", "gpt-4.1", "gpt-4-turbo", "gpt-5", "gpt-4v", "chatgpt",
                      "o3", "o4", "vision", "multimodal", "-vl", "vl-", "pixtral", "llama-4", "llama4", "grok-4",
                      "grok-vision", "nova", "gemma-3", "gemma3", "gemma-4", "gemma4", "kimi-vl", "internvl", "molmo",
                      "glm-4v", "glm-4.5v", "neva", "vila", "fuyu", "kosmos", "cosmos-reason", "-omni", "qwen3.5",
                      "qwen3-5", "mistral-small-3", "mistral-small-4", "mistral-medium-3", "mistral-large-3", "-ocr")
# Marcas que ganan a la lista negra (p. ej. DeepSeek-VL, que sí ve imágenes).
_MARCAS_DE_OJOS = ("-vl", "vl-", "vision", "-ocr", "multimodal", "-omni")
_FAMILIAS_SIN_OJOS = ("deepseek", "gpt-oss", "text-embedding", "whisper", "tts", "jev", "typesafe")
_NUNCA_VEN = ("embed", "rerank", "whisper", "tts", "jev", "typesafe")


def modelo_ve_imagenes(model_name: str) -> bool:
    """Indica si el modelo acepta imágenes. Decide por familia: el nombre puede
    llevar el esfuerzo pegado.
    """
    nombre = str(model_name or "").strip().lower()
    if not nombre:
        return False
    if any(x in nombre for x in _NUNCA_VEN):
        return False                      # un embedding «-vl» no es un modelo de chat
    if any(x in nombre for x in _MARCAS_DE_OJOS):
        return True
    if any(x in nombre for x in _FAMILIAS_SIN_OJOS):
        return False
    return any(x in nombre for x in _FAMILIAS_CON_OJOS)


def modelo_no_ve_imagenes(model_name: str) -> bool:
    """Lista negra: el modelo es solo texto y no recibe imágenes, aunque otro rol
    lo use.
    """
    nombre = str(model_name or "").strip().lower()
    if not nombre or any(x in nombre for x in _MARCAS_DE_OJOS):
        return False
    return any(x in nombre for x in _FAMILIAS_SIN_OJOS + _NUNCA_VEN)


def get_model_config(model_name: str) -> ModelConfig:
    """Devuelve la configuración del modelo; si no está registrado, la arma al
    vuelo con fallbacks universales.
    """
    if not model_name:
        return ModelConfig(id="", family="unknown")
        
    cfg = None
    if model_name in MODEL_REGISTRY:
        cfg = MODEL_REGISTRY[model_name]
    else:
        name_lower = model_name.lower()
        
        family = "unknown"
        for f in ["gemma", "qwen", "deepseek", "mistral", "mixtral", "llama", "glm", "step", "kimi", "nemotron", "granite", "phi", "gemini", "claude", "gpt-oss"]:
            if f in name_lower:
                family = f
                break
                
        has_reason = False
        reasoning_keywords = ["reason", "thinking", "mistral", "mixtral", "deepseek", "kimi", "glm", "step", "gpt-oss", "nemotron-super", "nemotron-3-nano-omni", "diffusiongemma", "gemma-3", "gemma-3n", "gemma-4", "qwen3.5", "qwen-3.5", "gemini-3", "gemini-2.5", "claude"]
        if any(keyword in name_lower for keyword in reasoning_keywords):
            has_reason = True
            
        context = 4096
        provider = "nvidia"
        if "gemini" in name_lower:
            context = 1_048_576
            provider = "antigravity"
        elif "claude" in name_lower:
            context = 200_000
            provider = "antigravity"
        elif "gpt-oss" in name_lower:
            context = 128_000
            provider = "antigravity"
        elif "gemma-3" in name_lower or "gemma-4" in name_lower or "diffusiongemma" in name_lower or "granite" in name_lower:
            context = 8192
        elif "llama-3" in name_lower or "llama-4" in name_lower:
            context = 131072
        elif "phi-3.5" in name_lower or "phi-3-vision" in name_lower:
            context = 128000
        elif "phi-4" in name_lower:
            context = 32768
        elif "jamba" in name_lower:
            context = 262144
        elif "mistral-nemo" in name_lower:
            context = 128000
        elif "mistral" in name_lower or "mixtral" in name_lower or "codestral" in name_lower or "qwen" in name_lower or "step" in name_lower or "glm" in name_lower or "kimi" in name_lower or "yi-" in name_lower or "thinking" in name_lower or "reason" in name_lower:
            context = 32768
            
        supports_system = "gemma" not in name_lower
        
        # json_object no va con razonamiento activo (vLLM y NIM lo restringen).
        supports_json_object = not has_reason or "gemini" in name_lower or "claude" in name_lower
        
        cfg = ModelConfig(
            id=model_name,
            family=family,
            provider=provider,
            has_reasoning=has_reason,
            default_effort="high",
            context_window=context,
            supports_system=supports_system,
            supports_json_object=supports_json_object,
            al_vuelo=True
        )

    try:
        from core.config import get_opencode_model_limits
        opencode_limits = get_opencode_model_limits(model_name)
        if opencode_limits:
            if "context" in opencode_limits:
                cfg.context_window = opencode_limits["context"]
            if "input" in opencode_limits:
                cfg.input_limit = opencode_limits["input"]
            if "output" in opencode_limits:
                cfg.max_output_tokens = opencode_limits["output"]
    except Exception:
        pass

    return cfg

def has_reasoning_support(model_name: str) -> bool:
    """Comprueba si el modelo admite razonamiento cognitivo."""
    if not model_name:
        return False
    cfg = get_model_config(model_name)
    return cfg.has_reasoning

def get_model_context_window(model_name: str) -> int:
    """Devuelve la ventana de contexto (en tokens) soportada por el modelo."""
    if not model_name:
        return 4096
    cfg = get_model_config(model_name)
    return cfg.context_window

def max_output_tokens(model_cfg: ModelConfig, output_token_max: int = None) -> int:
    """Resuelve el máximo de tokens de salida, por este orden: `output_token_max` de la
    llamada; OUTPUT_TOKEN_MAX de .env u opencode.json; `max_output_tokens` del modelo;
    4096 como último recurso.
    """
    global_cap: Optional[int] = None
    try:
        from core.config import get_global_output_token_max
        if output_token_max is not None:
            global_cap = output_token_max
        else:
            global_cap = get_global_output_token_max()  # None = sin techo global
    except Exception:
        global_cap = output_token_max

    # Límite propio del modelo; siempre existe gracias a _compute_default_max_output.
    model_limit: int = getattr(model_cfg, 'max_output_tokens', None) or 4096

    if global_cap is not None:
        return min(model_limit, global_cap)
    return model_limit

