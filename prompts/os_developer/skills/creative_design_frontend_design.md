---
name: frontend-design
description: Elige y ejecuta el aspecto de una interfaz web. Trae catalogo cerrado de paletas con hex (claras por defecto), parejas tipograficas de Google Fonts, direcciones de estilo y los antipatrones que delatan una pagina hecha por IA. Usala al maquetar o redisenar cualquier landing, portal, panel o componente: es la unica habilidad que decide tono, color y tipografia.
enabled: true
---

# Identidad visual: eleccion, no instinto

El prompt base dice **que** entregar (pagina completa, responsive, con imagenes reales, verificada con captura) y no fija ningun color ni ninguna fuente. **Como se ve** se decide aqui, y se elige del catalogo de abajo.

## 1. Claro por defecto. Es regla, no gusto

**El fondo es CLARO** salvo que el encargo pida oscuro con sus palabras, o que el dominio lo justifique: cine, audio, astronomia, seguridad, terminal o IDE, videojuego. Si te vas a oscuro, **escribe en una linea por que** antes de tocar el CSS; sin esa linea, claro.

Aun yendo a oscuro quedan **prohibidos los tres clises**: halo radial de fondo, resplandor cromatico de desplazamiento cero (`box-shadow`/`text-shadow` de color sin offset) y cian o verde neon sobre casi negro.

## 2. Como se elige

1. Nombra el encargo en una frase: sector, publico y registro (sobrio / calido / tecnico / festivo / editorial).
2. Elige del catalogo **una paleta**, **una pareja tipografica** y **una direccion de estilo** que respondan a esa frase.
3. Justificalo en una linea: *"Juridico + publico corporativo + registro sobrio -> paleta Juridico, EB Garamond + Lato, suizo."*
4. **Mira el workspace**: si el proyecto anterior uso esa paleta o esa pareja, cambia. Nunca dos seguidos iguales.
5. El hero se genera **antes** del CSS (seccion 6): la paleta se afina contra la imagen, no al reves.

> Honestidad: aqui no hay sorteo. Que no se repita depende de que cumplas los pasos 3 y 4, no de un mecanismo.

**Si te dan un diseno de referencia** (captura, foto, PDF o una web que imitar), ese diseno manda sobre el catalogo, como los colores de una marca:

1. Miralo: `take_web_screenshot(url=...)` para una web, o con `url="file:///<ruta absoluta>"` para una imagen; un PDF, con `abrir_documento`.
2. Saca su paleta en hex y llevala a las seis columnas de la seccion 3 (primario, secundario, CTA, fondo, texto, borde). La exacta, con un script:
   ```python
   from PIL import Image
   q = Image.open("referencia.png").convert("RGB").quantize(colors=8); pal = q.getpalette()
   print(["#%02X%02X%02X" % tuple(pal[i * 3:i * 3 + 3]) for _, i in sorted(q.getcolors(), reverse=True)])
   ```
3. Tipografia: la pareja de la seccion 4 que mas se le parezca (serifa, palo seco, condensada, redondeada). Si la referencia usa una prohibida, la mas cercana del catalogo, salvo que pidan copiarla tal cual.
4. Disposicion: rejilla, anchos, espaciados, radios, sombras y el motivo que repite. Su marca de agua o logo de fondo va en un `body::before` fijo (`position: fixed; inset: 0; pointer-events: none; opacity: .06`), con el texto girado o el logo como `background-image`.
5. Captura tu pagina al ancho de la referencia y comparalas lado a lado antes de darla por buena.

## 3. Paletas (hex exactos)

Columnas: **Primario | Secundario | CTA | Fondo | Texto | Borde**.

