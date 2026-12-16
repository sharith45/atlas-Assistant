---
name: MCP: packet-tracer
description: Herramientas del servidor MCP "packet-tracer" (61 disponibles). Se usan con la herramienta `mcp_call`.
enabled: true
---

# Servidor MCP: packet-tracer

Archivo generado solo por Atlas al registrar este MCP (ver
`core/mcp_client.py::escribir_skill`) -- se reescribe entero cada vez que se
vuelve a registrar el servidor, así que no tiene sentido editarlo a mano.

Se llama con la herramienta `mcp_call`: pon el nombre exacto de una
herramienta de abajo en `herramienta`, y sus parámetros (si necesita) como
texto JSON en `argumentos`. Si esta misión tiene más de un MCP activo a la
vez, indica también `servidor: "packet-tracer"`.

## Herramientas disponibles

- **`pt_list_devices()`**: Lista todos los dispositivos disponibles en Packet Tracer con sus puertos.
        Usa esto para saber qué modelos, puertos y cables puedes usar.
- **`pt_list_templates()`**: Lista todas las plantillas de topología disponibles con sus descripciones.
- **`pt_get_device_details(model_name: string [requerido])`**: Muestra detalles de un modelo de dispositivo específico.

        Acepta tanto el nombre exacto del modelo (ej: '2911', '2960-24TT')
        como un alias del catálogo (ej: 'router', 'switch', 'firewall').

        Parámetros:
        - model_name: nombre del modelo o alias
- **`pt_estimate_plan(routers: integer = 2, pcs_per_lan: integer = 3, laptops_per_lan: integer = 0, switches_per_router: integer = 1, servers: integer = 0, access_points: integer = 0, has_wan: boolean = False, dhcp: boolean = True, routing: string = 'static')`**: Estimación rápida (dry-run) sin generar plan completo.
        Muestra cuántos dispositivos, enlaces y subredes se crearán.

        Parámetros:
        - routers: Número de routers (1-20)
        - pcs_per_lan: PCs por LAN
        - laptops_per_lan: Laptops por LAN (Laptop-PT)
        - switches_per_router: Switches por router
        - servers: Servidores
        - access_points: Access Points (AccessPoint-PT)
        - has_wan: Incluir WAN
        - dhcp: Configurar DHCP
        - routing: static, ospf, eigrp, rip, none
- **`pt_plan_topology(routers: integer = 2, pcs_per_lan: integer = 3, laptops_per_lan: integer = 0, switches_per_router: integer = 1, servers: integer = 0, access_points: integer = 0, has_wan: boolean = False, dhcp: boolean = True, routing: string = 'static', router_model: string = '2911', switch_model: string = '2960-24TT', template: string = 'multi_lan', floating_routes: boolean = False, ospf_process_id: integer = 1, eigrp_as: integer = 100, vlans: integer = 0, dual_stack: boolean = False, ipv6_base: string = '2001:db8::/32', wireless_laptops: boolean = False)`**: Genera un plan completo de topología de red para Packet Tracer.

        Parámetros:
        - routers: Número de routers (1-20)
        - pcs_per_lan: PCs por cada LAN
        - laptops_per_lan: Laptops por cada LAN (Laptop-PT)
        - switches_per_router: Switches por router (0-4)
        - servers: Número de servidores
        - access_points: Número de Access Points (AccessPoint-PT), uno por LAN
        - has_wan: Incluir conexión WAN (Cloud)
        - dhcp: Configurar DHCP automáticamente
        - routing: Protocolo de enrutamiento (static, ospf, eigrp, rip, none)
        - router_model: Modelo de router (1941, 2901, 2911, ISR4321)
        - switch_model: Modelo de switch (2960-24TT, 3560-24PS)
        - template: Plantilla (single_lan, multi_lan, multi_lan_wan, star, hub_spoke,
          branch_office, router_on_a_stick, three_router_triangle, custom)
        - floating_routes: Si True con routing=static, agrega rutas de respaldo con AD=254
          por caminos alternativos (requiere topología con múltiples caminos)
        - ospf_process_id: ID de proceso OSPF (1-65535, default 1)
        - eigrp_as: Número de AS para EIGRP (1-65535, default 100)
        - vlans: Solo template router_on_a_stick. Nº de VLANs a repartir entre los PCs (0 = default 2).
        - dual_stack: Si True, agrega direccionamiento IPv6 (routers por CLI, hosts por SLAAC).
        - ipv6_base: Prefijo IPv6 base para dual-stack (default "2001:db8::/32").
        - wireless_laptops: Si True, las laptops se conectan por WiFi (NIC inalámbrica + AP
          auto-asociado por LAN) en vez de cable.

        Devuelve el plan JSON completo.
- **`pt_validate_plan(plan_json: string [requerido])`**: Valida un plan de topología. Devuelve errores y warnings tipificados.

        Parámetros:
        - plan_json: JSON del plan (output de pt_plan_topology)
- **`pt_fix_plan(plan_json: string [requerido])`**: Intenta corregir errores del plan automáticamente.
        Corrige cables, upgradea routers si faltan puertos, reasigna puertos.

        Parámetros:
        - plan_json: JSON del plan a corregir
- **`pt_explain_plan(plan_json: string [requerido])`**: Explica las decisiones del plan en lenguaje natural.
        Útil para entender por qué se eligieron ciertos modelos, IPs, etc.

        Parámetros:
        - plan_json: JSON del plan
- **`pt_generate_script(plan_json: string [requerido], include_configs: boolean = True)`**: Genera el script JavaScript de PTBuilder.

        Parámetros:
        - plan_json: JSON del plan
        - include_configs: si True, incluye configs CLI como comentarios
- **`pt_generate_configs(plan_json: string [requerido])`**: Genera las configuraciones CLI (IOS) para todos los routers y switches.

        Parámetros:
        - plan_json: JSON del plan
