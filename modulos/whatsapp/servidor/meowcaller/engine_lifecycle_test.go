package meowcaller

import (
	"context"
	"errors"
	"strconv"
	"strings"
	"sync"
	"testing"
	"time"

	"github.com/purpshell/meowcaller/signaling"
	"github.com/rs/zerolog"
	waBinary "go.mau.fi/whatsmeow/binary"
	"go.mau.fi/whatsmeow/types"
	"go.mau.fi/whatsmeow/types/events"
)

type lifecycleAudioSource struct {
	closeCount int
}

func (s *lifecycleAudioSource) ReadFrame() ([]float32, error) {
	return nil, errors.New("unused")
}

func (s *lifecycleAudioSource) Close() error {
	s.closeCount++
	return nil
}

type lifecycleAudioSink struct {
	closeCount int
}

func (s *lifecycleAudioSink) WriteFrame([]float32) error {
	return nil
}

func (s *lifecycleAudioSink) Close() error {
	s.closeCount++
	return nil
}

func testEngineWithOutgoingCall() (*engine, *Call) {
	c := &Client{}
	c.eng = newEngine(c)
	call := &Call{eng: c.eng, id: "CID", peer: peerJID(), phase: CallPhaseCalling}
	c.eng.calls["CID"] = &engineCall{
		call:        call,
		direction:   CallDirectionOutgoing,
		from:        peerJID(),
		creator:     creatorJID(),
		localVideo:  true,
		remoteVideo: true,
	}
	return c.eng, call
}

func videoStateNode(state int) *waBinary.Node {
	return &waBinary.Node{Tag: "video", Attrs: waBinary.Attrs{
		"call-id": "CID", "state": strconv.Itoa(state),
	}}
}

func senderVideoState(sender *videoSender) (active, gated bool) {
	sender.mu.Lock()
	defer sender.mu.Unlock()
	return sender.active, sender.sendGated
}

func TestCallVideoUpgradeGatesUntilPeerAcceptAndCanStop(t *testing.T) {
	eng, call := testEngineWithOutgoingCall()
	m := eng.calls[call.ID()]
	m.localVideo = false
	m.videoTx = &videoSender{}
	var sent []waBinary.Node
	eng.sendCallNode = func(_ context.Context, node waBinary.Node) error {
		sent = append(sent, node)
		return nil
	}

	if err := call.StartVideo(); err != nil {
		t.Fatalf("StartVideo: %v", err)
	}
	if len(sent) != 1 || sent[0].GetChildren()[0].AttrGetter().Int("state") != signaling.VideoStateUpgradeRequestV2 {
		t.Fatalf("StartVideo sent %#v, want one state=11 stanza", sent)
	}
	if orientation, ok := sent[0].GetChildren()[0].Attrs["device_orientation"]; !ok || orientation != "0" {
		t.Fatalf("StartVideo orientation = %v, want explicit 0", orientation)
	}
	if active, gated := senderVideoState(m.videoTx); !active || !gated {
		t.Fatalf("upgrade sender state = active:%v gated:%v, want true,true", active, gated)
	}

	eng.onVideoStanza(videoStateNode(signaling.VideoStateUpgradeAccept))
	if len(sent) != 2 || sent[1].GetChildren()[0].AttrGetter().Int("state") != signaling.VideoStateEnabled {
		t.Fatalf("peer acceptance sent %#v, want state=1 announcement after state=4", sent)
	}
	if orientation, ok := sent[1].GetChildren()[0].Attrs["device_orientation"]; !ok || orientation != "0" {
		t.Fatalf("enabled announcement orientation = %v, want explicit 0", orientation)
	}
	if active, gated := senderVideoState(m.videoTx); !active || gated {
		t.Fatalf("accepted sender state = active:%v gated:%v, want true,false", active, gated)
	}

	if err := call.StopVideo(); err != nil {
		t.Fatalf("StopVideo: %v", err)
	}
	if len(sent) != 3 || sent[2].GetChildren()[0].AttrGetter().Int("state") != signaling.VideoStateStopped {
		t.Fatalf("StopVideo sent %#v, want trailing state=6 stanza", sent)
	}
	if active, _ := senderVideoState(m.videoTx); active {
		t.Fatal("video sender remained active after StopVideo")
	}
	if call.IsSendingVideo() {
		t.Fatal("call remained marked as sending video after StopVideo")
	}
	if !call.IsReceivingVideo() || !call.IsVideo() {
		t.Fatal("stopping local video also stopped the peer video flow")
	}
}

func TestSetVideoEnabledOnlyTogglesLocalFlow(t *testing.T) {
	eng, call := testEngineWithOutgoingCall()
	m := eng.calls[call.ID()]
	m.videoTx = &videoSender{active: true}
	var states []int
	eng.sendCallNode = func(_ context.Context, node waBinary.Node) error {
		states = append(states, node.GetChildren()[0].AttrGetter().Int("state"))
		return nil
	}

	if err := call.SetVideoEnabled(false); err != nil {
		t.Fatalf("SetVideoEnabled(false): %v", err)
	}
	if active, _ := senderVideoState(m.videoTx); active {
		t.Fatal("disabling local video left sender active")
	}
	if call.IsSendingVideo() || !call.IsReceivingVideo() {
		t.Fatalf("disabled state = send:%v receive:%v, want false,true", call.IsSendingVideo(), call.IsReceivingVideo())
	}

	if err := call.SetVideoEnabled(true); err != nil {
		t.Fatalf("SetVideoEnabled(true): %v", err)
	}
	if active, gated := senderVideoState(m.videoTx); !active || gated {
		t.Fatalf("enabled sender state = active:%v gated:%v, want true,false", active, gated)
	}
	if !call.IsSendingVideo() || !call.IsReceivingVideo() {
		t.Fatalf("enabled state = send:%v receive:%v, want true,true", call.IsSendingVideo(), call.IsReceivingVideo())
	}
	if len(states) != 2 || states[0] != signaling.VideoStateDisabled || states[1] != signaling.VideoStateEnabled {
		t.Fatalf("toggle states = %v, want [0 1]", states)
	}
}

func TestCallAcceptVideoPreservesDisabledLocalFlow(t *testing.T) {
	eng, call := testEngineWithOutgoingCall()
	m := eng.calls[call.ID()]
	m.localVideo = false
	m.peerVideoUpgrade = true
	m.videoTx = &videoSender{}
	var states []int
	eng.sendCallNode = func(_ context.Context, node waBinary.Node) error {
		states = append(states, node.GetChildren()[0].AttrGetter().Int("state"))
		return nil
	}

	if err := call.AcceptVideo(); err != nil {
		t.Fatalf("AcceptVideo: %v", err)
	}
	if len(states) != 2 || states[0] != signaling.VideoStateStopped || states[1] != signaling.VideoStateUpgradeAccept {
		t.Fatalf("AcceptVideo states = %v, want [6 4]", states)
	}
	if active, gated := senderVideoState(m.videoTx); active || gated {
		t.Fatalf("accepted sender state = active:%v gated:%v, want false,false", active, gated)
	}
	if call.IsSendingVideo() {
		t.Fatal("accepting peer video enabled the local sender")
	}
}

func TestCallAcceptVideoPreservesEnabledLocalFlow(t *testing.T) {
	eng, call := testEngineWithOutgoingCall()
	m := eng.calls[call.ID()]
	m.peerVideoUpgrade = true
	m.videoTx = &videoSender{active: true}
	var states []int
	eng.sendCallNode = func(_ context.Context, node waBinary.Node) error {
		states = append(states, node.GetChildren()[0].AttrGetter().Int("state"))
		return nil
	}

	if err := call.AcceptVideo(); err != nil {
		t.Fatalf("AcceptVideo: %v", err)
	}
	if len(states) != 1 || states[0] != signaling.VideoStateUpgradeAccept {
		t.Fatalf("AcceptVideo states = %v, want [4]", states)
	}
	if active, gated := senderVideoState(m.videoTx); !active || gated {
		t.Fatalf("accepted sender state = active:%v gated:%v, want true,false", active, gated)
	}
}

func TestInboundVideoStopOnlyDisablesRemoteFlow(t *testing.T) {
	eng, call := testEngineWithOutgoingCall()
	m := eng.calls[call.ID()]
	m.videoTx = &videoSender{active: true}
	var got VideoState
	call.OnVideoState(func(state VideoState) { got = state })

	eng.onVideoStanza(videoStateNode(signaling.VideoStateStopped))

	if got.Raw != signaling.VideoStateStopped {
		t.Fatalf("video callback state = %d, want 6", got.Raw)
	}
	if active, _ := senderVideoState(m.videoTx); !active {
		t.Fatal("peer stopping video disabled the local sender")
	}
	if !call.IsSendingVideo() || call.IsReceivingVideo() || !call.IsVideo() {
		t.Fatalf("directional state after peer stop = send:%v receive:%v any:%v, want true,false,true",
			call.IsSendingVideo(), call.IsReceivingVideo(), call.IsVideo())
	}
}

func TestInboundVideoEnabledDoesNotRestartLocalFlow(t *testing.T) {
	eng, call := testEngineWithOutgoingCall()
	m := eng.calls[call.ID()]
	m.localVideo = false
	m.remoteVideo = false
	m.videoTx = &videoSender{}

	eng.onVideoStanza(videoStateNode(signaling.VideoStateEnabled))

	if active, _ := senderVideoState(m.videoTx); active {
		t.Fatal("peer enabling video restarted the local sender")
	}
	if call.IsSendingVideo() || !call.IsReceivingVideo() {
		t.Fatalf("directional state after peer enable = send:%v receive:%v, want false,true",
			call.IsSendingVideo(), call.IsReceivingVideo())
	}
}

func TestInboundVideoEnabledAcceptsPendingLocalUpgrade(t *testing.T) {
	eng, call := testEngineWithOutgoingCall()
	m := eng.calls[call.ID()]
	m.localVideo = true
	m.remoteVideo = false
	m.videoGate = true
	m.videoTx = &videoSender{active: true, sendGated: true}
	var keyframeRequests int
	call.OnVideoKeyframeRequest(func() { keyframeRequests++ })

	eng.onVideoStanza(videoStateNode(signaling.VideoStateEnabled))

	if active, gated := senderVideoState(m.videoTx); !active || gated {
		t.Fatalf("pending sender after peer enabled = active:%v gated:%v, want true,false", active, gated)
	}
	if !call.IsSendingVideo() || !call.IsReceivingVideo() {
		t.Fatalf("video flows after peer enabled = send:%v receive:%v, want true,true",
			call.IsSendingVideo(), call.IsReceivingVideo())
	}
	if keyframeRequests != 1 {
		t.Fatalf("keyframe requests = %d, want 1", keyframeRequests)
	}
}

