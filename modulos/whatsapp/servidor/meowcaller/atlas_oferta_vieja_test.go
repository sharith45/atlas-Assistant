package meowcaller

// ATLAS. Una oferta reentregada al conectar NO es una llamada viva.
//
// Al arrancar, WhatsApp reentrega ofertas de llamadas que ya pasaron, y no
// todas vienen marcadas con `is_call_ended`. Una asi llega con pinta de llamada
// normal, se descuelga, y 0.1 s despues el servidor contesta
// `accepted_elsewhere` porque el dueño ya la habia cogido en su telefono.
// Medido el 22/08/2026, recien arrancado el modulo:
//
//	>>> LLAMADA ENTRANTE con ...@lid
//	contestada
//	<<< se acabo: "accepted_elsewhere" · duro 0.1 s
//	SIN VOZ DEL OTRO en 2 s: abro la linea igual para que Atlas hable
//
// Atlas descolgaba y se ponia a hablarle a nadie.

import (
	"testing"
	"time"

	waBinary "go.mau.fi/whatsmeow/binary"
	"go.mau.fi/whatsmeow/types"
	"go.mau.fi/whatsmeow/types/events"
)

func ofertaDePrueba(edad time.Duration) *events.CallOffer {
	ev := &events.CallOffer{}
	ev.CallID = "VIEJA"
	ev.From = peerJID()
	ev.CallCreator = creatorJID()
	ev.Timestamp = time.Now().Add(-edad)
	ev.Data = &waBinary.Node{Tag: "offer", Attrs: waBinary.Attrs{}}
	return ev
}

func TestAtlasOfertaViejaNoSeDescuelga(t *testing.T) {
	c := &Client{}
	c.eng = newEngine(c)

	avisada := make(chan string, 1)
	c.OnMissedCall(func(_ types.JID, callID, motivo string, _ time.Time) {
		avisada <- motivo
	})
	c.OnIncomingCall(func(*Call) {
		t.Errorf("una oferta de hace 10 minutos NO se puede descolgar")
	})

	c.eng.onOffer(ofertaDePrueba(10 * time.Minute))

	select {
	case motivo := <-avisada:
		if motivo != "timeout" {
			t.Fatalf("se aviso con motivo %q; se esperaba timeout", motivo)
		}
	case <-time.After(time.Second):
		t.Fatal("no se aviso de la llamada perdida")
	}
}
