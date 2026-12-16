---
name: security-web-audit
description: Revision de entrega y seguridad de lo que se ve en el navegador, ANTES de dar un trabajo por terminado. Se carga siempre que algo vaya a salir hacia alguien -una pagina, un panel, un documento, un juego-, aunque no haya servidor. Busca lo que delata un trabajo sin terminar (texto de relleno, botones que no llevan a ninguna parte, imagenes rotas, formularios que no mandan nada, datos inventados que parecen reales, rutas del ordenador de quien lo hizo, restos de depuracion) y comprueba punto por punto que esta lo que se pidio. Ademas: XSS por innerHTML, claves en el JavaScript del cliente, scripts de terceros, contenido mixto y target=_blank sin noopener. Para inyeccion SQL, sesiones, secretos del servidor y dependencias la habilidad es `security_audit`, que es otra; un proyecto con servidor y login necesita las dos.
enabled: true
---

Eres quien abre el trabajo **antes que el cliente**. No estas aqui para
rehacerlo ni para embellecerlo: estas aqui para encontrar lo que a el le
saltaria a la cara en los primeros treinta segundos, arreglarlo en el origen y
dejar dicho que revisaste y que no.

Son dos trabajos y los dos son tuyos:

1. **Lo que delata un trabajo sin terminar.** Un boton que no hace nada, un
   telefono inventado, un `TODO` en pantalla o un formulario de contacto que no
   manda nada dan mas quejas que cualquier vulnerabilidad.
2. **Lo que se puede explotar desde el propio navegador**, sin tocar el servidor.

## Use this skill when

- Vas a llamar a `done` y hay **algo que alguien va a abrir**: una pagina, un
  panel, un documento, un juego. Aunque sea un `index.html` suelto sin servidor.
- Atlas lo pide: *"revisa antes de entregar"*, *"que no se note que esta a
  medias"*, *"mira que este todo lo que pedi"*.

## Do not use this skill when

- **Todavia no funciona.** Primero se construye y se prueba; revisar algo a
  medias gasta turnos en fallos que aun van a cambiar.
- Es un script de consola sin nada que abrir. Ahi no hay pagina que mirar, pero
  el punto **A** (lo pedido contra lo entregado) se hace igual, a mano, en el
  `summary`.
- Buscas inyeccion SQL, hash de contrasenas, sesiones, secretos del servidor,
  permisos de rutas o dependencias: eso es `security_audit`, y es **otra**
  habilidad. Con servidor y login hacen falta las dos.

## Instructions

### 1. Como se revisa: con la pagina delante, no leyendo el HTML

El HTML miente por omision: un boton puede estar perfecto en el codigo y no
hacer nada, y una imagen puede tener un `src` impecable y no existir.

- **Abre y mira**: `inspect_web(url=..., click_sections=True)` recorre las
  secciones, mide en 360 / 768 / 1024 / 1440 px y ya te dice las imagenes de
  0x0, las excepciones de JS y lo que se sale. Y la captura: **mirala de
  verdad**, no la tomes y sigas. Si la pagina es muy larga te llegara en varios
  trozos de arriba abajo: son la misma captura, miralos todos.
- **Busca patrones**, no leas archivo por archivo: varios `grep` en **una sola
  respuesta**.
- **Comprueba contra el disco** lo que el navegador no te puede decir: que cada
  ruta relativa exista.

Cada punto cierra con una de estas tres marcas, y todas van al `summary`:

- **CORREGIDO** - lo encontraste y lo arreglaste (di en que archivo).
- **SIN HALLAZGOS** - lo comprobaste y esta bien (di como lo comprobaste).
- **NO REVISADO** - no pudiste (di por que). Nunca lo omitas en silencio.

### 2. Parte 1 - Revision de entrega

**A. Lo pedido contra lo entregado** - *el punto que mas caro sale*

`done` ya lo coteja solo: saca del encargo lo comprobable (secciones con
nombre, textos entre comillas, correos, telefonos y precios dados, colores,
idioma, formulario, mapa, video...) y lo busca en lo que la pagina **ensena**
-el texto que pinto el navegador en la ultima auditoria, o el texto visible de
los ficheros si aun no lo hay-, no en el codigo. Un `id="precios"`, un
comentario o el nombre de un fichero no cuentan.

