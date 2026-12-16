package main

// Cabeza de Atlas por WebSocket: el audio va en trozos de 3.840 bytes cada ~120 ms.
// Por POST cada trozo sería un viaje de ida y vuelta extra.

import (
	"context"
	"encoding/json"
	"sync"
	"time"

	"github.com/coder/websocket"
)

// Tope (`cuantosEnCola`) de mensajes guardados mientras no hay cabeza enganchada; lo que no cabe se
// cuenta en `perdidos`. El estado no se encola.
const cuantosEnCola = 256

type CabezaWS struct {
	mu       sync.Mutex
	conn     *websocket.Conn
	cola     []map[string]any
	mensajes chan map[string]any
	cerrada  bool
	// Mensajes perdidos desde el último enganche. Se lee y se pone a cero en `Enganchar` con el
	// cerrojo cogido: fuera habría carrera con `Enviar`.
	perdidos int
}

func NuevaCabezaWS() *CabezaWS {
	return &CabezaWS{mensajes: make(chan map[string]any, 256)}
}

// Solo una cabeza conectada: si ya hay otra, se cierra.
func (c *CabezaWS) Enganchar(conn *websocket.Conn) {
	c.mu.Lock()
	vieja := c.conn
	c.conn = conn
	pendientes := c.cola
	perdidos := c.perdidos
	c.cola, c.perdidos = nil, 0
	c.mu.Unlock()

	if vieja != nil {
		aviso("otra cabeza se enganchó; se suelta la anterior")
		_ = vieja.Close(websocket.StatusPolicyViolation, "otra cabeza tomó el canal")
	}
	// Si una escritura falla, el vaciado para: sin cortar, las siguientes se perderían en silencio,
	// porque la cola ya salió de `c.cola`.
	entregados := 0
	for _, m := range pendientes {
		if !c.escribir(m) {
			break
		}
		entregados++
	}
	perdidos += len(pendientes) - entregados
	aviso("cabeza enganchada (%d mensaje(s) en espera entregados)", entregados)
	if perdidos > 0 {
		aviso("ATENCION: %d mensaje(s) para ATLAS se perdieron mientras no habia "+
			"cabeza (cola llena o canal caido al entregarlos); WhatsApp NO los "+
			"vuelve a mandar", perdidos)
	}
}

// Desengancha solo si la conexión que se cierra es la actual; una conexión
// vieja que muere tarde no debe desenganchar a la nueva.
func (c *CabezaWS) Soltar(conn *websocket.Conn) {
	c.mu.Lock()
	defer c.mu.Unlock()
	if c.conn == conn {
		c.conn = nil
		aviso("cabeza desenganchada")
	}
}

func (c *CabezaWS) Enviar(m map[string]any) {
	c.mu.Lock()
	if c.cerrada {
		c.mu.Unlock()
		return
	}
	if c.conn == nil {
		// Sin conexión no se encolan `oigo`, `listo`, `qr` ni `llamada_en_curso`: el audio caduca.
		// Los estados se envían al enganchar.
		switch t, _ := m["t"].(string); t {
		case "oigo", "listo", "qr", "llamada_en_curso":
			c.mu.Unlock()
			return
		}
		if len(c.cola) < cuantosEnCola {
			c.cola = append(c.cola, m)
		} else {
			// Solo cuenta el mensaje perdido. Este camino corre con `c.mu` cogido y `Enviar` va en
			// el audio de la llamada, así que no escribe nada en consola aquí.
			c.perdidos++
		}
		c.mu.Unlock()
		return
	}
	c.mu.Unlock()
	c.escribir(m)
}

// Devuelve si el canal sigue en pie, no si el mensaje salió: un JSON que no se serializa se pierde
// sin cerrar nada y se avisa aparte.
func (c *CabezaWS) escribir(m map[string]any) bool {
	c.mu.Lock()
	conn := c.conn
	c.mu.Unlock()
	if conn == nil {
		return false
	}
	datos, err := json.Marshal(m)
	if err != nil {
		aviso("no pude serializar para la cabeza: %v", err)
		return true
	}
	// Plazo de 5 s para escribir en la cabeza. Es corto a propósito: bloquear
	// aquí congelaría el motor.
	ctx, cancelar := context.WithTimeout(context.Background(), 5*time.Second)
	defer cancelar()
	if err := conn.Write(ctx, websocket.MessageText, datos); err != nil {
		aviso("se cayó el canal al escribir: %v", err)
		c.Soltar(conn)
		return false
	}
	return true
}

func (c *CabezaWS) Canal() <-chan map[string]any { return c.mensajes }

func (c *CabezaWS) Viva() bool {
	c.mu.Lock()
	defer c.mu.Unlock()
	return !c.cerrada && c.conn != nil
}

func (c *CabezaWS) Parar() {
	c.mu.Lock()
	if c.cerrada {
		c.mu.Unlock()
		return
	}
	c.cerrada = true
	conn := c.conn
	c.conn = nil
	c.mu.Unlock()
	if conn != nil {
		_ = conn.Close(websocket.StatusNormalClosure, "el motor se cierra")
	}
}

func (c *CabezaWS) Leer(ctx context.Context, conn *websocket.Conn) {
	defer c.Soltar(conn)
	for {
		tipo, datos, err := conn.Read(ctx)
		if err != nil {
			// Distingue un cierre normal de un mensaje que supera el límite de lectura.
			aviso("[cabeza_ws] canal de la cabeza cerrado o error de lectura: %v", err)
			return
		}
		if tipo != websocket.MessageText {
			continue
		}
		var m map[string]any
		if err := json.Unmarshal(datos, &m); err != nil {
			aviso("[cabeza_ws] la cabeza mandó algo que no es JSON: %v", err)
			continue
		}
		select {
		case c.mensajes <- m:
		default:
			// Cola llena: se tira sin bloquear el socket. Con `id` se acusa `ok:false` (si no,
			// Python la da por salida). Tras `Atender` no: duplicaría.
			if id, hay := m["id"]; hay {
				go c.Enviar(map[string]any{
					"type": "cmd_result", "id": id, "ok": false,
					"error": "canal de la cabeza lleno; la orden no se ejecutó",
				})
			}
			aviso("canal de la cabeza lleno; se tira un mensaje")
		}
	}
}