| Registro | Prim. | Sec. | CTA | Fondo | Texto | Borde |
|---|---|---|---|---|---|---|
| SaaS / producto | `#2563EB` | `#3B82F6` | `#F97316` | `#F8FAFC` | `#1E293B` | `#E2E8F0` |
| Lujo sobrio | `#1C1917` | `#44403C` | `#CA8A04` | `#FAFAF9` | `#0C0A09` | `#D6D3D1` |
| B2B / servicios | `#0F172A` | `#334155` | `#0369A1` | `#F8FAFC` | `#020617` | `#E2E8F0` |
| Salud / clinica | `#0891B2` | `#22D3EE` | `#059669` | `#ECFEFF` | `#164E63` | `#A5F3FC` |
| Educativo | `#4F46E5` | `#818CF8` | `#F97316` | `#EEF2FF` | `#1E1B4B` | `#C7D2FE` |
| Agencia creativa | `#EC4899` | `#F472B6` | `#06B6D4` | `#FDF2F8` | `#831843` | `#FBCFE8` |
| Portafolio / autor | `#18181B` | `#3F3F46` | `#2563EB` | `#FAFAFA` | `#09090B` | `#E4E4E7` |
| Social / comunidad | `#2563EB` | `#60A5FA` | `#F43F5E` | `#F8FAFC` | `#1E293B` | `#DBEAFE` |
| Bienestar / spa | `#10B981` | `#34D399` | `#8B5CF6` | `#ECFDF5` | `#064E3B` | `#A7F3D0` |
| Restauracion | `#DC2626` | `#F87171` | `#CA8A04` | `#FEF2F2` | `#450A0A` | `#FECACA` |
| Deporte / gimnasio | `#DC2626` | `#F87171` | `#16A34A` | `#FEF2F2` | `#1F2937` | `#FECACA` |
| Inmobiliaria | `#0F766E` | `#14B8A6` | `#0369A1` | `#F0FDFA` | `#134E4A` | `#99F6E4` |
| Hotel / hosteleria | `#1E3A8A` | `#3B82F6` | `#CA8A04` | `#F8FAFC` | `#1E40AF` | `#BFDBFE` |
| Boda / evento | `#7C3AED` | `#A78BFA` | `#F97316` | `#FAF5FF` | `#4C1D95` | `#DDD6FE` |
| Juridico | `#1E3A8A` | `#1E40AF` | `#B45309` | `#F8FAFC` | `#0F172A` | `#CBD5E1` |
| Formacion online | `#0D9488` | `#2DD4BF` | `#EA580C` | `#F0FDFA` | `#134E4A` | `#5EEAD4` |
| Biotecnologia | `#0EA5E9` | `#0284C7` | `#10B981` | `#F8FAFC` | `#0F172A` | `#E2E8F0` |
| Arquitectura | `#171717` | `#404040` | `#D4AF37` | `#FFFFFF` | `#171717` | `#E5E5E5` |
| Salud / longevidad | `#FF4D4D` | `#4D94FF` | `#00E676` | `#F5F5F7` | `#1C1C1E` | `#E5E5EA` |
| Medioambiente | `#2E8B57` | `#87CEEB` | `#FFD700` | `#F0FFF4` | `#1A3320` | `#C6E6C6` |

**Solo con dominio justificado:** Terminal/seguridad `#00FF41 #0D0D0D #00FF41 #000000 #E0E0E0 #1F1F1F` · IDE `#3B82F6 #1E293B #2563EB #0F172A #F1F5F9 #334155` · Astronomia `#FFFFFF #94A3B8 #3B82F6 #0B0B10 #F8FAFC #1E293B` · Videojuego `#7C3AED #A78BFA #F43F5E #0F0F23 #E2E8F0 #4C1D95`.

No inventes paletas fuera de aqui. Si el usuario da sus colores de marca, mandan los suyos.

**El CTA es relleno de boton, no texto de color sobre el fondo.** Medido: trece de
los veinte no llegan a 4,5:1 contra su fondo claro (`#FFD700` 1,4:1 · `#00E676`
1,5:1 · `#D4AF37` 2,1:1). Va como fondo del boton con texto blanco o casi negro
encima, y ese par si se comprueba.

## 4. Tipografia

