# ATLAS Wiki System Rules

Este archivo contiene la especificación de comportamiento y reglas de formato para que ATLAS mantenga de forma autónoma y autodidacta esta Bóveda de Conocimiento (Wiki).

## Estructura de Carpetas

- `raw/`: Contiene archivos de texto, documentación cruda o código inyectado por el usuario o por ATLAS. Son de solo lectura (inmutables).
- `wiki/`: Contiene las notas compiladas de forma limpia por ATLAS.
- `index.md`: Punto de entrada raíz. Contiene la lista temática de conceptos con enlaces a las notas en `wiki/`.

## Reglas de Edición para ATLAS (Mantenimiento del Wiki)

1. **Nombres de Archivos:** Las notas dentro de `wiki/` deben nombrarse usando minúsculas y guiones bajos (ej: `servidores_web_python.md`, `stack_tecnologico.md`). No usar espacios ni caracteres especiales.
2. **Enlaces Cruzados (Wiki-links):** Toda nota creada o editada debe vincularse de forma bidireccional usando el formato de doble corchete de Obsidian:
   - Ejemplo: `[[wiki/servidores_web_python|Servidores Web en Python]]` o simplemente `[[wiki/stack_tecnologico]]`.
   - Se debe enlazar a conceptos relacionados en la bóveda para formar un grafo interconectado de conocimiento.
3. **Consolidación vs Duplicidad:** Si un nuevo tema en `raw/` expande un concepto que ya existe en `wiki/`, no se crea una nota nueva: se amplía la existente devolviendo **solo lo nuevo** para ella (`anadir_a_notas`), y el sistema lo añade sin reescribir lo que ya dice.
4. **Formato de Notas en `wiki/`:**
   - Cada nota debe tener un título principal `# Título`.
   - Debe iniciar con metadatos de frontmatter (tags, fecha de última edición, etc.).
   - Debe finalizar con una sección de **Enlaces Relacionados** que apunte a otras notas vinculadas del Wiki.
5. **Índice (`index.md`, lo escribe el sistema):**
   - Cada nota nueva de `wiki/` lleva su enlace en `index.md` bajo la categoría correcta (una de las que ya existen si encaja): se devuelve la categoría y el enlace (`indice`) y el sistema añade la línea.
   - El índice no se reescribe nunca: el sistema solo añade, así que todas las categorías y todos los enlaces que ya tiene se conservan.
6. **Sesiones de Chat (las escribe el sistema):**
   - La conversación de cada día la guarda el sistema, turno a turno, en una única nota llamada `wiki/chat_session_YYYY_MM_DD.md` (por ejemplo, `wiki/chat_session_2026_07_20.md`): no se copia en ninguna otra parte ni se crean otras notas de sesión (como `chat_session_YYYY_MM_DD_HHMMSS.md`).
   - A esa nota solo se le añaden enlaces (por ejemplo, a la nota de una persona nueva).
   - Sus turnos tienen esta estructura, para leerla:
     ### Turno N
     **USER**: [Mensaje del usuario]
     **ATLAS**: [Respuesta de ATLAS]

7. **Las personas de la vida del usuario tienen su propia nota:**
   - Cuando en una conversación aparezca alguien que importa —familia, pareja, amistades, socios, compañeros de trabajo, un médico, quien sea—, además de la nota del día se debe crear o **actualizar** una nota propia de esa persona: `wiki/persona_<nombre>.md`.
   - Esta regla **no es una excepción a la regla 6**: la conversación completa sigue yendo a la nota diaria. Lo que se guarda aquí es lo que hay que recordar de esa persona, extraído de lo que se habló.
   - **Por qué existe esta regla:** sin ella todo lo personal acaba enterrado dentro de un `chat_session_2026_08_13.md` entre encargos técnicos, y no hay forma de recuperarlo cuando hace falta. Una semana después nadie encuentra que a la hermana la operaban el martes.
   - Qué va en la nota: quién es respecto al usuario, lo que se ha ido contando de ella, y lo que quedó pendiente de saber. Cada entrada con su fecha, para que se note qué es reciente y qué es de hace meses.
   - Las notas de persona se enlazan con la nota del día en que salió el tema y entre ellas cuando la relación exista (`[[wiki/persona_ana]]` y `[[wiki/persona_luis]]` si son hermanos).
   - **Solo lo que el usuario contó**, tal y como lo contó. Nada de deducir, interpretar ni diagnosticar a nadie, ni al usuario ni a terceros. Si alguien se mencionó de pasada y no se dijo nada de él, no hay nota que crear.


