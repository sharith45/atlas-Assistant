package main

// Pruebas del navegador sin Chrome real: lógica pura y WebSocket falso.

import (
	"bytes"
	"context"
	"encoding/json"
	"errors"
	"fmt"
	"io"
	"log"
	"net"
	"net/http"
	"net/http/httptest"
	"net/url"
	"os"
	"os/exec"
	"path/filepath"
	"regexp"
	"runtime"
	"strconv"
	"strings"
	"sync"
	"syscall"
	"testing"
	"time"

	"github.com/coder/websocket"
)

const rutaWSPrueba = "/devtools/browser/prueba"

func restablecerEstadoNavegador(t *testing.T) {
	t.Helper()
	cerrarTodasLasSesionesCDP()
	navMu.Lock()
	navCmd, navPort, navWSPath, navExe, navNombre, navMuerto = nil, 0, "", "", "", nil
	navMu.Unlock()
	sesionesMu.Lock()
	ultimaSesionIgnorada = ""
	sesionesMu.Unlock()
	t.Cleanup(func() {
		cerrarTodasLasSesionesCDP()
		navMu.Lock()
		navCmd, navPort, navWSPath, navExe, navNombre, navMuerto = nil, 0, "", "", "", nil
		navMu.Unlock()
	})
}

func TestParsearDevToolsActivePort(t *testing.T) {
	casos := []struct {
		nombre    string
		contenido string
		puerto    int
		ruta      string
		falla     bool
	}{
		{"chrome real", "51234\n/devtools/browser/0d1e2f3a-4b5c-6d7e-8f90-abcdef123456", 51234, "/devtools/browser/0d1e2f3a-4b5c-6d7e-8f90-abcdef123456", false},
		{"con CRLF y espacios", " 9222 \r\n /devtools/browser/x \r\n", 9222, "/devtools/browser/x", false},
		{"con salto final", "9222\n/devtools/browser/x\n", 9222, "/devtools/browser/x", false},
		{"a medio escribir", "51234\n", 0, "", true},
		{"vacío", "", 0, "", true},
		{"puerto no numérico", "abc\n/devtools/browser/x", 0, "", true},
		{"puerto fuera de rango", "70000\n/devtools/browser/x", 0, "", true},
		{"puerto cero", "0\n/devtools/browser/x", 0, "", true},
		{"ruta sin barra", "9222\ndevtools/browser/x", 0, "", true},
	}
	for _, c := range casos {
		puerto, ruta, err := parsearDevToolsActivePort(c.contenido)
		if c.falla {
			if err == nil {
				t.Errorf("%s: esperaba error y devolvió %d %q", c.nombre, puerto, ruta)
			}
			continue
		}
		if err != nil || puerto != c.puerto || ruta != c.ruta {
			t.Errorf("%s: esperaba (%d, %q, nil) y devolvió (%d, %q, %v)", c.nombre, c.puerto, c.ruta, puerto, ruta, err)
		}
	}
}

func TestCandidatosNavegadorOrden(t *testing.T) {
	t.Setenv("LOCALAPPDATA", `C:\Users\prueba\AppData\Local`)
	cands := candidatosNavegador()

	var fijas, enPath []string
	for _, c := range cands {
		if c.enPath != "" {
			enPath = append(enPath, c.enPath)
		} else {
			fijas = append(fijas, c.nombre)
		}
	}
	// Edge antes que Chrome en las rutas fijas; PATH siempre después.
	if strings.Join(fijas, ",") != "msedge,msedge,msedge,chrome,chrome,chrome" {
		t.Fatalf("orden de rutas fijas inesperado: %v", fijas)
	}
	if strings.Join(enPath, ",") != "msedge,chrome,google-chrome,chromium,chromium-browser,microsoft-edge" {
		t.Fatalf("orden de PATH inesperado: %v", enPath)
	}
	for i, c := range cands {
		if c.enPath != "" && i < len(fijas) {
			t.Fatalf("un candidato de PATH (%s) aparece antes que las rutas fijas", c.enPath)
		}
	}
	local := 0
	for _, c := range cands {
		if strings.HasPrefix(c.ruta, `C:\Users\prueba\AppData\Local`) {
			local++
		}
	}
	if local != 2 {
		t.Fatalf("esperaba 2 rutas bajo LOCALAPPDATA y hay %d", local)
	}
}

func TestLocalizarNavegadorEn(t *testing.T) {
	t.Setenv("LOCALAPPDATA", `C:\Users\prueba\AppData\Local`)
	cands := candidatosNavegador()
	nadaEnPath := func(string) (string, error) { return "", errors.New("no está") }
	existeSolo := func(rutas ...string) func(string) bool {
		return func(p string) bool {
			for _, r := range rutas {
				if r == p {
					return true
				}
			}
			return false
		}
	}

	// Solo Chrome instalado: se encuentra aunque Edge vaya antes en el orden.
	ruta, nombre := localizarNavegadorEn(cands, existeSolo(`C:\Program Files\Google\Chrome\Application\chrome.exe`), nadaEnPath)
	if nombre != "chrome" || ruta != `C:\Program Files\Google\Chrome\Application\chrome.exe` {
		t.Fatalf("solo Chrome: devolvió (%q, %q)", ruta, nombre)
	}

	// Edge y Chrome a la vez: gana Edge por orden.
	ruta, nombre = localizarNavegadorEn(cands, existeSolo(
		`C:\Program Files\Google\Chrome\Application\chrome.exe`,
		`C:\Program Files (x86)\Microsoft\Edge\Application\msedge.exe`,
	), nadaEnPath)
	if nombre != "msedge" || !strings.HasSuffix(ruta, `msedge.exe`) {
		t.Fatalf("Edge+Chrome: devolvió (%q, %q)", ruta, nombre)
	}

	// Sin rutas fijas: nodo Linux con google-chrome en PATH.
	ruta, nombre = localizarNavegadorEn(cands, existeSolo(), func(n string) (string, error) {
		if n == "google-chrome" {
			return "/usr/bin/google-chrome", nil
		}
		return "", errors.New("no está")
	})
	if nombre != "chrome" || ruta != "/usr/bin/google-chrome" {
		t.Fatalf("PATH linux: devolvió (%q, %q)", ruta, nombre)
	}

	// chromium-browser en PATH se etiqueta como Chromium.
	ruta, nombre = localizarNavegadorEn(cands, existeSolo(), func(n string) (string, error) {
		if n == "chromium-browser" {
			return "/usr/bin/chromium-browser", nil
		}
		return "", errors.New("no está")
	})
	if nombre != "chromium" || etiquetaNavegador(nombre) != "Chromium" {
		t.Fatalf("chromium: devolvió (%q, %q)", ruta, nombre)
	}

	// Sin navegador en ningún sitio: ruta y nombre vacíos.
	if ruta, nombre = localizarNavegadorEn(cands, existeSolo(), nadaEnPath); ruta != "" || nombre != "" {
		t.Fatalf("sin navegador: devolvió (%q, %q)", ruta, nombre)
	}

	if etiquetaNavegador("msedge") != "Edge" || etiquetaNavegador("chrome") != "Chrome" {
		t.Fatal("etiquetas de Edge/Chrome incorrectas")
	}
}

