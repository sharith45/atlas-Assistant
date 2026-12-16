package main

import (
	"context"
	"crypto/rand"
	"crypto/subtle"
	"encoding/hex"
	"encoding/json"
	"errors"
	"fmt"
	"html"
	"io"
	"log"
	"net"
	"net/http"
	"net/url"
	"os"
	"os/exec"
	"path/filepath"
	"runtime"
	"strconv"
	"strings"
	"sync"
	"syscall"
	"time"

	"github.com/coder/websocket"
)

// Tramas CDP de Playwright por el túnel, escritas tal cual en el WebSocket local. Si el túnel cae,
// mueren las sesiones, no el navegador.

const (
	// Chrome/Edge escriben DevToolsActivePort dentro del perfil cuando el puerto
	// ya escucha. Con el perfil recién creado tardan varios segundos.
	ficheroPuertoDevTools = "DevToolsActivePort"
	sondeoPuertoDevTools  = 150 * time.Millisecond
	esperaPuertoDevTools  = 20 * time.Second

	// Debe quedar por debajo de ws_max_size de uvicorn (32 MiB): si no, cae el túnel entero. Una
	// captura pesa 1–5 MB en base64.
	limiteLecturaCDP = 24 << 20
	plazoDialCDP     = 20 * time.Second
	// Menor que `silencioMaximo` (30 s): tramaCDP escribe dentro del bucle de lectura; si se
	// atasca, `ultimaLectura` deja de refrescarse.
	plazoEscrituraCDP = 10 * time.Second
	plazoSondaCDP     = 1500 * time.Millisecond

	// Tras matar el árbol del navegador se espera a que Wait() vuelva, para que
	// el `ok` de browser_stop signifique que el proceso ya no existe.
	esperaMuerteNavegador = 5 * time.Second
)

var (
	navMu     sync.Mutex
	navCmd    *exec.Cmd // proceso del navegador; nil si no hay
	navPort   int
	navWSPath string
	navExe    string
	navNombre string        // "chrome" | "msedge" | "chromium"
	navMuerto chan struct{} // se cierra cuando Wait() del proceso vuelve

	sesiones   = map[string]*sesionCDP{}
	sesionesMu sync.Mutex

	// Playwright puede seguir mandando tramas unos instantes después de que la
	// sesión se cerró; se avisa una vez por sesión y no una por trama.
	ultimaSesionIgnorada string
)

// Conexión al WebSocket del navegador. Muere con el túnel que la abrió (su `sender`): nunca se
// reutiliza con otro (cerrarTodasLasSesionesCDP).
type sesionCDP struct {
	id      string
	conn    *websocket.Conn
	ctx     context.Context
	cancel  context.CancelFunc
	writeMu sync.Mutex
	sender  func(OutboundMessage) error
}

// Localizar el navegador

type candidatoNavegador struct {
	ruta   string // ruta absoluta; vacía si es un nombre de PATH
	enPath string // ejecutable a buscar en PATH; vacío si es ruta fija
	nombre string // "chrome" | "msedge" | "chromium"
}

// Candidatos en orden: Edge y luego Chrome, con rutas fijas antes que nombres
// de PATH. Los nombres de PATH del final cubren Linux.
func candidatosNavegador() []candidatoNavegador {
	c := []candidatoNavegador{
		{ruta: `C:\Program Files\Microsoft\Edge\Application\msedge.exe`, nombre: "msedge"},
		{ruta: `C:\Program Files (x86)\Microsoft\Edge\Application\msedge.exe`, nombre: "msedge"},
	}
	local := os.Getenv("LOCALAPPDATA")
	if local != "" {
		c = append(c, candidatoNavegador{ruta: filepath.Join(local, "Microsoft", "Edge", "Application", "msedge.exe"), nombre: "msedge"})
	}
	c = append(c,
		candidatoNavegador{ruta: `C:\Program Files\Google\Chrome\Application\chrome.exe`, nombre: "chrome"},
		candidatoNavegador{ruta: `C:\Program Files (x86)\Google\Chrome\Application\chrome.exe`, nombre: "chrome"},
	)
	if local != "" {
		c = append(c, candidatoNavegador{ruta: filepath.Join(local, "Google", "Chrome", "Application", "chrome.exe"), nombre: "chrome"})
	}
	return append(c,
		candidatoNavegador{enPath: "msedge", nombre: "msedge"},
		candidatoNavegador{enPath: "chrome", nombre: "chrome"},
		candidatoNavegador{enPath: "google-chrome", nombre: "chrome"},
		candidatoNavegador{enPath: "chromium", nombre: "chromium"},
		candidatoNavegador{enPath: "chromium-browser", nombre: "chromium"},
		candidatoNavegador{enPath: "microsoft-edge", nombre: "msedge"},
	)
}

// Recorre los candidatos en orden con las funciones de comprobación que recibe;
// los tests inyectan rutas falsas.
func localizarNavegadorEn(cands []candidatoNavegador, existe func(string) bool, enPath func(string) (string, error)) (ruta, nombre string) {
	for _, c := range cands {
		if c.enPath != "" {
			if p, err := enPath(c.enPath); err == nil && p != "" {
				return p, c.nombre
			}
			continue
		}
		if c.ruta != "" && existe(c.ruta) {
			return c.ruta, c.nombre
		}
	}
	return "", ""
}

func localizarNavegador() (ruta, nombre string) {
	return localizarNavegadorEn(candidatosNavegador(), esFichero, exec.LookPath)
}

func esFichero(p string) bool {
	info, err := os.Stat(p)
	return err == nil && !info.IsDir()
}

func etiquetaNavegador(nombre string) string {
	switch nombre {
	case "msedge":
		return "Edge"
	case "chrome":
		return "Chrome"
	case "chromium":
		return "Chromium"
	}
	return nombre
}

// Arranque

// Puerto 0 (el navegador publica el suyo en DevToolsActivePort) y perfil propio: no pisa el del
// usuario ni choca con su Chrome abierto.
func argumentosNavegador(perfil string, headless bool) []string {
	args := []string{
		"--remote-debugging-port=0",
		"--user-data-dir=" + perfil,
		"--no-first-run",
		"--no-default-browser-check",
		"--disable-blink-features=AutomationControlled",
		"--autoplay-policy=no-user-gesture-required",
		"--hide-crash-restore-bubble",
		"--window-size=1440,900",
		"--window-position=0,0",
		"--start-maximized",
		"--new-window",
	}
	if headless {
		args = append(args, "--headless=new")
	}
	return append(args, "about:blank")
}

// Primera línea: puerto; segunda: ruta /devtools/browser/<uuid>.
// Un fichero a medio escribir devuelve error; el sondeo lo vuelve a leer.
func parsearDevToolsActivePort(contenido string) (puerto int, ruta string, err error) {
	var lineas []string
	for _, l := range strings.Split(strings.ReplaceAll(contenido, "\r\n", "\n"), "\n") {
		if l = strings.TrimSpace(l); l != "" {
			lineas = append(lineas, l)
		}
	}
	if len(lineas) < 2 {
		return 0, "", errors.New("DevToolsActivePort incompleto")
	}
	puerto, err = strconv.Atoi(lineas[0])
	if err != nil || puerto <= 0 || puerto > 65535 {
		return 0, "", fmt.Errorf("puerto inválido en DevToolsActivePort: %q", lineas[0])
	}
	if !strings.HasPrefix(lineas[1], "/") {
		return 0, "", fmt.Errorf("ruta inválida en DevToolsActivePort: %q", lineas[1])
	}
	return puerto, lineas[1], nil
}

