package main

// Interfaz del motor para ATLAS. Escucha en 127.0.0.1 salvo
// `ATLAS_WHATSAPP_ESCUCHA`; expone la sesión de WhatsApp.

import (
	"context"
	"encoding/json"
	"fmt"
	"net"
	"net/http"
	"os"
	"sync"
	"time"

	"github.com/coder/websocket"
)

const puertoPorDefecto = "8790"

type Servidor struct {
	mu        sync.Mutex
	qr        string
	numero    string
	vinculado bool
	desde     time.Time

	// Motivo por el que WhatsApp cerró la sesión. Vacío si la sesión no se perdió.
	sesionPerdida string

	// Deja listo el motor para un QR nuevo. Tras perder la sesión hay que reiniciar:
	// el cliente de whatsmeow no se reutiliza. Lo implementa `main.go`.
	PedirQR func() (reinicia bool, err error)

	cabeza *CabezaWS
	http   *http.Server

	// Lo implementa `main.go`, que tiene el cliente.
	Desvincular func() (string, error)

	// Baja la conexión sin desvincular; Reconectar la sube sin QR nuevo.
	// whatsmeow no reconecta solo tras `Disconnect()`.
	Desconectar func() error
	Reconectar  func() error

	// Indica si el socket con WhatsApp está vivo ahora. No es lo mismo que `vinculado` (sesión
	// guardada en disco). Lo asigna `main.go`.
	Conectado func() bool

	// Quién es la sesión (`own_jid`, `own_lid`, `self_chat`). Es función porque el
	// `@lid` aparece tras vincular; una copia al arrancar estaría vacía.
	FotoDeLaSesion func() map[string]any
}

func NuevoServidor(cabeza *CabezaWS) *Servidor {
	return &Servidor{cabeza: cabeza, desde: time.Now()}
}

func (s *Servidor) PonerQR(codigo string) {
	s.mu.Lock()
	s.qr, s.vinculado, s.sesionPerdida = codigo, false, ""
	s.mu.Unlock()
}

func (s *Servidor) PonerVinculado(numero string) {
	s.mu.Lock()
	s.qr, s.numero, s.vinculado, s.sesionPerdida = "", numero, true, ""
	s.mu.Unlock()
}

// Registra que WhatsApp cerró la sesión (p. ej. desde el teléfono).
// Deja de anunciar el número, porque el dispositivo ya no está vinculado.
func (s *Servidor) PerderLaSesion(motivo string) {
	if motivo == "" {
		motivo = "sesion cerrada"
	}
	s.mu.Lock()
	s.qr, s.numero, s.vinculado, s.sesionPerdida = "", "", false, motivo
	s.mu.Unlock()
}

func (s *Servidor) foto() map[string]any {
	// La llamada se lee de la viva (`laDeAhora()`), no de una copia que haya que mantener.
	// Se consulta antes de tomar `s.mu`, para no anidar dos cerrojos.
	llamada := ""
	if l := laDeAhora(); l != nil {
		llamada = l.c.ID()
	}
	s.mu.Lock()
	defer s.mu.Unlock()
	return map[string]any{
		"vinculado":         s.vinculado,
		"numero":            s.numero,
		"hay_qr":            s.qr != "",
		"llamada":           llamada,
		"cabeza_enganchada": s.cabeza.Viva(),
		"conectado":         s.Conectado != nil && s.Conectado(),
		"en_pie_segundos":   int(time.Since(s.desde).Seconds()),
		// Con la sesión cerrada, `/estado` devuelve `sesion_perdida` y `motivo_sesion`. Hace falta
		// vincular con QR nuevo; `/reconectar` no sirve.
		"sesion_perdida": s.sesionPerdida != "",
		"motivo_sesion":  s.sesionPerdida,
	}
}