- **`pt_full_build(routers: integer = 2, pcs_per_lan: integer = 3, laptops_per_lan: integer = 0, switches_per_router: integer = 1, servers: integer = 0, access_points: integer = 0, has_wan: boolean = False, dhcp: boolean = True, routing: string = 'static', router_model: string = '2911', switch_model: string = '2960-24TT', template: string = 'multi_lan', deploy: boolean = True, floating_routes: boolean = False, ospf_process_id: integer = 1, eigrp_as: integer = 100, vlans: integer = 0, dual_stack: boolean = False, ipv6_base: string = '2001:db8::/32', wireless_laptops: boolean = False)`**: Pipeline completo: planifica, valida, genera, explica, estima y despliega.

        Con deploy=True (default) el despliegue depende de si hay canal a PT:
        - Si el bridge está conectado, la topología se crea DE VERDAD en Packet
          Tracer (misma ruta que pt_live_deploy, con verificación y reconcile),
          y además se exportan los archivos del proyecto a disco.
        - Si no hay canal, cae al modo manual: copia el script al portapapeles
          y genera instrucciones paso a paso.

        Parámetros:
        - routers: Número de routers (1-20)
        - pcs_per_lan: PCs por LAN
        - laptops_per_lan: Laptops por LAN (Laptop-PT)
        - switches_per_router: Switches por router
        - servers: Servidores
        - access_points: Access Points (AccessPoint-PT), uno por LAN
        - has_wan: Incluir WAN
        - dhcp: Configurar DHCP
        - routing: static, ospf, eigrp, rip, none
        - router_model: 1941, 2901, 2911, ISR4321
        - switch_model: 2960-24TT, 3560-24PS
        - template: single_lan, multi_lan, multi_lan_wan, star, hub_spoke,
          branch_office, router_on_a_stick, three_router_triangle, custom
        - deploy: Si True, copia script al portapapeles y exporta archivos
        - floating_routes: Si True con routing=static, agrega rutas de respaldo con AD=254
        - ospf_process_id: ID de proceso OSPF (1-65535, default 1)
        - eigrp_as: Número de AS para EIGRP (1-65535, default 100)
        - vlans: Solo router_on_a_stick. Nº de VLANs a repartir entre los PCs (0 = default 2).
        - dual_stack: Si True, agrega IPv6 (routers por CLI, hosts por SLAAC).
        - ipv6_base: Prefijo IPv6 base para dual-stack (default "2001:db8::/32").
        - wireless_laptops: Si True, las laptops se conectan por WiFi (NIC inalámbrica + AP).
- **`pt_export(plan_json: string [requerido], project_name: string = 'topology', output_dir: string = 'projects')`**: Exporta el plan a archivos: script JS, configs CLI y JSON.

        Parámetros:
        - plan_json: JSON del plan
        - project_name: Nombre del proyecto
        - output_dir: Directorio de salida
- **`pt_deploy(plan_json: string [requerido], project_name: string = 'topology', output_dir: string = 'projects')`**: Despliega un plan en Packet Tracer: copia el script al portapapeles
        de Windows, exporta los archivos de configuracion, y genera
        instrucciones paso a paso.

        Uso: despues de pt_full_build o pt_plan_topology, pasa el plan JSON
        aqui para preparar todo para Packet Tracer.

        Parámetros:
        - plan_json: JSON del plan (output de pt_plan_topology o pt_full_build)
        - project_name: Nombre del proyecto
        - output_dir: Directorio de salida
- **`pt_list_projects(output_dir: string = 'projects')`**: Lista los proyectos guardados.

        Parámetros:
        - output_dir: directorio base de proyectos
- **`pt_load_project(project_name: string [requerido], output_dir: string = 'projects')`**: Carga un proyecto guardado.

        Parámetros:
        - project_name: nombre del proyecto
        - output_dir: directorio base de proyectos
- **`pt_live_deploy(plan_json: string [requerido], command_delay: number = 0.0)`**: Envia comandos directamente a Packet Tracer en tiempo real.

        Requiere PT abierto con la extension MCP Control Center instalada. Con la
        ventana abierta se usa HTTP; si la cerras, el canal por archivo (Script
        Engine) toma el relevo. El bridge se inicia solo dentro del servidor MCP.

        Parámetros:
        - plan_json: JSON del plan (output de pt_plan_topology o pt_full_build)
        - command_delay: retardo entre LOTES en segundos (default 0.0).
          Los comandos ya no se envían de a uno: van en lotes que PT ejecuta en
          un solo runCode, donde cada uno lleva su propio try/catch. Medido
          contra PT 9.0, crear 10 dispositivos + enlaces + configurar IOS de
          corrido tarda ~100 ms y la config queda aplicada. Subilo solo si tu
          instalación se atraganta.
- **`pt_bridge_status()`**: Verifica por qué canal está conectado Packet Tracer.

        Hay dos: HTTP (cuando la ventana MCP Control Center está abierta) y
        archivo (cuando está cerrada pero PT sigue abierto con la extensión). Con
        cualquiera de los dos, el despliegue funciona.
- **`pt_verify_connectivity(from_device: string [requerido], to_ip: string [requerido], count: integer = 4, timeout_s: number = 20.0)`**: Ejecuta un ping REAL desde un dispositivo en PT y devuelve el resultado.

        A diferencia de las validaciones que solo se imprimen como "verificá a
        mano", esto corre `ping` en la consola del dispositivo y parsea la salida
        real: cuántos paquetes llegaron. Sirve para confirmar que una topología
        recién desplegada de verdad tiene conectividad.

        Funciona con hosts (PC/Server/Laptop, formato "Packets: Sent=..") y con
        dispositivos IOS (router/switch, formato "Success rate is N percent").

        Parametros:
        - from_device: nombre del dispositivo que origina el ping
        - to_ip: IP destino
        - count: reservado; PT usa su default por tipo (PC 4, IOS 5). Un flag
          "-n" rompería en IOS, así que por ahora no se fuerza.
        - timeout_s: tiempo máximo de espera (default 20s). Un ping FALLIDO tarda
          más que uno exitoso: cada paquete espera su propio timeout antes de
          declararse perdido (~13s medidos para 4 paquetes perdidos).
- **`pt_save_project(filename: string [requerido], directory: string = '')`**: Guarda la topologia activa de Packet Tracer como archivo .pkt.

        Cierra el ciclo: hasta ahora el MCP construia la topologia pero guardarla
        requeria Ctrl+S a mano.

        Parametros:
        - filename: nombre del archivo (se le agrega .pkt si falta)
        - directory: carpeta destino. Vacio = carpeta de guardado de PT.
- **`pt_open_project(path: string [requerido])`**: Abre un archivo .pkt en Packet Tracer.

        ATENCION: reemplaza la topologia actualmente abierta. Si tiene cambios sin
        guardar, guardalos antes con pt_save_project.

        Parametros:
        - path: ruta completa al archivo .pkt
- **`pt_query_topology()`**: Query current devices in Packet Tracer.
        Returns name, model, and port/IP info for each device in the active topology.
        Requires bridge connected (use pt_bridge_status to verify).