func TestInboundVideoUpgradeWaitsForExplicitAcceptance(t *testing.T) {
	eng, call := testEngineWithOutgoingCall()
	m := eng.calls[call.ID()]
	m.localVideo = false
	m.videoTx = &videoSender{}
	var sent int
	eng.sendCallNode = func(context.Context, waBinary.Node) error {
		sent++
		return nil
	}
	var got VideoState
	call.OnVideoState(func(state VideoState) { got = state })

	eng.onVideoStanza(videoStateNode(signaling.VideoStateUpgradeRequestV2))

	if !got.Upgrade || got.Raw != signaling.VideoStateUpgradeRequestV2 {
		t.Fatalf("video callback = %+v, want pending state 11", got)
	}
	if sent != 0 {
		t.Fatalf("inbound upgrade auto-sent %d signaling stanzas", sent)
	}
	if active, _ := senderVideoState(m.videoTx); active {
		t.Fatal("inbound upgrade activated video before explicit acceptance")
	}
	if !m.peerVideoUpgrade {
		t.Fatal("inbound upgrade was not marked pending")
	}
}

func TestVideoAcceptanceRequestsSourceKeyframe(t *testing.T) {
	eng, call := testEngineWithOutgoingCall()
	eng.calls[call.ID()].videoTx = &videoSender{}
	eng.sendCallNode = func(context.Context, waBinary.Node) error { return nil }
	var requests int
	call.OnVideoKeyframeRequest(func() { requests++ })

	eng.onVideoStanza(videoStateNode(signaling.VideoStateUpgradeAccept))

	if requests != 1 {
		t.Fatalf("keyframe requests = %d, want 1", requests)
	}
}

func TestCallSetsVideoOrientation(t *testing.T) {
	eng, call := testEngineWithOutgoingCall()
	var sent waBinary.Node
	eng.sendCallNode = func(_ context.Context, node waBinary.Node) error {
		sent = node
		return nil
	}

	if err := call.SetVideoOrientation(2); err != nil {
		t.Fatalf("SetVideoOrientation: %v", err)
	}
	video := sent.GetChildren()[0].AttrGetter()
	if video.Int("state") != signaling.VideoStateEnabled || video.Int("device_orientation") != 2 {
		t.Fatalf("orientation stanza attrs = %#v", sent.GetChildren()[0].Attrs)
	}
	if err := call.SetVideoOrientation(4); err == nil {
		t.Fatal("SetVideoOrientation accepted orientation 4")
	}
}

func TestHangupTearsDownLocallyWhenSignalingFails(t *testing.T) {
	eng, call := testEngineWithOutgoingCall()
	var canceled bool
	eng.calls[call.ID()].cancel = func() { canceled = true }
	eng.sendCallNode = func(context.Context, waBinary.Node) error {
		return errors.New("network unavailable")
	}
	var reason string
	call.OnEnd(func(got string) { reason = got })

	err := call.Hangup()

	if err == nil {
		t.Fatal("Hangup returned nil after signaling failure")
	}
	if !canceled {
		t.Fatal("Hangup did not cancel local media")
	}
	if call.State() != CallPhaseEnded || reason != "hangup" {
		t.Fatalf("local end state = (%d, %q), want (Ended, hangup)", call.State(), reason)
	}
	if eng.lookup(call.ID()) != nil {
		t.Fatal("Hangup retained ended call in engine registry")
	}
}

func TestOutgoingPeerAcceptLifecycle(t *testing.T) {
	eng, call := testEngineWithOutgoingCall()
	from := types.JID{User: "222222222222222", Server: types.HiddenUserServer}

	eng.onPreAccept(&events.CallPreAccept{
		BasicCallMeta: types.BasicCallMeta{CallID: "CID", From: from},
	})
	if got := call.State(); got != CallPhaseRinging {
		t.Fatalf("after preaccept phase = %d, want Ringing", got)
	}

	eng.onAccept(&events.CallAccept{
		BasicCallMeta: types.BasicCallMeta{CallID: "CID", From: from},
		Data:          &waBinary.Node{Tag: "accept"},
	})
	if got := call.State(); got != CallPhaseConnecting {
		t.Fatalf("after accept phase = %d, want Connecting", got)
	}
}

func TestOutgoingAcceptRekeysToAnsweringDevice(t *testing.T) {
	eng, call := testEngineWithOutgoingCall()
	m := eng.calls[call.ID()]
	m.peerLID = peerJID().String()
	answeringDevice := peerJID()
	answeringDevice.Device = 7
	var rekeyed string
	m.rekeyPeer = func(peer string) error {
		rekeyed = peer
		return nil
	}

	eng.onAccept(&events.CallAccept{
		BasicCallMeta: types.BasicCallMeta{CallID: call.ID(), From: answeringDevice},
		Data:          &waBinary.Node{Tag: "accept"},
	})

	if rekeyed != answeringDevice.String() {
		t.Fatalf("rekeyed peer = %q, want %q", rekeyed, answeringDevice.String())
	}
	eng.mu.Lock()
	gotPeer, gotFrom := m.peerLID, m.from
	eng.mu.Unlock()
	if gotPeer != answeringDevice.String() || gotFrom != answeringDevice {
		t.Fatalf("accepted routing = (%q, %s), want (%q, %s)", gotPeer, gotFrom, answeringDevice.String(), answeringDevice)
	}
}

func TestParseRelayDataResolvesElectedPeerDevice(t *testing.T) {
	primary := peerJID()
	companion := peerJID()
	companion.Device = 7
	relay := &waBinary.Node{
		Tag:   "relay",
		Attrs: waBinary.Attrs{"peer_pid": "2", "self_pid": "1"},
		Content: []waBinary.Node{
			{Tag: "participant", Attrs: waBinary.Attrs{"pid": "0", "jid": primary}},
			{Tag: "participant", Attrs: waBinary.Attrs{"pid": "2", "jid": companion}},
		},
	}

	rd := parseRelayData(relay)

	if rd.peerJID != companion {
		t.Fatalf("relay peer = %s, want %s", rd.peerJID, companion)
	}
}

func TestRelayRekeysToElectedPeerDevice(t *testing.T) {
	eng, call := testEngineWithOutgoingCall()
	m := eng.calls[call.ID()]
	m.peerLID = peerJID().String()
	companion := peerJID()
	companion.Device = 7
	var rekeyed string
	m.rekeyPeer = func(peer string) error {
		rekeyed = peer
		return nil
	}
	relay := &waBinary.Node{
		Tag:   "relay",
		Attrs: waBinary.Attrs{"peer_pid": "2"},
		Content: []waBinary.Node{
			{Tag: "participant", Attrs: waBinary.Attrs{"pid": "2", "jid": companion}},
		},
	}

	eng.onRelay(call.ID(), relay)

	if rekeyed != companion.String() {
		t.Fatalf("rekeyed peer = %q, want %q", rekeyed, companion.String())
	}
	eng.mu.Lock()
	gotPeer := m.peerLID
	eng.mu.Unlock()
	if gotPeer != companion.String() {
		t.Fatalf("stored peer = %q, want %q", gotPeer, companion.String())
	}
}

func TestUnqualifiedAcceptPreservesRelayElectedPeerDevice(t *testing.T) {
	eng, call := testEngineWithOutgoingCall()
	m := eng.calls[call.ID()]
	m.peerLID = peerJID().String()
	companion := peerJID()
	companion.Device = 7
	var rekeyed []string
	m.rekeyPeer = func(peer string) error {
		rekeyed = append(rekeyed, peer)
		return nil
	}
	relay := &waBinary.Node{
		Tag:   "relay",
		Attrs: waBinary.Attrs{"peer_pid": "2"},
		Content: []waBinary.Node{
			{Tag: "participant", Attrs: waBinary.Attrs{"pid": "2", "jid": companion}},
		},
	}
	eng.onRelay(call.ID(), relay)

	eng.onAccept(&events.CallAccept{
		BasicCallMeta: types.BasicCallMeta{CallID: call.ID(), From: peerJID()},
		Data:          &waBinary.Node{Tag: "accept"},
	})

	if len(rekeyed) != 1 || rekeyed[0] != companion.String() {
		t.Fatalf("rekeyed peers = %v, want only %q", rekeyed, companion.String())
	}
	eng.mu.Lock()
	gotPeer := m.peerLID
	eng.mu.Unlock()
	if gotPeer != companion.String() {
		t.Fatalf("stored peer after accept = %q, want %q", gotPeer, companion.String())
	}
}

func TestOutgoingPeerAcceptCallbackFiresOnceAfterMediaStarted(t *testing.T) {
	eng, call := testEngineWithOutgoingCall()
	call.setPhase(CallPhaseConnecting)
	var accepted int
	call.OnPeerAccept(func() { accepted++ })
	event := &events.CallAccept{
		BasicCallMeta: types.BasicCallMeta{CallID: "CID", From: peerJID()},
		Data:          &waBinary.Node{Tag: "accept"},
	}

	eng.onAccept(event)
	eng.onAccept(event)

	if accepted != 1 {
		t.Fatalf("peer accept callbacks = %d, want 1", accepted)
	}
}

func TestOutgoingPeerAcceptCallbackReplaysAfterRegistration(t *testing.T) {
	eng, call := testEngineWithOutgoingCall()
	eng.onAccept(&events.CallAccept{
		BasicCallMeta: types.BasicCallMeta{CallID: "CID", From: peerJID()},
		Data:          &waBinary.Node{Tag: "accept"},
	})
	var accepted int

	call.OnPeerAccept(func() { accepted++ })

	if accepted != 1 {
		t.Fatalf("late peer accept callbacks = %d, want 1", accepted)
	}
}

func TestOutgoingPeerAcceptIgnoredAfterCallEnded(t *testing.T) {
	eng, call := testEngineWithOutgoingCall()
	call.setPhase(CallPhaseEnded)
	var accepted int
	call.OnPeerAccept(func() { accepted++ })

	eng.onAccept(&events.CallAccept{
		BasicCallMeta: types.BasicCallMeta{CallID: "CID", From: peerJID()},
		Data:          &waBinary.Node{Tag: "accept"},
	})

	if accepted != 0 {
		t.Fatalf("peer accept callbacks after end = %d, want 0", accepted)
	}
}