func TestArgumentosNavegador(t *testing.T) {
	perfil := `C:\Users\prueba\.atlas\navegador`
	con := argumentosNavegador(perfil, true)
	sin := argumentosNavegador(perfil, false)

	tiene := func(args []string, a string) bool {
		for _, x := range args {
			if x == a {
				return true
			}
		}
		return false
	}
	for _, obligatorio := range []string{
		"--remote-debugging-port=0", "--user-data-dir=" + perfil, "--no-first-run",
		"--no-default-browser-check", "--disable-blink-features=AutomationControlled",
		"--autoplay-policy=no-user-gesture-required", "--hide-crash-restore-bubble", "--window-size=1440,900",
		"--window-position=0,0", "--start-maximized", "--new-window",
	} {
		if !tiene(con, obligatorio) || !tiene(sin, obligatorio) {
			t.Errorf("falta el argumento %s", obligatorio)
		}
	}
	if !tiene(con, "--headless=new") {
		t.Error("headless=true debe añadir --headless=new")
	}
	if tiene(sin, "--headless=new") {
		t.Error("headless=false no debe añadir --headless=new")
	}
	if con[len(con)-1] != "about:blank" || sin[len(sin)-1] != "about:blank" {
		t.Error("about:blank debe ir el último")
	}
}

func TestEsperarPuertoDevTools(t *testing.T) {
	dir := t.TempDir()
	fichero := filepath.Join(dir, ficheroPuertoDevTools)
	vivo := make(chan struct{})

	// Fichero ya escrito: vuelve al primer sondeo.
	os.WriteFile(fichero, []byte("51234\n/devtools/browser/abc"), 0644)
	puerto, ruta, err := esperarPuertoDevTools(fichero, vivo, 2*time.Second)
	if err != nil || puerto != 51234 || ruta != "/devtools/browser/abc" {
		t.Fatalf("fichero listo: (%d, %q, %v)", puerto, ruta, err)
	}

	// Fichero a medio escribir que se completa después: espera y lo lee entero.
	os.WriteFile(fichero, []byte("51235\n"), 0644)
	go func() {
		time.Sleep(400 * time.Millisecond)
		os.WriteFile(fichero, []byte("51235\n/devtools/browser/def"), 0644)
	}()
	puerto, ruta, err = esperarPuertoDevTools(fichero, vivo, 5*time.Second)
	if err != nil || puerto != 51235 || ruta != "/devtools/browser/def" {
		t.Fatalf("fichero completado tarde: (%d, %q, %v)", puerto, ruta, err)
	}

	// Sin fichero y proceso muerto: error inmediato, sin agotar el plazo.
	os.Remove(fichero)
	muerto := make(chan struct{})
	close(muerto)
	inicio := time.Now()
	if _, _, err = esperarPuertoDevTools(fichero, muerto, 10*time.Second); err == nil || !strings.Contains(err.Error(), "terminó") {
		t.Fatalf("proceso muerto: esperaba error de proceso terminado y hubo %v", err)
	}
	if time.Since(inicio) > 2*time.Second {
		t.Fatal("proceso muerto: tardó demasiado en rendirse")
	}

	// Sin fichero y proceso vivo: agota el plazo.
	inicio = time.Now()
	if _, _, err = esperarPuertoDevTools(fichero, vivo, 500*time.Millisecond); err == nil || !strings.Contains(err.Error(), "sin que apareciera") {
		t.Fatalf("plazo: esperaba error de plazo y hubo %v", err)
	}
	if d := time.Since(inicio); d < 400*time.Millisecond || d > 3*time.Second {
		t.Fatalf("plazo: duró %s, fuera de lo esperado", d)
	}
}

func TestMapaSesiones(t *testing.T) {
	restablecerEstadoNavegador(t)

	var recibidos []OutboundMessage
	sender := func(m OutboundMessage) error { recibidos = append(recibidos, m); return nil }
	nueva := func(id string) *sesionCDP {
		ctx, cancel := context.WithCancel(context.Background())
		return &sesionCDP{id: id, ctx: ctx, cancel: cancel, sender: sender}
	}

	a := nueva("a")
	if previa := registrarSesion(a); previa != nil {
		t.Fatal("la primera sesión no debe tener previa")
	}
	if buscarSesion("a") != a || numeroSesionesCDP() != 1 {
		t.Fatal("la sesión registrada no se encuentra")
	}

	// Mismo id: se devuelve la anterior para cerrarla y el mapa apunta a la nueva.
	a2 := nueva("a")
	if previa := registrarSesion(a2); previa != a {
		t.Fatal("registrar con id repetido debe devolver la sesión previa")
	}
	if buscarSesion("a") != a2 {
		t.Fatal("el mapa debe apuntar a la sesión nueva")
	}
	// Retirar la vieja no toca la nueva: solo se retira exactamente esa.
	if retirarSesion(a) {
		t.Fatal("retirar una sesión sustituida debe devolver false")
	}
	if buscarSesion("a") != a2 {
		t.Fatal("retirar la sustituida no debe borrar la vigente")
	}

	// Retirar es idempotente.
	if !retirarSesion(a2) {
		t.Fatal("la primera retirada debe devolver true")
	}
	if retirarSesion(a2) {
		t.Fatal("la segunda retirada debe devolver false")
	}
	if buscarSesion("a") != nil || numeroSesionesCDP() != 0 {
		t.Fatal("tras retirar no debe quedar nada")
	}
	if a2.ctx.Err() != nil {
		t.Fatal("retirar no cancela el contexto: eso lo hace quien cierra")
	}

	// cerrarSesionesCDP con aviso: vacía el mapa, cancela y emite un cdp_closed por sesión.
	registrarSesion(nueva("b"))
	registrarSesion(nueva("c"))
	cerrarSesionesCDP("el navegador se cerró", true)
	if numeroSesionesCDP() != 0 {
		t.Fatal("cerrarSesionesCDP debe vaciar el mapa")
	}
	ids := map[string]bool{}
	for _, m := range recibidos {
		if m.Type != "cdp_closed" || m.Text != "el navegador se cerró" {
			t.Fatalf("mensaje inesperado: %+v", m)
		}
		ids[m.CallID] = true
	}
	if !ids["b"] || !ids["c"] || len(ids) != 2 {
		t.Fatalf("esperaba cdp_closed de b y c y hubo %v", ids)
	}

	// cerrarTodasLasSesionesCDP (túnel caído): cierra sin avisar a nadie.
	recibidos = nil
	d := nueva("d")
	registrarSesion(d)
	cerrarTodasLasSesionesCDP()
	if numeroSesionesCDP() != 0 || len(recibidos) != 0 || d.ctx.Err() == nil {
		t.Fatalf("túnel caído: mapa=%d, mensajes=%d, ctx cancelado=%v", numeroSesionesCDP(), len(recibidos), d.ctx.Err() != nil)
	}

	// cerrarSesionCDP sobre una sesión inexistente no revienta.
	cerrarSesionCDP("no-existe")
	tramaCDP("no-existe", "{}")
}

