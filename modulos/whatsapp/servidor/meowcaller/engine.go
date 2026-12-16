package meowcaller

import (
	"context"
	"crypto/rand"
	"encoding/binary"
	"encoding/hex"
	"errors"
	"fmt"
	"reflect"
	"strconv"
	"strings"
	"sync"
	"time"
	"unsafe"

	"github.com/purpshell/meowcaller/signaling"
	"go.mau.fi/whatsmeow"
	waBinary "go.mau.fi/whatsmeow/binary"
	"go.mau.fi/whatsmeow/proto/waE2E"
	"go.mau.fi/whatsmeow/types"
	"go.mau.fi/whatsmeow/types/events"
	"google.golang.org/protobuf/proto"
)

// engine is the internal media + signaling engine behind Client/Call. It owns the
// whatsmeow event wiring (offer / preaccept / accept / relaylatency / mute_v2 / ack /
// terminate), the low-level <ack>/<call> node interception, the relay election and the
// per-frame media loop (encode a Player's frames out, decode the peer's frames into a
// sink). This is where the orchestration formerly hand-rolled in examples/cli has been
// lifted to; Client and Call are the public face over it.
type engine struct {
	c *Client

	mu              sync.Mutex
	calls           map[string]*engineCall // keyed by call-id
	sendCallNode    func(context.Context, waBinary.Node) error
	requestCallNode func(context.Context, waBinary.Node, string) (*waBinary.Node, error)
	rawCallHookErr  error

	// ATLAS: quien manda el <accept> diferido de una
	// entrante 1 a 1. Es `sendAccept` (ver `newEngine`) y no se llama a pelo
	// por una razon de pruebas: `sendAccept` habla con whatsmeow por
	// `DangerousInternals()`, que con el `Client{}` de los tests (sin `wa`)
	// revienta. Con el gancho un test cuenta cuantas veces y con que datos se
	// aceptaria, sin tocar la red. Devuelve el error del envio del <accept>
	// (ver `sendAccept`).
	aceptarYa func(callID string, to, creator types.JID) error

	// ATLAS: quien arranca el bucle del medio una vez
	// decidido el relay. Es `runMedia` (ver `newEngine`); el gancho existe por
	// lo mismo que `aceptarYa`: un test comprueba EN QUE relay se montaria el
	// medio sin abrir UDP ni DTLS contra un relay de verdad.
	lanzarMedio func(ctx context.Context, callID string, call *Call, callKey []byte,
		selfLID, peerLID string, rd *relayData, ep *relayEndpoint, inbound bool) error
}

// engineCall is the engine's per-call state: the public Call handle plus the inputs
// needed to bring media up (the decrypted callKey and the relay endpoint, both of
// which can arrive separately), the media goroutine cancel handle, and the deferred
// accept bookkeeping.
type engineCall struct {
	call    *Call
	callKey []byte
	relay   *relayData
	selfLID string
	peerLID string

	// ATLAS: nombre del relay en el que se monta el medio. Se usa para
	// contestar las sondas de relaylatency diciendo que ESE es el bueno.
	//
	// UNA SOLA FUENTE: lo apunta `maybeStartMedia` en
	// el mismo instante en que decide el endpoint que le pasa a `runMedia` /
	// `connectAndAllocate`, asi que lo votado y lo montado no se pueden
	// descuadrar.
	relayDelMedio string

	// ATLAS: LA MITAD DEL QUE LLAMA.
	//
	// Medido en una saliente real (motor.log): el <ack> de la
	// oferta trajo mia3c02, atl3c02 y lga3c02 (ninguno FNA) y Atlas monto el
	// medio en atl3c02 en el acto, a ciegas. El telefono que recibia mando sus
	// <relaylatency> (mia3c02 34 ms, mia3c01 54, lga3c02 64 -- atl3c02 ni lo
	// probo), nadie se las contesto, acepto, y a los 30 s corto con `timeout`
	// en «Conectando». El relay solo devolvio STUN: no habia nadie al otro lado.
	//
	// En una saliente el medio ESPERA a esas sondas (o a un plazo, o al
	// <accept>) y se monta en el relay del <ack> que el otro declara mas
	// rapido; despues se le contestan con el voto (5 ms ese, 250 los demas) y,
	// tras su <accept>, sale nuestro <transport> tipo 1 y nuestro <mute_v2>,
	// como hace un telefono de verdad cuando es el que llama.
	sondasDelOtro      map[string]uint32 // relay -> ms que declara el otro (solo `latency`)
	sondasSinContestar []sondaPendiente  // llegaron antes de decidir el relay
	esperaDeSondas     *time.Timer       // ventana corta tras la primera sonda
	plazoDeSondas      *time.Timer       // respaldo por si no sondea nadie
	sondasCerradas     bool              // el relay ya se puede decidir
	votoPropioEnviado  bool              // nuestras <relaylatency> de llamante
	transportEnviado   bool              // nuestro <transport> tipo 1
	// ATLAS: lo que sigue ordena y no repite
	// lo que el llamante manda.
	//
	//   - `aparatosDeLaOferta`: los aparatos del otro para los que se cifro la
	//     <offer> (los mismos que cuenta `Call.AparatosDeLaOferta`). Van en el
	//     <destination> de toda <relaylatency> que Atlas manda siendo el que
	//     llama: `signaling.RelayLatencyParams.Devices` (whatsapp-rust
	//     stanza.rs) dice que solo la omite el que RECIBE una llamada.
	//   - `votadosAlOtro`: relays por los que ya salio una <relaylatency> nuestra
	//     antes del accept (respuesta o propia). Lo rellenan, con e.mu, quien
	//     contesta y quien vota: asi un relay no se vota dos veces aunque una
	//     sonda caiga justo entre `maybeStartMedia` y `votarComoLlamante`.
	//   - `votoEnCurso`: el voto del llamante esta saliendo (lo abre
	//     `maybeStartMedia`, lo cierra `votarComoLlamante`). Mientras tanto
	//     `senalarTrasElAccept` no manda nada: lo apunta en `senalarPendiente` y
	//     lo manda el voto al acabar. Sin esto, un reloj de sondas que disparaba
	//     a la vez que el <accept> podia sacar el <transport> antes que el voto.
	//   - `rondaTrasElAccept`: la segunda ronda de <relaylatency> del llamante,
	//     la de despues del accept (un telefono real mando dos: una al
	//     sonar y otra tras el accept, y la que coincidio con el audio fue esa).
	aparatosDeLaOferta  []types.JID
	votadosAlOtro       map[string]bool
	votoEnCurso         bool
	senalarPendiente    bool
	rondaTrasElAccept   bool
	muteV2Enviado       bool            // nuestro <mute_v2 mute-state=0>
	transportRespondido bool            // el tipo 9 al tipo 1 del otro
	cuentaDelRelay      *cuentaDelRelay // lo que devuelve el relay, por tipo
	fotosTrasElAccept   bool            // el desglose a +3/+8 s del accept ya va

	creator types.JID // call-creator JID (for accept/relaylatency)
	from    types.JID // the <call> "from" — where stanzas are addressed

	direction         CallDirection
	codec             AudioCodec   // audio codec for this call, selected from voip_settings (MLow default)
	localVideo        bool         // this client is sending, or has requested to send, video
	remoteVideo       bool         // the peer is sending video to this client
	videoGate         bool         // outbound upgrade is waiting for peer acceptance
	peerVideoUpgrade  bool         // the peer's inbound upgrade is waiting for local acceptance
	videoTx           *videoSender // video send pipeline, live while media runs
	appDataTx         *appDataSender
	rekeyPeer         func(string) error
	group             bool
	groupUpdate       *groupCallUpdate
	groupReceivers    *participantReceiveRegistry
	groupRawEpoch     []byte
	groupEpochTxID    uint32
	hasGroupEpoch     bool
	started           bool
	cancel            context.CancelFunc // tears down this call's media goroutine
	waitingRoomCancel context.CancelFunc
	inviteSelfDevice  groupCallDevice
	invitePeerDevice  groupCallDevice

	// The callee <accept> is deferred until the caller's <mute_v2> arrives.
	acceptPending bool

	// ATLAS: EL PRIMER <mute_v2> SE APUNTA AUNQUE
	// NADIE HAYA CONTESTADO TODAVIA.
	//
	// El <accept> de una entrante sale con el primer <mute_v2> del que llama,
	// y ese stanza solo sirve si `Answer()` llego antes: pasado ese instante,
	// contestar ya no descuelga nada. Hace falta para dejar sonar en modo
	// personal y que Atlas la coja SI el dueno se lo pide, con el telefono
	// todavia sonando.
	//
	// Se guarda que llego y con que `from`/`call-creator` vino, que son los
	// que usa `sendAccept` cuando sale por el camino de siempre. Con eso
	// `answer` puede mandar el accept en el acto si el stanza ya paso.
	muteV2Visto   bool
	muteV2From    types.JID
	muteV2Creator types.JID
}

// newEngine creates the engine for a Client.
func newEngine(c *Client) *engine {
	e := &engine{c: c, calls: map[string]*engineCall{}}
	e.aceptarYa = e.sendAccept
	e.lanzarMedio = e.runMedia
	if c != nil && c.wa != nil {
		e.sendCallNode = func(ctx context.Context, node waBinary.Node) error {
			return c.wa.DangerousInternals().SendNode(ctx, node)
		}
		e.requestCallNode = func(ctx context.Context, node waBinary.Node, requestID string) (*waBinary.Node, error) {
			di := c.wa.DangerousInternals()
			waiter := di.WaitResponse(requestID)
			defer di.CancelResponse(requestID, waiter)
			if err := di.SendNode(ctx, node); err != nil {
				return nil, err
			}
			select {
			case response := <-waiter:
				if response == nil {
					return nil, errors.New("meowcaller: call request returned no response")
				}
				return response, nil
			case <-ctx.Done():
				return nil, ctx.Err()
			}
		}
	}
	return e
}

func (e *engine) requireRawCallAdapter() error {
	// Source of truth: https://github.com/tulir/whatsmeow/blob/e9a033b24933cc8d90fa5ff8991b1268ba80a140/client.go#L110-L120
	if e == nil {
		return errors.New("meowcaller: raw call adapter is unavailable")
	}
	e.mu.Lock()
	defer e.mu.Unlock()
	if e.rawCallHookErr != nil {
		return fmt.Errorf("meowcaller: raw call adapter is unavailable: %w", e.rawCallHookErr)
	}
	return nil
}

// onEndFn returns the Call's OnEnd listener under its lock (the field is unexported
// and guarded by Call.mu; same-package engine code reads it through here).
func (c *Call) onEndFn() func(string) {
	c.mu.Lock()
	defer c.mu.Unlock()
	return c.onEnd
}

// onReadyFn returns the Call's OnReady listener under its lock.
func (c *Call) onReadyFn() func() {
	c.mu.Lock()
	defer c.mu.Unlock()
	return c.onReady
}

// playerAndSink returns the Call's current Player and sink under its lock (the engine's
// media loop reads them every frame so a later Subscribe/Receive takes effect live).
func (c *Call) playerAndSink() (*Player, AudioSink) {
	c.mu.Lock()
	defer c.mu.Unlock()
	return c.player, c.sink
}

// install wires the whatsmeow call event handlers and the <ack>/<call> interception.
// Call before the whatsmeow client connects.
func (e *engine) install() {
	if err := e.installCallAckHook(); err != nil {
		e.mu.Lock()
		e.rawCallHookErr = err
		e.mu.Unlock()
		e.c.log.Error().Err(err).Msg("raw call adapter is unavailable")
	}
	e.c.wa.AddEventHandler(func(evt any) {
		switch ev := evt.(type) {
		case *events.CallOffer:
			e.onOffer(ev)
		case *events.CallPreAccept:
			e.onPreAccept(ev)
		case *events.CallAccept:
			e.onAccept(ev)
		case *events.CallRelayLatency:
			e.onRelay(ev.CallID, ev.Data)
			e.onRelayLatency(ev)
		case *events.CallTransport:
			e.onRelay(ev.CallID, ev.Data)
		case *events.CallTerminate:
			e.onTerminate(ev.CallID, ev.Reason)
		case *events.CallReject:
			e.onReject(ev)
		case *events.UnknownCallEvent:
			e.onUnknownCallEvent(ev.Node)
		}
	})
}

func (e *engine) sendReaction(callID, emoji string) error {
	e.mu.Lock()
	m := e.calls[callID]
	if m == nil || m.call == nil || m.call.State() == CallPhaseEnded {
		e.mu.Unlock()
		return errors.New("meowcaller: call is not active")
	}
	sender := m.appDataTx
	e.mu.Unlock()
	if sender == nil {
		return errAppDataUnavailable
	}
	return sender.sendReaction(emoji)
}

// entry returns (creating if needed) the per-call state for callID.
func (e *engine) entry(callID string) *engineCall {
	if e.calls[callID] == nil {
		e.calls[callID] = &engineCall{}
	}
	return e.calls[callID]
}

// lookup returns the per-call state for callID, or nil.
func (e *engine) lookup(callID string) *engineCall {
	e.mu.Lock()
	defer e.mu.Unlock()
	return e.calls[callID]
}

func (e *engine) callIsVideo(callID string) bool {
	e.mu.Lock()
	defer e.mu.Unlock()
	m := e.calls[callID]
	return m != nil && (m.localVideo || m.remoteVideo)
}

func (e *engine) callIsSendingVideo(callID string) bool {
	e.mu.Lock()
	defer e.mu.Unlock()
	return e.calls[callID] != nil && e.calls[callID].localVideo
}

