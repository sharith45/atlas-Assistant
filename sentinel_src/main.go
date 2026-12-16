package main

import (
	"bytes"
	"context"
	"encoding/json"
	"errors"
	"fmt"
	"io"
	"log"
	"math/rand"
	"net"
	"net/url"
	"os"
	"os/exec"
	"path/filepath"
	"regexp"
	"runtime"
	"runtime/debug"
	"sort"
	"strconv"
	"strings"
	"sync"
	"sync/atomic"
	"time"

	"github.com/coder/websocket"
)

// Valores sellados por Atlas Madre al compilar (-ldflags -X); ver core/sentinel_builder.py.
// Sin valores por defecto, un binario sin sellar no arranca.
var (
	MotherID   = ""
	ServerURL  = ""
	AuthSecret = ""
	NodeType   = "permanente"
	AutoStart  = "false"
	TTLSeconds = "0"

	// Sello de confinamiento, aparte del tipo de nodo: "" = confinado solo si es temporal,
	// "1" = confinado, "0" = libre. Leer con `estaConfinado()`.
	Confinado = ""

	DefaultWorkspaceDir string
	DefaultMCPsDir      string
)

// Confinado al workspace: sin rutas externas, carpetas del sistema, registro ni
// comandos de administración. Sin sello, vale si el nodo es temporal.
func estaConfinado() bool {
	switch Confinado {
	case "1":
		return true
	case "0":
		return false
	}
	return NodeType == "temporal"
}

// Apodo del equipo (por ejemplo "mi PC"), guardado en Atlas Madre.
// Llega en auth_ok o con {"type":"apodo"}. El handshake no lo envía, para no pisarlo.
var (
	apodoMu     sync.Mutex
	apodoActual string
)

func fijarApodo(a string) {
	apodoMu.Lock()
	apodoActual = strings.TrimSpace(a)
	apodoMu.Unlock()
}

func apodoDelNodo() string {
	apodoMu.Lock()
	defer apodoMu.Unlock()
	return apodoActual
}

const (
	tareaProgramada = "AtlasSentinelNode"

	// Vigía: relanza el ejecutable cada pocos minutos, por si el proceso muere.
	// Relanzar es seguro: asegurarInstanciaUnica() cierra la copia sobrante.
	tareaVigia = "AtlasSentinelNode-Vigia"

	// Cada cuántos minutos se relanza la vigía. El enlace ya tolera cortes de red;
	// la vigía solo cubre el proceso muerto.
	minutosVigia = "5"

	// Si Atlas Madre no envía nada en `silencioMaximo` (ni pong), el socket muere y se reconecta.
	// Sin esto, un corte de red deja la lectura colgada.
	intervaloPing  = 10 * time.Second
	silencioMaximo = 30 * time.Second
	timeoutEscrito = 15 * time.Second

	// Reconexión con retroceso exponencial: de 4 s hasta 60 s, con jitter.
	backoffInicial = 4 * time.Second
	backoffMaximo  = 60 * time.Second

	// Un enlace estable (`sesionEstable`) reintenta primero a `reintentoRapido` (1 s).
	// Una sesión corta usa el retroceso normal: no martillear al servidor.
	reintentoRapido = 1 * time.Second
	sesionEstable   = 60 * time.Second

	// Rechazos de credenciales consecutivos antes de asumir que el ejecutable ya
	// no es válido (revocado o expirado) y apagarse retirando el autoarranque.
	maxFallosAuth = 3

	// La librería limita los mensajes entrantes a 32 KB por defecto; una escritura de fichero
	// o un comando largo lo superaría y tumbaría el túnel.
	limiteLecturaBytes = 16 << 20

	// Tope de salida devuelta por comando/MCP para no reventar memoria ni el túnel.
	limiteSalidaBytes = 2 << 20

	// Tope de `file_op read` completo; lo mayor se lee por start_line/end_line.
	// Una trama mayor que los 32 MB del servidor cerraría el túnel.
	limiteLecturaArchivo = 4 << 20

	// Tras cancelar por timeout, espera como máximo a que los hijos suelten stdout/stderr. Evita un
	// Wait() eterno si retienen las tuberías.
	esperaTrasCancelar = 5 * time.Second

	maxLogBytes = 2 << 20
)

// Mensaje recibido de Atlas Madre.
type InboundMessage struct {
	Type      string          `json:"type"`
	CallID    string          `json:"call_id"`
	Timestamp float64         `json:"timestamp"`
	Payload   json.RawMessage `json:"payload"`
	Message   string          `json:"message,omitempty"`
}

// Respuesta enviada a Atlas Madre.
type OutboundMessage struct {
	Type    string      `json:"type"`
	CallID  string      `json:"call_id,omitempty"`
	Payload interface{} `json:"payload,omitempty"`
	Text    string      `json:"text,omitempty"`
}

type resultadoConexion int

const (
	conexionCaida       resultadoConexion = iota // fallo de red antes de autenticar
	conexionAutenticada                          // hubo sesión válida y luego se cayó
	conexionRechazada                            // Atlas Madre rechazó las credenciales
	conexionExpirada                             // Atlas Madre informa que el TTL venció
	conexionRevocada                             // Atlas Madre revocó el nodo
	conexionDuplicada                            // otra instancia del mismo nodo ocupó nuestro sitio
)

var logger = log.New(os.Stdout, "", log.LstdFlags)

// TTL: el plazo local arranca al lanzar el .exe; Atlas Madre cuenta desde la compilación.
// El auth_ok trae su plazo; vale el más corto de los dos.
var (
	expiraMu    sync.Mutex
	expiraEn    time.Time
	expiraTimer *time.Timer
)

func programarExpiracion(cuando time.Time, motivo string) {
	if cuando.IsZero() {
		return
	}
	expiraMu.Lock()
	defer expiraMu.Unlock()
	if !expiraEn.IsZero() && !cuando.Before(expiraEn.Add(-2*time.Second)) {
		return // ya hay un plazo igual o más corto
	}
	expiraEn = cuando
	if expiraTimer != nil {
		expiraTimer.Stop()
	}
	restante := time.Until(cuando)
	if restante < 0 {
		restante = 0
	}
	logger.Printf("[Sentinel] ⏱️ Modo temporal: expira el %s (en %s) — %s", cuando.Format("2006-01-02 15:04:05"), restante.Round(time.Second), motivo)
	expiraTimer = time.AfterFunc(restante, func() {
		apagar("el tiempo de vida (TTL) del nodo temporal ha expirado; este ejecutable ya no sirve", AutoStart == "true")
	})
}

// Todo lo que Atlas deja en el equipo está en `~/.atlas`: workspace, mcps y sentinel.
// Borrar esa carpeta lo elimina todo.
func carpetaAtlas() string {
	home, err := os.UserHomeDir()
	if err != nil || home == "" {
		return ""
	}
	return filepath.Join(home, ".atlas")
}

func carpetaSentinel() string {
	base := carpetaAtlas()
	if base == "" {
		return ""
	}
	return filepath.Join(base, "sentinel")
}

func rutaInstalacion() string {
	dir := carpetaSentinel()
	if dir == "" {
		return ""
	}
	return filepath.Join(dir, "atlas-sentinel.exe")
}

// Perfil del navegador: `~/.atlas/navegador`. Si no se puede mudar desde `.atlas_navegador`
// (dentro del workspace), se usa esa carpeta anterior.
func carpetaDelNavegadorAnterior() string {
	return filepath.Join(DefaultWorkspaceDir, ".atlas_navegador")
}

func carpetaDelNavegador() string {
	base := carpetaAtlas()
	if base == "" {
		return carpetaDelNavegadorAnterior()
	}
	nueva := filepath.Join(base, "navegador")
	if !esCarpeta(nueva) && esCarpeta(carpetaDelNavegadorAnterior()) {
		return carpetaDelNavegadorAnterior()  // mientras no se pueda mudar el perfil anterior
	}
	return nueva
}

func mudarPerfilDelNavegador() []string {
	base := carpetaAtlas()
	if base == "" {
		return nil
	}
	vieja, nueva := carpetaDelNavegadorAnterior(), filepath.Join(base, "navegador")
	movido, err := mudar(vieja, nueva)
	switch {
	case movido:
		return []string{fmt.Sprintf("Perfil del navegador mudado a %s (antes dentro del workspace).", nueva)}
	case err != nil:
		return []string{fmt.Sprintf("No se pudo mudar el perfil del navegador a %s (%v); se sigue usando el de siempre. "+
			"Suele ser el navegador de Atlas abierto: ciérralo y al próximo arranque se muda solo.", nueva, err)}
	case esCarpeta(vieja) && esCarpeta(nueva):
		return []string{fmt.Sprintf("Quedó un perfil antiguo del navegador en %s; ya no se usa y se puede borrar.", vieja)}
	}
	return nil
}