// navegadorFalso levanta un WebSocket que hace de Chrome: devuelve cada trama
// tal cual y, si recibe {"cmd":"cierra"}, cierra él la conexión.
func navegadorFalso(t *testing.T) *httptest.Server {
	t.Helper()
	srv := httptest.NewServer(http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
		if r.URL.Path != rutaWSPrueba {
			http.NotFound(w, r)
			return
		}
		c, err := websocket.Accept(w, r, &websocket.AcceptOptions{InsecureSkipVerify: true})
		if err != nil {
			return
		}
		defer c.CloseNow()
		// El doble acepta tramas de hasta 64 MB, como el navegador real.
		c.SetReadLimit(64 << 20)
		ctx := r.Context()
		for {
			typ, data, err := c.Read(ctx)
			if err != nil {
				return
			}
			if string(data) == `{"cmd":"cierra"}` {
				c.Close(websocket.StatusNormalClosure, "adiós")
				return
			}
			if err := c.Write(ctx, typ, data); err != nil {
				return
			}
		}
	}))
	t.Cleanup(srv.Close)

	u, err := url.Parse(srv.URL)
	if err != nil {
		t.Fatal(err)
	}
	puerto, err := strconv.Atoi(u.Port())
	if err != nil {
		t.Fatal(err)
	}
	navMu.Lock()
	// Un exec.Cmd sin proceso basta para que se considere que hay navegador.
	navCmd, navPort, navWSPath, navNombre = &exec.Cmd{}, puerto, rutaWSPrueba, "chrome"
	navMu.Unlock()
	return srv
}

func esperarMensaje(t *testing.T, ch <-chan OutboundMessage, tipo string) OutboundMessage {
	t.Helper()
	plazo := time.After(5 * time.Second)
	for {
		select {
		case m := <-ch:
			if m.Type == tipo {
				return m
			}
			t.Logf("mensaje intermedio ignorado: %s", m.Type)
		case <-plazo:
			t.Fatalf("no llegó ningún %s en 5 s", tipo)
		}
	}
}

func cargaRespuesta(t *testing.T, m OutboundMessage) map[string]interface{} {
	t.Helper()
	p, ok := m.Payload.(map[string]interface{})
	if !ok {
		t.Fatalf("payload inesperado: %#v", m.Payload)
	}
	return p
}

func TestSesionCDPContraNavegadorFalso(t *testing.T) {
	restablecerEstadoNavegador(t)

	// Sin navegador, cdp_open responde con el error que espera el cliente Python.
	ch := make(chan OutboundMessage, 64)
	sender := func(m OutboundMessage) error { ch <- m; return nil }
	abrirSesionCDP("c0", json.RawMessage(`{"session":"s0"}`), sender)
	resp := cargaRespuesta(t, esperarMensaje(t, ch, "call_response"))
	if resp["ok"] != false || resp["error"] != "no hay navegador abierto; llama a browser_start" {
		t.Fatalf("sin navegador: %v", resp)
	}

	navegadorFalso(t)

	// cdp_open real: sesión registrada y respuesta con el id.
	abrirSesionCDP("c1", json.RawMessage(`{"session":"s1"}`), sender)
	m := esperarMensaje(t, ch, "call_response")
	if m.CallID != "c1" {
		t.Fatalf("call_id de la respuesta: %q", m.CallID)
	}
	resp = cargaRespuesta(t, m)
	if resp["ok"] != true || resp["session"] != "s1" {
		t.Fatalf("cdp_open: %v", resp)
	}
	if numeroSesionesCDP() != 1 {
		t.Fatalf("esperaba 1 sesión y hay %d", numeroSesionesCDP())
	}

	// Ida y vuelta de una trama: cdp_frame con call_id = sesión y text = trama.
	trama := `{"id":1,"method":"Target.getTargets"}`
	tramaCDP("s1", trama)
	f := esperarMensaje(t, ch, "cdp_frame")
	if f.CallID != "s1" || f.Text != trama {
		t.Fatalf("eco: %+v", f)
	}

	// Orden: varias tramas seguidas vuelven en el mismo orden.
	for i := 2; i <= 6; i++ {
		tramaCDP("s1", `{"id":`+strconv.Itoa(i)+`}`)
	}
	for i := 2; i <= 6; i++ {
		if f = esperarMensaje(t, ch, "cdp_frame"); f.Text != `{"id":`+strconv.Itoa(i)+`}` {
			t.Fatalf("orden roto: esperaba id %d y llegó %s", i, f.Text)
		}
	}

	// Trama de 3 MB: pasa entera por el límite de 32 MB.
	grande := `{"id":7,"result":{"data":"` + strings.Repeat("A", 3<<20) + `"}}`
	tramaCDP("s1", grande)
	if f = esperarMensaje(t, ch, "cdp_frame"); len(f.Text) != len(grande) {
		t.Fatalf("trama grande: esperaba %d bytes y llegaron %d", len(grande), len(f.Text))
	}

	// cdp_close retira la sesión sin emitir cdp_closed.
	cerrarSesionCDP("s1")
	cerrarSesionCDP("s1") // idempotente
	if numeroSesionesCDP() != 0 {
		t.Fatal("cdp_close debe retirar la sesión")
	}
	select {
	case m := <-ch:
		t.Fatalf("tras cdp_close no debe llegar nada y llegó %+v", m)
	case <-time.After(300 * time.Millisecond):
	}
	tramaCDP("s1", "{}") // sesión cerrada: se ignora sin reventar

	// El navegador cierra por su cuenta: llega cdp_closed con el motivo.
	abrirSesionCDP("c2", json.RawMessage(`{"session":"s2"}`), sender)
	if resp = cargaRespuesta(t, esperarMensaje(t, ch, "call_response")); resp["ok"] != true {
		t.Fatalf("segunda sesión: %v", resp)
	}
	tramaCDP("s2", `{"cmd":"cierra"}`)
	c := esperarMensaje(t, ch, "cdp_closed")
	if c.CallID != "s2" || c.Text == "" {
		t.Fatalf("cdp_closed: %+v", c)
	}
	if numeroSesionesCDP() != 0 {
		t.Fatal("tras cerrar el navegador la sesión debe desaparecer")
	}

	// Muerte del navegador con sesiones abiertas: un cdp_closed por sesión con
	// el motivo fijado, y el estado del navegador limpio.
	abrirSesionCDP("c3", json.RawMessage(`{"session":"s3"}`), sender)
	esperarMensaje(t, ch, "call_response")
	abrirSesionCDP("c4", json.RawMessage(`{"session":"s4"}`), sender)
	esperarMensaje(t, ch, "call_response")
	navMu.Lock()
	cmd := navCmd
	navMu.Unlock()
	muerto := make(chan struct{})
	go func() {
		// vigilarNavegador llama a cmd.Wait(); con un Cmd sin proceso, Wait falla al
		// instante y simula la muerte del navegador.
		vigilarNavegador(cmd, muerto)
	}()
	<-muerto
	cerrados := map[string]string{}
	for len(cerrados) < 2 {
		c := esperarMensaje(t, ch, "cdp_closed")
		cerrados[c.CallID] = c.Text
	}
	if cerrados["s3"] != "el navegador se cerró" || cerrados["s4"] != "el navegador se cerró" {
		t.Fatalf("motivos tras la muerte del navegador: %v", cerrados)
	}
	navMu.Lock()
	limpio := navCmd == nil && navPort == 0 && navWSPath == ""
	navMu.Unlock()
	if !limpio {
		t.Fatal("tras morir el navegador el estado debe quedar limpio")
	}

	// browser_stop sin navegador: ok igualmente.
	detenerNavegador("c5", sender)
	if resp = cargaRespuesta(t, esperarMensaje(t, ch, "call_response")); resp["ok"] != true {
		t.Fatalf("browser_stop sin navegador: %v", resp)
	}
}

