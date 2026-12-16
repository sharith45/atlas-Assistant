package main

// Órdenes de Atlas, con el contrato de `bridge.js`. Si traen id, se contestan con `cmd_result`.
// Atlas solo anota como hecha una orden que tiene acuse.

import (
	"context"
	"errors"
	"fmt"
	"strings"
	"time"

	"go.mau.fi/whatsmeow"
	"go.mau.fi/whatsmeow/proto/waE2E"
	"go.mau.fi/whatsmeow/types"
	"go.mau.fi/whatsmeow/types/events"
	"google.golang.org/protobuf/proto"
)

type Ordenes struct {
	wa     *whatsmeow.Client
	cabeza Cabeza
}

func NuevasOrdenes(wa *whatsmeow.Client, cabeza Cabeza) *Ordenes {
	return &Ordenes{wa: wa, cabeza: cabeza}
}

// Atiende una orden de chats y devuelve true si la trató.
// Devuelve false para las de llamadas (clave `t`), que las atiende otro camino.
func (o *Ordenes) Atender(m map[string]any) bool {
	tipo, _ := m["type"].(string)
	if tipo == "" {
		return false
	}
	err := o.hacer(tipo, m)
	if err != nil {
		aviso("la orden %q falló: %v", tipo, err)
		// Sin `id` no sale `cmd_result`, así que un fallo se envía como evento
		// `error` para que Python se entere sin leer logs.
		if _, hayID := m["id"]; !hayID {
			avisarDeUnFallo(o.cabeza, tipo+": "+err.Error())
		}
	}
	o.acusar(m, err)
	return true
}

func (o *Ordenes) acusar(m map[string]any, fallo error) {
	crudo, hay := m["id"]
	if !hay {
		return
	}
	respuesta := map[string]any{"type": "cmd_result", "id": crudo, "ok": fallo == nil}
	if fallo != nil {
		respuesta["error"] = fallo.Error()
	}
	o.cabeza.Enviar(respuesta)
}

func aJID(crudo any) (types.JID, error) {
	texto, _ := crudo.(string)
	if texto == "" {
		return types.JID{}, fmt.Errorf("falta el chat")
	}
	jid, err := types.ParseJID(texto)
	if err != nil {
		return types.JID{}, fmt.Errorf("no entiendo el chat %q: %w", texto, err)
	}
	return jid, nil
}

func (o *Ordenes) hacer(tipo string, m map[string]any) error {
	ctx := context.Background()
	switch tipo {

	case "send":
		destino, err := aJID(m["chat"])
		if err != nil {
			return err
		}
		texto, _ := m["text"].(string)
		if texto == "" {
			return fmt.Errorf("un mensaje sin texto no se manda")
		}
		_, err = o.wa.SendMessage(ctx, destino, &waE2E.Message{
			Conversation: proto.String(texto),
		})
		return err

	case "typing":
		destino, err := aJID(m["chat"])
		if err != nil {
			return err
		}
		estado := types.ChatPresencePaused
		if encendido, _ := m["on"].(bool); encendido {
			estado = types.ChatPresenceComposing
		}
		medio := types.ChatPresenceMediaText
		if grabando, _ := m["audio"].(bool); grabando {
			medio = types.ChatPresenceMediaAudio
		}
		return o.wa.SendChatPresence(ctx, destino, estado, medio)

	case "mark_read":
		destino, err := aJID(m["chat"])
		if err != nil {
			return err
		}
		id, _ := m["message_id"].(string)
		if id == "" {
			return fmt.Errorf("falta el message_id")
		}
		return o.wa.MarkRead(ctx, []types.MessageID{id}, time.Now(), destino, destino)

	case "send_file":
		return EnviarFichero(o.wa, m)

	case "fetch_history":
		// Pide mensajes anteriores; el acuse solo confirma que la petición salió.
		// Llegan después como `HistorySync` (ver `wa_historial.go`).
		return PedirHistorial(o.wa, m)

	case "block":
		// Bloquea o desbloquea un chat. Va en la cola de chats, como `send_file`.
		// El acuse dice si WhatsApp aplicó el bloqueo.
		accion, err := accionDeBloqueo(m["action"])
		if err != nil {
			return err
		}
		destino, err := chatABloquear(m["chat"], cuentaPropia(o.wa)...)
		if err != nil {
			return err
		}
		plazo, cancelar := context.WithTimeout(context.Background(), plazoDelBloqueo)
		defer cancelar()
		return bloquearDeVerdad(plazo, o.wa, destino, accion)

	case "get_blocklist":
		// Va fuera de la cola de chats: no espera acuse y no debe retener los `send`.
		// La respuesta es el evento `blocklist` completo.
		go mandarLaListaNegra(o.wa, o.cabeza, "la pidió ATLAS")
		return nil

	case "logout":
		// Desvincula de verdad: la próxima vez hará falta un QR nuevo.
		// Es lo que hace el botón "Desvincular dispositivo" de la GUI.
		return o.wa.Logout(ctx)

	default:
		// Orden del contrato todavía sin portar a Go. Se avisa con error en vez de
		// ignorarla en silencio.
		return fmt.Errorf("orden %q todavía no está portada a Go", tipo)
	}
}

