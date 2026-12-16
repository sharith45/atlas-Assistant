package main

// Órdenes de chat: una lenta no para el bucle, una descartada se acusa con ok:false y la subida
// grande no corta por plazo.

import (
	"context"
	"encoding/json"
	"errors"
	"fmt"
	"net/http"
	"net/http/httptest"
	"os"
	"path/filepath"
	"reflect"
	"strings"
	"sync"
	"testing"
	"time"
	"unsafe"

	"github.com/coder/websocket"
	"github.com/purpshell/meowcaller"
	"go.mau.fi/whatsmeow"
	"go.mau.fi/whatsmeow/store"
	"go.mau.fi/whatsmeow/types"
	"go.mau.fi/whatsmeow/types/events"
)

// `cabezaDeMentira` es una `Cabeza` de prueba que se puede atascar.
// El atasco va en `Enviar`, el único punto lento sin whatsmeow.
type cabezaDeMentira struct {
	canal   chan map[string]any
	atascar any           // el `id` cuyo acuse se queda clavado
	entro   chan struct{} // avisa de que ya está clavado
	atasco  chan struct{} // se cierra para soltarlo
	unaVez  sync.Once
	mu      sync.Mutex
	enviado []map[string]any
}

func nuevaCabezaDeMentira(atascar any) *cabezaDeMentira {
	return &cabezaDeMentira{
		// Canal sin buffer: mandar por aquí solo sale bien si el bucle está libre para recibir.
		canal:   make(chan map[string]any),
		atascar: atascar,
		entro:   make(chan struct{}, 1),
		atasco:  make(chan struct{}),
	}
}

func (c *cabezaDeMentira) Enviar(m map[string]any) {
	if c.atascar != nil && m["id"] == c.atascar {
		select {
		case c.entro <- struct{}{}:
		default:
		}
		<-c.atasco
	}
	c.mu.Lock()
	c.enviado = append(c.enviado, m)
	c.mu.Unlock()
}

func (c *cabezaDeMentira) Canal() <-chan map[string]any { return c.canal }
func (c *cabezaDeMentira) Viva() bool                   { return true }
func (c *cabezaDeMentira) Parar()                       {}

func (c *cabezaDeMentira) soltar() { c.unaVez.Do(func() { close(c.atasco) }) }

func (c *cabezaDeMentira) acuses() []map[string]any {
	c.mu.Lock()
	defer c.mu.Unlock()
	var fuera []map[string]any
	for _, m := range c.enviado {
		if m["type"] == "cmd_result" {
			fuera = append(fuera, m)
		}
	}
	return fuera
}

// Filtra los enviados por tipo, con cerrojo: otra goroutine también escribe en `enviado`.
func (c *cabezaDeMentira) deTipo(tipo string) []map[string]any {
	c.mu.Lock()
	defer c.mu.Unlock()
	var fuera []map[string]any
	for _, m := range c.enviado {
		if m["type"] == tipo {
			fuera = append(fuera, m)
		}
	}
	return fuera
}

// Un único consumidor de `lasDeChats`: con dos, el atasco no llenaría la cola y la prueba daría un
// verde falso.
var unConsumidorDeChats sync.Once

// Mete una orden en el canal de la cabeza; si el bucle no la recoge, se rinde.
func (c *cabezaDeMentira) mandar(t *testing.T, m map[string]any, plazo time.Duration) bool {
	t.Helper()
	select {
	case c.canal <- m:
		return true
	case <-time.After(plazo):
		return false
	}
}

func TestUnaOrdenDeChatsLentaNoParaElBucleDeLaCabeza(t *testing.T) {
	cab := nuevaCabezaDeMentira(1)
	// `wa` queda en nil: ninguna orden llega a whatsmeow. No se restaura: `atenderLasDeChats` no
	// para y `lasOrdenesDeChats` en nil daría nil pointer.
	lasOrdenesDeChats = NuevasOrdenes(nil, cab)
	unConsumidorDeChats.Do(func() { go atenderLasDeChats() })
	go atenderALaCabeza(cab)
	t.Cleanup(func() {
		cab.soltar()
		close(cab.canal)
		// Espera a que la cola de chats se vacíe antes de salir: el consumidor sigue vivo tras la
		// prueba, y una cola a medias ocuparía sitio en la siguiente.
		for fin := time.Now().Add(5 * time.Second); len(lasDeChats) > 0 && time.Now().Before(fin); {
			time.Sleep(5 * time.Millisecond)
		}
		time.Sleep(100 * time.Millisecond)
	})

	if !cab.mandar(t, map[string]any{"type": "send", "id": 1}, 2*time.Second) {
		t.Fatal("el bucle no recogió ni la primera orden")
	}
	select {
	case <-cab.entro:
	case <-time.After(2 * time.Second):
		t.Fatal("la orden lenta ni siquiera llegó a `Atender`")
	}

	// Espera al bucle: si `Atender` fuera en línea, la llamada quedaría muda hasta el keepalive.
	if !cab.mandar(t, map[string]any{"t": "callar"}, 2*time.Second) {
		t.Fatal("el bucle de la cabeza sigue atrapado en la orden de chats: " +
			"mientras dure la subida, la llamada se queda muda y no se puede colgar")
	}

	// Con el consumidor de chats atascado, la cola se llena: las órdenes que sobran no deben
	// descartarse en silencio.
	for i := 2; i <= 2+cap(lasDeChats)+6; i++ {
		if !cab.mandar(t, map[string]any{"type": "send", "id": i}, 2*time.Second) {
			t.Fatalf("el bucle se paró al repartir la orden %d", i)
		}
	}
	// Se espera a que lleguen los acuses de la rama `default`, que salen en su propia goroutine.
	var llenos []map[string]any
	for fin := time.Now().Add(3 * time.Second); time.Now().Before(fin); {
		llenos = nil
		for _, m := range cab.acuses() {
			if err, _ := m["error"].(string); strings.Contains(err, "lleno") {
				llenos = append(llenos, m)
			}
		}
		if len(llenos) > 0 {
			break
		}
		time.Sleep(20 * time.Millisecond)
	}
	if len(llenos) == 0 {
		t.Fatal("la cola de chats se llenó y las órdenes que sobraron no se acusaron: " +
			"Python las da por salidas y no las reintenta")
	}
	// Los acuses llegan en desorden (cada uno en su goroutine), así que la
	// primera orden que rebosó se busca, no se supone.
	primero := 1 << 30
	for _, m := range llenos {
		if ok, _ := m["ok"].(bool); ok {
			t.Fatalf("una orden que no se ejecutó se acusó con ok:true (%v)", m)
		}
		if id, vale := m["id"].(int); vale && id < primero {
			primero = id
		}
	}
	// Comprueba que la cola sea de verdad: si rebosara a las dos o tres órdenes,
	// el acuse daría un falso «lleno» en cada ráfaga.
	if primero < cap(lasDeChats)-4 {
		t.Fatalf("la cola rebosó en la orden %d, con sitio para %d", primero, cap(lasDeChats))
	}

	cab.soltar()
}

