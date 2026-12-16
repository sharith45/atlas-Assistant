package main

import (
	"bytes"
	"encoding/json"
	"fmt"
	"sort"
	"strings"
	"sync"
	"time"
	"unicode"
)

// Marcador de la ventana del Sentinel. Solo asigna campos bajo el mutex, sin E/S, para no frenar al
// Sentinel; la ventana lee una copia (`foto`).

const (
	maxLineasMarcador = 400 // las del visor; el log completo sigue en el fichero
	maxRecientes      = 6
	maxResumen        = 240
)

type estadoEnlace int

const (
	enlaceArrancando estadoEnlace = iota
	enlaceConectando
	enlaceConectado
	enlaceCaido  // Enlace perdido o sin respuesta; reintento programado.
	enlaceRechazado // Atlas Madre no reconoce el nodo; se reintenta igual
)

type nivelLinea int

const (
	lineaNormal nivelLinea = iota
	lineaOrden
	lineaBien
	lineaAviso
	lineaError
	lineaRed
)

// Orden que Atlas Madre envía al Sentinel.
type ordenConocida struct {
	tipo        string
	descripcion string
	responde    bool // Atlas espera un call_response: cuenta como tarea
	control     bool // es del propio enlace, no trabajo en la PC
}

// Deben ser exactamente los `case` del bucle de escucha de `conectarConMadre`.
// `marcador_test.go` falla si sobra o falta alguno.
var ordenesConocidas = []ordenConocida{
	{"cmd_exec", "Ejecuta un comando de PowerShell en la carpeta de trabajo", true, false},
	{"file_op", "Lee, escribe, lista, crea o borra ficheros", true, false},
	{"mcp_call", "Llama a un servidor MCP instalado en esta PC", true, false},
	{"browser_start", "Abre el navegador de Atlas (Edge o Chrome)", true, false},
	{"browser_stop", "Cierra el navegador de Atlas", true, false},
	{"cdp_open", "Abre una sesión de control del navegador", true, false},
	{"cdp_frame", "Trama de control del navegador (Playwright)", false, false},
	{"cdp_close", "Cierra una sesión de control del navegador", false, false},
	{"oauth_vincular", "Abre Google en el navegador del usuario para vincular una cuenta", true, false},
	{"oauth_resultado", "Atlas confirma si la cuenta de Google quedó vinculada", false, false},
	{"oauth_cancelar", "Cierra la espera de la vinculación con Google", false, false},
	{"aviso", "Mensaje de Atlas para esta PC", false, true},
	{"apodo", "El usuario renombró este equipo", false, true},
	{"ping", "Latido de Atlas Madre", false, true},
	{"pong", "Respuesta a nuestro latido", false, true},
	{"node_expired", "El plazo de este nodo venció", false, true},
	{"kill_node", "Orden de apagado", false, true},
}

func ordenQueResponde(tipo string) bool {
	for _, o := range ordenesConocidas {
		if o.tipo == tipo {
			return o.responde
		}
	}
	return false
}

type tareaMarcador struct {
	id, tipo, resumen string
	inicio, fin       time.Time
	ok                bool
	detalle           string
	llegada           uint64  // desempata si dos llegan en el mismo instante
}

type cuentaOrden struct {
	recibidas int
	exitos    int
	errores   int
	tiempo    time.Duration // suma de lo que tardaron las terminadas
}

type lineaMarcador struct {
	hora  string
	texto string
	nivel nivelLinea
}

type marcadorSentinel struct {
	mu sync.Mutex

	arranque time.Time
	equipo   string
	rutaLog  string

	enlace      estadoEnlace
	direccion   string
	cifrado     bool
	desde       time.Time  // Desde cuándo está conectado o caído; 0 = desde el arranque.
	proximo     time.Time // próximo intento, si está caído
	motivo      string
	sesiones    int // enlaces autenticados desde el arranque
	ultimaSenal time.Time
	pingSalida  time.Time
	latido      time.Duration
	entrada     int64
	salida      int64
	aviso       string
	avisoHora   time.Time

	enCurso     map[string]*tareaMarcador
	recientes   []tareaMarcador
	cuentas     map[string]*cuentaOrden
	total       int
	exitos      int
	errores     int
	ultimoError tareaMarcador

	lineas      []lineaMarcador
	lineasTotal int
	llegadas    uint64
	resto       []byte // trozo de línea sin su \n todavía
}

var marcador = &marcadorSentinel{
	arranque: time.Now(),
	enCurso:  map[string]*tareaMarcador{},
	cuentas:  map[string]*cuentaOrden{},
}

