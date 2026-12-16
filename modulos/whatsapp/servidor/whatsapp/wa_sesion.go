package main

// Sesión de WhatsApp en Go: QR, estado y vinculación, con el vocabulario de eventos de `bridge.js`.
//
// Las llamadas usan `t` en vez de `type`.

import (
	"context"
	"encoding/base64"
	"errors"
	"fmt"
	"sync"
	"time"

	qrcode "github.com/skip2/go-qrcode"
	"go.mau.fi/whatsmeow"
	"go.mau.fi/whatsmeow/types"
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
	// La espera crece entre rondas cortas y se reinicia cuando una dura lo
	// normal (ver `rondaDeQRDemasiadoCorta`).
	var espera time.Duration
	for ronda := 1; ; ronda++ {
		empezo := time.Now()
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
		// Espera entre intentos de `Connect()`: sin ella, WhatsApp puede banear.
		// Al tope sale con error y el supervisor reinicia el motor.
		if duro := time.Since(empezo); duro < rondaDeQRDemasiadoCorta {
			if espera == 0 {
				espera = 15 * time.Second
			}
			if espera > topeDeEsperaParaReponer {
				return fmt.Errorf("WhatsApp cierra el canal del QR nada más abrirlo"+
					" (la última ronda duró %s); no insisto más", duro.Round(time.Second))
			}
			aviso("la ronda %d se cayó en %s; espero %s antes de pedir códigos nuevos",
				ronda, duro.Round(time.Second), espera)
			select {
			case <-time.After(espera):
			case <-ctx.Done():
				return ctx.Err()
			}
			espera *= 2
			continue
		}
		espera = 0
		aviso("nadie escaneó todavía; pidiendo códigos nuevos (ronda %d)", ronda+1)
	}
}

// Mínimo de una ronda de QR sana; si acaba antes, WhatsApp cerró el canal y no caducó el código.
// Con 30 s, una espera normal no activa el freno.
const rondaDeQRDemasiadoCorta = 30 * time.Second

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
	// Cada ronda llama a `Connect()`: agotado el canal, whatsmeow desconecta y no llegan más
	// códigos. `ErrAlreadyConnected` no es fallo.
	if ronda == 1 {
		s.estado("connecting", nil)
	}
	if err := s.wa.Connect(); err != nil && !errors.Is(err, whatsmeow.ErrAlreadyConnected) {
		return false, fmt.Errorf("no pude conectar: %w", err)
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
		case "err-client-outdated", "err-scanned-without-multidevice":
			// Si WhatsApp rechaza la vinculación después de escanear, pedir códigos nuevos
			// no lo arregla. Se sale con error en vez de reintentar.
			return false, fmt.Errorf("WhatsApp rechaza la vinculación (%s);"+
				" reintentar no lo arregla", ev.Event)
		default:
			// El fallo de emparejamiento llega como último evento del canal. Se informa el
			// error real, no un mensaje genérico de «nadie escaneó».
			if ev.Error != nil {
				aviso("ERROR: el emparejamiento falló: %v", ev.Error)
			} else {
				aviso("ERROR: WhatsApp cerró el canal del QR con %q", ev.Event)
			}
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
			// Al conectar se pide la lista completa: lo cambiado con el motor caído no llega como
			// evento. Con plazo y en goroutine, para no frenar `Connected`.
			if s.wa.Store.ID != nil {
				go mandarLaListaNegra(s.wa, s.cabeza, "al conectar")
			}
		case *events.Blocklist:
			s.deLaListaNegra(ev)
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
			// Al perder la sesión, `/estado` deja de publicar el número; si no, seguiría
			// diciendo vinculado:true.
			if s.srv != nil {
				s.srv.PerderLaSesion(ev.Reason.String())
			}
			s.estado("logged_out", map[string]any{"motivo": ev.Reason.String()})
		case events.PermanentDisconnect:
			// Va tras `*events.LoggedOut`, que también cumple la interfaz de corte permanente.
			// Solo avisa por stderr: reponer lo hace el lazo de conexión.
			aviso("ERROR: WHATSAPP CORTÓ Y NO VA A RECONECTAR SOLO: %s."+
				" El lazo de la conexión lo reintenta; si se repite sin parar,"+
				" hay otra sesión con este número o la cuenta está sancionada.",
				ev.PermanentDisconnectDescription())
			// `ClientOutdated` se arregla en el lazo de reconexión, antes de `Connect()`
			// (`ponerseAlDiaConWhatsApp`). Aquí solo se marca.
			if _, ok := ev.(*events.ClientOutdated); ok {
				versionPorRevisar.Store(true)
			}
		case *events.StreamError:
			// `StreamError` no es permanente, pero su código es lo único que dice la causa.
			aviso("ERROR: error de flujo de WhatsApp, código %s", ev.Code)
		case *events.KeepAliveTimeout:
			// El socket sigue abierto sin respuesta: `IsConnected()` da true.
			// Aviso y no error: se emite en cada ping fallido, y los errores se muestran siempre.
			aviso("AVISO: WhatsApp no contesta al latido (fallo %d, último bueno hace %s);"+
				" el cable sigue abierto y `conectado` dice true",
				ev.ErrorCount, time.Since(ev.LastSuccess).Round(time.Second))
		case *events.KeepAliveRestored:
			aviso("WhatsApp volvió a contestar al latido")
		case *events.OfflineSyncCompleted:
			s.cabeza.Enviar(map[string]any{
				"type": "sync", "estado": "listo",
			})
		}
	})
}