func TestLaOrdenQueNoCabeEnLaCabezaSeAcusa(t *testing.T) {
	c := NuevaCabezaWS()
	srv := httptest.NewServer(http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
		conn, err := websocket.Accept(w, r, &websocket.AcceptOptions{InsecureSkipVerify: true})
		if err != nil {
			return
		}
		conn.SetReadLimit(8 << 20)
		c.Enganchar(conn)
		c.Leer(r.Context(), conn)
	}))
	ctx, cancelar := context.WithTimeout(context.Background(), 60*time.Second)
	conn, _, err := websocket.Dial(ctx, "ws"+strings.TrimPrefix(srv.URL, "http"), nil)
	if err != nil {
		t.Fatalf("no me pude enganchar al canal de prueba: %v", err)
	}
	t.Cleanup(func() {
		_ = conn.Close(websocket.StatusNormalClosure, "")
		cancelar()
		c.Parar()
		srv.Close()
	})

	acuses := make(chan map[string]any, 2048)
	go func() {
		for {
			_, datos, err := conn.Read(ctx)
			if err != nil {
				return
			}
			var m map[string]any
			if json.Unmarshal(datos, &m) == nil && m["type"] == "cmd_result" {
				acuses <- m
			}
		}
	}()
	escribir := func(m map[string]any) {
		datos, _ := json.Marshal(m)
		if err := conn.Write(ctx, websocket.MessageText, datos); err != nil {
			t.Fatalf("no pude escribir en el canal: %v", err)
		}
	}

	// El canal tiene 256 huecos. Cuando se llena, `Leer` descarta las órdenes
	// nuevas y el descarte debe contarse.
	const cuantas = 400
	for i := 1; i <= cuantas; i++ {
		escribir(map[string]any{"type": "send", "chat": "0@s.whatsapp.net", "text": "hola", "id": i})
	}
	time.Sleep(2 * time.Second)

	var tirados []map[string]any
	for seguir := true; seguir; {
		select {
		case m := <-acuses:
			tirados = append(tirados, m)
		default:
			seguir = false
		}
	}
	if len(tirados) == 0 {
		t.Fatal("se tiraron órdenes por canal lleno y ninguna recibió `cmd_result`: " +
			"Python vence el plazo, lee None y las da por entregadas sin mandarlas")
	}
	menor := cuantas + 1
	for _, m := range tirados {
		if ok, _ := m["ok"].(bool); ok {
			t.Fatalf("una orden que ni se miró se acusó con ok:true (%v)", m)
		}
		if err, _ := m["error"].(string); !strings.Contains(err, "lleno") {
			t.Fatalf("el acuse no dice por qué falló: %q", err)
		}
		if id, vale := m["id"].(float64); vale && int(id) < menor {
			menor = int(id)
		}
	}
	// La prueba exige que el buffer se llene entero antes de descartar: un
	// descarte temprano sería un falso «no cabe».
	if menor < 200 {
		t.Fatalf("empezó a tirar en la orden %d, y el canal tiene 256 de sitio", menor)
	}

	// Las órdenes de llamada no llevan `id` y no generan acuse: contestar a cada
	// trozo descartado sería peor que descartarlo.
	for i := 0; i < 30; i++ {
		escribir(map[string]any{"t": "decir", "pcm": "AAAA"})
	}
	time.Sleep(1500 * time.Millisecond)
	select {
	case m := <-acuses:
		t.Fatalf("una orden sin `id` generó acuse: %v", m)
	default:
	}

	// El acuse va en su propia goroutine: en línea, cada descarte bloquearía el bucle hasta 5 s (lo
	// que espera `escribir`).
	inicio := time.Now()
	escribir(map[string]any{"type": "send", "chat": "0@s.whatsapp.net", "text": "y esta", "id": 999999})
	select {
	case m := <-acuses:
		if id, _ := m["id"].(float64); int(id) != 999999 {
			t.Fatalf("esperaba el acuse de la última orden y llegó %v", m)
		}
	case <-time.After(3 * time.Second):
		t.Fatal("con el canal lleno, `Leer` dejó de leer")
	}
	if tardo := time.Since(inicio); tardo > 2*time.Second {
		t.Fatalf("la última orden tardó %v en leerse: el bucle se está bloqueando", tardo)
	}
}

func TestElPlazoDeLaSubidaNoMataUnFicheroGrande(t *testing.T) {
	casos := []struct {
		que      string
		tamanio  int64
		min, max time.Duration
	}{
		{"una nota de voz de 40 KB", 40 << 10, 120 * time.Second, 121 * time.Second},
		// Subida del .exe que entrega core/entrega.py: con un plazo fijo de dos
		// minutos se cortaría si la línea flojea.
		{"el .exe de 36 MB", 36 << 20, 800 * time.Second, 900 * time.Second},
		// Tope del fichero: aquí manda el techo de 900 s, igual que
		// `SEGUNDOS_DE_ACUSE_MAXIMO` en `puente_go.py`.
		{"el tope de 200 MB", topeDelFichero, 900 * time.Second, 900 * time.Second},
	}
	for _, c := range casos {
		plazo := plazoDeSubida(c.tamanio)
		if plazo < c.min || plazo > c.max {
			t.Errorf("%s: plazo %v, se esperaba entre %v y %v", c.que, plazo, c.min, c.max)
		}
	}
	if plazoDeSubida(topeDelFichero) > 900*time.Second {
		t.Error("el plazo de la subida no tiene techo")
	}
	// El plazo de subida da para 50 KB/s hasta unos 44 MB; por encima manda el techo de 900 s.
	const lento = 50 << 10
	for _, tamanio := range []int64{1 << 20, 10 << 20, 36 << 20, 43 << 20} {
		if hacenFalta := time.Duration(tamanio/lento) * time.Second; plazoDeSubida(tamanio) < hacenFalta {
			t.Errorf("con %d MB a 50 KB/s hacen falta %v y solo se dan %v",
				tamanio>>20, hacenFalta, plazoDeSubida(tamanio))
		}
	}
}

// Pruebas de la orden `block`. Lo que toca whatsmeow entra por las costuras de `wa_ordenes.go`
// (`actualizarBloqueo`, `grafiaAlternaDe`).