- **`pt_export_topology()`**: Export a detailed snapshot of the full topology currently in Packet Tracer.
        Returns JSON with devices (name, model, x/y position, interfaces with IPs)
        and links (endpoints, ports, cable type). This gives a complete picture of
        what is deployed so the LLM can reason about the topology.
- **`pt_delete_device(device_name: string [requerido])`**: Delete a device from the active topology in Packet Tracer.
        Uses getLogicalWorkspace().removeDevice() and verifies the device is gone.

        Parameters:
        - device_name: exact device name (e.g. "R1", "PC3", "Laptop-WAN")
- **`pt_rename_device(old_name: string [requerido], new_name: string [requerido])`**: Rename a device in the active Packet Tracer topology.

        Parameters:
        - old_name: current device name
        - new_name: new name to assign
- **`pt_move_device(device_name: string [requerido], x: integer [requerido], y: integer [requerido])`**: Move a device to new coordinates on the Packet Tracer canvas.

        Parameters:
        - device_name: device name
        - x: X coordinate (logical view, e.g. 100-800)
        - y: Y coordinate (logical view, e.g. 100-600)
- **`pt_delete_link(device_name: string [requerido], interface_name: string [requerido])`**: Delete the link connected to a specific interface on a device in PT.

        Parameters:
        - device_name: device name (e.g. "R1")
        - interface_name: interface name (e.g. "GigabitEthernet0/0", "FastEthernet0/1")
- **`pt_add_device(name: string [requerido], model: string [requerido], x: integer = 200, y: integer = 200)`**: Add a single device to Packet Tracer with validation.
        Checks: name not empty, model exists in catalog, no duplicate name.

        Parameters:
        - name: device name (e.g. "R1", "SW-Core", "PC-Admin")
        - model: PT model type (e.g. "2911", "2960-24TT", "PC-PT", "Server-PT")
        - x: X coordinate on canvas (default 200)
        - y: Y coordinate on canvas (default 200)
- **`pt_add_link(device1: string [requerido], port1: string [requerido], device2: string [requerido], port2: string [requerido], cable_type: string = '')`**: Create a link between two devices in Packet Tracer with full validation.
        Checks: both devices exist, both ports exist, ports are free, cable type is valid.
        If cable_type is omitted, it is inferred from the device categories.

        Parameters:
        - device1: first device name
        - port1: port on device1 (e.g. "GigabitEthernet0/0", "FastEthernet0/1")
        - device2: second device name
        - port2: port on device2
        - cable_type: cable type (straight, cross, serial, fiber, console, roll, auto, etc.)
                      Common aliases accepted: "crossover"→"cross", "rollover"→"roll"
- **`pt_set_port(device: string [requerido], interface: string [requerido], bandwidth: integer = 0, bandwidth_auto: integer = -1, full_duplex: integer = -1, duplex_auto: integer = -1, description: string = '', mac_address: string = '', power: integer = -1, zone_member: string = '', proxy_arp: integer = -1, ike: integer = -1)`**: Configura atributos low-level de un puerto en un dispositivo vivo en PT.

        Solo aplica los atributos que se pasen explícitamente (parámetros con
        defaults sentinela). Útil para ajustes que la CLI no expone fácil o que
        se quieren aplicar sin entrar a `configure terminal`.

        Parámetros:
        - device: nombre del dispositivo en PT (ej: "R1")
        - interface: nombre de la interfaz (ej: "GigabitEthernet0/0")
        - bandwidth: ancho de banda en kbps (>0 para aplicar; 0 = no cambiar)
        - bandwidth_auto: 1 activa auto-negotiate de BW, 0 lo desactiva, -1 no cambia
        - full_duplex: 1 full duplex, 0 half duplex, -1 no cambia
        - duplex_auto: 1 activa auto-negotiate de duplex, 0 desactiva, -1 no cambia
        - description: texto descriptivo (vacío = no cambia)
        - mac_address: MAC en formato "AABB.CCDD.EEFF" (vacío = no cambia)
        - power: 1 enciende puerto, 0 lo apaga, -1 no cambia
        - zone_member: nombre de la security zone del puerto, para Zone-Based
          Firewall (vacío = no cambia). Solo en interfaces de router.
        - proxy_arp: 1 activa Proxy ARP, 0 lo desactiva, -1 no cambia. Apagarlo
          es hardening habitual: con Proxy ARP el router responde ARPs que no
          son suyos y filtra información de la topología.
        - ike: 1 habilita IKE en la interfaz (VPN IPsec), 0 lo deshabilita,
          -1 no cambia.

        Devuelve qué atributos se aplicaron (los que tenían método disponible en
        la API del puerto). Si algún `setXxx` no existe en el modelo del device,
        se ignora silenciosamente y se reporta solo lo que sí pegó.
- **`pt_send_raw(js_code: string [requerido], wait_result: boolean = False)`**: Send arbitrary JavaScript to Packet Tracer via bridge.
        Useful for exploring the IPC API or running custom commands.

        If wait_result=True, reportResult() is auto-injected into scope.
        Just call reportResult(data) in your code — no need to define it.
        Examples:
          pt_send_raw("reportResult(getDevices('router'))", wait_result=True)
          pt_send_raw("addDevice('TestR','2911',500,300)")

        Parameters:
        - js_code: JavaScript to execute in PT's Script Engine
        - wait_result: if True, waits for a response via reportResult()
- **`pt_list_modules(router_model: string = '', category: string = '')`**: Lista módulos de expansión disponibles del catálogo PT.

        Sin filtros devuelve TODOS los módulos. Útil para descubrir nombres
        exactos antes de llamar a pt_add_module.

        Parámetros:
        - router_model: si se especifica (ej: "2911", "ISR4321"), filtra a
          módulos compatibles con ese router. Incluye módulos genéricos
          (sin lista compatible_with) y los que listan ese modelo.
        - category: filtra por categoría (ej: "router_hwic", "router_nm",
          "router_nim", "router_wic"). Vacío = todas.

        Devuelve JSON con: name, description, category, ports_added,
        compatible_with.
