package main

import (
	"context"
	"encoding/json"
	"errors"
	"reflect"
	"testing"
	"time"

	"go.mau.fi/whatsmeow"
	"go.mau.fi/whatsmeow/proto/waE2E"
	"go.mau.fi/whatsmeow/proto/waHistorySync"
	"go.mau.fi/whatsmeow/store"
	"go.mau.fi/whatsmeow/types"
	"go.mau.fi/whatsmeow/types/events"
	"google.golang.org/protobuf/proto"
)

// Comprueba que cada tanda de historial lleva su tipo para que Python la distinga.
func TestLaTandaDeHistorialDiceDeQueTipoEs(t *testing.T) {
	casos := []struct {
		tipo     waHistorySync.HistorySync_HistorySyncType
		progreso uint32
		sale     bool
	}{
		// El arranque va aunque su progreso sea 0: avisa de que viene historial.
		{waHistorySync.HistorySync_INITIAL_BOOTSTRAP, 0, true},
		{waHistorySync.HistorySync_RECENT, 50, true},
		{waHistorySync.HistorySync_ON_DEMAND, 100, true},
		// Lo que no trae avance ni es el arranque no mueve la barra.
		{waHistorySync.HistorySync_PUSH_NAME, 0, false},
	}
	for _, c := range casos {
		cabeza := nuevaCabezaDeMentira(nil)
		NuevaLibreta(nil, cabeza).delSync(&events.HistorySync{Data: &waHistorySync.HistorySync{
			SyncType: c.tipo.Enum(), Progress: proto.Uint32(c.progreso),
		}})
		var sync map[string]any
		for _, m := range cabeza.enviado {
			if m["type"] == "sync" {
				sync = m
			}
		}
		if !c.sale {
			if sync != nil {
				t.Errorf("%s con progreso %d no tenía que mandar nada y mandó %v", c.tipo, c.progreso, sync)
			}
			continue
		}
		if sync == nil {
			t.Errorf("%s con progreso %d no mandó el avance", c.tipo, c.progreso)
			continue
		}
		if sync["tipo"] != c.tipo.String() || sync["hechas"] != int(c.progreso) || sync["estado"] != "descargando" {
			t.Errorf("%s: se mandó %v", c.tipo, sync)
		}
	}
}