func sustituirLasCosturasDelBloqueo(t *testing.T,
	actualizar func(context.Context, *whatsmeow.Client, types.JID, events.BlocklistChangeAction) (*types.Blocklist, error),
	alternas map[types.JID]types.JID) {
	t.Helper()
	antesActualizar, antesAlterna := actualizarBloqueo, grafiaAlternaDe
	actualizarBloqueo = actualizar
	grafiaAlternaDe = func(_ context.Context, _ *whatsmeow.Client, jid types.JID) types.JID {
		return alternas[jid.ToNonAD()]
	}
	t.Cleanup(func() { actualizarBloqueo, grafiaAlternaDe = antesActualizar, antesAlterna })
}

func TestLoQueNoEsUnaPersonaNoSeBloquea(t *testing.T) {
	// Si alguno de estos llegara a WhatsApp, la costura lo contaría.
	llegaron := 0
	sustituirLasCosturasDelBloqueo(t, func(context.Context, *whatsmeow.Client, types.JID, events.BlocklistChangeAction) (*types.Blocklist, error) {
		llegaron++
		return nil, errors.New("esta orden no tenía que llegar a WhatsApp")
	}, nil)

	// Cliente mínimo para `cuentaPropia`. El `:12` del ID es deliberado:
	// un dispositivo no puede hacer pasar su número por el de otra persona.
	numero := types.JID{User: "573001112233", Device: 12, Server: types.DefaultUserServer}
	elDueno := &whatsmeow.Client{Store: &store.Device{
		ID:  &numero,
		LID: types.NewJID("63544779358255", types.HiddenUserServer),
	}}

	casos := []struct {
		que    string
		wa     *whatsmeow.Client
		orden  map[string]any
		motivo string
	}{
		{"sin chat", nil, map[string]any{}, "falta el chat"},
		{"un grupo", nil, map[string]any{"chat": "120363025246125888@g.us"}, "grupo"},
		{"los estados", nil, map[string]any{"chat": "status@broadcast"}, "difusión"},
		{"una lista de difusión", nil, map[string]any{"chat": "1727000000@broadcast"}, "difusión"},
		{"un canal", nil, map[string]any{"chat": "120363144038483540@newsletter"}, "canal"},
		{"los avisos de WhatsApp", nil, map[string]any{"chat": "0@s.whatsapp.net"}, "avisos oficiales"},
		{"un nombre en vez de un número", nil, map[string]any{"chat": "Juanito"}, "no entiendo"},
		{"una acción inventada", nil, map[string]any{"chat": "573009998877", "action": "borrar"}, "block o unblock"},
		{"un action que no es texto", nil, map[string]any{"chat": "573009998877", "action": false}, "texto"},
		{"el dueño por su número", elDueno, map[string]any{"chat": "573001112233"}, "cuenta del dueño"},
		{"el dueño por su @lid", elDueno, map[string]any{"chat": "63544779358255@lid"}, "cuenta del dueño"},
		{"el dueño desde otro teléfono suyo", elDueno, map[string]any{"chat": "573001112233:7@s.whatsapp.net"}, "cuenta del dueño"},
		{"el dueño desbloqueándose", elDueno, map[string]any{"chat": "573001112233", "action": "unblock"}, "cuenta del dueño"},
	}
	for i, c := range casos {
		cab := nuevaCabezaDeMentira(nil)
		orden := map[string]any{"type": "block", "id": i + 1}
		for k, v := range c.orden {
			orden[k] = v
		}
		NuevasOrdenes(c.wa, cab).Atender(orden)
		acuses := cab.acuses()
		if len(acuses) != 1 {
			t.Errorf("%s: se esperaba un acuse y salieron %d", c.que, len(acuses))
			continue
		}
		fallo, _ := acuses[0]["error"].(string)
		if ok, _ := acuses[0]["ok"].(bool); ok {
			t.Errorf("%s: se acusó ok:true", c.que)
		}
		if strings.Contains(fallo, "portada") {
			t.Errorf("%s: el motor sigue sin saber qué es `block` (%q)", c.que, fallo)
			continue
		}
		if !strings.Contains(fallo, c.motivo) {
			t.Errorf("%s: el error no dice por qué: %q (se buscaba %q)", c.que, fallo, c.motivo)
		}
	}
	if llegaron != 0 {
		t.Errorf("%d orden(es) que había que rechazar llegaron a WhatsApp", llegaron)
	}
}

func TestUnNumeroSueltoSeBloqueaComoPersona(t *testing.T) {
	var pedidos []types.JID
	sustituirLasCosturasDelBloqueo(t, func(_ context.Context, _ *whatsmeow.Client, jid types.JID, _ events.BlocklistChangeAction) (*types.Blocklist, error) {
		pedidos = append(pedidos, jid)
		return &types.Blocklist{JIDs: []types.JID{jid}}, nil
	}, nil)

	persona := types.NewJID("573009998877", types.DefaultUserServer)
	casos := map[string]types.JID{
		// `types.ParseJID` no falla con estas cadenas, pero devuelve un JID con el
		// usuario vacío: por eso `aJID` no sirve aquí.
		"573009998877":                   persona,
		"+57 300 999-8877":               persona,
		"573009998877:12@s.whatsapp.net": persona,
		"573009998877@c.us":              persona,
		"99887766554433@lid":             types.NewJID("99887766554433", types.HiddenUserServer),
	}
	for chat, esperado := range casos {
		pedidos = nil
		cab := nuevaCabezaDeMentira(nil)
		NuevasOrdenes(nil, cab).Atender(map[string]any{"type": "block", "chat": chat, "id": 1})
		if len(pedidos) != 1 || pedidos[0] != esperado {
			t.Errorf("%q: a WhatsApp se le pidió %v y tenía que ser %v", chat, pedidos, esperado)
			continue
		}
		if acuses := cab.acuses(); len(acuses) != 1 || acuses[0]["ok"] != true {
			t.Errorf("%q: el bloqueo se aplicó y el acuse dice %v", chat, acuses)
		}
	}
}

