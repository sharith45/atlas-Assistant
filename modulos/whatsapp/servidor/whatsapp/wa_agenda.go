package main

// Libreta enviada por el canal en tandas. WhatsApp solo da los chats y los sin leer al vincular por
// QR: lo del sync se guarda.

import (
	"context"
	"sync"
	"time"

	"go.mau.fi/whatsmeow"
	"go.mau.fi/whatsmeow/proto/waHistorySync"
	"go.mau.fi/whatsmeow/types"
	"go.mau.fi/whatsmeow/types/events"
)

// Cuántos contactos o chats van en cada mensaje.
// 200 evita miles de viajes sin que ninguna línea pase de unos 100 KB.
const porTanda = 200

// Cuántos mensajes se envían por chat desde el sync.
// ATLAS solo usa los últimos para dar contexto, así que enviar más sería desperdicio.
const tomeDelHistorial = 30

// Espera antes de reenviar los pares de grupos (`mandarParesDeLosGrupos`).
// Va por tiempo y no por cuenta: los grupos rotan.
const enfriamientoDeLosPares = 30 * time.Minute

type Libreta struct {
	wa     *whatsmeow.Client
	cabeza Cabeza

	mu           sync.Mutex
	mandados     map[string]bool // chats cuyo historial ya se mandó
	cuantosYa    int             // contactos ya mandados, para no repetir la agenda
	ultimosPares time.Time       // cuándo salió la última tanda de pares lid<->teléfono
}

func NuevaLibreta(wa *whatsmeow.Client, cabeza Cabeza) *Libreta {
	return &Libreta{wa: wa, cabeza: cabeza, mandados: map[string]bool{}}
}

func (l *Libreta) Escuchar() {
	l.wa.AddEventHandler(func(crudo any) {
		switch ev := crudo.(type) {
		case *events.HistorySync:
			l.delSync(ev)
			go l.mandarTodaLaAgenda()
		case *events.Contact:
			// Sin esperar la tanda: estos eventos son poco frecuentes.
			l.mandarContactos([]types.JID{ev.JID})
		case *events.Connected:
			// Envía la agenda entera al conectar. whatsmeow la guarda de la vez anterior,
			// así que no cuesta red; tras el primer QR todavía no hay nada guardado.
			go l.mandarTodaLaAgenda()
			go l.mandarParesDeLosGrupos()
		}
	})
}

// Manda la agenda de whatsmeow al conectar y en cada tanda del sync; solo si ha crecido, para no
// repetirla.
func (l *Libreta) mandarTodaLaAgenda() {
	todos, err := l.wa.Store.Contacts.GetAllContacts(context.Background())
	if err != nil {
		aviso("no pude leer la agenda: %v", err)
		return
	}
	l.mu.Lock()
	if len(todos) <= l.cuantosYa {
		l.mu.Unlock()
		return
	}
	l.cuantosYa = len(todos)
	l.mu.Unlock()
	aviso("agenda: %d contacto(s)", len(todos))

	tanda := make([]map[string]any, 0, porTanda)
	for jid, info := range todos {
		nombre := primeroQueNoEsteVacio(info.FullName, info.FirstName, info.PushName, info.BusinessName)
		if nombre == "" {
			continue // sin nombre no aporta nada a la libreta
		}
		tanda = append(tanda, unContacto(jid, nombre))
		if len(tanda) >= porTanda {
			l.cabeza.Enviar(map[string]any{"type": "contacts", "contacts": tanda})
			tanda = make([]map[string]any, 0, porTanda)
		}
	}
	if len(tanda) > 0 {
		l.cabeza.Enviar(map[string]any{"type": "contacts", "contacts": tanda})
	}
}