func (e *engine) callIsReceivingVideo(callID string) bool {
	e.mu.Lock()
	defer e.mu.Unlock()
	return e.calls[callID] != nil && e.calls[callID].remoteVideo
}

func (e *engine) transmitCallNode(ctx context.Context, node waBinary.Node) error {
	if e.sendCallNode == nil {
		return errors.New("meowcaller: call signaling is unavailable")
	}
	return e.sendCallNode(ctx, node)
}

func (e *engine) nextCallNodeID() string {
	if e.c != nil && e.c.wa != nil {
		return e.c.wa.GenerateMessageID()
	}
	var id [8]byte
	_, _ = rand.Read(id[:])
	return strings.ToUpper(hex.EncodeToString(id[:]))
}

// sendVideoFrame packetizes one encoded H.264 access unit and sends it to the relay, if a
// video send pipeline is live for the call.
func (e *engine) sendVideoFrame(callID string, au []byte, duration time.Duration) error {
	e.mu.Lock()
	var vs *videoSender
	if m := e.calls[callID]; m != nil {
		vs = m.videoTx
	}
	e.mu.Unlock()
	if vs == nil {
		return errors.New("meowcaller: call has no active video media")
	}
	vs.send(au, duration)
	return nil
}

func (e *engine) transitionVideo(callID string, transition int) error {
	e.mu.Lock()
	m := e.calls[callID]
	if m == nil || m.call == nil || m.call.State() == CallPhaseEnded {
		e.mu.Unlock()
		return errors.New("meowcaller: call is not active")
	}
	to, creator, sender := m.from, m.creator, m.videoTx
	localVideoActive := m.localVideo
	switch transition {
	case signaling.VideoStateUpgradeRequestV2:
		m.localVideo = true
		m.videoGate = true
	case signaling.VideoStateUpgradeAccept:
		if !m.peerVideoUpgrade {
			e.mu.Unlock()
			return errors.New("meowcaller: no pending peer video upgrade")
		}
		m.peerVideoUpgrade = false
	case signaling.VideoStateStopped:
		m.localVideo = false
		m.videoGate = false
	default:
		e.mu.Unlock()
		return fmt.Errorf("meowcaller: unsupported local video transition %d", transition)
	}
	e.mu.Unlock()
	if sender != nil {
		if transition == signaling.VideoStateStopped {
			sender.disable()
		} else if transition == signaling.VideoStateUpgradeRequestV2 {
			sender.enable(true)
		}
	}

	build := func(state int, dec string, orientation *int) waBinary.Node {
		return signaling.BuildVideoStateWithParams(signaling.VideoStateParams{
			CallID: callID, To: to, CallCreator: creator, WrapperID: e.nextCallNodeID(),
			State: state, Dec: dec, DeviceOrientation: orientation,
		})
	}
	send := func(state int, dec string, orientation *int) error {
		return e.transmitCallNode(context.Background(), build(state, dec, orientation))
	}

	var err error
	switch transition {
	case signaling.VideoStateUpgradeRequestV2:
		orientation := 0
		err = send(transition, signaling.VideoDecRequest, &orientation)
	case signaling.VideoStateUpgradeAccept:
		if !localVideoActive {
			orientation := 0
			err = send(signaling.VideoStateStopped, "", &orientation)
		}
		if err == nil {
			err = send(transition, signaling.VideoDecAccept, nil)
		}
	case signaling.VideoStateStopped:
		orientation := 0
		err = send(transition, "", &orientation)
	}
	if err == nil || transition == signaling.VideoStateStopped {
		return err
	}

	e.mu.Lock()
	var currentSender *videoSender
	if current := e.calls[callID]; current == m {
		if transition == signaling.VideoStateUpgradeAccept {
			current.peerVideoUpgrade = true
		} else {
			current.localVideo = false
			current.videoGate = false
			currentSender = current.videoTx
		}
	}
	e.mu.Unlock()
	if currentSender != nil {
		currentSender.disable()
	}
	return err
}

func (e *engine) setVideoEnabled(callID string, enabled bool) error {
	e.mu.Lock()
	m := e.calls[callID]
	if m == nil || m.call == nil || m.call.State() == CallPhaseEnded {
		e.mu.Unlock()
		return errors.New("meowcaller: call is not active")
	}
	m.localVideo = enabled
	m.videoGate = false
	to, creator, sender := m.from, m.creator, m.videoTx
	e.mu.Unlock()

	if sender != nil {
		if enabled {
			sender.enable(false)
		} else {
			sender.disable()
		}
	}
	state, dec := signaling.VideoStateDisabled, ""
	if enabled {
		state, dec = signaling.VideoStateEnabled, signaling.VideoStateDecH264
	}
	node := signaling.BuildVideoStateWithParams(signaling.VideoStateParams{
		CallID: callID, To: to, CallCreator: creator, WrapperID: e.nextCallNodeID(),
		State: state, Dec: dec,
	})
	err := e.transmitCallNode(context.Background(), node)
	if err == nil || !enabled {
		return err
	}

	e.mu.Lock()
	if current := e.calls[callID]; current == m {
		current.localVideo = false
	}
	e.mu.Unlock()
	if sender != nil {
		sender.disable()
	}
	return err
}

func (e *engine) setVideoOrientation(callID string, orientation int) error {
	if orientation < 0 || orientation > 3 {
		return fmt.Errorf("meowcaller: video orientation %d is outside 0..3", orientation)
	}
	e.mu.Lock()
	m := e.calls[callID]
	if m == nil || m.call == nil || m.call.State() == CallPhaseEnded || !m.localVideo {
		e.mu.Unlock()
		return errors.New("meowcaller: call has no active video media")
	}
	to, creator := m.from, m.creator
	e.mu.Unlock()
	node := signaling.BuildVideoStateWithParams(signaling.VideoStateParams{
		CallID: callID, To: to, CallCreator: creator, WrapperID: e.nextCallNodeID(),
		State: signaling.VideoStateEnabled, DeviceOrientation: &orientation,
	})
	return e.transmitCallNode(context.Background(), node)
}

// placeCall resolves target to a LID, builds and sends the <offer>, registers the Call,
// and returns it; media starts when the peer answers and the relay endpoint arrives.
func (e *engine) placeCall(ctx context.Context, target string, opts CallOptions) (*Call, error) {
	cli := e.c.wa
	self := cli.Store.GetLID()
	if self.IsEmpty() {
		return nil, errors.New("meowcaller: no own LID on this session")
	}
	peerLID, err := resolvePeerLID(ctx, cli, target)
	if err != nil {
		return nil, err
	}
	e.c.log.Info().Str("peer_lid", peerLID.String()).Str("self_lid", self.String()).Msg("resolved peer LID")

	devices, err := cli.GetUserDevices(ctx, []types.JID{peerLID})
	if err != nil {
		return nil, fmt.Errorf("device discovery: %w", err)
	}
	if len(devices) == 0 {
		return nil, fmt.Errorf("peer %s has no devices (unreachable / not on WhatsApp)", peerLID)
	}

	var callKey [32]byte
	if _, err := rand.Read(callKey[:]); err != nil {
		return nil, err
	}
	deviceKeys := make([]signaling.OfferDeviceKey, 0, len(devices))
	needIdentity := false
	for _, dev := range devices {
		ct, encType, ni, err := encryptCallKeyForDevice(ctx, cli, dev, callKey[:])
		if err != nil {
			return nil, fmt.Errorf("encrypt callKey for %s: %w", dev, err)
		}
		needIdentity = needIdentity || ni
		deviceKeys = append(deviceKeys, signaling.OfferDeviceKey{DeviceJid: dev, Ciphertext: ct, EncType: encType})
	}

	// pkmsg offers must carry our signed device identity so the peer can verify the new
	// session; the server drops the offer (no ack) otherwise.
	var deviceIdentity []byte
	if needIdentity {
		deviceIdentity, err = proto.Marshal(cli.Store.Account)
		if err != nil {
			return nil, fmt.Errorf("marshal device identity: %w", err)
		}
	}

	// Include the peer's privacy token when we have one (the server requires it to
	// place a call to a contact with privacy enabled).
	var privacyToken []byte
	if pt, err := cli.Store.PrivacyTokens.GetPrivacyToken(ctx, peerLID); err == nil && pt != nil {
		privacyToken = pt.Token
	}

	callID := newCallID()
	offer := signaling.BuildOffer(&signaling.OfferParams{
		CallID:         callID,
		To:             peerLID,
		CallCreator:    self,
		DeviceKeys:     deviceKeys,
		PrivacyToken:   privacyToken,
		Capability:     signaling.CapabilityOffer,
		DeviceIdentity: deviceIdentity,
		Video:          opts.Video,
	})
	// The builder leaves the <call> stanza id to the I/O layer; without it the server
	// can't route/ack the offer, so it never reaches the callee.
	offer.Attrs["id"] = cli.GenerateMessageID()

	// ATLAS: `aparatos` es para cuantos aparatos se cifro de verdad
	// la llave de la oferta.
	call := &Call{eng: e, id: callID, peer: peerLID, phase: CallPhaseCalling, aparatos: len(deviceKeys)}

	e.mu.Lock()
	m := e.entry(callID)
	m.call = call
	m.callKey = callKey[:]
	m.selfLID = self.String()
	m.peerLID = peerLID.String()
	m.creator = self
	m.from = peerLID
	m.direction = CallDirectionOutgoing
	m.aparatosDeLaOferta = append([]types.JID(nil), devices...)
	m.localVideo = opts.Video
	m.remoteVideo = opts.Video
	m.inviteSelfDevice = groupCallDevice{
		JID: self, CapabilityVersion: 1,
		Capability: append([]byte(nil), signaling.CapabilityOffer...),
	}
	e.mu.Unlock()

	e.c.diag.Emit("keying", map[string]any{
		"call_id": callID, "direction": "out", "self_lid": self.String(),
		"peer_lid": peerLID.String(), "device_count": len(deviceKeys),
		"call_key_hex": hex.EncodeToString(callKey[:]),
	})

	if err := cli.DangerousInternals().SendNode(ctx, offer); err != nil {
		return nil, fmt.Errorf("send offer: %w", err)
	}
	e.c.log.Info().Str("call_id", callID).Bool("video", opts.Video).Msg("offer sent; media starts when the relay endpoint arrives")
	e.c.diag.Emit("meta", map[string]any{"event": "offer_sent", "call_id": callID, "peer_lid": peerLID.String(), "direction": "out", "video": opts.Video})
	return call, nil
}

// onOffer handles an inbound <offer> event: it decrypts the callKey, captures any relay
// data, registers the Call in the Ringing phase, sends the <preaccept> eagerly (a
// preparation step, independent of the later Answer/Reject), and fires the
// OnIncomingCall listener. Only the <accept> is deferred to Answer.
// ofertaDemasiadoVieja: a partir de aqui, una oferta entrante es historia.
//
// Una llamada de verdad llega con la fecha de ahora mismo; el margen es para
// desfases de reloj y para una reconexion lenta, no para "por si acaso". Que
// sea generoso no cuesta nada: un minuto de retraso ya no lo coge nadie.
const ofertaDemasiadoVieja = 60 * time.Second

// ofertaYaTerminada dice si un <offer> es en realidad el aviso de que la
// llamada SE ACABO, y con que motivo. WhatsApp manda ese aviso con la misma
// forma que una oferta, marcado con `is_call_ended` / `terminate_reason`.
//
// Vive aparte porque lo miran DOS sitios de `onOffer` -- el guardia de la
// oferta repetida y el descarte de la oferta ya terminada -- y dos copias de
// esta condicion es exactamente como se descuadran.
//
// El motivo puede venir vacio (`is_call_ended=1` a secas): se devuelve tal
// cual, que es lo que dijo WhatsApp, sin inventarle uno.
func ofertaYaTerminada(data *waBinary.Node) (motivo string, seAcabo bool) {
	if data == nil {
		return "", false
	}
	ag := data.AttrGetter()
	motivo = ag.OptionalString("terminate_reason")
	return motivo, ag.OptionalString("is_call_ended") == "1" || motivo != ""
}