func TestElBloqueoSeReintentaConLaOtraGrafia(t *testing.T) {
	telefono := types.NewJID("573009998877", types.DefaultUserServer)
	lid := types.NewJID("99887766554433", types.HiddenUserServer)
	lista := func(jids ...types.JID) *types.Blocklist { return &types.Blocklist{JIDs: jids} }
	unaSola := func(l *types.Blocklist) func(int) (*types.Blocklist, error) {
		return func(int) (*types.Blocklist, error) { return l, nil }
	}

	casos := []struct {
		que       string
		action    string
		conocida  bool // si whatsmeow tiene la pareja teléfono <-> @lid
		responde  func(intento int) (*types.Blocklist, error)
		intentos  []types.JID
		ok        bool
		enElFallo string
	}{
		{
			// Desde que la lista va por `@lid`, WhatsApp bloquea por el teléfono y la
			// lista vuelve con el `@lid`. Repetir la orden sería un segundo IQ innecesario.
			que: "se pide por el teléfono y la lista trae el @lid", action: "block", conocida: true,
			responde: unaSola(lista(lid)), intentos: []types.JID{telefono}, ok: true,
		},
		{
			que: "por el teléfono no cuaja y por el @lid sí", action: "block", conocida: true,
			responde: func(n int) (*types.Blocklist, error) {
				if n == 1 {
					return lista(), nil
				}
				return lista(lid), nil
			},
			intentos: []types.JID{telefono, lid}, ok: true,
		},
		{
			que: "el IQ falla y la otra grafía entra", action: "block", conocida: true,
			responde: func(n int) (*types.Blocklist, error) {
				if n == 1 {
					return nil, errors.New("server returned error 400")
				}
				return lista(lid), nil
			},
			intentos: []types.JID{telefono, lid}, ok: true,
		},
		{
			que: "ninguna de las dos grafías entra", action: "block", conocida: true,
			responde: unaSola(lista()), intentos: []types.JID{telefono, lid},
			ok: false, enElFallo: "WhatsApp no aplicó el bloqueo",
		},
		{
			// Sin grafía alterna no hay segundo intento: un intento y error.
			que: "sin grafía alterna no hay segundo intento", action: "block", conocida: false,
			responde: unaSola(lista()), intentos: []types.JID{telefono},
			ok: false, enElFallo: "WhatsApp no aplicó el bloqueo",
		},
		{
			// Desbloquear por el teléfono deja a la persona bloqueada bajo su `@lid`:
			// no se puede dar por desbloqueada.
			que: "desbloquear y sigue ahí bajo el @lid", action: "unblock", conocida: true,
			responde: func(n int) (*types.Blocklist, error) {
				if n == 1 {
					return lista(lid), nil
				}
				return lista(), nil
			},
			intentos: []types.JID{telefono, lid}, ok: true,
		},
		{
			que: "desbloquear y no hay manera", action: "unblock", conocida: true,
			responde: unaSola(lista(lid)), intentos: []types.JID{telefono, lid},
			ok: false, enElFallo: "WhatsApp no aplicó el desbloqueo",
		},
	}
	for _, c := range casos {
		var pedidos []types.JID
		var malPlazo, malaAccion bool
		alternas := map[types.JID]types.JID{}
		if c.conocida {
			alternas[telefono], alternas[lid] = lid, telefono
		}
		sustituirLasCosturasDelBloqueo(t, func(ctx context.Context, _ *whatsmeow.Client, jid types.JID, accion events.BlocklistChangeAction) (*types.Blocklist, error) {
			pedidos = append(pedidos, jid)
			// Los 20 s son el plazo que espera `puente_go` por el acuse: con más, Python
			// leería None mientras WhatsApp sigue pensando.
			if limite, hay := ctx.Deadline(); !hay || time.Until(limite) > 20*time.Second {
				malPlazo = true
			}
			if string(accion) != c.action {
				malaAccion = true
			}
			return c.responde(len(pedidos))
		}, alternas)

		cab := nuevaCabezaDeMentira(nil)
		NuevasOrdenes(nil, cab).Atender(map[string]any{
			"type": "block", "chat": "573009998877", "action": c.action, "id": 7,
		})
		acuses := cab.acuses()
		if len(acuses) != 1 {
			t.Errorf("%s: se esperaba un acuse y salieron %d", c.que, len(acuses))
			continue
		}
		if ok, _ := acuses[0]["ok"].(bool); ok != c.ok {
			t.Errorf("%s: acuse ok:%v y tenía que ser ok:%v (%v)", c.que, ok, c.ok, acuses[0]["error"])
		}
		if fallo, _ := acuses[0]["error"].(string); !strings.Contains(fallo, c.enElFallo) {
			t.Errorf("%s: el error %q no dice %q", c.que, fallo, c.enElFallo)
		}
		if len(pedidos) != len(c.intentos) {
			t.Errorf("%s: se le pidió a WhatsApp %v y tenía que ser %v", c.que, pedidos, c.intentos)
		} else {
			for i := range pedidos {
				if pedidos[i] != c.intentos[i] {
					t.Errorf("%s: el intento %d fue con %v y tenía que ser con %v", c.que, i+1, pedidos[i], c.intentos[i])
				}
			}
		}
		if malPlazo {
			t.Errorf("%s: el bloqueo no lleva un plazo por debajo de los 20 s de Python", c.que)
		}
		if malaAccion {
			t.Errorf("%s: a WhatsApp no se le pidió %q", c.que, c.action)
		}
	}
}

// deT es `deTipo` para el vocabulario de las llamadas, el de la clave `t`.
func (c *cabezaDeMentira) deT(tipo string) []map[string]any {
	c.mu.Lock()
	defer c.mu.Unlock()
	var fuera []map[string]any
	for _, m := range c.enviado {
		if m["t"] == tipo {
			fuera = append(fuera, m)
		}
	}
	return fuera
}

// `contestar` coge una llamada que se dejaba sonar; si ya colgó, sale `no_contestada` con `callId`
// y `ya_no_suena`.
func TestContestarUnaLlamadaQueNoSuenaDiceQueYaNoSuena(t *testing.T) {
	cab := nuevaCabezaDeMentira(nil)
	go atenderALaCabeza(cab)
	t.Cleanup(func() { close(cab.canal) })

	if !cab.mandar(t, map[string]any{"t": "contestar", "callId": "NO-SUENA"}, 2*time.Second) {
		t.Fatal("el bucle de la cabeza no recogió la orden `contestar`")
	}
	var respuesta []map[string]any
	for fin := time.Now().Add(3 * time.Second); time.Now().Before(fin); {
		if respuesta = cab.deT("no_contestada"); len(respuesta) > 0 {
			break
		}
		time.Sleep(10 * time.Millisecond)
	}
	if len(respuesta) != 1 {
		t.Fatalf("salieron %d `no_contestada` y tenía que salir uno: sin él Python no "+
			"sabe si colgaron o si el motor ignoró la orden", len(respuesta))
	}
	if id, motivo := respuesta[0]["callId"], respuesta[0]["motivo"]; id != "NO-SUENA" || motivo != "ya_no_suena" {
		t.Fatalf("`no_contestada` con callId %v y motivo %v; se esperaba NO-SUENA y ya_no_suena", id, motivo)
	}
	if c := cab.deT("contestada"); len(c) != 0 {
		t.Fatalf("una llamada que no existe se dio por contestada: %v", c)
	}
}