// Sondea hasta `plazo` o hasta que `muerto` se cierre; sin esto, un Chrome que cede ante otra
// instancia del perfil haría esperar el plazo entero.
func esperarPuertoDevTools(fichero string, muerto <-chan struct{}, plazo time.Duration) (int, string, error) {
	limite := time.NewTimer(plazo)
	defer limite.Stop()
	tick := time.NewTicker(sondeoPuertoDevTools)
	defer tick.Stop()
	for {
		if data, err := os.ReadFile(fichero); err == nil {
			if puerto, ruta, err := parsearDevToolsActivePort(string(data)); err == nil {
				return puerto, ruta, nil
			}
		}
		select {
		case <-muerto:
			return 0, "", errors.New("el proceso terminó antes de publicar DevToolsActivePort (¿queda abierta otra ventana con el perfil del navegador de Atlas?)")
		case <-limite.C:
			return 0, "", fmt.Errorf("pasaron %s sin que apareciera DevToolsActivePort", plazo)
		case <-tick.C:
		}
	}
}

// Se llama con navMu retenido.
func datosNavegadorLocked(yaEstaba bool) map[string]interface{} {
	pid := 0
	if navCmd != nil && navCmd.Process != nil {
		pid = navCmd.Process.Pid
	}
	return map[string]interface{}{
		"ok": true, "port": navPort, "ws_path": navWSPath, "browser": navNombre, "pid": pid, "ya_estaba": yaEstaba,
	}
}

func iniciarNavegador(callID string, rawPayload json.RawMessage, sender func(OutboundMessage) error) {
	var req struct {
		Headless bool `json:"headless"`
	}
	json.Unmarshal(rawPayload, &req)

	responder := func(p map[string]interface{}) {
		sender(OutboundMessage{Type: "call_response", CallID: callID, Payload: p})
	}
	fallo := func(msg string) {
		logger.Printf("[Sentinel] 🌐 browser_start (%s) falló: %s", callID, msg)
		responder(map[string]interface{}{"ok": false, "error": msg})
	}

	// navMu se retiene durante todo el arranque (hasta 20 s): dos arranques a la vez
	// abrirían dos navegadores sobre el mismo perfil.
	navMu.Lock()
	defer navMu.Unlock()

	if navCmd != nil {
		if navegadorResponde(navPort) {
			logger.Printf("[Sentinel] 🌐 browser_start (%s): el navegador ya estaba abierto (puerto %d).", callID, navPort)
			responder(datosNavegadorLocked(true))
			return
		}
		// Sigue registrado pero su puerto no responde: se sustituye, porque devolverlo entregaría a
		// Playwright un navegador que rechaza la conexión.
		logger.Printf("[Sentinel] 🌐 browser_start (%s): el navegador registrado (PID %d) ya no contesta en el puerto %d; se sustituye.", callID, datosNavegadorLocked(true)["pid"], navPort)
		rematarNavegadorLocked("el navegador se cerró")
	}

	exe, nombre := localizarNavegador()
	if exe == "" {
		fallo("no hay Edge ni Chrome instalado en esta PC")
		return
	}
	etiqueta := etiquetaNavegador(nombre)

	// Perfil propio de Atlas (`~/.atlas/navegador`), separado del Chrome del
	// usuario. La ruta la decide main.go, que también la traslada.
	perfil := carpetaDelNavegador()
	if err := os.MkdirAll(perfil, 0755); err != nil {
		fallo(fmt.Sprintf("no se pudo crear el perfil del navegador en %s: %v", perfil, err))
		return
	}
	fichero := filepath.Join(perfil, ficheroPuertoDevTools)
	// Se borra el DevToolsActivePort de un arranque anterior: apuntaría a un
	// puerto muerto y se daría por bueno.
	os.Remove(fichero)

	logger.Printf("[Sentinel] 🌐 Abriendo %s (%s) con perfil %s, headless=%v.", etiqueta, exe, perfil, req.Headless)
	// Sin Stdout/Stderr: Chrome escribe sin parar y una tubería sin lector lo
	// bloquearía; la salida se descarta.
	cmd := exec.Command(exe, argumentosNavegador(perfil, req.Headless)...)
	if err := cmd.Start(); err != nil {
		fallo(fmt.Sprintf("no se pudo lanzar %s: %v", etiqueta, err))
		return
	}
	muerto := make(chan struct{})
	go vigilarNavegador(cmd, muerto)

	puerto, ruta, err := esperarPuertoDevTools(fichero, muerto, esperaPuertoDevTools)
	if err != nil {
		// Un navegador sin puerto no sirve y bloquearía el perfil para el siguiente
		// intento: se mata.
		matarArbol(cmd.Process)
		fallo(fmt.Sprintf("%s no publicó su puerto de depuración: %v", etiqueta, err))
		return
	}

	navCmd, navPort, navWSPath, navExe, navNombre, navMuerto = cmd, puerto, ruta, exe, nombre, muerto
	logger.Printf("[Sentinel] 🌐 %s listo: PID %d, CDP en ws://127.0.0.1:%d%s", etiqueta, cmd.Process.Pid, puerto, ruta)
	responder(datosNavegadorLocked(false))
}

// Solo limpia el estado si ese proceso sigue siendo el navegador vigente.
func vigilarNavegador(cmd *exec.Cmd, muerto chan struct{}) {
	err := cmd.Wait()
	// Se cierra antes de tomar navMu: iniciarNavegador espera este canal con navMu
	// retenido; si se cerrara después, los dos se bloquearían.
	close(muerto)

	navMu.Lock()
	if navCmd != cmd {
		navMu.Unlock()
		return
	}
	navCmd, navPort, navWSPath, navExe, navNombre, navMuerto = nil, 0, "", "", "", nil
	navMu.Unlock()

	motivo := "salida normal"
	if err != nil {
		motivo = err.Error()
	}
	logger.Printf("[Sentinel] 🌐 El navegador se cerró (%s).", motivo)
	cerrarSesionesCDP("el navegador se cerró", true)
}

// Parada

func detenerNavegador(callID string, sender func(OutboundMessage) error) {
	detenerNavegadorSilencioso()
	sender(OutboundMessage{Type: "call_response", CallID: callID, Payload: map[string]interface{}{"ok": true}})
}

// Cierra las sesiones CDP y mata el navegador; sin navegador no hace nada. Lo llama también
// apagar().
func detenerNavegadorSilencioso() {
	navMu.Lock()
	defer navMu.Unlock()
	rematarNavegadorLocked("el navegador se detuvo por orden de Atlas")
}