func (e *engine) onOffer(ev *events.CallOffer) {
	// Source of truth: https://github.com/purpshell/meowcaller/blob/33854919e64bdd4b053054ac9764d8fc63027b57/datasheets/voip-group-invite-accept.md#L28-L40
	groupSnapshot, isGroup, groupErr := signaling.ParseGroupInviteSnapshot(ev.Data)
	if groupErr != nil {
		e.c.log.Warn().Err(groupErr).Str("call_id", ev.CallID).Msg("parse inbound group offer failed")
		return
	}
	if isGroup {
		e.onGroupOffer(ev, groupCallUpdateFromSignaling(*groupSnapshot))
		return
	}

	// ATLAS: UNA OFERTA REPETIDA NO ES UNA LLAMADA NUEVA.
	//
	// WhatsApp REPITE el <offer> mientras el telefono suena -- es el mismo
	// hecho que ya obligo a poner un guardia en `cablear` (whatsapp/main.go) y
	// el que documenta `atlas_oferta_vieja_test.go`. Sin esta guardia cada
	// repeticion llegaria entera hasta abajo, construiria un `Call` NUEVO y lo
	// meteria en el sitio del anterior (`m.call = call`).
	//
	// El `Call` original quedaria HUERFANO: el integrador ya le habia enganchado
	// su `OnEnd`, pero el unico que dispara ese callback es `finishCall`, y
	// `finishCall` lee `m.call` -- o sea el ultimo, el que nadie cableo y que no
	// lleva ningun oyente. Resultado medido sobre el papel: el `OnEnd` del
	// primero no se llama JAMAS.
	//
	// Hay llamadas que se dejan sonar A PROPOSITO 30-60 s -- justo la ventana en la
	// que la repeticion es segura -- y un `OnEnd` que no suena deja al
	// integrador con su "llamada en curso" puesta PARA SIEMPRE: a partir de ahi
	// descarta todas las entrantes y se queda sordo el resto de la sesion.
	//
	// SE MIRA ANTES DE DESCIFRAR, a proposito: cada repeticion trae su propio
	// <enc>, y descifrarlo mueve el trinquete de Signal para tirar el resultado.
	// Y antes tambien del corte por antiguedad, porque una oferta repetida
	// lleva la fecha de la llamada ORIGINAL: un telefono que lleva mas de
	// `ofertaDemasiadoVieja` sonando se avisaba como "llamada perdida" mientras
	// seguia sonando.
	if m := e.lookup(ev.CallID); m != nil && m.call != nil && m.call.State() != CallPhaseEnded {
		// SALVO QUE LA REPETICION VENGA A DECIR QUE SE ACABO.
		//
		// Ese aviso llega tambien con forma de oferta (`is_call_ended` /
		// `terminate_reason`) y hasta hoy se descartaba tras avisar de una
		// perdida: la llamada viva se quedaba registrada y su `OnEnd` no sonaba
		// nunca -- el mismo agujero por otro camino. `finishCall` es
		// idempotente (borra la entrada y comprueba la fase antes de disparar),
		// asi que el <terminate> que llegue despues NO cuenta el final dos
		// veces.
		if motivo, seAcabo := ofertaYaTerminada(ev.Data); seAcabo {
			e.c.log.Warn().Str("call_id", ev.CallID).Str("reason", motivo).
				Msg("ATLAS: la oferta repetida dice que la llamada termino; se cierra la viva")
			e.finishCall(ev.CallID, motivo)
			return
		}
		e.c.log.Debug().Str("call_id", ev.CallID).
			Msg("ATLAS: oferta repetida de una llamada ya registrada; se ignora")
		return
	}

	// ATLAS: Y UNA OFERTA VIEJA TAMPOCO ES UNA LLAMADA VIVA.
	//
	// Al conectar, WhatsApp reentrega ofertas de llamadas que ya pasaron, y
	// **no todas vienen marcadas** con `is_call_ended`. Una asi llega con
	// pinta de llamada normal, se descuelga, y 0.1 s despues el servidor
	// contesta `accepted_elsewhere` porque el dueño ya la habia cogido en su
	// telefono hace rato. Medido recien arrancado el modulo:
	//
	//	>>> LLAMADA ENTRANTE con ...@lid
	//	contestada
	//	<<< se acabo: "accepted_elsewhere" · duro 0.1 s
	//	SIN VOZ DEL OTRO en 2 s: abro la linea igual para que Atlas hable
	//
	// O sea, Atlas descolgaba y se ponia a hablarle a nadie.
	//
	// La marca de tiempo del sobre lo distingue sin ambiguedad: una llamada de
	// verdad llega con la fecha de AHORA. Lo que venga con mas de un minuto es
	// historia, y como historia se trata -- se avisa como perdida, que es
	// exactamente lo que es.
	if !ev.Timestamp.IsZero() {
		if edad := time.Since(ev.Timestamp); edad > ofertaDemasiadoVieja {
			e.c.log.Warn().Str("call_id", ev.CallID).Dur("edad", edad).
				Msg("ATLAS: oferta vieja reentregada al conectar; no se descuelga")
			if fn := e.c.missedCallHandler(); fn != nil {
				go fn(ev.From, ev.CallID, "timeout", ev.Timestamp)
			}
			return
		}
	}

	// A "call ended" notification arrives offer-shaped, carrying is_call_ended/
	// terminate_reason (e.g. accepted_elsewhere). It is not a live call — engaging it
	// (preaccept/accept) just earns an "accept error 500". Ignore it.
	if motivo, seAcabo := ofertaYaTerminada(ev.Data); seAcabo {
		e.c.log.Warn().Str("call_id", ev.CallID).Str("reason", motivo).
			Msg("ignoring already-ended offer; not a live call")
		// ATLAS: pero SE AVISA. Antes se descartaba en silencio, y esto es
		// justo una llamada perdida -- la que hay que devolver.
		if fn := e.c.missedCallHandler(); fn != nil {
			go fn(ev.From, ev.CallID, motivo, ev.Timestamp)
		}
		return
	}

	callKey, err := decryptInboundCallKey(context.Background(), e.c.wa, ev)
	if err != nil {
		e.c.log.Warn().Err(err).Str("call_id", ev.CallID).Msg("decrypt callKey failed")
		return
	}
	e.c.log.Info().Int("key_bytes", len(callKey)).Str("call_id", ev.CallID).Msg("decrypted inbound callKey")
	e.c.diag.Emit("keying", map[string]any{
		"call_id": ev.CallID, "direction": "in", "from": ev.From.String(),
		"call_key_hex": hex.EncodeToString(callKey),
	})

	peer := ev.CallCreator
	if peer.IsEmpty() {
		peer = ev.From
	}
	e.c.diag.Emit("meta", map[string]any{
		"event": "offer_received", "call_id": ev.CallID,
		"from": ev.From.String(), "peer": peer.String(),
	})
	call := &Call{eng: e, id: ev.CallID, peer: peer, phase: CallPhaseRinging}

	e.mu.Lock()
	m := e.entry(ev.CallID)
	m.call = call
	m.callKey = callKey
	m.selfLID = e.c.wa.Store.GetLID().String()
	m.peerLID = peer.String()
	m.creator = ev.CallCreator
	m.from = ev.From
	m.direction = CallDirectionIncoming
	// A <video> child marks a call that starts with both video directions enabled.
	isVideo := signaling.OfferHasVideo(ev.Data)
	m.localVideo = isVideo
	m.remoteVideo = isVideo
	m.inviteSelfDevice = groupCallDevice{
		JID: e.c.wa.Store.GetLID(), CapabilityVersion: 1,
		Capability: append([]byte(nil), signaling.CapabilityOffer...),
	}
	if device, ok := inviteDeviceCapability(ev.From, ev.Data); ok {
		m.invitePeerDevice = device
	}
	if r := findRelay(ev.Data); r != nil {
		m.relay = parseRelayData(r)
		if !m.relay.peerJID.IsEmpty() {
			m.peerLID = m.relay.peerJID.String()
		}
	}
	e.applyVoipSettingsCodec(m, ev.Data, ev.CallID)
	e.mu.Unlock()
	if isVideo {
		e.c.log.Info().Str("call_id", ev.CallID).Msg("inbound call advertises video")
	}

	// Preaccept eagerly: it is a preparation step, done independently of the later
	// Answer/Reject decision. It keeps the offer alive and joins the relay election while
	// the integrator decides — even a call the user goes on to decline has usually already
	// been preaccepted.
	if err := e.sendPreaccept(ev.CallID, ev.From, ev.CallCreator, isVideo); err != nil {
		e.c.log.Warn().Err(err).Str("call_id", ev.CallID).Msg("preaccept failed")
	}

	if fn := e.c.incomingCallHandler(); fn != nil {
		fn(call)
	}
}

func (e *engine) onGroupOffer(ev *events.CallOffer, update groupCallUpdate) {
	// Source of truth: https://github.com/purpshell/meowcaller/blob/33854919e64bdd4b053054ac9764d8fc63027b57/datasheets/voip-group-invite-accept.md#L28-L40
	peer := ev.CallCreator
	if peer.IsEmpty() {
		peer = ev.From
	}
	call := &Call{eng: e, id: ev.CallID, peer: peer, phase: CallPhaseRinging}
	isVideo := signaling.OfferHasVideo(ev.Data)
	e.mu.Lock()
	m := e.entry(ev.CallID)
	m.call = call
	m.selfLID = e.c.wa.Store.GetLID().String()
	m.peerLID = peer.String()
	m.creator = ev.CallCreator
	if m.creator.IsEmpty() {
		m.creator = peer
	}
	m.from = types.NewJID(ev.CallID, "call")
	m.direction = CallDirectionIncoming
	m.group = true
	m.localVideo = isVideo
	m.remoteVideo = isVideo
	creator := m.creator
	e.mu.Unlock()
	e.applyGroupUpdate(update)

	preaccept, err := signaling.BuildActiveGroupPreaccept(
		ev.CallID,
		creator,
		e.nextCallNodeID(),
		isVideo,
	)
	if err != nil {
		e.c.log.Warn().Err(err).Str("call_id", ev.CallID).Msg("build group preaccept failed")
		return
	}
	if err = e.transmitCallNode(context.Background(), preaccept); err != nil {
		e.c.log.Warn().Err(err).Str("call_id", ev.CallID).Msg("send group preaccept failed")
		return
	}
	e.c.log.Info().Str("call_id", ev.CallID).Bool("video", isVideo).Msg("active group invite preaccepted")
	if fn := e.c.incomingCallHandler(); fn != nil {
		fn(call)
	}
}

// sendPreaccept sends the <preaccept> for an inbound call — a preparation step done
// eagerly when the offer arrives (see onOffer), independent of the later Answer/Reject
// decision. Video calls also advertise the H.264 decoder before the final accept.
func (e *engine) sendPreaccept(callID string, to, creator types.JID, video bool) error {
	pre := signaling.BuildPreaccept(
		callID,
		to,
		creator,
		e.c.wa.DangerousInternals().GenerateRequestID(),
		[]string{"16000"},
		video,
	)
	if err := e.c.wa.DangerousInternals().SendNode(context.Background(), pre); err != nil {
		return fmt.Errorf("send preaccept: %w", err)
	}
	e.c.log.Info().Str("call_id", callID).Msg("preaccepted (preparation; awaiting Answer/Reject)")
	return nil
}

// answer accepts an inbound call: it marks the call to accept (the actual <accept> is
// deferred until the caller's <mute_v2>, which onCallRaw fires) and brings media up. The
// <preaccept> was already sent eagerly when the offer arrived, so Answer only commits to
// the call. Media comes up once callKey+relay are both known.
func (e *engine) answer(c *Call) error {
	m := e.lookup(c.id)
	if m == nil {
		return fmt.Errorf("meowcaller: unknown call %s", c.id)
	}
	if m.group {
		// Source of truth: https://github.com/purpshell/meowcaller/blob/676ebee3eca513b5348fab36cae5c560cc791238/datasheets/voip-group-invite-accept.md#L26-L45
		accept, err := signaling.BuildActiveGroupAccept(c.id, m.creator, e.nextCallNodeID())
		if err != nil {
			return err
		}
		if err = e.transmitCallNode(context.Background(), accept); err != nil {
			return fmt.Errorf("meowcaller: send group accept: %w", err)
		}
		c.setPhase(CallPhaseConnecting)
		e.maybeStartMedia(c.id)
		return nil
	}
	e.mu.Lock()
	m.acceptPending = true
	// ATLAS: ¿YA PASO EL PRIMER <mute_v2>?
	yaPaso, to, creator := m.muteV2Visto, m.muteV2From, m.muteV2Creator
	e.mu.Unlock()

	c.setPhase(CallPhaseConnecting)
	e.maybeStartMedia(c.id)

	// CONTESTAR UNA LLAMADA QUE SE DEJO SONAR.
	//
	// En el camino de siempre `Answer()` llega antes que el primer <mute_v2>
	// -- el integrador decide al recibir la oferta -- y el accept lo manda ese
	// stanza al llegar. Pero si la llamada se dejo SONAR a proposito (modo
	// personal) y el dueno pide cogerla despues, el <mute_v2> ya paso hace
	// rato y no va a volver: sin esto el accept no salia nunca y la llamada se
	// quedaba "contestada" sin conectar. Si ya paso, se manda ahora, con el
	// `from`/`call-creator` que trajo ese stanza (los mismos que habria usado).
	//
	// Sin guardia de fase, a proposito: una llamada que suena ya esta en
	// Connecting -- el medio arranca con la oferta, sin `Answer()` (ver
	// `maybeStartMedia`) --, asi que "solo si Ringing" rechazaria justo la
	// buena. `sendAccept` es de una sola vez (`acceptPending`), y si el
	// <mute_v2> entrara a la vez por `onCallRaw`, el segundo no manda nada.
	if yaPaso {
		e.c.log.Info().Str("call_id", c.id).
			Msg("ATLAS: Answer despues del primer mute_v2; se manda el accept ya")
		if err := e.aceptar(c.id, to, creator); err != nil {
			// Y SI NO SALIO, SE DICE Y SE DESARMA. Si `Answer()`
			// devolviera nil sin <accept>, el integrador daria la llamada por
			// cogida: Atlas "en la llamada", muda, y el telefono del dueno ya sin sonar para el. Se desarma
			// porque quien pidio contestar se entera de que fallo y decide; si
			// quedara armado, el siguiente <mute_v2> del que llama (un cambio de
			// micro) la aceptaria a sus espaldas cuando ya la devolvio a sonar.
			// Reintentar es volver a llamar a `Answer()`.
			e.mu.Lock()
			m.acceptPending = false
			e.mu.Unlock()
			return err
		}
	}
	return nil
}

