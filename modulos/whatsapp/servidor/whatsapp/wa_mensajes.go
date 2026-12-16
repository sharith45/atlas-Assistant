package main

// Mensajes entrantes, contrato de `bridge.js`; `sender_phone` falta si solo hay `@lid`.
// Medios sin interpretar: Python los pasa a texto y los borra.

import (
	"context"
	"fmt"
	"os"
	"path/filepath"
	"strings"
	"time"

	"go.mau.fi/whatsmeow"
	"go.mau.fi/whatsmeow/proto/waE2E"
	"go.mau.fi/whatsmeow/types"
	"go.mau.fi/whatsmeow/types/events"
)

type Mensajeria struct {
	wa       *whatsmeow.Client
	cabeza   Cabeza
	dirMedia string
}

func NuevaMensajeria(wa *whatsmeow.Client, cabeza Cabeza, dirMedia string) *Mensajeria {
	_ = os.MkdirAll(dirMedia, 0o755)
	return &Mensajeria{wa: wa, cabeza: cabeza, dirMedia: dirMedia}
}

func (m *Mensajeria) Escuchar() {
	m.wa.AddEventHandler(func(crudo any) {
		if ev, ok := crudo.(*events.Message); ok {
			m.alLlegar(ev)
		}
	})
}

// Quita las capas de envoltorio (efímeros, «ver una vez»). whatsmeow no desenvuelve
// `DeviceSentMessage`; sin eso, un mensaje normal parece vacío.
func desenvolver(msg *waE2E.Message) *waE2E.Message {
	for i := 0; i < 4 && msg != nil; i++ {
		switch {
		case msg.GetDeviceSentMessage().GetMessage() != nil:
			msg = msg.GetDeviceSentMessage().GetMessage()
		case msg.GetEphemeralMessage().GetMessage() != nil:
			msg = msg.GetEphemeralMessage().GetMessage()
		case msg.GetViewOnceMessage().GetMessage() != nil:
			msg = msg.GetViewOnceMessage().GetMessage()
		case msg.GetViewOnceMessageV2().GetMessage() != nil:
			msg = msg.GetViewOnceMessageV2().GetMessage()
		case msg.GetDocumentWithCaptionMessage().GetMessage() != nil:
			msg = msg.GetDocumentWithCaptionMessage().GetMessage()
		default:
			return msg
		}
	}
	return msg
}

func textoDe(msg *waE2E.Message) string {
	if msg == nil {
		return ""
	}
	if t := msg.GetConversation(); t != "" {
		return t
	}
	if t := msg.GetExtendedTextMessage().GetText(); t != "" {
		return t
	}
	// Los pies de foto y de vídeo son texto escrito por la persona: si se omiten, el mensaje pierde
	// lo que decía.
	if t := msg.GetImageMessage().GetCaption(); t != "" {
		return t
	}
	if t := msg.GetVideoMessage().GetCaption(); t != "" {
		return t
	}
	if t := msg.GetDocumentMessage().GetCaption(); t != "" {
		return t
	}
	return ""
}

// Texto del mensaje al que responde este, o "" si no responde a nada. Un archivo citado va entre
// paréntesis: (un archivo: nombre).
func citadoDe(msg *waE2E.Message) string {
	if msg == nil {
		return ""
	}
	ctx := msg.GetExtendedTextMessage().GetContextInfo()
	if ctx == nil {
		return ""
	}
	citado := ctx.GetQuotedMessage()
	return strings.TrimSpace(textoDe(desenvolver(citado)) + " " + etiquetaDeMedio(citado))
}

// Devuelve el id del mensaje citado, o vacío. La etiqueta `citadoDe` dice qué se citó, pero no
// cuál: dos archivos con el mismo nombre coinciden.
func citadoID(msg *waE2E.Message) string {
	return msg.GetExtendedTextMessage().GetContextInfo().GetStanzaID()
}