func TestNavegadorResponde(t *testing.T) {
	restablecerEstadoNavegador(t)
	if navegadorResponde(0) {
		t.Fatal("puerto 0 no puede responder")
	}
	srv := navegadorFalso(t)
	navMu.Lock()
	puerto := navPort
	navMu.Unlock()
	if !navegadorResponde(puerto) {
		t.Fatalf("el puerto %d del navegador falso debería responder", puerto)
	}
	// Con el servidor cerrado, browser_start sustituye el navegador en vez de reutilizarlo.
	srv.Close()
	if navegadorResponde(puerto) {
		t.Fatalf("el puerto %d cerrado no debería responder", puerto)
	}
}

func TestBrowserStartSinNavegadorInstalado(t *testing.T) {
	restablecerEstadoNavegador(t)
	// Sin PATH ni rutas fijas no hay navegador; detectarSoftwareInstalado anuncia el de Program
	// Files.
	t.Setenv("PATH", "")
	t.Setenv("LOCALAPPDATA", filepath.Join(t.TempDir(), "no-existe"))

	ch := make(chan OutboundMessage, 8)
	sender := func(m OutboundMessage) error { ch <- m; return nil }

	if ruta, nombre := localizarNavegador(); ruta == "" {
		iniciarNavegador("c9", json.RawMessage(`{"headless":true}`), sender)
		resp := cargaRespuesta(t, esperarMensaje(t, ch, "call_response"))
		if resp["ok"] != false || resp["error"] != "no hay Edge ni Chrome instalado en esta PC" {
			t.Fatalf("sin navegador instalado: %v", resp)
		}
	} else {
		etiqueta := etiquetaNavegador(nombre) + " (Instalado)"
		encontrado := false
		for _, s := range detectarSoftwareInstalado() {
			if s == etiqueta {
				encontrado = true
			}
		}
		if !encontrado {
			t.Fatalf("hay %s en %s pero detectarSoftwareInstalado no lo anuncia", etiqueta, ruta)
		}
	}
}

func TestPestanasDesdeJSON(t *testing.T) {
	cuerpo := []byte(`[
		{"type":"page","url":"https://www.youtube.com/watch?v=1","title":"Romeo Santos - Propuesta Indecente"},
		{"type":"service_worker","url":"https://www.youtube.com/sw.js","title":"sw"},
		{"type":"iframe","url":"https://ads.example/","title":"ad"},
		{"type":"page","url":"about:blank","title":""}]`)
	p := pestanasDesdeJSON(cuerpo)
	if len(p) != 2 || p[0].Titulo != "Romeo Santos - Propuesta Indecente" || p[1].URL != "about:blank" {
		t.Fatalf("solo las páginas, en orden: %+v", p)
	}
	if pestanasDesdeJSON([]byte("no es json")) != nil {
		t.Fatal("un JSON roto tiene que ser 'ninguna', no un error")
	}
	largo := strings.Repeat("x", 300)
	p = pestanasDesdeJSON([]byte(`[{"type":"page","url":"` + largo + `","title":"` + largo + `"}]`))
	if len([]rune(p[0].URL)) != 201 || len([]rune(p[0].Titulo)) != 81 {
		t.Fatalf("acotado a 200/80 + elipsis: %d %d", len([]rune(p[0].URL)), len([]rune(p[0].Titulo)))
	}
}

func TestEstadoNavegadorParaSaludo(t *testing.T) {
	restablecerEstadoNavegador(t)
	est := estadoNavegadorParaSaludo()
	if est == nil || est["abierto"] != false {
		t.Fatalf("sin navegador: %v", est)
	}
	if _, hay := est["pestanas"]; hay {
		t.Fatalf("cerrado no lleva pestañas: %v", est)
	}
	// Con un browser_start en marcha (navMu retenido), el saludo no espera y devuelve nil.
	navMu.Lock()
	est = estadoNavegadorParaSaludo()
	navMu.Unlock()
	if est != nil {
		t.Fatalf("con el arranque en marcha tiene que ser nil, no %v", est)
	}
}

// Prueba el oyente real en un puerto libre, con un navegador y un túnel falsos. No abre navegadores
// ni sale a la red.

const (
	statePrueba = "estado-de-prueba_0123456789abcdefABCDEF"
	codePrueba  = "4/0AbCdEf-CODIGO_SECRETO-de-prueba"
)

// Captura el log del Sentinel, el mismo que va al fichero y a la ventana.
type registroDePrueba struct {
	mu sync.Mutex
	b  bytes.Buffer
}

func (r *registroDePrueba) Write(p []byte) (int, error) {
	r.mu.Lock()
	defer r.mu.Unlock()
	return r.b.Write(p)
}

func (r *registroDePrueba) String() string {
	r.mu.Lock()
	defer r.mu.Unlock()
	return r.b.String()
}

type bancoVinculacion struct {
	puerto   int
	salida   chan OutboundMessage // lo que sale hacia Atlas, por el túnel o como respuesta
	abiertas chan string          // las direcciones que se habrían abierto en el navegador
	registro *registroDePrueba
}