// Si WhatsApp no dice qué cambió, manda la lista entera.
// La relectura va en goroutine: un IQ de 15 s en la cola de eventos retrasaría los mensajes.
func (s *SesionDeWhatsApp) deLaListaNegra(ev *events.Blocklist) {
	plazo, cancelar := context.WithTimeout(context.Background(), plazoDelBloqueo)
	defer cancelar()
	if cambios, vale := eventoDeLosCambios(plazo, s.wa, ev); vale {
		s.cabeza.Enviar(cambios)
		return
	}
	go mandarLaListaNegra(s.wa, s.cabeza, "WhatsApp pidió releerla")
}

// Arma el evento de cambios. Devuelve false si no se puede, y entonces hay que
// releer la lista entera.
func eventoDeLosCambios(ctx context.Context, wa *whatsmeow.Client, ev *events.Blocklist) (map[string]any, bool) {
	if ev == nil || ev.Action == events.BlocklistActionModify || len(ev.Changes) == 0 {
		return nil, false
	}
	cambios := make([]map[string]any, 0, len(ev.Changes))
	for _, c := range ev.Changes {
		if c.Action != events.BlocklistChangeActionBlock && c.Action != events.BlocklistChangeActionUnblock {
			return nil, false
		}
		fila := unBloqueado(ctx, wa, c.JID)
		fila["action"] = string(c.Action)
		cambios = append(cambios, fila)
	}
	return map[string]any{"type": "blocklist", "completa": false, "cambios": cambios}, true
}

// Arma el evento completo a partir de la lista. `bloqueados` sale siempre como
// lista, aunque esté vacía: un null no significa «nadie bloqueado».
func eventoDeLaListaEntera(ctx context.Context, wa *whatsmeow.Client, lista *types.Blocklist) map[string]any {
	bloqueados := make([]map[string]any, 0)
	if lista != nil {
		for _, jid := range lista.JIDs {
			bloqueados = append(bloqueados, unBloqueado(ctx, wa, jid))
		}
	}
	return map[string]any{"type": "blocklist", "completa": true, "bloqueados": bloqueados}
}

// `alt` es la otra grafía del `jid`, si whatsmeow la conoce: sin ella Python no asocia un `@lid`.
func unBloqueado(ctx context.Context, wa *whatsmeow.Client, jid types.JID) map[string]any {
	fila := map[string]any{"jid": jid.ToNonAD().String(), "alt": ""}
	if alt := grafiaAlternaDe(ctx, wa, jid); !alt.IsEmpty() {
		fila["alt"] = alt.String()
	}
	return fila
}

// Manda la lista de bloqueados completa.
// Un fallo solo se registra: se vuelve a pedir en la siguiente conexión.
func mandarLaListaNegra(wa *whatsmeow.Client, cabeza Cabeza, porQue string) {
	plazo, cancelar := context.WithTimeout(context.Background(), plazoDelBloqueo)
	defer cancelar()
	lista, err := leerBloqueados(plazo, wa)
	if err != nil {
		aviso("AVISO: no pude leer la lista de bloqueados (%s): %v", porQue, err)
		return
	}
	evento := eventoDeLaListaEntera(plazo, wa, lista)
	aviso("lista de bloqueados (%s): %d", porQue, len(evento["bloqueados"].([]map[string]any)))
	cabeza.Enviar(evento)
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