// Espera máxima a WhatsApp en la lista de bloqueados. Debe ser menor que los 20 s de Python, o el
// acuse no llega a nadie.
const plazoDelBloqueo = 15 * time.Second

// Error de las costuras cuando no hay cliente de WhatsApp (`wa` a nil).
// El motor real no lo devuelve; en las pruebas evita un nil pointer.
var errMotorSinWhatsApp = errors.New("este motor no tiene sesión de WhatsApp")

// Costuras de la lista de bloqueados. Son variables para que las pruebas las
// sustituyan sin whatsmeow ni red.
var (
	actualizarBloqueo = func(ctx context.Context, wa *whatsmeow.Client, jid types.JID, accion events.BlocklistChangeAction) (*types.Blocklist, error) {
		if wa == nil {
			return nil, errMotorSinWhatsApp
		}
		return wa.UpdateBlocklist(ctx, jid, accion)
	}
	leerBloqueados = func(ctx context.Context, wa *whatsmeow.Client) (*types.Blocklist, error) {
		if wa == nil {
			return nil, errMotorSinWhatsApp
		}
		return wa.GetBlocklist(ctx)
	}
	// Devuelve el `@lid` de un teléfono o al revés; vacío si whatsmeow aún no conoce la pareja.
	// Vacío no es error: el mapa se completa solo.
	grafiaAlternaDe = func(ctx context.Context, wa *whatsmeow.Client, jid types.JID) types.JID {
		if wa == nil || wa.Store == nil || wa.Store.LIDs == nil {
			return types.EmptyJID
		}
		alt, err := wa.Store.GetAltJID(ctx, jid.ToNonAD())
		if err != nil || alt.IsEmpty() {
			return types.EmptyJID
		}
		return alt.ToNonAD()
	}
)

// Lee `action`; si falta, bloquea. Un valor no textual se rechaza, para que un false mal escrito no
// bloquee a quien se quería desbloquear.
func accionDeBloqueo(crudo any) (events.BlocklistChangeAction, error) {
	if crudo == nil {
		return events.BlocklistChangeActionBlock, nil
	}
	texto, esTexto := crudo.(string)
	if !esTexto {
		return "", fmt.Errorf("el `action` del bloqueo tiene que ser texto (block o unblock), llegó %v", crudo)
	}
	switch strings.ToLower(strings.TrimSpace(texto)) {
	case "", string(events.BlocklistChangeActionBlock):
		return events.BlocklistChangeActionBlock, nil
	case string(events.BlocklistChangeActionUnblock):
		return events.BlocklistChangeActionUnblock, nil
	}
	return "", fmt.Errorf("no sé qué es la acción %q: solo block o unblock", texto)
}

// Número y `@lid` del dueño: WhatsApp usa una u otra según la vía de entrada (igual que
// `is_self_chat`).
func cuentaPropia(wa *whatsmeow.Client) []types.JID {
	if wa == nil || wa.Store == nil {
		return nil
	}
	return []types.JID{wa.Store.GetJID(), wa.Store.GetLID()}
}

// digitosDe devuelve el número limpio si `texto` es solo un teléfono ("+57 300
// 123-4567" vale), o vacío si lleva cualquier otra cosa.
func digitosDe(texto string) string {
	limpio := strings.NewReplacer(" ", "", "-", "").Replace(strings.TrimPrefix(strings.TrimSpace(texto), "+"))
	if limpio == "" {
		return ""
	}
	for _, c := range limpio {
		if c < '0' || c > '9' {
			return ""
		}
	}
	return limpio
}