// Mata el árbol entero del navegador (matar solo al padre deja el perfil bloqueado) y espera a
// Wait(). Se llama con navMu.
func rematarNavegadorLocked(motivo string) {
	cmd, muerto := navCmd, navMuerto
	navCmd, navPort, navWSPath, navExe, navNombre, navMuerto = nil, 0, "", "", "", nil

	cerrarSesionesCDP(motivo, true)

	if cmd == nil || cmd.Process == nil {
		return
	}
	logger.Printf("[Sentinel] 🌐 Cerrando el navegador (PID %d).", cmd.Process.Pid)
	matarArbol(cmd.Process)
	if muerto != nil {
		select {
		case <-muerto:
			logger.Printf("[Sentinel] 🌐 Navegador cerrado.")
		case <-time.After(esperaMuerteNavegador):
			logger.Printf("[Sentinel] 🌐 El navegador (PID %d) no terminó en %s; se sigue sin él.", cmd.Process.Pid, esperaMuerteNavegador)
		}
	}
}

// Comprueba que el puerto CDP acepta conexiones: es la señal de vida que
// importa, no que el proceso exista.
func navegadorResponde(puerto int) bool {
	if puerto <= 0 {
		return false
	}
	c, err := net.DialTimeout("tcp", fmt.Sprintf("127.0.0.1:%d", puerto), plazoSondaCDP)
	if err != nil {
		return false
	}
	c.Close()
	return true
}

// Mata el árbol de procesos. En Windows usa taskkill /T para alcanzar a los hijos
// (renderers, GPU); en el resto, Process.Kill solo mata al padre.
func matarArbol(p *os.Process) {
	if p == nil {
		return
	}
	if runtime.GOOS == "windows" {
		if err := sinConsola(exec.Command("taskkill", "/T", "/F", "/PID", strconv.Itoa(p.Pid))).Run(); err == nil {
			return
		}
	}
	p.Kill()
}

// Sesiones CDP

// Guarda la sesión y devuelve la anterior con el mismo id, si la había, para
// que quien llama la cierre.
func registrarSesion(s *sesionCDP) (previa *sesionCDP) {
	sesionesMu.Lock()
	defer sesionesMu.Unlock()
	previa = sesiones[s.id]
	sesiones[s.id] = s
	return previa
}

func buscarSesion(id string) *sesionCDP {
	sesionesMu.Lock()
	defer sesionesMu.Unlock()
	return sesiones[id]
}

// Quita esa sesión del mapa, que es la única fuente de verdad; devuelve false si ya no estaba.
// Quien la retira cierra y avisa (cdp_closed).
func retirarSesion(s *sesionCDP) bool {
	sesionesMu.Lock()
	defer sesionesMu.Unlock()
	if sesiones[s.id] != s {
		return false
	}
	delete(sesiones, s.id)
	return true
}

func numeroSesionesCDP() int {
	sesionesMu.Lock()
	defer sesionesMu.Unlock()
	return len(sesiones)
}

// Cancela el contexto y cierra el socket sin handshake. Close() esperaría hasta
// 10 s al navegador, y esto se ejecuta en el bucle del túnel.
func cortarSesion(s *sesionCDP) {
	if s.cancel != nil {
		s.cancel()
	}
	if s.conn != nil {
		s.conn.CloseNow()
	}
}

func abrirSesionCDP(callID string, rawPayload json.RawMessage, sender func(OutboundMessage) error) {
	var req struct {
		Session string `json:"session"`
	}
	json.Unmarshal(rawPayload, &req)

	fallo := func(msg string) {
		logger.Printf("[Sentinel] 🌐 cdp_open (%s) falló: %s", callID, msg)
		sender(OutboundMessage{Type: "call_response", CallID: callID, Payload: map[string]interface{}{"ok": false, "error": msg}})
	}
	sesion := strings.TrimSpace(req.Session)
	if sesion == "" {
		fallo("cdp_open sin sesión")
		return
	}

	navMu.Lock()
	hay, puerto, ruta := navCmd != nil, navPort, navWSPath
	navMu.Unlock()
	if !hay || puerto == 0 {
		fallo("no hay navegador abierto; llama a browser_start")
		return
	}

	url := fmt.Sprintf("ws://127.0.0.1:%d%s", puerto, ruta)
	ctx, cancel := context.WithCancel(context.Background())
	dctx, cancelDial := context.WithTimeout(ctx, plazoDialCDP)
	conn, _, err := websocket.Dial(dctx, url, &websocket.DialOptions{})
	cancelDial()
	if err != nil {
		cancel()
		fallo(fmt.Sprintf("no se pudo conectar al navegador en %s: %v", url, err))
		return
	}
	conn.SetReadLimit(limiteLecturaCDP)

	s := &sesionCDP{id: sesion, conn: conn, ctx: ctx, cancel: cancel, sender: sender}
	if previa := registrarSesion(s); previa != nil {
		// Si el id ya existía, la sesión anterior se cierra sin avisar.
		cortarSesion(previa)
	}
	go leerSesionCDP(s)

	logger.Printf("[Sentinel] 🌐 Sesión CDP %s abierta contra %s.", sesion, url)
	sender(OutboundMessage{Type: "call_response", CallID: callID, Payload: map[string]interface{}{"ok": true, "session": sesion}})
}

// Cuando el socket falla y nadie más ha retirado la sesión, avisa con cdp_closed.
func leerSesionCDP(s *sesionCDP) {
	for {
		_, data, err := s.conn.Read(s.ctx)
		if err != nil {
			if retirarSesion(s) {
				cortarSesion(s)
				logger.Printf("[Sentinel] 🌐 Sesión CDP %s cerrada por el navegador: %v", s.id, err)
				s.sender(OutboundMessage{Type: "cdp_closed", CallID: s.id, Text: err.Error()})
			}
			return
		}
		if err := s.sender(OutboundMessage{Type: "cdp_frame", CallID: s.id, Text: string(data)}); err != nil {
			// Si el túnel no acepta una trama, la sesión se cierra: Playwright esperaría una
			// respuesta que no llegará.
			if retirarSesion(s) {
				cortarSesion(s)
				logger.Printf("[Sentinel] 🌐 Sesión CDP %s cerrada: el túnel no aceptó una trama (%v)", s.id, err)
			}
			return
		}
	}
}

// Se llama desde el bucle del túnel, sin goroutine: así las tramas conservan su orden.
func tramaCDP(sesion, mensaje string) {
	s := buscarSesion(sesion)
	if s == nil {
		sesionesMu.Lock()
		avisar := ultimaSesionIgnorada != sesion
		ultimaSesionIgnorada = sesion
		sesionesMu.Unlock()
		if avisar {
			logger.Printf("[Sentinel] 🌐 Trama CDP para una sesión que no existe (%s); se ignora.", sesion)
		}
		return
	}
	s.writeMu.Lock()
	wctx, cancelW := context.WithTimeout(s.ctx, plazoEscrituraCDP)
	err := s.conn.Write(wctx, websocket.MessageText, []byte(mensaje))
	cancelW()
	s.writeMu.Unlock()
	if err != nil && retirarSesion(s) {
		cortarSesion(s)
		logger.Printf("[Sentinel] 🌐 Sesión CDP %s cerrada: no se pudo escribir en el navegador (%v)", sesion, err)
		s.sender(OutboundMessage{Type: "cdp_closed", CallID: sesion, Text: "no se pudo escribir en el navegador: " + err.Error()})
	}
}