func (m *marcadorSentinel) presentarse(equipo, rutaLog string) {
	m.mu.Lock()
	defer m.mu.Unlock()
	m.equipo, m.rutaLog = equipo, rutaLog
}

func (m *marcadorSentinel) conectando(direccion string) {
	m.mu.Lock()
	defer m.mu.Unlock()
	m.enlace, m.direccion, m.proximo = enlaceConectando, direccion, time.Time{}
}

func (m *marcadorSentinel) conectado(direccion string, cifrado bool) {
	m.mu.Lock()
	defer m.mu.Unlock()
	m.enlace, m.direccion, m.cifrado = enlaceConectado, direccion, cifrado
	m.desde, m.proximo, m.motivo = time.Now(), time.Time{}, ""
	m.sesiones++
	m.pingSalida, m.latido = time.Time{}, 0
}

// Lo llama el bucle de reconexión justo antes de esperar `espera`.
func (m *marcadorSentinel) caido(err error, espera time.Duration, rechazado bool) {
	motivo := ""
	if err != nil {
		motivo = recortar(err.Error(), maxResumen)
	}
	m.mu.Lock()
	defer m.mu.Unlock()
	nuevo := enlaceCaido
	if rechazado {
		nuevo = enlaceRechazado
	}
	if m.enlace == enlaceConectado {
		m.desde = time.Now()
	}
	m.enlace, m.motivo, m.proximo = nuevo, motivo, time.Now().Add(espera)
}

// Registra un mensaje recibido de Atlas Madre, antes de despacharlo.
// Así la tarea queda en curso antes de que salga su respuesta.
func (m *marcadorSentinel) llega(in InboundMessage, bytes int) {
	ahora := time.Now()
	responde := ordenQueResponde(in.Type)
	resumen, aviso := "", ""
	if responde {
		resumen = resumenOrden(in.Type, in.Payload)
	} else if in.Type == "aviso" {
		var a struct {
			Texto string `json:"texto"`
		}
		if json.Unmarshal(in.Payload, &a) == nil {
			aviso = recortar(a.Texto, maxResumen)
		}
	}

	m.mu.Lock()
	defer m.mu.Unlock()
	m.ultimaSenal = ahora
	m.entrada += int64(bytes)
	m.cuenta(in.Type).recibidas++
	switch {
	case in.Type == "pong" && !m.pingSalida.IsZero():
		m.latido, m.pingSalida = ahora.Sub(m.pingSalida), time.Time{}
	case aviso != "":
		m.aviso, m.avisoHora = aviso, ahora
	case responde && in.CallID != "":
		m.llegadas++
		m.enCurso[in.CallID] = &tareaMarcador{id: in.CallID, tipo: in.Type, resumen: resumen, inicio: ahora, llegada: m.llegadas}
	}
}

// Registra un envío a Atlas Madre. Un call_response cierra la tarea por call_id con el `ok` de
// Atlas; si el envío falló, la tarea falla.
func (m *marcadorSentinel) sale(msg OutboundMessage, bytes int, errEnvio error) {
	ahora := time.Now()
	ok, detalle := true, ""
	if msg.Type == "call_response" {
		ok, detalle = resultadoDeRespuesta(msg.Payload)
		if errEnvio != nil {
			ok, detalle = false, "la respuesta no llegó a Atlas: "+recortar(errEnvio.Error(), maxResumen)
		}
	}

	m.mu.Lock()
	defer m.mu.Unlock()
	if errEnvio == nil {
		m.salida += int64(bytes)
	}
	switch msg.Type {
	case "ping":
		if errEnvio == nil {
			m.pingSalida = ahora
		}
	case "call_response":
		t := m.enCurso[msg.CallID]
		if t == nil {
			return
		}
		delete(m.enCurso, msg.CallID)
		t.fin, t.ok, t.detalle = ahora, ok, detalle
		c := m.cuenta(t.tipo)
		c.tiempo += t.fin.Sub(t.inicio)
		m.total++
		if ok {
			m.exitos++
			c.exitos++
		} else {
			m.errores++
			c.errores++
			m.ultimoError = *t
		}
		m.recientes = append(m.recientes, *t)
		if len(m.recientes) > maxRecientes {
			m.recientes = m.recientes[len(m.recientes)-maxRecientes:]
		}
	}
}