**Prohibidas siempre**: Inter, Roboto, Arial, Geist, Plus Jakarta Sans, Space Grotesk, Outfit y las fuentes del sistema como principal. Titular y texto nunca la misma familia.

El import se arma pegando la columna `family=` dentro de esta plantilla, tal cual:

`@import url('https://fonts.googleapis.com/css2?family=XXXX&display=swap');`

| Registro | Titular + Texto | `family=` |
|---|---|---|
| Editorial clasico | Cormorant Garamond + Libre Baskerville | `Cormorant+Garamond:wght@400;500;600;700&family=Libre+Baskerville:wght@400;700` |
| Infantil / ludico | Fredoka + Nunito | `Fredoka:wght@400;500;600;700&family=Nunito:wght@300;400;500;600;700` |
| Impacto / cartel | Bebas Neue + Source Sans 3 | `Bebas+Neue&family=Source+Sans+3:wght@300;400;500;600;700` |
| Bienestar | Lora + Raleway | `Lora:wght@400;500;600;700&family=Raleway:wght@300;400;500;600;700` |
| Tecnico / dev | JetBrains Mono + IBM Plex Sans | `IBM+Plex+Sans:wght@300;400;500;600;700&family=JetBrains+Mono:wght@400;500;600;700` |
| Retro / vintage | Abril Fatface + Merriweather | `Abril+Fatface&family=Merriweather:wght@300;400;700` |
| Lujo / moda | Cormorant + Montserrat | `Cormorant:wght@400;500;600;700&family=Montserrat:wght@300;400;500;600;700` |
| Vanguardia | Syne + Manrope | `Manrope:wght@300;400;500;600;700&family=Syne:wght@400;500;600;700` |
| Juridico / formal | EB Garamond + Lato | `EB+Garamond:wght@400;500;600;700&family=Lato:wght@300;400;700` |
| Inmobiliaria / lujo | Cinzel + Josefin Sans | `Cinzel:wght@400;500;600;700&family=Josefin+Sans:wght@300;400;500;600;700` |
| Gastronomia | Playfair Display SC + Karla | `Karla:wght@300;400;500;600;700&family=Playfair+Display+SC:wght@400;700` |
| Art deco | Poiret One + Didact Gothic | `Didact+Gothic&family=Poiret+One` |
| Revista | Libre Bodoni + Public Sans | `Libre+Bodoni:wght@400;500;600;700&family=Public+Sans:wght@300;400;500;600;700` |
| Artesanal / indie | Amatic SC + Cabin | `Amatic+SC:wght@400;700&family=Cabin:wght@400;500;600;700` |
| Academico | Crimson Pro + Atkinson Hyperlegible | `Atkinson+Hyperlegible:wght@400;700&family=Crimson+Pro:wght@400;500;600;700` |
| Deporte | Barlow Condensed + Barlow | `Barlow+Condensed:wght@400;500;600;700&family=Barlow:wght@300;400;500;600;700` |
| Lujo minimal | Bodoni Moda + Jost | `Bodoni+Moda:wght@400;500;600;700&family=Jost:wght@300;400;500;600;700` |
| Neobrutalista | Lexend Mega + Public Sans | `Lexend+Mega:wght@100..900&family=Public+Sans:wght@100..900` |

El `@import` va al principio del CSS, antes de cualquier regla, y siempre con familia de respaldo (`serif`, `sans-serif`, `monospace`) por si Google Fonts no responde.

## 5. Direccion de estilo (elige UNA)

Suizo / minimal · Suizo moderno · Minimalismo exagerado (tipografia enorme, mucho blanco) · Neobrutalismo (bordes negros gruesos, sombras duras, cero degradados) · Memphis · Bento (rejilla modular asimetrica) · Organico / biofilico · Claymorfismo · Papel / e-ink · Flat · Tipografia cinetica · Maximalismo / collage · Parallax narrativo · Capas dimensionales.

Comprometete con una. Mezclar tres es lo que produce la pagina sin caracter.

## 6. Imagenes: lo primero, no lo ultimo