// Idempotente: sin sesión no hace nada.
func cerrarSesionCDP(sesion string) {
	s := buscarSesion(sesion)
	if s == nil || !retirarSesion(s) {
		return
	}
	cortarSesion(s)
	logger.Printf("[Sentinel] 🌐 Sesión CDP %s cerrada a petición de Atlas.", sesion)
}

// Se llama al perderse el túnel: el `sender` de cada sesión ya no tiene conexión,
// así que no se avisa a nadie. El navegador sigue abierto.
func cerrarTodasLasSesionesCDP() {
	cerrarSesionesCDP("", false)
}

func cerrarSesionesCDP(motivo string, avisar bool) {
	sesionesMu.Lock()
	lista := make([]*sesionCDP, 0, len(sesiones))
	for _, s := range sesiones {
		lista = append(lista, s)
	}
	sesiones = map[string]*sesionCDP{}
	sesionesMu.Unlock()

	for _, s := range lista {
		cortarSesion(s)
		if avisar && s.sender != nil {
			s.sender(OutboundMessage{Type: "cdp_closed", CallID: s.id, Text: motivo})
		}
	}
	if len(lista) > 0 {
		logger.Printf("[Sentinel] 🌐 %d sesión(es) CDP cerradas (%s).", len(lista), motivo)
	}
}

// Estado del navegador para el saludo, leído de /json/list en su puerto de depuración: si está
// abierto y sus pestañas.

const plazoListaPestanas = 1500 * time.Millisecond
const maxPestanasSaludo = 10

type pestanaSaludo struct {
	URL    string `json:"url"`
	Titulo string `json:"titulo"`
}

// Recorta por runas, no por bytes, para no partir un carácter multibyte
// (acentos, emoji).
func acotarTexto(s string, n int) string {
	r := []rune(strings.TrimSpace(s))
	if len(r) > n {
		return string(r[:n]) + "…"
	}
	return string(r)
}

// Devuelve las páginas (no workers ni iframes) de /json/list, con url y título acotados.
// Un JSON roto o vacío devuelve cero pestañas, sin error.
func pestanasDesdeJSON(b []byte) []pestanaSaludo {
	var brutas []struct {
		Type  string `json:"type"`
		URL   string `json:"url"`
		Title string `json:"title"`
	}
	if err := json.Unmarshal(b, &brutas); err != nil {
		return nil
	}
	var out []pestanaSaludo
	for _, p := range brutas {
		if p.Type != "page" {
			continue
		}
		out = append(out, pestanaSaludo{URL: acotarTexto(p.URL, 200), Titulo: acotarTexto(p.Title, 80)})
		if len(out) >= maxPestanasSaludo {
			break
		}
	}
	return out
}

// Devuelve {"abierto": bool, "pestanas": [...]}, o nil si no se puede saber ahora:
// un browser_start en curso retiene navMu, y no se espera por él.
func estadoNavegadorParaSaludo() map[string]interface{} {
	if !navMu.TryLock() {
		return nil
	}
	abierto := navCmd != nil && navegadorResponde(navPort)
	puerto := navPort
	navMu.Unlock()

	estado := map[string]interface{}{"abierto": abierto}
	if !abierto {
		return estado
	}
	cliente := http.Client{Timeout: plazoListaPestanas}
	resp, err := cliente.Get(fmt.Sprintf("http://127.0.0.1:%d/json/list", puerto))
	if err != nil {
		return estado
	}
	defer resp.Body.Close()
	cuerpo, err := io.ReadAll(io.LimitReader(resp.Body, 1<<20))
	if err != nil {
		return estado
	}
	if pestanas := pestanasDesdeJSON(cuerpo); pestanas != nil {
		estado["pestanas"] = pestanas
	}
	return estado
}

// Devuelve "" sin navegador de Atlas, su nombre ("Edge") si lo hay, y "?" si un browser_start
// retiene navMu. No sondea el puerto: no bloquea.
func estadoNavegadorParaVentana() string {
	if !navMu.TryLock() {
		return "?"
	}
	defer navMu.Unlock()
	if navCmd == nil {
		return ""
	}
	return etiquetaNavegador(navNombre)
}

// Capacidades para `caps` del saludo: "browser" y "cdp" siempre, "oauth_google" solo en Windows.
// Sin `caps`, se asume que no hay navegador.
func capacidadesDelSaludo() []string {
	caps := []string{"browser", "cdp"}
	if runtime.GOOS == "windows" {
		caps = append(caps, "oauth_google")
	}
	return caps
}

// Vincula una cuenta de Google en la PC: el permiso solo vuelve a
// http://localhost:51121/oauth-callback. Code, state y dirección no van al log.

const (
	rutaVinculacion       = "/oauth-callback"
	rutaEstadoVinculacion = "/oauth-callback-estado" // la página de espera pregunta aquí con su ficha

	plazoVinculacionDef = 5 * time.Minute
	plazoVinculacionMax = 10 * time.Minute

	// Tras recoger el permiso, espera el acuse de Atlas con la página abierta. Pasado
	// ese tiempo, la página indica que se confirma en el chat.
	esperaResultadoVinculacion = 2 * time.Minute
	// Tras el final, el puerto sigue abierto para que la página lo recoja; se refresca
	// cada `refrescoPaginaVinculacion` segundos.
	graciaCierreVinculacion   = 15 * time.Second
	refrescoPaginaVinculacion = 2

	// Google da unos 10 minutos para canjear un code: guardarlo más no sirve.
	vidaCodigoPendiente = 9 * time.Minute

	maxDireccionGoogle = 8192
	maxCodigoGoogle    = 2048
)

// Motivos estables del call_response de oauth_vincular (contrato con Atlas).
const (
	motivoPuertoOcupado = "puerto_ocupado"
	// Un puerto reservado por Windows (Hyper-V, WSL, Docker) no se libera cerrando
	// nada, y se reporta aparte de un puerto en uso.
	motivoPuertoReservado = "puerto_reservado"
	motivoSinEscritorio   = "sin_escritorio"
	motivoNavegador       = "navegador"
	motivoOtro            = "otro"
)

// El puerto lo fija el cliente OAuth. Es variable solo para que las pruebas usen
// uno libre.
var puertoVinculacion = 51121

var errSinEscritorio = errors.New("esta PC no tiene un escritorio a la vista donde abrir la página (sesión de servicio o SSH)")

var (
	// Las pruebas los sustituyen: ninguna abre un navegador de verdad.
	hayEscritorioParaVincular = escritorioVisible
	abrirPaginaDeGoogle       = abrirEnNavegadorDelUsuario
)

// Llamada al sistema con plazo; puede no volver nunca (ShellExecuteEx). Mientras una siga en vuelo,
// la siguiente falla con errLlamadaEnVuelo.
type llamadaSinAcumular struct {
	mu      sync.Mutex
	enVuelo bool
}

var errLlamadaEnVuelo = errors.New("la anterior sigue sin volver")