// Ruta anterior del Sentinel (%APPDATA%/AtlasSentinel), solo para mudar sus ficheros.
// No se escribe en ella.
func carpetaSentinelAnterior() string {
	if appData := os.Getenv("APPDATA"); appData != "" {
		return filepath.Join(appData, "AtlasSentinel")
	}
	home, err := os.UserHomeDir()
	if err != nil || home == "" {
		return ""
	}
	return filepath.Join(home, ".atlas", "AtlasSentinel")
}

// Mueve `origen` a `destino` solo si el destino no existe; nunca mezcla dos carpetas.
// Devuelve si se movió de verdad.
func mudar(origen, destino string) (bool, error) {
	if origen == "" || destino == "" {
		return false, nil
	}
	if _, err := os.Stat(origen); err != nil {
		return false, nil // no hay nada que mudar
	}
	if _, err := os.Stat(destino); err == nil {
		return false, nil // ya existe: no se mezcla a ciegas
	}
	if err := os.MkdirAll(filepath.Dir(destino), 0755); err != nil {
		return false, err
	}
	if err := os.Rename(origen, destino); err != nil {
		return false, err
	}
	return true, nil
}

// Decide la carpeta de trabajo y muda la vieja; devuelve los avisos.
// Corre antes del log, así que no escribe en él. Si falla, se usa la vieja.
func carpetasDeTrabajo(homeDir string) (string, []string) {
	var avisos []string
	nuevo := filepath.Join(homeDir, ".atlas", "workspace")
	viejo := filepath.Join(homeDir, "AtlasWorkspace")

	if movido, err := mudar(viejo, nuevo); movido {
		avisos = append(avisos, fmt.Sprintf("Carpeta de trabajo mudada a %s (antes %s).", nuevo, viejo))
	} else if err != nil {
		if _, errViejo := os.Stat(viejo); errViejo == nil {
			avisos = append(avisos, fmt.Sprintf("No se pudo mudar %s a %s (%v); se sigue trabajando en la de siempre. "+
				"Suele ser una ventana del navegador de Atlas abierta: ciérrala y al próximo arranque se muda sola.", viejo, nuevo, err))
			return viejo, avisos
		}
	}

	// Comprueba que la ruta exista y sea una carpeta: un fichero con ese nombre no vale.
	nuevaVale, viejaVale := esCarpeta(nuevo), esCarpeta(viejo)
	if !nuevaVale && viejaVale {
		return viejo, avisos
	}
	if nuevaVale && viejaVale {
		// `mudar` no mezcla carpetas. Si la nueva ya tiene contenido, el trabajo de la
		// anterior se queda sin mover y se avisa al usuario.
		avisos = append(avisos, fmt.Sprintf("Quedo trabajo en la carpeta anterior %s: no se mezcla solo con %s. "+
			"Muevelo tu si lo necesitas.", viejo, nuevo))
	}
	if !nuevaVale {
		if _, err := os.Stat(nuevo); err == nil {
			avisos = append(avisos, fmt.Sprintf("%s existe pero NO es una carpeta: quitalo de ahi o Atlas no "+
				"podra guardar nada en la PC.", nuevo))
		}
	}
	return nuevo, avisos
}

func esCarpeta(ruta string) bool {
	info, err := os.Stat(ruta)
	return err == nil && info.IsDir()
}

// Muda también el log del Sentinel. El ejecutable no: `configurarInicioAutomatico`
// lo reinstala en `rutaInstalacion()` y rehace la tarea con `/F`.
func mudarCarpetaDelSentinel() []string {
	var avisos []string
	viejo, nuevo := carpetaSentinelAnterior(), carpetaSentinel()
	if viejo == "" || nuevo == "" {
		return avisos
	}
	if movido, err := mudar(filepath.Join(viejo, "sentinel.log"), filepath.Join(nuevo, "sentinel.log")); movido {
		avisos = append(avisos, fmt.Sprintf("Log del Sentinel mudado a %s.", nuevo))
	} else if err != nil {
		avisos = append(avisos, fmt.Sprintf("No se pudo mudar el log a %s (%v); se escribe igualmente en la carpeta nueva.", nuevo, err))
	}
	return avisos
}

// Solo la copia instalada puede retirar la tarea programada. Otros .exe, aunque
// comparten nombre de tarea, no deben borrar el autoarranque vigente.
func esLaCopiaInstalada() bool {
	exePath, err := os.Executable()
	if err != nil {
		return false
	}
	dest := rutaInstalacion()
	return dest != "" && strings.EqualFold(filepath.Clean(exePath), filepath.Clean(dest))
}

func apagar(motivo string, retirarAutoarranque bool) {
	logger.Printf("[Sentinel] 🛑 Finalizando: %s.", motivo)
	if retirarAutoarranque && runtime.GOOS == "windows" {
		if esLaCopiaInstalada() {
			// Elimina las dos tareas, la vigía primero. Si la vigía sobreviviera, relanzaría
			// el nodo en cinco minutos.
			for _, tarea := range []string{tareaVigia, tareaProgramada} {
				if err := sinConsola(exec.Command("schtasks", "/Delete", "/TN", tarea, "/F")).Run(); err == nil {
					logger.Printf("[Sentinel] Autoarranque retirado (tarea %s eliminada).", tarea)
				}
			}
		} else {
			logger.Printf("[Sentinel] Esta copia no es la instalada en %s: el autoarranque no se toca.", rutaInstalacion())
		}
	}
	// Detiene el navegador antes de salir. Si sobreviviera, quedaría con el perfil
	// bloqueado y browser_start no podría abrir otro.
	detenerNavegadorSilencioso()
	os.Exit(0)
}

func configurarLog() string {
	// Cada línea también va al marcador de la ventana (marcador.go), que es lo único
	// visible cuando no hay consola.
	consola := nuevoEscritorSilencioso(os.Stdout)
	logger = log.New(io.MultiWriter(marcador, consola), "", log.LstdFlags)
	dir := carpetaSentinel()
	if dir == "" {
		return ""
	}
	if err := os.MkdirAll(dir, 0755); err != nil {
		return ""
	}
	ruta := filepath.Join(dir, "sentinel.log")
	rot := &escritorLogRotativo{ruta: ruta}
	if !rot.abrir() {
		return ""
	}
	// El fichero va primero en el MultiWriter: un error de stdout no debe dejar el
	// log en blanco.
	logger = log.New(io.MultiWriter(rot, marcador, consola), "", log.LstdFlags)

	// Sin consola, un pánico de Go se perdería. Por eso la traza se escribe en
	// sentinel_fallos.log, junto al log.
	if f, err := os.OpenFile(filepath.Join(dir, "sentinel_fallos.log"), os.O_CREATE|os.O_APPEND|os.O_WRONLY, 0644); err == nil {
		debug.SetCrashOutput(f, debug.CrashOptions{})
		f.Close()
	}
	return ruta
}

// Rota el log al superar maxLogBytes en cualquier momento, no solo al arrancar.
type escritorLogRotativo struct {
	mu   sync.Mutex
	ruta string
	f    *os.File
	n    int64
}

func (w *escritorLogRotativo) abrir() bool {
	f, err := os.OpenFile(w.ruta, os.O_CREATE|os.O_APPEND|os.O_WRONLY, 0644)
	if err != nil {
		return false
	}
	w.f = f
	if st, err := f.Stat(); err == nil {
		w.n = st.Size()
	}
	return true
}

func (w *escritorLogRotativo) Write(p []byte) (int, error) {
	w.mu.Lock()
	defer w.mu.Unlock()
	if w.f == nil {
		return len(p), nil
	}
	if w.n+int64(len(p)) > maxLogBytes {
		w.f.Close()
		w.f = nil
		os.Remove(w.ruta + ".1")
		if err := os.Rename(w.ruta, w.ruta+".1"); err != nil {
			// Si no se puede renombrar porque otra instancia tiene el fichero abierto, se
			// sigue escribiendo en el mismo.
			w.abrir()
		} else if f, err := os.OpenFile(w.ruta, os.O_CREATE|os.O_TRUNC|os.O_WRONLY, 0644); err == nil {
			w.f = f
			w.n = 0
		}
		if w.f == nil {
			return len(p), nil
		}
	}
	n, _ := w.f.Write(p)
	w.n += int64(n)
	return len(p), nil
}

// Escribe en la consola sin bloquear: log.Logger mantiene su mutex mientras escribe.
// Si la cola de escritura se llena, la línea se descarta.
type escritorSilencioso struct{ cola chan []byte }

func nuevoEscritorSilencioso(w io.Writer) escritorSilencioso {
	e := escritorSilencioso{cola: make(chan []byte, 256)}
	go func() {
		for p := range e.cola {
			w.Write(p)
		}
	}()
	return e
}