// Busca un puerto libre en 127.0.0.1 y, si hay IPv6, también en [::1],
// que el Sentinel exige.
func puertoLibreParaVincular(t *testing.T) int {
	t.Helper()
	for i := 0; i < 20; i++ {
		ln, err := net.Listen("tcp", "127.0.0.1:0")
		if err != nil {
			t.Fatal(err)
		}
		p := ln.Addr().(*net.TCPAddr).Port
		ln6, err6 := net.Listen("tcp", net.JoinHostPort("::1", strconv.Itoa(p)))
		ln.Close()
		if err6 == nil {
			ln6.Close()
			return p
		}
		if !puertoEnUso(err6) {
			return p  // Sin IPv6 basta con 127.0.0.1.
		}
	}
	t.Fatal("no hay un puerto libre a la vez en 127.0.0.1 y [::1]")
	return 0
}

func prepararVinculacion(t *testing.T) *bancoVinculacion {
	t.Helper()
	b := &bancoVinculacion{
		puerto:   puertoLibreParaVincular(t),
		salida:   make(chan OutboundMessage, 32),
		abiertas: make(chan string, 8),
		registro: &registroDePrueba{},
	}
	origPuerto, origAbrir, origEscritorio := puertoVinculacion, abrirPaginaDeGoogle, hayEscritorioParaVincular
	origTipo, origSello, origLogger := NodeType, Confinado, logger
	puertoVinculacion = b.puerto
	abrirPaginaDeGoogle = func(d string) error { b.abiertas <- d; return nil }
	hayEscritorioParaVincular = func() bool { return true }
	NodeType, Confinado = "permanente", ""
	logger = log.New(b.registro, "", log.LstdFlags)
	vincMu.Lock()
	vincPendiente = nil
	vincMu.Unlock()
	b.conectar()
	t.Cleanup(func() {
		cerrarVinculacionEnCurso()
		fijarEnlaceConMadre(nil)
		vincMu.Lock()
		vincPendiente = nil
		vincMu.Unlock()
		puertoVinculacion, abrirPaginaDeGoogle, hayEscritorioParaVincular = origPuerto, origAbrir, origEscritorio
		NodeType, Confinado, logger = origTipo, origSello, origLogger
	})
	return b
}

// Equivale a conectarConMadre al autenticar: fija el túnel vigente.
func (b *bancoVinculacion) conectar() {
	fijarEnlaceConMadre(func(m OutboundMessage) error { b.salida <- m; return nil })
}

func direccionDeGooglePrueba(state string) string {
	q := url.Values{
		"client_id":             {"cliente-de-prueba"},
		"response_type":         {"code"},
		"redirect_uri":          {direccionDeVuelta()},
		"scope":                 {"https://www.googleapis.com/auth/cloud-platform openid"},
		"code_challenge":        {"reto"},
		"code_challenge_method": {"S256"},
		"state":                 {state},
		"access_type":           {"offline"},
		"prompt":                {"select_account consent"},
	}
	return "https://accounts.google.com/o/oauth2/v2/auth?" + q.Encode()
}

func ordenVincular(direccion, state string, plazo int) json.RawMessage {
	carga, _ := json.Marshal(map[string]interface{}{"url": direccion, "state": state, "plazo_seg": plazo})
	return carga
}

func (b *bancoVinculacion) empezar(t *testing.T, carga json.RawMessage) map[string]interface{} {
	t.Helper()
	iniciarVinculacionGoogle("v1", carga, func(m OutboundMessage) error { b.salida <- m; return nil })
	m := esperarMensaje(t, b.salida, "call_response")
	if m.CallID != "v1" {
		t.Fatalf("call_response con call_id %q", m.CallID)
	}
	return cargaRespuesta(t, m)
}

// Simula la vuelta de Google: GET con Host localhost.
func (b *bancoVinculacion) pedir(t *testing.T, ruta, host string) (int, string) {
	t.Helper()
	req, err := http.NewRequest(http.MethodGet, fmt.Sprintf("http://127.0.0.1:%d%s", b.puerto, ruta), nil)
	if err != nil {
		t.Fatal(err)
	}
	if host == "" {
		host = fmt.Sprintf("localhost:%d", b.puerto)
	}
	req.Host = host
	cliente := http.Client{Timeout: 5 * time.Second, Transport: &http.Transport{DisableKeepAlives: true}}
	resp, err := cliente.Do(req)
	if err != nil {
		t.Fatalf("GET %s: %v", ruta, err)
	}
	defer resp.Body.Close()
	cuerpo, _ := io.ReadAll(resp.Body)
	return resp.StatusCode, string(cuerpo)
}

func vuelta(state, code string) string {
	return rutaVinculacion + "?" + url.Values{"state": {state}, "code": {code}, "scope": {"openid"}}.Encode()
}

func sinMensaje(t *testing.T, ch <-chan OutboundMessage, espera time.Duration) {
	t.Helper()
	select {
	case m := <-ch:
		t.Fatalf("no tenía que salir nada hacia Atlas y salió %s %v", m.Type, m.Payload)
	case <-time.After(espera):
	}
}

func esperarPuertoCerrado(t *testing.T, puerto int) {
	t.Helper()
	limite := time.Now().Add(5 * time.Second)
	for {
		c, err := net.DialTimeout("tcp", net.JoinHostPort("127.0.0.1", strconv.Itoa(puerto)), 300*time.Millisecond)
		if err != nil {
			break
		}
		c.Close()
		if time.Now().After(limite) {
			t.Fatalf("el puerto %d sigue escuchando", puerto)
		}
		time.Sleep(50 * time.Millisecond)
	}
	// El puerto se puede volver a escuchar: la siguiente vinculación no choca.
	for {
		ln, err := net.Listen("tcp", net.JoinHostPort("127.0.0.1", strconv.Itoa(puerto)))
		if err == nil {
			ln.Close()
			return
		}
		if time.Now().After(limite) {
			t.Fatalf("el puerto %d no quedó libre: %v", puerto, err)
		}
		time.Sleep(50 * time.Millisecond)
	}
}

func TestCapacidadesDelSaludo(t *testing.T) {
	caps := strings.Join(capacidadesDelSaludo(), ",")
	if !strings.HasPrefix(caps, "browser,cdp") {
		t.Fatalf("las de siempre primero: %s", caps)
	}
	if strings.Contains(caps, "oauth_google") != (runtime.GOOS == "windows") {
		t.Fatalf("oauth_google se declara si y solo si es Windows (%s): %s", runtime.GOOS, caps)
	}
}

