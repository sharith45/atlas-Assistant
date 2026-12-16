# WhatsApp para Atlas

Atlas lee y contesta WhatsApp, **y contesta el teléfono**. El chat del usuario
consigo mismo ("Tú") es su canal de mando; los chats de sus contactos y las
llamadas de voz los atiende ella sola.

Todo lo necesario está en esta carpeta: el código, la sesión y la libreta de
conversaciones. Se copia entera y va todo; se borra y no queda ningún resto
suelto en el resto del proyecto.

---

## Cómo está montado

```
                     WhatsApp (servidores)
                              |
    +-----------------------------------------------------+
    |  servidor/  ·  UN binario de Go, en su terminal      |
    |                                                     |
    |   atlas/       chats, agenda, sesión, QR (whatsmeow) |
    |   meowcaller/  la voz de las llamadas (SRTP + MLow)  |
    +-----------------------------------------------------+
                              |  WebSocket, un JSON por evento
                         puente_go.py
                              |
                          router.py  ····· reparte cada evento
        +----------+----------+----------+-----------+-----------+
    almacen.py  agenda.py  agente.py  avisos.py  llamadas.py  perdidas.py
    (libreta)  (quién es)  (qué dice)  (susurro)     (el teléfono)
```

**Dos vocabularios sobre el mismo canal.** `{"type": ...}` son los chats;
`{"t": ...}` son las llamadas. Es el mismo WebSocket y el mismo proceso.

**Por qué Go y no Python:** no hay implementación Python del protocolo
multi-dispositivo comparable a whatsmeow, y la VoIP de WhatsApp (SRTP con el
códec MLow) no existe fuera de meowcaller. Antes esto era un `bridge.js` de
Node con Baileys; el port se hizo entero y Node ya no interviene.

**Un solo binario, y el modo se pide.** Hubo dos ejecutables idénticos de 36 MB
cuya única diferencia era el nombre. Ahora es una bandera:

El paquete es `./whatsapp`. `./atlas` es el nombre viejo y la carpeta sigue ahí, pero
**está obsoleta**: no entiende `-personal` y sube los ficheros por el camino antiguo.
Arrancar ese levanta el motor de ayer y todo *parece* ir bien.

```bash
go run ./whatsapp -servidor     # el módulo, en su terminal (lo normal)
go run ./whatsapp -empotrado    # por tubería, cuando lo lanza Atlas
```

---

## Cómo se arranca

Dos terminales. **El módulo primero**, siempre:

```bash
cd "modulos/whatsapp/servidor" && go run ./whatsapp -servidor
```

```bash
python atlas.py
```

Atlas se engancha a la URL de `ATLAS_WHATSAPP_URL` (`.env`). Si el módulo no
está escuchando, Atlas lo dice y sigue funcionando sin WhatsApp.

La primera vez sale un QR en la pestaña de WhatsApp de Atlas. **La sesión
escaneada se queda**: no hay que volver a escanear en cada arranque.

---

## Los archivos

| Archivo | Su único trabajo |
|---|---|
| `servidor/atlas/` | Hablar el protocolo de WhatsApp. No decide nada. |
| `servidor/meowcaller/` | La pila de VoIP. Copia local a propósito: ver `LEEME-ATLAS.md`. |
| `puente_go.py` | El WebSocket: mandar órdenes, recibir eventos. |
| `motor_llamadas.py` | Encontrar, arrancar y vigilar ese proceso. |
| `router.py` | Repartir: cada evento a quien le toca. |
| `almacen.py` | La libreta en disco: contactos, chats y mensajes. |
| `agenda.py` | Resolver personas: "dile a Juandi" -> un chat concreto. |
| `agente.py` | Decidir qué contestarle a un contacto. |
| `avisos.py` | Lo único que cruza al asistente principal. |
| `llamadas.py` | Qué dice Atlas por teléfono, turno a turno. |
| `llamadas_nucleo.py` | El ciclo de una llamada: descolgar, oír, hablar, colgar. |
| `llamadas_voz.py` | Texto a audio para la línea. |
| `notas_de_voz.py` | Las notas de voz: si una respuesta sale hablada (`decidir`), trocearla, sintetizarla y enviarla. |
| `perdidas.py` | Detectar las perdidas, devolverlas y dejar recado. |
| `medios.py` | Notas de voz, stickers e imágenes a texto. |
| `depuracion.py` | La caja negra: qué se dijo en cada chat y en cada llamada. |
| `rutas.py` | Dónde vive cada cosa. |
| `pruebas/` | Los bancos. Ninguno se conecta a WhatsApp. |
| `revisar.py` | Qué se le manda EXACTAMENTE a cada modelo, sin conectarse. |

