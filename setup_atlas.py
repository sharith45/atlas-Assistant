"""Asistente de configuración de Atlas: pide claves, prueba modelos y guarda la configuración."""

import os
import json
import sys
import asyncio
from openai import AsyncOpenAI
from core.config import NVIDIA_MODELS, has_reasoning_support, get_model_context_window, save_agent_role_config, _VALID_ROLES, _ROL_HEREDA_DE

def clear_screen():
    os.system('cls' if os.name == 'nt' else 'clear')

def update_env(api_key=None, reasoning_effort=None, brave_key=None):
    """Escribe en .env solo los secretos y el esfuerzo de razonamiento.

    El modelo no va aquí: cada rol lo guarda en agent_providers.json (ver
    save_agent_role_config). Una línea NVIDIA_MODEL antigua se elimina.
    """
    # Usa env_path() de core.paths: un ".env" relativo se resuelve desde el
    # directorio de lanzamiento y Atlas no leería las credenciales escritas ahí.
    from core.paths import env_path as _ruta_env
    env_path = _ruta_env()
    lines = []
    if os.path.exists(env_path):
        with open(env_path, "r", encoding="utf-8") as f:
            lines = f.readlines()

    effort_updated = False
    api_updated = False
    brave_updated = False
    new_lines = []

    # El contexto es por agente (agent_providers.json); NVIDIA_MAX_CONTEXT no se escribe.
    # Sin override: la ventana real del modelo (core/models.py).
    for line in lines:
        if line.strip().startswith("NVIDIA_MODEL="):
            continue
        elif line.strip().startswith("NVIDIA_REASONING_EFFORT="):
            new_lines.append(f"NVIDIA_REASONING_EFFORT={reasoning_effort or 'none'}\n")
            effort_updated = True
        elif line.strip().startswith("NVIDIA_MAX_CONTEXT="):
            continue
        elif line.strip().startswith("nvidia="):
            if api_key:
                new_lines.append(f"nvidia={api_key}\n")
                api_updated = True
            else:
                new_lines.append(line)
                api_updated = True
        elif line.strip().startswith("BRAVE_API_KEY="):
            new_lines.append(f"BRAVE_API_KEY={brave_key or ''}\n")
            brave_updated = True
        else:
            new_lines.append(line)

    if not effort_updated:
        new_lines.append(f"NVIDIA_REASONING_EFFORT={reasoning_effort or 'none'}\n")
    if not api_updated and api_key:
        new_lines.append(f"nvidia={api_key}\n")
    if not brave_updated:
        new_lines.append(f"BRAVE_API_KEY={brave_key or ''}\n")

    with open(env_path, "w", encoding="utf-8") as f:
        f.writelines(new_lines)
    print("✅ Archivo .env actualizado con éxito.")

async def test_model_availability(semaphore, client, model_name):
    """Prueba si un modelo está disponible para la cuenta y si admite razonamiento y qué niveles."""
    async with semaphore:
        available = False
        try:
            await client.chat.completions.create(
                model=model_name,
                messages=[{"role": "user", "content": "a"}],
                max_tokens=1,
                timeout=10.0
            )
            available = True
        except Exception as e:
            err_str = str(e)
            err_str_lower = err_str.lower()
            if "404" in err_str or "not found" in err_str_lower or "403" in err_str or "forbidden" in err_str_lower or "permission" in err_str_lower:
                return model_name, False, [], "No disponible"
            elif "401" in err_str or "unauthorized" in err_str_lower:
                return model_name, False, [], "No autorizado"
            elif "429" in err_str or "rate limit" in err_str_lower:
                available = True
            else:
                available = True
                
        if not available:
            return model_name, False, [], "No disponible"
            
        supported_efforts = []
        
        has_high = False
        try:
            await client.chat.completions.create(
                model=model_name,
                messages=[{"role": "user", "content": "a"}],
                max_tokens=1,
                reasoning_effort="high",
                timeout=10.0
            )
            has_high = True
            supported_efforts.append("high")
        except Exception as e:
            err_str = str(e)
            err_str_lower = err_str.lower()
            if "extra_forbidden" in err_str_lower or "extra inputs" in err_str_lower or "reasoning_effort" in err_str_lower or "422" in err_str:
                has_high = False
            elif "only 'high' and 'none' are" in err_str_lower:
                has_high = True
                supported_efforts.append("high")
            else:
                pass
                
        if has_high:
            for effort in ["medium", "low"]:
                try:
                    await client.chat.completions.create(
                        model=model_name,
                        messages=[{"role": "user", "content": "a"}],
                        max_tokens=1,
                        reasoning_effort=effort,
                        timeout=5.0
                    )
                    supported_efforts.append(effort)
                except Exception:
                    pass
                    
        reasoning_desc = f"Disponible (Razonamiento: {', '.join(supported_efforts)})" if supported_efforts else "Disponible (Sin razonamiento)"
        return model_name, True, supported_efforts, reasoning_desc