// JID de la persona para `chat`; rechaza al dueño, grupos, difusiones, estados, canales y `0@`.
// No usar `aJID`: deja un JID sin usuario.
func chatABloquear(crudo any, propios ...types.JID) (types.JID, error) {
	texto, _ := crudo.(string)
	texto = strings.TrimSpace(texto)
	if texto == "" {
		return types.JID{}, fmt.Errorf("falta el chat a bloquear")
	}
	var jid types.JID
	if strings.Contains(texto, "@") {
		leido, err := types.ParseJID(texto)
		if err != nil {
			return types.JID{}, fmt.Errorf("no entiendo el chat %q: %w", texto, err)
		}
		jid = leido.ToNonAD()
	} else if numero := digitosDe(texto); numero != "" {
		jid = types.NewJID(numero, types.DefaultUserServer)
	} else {
		return types.JID{}, fmt.Errorf("no entiendo el chat %q: ni es un JID ni un número", texto)
	}
	switch jid.Server {
	case types.DefaultUserServer, types.HiddenUserServer:
	case types.LegacyUserServer:
		jid.Server = types.DefaultUserServer
	case types.GroupServer:
		return types.JID{}, fmt.Errorf("%s es un grupo: WhatsApp no bloquea grupos", jid)
	case types.BroadcastServer:
		return types.JID{}, fmt.Errorf("%s es una difusión o los estados, no una persona", jid)
	case types.NewsletterServer:
		return types.JID{}, fmt.Errorf("%s es un canal, no una persona", jid)
	default:
		return types.JID{}, fmt.Errorf("solo se bloquea a personas, y %s no lo es", jid)
	}
	if jid.User == "" || digitosDe(jid.User) != jid.User {
		return types.JID{}, fmt.Errorf("no entiendo el chat %q: el usuario no es un número", texto)
	}
	if jid.User == types.PSAJID.User {
		return types.JID{}, fmt.Errorf("%s son los avisos oficiales de WhatsApp, no una persona", jid)
	}
	for _, propio := range propios {
		if !propio.IsEmpty() && propio.User == jid.User {
			return types.JID{}, fmt.Errorf("%s es la cuenta del dueño: no se bloquea", jid)
		}
	}
	return jid, nil
}

// Indica si `jid` está en la lista que devolvió WhatsApp.
// Compara persona (usuario y servidor), no dispositivo.
func estaEnLaLista(lista *types.Blocklist, jid types.JID) bool {
	if lista == nil || jid.IsEmpty() {
		return false
	}
	for _, j := range lista.JIDs {
		if j.User == jid.User && j.Server == jid.Server {
			return true
		}
	}
	return false
}

// Comprueba en la lista que WhatsApp aplicó el cambio; un IQ sin error no basta.
// Reintenta con la otra grafía, dentro de `plazoDelBloqueo`.
func bloquearDeVerdad(ctx context.Context, wa *whatsmeow.Client, jid types.JID, accion events.BlocklistChangeAction) error {
	que := "el bloqueo"
	if accion == events.BlocklistChangeActionUnblock {
		que = "el desbloqueo"
	}
	alt := grafiaAlternaDe(ctx, wa, jid)
	aplicado := func(lista *types.Blocklist) bool {
		if lista == nil {
			return false // sin lista no hay prueba, ni para un desbloqueo
		}
		dentro := estaEnLaLista(lista, jid) || estaEnLaLista(lista, alt)
		return dentro == (accion == events.BlocklistChangeActionBlock)
	}
	porQue := func(err error) string {
		if err != nil {
			return err.Error()
		}
		return "la lista que devolvió no lo refleja"
	}

	lista, err := actualizarBloqueo(ctx, wa, jid, accion)
	if err == nil && aplicado(lista) {
		aviso("%s de %s: hecho (%d en la lista de bloqueados)", accion, jid, len(lista.JIDs))
		return nil
	}
	primero := porQue(err)
	// No registra el fallo: lo anota `Atender` con este mismo mensaje.
	if alt.IsEmpty() || ctx.Err() != nil {
		return fmt.Errorf("WhatsApp no aplicó %s de %s: %s", que, jid, primero)
	}
	aviso("%s de %s no se aplicó (%s); reintento con %s", accion, jid, primero, alt)
	lista, err = actualizarBloqueo(ctx, wa, alt, accion)
	if err == nil && aplicado(lista) {
		aviso("%s de %s: hecho con %s (%d en la lista de bloqueados)", accion, jid, alt, len(lista.JIDs))
		return nil
	}
	segundo := porQue(err)
	return fmt.Errorf("WhatsApp no aplicó %s de %s ni con %s: %s / %s", que, jid, alt, primero, segundo)
}