func (s escritorSilencioso) Write(p []byte) (int, error) {
	// Copia obligatoria: `log` reutiliza su buffer en cuanto Write vuelve.
	copia := append([]byte(nil), p...)
	select {
	case s.cola <- copia:
	default: // consola pausada o lenta: esa línea se pierde, el proceso no
	}
	return len(p), nil
}

func conJitter(d time.Duration) time.Duration {
	return time.Duration(float64(d) * (0.8 + 0.4*rand.Float64()))
}

// `ServerURL` admite varias direcciones separadas por comas; se prueban en orden.
// Son varias porque cambian entre redes, reinicios y túneles.
var urlEnUso = ""

func direccionesMadre() []string {
	var salida []string
	for _, trozo := range strings.Split(ServerURL, ",") {
		d := strings.TrimSpace(trozo)
		if d != "" && strings.HasPrefix(strings.ToLower(d), "ws") {
			salida = append(salida, d)
		}
	}
	return salida
}

// Prueba primero la dirección que funcionó la última vez, para no pagar esperas
// en el caso normal.
func direccionesPorProbar() []string {
	direcciones := direccionesMadre()
	if urlEnUso == "" {
		return direcciones
	}
	orden := []string{urlEnUso}
	for _, d := range direcciones {
		if d != urlEnUso {
			orden = append(orden, d)
		}
	}
	return orden
}

// Último recurso: equipos en línea de Tailscale, si ninguna dirección responde.
// Las credenciales van solo tras aceptar el WebSocket del túnel de Atlas.

// Máximo de equipos de la VPN que se prueban. Cada uno que no responde cuesta
// hasta 20 s de espera.
const maxDescubiertas = 6

// Ruta del programa de Tailscale: primero `LookPath` y después rutas fijas, porque
// el instalador de Windows no lo deja en el PATH del usuario.
func rutaTailscale() string {
	if p, err := exec.LookPath("tailscale"); err == nil {
		return p
	}
	for _, p := range []string{
		`C:\Program Files\Tailscale\tailscale.exe`,
		`C:\Program Files (x86)\Tailscale\tailscale.exe`,
		"/usr/bin/tailscale",
		"/usr/local/bin/tailscale",
		"/Applications/Tailscale.app/Contents/MacOS/Tailscale",
	} {
		if info, err := os.Stat(p); err == nil && !info.IsDir() {
			return p
		}
	}
	return ""
}

// Direcciones de los equipos en línea de la VPN, con el mismo esquema, puerto y
// ruta que las selladas. Solo cambia la máquina a la que se llama.
func direccionesDescubiertas() []string {
	binario := rutaTailscale()
	if binario == "" {
		return nil
	}
	selladas := direccionesMadre()
	if len(selladas) == 0 {
		return nil
	}
	plantilla, err := url.Parse(selladas[0])
	if err != nil || plantilla.Host == "" {
		return nil
	}
	puerto := plantilla.Port()
	if puerto == "" {
		puerto = "8000"
	}

	ctx, cancel := context.WithTimeout(context.Background(), 8*time.Second)
	defer cancel()
	salida, err := sinConsola(exec.CommandContext(ctx, binario, "status", "--json")).Output()
	if err != nil {
		return nil
	}
	var estado struct {
		Peer map[string]struct {
			TailscaleIPs []string `json:"TailscaleIPs"`
			Online       bool     `json:"Online"`
		} `json:"Peer"`
	}
	if err := json.Unmarshal(salida, &estado); err != nil {
		return nil
	}

	var ips []string
	for _, par := range estado.Peer {
		if !par.Online {
			continue
		}
		for _, ip := range par.TailscaleIPs {
			if strings.Contains(ip, ":") {
				continue // IPv6: del mismo equipo ya entra la v4
			}
			ips = append(ips, ip)
			break
		}
	}
	// Ordena las IPs: el recorrido de un map de Go cambia en cada vuelta, y así cada
	// arranque prueba en el mismo orden.
	sort.Strings(ips)

	yaSellada := map[string]bool{}
	for _, d := range selladas {
		yaSellada[d] = true
	}
	var candidatas []string
	for _, ip := range ips {
		copia := *plantilla
		copia.Host = net.JoinHostPort(ip, puerto)
		d := copia.String()
		if yaSellada[d] {
			continue // ya se probo en la vuelta de las selladas
		}
		candidatas = append(candidatas, d)
		if len(candidatas) >= maxDescubiertas {
			break
		}
	}
	return candidatas
}

func main() {
	// Evita que un clic en la consola congele el Sentinel (ver consola_windows.go).
	desactivarSeleccionDeConsola()

	hostname, _ := os.Hostname()
	if hostname == "" {
		hostname = "PC-Desconocida"
	}

	homeDir, err := os.UserHomeDir()
	if err != nil || homeDir == "" {
		homeDir = "."
	}
	// Mudar antes de crear carpetas. Usar `var`, no `:=`: con `:=` el DefaultWorkspaceDir
	// local taparía el del paquete y navegador.go se quedaría sin ruta.
	var avisosMudanza []string
	DefaultWorkspaceDir, avisosMudanza = carpetasDeTrabajo(homeDir)
	avisosMudanza = append(avisosMudanza, mudarCarpetaDelSentinel()...)
	avisosMudanza = append(avisosMudanza, mudarPerfilDelNavegador()...)
	DefaultMCPsDir = filepath.Join(homeDir, ".atlas", "mcps")

	os.MkdirAll(DefaultWorkspaceDir, 0755)
	os.MkdirAll(DefaultMCPsDir, 0755)

	rutaLog := configurarLog()
	for _, aviso := range avisosMudanza {
		logger.Printf("[Sentinel] 📁 %s", aviso)
	}
	logger.Printf("[Sentinel] 📁 Carpeta de trabajo: %s", DefaultWorkspaceDir)

	if MotherID == "" || AuthSecret == "" || len(direccionesMadre()) == 0 {
		const sinSellar = "Este ejecutable no fue generado por Atlas Madre (no lleva servidor ni credenciales selladas). Pídele a Atlas el ejecutable de conexión."
		logger.Println("[Sentinel] ⛔ " + sinSellar)
		// Sin consola nadie vería el mensaje: se muestra en un cuadro.
		avisarAlUsuario("Atlas Sentinel", sinSellar)
		os.Exit(2)
	}

	if !asegurarInstanciaUnica() {
		// Si ya hay otra copia, esta se cierra. La ventana solo se muestra si la abrió el
		// usuario, porque la vigía relanza el .exe cada 5 minutos.
		if avisarALaOtraCopia() {
			logger.Printf("[Sentinel] Ya había un Atlas Sentinel de este nodo abierto: se trae su ventana al frente.")
		}
		logger.Printf("[Sentinel] ⚠️ Ya hay otro Atlas Sentinel de este mismo nodo en ejecución en esta PC. Esta copia se cierra; la otra sigue conectada.")
		os.Exit(0)
	}

	// La ventana sustituye a la consola (ventana_windows.go). Va tras la comprobación
	// de instancia única, para que la copia sobrante no la abra.
	marcador.presentarse(hostname, rutaLog)
	abrirVentana()

	logger.Println("==================================================")
	logger.Printf("   🛡️ ATLAS SENTINEL - NODO REMOTO (%s)", strings.ToUpper(NodeType))
	logger.Printf("   Dispositivo: %s | SO: %s/%s", hostname, runtime.GOOS, runtime.GOARCH)
	if rutaLog != "" {
		logger.Printf("   Log: %s", rutaLog)
	}
	logger.Println("==================================================")

	ttlSec, _ := strconv.Atoi(TTLSeconds)
	if NodeType == "temporal" && ttlSec > 0 {
		programarExpiracion(time.Now().Add(time.Duration(ttlSec)*time.Second), "plazo sellado en el ejecutable")
	}

	if AutoStart == "true" && runtime.GOOS == "windows" {
		configurarInicioAutomatico()
	}

	backoff := backoffInicial
	fallosAuth := 0
	for {
		res, err := conectarConMadre(hostname)
		// `sesionDesde` lo fija la conexión actual al recibir auth_ok. No se arrastra de
		// una conexión anterior.
		rapido := res == conexionAutenticada && !sesionDesde.IsZero() && time.Since(sesionDesde) >= sesionEstable
		switch res {
		case conexionAutenticada:
			fallosAuth = 0
			backoff = backoffInicial
			if rapido {
				logger.Printf("[Sentinel] Conexión perdida (%v) tras %s en pie. Reintentando en %s...",
					err, time.Since(sesionDesde).Round(time.Second), reintentoRapido)
			} else {
				logger.Printf("[Sentinel] Conexión perdida (%v). Reintentando en %s...", err, backoff)
			}
		case conexionRechazada:
			fallosAuth++
			logger.Printf("[Sentinel] ⛔ Atlas Madre no reconoce este nodo (%d/%d): %v", fallosAuth, maxFallosAuth, err)
			if fallosAuth >= maxFallosAuth {
				if NodeType == "temporal" {
					apagar("credenciales rechazadas de forma persistente: este ejecutable temporal ya no es válido", false)
				}
				// Un nodo permanente no se desinstala por un rechazo genérico. Solo se apaga si el
				// servidor responde revoked=true.
				if fallosAuth == maxFallosAuth {
					logger.Printf("[Sentinel] ⚠️ Atlas Madre sigue sin reconocer este nodo. Puede haber perdido su registro de nodos. Se seguirá intentando cada %s sin tocar el autoarranque; si el nodo fue revocado, Atlas Madre lo indicará y este ejecutable se cerrará solo.", backoffMaximo)
				}
				backoff = backoffMaximo
			}
		case conexionExpirada:
			apagar("Atlas Madre informa que el tiempo de vida de este nodo expiró", AutoStart == "true")
		case conexionRevocada:
			apagar("Atlas Madre revocó este nodo", AutoStart == "true")
		case conexionDuplicada:
			// Si otra instancia ya está conectada, esta se retira sin tocar el autoarranque.
			// Si no, las dos se expulsarían por turnos.
			apagar("otra instancia de este mismo Sentinel se conectó a Atlas Madre; esta copia se retira", false)
		default:
			logger.Printf("[Sentinel] No se pudo conectar (%v). Reintentando en %s...", err, backoff)
		}
		espera := conJitter(backoff)
		if rapido {
			espera = conJitter(reintentoRapido)
		}
		marcador.caido(err, espera, res == conexionRechazada)
		time.Sleep(espera)
		// Tras un reintento rápido, el retroceso no se reinicia. Si tampoco conecta, se
		// espera como en una caída normal.
		if !rapido {
			backoff *= 2
			if backoff > backoffMaximo {
				backoff = backoffMaximo
			}
		}
	}
}