// Informa a la cabeza recién enganchada del estado actual,
// con el mismo vocabulario que el motor usa en marcha normal.
func (s *Servidor) avisarDelEstado() {
	s.mu.Lock()
	qr, numero, vinculado := s.qr, s.numero, s.vinculado
	s.mu.Unlock()

	if vinculado {
		s.cabeza.Enviar(map[string]any{"t": "listo", "numero": numero})

		// Emite también el `status` de los chats (vocabulario `type`); sin él no llegan
		// `self_chat` ni `own_lid`.
		if s.FotoDeLaSesion != nil {
			foto := map[string]any{"type": "status", "state": "connected"}
			for k, v := range s.FotoDeLaSesion() {
				foto[k] = v
			}
			s.cabeza.Enviar(foto)
		}
	}
	if qr != "" {
		s.cabeza.Enviar(map[string]any{"t": "qr", "codigo": qr})
	}
	if l := laDeAhora(); l != nil {
		// La foto repite los mensajes de `cablear`, en su orden. Python descarta los repetidos.
		// `contestada` va siempre el último. Nada de sondeo periódico.
		l.mu.Lock()
		aceptada := l.aceptada
		l.mu.Unlock()
		if l.saliente {
			s.cabeza.Enviar(map[string]any{
				"t": "llamando", "callId": l.c.ID(), "a": l.de, "aparatos": l.c.AparatosDeLaOferta(),
			})
		} else {
			s.cabeza.Enviar(l.avisoDeEntrante())
		}
		if aceptada {
			s.cabeza.Enviar(map[string]any{"t": "contestada", "callId": l.c.ID()})
		}
	}
}

func responderJSON(w http.ResponseWriter, cuerpo any) {
	w.Header().Set("Content-Type", "application/json; charset=utf-8")
	// Sin caché: un QR guardado en caché es un QR que ya no sirve.
	w.Header().Set("Cache-Control", "no-store")
	_ = json.NewEncoder(w).Encode(cuerpo)
}