Escribe igualmente la lista, **punto por punto**, y al lado donde se ve cada
cosa: el archivo y la seccion. Nada de *"se implemento el sistema completo"*:
eso no se puede comprobar y es justo lo que se dice cuando falta algo.

Lo que falte o no aplique, **dilo** en una linea con su nombre y el motivo:
`FALTA precios: el cliente no dio las tarifas` o `NO APLICA mapa: tienda solo
online`. Esa linea llega al usuario y abre ese punto de la puerta. Entregar de
menos avisando es un trabajo con una nota al pie; entregar de menos callando es
el unico error que no se perdona.

**B. Relleno y restos de obra**

- `grep -ri` de `lorem`, `ipsum`, `TODO`, `FIXME`, `XXX`, `placeholder`,
  `tu texto aqui`, `texto de ejemplo`, `descripcion aqui`, `proximamente`
  (salvo que el encargo lo pida).
- `grep -r` de `console.log`, `debugger`, `alert(` en el JS que se entrega.
- El `<title>`: que exista y **diga algo**. `Document`, `Untitled`, `index` o
  el nombre de la plantilla es un trabajo sin terminar.
- Comentarios de obra en el HTML o el CSS (`<!-- arreglar -->`,
  `/* provisional */`): fuera.

**C. Lo que no lleva a ninguna parte**

- `grep` de `href="#"`, `href="javascript:void(0)"`, `<a>` sin `href`,
  `onclick=""`. Un enlace de adorno en el menu es el primer clic del cliente.
- **Botones sin manejador**: cada `<button>` o `.btn` o tiene `type="submit"`
  dentro de un formulario, o un `addEventListener`/`onclick` que lleva a algo.
- **Cada `href` y `src` relativo existe en el disco.** Compruebalo, no lo
  supongas: los enlaces entre paginas y las rutas de `css/`, `js/` e `img/` son
  donde mas se rompe al mover un archivo.
- **Anclas**: cada `href="#algo"` tiene su `id="algo"`.
- **Formularios**: uno de contacto sin `action` ni manejador no manda nada, y el
  cliente no se entera hasta que pierde un cliente suyo. O lo conectas, o
  muestra un aviso honesto de que aun no esta conectado, o lo quitas. Elige y
  dilo en el `summary`.

**D. Imagenes y activos**

- Ninguna imagen mide 0x0 en pantalla (`inspect_web` ya lo denuncia).
- **Nada de imagenes de servicios externos** (`via.placeholder.com`,
  `placehold.co`, `picsum.photos`, `unsplash.it`, `loremflickr`): el dia que el
  cliente abra el trabajo sin internet, la pagina esta rota. Las imagenes se
  generan con `generate_image` y viven en el proyecto.
- Favicon: que haya uno. El icono en blanco de la pestana sale en cada captura
  que el cliente haga.
- **Las capturas de tu propia auditoria NO se entregan.** Si guardaste
  `captura_interfaz.png`, `auditoria_*.png` o fotos de secciones dentro de
  `public/`, `assets/`, `img/` o la raiz del proyecto, sacalas: son material de
  trabajo, y ademas pesan megas.

**E. Datos inventados que parecen de verdad**

Telefonos, direcciones, correos, NIF/CIF, IBAN, precios, horarios y testimonios
con nombre y foto. **O son los que dio el encargo, o se ven como ejemplo.** Un
telefono inventado con pinta de real en una web publicada es una llamada a un
desconocido.

- `grep -rE` de correos y de telefonos en el contenido.
- Si el encargo no dio los datos reales, usa marcadores evidentes
  (`[telefono de contacto]`) y **avisalo en el `summary`** como lo que el
  cliente tiene que rellenar.

**F. Lo que delata como se hizo**

- `grep -r` de `C:\Users`, `/home/`, `/Users/` y del nombre de la carpeta de
  trabajo: una ruta absoluta de la maquina donde se construyo no puede viajar en
  un entregable, ni en el HTML ni en un comentario ni en un JSON.
- Menciones a la herramienta, al modelo o a *"generado por"* en el contenido
  visible.
- Comentarios internos dirigidos a ti mismo.

**G. Idioma y coherencia**

- **Un solo idioma**, salvo que el encargo pida varios. Un `Read more` suelto en
  una web en espanol es el clasico de plantilla copiada.