---

## Los bancos

```bash
python -m modulos.whatsapp.pruebas.todos      # todos
python -m modulos.whatsapp.pruebas.canal      # uno solo
```

Ninguno se conecta a WhatsApp: el motor es de mentira y la libreta se hace en
una carpeta temporal. Las dos excepciones (`qr_desde_go` y `servidor_motor`)
levantan el módulo de verdad -- reusan el que ya esté corriendo, y si no hay
ninguno compilan uno de usar y tirar. **Nunca dos sobre el mismo `meow.db`.**

**Un banco en verde no prueba nada por sí solo.** Antes de creerse uno hay que
verlo en ROJO con el bug metido a mano; si no baja, no está midiendo lo que
dice. Ya pasó tres veces.

---

## La libreta local

WhatsApp Web no le pregunta al servidor "¿qué tengo sin leer?" cada vez que
abres la pestaña. Recibe la foto completa **una** vez, al escanear el QR, la
guarda en una base local, y a partir de ahí la mantiene al día aplicando el
chorro de eventos que le llega. La lista de chats que ves es esa base local,
no una consulta.

`almacen.py` es exactamente eso, con las mismas tres tablas:

```
datos/almacen/
├── contactos.json     quién es quién (nombre de agenda, pushname, jid/lid)
├── chats.json         el índice: último mensaje, sin leer, atendido
└── chats/<id>.json    los últimos 15 mensajes de cada conversación
```

Se midió contra una sesión real por qué no puede ser de otra forma: **al
reconectar, WhatsApp no manda la lista de chats, ni los nombres, ni los
contadores de sin leer**. Todo eso viaja una sola vez, en el sync del
emparejamiento. Preguntarle después no funciona — hay que haberlo guardado.

De ahí sale la consecuencia importante: **una conversación que Atlas nunca
presenció no está en su libreta**, y por lo tanto no puede detectarla como
pendiente. Se arregla volviendo a vincular una vez, o dejando que el chat
entre solo la próxima vez que esa persona escriba.

**Solo caben 15 mensajes por chat.** Lo que tenga que sobrevivir a eso va en
`chats.json`, no en el historial.

---

## Cómo se comporta con un contacto

Atlas contesta sola los chats normales, y lo hace en el orden en que lo haría
una persona: **abre y lee -> se ven los puntitos de "escribiendo…" mientras
redacta -> manda**. Los puntitos se refrescan solos (WhatsApp los caduca a los
diez segundos) y se apagan pase lo que pase, incluso si el modelo falla.

- **Los mensajes se agrupan.** La gente escribe *"oye"*, *"estás?"*, *"es que
  necesito algo"* — tres globos, un solo pensamiento. Se espera unos segundos
  y se contesta **una vez a todo**, no una por globo.
- **Siempre se contesta algo.** Aunque el mensaje sea una tontería, aunque la
  respuesta la tenga que dar el usuario: *"ahora no está, dime qué necesitas
  y se lo paso"* ya es una respuesta. El silencio no lo es.
- **Lo que no se puede leer se dice.** Un PDF, un video, una ubicación, una
  encuesta: llegan como una etiqueta de qué son, para que Atlas pueda
  contestar en vez de ignorar a esa persona.
- **Si el envío falla, se reintenta** (tres intentos en ~25 s) y solo se
  anota en la libreta lo que de verdad salió. **Un acuse que no llega no
  significa que el mensaje no saliera**: eso mandaba el mismo mensaje dos
  veces, y por eso hay tres respuestas y no dos (salió / no salió / salió sin
  confirmar).