func (l *llamadaSinAcumular) hacer(nombre string, plazo time.Duration, f func() error) error {
	l.mu.Lock()
	if l.enVuelo {
		l.mu.Unlock()
		return fmt.Errorf("%s: %w", nombre, errLlamadaEnVuelo)
	}
	l.enVuelo = true
	l.mu.Unlock()
	hecho := make(chan error, 1)
	go func() {
		err := f()
		l.mu.Lock()
		l.enVuelo = false
		l.mu.Unlock()
		hecho <- err
	}()
	select {
	case err := <-hecho:
		return err
	case <-time.After(plazo):
		go func() {
			err := <-hecho
			logger.Printf("[Sentinel] ⚠️ %s volvió tarde (%v): si abrió la página, es una pestaña de más.", nombre, err)
		}()
		return fmt.Errorf("%s no terminó en %s", nombre, plazo)
	}
}

// Enlace a la madre para los mensajes que no responden a una orden; la vuelta de Google puede
// llegar con el túnel ya caído.
var (
	enlaceMu    sync.Mutex
	enlaceMadre func(OutboundMessage) error
)

func fijarEnlaceConMadre(f func(OutboundMessage) error) {
	enlaceMu.Lock()
	enlaceMadre = f
	enlaceMu.Unlock()
	if f != nil {
		reenviarVinculacionPendiente()
	}
}

func enviarAMadre(m OutboundMessage) error {
	enlaceMu.Lock()
	f := enlaceMadre
	enlaceMu.Unlock()
	if f == nil {
		return errors.New("sin túnel con Atlas Madre")
	}
	return f(m)
}

var (
	vincMu        sync.Mutex
	vincActual    *vinculacion
	vincPendiente *OutboundMessage // oauth_codigo que Atlas aún no ha acusado
	vincCaduca    time.Time

	// Solo una orden oauth_vincular a la vez: la nueva cierra la anterior y libera el
	// puerto antes de escuchar.
	vincInicioMu sync.Mutex
)

// Guarda la vuelta hasta el acuse de Atlas y la envía.
// Una escritura sin error no basta: un socket cortado puede aceptarla sin llegar a nadie.
func mandarCodigo(m OutboundMessage) {
	vincMu.Lock()
	vincPendiente, vincCaduca = &m, time.Now().Add(vidaCodigoPendiente)
	vincMu.Unlock()
	go func() {
		if enviarAMadre(m) != nil {
			logger.Printf("[Sentinel] ⚠️ Sin túnel con Atlas Madre: la vuelta de Google se le manda en cuanto vuelva.")
		}
	}()
}

func reenviarVinculacionPendiente() {
	vincMu.Lock()
	m, caducada := vincPendiente, false
	if m != nil && time.Now().After(vincCaduca) {
		m, vincPendiente, caducada = nil, nil, true
	}
	vincMu.Unlock()
	if caducada {
		logger.Printf("[Sentinel] ⚠️ La vuelta de Google que Atlas Madre no llegó a confirmar ya caducó; se descarta.")
	}
	if m != nil {
		logger.Printf("[Sentinel] Se le reenvía a Atlas Madre la vuelta de Google que quedó sin confirmar.")
		go enviarAMadre(*m)
	}
}

func olvidarCodigoPendiente(state string) {
	vincMu.Lock()
	defer vincMu.Unlock()
	if vincPendiente == nil {
		return
	}
	if d, _ := vincPendiente.Payload.(map[string]interface{}); d != nil {
		if s, _ := d["state"].(string); mismoState(s, state) {
			vincPendiente = nil
		}
	}
}

type resultadoVinculacion struct {
	State  string `json:"state"`
	OK     bool   `json:"ok"`
	Cuenta string `json:"cuenta"`
	Error  string `json:"error"`
}

type vinculacion struct {
	state, callID string
	puerto        int
	ficha         string  // ficha de la página de espera; no es el state
	servidores    []*http.Server
	cierre        sync.Once

	mu         sync.Mutex
	reloj      *time.Timer
	limite     time.Time // cuándo tiene que sonar `reloj`
	vuelta     time.Time // cuándo volvió Google con el state bueno; cero = aún no
	sinPermiso string    // Google volvió con ?error (access_denied, normalmente)
	resultado  *resultadoVinculacion
	cancelada  bool
	agotada    bool
	cerrada    bool
	ajenas     int  // vueltas con un state ajeno; solo la primera se registra
}

func stateValido(s string) bool {
	if len(s) < 16 || len(s) > 256 {
		return false
	}
	for i := 0; i < len(s); i++ {
		c := s[i]
		if !(c >= 'a' && c <= 'z' || c >= 'A' && c <= 'Z' || c >= '0' && c <= '9' || c == '-' || c == '_' || c == '.' || c == '~') {
			return false
		}
	}
	return true
}

// Compara los states en tiempo constante, para que el tiempo de respuesta no revele
// cuántos caracteres coinciden.
func mismoState(a, b string) bool {
	return a != "" && subtle.ConstantTimeCompare([]byte(a), []byte(b)) == 1
}

// textoImprimible: solo ASCII visible, sin espacios ni comillas dobles.
func textoImprimible(s string) bool {
	for i := 0; i < len(s); i++ {
		if s[i] < 0x21 || s[i] > 0x7E || s[i] == '"' {
			return false
		}
	}
	return true
}

// Reduce el ?error de la vuelta a un código corto para el log y Atlas
// (access_denied, invalid_scope...). Máximo 64 caracteres, solo [A-Za-z0-9._-].
func errorDeGoogle(s string) string {
	var b strings.Builder
	for i := 0; i < len(s) && b.Len() < 64; i++ {
		c := s[i]
		if c >= 'a' && c <= 'z' || c >= 'A' && c <= 'Z' || c >= '0' && c <= '9' || c == '_' || c == '-' || c == '.' {
			b.WriteByte(c)
		}
	}
	if b.Len() == 0 {
		return "error_de_google"
	}
	return b.String()
}

func direccionDeVuelta() string {
	return "http://localhost:" + strconv.Itoa(puertoVinculacion) + rutaVinculacion
}

// Solo acepta la página de permisos de Google con el state de la orden: una orden no puede abrir
// otra dirección. Los errores no citan la dirección.
func validarOrdenVinculacion(direccion, state string) error {
	if !stateValido(state) {
		return errors.New("la orden no trae un state válido")
	}
	if len(direccion) > maxDireccionGoogle || !textoImprimible(direccion) {
		return errors.New("la dirección de la orden no es válida")
	}
	u, err := url.Parse(direccion)  // no se registra err: su texto contiene la dirección
	if err != nil || u.Scheme != "https" || u.Host != "accounts.google.com" || u.User != nil || !strings.HasPrefix(u.Path, "/o/oauth2/") {
		return errors.New("la dirección no es la página de permisos de Google")
	}
	q := u.Query()
	if q.Get("redirect_uri") != direccionDeVuelta() {
		return fmt.Errorf("la página de Google no devuelve el permiso a esta PC (puerto %d)", puertoVinculacion)
	}
	if !mismoState(q.Get("state"), state) {
		return errors.New("el state de la dirección no es el de la orden")
	}
	return nil
}