- **`pt_add_module(device_name: string [requerido], slot: string [requerido], module_name: string [requerido], dry_run: boolean = False)`**: Instala un módulo de expansión en un dispositivo de la topología activa.

        El runtime patch ya inyectado en PT apaga el dispositivo, instala el
        módulo y vuelve a encenderlo (con skipBoot). NO necesitas apagar a mano.

        Parámetros:
        - device_name: nombre exacto del dispositivo en PT (ej: "R1"). Usa
          pt_query_topology para listar nombres válidos.
        - slot: identificador del slot como STRING. El formato depende del
          tipo de slot del dispositivo:
            * HWIC en 2911/2901 → "0/0".."0/3" · en 1941 SOLO "0/0" y "0/1"
              (verificado contra PT 9.0.1: el 1941 tiene 2 slots, no 4)
              (chassis-slot/hwic-subslot)
            * NM en 2811/2620XM/Router-PT → "1"
            * NIM en ISR4321/4331   → "0/1", "0/2"  (chassis/subslot — NO "0"/"1")
            * Cloud-PT/Server-PT/PCs → "0", "1", ... según el slot disponible
          Si pasas un entero también se acepta y se convierte a string.
        - module_name: nombre exacto del módulo, ej: "HWIC-2T", "NM-4A/S",
          "NIM-2T", "HWIC-1GE-SFP". Usa pt_list_modules para descubrirlos.
        - dry_run: si True, valida y devuelve el JS payload sin enviarlo.

        Ejemplo: agregar 2 puertos seriales a R1 en el HWIC slot 0:
          pt_add_module(device_name="R1", slot="0/0", module_name="HWIC-2T")
- **`pt_install_modules_batch(modules: array [requerido], dry_run: boolean = False)`**: Instala N módulos en un solo runCode JS — power-off → addModule×N → power-on.

        Útil cuando hay que poner varios módulos seriales (HWIC-2T, NIM-2T, etc.) en
        varios routers a la vez. PREFERIR esta tool sobre llamadas múltiples a
        pt_add_module: cada power-cycle individual puede pausar el script engine de PT
        > 5s y matar el polling del bootstrap del bridge.

        Parámetros:
        - modules: lista de dicts con {device, slot, module}. Ejemplo para RTR-4 con
          4 puertos seriales en un 2911 (que NO acepta NM-4A/S):
            [
              {"device": "RTR-4", "slot": "0/0", "module": "HWIC-2T"},
              {"device": "RTR-4", "slot": "0/1", "module": "HWIC-2T"}
            ]
          → genera Serial0/0/0..0/0/1, Serial0/1/0..0/1/1.
        - dry_run: si True, valida y devuelve el JS payload sin enviarlo.

        Reglas del slot (string):
          HWIC en 2911/2901 → "0/0".."0/3" · en 1941 SOLO "0/0" y "0/1"
          NIM en ISR4321/4331    → "0/1", "0/2"   (chassis/subslot — NO "0"/"1")
          NM en 2811/Router-PT    → "1"
          Cloud-PT / hosts        → "0".."7"

        Retorna JSON con summary, status por módulo y js_payload.
- **`pt_apply_acl(router: string [requerido], name_or_number: string [requerido], acl_type: string [requerido], entries: array [requerido], binding_interface: string = '', binding_direction: string = 'in', dry_run: boolean = False)`**: Aplica una Access Control List (ACL) a un router en la topología activa de PT.

        Pipeline: construye plan → valida estática (rangos, tipos, IPs/wildcards,
        reglas inalcanzables) → verifica router/interfaz contra PT vía bridge →
        genera CLI IOS → envía vía configureIosDevice.

        Parámetros:
        - router: nombre del dispositivo en PT (ej: "CORE-R1"). Llama a
          pt_query_topology si no estás seguro de los nombres exactos.
        - name_or_number: identificador IOS de la ACL.
            * 1-99 o 1300-1999 → standard
            * 100-199 o 2000-2699 → extended
            * cualquier string alfanumérico → named ACL
        - acl_type: "standard" o "extended". Standard solo filtra por source.
          Extended permite source + destination + protocolo + puertos.
        - entries: lista de reglas. Cada regla es un dict con:
            * action: "permit" | "deny" (requerido)
            * protocol: "ip" | "icmp" | "tcp" | "udp" | ... (default "ip")
            * source: "any" | "host A.B.C.D" | "A.B.C.D wildcard" (requerido)
            * destination: igual que source (solo extended)
            * source_port_op / source_port: ej "eq" / 80 (TCP/UDP, opcional)
            * dest_port_op / dest_port / dest_port_end: igual (opcional)
            * icmp_type: "echo" | "echo-reply" | ... (solo ICMP)
            * tcp_flags: ["established"] | ["syn"] (solo TCP, opcional)
            * log: bool (opcional)
            * remark: comentario opcional
        - binding_interface: si se especifica, aplica la ACL a esa interfaz
          (ej: "GigabitEthernet0/0"). Si vacío, solo se define la ACL sin aplicar.
        - binding_direction: "in" o "out" (default "in"). Solo aplica si
          binding_interface está definido.
        - dry_run: si True, NO envía nada al bridge — solo valida y devuelve
          el CLI/JS payload para inspección.

        Ejemplo: bloquear ping de 192.168.1.0/24 a 192.168.0.0/24 en CORE-R1:
          pt_apply_acl(
              router="CORE-R1",
              name_or_number="101",
              acl_type="extended",
              entries=[
                  {"action": "deny", "protocol": "icmp",
                   "source": "192.168.1.0 0.0.0.255",
                   "destination": "192.168.0.0 0.0.0.255",
                   "icmp_type": "echo"},
                  {"action": "permit", "protocol": "ip",
                   "source": "any", "destination": "any"},
              ],
              binding_interface="GigabitEthernet0/0",
              binding_direction="in",
          )
- **`pt_apply_acl_object(router: string [requerido], name_or_number: string [requerido], acl_type: string [requerido], entries: array [requerido], binding_interface: string = '', binding_direction: string = 'in', replace_existing: boolean = True, dry_run: boolean = False)`**: Aplica una ACL usando la API de objetos de PT (AclProcess.addAcl/addStatement)
        en lugar de CLI vía configureIosDevice.

        Mismo input que pt_apply_acl. Es más rápida (sin parsing de CLI) y menos
        propensa a tirar popups modales que rompan el bridge si una línea sale mal.

        Limitación: el binding solo funciona en puertos físicos del catálogo (ej.
        GigabitEthernet0/0). Para sub-interfaces (G0/0/1.20) usar pt_apply_acl (CLI),
        ya que port.setAclInID solo se aplica al puerto base y no a la sub-interface.

        Pipeline: validar plan → generar statements (sin prefijo "access-list NAME ")
        → ejecutar addAcl + addStatement uno por uno + binding opcional.