async def run_diagnostics(api_key):
    client = AsyncOpenAI(api_key=api_key, base_url="https://integrate.api.nvidia.com/v1")
    print(f"\n📡 Probando la disponibilidad y el soporte de razonamiento de los {len(NVIDIA_MODELS)} modelos de NVIDIA en paralelo...")
    print("⏳ Esto tardará aproximadamente 5-10 segundos...")
    
    semaphore = asyncio.Semaphore(15)
    tasks = [test_model_availability(semaphore, client, m) for m in NVIDIA_MODELS]
    results = await asyncio.gather(*tasks)
    
    unauth_count = sum(1 for _, is_ok, _, status in results if status == "No autorizado")
    if unauth_count > len(NVIDIA_MODELS) * 0.8:
        return None, None, True
        
    available = {}  # model_name -> supported_efforts
    unavailable = []
    
    for model_name, is_ok, supported_efforts, status in results:
        if is_ok:
            available[model_name] = supported_efforts
        else:
            unavailable.append(model_name)
            
    return available, unavailable, False

def main():
    clear_screen()
    print("==========================================================")
    print("   🌌 SISTEMA DE INSTALACIÓN Y CONFIGURACIÓN DE ATLAS 🌌  ")
    print("==========================================================")
    print("Primero resolveremos tus credenciales y escanearemos los modelos.")
    print("----------------------------------------------------------")
    
    current_key = ""
    current_brave_key = ""
    from core.paths import env_path as _ruta_env
    _env = _ruta_env()          # el de Atlas, no el del directorio actual
    if os.path.exists(_env):
        try:
            with open(_env, "r", encoding="utf-8") as f:
                for line in f:
                    if line.strip().startswith("nvidia="):
                        current_key = line.split("=", 1)[1].strip()
                    elif line.strip().startswith("BRAVE_API_KEY="):
                        current_brave_key = line.split("=", 1)[1].strip()
        except Exception:
            pass
            
    api_key = ""
    while not api_key:
        if current_key:
            mask_key = current_key[:8] + "..." + current_key[-4:] if len(current_key) > 12 else current_key
            print(f"API Key actual de NVIDIA: {mask_key}")
            api_key_input = input("Ingresa tu API Key de NVIDIA (deja en blanco para mantener la actual): ").strip()
            api_key = api_key_input if api_key_input else current_key
        else:
            api_key = input("Ingresa tu API Key de NVIDIA (requerida): ").strip()
            
    while True:
        available_models, unavailable_models, is_bad_key = asyncio.run(run_diagnostics(api_key))
        if is_bad_key:
            print("\n❌ Error: La API Key ingresada no es válida o no está autorizada por NVIDIA.")
            api_key = input("Ingresa una API Key de NVIDIA válida: ").strip()
            if not api_key:
                print("Operación cancelada.")
                return
            continue
        break
        
    print(f"\n📊 Diagnóstico de modelos finalizado:")
    print(f"✅ Modelos disponibles y utilizables: {len(available_models)}")
    print(f"❌ Modelos restringidos / no contratados: {len(unavailable_models)}")
    
    if not available_models:
        print("\n⚠️ No se detectaron modelos activos para tu cuenta.")
        print("Se mostrarán todos los modelos de la API por si deseas forzar la configuración de alguno.")
        models_to_show = {m: [] for m in NVIDIA_MODELS}
    else:
        models_to_show = available_models
        
    while True:
        print("\nOpciones de selección:")
        print("1) Buscar un modelo disponible por palabra clave")
        print("2) Mostrar listado de modelos disponibles (Paginado)")
        print("3) Salir")
        choice = input("Selecciona una opción (1-3): ").strip()
        
        if choice == "3":
            print("Saliendo de la configuración. ¡Hasta luego!")
            break
            
        elif choice == "1":
            suggestions = []
            suggest_keywords = ["gemma", "llama", "mistral", "granite", "phi", "deepseek", "qwen", "nemotron", "yi", "jamba"]
            for kw in suggest_keywords:
                if any(kw in m.lower() for m in models_to_show.keys()):
                    suggestions.append(kw)
            
            if suggestions:
                print(f"\n💡 Palabras clave sugeridas para tu búsqueda: {', '.join(suggestions)}")
                
            keyword = input("Ingresa palabra clave a buscar: ").strip().lower()
            filtered_keys = [m for m in models_to_show.keys() if keyword in m.lower()]
            if not filtered_keys:
                print("❌ No se encontraron modelos disponibles que coincidan.")
                continue
                
            print(f"\nModelos disponibles encontrados ({len(filtered_keys)}):")
            for idx, m in enumerate(filtered_keys):
                supported_efforts = models_to_show[m]
                has_reason = f" [Admite razonamiento 🧠 ({', '.join(supported_efforts)})]" if supported_efforts else ""
                print(f"{idx + 1}) {m}{has_reason}")
                
            select_idx = input(f"Selecciona el número del modelo (1-{len(filtered_keys)}) o Enter para volver: ").strip()
            if not select_idx:
                continue
            try:
                idx_val = int(select_idx) - 1
                if 0 <= idx_val < len(filtered_keys):
                    selected_model = filtered_keys[idx_val]
                    configure_and_save(selected_model, api_key, models_to_show[selected_model], current_brave_key)
                    break
                else:
                    print("❌ Número fuera de rango.")
            except ValueError:
                print("❌ Entrada no válida.")
                
        elif choice == "2":
            page_size = 15
            keys_list = list(models_to_show.keys())
            total_pages = (len(keys_list) + page_size - 1) // page_size
            current_page = 0
            
            while current_page < total_pages:
                clear_screen()
                print(f"--- MODELOS DISPONIBLES (Página {current_page + 1} de {total_pages}) ---")
                start = current_page * page_size
                end = min(start + page_size, len(keys_list))
                page_models = keys_list[start:end]
                
                for idx, m in enumerate(page_models):
                    supported_efforts = models_to_show[m]
                    has_reason = f" [Admite razonamiento 🧠 ({', '.join(supported_efforts)})]" if supported_efforts else ""
                    print(f"{start + idx + 1}) {m}{has_reason}")
                    
                print("----------------------------------------------------------")
                print("N) Siguiente página | P) Página anterior | Enter) Elegir número o Volver")
                opt = input("Opción: ").strip().lower()
                
                if opt == "n":
                    if current_page < total_pages - 1:
                        current_page += 1
                    else:
                        print("Ya estás en la última página.")
                        input("Presiona Enter para continuar...")
                elif opt == "p":
                    if current_page > 0:
                        current_page -= 1
                    else:
                        print("Ya estás en la primera página.")
                        input("Presiona Enter para continuar...")
                else:
                    if not opt:
                        opt = input("Ingresa el número del modelo que deseas seleccionar o presiona Enter para volver: ").strip()
                    if not opt:
                        break
                    try:
                        idx_val = int(opt) - 1
                        if 0 <= idx_val < len(keys_list):
                            selected_model = keys_list[idx_val]
                            configure_and_save(selected_model, api_key, models_to_show[selected_model], current_brave_key)
                            return
                        else:
                            print("❌ Número fuera de rango.")
                            input("Presiona Enter para continuar...")
                    except ValueError:
                        print("❌ Entrada no válida.")
                        input("Presiona Enter para continuar...")