// Con la voz ocupada no se marca: el `fin` sale sin `callId` y con `clase` `voz_ocupada`, que es lo
// único que reintenta Python.
func TestConLaVozOcupadaNoSeMarca(t *testing.T) {
	cab := nuevaCabezaDeMentira(nil)
	enCursoMu.Lock()
	antes := enCurso
	enCurso = &Llamada{}
	enCursoMu.Unlock()
	cabezaAntes, clienteAntes, marcarAntes := laCabeza, elCliente, marcarA
	laCabeza, elCliente, marcarA = cab, nil, "+573001112233"
	t.Cleanup(func() {
		enCursoMu.Lock()
		enCurso = antes
		enCursoMu.Unlock()
		laCabeza, elCliente, marcarA = cabezaAntes, clienteAntes, marcarAntes
	})

	marcarAhora()

	fines := cab.deT("fin")
	if len(fines) != 1 {
		t.Fatalf("salieron %d `fin` y tenía que salir uno: sin él Python se queda "+
			"con la saliente puesta y no vuelve a marcar en toda la sesión", len(fines))
	}
	if motivo, id := fines[0]["motivo"], fines[0]["callId"]; motivo != "llamada_fallida" || id != nil {
		t.Fatalf("`fin` con motivo %v y callId %v; se esperaba llamada_fallida y sin callId", motivo, id)
	}
	if clase, porque := fines[0]["clase"], fines[0]["porque"]; clase != "voz_ocupada" || porque == nil || porque == "" {
		t.Fatalf("`fin` con clase %v y porque %v; se esperaba voz_ocupada y un porque: sin eso "+
			"Python gasta un intento en lo que solo era esperar", clase, porque)
	}
	if l := cab.deT("llamando"); len(l) != 0 {
		t.Fatalf("con la voz ocupada salió un `llamando`: %v", l)
	}
}

// Datos para reintentar una llamada por encargo: motivo, si el otro llegó a sonar y qué llamada
// colgar.

// Las globales del motor (cabeza, cliente, número) se restauran al acabar: una prueba que no lo
// haga afecta a la siguiente.
func apartarLasLlamadas(t *testing.T, conversacion *Llamada, suenan ...*Llamada) {
	t.Helper()
	enCursoMu.Lock()
	antes, sonabanAntes := enCurso, sonando
	enCurso, sonando = conversacion, append([]*Llamada(nil), suenan...)
	enCursoMu.Unlock()
	cabezaAntes, clienteAntes, marcarAntes := laCabeza, elCliente, marcarA
	t.Cleanup(func() {
		enCursoMu.Lock()
		enCurso, sonando = antes, sonabanAntes
		enCursoMu.Unlock()
		laCabeza, elCliente, marcarA = cabezaAntes, clienteAntes, marcarAntes
	})
}

func (c *cabezaDeMentira) esperarT(tipo string, plazo time.Duration) []map[string]any {
	for fin := time.Now().Add(plazo); time.Now().Before(fin); {
		if v := c.deT(tipo); len(v) > 0 {
			return v
		}
		time.Sleep(10 * time.Millisecond)
	}
	return c.deT(tipo)
}

// Devuelve una `meowcaller.Call` sin motor, con ese `callId`. Su `id` se fija por reflexión:
// meowcaller solo las crea desde una oferta.
func llamadaDePrueba(t *testing.T, id string) *meowcaller.Call {
	t.Helper()
	c := &meowcaller.Call{}
	campoDeLaLlamada(t, c, "id").SetString(id)
	return c
}

// Campo privado de `meowcaller.Call`, solo para pruebas.
func campoDeLaLlamada(t *testing.T, c *meowcaller.Call, nombre string) reflect.Value {
	t.Helper()
	v := reflect.ValueOf(c).Elem().FieldByName(nombre)
	if !v.IsValid() {
		t.Fatalf("`meowcaller.Call` ya no tiene el campo %q: hay que rehacer este ayudante", nombre)
	}
	return reflect.NewAt(v.Type(), unsafe.Pointer(v.UnsafeAddr())).Elem()
}

// meowcaller no tiene error centinela: la clase sale del texto del error, y la prueba vigila
// `meowcaller/engine.go`.
func TestLaSalienteQueNoSaleDiceSiTieneWhatsApp(t *testing.T) {
	casos := []struct {
		que   string
		err   error
		clase string
	}{
		{"sin aparatos", fmt.Errorf("peer %s has no devices (unreachable / not on WhatsApp)",
			"123456789012345@lid"), "sin_whatsapp"},
		{"sin lid", fmt.Errorf("usync returned no LID for %s (peer unreachable or not on WhatsApp)",
			"573001112233"), "sin_whatsapp"},
		{"la red al preguntar por el lid", fmt.Errorf("usync %s: %w", "573001112233",
			context.DeadlineExceeded), "otro"},
		{"la red al buscar sus aparatos", fmt.Errorf("device discovery: %w",
			errors.New("websocket not connected")), "otro"},
		{"sin sesión", errors.New("meowcaller: no own LID on this session"), "otro"},
	}
	for _, c := range casos {
		clase, porque := porQueNoSalio(c.err)
		if clase != c.clase {
			t.Errorf("%s: clase %q y tenía que ser %q", c.que, clase, c.clase)
		}
		if !strings.Contains(porque, c.err.Error()) {
			t.Errorf("%s: el porque %q no lleva el error de WhatsApp", c.que, porque)
		}
		fin := finDeLaQueNoSalio(clase, porque)
		if fin["t"] != "fin" || fin["motivo"] != "llamada_fallida" || fin["clase"] != clase ||
			fin["porque"] != porque || fin["callId"] != nil {
			t.Errorf("%s: el `fin` no es el de una saliente que no salió: %v", c.que, fin)
		}
	}

	fuente, err := os.ReadFile(filepath.Join("..", "meowcaller", "engine.go"))
	if err != nil {
		t.Fatalf("no pude leer meowcaller/engine.go: %v", err)
	}
	for _, frase := range []string{
		"has no devices (unreachable / not on WhatsApp)",
		"(peer unreachable or not on WhatsApp)",
	} {
		if !strings.Contains(string(fuente), frase) {
			t.Errorf("meowcaller ya no dice %q: `porQueNoSalio` no reconocerá a quien no tiene "+
				"WhatsApp y Python le volverá a marcar", frase)
		}
	}
}