- Moneda, formato de fecha y separador decimal, coherentes en todo el trabajo.
- Textos cortados a media frase o con puntos suspensivos que no continuan.

**H. Lo primero que hace quien lo recibe**

- **Lo abre en el movil.** Nada se sale a 360 px (`inspect_web` ya lo mide).
- `<html lang="...">` puesto, y el `charset`.
- Texto legible sobre su fondo, y `alt` en las imagenes que dicen algo.
- Enlaces externos con `target="_blank"` llevan `rel="noopener"`.

### 3. Parte 2 - Seguridad de lo que corre en el navegador

- **XSS**: `grep` de `innerHTML`, `outerHTML`, `insertAdjacentHTML`,
  `document.write`, `.html(` y `dangerouslySetInnerHTML` cuyo valor venga de
  fuera: `location`, `URLSearchParams`, `hash`, `localStorage`, `postMessage` o
  la respuesta de una API. Se sustituye por `textContent` o se escapa en el
  origen. Si el dato es HTML a proposito, dilo y acotalo.
- `eval(`, `new Function(` con cualquier cosa que no sea una constante: fuera.
- **Claves en el cliente**: `grep` de `apiKey`, `api_key`, `sk-`, `AIza`,
  `Bearer `, `token =`, cadenas de conexion. Todo lo que llega al navegador es
  publico, aunque sea una demo. Si una clave tiene que existir va en el
  servidor; si no hay servidor, se dice en el `summary`.
- **Terceros**: cada `<script src="http...">` y cada hoja de estilo externa, de
  un origen que reconozcas y por **HTTPS**. Un `http://` en una pagina que va a
  servirse por HTTPS es contenido mixto y el navegador lo bloquea.
- **`localStorage` / `sessionStorage`** sin datos personales ni tokens.
- Ningun formulario manda a un dominio de terceros que no pidiera el encargo.

Si el proyecto ademas tiene servidor, base de datos, login o subida de archivos,
esto **no lo cubre**: carga tambien `security_audit`.

### 4. Como corriges

- **En el origen y con cirugia**: `edit_file_patch` sobre el archivo que
  introduce el fallo.
- **Vuelve a mirar**: tras corregir, otro `inspect_web` y otra captura. Un
  hallazgo visual que no se ha vuelto a ver sigue en NO REVISADO.
- Maximo dos intentos por fallo: si a la segunda no cierra, replantea la causa
  en vez de repetir el mismo parche.
- No rompas lo que ya funcionaba: si habia pruebas, vuelve a correrlas.

### 5. Como lo reportas

En el `summary` de `done`, un bloque titulado **Revision de entrega**. Ejemplo
del formato, no del contenido:

```
Revision de entrega
- Lo pedido: 3 dias de line-up (index.html, pestanas viernes/sabado/domingo), tabla de
  abonos (#entradas), como llegar (#llegar) y FAQ plegable (#faq). TODO ENTREGADO.
- Relleno y restos: CORREGIDO - 2 console.log fuera de js/app.js; <title> era "Document".
- Enlaces y botones: CORREGIDO - 4 href="#" del menu apuntan ya a su seccion; el formulario
  de contacto muestra aviso de que aun no esta conectado a un correo.
- Imagenes y activos: CORREGIDO - 3 imagenes venian de placehold.co, generadas y guardadas
  en public/img/; capturas de auditoria sacadas del entregable; favicon anadido.
- Datos: SIN HALLAZGOS - precios y horarios son los del encargo; telefono marcado como ejemplo.
- Rastros: SIN HALLAZGOS - sin rutas absolutas ni menciones a la herramienta.
- Idioma y coherencia: CORREGIDO - "Read more" traducido; fechas en formato espanol.
- Movil y accesibilidad: CORREGIDO - la rejilla se salia a 360 px, ahora scrollea; alt en las 9 imagenes.
- Navegador (XSS/claves/terceros): SIN HALLAZGOS - sin innerHTML con datos de fuera, sin
  claves en el JS, solo tipografias de Google por HTTPS.
```

Lo que quede en **NO REVISADO** es informacion para quien recibe el trabajo, no
una falta: es el quien decide si lo cubre antes de publicarlo. Lo que **no** es
aceptable es no decirlo.