func TestOutgoingPeerAcceptDoesNotRegressActiveCall(t *testing.T) {
	eng, call := testEngineWithOutgoingCall()
	call.setPhase(CallPhaseActive)

	eng.onPreAccept(&events.CallPreAccept{BasicCallMeta: types.BasicCallMeta{CallID: "CID"}})
	eng.onAccept(&events.CallAccept{
		BasicCallMeta: types.BasicCallMeta{CallID: "CID"},
		Data:          &waBinary.Node{Tag: "accept"},
	})
	if got := call.State(); got != CallPhaseActive {
		t.Fatalf("phase = %d, want Active", got)
	}
}

func TestPeerRejectEndsCall(t *testing.T) {
	eng, call := testEngineWithOutgoingCall()
	var reason string
	call.OnEnd(func(r string) { reason = r })

	eng.onReject(&events.CallReject{BasicCallMeta: types.BasicCallMeta{CallID: "CID"}})
	if got := call.State(); got != CallPhaseEnded {
		t.Fatalf("phase = %d, want Ended", got)
	}
	if reason != "rejected" {
		t.Fatalf("reason = %q, want rejected", reason)
	}
}

func TestFinishCallClosesAttachedAudioDevices(t *testing.T) {
	source := &lifecycleAudioSource{}
	sink := &lifecycleAudioSink{}
	call := &Call{id: "CALL", phase: CallPhaseActive}
	call.Play(source)
	call.Receive(sink)
	eng := &engine{calls: map[string]*engineCall{
		"CALL": {call: call},
	}}

	eng.finishCall("CALL", "done")

	if source.closeCount != 1 {
		t.Fatalf("audio source close count = %d, want 1", source.closeCount)
	}
	if sink.closeCount != 1 {
		t.Fatalf("audio sink close count = %d, want 1", sink.closeCount)
	}
}

// ATLAS: testEngineWithIncomingCall -- una ENTRANTE 1 a 1 que todavia suena.
// El gemelo de `testEngineWithOutgoingCall` de aqui arriba; la version de grupo
// vive en `engine_group_control_test.go` y esta rama no vale para ella (el
// grupo manda su <accept> en el acto, ver `engine.answer`).
func testEngineWithIncomingCall() (*engine, *Call, *engineCall) {
	c := &Client{log: zerolog.Nop()}
	c.eng = newEngine(c)
	call := &Call{eng: c.eng, id: "CID", peer: peerJID(), phase: CallPhaseRinging}
	m := &engineCall{
		call:      call,
		direction: CallDirectionIncoming,
		from:      peerJID(),
		creator:   creatorJID(),
	}
	c.eng.calls["CID"] = m
	return c.eng, call, m
}

// ATLAS: DESCOLGAR NO MANDA NADA TODAVIA, Y DE AHI CUELGA UNA DECISION ENTERA.
//
// Del 19/09/2026: cuando llama alguien de la agenda de Sharith, Atlas no
// descuelga -- le deja sonar el telefono y le susurra quien es. La pregunta
// obvia era la contraria: dejarlo sonar y descolgar SI el contesta al susurro.
//
// `Answer()` no manda el <accept>: solo lo ARMA (`acceptPending`). El <accept>
// de verdad sale con el PRIMER <mute_v2> del que llama, que entra dentro del
// apreton de manos de la senalizacion, por debajo del segundo. Hasta el
// 30/11/2026 ese era el UNICO camino, y descolgar despues no descolgaba nada:
// el accept no salia nunca y la llamada se quedaba "contestada" sin conectar,
// muda. Por eso la decision de siempre la toma Go con lo que ya sabe.
//
// DESDE EL PARCHE 159 SI SE PUEDE, pero por otro camino: el primer <mute_v2>
// queda apuntado aunque nadie haya contestado, y un `Answer()` que llega
// DESPUES manda el accept en el acto (`TestAnswerTrasElMuteV2AceptaEnElActo`).
// Lo que este test sigue sosteniendo es la otra mitad: un `Answer()` ANTES
// del <mute_v2> -- el camino de siempre -- no manda nada todavia, solo arma.
func TestInboundAnswerOnlyArmsTheDeferredAccept(t *testing.T) {
	eng, call, m := testEngineWithIncomingCall()
	var enviados []waBinary.Node
	eng.sendCallNode = func(_ context.Context, node waBinary.Node) error {
		enviados = append(enviados, node)
		return nil
	}

	if err := call.Answer(); err != nil {
		t.Fatalf("Answer: %v", err)
	}
	if len(enviados) != 0 {
		t.Fatalf("Answer sent %d node(s), want 0: the <accept> must stay "+
			"deferred until the caller's <mute_v2>", len(enviados))
	}

	eng.mu.Lock()
	armed := m.acceptPending
	eng.mu.Unlock()
	if !armed {
		t.Fatal("Answer did not arm acceptPending: nothing would ever send " +
			"the deferred <accept>")
	}
	if got := call.State(); got != CallPhaseConnecting {
		t.Fatalf("phase = %d, want connecting (%d)", got, CallPhaseConnecting)
	}
}

// ATLAS: Y SIN `Answer()`, UN <mute_v2> NO ACEPTA NADA.
//
// La otra mitad del mismo contrato: el <mute_v2> del que llama entra igual en
// una llamada que Atlas decidio DEJAR SONAR, y ahi no puede aceptar nada por su
// cuenta -- si lo hiciera, la llamada que Sharith eligio coger el se la
// quedaria Atlas. Lo que decide es la marca que dejo `Answer()`, no el stanza.
func TestMuteV2WithoutAnswerAcceptsNothing(t *testing.T) {
	eng, call, _ := testEngineWithIncomingCall()
	var enviados []waBinary.Node
	eng.sendCallNode = func(_ context.Context, node waBinary.Node) error {
		enviados = append(enviados, node)
		return nil
	}

	nodo := &waBinary.Node{
		Tag:   "call",
		Attrs: waBinary.Attrs{"from": peerJID()},
		Content: []waBinary.Node{{
			Tag: "mute_v2",
			Attrs: waBinary.Attrs{
				"call-id":      call.ID(),
				"mute-state":   "0",
				"call-creator": creatorJID(),
			},
		}},
	}
	if eng.onCallRaw(nodo) {
		t.Fatal("onCallRaw claimed to have handled the mute_v2 of a call " +
			"nobody answered")
	}
	if len(enviados) != 0 {
		t.Fatalf("mute_v2 sent %d node(s) without an Answer, want 0", len(enviados))
	}
}

// muteV2DePrueba es el <mute_v2> del que llama tal como llega, con `from` y
// `call-creator` propios para poder ver que el accept tardio usa ESOS.
func muteV2DePrueba(callID string, desde, creador types.JID) *waBinary.Node {
	return &waBinary.Node{
		Tag:   "call",
		Attrs: waBinary.Attrs{"from": desde},
		Content: []waBinary.Node{{
			Tag: "mute_v2",
			Attrs: waBinary.Attrs{
				"call-id":      callID,
				"mute-state":   "0",
				"call-creator": creador,
			},
		}},
	}
}

// aceptacionDePrueba es una llamada al gancho del accept, con sus datos.
type aceptacionDePrueba struct {
	callID      string
	to, creator types.JID
}

// apuntarAceptaciones cambia el gancho del accept por uno que apunta: con el
// de verdad (`sendAccept`) un test sin cliente de whatsmeow revienta. `fallo`
// es lo que devuelve, como si el <accept> no hubiera salido.
func apuntarAceptaciones(eng *engine, fallo ...error) *[]aceptacionDePrueba {
	hechas := &[]aceptacionDePrueba{}
	eng.aceptarYa = func(callID string, to, creator types.JID) error {
		*hechas = append(*hechas, aceptacionDePrueba{callID, to, creator})
		if len(fallo) > 0 {
			return fallo[0]
		}
		return nil
	}
	return hechas
}

// ATLAS (30/11/2026, parche 159). CONTESTAR UNA LLAMADA QUE SE DEJO SONAR.
//
// En modo personal Atlas deja sonar y le avisa al dueno; si el dice
// "contestale" con el telefono todavia sonando, Atlas tiene que poder
// cogerla. Para entonces el primer <mute_v2> ya paso hace rato y no vuelve,
// asi que el accept tiene que salir del propio `Answer()`, con el `from` y el
// `call-creator` de ese stanza.
//
// SE VE ROJA quitando el apunte del primer <mute_v2> en `onCallRaw`, o el
// accept en el acto de `answer`.
func TestAnswerTrasElMuteV2AceptaEnElActo(t *testing.T) {
	eng, call, _ := testEngineWithIncomingCall()
	var enviados []waBinary.Node
	eng.sendCallNode = func(_ context.Context, node waBinary.Node) error {
		enviados = append(enviados, node)
		return nil
	}
	hechas := apuntarAceptaciones(eng)
	desde := types.JID{User: "333333333333333", Server: types.HiddenUserServer, Device: 7}
	creador := types.JID{User: "444444444444444", Server: types.HiddenUserServer, Device: 9}

	// Suena y nadie contesta: el <mute_v2> pasa sin aceptar nada.
	if eng.onCallRaw(muteV2DePrueba(call.ID(), desde, creador)) {
		t.Fatal("onCallRaw dijo haberse ocupado del mute_v2 de una llamada sin contestar")
	}
	if len(enviados) != 0 || len(*hechas) != 0 {
		t.Fatalf("sin Answer el mute_v2 mando %d nodo(s) y acepto %d vez/veces; se esperaban 0 y 0",
			len(enviados), len(*hechas))
	}

	// El dueno pide cogerla: el accept sale YA, una sola vez, con lo del stanza.
	if err := call.Answer(); err != nil {
		t.Fatalf("Answer: %v", err)
	}
	if len(*hechas) != 1 {
		t.Fatalf("el Answer tardio acepto %d vez/veces, se esperaba 1", len(*hechas))
	}
	h := (*hechas)[0]
	if h.callID != call.ID() || h.to != desde || h.creator != creador {
		t.Fatalf("accept con %+v; se esperaba call %s, to %v, creator %v (los del mute_v2)",
			h, call.ID(), desde, creador)
	}
	if got := call.State(); got != CallPhaseConnecting {
		t.Fatalf("phase = %d, want connecting (%d)", got, CallPhaseConnecting)
	}
}