func puertoEnUso(err error) bool {
	return errors.Is(err, syscall.EADDRINUSE) || errors.Is(err, syscall.Errno(10048)) // WSAEADDRINUSE
}

func puertoReservado(err error) bool {
	return errors.Is(err, syscall.Errno(10013)) // WSAEACCES: Windows reserva puertos por bloques
}

// Error de escucha con el `motivo` estable que se envía a Atlas junto al texto.
type fallaDePuerto struct {
	motivo, texto string
}

func (f *fallaDePuerto) Error() string { return f.texto }

func motivoDeFallaDePuerto(err error) string {
	var f *fallaDePuerto
	if errors.As(err, &f) {
		return f.motivo
	}
	return motivoOtro
}

func errorDePuerto(err error, puerto int) error {
	switch {
	case puertoReservado(err):
		return &fallaDePuerto{motivoPuertoReservado, fmt.Sprintf("Windows tiene reservado el puerto %d de esta PC (suele ser cosa de Hyper-V, WSL o Docker), y Google solo devuelve el permiso a ese puerto", puerto)}
	case puertoEnUso(err):
		return &fallaDePuerto{motivoPuertoOcupado, fmt.Sprintf("otro programa de esta PC está usando el puerto %d (por ejemplo, Antigravity mientras inicia sesión), y Google solo devuelve el permiso a ese puerto", puerto)}
	}
	return &fallaDePuerto{motivoOtro, fmt.Sprintf("no se pudo escuchar en el puerto %d de esta PC: %s", puerto, recortar(err.Error(), 160))}
}

// Abre el oyente de la vuelta de Google solo en loopback: 127.0.0.1 es obligatorio
// y [::1] se usa si el equipo lo tiene.
func escucharVueltaDeGoogle(state, callID string) (*vinculacion, error) {
	puerto := puertoVinculacion
	ln, err := net.Listen("tcp", net.JoinHostPort("127.0.0.1", strconv.Itoa(puerto)))
	if err != nil {
		return nil, errorDePuerto(err, puerto)
	}
	oyentes := []net.Listener{ln}
	// [::1] es opcional. Si otro programa lo ocupa, el navegador (que suele probar ::1
	// primero) enviaría a él el permiso de Google; en ese caso se falla.
	if ln6, err := net.Listen("tcp", net.JoinHostPort("::1", strconv.Itoa(puerto))); err == nil {
		oyentes = append(oyentes, ln6)
	} else if puertoEnUso(err) {
		ln.Close()
		return nil, errorDePuerto(err, puerto)
	}
	ficha := make([]byte, 16)
	rand.Read(ficha)
	v := &vinculacion{state: state, callID: callID, puerto: puerto, ficha: hex.EncodeToString(ficha)}
	mux := http.NewServeMux()
	mux.HandleFunc(rutaVinculacion, v.alVolverDeGoogle)
	mux.HandleFunc(rutaEstadoVinculacion, v.alPreguntarLaPagina)
	mux.Handle("/", http.NotFoundHandler())
	for _, l := range oyentes {
		s := &http.Server{
			Handler:           mux,
			ReadHeaderTimeout: 10 * time.Second,
			IdleTimeout:       30 * time.Second,
			// El servidor HTTP no escribe en el log: podría citar la petición, que lleva el code.
			ErrorLog: log.New(io.Discard, "", 0),
		}
		v.servidores = append(v.servidores, s)
		go s.Serve(l)
	}
	return v, nil
}

func iniciarVinculacionGoogle(callID string, raw json.RawMessage, sender func(OutboundMessage) error) {
	var req struct {
		URL      string  `json:"url"`
		State    string  `json:"state"`
		PlazoSeg float64 `json:"plazo_seg"`
	}
	json.Unmarshal(raw, &req)
	fallo := func(motivo, msg string) {
		logger.Printf("[Sentinel] ⛔ Vincular una cuenta de Google falló: %s", msg)
		sender(OutboundMessage{Type: "call_response", CallID: callID, Payload: map[string]interface{}{"ok": false, "error": msg, "motivo": motivo}})
	}
	// Segunda comprobación: solo la PC principal vincula cuentas de Google. Un equipo
	// temporal o confinado en su carpeta no lo hace.
	if NodeType == "temporal" || estaConfinado() {
		fallo(motivoOtro, "este equipo es temporal o está encerrado en su carpeta: las cuentas de Google se vinculan desde la PC principal")
		return
	}
	if err := validarOrdenVinculacion(req.URL, req.State); err != nil {
		fallo(motivoOtro, err.Error())
		return
	}
	if !hayEscritorioParaVincular() {
		fallo(motivoSinEscritorio, errSinEscritorio.Error())
		return
	}
	plazo := time.Duration(req.PlazoSeg * float64(time.Second))
	if plazo <= 0 {
		plazo = plazoVinculacionDef
	}
	if plazo > plazoVinculacionMax {
		plazo = plazoVinculacionMax
	}
	plazo = plazo.Round(time.Second)
	if plazo < time.Second {
		plazo = time.Second
	}

	vincInicioMu.Lock()
	defer vincInicioMu.Unlock()
	cerrarVinculacionEnCurso() // pedir otra sustituye a la anterior

	v, err := escucharVueltaDeGoogle(req.State, callID)
	if err != nil {
		fallo(motivoDeFallaDePuerto(err), err.Error())
		return
	}
	vincMu.Lock()
	vincActual = v
	vincMu.Unlock()
	v.armar(plazo)

	if err := abrirPaginaDeGoogle(req.URL); err != nil {
		v.cerrar()
		motivo := motivoNavegador
		if errors.Is(err, errSinEscritorio) {
			motivo = motivoSinEscritorio
		}
		fallo(motivo, "no se pudo abrir el navegador de esta PC: "+err.Error())
		return
	}
	logger.Printf("[Sentinel] 🌐 Abierta en el navegador del usuario la página de Google para vincular una cuenta; espero la vuelta en el puerto %d durante %s.", v.puerto, plazo)
	sender(OutboundMessage{Type: "call_response", CallID: callID, Payload: map[string]interface{}{
		"ok": true, "escuchando": true, "plazo_seg": int(plazo / time.Second),
	}})
}

func (v *vinculacion) armar(plazo time.Duration) {
	v.mu.Lock()
	defer v.mu.Unlock()
	v.limite = time.Now().Add(plazo)
	v.reloj = time.AfterFunc(plazo, v.vencer)
}

// Mueve el próximo `vencer`. Requiere tener v.mu.
func (v *vinculacion) reprogramarLocked(d time.Duration) {
	v.limite = time.Now().Add(d)
	if v.reloj != nil {
		v.reloj.Reset(d)
	}
}