// Recorre la vinculación entera: orden, vueltas ajenas ignoradas y la buena, que sale una sola vez.
func TestVincularGoogleCaminoCompleto(t *testing.T) {
	b := prepararVinculacion(t)
	direccion := direccionDeGooglePrueba(statePrueba)
	carga := ordenVincular(direccion, statePrueba, 60)
	resp := b.empezar(t, carga)
	if resp["ok"] != true || resp["escuchando"] != true || resp["plazo_seg"] != 60 {
		t.Fatalf("respuesta a oauth_vincular: %v", resp)
	}
	select {
	case d := <-b.abiertas:
		if d != direccion {
			t.Fatalf("se abrió otra dirección: %s", d)
		}
	default:
		t.Fatal("no se abrió la página de Google")
	}

	// Un state ajeno se rechaza con 400 y no gasta nada.
	estado, cuerpo := b.pedir(t, vuelta("otro-state-que-no-es-0123456789", "robado"), "")
	if estado != http.StatusBadRequest || !strings.Contains(cuerpo, "no es de la vinculación en curso") {
		t.Fatalf("state ajeno: %d %s", estado, cuerpo)
	}
	// Otro nombre que apunte a 127.0.0.1 (DNS rebinding) tampoco entra.
	if estado, _ = b.pedir(t, vuelta(statePrueba, "robado"), "malicioso.example:"+strconv.Itoa(b.puerto)); estado != http.StatusMisdirectedRequest {
		t.Fatalf("Host ajeno: %d", estado)
	}
	sinMensaje(t, b.salida, 200*time.Millisecond)

	// La vuelta buena sale una vez, con el call_id de la orden y nada más.
	estado, cuerpo = b.pedir(t, vuelta(statePrueba, codePrueba), "")
	if estado != http.StatusOK || !strings.Contains(cuerpo, "Un momento") {
		t.Fatalf("vuelta buena: %d %s", estado, cuerpo)
	}
	if strings.Contains(cuerpo, codePrueba) || strings.Contains(cuerpo, statePrueba) {
		t.Fatal("la página no repite el code ni el state")
	}
	m := esperarMensaje(t, b.salida, "oauth_codigo")
	datos := cargaRespuesta(t, m)
	if m.CallID != "v1" || len(datos) != 2 || datos["state"] != statePrueba || datos["code"] != codePrueba {
		t.Fatalf("oauth_codigo: %s %v", m.CallID, datos)
	}

	// Una segunda vuelta no vuelve a mandar nada.
	estado, cuerpo = b.pedir(t, vuelta(statePrueba, "otro-code-distinto"), "")
	if estado != http.StatusOK || !strings.Contains(cuerpo, "Un momento") {
		t.Fatalf("segunda vuelta: %d %s", estado, cuerpo)
	}
	sinMensaje(t, b.salida, 200*time.Millisecond)

	// La página de espera se refresca apuntando a la ruta de estado con f, no con el state.
	ref := regexp.MustCompile(`url=(` + regexp.QuoteMeta(rutaEstadoVinculacion) + `\?f=[0-9a-f]{32})`).FindStringSubmatch(cuerpo)
	if ref == nil {
		t.Fatalf("la página de espera no se refresca: %s", cuerpo)
	}
	if estado, _ = b.pedir(t, rutaEstadoVinculacion+"?f=0123", ""); estado != http.StatusNotFound {
		t.Fatalf("ficha mala: %d", estado)
	}
	if _, cuerpo = b.pedir(t, ref[1], ""); !strings.Contains(cuerpo, "Un momento") {
		t.Fatalf("sin acuse todavía: %s", cuerpo)
	}

	// Una cuenta con HTML en el acuse de Atlas se escapa al mostrarla.
	resultadoVinculacionGoogle(json.RawMessage(`{"state":"` + statePrueba + `","ok":true,"cuenta":"<b>yo@ejemplo.com</b>","error":""}`))
	vincMu.Lock()
	pendiente := vincPendiente
	vincMu.Unlock()
	if pendiente != nil {
		t.Fatal("con el acuse, el code ya no se reenvía")
	}
	// Un acuse tardío, reenviado, no cambia lo que ya se dijo.
	resultadoVinculacionGoogle(json.RawMessage(`{"state":"` + statePrueba + `","ok":false,"error":"desconocida"}`))
	estado, cuerpo = b.pedir(t, ref[1], "")
	if estado != http.StatusOK || !strings.Contains(cuerpo, "Cuenta vinculada a Atlas") || !strings.Contains(cuerpo, "&lt;b&gt;yo@ejemplo.com&lt;/b&gt;") {
		t.Fatalf("página final: %d %s", estado, cuerpo)
	}
	if strings.Contains(cuerpo, "<b>yo@") || strings.Contains(cuerpo, `http-equiv="refresh"`) {
		t.Fatalf("la final no se refresca y no mete HTML de fuera: %s", cuerpo)
	}
	esperarPuertoCerrado(t, b.puerto)

	// Comprueba que ningún secreto llega al log, que también alimenta la ventana.
	registro := b.registro.String()
	for _, secreto := range []string{codePrueba, statePrueba, "otro-code-distinto", "accounts.google.com", ref[1], "yo@ejemplo.com"} {
		if strings.Contains(registro, secreto) {
			t.Errorf("el log lleva %q:\n%s", secreto, registro)
		}
	}
	if !strings.Contains(registro, "Google devolvió el permiso") {
		t.Fatalf("el log no cuenta lo que pasó:\n%s", registro)
	}
	// La ventana muestra la tarea en curso con un resumen fijo.
	mv := nuevoMarcador()
	mv.llega(InboundMessage{Type: "oauth_vincular", CallID: "v1", Payload: carga}, len(carga))
	if f := mv.foto(); len(f.enCurso) != 1 || f.enCurso[0].resumen != "vincular una cuenta de Google" {
		t.Fatalf("resumen en la ventana: %+v", f.enCurso)
	}
}

func TestVincularGooglePlazoAgotado(t *testing.T) {
	b := prepararVinculacion(t)
	resp := b.empezar(t, ordenVincular(direccionDeGooglePrueba(statePrueba), statePrueba, 1))
	if resp["ok"] != true || resp["plazo_seg"] != 1 {
		t.Fatalf("respuesta: %v", resp)
	}
	m := esperarMensaje(t, b.salida, "oauth_codigo")
	datos := cargaRespuesta(t, m)
	if m.CallID != "v1" || len(datos) != 2 || datos["state"] != statePrueba || datos["error"] != "plazo_agotado" {
		t.Fatalf("plazo agotado: %s %v", m.CallID, datos)
	}
	esperarPuertoCerrado(t, b.puerto)
	sinMensaje(t, b.salida, 200*time.Millisecond)
}

// El plazo se acota: sin plazo, 5 minutos; nunca más de 10.
func TestVincularGooglePlazoAcotado(t *testing.T) {
	b := prepararVinculacion(t)
	for _, c := range []struct{ pedido, quiere int }{{0, 300}, {-5, 300}, {3600, 600}, {120, 120}} {
		resp := b.empezar(t, ordenVincular(direccionDeGooglePrueba(statePrueba), statePrueba, c.pedido))
		if resp["ok"] != true || resp["plazo_seg"] != c.quiere {
			t.Errorf("plazo %d: %v, se esperaba %d", c.pedido, resp, c.quiere)
		}
		<-b.abiertas
	}
}