func extensionDe(mimetype, porDefecto string) string {
	limpio, _, _ := strings.Cut(mimetype, ";")
	switch strings.TrimSpace(limpio) {
	case "audio/ogg", "audio/ogg; codecs=opus":
		return ".ogg"
	case "audio/mpeg":
		return ".mp3"
	case "audio/mp4", "audio/m4a":
		return ".m4a"
	case "audio/wav", "audio/x-wav":
		return ".wav"
	case "image/jpeg":
		return ".jpg"
	case "image/png":
		return ".png"
	case "image/webp":
		return ".webp"
	case "application/pdf":
		return ".pdf"
	case "application/msword":
		return ".doc"
	case "application/vnd.openxmlformats-officedocument.wordprocessingml.document":
		return ".docx"
	case "application/vnd.ms-excel":
		return ".xls"
	case "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet":
		return ".xlsx"
	case "application/vnd.ms-powerpoint":
		return ".ppt"
	case "application/vnd.openxmlformats-officedocument.presentationml.presentation":
		return ".pptx"
	case "text/plain":
		return ".txt"
	case "text/csv":
		return ".csv"
	case "application/json", "text/json":
		return ".json"
	}
	return porDefecto
}

// Guarda un medio y devuelve su ruta; el plazo es `plazoDeSubida`.
// Sin plazo, una descarga colgada bloquea todos los chats.
func (m *Mensajeria) bajar(descargable whatsmeow.DownloadableMessage, mimetype, prefijo, porDefecto string) string {
	// Tamaño 0 (reenvíos, algunas pegatinas): se usa el techo, no el suelo de 120 s.
	// `DownloadableMessage` no declara GetFileLength: de ahí la aserción.
	tam := int64(topeDelFichero)
	if conTam, ok := descargable.(interface{ GetFileLength() uint64 }); ok {
		if n := int64(conTam.GetFileLength()); n > 0 {
			tam = n
		}
	}
	// El cancel se queda aquí: un ctx compartido en alLlegar haría que las descargas del
	// mismo mensaje compartieran plazo.
	ctx, cancelar := context.WithTimeout(context.Background(), plazoDeSubida(tam))
	defer cancelar()
	datos, err := m.wa.Download(ctx, descargable)
	if err != nil {
		aviso("no pude bajar el %s: %v", prefijo, err)
		return ""
	}
	nombre := fmt.Sprintf("%s-%d%s", prefijo, time.Now().UnixNano(), extensionDe(mimetype, porDefecto))
	ruta := filepath.Join(m.dirMedia, nombre)
	if err := os.WriteFile(ruta, datos, 0o644); err != nil {
		aviso("no pude guardar el %s: %v", prefijo, err)
		return ""
	}
	return ruta
}

// Guarda un documento adjunto en disco con su nombre y extensión originales.
func (m *Mensajeria) bajarDocumento(doc *waE2E.DocumentMessage) string {
	// Mismo plazo que en bajar. El tipo es concreto, así que el tamaño sale directo;
	// si viene 0, se usa el techo.
	tam := int64(topeDelFichero)
	if n := int64(doc.GetFileLength()); n > 0 {
		tam = n
	}
	ctx, cancelar := context.WithTimeout(context.Background(), plazoDeSubida(tam))
	defer cancelar()
	datos, err := m.wa.Download(ctx, doc)
	if err != nil {
		aviso("no pude bajar el documento: %v", err)
		return ""
	}
	nombreFichero := doc.GetFileName()
	ext := filepath.Ext(nombreFichero)
	if ext == "" {
		ext = extensionDe(doc.GetMimetype(), ".pdf")
	}
	base := filepath.Base(nombreFichero)
	if base == "" || base == "." || base == "/" {
		base = fmt.Sprintf("doc-%d%s", time.Now().UnixNano(), ext)
	} else {
		base = fmt.Sprintf("%d_%s", time.Now().UnixNano(), base)
	}
	ruta := filepath.Join(m.dirMedia, base)
	if err := os.WriteFile(ruta, datos, 0o644); err != nil {
		aviso("no pude guardar el documento: %v", err)
		return ""
	}
	return ruta
}

// Traduce los mensajes de protocolo de borrado y edición. El `message_id` es el del mensaje
// afectado (`ProtocolMessage.Key`), no el del aviso.
func (m *Mensajeria) deProtocolo(ev *events.Message, proto *waE2E.ProtocolMessage) {
	afectado := proto.GetKey().GetID()
	if afectado == "" {
		return
	}
	chat := ev.Info.Chat.ToNonAD().String()

	switch proto.GetType() {
	case waE2E.ProtocolMessage_REVOKE:
		m.cabeza.Enviar(map[string]any{
			"type": "message_gone", "chat": chat, "message_id": afectado,
		})
	case waE2E.ProtocolMessage_MESSAGE_EDIT:
		nuevo := textoDe(desenvolver(proto.GetEditedMessage()))
		if nuevo == "" {
			// Una edición sin texto nuevo no se envía: si no, Python borraría el texto anterior.
			return
		}
		m.cabeza.Enviar(map[string]any{
			"type": "message_edited", "chat": chat,
			"message_id": afectado, "text": nuevo,
		})
	}
}