// aceptar manda el <accept> diferido por el gancho `aceptarYa`, o por
// `sendAccept` si el engine se armo sin el (los de algunos tests). Devuelve si
// el <accept> no salio.
func (e *engine) aceptar(callID string, to, creator types.JID) error {
	if fn := e.aceptarYa; fn != nil {
		return fn(callID, to, creator)
	}
	return e.sendAccept(callID, to, creator)
}

// sendAccept sends the deferred callee <accept> (once), in the WA-Web format (metadata +
// single rate — the peer keeps the call alive with this; capability+both-rates fails).
//
// ATLAS: DEVUELVE SI EL <accept> NO SALIO. Sin eso, el que contesta tarde
// (`answer`, con el <mute_v2> ya pasado) daria la llamada por cogida sin que lo
// estuviera. Si
// el envio falla, `acceptPending` vuelve a quedar armado para poder reintentar.
// La llamada que ya no existe tambien es un error: no hay nada que aceptar. El
// <transport> de despues sigue fallando solo en el log, como hasta ahora.
func (e *engine) sendAccept(callID string, to, creator types.JID) error {
	e.mu.Lock()
	m := e.calls[callID]
	if m == nil {
		e.mu.Unlock()
		return fmt.Errorf("meowcaller: unknown call %s", callID)
	}
	if !m.acceptPending {
		e.mu.Unlock()
		return nil
	}
	isVideo := m.localVideo || m.remoteVideo
	m.acceptPending = false
	e.mu.Unlock()

	accept := signaling.BuildAccept(&signaling.AcceptParams{
		CallID: callID, To: to, CallCreator: creator,
		AudioRates: []string{"16000"},
		Metadata:   waBinary.Attrs{"peer_abtest_bucket_id_list": "125208,94276"},
		Video:      isVideo,
	})
	accept.Attrs["id"] = e.c.wa.DangerousInternals().GenerateRequestID()
	if err := e.c.wa.DangerousInternals().SendNode(context.Background(), accept); err != nil {
		e.c.log.Error().Err(err).Str("call_id", callID).Msg("send accept failed")
		e.mu.Lock()
		if e.calls[callID] == m {
			m.acceptPending = true
		}
		e.mu.Unlock()
		return fmt.Errorf("meowcaller: send accept: %w", err)
	}
	e.c.log.Info().Str("call_id", callID).Bool("video", isVideo).Msg("accepted (after mute_v2)")

	// ATLAS: Y EL <transport> DE VUELTA, QUE ES LO QUE FALTABA.
	//
	// Medido en una entrante real: el relay SI puentea la voz del
	// otro, llegan sus dos primeras tramas (seq 1 y 2, SSRC correcto, las dos
	// se descodifican bien)... y no llega ni una mas en 56 s, mientras el STUN
	// del keepalive sigue vivo (28 paquetes a los 8 s). Eso es exactamente lo
	// que hace un cliente al que no le contestan su <transport>: manda su
	// `transport-message-type="1"`, lo repite cada 2 s, y deja de mandar medio.
	//
	// `signaling.BuildTransport` YA ESTABA ESCRITO aqui, con su caso especial
	// del tipo 9 (omite `net protocol`), y NO LO LLAMABA NADIE -- solo su test.
	// Mismo agujero que ya mordio a este proyecto con el motor viejo: la pieza
	// hecha y el cable sin poner.
	//
	// En una saliente le toca a Atlas la otra mitad -- votar el
	// relay, contestar el tipo 1 del otro con este mismo tipo 9 y mandar su
	// propio tipo 1 y su <mute_v2> --; lo hacen `votarComoLlamante`,
	// `responderTransportDelOtro` y `senalarTrasElAccept`.
	transporte := transportTipo9(callID, to, creator)
	transporte.Attrs["id"] = e.c.wa.DangerousInternals().GenerateRequestID()
	if err := e.c.wa.DangerousInternals().SendNode(context.Background(), transporte); err != nil {
		e.c.log.Warn().Err(err).Str("call_id", callID).Msg("ATLAS: no se pudo mandar el <transport> tipo 9")
		return nil
	}
	e.c.log.Info().Str("call_id", callID).Msg("ATLAS: <transport transport-message-type=9> enviado al que llama")
	return nil
}

// transportTipo9 es el <transport transport-message-type=9><net medium=2/>
// con el que se contesta el tipo 1 del otro extremo. Lo usan la entrante
// (`sendAccept`) y la saliente (`responderTransportDelOtro`).
func transportTipo9(callID string, to, creator types.JID) waBinary.Node {
	tipo9 := "9"
	return signaling.BuildTransport(&signaling.TransportParams{
		CallID: callID, To: to, CallCreator: creator,
		TransportMessageType: &tipo9,
	})
}

// reject declines an inbound call.
func (e *engine) reject(c *Call) error {
	m := e.lookup(c.id)
	to, creator := c.peer, c.peer
	if m != nil {
		to, creator = m.from, m.creator
	}
	rej := signaling.BuildReject(c.id, to, creator)
	rej.Attrs["id"] = e.nextCallNodeID()
	e.finishCall(c.id, "rejected")
	if err := e.transmitCallNode(context.Background(), rej); err != nil {
		return fmt.Errorf("send reject: %w", err)
	}
	return nil
}

// hangup ends a call (either direction) and tears down its media.
func (e *engine) hangup(c *Call) error {
	m := e.lookup(c.id)
	to, creator := c.peer, c.peer
	if m != nil {
		to, creator = m.from, m.creator
	}
	term := signaling.BuildTerminate(&signaling.TerminateParams{CallID: c.id, To: to, CallCreator: creator})
	term.Attrs["id"] = e.nextCallNodeID()
	e.finishCall(c.id, "hangup")
	if err := e.transmitCallNode(context.Background(), term); err != nil {
		return fmt.Errorf("send terminate: %w", err)
	}
	return nil
}

// onRelay records relay data from a relaylatency/transport/ack stanza and starts media
// once both the callKey and the relay endpoint are known.
func (e *engine) onRelay(callID string, data *waBinary.Node) {
	r := findRelay(data)
	if r == nil {
		return
	}
	rd := parseRelayData(r)
	var rekeyPeer func(string) error
	var peerLID string
	e.mu.Lock()
	m := e.calls[callID]
	if m == nil {
		e.mu.Unlock()
		return
	}
	// ATLAS: ¿EL RELAY DEL DATO NUEVO ES EL MISMO EN EL QUE ESTAMOS?
	//
	// `m.relay` se actualiza aqui, pero `maybeStartMedia` no hace nada si el
	// medio ya arranco: o sea que el endpoint se guarda y **el medio no se
	// mueve**. Si el que llama elige otro relay a mitad de la eleccion y nos lo
	// dice por aqui, nosotros nos quedamos escuchando en el viejo -- que es
	// justo el sintoma medido (6 paquetes al principio y luego nada).
	//
	// Esto solo MIDE. Si sale que el relay cambia, hay que mover el medio.
	{
		nuevos := make([]string, 0, len(rd.endpoints))
		for i := range rd.endpoints {
			nuevos = append(nuevos, fmt.Sprintf("%s(fna=%t)", rd.endpoints[i].relayName, rd.endpoints[i].isFNA))
		}
		anteriores := make([]string, 0)
		if m.relay != nil {
			for i := range m.relay.endpoints {
				anteriores = append(anteriores, m.relay.endpoints[i].relayName)
			}
		}
		e.c.log.Info().
			Str("call_id", callID).
			Strs("relays_nuevos", nuevos).
			Strs("relays_anteriores", anteriores).
			Str("elegido_para_entrante", nombreDelElegido(rd, m.direction == CallDirectionIncoming)).
			Msg("ATLAS: dato de relay recibido a mitad de llamada")
	}
	m.relay = rd
	if !rd.peerJID.IsEmpty() {
		peerLID = rd.peerJID.String()
		if peerLID != m.peerLID {
			m.peerLID = peerLID
			rekeyPeer = m.rekeyPeer
		}
	}
	e.mu.Unlock()
	if rekeyPeer != nil {
		if err := rekeyPeer(peerLID); err != nil {
			e.c.log.Warn().Err(err).Str("call_id", callID).Str("peer_lid", peerLID).
				Msg("failed to rekey media to relay-elected peer")
		} else {
			e.c.log.Info().Str("call_id", callID).Str("peer_lid", peerLID).
				Msg("rekeyed media to relay-elected peer")
		}
	}
	e.maybeStartMedia(callID)
}

// onRelayLatency answers the peer's relaylatency probes. It does NOT send the accept —
// for an inbound call that is deferred until <mute_v2>.
//
// ATLAS: en una saliente, las sondas del que recibe primero se APUNTAN (son las que deciden en que relay se monta el
// medio, ver `relayParaElMedio`) y se contestan con el mismo voto que la
// entrante; si el relay aun no esta decidido se guardan y las contesta
// `votarComoLlamante` en cuanto lo este. La entrante sigue exactamente igual.
func (e *engine) onRelayLatency(ev *events.CallRelayLatency) {
	m := e.lookup(ev.CallID)
	if m == nil {
		return
	}
	probes := sondasDe(ev.Data)
	if probes == nil {
		return
	}
	e.mu.Lock()
	direction, group := m.direction, m.group
	if direction == CallDirectionIncoming {
		nuestro := m.relayDelMedio
		e.mu.Unlock()
		// El que RECIBE no lleva <destination> (sin aparatos).
		e.contestarSondas(ev.CallID, ev.From, ev.CallCreator, probes, nuestro, nil)
		return
	}
	if direction != CallDirectionOutgoing || group {
		e.mu.Unlock()
		return
	}
	// SALIENTE.
	if m.sondasDelOtro == nil {
		m.sondasDelOtro = map[string]uint32{}
	}
	for _, p := range probes {
		if p.medida {
			m.sondasDelOtro[p.relayName] = p.latency
		}
	}
	decidido := m.started
	nuestro := m.relayDelMedio
	aparatos := m.aparatosDeLaOferta
	if decidido {
		// Se apunta CON e.mu que este relay ya tiene respuesta: si
		// `votarComoLlamante` aun no ha mandado las propias, ya no lo repite.
		apuntarVotados(m, probes)
	} else {
		m.sondasSinContestar = append(m.sondasSinContestar, sondaPendiente{
			to: ev.From, creator: ev.CallCreator, probes: probes,
		})
		// La primera sonda abre una ventana CORTA para que lleguen las demas:
		// el telefono manda las suyas seguidas, una por relay (las tres
		// en el mismo segundo).
		if !m.sondasCerradas && m.esperaDeSondas == nil {
			callID := ev.CallID
			m.esperaDeSondas = time.AfterFunc(ventanaDeSondas, func() {
				e.cerrarEsperaDeSondas(callID, "sondas del otro")
			})
		}
	}
	e.mu.Unlock()
	for _, p := range probes {
		linea := e.c.log.Info().
			Str("call_id", ev.CallID).
			Str("relay_name", p.relayName).
			Bool("con_latency", p.medida)
		if p.medida {
			linea = linea.Int("latencia_del_otro_ms", int(p.latency))
		}
		linea.Msg("ATLAS: (saliente) sonda de relaylatency del que recibe")
	}
	if decidido {
		e.contestarSondas(ev.CallID, ev.From, ev.CallCreator, probes, nuestro, aparatos)
	}
}

// apuntarVotados marca en `votadosAlOtro` los relays de estas sondas. Con e.mu.
func apuntarVotados(m *engineCall, probes []rlProbe) {
	if m.votadosAlOtro == nil {
		m.votadosAlOtro = map[string]bool{}
	}
	for _, p := range probes {
		m.votadosAlOtro[p.relayName] = true
	}
}

// sondaPendiente es una <relaylatency> del otro que llego en una saliente
// antes de que el relay del medio estuviera decidido.
type sondaPendiente struct {
	to, creator types.JID
	probes      []rlProbe
}

// sondasDe saca los <te> de un <relaylatency>. nil si no hay <relaylatency>.
func sondasDe(data *waBinary.Node) []rlProbe {
	rl := findChild(data, "relaylatency")
	if rl == nil {
		return nil
	}
	probes := []rlProbe{}
	for i := range rl.GetChildren() {
		te := &rl.GetChildren()[i]
		if te.Tag != "te" {
			continue
		}
		ag := te.AttrGetter()
		// Ojo: un telefono real mando un <te> con `xlatency` en vez de
		// `latency` (mia3c01, que no venia en el <ack>). Esa no es una medida
		// con la que decidir: `medida` solo con `latency`. El valor de
		// `latency` se lee como siempre (0 si falta); por eso `contestarSondas`
		// no hace eco de una sonda sin `medida` (seria declarar 0 ms).
		probes = append(probes, rlProbe{
			latency:   decodeLatency(ag.OptionalString("latency")),
			relayName: ag.OptionalString("relay_name"),
			addr:      nodeBytes(te),
			medida:    ag.OptionalString("latency") != "",
		})
	}
	return probes
}

