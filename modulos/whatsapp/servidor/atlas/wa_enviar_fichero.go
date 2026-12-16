package main

// `send_file`: el mimetype decide el tipo; una imagen como documento va de adjunto.
// Nota de voz: `ptt`, `seconds` y `waveform` (64 bytes, base64).

import (
	"context"
	"encoding/base64"
	"fmt"
	"os"
	"path/filepath"
	"strings"

	"go.mau.fi/whatsmeow"
	"go.mau.fi/whatsmeow/proto/waE2E"
	"google.golang.org/protobuf/proto"
)

// Tope de tamaño para un fichero enviado de una vez: 64 MB.
//
// WhatsApp admite hasta 2 GB, pero el fichero se lee entero en memoria antes de cifrarlo.
const topeDelFichero = 64 << 20

func EnviarFichero(wa *whatsmeow.Client, m map[string]any) error {
	destino, err := aJID(m["chat"])
	if err != nil {
		return err
	}
	ruta, _ := m["path"].(string)
	if ruta == "" {
		return fmt.Errorf("falta la ruta del fichero")
	}
	info, err := os.Stat(ruta)
	if err != nil {
		return fmt.Errorf("no encuentro %s: %w", ruta, err)
	}
	if info.Size() > topeDelFichero {
		return fmt.Errorf("%s pesa %d MB y el tope son %d MB",
			filepath.Base(ruta), info.Size()>>20, topeDelFichero>>20)
	}
	datos, err := os.ReadFile(ruta)
	if err != nil {
		return fmt.Errorf("no pude leer %s: %w", ruta, err)
	}

	mimetype, _ := m["mimetype"].(string)
	if mimetype == "" {
		mimetype = "application/octet-stream"
	}
	nombre, _ := m["filename"].(string)
	if nombre == "" {
		nombre = filepath.Base(ruta)
	}
	pie, _ := m["caption"].(string)

	tipo := whatsmeow.MediaDocument
	switch {
	case strings.HasPrefix(mimetype, "image/"):
		tipo = whatsmeow.MediaImage
	case strings.HasPrefix(mimetype, "audio/"):
		tipo = whatsmeow.MediaAudio
	case strings.HasPrefix(mimetype, "video/"):
		tipo = whatsmeow.MediaVideo
	}

	subido, err := wa.Upload(context.Background(), datos, tipo)
	if err != nil {
		return fmt.Errorf("no pude subir %s: %w", nombre, err)
	}

	mensaje := armarMensajeDeMedio(tipo, subido, mimetype, nombre, pie, vozDe(m))
	if _, err := wa.SendMessage(context.Background(), destino, mensaje); err != nil {
		return fmt.Errorf("subí %s pero no pude mandarlo: %w", nombre, err)
	}
	aviso("mandado %s (%d KB) a %s", nombre, len(datos)>>10, destino.User)
	return nil
}

// Datos de una nota de voz. Los calcula Python, que tiene las muestras: Go no decodifica el audio
// otra vez para sacar la duración.
type notaDeVoz struct {
	esNota   bool
	segundos uint32
	rayitas  []byte
}

// Saca de la orden los campos de nota de voz (`ptt`, `seconds`, `waveform`). Son opcionales: un
// `send_file` normal no los trae.
func vozDe(m map[string]any) notaDeVoz {
	var n notaDeVoz
	n.esNota, _ = m["ptt"].(bool)
	// Un numero de JSON llega SIEMPRE como float64, aunque sea entero.
	if s, ok := m["seconds"].(float64); ok && s > 0 {
		n.segundos = uint32(s)
	}
	if b64, _ := m["waveform"].(string); b64 != "" {
		if crudo, err := base64.StdEncoding.DecodeString(b64); err == nil {
			n.rayitas = crudo
		} else {
			// Si la forma de onda no es base64 se avisa y la nota se envía sin barritas: es un
			// fallo de contrato entre Python y Go.
			aviso("la forma de onda de la nota de voz no era base64: %v", err)
		}
	}
	return n
}

func armarMensajeDeMedio(tipo whatsmeow.MediaType, subido whatsmeow.UploadResponse,
	mimetype, nombre, pie string, voz notaDeVoz) *waE2E.Message {

	switch tipo {
	case whatsmeow.MediaImage:
		return &waE2E.Message{ImageMessage: &waE2E.ImageMessage{
			Caption:       proto.String(pie),
			Mimetype:      proto.String(mimetype),
			URL:           proto.String(subido.URL),
			DirectPath:    proto.String(subido.DirectPath),
			MediaKey:      subido.MediaKey,
			FileEncSHA256: subido.FileEncSHA256,
			FileSHA256:    subido.FileSHA256,
			FileLength:    proto.Uint64(subido.FileLength),
		}}
	case whatsmeow.MediaAudio:
		audio := &waE2E.AudioMessage{
			// PTT: se envía como nota de voz y no como fichero de audio. Lo pide `voz.esNota`; sin
			// ese campo, el mimetype ogg sigue valiendo como respaldo.
			PTT:           proto.Bool(voz.esNota || strings.Contains(mimetype, "ogg")),
			Mimetype:      proto.String(mimetype),
			URL:           proto.String(subido.URL),
			DirectPath:    proto.String(subido.DirectPath),
			MediaKey:      subido.MediaKey,
			FileEncSHA256: subido.FileEncSHA256,
			FileSHA256:    subido.FileSHA256,
			FileLength:    proto.Uint64(subido.FileLength),
		}
		// Sin `Seconds` la nota marca 0:00 y no se puede adelantar: WhatsApp no la mide, se fía del
		// valor enviado.
		if voz.segundos > 0 {
			audio.Seconds = proto.Uint32(voz.segundos)
		}
		// Sin `Waveform` las barritas de la burbuja salen planas.
		if len(voz.rayitas) > 0 {
			audio.Waveform = voz.rayitas
		}
		return &waE2E.Message{AudioMessage: audio}
	case whatsmeow.MediaVideo:
		return &waE2E.Message{VideoMessage: &waE2E.VideoMessage{
			Caption:       proto.String(pie),
			Mimetype:      proto.String(mimetype),
			URL:           proto.String(subido.URL),
			DirectPath:    proto.String(subido.DirectPath),
			MediaKey:      subido.MediaKey,
			FileEncSHA256: subido.FileEncSHA256,
			FileSHA256:    subido.FileSHA256,
			FileLength:    proto.Uint64(subido.FileLength),
		}}
	}
	return &waE2E.Message{DocumentMessage: &waE2E.DocumentMessage{
		Caption:       proto.String(pie),
		FileName:      proto.String(nombre),
		Mimetype:      proto.String(mimetype),
		URL:           proto.String(subido.URL),
		DirectPath:    proto.String(subido.DirectPath),
		MediaKey:      subido.MediaKey,
		FileEncSHA256: subido.FileEncSHA256,
		FileSHA256:    subido.FileSHA256,
		FileLength:    proto.Uint64(subido.FileLength),
	}}
}

// Manda un `error` por el canal, para que Python lo vea sin leer el registro.
func avisarDeUnFallo(cabeza Cabeza, texto string) {
	cabeza.Enviar(map[string]any{"type": "error", "message": texto})
}