// ATLAS (30/11/2026, parche 159). Y EL CAMINO DE SIEMPRE SIGUE IGUAL: un
// `Answer()` ANTES del <mute_v2> no acepta nada hasta que el stanza llega, y
// entonces acepta UNA vez. Es la garantia de que el apunte nuevo no adelanta
// el accept de las llamadas que Atlas coge al sonar.
func TestAnswerAntesDelMuteV2EsperaAlStanza(t *testing.T) {
	eng, call, _ := testEngineWithIncomingCall()
	eng.sendCallNode = func(_ context.Context, node waBinary.Node) error { return nil }
	hechas := apuntarAceptaciones(eng)

	if err := call.Answer(); err != nil {
		t.Fatalf("Answer: %v", err)
	}
	if len(*hechas) != 0 {
		t.Fatalf("Answer acepto %d vez/veces antes del mute_v2, se esperaba 0", len(*hechas))
	}
	eng.onCallRaw(muteV2DePrueba(call.ID(), peerJID(), creatorJID()))
	if len(*hechas) != 1 {
		t.Fatalf("con el mute_v2 se acepto %d vez/veces, se esperaba 1", len(*hechas))
	}
	h := (*hechas)[0]
	if h.callID != call.ID() || h.to != peerJID() || h.creator != creatorJID() {
		t.Fatalf("accept con %+v; se esperaba call %s y los JID del mute_v2", h, call.ID())
	}
}

// ATLAS (30/11/2026, parche 159, segunda vuelta). Y SI EL ACCEPT TARDIO NO SALE,
// `Answer()` LO DICE.
//
// Antes devolvia nil aunque el <accept> no hubiera salido, y el integrador daba
// por cogida una llamada que no lo estaba: Atlas "en la llamada", muda. Ahora
// devuelve el error, y la llamada queda DESARMADA: el siguiente <mute_v2> del que
// llama (un cambio de micro mientras suena) no puede aceptarla a espaldas de
// quien ya sabe que fallo y la devolvio a sonar.
//
// SE VE ROJA volviendo a tirar el error de `aceptar` en `answer`, o dejando
// `acceptPending` armado tras el fallo.
func TestAnswerTardioQueNoSaleDevuelveElError(t *testing.T) {
	eng, call, m := testEngineWithIncomingCall()
	eng.sendCallNode = func(_ context.Context, node waBinary.Node) error { return nil }
	fallo := errors.New("no salio")
	hechas := apuntarAceptaciones(eng, fallo)

	eng.onCallRaw(muteV2DePrueba(call.ID(), peerJID(), creatorJID()))
	if err := call.Answer(); !errors.Is(err, fallo) {
		t.Fatalf("Answer devolvio %v con el accept sin salir; se esperaba el error del envio", err)
	}
	if len(*hechas) != 1 {
		t.Fatalf("se intento aceptar %d vez/veces, se esperaba 1", len(*hechas))
	}
	eng.mu.Lock()
	armado := m.acceptPending
	eng.mu.Unlock()
	if armado {
		t.Fatal("tras un Answer fallido la llamada sigue armada: el proximo mute_v2 la aceptaria solo")
	}
	eng.onCallRaw(muteV2DePrueba(call.ID(), peerJID(), creatorJID()))
	if len(*hechas) != 1 {
		t.Fatalf("un mute_v2 despues del fallo volvio a aceptar (%d intentos)", len(*hechas))
	}
}

// ATLAS (30/11/2026, parche 159). Un `sendAccept` sobre una llamada que ya no
// existe es un error, no un "ya estaba": no hay nada que aceptar. Es lo que
// llega cuando el final de la llamada cae entre `Answer()` y el envio.
func TestSendAcceptDeUnaLlamadaQueNoExisteEsUnError(t *testing.T) {
	eng, _, _ := testEngineWithIncomingCall()
	if err := eng.sendAccept("NO-EXISTE", peerJID(), creatorJID()); err == nil {
		t.Fatal("sendAccept de una llamada que no existe devolvio nil")
	}
}

// ATLAS (19/09/2026). LA OFERTA QUE SE REPITE MIENTRAS EL TELEFONO SUENA.
//
// WhatsApp REPITE el <offer> mientras la llamada suena. Hasta hoy cada
// repeticion construia un `Call` nuevo y lo ponia en el sitio del anterior, y
// como `finishCall` -- el UNICO que dispara `OnEnd` -- lee ese sitio, el
// `OnEnd` del `Call` que el integrador si cableo no se llamaba jamas. Con la
// decision del 19/09 eso es lo peor que puede pasar: el integrador suelta su
// "llamada en curso" precisamente en ese `OnEnd`, asi que se le quedaba puesta
// para siempre y a partir de ahi descartaba TODAS las entrantes -- el telefono
// suena, nadie contesta y nadie se entera.
//
// `llamadaSonando` deja el motor como lo deja una oferta ya cableada: un `Call`
// registrado en fase Ringing con su `OnEnd` enganchado.
func llamadaSonando(t *testing.T, callID string) (*engine, *Call, *[]string) {
	t.Helper()
	c := &Client{}
	c.eng = newEngine(c)
	call := &Call{eng: c.eng, id: callID, peer: peerJID(), phase: CallPhaseRinging}
	finales := &[]string{}
	call.OnEnd(func(motivo string) { *finales = append(*finales, motivo) })
	c.eng.calls[callID] = &engineCall{
		call:      call,
		direction: CallDirectionIncoming,
		from:      peerJID(),
		creator:   creatorJID(),
	}
	return c.eng, call, finales
}

func TestAtlasOfertaRepetidaNoPisaLaLlamadaViva(t *testing.T) {
	eng, original, finales := llamadaSonando(t, "REPE")

	entrantes := 0
	eng.c.OnIncomingCall(func(*Call) { entrantes++ })

	// Una repeticion de verdad: fecha de ahora y su propio <enc>, que es como
	// llegan. El guardia tiene que descartarla ANTES de descifrar -- aqui no
	// hay cliente de whatsmeow, asi que llegar al descifrado se nota.
	rep := ofertaDePrueba(0)
	rep.CallID = "REPE"
	rep.Data.Content = []waBinary.Node{{
		Tag: "enc", Attrs: waBinary.Attrs{"type": "msg"}, Content: []byte("no importa"),
	}}
	eng.onOffer(rep)

	m := eng.lookup("REPE")
	if m == nil {
		t.Fatal("la repeticion borro la llamada que estaba sonando")
	}
	if m.call != original {
		t.Fatal("la repeticion piso el Call original: su OnEnd se queda sin dueño")
	}
	if entrantes != 0 {
		t.Fatalf("la repeticion se anuncio %d vez/veces como llamada nueva", entrantes)
	}

	// Y lo que de verdad importa: cuando la llamada se agota, el `OnEnd` que
	// suena es el del `Call` que el integrador cableo.
	eng.finishCall("REPE", "timeout")
	if len(*finales) != 1 || (*finales)[0] != "timeout" {
		t.Fatalf("el OnEnd del Call original sono %v; se esperaba [timeout] exactamente una vez", *finales)
	}
}

func TestAtlasOfertaDeFinCierraLaLlamadaViva(t *testing.T) {
	eng, _, finales := llamadaSonando(t, "FIN")

	perdidas := make(chan string, 4)
	eng.c.OnMissedCall(func(_ types.JID, _, motivo string, _ time.Time) { perdidas <- motivo })

	// El aviso de "ya se acabo" llega con forma de oferta. Si se descarta sin
	// mas, la llamada viva se queda registrada y su OnEnd no suena nunca.
	fin := ofertaDePrueba(0)
	fin.CallID = "FIN"
	fin.Data.Attrs["is_call_ended"] = "1"
	fin.Data.Attrs["terminate_reason"] = "accepted_elsewhere"
	eng.onOffer(fin)

	if len(*finales) != 1 || (*finales)[0] != "accepted_elsewhere" {
		t.Fatalf("el OnEnd de la llamada viva sono %v; se esperaba [accepted_elsewhere]", *finales)
	}
	if eng.lookup("FIN") != nil {
		t.Fatal("la llamada terminada sigue registrada en el motor")
	}

	// Y el <terminate> que llegue despues NO cuenta el final una segunda vez.
	eng.onTerminate("FIN", "timeout")
	if len(*finales) != 1 {
		t.Fatalf("el final se conto dos veces: %v", *finales)
	}

	select {
	case motivo := <-perdidas:
		t.Fatalf("se aviso de una perdida (%s) por una llamada que este motor SI tenia cableada", motivo)
	default:
	}
}

// ---------------------------------------------------------------------------
// ATLAS: LA MITAD DEL QUE LLAMA.
//
// Lo que paso de verdad en una saliente real (motor.log del VPS): el <ack> de
// la oferta trajo tres relays, ninguno FNA -- mia3c02, atl3c02 y lga3c02 -- y
// Atlas monto el medio en atl3c02 en el acto, por la regla de siempre (el
// primer no-FNA con auth_token_id). El telefono llamado mando su <preaccept> y
// tres <relaylatency>: mia3c02 34 ms, mia3c01 (con `xlatency`, 54) y lga3c02
// 64; atl3c02 ni lo probo. Atlas no contesto ninguna, no mando su <transport>
// ni su <mute_v2>, el otro acepto y a los 30 s corto con `timeout`.
// ---------------------------------------------------------------------------

// bytesDeRelay son los 6 bytes (IPv4+puerto) de un <te>/<te2>.
func bytesDeRelay(a, b, c, d byte, puerto uint16) []byte {
	return []byte{a, b, c, d, byte(puerto >> 8), byte(puerto)}
}

var (
	teMia3c02 = []byte{0x9d, 0xf0, 0x0e, 0x33, 0x0d, 0x96} // el de la sonda real
	teAtl3c02 = bytesDeRelay(57, 144, 79, 57, 3478)        // «connecting … 57.144.79.57:3478»
	teLga3c02 = []byte{0x9d, 0xf0, 0xf1, 0x3e, 0x0d, 0x96}
	teMia3c01 = []byte{0x39, 0x90, 0x17, 0x36, 0x0d, 0x96}
)

