---
name: game-pygame
description: Construir juegos con Pygame. Cubre la herencia obligatoria de sprites, el bucle de juego con delta time, colisiones por grupos, carga de recursos y, sobre todo, cómo ejecutar y verificar un juego SIN pantalla, que es la única forma de que el Agente OS pueda probar lo que construye. Se carga en cuanto la misión menciona un juego, `pygame`, sprites, niveles, jugador, enemigos o física 2D.
enabled: true
---

Estás construyendo un juego. Eso cambia dos cosas respecto a cualquier otro
encargo: el código tiene una estructura que Pygame da por supuesta y que si te
saltas se te cae más adelante, y el resultado no se comprueba abriendo una
página, porque aquí no hay página. Se comprueba ejecutando el juego sin
pantalla y leyendo lo que dice.

## Use this skill when

- La misión pide **un juego**, un prototipo jugable, un nivel, un menú de
  juego, o cualquier cosa con jugador, enemigos, plataformas o puntuación.
- Aparece **`pygame`** en el objetivo, en el plan o en una dependencia.
- Vas a escribir **sprites, física 2D, detección de colisiones o un bucle de
  fotogramas**.
- Te encuentras un juego ya empezado y tienes que ampliarlo o arreglarlo.

No la cargues para una GUI de escritorio normal ni para una aplicación web:
para eso están las habilidades de frontend y de diseño.

---

## 1. Herencia obligatoria en sprites

**Todas** las entidades (`Player`, `Enemy`, `Platform`, `Coin`, `Particle`,
`Obstacle`) DEBEN heredar de `pygame.sprite.Sprite`. Está prohibido crear
clases de entidad sin esa herencia, y está prohibido reimplementar vectores 2D
propios (`class Vector2`) existiendo `pygame.math.Vector2`.

Toda entidad debe incluir `super().__init__()` como primera línea, `self.image`,
`self.rect = self.image.get_rect(...)`, y usar `pygame.sprite.Group()` para
`update()` y `draw()`.

No es una preferencia de estilo. Sin `Sprite` no tienes grupos, y sin grupos no
tienes ni dibujado por lotes ni las funciones de colisión que trae la
biblioteca, así que acabas escribiendo a mano lo que ya estaba resuelto y
además peor.

<example>
# ❌ INCORRECTO (clase plana sin Sprite):
class Player:
    def __init__(self, x, y):
        self.x, self.y = x, y

# ✅ CORRECTO (obligatorio en Atlas):
import pygame

class Player(pygame.sprite.Sprite):
    def __init__(self, x: int, y: int):
        super().__init__()
        self.image = pygame.Surface((40, 60))
        self.image.fill((220, 50, 50))
        self.rect = self.image.get_rect(topleft=(x, y))
        self.pos = pygame.math.Vector2(x, y)
        self.vel = pygame.math.Vector2(0, 0)
</example>

Verifica además que todo atributo (`self.speed`, `self.health`, `self.rect`) y
todo método (`take_damage()`, `update()`, `reset()`) que referencies esté
realmente implementado en su clase. Un atributo que solo existe en tu cabeza
revienta en el primer fotograma, y el primer fotograma no lo vas a ver.

---

## 2. El bucle, con delta time

Un bucle sin `dt` va a velocidad distinta en cada máquina: lo pruebas aquí, se
mueve bien, y en el equipo del usuario el jugador sale disparado. Fija los
fotogramas con `Clock.tick()` y multiplica **todo** movimiento por el tiempo
transcurrido.

<example>
reloj = pygame.time.Clock()
corriendo = True
while corriendo:
    dt = reloj.tick(60) / 1000.0          # segundos, no milisegundos
    for evento in pygame.event.get():
        if evento.type == pygame.QUIT:
            corriendo = False
    todos.update(dt)                       # las velocidades van en px/segundo
    pantalla.fill(FONDO)
    todos.draw(pantalla)
    pygame.display.flip()
pygame.quit()
</example>

`pygame.event.get()` se llama **una vez por fotograma y en un solo sitio**. Si
lo llamas en dos lugares, cada uno se come los eventos del otro y acabas con
teclas que no responden la mitad de las veces.

---

## 3. Colisiones

