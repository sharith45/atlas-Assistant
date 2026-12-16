"""Prueba manual del planificador maestro: decide la estrategia y genera un plan de ejemplo."""

import os
import sys
import asyncio

root_dir = os.path.abspath(os.path.join(os.path.dirname(__file__), "..", ".."))
if root_dir not in sys.path:
    sys.path.insert(0, root_dir)

from core.api_client import NvidiaAPI
from core.planner import MasterPlanner
from core.memory import SessionMemory

async def run_test():
    print("=" * 60)
    print("🛰️  ATLAS PLANNING SYSTEM TEST RUNNER")
    print("=" * 60)
    
    print("\n[1] Inicializando NvidiaAPI y MasterPlanner...")
    try:
        api = NvidiaAPI(role="os_agent")
        planner = MasterPlanner(api)
        print("✅ Inicializados con éxito.")
    except Exception as e:
        print(f"❌ Error al inicializar: {e}")
        return

    task = "Buscar la capital, población y año de fundación de Canberra (Australia), Astana (Kazajistán) y Abuja (Nigeria). Genera un reporte comparativo."
    print(f"\n[2] Tarea de Prueba:\n    \"{task}\"")

    print("\n[3] Evaluando complejidad de la tarea...")
    requires_plan, task_level, reason = await planner.decide_strategy(task, is_fast_search=True)
    print(f"    - Requires Plan: {requires_plan}")
    print(f"    - Task Level: {task_level}")
    print(f"    - Reason: {reason}")

    print("\n[4] Generando Plan Maestro...")
    plan_data, filepath, obj_exec = await planner.generate_master_plan(task)
    print(f"    - Archivo de plan guardado en: {filepath}")
    print(f"    - Objetivo Ejecutivo: {obj_exec}")
    print("\n    Pasos Generados:")
    for p in plan_data:
        print(f"      [{p.get('estado', 'PENDIENTE')}] Paso {p['paso']}: {p['descripcion']}")
        
    print("\n[5] Simulando obtención de datos y Auditoría de Progreso...")
    memory = SessionMemory()
    
    simulated_facts = "Canberra es la capital de Australia, tiene 430,000 habitantes y fue fundada en 1913."
    print(f"    - Hechos Simulados Recibidos: \"{simulated_facts}\"")
    
    plan_data[0]["estado"] = "ACTUAL"
    
    audit_res = await planner.auditar_progreso_paso(plan_data, simulated_facts, memory, api)
    print("\n    Resultado de Auditoría:")
    print(f"      - Completado: {audit_res.get('completado')}")
    print(f"      - Paso Num Identificado: {audit_res.get('paso_num')}")
    print(f"      - Datos Encontrados: {audit_res.get('dato_encontrado')}")
    print(f"      - Error Detectado: {audit_res.get('error_detectado')}")

    print("\n✅ PRUEBA DEL PLANIFICADOR COMPLETADA EXITOSAMENTE.")

if __name__ == "__main__":
    asyncio.run(run_test())