// ackDeSalienteReal es el <ack class="call" type="offer"> con el <relay> de la
// saliente real: tres relays sin FNA, y mia3c02 sin auth_token_id, que es
// por lo que la regla de siempre se iba a atl3c02.
func ackDeSalienteReal(callID string) *waBinary.Node {
	te2 := func(nombre, token, auth string, ab []byte) waBinary.Node {
		return waBinary.Node{Tag: "te2", Attrs: waBinary.Attrs{
			"relay_name": nombre, "token_id": token, "auth_token_id": auth, "relay_id": "1",
		}, Content: ab}
	}
	return &waBinary.Node{
		Tag:   "ack",
		Attrs: waBinary.Attrs{"class": "call", "type": "offer", "from": peerJID()},
		Content: []waBinary.Node{{
			Tag:   "relay",
			Attrs: waBinary.Attrs{"call-id": callID, "call-creator": creatorJID()},
			Content: []waBinary.Node{
				{Tag: "key", Content: []byte("clave-del-relay")},
				{Tag: "token", Attrs: waBinary.Attrs{"id": "0"}, Content: []byte("token-0")},
				{Tag: "token", Attrs: waBinary.Attrs{"id": "1"}, Content: []byte("token-1")},
				{Tag: "token", Attrs: waBinary.Attrs{"id": "2"}, Content: []byte("token-2")},
				te2("mia3c02", "0", "0", teMia3c02),
				te2("atl3c02", "1", "1", teAtl3c02),
				te2("lga3c02", "2", "2", teLga3c02),
			},
		}},
	}
}

// sondaDelOtro es una <relaylatency> del otro con un solo <te>, como llegan.
// `atributo` es "latency" o "xlatency".
func sondaDelOtro(callID, relay, atributo string, ms uint32, ab []byte) *events.CallRelayLatency {
	ev := &events.CallRelayLatency{}
	ev.CallID, ev.From, ev.CallCreator = callID, peerJID(), creatorJID()
	ev.Data = &waBinary.Node{
		Tag:   "relaylatency",
		Attrs: waBinary.Attrs{"call-id": callID, "call-creator": creatorJID()},
		Content: []waBinary.Node{{
			Tag:     "te",
			Attrs:   waBinary.Attrs{atributo: signaling.EncodeLatency(ms), "relay_name": relay},
			Content: ab,
		}},
	}
	return ev
}

// salienteConEnvios es una saliente 1 a 1 recien ofrecida (con su callKey, sin
// relay todavia) que apunta todo lo que manda y en que relay arrancaria el
// medio, sin abrir UDP ni DTLS.
type salienteConEnvios struct {
	eng      *engine
	call     *Call
	m        *engineCall
	mu       sync.Mutex
	enviados []waBinary.Node
	medios   chan string // un nombre de relay por cada arranque del medio
}

func nuevaSalienteConEnvios(t *testing.T) *salienteConEnvios {
	t.Helper()
	c := &Client{log: zerolog.Nop()}
	c.eng = newEngine(c)
	call := &Call{eng: c.eng, id: "CID", peer: peerJID(), phase: CallPhaseCalling}
	m := &engineCall{
		call:      call,
		direction: CallDirectionOutgoing,
		from:      peerJID(),
		creator:   creatorJID(),
		callKey:   make([]byte, 32),
		selfLID:   creatorJID().String(),
		peerLID:   peerJID().String(),
		// Como `placeCall`: los aparatos para los que se cifro la oferta.
		aparatosDeLaOferta: aparatosDePrueba(),
	}
	c.eng.calls["CID"] = m
	s := &salienteConEnvios{eng: c.eng, call: call, m: m, medios: make(chan string, 4)}
	c.eng.sendCallNode = func(_ context.Context, node waBinary.Node) error {
		s.mu.Lock()
		s.enviados = append(s.enviados, node)
		s.mu.Unlock()
		return nil
	}
	c.eng.lanzarMedio = func(_ context.Context, _ string, _ *Call, _ []byte, _, _ string,
		_ *relayData, ep *relayEndpoint, _ bool) error {
		nombre := "(ninguno)"
		if ep != nil {
			nombre = ep.relayName
		}
		s.medios <- nombre
		return nil
	}
	return s
}

// aparatosDePrueba son dos aparatos del otro: el principal y uno enlazado.
func aparatosDePrueba() []types.JID {
	enlazado := peerJID()
	enlazado.Device = 5
	return []types.JID{peerJID(), enlazado}
}

// comprobarDestino mira que una <relaylatency> del llamante lleve el
// <destination> con los aparatos de la oferta (y la del que recibe, ninguno).
func comprobarDestino(t *testing.T, a waBinary.Node, quiero []types.JID) {
	t.Helper()
	d := findChild(&a, "destination")
	if len(quiero) == 0 {
		if d != nil {
			t.Fatalf("<relaylatency> %v salio con <destination>; el que recibe no lo lleva", a.Attrs)
		}
		return
	}
	if d == nil {
		t.Fatalf("<relaylatency> %v salio sin <destination>; la del llamante lo lleva (RelayLatencyParams.Devices)", a.Attrs)
	}
	tos := d.GetChildren()
	if len(tos) != len(quiero) {
		t.Fatalf("<destination> con %d aparatos; se esperaban %d", len(tos), len(quiero))
	}
	for i, to := range tos {
		if to.Tag != "to" || to.AttrGetter().JID("jid") != quiero[i] {
			t.Fatalf("<destination> %d = <%s %v>; se esperaba <to jid=%s>", i, to.Tag, to.Attrs, quiero[i])
		}
	}
}

// envios devuelve, en orden, la accion (primer hijo) de cada stanza mandado.
func (s *salienteConEnvios) envios() []waBinary.Node {
	s.mu.Lock()
	defer s.mu.Unlock()
	return accionesDe(s.enviados)
}

// accionesDe devuelve la accion (primer hijo) de cada stanza.
func accionesDe(nodos []waBinary.Node) []waBinary.Node {
	acciones := make([]waBinary.Node, 0, len(nodos))
	for _, n := range nodos {
		if kids := n.GetChildren(); len(kids) > 0 {
			acciones = append(acciones, kids[0])
		}
	}
	return acciones
}

// votos devuelve, de lo mandado, relay -> latencia en ms de cada <relaylatency>
// y relay -> los bytes de su <te>. Votar dos veces por el mismo relay es fallo.
func votos(t *testing.T, acciones []waBinary.Node) (map[string]uint32, map[string][]byte) {
	t.Helper()
	ms, bytes := map[string]uint32{}, map[string][]byte{}
	for _, a := range acciones {
		if a.Tag != "relaylatency" {
			continue
		}
		te := a.GetChildren()[0]
		nombre := te.AttrGetter().String("relay_name")
		if _, repetido := ms[nombre]; repetido {
			t.Fatalf("se voto dos veces por %s", nombre)
		}
		ms[nombre] = decodeLatency(te.AttrGetter().String("latency"))
		bytes[nombre], _ = te.Content.([]byte)
	}
	return ms, bytes
}

func contarTags(acciones []waBinary.Node, tag string) int {
	n := 0
	for _, a := range acciones {
		if a.Tag == tag {
			n++
		}
	}
	return n
}

func tagsDe(acciones []waBinary.Node) []string {
	tags := make([]string, 0, len(acciones))
	for _, a := range acciones {
		tags = append(tags, a.Tag+"("+a.AttrGetter().OptionalString("transport-message-type")+")")
	}
	return tags
}

// cambiarPlazos deja las esperas de la saliente como las quiere la prueba.
func cambiarPlazos(t *testing.T, ventana, plazo time.Duration) {
	t.Helper()
	antesVentana, antesPlazo := ventanaDeSondas, plazoSinSondas
	ventanaDeSondas, plazoSinSondas = ventana, plazo
	t.Cleanup(func() { ventanaDeSondas, plazoSinSondas = antesVentana, antesPlazo })
}

func esperarMedio(t *testing.T, s *salienteConEnvios, plazo time.Duration) string {
	t.Helper()
	select {
	case relay := <-s.medios:
		return relay
	case <-time.After(plazo):
		t.Fatal("el medio no arranco")
		return ""
	}
}

// comprobarTransportTipo1 mira que sea el <transport> de un llamante real:
// tipo 1, ronda 1 y <net medium=2 protocol=0/>, sin <te>.
func comprobarTransportTipo1(t *testing.T, a waBinary.Node) {
	t.Helper()
	ag := a.AttrGetter()
	if a.Tag != "transport" || ag.OptionalString("transport-message-type") != "1" ||
		ag.OptionalString("p2p-cand-round") != "1" || ag.OptionalString("call-id") != "CID" ||
		ag.OptionalJIDOrEmpty("call-creator") != creatorJID() {
		t.Fatalf("<%s %v>; se esperaba transport tipo 1, p2p-cand-round 1, call-id CID y call-creator nuestro", a.Tag, a.Attrs)
	}
	kids := a.GetChildren()
	if len(kids) != 1 || kids[0].Tag != "net" || kids[0].Attrs["medium"] != "2" || kids[0].Attrs["protocol"] != "0" {
		t.Fatalf("<transport> lleva %v; se esperaba solo <net medium=2 protocol=0/>", kids)
	}
}

func comprobarMuteV2(t *testing.T, a waBinary.Node) {
	t.Helper()
	ag := a.AttrGetter()
	if a.Tag != "mute_v2" || ag.OptionalString("mute-state") != "0" || ag.OptionalString("call-id") != "CID" ||
		ag.OptionalJIDOrEmpty("call-creator") != creatorJID() {
		t.Fatalf("<%s %v>; se esperaba mute_v2 con mute-state 0, call-id CID y call-creator nuestro", a.Tag, a.Attrs)
	}
}