def configure_and_save(selected_model, api_key, supported_efforts, current_brave_key=""):
    has_reason = len(supported_efforts) > 0
    reasoning_effort = None
    
    if has_reason:
        print(f"\nEste modelo admite razonamiento cognitivo avanzado. 🧠")
        print("Niveles detectados disponibles para tu cuenta:")
        
        options_map = {}
        idx = 1
        for effort in ["high", "medium", "low"]:
            if effort in supported_efforts:
                spanish_desc = {
                    "high": "alto (high) - [Recomendado para tareas complejas]",
                    "medium": "intermedio (medium)",
                    "low": "bajo (low)"
                }[effort]
                print(f"{idx}) {spanish_desc}")
                options_map[str(idx)] = effort
                idx += 1
                
        print(f"{idx}) ninguno (none)")
        options_map[str(idx)] = "none"
        
        eff_choice = input(f"Opción (1-{idx}, por defecto 1): ").strip()
        reasoning_effort = options_map.get(eff_choice, options_map["1"])
        print(f"Esfuerzo de razonamiento configurado en: {reasoning_effort}")
    else:
        print("\nEste modelo no tiene capacidades de razonamiento nativo. Procesará las consultas normalmente.")
        
    print("\n----------------------------------------------------------")
    print(" CONFIGURACIÓN OPCIONAL DE BRAVE SEARCH API")
    print("----------------------------------------------------------")
    if current_brave_key:
        mask_brave = current_brave_key[:8] + "..." + current_brave_key[-4:] if len(current_brave_key) > 12 else current_brave_key
        print(f"API Key actual de Brave: {mask_brave}")
        brave_input = input("Ingresa tu API Key de Brave (deja en blanco para mantener la actual): ").strip()
        brave_key = brave_input if brave_input else current_brave_key
    else:
        brave_key = input("Ingresa tu API Key de Brave (opcional, presiona Enter para omitir/dejar vacía): ").strip()
        
    update_env(api_key, reasoning_effort, brave_key)
    # Solo roles con fila propia: los que heredan (_ROL_HEREDA_DE) fijarían el modelo de chat.
    # search_cortex puede ser un System One, que no habla.
    roles_con_fila = sorted(_VALID_ROLES - set(_ROL_HEREDA_DE))
    for role in roles_con_fila:
        save_agent_role_config(role, model=selected_model, reasoning=reasoning_effort)
    print(f"\n📦 Modelo '{selected_model}' guardado en agent_providers.json para los {len(roles_con_fila)} roles.")
    print("\n🎉 Configuración finalizada correctamente. Atlas ha sido actualizado.")
    input("Presiona Enter para finalizar...")

if __name__ == "__main__":
    main()