**Minimo 3 por landing** (hero, seccion, apoyo) con `generate_image(prompt=..., target="public/img/...")`.

1. **El hero antes del CSS.** Generalo, mira el resultado y ajusta la paleta a la imagen.
2. Plantilla del prompt: `<sujeto concreto>, <estilo visual>, paleta <hex primario y acento>, <mood>, iluminacion <tipo>, composicion <encuadre>. Sin texto, sin palabras, sin letras, sin interfaz, sin botones, sin logotipos, sin marcas de agua.` Esa cola final separa un activo real de una maqueta con texto falso.
3. Las demas con `image_base_path` apuntando al hero: comparten luz, material y paleta.
4. Todo `<img>` con `alt` descriptivo, `width`/`height` y `loading="lazy"` fuera del primer pantallazo.

## 7. Antipatrones que delatan una pagina hecha por IA

Derivado de los detectores de **Impeccable** (github.com/pbakaus/impeccable, Apache-2.0, Copyright 2025 Paul Bakaus), traducido y resumido.

**Tipografia** — fuente sobreexpuesta (Inter, Roboto, Fraunces, Geist, Plus Jakarta Sans, Space Grotesk) · jerarquia plana (menos de 1,25x entre pasos) · texto con degradado · hero en serif cursiva gigante · texto funcional bajo 11px · interlineado bajo 1,3 (usa 1,5-1,7) · linea de mas de 80 caracteres (`max-width: 65ch`-`75ch`).

**Color** — degradados morado/violeta y cian sobre oscuro · crema/beige por reflejo · resplandor de color con desplazamiento cero · halo radial de fondo · foco radial translucido tras el hero · gris sobre color (usa un tono mas oscuro del propio fondo) · contraste bajo WCAG AA (4,5:1 normal, 3:1 grande).

**Forma y espacio** — pestana lateral de color grueso junto a una tarjeta (*el delator mas reconocible*) · borde de acento sobre esquina redondeada · icono en cuadradito redondeado encima del titulo (*la tarjeta de funcion que saca todo generador*) · tarjetas dentro de tarjetas · el mismo espaciado en todas partes · padding apretado (minimo 12-16px) · borde fino y sombra ancha difusa a la vez · rejilla decorativa de lineas finas · rayas de `repeating-gradient` · texto pegado al borde del viewport (minimo 24px) · contenido que desborda su contenedor.

**Movimiento** — rebote o elastico (usa `ease-out-quart/quint/expo`) · punto parpadeante sin datos vivos detras · cursor de escritura de adorno · marquesina automatica · transformar la imagen al pasar el raton · animar `width`/`height`/`padding`/`margin` (usa `transform` y `opacity`) · contenido en `opacity: 0` que nunca se revela.

**Imagenes** — ilustracion SVG de formas primitivas donde tocaba imagen real · `<img>` con `src` vacio o de marcador · foto enterrada bajo un lavado casi opaco · `clip-path` de muchos vertices imitando un borde roto.

**Copy** — etiqueta diminuta en mayusculas sobre el titulo (*kicker*, prohibida) · pildora de hero · titular de frase entera a tamano display comiendose el pantallazo · numeritos de seccion · palabreria de marketing ("impulsa", "potencia", "de proxima generacion", "de clase mundial") · cadencia de aforismo ("No es X. Es Y.") repetida · raya larga saturando el texto (8 o mas, ~1 cada 500 caracteres): usa comas, dos puntos, puntos o parentesis.

## 8. Antes de darla por buena

- **Anchos: 360, 768, 1024 y 1440 px.** Sin scroll horizontal en ninguno.
- Menu movil oculto por defecto, nunca superpuesto al header de escritorio.
- Contenido real en todas las secciones: ni `lorem ipsum`, ni tarjetas vacias, ni enlaces a `#`.
- Foco de teclado visible en enlaces, botones y campos.
- **Captura con `take_web_screenshot` y mirala.** Una pagina no esta terminada porque el servidor responda 200.