// Comprueba que la lista de bloqueados lleva la grafía alterna de cada JID
// (teléfono y @lid).
func TestLaListaDeBloqueadosLlegaConSuOtraGrafia(t *testing.T) {
	telefono := types.NewJID("573009998877", types.DefaultUserServer)
	lid := types.NewJID("99887766554433", types.HiddenUserServer)
	otro := types.NewJID("573005554433", types.DefaultUserServer) // sin pareja conocida
	alternas := map[types.JID]types.JID{telefono: lid, lid: telefono}

	var enLaLista *types.Blocklist
	var falla error
	antesAlterna, antesLeer := grafiaAlternaDe, leerBloqueados
	grafiaAlternaDe = func(_ context.Context, _ *whatsmeow.Client, jid types.JID) types.JID {
		return alternas[jid.ToNonAD()]
	}
	leerBloqueados = func(context.Context, *whatsmeow.Client) (*types.Blocklist, error) {
		return enLaLista, falla
	}
	t.Cleanup(func() { grafiaAlternaDe, leerBloqueados = antesAlterna, antesLeer })

	// La relectura sale de una goroutine: se espera a que llegue, o se rinde.
	esperarLaLista := func(cab *cabezaDeMentira) map[string]any {
		t.Helper()
		for fin := time.Now().Add(3 * time.Second); time.Now().Before(fin); {
			if llegadas := cab.deTipo("blocklist"); len(llegadas) > 0 {
				return llegadas[0]
			}
			time.Sleep(10 * time.Millisecond)
		}
		return nil
	}

	// El dispositivo del JID (`:3`) se quita para bloquear a la persona entera.
	cab := nuevaCabezaDeMentira(nil)
	NuevaSesion(nil, cab, nil).deLaListaNegra(&events.Blocklist{
		DHash: "2", PrevDHash: "1",
		Changes: []events.BlocklistChange{
			{JID: types.JID{User: lid.User, Device: 3, Server: lid.Server}, Action: events.BlocklistChangeActionBlock},
			{JID: otro, Action: events.BlocklistChangeActionUnblock},
		},
	})
	quiero := map[string]any{"type": "blocklist", "completa": false, "cambios": []map[string]any{
		{"jid": lid.String(), "alt": telefono.String(), "action": "block"},
		{"jid": otro.String(), "alt": "", "action": "unblock"},
	}}
	if llegadas := cab.deTipo("blocklist"); len(llegadas) != 1 || !reflect.DeepEqual(llegadas[0], quiero) {
		t.Errorf("los cambios salieron como %v y tenían que ser %v", llegadas, quiero)
	}

	// "modify", sin cambios o acción ajena: pide la lista entera.
	enLaLista = &types.Blocklist{JIDs: []types.JID{lid, otro}}
	completa := map[string]any{"type": "blocklist", "completa": true, "bloqueados": []map[string]any{
		{"jid": lid.String(), "alt": telefono.String()},
		{"jid": otro.String(), "alt": ""},
	}}
	for que, ev := range map[string]*events.Blocklist{
		"modify":             {Action: events.BlocklistActionModify, DHash: "3"},
		"sin cambios":        {DHash: "4"},
		"acción desconocida": {Changes: []events.BlocklistChange{{JID: lid, Action: "mute"}}},
	} {
		cab := nuevaCabezaDeMentira(nil)
		NuevaSesion(nil, cab, nil).deLaListaNegra(ev)
		if llegada := esperarLaLista(cab); !reflect.DeepEqual(llegada, completa) {
			t.Errorf("%s: salió %v y tenía que salir la lista entera %v", que, llegada, completa)
		}
	}

	// Lista vacía: el resultado de get_blocklist debe viajar como `[]`, no como `null`.
	enLaLista = &types.Blocklist{}
	cab = nuevaCabezaDeMentira(nil)
	NuevasOrdenes(nil, cab).Atender(map[string]any{"type": "get_blocklist"})
	llegada := esperarLaLista(cab)
	if llegada == nil {
		t.Fatal("`get_blocklist` no mandó la lista")
	}
	if crudo, _ := json.Marshal(llegada); string(crudo) != `{"bloqueados":[],"completa":true,"type":"blocklist"}` {
		t.Errorf("la lista vacía viajó como %s", crudo)
	}
	if acuses := cab.acuses(); len(acuses) != 0 {
		t.Errorf("`get_blocklist` no lleva acuse y salió %v", acuses)
	}

	// Si WhatsApp no contesta, no se manda nada: ni una lista inventada ni un error.
	enLaLista, falla = nil, errors.New("info query timed out")
	cab = nuevaCabezaDeMentira(nil)
	mandarLaListaNegra(nil, cab, "prueba")
	cab.mu.Lock()
	salio := append([]map[string]any(nil), cab.enviado...)
	cab.mu.Unlock()
	if len(salio) != 0 {
		t.Errorf("una lectura fallida mandó %v", salio)
	}
}