// Instante de la última autenticación. Solo lo tocan conectarConMadre y el bucle
// de main, que corren en la misma goroutine.
var sesionDesde time.Time

func conectarConMadre(hostname string) (resultadoConexion, error) {
	ctx, cancel := context.WithCancel(context.Background())
	defer cancel()
	// Las sesiones CDP mueren con el túnel que las abrió: su escritor usa ese socket.
	// El navegador sigue abierto; Atlas reabre sesiones al reconectar.
	defer cerrarTodasLasSesionesCDP()

	var conn *websocket.Conn
	var err error
	probar := func(lista []string) bool {
		for _, direccion := range lista {
			logger.Printf("[Sentinel] 🌐 Conectando de forma saliente a Atlas Madre: %s", direccion)
			marcador.conectando(direccion)
			dialCtx, cancelDial := context.WithTimeout(ctx, 20*time.Second)
			conn, _, err = websocket.Dial(dialCtx, direccion, &websocket.DialOptions{})
			cancelDial()
			if err == nil {
				urlEnUso = direccion
				return true
			}
			if len(lista) > 1 {
				logger.Printf("[Sentinel]    no respondio (%v); probando la siguiente", err)
			}
		}
		return false
	}
	if !probar(direccionesPorProbar()) {
		// Si ninguna dirección sellada responde, se pregunta a la VPN por equipos en línea
		// antes de rendirse.
		if descubiertas := direccionesDescubiertas(); len(descubiertas) > 0 {
			logger.Printf("[Sentinel] 🔎 Ninguna direccion sellada respondio; la VPN da %d equipo(s) en linea, se prueban.", len(descubiertas))
			probar(descubiertas)
		}
	}
	if err != nil || conn == nil {
		return conexionCaida, fmt.Errorf("error al conectar: %w", err)
	}
	defer conn.Close(websocket.StatusNormalClosure, "desconectando")
	conn.SetReadLimit(limiteLecturaBytes)

	software := detectarSoftwareInstalado()

	// Handshake de autenticación mutua
	handshake := map[string]interface{}{
		"type":    "node_auth",
		"node_id": MotherID,
		"token":   AuthSecret,
		"specs": map[string]interface{}{
			"name":          hostname,
			"os":            fmt.Sprintf("%s %s (%s)", runtime.GOOS, runtime.GOARCH, runtime.Version()),
			"software":      software,
			"workspace_dir": DefaultWorkspaceDir,
			"mcp_dir":       DefaultMCPsDir,
			// Capacidades del saludo, además de cmd_exec, file_op y mcp_call.
			// Sin `caps` se asume que no abre navegador. "oauth_google" vincula cuentas Google.
			"caps": capacidadesDelSaludo(),
			// Estado del navegador de Atlas en esta PC, si sigue abierto de antes. Atlas se
			// reinicia más a menudo que este ejecutable y, sin esto, no lo sabría.
			"navegador": estadoNavegadorParaSaludo(),
			// Número de monitores del equipo, para decidir dónde proyectar.
			"pantallas": numeroDePantallas(),
			// Si el nodo está confinado a su workspace. Es independiente del tipo:
			// un temporal puede no estar confinado y un permanente podría estarlo.
			"confinado": estaConfinado(),
		},
	}

	rawAuth, _ := json.Marshal(handshake)
	wctx, cancelW := context.WithTimeout(ctx, timeoutEscrito)
	err = conn.Write(wctx, websocket.MessageText, rawAuth)
	cancelW()
	if err != nil {
		return conexionCaida, fmt.Errorf("error enviando handshake: %w", err)
	}

	// Leer respuesta del handshake (con plazo: un servidor colgado no debe bloquearnos)
	rctx, cancelR := context.WithTimeout(ctx, 15*time.Second)
	_, rawResp, err := conn.Read(rctx)
	cancelR()
	if err != nil {
		return conexionCaida, fmt.Errorf("error leyendo confirmación de auth: %w", err)
	}

	var authResp map[string]interface{}
	json.Unmarshal(rawResp, &authResp)

	switch authResp["type"] {
	case "auth_ok":
		sesionDesde = time.Now()
	case "auth_error":
		// Atlas Madre distingue el rechazo transitorio («no te conozco»: registro
		// perdido o despliegue nuevo) del definitivo (revocado o expirado).
		if revocado, ok := authResp["revoked"].(bool); ok && revocado {
			return conexionRevocada, fmt.Errorf("%v", authResp["message"])
		}
		return conexionRechazada, fmt.Errorf("%v", authResp["message"])
	default:
		return conexionCaida, fmt.Errorf("respuesta inesperada al handshake: %s", strings.TrimSpace(string(rawResp)))
	}

	// Adoptar el plazo que fija Atlas Madre (más fiable que el reloj local).
	if v, ok := authResp["ttl_restante_seg"].(float64); ok && v > 0 {
		programarExpiracion(time.Now().Add(time.Duration(v*float64(time.Second))), "plazo fijado por Atlas Madre")
	} else if v, ok := authResp["expires_at"].(float64); ok && v > 0 {
		programarExpiracion(time.Unix(int64(v), 0), "plazo fijado por Atlas Madre")
	}

	// El apodo lo guarda Atlas Madre y se adopta tal cual llega, también si
	// está vacío (sin apodo). Puede cambiar en vivo con un mensaje {"type":"apodo"}.
	if apodo, ok := authResp["apodo"].(string); ok {
		fijarApodo(apodo)
	}

	// wss usa TLS; ws va en texto claro (solo válido en una LAN de confianza).
	cifrado := strings.HasPrefix(strings.ToLower(urlEnUso), "wss://")
	if cifrado {
		logger.Println("[Sentinel] 🟢 Enlace autenticado y cifrado (TLS) establecido con Atlas Madre.")
	} else {
		logger.Println("[Sentinel] 🟡 Enlace autenticado establecido con Atlas Madre SIN cifrado (ws://). Úsalo solo en red local de confianza.")
	}
	marcador.conectado(urlEnUso, cifrado)

	var writeMu sync.Mutex
	enviarJSON := func(msg OutboundMessage) (err error) {
		writeMu.Lock()
		defer writeMu.Unlock()
		data, err := json.Marshal(msg)
		if err != nil {
			return err
		}
		// Todo lo que sale pasa por aquí. El marcador cierra cada call_response con el `ok`
		// que recibe Atlas; si el túnel cayó antes, no llega nada.
		defer func() { marcador.sale(msg, len(data), err) }()
		// El plazo crece 1 s por cada 100 KB, con tope de 120 s.
		// Fragmentos de 64 KB para que los pong de control puedan intercalarse.
		plazo := timeoutEscrito + time.Duration(len(data)/(100*1024))*time.Second
		if plazo > 120*time.Second {
			plazo = 120 * time.Second
		}
		wctx, cancelW := context.WithTimeout(ctx, plazo)
		defer cancelW()
		const trozo = 64 * 1024
		if len(data) <= trozo {
			return conn.Write(wctx, websocket.MessageText, data)
		}
		w, err := conn.Writer(wctx, websocket.MessageText)
		if err != nil {
			return err
		}
		for ini := 0; ini < len(data); ini += trozo {
			fin := ini + trozo
			if fin > len(data) {
				fin = len(data)
			}
			if _, err := w.Write(data[ini:fin]); err != nil {
				w.Close()
				return err
			}
		}
		return w.Close()
	}

	// La vuelta de Google puede llegar con el túnel ya caído. Sale por el túnel vigente;
	// la que no tuvo acuse de Atlas se reenvía.
	fijarEnlaceConMadre(enviarJSON)
	defer fijarEnlaceConMadre(nil)

	var ultimaLectura atomic.Int64
	ultimaLectura.Store(time.Now().UnixNano())

	// Ping cada 10 s y vigilancia del silencio. Si no llega nada en `silencioMaximo`
	// o el ping no se escribe, se cancela el contexto y sale el Read().
	go func() {
		ticker := time.NewTicker(intervaloPing)
		defer ticker.Stop()
		for {
			select {
			case <-ctx.Done():
				return
			case <-ticker.C:
				silencio := time.Since(time.Unix(0, ultimaLectura.Load()))
				if silencio > silencioMaximo {
					logger.Printf("[Sentinel] ⚠️ Sin señales de Atlas Madre desde hace %s. Reconectando.", silencio.Round(time.Second))
					cancel()
					return
				}
				if err := enviarJSON(OutboundMessage{Type: "ping"}); err != nil {
					logger.Printf("[Sentinel] ⚠️ No se pudo enviar el latido (%v). Reconectando.", err)
					cancel()
					return
				}
			}
		}
	}()

	for {
		_, rawMsg, err := conn.Read(ctx)
		if err != nil {
			return clasificarCierre(err), err
		}
		ultimaLectura.Store(time.Now().UnixNano())

		var inMsg InboundMessage
		if err := json.Unmarshal(rawMsg, &inMsg); err != nil {
			continue
		}
		// Marca la tarea como «en curso» antes de despachar: su respuesta no puede
		// salir antes.
		marcador.llega(inMsg, len(rawMsg))

		switch inMsg.Type {
		case "ping":
			enviarJSON(OutboundMessage{Type: "pong"})

		case "pong":
			// Latido: la lectura ya quedó registrada en ultimaLectura.

		case "cmd_exec":
			go ejecutarComando(inMsg.CallID, inMsg.Payload, enviarJSON)

		case "file_op":
			go ejecutarOperacionArchivo(inMsg.CallID, inMsg.Payload, enviarJSON)

		case "mcp_call":
			go ejecutarMCPLocal(inMsg.CallID, inMsg.Payload, enviarJSON)

		case "browser_start":
			go iniciarNavegador(inMsg.CallID, inMsg.Payload, enviarJSON)

		case "browser_stop":
			go detenerNavegador(inMsg.CallID, enviarJSON)

		case "cdp_open":
			go abrirSesionCDP(inMsg.CallID, inMsg.Payload, enviarJSON)

		case "cdp_frame":
			// Sin goroutine a propósito: Playwright necesita que las tramas CDP lleguen
			// en el orden en que se enviaron.
			tramaCDP(inMsg.CallID, inMsg.Message)

		case "cdp_close":
			cerrarSesionCDP(inMsg.CallID)

		case "oauth_vincular":
			// Vincula una cuenta de Google desde el navegador de la PC. Responde enseguida;
			// la vuelta sale después como oauth_codigo.
			go iniciarVinculacionGoogle(inMsg.CallID, inMsg.Payload, enviarJSON)

		case "oauth_resultado":
			resultadoVinculacionGoogle(inMsg.Payload)

		case "oauth_cancelar":
			// Va con `go`: cerrar el oyente espera a sus peticiones en curso.
			go cancelarVinculacionGoogle(inMsg.Payload)

		case "aviso":
			// Avisos de Atlas Madre para la consola de esta PC (por ejemplo, la carpeta
			// activa). No se contesta. Un ejecutable anterior ignora el tipo desconocido.
			var aviso struct {
				Texto string `json:"texto"`
			}
			if json.Unmarshal(inMsg.Payload, &aviso) == nil && aviso.Texto != "" {
				logger.Printf("[Sentinel] %s", aviso.Texto)
			}

		case "apodo":
			// Cambio de apodo en vivo, sin reconectar. No se contesta. Un ejecutable
			// anterior ignora el tipo y conserva el apodo del auth_ok.
			var ap struct {
				Apodo string `json:"apodo"`
			}
			if json.Unmarshal(inMsg.Payload, &ap) == nil {
				fijarApodo(ap.Apodo)
				if ap.Apodo == "" {
					logger.Printf("[Sentinel] Este equipo se quedó sin apodo.")
				} else {
					logger.Printf("[Sentinel] Este equipo ahora se llama «%s».", ap.Apodo)
				}
			}

		case "node_expired":
			return conexionExpirada, errors.New(inMsg.Message)

		case "kill_node":
			apagar("orden de apagado recibida de Atlas Madre", false)
		}
	}
}