- **Hasta 24 horas atrás** contesta por su cuenta. Más viejo que eso se le
  reporta al usuario y lo decide él.
- **Decide ella si lo escribe o lo dice.** Lo que dice sale como **notas de
  voz con la voz de Atlas** -- la misma de las llamadas -- troceado en notas de
  menos de un minuto. Ver abajo.

---

## Escribir o decirlo: lo decide Atlas

Hay respuestas que se oyen mejor de lo que se leen. Cuáles son lo decide
**Atlas en cada una**, no el largo del texto (hasta el 29/11/2026 mandaba el
largo: todo lo que pasara de ~25 segundos salía hablado). Ella solo escribe el
mensaje y le pone la **etiqueta**: `"etiqueta": "voz"` o `"whatsapp"`. El
sistema hace el resto: lo trocea, sintetiza cada tramo con su voz y los manda
como notas de voz seguidas, o lo manda escrito (`notas_de_voz.decidir`).

Vale para los dos lados: las respuestas a un contacto (`agente.py`) y las del
canal admin, o sea las que Atlas te contesta a ti (`conversational_loop.py`).
**Sin etiqueta, escrito.** No hay interruptor guardado: hasta el 30/11/2026
hubo un `modo_voz` (`siempre`, `nunca` o `auto`) que mandaba cuando una
respuesta no traía etiqueta, y se quitó en el parche 157. Si le pides *"solo
texto"* o *"háblame con audios"*, lo lleva ella en la conversación. En
`datos/configuracion.json` queda:

| Clave | Para qué |
|---|---|
| `avisar_llamadas` | `true` o `false`: si te avisa por tu chat "Tú" de que te están llamando. La cambia Atlas cuando se lo pides. Ese aviso va siempre escrito. |

**Qué NO se manda hablando.** Un bloque de código dicho en voz alta no se
puede copiar y una tabla dicha en voz alta no es una tabla: esos salen
escritos aunque midan diez pantallas. Los **enlaces** son el caso intermedio y
se resuelven distinto -- el texto se dice y los enlaces van detrás en un
mensaje corto, para que no se pierdan.

**Si algo falla, el texto sale igual.** La voz es la FORMA del envío, no el
envío. Que Microsoft esté caído no puede dejar a nadie sin respuesta.

**Sin ffmpeg.** WhatsApp quiere Opus dentro de Ogg para pintar la burbuja con
el play; Edge TTS entrega mp3. La conversión la hace `soundfile`, que ya
estaba para las llamadas. Se escribe a la **frecuencia nativa** (24 kHz, que
Opus admite): escribir esas mismas muestras diciendo que son 48 kHz no
remuestrea nada, las reproduce al doble de velocidad.

**Cuánto tarda en decirse un texto no se puede estimar bien**, y eso está
medido: entre 10,2 y 19,9 caracteres por segundo según la puntuación (cada
punto es una pausa, y un `2015` se dice *"dos mil quince"*). Por eso los
tramos se cortan con el ritmo más lento: con el rápido, una nota de "55
segundos" salía de 105.

---

## El teléfono

Atlas descuelga, saluda, conversa y cuelga. **No hay un prompt de llamadas**:
sale del mismo chat de ese contacto, con una nota de que se está hablando en
voz en vez de por escrito.

- **Se le puede susurrar durante la llamada**, con el mismo comando que en el
  chat. No es otra lógica: es la misma, con el turno metido en vivo.
- **Sabe si el otro se puso en mute.** No lo deduce del volumen -- lo manda
  WhatsApp por la señalización (`mute_v2`). Es la diferencia entre "se quedó
  callado" y "no puede contestarme", y el nivel de audio ya ha mentido antes.
  Se apunta en la conversación y **no la hace hablar**: quien se silencia dos
  segundos para toser no necesita que le pregunten nada.
- **Las perdidas se devuelven.** Con frenos, porque suena un teléfono ajeno:
  se mira la edad, hay un tope por arranque, no se llama dos veces seguidas a
  la misma persona, y si nadie contesta se deja el recado por escrito.