// Comprueba que el mensaje sale con el teléfono de quien escribe, aunque el chat
// llegue por @lid, pasando por `alLlegar` entera.
func TestElMensajeLlevaElTelefonoDeQuienEscribe(t *testing.T) {
	telefono := types.NewJID("573001112233", types.DefaultUserServer)
	lid := types.NewJID("180724254654545", types.HiddenUserServer)
	// Con dispositivo (`:7`): el teléfono tiene que salir sin él, como `chat`.
	desdeOtroTelefono := types.JID{User: telefono.User, Device: 7, Server: types.DefaultUserServer}

	// Número propio distinto de quien escribe: lo compara `is_self_chat`.
	numeroPropio := types.NewJID("573000009999", types.DefaultUserServer)
	mensajeria := &Mensajeria{wa: &whatsmeow.Client{Store: &store.Device{
		ID:  &numeroPropio,
		LID: types.NewJID("63544779358255", types.HiddenUserServer),
	}}}

	casos := []struct {
		que      string
		chat     types.JID
		remite   types.JID
		alterna  types.JID
		telefono string  // "" = el campo no se envía
	}{
		{"chat por @lid con el teléfono en SenderAlt", lid, lid, desdeOtroTelefono, telefono.String()},
		{"chat por teléfono: el propio Sender ya es el número", telefono, desdeOtroTelefono, lid, telefono.String()},
		{"solo el @lid: no se inventa", lid, lid, types.EmptyJID, ""},
	}
	for _, c := range casos {
		cab := nuevaCabezaDeMentira(nil)
		mensajeria.cabeza = cab
		mensajeria.alLlegar(&events.Message{
			Info: types.MessageInfo{
				MessageSource: types.MessageSource{Chat: c.chat, Sender: c.remite, SenderAlt: c.alterna},
				ID:            "ID1",
				PushName:      "Andrea",
				Timestamp:     time.Unix(1_700_000_000, 0),
			},
			Message: &waE2E.Message{Conversation: proto.String("hola")},
		})
		salidos := cab.deTipo("message")
		if len(salidos) != 1 {
			t.Errorf("%s: tenía que salir un mensaje y salieron %d", c.que, len(salidos))
			continue
		}
		m := salidos[0]
		if m["chat"] != c.chat.ToNonAD().String() || m["sender_name"] != "Andrea" || m["is_self_chat"] != false {
			t.Errorf("%s: el sobre salió mal: %v", c.que, m)
		}
		tel, lleva := m["sender_phone"]
		switch {
		case c.telefono == "" && lleva:
			t.Errorf("%s: no había teléfono y salió sender_phone=%v", c.que, tel)
		case c.telefono != "" && tel != c.telefono:
			t.Errorf("%s: sender_phone salió %v y tenía que ser %q", c.que, tel, c.telefono)
		}
	}
}

// Comprueba que citar un documento incluye su nombre de archivo, tenga pie o no.
// Un texto se cita como siempre.
func TestLaCitaDiceQueArchivoEs(t *testing.T) {
	doc := func(pie string) *waE2E.Message {
		d := &waE2E.DocumentMessage{FileName: proto.String("contrato.pdf")}
		if pie == "" {
			return &waE2E.Message{DocumentMessage: d}
		}
		d.Caption = proto.String(pie)
		return &waE2E.Message{DocumentWithCaptionMessage: &waE2E.FutureProofMessage{
			Message: &waE2E.Message{DocumentMessage: d},
		}}
	}
	casos := []struct {
		que    string
		citado *waE2E.Message
		sale   string
	}{
		{"un documento sin pie", doc(""), "(un archivo: contrato.pdf)"},
		{"un documento con pie, que viene envuelto", doc("el del arriendo"), "el del arriendo (un archivo: contrato.pdf)"},
		{"una foto sin pie", &waE2E.Message{ImageMessage: &waE2E.ImageMessage{}}, "(una imagen)"},
		{"un texto, como siempre", &waE2E.Message{Conversation: proto.String("hola")}, "hola"},
		{"nada citado", nil, ""},
	}
	for _, c := range casos {
		msg := &waE2E.Message{ExtendedTextMessage: &waE2E.ExtendedTextMessage{
			Text:        proto.String("pásale esto a Claude"),
			ContextInfo: &waE2E.ContextInfo{QuotedMessage: c.citado},
		}}
		if cita := citadoDe(msg); cita != c.sale {
			t.Errorf("%s: la cita salió %q y tenía que ser %q", c.que, cita, c.sale)
		}
	}
}

// Comprueba que la cita trae el id del mensaje citado.
// La etiqueta no distingue dos archivos con el mismo nombre.
func TestLaCitaTraeElIdDelCitado(t *testing.T) {
	responde := &waE2E.Message{ExtendedTextMessage: &waE2E.ExtendedTextMessage{
		Text: proto.String("mándaselo a Juan"),
		ContextInfo: &waE2E.ContextInfo{
			StanzaID:      proto.String("3EB0C0FFEE"),
			QuotedMessage: &waE2E.Message{DocumentMessage: &waE2E.DocumentMessage{FileName: proto.String("Factura.pdf")}},
		},
	}}
	if id := citadoID(responde); id != "3EB0C0FFEE" {
		t.Errorf("el id del citado salió %q", id)
	}
	for _, m := range []*waE2E.Message{nil, {Conversation: proto.String("hola")}} {
		if id := citadoID(m); id != "" {
			t.Errorf("sin cita no hay id, y salió %q", id)
		}
	}
}