func TestVincularGooglePuertoOcupado(t *testing.T) {
	b := prepararVinculacion(t)
	carga := ordenVincular(direccionDeGooglePrueba(statePrueba), statePrueba, 60)
	ocupa, err := net.Listen("tcp", net.JoinHostPort("127.0.0.1", strconv.Itoa(b.puerto)))
	if err != nil {
		t.Fatal(err)
	}
	resp := b.empezar(t, carga)
	ocupa.Close()
	msg, _ := resp["error"].(string)
	if resp["ok"] != false || resp["motivo"] != "puerto_ocupado" || !strings.Contains(msg, strconv.Itoa(b.puerto)) {
		t.Fatalf("puerto ocupado: %v", resp)
	}
	select {
	case <-b.abiertas:
		t.Fatal("con el puerto ocupado no se abre Google: el permiso le llegaría a otro programa")
	default:
	}
	// Si otro programa ocupa [::1] (el navegador suele probar ::1 primero),
	// el permiso iría a ese programa.
	ocupa6, err := net.Listen("tcp", net.JoinHostPort("::1", strconv.Itoa(b.puerto)))
	if err != nil {
		t.Logf("sin IPv6 en este equipo: se salta el caso de [::1] (%v)", err)
		return
	}
	resp = b.empezar(t, carga)
	ocupa6.Close()
	if resp["ok"] != false || resp["motivo"] != "puerto_ocupado" {
		t.Fatalf("[::1] ocupado: %v", resp)
	}
	// Al terminar, se suelta también el 127.0.0.1 que sí estaba abierto.
	esperarPuertoCerrado(t, b.puerto)
}

// Un puerto reservado por Windows (Hyper-V, WSL, Docker) da un motivo propio, distinto de uno
// ocupado.
func TestVincularGoogleMotivoDelPuerto(t *testing.T) {
	envuelto := func(n syscall.Errno) error {
		return &net.OpError{Op: "listen", Net: "tcp", Err: os.NewSyscallError("bind", n)}
	}
	for _, c := range []struct {
		err    error
		motivo string
	}{
		{envuelto(syscall.Errno(10013)), "puerto_reservado"},
		{envuelto(syscall.Errno(10048)), "puerto_ocupado"},
		{envuelto(syscall.Errno(10049)), "otro"},
	} {
		e := errorDePuerto(c.err, 51121)
		if m := motivoDeFallaDePuerto(e); m != c.motivo {
			t.Errorf("%v: motivo %q, se esperaba %q", c.err, m, c.motivo)
		}
		if !strings.Contains(e.Error(), "51121") {
			t.Errorf("el texto tiene que decir el puerto: %q", e.Error())
		}
	}
	if m := motivoDeFallaDePuerto(errors.New("cualquier otra cosa")); m != "otro" {
		t.Errorf("un error que no es del puerto: %q", m)
	}
}

// Comprueba que solo se abre la página de Google si la vuelta es a esta PC con el state de la
// orden.
func TestVincularGoogleValidaLaOrden(t *testing.T) {
	b := prepararVinculacion(t)
	buena := direccionDeGooglePrueba(statePrueba)
	conVuelta := func(vuelta string) string {
		u, _ := url.Parse(buena)
		q := u.Query()
		q.Set("redirect_uri", vuelta)
		u.RawQuery = q.Encode()
		return u.String()
	}
	casos := []struct {
		nombre, direccion, state string
	}{
		{"otro dominio", strings.Replace(buena, "accounts.google.com", "accounts.google.com.malicioso.example", 1), statePrueba},
		{"sin https", strings.Replace(buena, "https://", "http://", 1), statePrueba},
		{"otra ruta", strings.Replace(buena, "/o/oauth2/v2/auth", "/ServiceLogin", 1), statePrueba},
		{"vuelta a otro sitio", conVuelta("http://malicioso.example/oauth-callback"), statePrueba},
		{"vuelta a otro puerto", conVuelta("http://localhost:1/oauth-callback"), statePrueba},
		{"state distinto del de la dirección", buena, "otro-state-0123456789abcdef"},
		{"state corto", direccionDeGooglePrueba("corto"), "corto"},
		{"con comillas", buena + `&x="`, statePrueba},
		{"vacía", "", statePrueba},
	}
	for _, c := range casos {
		resp := b.empezar(t, ordenVincular(c.direccion, c.state, 60))
		msg, _ := resp["error"].(string)
		if resp["ok"] != false || resp["motivo"] != "otro" || msg == "" {
			t.Errorf("%s: %v", c.nombre, resp)
		}
		if strings.Contains(msg, "malicioso") || strings.Contains(msg, "accounts.google.com") || strings.Contains(msg, c.state) {
			t.Errorf("%s: el error cita la orden: %q", c.nombre, msg)
		}
	}
	select {
	case d := <-b.abiertas:
		t.Fatalf("con una orden mala se abrió %s", d)
	default:
	}
	if c, err := net.DialTimeout("tcp", net.JoinHostPort("127.0.0.1", strconv.Itoa(b.puerto)), 300*time.Millisecond); err == nil {
		c.Close()
		t.Fatal("con una orden mala no se escucha")
	}

	// Un equipo temporal o encerrado no vincula cuentas del usuario.
	NodeType = "temporal"
	if resp := b.empezar(t, ordenVincular(buena, statePrueba, 60)); resp["ok"] != false || resp["motivo"] != "otro" {
		t.Errorf("temporal: %v", resp)
	}
	NodeType, Confinado = "permanente", "1"
	if resp := b.empezar(t, ordenVincular(buena, statePrueba, 60)); resp["ok"] != false || resp["motivo"] != "otro" {
		t.Errorf("encerrado: %v", resp)
	}
	Confinado = ""

	// Sin escritorio (sesión de servicio, SSH): sin_escritorio, sin escuchar.
	hayEscritorioParaVincular = func() bool { return false }
	if resp := b.empezar(t, ordenVincular(buena, statePrueba, 60)); resp["ok"] != false || resp["motivo"] != "sin_escritorio" {
		t.Errorf("sin escritorio: %v", resp)
	}
	hayEscritorioParaVincular = func() bool { return true }

	// El navegador no abre: motivo navegador y el puerto se suelta.
	abrirPaginaDeGoogle = func(string) error { return errors.New("ShellExecuteEx no abrió la página") }
	if resp := b.empezar(t, ordenVincular(buena, statePrueba, 60)); resp["ok"] != false || resp["motivo"] != "navegador" {
		t.Errorf("navegador: %v", resp)
	}
	esperarPuertoCerrado(t, b.puerto)
	sinMensaje(t, b.salida, 100*time.Millisecond)
}