// Devuelve el JID de teléfono de quien mandó el mensaje, o "" si WhatsApp solo dio su `@lid`.
func telefonoDelRemitente(info types.MessageInfo) string {
	for _, j := range []types.JID{info.Sender, info.SenderAlt} {
		if j.Server == types.DefaultUserServer && j.User != "" {
			return j.ToNonAD().String()
		}
	}
	return ""
}

func (m *Mensajeria) alLlegar(ev *events.Message) {
	chat := ev.Info.Chat
	if chat.Server == types.GroupServer || chat.Server == types.BroadcastServer {
		return
	}

	msg := desenvolver(ev.Message)
	if msg == nil {
		return
	}

	// Los mensajes de protocolo no los escribe una persona. El resto (claves, sincronización) se
	// descarta para no contestar a fantasmas.
	if proto := msg.GetProtocolMessage(); proto != nil {
		m.deProtocolo(ev, proto)
		return
	}

	fuera := map[string]any{
		"type":       "message",
		"chat":       chat.ToNonAD().String(),
		"from_me":    ev.Info.IsFromMe,
		"message_id": ev.Info.ID,
		"timestamp":  ev.Info.Timestamp.Unix(),
		"text":       textoDe(msg),
	}
	if nombre := ev.Info.PushName; nombre != "" {
		fuera["sender_name"] = nombre
	}
	if cita := citadoDe(msg); cita != "" {
		fuera["quoted_text"] = cita
	}
	if id := citadoID(msg); id != "" {
		fuera["quoted_id"] = id
	}
	// El teléfono de quien escribe va en `sender_phone`, también si el chat es `@lid`.
	// Si el remitente es `@lid`, está en `SenderAlt`.
	if tel := telefonoDelRemitente(ev.Info); tel != "" {
		fuera["sender_phone"] = tel
	}

	// El chat consigo mismo es el canal admin. Se compara con el @lid y con el número: WhatsApp usa
	// uno u otro según por dónde entre.
	propio := m.wa.Store.ID
	lid := m.wa.Store.GetLID()
	esPropio := (propio != nil && chat.User == propio.User) ||
		(!lid.IsEmpty() && chat.User == lid.User)
	fuera["is_self_chat"] = esPropio

	// En modo personal no se descargan medios de chats ajenos.
	// Solo se bajan los del canal admin ("Tú").
	bajarMedios := esPropio || !esModoPersonal()

	if bajarMedios {
		if audio := msg.GetAudioMessage(); audio != nil {
			if ruta := m.bajar(audio, audio.GetMimetype(), "audio", ".ogg"); ruta != "" {
				fuera["audio_path"] = ruta
				fuera["audio_mimetype"] = audio.GetMimetype()
			}
		}
		if img := msg.GetImageMessage(); img != nil {
			if ruta := m.bajar(img, img.GetMimetype(), "imagen", ".jpg"); ruta != "" {
				fuera["image_path"] = ruta
				fuera["image_mimetype"] = img.GetMimetype()
			}
		}
		if pegatina := msg.GetStickerMessage(); pegatina != nil {
			if ruta := m.bajar(pegatina, pegatina.GetMimetype(), "sticker", ".webp"); ruta != "" {
				fuera["image_path"] = ruta
				fuera["image_mimetype"] = pegatina.GetMimetype()
				fuera["is_sticker"] = true
			}
		}
		if doc := msg.GetDocumentMessage(); doc != nil {
			if ruta := m.bajarDocumento(doc); ruta != "" {
				fuera["document_path"] = ruta
				fuera["document_mimetype"] = doc.GetMimetype()
				fuera["document_name"] = doc.GetFileName()
			}
		}
	}

	// Sin texto ni medio no hay nada que Atlas pueda leer: se descarta.
	if fuera["text"] == "" && fuera["audio_path"] == nil && fuera["image_path"] == nil && fuera["document_path"] == nil {
		return
	}
	m.cabeza.Enviar(fuera)
}