// Manda los pares @lid <-> teléfono de los grupos: el servidor no traduce un @lid, pero los
// participantes traen ambos.
func (l *Libreta) mandarParesDeLosGrupos() {
	// Si los pares se mandaron hace poco, no se hace el viaje a WhatsApp.
	l.mu.Lock()
	if !l.ultimosPares.IsZero() && time.Since(l.ultimosPares) < enfriamientoDeLosPares {
		l.mu.Unlock()
		return
	}
	l.mu.Unlock()
	grupos, err := l.wa.GetJoinedGroups(context.Background())
	if err != nil {
		aviso("no pude leer los grupos para emparejar lid<->teléfono: %v", err)
		return
	}
	vistos := map[string]bool{}
	tanda := make([]map[string]any, 0, porTanda)
	for _, g := range grupos {
		for _, p := range g.Participants {
			if p.LID.IsEmpty() || p.PhoneNumber.IsEmpty() {
				continue
			}
			lid := p.LID.ToNonAD().String()
			if vistos[lid] {
				continue
			}
			vistos[lid] = true
			fila := map[string]any{
				"jid": p.PhoneNumber.ToNonAD().String(),
				"lid": lid,
			}
			// El nombre es opcional: la pareja sirve aunque el contacto no esté en la agenda.
			if info, err := l.wa.Store.Contacts.GetContact(context.Background(), p.PhoneNumber); err == nil && info.Found {
				if n := primeroQueNoEsteVacio(info.FullName, info.FirstName, info.PushName); n != "" {
					fila["nombre"] = n
				}
			}
			tanda = append(tanda, fila)
			if len(tanda) >= porTanda {
				l.cabeza.Enviar(map[string]any{"type": "contacts", "contacts": tanda})
				tanda = make([]map[string]any, 0, porTanda)
			}
		}
	}
	if len(tanda) > 0 {
		l.cabeza.Enviar(map[string]any{"type": "contacts", "contacts": tanda})
	}
	aviso("grupos: %d par(es) lid<->teléfono", len(vistos))
	// Solo se guarda la hora si salió algo: tras el QR, los grupos aún no se conocen.
	// Dos `Connected` seguidos pueden correr a la vez.
	if len(vistos) > 0 {
		l.mu.Lock()
		l.ultimosPares = time.Now()
		l.mu.Unlock()
	}
}

func (l *Libreta) mandarContactos(jids []types.JID) {
	tanda := make([]map[string]any, 0, len(jids))
	for _, jid := range jids {
		info, err := l.wa.Store.Contacts.GetContact(context.Background(), jid)
		if err != nil || !info.Found {
			continue
		}
		nombre := primeroQueNoEsteVacio(info.FullName, info.FirstName, info.PushName, info.BusinessName)
		if nombre == "" {
			continue
		}
		tanda = append(tanda, unContacto(jid, nombre))
	}
	if len(tanda) > 0 {
		l.cabeza.Enviar(map[string]any{"type": "contacts", "contacts": tanda})
	}
}

// Devuelve el `jid` y, si se conoce, el `lid`: ambos hacen falta, porque un `@lid` no se traduce
// preguntando al servidor.
func unContacto(jid types.JID, nombre string) map[string]any {
	texto := jid.ToNonAD().String()
	fila := map[string]any{"jid": texto, "nombre": nombre}
	lid := ""
	if jid.Server == types.HiddenUserServer {
		lid = texto
		fila["lid"] = lid
	}
	return fila
}

func primeroQueNoEsteVacio(cuales ...string) string {
	for _, c := range cuales {
		if c != "" {
			return c
		}
	}
	return ""
}