// Con WhatsApp sin conectar, `llamar` no toca `marcarA` y sale un `fin` de saliente fallida con su
// motivo.
func TestLlamarSinWhatsAppConectadoNoReventaElMotor(t *testing.T) {
	cab := nuevaCabezaDeMentira(nil)
	apartarLasLlamadas(t, nil)
	laCabeza, elCliente, marcarA = cab, nil, ""
	go atenderALaCabeza(cab)
	t.Cleanup(func() { close(cab.canal) })

	if !cab.mandar(t, map[string]any{"t": "llamar", "numero": "573001112233"}, 2*time.Second) {
		t.Fatal("el bucle de la cabeza no recogió la orden `llamar`")
	}
	fines := cab.esperarT("fin", 3*time.Second)
	if len(fines) != 1 {
		t.Fatalf("salieron %d `fin` y tenía que salir uno", len(fines))
	}
	if motivo, clase, porque := fines[0]["motivo"], fines[0]["clase"], fines[0]["porque"]; motivo != "llamada_fallida" ||
		clase != "otro" || porque == nil || porque == "" {
		t.Fatalf("`fin` con motivo %v, clase %v y porque %v; se esperaba llamada_fallida, otro y un porque",
			motivo, clase, porque)
	}
	if marcarA != "" {
		t.Fatalf("sin cliente quedó apuntado %q para marcar después", marcarA)
	}
}

// Un `@lid` se marca tal cual: `soloDigitos` cortaría en la arroba y daría un número inventado.
func TestLlamarAUnLidMarcaEseLid(t *testing.T) {
	casos := map[string]string{
		"573001112233":                   "+573001112233",
		"+573001112233":                  "+573001112233",
		"573001112233@s.whatsapp.net":    "+573001112233",
		"573001112233:12@s.whatsapp.net": "+573001112233",
		"123456789012345@lid":            "123456789012345@lid",
		"123456789012345:7@lid":          "123456789012345@lid",
	}
	for numero, quiero := range casos {
		if sale := aQuienSeMarca(numero); sale != quiero {
			t.Errorf("aQuienSeMarca(%q) = %q y tenía que ser %q", numero, sale, quiero)
		}
	}

	cab := nuevaCabezaDeMentira(nil)
	apartarLasLlamadas(t, &Llamada{})
	laCabeza, elCliente, marcarA = cab, &meowcaller.Client{}, ""
	go atenderALaCabeza(cab)
	t.Cleanup(func() { close(cab.canal) })

	if !cab.mandar(t, map[string]any{"t": "llamar", "numero": "123456789012345:7@lid"}, 2*time.Second) {
		t.Fatal("el bucle de la cabeza no recogió la orden `llamar`")
	}
	if fines := cab.esperarT("fin", 3*time.Second); len(fines) != 1 || fines[0]["clase"] != "voz_ocupada" {
		t.Fatalf("se esperaba un `fin` de voz ocupada y salió %v", fines)
	}
	if marcarA != "123456789012345@lid" {
		t.Fatalf("la orden con un lid marcaba a %q", marcarA)
	}
}

// Llamadas a quien solo se conoce por su `@lid`.

// Registra una pareja `@lid` -> teléfono en `elTelefonoDelLid`, que responde antes que whatsmeow.
// La restaura al acabar.
func recordarElTelefonoDe(t *testing.T, lid, telefono types.JID) {
	t.Helper()
	elTelefonoDelLidMu.Lock()
	antes, habia := elTelefonoDelLid[lid.String()]
	elTelefonoDelLid[lid.String()] = telefono
	elTelefonoDelLidMu.Unlock()
	t.Cleanup(func() {
		elTelefonoDelLidMu.Lock()
		if habia {
			elTelefonoDelLid[lid.String()] = antes
		} else {
			delete(elTelefonoDelLid, lid.String())
		}
		elTelefonoDelLidMu.Unlock()
	})
}

// Un `@lid` se marca como lid aunque el mapa conozca su teléfono: traducirlo marcaría el número
// viejo si la persona cambió de número.
func TestUnLidConTelefonoConocidoSeMarcaComoLid(t *testing.T) {
	lid := types.NewJID("123456789012399", types.HiddenUserServer)
	recordarElTelefonoDe(t, lid, types.NewJID("573001112299", types.DefaultUserServer))

	casos := map[string]string{
		"123456789012399@lid":   "123456789012399@lid",
		"123456789012399:7@lid": "123456789012399@lid", // el aparato no cambia a la persona
		"573001112299":          "+573001112299",
	}
	for numero, quiero := range casos {
		if sale := aQuienSeMarca(numero); sale != quiero {
			t.Errorf("aQuienSeMarca(%q) = %q y tenía que ser %q", numero, sale, quiero)
		}
	}

	cab := nuevaCabezaDeMentira(nil)
	apartarLasLlamadas(t, &Llamada{})
	laCabeza, elCliente, marcarA = cab, &meowcaller.Client{}, ""
	go atenderALaCabeza(cab)
	t.Cleanup(func() { close(cab.canal) })

	if !cab.mandar(t, map[string]any{"t": "llamar", "numero": "123456789012399:7@lid"}, 2*time.Second) {
		t.Fatal("el bucle de la cabeza no recogió la orden `llamar`")
	}
	if fines := cab.esperarT("fin", 3*time.Second); len(fines) != 1 || fines[0]["clase"] != "voz_ocupada" {
		t.Fatalf("se esperaba un `fin` de voz ocupada y salió %v", fines)
	}
	if marcarA != "123456789012399@lid" {
		t.Fatalf("la orden con un lid de teléfono conocido marcaba a %q y tenía que marcar el lid", marcarA)
	}
}