// Recibe lo mismo que el log (en su io.MultiWriter).
// Nunca devuelve error, para no cortar los destinos siguientes.
func (m *marcadorSentinel) Write(p []byte) (int, error) {
	n := len(p)
	m.mu.Lock()
	defer m.mu.Unlock()
	if len(m.resto) > 0 {
		p = append(append([]byte(nil), m.resto...), p...)
		m.resto = nil
	}
	for len(p) > 0 {
		i := bytes.IndexByte(p, '\n')
		if i < 0 {
			if len(p) > 4096 {
				p = p[:4096] // una "línea" sin final no crece sin tope
			}
			m.resto = append([]byte(nil), p...)
			break
		}
		if l, vale := lineaDesdeLog(string(p[:i])); vale {
			m.lineas = append(m.lineas, l)
			m.lineasTotal++
			if len(m.lineas) > maxLineasMarcador+maxLineasMarcador/4 {
				m.lineas = append([]lineaMarcador(nil), m.lineas[len(m.lineas)-maxLineasMarcador:]...)
			}
		}
		p = p[i+1:]
	}
	return n, nil
}

func (m *marcadorSentinel) cuenta(tipo string) *cuentaOrden {
	c := m.cuentas[tipo]
	if c == nil {
		c = &cuentaOrden{}
		m.cuentas[tipo] = c
	}
	return c
}

// Copia del marcador que se puede leer sin mutex.
type fotoMarcador struct {
	arranque, desde, proximo time.Time
	ultimaSenal, avisoHora   time.Time
	equipo, rutaLog          string
	enlace                   estadoEnlace
	direccion, motivo, aviso string
	cifrado                  bool
	sesiones                 int
	latido                   time.Duration
	entrada, salida          int64
	enCurso, recientes       []tareaMarcador  // en curso: la más antigua primero; recientes: la más nueva
	cuentas                  map[string]cuentaOrden
	total, exitos, errores   int
	ultimoError              tareaMarcador
	lineas                   []lineaMarcador
	lineasTotal              int
	navegador                string // "" = cerrado; "?" = no se sabe ahora mismo
	sesionesCDP              int
	expira                   time.Time
	apodo                    string // nombre que le puso el usuario al equipo; "" = sin apodo
}

func (m *marcadorSentinel) foto() fotoMarcador {
	m.mu.Lock()
	f := fotoMarcador{
		arranque: m.arranque, desde: m.desde, proximo: m.proximo,
		ultimaSenal: m.ultimaSenal, avisoHora: m.avisoHora,
		equipo: m.equipo, rutaLog: m.rutaLog,
		enlace: m.enlace, direccion: m.direccion, motivo: m.motivo, aviso: m.aviso,
		cifrado: m.cifrado, sesiones: m.sesiones, latido: m.latido,
		entrada: m.entrada, salida: m.salida,
		cuentas: make(map[string]cuentaOrden, len(m.cuentas)),
		total:   m.total, exitos: m.exitos, errores: m.errores, ultimoError: m.ultimoError,
		lineas:      append([]lineaMarcador(nil), m.lineas...),
		lineasTotal: m.lineasTotal,
	}
	for _, t := range m.enCurso {
		f.enCurso = append(f.enCurso, *t)
	}
	for i := len(m.recientes) - 1; i >= 0; i-- {
		f.recientes = append(f.recientes, m.recientes[i])
	}
	for k, c := range m.cuentas {
		f.cuentas[k] = *c
	}
	m.mu.Unlock()

	// Ordena por número de llegada, no por hora: el reloj de Windows tiene grano grueso y dos
	// órdenes pueden empatar.
	sort.Slice(f.enCurso, func(i, j int) bool { return f.enCurso[i].llegada < f.enCurso[j].llegada })
	return f
}

// Junta el marcador con el estado del navegador y del plazo del temporal. Cada pieza se lee con su
// candado, sin esperar: la ventana no se bloquea.
func fotoDelSentinel() fotoMarcador {
	f := marcador.foto()
	f.navegador = estadoNavegadorParaVentana()
	f.sesionesCDP = numeroSesionesCDP()
	f.apodo = apodoDelNodo()
	expiraMu.Lock()
	f.expira = expiraEn
	expiraMu.Unlock()
	return f
}

// Arma la etiqueta «Nodo <tipo> · <apodo> (<equipo>)» de la cabecera.
// Sin apodo queda solo el hostname; con apodo, el hostname va entre paréntesis.
func etiquetaNodo(tipo, apodo, equipo string) string {
	detalle := "Nodo " + tipo
	apodo = strings.TrimSpace(apodo)
	switch {
	case apodo != "" && equipo != "":
		detalle += " · " + apodo + " (" + equipo + ")"
	case apodo != "":
		detalle += " · " + apodo
	case equipo != "":
		detalle += " · " + equipo
	}
	return detalle
}

