<div align="center">

# Atlas

**No es un chat. Es alguien que trabaja en tu ordenador.**

Habla contigo por voz, atiende tu WhatsApp — mensajes **y llamadas** —, maneja tu ordenador,
navega, crea documentos y recuerda lo que importa. Vive en tu máquina o en tu propio servidor,
encendida las 24 horas.

<a href="docs/video/atlas_presentacion.mp4">
  <img src="docs/img/atlas_avance.gif" alt="Avance animado de Atlas: la esfera, el panel y lo que sabe hacer" width="820">
</a>

**[▶ Ver el video completo (68 s)](docs/video/atlas_presentacion.mp4)**

<br>

[![DESCARGAR ATLAS GRATIS PARA WINDOWS](https://img.shields.io/badge/⬇️_DESCARGAR_ATLAS-GRATIS_PARA_WINDOWS-22c55e?style=for-the-badge&logo=windows11&logoColor=white&labelColor=15803d)](../../releases/latest)

[![Versión](https://img.shields.io/badge/versión-1.0.1-8b5cf6)](../../releases/latest)
[![Windows](https://img.shields.io/badge/Windows-10%2B%20(64--bit)-0078d4)](../../releases/latest)
![Servidor Linux](https://img.shields.io/badge/servidor-Linux-333333)
![Código](https://img.shields.io/badge/código-Python%20·%20Go-8b5cf6)
[![Licencia](https://img.shields.io/badge/licencia-MIT-22c55e)](LICENSE)

[Qué es](#por-qué-atlas) · [De un vistazo](#de-un-vistazo) · [Qué sabe hacer](#qué-sabe-hacer) · [Por dentro](#cómo-funciona-por-dentro) · [Ponerla en marcha](#ponerla-en-marcha) · [Tecnología](#tecnología-y-agradecimientos) · [Contribuir](#para-quien-quiera-leer-el-código-o-contribuir)

</div>

---

## Por qué Atlas

Casi todos los asistentes son una caja de texto en una web. Tú escribes, ellos contestan, y ahí se acaba.

Atlas no. Tiene tus archivos delante, tu WhatsApp conectado y memoria de lo que habéis hablado.
Le hablas y te responde con voz. Le pides algo y **lo hace** — no te explica cómo hacerlo.

Y cuando no estás, sigue trabajando: **le escribes por WhatsApp desde el móvil y te devuelve el trabajo hecho.**

<p align="center">
  <img src="docs/img/panel_inicio.png" alt="El Inicio del panel de Atlas, con la esfera Aurora, el saludo y el resumen del día" width="820">
</p>

Y ahora **el código completo está en este repositorio**: puedes leerlo entero y ver cómo funciona cada pieza.

---

## De un vistazo

| Lo que la hace distinta | En una frase |
|---|---|
| [Hace el trabajo](#hace-el-trabajo) | Planea, actúa, comprueba y se corrige. Solo entrega lo que de verdad hizo |
| [Contesta el teléfono](#contesta-el-teléfono) | Descuelga las llamadas de WhatsApp, conversa y te pasa el recado |
| [Maneja tu PC a distancia](#corre-247-en-un-servidor-y-desde-ahí-maneja-tu-pc) | Vive en un servidor y trabaja en tu ordenador, sin abrir puertos |
| [Decide en milisegundos](#decide-en-milisegundos) | Las decisiones pequeñas las toma System One (jev), no un modelo que conversa |
| [Un modelo para cada tarea](#un-modelo-para-cada-tarea-no-uno-caro-para-todo) | Diez roles, y cada uno usa el modelo que tú elijas |
| [Recuerda de verdad](#recuerda-de-verdad) | Una red de recuerdos enlazados: trae solo los que hacen falta |
| [Toma la iniciativa](#toma-la-iniciativa) | Recordatorios, vigilancias y repaso de la mañana, sin que la abras |

| Lo que sabe hacer | En una frase |
|---|---|
| [Voz en tiempo real](#voz-en-tiempo-real) | Le hablas y te contesta hablando |
| [WhatsApp y llamadas](#whatsapp-y-llamadas) | Tu chat propio es su mando a distancia; a tus contactos los atiende aparte |
| [Tu ordenador y tus programas](#tu-ordenador-y-tus-programas) | Archivos, comandos y programas con ventana, del camino más fino al más bruto |
| [Navega la web](#navega-la-web) | Busca un dato sin abrir nada, o maneja un navegador de verdad |
| [Documentos](#documentos) | Crea y edita Word, Excel, PowerPoint y PDF |
| [Habilidades, agentes y MCP](#habilidades-y-agentes-que-ella-misma-crea) | Aprende cosas nuevas y reparte el trabajo entre agentes que ella crea |

---

## Lo que la hace distinta

### Hace el trabajo

Le dices qué quieres conseguir. Ella decide los pasos, los da y se corrige si algo falla.
Mientras trabaja de fondo puedes seguir hablándole. Y la respuesta final la escribe **después**
de ver el resultado: no entrega lo que no se hizo.

<p align="center">
  <img src="docs/img/anim_hace_el_trabajo.svg" alt="Animación: encargo, plan, actúa, comprueba; si algo falla se corrige, y solo entrega lo que se hizo" width="820">
</p>

### Contesta el teléfono

No es un bot que escribe mensajes. Cuando alguien te llama por WhatsApp, Atlas **descuelga y
conversa** en voz alta, en tiempo real. Toma el recado y te lo pasa. También llama por ti:
*"llama a Juan y dile que la reunión se pasó a las 4"*.

<p align="center">
  <img src="docs/img/anim_contesta_el_telefono.svg" alt="Animación: suena una llamada de WhatsApp, Atlas descuelga, conversa y te pasa el recado" width="820">
</p>

### Corre 24/7 en un servidor y desde ahí maneja tu PC

Atlas puede vivir en un servidor Linux, siempre encendida, y aun así trabajar en **tu ordenador
de casa o de la oficina**. Sin escritorio remoto y sin abrir puertos en tu red: un programa
pequeño, el **Atlas Sentinel**, sale desde tu PC a buscar a tu Atlas.

<p align="center">
  <img src="docs/img/anim_servidor_y_pc.svg" alt="Animación: tu PC abre el canal hacia tu Atlas, la orden baja por él, Atlas trabaja en tu PC y te manda el resultado" width="820">
</p>

Estás en la calle y le escribes: *"arma el informe de ventas con el Excel que está en mi
escritorio y mándamelo en PDF"*. Atlas abre el Excel en tu PC, arma el informe, lo convierte y
te lo manda al chat. Tú nunca te sentaste.

### Decide en milisegundos

Por cada cosa que hace, un asistente toma decenas de decisiones pequeñas: qué recuerdos
traer, qué tipo de búsqueda es, cuál de los botones de la pantalla es el que nombraste, a qué
Laura te refieres. Hacerle esas preguntas a un modelo que conversa es lento y caro: tarda
segundos y contesta con texto que después hay que interpretar.

Atlas se las pasa a **[System One (jev)](https://typesafe.ai/blog/introducing-system-one-models-and-jev)**,
de [TypeSafe AI](https://typesafe.ai). Es una clase nueva de modelos, hechos para decidir y no
para hablar. Recibe la situación y las opciones, y devuelve **una decisión tipada con su
probabilidad**. Como no redacta, no puede inventarse una respuesta que no esté entre las opciones.

<p align="center">
  <img src="docs/img/anim_decide_en_milisegundos.svg" alt="Animación: la situación entra en jev y sale una decisión con su probabilidad en unos 100 milisegundos" width="820">
</p>

| | |
|---|---|
| **Tiempo de respuesta** | Entre 70 y 500 ms de punta a punta, según TypeSafe: de 40 a 200 veces más rápido que un modelo de frontera en este tipo de tarea |
| **Medido en Atlas** | Unos 73 ms de mediana en turnos reales del escritorio. Entre 253 y 364 ms eligiendo entre 10 y 252 opciones: el tiempo no sube con la lista |
| **Opciones por pregunta** | Hasta 255 |
| **Lo que devuelve** | El valor elegido y su probabilidad, listos para que el código los use. Es probabilístico, no determinista: las cifras varían un poco entre llamadas, pero la decisión se mantiene |

Dónde decide dentro de Atlas:

- **Memoria** — qué recuerdos entran en la conversación.
- **Búsqueda** — qué tipo de consulta es y si ya conoce una página que sirvió antes.
- **Escritorio** — cuál es, entre todo lo que hay en pantalla, el elemento que nombraste.
- **Agenda de WhatsApp** — a qué contacto te refieres cuando dices un nombre.

**Para quien construye agentes:** es la pieza con la que se monta el «cerebro rápido» de una
IA. Rutas, clasificadores, guardas y verificadores que corren en cada turno sin que se note.
El modelo grande se queda para lo que sí necesita pensar y redactar.

System One es **opcional**. Sin su clave, o si no contesta a tiempo, esas decisiones las toma
el modelo de chat del rol, y Atlas lo dice.

### Un modelo para cada tarea, no uno caro para todo

Atlas no depende de un modelo. Tiene **diez roles** (conversar, programar, navegar, buscar,
decidir qué recordar, atender contactos, manejar el escritorio…) y cada uno usa el modelo que
tú le pongas, con su nivel de razonamiento y su tamaño de contexto. Se cambia desde Ajustes,
sin tocar código. **No pagas modelo de programador para decir "buenos días".**

Y si un proveedor se satura, releva a otro de los que ya tienes configurados y te lo dice.

Entre los proveedores hay uno propio: un proxy local que habla la API de OpenAI y contesta con
las cuentas de Google que tú vincules. También existe suelto, para usarlo en otros proyectos:
**[Gravity Bridge](https://github.com/sharith45/gravity-bridge)**.

<p align="center">
  <img src="docs/img/panel_modelos.png" alt="Ajustes, Modelos: cada rol con su proveedor, su modelo, su razonamiento y su contexto" width="820">
</p>

### Recuerda de verdad

Dos memorias, como una persona:

- **Corto plazo** — el hilo de la conversación de ahora. Cuando se llena, resume lo viejo y guarda el original.
- **Largo plazo** — una red de notas enlazadas que crece sola: temas, y una nota por persona
  con lo que le contaste. En cada turno, un córtex decide qué recuerdos se encienden. La regla
  es **no traer nada salvo que haga falta**, con un tope de cuatro.

<p align="center">
  <img src="docs/img/anim_memoria.svg" alt="Animación: una pregunta recorre la red de recuerdos, se encienden solo los que tienen que ver y esos entran en la conversación" width="820">
</p>

<p align="center">
  <img src="docs/img/pantalla_memoria.png" alt="El grafo de la memoria de largo plazo, con cada nota enlazada a las demás" width="820">
</p>

### Toma la iniciativa

No espera a que la abras.

- **Recordatorios y tareas programadas**: una vez, a diario, cada semana o cada tantos minutos.
- **Vigilancias**: *"vigila esta página y dime si cambia"*. Compara con lo que vio la vez anterior y solo te cuenta el cambio.
- **Repaso de la mañana**: a las 7:00 de tu hora mira qué te toca hoy y te escribe solo si hay algo.
- **Lo que promete queda programado**: si dice *"te aviso en media hora"*, queda en la lista.

---

## Qué sabe hacer

### Voz en tiempo real

Le hablas y te contesta hablando. Empieza a sonar en cuanto tiene una frase lista, mientras
sigue pensando el resto. Detecta cuándo terminaste de hablar sin cortarte a mitad de idea, y
se la puede callar a media frase. Eliges voz, velocidad y tono desde Ajustes.

<p align="center">
  <img src="docs/img/panel_conversacion.png" alt="Modo conversación: solo la esfera y la barra para escribir" width="820">
</p>

### WhatsApp y llamadas

- **Tu chat propio («Tú») es tu mando a distancia.** Le escribes, le mandas una nota de voz, una foto o un documento, y ella trabaja.
- **Atiende a tus contactos** con criterio propio. Cada chat es un compartimento aislado: lo que hablas con una persona no se mezcla con otra.
- **Sabe apartarse**: si tú escribiste en ese chat hace poco, no se mete.
- **Encargos**: *"dile a Laura que llego tarde"*. Si hay dos Lauras, pregunta a cuál.
- **Notas de voz**: las entiende y las manda. Decide en cada respuesta si va escrita o hablada.
- **Llamadas**: contesta, llama por encargo, devuelve las perdidas (con frenos) y solo cuelga después de despedirse. Si te está sonando una llamada y le dices *"contéstale"*, la coge ella.
- **Modo «Solo canal personal»**: te contesta solo a ti y no toca los chats ni las llamadas de nadie más.

<p align="center">
  <img src="docs/img/pantalla_whatsapp.png" alt="Vinculando WhatsApp: se escanea el QR una vez y queda conectado" width="820">
</p>

### Tu ordenador y tus programas

Crea y edita archivos, ejecuta comandos, instala cosas y programa lo que le pidas. Y maneja
los programas con ventana, del camino más fino al más bruto:

1. Las apps hechas con Chromium, por un canal directo.
2. **Word, Excel y PowerPoint por dentro**: celdas, fórmulas, gráficos, tablas, diapositivas, diseños.
3. Cualquier otro programa, por accesibilidad, sin quitarte el foco.
4. Ratón y teclado de verdad, solo si hace falta y con tu permiso.

<p align="center">
  <img src="docs/img/anim_maneja_tu_pc.svg" alt="Animación: para cada orden, Atlas elige entre canal directo, Office por dentro, accesibilidad o ratón y teclado con permiso" width="820">
</p>

El motor de ese tercer camino es **[agent-desktop](https://github.com/vercel-labs/agent-desktop)**,
de Vercel Labs: un controlador que lee el árbol de accesibilidad de Windows (UI Automation) y
actúa sobre sus elementos sin mover el ratón ni quitarte el foco. Leer bien ese árbol era
justo lo que a Atlas se le resistía. Con ese proyecto como base, Atlas pudo por fin ver y
manejar las ventanas de tu PC desde el servidor. Encima le pone lo suyo: Office por dentro, el
canal directo de las apps Chromium, los permisos y el cuidado de tu foco.

Tú decides cuánta rienda le das: **solo lectura, manual, acepta ediciones o automático**. Lo
crítico (borrar, tocar archivos sensibles) lo pregunta siempre, en cualquier modo.

<p align="center">
  <img src="docs/img/pantalla_terminal.png" width="270" alt="La consola: cada comando, con lo que decidió y por qué">
  <img src="docs/img/pantalla_archivos.png" width="270" alt="Tus carpetas de proyecto, listas para activar">
  <img src="docs/img/pantalla_tareas.png" width="270" alt="El progreso de cada tarea, hasta que se marca completada">
</p>

### Navega la web

Tiene dos formas. Para un dato rápido, busca y lee páginas sin abrir nada visible — también
PDF, Word, Excel y videos de YouTube en línea. Para lo demás, maneja **un navegador de
verdad**: clics, formularios, pestañas, subir archivos. No se inventa los datos: los va a buscar.

<p align="center">
  <img src="docs/img/anim_navega_la_web.svg" alt="Animación: para un dato rápido lee varias páginas sin abrir nada; para trabajar en una página maneja un navegador de verdad" width="820">
</p>

<p align="center">
  <img src="docs/img/pantalla_chat.png" alt="Atlas buscando el precio del dólar, turno a turno" width="820">
</p>

### Documentos

| Formato | Crea | Edita sin perder el diseño |
|---|---|---|
| Word | Sí, en seis estilos, con portada, índice y referencias | Sí: texto, tablas, imágenes, comentarios, control de cambios |
| Excel | Sí: fórmulas, gráficos, tablas, formato condicional | Sí: celdas, rangos, filas |
| PowerPoint | Sí | Sí: diapositivas, formas, tablas, imágenes |
| PDF | Sí, desde HTML o desde Office | Reemplazar y tachar texto |

También los lee: arrástrale un archivo y lo entiende — fotos y audios incluidos. Genera
imágenes y edita las que le mandes. Y si se lo pediste por WhatsApp, el archivo te llega ahí.

### Habilidades y agentes que ella misma crea

Atlas aprende cosas nuevas sin recompilar nada. Las **habilidades** son instrucciones
especializadas en Markdown: le pasas un enlace, la descarga, comprueba que lo sea de verdad y
la deja lista. Vienen 22: diseño de interfaces, backend y frontend, Word, Excel, PowerPoint,
PDF, juegos, Power BI, auditoría de seguridad, edición de video, Windows y más.

Cuando un trabajo se puede repartir, **crea sus propios agentes**: un investigador, un
programador, un verificador. Cada uno con su papel y sus permisos. Trabajan hasta cuatro a la
vez y les da instrucciones a mitad de camino.

<p align="center">
  <img src="docs/img/panel_habilidades.png" alt="La pestaña Skills con las 22 habilidades instaladas" width="820">
</p>

### MCP

Le pasas el enlace de un servidor [MCP](https://modelcontextprotocol.io) y ella lo clona, lo
instala, comprueba que arranca y lo registra. Cada servidor queda con su propia habilidad, con
la firma exacta de sus herramientas. Se activan y desactivan desde el panel.

### El panel web

Toda la interfaz es una página: se abre igual en tu ordenador, en el móvil o desde fuera.

| Pestaña | Qué se ve |
|---|---|
| **Inicio** | La esfera Aurora, que se mueve con la voz, el saludo y el resumen del día |
| **Chat** | La conversación, adjuntar, micrófono y selector de permisos |
| **Terminal** | Cada comando que ejecuta, con lo que decidió y por qué |
| **Tareas** | El progreso de cada misión, y las programadas y vigilancias |
| **Archivos** | Explorador del servidor y de la PC |
| **Memoria** | El grafo de notas de largo plazo, con búsqueda |
| **Skills** y **MCP** | Habilidades y servidores instalados |
| **WhatsApp** | Estado, QR, conectar y desconectar |
| **Dispositivos** | Generar el conector, equipos en línea, renombrar y revocar |
| **Ajustes** | Perfil, modelos, voz y WhatsApp |

<p align="center">
  <img src="docs/img/login.png" width="270" alt="La pantalla de acceso, con la esfera y el nombre de Atlas">
  <img src="docs/img/panel_inicio_claro.png" width="270" alt="El Inicio en tema claro">
  <img src="docs/img/panel_acerca.png" width="270" alt="La pestaña Acerca de">
</p>

---

## Cómo funciona por dentro

Atlas no es un programa: son varios trabajando juntos. En el centro hay un **cerebro
conversacional**. Todo entra por él y él decide: contesta, o delega en uno de sus agentes.

```mermaid
flowchart TD
    subgraph CANALES["Por dónde le hablas"]
        V["Voz"]
        P["Chat del panel web"]
        W["WhatsApp: tu chat propio"]
    end

    C{{"Cerebro conversacional<br/>decide: responder o delegar"}}

    V --> C
    P --> C
    W --> C

    C -->|"un dato de internet"| A1["Búsqueda rápida"]
    C -->|"manejar una página web"| A2["Navegación gráfica"]
    C -->|"programar, documentos, sistema"| A3["Sistema y desarrollo"]
    C -->|"programas con ventana"| A4["Escritorio"]
    C -->|"trabajo en paralelo"| AG["Agentes que Atlas crea"]

    C <-->|"qué recordar, qué traer"| M["Memoria<br/>corto y largo plazo"]

    A3 -.-> SK["Habilidades"]
    A3 -.-> MCP["Servidores MCP"]
    A4 -.-> SK

    C <-->|"recados y avisos"| CT["Agente de Contactos"]
    CT <--> EXT["Tus contactos:<br/>chats y llamadas de WhatsApp"]

    RELOJ["Planificador:<br/>recordatorios y vigilancias"] -->|"a su hora"| C

    C --> OUT{"¿Hablado o escrito?"}
    OUT --> VOZ["Voz en tiempo real"]
    OUT --> TXT["Texto, archivos, notas de voz"]
```

Dos detalles que no se ven a simple vista:

- **El chat «Tú»** (tu propio número) no es un chat de contacto más: comparte cerebro y
  memoria con el Atlas de siempre, el mismo que te atiende por voz o por el panel.
- **Los chats y llamadas de tus contactos van por un Agente de Contactos aparte.** Lo único
  que cruza hacia ti es un aviso corto, redactado por ella.

### Quién decide qué

| Decisión | Quién la toma | Con qué |
|---|---|---|
| Contestar o delegar en un agente | El cerebro conversacional | El modelo de chat de su rol |
| Qué recuerdos entran en la conversación | El córtex de memoria | System One (jev) o un modelo de chat |
| Qué tipo de búsqueda es y qué página ya sirvió | El córtex de búsqueda | System One (jev) o un modelo de chat |
| Cuál es el elemento de la pantalla que nombraste | Las manos del escritorio | System One (jev) |
| A qué contacto te refieres | La agenda de WhatsApp | System One (jev) |
| Si algo crítico se hace o no | Tú | El modo de permisos que elegiste |

Cada fila se configura en **Ajustes → Modelos**. Por qué las decisiones rápidas van aparte
está en [Decide en milisegundos](#decide-en-milisegundos).

### El mapa del repositorio

| Carpeta | Qué hay dentro |
|---|---|
| `atlas.py` | El punto de entrada: prepara el entorno, levanta el panel y arranca el cerebro |
| `core/` | El cerebro (`conversational_loop.py`), el cliente de modelos, la memoria, la voz y el oído, el planificador, el servidor del panel, el túnel con las PC, el instalador y el supervisor |
| `os_agent/` | El Agente de Sistema: su orquestador, sus herramientas, los permisos y el perímetro |
| `browser/` | El navegador (Playwright): comandos, vigilantes, el indicador dentro de la página y, en `search/`, la búsqueda rápida |
| `escritorio/` | El Agente de Escritorio: ventanas, accesibilidad (con agent-desktop como motor), Office por dentro y el canal para apps Chromium |
| `modulos/whatsapp/` | El Agente de Contactos, las llamadas y las notas de voz. En `servidor/`, el motor en Go; en `pruebas/`, los bancos |
| `modulos/antigravity_bridge/` | El proxy de modelos propio: un servidor local compatible con OpenAI que usa tus cuentas de Google |
| `herramientas/` | Los generadores de Word, Excel, PowerPoint, PDF y proyectos |
| `prompts/` | Las instrucciones de cada agente, en Markdown, y las habilidades |
| `agentes/` | Las fichas de los siete agentes de plantilla: auditor, centinela, explorador, investigador, programador, redactor y verificador |
| `web/` | El panel y la pantalla de acceso (`panel.html`, `login.html`) |
| `sentinel_src/` | El código en Go del Atlas Sentinel, el conector de tu PC |
| `compilador/` | Lo necesario para empaquetar Atlas como ejecutable de Windows |
| `docs/` | Las capturas, el video y las animaciones de este documento |

Lenguajes: Python (el núcleo), Go (el motor de WhatsApp y el conector) y HTML/JS (el panel).

---

## Ponerla en marcha

Hay cuatro caminos. Elige el tuyo.

| Camino | Para quién | Qué necesitas |
|---|---|---|
| [A · El ejecutable de Windows](#a--el-ejecutable-de-windows-sin-programar) | Quien solo quiere usarla | Windows 10 o superior |
| [B · Desde el código](#b--desde-el-código) | Quien quiere leerla o cambiarla | Python 3 y Git |
| [C · En un servidor Linux](#c--en-un-servidor-linux-247) | Quien la quiere encendida siempre | Un servidor con Linux |
| [D · En el teléfono](#d--en-el-teléfono-android) | Quien no tiene un PC a mano | Android con KerneX o Termux |

### A · El ejecutable de Windows (sin programar)

1. Descarga la última versión desde [releases](../../releases/latest) y descomprímela donde quieras.
2. Abre el archivo **`.env`** con el Bloc de notas y pon tus claves ([abajo](#las-claves) te explico qué es eso).
3. Ejecuta **`Atlas.exe`**.

Windows te avisará con un **"Windows protegió tu PC"**. Es porque el programa no lleva un
certificado de firma comprado, no porque tenga nada malo. Pulsa *Más información → Ejecutar de
todas formas*. Si tu antivirus se queja por lo mismo, añade la carpeta a las excepciones.

Requisitos: Windows 10 o superior (64 bits) · unos 3 GB de disco · internet · micrófono para hablarle.

### B · Desde el código

**Qué necesitas**

- **Python 3** con `pip` (Atlas se desarrolla con la 3.12) y **Git**.
- **Go**, solo si vas a usar WhatsApp o a generar el conector de tu PC. En Linux, Atlas lo
  instala sola; en Windows lo instalas tú.
- Un micrófono, si quieres hablarle.

**Los pasos**

```bash
# 1. Clona el repositorio
git clone https://github.com/sharith45/atlas-Assistant.git
cd atlas-Assistant

# 2. Instala las dependencias
pip install -r requirements.txt
python -m playwright install chromium

# 3. Crea tu configuración a partir del ejemplo
cp .env.ejemplo .env        # en Windows: copy .env.ejemplo .env

# 4. Abre el .env y pon al menos una clave de modelo y tu USER_NAME

# 5. Arranca
python atlas.py --open-browser
```

Al arrancar, la consola te enseña por dónde entrar: la dirección del panel, el usuario y
dónde se cambia la contraseña.

<p align="center">
  <img src="docs/img/banner_arranque.png" alt="El arranque de Atlas en la consola: el nombre, las direcciones del panel y los datos de acceso" width="620">
</p>

El panel queda en **http://localhost:8000**. Sin `--open-browser` arranca igual, solo que el
navegador lo abres tú. Qué claves hay y para qué sirve cada una está [más abajo](#las-claves).

Cosas que conviene saber:

- **Se instala sola.** Si te saltas el paso 2, Atlas instala lo que le falte al arrancar. Lo
  pesado (el navegador, compilar el motor de WhatsApp) lo hace de fondo, con el panel ya abierto.
- **Si falta la clave, te lo dice** y te señala dónde ponerla: Ajustes → Modelos. Ahí también se pueden pegar.
- **WhatsApp** se vincula en su pestaña, escaneando un QR una sola vez.
- **Sin panel:** `python atlas.py --task "lo que quieras que haga"` ejecuta una sola misión y termina.

### C · En un servidor Linux, 24/7

```bash
bash instalar_linux.sh      # crea .venv, instala dependencias, Chromium y Go, y compila el motor de WhatsApp
cp .env.ejemplo .env        # y rellénalo
.venv/bin/python atlas.py
```

Si el sistema no trae Python: `sudo apt install python3 python3-venv`. El script se puede
lanzar las veces que haga falta sin romper nada.

Antes de exponerla a internet, pon esto en el `.env`:

| Variable | Para qué |
|---|---|
| `ATLAS_WEB_PASSWORD` | **Obligatoria.** Sin contraseña, el panel solo acepta conexiones desde la propia máquina o la red local |
| `ATLAS_WEB_USER` | El usuario del panel (`admin` en el ejemplo) |
| `ATLAS_PUBLIC_URL` | Por dónde se llega a tu Atlas desde fuera. Con `https://`, el túnel con tu PC va cifrado |
| `ZONA_HORARIA_USUARIO` | Tu hora, para que no te dé la del servidor |

Para dejarla corriendo hay tres guiones:

| Guion | Qué hace |
|---|---|
| `./iniciar.sh` | Arranca (o reinicia) Atlas en una sesión de `tmux` llamada `atlas` y levanta el túnel si no estaba activo |
| `./estado.sh` | Sesiones, puertos y la dirección pública del túnel |
| `./detener.sh` | Apagado ordenado. Con `--todo` para también el túnel |

Para ver la consola en vivo: `tmux attach -t atlas` (se sale con Ctrl+B y luego D).

> **Ojo:** estos tres guiones están escritos para la instalación del autor. Dan por hecho que
> el proyecto está en `/home/admin/atlas`, que hay `tmux` y que existe un servicio de systemd
> llamado `atlas-tunnel` con un túnel de Cloudflare. Si tu servidor es distinto, ajusta la ruta
> del principio de cada guion y pon delante el túnel o proxy que prefieras.

**Conectar tu PC.** En el panel, entra en **Dispositivos** y genera el conector. Atlas compila
un ejecutable a tu medida, sellado con la dirección de tu Atlas. Lo abres en tu PC y ya está.
Hay tres tipos: **permanente** (tu PC de siempre, arranca con Windows), **temporal** (un equipo
prestado; caduca solo) y **confinado** (no puede salir de su carpeta de trabajo). Desde el
mismo panel lo revocas al instante.

<p align="center">
  <img src="docs/img/panel_dispositivos.png" alt="Dispositivos: generar el Atlas Sentinel para vincular una PC" width="820">
</p>

### D · En el teléfono (Android)

Atlas es un programa de Linux. En Android corre dentro de una terminal que traiga un Linux
completo. Hay dos opciones:

| Opción | Qué es |
|---|---|
| **[KerneX](https://github.com/Kovax00/KerneX)** | Una terminal con Debian 12 o Kali de verdad, sin root, lista nada más instalar el APK. Trae vista previa de `localhost`, así que el panel de Atlas se abre dentro de la propia app. La hizo [@Kovax00](https://github.com/Kovax00) |
| **[Termux](https://termux.dev)** | La terminal clásica de Android. Atlas necesita un Linux completo, así que antes hay que instalar una distribución: `pkg install proot-distro && proot-distro install debian && proot-distro login debian` |

Dentro del Linux, los pasos son los del camino C:

```bash
apt update && apt install -y git python3 python3-venv
git clone https://github.com/sharith45/atlas-Assistant.git
cd atlas-Assistant
bash instalar_linux.sh
cp .env.ejemplo .env        # y rellénalo
.venv/bin/python atlas.py
```

El panel queda en **http://localhost:8000**, en el navegador del teléfono.

> **Es el camino más nuevo y el menos probado.** En el teléfono no hay escritorio que manejar
> ni conector de PC, y la instalación tarda más que en un ordenador. Si algo falla, cuéntalo en
> un [issue](../../issues).

### Las claves

**¿Qué es una "API" y por qué necesito una "clave"?** Imagina un restaurante. Tú no entras a la
cocina: se lo pides a un **mesero**, él se lo dice al cocinero y te trae el plato listo. Una
**API** es eso: la forma en que un programa le pide algo a otro por internet.

Atlas no "piensa" por sí sola: esa parte la hacen los **proveedores de IA**, empresas que
ofrecen su inteligencia artificial por internet. Atlas hace de mesero entre tú y esas cocinas.
Para saber que quien pide eres **tú**, cada proveedor te da una **clave**: una fila larga de
letras y números, como una contraseña. La sacas tú en su página en un par de minutos.

**Cada persona usa las suyas.** Las claves de los modelos las pones tú y no se comparten con
nadie: se quedan en tu `.env`.

| Variable | Proveedor | Para qué |
|---|---|---|
| `GOOGLE_API_KEY` | Google (Gemini) | La configuración de fábrica pone todos los roles aquí: con esta sola ya arranca todo. También es la que usa para mirar las fotos y los stickers que llegan por WhatsApp |
| `DEEPSEEK_API_KEY` | DeepSeek | Otro proveedor, para los roles que tú elijas |
| `NVIDIA_API_KEY` | NVIDIA NIM | Un catálogo de más de cien modelos para asignar a cada rol |
| `TYPESAFE_API_KEY` | [TypeSafe System One](https://typesafe.ai) | Opcional. Un modelo que no conversa: devuelve decisiones con su probabilidad en milisegundos. Solo para los roles que deciden. Ver [Decide en milisegundos](#decide-en-milisegundos) |
| *(sin clave)* | Proxy propio | Un servidor local que usa las cuentas de Google que vincules desde el panel |
| `BRAVE_API_KEY` | Brave Search | Opcional: suma su buscador a la búsqueda web |

Solo hace falta **un** proveedor de modelos para empezar. Cuál usa cada rol lo decides en
**Ajustes → Modelos**; no va en el `.env`. Cada proveedor tiene sus condiciones y sus precios:
míralos en su página antes de elegir.

En el `.env.ejemplo` están las variables explicadas una a una, con el enlace de dónde se saca cada clave.

---

## Tecnología y agradecimientos

Atlas se apoya en el trabajo de otras personas. Estas son las piezas principales:

| Pieza | De quién | Para qué la usa Atlas |
|---|---|---|
| **[System One (jev)](https://typesafe.ai/blog/introducing-system-one-models-and-jev)** | [TypeSafe AI](https://typesafe.ai) | Las decisiones rápidas: memoria, búsqueda, escritorio y agenda |
| **[agent-desktop](https://github.com/vercel-labs/agent-desktop)** | [Vercel Labs](https://github.com/vercel-labs) | El motor del agente de escritorio: lee el árbol de accesibilidad de Windows y maneja las ventanas sin tocar tu ratón. Gracias a él Atlas controla tu PC desde el servidor |
| **[KerneX](https://github.com/Kovax00/KerneX)** | [@Kovax00](https://github.com/Kovax00) | Linux de verdad en Android, para llevar Atlas en el teléfono |
| **[whatsmeow](https://github.com/tulir/whatsmeow)** | Tulir Asokan | La conexión con WhatsApp del motor en Go |
| **[meowcaller](https://github.com/purpshell/meowcaller)** | Rajeh Taher | La señalización de las llamadas de WhatsApp |
| **[Playwright](https://playwright.dev)** | Microsoft | El navegador que Atlas maneja |
| **[Silero VAD](https://github.com/snakers4/silero-vad)** | Silero | Distinguir una voz de un ruido antes de escuchar |
| **[Model Context Protocol](https://modelcontextprotocol.io)** | Anthropic | Conectar herramientas externas como servidores MCP |
| **[Gravity Bridge](https://github.com/sharith45/gravity-bridge)** | El autor de Atlas | El proxy de modelos, publicado también por separado |

---

## Para quien quiera leer el código o contribuir

Atlas 1.0 es la primera versión pública. Funciona y se usa a diario, pero es joven: habrá
cosas que fallen.

**Por dónde empezar a leer.** `atlas.py` y `core/conversational_loop.py` para el cerebro;
`prompts/` para ver cómo decide cada agente; `modulos/whatsapp/README.md` para WhatsApp y las llamadas.

**Las pruebas se llaman «bancos»** y se lanzan como módulos:

```bash
python -m modulos.whatsapp.pruebas.todos          # todos, uno detrás de otro
python -m modulos.whatsapp.pruebas.canal          # quién manda por el canal con el motor
python -m modulos.whatsapp.pruebas.llamada        # el contestador entero, sin que nadie llame
python -m modulos.whatsapp.pruebas.conversacion   # qué se le manda al modelo en un chat
```

Casi ninguno se conecta a WhatsApp: el motor es de mentira y los datos van a una carpeta
temporal. Una regla de la casa: **un banco en verde no prueba nada por sí solo.** Antes de
creerte uno, míralo en rojo con el fallo metido a mano.

**Si encuentras un error**, abre un [issue](../../issues) contando qué hacías, qué esperabas y
qué pasó. Si sale un mensaje de error, pégalo.

---

## Lo que todavía no hace

Mejor decirlo que descubrirlo:

- **El Calendario y la tarjeta «Próxima reunión» del Inicio son maqueta.** Todavía no tienen datos reales detrás.
- **No hay integración con Gmail ni con Google Calendar.** El correo solo lo puede usar navegando la web.
- **WhatsApp se vincula solo por QR**, no envía reacciones, y no está confirmado que responda en grupos.
- **No resuelve CAPTCHA.** Los detecta y te pide que los resuelvas tú.
- **Un PDF escaneado** lo puede mirar (hasta cinco páginas), pero no editar.
- **El conector Atlas Sentinel solo existe para Windows** de 64 bits.
- **En una llamada, mientras habla no escucha**: no se la puede interrumpir hablándole encima.
- **El micrófono es el de la máquina donde corre Atlas**, no el del navegador desde donde miras el panel.
- **Un solo panel abierto a la vez**: entrar desde otro sitio cierra la sesión anterior.

---

## Privacidad

Tus conversaciones, tus contactos, tu memoria y tu sesión de WhatsApp **se quedan en tu
disco**, en la carpeta del programa — o en tu servidor, si la montas ahí. No hay cuenta que
crear y no hay telemetría.

Lo que sí sale de tu máquina:

- Las peticiones a los modelos de IA, con tus propias claves: el texto, y las imágenes o audios que haya que entender.
- La voz, en los dos sentidos: lo que dices se convierte en texto, y lo que Atlas dice se convierte en audio, en servicios en línea.
- Lo que tú le mandes hacer en internet: buscar, navegar, enviar por WhatsApp.

---

## Quién la hizo

**Sharith Javier Manjarrez Pacheco** — Ingeniero de Sistemas, Colombia.

Especializado en Inteligencia Artificial (machine learning y sistemas de agentes autónomos) y desarrollo backend.

[github.com/sharith45](https://github.com/sharith45) · [![Email](https://img.shields.io/badge/Email-D14836?style=flat-square&logo=gmail&logoColor=white)](mailto:sharithmanjarrezpacheco@gmail.com)

---

## Licencia

Atlas se publica con la licencia [MIT](LICENSE). Puedes usar, copiar, modificar y distribuir el
código, también en proyectos comerciales, siempre que conserves el aviso de copyright.

El motor de llamadas incluye `meowcaller`, con su propia licencia MIT en
`modulos/whatsapp/servidor/meowcaller/LICENSE`.

---

<div align="center">

**ATLAS** — Tu asistente. Tu ordenador. Tu información.

</div>