- **`pt_remove_acl_object(router: string [requerido], name_or_number: string [requerido], binding_interface: string = '', binding_direction: string = 'in', dry_run: boolean = False)`**: Elimina una ACL usando la API de objetos (AclProcess.removeAcl + Port.setAclInID="").

        Alternativa a pt_remove_acl (CLI). Si binding_interface se especifica,
        primero limpia el AclInID/AclOutID del puerto y luego remueve la ACL.

        Parámetros:
        - router: nombre del dispositivo en PT
        - name_or_number: identificador de la ACL a eliminar
        - binding_interface: opcional, interfaz donde estaba el binding
        - binding_direction: "in" o "out" (solo si binding_interface)
        - dry_run: si True, devuelve payload sin enviarlo
- **`pt_remove_acl(router: string [requerido], name_or_number: string [requerido], binding_interface: string = '', binding_direction: string = 'in', dry_run: boolean = False)`**: Elimina una ACL aplicada en un router.

        Si binding_interface se especifica, primero quita el binding de la
        interfaz (no ip access-group ...) y luego elimina la ACL completa
        (no access-list ...).

        Parámetros:
        - router: nombre del dispositivo en PT
        - name_or_number: identificador de la ACL a eliminar
        - binding_interface: opcional, interfaz donde estaba aplicada
        - binding_direction: "in" o "out" (solo si binding_interface)
        - dry_run: si True, devuelve payload sin enviarlo
- **`pt_apply_nat(router: string [requerido], mode: string [requerido], inside_interface: string [requerido], outside_interface: string [requerido], static_mappings: any = None, inside_networks: any = None, acl_number: string = '1', pool_name: string = 'NAT-POOL', pool_start: string = '', pool_end: string = '', pool_netmask: string = '', use_interface_overload: boolean = False, dry_run: boolean = False)`**: Aplica NAT o PAT a un router en la topología activa de Packet Tracer.

        ── CUÁNDO USAR CADA MODO ──────────────────────────────────────────────

        mode="static"  — NAT estático (1 a 1, permanente)
          Cada IP privada se mapea SIEMPRE a la misma IP pública.
          Usar cuando un servidor interno (web, FTP, correo) debe ser
          alcanzable desde Internet con una IP pública fija conocida.
          Requiere: static_mappings = [{"inside_local": "...", "inside_global": "..."}]

        mode="dynamic" — NAT dinámico (pool de IPs públicas)
          El router asigna IPs del pool bajo demanda. Cuando el host cierra
          la sesión, la IP pública vuelve al pool para otro host.
          Usar cuando tienes MÁS IPs públicas que overload justifica pero
          MENOS que hosts internos simultáneos, y el tracking por IP importa.
          Requiere: inside_networks + pool_start/end/netmask

        mode="pat"     — PAT / NAT Overload (muchos a uno con puertos)
          Múltiples hosts internos comparten UNA sola IP pública. El router
          diferencia las conexiones usando números de puerto únicos.
          Es el modo que usan casi todos los routers domésticos y empresariales.
          Usar cuando tienes 1 IP pública del ISP y N hosts internos.
          Sub-modos:
            use_interface_overload=True  → usa la IP de outside_interface directamente
            use_interface_overload=False → usa un pool (típicamente de 1 IP)
          Requiere: inside_networks (+ pool si use_interface_overload=False)

        ── PARÁMETROS ────────────────────────────────────────────────────────

        - router: nombre del dispositivo en PT (ej: "R1"). Llama a
          pt_query_topology si no conoces el nombre exacto.
        - mode: "static" | "dynamic" | "pat"
        - inside_interface: interfaz conectada a la LAN privada (ej: "GigabitEthernet0/0")
        - outside_interface: interfaz conectada a la WAN/Internet (ej: "GigabitEthernet0/1")
        - static_mappings: solo mode="static". Lista de dicts:
            [{"inside_local": "192.168.1.10", "inside_global": "200.1.1.5"}]
        - inside_networks: modos dynamic/pat. Redes internas a traducir en
            formato "network wildcard" (ej: ["192.168.1.0 0.0.0.255"]).
            Se generan como access-list inline.
        - acl_number: número o nombre de ACL para identificar inside hosts (default "1")
        - pool_name: nombre del pool NAT (default "NAT-POOL")
        - pool_start / pool_end: primera y última IP del pool público
        - pool_netmask: máscara del pool (formato máscara, ej: "255.255.255.0")
        - use_interface_overload: solo PAT. Si True, usa la IP de outside_interface
            en lugar de un pool. Tipico cuando el ISP asigna 1 IP a la WAN.
        - dry_run: si True, valida y genera el payload sin enviarlo al bridge.

        Ejemplo PAT con overload de interfaz (caso más común):
          pt_apply_nat(
              router="R1",
              mode="pat",
              inside_interface="GigabitEthernet0/0",
              outside_interface="GigabitEthernet0/1",
              inside_networks=["192.168.1.0 0.0.0.255"],
              use_interface_overload=True,
          )
- **`pt_remove_nat(router: string [requerido], mode: string [requerido], inside_interface: string [requerido], outside_interface: string [requerido], acl_number: string = '1', pool_name: string = '', static_mappings: any = None, dry_run: boolean = False)`**: Elimina la configuración NAT/PAT de un router.

        Quita las marcas ip nat inside/outside de las interfaces y elimina
        las traducciones, pool y access-list asociados.

        Parámetros:
        - router: nombre del dispositivo en PT
        - mode: "static" | "dynamic" | "pat"
        - inside_interface: interfaz marcada como ip nat inside
        - outside_interface: interfaz marcada como ip nat outside
        - acl_number: número/nombre del access-list usado (default "1")
        - pool_name: nombre del pool NAT a eliminar (solo dynamic/pat con pool)
        - static_mappings: solo mode="static". Lista de dicts con inside_local/inside_global
            para generar los comandos "no ip nat inside source static ..."
        - dry_run: si True, devuelve payload sin enviarlo