// contestarSondas contesta una a una las sondas de relaylatency del otro
// extremo. Lo usan la entrante (en el acto) y la saliente (en cuanto hay relay
// decidido). `nuestro` es el relay donde se monta el medio ("" si todavia no
// hay ninguno: entonces se devuelve su propia latencia, como siempre).
// `aparatos` va al <destination>: nil en la entrante (el que recibe no lo
// lleva), los de la oferta en la saliente.
func (e *engine) contestarSondas(callID string, to, creator types.JID, probes []rlProbe, nuestro string, aparatos []types.JID) {
	// ATLAS: VOTAR POR EL RELAY DONDE YA ESTAMOS MONTADOS.
	//
	// Esta es la mitad de la eleccion de relay que le toca a quien contesta, y
	// hasta ahora devolvia `p.latency` -- **la latencia que midio el que
	// llama**, no una nuestra. Con eso la eleccion se hace solo con sus
	// numeros, y el gana un relay que a nosotros no nos sirve.
	//
	// Medido en una entrante real: el telefono sondea tres
	// (fctg2c01 11 ms · bog2c01 42 ms · mia3c02 49 ms), nuestro medio esta
	// montado en bog2c01 porque es el FNA del offer, y la eleccion se va a
	// fctg2c01. Llegan 5 paquetes por el FNA mientras se decide y despues,
	// silencio: el otro manda su voz a un relay donde no estamos.
	//
	// El medio no se puede mover a mitad de llamada sin cirugia (`onRelay`
	// guarda el relay nuevo pero `maybeStartMedia` ya no hace nada). Asi que en
	// vez de perseguir la eleccion, se INFLUYE en ella: se declara barato el
	// relay en el que el medio ya vive y caros los demas. No es mentir mucho --
	// para Atlas ese ES el mejor relay, porque es el unico donde escucha.
	//
	// Sale por `transmitCallNode`, que en produccion
	// es el mismo `SendNode` de whatsmeow con el mismo tipo de id; asi los
	// tests ven lo que se manda.
	for _, p := range probes {
		// UNA SONDA SIN `latency` NO SE DEVUELVE COMO SI MIDIERA 0 ms
		// Un telefono real mando un <te> con
		// `xlatency` (mia3c01); `sondasDe` lo deja con latency=0 y el eco de
		// siempre lo devolvia como `latency` 0 ms -- el mejor voto posible, para
		// un relay en el que Atlas no esta. Sin relay propio no hay nada que
		// decir de el, asi que no se contesta; con relay propio se contesta con
		// el voto (250, nunca es el nuestro: no vino en el <ack>).
		if !p.medida && nuestro == "" {
			e.c.log.Info().
				Str("call_id", callID).
				Str("relay_name", p.relayName).
				Msg("ATLAS: sonda de relaylatency sin `latency` (xlatency): sin relay propio no se le devuelve un 0")
			continue
		}
		latencia := votoPorElRelay(p.relayName, nuestro, p.latency)
		if err := e.mandarRelayLatency(callID, to, creator, latencia, p.relayName, p.addr, aparatos); err != nil {
			e.c.log.Error().Err(err).Str("call_id", callID).Msg("send relaylatency failed")
			return
		}
		// ATLAS: sin esto no habia forma de saber si contestabamos las sondas.
		// Ojo con el valor: mientras no hay relay propio se ECHA DE VUELTA la
		// latencia que midio el otro (`p.latency`), no una medida nuestra.
		e.c.log.Info().
			Str("call_id", callID).
			Str("relay_name", p.relayName).
			Int("latencia_del_que_llama_ms", int(p.latency)).
			Int("latencia_que_declaramos_ms", int(latencia)).
			Bool("es_el_nuestro", p.relayName == nuestro).
			Msg("ATLAS: respondida una sonda de relaylatency")
	}
}

// votoPorElRelay es la latencia que Atlas declara para un relay: 5 ms el
// suyo, 250 los demas. Sin relay propio todavia, la que trajo la sonda.
func votoPorElRelay(relayName, nuestro string, propia uint32) uint32 {
	if nuestro == "" {
		return propia
	}
	if relayName == nuestro {
		return 5
	}
	return 250
}

// mandarRelayLatency manda una <relaylatency> con un solo <te>. Con `aparatos`
// lleva <destination> (la del que llama, segun `RelayLatencyParams.Devices`);
// sin ellos, no (la del que recibe, como siempre ha ido en la entrante).
func (e *engine) mandarRelayLatency(callID string, to, creator types.JID, latencia uint32, relayName string, addr []byte, aparatos []types.JID) error {
	resp := signaling.BuildRelayLatency(&signaling.RelayLatencyParams{
		CallID:       callID,
		To:           to,
		CallCreator:  creator,
		LatencyMs:    latencia,
		RelayName:    relayName,
		AddressBytes: addr,
		Devices:      aparatos,
	})
	resp.Attrs["id"] = e.nextCallNodeID()
	return e.transmitCallNode(context.Background(), resp)
}

// ventanaDeSondas es lo que se espera, tras la primera <relaylatency> del otro
// en una saliente, a que lleguen las demas antes de decidir el relay. Las
// manda seguidas (medido: las tres en el mismo segundo).
var ventanaDeSondas = 300 * time.Millisecond

// plazoSinSondas es el respaldo de una saliente cuyo otro extremo no sondea:
// contado desde su <preaccept> (que es cuando un telefono las manda), pasado
// este plazo se decide el relay con el criterio de siempre. El <accept> del
// otro tambien lo cierra, en el acto.
var plazoSinSondas = 3 * time.Second

// cerrarEsperaDeSondas deja de esperar sondas en una saliente y arranca el
// medio con lo que haya. Es de una sola vez; `motivo` va al registro.
func (e *engine) cerrarEsperaDeSondas(callID, motivo string) {
	e.mu.Lock()
	m := e.calls[callID]
	if m == nil || m.sondasCerradas || m.group || m.direction != CallDirectionOutgoing {
		e.mu.Unlock()
		return
	}
	m.sondasCerradas = true
	pararRelojesDeSondas(m)
	sondas := make([]string, 0, len(m.sondasDelOtro))
	for nombre, ms := range m.sondasDelOtro {
		sondas = append(sondas, fmt.Sprintf("%s=%dms", nombre, ms))
	}
	// Los te2 del <ack>, enteros (en motor.log el <ack> sale truncado): con
	// que token y que auth_token_id viene cada relay.
	var delAck []string
	if m.relay != nil {
		for _, ep := range m.relay.endpoints {
			delAck = append(delAck, fmt.Sprintf("%s(token=%d,auth=%d,fna=%t)", ep.relayName, ep.tokenID, ep.authTokenID, ep.isFNA))
		}
	}
	e.mu.Unlock()
	e.c.log.Info().
		Str("call_id", callID).
		Str("motivo", motivo).
		Strs("sondas_del_otro", sondas).
		Strs("relays_del_ack", delAck).
		Msg("ATLAS: (saliente) se decide el relay del medio")
	e.maybeStartMedia(callID)
}

// pararRelojesDeSondas para los dos relojes de la espera. Con e.mu cogido.
func pararRelojesDeSondas(m *engineCall) {
	if m.esperaDeSondas != nil {
		m.esperaDeSondas.Stop()
		m.esperaDeSondas = nil
	}
	if m.plazoDeSondas != nil {
		m.plazoDeSondas.Stop()
		m.plazoDeSondas = nil
	}
}

// votarComoLlamante hace la parte de la eleccion de relay que le toca al que
// llama, en cuanto el medio de una saliente tiene relay: contesta las sondas
// del otro que esperaban (`pendientes`) y, una sola vez, manda las suyas para
// cada relay del <ack> que el otro no sondeo -- como un telefono real, que
// siendo el llamante mando las suyas sin que nadie se las pidiera. Asi el otro
// sabe SIEMPRE donde esta Atlas, tambien si el relay salio del respaldo.
//
// Las sondas de `pendientes` ya estan apuntadas en `votadosAlOtro` (lo hace
// `maybeStartMedia` con e.mu, a la vez que da el relay por decidido), y los
// relays de las propias se reservan aqui, tambien con e.mu, ANTES de mandar:
// una sonda que llegue mientras tanto no saca una segunda <relaylatency> por
// el mismo relay. Al acabar se cierra `votoEnCurso` y, si el <accept> llego
// mientras se votaba, sale ahora lo de `senalarTrasElAccept`: nunca antes que
// el voto.
func (e *engine) votarComoLlamante(callID string, pendientes []sondaPendiente) {
	defer e.cerrarVoto(callID)
	e.mu.Lock()
	m := e.calls[callID]
	if m == nil {
		e.mu.Unlock()
		return
	}
	nuestro, to, creator, aparatos := m.relayDelMedio, m.from, m.creator, m.aparatosDeLaOferta
	var propias []relayParaVotar
	if !m.votoPropioEnviado {
		m.votoPropioEnviado = true
		if m.votadosAlOtro == nil {
			m.votadosAlOtro = map[string]bool{}
		}
		for _, r := range relaysParaVotar(m.relay) {
			if m.votadosAlOtro[r.nombre] {
				continue
			}
			m.votadosAlOtro[r.nombre] = true
			propias = append(propias, r)
		}
	}
	e.mu.Unlock()

	for _, p := range pendientes {
		e.contestarSondas(callID, p.to, p.creator, p.probes, nuestro, aparatos)
	}
	e.mandarRondaPropia(callID, to, creator, nuestro, aparatos, propias, "ATLAS: (saliente) <relaylatency> propia enviada")
}

// relayParaVotar es lo que hace falta de un relay del <ack> para mandar una
// <relaylatency> propia por el: su nombre y los 6 bytes de su te2.
type relayParaVotar struct {
	nombre string
	te     []byte
}

// relaysParaVotar copia, en el orden del <ack>, los relays por los que se
// puede mandar una <relaylatency> propia (los que traen sus 6 bytes). Con e.mu.
func relaysParaVotar(rd *relayData) []relayParaVotar {
	if rd == nil {
		return nil
	}
	out := make([]relayParaVotar, 0, len(rd.endpoints))
	for i := range rd.endpoints {
		if ep := &rd.endpoints[i]; len(ep.te) == 6 {
			out = append(out, relayParaVotar{nombre: ep.relayName, te: append([]byte(nil), ep.te...)})
		}
	}
	return out
}

// mandarRondaPropia manda una <relaylatency> propia por relay, con el voto de
// siempre (5 ms el nuestro, 250 los demas) y el <destination> del llamante.
func (e *engine) mandarRondaPropia(callID string, to, creator types.JID, nuestro string, aparatos []types.JID, relays []relayParaVotar, mensaje string) {
	for _, r := range relays {
		latencia := votoPorElRelay(r.nombre, nuestro, 250)
		if err := e.mandarRelayLatency(callID, to, creator, latencia, r.nombre, r.te, aparatos); err != nil {
			e.c.log.Warn().Err(err).Str("call_id", callID).Msg("ATLAS: (saliente) no se pudo mandar nuestra <relaylatency>")
			return
		}
		e.c.log.Info().
			Str("call_id", callID).
			Str("relay_name", r.nombre).
			Int("latencia_que_declaramos_ms", int(latencia)).
			Bool("es_el_nuestro", r.nombre == nuestro).
			Int("aparatos_en_destination", len(aparatos)).
			Msg(mensaje)
	}
}

// cerrarVoto da por terminado el voto del llamante y, si el <accept> llego
// mientras se votaba, manda ahora lo que toca tras el accept.
func (e *engine) cerrarVoto(callID string) {
	e.mu.Lock()
	m := e.calls[callID]
	pendiente := false
	if m != nil {
		m.votoEnCurso = false
		pendiente, m.senalarPendiente = m.senalarPendiente, false
	}
	e.mu.Unlock()
	if pendiente {
		e.senalarTrasElAccept(callID)
	}
}

// senalarTrasElAccept manda, una sola vez cada uno y tras el <accept> del otro
// en una saliente, lo que un telefono de verdad manda siendo el que llama (en
// una entrante real el llamante mando
// `<transport transport-message-type=1 p2p-cand-round=1><net medium=2
// protocol=0/></transport>` y despues `<mute_v2 mute-state=0>`).
//
// Detras, una sola vez, la SEGUNDA RONDA de <relaylatency> del llamante: una
// por cada relay del <ack>, con el voto de siempre (5 ms el del medio, 250 los
// demas). Un telefono real, siendo el llamante, sondeo dos veces -- al
// sonar y otra vez justo despues del accept --, y la que coincidio con el
// audio fue la segunda. Sin ella, el otro no oye del llamante, despues de
// aceptar, en que relay esta.
//
// Si el voto de antes del accept aun esta saliendo (`votoEnCurso`), no se
// manda nada todavia: lo manda `cerrarVoto` en cuanto acabe, para que el orden
// sea siempre voto -> transport -> mute_v2 -> segunda ronda.
func (e *engine) senalarTrasElAccept(callID string) {
	e.mu.Lock()
	m := e.calls[callID]
	if m == nil || m.group || m.direction != CallDirectionOutgoing {
		e.mu.Unlock()
		return
	}
	if m.votoEnCurso {
		m.senalarPendiente = true
		e.mu.Unlock()
		e.c.log.Debug().Str("call_id", callID).
			Msg("ATLAS: (saliente) el <transport> espera a que salga el voto de relay")
		return
	}
	to, creator := m.from, m.creator
	transporte, mute := !m.transportEnviado, !m.muteV2Enviado
	m.transportEnviado, m.muteV2Enviado = true, true
	nuestro, aparatos := m.relayDelMedio, m.aparatosDeLaOferta
	var ronda []relayParaVotar
	if !m.rondaTrasElAccept && nuestro != "" {
		m.rondaTrasElAccept = true
		ronda = relaysParaVotar(m.relay)
	}
	e.mu.Unlock()
	defer e.mandarRondaPropia(callID, to, creator, nuestro, aparatos, ronda,
		"ATLAS: (saliente) <relaylatency> propia enviada tras el accept")

	if transporte {
		uno, ronda := "1", "1"
		nodo := signaling.BuildTransport(&signaling.TransportParams{
			CallID: callID, To: to, CallCreator: creator,
			TransportMessageType: &uno, P2PCandRound: &ronda,
		})
		nodo.Attrs["id"] = e.nextCallNodeID()
		if err := e.transmitCallNode(context.Background(), nodo); err != nil {
			e.c.log.Warn().Err(err).Str("call_id", callID).Msg("ATLAS: (saliente) no se pudo mandar el <transport> tipo 1")
		} else {
			e.c.log.Info().Str("call_id", callID).Msg("ATLAS: (saliente) <transport transport-message-type=1> enviado al que recibe")
		}
	}
	if mute {
		nodo := signaling.BuildMuteV2(callID, to, creator, "0")
		nodo.Attrs["id"] = e.nextCallNodeID()
		if err := e.transmitCallNode(context.Background(), nodo); err != nil {
			e.c.log.Warn().Err(err).Str("call_id", callID).Msg("ATLAS: (saliente) no se pudo mandar el <mute_v2>")
		} else {
			e.c.log.Info().Str("call_id", callID).Msg("ATLAS: (saliente) <mute_v2 mute-state=0> enviado al que recibe")
		}
	}
}