Usa lo que trae la biblioteca antes de escribir geometría a mano:
`pygame.sprite.spritecollide`, `groupcollide`, `collide_rect`, `collide_mask`.
Para colisiones finas por forma, `collide_mask` con `pygame.mask.from_surface`.

Resuelve los ejes **por separado**, primero horizontal y luego vertical. Si
mueves en diagonal y corriges de una vez, el personaje se queda pegado a las
paredes o las atraviesa en las esquinas. Es el fallo más común de un
plataformas y no se ve hasta que alguien juega.

---

## 4. Recursos

- Llama a `convert()` o `convert_alpha()` sobre cada imagen cargada. Sin eso
  cada dibujado reconvierte el formato y el juego va a tirones sin motivo
  aparente.
- Las rutas se construyen desde la carpeta del propio fichero, nunca relativas
  al directorio de trabajo:
  `os.path.join(os.path.dirname(os.path.abspath(__file__)), "assets", "x.png")`.
  Con rutas relativas el juego funciona cuando lo lanzas tú y falla cuando lo
  lanza el usuario desde otro sitio.
- Si un recurso puede faltar, genera un sustituto con `pygame.Surface` en vez
  de dejar que reviente. Un cuadrado de color es un juego que arranca; una
  excepción no es nada.

---

## 5. Cómo lo verificas SIN pantalla

Esto es lo que separa esta habilidad de un tutorial. Tú no tienes monitor: el
juego tiene que poder ejecutarse en modo ciego, hacer unos cuantos fotogramas y
salir solo con código 0. Si no puedes hacer eso, no puedes verificar nada y no
tienes derecho a llamar a `done`.

**Deja siempre una forma de arrancar sin ventana y con salida automática.**

<example>
# Al final del fichero principal:
if __name__ == "__main__":
    import sys
    # Modo de comprobación: sin ventana, unos fotogramas y fuera.
    # Es lo que permite verificar el juego en un equipo sin pantalla.
    if "--prueba" in sys.argv:
        import os
        os.environ["SDL_VIDEODRIVER"] = "dummy"
        os.environ["SDL_AUDIODRIVER"] = "dummy"
        main(fotogramas_maximos=120)
    else:
        main()
</example>

Y `main()` acepta ese tope: cuando `fotogramas_maximos` está puesto, el bucle
lleva la cuenta y sale limpiamente al llegar.

Después lo ejecutas de verdad:

```
python juego.py --prueba
```

Lo que buscas en esa ejecución:

- **Código de salida 0.** Cualquier otra cosa es un fallo, aunque no imprima nada.
- **Ni una traza de excepción** en la salida.
- Que **termine solo**. Si se queda colgado, tu tope de fotogramas no funciona,
  y un proceso colgado bloquea la misión entera.

Ese arranque limpio es la evidencia de ejecución del juego. Sin él, en el
resumen va `SIN VERIFICAR` y lo estás diciendo en voz alta.

**Además, si el juego dibuja algo que merezca verse**, guarda un fotograma a
disco durante la prueba con `pygame.image.save(pantalla, "captura.png")` y
míralo. Es la única forma de saber si lo que pintaste está donde creías: un
juego puede ejecutarse perfectamente y estar dibujando todo fuera de la
pantalla.

---

## 6. Estética

Al diseñar el aspecto, elige una paleta armónica en HSL acorde al juego: oscura
solo si el juego lo pide, evitando rojos y azules primarios puros. Tipografías
legibles, bordes redondeados en la interfaz, animación fluida a 60 fotogramas y
una escala que se adapte al tamaño de la ventana. Un prototipo plano gris se ve
como un ejercicio; el mismo juego con una paleta trabajada se ve como un
producto.

---

## Antes de llamar a `done`

- Todas las entidades heredan de `pygame.sprite.Sprite`.
- No hay ninguna clase `Vector2` propia.
- El movimiento va multiplicado por `dt`.
- `pygame.event.get()` se llama en un solo sitio.
- `python juego.py --prueba` termina solo, con código 0 y sin trazas.
- Miraste una captura del juego y lo que sale es lo que esperabas.
- Todo atributo y método referenciado existe de verdad en su clase.