- **`pt_apply_vlan(switch: string = '', router: string = '', vlans: any = None, access_ports: any = None, trunks: any = None, subinterfaces: any = None, dry_run: boolean = False)`**: Aplica VLANs / trunks / inter-VLAN routing a una topología activa de PT.

        Configura el switch (definición de VLANs, puertos access, trunks) y opcionalmente
        el router (subinterfaces .1q para inter-VLAN routing / router-on-a-stick).
        Todo vía CLI IOS (configureIosDevice). Usa pt_query_topology para nombres/puertos reales.

        Parámetros:
        - switch: nombre del switch en PT (ej "SW1").
        - router: nombre del router (solo si haces inter-VLAN routing con subinterfaces).
        - vlans: lista de {vlan_id:int, name:str?}. Ej [{"vlan_id":10,"name":"VENTAS"}].
        - access_ports: lista de {switch, port, vlan_id}. Ej
            [{"switch":"SW1","port":"FastEthernet0/1","vlan_id":10}].
        - trunks: lista de {switch, port, allowed_vlans:[..]?, native_vlan:int?, encapsulation:str?}.
            En 2960 (dot1q-only) NO se emite `switchport trunk encapsulation`; en 3560 sí.
        - subinterfaces: lista de {router, parent_port, vlan_id, ip_cidr}. Ej
            [{"router":"R1","parent_port":"GigabitEthernet0/0","vlan_id":10,"ip_cidr":"192.168.10.1/24"}].
        - dry_run: si True, solo valida y devuelve el CLI/payload sin enviar.

        Ejemplo router-on-a-stick (2 VLANs):
          pt_apply_vlan(
            switch="SW1", router="R1",
            vlans=[{"vlan_id":10,"name":"V10"},{"vlan_id":20,"name":"V20"}],
            access_ports=[{"switch":"SW1","port":"FastEthernet0/1","vlan_id":10},
                          {"switch":"SW1","port":"FastEthernet0/2","vlan_id":20}],
            trunks=[{"switch":"SW1","port":"GigabitEthernet0/1"}],
            subinterfaces=[{"router":"R1","parent_port":"GigabitEthernet0/0","vlan_id":10,"ip_cidr":"192.168.10.1/24"},
                           {"router":"R1","parent_port":"GigabitEthernet0/0","vlan_id":20,"ip_cidr":"192.168.20.1/24"}],
            dry_run=True)
- **`pt_apply_stp(switch: string [requerido], mode: string = 'rapid-pvst', root_primary_vlans: any = None, priority: any = None, portfast_ports: any = None, bpduguard_ports: any = None, dry_run: boolean = False)`**: Configura Spanning-Tree en un switch de la topología activa.

        Parámetros:
        - switch: nombre del switch en PT (ej "SW1").
        - mode: "rapid-pvst" (default) o "pvst".
        - root_primary_vlans: lista de VLANs donde este switch es root primary (genera
          `spanning-tree vlan N root primary`).
        - priority: dict {vlan_id: prioridad}. La prioridad debe ser 0-61440 y múltiplo de 4096.
        - portfast_ports: puertos access con `spanning-tree portfast`.
        - bpduguard_ports: puertos con `spanning-tree bpduguard enable`.
        - dry_run: si True, solo valida y devuelve el CLI/payload.

        Ejemplo: SW1 root de VLAN 10 + portfast en Fa0/1:
          pt_apply_stp(switch="SW1", root_primary_vlans=[10],
                       portfast_ports=["FastEthernet0/1"], dry_run=True)
- **`pt_apply_port_security(switch: string [requerido], port: string [requerido], max_mac: integer = 1, violation: string = 'shutdown', sticky: boolean = True, static_macs: any = None, dry_run: boolean = False)`**: Configura port-security en un puerto access de un switch.

        Parámetros:
        - switch: nombre del switch en PT.
        - port: puerto access (ej "FastEthernet0/1").
        - max_mac: máximo de MACs permitidas (default 1).
        - violation: "shutdown" (default) | "restrict" | "protect".
        - sticky: si True, aprende MACs sticky (`mac-address sticky`).
        - static_macs: MACs estáticas en formato IOS aaaa.bbbb.cccc.
        - dry_run: si True, solo valida y devuelve el CLI/payload.

        Ejemplo: max 2 MACs sticky en Fa0/1 de SW1:
          pt_apply_port_security(switch="SW1", port="FastEthernet0/1", max_mac=2, dry_run=True)
- **`pt_apply_hardening(device: string [requerido], hostname: string = '', banner_motd: string = '', enable_secret: string = '', users: any = None, ssh: any = None, service_password_encryption: boolean = True, dry_run: boolean = False)`**: Endurece (hardening) un router/switch de la topología activa.

        Aplica vía CLI: hostname, banner MOTD, enable secret, usuarios locales, SSH
        (domain-name + claves RSA + `ip ssh version`), service password-encryption, y
        restringe las líneas vty a SSH con login local.

        Parámetros:
        - device: nombre del dispositivo en PT.
        - hostname: nuevo hostname (opcional).
        - banner_motd: texto del banner MOTD (sin el carácter '#').
        - enable_secret: contraseña de enable (se cifra).
        - users: lista de {username, secret, privilege?}. Necesarios para SSH/login local.
        - ssh: dict {domain?, modulus?, version?, enable?} para habilitar SSH. Requiere
          al menos un usuario. modulus<768 genera warning.
        - service_password_encryption: aplica `service password-encryption` (default True).
        - dry_run: si True, solo valida y devuelve el CLI/payload.

        Ejemplo: hardening completo de R1 con SSH:
          pt_apply_hardening(device="R1", hostname="R1", enable_secret="cisco123",
            users=[{"username":"admin","secret":"adminpass","privilege":15}],
            ssh={"domain":"lab.local","modulus":1024}, dry_run=True)
- **`pt_apply_interface_tuning(router: string [requerido], interface: string [requerido], clock_rate: any = None, bandwidth: any = None, ospf_cost: any = None, ospf_priority: any = None, ospf_hello_interval: any = None, ospf_dead_interval: any = None, ospf_auth_key: any = None, ospf_md5_key_id: any = None, ospf_md5_key: any = None, delay: any = None, dry_run: boolean = False)`**: Ajusta parámetros de una interfaz de router en la topología activa.

        Parámetros (todos opcionales salvo router/interface):
        - router: nombre del router en PT.
        - interface: interfaz a ajustar (ej "Serial0/0/0", "GigabitEthernet0/0").
        - clock_rate: SOLO en interfaces Serial (extremo DCE). Ej 64000, 2000000.
          Aplicar clock_rate a una interfaz no-serial es un error de validación.
        - bandwidth: ancho de banda en kbps (`bandwidth N`).
        - ospf_cost / ospf_priority: knobs OSPF por interfaz.
        - ospf_hello_interval / ospf_dead_interval: timers OSPF. Tienen que
          coincidir con los del vecino o la adyacencia no forma; la convención
          IOS es dead = 4 x hello, y dead <= hello se rechaza.
        - ospf_md5_key + ospf_md5_key_id: autenticación OSPF message-digest
          (recomendada). El id tiene que coincidir con el del vecino.
        - ospf_auth_key: autenticación OSPF en texto plano. Funciona, pero la
          clave viaja legible por la red — se emite un warning.
        - delay: delay de la interfaz (afecta métrica EIGRP), en decenas de microsegundos.
        - dry_run: si True, solo valida y devuelve el CLI/payload.

        Ejemplo: autenticar OSPF con MD5 entre R1 y su vecino:
          pt_apply_interface_tuning(router="R1", interface="GigabitEthernet0/0",
                                    ospf_md5_key_id=1, ospf_md5_key="s3cr3t")