func (l *Libreta) delSync(ev *events.HistorySync) {
	if ev.Data == nil {
		return
	}

	// Avance de cada tanda de historial (0-100). El arranque (INITIAL_BOOTSTRAP) se envía
	// aunque su progreso sea 0; `router.py::_ev_sync` lee el tipo.
	tipo := ev.Data.GetSyncType()
	if p := ev.Data.GetProgress(); p > 0 || tipo == waHistorySync.HistorySync_INITIAL_BOOTSTRAP {
		l.cabeza.Enviar(map[string]any{
			"type": "sync", "estado": "descargando",
			"hechas": int(p), "total": 100, "tipo": tipo.String(),
		})
	}
	chats := make([]map[string]any, 0, porTanda)
	for _, conv := range ev.Data.GetConversations() {
		jid, err := types.ParseJID(conv.GetID())
		if err != nil {
			continue
		}
		if jid.Server == types.GroupServer || jid.Server == types.BroadcastServer {
			continue
		}

		fila := map[string]any{
			"id":       jid.ToNonAD().String(),
			"nombre":   conv.GetName(),
			"sin_leer": int(conv.GetUnreadCount()),
			// Archivado y silenciado_hasta indican la prioridad del chat. Python decide cómo
			// tratarlos.
			"archivado":        conv.GetArchived(),
			"silenciado_hasta": int64(conv.GetMuteEndTime()),
		}
		chats = append(chats, fila)
		l.mandarUltimo(jid, conv.GetMessages())
		if len(chats) >= porTanda {
			l.cabeza.Enviar(map[string]any{"type": "chats", "chats": chats})
			chats = make([]map[string]any, 0, porTanda)
		}
		l.mandarHistorial(jid, conv.GetMessages())
	}
	if len(chats) > 0 {
		l.cabeza.Enviar(map[string]any{"type": "chats", "chats": chats})
	}
}

// Manda quién habló el último en cada chat, para saber si espera respuesta. El texto puede ir vacío
// si no se descifró.
func (l *Libreta) mandarUltimo(jid types.JID, crudos []*waHistorySync.HistorySyncMsg) {
	if len(crudos) == 0 {
		return
	}
	info := crudos[0].GetMessage() // vienen del más nuevo al más viejo
	if info == nil || info.GetKey() == nil {
		return
	}
	texto := textoOEtiqueta(info.GetMessage())
	l.cabeza.Enviar(map[string]any{
		"type":       "chat_ultimo",
		"chat":       jid.ToNonAD().String(),
		"from_me":    info.GetKey().GetFromMe(),
		"message_id": info.GetKey().GetID(),
		"timestamp":  int64(info.GetMessageTimestamp()),
		"text":       texto,
	})
}

// Manda los últimos mensajes de un chat una sola vez: el sync repite chats y Python los procesaría
// de nuevo.
func (l *Libreta) mandarHistorial(jid types.JID, crudos []*waHistorySync.HistorySyncMsg) {
	if len(crudos) == 0 {
		return
	}
	clave := jid.ToNonAD().String()
	l.mu.Lock()
	if l.mandados[clave] {
		l.mu.Unlock()
		return
	}
	l.mandados[clave] = true
	l.mu.Unlock()

	// Vienen del más nuevo al más viejo; el orden se invierte después.
	tope := len(crudos)
	if tope > tomeDelHistorial {
		tope = tomeDelHistorial
	}
	mensajes := make([]map[string]any, 0, tope)
	for i := tope - 1; i >= 0; i-- {
		info := crudos[i].GetMessage()
		if info == nil {
			continue
		}
		// Sin texto se manda la etiqueta del medio; no se descarta, porque dejaría huecos. Los
		// medios del historial no se descargan.
		texto := textoOEtiqueta(info.GetMessage())
		if texto == "" {
			continue
		}
		fila := map[string]any{
			"text":       texto,
			"from_me":    info.GetKey().GetFromMe(),
			"message_id": info.GetKey().GetID(),
			"timestamp":  int64(info.GetMessageTimestamp()),
		}
		if nombre := info.GetPushName(); nombre != "" {
			fila["sender_name"] = nombre
		}
		mensajes = append(mensajes, fila)
	}
	if len(mensajes) == 0 {
		return
	}
	l.cabeza.Enviar(map[string]any{
		"type": "chat_history", "chat": clave, "messages": mensajes,
	})
}