// Sin vuelta de Google dentro del plazo, avisa a Atlas y cierra. Si ya hubo vuelta,
// solo cierra.
func (v *vinculacion) vencer() {
	v.mu.Lock()
	if time.Until(v.limite) > 50*time.Millisecond {
		v.mu.Unlock()
		return  // reprogramado mientras sonaba: vuelve a disparar
	}
	agotada := v.vuelta.IsZero() && !v.cancelada && !v.agotada && !v.cerrada
	if agotada {
		v.agotada = true
	}
	v.mu.Unlock()
	if agotada {
		logger.Printf("[Sentinel] ⚠️ Se agotó el plazo sin que Google devolviera el permiso: no se vincula ninguna cuenta.")
		mandarCodigo(OutboundMessage{Type: "oauth_codigo", CallID: v.callID, Payload: map[string]interface{}{"state": v.state, "error": "plazo_agotado"}})
	}
	v.cerrar()
}

// Libera el puerto. Es idempotente y espera a que terminen las peticiones en curso;
// desde un manejador de petición debe llamarse con `go`.
func (v *vinculacion) cerrar() {
	v.cierre.Do(func() {
		v.mu.Lock()
		v.cerrada = true
		if v.reloj != nil {
			v.reloj.Stop()
		}
		v.mu.Unlock()
		ctx, cancelar := context.WithTimeout(context.Background(), 3*time.Second)
		defer cancelar()
		for _, s := range v.servidores {
			if s.Shutdown(ctx) != nil {
				s.Close()
			}
		}
		vincMu.Lock()
		if vincActual == v {
			vincActual = nil
		}
		vincMu.Unlock()
		logger.Printf("[Sentinel] Vinculación con Google terminada: el puerto %d queda libre.", v.puerto)
	})
}

func cerrarVinculacionEnCurso() {
	vincMu.Lock()
	v := vincActual
	vincMu.Unlock()
	if v != nil {
		v.cerrar()
	}
}

// Atiende solo GET y solo con el nombre de esta PC: así se bloquea el DNS rebinding
// desde otra web.
func (v *vinculacion) peticionLocal(w http.ResponseWriter, r *http.Request) bool {
	h := w.Header()
	h.Set("Cache-Control", "no-store")
	h.Set("Referrer-Policy", "no-referrer") // la dirección de la vuelta lleva el code
	h.Set("X-Content-Type-Options", "nosniff")
	h.Set("X-Frame-Options", "DENY")
	h.Set("Content-Security-Policy", "default-src 'none'; style-src 'unsafe-inline'; script-src 'unsafe-inline'; base-uri 'none'; form-action 'none'; frame-ancestors 'none'")
	p := strconv.Itoa(v.puerto)
	switch strings.ToLower(r.Host) {
	case "localhost:" + p, "127.0.0.1:" + p, "[::1]:" + p:
	default:
		http.Error(w, "", http.StatusMisdirectedRequest)
		return false
	}
	if r.Method != http.MethodGet {
		h.Set("Allow", http.MethodGet)
		http.Error(w, "", http.StatusMethodNotAllowed)
		return false
	}
	return true
}

func (v *vinculacion) alVolverDeGoogle(w http.ResponseWriter, r *http.Request) {
	if !v.peticionLocal(w, r) {
		return
	}
	q := r.URL.Query()
	if !mismoState(q.Get("state"), v.state) {
		// Un state ajeno no consume la vinculación. Solo la primera vuelta ajena se registra,
		// para que una web no llene el log.
		v.mu.Lock()
		v.ajenas++
		primera := v.ajenas == 1
		v.mu.Unlock()
		if primera {
			logger.Printf("[Sentinel] ⚠️ Llegó al puerto %d una vuelta que no es de la vinculación en curso; se ignora.", v.puerto)
		}
		pintarPaginaVinculacion(w, http.StatusBadRequest, paginaVinculacion{
			tono:    tonoMal,
			titulo:  "Este enlace no es de la vinculación en curso",
			detalle: "Puede ser una pestaña vieja. Si quieres vincular una cuenta de Google, pídeselo a Atlas otra vez.",
		})
		return
	}
	code, errGoogle := q.Get("code"), q.Get("error")
	if code == "" && errGoogle == "" || len(code) > maxCodigoGoogle || !textoImprimible(code) {
		pintarPaginaVinculacion(w, http.StatusBadRequest, paginaVinculacion{
			tono:    tonoMal,
			titulo:  "La vuelta de Google no trae el permiso",
			detalle: "Vuelve a la página de Google o pídele a Atlas que empiece otra vez.",
		})
		return
	}
	v.mu.Lock()
	if v.cerrada || v.agotada || v.cancelada || !v.vuelta.IsZero() {
		v.mu.Unlock()
		v.pintarEstado(w)
		return
	}
	v.vuelta = time.Now()
	if code == "" {
		v.sinPermiso = errorDeGoogle(errGoogle)
	}
	sinPermiso := v.sinPermiso
	v.reprogramarLocked(esperaResultadoVinculacion + graciaCierreVinculacion)
	v.mu.Unlock()

	datos := map[string]interface{}{"state": v.state}
	if code != "" {
		datos["code"] = code
		logger.Printf("[Sentinel] 🟢 Google devolvió el permiso; se lo paso a Atlas Madre para que vincule la cuenta.")
	} else {
		datos["error"] = sinPermiso
		logger.Printf("[Sentinel] ⚠️ Google volvió sin permiso (%s): no se vincula ninguna cuenta.", sinPermiso)
	}
	mandarCodigo(OutboundMessage{Type: "oauth_codigo", CallID: v.callID, Payload: datos})
	v.pintarEstado(w)
}

func (v *vinculacion) alPreguntarLaPagina(w http.ResponseWriter, r *http.Request) {
	if !v.peticionLocal(w, r) {
		return
	}
	v.mu.Lock()
	antes := v.vuelta.IsZero() && !v.agotada && !v.cancelada
	v.mu.Unlock()
	if antes || subtle.ConstantTimeCompare([]byte(r.URL.Query().Get("f")), []byte(v.ficha)) != 1 {
		http.NotFound(w, r)
		return
	}
	v.pintarEstado(w)
}

func (v *vinculacion) pintarEstado(w http.ResponseWriter) {
	v.mu.Lock()
	p := v.paginaLocked()
	v.mu.Unlock()
	pintarPaginaVinculacion(w, http.StatusOK, p)
	if p.refresco == "" {
		// Se cierra con `go`: Shutdown espera a que termine esta petición.
		go v.cerrar()
	}
}