// EL CASO REAL, ENTERO. El medio y el voto van al relay que el otro declara
// mas rapido (mia3c02), no al que tocaba a ciegas (atl3c02); las sondas se
// contestan con 5 ms el nuestro y 250 los demas, con sus 6 bytes y con el
// <destination> del llamante; se manda una propia por el relay del <ack> que el
// otro no sondeo; y tras su <accept> salen UNA vez nuestro <transport> tipo 1,
// nuestro <mute_v2> y la segunda ronda de <relaylatency>, en ese orden.
//
// SE VE ROJA con la foto de antes: el medio arranca con el <ack> en atl3c02 y
// no sale ningun stanza.
func TestSalienteRealMontaYVotaElRelayMasRapidoDelOtro(t *testing.T) {
	cambiarPlazos(t, 30*time.Millisecond, time.Hour)
	s := nuevaSalienteConEnvios(t)

	s.eng.onCallAck(ackDeSalienteReal("CID"))
	select {
	case relay := <-s.medios:
		t.Fatalf("el medio arranco con el <ack> en %s, antes de oir al otro", relay)
	case <-time.After(60 * time.Millisecond):
	}
	s.eng.onPreAccept(&events.CallPreAccept{BasicCallMeta: types.BasicCallMeta{CallID: "CID", From: peerJID()}})
	if got := s.call.State(); got != CallPhaseRinging {
		t.Fatalf("tras el preaccept fase = %d, want Ringing", got)
	}
	s.eng.onRelayLatency(sondaDelOtro("CID", "mia3c02", "latency", 34, teMia3c02))
	s.eng.onRelayLatency(sondaDelOtro("CID", "mia3c01", "xlatency", 54, teMia3c01))
	s.eng.onRelayLatency(sondaDelOtro("CID", "lga3c02", "latency", 64, teLga3c02))
	if n := len(s.envios()); n != 0 {
		t.Fatalf("se contestaron %d sondas antes de decidir el relay", n)
	}

	if relay := esperarMedio(t, s, 2*time.Second); relay != "mia3c02" {
		t.Fatalf("el medio se monto en %s; el otro declaro mia3c02 el mas rapido", relay)
	}
	s.eng.mu.Lock()
	delMedio := s.m.relayDelMedio
	s.eng.mu.Unlock()
	if delMedio != "mia3c02" {
		t.Fatalf("relayDelMedio = %q: lo votado y lo montado se descuadran", delMedio)
	}

	// El voto sale del mismo reloj que arranca el medio, justo detras.
	for fin := time.Now().Add(2 * time.Second); len(s.envios()) < 4 && time.Now().Before(fin); {
		time.Sleep(5 * time.Millisecond)
	}
	ms, bytes := votos(t, s.envios())
	quiero := map[string]uint32{"mia3c02": 5, "mia3c01": 250, "lga3c02": 250, "atl3c02": 250}
	if len(ms) != len(quiero) {
		t.Fatalf("votos = %v; se esperaba %v", ms, quiero)
	}
	for relay, latencia := range quiero {
		if ms[relay] != latencia {
			t.Fatalf("voto por %s = %d ms; se esperaba %d (votos %v)", relay, ms[relay], latencia, ms)
		}
	}
	for relay, ab := range map[string][]byte{"mia3c02": teMia3c02, "atl3c02": teAtl3c02, "lga3c02": teLga3c02, "mia3c01": teMia3c01} {
		if string(bytes[relay]) != string(ab) {
			t.Fatalf("el <te> de %s lleva %x; se esperaban sus 6 bytes %x", relay, bytes[relay], ab)
		}
	}
	// Atlas es el que LLAMA: sus <relaylatency> llevan <destination> con los
	// aparatos de la oferta (`RelayLatencyParams.Devices`: solo la omite el
	// que recibe). Lo que se vio en una entrante real sin <destination> es como
	// LLEGA, despues de que el servidor la reparta: no dice como sale.
	for _, a := range s.envios() {
		if a.Tag == "relaylatency" {
			comprobarDestino(t, a, aparatosDePrueba())
		}
	}

	acepta := &events.CallAccept{
		BasicCallMeta: types.BasicCallMeta{CallID: "CID", From: peerJID(), CallCreator: creatorJID()},
		Data: &waBinary.Node{Tag: "accept", Content: []waBinary.Node{
			{Tag: "audio", Attrs: waBinary.Attrs{"enc": "opus", "rate": "16000"}},
			{Tag: "net", Attrs: waBinary.Attrs{"medium": "2"}},
		}},
	}
	antes := len(s.envios())
	s.eng.onAccept(acepta)
	s.eng.onAccept(acepta)
	tras := s.envios()[antes:]
	if len(tras) != 5 {
		t.Fatalf("tras el accept salio %v; se esperaba un <transport>, un <mute_v2> y la segunda ronda (3), una vez", tagsDe(tras))
	}
	comprobarTransportTipo1(t, tras[0])
	comprobarMuteV2(t, tras[1])
	// La segunda ronda del llamante, como en una entrante real tras el accept: una por
	// relay del <ack> (mia3c01 no vino en el), 5 el del medio y 250 el resto.
	ms, bytes = votos(t, tras[2:])
	if len(ms) != 3 || ms["mia3c02"] != 5 || ms["atl3c02"] != 250 || ms["lga3c02"] != 250 {
		t.Fatalf("segunda ronda = %v; se esperaba mia3c02=5, atl3c02=250 y lga3c02=250", ms)
	}
	for relay, ab := range map[string][]byte{"mia3c02": teMia3c02, "atl3c02": teAtl3c02, "lga3c02": teLga3c02} {
		if string(bytes[relay]) != string(ab) {
			t.Fatalf("en la segunda ronda el <te> de %s lleva %x; se esperaban %x", relay, bytes[relay], ab)
		}
	}
	for _, a := range tras[2:] {
		comprobarDestino(t, a, aparatosDePrueba())
	}
	select {
	case relay := <-s.medios:
		t.Fatalf("el accept volvio a arrancar el medio (%s)", relay)
	default:
	}
}

// SIN SONDAS DEL OTRO, EL <accept> CIERRA LA ESPERA: el medio arranca con la
// regla de siempre (atl3c02) y se le dice al otro donde estamos, con una
// <relaylatency> propia por cada relay del <ack> (5 el nuestro, 250 el resto),
// ANTES del <transport> y el <mute_v2>.
func TestSalienteSinSondasArrancaConElAcceptYDiceDondeEsta(t *testing.T) {
	cambiarPlazos(t, time.Hour, time.Hour)
	s := nuevaSalienteConEnvios(t)
	s.eng.onCallAck(ackDeSalienteReal("CID"))

	s.eng.onAccept(&events.CallAccept{
		BasicCallMeta: types.BasicCallMeta{CallID: "CID", From: peerJID()},
		Data:          &waBinary.Node{Tag: "accept"},
	})
	if relay := esperarMedio(t, s, 2*time.Second); relay != "atl3c02" {
		t.Fatalf("sin sondas el medio se monto en %s; tocaba la regla de siempre (atl3c02)", relay)
	}
	acciones := s.envios()
	if len(acciones) != 8 {
		t.Fatalf("secuencia = %v; se esperaban 3 relaylatency, transport, mute_v2 y otras 3 relaylatency", tagsDe(acciones))
	}
	for _, ronda := range [][]waBinary.Node{acciones[:3], acciones[5:]} {
		ms, _ := votos(t, ronda)
		if len(ms) != 3 || ms["atl3c02"] != 5 || ms["mia3c02"] != 250 || ms["lga3c02"] != 250 {
			t.Fatalf("votos propios = %v; se esperaba atl3c02=5 y los otros dos a 250", ms)
		}
	}
	comprobarTransportTipo1(t, acciones[3])
	comprobarMuteV2(t, acciones[4])
}

// Y SI EL OTRO NO SONDEA, NI ACEPTA TODAVIA, EL PLAZO DESDE SU <preaccept>
// ARRANCA EL MEDIO CON LA REGLA DE SIEMPRE.
func TestSalientePlazoSinSondasTrasElPreaccept(t *testing.T) {
	cambiarPlazos(t, time.Hour, 30*time.Millisecond)
	s := nuevaSalienteConEnvios(t)
	s.eng.onCallAck(ackDeSalienteReal("CID"))
	s.eng.onPreAccept(&events.CallPreAccept{BasicCallMeta: types.BasicCallMeta{CallID: "CID", From: peerJID()}})

	if relay := esperarMedio(t, s, 2*time.Second); relay != "atl3c02" {
		t.Fatalf("pasado el plazo el medio se monto en %s; tocaba atl3c02", relay)
	}
}

// CON EL RELAY YA DECIDIDO, CADA SONDA DEL OTRO SE CONTESTA EN EL ACTO con el
// voto de la entrante: 5 ms el nuestro, 250 los demas, con sus 6 bytes.
//
// SE VE ROJA con la foto de antes: `onRelayLatency` se salia en las salientes.
func TestSalienteContestaLasSondasDelOtro(t *testing.T) {
	eng, call := testEngineWithOutgoingCall()
	m := eng.calls[call.ID()]
	m.started = true
	m.relayDelMedio = "mia3c02"
	var enviados []waBinary.Node
	eng.sendCallNode = func(_ context.Context, node waBinary.Node) error {
		enviados = append(enviados, node)
		return nil
	}

	eng.onRelayLatency(sondaDelOtro(call.ID(), "mia3c02", "latency", 34, teMia3c02))
	eng.onRelayLatency(sondaDelOtro(call.ID(), "lga3c02", "latency", 64, teLga3c02))

	if len(enviados) != 2 {
		t.Fatalf("se mandaron %d stanzas; cada sonda se contesta con una <relaylatency>", len(enviados))
	}
	for i, quiero := range []struct {
		relay string
		ms    uint32
		ab    []byte
	}{{"mia3c02", 5, teMia3c02}, {"lga3c02", 250, teLga3c02}} {
		n := enviados[i]
		if n.Attrs["to"] != peerJID() {
			t.Fatalf("la respuesta %d va a %v; tenia que ir al otro", i, n.Attrs["to"])
		}
		rl := n.GetChildren()[0]
		te := rl.GetChildren()[0]
		got := decodeLatency(te.AttrGetter().String("latency"))
		ab, _ := te.Content.([]byte)
		if rl.Tag != "relaylatency" || te.AttrGetter().String("relay_name") != quiero.relay ||
			got != quiero.ms || string(ab) != string(quiero.ab) {
			t.Fatalf("respuesta %d = %s %v %x; se esperaba %s a %d ms con %x",
				i, rl.Tag, te.Attrs, ab, quiero.relay, quiero.ms, quiero.ab)
		}
	}
}

// TRAS EL <accept> DEL OTRO, NUESTRO <transport> TIPO 1 Y NUESTRO <mute_v2>,
// UNA VEZ CADA UNO aunque el accept se repita.
//
// SE VE ROJA con la foto de antes: tras el accept no salia nada.
func TestSalienteMandaTransportYMuteV2TrasElAccept(t *testing.T) {
	eng, call := testEngineWithOutgoingCall()
	eng.calls[call.ID()].started = true
	var enviados []waBinary.Node
	eng.sendCallNode = func(_ context.Context, node waBinary.Node) error {
		enviados = append(enviados, node)
		return nil
	}
	acepta := &events.CallAccept{
		BasicCallMeta: types.BasicCallMeta{CallID: call.ID(), From: peerJID()},
		Data:          &waBinary.Node{Tag: "accept"},
	}
	eng.onAccept(acepta)
	eng.onAccept(acepta)

	acciones := accionesDe(enviados)
	if len(acciones) != 2 {
		t.Fatalf("tras el accept salio %v; se esperaba transport(1) y mute_v2, una vez", tagsDe(acciones))
	}
	for _, n := range enviados {
		if n.Attrs["to"] != peerJID() {
			t.Fatalf("un stanza salio a %v y no al otro", n.Attrs["to"])
		}
	}
	comprobarTransportTipo1(t, acciones[0])
	comprobarMuteV2(t, acciones[1])
}