- **`pt_diff(plan_json: string [requerido])`**: Compara un plan (JSON de pt_plan_topology) contra la topología VIVA de PT.

        Reporta: dispositivos del plan que faltan en PT, dispositivos extra en PT,
        y discrepancias de IP por interfaz. Útil para reconciliar tras un deploy.
        Requiere bridge conectado.
- **`pt_health_check()`**: Barrido de salud de la topología VIVA de PT.

        Reporta: enlaces caídos (cableados pero no up), puertos cableados sin IP
        (posible DHCP no completado), e IPs duplicadas. Requiere bridge conectado.
- **`pt_audit_security(device: string = '')`**: Audita la postura de seguridad REAL de los dispositivos vivos en PT.

        No lee el plan: lee la configuración efectiva de cada router/switch del
        canvas y reporta hallazgos con severidad (high/medium/low). Detecta
        `enable secret` ausente, credenciales guardadas de forma reversible
        (type 7), `service password-encryption` apagado, falta de usuarios
        locales, banner MOTD ausente y config-register en 0x2142 (que descarta
        la startup-config en el próximo reboot).

        Las contraseñas y hashes NUNCA salen del dispositivo: solo se transmite
        la etiqueta del algoritmo con que están guardadas.

        Los hosts (PC/Server/Laptop) se omiten: no tienen configuración IOS.

        Parámetros:
        - device: si se indica, audita solo ese dispositivo; vacío = todos.

        Ejemplo: auditar toda la topología:
          pt_audit_security()
- **`pt_inspect_ports(device: string = '', only_linked: boolean = False)`**: Estado real de cada puerto de un dispositivo vivo en PT.

        Lee del dispositivo, no del plan: line/protocol status, MAC, IP/máscara,
        duplex, ancho de banda, MTU, delay, CDP, cliente DHCP, modo NAT y ACLs
        aplicadas. Marca anomalías (cable puesto con el puerto down, línea up con
        protocolo down).

        Es la vista de DETALLE de un dispositivo; para el barrido de toda la
        topología (links caídos, IPs duplicadas) usá pt_health_check.

        Parámetros:
        - device: nombre del dispositivo; vacío = todos (verboso en topologías grandes).
        - only_linked: si True, devuelve solo puertos con cable conectado.

        Ejemplo: ver por qué no levanta un enlace de R1:
          pt_inspect_ports(device="R1", only_linked=True)
- **`pt_read_vlans(switch: string [requerido])`**: Lee la base de datos de VLANs REAL de un switch en PT.

        Devuelve cada VLAN con su número, nombre y si es una de las que trae PT
        de fábrica (1, 1002-1005). Sirve para confirmar que un pt_apply_vlan
        quedó aplicado, o para descubrir qué hay en una topología que no armaste.

        Parámetros:
        - switch: nombre del switch en PT.

        Ejemplo: pt_read_vlans(switch="SW1")
- **`pt_device_power(device: string [requerido], on: boolean = True)`**: Enciende o apaga un dispositivo en PT, con lectura de verificación.

        Útil para simular una caída de equipo y ver cómo reacciona el routing, o
        para reiniciar un router y que relea su startup-config.

        Funciona en todos los modelos, incluidos los PCs. Los hosts no tienen
        arranque IOS, así que al encenderlos `booting` vuelve null; en un router
        o switch se saltea el boot para no esperar el arranque completo.

        Parámetros:
        - device: nombre del dispositivo en PT.
        - on: True enciende (default), False apaga.

        Ejemplo: simular la caída de R2:
          pt_device_power(device="R2", on=False)
- **`pt_simulation_mode(on: boolean = True)`**: Cambia PT entre modo Realtime y modo Simulación.

        En modo Simulación los paquetes NO avanzan solos: quedan encolados en el
        event list y hay que moverlos con pt_simulation_step. Eso es lo que
        permite leer el recorrido paquete por paquete con pt_read_packet_trace.

        Parámetros:
        - on: True entra a Simulación (default), False vuelve a Realtime.

        Ejemplo: pt_simulation_mode(on=True)
- **`pt_simulation_step(action: string = 'forward', times: integer = 1)`**: Avanza, retrocede o reinicia la simulación paso a paso.

        Requiere estar en modo Simulación (pt_simulation_mode(on=True)). Cada
        paso mueve los paquetes un evento; después de avanzar, leé el resultado
        con pt_read_packet_trace.

        Parámetros:
        - action: "forward" (default) | "back" | "reset".
        - times: cuántos pasos dar (1-100, ignorado en "reset").

        Ejemplo: avanzar 5 eventos:
          pt_simulation_step(action="forward", times=5)
- **`pt_read_packet_trace(limit: integer = 20, device: string = '', include_decisions: boolean = True)`**: Lee el event list de la simulación: qué hizo cada paquete y POR QUÉ.

        Además del recorrido (dispositivo, puerto de entrada/salida, origen,
        destino, tipo de tráfico y desenlace) devuelve el log de decisiones que
        PT genera por capa OSI — el mismo texto del panel "PDU Details" de su
        GUI. Ahí es donde se ve la causa real de un ping que no anda, por
        ejemplo: "The next-hop IP address is not in the ARP table."

        Requiere modo Simulación con tráfico generado (pt_simulation_mode(on=True)
        y después un ping, o pt_simulation_step para que avancen los eventos).

        Parámetros:
        - limit: máximo de frames a devolver (1-200, default 20).
        - device: si se indica, solo los frames que pasaron por ese dispositivo.
        - include_decisions: si False, omite el log por capa (respuesta más corta).

        Ejemplo: ver por qué se cae un ping:
          pt_read_packet_trace(limit=10)
