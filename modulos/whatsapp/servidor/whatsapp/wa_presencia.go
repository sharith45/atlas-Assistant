package main

// Ajustes que deciden qué mensajes entrega WhatsApp: cambiarlos pierde mensajes en silencio, sin
// error. Ver `bridge.js:540` y `:567`.

import (
	"context"
	"net/http"
	"sync/atomic"
	"time"

	"go.mau.fi/whatsmeow"
	"go.mau.fi/whatsmeow/proto/waCompanionReg"
	"go.mau.fi/whatsmeow/store"
	"go.mau.fi/whatsmeow/types"
	"go.mau.fi/whatsmeow/types/events"
	"google.golang.org/protobuf/proto"
)

// Intervalo de comprobación de la conexión con WhatsApp.
// Tiene reloj propio: sin conexión, Atlas no recibe mensajes.
const cadaCuantoMirarLaConexion = 15 * time.Second

// Tope de la espera entre reintentos (15 s a 4 min); sin pausa, WhatsApp puede banear.
// La espera se reinicia al volver la conexión.
const topeDeEsperaParaReponer = 4 * time.Minute

// Versión del cliente web, preguntada a WhatsApp Web; solo avanza.
// Sin actualizarla, al subir la mínima llega «Client outdated (405)».
const plazoParaPreguntarLaVersion = 15 * time.Second

// Marca para volver a preguntar la versión. La activa `ClientOutdated`; la consume quien reconecta,
// antes de `Connect()`. No tocarla a medio conectar.
var versionPorRevisar atomic.Bool

func masNueva(a, b store.WAVersionContainer) bool {
	for i := range a {
		if a[i] != b[i] {
			return a[i] > b[i]
		}
	}
	return false
}

// Pregunta a WhatsApp Web su versión y, si es más nueva, la usa desde el siguiente `Connect()`.
func ponerseAlDiaConWhatsApp(ctx context.Context, porque string) {
	c, cancelar := context.WithTimeout(ctx, plazoParaPreguntarLaVersion)
	defer cancelar()
	antes := store.GetWAVersion()
	nueva, err := whatsmeow.GetLatestVersion(c, &http.Client{Timeout: plazoParaPreguntarLaVersion})
	if err != nil {
		aviso("no pude preguntarle a WhatsApp Web su versión (%s): %v; sigo con la %s", porque, err, antes)
		return
	}
	if !masNueva(*nueva, antes) {
		if porque != "al arrancar" {
			// Si WhatsApp dice «outdated» y la web no tiene una versión más nueva, el fallo está
			// en la librería (un cambio de protocolo). Se avisa de ello.
			aviso("WhatsApp Web va por la %s y este motor ya manda la %s: si WhatsApp"+
				" sigue diciendo «outdated», hay que actualizar whatsmeow", *nueva, antes)
		}
		return
	}
	store.SetWAVersion(*nueva)
	aviso("versión de WhatsApp Web al día (%s): %s → %s", porque, antes, *nueva)
}

// Prepara cómo se presenta el dispositivo. Se llama antes de `Connect()`:
// son datos del registro, y cambiarlos después no toca una sesión establecida.
func AjustarAntesDeConectar() {
	// Nombre que se ve en "Dispositivos vinculados" del teléfono.
	// whatsmeow se anuncia con su propio nombre por defecto; "Atlas" lo hace reconocible.
	store.DeviceProps.Os = proto.String("Atlas")
	store.DeviceProps.PlatformType = waCompanionReg.DeviceProps_DESKTOP.Enum()

	// Pide el sync completo solo al vincular: al reconectar, WhatsApp no envía chats, nombres ni
	// sin leer, que llegan una vez en el sync del QR.
	store.DeviceProps.RequireFullSync = proto.Bool(true)
}

// Espera máxima a que WhatsApp entregue lo atrasado antes de decir «no disponible».
// Sin `events.OfflineSyncCompleted`, se dice igual.
const plazoParaLoAtrasado = 5 * time.Minute

// Margen de orden: el fin de lo atrasado puede llegar hasta este tiempo antes de `Connected` y
// cuenta de esa conexión.
const margenDeOrden = 10 * time.Second