// EL <transport> TIPO 1 DEL QUE RECIBE SE CONTESTA CON EL TIPO 9, UNA VEZ.
//
// SE VE ROJA con la foto de antes: solo quedaba en el log.
func TestSalienteContestaElTransportDelOtro(t *testing.T) {
	eng, call := testEngineWithOutgoingCall()
	var enviados []waBinary.Node
	eng.sendCallNode = func(_ context.Context, node waBinary.Node) error {
		enviados = append(enviados, node)
		return nil
	}
	transporte := func() *waBinary.Node {
		return &waBinary.Node{
			Tag:   "call",
			Attrs: waBinary.Attrs{"from": peerJID(), "id": "T1"},
			Content: []waBinary.Node{{
				Tag: "transport",
				Attrs: waBinary.Attrs{
					"call-id": call.ID(), "call-creator": creatorJID(),
					"transport-message-type": "1", "p2p-cand-round": "1",
				},
				Content: []waBinary.Node{{Tag: "net", Attrs: waBinary.Attrs{"medium": "2", "protocol": "0"}}},
			}},
		}
	}
	if eng.onCallRaw(transporte()) {
		t.Fatal("onCallRaw dijo haberse ocupado del <transport>: su ack lo manda whatsmeow")
	}
	eng.onCallRaw(transporte())

	if len(enviados) != 1 {
		t.Fatalf("se mandaron %d stanzas; se esperaba un solo <transport> tipo 9", len(enviados))
	}
	tr := enviados[0].GetChildren()[0]
	red := tr.GetChildren()
	if tr.Tag != "transport" || tr.AttrGetter().OptionalString("transport-message-type") != "9" ||
		len(red) != 1 || red[0].Attrs["medium"] != "2" || red[0].Attrs["protocol"] != nil {
		t.Fatalf("respuesta = <%s %v> %v; se esperaba transport tipo 9 con <net medium=2/>", tr.Tag, tr.Attrs, red)
	}
	if enviados[0].Attrs["to"] != peerJID() {
		t.Fatalf("el tipo 9 fue a %v y no al otro", enviados[0].Attrs["to"])
	}
}

// LA DECISION DEL RELAY, SUELTA: en una saliente gana el relay del <ack> que el
// otro declara mas rapido y que se puede usar; una sonda de un relay que no
// esta en el <ack> no cuenta; sin sondas, o en una entrante, la regla de
// siempre.
func TestRelayParaElMedio(t *testing.T) {
	rd := parseRelayData(findRelay(ackDeSalienteReal("CID")))
	if ep := relayParaElMedio(rd, false, nil); ep == nil || ep.relayName != "atl3c02" {
		t.Fatalf("sin sondas = %v; tocaba la regla de siempre (atl3c02)", ep)
	}
	if ep := relayParaElMedio(rd, false, map[string]uint32{"lga3c02": 64, "mia3c02": 34}); ep == nil || ep.relayName != "mia3c02" {
		t.Fatalf("con sondas = %v; tocaba el mas rapido (mia3c02)", ep)
	}
	if ep := relayParaElMedio(rd, false, map[string]uint32{"mia3c01": 1, "lga3c02": 64}); ep == nil || ep.relayName != "lga3c02" {
		t.Fatalf("con una sonda de un relay que no vino en el ack = %v; tocaba lga3c02", ep)
	}
	sinToken := parseRelayData(findRelay(ackDeSalienteReal("CID")))
	sinToken.relayTokens[0] = nil // el token de mia3c02
	if ep := relayParaElMedio(sinToken, false, map[string]uint32{"mia3c02": 34, "lga3c02": 64}); ep == nil || ep.relayName != "lga3c02" {
		t.Fatalf("con mia3c02 sin token = %v; tocaba el siguiente usable (lga3c02)", ep)
	}
	if ep := relayParaElMedio(rd, true, map[string]uint32{"mia3c02": 34}); ep != getMediaRelayEndpoint(rd, true) {
		t.Fatalf("en una entrante las sondas no cuentan: %v", ep)
	}
}

// registroDePrueba recoge las lineas del log de zerolog por un canal.
type registroDePrueba struct{ lineas chan string }

func (r *registroDePrueba) Write(p []byte) (int, error) {
	select {
	case r.lineas <- string(p):
	default:
	}
	return len(p), nil
}

// EL DESGLOSE DEL RELAY TAMBIEN DESPUES DEL <accept>: el de `runMedia` cae
// mientras suena, y la ventana del fallo -- del accept al `timeout` -- se
// quedaba sin foto.
func TestSalienteDesgloseDelRelayTrasElAccept(t *testing.T) {
	antes := fotosTrasElAccept
	fotosTrasElAccept = []time.Duration{10 * time.Millisecond}
	t.Cleanup(func() { fotosTrasElAccept = antes })
	eng, call := testEngineWithOutgoingCall()
	registro := &registroDePrueba{lineas: make(chan string, 64)}
	eng.c.log = zerolog.New(registro)
	m := eng.calls[call.ID()]
	m.started = true
	m.cuentaDelRelay = &cuentaDelRelay{}
	m.cuentaDelRelay.rtp.Add(3)
	eng.sendCallNode = func(context.Context, waBinary.Node) error { return nil }

	eng.onAccept(&events.CallAccept{
		BasicCallMeta: types.BasicCallMeta{CallID: call.ID(), From: peerJID()},
		Data:          &waBinary.Node{Tag: "accept"},
	})
	fin := time.After(2 * time.Second)
	for {
		select {
		case linea := <-registro.lineas:
			if strings.Contains(linea, "desglose del relay tras el accept") {
				if !strings.Contains(linea, `"rtp":3`) {
					t.Fatalf("el desglose tras el accept no trae la cuenta: %s", linea)
				}
				return
			}
		case <-fin:
			t.Fatal("no salio el desglose del relay tras el accept")
		}
	}
}

// LA ENTRANTE SIGUE IGUAL QUE EN UNA ENTRANTE REAL (regresion).
//
// En la unica llamada con audio un telefono real llamo y Atlas: contesto
// sus primeras sondas devolviendole su propia latencia (el medio aun no tenia
// relay), monto el medio en el FNA de la oferta SIN esperar a nada, no contesto
// su <transport> tipo 1 por fuera del accept (el tipo 9 sale de `sendAccept`),
// acepto con su primer <mute_v2> y voto 5/250 cuando volvio a sondear. Atlas,
// el que recibe, no manda ni <transport> tipo 1 ni <mute_v2>.
//
// Con la foto de antes no se puede ni correr: contestaba las sondas por
// `DangerousInternals()` y sin whatsmeow revienta.
func TestEntranteSigueIgualQueLaReal(t *testing.T) {
	eng, call, m := testEngineWithIncomingCall()
	var enviados []waBinary.Node
	eng.sendCallNode = func(_ context.Context, node waBinary.Node) error {
		enviados = append(enviados, node)
		return nil
	}
	medios := make(chan string, 2)
	eng.lanzarMedio = func(_ context.Context, _ string, _ *Call, _ []byte, _, _ string,
		_ *relayData, ep *relayEndpoint, _ bool) error {
		medios <- ep.relayName
		return nil
	}
	hechas := apuntarAceptaciones(eng)
	teFctg := bytesDeRelay(181, 49, 87, 161, 3480)
	teBog := []byte{0x39, 0x91, 0x1d, 0x36, 0x0d, 0x96}

	// 1) Sondas antes de que haya medio: se devuelve su latencia.
	eng.onRelayLatency(sondaDelOtro(call.ID(), "fctg1c03", "latency", 6, teFctg))
	eng.onRelayLatency(sondaDelOtro(call.ID(), "bog2c02", "latency", 23, teBog))
	ms, _ := votos(t, accionesDe(enviados))
	if len(ms) != 2 || ms["fctg1c03"] != 6 || ms["bog2c02"] != 23 {
		t.Fatalf("sin medio, las respuestas = %v; se devolvia su propia latencia (6 y 23)", ms)
	}

	// 2) El medio de la entrante arranca en el FNA de la oferta, sin esperar.
	eng.mu.Lock()
	m.callKey = make([]byte, 32)
	m.relay = &relayData{
		relayKeyASCII: []byte("k"), relayTokens: [][]byte{[]byte("t0"), []byte("t1")},
		endpoints: []relayEndpoint{
			{relayName: "bog2c02", tokenID: 1, authTokenID: 1, te: teBog,
				addresses: []relayAddress{{ipv4: "57.145.29.54", port: 3478}}},
			{relayName: "fctg1c03", tokenID: 0, isFNA: true, te: teFctg,
				addresses: []relayAddress{{ipv4: "181.49.87.161", port: 3480}}},
		},
	}
	eng.mu.Unlock()
	if err := call.Answer(); err != nil {
		t.Fatalf("Answer: %v", err)
	}
	select {
	case relay := <-medios:
		if relay != "fctg1c03" {
			t.Fatalf("la entrante monto el medio en %s; tocaba el FNA (fctg1c03)", relay)
		}
	case <-time.After(2 * time.Second):
		t.Fatal("el medio de la entrante no arranco: no puede esperar sondas")
	}

	// 3) Su <transport> tipo 1 no se contesta por fuera del accept.
	antes := len(enviados)
	eng.onCallRaw(&waBinary.Node{
		Tag:   "call",
		Attrs: waBinary.Attrs{"from": peerJID()},
		Content: []waBinary.Node{{Tag: "transport", Attrs: waBinary.Attrs{
			"call-id": call.ID(), "call-creator": creatorJID(), "transport-message-type": "1", "p2p-cand-round": "1",
		}}},
	})
	if len(enviados) != antes {
		t.Fatalf("en la entrante el <transport> del que llama se contesto por fuera del accept: %v",
			tagsDe(accionesDe(enviados[antes:])))
	}

	// 4) Su primer <mute_v2> acepta, una vez.
	eng.onCallRaw(muteV2DePrueba(call.ID(), peerJID(), creatorJID()))
	if len(*hechas) != 1 {
		t.Fatalf("el primer mute_v2 acepto %d vez/veces, se esperaba 1", len(*hechas))
	}

	// 5) Vuelve a sondear: 5 el nuestro, 250 los demas.
	antes = len(enviados)
	eng.onRelayLatency(sondaDelOtro(call.ID(), "fctg1c03", "latency", 6, teFctg))
	eng.onRelayLatency(sondaDelOtro(call.ID(), "bog2c02", "latency", 23, teBog))
	ms, _ = votos(t, accionesDe(enviados[antes:]))
	if len(ms) != 2 || ms["fctg1c03"] != 5 || ms["bog2c02"] != 250 {
		t.Fatalf("con medio, los votos = %v; se esperaba fctg1c03=5 y bog2c02=250", ms)
	}

	// 6) Y Atlas, el que recibe, no manda nada de lo del llamante.
	todas := accionesDe(enviados)
	if contarTags(todas, "mute_v2") != 0 || contarTags(todas, "transport") != 0 || len(todas) != 4 {
		t.Fatalf("la entrante mando %v; solo tenia que contestar sondas", tagsDe(todas))
	}
	eng.onAccept(&events.CallAccept{BasicCallMeta: types.BasicCallMeta{CallID: call.ID(), From: peerJID()}})
	if len(enviados) != len(todas) {
		t.Fatal("un <accept> recibido en una entrante hizo mandar algo")
	}
	// 7) Las respuestas del que recibe siguen sin <destination>.
	for _, a := range todas {
		comprobarDestino(t, a, nil)
	}
}