// Motivo de cierre de Atlas Madre:
// reconectar (caída normal) o apagarse (revocado / expirado).
func clasificarCierre(err error) resultadoConexion {
	var ce websocket.CloseError
	if errors.As(err, &ce) {
		motivo := strings.ToLower(ce.Reason)
		switch {
		case strings.Contains(motivo, "revocado"):
			return conexionRevocada
		case strings.Contains(motivo, "ttl_expired"), strings.Contains(motivo, "expirad"):
			return conexionExpirada
		case strings.Contains(motivo, "duplicate"), strings.Contains(motivo, "sustituido"):
			return conexionDuplicada
		}
	}
	return conexionAutenticada
}

func detectarSoftwareInstalado() []string {
	var soft []string

	blenderRutas := []string{
		`C:\Program Files\Blender Foundation\Blender 4.2\blender.exe`,
		`C:\Program Files\Blender Foundation\Blender 4.1\blender.exe`,
		`C:\Program Files\Blender Foundation\Blender 4.0\blender.exe`,
		`C:\Program Files\Blender Foundation\Blender 3.6\blender.exe`,
	}
	for _, r := range blenderRutas {
		if _, err := os.Stat(r); err == nil {
			soft = append(soft, "Blender (Instalado)")
			break
		}
	}

	ptRutas := []string{
		`C:\Program Files\Cisco Packet Tracer 8.2.2\bin\PacketTracer.exe`,
		`C:\Program Files\Cisco Packet Tracer 8.2.1\bin\PacketTracer.exe`,
		`C:\Program Files\Cisco Packet Tracer 8.2\bin\PacketTracer.exe`,
		`C:\Program Files\Cisco Packet Tracer 8.1\bin\PacketTracer.exe`,
		`C:\Program Files\Cisco Packet Tracer\bin\PacketTracer.exe`,
	}
	for _, r := range ptRutas {
		if _, err := os.Stat(r); err == nil {
			soft = append(soft, "Cisco Packet Tracer (Instalado)")
			break
		}
	}

	// Rutas de PowerPoint. Con Click-to-Run (Office 2016+) la ruta incluye
	// `root\OfficeNN`; las rutas sin `root` son de instalaciones MSI antiguas.
	pptRutas := []string{
		`C:\Program Files\Microsoft Office\root\Office16\POWERPNT.EXE`,
		`C:\Program Files (x86)\Microsoft Office\root\Office16\POWERPNT.EXE`,
		`C:\Program Files\Microsoft Office\Office16\POWERPNT.EXE`,
		`C:\Program Files (x86)\Microsoft Office\Office16\POWERPNT.EXE`,
		`C:\Program Files\Microsoft Office\root\Office15\POWERPNT.EXE`,
		`C:\Program Files (x86)\Microsoft Office\root\Office15\POWERPNT.EXE`,
	}
	for _, r := range pptRutas {
		if _, err := os.Stat(r); err == nil {
			soft = append(soft, "Microsoft PowerPoint (Instalado)")
			break
		}
	}

	// VLC, para proyectar vídeo a pantalla completa cuando no es una diapositiva.
	vlcRutas := []string{
		`C:\Program Files\VideoLAN\VLC\vlc.exe`,
		`C:\Program Files (x86)\VideoLAN\VLC\vlc.exe`,
	}
	for _, r := range vlcRutas {
		if _, err := os.Stat(r); err == nil {
			soft = append(soft, "VLC (Instalado)")
			break
		}
	}

	if path, err := exec.LookPath("python"); err == nil {
		soft = append(soft, fmt.Sprintf("Python (%s)", filepath.Base(path)))
	}

	if _, err := exec.LookPath("node"); err == nil {
		soft = append(soft, "Node.js (Instalado)")
	}

	if _, err := exec.LookPath("git"); err == nil {
		soft = append(soft, "Git (Instalado)")
	}

	// Navegador que abriría browser_start; es el que Atlas anuncia como manejable
	// en la PC.
	if _, nombre := localizarNavegador(); nombre != "" {
		soft = append(soft, etiquetaNavegador(nombre)+" (Instalado)")
	}

	return soft
}

