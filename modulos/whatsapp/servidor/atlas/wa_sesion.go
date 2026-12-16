package main

// Sesión de WhatsApp en Go: QR, estado y vinculación, con el vocabulario de eventos de `bridge.js`.
//
// Las llamadas usan `t` en vez de `type`.

import (
	"context"
	"encoding/base64"
	"fmt"
	"sync"

	qrcode "github.com/skip2/go-qrcode"
	"go.mau.fi/whatsmeow"
	"go.mau.fi/whatsmeow/types/events"
)

// Lado en píxeles del PNG del QR. 512 deja margen para pantallas densas;
// la GUI lo muestra en un `<img>` de 220x220 (`core/gui.py`).
const ladoDelQR = 512

// Traduce el ciclo de vida de whatsmeow al contrato de `bridge.js`.
// No decide nada: solo informa de lo que pasa.
type SesionDeWhatsApp struct {
	wa     *whatsmeow.Client
	cabeza Cabeza
	srv    *Servidor

	mu        sync.Mutex
	conectado bool
}

func NuevaSesion(wa *whatsmeow.Client, cabeza Cabeza, srv *Servidor) *SesionDeWhatsApp {
	return &SesionDeWhatsApp{wa: wa, cabeza: cabeza, srv: srv}
}

// Convierte el código del QR en un data-URL PNG. La GUI lo usa en un `<img src>`,
// por eso tiene que recibir una imagen y no el texto del código.
func pngDelQR(codigo string) (string, error) {
	png, err := qrcode.Encode(codigo, qrcode.Medium, ladoDelQR)
	if err != nil {
		return "", fmt.Errorf("no pude dibujar el QR: %w", err)
	}
	return "data:image/png;base64," + base64.StdEncoding.EncodeToString(png), nil
}

// Repite rondas de QR hasta escanear: cada código caduca a los ~20 s. Solo Ctrl+C detiene el bucle.
// Se llama solo sin sesión guardada.
func (s *SesionDeWhatsApp) Vincular(ctx context.Context) error {
	for ronda := 1; ; ronda++ {
		hecho, err := s.unaRondaDeQR(ctx, ronda)
		if err != nil {
			return err
		}
		if hecho {
			return nil
		}
		if ctx.Err() != nil {
			return ctx.Err()
		}
		aviso("nadie escaneó todavía; pidiendo códigos nuevos (ronda %d)", ronda+1)
	}
}

// unaRondaDeQR agota un canal de códigos. Devuelve true si se vinculó.
func (s *SesionDeWhatsApp) unaRondaDeQR(ctx context.Context, ronda int) (bool, error) {
	canal, err := s.wa.GetQRChannel(ctx)
	if err != nil {
		// Si ya hay sesión, whatsmeow no da canal de QR. No es un error: significa
		// que el QR se escaneó mientras tanto.
		if s.wa.Store.ID != nil {
			return true, nil
		}
		return false, fmt.Errorf("no pude pedir el canal del QR: %w", err)
	}
	if ronda == 1 {
		s.estado("connecting", nil)
		if err := s.wa.Connect(); err != nil {
			return false, fmt.Errorf("no pude conectar: %w", err)
		}
	}

	vinculado := false
	for ev := range canal {
		switch ev.Event {
		case "code":
			imagen, err := pngDelQR(ev.Code)
			if err != nil {
				aviso("%v", err)
				continue
			}
			// Envía el QR por dos vías: el evento para la GUI y el crudo para `/qr`,
			// por si Atlas se conecta después de que se emitiera.
			s.cabeza.Enviar(map[string]any{"type": "qr", "data": imagen})
			if s.srv != nil {
				s.srv.PonerQR(ev.Code)
			}
			aviso("QR nuevo mandado a la GUI (%d bytes de PNG)", len(imagen))
		case "success":
			aviso("VINCULADO")
			vinculado = true
		case "timeout":
			// WhatsApp caduca cada QR a los ~20 s y manda otro. El aviso lo dice para
			// que no parezca un bloqueo.
			aviso("ese QR caducó; WhatsApp mandará otro")
		}
	}
	// Si el canal se cierra y hay sesión en el almacén, el QR se escaneó,
	// aunque no se haya visto el evento "success" (puede llegar justo al cerrar).
	return vinculado || s.wa.Store.ID != nil, nil
}

func (s *SesionDeWhatsApp) Escuchar() {
	s.wa.AddEventHandler(func(crudo any) {
		switch ev := crudo.(type) {
		case *events.Connected:
			s.mu.Lock()
			s.conectado = true
			s.mu.Unlock()
			s.estado("connected", s.datosDeLaSesion())
			if s.srv != nil && s.wa.Store.ID != nil {
				s.srv.PonerVinculado(s.wa.Store.ID.String())
			}
		case *events.Disconnected:
			s.mu.Lock()
			s.conectado = false
			s.mu.Unlock()
			s.estado("disconnected", nil)
		case *events.LoggedOut:
			// Sesión perdida: hace falta un QR nuevo, así que reintentar no sirve. El aviso va
			// también a la terminal, porque sin cabeza enganchada se perdería.
			aviso("SESION CERRADA POR WHATSAPP (%s). Hay que volver a escanear"+
				" el QR; whatsmeow ya borró el dispositivo guardado.",
				ev.Reason.String())
			s.mu.Lock()
			s.conectado = false
			s.mu.Unlock()
			s.estado("logged_out", map[string]any{"motivo": ev.Reason.String()})
		case *events.OfflineSyncCompleted:
			s.cabeza.Enviar(map[string]any{
				"type": "sync", "estado": "listo",
			})
		}
	})
}

func (s *SesionDeWhatsApp) datosDeLaSesion() map[string]any {
	if s.wa.Store.ID == nil {
		return nil
	}
	propio := s.wa.Store.ID
	extra := map[string]any{
		"phone":   propio.User,
		"own_jid": propio.ToNonAD().String(),
		"nombre":  s.wa.Store.PushName,
	}
	// El @lid identifica el chat consigo mismo (el canal admin). Sin él, Atlas no
	// reconoce sus propios mensajes y el canal admin queda mudo.
	if lid := s.wa.Store.GetLID(); !lid.IsEmpty() {
		extra["own_lid"] = lid.ToNonAD().String()
		extra["self_chat"] = lid.ToNonAD().String()
	}
	return extra
}

// Devuelve `datosDeLaSesion` para quien está fuera del paquete.
// Lo usa el servidor al enganchar una cabeza nueva (`servidor.go::avisarDelEstado`).
func (s *SesionDeWhatsApp) Foto() map[string]any {
	return s.datosDeLaSesion()
}

func (s *SesionDeWhatsApp) estado(cual string, extra map[string]any) {
	m := map[string]any{"type": "status", "state": cual}
	for k, v := range extra {
		m[k] = v
	}
	s.cabeza.Enviar(m)
}