// responderTransportDelOtro contesta, una sola vez, el <transport> tipo 1 del
// que recibe una saliente con el tipo 9: es lo mismo que hace la entrante tras
// su accept, y un cliente al que no se lo contestan lo repite cada 2 s y corta
// el medio (LEEME-ATLAS.md, arreglo 1). Devuelve si lo mando.
func (e *engine) responderTransportDelOtro(callID string, desde types.JID) bool {
	e.mu.Lock()
	m := e.calls[callID]
	if m == nil || m.group || m.direction != CallDirectionOutgoing || m.transportRespondido {
		e.mu.Unlock()
		return false
	}
	m.transportRespondido = true
	to, creator := m.from, m.creator
	e.mu.Unlock()
	if !desde.IsEmpty() {
		to = desde
	}
	nodo := transportTipo9(callID, to, creator)
	nodo.Attrs["id"] = e.nextCallNodeID()
	if err := e.transmitCallNode(context.Background(), nodo); err != nil {
		e.c.log.Warn().Err(err).Str("call_id", callID).Msg("ATLAS: (saliente) no se pudo contestar el <transport> con el tipo 9")
		e.mu.Lock()
		if e.calls[callID] == m {
			m.transportRespondido = false
		}
		e.mu.Unlock()
		return false
	}
	e.c.log.Info().Str("call_id", callID).Msg("ATLAS: (saliente) <transport transport-message-type=9> enviado al que recibe")
	return true
}

// onPreAccept records that the peer's device received and started preparing an outgoing call.
func (e *engine) onPreAccept(ev *events.CallPreAccept) {
	m := e.lookup(ev.CallID)
	if m == nil || m.direction != CallDirectionOutgoing {
		return
	}
	if m.call != nil && m.call.State() == CallPhaseCalling {
		m.call.setPhase(CallPhaseRinging)
	}
	e.mu.Lock()
	if current := e.calls[ev.CallID]; current != nil {
		if device, ok := inviteDeviceCapability(ev.From, ev.Data); ok {
			current.invitePeerDevice = device
		}
		// ATLAS: tras su <preaccept> el telefono manda sus sondas
		// (medido: en el mismo segundo). Si no llegan en `plazoSinSondas`, el
		// relay se decide con el criterio de siempre.
		if !current.group && !current.sondasCerradas && current.plazoDeSondas == nil {
			callID := ev.CallID
			current.plazoDeSondas = time.AfterFunc(plazoSinSondas, func() {
				e.cerrarEsperaDeSondas(callID, "plazo sin sondas tras el preaccept")
			})
		}
	}
	e.mu.Unlock()
	e.c.log.Info().
		Str("call_id", ev.CallID).
		Str("from", ev.From.String()).
		Str("platform", ev.RemotePlatform).
		Msg("peer preaccepted outgoing call")
	e.c.diag.Emit("meta", map[string]any{
		"event": "peer_preaccept", "call_id": ev.CallID,
		"from": ev.From.String(), "platform": ev.RemotePlatform,
	})
}

// onAccept records that the peer answered an outgoing call. Media may already be running
// from relay allocation, but inbound RTP is still what marks the call ready/active.
func (e *engine) onAccept(ev *events.CallAccept) {
	m := e.lookup(ev.CallID)
	if m == nil || m.direction != CallDirectionOutgoing {
		return
	}
	if m.call != nil && m.call.State() == CallPhaseEnded {
		return
	}
	if m.group {
		// Source of truth: https://github.com/purpshell/meowcaller/blob/676ebee3eca513b5348fab36cae5c560cc791238/datasheets/voip-group-invite-accept.md#L26-L45
		if m.call != nil && m.call.State() < CallPhaseConnecting {
			m.call.setPhase(CallPhaseConnecting)
		}
		if m.call != nil {
			m.call.markPeerAccepted()
		}
		e.c.log.Info().Str("call_id", ev.CallID).Str("from", ev.From.String()).Msg("participant accepted group call")
		e.maybeStartMedia(ev.CallID)
		return
	}
	e.mu.Lock()
	var rekeyPeer func(string) error
	answeringPeer := ev.From.String()
	if current := e.calls[ev.CallID]; current != nil {
		if device, ok := inviteDeviceCapability(ev.From, ev.Data); ok {
			current.invitePeerDevice = device
		}
		e.applyVoipSettingsCodec(current, ev.Data, ev.CallID)
		if !ev.From.IsEmpty() {
			current.from = ev.From
			answeringPeer = preferQualifiedPeer(current.peerLID, ev.From)
		}
		if answeringPeer != "" && answeringPeer != current.peerLID {
			current.peerLID = answeringPeer
			rekeyPeer = current.rekeyPeer
		}
	}
	e.mu.Unlock()
	if rekeyPeer != nil {
		if err := rekeyPeer(answeringPeer); err != nil {
			e.c.log.Warn().Err(err).Str("call_id", ev.CallID).Str("peer_lid", answeringPeer).Msg("failed to rekey media to answering device")
		} else {
			e.c.log.Info().Str("call_id", ev.CallID).Str("peer_lid", answeringPeer).Msg("rekeyed media to answering device")
		}
	}
	if m.call != nil && m.call.State() < CallPhaseConnecting {
		m.call.setPhase(CallPhaseConnecting)
	}
	if m.call != nil {
		m.call.markPeerAccepted()
	}
	e.c.log.Info().
		Str("call_id", ev.CallID).
		Str("from", ev.From.String()).
		Str("platform", ev.RemotePlatform).
		Bool("video", m.localVideo || m.remoteVideo).
		Msg("peer accepted outgoing call")
	e.c.diag.Emit("meta", map[string]any{
		"event": "peer_accept", "call_id": ev.CallID,
		"from": ev.From.String(), "platform": ev.RemotePlatform, "video": m.localVideo || m.remoteVideo,
	})
	// ATLAS: con el <accept> ya no se esperan mas sondas -- el
	// medio arranca ahora con lo que haya (`cerrarEsperaDeSondas` llama a
	// `maybeStartMedia`, que es de una sola vez) --, y despues sale lo que el
	// llamante manda tras el accept. El desglose del relay se repite a +3 y +8 s
	// de ESTE momento: el de `runMedia` cae mientras suena.
	e.cerrarEsperaDeSondas(ev.CallID, "accept del otro")
	e.maybeStartMedia(ev.CallID)
	e.senalarTrasElAccept(ev.CallID)
	e.fotosDelRelayTrasElAccept(ev.CallID)
}

func inviteDeviceCapability(device types.JID, node *waBinary.Node) (groupCallDevice, bool) {
	// Source of truth: https://github.com/purpshell/meowcaller/blob/1ebd064663ac336ff3d1fc65d9baa974148fe73e/datasheets/voip-group-participant-invite.md#L36-L72
	if device.IsEmpty() {
		return groupCallDevice{}, false
	}
	capability := findChild(node, "capability")
	if capability == nil {
		return groupCallDevice{}, false
	}
	value, ok := capability.Content.([]byte)
	if !ok || len(value) == 0 {
		return groupCallDevice{}, false
	}
	version, err := strconv.ParseUint(capability.AttrGetter().String("ver"), 10, 32)
	if err != nil {
		return groupCallDevice{}, false
	}
	return groupCallDevice{
		JID: device, CapabilityVersion: uint32(version),
		Capability: append([]byte(nil), value...),
	}, true
}

func preferQualifiedPeer(current string, signaled types.JID) string {
	if signaled.IsEmpty() {
		return current
	}
	parsed, err := types.ParseJID(current)
	if err == nil &&
		parsed.User == signaled.User &&
		parsed.Server == signaled.Server &&
		parsed.Device != 0 &&
		signaled.Device == 0 {
		return current
	}
	return signaled.String()
}

// onReject tears down an outgoing call when the peer declines it.
func (e *engine) onReject(ev *events.CallReject) {
	m := e.lookup(ev.CallID)
	if m == nil {
		return
	}
	e.c.log.Info().
		Str("call_id", ev.CallID).
		Str("from", ev.From.String()).
		Msg("peer rejected call")
	e.c.diag.Emit("meta", map[string]any{
		"event": "peer_reject", "call_id": ev.CallID, "from": ev.From.String(),
	})
	e.finishCall(ev.CallID, "rejected")
}

// rlProbe is one relay candidate from a relaylatency probe.
type rlProbe struct {
	latency   uint32
	relayName string
	addr      []byte
	medida    bool // ATLAS: trae `latency` (y no `xlatency` ni nada): sirve para decidir
}

// applyVoipSettingsCodec finds the <voip_settings> blob under node (an inbound
// <offer> or an outbound call <ack>), parses it, and records the selected audio
// codec on the call. Absent or unparseable settings leave the call on MLow. The
// caller holds e.mu.
func (e *engine) applyVoipSettingsCodec(m *engineCall, node *waBinary.Node, callID string) {
	vsNode := findChild(node, "voip_settings")
	if vsNode == nil {
		return
	}
	content, _ := vsNode.Content.([]byte)
	vs, err := signaling.ParseVoipSettings(content, e.c.log)
	if err != nil {
		e.c.log.Debug().Err(err).Str("call_id", callID).Msg("voip_settings parse failed; keeping mlow")
		return
	}
	m.codec = selectAudioCodec(vs)
	e.c.log.Info().
		Str("call_id", callID).
		Str("codec", m.codec.String()).
		Bool("use_mlow_codec_v1", vs.UseMlowCodecV1).
		Msg("selected audio codec from voip_settings")
}

// onCallAck handles an <ack class="call"> node. For an outbound offer the relay
// allocation arrives here (whatsmeow otherwise drops the ack), which is what lets the
// caller bring up media. An error ack tears the call down.
func (e *engine) onCallAck(ack *waBinary.Node) {
	if errCode := ack.AttrGetter().String("error"); errCode != "" {
		callID := ""
		if en := findChild(ack, "error"); en != nil {
			callID = en.AttrGetter().String("call-id")
		}
		// ATLAS: UN VOTO RECHAZADO NO TUMBA LA LLAMADA.
		// Las <relaylatency> de Atlas como llamante llevan ahora <destination>
		// (`RelayLatencyParams.Devices`), y nadie ha visto todavia que el
		// servidor las acepte. Si devuelve un ack de error, se deja escrito
		// (es justo lo que hay que mirar en la primera saliente real) y la
		// llamada sigue: sin voto se queda como estaba, no peor.
		if ack.AttrGetter().OptionalString("type") == "relaylatency" {
			e.mu.Lock()
			m := e.calls[callID]
			saliente := m != nil && m.direction == CallDirectionOutgoing
			e.mu.Unlock()
			if saliente {
				e.c.log.Warn().Str("call_id", callID).Str("error_code", errCode).
					Msg("ATLAS: (saliente) el servidor rechazo una <relaylatency> nuestra; la llamada sigue")
				return
			}
		}
		e.c.log.Warn().Str("call_id", callID).Str("error_code", errCode).Msg("call rejected by server")
		e.finishCall(callID, "server:"+errCode)
		return
	}
	groupUpdate, isGroup, groupErr := signaling.ParseInitialGroupCallAck(ack)
	if groupErr != nil {
		e.c.log.Warn().Err(groupErr).Msg("parse initial group call ack failed")
		return
	}
	if isGroup {
		// Source of truth: https://github.com/purpshell/meowcaller/blob/7cb6045001dafd2514f53e85cd8c3e419c13adbe/datasheets/voip-initial-group-call.md#L27-L33
		e.applyGroupUpdate(groupCallUpdateFromSignaling(*groupUpdate))
		return
	}
	r := findRelay(ack)
	if r == nil {
		return
	}
	callID := r.AttrGetter().String("call-id")
	if callID == "" {
		return
	}
	e.c.log.Info().Str("call_id", callID).Msg("relay allocation arrived in call ack")
	e.mu.Lock()
	if m := e.calls[callID]; m != nil {
		e.applyVoipSettingsCodec(m, ack, callID)
	}
	e.mu.Unlock()
	e.onRelay(callID, ack)
}