// Guarda como mucho `limite` bytes y cuenta lo descartado, para que una
// salida enorme no agote la memoria ni sature el túnel.
type escritorLimitado struct {
	buf      bytes.Buffer
	limite   int
	omitidos int64
}

func (w *escritorLimitado) Write(p []byte) (int, error) {
	resto := w.limite - w.buf.Len()
	if resto > 0 {
		if len(p) > resto {
			w.buf.Write(p[:resto])
			w.omitidos += int64(len(p) - resto)
		} else {
			w.buf.Write(p)
		}
	} else {
		w.omitidos += int64(len(p))
	}
	return len(p), nil
}

func (w *escritorLimitado) String() string {
	s := w.buf.String()
	if w.omitidos > 0 {
		s += fmt.Sprintf("\n... [salida truncada: %d bytes omitidos]", w.omitidos)
	}
	return s
}

// Relativo: dentro de `base`. En nodos confinados, nunca fuera de `base`.
func resolverDirectorio(pedido, base string) string {
	target := pedido
	if target == "" {
		return base
	}
	if !filepath.IsAbs(target) {
		target = filepath.Join(base, target)
	}
	target = filepath.Clean(target)
	if estaConfinado() && !dentroDe(target, base) {
		return base
	}
	if dirExists(target) {
		return target
	}
	return base
}

// Un timeout mata el árbol de procesos. exec.CommandContext solo mata al hijo directo,
// los nietos retendrían las tuberías y Wait() no volvería.
func prepararCancelacion(cmd *exec.Cmd) {
	cmd.WaitDelay = esperaTrasCancelar
	if runtime.GOOS == "windows" {
		cmd.Cancel = func() error {
			if cmd.Process == nil {
				return nil
			}
			pid := strconv.Itoa(cmd.Process.Pid)
			if err := sinConsola(exec.Command("taskkill", "/T", "/F", "/PID", pid)).Run(); err != nil {
				return cmd.Process.Kill()
			}
			return nil
		}
	}
}

var (
	reRutaConUnidad = regexp.MustCompile(`(?i)\b[a-z]:[\\/][^\s"'|&;<>()]*`)
	// Ruta de red UNC (servidor y recurso). Un patrón de PowerShell que solo
	// parece UNC no debe bloquear grep ni glob.
	reRutaUNC = regexp.MustCompile(`\\\\[\w.-]+\\`)
	rePadre   = regexp.MustCompile(`(^|[\s"'/\\=:(])\.\.([\\/"'\s)]|$)`)
	// Solo las variables que apuntan a carpetas del usuario o del sistema:
	// `$env:COMPUTERNAME` o `$env:PATH` son inofensivas.
	reEntornoUsuario = regexp.MustCompile(`(?i)(\$env:(userprofile|appdata|localappdata|homepath|homedrive|windir|systemroot|systemdrive|programfiles\w*|programdata|public|allusersprofile|onedrive\w*|temp|tmp)\b|%(userprofile|appdata|localappdata|homepath|homedrive|windir|systemroot|systemdrive|programfiles\w*|programdata|public|allusersprofile|onedrive\w*|temp|tmp)%|\$home\b|\[environment\]::|(^|[\s"'=])~[\\/])`)
	reVerbosSistema  = regexp.MustCompile(`(?i)(^|[\s;|&(])(schtasks|reg|reg\.exe|regedit|net\s+(user|localgroup|share)|shutdown|stop-computer|restart-computer|bcdedit|diskpart|format|vssadmin|cipher|takeown|icacls|wmic|powercfg|sc\.exe|sc\s+(create|config|delete|stop|start)|netsh|runas|set-mppreference|add-mppreference|set-itemproperty|new-itemproperty|remove-itemproperty|set-executionpolicy|invoke-webrequest\s+[^|]*-outfile\s+[a-z]:|start-process\s+[^|]*-verb\s+runas|sudo|su\s+-)(\s|$|\.exe)`)
	reRegistro       = regexp.MustCompile(`(?i)\b(hklm|hkcu|hkcr|hku|hkcc):`)
)

// Motivo por el que un comando no puede correr en un nodo confinado; "" si pasa.
// Las rutas con unidad solo se permiten dentro del workspace.
func comandoProhibidoEnTemporal(cmd string) string {
	if strings.TrimSpace(cmd) == "" {
		return ""
	}
	if reRutaUNC.MatchString(cmd) {
		return "no se permiten rutas de red (UNC)"
	}
	if rePadre.MatchString(cmd) {
		return "no se permite '..' (salir de la carpeta de trabajo)"
	}
	if m := reEntornoUsuario.FindString(cmd); m != "" {
		return fmt.Sprintf("no se permiten carpetas del usuario o del sistema (%s)", m)
	}
	if m := reRegistro.FindString(cmd); m != "" {
		return fmt.Sprintf("no se permite tocar el registro de Windows (%s)", m)
	}
	if m := reVerbosSistema.FindStringSubmatch(cmd); m != nil {
		return fmt.Sprintf("no se permiten comandos de administración del sistema (%s)", strings.TrimSpace(m[2]))
	}
	for _, ruta := range reRutaConUnidad.FindAllString(cmd, -1) {
		if !dentroDe(filepath.Clean(ruta), DefaultWorkspaceDir) {
			return fmt.Sprintf("la ruta %q queda fuera del workspace %s", ruta, DefaultWorkspaceDir)
		}
	}
	return ""
}

var interpretesPermitidosEnTemporal = map[string]bool{
	"python": true, "python3": true, "py": true, "node": true, "npx": true, "npm": true,
	"uv": true, "uvx": true, "deno": true, "bun": true, "pip": true,
}

// Confinado: el MCP es un intérprete conocido o un ejecutable del workspace o de MCPs,
// con argumentos y directorio que no salgan de ahí.
func mcpProhibidoEnTemporal(command string, args []string, workDir string) string {
	base := strings.ToLower(strings.TrimSuffix(filepath.Base(command), ".exe"))
	esRuta := strings.ContainsAny(command, `\/`)
	if esRuta {
		limpio := filepath.Clean(command)
		if !filepath.IsAbs(limpio) || (!dentroDe(limpio, DefaultWorkspaceDir) && !dentroDe(limpio, DefaultMCPsDir)) {
			return fmt.Sprintf("el ejecutable %q no está dentro del workspace ni de la carpeta de MCPs", command)
		}
	} else if !interpretesPermitidosEnTemporal[base] {
		return fmt.Sprintf("el comando %q no es un intérprete permitido en un nodo confinado", command)
	}
	if workDir != "" {
		wd := workDir
		if !filepath.IsAbs(wd) {
			wd = filepath.Join(DefaultWorkspaceDir, wd)
		}
		wd = filepath.Clean(wd)
		if !dentroDe(wd, DefaultWorkspaceDir) && !dentroDe(wd, DefaultMCPsDir) {
			return fmt.Sprintf("el directorio de trabajo %q queda fuera del workspace", workDir)
		}
	}
	for _, a := range args {
		if motivo := comandoProhibidoEnTemporal(a); motivo != "" {
			return "argumento no permitido: " + motivo
		}
	}
	return ""
}

// Relativo: bajo MCPs (libre) o el workspace (confinado). Confinado: solo dentro del
// workspace o de MCPs; una ruta absoluta del workspace se respeta.
func resolverDirectorioMCP(pedido string) string {
	base := DefaultMCPsDir
	if estaConfinado() {
		base = DefaultWorkspaceDir
	}
	if pedido == "" {
		return base
	}
	target := pedido
	if !filepath.IsAbs(target) {
		target = filepath.Join(base, target)
	}
	target = filepath.Clean(target)
	if estaConfinado() && !dentroDe(target, DefaultWorkspaceDir) && !dentroDe(target, DefaultMCPsDir) {
		return base
	}
	if dirExists(target) {
		return target
	}
	return base
}

func dentroDe(ruta, base string) bool {
	rel, err := filepath.Rel(base, ruta)
	if err != nil {
		return false
	}
	return rel != ".." && !strings.HasPrefix(rel, ".."+string(filepath.Separator))
}