// Si Google vuelve sin permiso: sale el error, la página lo dice y el puerto se suelta.
// El valor de error se escapa.
func TestVincularGoogleSinPermiso(t *testing.T) {
	b := prepararVinculacion(t)
	b.empezar(t, ordenVincular(direccionDeGooglePrueba(statePrueba), statePrueba, 60))
	<-b.abiertas
	ruta := rutaVinculacion + "?" + url.Values{"state": {statePrueba}, "error": {`<script>alert(1)</script>`}}.Encode()
	estado, cuerpo := b.pedir(t, ruta, "")
	if estado != http.StatusOK || !strings.Contains(cuerpo, "No se vinculó ninguna cuenta") || strings.Contains(cuerpo, "<script>alert") {
		t.Fatalf("sin permiso: %d %s", estado, cuerpo)
	}
	datos := cargaRespuesta(t, esperarMensaje(t, b.salida, "oauth_codigo"))
	if len(datos) != 2 || datos["state"] != statePrueba || datos["error"] != "scriptalert1script" {
		t.Fatalf("oauth_codigo sin permiso: %v", datos)
	}
	esperarPuertoCerrado(t, b.puerto)
}

// Si el túnel se corta, una vuelta de Google que no llegó se reenvía en cada
// reconexión hasta el acuse o hasta caducar.
func TestVincularGoogleReenviaAlReconectar(t *testing.T) {
	b := prepararVinculacion(t)
	b.empezar(t, ordenVincular(direccionDeGooglePrueba(statePrueba), statePrueba, 60))
	<-b.abiertas
	fijarEnlaceConMadre(nil)  // Simula la caída del túnel; el oyente sigue.
	if estado, _ := b.pedir(t, vuelta(statePrueba, codePrueba), ""); estado != http.StatusOK {
		t.Fatalf("vuelta sin túnel: %d", estado)
	}
	sinMensaje(t, b.salida, 200*time.Millisecond)

	b.conectar()
	if d := cargaRespuesta(t, esperarMensaje(t, b.salida, "oauth_codigo")); d["code"] != codePrueba {
		t.Fatalf("al reconectar: %v", d)
	}
	// Sin acuse, se reenvía en la siguiente reconexión.
	fijarEnlaceConMadre(nil)
	b.conectar()
	esperarMensaje(t, b.salida, "oauth_codigo")
	// Con el acuse, ya no se reenvía.
	resultadoVinculacionGoogle(json.RawMessage(`{"state":"` + statePrueba + `","ok":true,"cuenta":"yo@ejemplo.com"}`))
	fijarEnlaceConMadre(nil)
	b.conectar()
	sinMensaje(t, b.salida, 200*time.Millisecond)

	// Una vuelta pendiente que ya caducó no sale: Google ya no la canjearía.
	vincMu.Lock()
	vincPendiente = &OutboundMessage{Type: "oauth_codigo", CallID: "v1", Payload: map[string]interface{}{"state": statePrueba, "code": codePrueba}}
	vincCaduca = time.Now().Add(-time.Second)
	vincMu.Unlock()
	fijarEnlaceConMadre(nil)
	b.conectar()
	sinMensaje(t, b.salida, 200*time.Millisecond)
	vincMu.Lock()
	quedo := vincPendiente
	vincMu.Unlock()
	if quedo != nil {
		t.Fatal("la caducada se descarta")
	}
	if strings.Contains(b.registro.String(), codePrueba) {
		t.Fatal("el reenvío tampoco escribe el code en el log")
	}
}

// Pedir otra sustituye a la anterior; oauth_cancelar solo cierra con el state propio.
func TestVincularGoogleSustituirYCancelar(t *testing.T) {
	b := prepararVinculacion(t)
	b.empezar(t, ordenVincular(direccionDeGooglePrueba(statePrueba), statePrueba, 60))
	<-b.abiertas
	if estado, _ := b.pedir(t, "/", ""); estado != http.StatusNotFound {
		t.Fatalf("raíz: %d", estado)
	}
	otro := "segundo-state_0123456789abcdef"
	if resp := b.empezar(t, ordenVincular(direccionDeGooglePrueba(otro), otro, 60)); resp["ok"] != true {
		t.Fatalf("la segunda vinculación sustituye a la primera: %v", resp)
	}
	<-b.abiertas
	if estado, _ := b.pedir(t, vuelta(statePrueba, codePrueba), ""); estado != http.StatusBadRequest {
		t.Fatalf("el state de la primera ya no vale: %d", estado)
	}
	cancelarVinculacionGoogle(json.RawMessage(`{"state":"` + statePrueba + `"}`))
	cancelarVinculacionGoogle(json.RawMessage(`{}`))
	if estado, _ := b.pedir(t, "/", ""); estado != http.StatusNotFound {
		t.Fatalf("un cancelar ajeno no cierra la vinculación en curso: %d", estado)
	}
	cancelarVinculacionGoogle(json.RawMessage(`{"state":"` + otro + `"}`))
	esperarPuertoCerrado(t, b.puerto)
	sinMensaje(t, b.salida, 200*time.Millisecond)
}

// Comprueba que una llamada colgada no se acumula: la siguiente se lanza solo cuando la anterior
// vuelve.
func TestLlamadaColgadaNoSeAcumula(t *testing.T) {
	registro := &registroDePrueba{}
	origLogger := logger
	logger = log.New(registro, "", 0)
	defer func() { logger = origLogger }()

	var l llamadaSinAcumular
	var mu sync.Mutex
	lanzadas := 0
	suelta := make(chan struct{})
	colgada := func() error {
		mu.Lock()
		lanzadas++
		mu.Unlock()
		<-suelta
		return nil
	}
	if err := l.hacer("prueba", 20*time.Millisecond, colgada); err == nil || errors.Is(err, errLlamadaEnVuelo) {
		t.Fatalf("la primera, pasado el plazo, falla por el plazo: %v", err)
	}
	if err := l.hacer("prueba", 20*time.Millisecond, colgada); !errors.Is(err, errLlamadaEnVuelo) {
		t.Fatalf("con la primera colgada, la segunda no se lanza: %v", err)
	}
	mu.Lock()
	n := lanzadas
	mu.Unlock()
	if n != 1 {
		t.Fatalf("solo un hilo colgado, no %d", n)
	}
	close(suelta)
	limite := time.Now().Add(2 * time.Second)
	for {
		err := l.hacer("prueba", time.Second, func() error { return nil })
		if err == nil {
			break
		}
		if !errors.Is(err, errLlamadaEnVuelo) || time.Now().After(limite) {
			t.Fatalf("cuando la colgada vuelve, la siguiente se lanza: %v", err)
		}
		time.Sleep(5 * time.Millisecond)
	}
	for time.Now().Before(limite) && !strings.Contains(registro.String(), "volvió tarde") {
		time.Sleep(5 * time.Millisecond)
	}
	if !strings.Contains(registro.String(), "prueba volvió tarde") {
		t.Fatalf("la que volvió tarde queda en el registro: %q", registro.String())
	}
}
