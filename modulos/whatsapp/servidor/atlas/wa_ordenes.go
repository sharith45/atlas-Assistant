package main

// Órdenes de Atlas (contrato de `bridge.js`). Con `id` se responde `cmd_result`: sin ese acuse, una
// respuesta perdida parecería entregada.

import (
	"context"
	"fmt"
	"time"

	"go.mau.fi/whatsmeow"
	"go.mau.fi/whatsmeow/proto/waE2E"
	"go.mau.fi/whatsmeow/types"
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