func ejecutarComando(callID string, rawPayload json.RawMessage, sender func(OutboundMessage) error) {
	var req struct {
		Command string `json:"command"`
		WorkDir string `json:"workdir"`
		Timeout int    `json:"timeout"`
	}
	json.Unmarshal(rawPayload, &req)

	if req.Timeout <= 0 {
		req.Timeout = 120
	}

	ctx, cancel := context.WithTimeout(context.Background(), time.Duration(req.Timeout)*time.Second)
	defer cancel()

	var cmd *exec.Cmd
	if runtime.GOOS == "windows" {
		cmd = exec.CommandContext(ctx, "powershell.exe", "-NoProfile", "-NonInteractive", "-ExecutionPolicy", "Bypass", "-Command", req.Command)
	} else {
		cmd = exec.CommandContext(ctx, "bash", "-c", req.Command)
	}
	sinConsola(cmd)
	cmd.Dir = resolverDirectorio(req.WorkDir, DefaultWorkspaceDir)
	prepararCancelacion(cmd)

	// Un nodo confinado no toca nada fuera de su workspace. Se mira estaConfinado(), no el tipo del
	// nodo: una shell no es un sandbox perfecto.
	if estaConfinado() {
		if motivo := comandoProhibidoEnTemporal(req.Command); motivo != "" {
			logger.Printf("[Sentinel] ⛔ cmd_exec rechazado en nodo confinado (%s): %s", callID, motivo)
			sender(OutboundMessage{Type: "call_response", CallID: callID, Payload: map[string]interface{}{
				"ok": false, "exit_code": 126, "stdout": "", "stderr": "nodo confinado: " + motivo, "error": "nodo confinado: " + motivo, "timed_out": false, "workdir": cmd.Dir,
			}})
			return
		}
	}

	stdoutBuf := &escritorLimitado{limite: limiteSalidaBytes}
	stderrBuf := &escritorLimitado{limite: limiteSalidaBytes / 4}
	cmd.Stdout = stdoutBuf
	cmd.Stderr = stderrBuf

	inicio := time.Now()
	err := cmd.Run()
	exitCode := 0
	timedOut := ctx.Err() == context.DeadlineExceeded
	if err != nil {
		if exitErr, ok := err.(*exec.ExitError); ok {
			exitCode = exitErr.ExitCode()
		} else {
			exitCode = 1
		}
	}
	if timedOut {
		exitCode = 124
	}

	logger.Printf("[Sentinel] ▶ cmd_exec (%s, exit %d, %s): %s", callID, exitCode, time.Since(inicio).Round(time.Millisecond), resumir(req.Command, 120))

	sender(OutboundMessage{
		Type:   "call_response",
		CallID: callID,
		Payload: map[string]interface{}{
			"ok":        exitCode == 0,
			"exit_code": exitCode,
			"stdout":    stdoutBuf.String(),
			"stderr":    stderrBuf.String(),
			"timed_out": timedOut,
			"workdir":   cmd.Dir,
		},
	})
}

func ejecutarOperacionArchivo(callID string, rawPayload json.RawMessage, sender func(OutboundMessage) error) {
	var req struct {
		Action    string `json:"action"`  // "read","write","append","exists","list","mkdir","delete"
		Path      string `json:"path"`
		Content   string `json:"content"`
		StartLine int    `json:"start_line"` // solo "read": rango 1-based, opcional
		EndLine   int    `json:"end_line"`
	}
	json.Unmarshal(rawPayload, &req)

	fallo := func(msg string) {
		sender(OutboundMessage{Type: "call_response", CallID: callID, Payload: map[string]interface{}{"ok": false, "error": msg}})
	}

	targetPath := req.Path
	if !filepath.IsAbs(targetPath) {
		targetPath = filepath.Join(DefaultWorkspaceDir, targetPath)
	}
	targetPath = filepath.Clean(targetPath)

	if estaConfinado() && !dentroDe(targetPath, DefaultWorkspaceDir) {
		fallo(fmt.Sprintf("nodo confinado: la ruta %q queda fuera del workspace permitido (%s)", req.Path, DefaultWorkspaceDir))
		return
	}

	logger.Printf("[Sentinel] ▶ file_op %s (%s): %s", req.Action, callID, targetPath)

	switch req.Action {
	case "read":
		info, err := os.Stat(targetPath)
		if err != nil {
			fallo(err.Error())
			return
		}
		if info.IsDir() {
			fallo(fmt.Sprintf("%q es un directorio, no un archivo", req.Path))
			return
		}
		porRango := req.StartLine > 0 || req.EndLine > 0
		if !porRango && info.Size() > limiteLecturaArchivo {
			fallo(fmt.Sprintf("archivo demasiado grande para enviarlo entero (%d bytes, máximo %d); léelo por rangos con start_line/end_line", info.Size(), limiteLecturaArchivo))
			return
		}
		data, err := os.ReadFile(targetPath)
		if err != nil {
			fallo(err.Error())
			return
		}
		contenido := string(data)
		totalLineas := strings.Count(contenido, "\n")
		if contenido != "" && !strings.HasSuffix(contenido, "\n") {
			totalLineas++
		}
		if porRango {
			lineas := strings.SplitAfter(contenido, "\n")
			if len(lineas) > 0 && lineas[len(lineas)-1] == "" {
				lineas = lineas[:len(lineas)-1]
			}
			ini := req.StartLine - 1
			if ini < 0 {
				ini = 0
			}
			fin := req.EndLine
			if fin <= 0 || fin > len(lineas) {
				fin = len(lineas)
			}
			if ini > fin {
				ini = fin
			}
			contenido = strings.Join(lineas[ini:fin], "")
			if len(contenido) > limiteLecturaArchivo {
				fallo(fmt.Sprintf("el rango pedido pesa %d bytes (máximo %d); pide un rango más corto", len(contenido), limiteLecturaArchivo))
				return
			}
		}
		sender(OutboundMessage{Type: "call_response", CallID: callID, Payload: map[string]interface{}{
			"ok": true, "content": contenido, "path": targetPath, "total_lines": totalLineas, "size": info.Size(), "ranged": porRango,
		}})

	case "write":
		os.MkdirAll(filepath.Dir(targetPath), 0755)
		if err := os.WriteFile(targetPath, []byte(req.Content), 0644); err != nil {
			fallo(err.Error())
			return
		}
		sender(OutboundMessage{Type: "call_response", CallID: callID, Payload: map[string]interface{}{"ok": true, "path": targetPath}})

	case "append":
		os.MkdirAll(filepath.Dir(targetPath), 0755)
		f, err := os.OpenFile(targetPath, os.O_CREATE|os.O_APPEND|os.O_WRONLY, 0644)
		if err != nil {
			fallo(err.Error())
			return
		}
		_, err = f.WriteString(req.Content)
		f.Close()
		if err != nil {
			fallo(err.Error())
			return
		}
		sender(OutboundMessage{Type: "call_response", CallID: callID, Payload: map[string]interface{}{"ok": true, "path": targetPath}})

	case "exists":
		info, err := os.Stat(targetPath)
		sender(OutboundMessage{Type: "call_response", CallID: callID, Payload: map[string]interface{}{"ok": true, "exists": err == nil, "is_dir": err == nil && info.IsDir(), "path": targetPath}})

	case "list":
		entries, err := os.ReadDir(targetPath)
		if err != nil {
			fallo(err.Error())
			return
		}
		nombres := make([]string, 0, len(entries))
		detalles := make([]map[string]interface{}, 0, len(entries))
		for _, e := range entries {
			nombres = append(nombres, e.Name())
			item := map[string]interface{}{"name": e.Name(), "is_dir": e.IsDir()}
			if info, err := e.Info(); err == nil {
				item["size"] = info.Size()
				item["modified"] = info.ModTime().Unix()
			}
			detalles = append(detalles, item)
		}
		sender(OutboundMessage{Type: "call_response", CallID: callID, Payload: map[string]interface{}{"ok": true, "files": nombres, "entries": detalles, "path": targetPath}})

	case "mkdir":
		if err := os.MkdirAll(targetPath, 0755); err != nil {
			fallo(err.Error())
			return
		}
		sender(OutboundMessage{Type: "call_response", CallID: callID, Payload: map[string]interface{}{"ok": true, "path": targetPath}})

	case "delete":
		if err := os.RemoveAll(targetPath); err != nil {
			fallo(err.Error())
			return
		}
		sender(OutboundMessage{Type: "call_response", CallID: callID, Payload: map[string]interface{}{"ok": true, "path": targetPath}})

	default:
		fallo(fmt.Sprintf("acción de archivo desconocida: %q", req.Action))
	}
}