// Decide si toca decir «no disponible» en la conexión `n`.
// `dicha`: conexión ya avisada (-1: ninguna). `alDia`: fin de lo atrasado (cero: nunca).
func tocaDecirNoDisponible(n, dicha int64, abierta, alDia, ahora time.Time, listo, logueado bool) bool {
	if dicha == n || !listo || !logueado {
		return false
	}
	if !alDia.IsZero() && !alDia.Before(abierta.Add(-margenDeOrden)) {
		return true
	}
	return ahora.Sub(abierta) >= plazoParaLoAtrasado
}

// Vigila la conexión y la repone si cae. Deja la presencia en «no disponible», nunca «en línea».
// Sin sesión no hay presencia que anunciar.
func MantenerLaConexion(ctx context.Context, wa *whatsmeow.Client) {
	// Sin sesión no hay presencia que anunciar. whatsmeow no envía presencia sin `PushName`, que
	// solo existe tras vincular.
	listo := func() bool {
		return wa.Store.ID != nil && wa.Store.PushName != ""
	}
	// Dice «no disponible» una vez por conexión.
	// El `PushName` llega tras `Connected`, así que el tic de abajo también lo repasa.
	var conexion, dicha, abierta, alDia atomic.Int64
	dicha.Store(-1)
	abierta.Store(time.Now().UnixNano())
	noDisponible := func() {
		n := conexion.Load()
		var fin time.Time
		if a := alDia.Load(); a != 0 {
			fin = time.Unix(0, a)
		}
		if !tocaDecirNoDisponible(n, dicha.Load(), time.Unix(0, abierta.Load()), fin,
			time.Now(), listo(), wa.IsLoggedIn()) {
			return
		}
		if err := wa.SendPresence(ctx, types.PresenceUnavailable); err != nil {
			aviso("no pude decirle a WhatsApp que Atlas no cuenta como «en línea»: %v", err)
			return
		}
		dicha.Store(n)
	}
	wa.AddEventHandler(func(ev any) {
		switch ev.(type) {
		case *events.Connected:
			abierta.Store(time.Now().UnixNano())
			conexion.Add(1)
			go noDisponible()
		case *events.OfflineSyncCompleted:
			alDia.Store(time.Now().UnixNano())
			go noDisponible()
		case *events.AppStateSyncComplete:
			go noDisponible()
		case *events.PushNameSetting:
			// Al cambiar el nombre se repite, para que el servidor tenga el nuevo.
			dicha.Store(-1)
			go noDisponible()
		}
	})
	noDisponible()
	go func() {
		t := time.NewTicker(cadaCuantoMirarLaConexion)
		defer t.Stop()
		espera := cadaCuantoMirarLaConexion
		var proximoIntento time.Time
		for {
			select {
			case <-ctx.Done():
				return
			case <-t.C:
				if wa.IsConnected() {
					// Al volver la conexión se reinicia la espera; si no, una caída larga dejaría
					// la siguiente esperando sin motivo.
					espera, proximoIntento = cadaCuantoMirarLaConexion, time.Time{}
					noDisponible()
					continue
				}
				// Tras una caída se vuelve a decir «no disponible» y se repone la conexión.
				// No depender de `Connected`: un manejador previo en pánico lo oculta.
				dicha.Store(-1)
				abierta.Store(time.Now().UnixNano())

				// Repone tras cortes permanentes (`StreamReplaced`, `ConnectFailure`).
				// No si `EnableAutoReconnect` es false ni sin sesión guardada.
				if !wa.EnableAutoReconnect || wa.Store.ID == nil {
					continue
				}
				// Espera al próximo intento (ver `topeDeEsperaParaReponer`). Antes de eso
				// no hace nada: whatsmeow suele reconectar solo ante una caída corriente.
				if time.Now().Before(proximoIntento) {
					continue
				}
				aviso("sin conexion con WhatsApp; reponiendola (si falla, otra vez en %s)", espera)
				if versionPorRevisar.Swap(false) {
					ponerseAlDiaConWhatsApp(ctx, "WhatsApp dijo «outdated»")
				}
				if err := wa.Connect(); err != nil {
					aviso("no pude reponer la conexion con WhatsApp: %v", err)
				}
				proximoIntento = time.Now().Add(espera)
				if espera *= 2; espera > topeDeEsperaParaReponer {
					espera = topeDeEsperaParaReponer
				}
			}
		}
	}()
}