- **Una oferta reentregada al conectar no es una llamada viva.** WhatsApp
  repite al arrancar las llamadas que ya pasaron; descolgarlas dejaba a Atlas
  hablándole a nadie.
- **Cada llamada queda grabada en `datos/depuracion/`**, turno a turno. Es lo
  que permite comparar una llamada que salió bien con una que no.

---

## La frontera con el asistente principal

Son dos mundos, y la separación es deliberada:

- **El canal admin** (el chat "Tú") **es** la conversación de siempre de
  Atlas. Entra por la misma cola que el chat de escritorio y comparte su
  memoria, su Córtex y su historial.
- **Cada contacto** es un compartimento aislado: su propia llamada al modelo,
  con solo los últimos mensajes de ese chat. WhatsApp ya es la memoria de esa
  conversación.

Lo que pasa en un chat de contacto **no** entra en la memoria del asistente
principal. Se probó al revés — las notas de los contactos se inyectaban en
`memory.compact_history` — y el resultado fue que Atlas mezclaba en medio de
una conversación de trabajo cosas que le había dicho otra persona por otro
lado. Aquello se quitó.

Lo único que cruza es un susurro corto cuando algo lo amerita
(`agente.resumen_pendientes()`): unos nombres y qué necesita cada uno. Como
una asistente que asoma la cabeza y dice *"te llama Gabriel, dice que es
urgente"* — no le entrega la transcripción de la llamada.

Y **todo lo que le llega a una persona lo redacta el modelo**, sin
excepciones: la respuesta a un contacto, el aviso al usuario, el saludo al
descolgar. No hay ni una frase fija que salga de acá.

---

## Los datos

```
datos/                          <- del MÓDULO: conversaciones de personas
├── almacen/     la libreta
├── medios/      notas de voz y stickers mientras se pasan a texto
└── depuracion/  qué se dijo en cada chat y en cada llamada

servidor/datos/                 <- del MOTOR: nada legible por una persona
├── meow.db      la sesión de whatsmeow (claves, LID<->teléfono, contactos)
├── motor.log    el registro completo
└── qr.txt       el último QR, si hay uno pendiente
```

**La sesión es `meow.db`, y solo eso.** Borrarla es desvincular. Con Node eran
dos vinculaciones distintas (una de chats, otra de llamadas); desde el port es
una sola. El botón **Desvincular número** de la pestaña hace un
`POST /desvincular`: cierra sesión en WhatsApp, borra los medios y aparta la
base — y si el módulo no contesta, lo dice en vez de fingir que se hizo.

**Los medios los baja el motor pero son del módulo**, y por eso van a
`datos/medios/`: quien los pasa a texto y los borra es `medios.py`. Estuvieron
en `servidor/datos/medios` y el barrido de huérfanos, que mira
`rutas.medios_dir()`, no encontraba nada nunca: diecinueve notas de voz y fotos
de contactos llevaban días ahí cuando se miró.

Todo `datos/` está en `.gitignore`: son datos de la persona que usa Atlas.

---

## Configuración

Ninguna variable es obligatoria salvo la de la voz. Todas viven en el `.env`.

| Variable | Para qué |
|---|---|
| `ATLAS_WHATSAPP_URL` | Dónde escucha el módulo. Por defecto `http://127.0.0.1:8790`. |
| `ATLAS_WHATSAPP_DEBUG=1` | Traza completa. En Go se pone **en la terminal del módulo**, que no lee el `.env`. |
| `ATLAS_WHATSAPP_ESCUCHA` | Si Atlas atiende sola los chats de contactos. |
| `ATLAS_WHATSAPP_VISION_MODEL` | Qué modelo mira imágenes y stickers. |
| `GOOGLE_API_KEY` | Sin ella no hay descripción de imágenes. Las notas de voz que ENTRAN van por otro lado. |

Las notas de voz que Atlas manda:

| Variable | Para qué |
|---|---|
| `WA_VOZ_NOTAS=0` | Las apaga: todo vuelve a salir escrito. |
| `WA_VOZ_TRAMO_SEG` | Cuánto dura como mucho cada nota (55). |
| `WA_VOZ_TRAMOS` | Tope de notas por respuesta; pasado eso sale escrito (8). |
| `MIWA_VOZ` · `MIWA_TONO` · `MIWA_VELOCIDAD` | Fijan APARTE la voz de WhatsApp (notas y llamadas) y pisan la de Ajustes → Voz. Sin ellas vale la de Ajustes (`ATLAS_VOZ_*`) y, sin nada, la de fábrica: Atlas tiene una voz, no una por canal (`configuracion.voz_de_ahora`). Con `MIWA_VELOCIDAD` puesta, cambiar la velocidad en el panel no llega aquí. |

Las llamadas:

| Variable | Para qué |
|---|---|
| `ATLAS_LLAMADA_RESPIRO` | Segundos de silencio antes del saludo, para no atropellar al que descuelga. |
| `ATLAS_LLAMADA_SILENCIO` | Cuánto silencio cierra una frase del otro. |
| `ATLAS_DEVOLVER_PERDIDAS=0` | Apaga la devolución de perdidas; se siguen anotando. |
| `ATLAS_PERDIDA_EDAD_MAX` | Más vieja que esto no se devuelve (por defecto 1 h). |
| `ATLAS_PERDIDA_TOPE` | Cuántas se devuelven como mucho por arranque (3). |
| `ATLAS_PERDIDA_ESPERA` | Cuánto se espera antes de devolverla (60 s). |
| `ATLAS_PERDIDA_ESPERA_ENTRE` | Cuánto tarda en volver a llamarse a la misma persona. |

La voz — no son del módulo, pero se usan acá: es el mismo oído del micrófono
de Atlas (`core/oido.py`).

| Variable | Para qué |
|---|---|
| `VOZ_ATLAS` | La clave del reconocimiento. Sin ella no se oye nada: ni notas de voz, ni llamadas, ni el micrófono. |
| `ATLAS_VOZ_MODELO` | Cuál reconocedor atiende. Por defecto `phone_call`, entrenado con audio de línea y códecs comprimidos — justo lo que son las notas de voz y las llamadas. |
| `ATLAS_IDIOMA_VOZ` | Variedad regional. Por defecto `es-CO`. |
| `ATLAS_VOZ_OBJETIVO`, `ATLAS_VOZ_GANANCIA_MAX`, `ATLAS_VOZ_PISO` | El volumen automático. Subir de más recorta la voz alta y Atlas deja de entender. |
| `ATLAS_VOZ_DEBUG=1` | La traza frase a frase (`[voz->texto] oigo: "..."`). |

El modelo con el que Atlas contesta a los contactos es el rol
`whatsapp_contacts`, en **Ajustes -> Modelos y Proveedores**.

---

## Cuidado con esto

**Nunca dos clientes sobre la misma sesión.** Si queda un módulo huérfano y se
arranca otro, WhatsApp ve dos clientes con las mismas credenciales y la sesión
se corrompe — los "Bad MAC" del `motor.log` salen de ahí. Un solo
`go run ./whatsapp -servidor` a la vez.

**Un `@lid` no se traduce preguntando.** El servidor devuelve vacío. El
teléfono solo llega por el QR, por el sobre del mensaje y por los grupos; lo
que hay guardado está en la tabla `whatsmeow_lid_map` de `meow.db`.

**El chat propio nunca recibe recados.** Si un nombre resuelve al chat "Tú",
Atlas estaría hablándose a sí misma y lo que sigue es un bucle sin fondo. Se
comprueba por los dos identificadores y por el número pelado, porque WhatsApp
entrega el mismo chat como `1234@lid` y como `1234:31@lid`.

**Los nombres se comparan por palabras, no por trozos.** Buscar "asi"
encontraba a "J-**asi**-vis" y Atlas le escribía a la persona equivocada, que
es el peor error posible acá.

**Un binario compilado viejo miente.** Si hay un `servidor.exe` de ayer, Atlas
puede arrancarlo y correr código de ayer sin decir nada. Con `go run` no pasa.