- **`pt_screenshot(filename: string = 'topology', fmt: string = 'PNG', output_dir: string = 'projects')`**: Captura el canvas lógico de PT y lo guarda como imagen.

        Devuelve la RUTA del archivo, no la imagen: una captura pesa decenas de
        miles de bytes y volcarla en la respuesta llenaría el contexto sin que
        nadie pueda verla.

        PNG comprime mucho mejor un diagrama que JPG (medido: 33 KB contra
        105 KB del mismo canvas), así que es el default.

        Parámetros:
        - filename: nombre del archivo, sin extensión. Se sanitiza.
        - fmt: PNG (default) | JPG | JPEG | BMP.
        - output_dir: carpeta destino, relativa a la raíz del proyecto.

        Ejemplo: pt_screenshot(filename="lab-ospf")
- **`pt_add_note(x: integer [requerido], y: integer [requerido], text: string [requerido])`**: Escribe una nota de texto sobre el canvas de PT.

        Sirve para documentar la topología en el propio diagrama: etiquetar una
        subred, marcar un área OSPF, nombrar un enlace troncal. Devuelve el id
        de la nota, con el que se la puede borrar después.

        Las coordenadas son las mismas del canvas lógico que usan pt_add_device
        y pt_move_device: routers ~y=100, switches ~y=250, hosts ~y=400.

        El tamaño de fuente NO es configurable: PT lo fija y usa ese parámetro
        para el orden de apilado, que la tool calcula sola.

        Parámetros:
        - x, y: posición en el canvas.
        - text: contenido de la nota.

        Ejemplo: pt_add_note(x=300, y=100, text="LAN 192.168.0.0/24")
- **`pt_clear_annotations(kind: string = 'all')`**: Borra las anotaciones del canvas: notas de texto y dibujos.

        NO toca dispositivos ni enlaces, solo los elementos gráficos.

        PT deja ids de nota huérfanos que no libera nunca — sin texto y que se
        niega a borrar. No son un fallo: el canvas queda visualmente limpio
        igual, y se reportan aparte como `stale_ids`.

        Parámetros:
        - kind: "all" (default) borra notas y dibujos; "notes" solo las notas.

        Ejemplo: pt_clear_annotations()
- **`pt_backup_config(device: string [requerido], include_xml: boolean = False)`**: Respalda la configuración de arranque de un dispositivo de PT.

        Devuelve la startup-config real (la que el equipo relee al reiniciar),
        más su número de serie, config-register, imágenes de arranque y uptime.
        Sirve para guardar un estado conocido antes de tocar algo, o para
        comparar dos equipos.

        Parámetros:
        - device: nombre del router o switch en PT.
        - include_xml: si True, agrega el volcado completo del dispositivo en XML
          (topología + config + módulos). Son decenas de miles de caracteres:
          útil para archivar, pesado para leer.

        Ejemplo: pt_backup_config(device="R1")
- **`pt_project_metadata(description: string = '')`**: Lee (y opcionalmente escribe) los metadatos del proyecto abierto en PT.

        Devuelve el archivo guardado, la versión de PT que lo escribió y la
        descripción del proyecto, junto con el conteo de dispositivos y enlaces.
        Útil para saber con qué se está trabajando antes de modificar algo.

        Parámetros:
        - description: si se indica, REEMPLAZA la descripción del proyecto.
          Vacío = solo lectura.

        Ejemplo: pt_project_metadata()
- **`pt_workspace_options(auto_cabling: integer = -1, external_network_access: integer = -1, show_port_labels: integer = -1, show_link_lights: integer = -1, show_device_labels: integer = -1)`**: Lee y ajusta opciones del workspace de PT que afectan cómo se comporta.

        Sin argumentos es solo lectura. Los flags son tri-estado: 1 activa,
        0 desactiva, -1 (default) no toca.

        Parámetros:
        - auto_cabling: el auto-cableado de PT elige el cable y el puerto por vos.
          Apagalo antes de construir topologías por script si querés control
          exacto de qué puerto se usa.
        - external_network_access: permite que PT alcance la red REAL de la
          máquina. Apagado por defecto; encenderlo saca tráfico del simulador.
        - show_port_labels / show_link_lights / show_device_labels: qué se ve en
          el canvas. Importa para que una captura sea legible.

        Ejemplo: apagar auto-cabling antes de un deploy scripteado:
          pt_workspace_options(auto_cabling=0)
- **`pt_apply_netflow(device: string [requerido], name: string [requerido], destination_ip: string = '', udp_port: integer = 2055, version: integer = 9, source_port: string = '', monitors: any = None, remove: boolean = False, dry_run: boolean = False)`**: Configura un exportador NetFlow en un dispositivo de PT.

        A diferencia del resto de features avanzadas, NetFlow NO va por CLI: se
        configura directamente y se relee para verificar que quedó aplicado. Si
        el nombre ya existe, se reconfigura en vez de duplicarse.

        Parámetros:
        - device: router donde vive el exportador.
        - name: nombre del exportador (ej "COLLECTOR-1").
        - destination_ip: IP del colector. Sin esto el exportador queda inerte.
        - udp_port: puerto UDP del colector (default 2055).
        - version: 9 (templates, recomendada) o 5 (formato fijo).
        - source_port: interfaz de origen; vacío = la elige PT.
        - monitors: nombres de monitores a asociar.
        - remove: si True, borra el exportador `name` en vez de crearlo.
        - dry_run: si True, solo valida y devuelve el payload sin tocar PT.

        Ejemplo: exportar a un colector en 192.168.0.50:
          pt_apply_netflow(device="R1", name="COLLECTOR-1", destination_ip="192.168.0.50")
- **`pt_read_qos(device: string [requerido])`**: Lee la configuración de QoS REAL de un dispositivo: class-maps y policy-maps.

        Solo lectura: QoS no se puede crear programáticamente en PT, así que para
        CONFIGURARLO hay que mandar el CLI IOS con pt_send_raw
        (`configureIosDevice`). Esta tool sirve para verificar que quedó aplicado.

        Devuelve, por class-map, su tipo de match y su representación CLI; por
        policy-map, cuántas clases tiene y qué features usa (bandwidth, priority,
        shaping, fair-queue).

        Parámetros:
        - device: nombre del router en PT.

        Ejemplo: pt_read_qos(device="R1")