// onCallRaw sees every raw <call> node before whatsmeow processes it. It fires the
// deferred <accept> when the caller's first <mute_v2> arrives (whatsmeow surfaces no
// mute event, so this is the only place we see it).
// onCallRaw inspects a raw <call> node before whatsmeow processes it. It returns true when
// it has fully handled the node (including sending the appropriate ack), so the caller skips
// whatsmeow's generic typeless ack.
func (e *engine) onCallRaw(callNode *waBinary.Node) bool {
	kids := callNode.GetChildren()
	if len(kids) == 0 {
		return false
	}
	// ATLAS: dejar rastro de TODO stanza de llamada que entra, y en especial de
	// los <transport>. El que llama repite el suyo cada 2 s mientras no se le
	// conteste; si tras nuestro <transport> tipo 9 deja de repetirlo, queda
	// probado a nivel de protocolo sin depender de si se oye o no.
	if kids[0].Tag == "transport" {
		tipo := kids[0].AttrGetter().OptionalString("transport-message-type")
		e.c.log.Info().
			Str("tag", kids[0].Tag).
			Str("transport_message_type", tipo).
			Msg("ATLAS: <transport> recibido del otro extremo")
		// ATLAS: en una SALIENTE el tipo 1 del que recibe se
		// contesta con el tipo 9, como la entrante hace tras su accept. La
		// entrante no pasa por aqui: su tipo 9 sale de `sendAccept`.
		if tipo == "1" {
			callID := kids[0].AttrGetter().OptionalString("call-id")
			if m := e.lookup(callID); m != nil && m.direction == CallDirectionOutgoing {
				e.responderTransportDelOtro(callID, callNode.AttrGetter().OptionalJIDOrEmpty("from"))
			}
		}
	} else {
		e.c.log.Debug().Str("tag", kids[0].Tag).Msg("ATLAS: stanza de llamada recibido")
	}
	switch kids[0].Tag {
	case "group_update", "enc_rekey", "waiting_room_update", "user_action", "screen_share":
		// Source of truth: https://github.com/purpshell/meowcaller/blob/36d54857c74e45ccb08f6444a32d2afa13f20be9/datasheets/group-video-reactions.md#L31-L56
		ack, ok := signaling.BuildCallControlAck(callNode, kids[0].Tag)
		if !ok {
			e.c.log.Warn().
				Str("action", kids[0].Tag).
				Msg("call control ack: missing id/from")
		} else if err := e.transmitCallNode(context.Background(), ack); err != nil {
			e.c.log.Warn().
				Err(err).
				Str("action", kids[0].Tag).
				Str("id", ack.AttrGetter().String("id")).
				Msg("send typed call control ack failed")
		}
		e.onUnknownCallEvent(callNode)
		return true
	case "mute_v2":
		mv := kids[0].AttrGetter()
		callID := mv.String("call-id")
		if callID == "" {
			return false
		}
		muteState := mv.String("mute-state")
		muted := muteState == "1"
		// The deferred <accept> fires on the FIRST mute_v2 only — it arrives right after
		// the relaylatency/transport. Later mute_v2 nodes are in-call mute-state changes
		// (e.g. 1→0) and must not re-run the accept path on an already-accepted call.
		desde, creador := callNode.AttrGetter().JID("from"), mv.JID("call-creator")
		e.mu.Lock()
		m := e.calls[callID]
		pending := m != nil && m.acceptPending
		// ATLAS: el PRIMERO se apunta siempre, se
		// conteste o no: es lo que deja a `answer` descolgar una llamada que
		// se dejo sonar. Apuntar no acepta nada -- lo que decide sigue siendo
		// `acceptPending`, que solo pone `Answer()`.
		if m != nil && !m.muteV2Visto {
			m.muteV2Visto, m.muteV2From, m.muteV2Creator = true, desde, creador
		}
		e.mu.Unlock()
		if m != nil && m.call != nil {
			if fn := m.call.onMuteStateFn(); fn != nil {
				fn(muted)
			}
		}
		if !pending {
			e.c.log.Debug().
				Str("call_id", callID).
				Str("mute_state", muteState).
				Bool("muted", muted).
				Msg("mute_v2 observed; call not awaiting accept")
			return false
		}
		e.c.log.Info().
			Str("call_id", callID).
			Str("mute_state", muteState).
			Bool("muted", muted).
			Msg("first mute_v2 received; sending deferred accept")
		// El fallo ya queda en el log de `sendAccept`, que deja el accept armado:
		// el siguiente <mute_v2> lo reintenta. Aqui no hay a quien contarselo.
		_ = e.aceptar(callID, desde, creador)
		return false
	case "video":
		// Acknowledge the <video> stanza with type="video" — the mid-call video-upgrade
		// (state=11) acceptance signal. whatsmeow's generic typeless ack does not satisfy the
		// sender, which then cancels the upgrade after ~5s before streaming any video.
		e.ackVideoStanza(callNode)
		e.onVideoStanza(&kids[0])
		return true
	}
	return false
}

// ackVideoStanza sends the typed <ack class="call" type="video"> for an inbound <video>
// <call> node (replicating the real WhatsApp client; whatsmeow would otherwise send a bare
// typeless ack that the peer treats as non-acceptance of a video upgrade).
func (e *engine) ackVideoStanza(callNode *waBinary.Node) {
	ack, ok := signaling.BuildVideoAck(callNode)
	if !ok {
		e.c.log.Warn().Msg("video ack: missing id/from, not acking")
		return
	}
	if err := e.c.wa.DangerousInternals().SendNode(context.Background(), ack); err != nil {
		e.c.log.Warn().Err(err).Str("id", ack.AttrGetter().String("id")).Msg("send video ack failed")
		return
	}
	e.c.log.Debug().Str("id", ack.AttrGetter().String("id")).Msg("sent type=video ack")
}

// onVideoStanza handles an inbound standalone <video> state stanza — the peer's video
// on/off and device orientation — and fires the Call's OnVideoState listener. whatsmeow
// surfaces no event for it (same as mute_v2), so it is intercepted here.
func (e *engine) onVideoStanza(v *waBinary.Node) {
	ag := v.AttrGetter()
	callID := ag.String("call-id")
	if callID == "" {
		return
	}
	state, _ := strconv.Atoi(ag.OptionalString("state"))
	orientation, _ := strconv.Atoi(ag.OptionalString("device_orientation"))
	e.c.log.Debug().Str("call_id", callID).Int("state", state).Int("orientation", orientation).Msg("inbound video state")
	e.mu.Lock()
	m := e.calls[callID]
	if m == nil {
		e.mu.Unlock()
		return
	}
	sender := m.videoTx
	call := m.call
	to, creator := m.from, m.creator
	requestKeyframe := false
	disableSender := false
	enableSender := false
	announceEnabled := false
	switch state {
	case signaling.VideoStateUpgradeRequest, signaling.VideoStateUpgradeRequestV2:
		m.peerVideoUpgrade = true
	case signaling.VideoStateEnabled:
		m.remoteVideo = true
		if m.localVideo && m.videoGate {
			m.videoGate = false
			enableSender = true
			requestKeyframe = true
		}
	case signaling.VideoStateDisabled, signaling.VideoStateStopped:
		m.remoteVideo = false
	case signaling.VideoStateUpgradeAccept:
		m.localVideo = true
		m.videoGate = false
		announceEnabled = true
	case signaling.VideoStateUpgradeReject, signaling.VideoStateUpgradeCancel:
		m.peerVideoUpgrade = false
		if m.videoGate {
			m.localVideo = false
			m.videoGate = false
			disableSender = true
		}
	}
	e.mu.Unlock()
	if announceEnabled {
		orientation := 0
		node := signaling.BuildVideoStateWithParams(signaling.VideoStateParams{
			CallID: callID, To: to, CallCreator: creator, WrapperID: e.nextCallNodeID(),
			State: signaling.VideoStateEnabled, DeviceOrientation: &orientation,
		})
		if err := e.transmitCallNode(context.Background(), node); err != nil {
			e.mu.Lock()
			if current := e.calls[callID]; current == m {
				current.localVideo = false
				current.videoGate = false
			}
			e.mu.Unlock()
			disableSender = true
			announceEnabled = false
			if e.c != nil {
				e.c.log.Warn().Err(err).Str("call_id", callID).Msg("video enabled announcement failed")
			}
		} else {
			enableSender = true
			requestKeyframe = true
		}
	}
	if sender != nil {
		if enableSender {
			sender.enable(false)
		} else if disableSender {
			sender.disable()
		}
	}
	if requestKeyframe && call != nil {
		call.requestVideoKeyframe()
	}
	if call != nil {
		if fn := call.onVideoStateFn(); fn != nil {
			fn(VideoState{
				Active:      state == signaling.VideoStateEnabled,
				Upgrade:     state == signaling.VideoStateUpgradeRequest || state == signaling.VideoStateUpgradeRequestV2,
				Orientation: orientation,
				Raw:         state,
			})
		}
	}
}

// onTerminate tears down a call's media and fires the Call's OnEnd listener.
func (e *engine) onTerminate(callID, reason string) {
	e.c.log.Info().Str("call_id", callID).Str("reason", reason).Msg("call terminated")
	e.finishCall(callID, reason)
}

func (e *engine) finishCall(callID, reason string) {
	if callID == "" {
		return
	}
	e.mu.Lock()
	m := e.calls[callID]
	if m != nil {
		delete(e.calls, callID)
	}
	var cancel, waitingRoomCancel context.CancelFunc
	var call *Call
	var receivers *participantReceiveRegistry
	if m != nil {
		cancel = m.cancel
		m.cancel = nil
		waitingRoomCancel = m.waitingRoomCancel
		m.waitingRoomCancel = nil
		clear(m.groupRawEpoch)
		m.groupRawEpoch = nil
		receivers = m.groupReceivers
		m.groupReceivers = nil
		call = m.call
		pararRelojesDeSondas(m)
	}
	e.mu.Unlock()
	if cancel != nil {
		cancel()
	}
	if receivers != nil {
		receivers.clear()
	}
	if waitingRoomCancel != nil {
		waitingRoomCancel()
	}
	if call == nil || call.State() == CallPhaseEnded {
		return
	}
	call.mu.Lock()
	player := call.player
	call.player = nil
	sink := call.sink
	call.sink = nil
	call.mu.Unlock()
	if player != nil {
		player.Stop()
	}
	if sink != nil {
		if err := sink.Close(); err != nil {
			e.c.log.Warn().Err(err).Str("call_id", callID).Msg("close call audio sink failed")
		}
	}
	call.setPhase(CallPhaseEnded)
	if fn := call.onEndFn(); fn != nil {
		fn(reason)
	}
}

// installCallAckHook injects an "ack" entry into whatsmeow's unexported nodeHandlers map
// and wraps the "call" handler so the engine also sees the raw <call> node (with its
// stanza id, which the CallOffer event drops). whatsmeow has no <ack> handler — it
// silently drops <ack> nodes — but an outbound call's relay allocation arrives only
// inside <ack class="call" type="offer">, so without intercepting it the caller never
// learns the relay endpoint and media never starts. Called before Connect so the map
// write never races the receive loop.
//
// NOT VALIDATED: reaches into the client's unexported nodeHandlers via reflection +
// unsafe; covered only by a live call against the real relay.
func (e *engine) installCallAckHook() error {
	// Source of truth: https://github.com/tulir/whatsmeow/blob/e9a033b24933cc8d90fa5ff8991b1268ba80a140/client.go#L110-L120
	cli := e.c.wa
	if cli == nil {
		return errors.New("meowcaller: raw call adapter has no whatsmeow client")
	}
	if cli.IsConnected() {
		return errors.New("meowcaller: construct the client before connecting whatsmeow")
	}
	clientValue := reflect.ValueOf(cli)
	if clientValue.Kind() != reflect.Pointer || clientValue.IsNil() {
		return errors.New("meowcaller: raw call adapter received an invalid whatsmeow client")
	}
	clientValue = clientValue.Elem()
	if !clientValue.IsValid() || clientValue.Kind() != reflect.Struct {
		return errors.New("meowcaller: raw call adapter cannot inspect whatsmeow client")
	}
	field := clientValue.FieldByName("nodeHandlers")
	contextType := reflect.TypeOf((*context.Context)(nil)).Elem()
	nodeType := reflect.TypeOf((*waBinary.Node)(nil))
	if !field.IsValid() ||
		!field.CanAddr() ||
		field.Kind() != reflect.Map ||
		field.Type().Key().Kind() != reflect.String ||
		field.Type().Elem().Kind() != reflect.Func ||
		field.Type().Elem().NumIn() != 2 ||
		field.Type().Elem().In(0) != contextType ||
		field.Type().Elem().In(1) != nodeType ||
		field.Type().Elem().NumOut() != 0 {
		return errors.New("meowcaller: upstream whatsmeow node handler layout changed")
	}
	handlers := reflect.NewAt(field.Type(), unsafe.Pointer(field.UnsafeAddr())).Elem()
	if handlers.IsNil() {
		return errors.New("meowcaller: upstream whatsmeow node handlers are unavailable")
	}
	origAck := handlers.MapIndex(reflect.ValueOf("ack"))
	ackHandler := reflect.MakeFunc(field.Type().Elem(), func(args []reflect.Value) []reflect.Value {
		node := args[1].Interface().(*waBinary.Node)
		if node.AttrGetter().String("class") != "call" {
			if origAck.IsValid() && !origAck.IsNil() {
				origAck.Call(args)
			}
			return nil
		}
		e.onCallAck(node)
		return nil
	})
	handlers.SetMapIndex(reflect.ValueOf("ack"), ackHandler)
	origCall := handlers.MapIndex(reflect.ValueOf("call"))
	callHandler := reflect.MakeFunc(field.Type().Elem(), func(args []reflect.Value) []reflect.Value {
		node := args[1].Interface().(*waBinary.Node)
		// onCallRaw returns true when it fully handled the node (incl. its own ack), so
		// whatsmeow's generic typeless ack is skipped — the <video> upgrade needs a typed
		// type="video" ack, which a bare ack does not satisfy (the peer reverts otherwise).
		if e.onCallRaw(node) {
			return nil
		}
		if origCall.IsValid() && !origCall.IsNil() {
			origCall.Call(args)
		}
		return nil
	})
	handlers.SetMapIndex(reflect.ValueOf("call"), callHandler)
	return nil
}