func ejecutarMCPLocal(callID string, rawPayload json.RawMessage, sender func(OutboundMessage) error) {
	var req struct {
		Command string            `json:"command"`
		Args    []string          `json:"args"`
		Input   string            `json:"input"`
		WorkDir string            `json:"workdir"`
		Env     map[string]string `json:"env"`
		Timeout int               `json:"timeout"`
	}
	json.Unmarshal(rawPayload, &req)

	fallo := func(msg string) {
		sender(OutboundMessage{Type: "call_response", CallID: callID, Payload: map[string]interface{}{"ok": false, "error": msg}})
	}
	if strings.TrimSpace(req.Command) == "" {
		fallo("mcp_call sin comando")
		return
	}
	if req.Timeout <= 0 {
		req.Timeout = 120
	}

	ctx, cancel := context.WithTimeout(context.Background(), time.Duration(req.Timeout)*time.Second)
	defer cancel()

	if estaConfinado() {
		if motivo := mcpProhibidoEnTemporal(req.Command, req.Args, req.WorkDir); motivo != "" {
			logger.Printf("[Sentinel] ⛔ mcp_call rechazado en nodo confinado (%s): %s", callID, motivo)
			fallo("nodo confinado: " + motivo)
			return
		}
		req.Env = nil
	}

	cmd := sinConsola(exec.CommandContext(ctx, req.Command, req.Args...))
	cmd.Dir = resolverDirectorioMCP(req.WorkDir)
	prepararCancelacion(cmd)
	if len(req.Env) > 0 {
		cmd.Env = os.Environ()
		for k, v := range req.Env {
			cmd.Env = append(cmd.Env, k+"="+v)
		}
	}

	stdoutBuf := &escritorLimitado{limite: limiteSalidaBytes}
	stderrBuf := &escritorLimitado{limite: limiteSalidaBytes / 4}
	cmd.Stdout = stdoutBuf
	cmd.Stderr = stderrBuf

	stdinPipe, err := cmd.StdinPipe()
	if err != nil {
		fallo(err.Error())
		return
	}
	if err := cmd.Start(); err != nil {
		fallo(err.Error())
		return
	}

	logger.Printf("[Sentinel] ▶ mcp_call (%s): %s %s", callID, req.Command, strings.Join(req.Args, " "))

	go func() {
		defer stdinPipe.Close()
		entrada := req.Input
		if entrada != "" && !strings.HasSuffix(entrada, "\n") {
			entrada += "\n"
		}
		io.WriteString(stdinPipe, entrada)
	}()

	err = cmd.Wait()
	timedOut := ctx.Err() == context.DeadlineExceeded
	exitCode := 0
	if err != nil {
		if exitErr, ok := err.(*exec.ExitError); ok {
			exitCode = exitErr.ExitCode()
		} else {
			exitCode = 1
		}
	}

	sender(OutboundMessage{
		Type:   "call_response",
		CallID: callID,
		Payload: map[string]interface{}{
			"ok":        !timedOut,
			"exit_code": exitCode,
			"output":    stdoutBuf.String(),
			"stderr":    stderrBuf.String(),
			"timed_out": timedOut,
		},
	})
}

func configurarInicioAutomatico() {
	exePath, err := os.Executable()
	if err != nil {
		return
	}
	destExe := rutaInstalacion()
	if destExe == "" {
		return
	}
	os.MkdirAll(filepath.Dir(destExe), 0755)

	if !strings.EqualFold(filepath.Clean(exePath), filepath.Clean(destExe)) {
		data, err := os.ReadFile(exePath)
		if err != nil {
			logger.Printf("[Sentinel] ⚠️ No se pudo leer el propio ejecutable (%v); el autoarranque no se toca.", err)
			return
		}
		if err := os.WriteFile(destExe, data, 0755); err != nil {
			// La copia instalada puede estar en ejecución (imagen bloqueada). Windows
			// permite renombrarla: se aparta y se escribe la nueva en su sitio.
			antiguo := destExe + ".old"
			os.Remove(antiguo)
			if errRen := os.Rename(destExe, antiguo); errRen == nil {
				err = os.WriteFile(destExe, data, 0755)
			}
			if err != nil {
				// Si la copia nueva no se instala, registrar la tarea apuntaría al .exe viejo
				// con credenciales viejas: el autoarranque no se toca.
				logger.Printf("[Sentinel] ⚠️ No se pudo instalar el ejecutable en %s (%v). El autoarranque NO se modifica; este Sentinel sigue funcionando desde %s mientras esté abierto.", destExe, err, exePath)
				return
			}
			logger.Printf("[Sentinel] Copia anterior apartada como %s; la nueva quedó instalada.", antiguo)
		}
	}

	// schtasks admite un disparador por /Create: el autoarranque y la vigía son dos tareas. La
	// salida va al log con el motivo del fallo.
	crear := func(tarea, nivel string, disparador ...string) error {
		args := []string{"/Create", "/F", "/TN", tarea, "/TR", fmt.Sprintf(`"%s"`, destExe)}
		args = append(args, disparador...)
		args = append(args, "/RL", nivel)
		salida, err := sinConsola(exec.Command("schtasks", args...)).CombinedOutput()
		if err != nil {
			if texto := resumir(string(salida), 200); texto != "" {
				return fmt.Errorf("%v: %s", err, texto)
			}
		}
		return err
	}

	// Sin privilegios de administrador, /RL HIGHEST falla: se reintenta con LIMITED.
	registrar := func(tarea string, disparador ...string) (string, error) {
		if err := crear(tarea, "HIGHEST", disparador...); err == nil {
			return "con privilegios elevados", nil
		}
		if err := crear(tarea, "LIMITED", disparador...); err != nil {
			return "", err
		}
		return "sin privilegios elevados", nil
	}

	nivel, err := registrar(tareaProgramada, "/SC", "ONLOGON")
	if err != nil {
		// Si schtasks está denegado, el autoarranque cae a métodos que no piden permisos.
		if donde, errAlt := arranqueSinTarea(destExe); errAlt == nil {
			logger.Printf("[Sentinel] Autoarranque registrado %s (schtasks lo denegó: %v).", donde, err)
			return
		} else {
			logger.Printf("[Sentinel] ⚠️ No se pudo registrar el autoarranque (%v; %v). Ejecuta el .exe manualmente tras iniciar sesión.", err, errAlt)
			return
		}
	}
	logger.Printf("[Sentinel] Autoarranque registrado %s (tarea %s).", nivel, tareaProgramada)

	// Si la vigía no se puede registrar, el enlace sigue funcionando; solo se pierde el relanzado
	// dentro de la sesión.
	if _, err := registrar(tareaVigia, "/SC", "MINUTE", "/MO", minutosVigia); err != nil {
		logger.Printf("[Sentinel] ⚠️ No se pudo registrar la vigia (%v). El Sentinel arrancara al iniciar sesion, pero no se relanzara solo si muere.", err)
		return
	}
	logger.Printf("[Sentinel] Vigia registrada (tarea %s, cada %s min).", tareaVigia, minutosVigia)
}

// Autoarranque sin schtasks ni admin: clave Run del usuario o arrancador en Inicio. Sin la vigía,
// un Sentinel caído no se relanza en la sesión.
func arranqueSinTarea(destExe string) (string, error) {
	salida, err := sinConsola(exec.Command("reg", "add",
		`HKCU\Software\Microsoft\Windows\CurrentVersion\Run`,
		"/v", tareaProgramada, "/t", "REG_SZ", "/d", destExe, "/f")).CombinedOutput()
	if err == nil {
		habilitarEnInicio()  // Evita que Windows deje la entrada de inicio desactivada.
		return "en la clave Run del usuario", nil
	}
	motivo := resumir(string(salida), 120)
	if motivo == "" {
		motivo = err.Error()
	}

	if datos := os.Getenv("APPDATA"); datos != "" {
		inicio := filepath.Join(datos, "Microsoft", "Windows", "Start Menu", "Programs", "Startup")
		if dirExists(inicio) {
			guion := filepath.Join(inicio, "atlas-sentinel.cmd")
			contenido := "@echo off\r\nstart \"\" \"" + destExe + "\"\r\n"
			if errEsc := os.WriteFile(guion, []byte(contenido), 0644); errEsc == nil {
				habilitarEnInicio()
				return "con un arrancador en la carpeta de Inicio", nil
			}
		}
	}
	return "", fmt.Errorf("reg: %s", motivo)
}

// Quita la marca de desactivado de `StartupApproved`: sin ella la clave Run no arranca. Va después
// de registrar el autoarranque.
func habilitarEnInicio() {
	for _, sub := range []string{`Run`, `StartupFolder`} {
		clave := `HKCU\Software\Microsoft\Windows\CurrentVersion\Explorer\StartupApproved\` + sub
		for _, nombre := range []string{tareaProgramada, "atlas-sentinel.cmd"} {
			sinConsola(exec.Command("reg", "delete", clave, "/v", nombre, "/f")).Run()
		}
	}
}

func dirExists(path string) bool {
	info, err := os.Stat(path)
	return err == nil && info.IsDir()
}

func resumir(s string, n int) string {
	s = strings.TrimSpace(strings.ReplaceAll(s, "\n", " "))
	if len(s) > n {
		return s[:n] + "…"
	}
	return s
}
