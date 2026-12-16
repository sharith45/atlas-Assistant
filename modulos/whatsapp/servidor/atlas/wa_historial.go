package main

// Evento `chat_ultimo` (quién habló el último) y orden `fetch_history`. Los mensajes llegan después
// como `HistorySync`.

import (
	"context"
	"fmt"
	"strings"
	"time"

	"go.mau.fi/whatsmeow"
	"go.mau.fi/whatsmeow/proto/waE2E"
	"go.mau.fi/whatsmeow/types"
)

// Etiqueta de un medio no descargado, p. ej. «(una nota de voz)». Lleva artículo; la de Python,
// «(nota de voz) <texto>», no. Cambiar una rompe la otra.
func etiquetaDeMedio(msg *waE2E.Message) string {
	m := desenvolver(msg)
	if m == nil {
		return ""
	}
	switch {
	case m.GetAudioMessage() != nil:
		if m.GetAudioMessage().GetPTT() {
			return "(una nota de voz)"
		}
		return "(un audio)"
	case m.GetStickerMessage() != nil:
		return "(un sticker)"
	case m.GetImageMessage() != nil:
		return "(una imagen)"
	case m.GetVideoMessage() != nil:
		if m.GetVideoMessage().GetGifPlayback() {
			return "(un gif)"
		}
		return "(un video)"
	case m.GetDocumentMessage() != nil:
		if nombre := m.GetDocumentMessage().GetFileName(); nombre != "" {
			return "(un archivo: " + nombre + ")"
		}
		return "(un archivo)"
	case m.GetLocationMessage() != nil, m.GetLiveLocationMessage() != nil:
		return "(su ubicacion)"
	case m.GetContactMessage() != nil:
		if nombre := m.GetContactMessage().GetDisplayName(); nombre != "" {
			return "(el contacto de " + nombre + ")"
		}
		return "(un contacto)"
	case m.GetContactsArrayMessage() != nil:
		return "(un contacto)"
	case m.GetPollCreationMessage() != nil:
		if p := m.GetPollCreationMessage().GetName(); p != "" {
			return "(una encuesta: " + p + ")"
		}
		return "(una encuesta)"
	case m.GetReactionMessage() != nil:
		if emoji := m.GetReactionMessage().GetText(); emoji != "" {
			return "(reacciono con " + emoji + ")"
		}
		return ""
	case m.GetProductMessage() != nil:
		return "(un producto de su catalogo)"
	}
	return ""
}

func textoOEtiqueta(msg *waE2E.Message) string {
	if t := textoDe(desenvolver(msg)); t != "" {
		return t
	}
	return etiquetaDeMedio(msg)
}

// Ejecuta `fetch_history`. Los mensajes llegan después como `HistorySync`; el acuse solo dice que
// la petición salió.
func PedirHistorial(wa *whatsmeow.Client, m map[string]any) error {
	chat, err := aJID(m["chat"])
	if err != nil {
		return err
	}
	id, _ := m["message_id"].(string)
	if id == "" {
		return fmt.Errorf("falta el message_id del mensaje más viejo que se conoce")
	}
	deMi, _ := m["from_me"].(bool)

	// Los números del JSON llegan como float64 y se convierten a mano: un `count` sin convertir
	// valdría 0 y la petición volvería vacía.
	cuantos := 50
	if n, ok := m["count"].(float64); ok && n > 0 {
		cuantos = int(n)
	}
	var cuando time.Time
	if ts, ok := m["timestamp"].(float64); ok && ts > 0 {
		cuando = time.Unix(int64(ts), 0)
	} else {
		return fmt.Errorf("falta el timestamp del mensaje más viejo que se conoce")
	}

	if wa.Store.ID == nil {
		return fmt.Errorf("todavía no hay sesión")
	}
	peticion := wa.BuildHistorySyncRequest(&types.MessageInfo{
		MessageSource: types.MessageSource{Chat: chat, IsFromMe: deMi},
		ID:            id,
		Timestamp:     cuando,
	}, cuantos)

	// Va al propio teléfono, no al contacto: el teléfono tiene el archivo completo y este
	// dispositivo solo lo que presenció. Por eso `Peer: true`.
	_, err = wa.SendMessage(context.Background(), wa.Store.ID.ToNonAD(), peticion,
		whatsmeow.SendRequestExtra{Peer: true})
	if err != nil {
		return fmt.Errorf("no pude pedirle el historial al teléfono: %w", err)
	}
	aviso("pedidos %d mensajes viejos de %s (llegarán como un sync)",
		cuantos, strings.TrimSuffix(chat.String(), "@s.whatsapp.net"))
	return nil
}