// ---- whatsmeow glue (ported from examples/cli/call.go) ----

// parseCallTarget turns a CLI-style target into a JID. A string with '@' is a real JID
// (a LID to call directly, or a phone JID to resolve); a bare string is a phone number.
func parseCallTarget(target string) (types.JID, error) {
	target = strings.TrimSpace(target)
	if target == "" {
		return types.EmptyJID, errors.New("empty call target")
	}
	if strings.ContainsRune(target, '@') {
		jid, err := types.ParseJID(target)
		if err != nil {
			return types.EmptyJID, fmt.Errorf("parse target JID %q: %w", target, err)
		}
		// c.us is the legacy phone-number spelling still commonly used by
		// integrations. Call signaling resolves phone peers through the modern
		// s.whatsapp.net namespace, so normalize the alias before resolving the
		// target and building the call offer.
		if jid.Server == types.LegacyUserServer {
			jid.Server = types.DefaultUserServer
		}
		return jid, nil
	}
	return types.NewJID(strings.TrimPrefix(target, "+"), types.DefaultUserServer), nil
}

// resolvePeerLID turns a target (phone number, phone JID, or @lid JID) into the peer's
// LID — the address the call's E2E keys and SSRCs derive from. A LID is used directly;
// a phone JID is mapped via the LID store, seeded by a usync query if not cached.
func resolvePeerLID(ctx context.Context, cli *whatsmeow.Client, target string) (types.JID, error) {
	jid, err := parseCallTarget(target)
	if err != nil {
		return types.EmptyJID, err
	}
	if jid.Server == types.HiddenUserServer {
		return jid, nil // already a LID — call it directly
	}
	if lid, err := cli.Store.LIDs.GetLIDForPN(ctx, jid); err == nil && !lid.IsEmpty() {
		return lid, nil
	}
	info, err := cli.GetUserInfo(ctx, []types.JID{jid})
	if err != nil {
		return types.EmptyJID, fmt.Errorf("usync %s: %w", jid.User, err)
	}
	for _, ui := range info {
		if !ui.LID.IsEmpty() {
			return ui.LID, nil
		}
	}
	if lid, err := cli.Store.LIDs.GetLIDForPN(ctx, jid); err == nil && !lid.IsEmpty() {
		return lid, nil
	}
	return types.EmptyJID, fmt.Errorf("usync returned no LID for %s (peer unreachable or not on WhatsApp)", jid.User)
}

// callKeyPlaintext wraps the raw callKey as the Signal message body
// Message{Call{CallKey}} (whatsmeow adds Signal padding during encryption).
func callKeyPlaintext(callKey []byte) ([]byte, error) {
	return proto.Marshal(&waE2E.Message{Call: &waE2E.Call{CallKey: callKey}})
}

// encryptCallKeyForDevice encrypts the callKey to one peer device's Signal session,
// fetching a pre-key bundle if no session exists yet. Returns the ciphertext, the enc
// type ("pkmsg" for a fresh session, "msg" for an existing one), and whether the offer
// must carry our <device-identity> (true for pkmsg).
func encryptCallKeyForDevice(ctx context.Context, cli *whatsmeow.Client, dev types.JID, callKey []byte) ([]byte, string, bool, error) {
	pt, err := callKeyPlaintext(callKey)
	if err != nil {
		return nil, "", false, err
	}
	di := cli.DangerousInternals()
	enc, needIdentity, err := di.EncryptMessageForDevice(ctx, pt, dev, nil, nil, nil)
	if err != nil {
		bundles := di.FetchPreKeysNoError(ctx, []types.JID{dev})
		enc, needIdentity, err = di.EncryptMessageForDevice(ctx, pt, dev, bundles[dev], nil, nil)
		if err != nil {
			return nil, "", false, err
		}
	}
	ct, ok := enc.Content.([]byte)
	if !ok {
		return nil, "", false, errors.New("enc node has no ciphertext")
	}
	return ct, enc.AttrGetter().String("type"), needIdentity, nil
}

// decryptInboundCallKey pulls the <enc> from the offer node and decrypts the
// Message{Call{CallKey}} under our Signal session.
func decryptInboundCallKey(ctx context.Context, cli *whatsmeow.Client, ev *events.CallOffer) ([]byte, error) {
	if ev.Data == nil {
		return nil, errors.New("offer has no data node")
	}
	var enc *waBinary.Node
	for i := range ev.Data.GetChildren() {
		if c := &ev.Data.GetChildren()[i]; c.Tag == "enc" {
			enc = c
			break
		}
	}
	if enc == nil {
		return nil, errors.New("offer has no enc node")
	}
	isPreKey := enc.AttrGetter().String("type") == "pkmsg"
	pt, _, err := cli.DangerousInternals().DecryptDM(ctx, enc, ev.From, isPreKey, ev.Timestamp)
	if err != nil {
		return nil, err
	}
	var msg waE2E.Message
	if err := proto.Unmarshal(pt, &msg); err != nil {
		return nil, err
	}
	key := msg.GetCall().GetCallKey()
	if len(key) == 0 {
		return nil, errors.New("offer message carried no callKey")
	}
	return key, nil
}

// newCallID returns a call id in WhatsApp's shape: 16 random bytes as uppercase hex.
func newCallID() string {
	var b [16]byte
	_, _ = rand.Read(b[:])
	return strings.ToUpper(hex.EncodeToString(b[:]))
}

// ---- relay signaling parse (ported from examples/cli/media.go) ----

type relayAddress struct {
	ipv4 string
	port uint16
}

type relayEndpoint struct {
	relayID     uint32
	relayName   string
	tokenID     uint32
	authTokenID uint32
	isFNA       bool
	addresses   []relayAddress
	te          []byte // ATLAS: los 6 bytes crudos del te2 (IPv4+puerto), para votar con ellos
}

type relayData struct {
	relayKeyASCII []byte   // raw <key> content — the STUN MESSAGE-INTEGRITY key
	relayTokens   [][]byte // indexed <token id=…>
	endpoints     []relayEndpoint
	peerJID       types.JID
}

func nodeBytes(n *waBinary.Node) []byte {
	switch c := n.Content.(type) {
	case []byte:
		return c
	case string:
		return []byte(c)
	}
	return nil
}

func childByTag(n *waBinary.Node, tag string) *waBinary.Node {
	kids := n.GetChildren()
	for i := range kids {
		if kids[i].Tag == tag {
			return &kids[i]
		}
	}
	return nil
}

// findRelay recursively locates the <relay> node anywhere under n (it can sit under
// <offer> or a sibling <relaylatency>/<transport>).
func findRelay(n *waBinary.Node) *waBinary.Node {
	if n == nil {
		return nil
	}
	if n.Tag == "relay" {
		return n
	}
	kids := n.GetChildren()
	for i := range kids {
		if r := findRelay(&kids[i]); r != nil {
			return r
		}
	}
	return nil
}

// findChild recursively locates the first node with the given tag under n.
func findChild(n *waBinary.Node, tag string) *waBinary.Node {
	if n == nil {
		return nil
	}
	if n.Tag == tag {
		return n
	}
	kids := n.GetChildren()
	for i := range kids {
		if r := findChild(&kids[i], tag); r != nil {
			return r
		}
	}
	return nil
}

// decodeLatency reverses the relay-latency wire encoding (0x2000000 + rttMs).
func decodeLatency(enc string) uint32 {
	v, err := strconv.ParseUint(enc, 10, 32)
	if err != nil || v < 0x0200_0000 {
		return 0
	}
	return uint32(v) - 0x0200_0000
}

func attrUint(n *waBinary.Node, key string) uint32 {
	v, _ := strconv.ParseUint(n.AttrGetter().String(key), 10, 32)
	return uint32(v)
}

const maxRelayTokens = 64

func parseIndexedTokens(node *waBinary.Node, tag string) [][]byte {
	var tokens [][]byte
	kids := node.GetChildren()
	for i := range kids {
		c := &kids[i]
		if c.Tag != tag {
			continue
		}
		b := nodeBytes(c)
		if b == nil {
			continue
		}
		id := len(tokens)
		if s := c.AttrGetter().String("id"); s != "" {
			if n, err := strconv.Atoi(s); err == nil {
				id = n
			}
		}
		if id >= maxRelayTokens {
			continue
		}
		for len(tokens) <= id {
			tokens = append(tokens, nil)
		}
		tokens[id] = b
	}
	return tokens
}

// parseRelayData ports parse_relay_data: <key>, indexed <token>, and te2 endpoints.
func parseRelayData(node *waBinary.Node) *relayData {
	rd := &relayData{}
	if key := childByTag(node, "key"); key != nil {
		rd.relayKeyASCII = nodeBytes(key)
	}
	rd.relayTokens = parseIndexedTokens(node, "token")

	kids := node.GetChildren()
	peerPID := node.AttrGetter().String("peer_pid")
	for i := range kids {
		child := &kids[i]
		if child.Tag == "participant" && peerPID != "" && child.AttrGetter().String("pid") == peerPID {
			rd.peerJID = child.AttrGetter().JID("jid")
			continue
		}
		if child.Tag != "te2" {
			continue
		}
		ab := nodeBytes(child)
		if len(ab) != 6 { // IPv4:port only (IPv6 endpoints skipped)
			continue
		}
		ep := relayEndpoint{
			relayID:     attrUint(child, "relay_id"),
			relayName:   child.AttrGetter().String("relay_name"),
			tokenID:     attrUint(child, "token_id"),
			authTokenID: attrUint(child, "auth_token_id"),
			isFNA:       child.AttrGetter().String("is_fna") == "1",
			addresses: []relayAddress{{
				ipv4: fmt.Sprintf("%d.%d.%d.%d", ab[0], ab[1], ab[2], ab[3]),
				port: binary.BigEndian.Uint16(ab[4:6]),
			}},
			te: append([]byte(nil), ab...),
		}
		rd.endpoints = append(rd.endpoints, ep)
	}
	return rd
}

// nombreDelElegido dice que relay escogeria getMediaRelayEndpoint con estos
// datos. Solo para el registro: compara "el que usamos" con "el que tocaria".
func nombreDelElegido(rd *relayData, inbound bool) string {
	if ep := getMediaRelayEndpoint(rd, inbound); ep != nil {
		return ep.relayName
	}
	return "(ninguno)"
}

// getMediaRelayEndpoint prefers an outbound (non-FNA, auth_token_id≠0) endpoint, else
// any non-FNA, else the first. For an inbound call the caller's uplink RTP lands on their
// FNA-marked relay, so we must allocate on that same relay or the relay never bridges the
// peer's media (the callee connects but hears nothing).
func getMediaRelayEndpoint(rd *relayData, inbound bool) *relayEndpoint {
	if inbound {
		for i := range rd.endpoints {
			if e := &rd.endpoints[i]; e.isFNA {
				return e
			}
		}
	}
	for i := range rd.endpoints {
		if e := &rd.endpoints[i]; !e.isFNA && e.authTokenID != 0 {
			return e
		}
	}
	for i := range rd.endpoints {
		if e := &rd.endpoints[i]; !e.isFNA {
			return e
		}
	}
	if len(rd.endpoints) > 0 {
		return &rd.endpoints[0]
	}
	return nil
}

// relayParaElMedio es LA decision de en que relay se monta el medio de una
// llamada 1 a 1 (y por tanto por cual se vota). La usa `maybeStartMedia`, y
// de ella salen el endpoint de `connectAndAllocate` y `relayDelMedio`.
//
// ATLAS: en una SALIENTE, si el otro telefono ya dijo
// sus latencias (`sondas`, de sus <relaylatency>), gana el relay del <ack> que
// el declara MAS RAPIDO y que se puede usar (tiene direccion y token). Asi lo
// hizo, en espejo, la unica llamada con audio medida: Atlas
// acabo en el relay que el otro declaraba mas rapido. Sin sondas, o en una
// entrante, el criterio de siempre (`getMediaRelayEndpoint`), sin tocar nada.
func relayParaElMedio(rd *relayData, inbound bool, sondas map[string]uint32) *relayEndpoint {
	if rd == nil {
		return nil
	}
	if !inbound && len(sondas) > 0 {
		var mejor *relayEndpoint
		var suya uint32
		for i := range rd.endpoints {
			ep := &rd.endpoints[i]
			ms, sondeado := sondas[ep.relayName]
			if !sondeado || !relayUsable(rd, ep) {
				continue
			}
			if mejor == nil || ms < suya {
				mejor, suya = ep, ms
			}
		}
		if mejor != nil {
			return mejor
		}
	}
	return getMediaRelayEndpoint(rd, inbound)
}

// relayUsable dice si con ese endpoint se puede hacer el allocate: direccion
// IPv4 y su token en el <ack> (lo mismo que exige `connectAndAllocate`).
func relayUsable(rd *relayData, ep *relayEndpoint) bool {
	return len(ep.addresses) > 0 && int(ep.tokenID) < len(rd.relayTokens) && rd.relayTokens[ep.tokenID] != nil
}