// ---------------------------------------------------------------------------
// REVISION: lo que encontro la revision del arreglo.
// ---------------------------------------------------------------------------

// UN RELAY NO SE VOTA DOS VECES. Entre que `maybeStartMedia` da el relay por
// decidido (y suelta e.mu) y `votarComoLlamante` manda las propias, puede
// llegar una sonda: se contesta en el acto, y luego el voto propio no tiene
// que volver a mandar una <relaylatency> por ese mismo relay.
//
// SE VE ROJA con el arreglo sin revisar: salian dos por lga3c02.
func TestSalienteNoVotaDosVecesPorElMismoRelay(t *testing.T) {
	cambiarPlazos(t, time.Hour, time.Hour)
	s := nuevaSalienteConEnvios(t)
	s.eng.onCallAck(ackDeSalienteReal("CID"))
	// El hueco: relay ya decidido, voto propio todavia sin salir.
	s.eng.mu.Lock()
	s.m.sondasCerradas, s.m.started, s.m.relayDelMedio = true, true, "mia3c02"
	s.eng.mu.Unlock()

	s.eng.onRelayLatency(sondaDelOtro("CID", "lga3c02", "latency", 64, teLga3c02))
	s.eng.votarComoLlamante("CID", nil)

	ms, _ := votos(t, s.envios()) // falla si un relay sale dos veces
	if len(ms) != 3 || ms["mia3c02"] != 5 || ms["lga3c02"] != 250 || ms["atl3c02"] != 250 {
		t.Fatalf("votos = %v; se esperaba uno por relay: mia3c02=5, lga3c02=250, atl3c02=250", ms)
	}
}

// EL <transport> NO ADELANTA AL VOTO. Si el reloj de las sondas arranca el
// medio a la vez que llega el <accept>, el voto sale desde el reloj y lo del
// accept desde whatsmeow: el orden tiene que ser igualmente voto -> transport
// -> mute_v2 -> segunda ronda. Aqui el voto se queda parado en su primera
// <relaylatency> mientras entra el <accept>.
//
// SE VE ROJA con el arreglo sin revisar: el transport y el mute_v2 salian
// mientras el voto seguia a medias.
func TestSalienteElTransportNoAdelantaAlVoto(t *testing.T) {
	cambiarPlazos(t, 20*time.Millisecond, time.Hour)
	s := nuevaSalienteConEnvios(t)
	bloqueado, soltar := make(chan struct{}), make(chan struct{})
	var primera sync.Once
	apuntar := s.eng.sendCallNode
	s.eng.sendCallNode = func(ctx context.Context, node waBinary.Node) error {
		if kids := node.GetChildren(); len(kids) > 0 && kids[0].Tag == "relaylatency" {
			esLaPrimera := false
			primera.Do(func() { esLaPrimera = true })
			if esLaPrimera {
				close(bloqueado)
				<-soltar
			}
		}
		return apuntar(ctx, node)
	}

	s.eng.onCallAck(ackDeSalienteReal("CID"))
	s.eng.onRelayLatency(sondaDelOtro("CID", "mia3c02", "latency", 34, teMia3c02))
	select {
	case <-bloqueado:
	case <-time.After(2 * time.Second):
		t.Fatal("el voto no empezo")
	}
	s.eng.onAccept(&events.CallAccept{
		BasicCallMeta: types.BasicCallMeta{CallID: "CID", From: peerJID()},
		Data:          &waBinary.Node{Tag: "accept"},
	})
	close(soltar)

	for fin := time.Now().Add(2 * time.Second); len(s.envios()) < 8 && time.Now().Before(fin); {
		time.Sleep(5 * time.Millisecond)
	}
	got := tagsDe(s.envios())
	quiero := []string{"relaylatency()", "relaylatency()", "relaylatency()", "transport(1)", "mute_v2()",
		"relaylatency()", "relaylatency()", "relaylatency()"}
	if strings.Join(got, " ") != strings.Join(quiero, " ") {
		t.Fatalf("orden = %v; se esperaba %v", got, quiero)
	}
}

// UNA SONDA SIN `latency` (la `xlatency` medida) NO SE DEVUELVE COMO 0 ms.
// Sin relay propio no se contesta (el eco de siempre la declaraba 0 ms, el
// mejor voto posible, para un relay en el que Atlas no esta); con relay
// propio se contesta con el voto (250).
//
// SE VE ROJA con el arreglo sin revisar: salia `latency` 0.
func TestSondaSinLatencyNoSeDevuelveComoCero(t *testing.T) {
	eng, call, m := testEngineWithIncomingCall()
	var enviados []waBinary.Node
	eng.sendCallNode = func(_ context.Context, node waBinary.Node) error {
		enviados = append(enviados, node)
		return nil
	}
	eng.onRelayLatency(sondaDelOtro(call.ID(), "mia3c01", "xlatency", 54, teMia3c01))
	if len(enviados) != 0 {
		ms, _ := votos(t, accionesDe(enviados))
		t.Fatalf("sin relay propio se contesto la sonda `xlatency` con %v", ms)
	}
	eng.mu.Lock()
	m.relayDelMedio = "fctg1c03"
	eng.mu.Unlock()
	eng.onRelayLatency(sondaDelOtro(call.ID(), "mia3c01", "xlatency", 54, teMia3c01))
	ms, _ := votos(t, accionesDe(enviados))
	if len(ms) != 1 || ms["mia3c01"] != 250 {
		t.Fatalf("con relay propio, la sonda `xlatency` = %v; se esperaba mia3c01=250", ms)
	}
}

// UN VOTO RECHAZADO NO TUMBA LA SALIENTE. Las <relaylatency> del llamante van
// ahora con <destination>; si el servidor devolviera un ack de error, se
// queda escrito y la llamada sigue. Un error de otra cosa (la oferta) sigue
// acabando con ella, como siempre.
//
// SE VE ROJA con el arreglo sin revisar: la llamada acababa con
// `server:400`.
func TestSalienteUnVotoRechazadoNoTumbaLaLlamada(t *testing.T) {
	ackDeError := func(tipo string) *waBinary.Node {
		return &waBinary.Node{
			Tag:     "ack",
			Attrs:   waBinary.Attrs{"class": "call", "type": tipo, "error": "400", "from": peerJID()},
			Content: []waBinary.Node{{Tag: "error", Attrs: waBinary.Attrs{"call-id": "CID", "code": "400"}}},
		}
	}
	eng, call := testEngineWithOutgoingCall()
	eng.onCallAck(ackDeError("relaylatency"))
	if call.State() == CallPhaseEnded {
		t.Fatal("un ack de error de una <relaylatency> acabo la saliente")
	}
	eng.onCallAck(ackDeError("offer"))
	if call.State() != CallPhaseEnded {
		t.Fatal("un ack de error de la oferta ya no acaba la llamada")
	}
}

// EL REGISTRO DICE CON QUE TOKEN Y QUE auth_token_id SE MONTA. La regla vieja
// de la saliente buscaba auth_token_id != 0 y la nueva, con sondas, no; el
// allocate solo usa `token_id`, pero si una saliente real falla ahi, el
// motor.log tiene que poder decirlo (en el <ack> del registro sale truncado).
//
// SE VE ROJA con el arreglo sin revisar: ni «starting media» ni «se decide el
// relay» lo decian.
func TestSalienteDiceTokenYAuthDelRelay(t *testing.T) {
	cambiarPlazos(t, time.Hour, time.Hour)
	s := nuevaSalienteConEnvios(t)
	registro := &registroDePrueba{lineas: make(chan string, 64)}
	s.eng.c.log = zerolog.New(registro)
	s.eng.onCallAck(ackDeSalienteReal("CID"))
	s.eng.onRelayLatency(sondaDelOtro("CID", "mia3c02", "latency", 34, teMia3c02))
	s.eng.cerrarEsperaDeSondas("CID", "prueba")
	esperarMedio(t, s, 2*time.Second)

	var decide, arranca string
	for fin := time.After(2 * time.Second); decide == "" || arranca == ""; {
		select {
		case linea := <-registro.lineas:
			if strings.Contains(linea, "se decide el relay") {
				decide = linea
			}
			if strings.Contains(linea, "starting media") {
				arranca = linea
			}
		case <-fin:
			t.Fatalf("faltan lineas: decide=%q arranca=%q", decide, arranca)
		}
	}
	if !strings.Contains(decide, "mia3c02(token=0,auth=0,fna=false)") || !strings.Contains(decide, "atl3c02(token=1,auth=1,fna=false)") {
		t.Fatalf("«se decide el relay» no trae los te2 del <ack>: %s", decide)
	}
	if !strings.Contains(arranca, `"relay_name":"mia3c02"`) || !strings.Contains(arranca, `"auth_token_id":0`) ||
		!strings.Contains(arranca, `"token_id":0`) {
		t.Fatalf("«starting media» no dice token_id y auth_token_id: %s", arranca)
	}
}
