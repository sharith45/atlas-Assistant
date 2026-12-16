package main

import (
	"bufio"
	"encoding/json"
	"fmt"
	"os"
	"strings"
	"sync"
)

// Cabeza empotrada: ATLAS por stdin/stdout, con el vocabulario de `llamadas_nucleo`.
// No abre la puerta del audio: es de la Atendedora; dos se pisan.
type CabezaTuberia struct {
	mensajes chan map[string]any
	mu       sync.Mutex
}

func NuevaCabezaTuberia() *CabezaTuberia {
	c := &CabezaTuberia{mensajes: make(chan map[string]any, 64)}
	go func() {
		lector := bufio.NewScanner(os.Stdin)
		lector.Buffer(make([]byte, 0, 1<<20), 8<<20) // el PCM en base64 es largo
		for lector.Scan() {
			linea := strings.TrimSpace(lector.Text())
			if linea == "" || !strings.HasPrefix(linea, "{") {
				continue
			}
			var m map[string]any
			if err := json.Unmarshal([]byte(linea), &m); err != nil {
				continue
			}
			c.mensajes <- m
		}
		close(c.mensajes)
	}()
	return c
}

// Escribe una línea de JSON en stdout, que es solo protocolo: lo legible va por stderr.
func (c *CabezaTuberia) Enviar(m map[string]any) {
	b, err := json.Marshal(m)
	if err != nil {
		return
	}
	c.mu.Lock()
	_, _ = os.Stdout.Write(append(b, '\n'))
	c.mu.Unlock()
}

func (c *CabezaTuberia) Canal() <-chan map[string]any { return c.mensajes }
func (c *CabezaTuberia) Viva() bool                   { return true }
func (c *CabezaTuberia) Parar()                       {}

// Escribe una línea de log en stderr, fuera del protocolo de stdout.
func aviso(formato string, args ...any) {
	fmt.Fprintf(os.Stderr, "  [motor] "+formato+"\n", args...)
}
