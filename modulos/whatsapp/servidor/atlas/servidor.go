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
	llamada   string
	desde     time.Time

	cabeza *CabezaWS
	http   *http.Server

	// Lo implementa `main.go`, que tiene el cliente.
	Desvincular func() (string, error)

	// Baja la conexión sin desvincular; Reconectar la sube sin QR nuevo.
	// whatsmeow no reconecta solo tras `Disconnect()`.
	Desconectar func() error
	Reconectar  func() error

	// Quién es la sesión (`own_jid`, `own_lid`, `self_chat`). Es función porque el
	// `@lid` aparece tras vincular; una copia al arrancar estaría vacía.
	FotoDeLaSesion func() map[string]any
}

func NuevoServidor(cabeza *CabezaWS) *Servidor {
	return &Servidor{cabeza: cabeza, desde: time.Now()}
}

func (s *Servidor) PonerQR(codigo string) {
	s.mu.Lock()
	s.qr, s.vinculado = codigo, false
	s.mu.Unlock()
}

func (s *Servidor) PonerVinculado(numero string) {
	s.mu.Lock()
	s.qr, s.numero, s.vinculado = "", numero, true
	s.mu.Unlock()
}

func (s *Servidor) PonerLlamada(id string) {
	s.mu.Lock()
	s.llamada = id
	s.mu.Unlock()
}

func (s *Servidor) foto() map[string]any {
	s.mu.Lock()
	defer s.mu.Unlock()
	return map[string]any{
		"vinculado":         s.vinculado,
		"numero":            s.numero,
		"hay_qr":            s.qr != "",
		"llamada":           s.llamada,
		"cabeza_enganchada": s.cabeza.Viva(),
		"en_pie_segundos":   int(time.Since(s.desde).Seconds()),
	}
}

// Informa a la cabeza recién enganchada del estado actual,
// con el mismo vocabulario que el motor usa en marcha normal.
func (s *Servidor) avisarDelEstado() {
	s.mu.Lock()
	qr, numero, vinculado, llamada := s.qr, s.numero, s.vinculado, s.llamada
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
	if llamada != "" {
		// Si hay una llamada viva al enganchar la cabeza, se le avisa con `llamada_en_curso`,
		// para que se entere aunque haya reiniciado durante la llamada.
		s.cabeza.Enviar(map[string]any{"t": "llamada_en_curso", "callId": llamada})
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
			responderJSON(w, map[string]any{"ok": false, "error": err.Error()})
			return
		}
		responderJSON(w, map[string]any{"ok": true})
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