// La lista de bloqueados se mira bajo las dos grafías de la persona; si está, el `fin` sale sin
// `callId` y con `clase` `bloqueado`.
func TestAUnBloqueadoNoSeLeMarcaAunquePythonNoLoVea(t *testing.T) {
	lid := types.NewJID("123456789012399", types.HiddenUserServer)
	telefono := types.NewJID("573001112299", types.DefaultUserServer)
	otro := types.NewJID("573001112200", types.DefaultUserServer)
	lista, fallo := &types.Blocklist{JIDs: []types.JID{telefono}}, error(nil)
	antesLeer, antesAlterna := leerBloqueados, grafiaAlternaDe
	leerBloqueados = func(context.Context, *whatsmeow.Client) (*types.Blocklist, error) { return lista, fallo }
	grafiaAlternaDe = func(_ context.Context, _ *whatsmeow.Client, jid types.JID) types.JID {
		return map[types.JID]types.JID{lid: telefono, telefono: lid}[jid.ToNonAD()]
	}
	t.Cleanup(func() { leerBloqueados, grafiaAlternaDe = antesLeer, antesAlterna })

	marcar := func(destino string) (fines []map[string]any, marco bool) {
		cab := nuevaCabezaDeMentira(nil)
		apartarLasLlamadas(t, nil)
		laCabeza, elCliente, marcarA = cab, nil, destino
		func() {
			defer func() { marco = recover() != nil }()
			marcarAhora()
		}()
		if l := cab.deT("llamando"); len(l) != 0 {
			t.Errorf("a %s le salió un `llamando`: %v", destino, l)
		}
		return cab.deT("fin"), marco
	}

	for _, destino := range []string{"123456789012399@lid", "+573001112299"} {
		if destino == "+573001112299" {
			lista = &types.Blocklist{JIDs: []types.JID{lid}}
		}
		fines, marco := marcar(destino)
		if marco {
			t.Fatalf("se llegó a marcar a %s, que está en la lista de bloqueados por su otra grafía", destino)
		}
		if len(fines) != 1 || fines[0]["motivo"] != "llamada_fallida" || fines[0]["callId"] != nil ||
			fines[0]["clase"] != "bloqueado" || fines[0]["porque"] == nil || fines[0]["porque"] == "" {
			t.Fatalf("a %s: se esperaba un `fin` llamada_fallida, sin callId, con clase bloqueado y un "+
				"porque; salió %v", destino, fines)
		}
	}

	// Quien no está en la lista, o sin lista, sí se marca.
	lista = &types.Blocklist{JIDs: []types.JID{otro}}
	if fines, marco := marcar("123456789012399@lid"); !marco || len(fines) != 0 {
		t.Fatalf("a quien no está bloqueado no se le marcó (fin=%v)", fines)
	}
	lista, fallo = nil, errors.New("sin red")
	if fines, marco := marcar("123456789012399@lid"); !marco || len(fines) != 0 {
		t.Fatalf("con la lista sin leer no se marcó (fin=%v): Python ya miró lo que sabe", fines)
	}
}

// Los avisos de `llamando` y `perdida` llevan la otra grafía de quien llama, si el mapa la conoce.
func TestLosAvisosDeLlamadaLlevanLaOtraGrafia(t *testing.T) {
	lid := types.NewJID("123456789012399", types.HiddenUserServer)
	telefono := types.NewJID("573001112299", types.DefaultUserServer)
	recordarElTelefonoDe(t, lid, telefono)
	antesAlterna := grafiaAlternaDe
	grafiaAlternaDe = func(_ context.Context, _ *whatsmeow.Client, jid types.JID) types.JID {
		return map[types.JID]types.JID{telefono: lid}[jid.ToNonAD()]
	}
	t.Cleanup(func() { grafiaAlternaDe = antesAlterna })

	conAparato := lid
	conAparato.Device = 7
	if a := conLaOtraGrafia(map[string]any{"t": "llamando"}, conAparato); a["telefono"] != telefono.String() || a["lid"] != nil {
		t.Errorf("el `llamando` a un lid de teléfono conocido salió %v", a)
	}
	if p := conLaOtraGrafia(map[string]any{"t": "perdida"}, telefono); p["lid"] != lid.String() || p["telefono"] != nil {
		t.Errorf("la `perdida` por un teléfono de lid conocido salió %v", p)
	}
	desconocido := types.NewJID("123456789012300", types.HiddenUserServer)
	if a := conLaOtraGrafia(map[string]any{"t": "llamando"}, desconocido); len(a) != 1 {
		t.Errorf("con un lid que el mapa no sabe salió %v: lo que no se sabe no se manda", a)
	}
	if p := conLaOtraGrafia(map[string]any{"t": "perdida"}, types.NewJID("573001112200", types.DefaultUserServer)); len(p) != 1 {
		t.Errorf("con un teléfono sin lid conocido salió %v", p)
	}

	fuente, err := os.ReadFile("main.go")
	if err != nil {
		t.Fatalf("no pude leer main.go: %v", err)
	}
	texto := string(fuente)
	for _, aviso := range []string{`"t": "llamando"`, `"t":      "perdida"`} {
		i := strings.Index(texto, aviso)
		if i < 0 || !strings.Contains(texto[max(0, i-80):i], "conLaOtraGrafia(map[string]any{") {
			t.Errorf("el aviso %s no sale por `conLaOtraGrafia`", aviso)
		}
	}
}

// Comprueba el `callId` y la fase del estado de la saliente; `ringing` avisa de fase.
func TestElEstadoDiceDeQueLlamadaEsYQueLeSuena(t *testing.T) {
	cab := nuevaCabezaDeMentira(nil)
	apartarLasLlamadas(t, nil)
	c := llamadaDePrueba(t, "SALE-1")

	cablear(c, cab, false)

	alCambiar, _ := campoDeLaLlamada(t, c, "onState").Interface().(func(meowcaller.CallPhase))
	if alCambiar == nil {
		t.Fatal("`cablear` no enganchó el aviso de fase")
	}
	alCambiar(meowcaller.CallPhaseRinging)

	estados := cab.deT("estado")
	if len(estados) != 1 {
		t.Fatalf("salieron %d `estado` y tenía que salir uno", len(estados))
	}
	e := estados[0]
	if e["callId"] != "SALE-1" || e["nombre"] != "ringing" || e["estado"] != int(meowcaller.CallPhaseRinging) {
		t.Fatalf("`estado` = %v; se esperaba callId SALE-1, nombre ringing y estado %d",
			e, int(meowcaller.CallPhaseRinging))
	}
	if n := nombreDeLaFase(meowcaller.CallPhase(99)); n != "99" {
		t.Fatalf("una fase desconocida salió como %q y tenía que salir con su número", n)
	}
}

// Comprueba que una saliente que ya está en `ringing` al cablearla se anuncia
// como sonando.
func TestLaSalienteQueYaSonabaAlCablearloDice(t *testing.T) {
	cab := nuevaCabezaDeMentira(nil)
	apartarLasLlamadas(t, nil)
	c := llamadaDePrueba(t, "SALE-2")
	campoDeLaLlamada(t, c, "phase").SetInt(int64(meowcaller.CallPhaseRinging))

	cablear(c, cab, false)

	estados := cab.deT("estado")
	if len(estados) != 1 {
		t.Fatalf("salieron %d `estado` y tenía que salir uno (ya sonaba al cablearla)", len(estados))
	}
	if e := estados[0]; e["callId"] != "SALE-2" || e["nombre"] != "ringing" {
		t.Fatalf("`estado` = %v; se esperaba callId SALE-2 y nombre ringing", e)
	}
}