// Resume la orden en una línea. No incluye el contenido de un `file_op` write,
// que puede ser grande.
func resumenOrden(tipo string, payload json.RawMessage) string {
	var p struct {
		Command  string   `json:"command"`
		Args     []string `json:"args"`
		Action   string   `json:"action"`
		Path     string   `json:"path"`
		Headless bool     `json:"headless"`
		Session  string   `json:"session"`
	}
	json.Unmarshal(payload, &p)
	switch tipo {
	case "cmd_exec":
		return recortar(p.Command, maxResumen)
	case "file_op":
		return recortar(p.Action+" "+p.Path, maxResumen)
	case "mcp_call":
		return recortar(p.Command+" "+strings.Join(p.Args, " "), maxResumen)
	case "browser_start":
		if p.Headless {
			return "sin ventana (headless)"
		}
		return "con ventana"
	case "cdp_open":
		return recortar("sesión "+p.Session, maxResumen)
	case "oauth_vincular":
		// Texto fijo: la orden trae la dirección de Google y el `state`,
		// que no se muestran en la ventana.
		return "vincular una cuenta de Google"
	}
	return ""
}

// Lee el `ok` de un call_response y, si falló, el motivo.
func resultadoDeRespuesta(payload interface{}) (bool, string) {
	datos, _ := payload.(map[string]interface{})
	if datos == nil {
		return true, ""
	}
	ok, hay := datos["ok"].(bool)
	if !hay || ok {
		return true, ""
	}
	if agotado, _ := datos["timed_out"].(bool); agotado {
		return false, "tiempo agotado"
	}
	for _, campo := range []string{"error", "stderr"} {
		if s, _ := datos[campo].(string); strings.TrimSpace(s) != "" {
			return false, recortar(s, maxResumen)
		}
	}
	if codigo, hay := datos["exit_code"].(int); hay {
		return false, fmt.Sprintf("terminó con código %d", codigo)
	}
	return false, "sin detalle"
}

// Deja `s` en una sola línea de como mucho n caracteres.
// Deja de leer al llegar a ese límite, así que sirve para salidas muy grandes.
func recortar(s string, n int) string {
	var b strings.Builder
	escritos, espacio := 0, false
	for _, r := range s {
		if unicode.IsSpace(r) || unicode.IsControl(r) {
			espacio = escritos > 0
			continue
		}
		if escritos >= n {
			b.WriteString("…")
			break
		}
		if espacio {
			b.WriteByte(' ')
			espacio = false
		}
		b.WriteRune(r)
		escritos++
	}
	return b.String()
}

// Separa la hora de una línea con formato log.LstdFlags y quita los emoji, que la ventana no
// dibuja. Las líneas de solo separadores se descartan.
func lineaDesdeLog(s string) (lineaMarcador, bool) {
	s = strings.TrimRight(s, "\r")
	var l lineaMarcador
	if len(s) >= 20 && s[4] == '/' && s[7] == '/' && s[13] == ':' && s[16] == ':' {
		l.hora, s = s[11:19], s[20:]
	}
	s = strings.TrimPrefix(s, "[Sentinel] ")
	l.nivel = nivelDeLinea(s)
	l.texto = sinSimbolos(s)
	if strings.Trim(l.texto, "=") == "" {
		return l, false
	}
	return l, true
}

func nivelDeLinea(s string) nivelLinea {
	switch {
	case strings.ContainsAny(s, "⛔🛑") || strings.Contains(s, "falló"):
		return lineaError
	case strings.ContainsAny(s, "⚠🟡") || strings.HasPrefix(s, "No se pudo") || strings.HasPrefix(s, "Conexión perdida"):
		return lineaAviso
	case strings.Contains(s, "🟢"):
		return lineaBien
	case strings.Contains(s, "▶") && strings.Contains(s, ", exit ") && !strings.Contains(s, ", exit 0,"):
		return lineaAviso // un cmd_exec que terminó con código distinto de 0
	case strings.Contains(s, "▶"):
		return lineaOrden
	case strings.Contains(s, "🌐"):
		return lineaRed
	}
	return lineaNormal
}

func sinSimbolos(s string) string {
	var b strings.Builder
	for _, r := range s {
		switch {
		case r >= 0x1F000,
			r >= 0x2600 && r <= 0x27BF,
			r >= 0x2300 && r <= 0x23FF,
			r >= 0x25A0 && r <= 0x25FF,
			r >= 0xFE00 && r <= 0xFE0F,
			r == 0x200D:
			continue
		}
		b.WriteRune(r)
	}
	return strings.Join(strings.Fields(b.String()), " ")
}
