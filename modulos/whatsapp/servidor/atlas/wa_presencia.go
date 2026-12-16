package main

// Presencia y ajustes de vinculación, que deciden lo que entrega WhatsApp. Mal puestos, se pierden
// mensajes en silencio. Ver `bridge.js:540` y `:567`.

import (
	"context"
	"time"

	"go.mau.fi/whatsmeow"
	"go.mau.fi/whatsmeow/proto/waCompanionReg"
	"go.mau.fi/whatsmeow/store"
	"go.mau.fi/whatsmeow/types"
	"google.golang.org/protobuf/proto"
)

// La presencia caduca sola; anunciarse una vez al conectar no basta. Se refresca cada tanto, como
// `mantenerseEnLinea()` en `bridge.js`.
const cadaCuantoRefrescarPresencia = 4 * time.Minute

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

// Anuncia el dispositivo como disponible y lo refresca. Si se anuncia no disponible, WhatsApp no
// entrega la cola pendiente, que queda en el teléfono.
func MantenerseEnLinea(ctx context.Context, wa *whatsmeow.Client) {
	// Sin sesión no hay presencia que anunciar. whatsmeow no envía presencia sin `PushName`, que
	// solo existe tras vincular.
	listo := func() bool {
		return wa.Store.ID != nil && wa.Store.PushName != ""
	}
	poner := func() {
		if !listo() {
			return
		}
		if err := wa.SendPresence(ctx, types.PresenceAvailable); err != nil {
			aviso("no pude anunciarme disponible: %v", err)
		}
	}
	poner()
	go func() {
		t := time.NewTicker(cadaCuantoRefrescarPresencia)
		defer t.Stop()
		for {
			select {
			case <-ctx.Done():
				return
			case <-t.C:
				if wa.IsConnected() {
					poner()
				}
			}
		}
	}()
}