// Comprueba que `marcarAhora` usa el plazo del contexto, menor que los 90 s con que Python espera
// el `fin` de una saliente.
func TestMarcarTienePlazoAntesDeQuePythonSeRinda(t *testing.T) {
	ctx, cancelar := contextoParaMarcar()
	defer cancelar()
	limite, ok := ctx.Deadline()
	if !ok {
		t.Fatal("el contexto de `elCliente.Call` no tiene plazo")
	}
	if resta := time.Until(limite); resta <= 0 || resta >= 90*time.Second {
		t.Fatalf("plazo para marcar = %v; tiene que ser menor que los 90 s que Python espera el `fin`", resta)
	}
	fuente, err := os.ReadFile("main.go")
	if err != nil {
		t.Fatalf("no pude leer main.go: %v", err)
	}
	texto := string(fuente)
	if !strings.Contains(texto, "elCliente.Call(ctx, marcarA)") ||
		strings.Contains(texto, "elCliente.Call(context.Background()") {
		t.Fatal("`marcarAhora` no le pasa a `elCliente.Call` el contexto con plazo")
	}
}

// Comprueba que `colgar` cuelga solo esa llamada, y que un `callId` terminado no toca otras.
func TestColgarConCallIdCuelgaEsaYNingunaOtra(t *testing.T) {
	hablando := &Llamada{c: llamadaDePrueba(t, "HABLANDO")}
	suena := &Llamada{c: llamadaDePrueba(t, "SUENA")}
	apartarLasLlamadas(t, hablando, suena)

	casos := []struct {
		callId string
		quiero *Llamada
		que    string
	}{
		{"SUENA", suena, "la que suena"},
		{"HABLANDO", hablando, "la conversación"},
		{"YA-COLGO", nil, "ninguna"},
		{"", hablando, "la de siempre"},
	}
	for _, c := range casos {
		if l := laQueSeCuelga(c.callId); l != c.quiero {
			t.Errorf("colgar %q: se iba a colgar otra llamada y tenía que ser %s", c.callId, c.que)
		}
	}

	cab := nuevaCabezaDeMentira(nil)
	go atenderALaCabeza(cab)
	t.Cleanup(func() { close(cab.canal) })
	if !cab.mandar(t, map[string]any{"t": "colgar", "callId": "YA-COLGO", "motivo": "prueba"}, 2*time.Second) {
		t.Fatal("el bucle de la cabeza no recogió la orden `colgar`")
	}
	// El bucle es de una orden cada vez: si recoge esta, la anterior ya acabó.
	if !cab.mandar(t, map[string]any{"t": "aviso", "msg": "prueba"}, 2*time.Second) {
		t.Fatal("el bucle de la cabeza se quedó en la orden `colgar`")
	}
}

// Comprueba que `llamando` informa los aparatos que devuelve meowcaller, no un valor fijo.
func TestElLlamandoDiceLosAparatosDeVerdad(t *testing.T) {
	cab := nuevaCabezaDeMentira(nil)
	apartarLasLlamadas(t, nil)
	c := llamadaDePrueba(t, "SALE-APARATOS")
	campoDeLaLlamada(t, c, "aparatos").SetInt(3)

	cablear(c, cab, false)

	llamando := cab.deT("llamando")
	if len(llamando) != 1 {
		t.Fatalf("salieron %d `llamando` y tenía que salir uno", len(llamando))
	}
	if got := llamando[0]["aparatos"]; got != 3 {
		t.Fatalf("`llamando` dijo aparatos=%v; la oferta se cifró para 3", got)
	}
}

// Comprueba la línea por respaldo: va como `por` y `medido`, no como medida.
func TestLaLineaPorRespaldoNoSeAnunciaComoMedida(t *testing.T) {
	cab := nuevaCabezaDeMentira(nil)
	l := &Llamada{c: llamadaDePrueba(t, "RESPALDO"), saliente: true}
	l.lineaPorRespaldo(cab)

	medios := cab.esperarT("medio_listo", esperaDeLinea+2*time.Second)
	if len(medios) != 1 {
		t.Fatalf("el respaldo mandó %d `medio_listo` y tenía que mandar uno", len(medios))
	}
	if medido, ok := medios[0]["medido"].(bool); !ok || medido {
		t.Fatalf("el `medio_listo` del respaldo dice medido=%v; nadie midió nada", medios[0]["medido"])
	}
	lineas := cab.deT("linea_abierta")
	if len(lineas) != 1 || lineas[0]["por"] != "respaldo" || lineas[0]["saliente"] != true {
		t.Fatalf("`linea_abierta` del respaldo = %v; se esperaba por=respaldo y saliente=true", lineas)
	}

	// Comprueba que la línea abierta por la voz del otro sí se anuncia como medida.
	cab2 := nuevaCabezaDeMentira(nil)
	apartarLasLlamadas(t, nil)
	c := llamadaDePrueba(t, "CON-VOZ")
	cablear(c, cab2, false)
	alOir, _ := campoDeLaLlamada(t, c, "onReady").Interface().(func())
	if alOir == nil {
		t.Fatal("`cablear` no enganchó el `OnReady`")
	}
	alOir()
	medios = cab2.deT("medio_listo")
	if len(medios) != 1 || medios[0]["medido"] != true {
		t.Fatalf("con la voz del otro el `medio_listo` salió %v; se esperaba medido=true", medios)
	}
	if lineas := cab2.deT("linea_abierta"); len(lineas) != 1 || lineas[0]["por"] != "voz" {
		t.Fatalf("con la voz del otro `linea_abierta` salió %v; se esperaba por=voz", lineas)
	}
	if v := cab2.deT("voz_confirmada"); len(v) != 0 {
		t.Fatalf("con la línea abierta por la voz salió `voz_confirmada` %v; no había nada que corregir", v)
	}
}

// Comprueba que si la voz entra después del respaldo, la línea se confirma con
// `voz_confirmada`.
func TestLaVozQueEntraTrasElRespaldoSeConfirma(t *testing.T) {
	cab := nuevaCabezaDeMentira(nil)
	l := &Llamada{c: llamadaDePrueba(t, "TARDE"), saliente: true}
	l.abrirLinea(cab, "respaldo: el otro no se hizo oír", false)
	l.abrirLinea(cab, "entró la voz del otro", true)
	l.abrirLinea(cab, "entró la voz del otro", true)

	v := cab.deT("voz_confirmada")
	if len(v) != 1 || v[0]["callId"] != "TARDE" || v[0]["saliente"] != true {
		t.Fatalf("`voz_confirmada` = %v; se esperaba uno, con callId TARDE y saliente=true", v)
	}
	if n := len(cab.deT("linea_abierta")); n != 1 {
		t.Fatalf("`linea_abierta` salió %d veces; la línea se abre una", n)
	}
	if n := len(cab.deT("medio_listo")); n != 1 {
		t.Fatalf("`medio_listo` salió %d veces; sale uno", n)
	}
}
