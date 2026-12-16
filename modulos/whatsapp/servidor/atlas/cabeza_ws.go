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

// Mensajes guardados sin cabeza conectada, hasta 64. Se conservan `listo` y `qr`:
// el motor puede emitirlos antes de que ATLAS se enganche.
const cuantosEnCola = 64

type CabezaWS struct {
	mu       sync.Mutex
	conn     *websocket.Conn
	cola     []map[string]any
	mensajes chan map[string]any
	cerrada  bool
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
	c.cola = nil
	c.mu.Unlock()

	if vieja != nil {
		aviso("otra cabeza se enganchó; se suelta la anterior")
		_ = vieja.Close(websocket.StatusPolicyViolation, "otra cabeza tomó el canal")
	}
	for _, m := range pendientes {
		c.escribir(m)
	}
	aviso("cabeza enganchada (%d mensaje(s) en espera entregados)", len(pendientes))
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
		}
		c.mu.Unlock()
		return
	}
	c.mu.Unlock()
	c.escribir(m)
}

func (c *CabezaWS) escribir(m map[string]any) {
	c.mu.Lock()
	conn := c.conn
	c.mu.Unlock()
	if conn == nil {
		return
	}
	datos, err := json.Marshal(m)
	if err != nil {
		aviso("no pude serializar para la cabeza: %v", err)
		return
	}
	// Plazo de 5 s para escribir en la cabeza. Es corto a propósito: bloquear
	// aquí congelaría el motor.
	ctx, cancelar := context.WithTimeout(context.Background(), 5*time.Second)
	defer cancelar()
	if err := conn.Write(ctx, websocket.MessageText, datos); err != nil {
		aviso("se cayó el canal al escribir: %v", err)
		c.Soltar(conn)
	}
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
			// Si el canal está lleno, se descarta el mensaje: bloquear pararía la
			// lectura del socket.
			aviso("canal de la cabeza lleno; se tira un mensaje")
		}
	}
}
