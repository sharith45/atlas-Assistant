package main

import (
	"bufio"
	"encoding/json"
	"errors"
	"fmt"
	"io"
	"os"
	"os/exec"
	"path/filepath"
	"strings"
	"sync"
)

var errCerrada = errors.New("cerrada")

// Cabeza decide qué se dice: CabezaPython (suelto) lanza `cerebro/servicio.py`;
// CabezaTuberia (empotrado) usa ATLAS por stdin.
type Cabeza interface {
	Enviar(m map[string]any)
	Canal() <-chan map[string]any
	Viva() bool
	Parar()
}

// Cabeza de Python: oye, piensa y habla. Go pone la capa de medios.
// Lanzar con `python -u`: sin él, la salida se pierde si el proceso muere.
type CabezaPython struct {
	cmd      *exec.Cmd
	entrada  io.WriteCloser
	mensajes chan map[string]any
	mu       sync.Mutex
	viva     bool
}

func LanzarCabeza(raizProyecto, raizAtlas, python string) (*CabezaPython, error) {
	guion := filepath.Join(raizProyecto, "cerebro", "servicio.py")
	if _, err := os.Stat(guion); err != nil {
		return nil, fmt.Errorf("no encuentro la cabeza en %s", guion)
	}

	cmd := exec.Command(python, "-u", guion)
	cmd.Dir = raizProyecto
	cmd.Env = append(os.Environ(),
		"ATLAS_RAIZ="+raizAtlas,
		// En Windows la consola usa cp1252: sin forzar UTF-8, las tildes hacen
		// fallar Python con UnicodeEncodeError.
		"PYTHONIOENCODING=utf-8",
		"PYTHONUTF8=1",
	)

	entrada, err := cmd.StdinPipe()
	if err != nil {
		return nil, err
	}
	salida, err := cmd.StdoutPipe()
	if err != nil {
		return nil, err
	}
	errores, err := cmd.StderrPipe()
	if err != nil {
		return nil, err
	}
	if err := cmd.Start(); err != nil {
		return nil, fmt.Errorf("no se pudo lanzar %s: %w", python, err)
	}

	c := &CabezaPython{cmd: cmd, entrada: entrada, mensajes: make(chan map[string]any, 64), viva: true}

	go func() {
		lector := bufio.NewScanner(salida)
		lector.Buffer(make([]byte, 0, 1<<20), 8<<20) // el PCM en base64 es largo
		for lector.Scan() {
			linea := strings.TrimSpace(lector.Text())
			if linea == "" {
				continue
			}
			if !strings.HasPrefix(linea, "{") {
				// Una línea que no es JSON en el canal es un print suelto. Se muestra en
				// vez de descartarla, para no perder la pista de los fallos.
				fmt.Printf("    [cabeza dice algo raro] %.160s\n", linea)
				continue
			}
			var m map[string]any
			if err := json.Unmarshal([]byte(linea), &m); err != nil {
				fmt.Printf("    [cabeza ilegible] %v\n", err)
				continue
			}
			c.mensajes <- m
		}
		c.mu.Lock()
		c.viva = false
		c.mu.Unlock()
		close(c.mensajes)
	}()

	// Los logs de Python van al mismo registro que los de Go, para ordenar
	// los sucesos por tiempo.
	go func() {
		lector := bufio.NewScanner(errores)
		lector.Buffer(make([]byte, 0, 64<<10), 1<<20)
		for lector.Scan() {
			if l := strings.TrimRight(lector.Text(), " \t"); l != "" {
				fmt.Printf("    [py] %s\n", l)
			}
		}
	}()

	return c, nil
}

func (c *CabezaPython) Enviar(m map[string]any) {
	c.mu.Lock()
	viva := c.viva
	c.mu.Unlock()
	if !viva {
		return
	}
	b, err := json.Marshal(m)
	if err != nil {
		return
	}
	if _, err := c.entrada.Write(append(b, '\n')); err != nil {
		c.mu.Lock()
		c.viva = false
		c.mu.Unlock()
	}
}

func (c *CabezaPython) Viva() bool {
	c.mu.Lock()
	defer c.mu.Unlock()
	return c.viva
}

func (c *CabezaPython) Parar() {
	_ = c.entrada.Close()
	if c.cmd.Process != nil {
		_ = c.cmd.Process.Kill()
	}
}

func (c *CabezaPython) Canal() <-chan map[string]any { return c.mensajes }