func (v *vinculacion) paginaLocked() paginaVinculacion {
	cerrarPestana := "Ya puedes cerrar esta pestaña."
	switch {
	case v.resultado != nil && v.resultado.OK:
		detalle := "La cuenta quedó vinculada a Atlas."
		if v.resultado.Cuenta != "" {
			detalle = v.resultado.Cuenta + " quedó vinculada a Atlas."
		}
		return paginaVinculacion{tono: tonoBien, titulo: "Cuenta vinculada a Atlas", detalle: detalle, pie: cerrarPestana}
	case v.resultado != nil:
		detalle := v.resultado.Error
		if detalle == "" {
			detalle = "Atlas no dio el motivo."
		}
		return paginaVinculacion{tono: tonoMal, titulo: "No se pudo vincular la cuenta", detalle: detalle,
			pie: "Puedes cerrar esta pestaña y pedírselo otra vez a Atlas."}
	case v.sinPermiso != "":
		detalle := "En la página de Google no se dio el permiso, así que no se vinculó nada."
		if v.sinPermiso != "access_denied" {
			detalle = "Google respondió «" + v.sinPermiso + "» y no dio el permiso."
		}
		return paginaVinculacion{tono: tonoMal, titulo: "No se vinculó ninguna cuenta", detalle: detalle,
			pie: "Si fue sin querer, pídele a Atlas que lo intente otra vez."}
	case v.cancelada:
		return paginaVinculacion{tono: tonoMal, titulo: "Vinculación cancelada", detalle: "Atlas canceló esta vinculación con Google.", pie: cerrarPestana}
	case v.agotada || v.cerrada:
		return paginaVinculacion{tono: tonoMal, titulo: "Se acabó el tiempo", detalle: "Esta vinculación con Google ya caducó.",
			pie: "Si quieres vincular una cuenta, pídeselo a Atlas otra vez."}
	case time.Since(v.vuelta) >= esperaResultadoVinculacion:
		return paginaVinculacion{tono: tonoBien, titulo: "Permiso recibido",
			detalle: "Atlas está terminando de vincular la cuenta y te lo confirma en el chat.", pie: cerrarPestana}
	}
	return paginaVinculacion{
		tono:     tonoEspera,
		titulo:   "Un momento…",
		detalle:  "Atlas está vinculando la cuenta de Google.",
		pie:      "Esta página se actualiza sola; no hace falta que hagas nada.",
		refresco: rutaEstadoVinculacion + "?f=" + v.ficha,
	}
}

// Atiende el acuse `oauth_resultado` de Atlas: el code deja de reenviarse y la página muestra el
// final. Un acuse tardío no cambia nada.
func resultadoVinculacionGoogle(raw json.RawMessage) {
	var a resultadoVinculacion
	if json.Unmarshal(raw, &a) != nil || !stateValido(a.State) {
		return
	}
	olvidarCodigoPendiente(a.State)
	vincMu.Lock()
	v := vincActual
	vincMu.Unlock()
	if v == nil || !mismoState(v.state, a.State) {
		return
	}
	v.mu.Lock()
	nuevo := v.resultado == nil && !v.vuelta.IsZero() && !v.cerrada
	if nuevo {
		a.Cuenta, a.Error = recortar(a.Cuenta, 254), recortar(a.Error, 400)
		v.resultado = &a
		v.reprogramarLocked(graciaCierreVinculacion)
	}
	v.mu.Unlock()
	if !nuevo {
		return
	}
	if a.OK {
		logger.Printf("[Sentinel] 🟢 Atlas Madre confirma que la cuenta de Google quedó vinculada.")
	} else {
		logger.Printf("[Sentinel] ⚠️ Atlas Madre no pudo vincular la cuenta de Google: %s", recortar(a.Error, 160))
	}
}

// Atiende `oauth_cancelar`. Si hay una página esperando el final, se le da un momento
// para mostrar "cancelada".
func cancelarVinculacionGoogle(raw json.RawMessage) {
	var p struct {
		State string `json:"state"`
	}
	if json.Unmarshal(raw, &p) != nil || !stateValido(p.State) {
		return
	}
	olvidarCodigoPendiente(p.State)
	vincMu.Lock()
	v := vincActual
	vincMu.Unlock()
	if v == nil || !mismoState(v.state, p.State) {
		return
	}
	v.mu.Lock()
	v.cancelada = true
	esperando := !v.vuelta.IsZero() && v.resultado == nil && v.sinPermiso == ""
	if esperando {
		v.reprogramarLocked(graciaCierreVinculacion)
	}
	v.mu.Unlock()
	logger.Printf("[Sentinel] Atlas Madre canceló la vinculación con Google.")
	if !esperando {
		v.cerrar()
	}
}

// Páginas que ve el usuario al volver de Google, con el estilo oscuro de Atlas.
// Todo dato externo (cuenta, errores) pasa por html.EscapeString.

type tonoPagina int

const (
	tonoEspera tonoPagina = iota
	tonoBien
	tonoMal
)

type paginaVinculacion struct {
	tono                 tonoPagina
	titulo, detalle, pie string
	refresco             string  // URL a la que pregunta la página de espera; "" = página final
}

const estiloPaginaVinculacion = `body{margin:0;min-height:100vh;display:flex;align-items:center;justify-content:center;` +
	`font-family:system-ui,-apple-system,"Segoe UI",sans-serif;background:linear-gradient(135deg,#0b0f19 0%,#111827 100%);color:#f8fafc}` +
	`.tarjeta{max-width:480px;margin:24px;background:#1e293b;border:1px solid #334155;border-radius:14px;padding:32px;` +
	`box-shadow:0 15px 35px rgba(0,0,0,.4);text-align:center}` +
	`.marca{font-size:12px;font-weight:700;letter-spacing:.32em;color:#818cf8;margin-bottom:18px}` +
	`h1{font-size:22px;margin:0 0 12px}` +
	`p{font-size:15px;line-height:1.6;color:#94a3b8;margin:0;overflow-wrap:anywhere}` +
	`.pie{margin-top:22px;font-size:13px;color:#64748b}` +
	`.giro{width:28px;height:28px;margin:0 auto 18px;border:3px solid #334155;border-top-color:#38bdf8;border-radius:50%;animation:giro 1s linear infinite}` +
	`@keyframes giro{to{transform:rotate(360deg)}}` +
	`@media (prefers-reduced-motion:reduce){.giro{animation:none}}`

func pintarPaginaVinculacion(w http.ResponseWriter, estado int, p paginaVinculacion) {
	color, adorno := "#f8fafc", ""
	switch p.tono {
	case tonoBien:
		color = "#38bdf8"
	case tonoMal:
		color = "#f87171"
	case tonoEspera:
		adorno = `<div class="giro"></div>`
	}
	var b strings.Builder
	b.WriteString(`<!doctype html><html lang="es"><head><meta charset="utf-8">`)
	b.WriteString(`<meta name="viewport" content="width=device-width,initial-scale=1"><meta name="referrer" content="no-referrer">`)
	if p.refresco != "" {
		b.WriteString(`<meta http-equiv="refresh" content="` + strconv.Itoa(refrescoPaginaVinculacion) + `;url=` + html.EscapeString(p.refresco) + `">`)
	}
	b.WriteString(`<title>Atlas · ` + html.EscapeString(p.titulo) + `</title>`)
	b.WriteString(`<style>` + estiloPaginaVinculacion + `h1{color:` + color + `}</style></head><body>`)
	b.WriteString(`<main class="tarjeta"><div class="marca">ATLAS</div>` + adorno)
	b.WriteString(`<h1>` + html.EscapeString(p.titulo) + `</h1><p>` + html.EscapeString(p.detalle) + `</p>`)
	if p.pie != "" {
		b.WriteString(`<p class="pie">` + html.EscapeString(p.pie) + `</p>`)
	}
	// Quita code y state de la URL para que no queden a la vista.
	b.WriteString(`</main><script>history.replaceState(null,"",location.pathname)</script></body></html>`)
	w.Header().Set("Content-Type", "text/html; charset=utf-8")
	w.WriteHeader(estado)
	io.WriteString(w, b.String())
}