func (s *Servidor) Arrancar(ctx context.Context) (string, error) {
	escucha := os.Getenv("ATLAS_WHATSAPP_ESCUCHA")
	if escucha == "" {
		escucha = "127.0.0.1:" + puertoPorDefecto
	}

	mux := http.NewServeMux()

	mux.HandleFunc("/salud", func(w http.ResponseWriter, r *http.Request) {
		responderJSON(w, map[string]any{"ok": true, "que": "motor de whatsapp de atlas"})
	})

	mux.HandleFunc("/estado", func(w http.ResponseWriter, r *http.Request) {
		responderJSON(w, s.foto())
	})

	mux.HandleFunc("/qr", func(w http.ResponseWriter, r *http.Request) {
		s.mu.Lock()
		qr, vinculado := s.qr, s.vinculado
		s.mu.Unlock()
		responderJSON(w, map[string]any{"qr": qr, "vinculado": vinculado})
	})

	// Cierra la sesión de WhatsApp y empieza de cero. Va por HTTP, no por el canal.
	// Solo POST: un GET lo dispararía cualquiera con la URL.
	mux.HandleFunc("/desvincular", func(w http.ResponseWriter, r *http.Request) {
		if r.Method != http.MethodPost {
			w.Header().Set("Allow", "POST")
			http.Error(w, "usa POST para desvincular", http.StatusMethodNotAllowed)
			return
		}
		if s.Desvincular == nil {
			responderJSON(w, map[string]any{
				"ok": false, "error": "este modo no sabe desvincular"})
			return
		}
		aviso("DESVINCULAR pedido desde ATLAS")
		detalle, err := s.Desvincular()
		if err != nil {
			aviso("no se pudo desvincular: %v", err)
			responderJSON(w, map[string]any{"ok": false, "error": err.Error()})
			return
		}
		s.mu.Lock()
		s.vinculado, s.numero, s.qr = false, "", ""
		s.mu.Unlock()
		aviso("DESVINCULADO. %s", detalle)
		aviso("Ctrl+C y vuelve a lanzarme para escanear un QR nuevo.")
		responderJSON(w, map[string]any{"ok": true, "detalle": detalle})
	})

	// Baja la conexión con WhatsApp sin desvincular. La sesión se conserva en
	// `meow.db`; se vuelve con /reconectar, sin QR. Solo POST.
	mux.HandleFunc("/desconectar", func(w http.ResponseWriter, r *http.Request) {
		if r.Method != http.MethodPost {
			w.Header().Set("Allow", "POST")
			http.Error(w, "usa POST para desconectar", http.StatusMethodNotAllowed)
			return
		}
		if s.Desconectar == nil {
			responderJSON(w, map[string]any{"ok": false, "error": "este modo no sabe desconectar"})
			return
		}
		aviso("DESCONECTAR pedido desde ATLAS (la sesion se conserva)")
		if err := s.Desconectar(); err != nil {
			responderJSON(w, map[string]any{"ok": false, "error": err.Error()})
			return
		}
		responderJSON(w, map[string]any{"ok": true})
	})

	// Vuelve a conectar tras /desconectar. Sin QR: la sesión sigue guardada. Solo POST.
	mux.HandleFunc("/reconectar", func(w http.ResponseWriter, r *http.Request) {
		if r.Method != http.MethodPost {
			w.Header().Set("Allow", "POST")
			http.Error(w, "usa POST para reconectar", http.StatusMethodNotAllowed)
			return
		}
		if s.Reconectar == nil {
			responderJSON(w, map[string]any{"ok": false, "error": "este modo no sabe reconectar"})
			return
		}
		aviso("RECONECTAR pedido desde ATLAS")
		if err := s.Reconectar(); err != nil {
			// Un dispositivo borrado no se reconecta: hay que vincularlo. `sesion_perdida` es una
			// clave propia, para no depender del texto del error.
			responderJSON(w, map[string]any{"ok": false, "error": err.Error(),
				"sesion_perdida": err == errSesionPerdida})
			return
		}
		responderJSON(w, map[string]any{"ok": true})
	})

	// Deja listo el motor para un QR nuevo («Vincular WhatsApp»). Solo POST.
	// Con sesión viva se niega; tras perder la sesión hay que reiniciar.
	mux.HandleFunc("/vincular", func(w http.ResponseWriter, r *http.Request) {
		if r.Method != http.MethodPost {
			w.Header().Set("Allow", "POST")
			http.Error(w, "usa POST para vincular", http.StatusMethodNotAllowed)
			return
		}
		if s.PedirQR == nil {
			responderJSON(w, map[string]any{"ok": false, "error": "este modo no sabe vincular"})
			return
		}
		reinicia, err := s.PedirQR()
		if err != nil {
			responderJSON(w, map[string]any{"ok": false, "error": err.Error()})
			return
		}
		responderJSON(w, map[string]any{"ok": true, "reinicia": reinicia})
	})

	// Pone el modo `personal` (solo el canal admin) o `completo`. Decide si se
	// contesta una llamada entrante. Solo POST.
	mux.HandleFunc("/modo", func(w http.ResponseWriter, r *http.Request) {
		if r.Method != http.MethodPost {
			w.Header().Set("Allow", "POST")
			http.Error(w, "usa POST para poner el modo", http.StatusMethodNotAllowed)
			return
		}
		var cuerpo struct {
			Personal bool `json:"personal"`
		}
		if err := json.NewDecoder(r.Body).Decode(&cuerpo); err != nil {
			responderJSON(w, map[string]any{"ok": false, "error": "cuerpo invalido: " + err.Error()})
			return
		}
		ponerModoPersonal(cuerpo.Personal)
		aviso("MODO puesto desde ATLAS: personal=%v", cuerpo.Personal)
		responderJSON(w, map[string]any{"ok": true})
	})

	// APAGAR: parada limpia y ordenada solicitada por ATLAS (el proceso padre) al cerrarse.
	mux.HandleFunc("/apagar", func(w http.ResponseWriter, r *http.Request) {
		if r.Method != http.MethodPost {
			w.Header().Set("Allow", "POST")
			http.Error(w, "usa POST para apagar", http.StatusMethodNotAllowed)
			return
		}
		aviso("APAGAR pedido desde ATLAS: cerrando conexión de WhatsApp y saliendo...")
		if s.Desconectar != nil {
			_ = s.Desconectar()
		}
		responderJSON(w, map[string]any{"ok": true, "mensaje": "apagando motor"})
		go func() {
			time.Sleep(100 * time.Millisecond)
			os.Exit(0)
		}()
	})

	mux.HandleFunc("/canal", func(w http.ResponseWriter, r *http.Request) {
		conn, err := websocket.Accept(w, r, &websocket.AcceptOptions{
			// Acepta cualquier origen: solo escucha en localhost y quien llama es ATLAS,
			// no un navegador con una pestaña abierta.
			InsecureSkipVerify: true,
		})
		if err != nil {
			aviso("no pude aceptar el canal: %v", err)
			return
		}
		// Sin tope de tiempo: una llamada puede durar lo que sea, y el canal debe
		// aguantar en silencio entre una llamada y otra.
		conn.SetReadLimit(8 << 20)
		s.cabeza.Enganchar(conn)
		// Envía el estado en cada enganche, además de la cola, que se entrega una sola vez.
		s.avisarDelEstado()
		// Para distinguir desde fuera «enganchada sin novedad» de «no enganchada».
		aviso("ATLAS SE ENGANCHÓ (%s)", r.RemoteAddr)
		s.cabeza.Leer(r.Context(), conn)
		aviso("ATLAS se desenganchó; el módulo sigue en pie")
	})

	mux.HandleFunc("/", func(w http.ResponseWriter, r *http.Request) {
		if r.URL.Path != "/" {
			http.NotFound(w, r)
			return
		}
		f := s.foto()
		s.mu.Lock()
		qr := s.qr
		s.mu.Unlock()
		w.Header().Set("Content-Type", "text/html; charset=utf-8")
		estado := "SIN VINCULAR"
		if f["vinculado"].(bool) {
			estado = "vinculado como " + s.numero
		}
		cuerpo := "<h1>Motor de WhatsApp de Atlas</h1>"
		cuerpo += fmt.Sprintf("<p><b>%s</b></p>", estado)
		cuerpo += fmt.Sprintf("<p>cabeza enganchada: %v · en pie: %v s</p>",
			f["cabeza_enganchada"], f["en_pie_segundos"])
		if qr != "" {
			// Muestra el QR en esta página: así no compite con otro proceso que escriba el mismo
			// estado del panel.
			cuerpo += "<p>Escanea este código con WhatsApp del teléfono:<br>"
			cuerpo += "<small>Ajustes &rarr; Dispositivos vinculados &rarr; Vincular un dispositivo</small></p>"
			if imagen, err := pngDelQR(qr); err == nil {
				cuerpo += "<img src='" + imagen + "' width='300' height='300' " +
					"style='background:#fff;padding:12px;border-radius:12px'>"
			}
			// WhatsApp caduca cada QR y genera otro, así que la página se refresca sola.
			cuerpo += "<p><small>Se refresca solo cada 5 s (WhatsApp cambia el código).</small></p>"
			cuerpo += "<script>setTimeout(function(){location.reload()},5000)</script>"
		}
		cuerpo += "<p><a href='/estado'>/estado</a> · <a href='/qr'>/qr</a> · <a href='/salud'>/salud</a></p>"
		_, _ = w.Write([]byte(cuerpo))
	})

	// Escucha antes de devolver el control, para saber ya si el puerto está ocupado. Al revés,
	// /salud respondería antes de que hubiera oyente.
	oyente, err := net.Listen("tcp", escucha)
	if err != nil {
		return "", fmt.Errorf("no pude escuchar en %s: %w", escucha, err)
	}
	s.http = &http.Server{Handler: mux}
	go func() {
		if err := s.http.Serve(oyente); err != nil && err != http.ErrServerClosed {
			aviso("el servidor se cayó: %v", err)
		}
	}()
	go func() {
		<-ctx.Done()
		cerrar, cancelar := context.WithTimeout(context.Background(), 3*time.Second)
		defer cancelar()
		_ = s.http.Shutdown(cerrar)
	}()
	return "http://" + oyente.Addr().String(), nil
}
