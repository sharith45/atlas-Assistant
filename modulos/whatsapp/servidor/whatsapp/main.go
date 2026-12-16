// Motor de llamadas de Atlas, sobre meowcaller.
// Lo legible va por stderr: en modo empotrado, stdout es el protocolo.
package main

import (
	"context"
	"database/sql"
	"encoding/base64"
	"fmt"
	"math"
	"os"
	"os/signal"
	"path/filepath"
	"strings"
	"sync"
	"syscall"
	"time"

	"github.com/rs/zerolog"

	"github.com/purpshell/meowcaller"
	"go.mau.fi/whatsmeow"
	"go.mau.fi/whatsmeow/store/sqlstore"
	"go.mau.fi/whatsmeow/types"
	waLog "go.mau.fi/whatsmeow/util/log"

	_ "modernc.org/sqlite"
)

const frecuencia = meowcaller.SampleRate

// Puerta del audio, solo en modo suelto: no se habla hasta negociar el medio.
// Se abre con lo primero: que el otro hable o `esperaAntesDeHablar` (3 s).
var esperaAntesDeHablar = 3 * time.Second

// El detector de voz no decide: solo adelanta la puerta, nunca la cierra.
const (
	nivelDeVoz    = 1200 // sobre PCM de 16 bits; el ruido de línea queda debajo
	tandasDeVoz   = 2    // seguidas, de 100 ms: una sílaba de verdad
	bytesPorTanda = frecuencia * 2 / 10
)

type Llamada struct {
	c        *meowcaller.Call
	boca     *Boca
	de       string
	saliente bool
	desde    time.Time

	// Decidido al sonar, en `cablear`, para que `avisarDelEstado` pueda repetir el aviso. Solo
	// entrantes; protegido por `l.mu`.
	nombre   string
	conocido bool
	contesta bool
	insiste  bool
	// JID de teléfono de quien llama, traducido desde su `@lid` si se puede. Va en `entra`: `de`
	// puede ser un `@lid`, sin número.
	telefono string
	// Grafías de quien llama con las que `esLaSegundaLlamada` busca y marca; `contestarLaQueSuena`
	// también las usa.
	claves []string

	aceptada bool
	// Lo consultan los relojes que arrancaron antes de colgar (`lineaPorRespaldo`).
	terminada bool
	linea     bool
	// La línea se abrió porque entró la voz del otro (`OnReady`), no por el respaldo
	// de `esperaDeLinea`. Ver `abrirLinea`.
	lineaPorVoz bool
	puerta      bool
	conVoz      int
	pendiente   []byte
	mu          sync.Mutex
}

// Máximo de llamadas sonando a la vez; la quinta se descarta. Cada una retiene una Boca y un oyente
// de audio, que hay que soltar al terminar.
const loQueCabeSonando = 4

var (
	empotrado bool

	// `enCurso` es la que Atlas atiende (voz, oído y medio de audio); `sonando`, las que suenan sin
	// medio. Ambas bajo `enCursoMu`.
	enCurso   *Llamada
	sonando   []*Llamada
	enCursoMu sync.Mutex

	// Solo se marca cuando la cabeza está lista: marcar antes deja a quien
	// contesta oyendo silencio mientras arrancan la voz y el modelo.
	elCliente *meowcaller.Client
	// Cliente de whatsmeow, guardado para consultar la agenda cuando suena el
	// teléfono. Ver `quienLlama`.
	elWhatsApp *whatsmeow.Client
	laCabeza   Cabeza
	marcarA    string
	yaMarco    bool

	// En modo personal el motor decide si llamar a `c.Answer()` al sonar, antes que Python:
	// el filtro de `router.py` llegaría tarde.
	modoPersonal   bool
	modoPersonalMu sync.Mutex
)

func ponerModoPersonal(personal bool) {
	modoPersonalMu.Lock()
	modoPersonal = personal
	modoPersonalMu.Unlock()
}

func esModoPersonal() bool {
	modoPersonalMu.Lock()
	defer modoPersonalMu.Unlock()
	return modoPersonal
}

// Marca de quien llamó sin que nadie contestara. Se guarda por las claves de la persona, no por
// llamada, y se pierde al reiniciar.

// Marca de una llamada sin contestar. El `callId` hace falta: WhatsApp reentrega la misma oferta y,
// sin él, contaría como segunda llamada.
type laMarca struct {
	cuando time.Time
	callId string
}

var (
	sonoSinContestar   = map[string]laMarca{}
	sonoSinContestarMu sync.Mutex
)

// Cuánto dura una marca sin contestar. Sin caducidad, una marca vieja descolgaría una llamada de
// días después.
const loQueDuraLaMarca = 4 * time.Hour

// Motivo con el que WhatsApp cierra una llamada atendida por otro dispositivo vinculado: con un
// solo teléfono, la atendió el dueño.
const loCogioElDueno = "accepted_elsewhere"

// Devuelve true si había marca (la quita: se descuelga) y false si no (la pone: se deja sonar); la
// del mismo `callId` no cuenta. Borra las caducadas.
func esLaSegundaLlamada(claves []string, callId string) bool {
	ahora := time.Now()
	sonoSinContestarMu.Lock()
	defer sonoSinContestarMu.Unlock()
	for quien, m := range sonoSinContestar {
		if ahora.Sub(m.cuando) >= loQueDuraLaMarca {
			delete(sonoSinContestar, quien)
		}
	}
	for _, clave := range claves {
		m, hay := sonoSinContestar[clave]
		if !hay {
			continue
		}
		if m.callId == callId {
			return false
		}
		// Borra todas las grafías de la persona: dejar una puesta haría contar mal la
		// siguiente llamada.
		for _, k := range claves {
			delete(sonoSinContestar, k)
		}
		return true
	}
	for _, clave := range claves {
		sonoSinContestar[clave] = laMarca{cuando: ahora, callId: callId}
	}
	return false
}

// Repone la marca que `esLaSegundaLlamada` quitó, con el `callId` de esta llamada para que una
// reentrega no cuente como segunda.
func dejarLaMarcaOtraVez(claves []string, callId string) {
	ahora := time.Now()
	sonoSinContestarMu.Lock()
	for _, clave := range claves {
		sonoSinContestar[clave] = laMarca{cuando: ahora, callId: callId}
	}
	sonoSinContestarMu.Unlock()
}

// Quita la marca de esta llamada, si sigue siendo suya (una marca nueva no se toca). Se usa cuando
// el dueño la cogió en su teléfono.
func quitarLaMarca(claves []string, callId string) {
	sonoSinContestarMu.Lock()
	for _, clave := range claves {
		if m, hay := sonoSinContestar[clave]; hay && m.callId == callId {
			delete(sonoSinContestar, clave)
		}
	}
	sonoSinContestarMu.Unlock()
}

// Devuelve la conversación o, si no hay, la que suena. Contar la que suena permite que
// `Servidor.avisarDelEstado` repita el `entra`.
func laDeAhora() *Llamada {
	enCursoMu.Lock()
	defer enCursoMu.Unlock()
	if enCurso != nil {
		return enCurso
	}
	if n := len(sonando); n > 0 {
		return sonando[n-1]
	}
	return nil
}

// Devuelve solo la llamada que Atlas atiende. Es nil si lo único que hay es un teléfono sonando.
func laConversacion() *Llamada {
	enCursoMu.Lock()
	defer enCursoMu.Unlock()
	return enCurso
}

// Aparta un sitio para una llamada entrante que aún no se sabe si se atenderá.
// Toda entrante empieza aquí; la voz se decide después, en `pasarALaVoz`.
func pedirSitioSonando(l *Llamada) bool {
	enCursoMu.Lock()
	defer enCursoMu.Unlock()
	if len(sonando) >= loQueCabeSonando {
		return false
	}
	sonando = append(sonando, l)
	return true
}

// Aparta la voz de Atlas para una llamada que no estaba sonando, como una saliente
// que nace ya atendida.
func pedirLaVoz(l *Llamada) bool {
	enCursoMu.Lock()
	defer enCursoMu.Unlock()
	if enCurso != nil {
		return false
	}
	enCurso = l
	return true
}

// Asciende a conversación una llamada que sonaba. Devuelve false si Atlas ya habla con otra: solo
// hay una voz.
func pasarALaVoz(l *Llamada) bool {
	enCursoMu.Lock()
	defer enCursoMu.Unlock()
	if enCurso != nil {
		return false
	}
	quitarDeSonando(l)
	enCurso = l
	return true
}

// Libera el sitio de esta llamada, sea cual sea.
// Es idempotente: soltarlo dos veces no puede liberar el sitio de otra llamada.
func soltarElSitio(l *Llamada) {
	enCursoMu.Lock()
	defer enCursoMu.Unlock()
	if enCurso == l {
		enCurso = nil
	}
	quitarDeSonando(l)
}

// Requiere tener `enCursoMu` cogido.
func quitarDeSonando(l *Llamada) {
	for i, otra := range sonando {
		if otra == l {
			sonando = append(sonando[:i], sonando[i+1:]...)
			return
		}
	}
}

// Busca por `callId` una llamada viva: la que Atlas atiende o una de las que suenan.
// Devuelve nil si no hay ninguna con ese identificador.
func laLlamadaDe(callId string) *Llamada {
	if callId == "" {
		return nil
	}
	enCursoMu.Lock()
	defer enCursoMu.Unlock()
	if enCurso != nil && enCurso.c.ID() == callId {
		return enCurso
	}
	for _, l := range sonando {
		if l.c.ID() == callId {
			return l
		}
	}
	return nil
}

// Sin `callId`, la llamada de ahora; con él, solo esa, o nil si ya no existe, para que un `colgar`
// tardío no toque una nueva.
func laQueSeCuelga(callId string) *Llamada {
	if callId == "" {
		return laDeAhora()
	}
	return laLlamadaDe(callId)
}

// Devuelve cadena vacía si la sube, o el motivo: `ya_no_suena` u `otra_llamada`. Va bajo el cerrojo
// de `soltarElSitio`.
func subirALaVozSiSuena(l *Llamada) string {
	enCursoMu.Lock()
	defer enCursoMu.Unlock()
	suena := false
	for _, otra := range sonando {
		if otra == l {
			suena = true
			break
		}
	}
	if !suena {
		return "ya_no_suena"
	}
	if enCurso != nil {
		return "otra_llamada"
	}
	quitarDeSonando(l)
	enCurso = l
	return ""
}

// Deshace `subirALaVozSiSuena` si descolgar falla, sin colgar: el teléfono personal sigue sonando.
// Toma `enCursoMu` antes que `l.mu`.
func volverASonar(l *Llamada) {
	enCursoMu.Lock()
	defer enCursoMu.Unlock()
	if enCurso == l {
		enCurso = nil
	}
	l.mu.Lock()
	muerta := l.terminada
	l.mu.Unlock()
	if muerta {
		return
	}
	for _, otra := range sonando {
		if otra == l {
			return
		}
	}
	sonando = append(sonando, l)
}

// Cierra la llamada una sola vez (suelta el sitio, cierra la boca, envía `fin`); false si ya estaba
// terminada. Única puerta de cierre.
func (l *Llamada) darLaPorTerminada(cabeza Cabeza, motivo string) bool {
	l.mu.Lock()
	if l.terminada {
		l.mu.Unlock()
		return false
	}
	l.terminada = true
	l.mu.Unlock()
	l.boca.Close()
	soltarElSitio(l)
	// `callId` dice a qué llamada pertenece el `fin`. Un motor viejo no lo envía: Python debe
	// funcionar sin él.
	cabeza.Enviar(map[string]any{"t": "fin", "callId": l.c.ID(), "motivo": motivo})
	return true
}

// Tamaño (5 MB) a partir del cual se gira `motor.log` a `motor.log.1`: una sola generación.
const topeDelRegistro = 5 << 20

func main() {
	ctx, parar := signal.NotifyContext(context.Background(), os.Interrupt, syscall.SIGTERM)
	defer parar()

	empotrado = os.Getenv("SIN_CABEZA") == "1"

	aqui, _ := os.Getwd()
	raizProyecto := os.Getenv("LLAMADA_RAIZ")
	if raizProyecto == "" {
		raizProyecto = filepath.Dir(aqui)
	}
	raizAtlas := os.Getenv("ATLAS_RAIZ")
	if raizAtlas == "" {
		raizAtlas = filepath.Dir(raizProyecto)
	}
	python := os.Getenv("LLAMADA_PYTHON")
	if python == "" {
		python = "python"
	}
	carpeta := os.Getenv("MOTOR_DATOS")
	if carpeta == "" {
		carpeta = filepath.Join(aqui, "datos")
	}
	_ = os.MkdirAll(carpeta, 0o755)

	// Carpeta de medios: `MOTOR_MEDIOS` o, si falta, `archivos/medios` bajo la raíz.
	// Debe ser la de `rutas.medios_dir()`, o el barrido no la encuentra.
	carpetaMedios := os.Getenv("MOTOR_MEDIOS")
	if carpetaMedios == "" {
		carpetaMedios = filepath.Join(raizAtlas, "archivos", "medios")
	}
	_ = os.MkdirAll(carpetaMedios, 0o755)
	if s := os.Getenv("LLAMADA_ESPERA_MS"); s != "" {
		var ms int
		if _, err := fmt.Sscanf(s, "%d", &ms); err == nil && ms > 0 {
			esperaAntesDeHablar = time.Duration(ms) * time.Millisecond
		}
	}

	// Modos por bandera: -servidor, -empotrado (o SIN_CABEZA=1) o suelto sin ninguna.
	// El nombre del ejecutable solo se mira si no hay bandera.
	pideServidor, pideEmpotrado := false, false
	for _, a := range os.Args[1:] {
		switch a {
		case "-servidor", "--servidor":
			pideServidor = true
		case "-empotrado", "--empotrado":
			pideEmpotrado = true
		case "-personal", "--personal":
			// El modo se fija antes de conectar: el `connected` de Python llega después de los
			// pendientes. En personal solo se toca el canal admin.
			ponerModoPersonal(true)
		}
	}
	yoSoy := strings.ToLower(filepath.Base(os.Args[0]))
	// Una bandera explícita tiene prioridad sobre el nombre del fichero:
	// `servidor.exe -empotrado` habla por la tubería.
	deServidor := pideServidor || (!pideEmpotrado &&
		(os.Getenv("ATLAS_WHATSAPP_SERVIDOR") == "1" ||
			strings.Contains(yoSoy, "servidor")))
	if deServidor || pideEmpotrado {
		empotrado = true // la cabeza es ATLAS, no una propia
	}

	modo := "suelto (cabeza propia)"
	switch {
	case deServidor:
		modo = "SERVIDOR (ATLAS se engancha por WebSocket)"
	case empotrado:
		modo = "EMPOTRADO (la cabeza es ATLAS)"
	}
	aviso("modo %s · datos en %s · medios en %s", modo, carpeta, carpetaMedios)

	var cabeza Cabeza
	var elServidor *Servidor
	if deServidor {
		cws := NuevaCabezaWS()
		cabeza = cws
		elServidor = NuevoServidor(cws)
		url, err := elServidor.Arrancar(ctx)
		if err != nil {
			aviso("NO PUDE ABRIR EL SERVIDOR: %v", err)
			os.Exit(1)
		}
		aviso("")
		aviso("  ATLAS_WHATSAPP_URL=%s", url)
		aviso("")
		aviso("  Esa línea va en el .env de ATLAS. Con ella, ATLAS se engancha")
		aviso("  a este proceso en vez de lanzar uno suyo.")
		aviso("  Para mirarlo a ojo: %s", url)
		aviso("")
	} else if empotrado {
		cabeza = NuevaCabezaTuberia()
	} else {
		cp, err := LanzarCabeza(raizProyecto, raizAtlas, python)
		if err != nil {
			aviso("NO ARRANCÓ LA CABEZA: %v", err)
			os.Exit(1)
		}
		cabeza = cp
		cabeza.Enviar(map[string]any{"t": "calentar"})
	}
	defer cabeza.Parar()
	go atenderALaCabeza(cabeza)

	// Los WARN normales de whatsmeow van a `motor.log`, no a la terminal.
	// El giro a `.1` solo ocurre al abrir: no acota un motor en marcha.
	rutaDelRegistro := filepath.Join(carpeta, "motor.log")
	// Usa `errDeStat` y no `err` para no sombrear el `err` de fuera: `go vet` no avisa de la
	// sombra.
	if info, errDeStat := os.Stat(rutaDelRegistro); errDeStat == nil && info.Size() > topeDelRegistro {
		if errDeGiro := os.Rename(rutaDelRegistro, rutaDelRegistro+".1"); errDeGiro != nil {
			aviso("no pude girar motor.log (%v); sigo anadiendo al mismo", errDeGiro)
		}
	}
	fLog, err := os.OpenFile(rutaDelRegistro, os.O_CREATE|os.O_WRONLY|os.O_APPEND, 0o644)
	if err != nil {
		aviso("no pude abrir motor.log (%v); los detalles iran a la terminal", err)
		fLog = os.Stdout
	} else {
		// Separa los arranques en el log. Sin esta línea, dos arranques se leen como uno solo.
		fmt.Fprintf(fLog, "\n===== motor arrancado el %s =====\n",
			time.Now().Format("2006-01-02 15:04:05"))
	}
	aPantalla := zerolog.ConsoleWriter{Out: os.Stdout, TimeFormat: "15:04:05"}
	var salidas zerolog.LevelWriter
	if os.Getenv("ATLAS_WHATSAPP_DEBUG") == "1" {
		salidas = zerolog.MultiLevelWriter(fLog, aPantalla)
	} else {
		salidas = zerolog.MultiLevelWriter(fLog, &zerolog.FilteredLevelWriter{
			Writer: zerolog.LevelWriterAdapter{Writer: aPantalla},
			Level:  zerolog.ErrorLevel,
		})
	}
	zl := zerolog.New(salidas).Level(zerolog.DebugLevel).With().Timestamp().Logger()
	registro := waLog.Zerolog(zl.With().Str("mod", "wa").Logger())
	// Si se pidió desvincular, la base se aparta antes de abrirla (no se renombra
	// abierta). Se aparta y no se borra.
	apartarLaBaseSiTocaba(carpeta)

	// Una sola conexión en WAL: con el pool por defecto, las escrituras tras el QR
	// dan SQLITE_BUSY. `-wal` y `-shm` se apartan con la base.
	rutaBD := "file:" + filepath.ToSlash(filepath.Join(carpeta, "meow.db")) +
		"?_pragma=foreign_keys(1)&_pragma=busy_timeout(10000)&_pragma=journal_mode(WAL)&_pragma=synchronous(NORMAL)"
	bd, err := sql.Open("sqlite", rutaBD)
	if err != nil {
		aviso("no se pudo abrir el almacén: %v", err)
		os.Exit(1)
	}
	bd.SetMaxOpenConns(1)
	almacen := sqlstore.NewWithDB(bd, "sqlite", registro)
	if err := almacen.Upgrade(ctx); err != nil {
		aviso("no se pudo preparar el almacén: %v", err)
		os.Exit(1)
	}
	aparato, err := almacen.GetFirstDevice(ctx)
	if err != nil {
		aviso("no se pudo leer el dispositivo: %v", err)
		os.Exit(1)
	}
	wa := whatsmeow.NewClient(aparato, registro)

	// whatsmeow no configura su log: sin `zl`, los fallos de descodificación pasan
	// en silencio. Todo se escribe en un solo `motor.log`.
	elWhatsApp = wa
	llamadas := meowcaller.NewClient(wa, meowcaller.WithLogger(zl))
	llamadas.OnIncomingCall(func(c *meowcaller.Call) { cablear(c, cabeza, true) })

	// Las perdidas llegan ya terminadas y se repiten al conectar.
	// El motivo va tal cual: `accepted_elsewhere` significa que lo cogió otro dispositivo.
	llamadas.OnMissedCall(func(de types.JID, callID, motivo string, cuando time.Time) {
		edad := time.Since(cuando)
		aviso("LLAMADA PERDIDA de %s (%s, hace %s)", de.User, motivo,
			edad.Round(time.Second))
		cabeza.Enviar(conLaOtraGrafia(map[string]any{
			"t":      "perdida",
			"de":     de.ToNonAD().String(),
			"callId": callID,
			"motivo": motivo,
			// WhatsApp repite las perdidas mientras Atlas no estaba; sin la edad, devolverlas sería
			// llamar a media agenda de golpe.
			"cuando":   cuando.Unix(),
			"hace_seg": int(edad.Seconds()),
		}, de))
	})

	// La versión ante WhatsApp se pregunta antes del primer `Connect()`; la fijada en whatsmeow
	// caduca.
	ponerseAlDiaConWhatsApp(ctx, "al arrancar")

	// Los chats en Go solo se montan en modo servidor. En los otros modos llegan
	// desde `bridge.js`, y montarlos aquí duplicaría cada mensaje.
	if deServidor {
		// Presencia ante WhatsApp antes de conectar; ver `wa_presencia.go`.
		AjustarAntesDeConectar()

		sesion := NuevaSesion(wa, cabeza, elServidor)
		if elServidor != nil {
			// La foto debe traer `self_chat` y `own_lid`; sin ellos no se reconoce el canal admin.
			// Ver `servidor.go::avisarDelEstado`.
			elServidor.FotoDeLaSesion = sesion.Foto
			elServidor.Desvincular = func() (string, error) {
				hecho, err := desvincularDeVerdad(wa, carpeta, carpetaMedios)
				if err == nil {
					// `Logout()` borra el dispositivo sin emitir `LoggedOut`: avisar con
					// `PerderLaSesion`, o `/estado` sigue en `vinculado:true`.
					elServidor.PerderLaSesion("desvinculado desde ATLAS")
				}
				return hecho, err
			}
			// `Disconnect()` baja la conexión y whatsmeow no reconecta solo: hace falta
			// `Connect()`, que no pide QR porque la sesión sigue en `meow.db`.
			elServidor.Desconectar = func() error {
				// Apaga `EnableAutoReconnect` antes de desconectar; si no, whatsmeow vuelve a
				// conectar solo.
				wa.EnableAutoReconnect = false
				wa.Disconnect()
				return nil
			}
			// Estado real de la conexión, para que `/estado` no lo deduzca.
			elServidor.Conectado = wa.IsConnected
			elServidor.Reconectar = func() error {
				// Un dispositivo borrado devuelve `errSesionPerdida` y no se reconecta: sin esa
				// guarda el supervisor reintentaría sin fin.
				if wa.Store.Deleted {
					return errSesionPerdida
				}
				wa.EnableAutoReconnect = true
				if wa.IsConnected() {
					return nil
				}
				if versionPorRevisar.Swap(false) {
					ponerseAlDiaConWhatsApp(ctx, "WhatsApp dijo «outdated»")
				}
				return wa.Connect()
			}
			elServidor.PedirQR = func() (bool, error) {
				switch {
				case wa.Store.Deleted:
					// La sesión se perdió y este cliente ya no sirve: se reinicia, y sin
					// dispositivo el arranque pide el QR.
					reiniciarParaVincular("ATLAS pidio vincular de nuevo")
					return true, nil
				case wa.Store.ID == nil:
					// Ya esta en el modo QR: los codigos salen por `/qr`.
					return false, nil
				default:
					return false, errYaVinculado
				}
			}
		}
		sesion.Escuchar()
		NuevaMensajeria(wa, cabeza, carpetaMedios).Escuchar()

		NuevaLibreta(wa, cabeza).Escuchar()
		lasOrdenesDeChats = NuevasOrdenes(wa, cabeza)
		// El consumidor de chats se arranca aquí y no junto a `atenderALaCabeza`: en los otros
		// dos modos el repartidor es nil y nadie encola nada.
		go atenderLasDeChats()

		if aparato.ID == nil {
			aviso("sin vincular: mandando el QR a la GUI de ATLAS")
			if err := sesion.Vincular(ctx); err != nil {
				aviso("NO SE PUDO VINCULAR: %v", err)
				os.Exit(1)
			}
			// Si no hay sesión, el proceso sale con error: sin ella no hay WhatsApp,
			// y no debe parecer sano.
			if wa.Store.ID == nil {
				aviso("SIGO SIN SESIÓN: nadie escaneó el código. No hay WhatsApp.")
				os.Exit(1)
			}
		} else if err := wa.Connect(); err != nil {
			// Si falla la primera conexión, `MantenerLaConexion` reintenta (15 s a 4 min); el
			// supervisor solo mira el puerto y da el motor por sano sin cable.
			aviso("ERROR: no se pudo conectar al arrancar (%v); se reintenta sola", err)
		}
		// Vigila y repone la conexión. La presencia se queda en «no disponible»: Atlas no la pone
		// en línea. Ver `wa_presencia.go`.
		MantenerLaConexion(ctx, wa)
	} else if aparato.ID == nil {
		qr, _ := wa.GetQRChannel(ctx)
		if err := wa.Connect(); err != nil {
			aviso("no se pudo conectar: %v", err)
			os.Exit(1)
		}
		for ev := range qr {
			switch ev.Event {
			case "code":
				_ = os.WriteFile(filepath.Join(carpeta, "qr.txt"), []byte(ev.Code), 0o644)
				aviso("QR NUEVO -> %s", filepath.Join(carpeta, "qr.txt"))
				cabeza.Enviar(map[string]any{"t": "qr", "codigo": ev.Code})
				// El QR también se pasa al estado del servidor, para recuperarlo con `/qr` si
				// Atlas se engancha después de que salga el código.
				if elServidor != nil {
					elServidor.PonerQR(ev.Code)
				}
			case "success":
				aviso("VINCULADO")
			}
		}
	} else if err := wa.Connect(); err != nil {
		aviso("no se pudo conectar: %v", err)
		os.Exit(1)
	}

	numero := ""
	if wa.Store.ID != nil {
		numero = wa.Store.ID.String()
	}
	aviso("sesión: %s", numero)
	// Marca el vínculo solo si hay sesión real. Con número vacío y QR pendiente, el
	// servidor diría vinculado y la interfaz nunca mostraría el código.
	if elServidor != nil && numero != "" {
		elServidor.PonerVinculado(numero)
	}
	cabeza.Enviar(map[string]any{"t": "listo", "numero": numero})

	elCliente, laCabeza, marcarA = llamadas, cabeza, os.Getenv("LLAMAR_A")
	if marcarA != "" && empotrado {
		go marcarAhora() // sin cabeza propia no hay `listo` que esperar
	} else if marcarA != "" {
		aviso("marcaré a %s en cuanto la cabeza esté caliente", marcarA)
	}

	aviso("esperando llamadas... (Ctrl+C para salir)")
	<-ctx.Done()
	// Colgar termina la llamada en todos los dispositivos: nunca se cuelga un teléfono que suena.
	// Apagar Atlas no corta una llamada que se dejó sonar.
	if l := laConversacion(); l != nil {
		_ = l.c.Hangup()
	}
	wa.Disconnect()
	aviso("cerrado")
}

// La sesión la cerró WhatsApp desde el teléfono y whatsmeow borró el dispositivo.
// No se reconecta: hay que vincular de nuevo con un QR nuevo.
var errSesionPerdida = fmt.Errorf("la sesion de WhatsApp se cerro desde el telefono;" +
	" hay que vincular de nuevo con un QR (boton Vincular)")

// Se pidió un QR con una sesión viva. Para cambiar de número, hay que
// desvincular antes.
var errYaVinculado = fmt.Errorf("ya hay una sesion de WhatsApp vinculada;" +
	" desvincula primero si quieres vincular otro numero")

var reinicioUnaVez sync.Once

// Sin sesión solo queda el QR: whatsmeow deja los almacenes en NoopStore.
// Sale con código 3 tras una pausa, para que la respuesta llegue.
func reiniciarParaVincular(motivo string) {
	reinicioUnaVez.Do(func() {
		aviso("REINICIO PARA VINCULAR (%s): el motor arrancara pidiendo un QR nuevo", motivo)
		go func() {
			time.Sleep(1500 * time.Millisecond)
			if elWhatsApp != nil {
				elWhatsApp.Disconnect()
			}
			os.Exit(3)
		}()
	})
}

func marcarAhora() {
	aviso("marcando a %s", marcarA)
	// No se marca con la voz ocupada: el teléfono ajeno sonaría sin nadie que hable.
	// El fin sin `callId` es de la saliente que marcaba.
	if laConversacion() != nil {
		aviso("NO MARCO a %s: la voz de Atlas ya esta en otra llamada", marcarA)
		laCabeza.Enviar(finDeLaQueNoSalio(noSalioVozOcupada, porQueVozOcupada))
		return
	}
	// No se marca a un bloqueado: solo el motor conoce las dos grafías del `@lid`.
	// Sumado al de `Call`, su plazo queda bajo los 90 s del fin.
	plazo, soltar := context.WithTimeout(context.Background(), plazoDelBloqueo)
	bloqueado := loTieneBloqueado(plazo, elWhatsApp, marcarA)
	soltar()
	if bloqueado {
		aviso("NO MARCO a %s: esta en la lista de bloqueados de WhatsApp", marcarA)
		laCabeza.Enviar(finDeLaQueNoSalio(noSalioBloqueado, porQueBloqueado))
		return
	}
	// `Call` consulta a WhatsApp antes de la oferta: tiene que salir antes de los 90 s del fin.
	// Cancelar el contexto al volver no la afecta.
	ctx, cancelar := contextoParaMarcar()
	defer cancelar()
	c, err := elCliente.Call(ctx, marcarA)
	if err != nil {
		aviso("NO SE PUDO MARCAR: %v", err)
		laCabeza.Enviar(finDeLaQueNoSalio(porQueNoSalio(err)))
		return
	}
	cablear(c, laCabeza, false)
}

// Plazo para que `elCliente.Call` deje la oferta en WhatsApp. Debe quedar bajo los 90 s de
// `SEGUNDOS_PARA_EL_FIN_DE_UNA_PEDIDA` (router.py).
const plazoParaMarcar = 60 * time.Second

func contextoParaMarcar() (context.Context, context.CancelFunc) {
	return context.WithTimeout(context.Background(), plazoParaMarcar)
}

// `clase` de `llamada_fallida`: `sin_whatsapp` y `bloqueado` no reintentan; `voz_ocupada` sí, sin
// contar intento. `porque`: el error.
const (
	noSalioSinWhatsApp = "sin_whatsapp"
	noSalioVozOcupada  = "voz_ocupada"
	noSalioBloqueado   = "bloqueado"
	noSalioOtro        = "otro"

	porQueVozOcupada = "Atlas ya esta en otra llamada"
	porQueBloqueado  = "esa persona esta bloqueada"
)

// Busca el destino por cualquiera de sus dos grafías. Si la lista no se lee, no bloquea: la red
// lenta no impide llamar.
func loTieneBloqueado(ctx context.Context, wa *whatsmeow.Client, destino string) bool {
	var quien types.JID
	if strings.HasPrefix(destino, "+") {
		quien = types.NewJID(soloDigitos(destino), types.DefaultUserServer)
	} else if jid, err := types.ParseJID(destino); err == nil {
		quien = jid.ToNonAD()
	}
	if quien.User == "" {
		return false
	}
	lista, err := leerBloqueados(ctx, wa)
	if err != nil {
		aviso("AVISO: no pude mirar la lista de bloqueados antes de marcar a %s (%v): se marca igual", destino, err)
		return false
	}
	return estaEnLaLista(lista, quien) || estaEnLaLista(lista, grafiaAlternaDe(ctx, wa, quien))
}

// Sin_whatsapp se detecta por el texto «not on WhatsApp»; si cambia, falla el test
// `TestLaSalienteQueNoSaleDiceSiTieneWhatsApp`.
func porQueNoSalio(err error) (clase, porque string) {
	if err == nil {
		return noSalioOtro, "no se pudo marcar"
	}
	if strings.Contains(err.Error(), "not on WhatsApp") {
		return noSalioSinWhatsApp,
			"ese numero no tiene WhatsApp: WhatsApp no le encuentra ningun aparato (" + err.Error() + ")"
	}
	return noSalioOtro, "no se pudo marcar: " + err.Error()
}

// Fin de una saliente que no salió: sin `callId`, porque aún no tiene identificador. Todos los
// envíos pasan por aquí.
func finDeLaQueNoSalio(clase, porque string) map[string]any {
	return map[string]any{
		"t": "fin", "motivo": "llamada_fallida", "clase": clase, "porque": porque,
	}
}

// Teléfono: «+» y dígitos. `@lid`: sin el aparato (`:7`), sin traducir a teléfono: `placeCall` ya
// lo manda a su lid.
func aQuienSeMarca(numero string) string {
	if strings.HasPrefix(numero, "+") {
		return numero
	}
	if strings.Contains(numero, "@") {
		jid, err := types.ParseJID(numero)
		if err == nil && jid.Server == types.HiddenUserServer &&
			jid.User != "" && soloDigitos(jid.User) == jid.User {
			return jid.ToNonAD().String()
		}
	}
	return "+" + soloDigitos(numero)
}

// `cablear` monta una llamada: el oído va a la cabeza y la boca sale de ella.
// La marca de desvincular la pone el endpoint y la lee el arranque.
const laMarcaDeDesvincular = "desvincular.pendiente"

func apartarLaBaseSiTocaba(carpeta string) {
	marca := filepath.Join(carpeta, laMarcaDeDesvincular)
	if _, err := os.Stat(marca); err != nil {
		return
	}
	_ = os.Remove(marca)
	bd := filepath.Join(carpeta, "meow.db")
	if _, err := os.Stat(bd); err != nil {
		return
	}
	aparte := bd + ".desvinculada-" + time.Now().Format("20060102-1504")
	if err := os.Rename(bd, aparte); err != nil {
		aviso("no pude apartar la base vieja: %v", err)
		return
	}
	// Los -wal y -shm de sqlite se van con ella, o la nueva nace corrupta.
	for _, cola := range []string{"-wal", "-shm"} {
		_ = os.Remove(bd + cola)
	}
	aviso("base anterior apartada en %s; empezando limpia", filepath.Base(aparte))
}

// El fichero se aparta en el siguiente arranque: una base abierta no se puede renombrar.
func desvincularDeVerdad(wa *whatsmeow.Client, carpeta, carpetaMedios string) (string, error) {
	hecho := []string{}
	if wa != nil && wa.Store != nil && wa.Store.ID != nil {
		if err := wa.Logout(context.Background()); err != nil {
			return "", fmt.Errorf("WhatsApp no aceptó el cierre de sesión: %w", err)
		}
		hecho = append(hecho, "sesión cerrada en WhatsApp")
	} else {
		hecho = append(hecho, "no había sesión que cerrar")
	}

	// Los medios descargados son de la cuenta que se va.
	if err := os.RemoveAll(carpetaMedios); err == nil {
		_ = os.MkdirAll(carpetaMedios, 0o755)
		hecho = append(hecho, "medios descargados borrados")
	}

	marca := filepath.Join(carpeta, laMarcaDeDesvincular)
	if err := os.WriteFile(marca, []byte(time.Now().String()), 0o644); err != nil {
		return "", fmt.Errorf("no pude dejar la marca: %w", err)
	}
	hecho = append(hecho, "la base se apartará al volver a arrancar")
	return strings.Join(hecho, "; "), nil
}

// Memoria de `@lid` a teléfono, solo de aciertos: `GetPNForLID` depende de un mapa que se llena en
// marcha, y la identidad debe ser estable.
var (
	elTelefonoDelLid   = map[string]types.JID{}
	elTelefonoDelLidMu sync.Mutex
)

func elTelefonoDe(lid types.JID) (types.JID, bool) {
	clave := lid.String()
	elTelefonoDelLidMu.Lock()
	tel, recordado := elTelefonoDelLid[clave]
	elTelefonoDelLidMu.Unlock()
	if recordado {
		return tel, true
	}
	if elWhatsApp == nil || elWhatsApp.Store == nil || elWhatsApp.Store.LIDs == nil {
		return types.JID{}, false
	}
	tel, err := elWhatsApp.Store.LIDs.GetPNForLID(context.Background(), lid)
	if err != nil || tel.IsEmpty() {
		return types.JID{}, false
	}
	elTelefonoDelLidMu.Lock()
	elTelefonoDelLid[clave] = tel
	elTelefonoDelLidMu.Unlock()
	return tel, true
}

// Añade la otra grafía de quien llama: `telefono` (si es `@lid`) o `lid` (si es teléfono).
// Python la usa para reconocer a quien deja un recado.
func conLaOtraGrafia(aviso map[string]any, quien types.JID) map[string]any {
	quien = quien.ToNonAD()
	switch quien.Server {
	case types.HiddenUserServer:
		if tel, hay := elTelefonoDe(quien); hay {
			aviso["telefono"] = tel.ToNonAD().String()
		}
	case types.DefaultUserServer:
		if lid := grafiaAlternaDe(context.Background(), elWhatsApp, quien); lid.Server == types.HiddenUserServer {
			aviso["lid"] = lid.String()
		}
	}
	return aviso
}

// `deLaAgenda` solo es true si el dueño guardó el nombre: separa conocido de desconocido.
// Sin nombre guardado, `nombre` puede ser el número.
func quienLlama(quien types.JID) (nombre string, deLaAgenda bool, telefono string, claves []string) {
	sinAparato := quien.ToNonAD()
	claves = []string{sinAparato.String()}
	if quien.Server != types.HiddenUserServer {
		// No es un `@lid`: quien llama YA viene con su telefono delante.
		telefono = sinAparato.String()
		if digitos := soloDigitos(quien.User); digitos != "" {
			claves[0] = digitos
		}
	}
	if elWhatsApp == nil || elWhatsApp.Store == nil {
		return "", false, telefono, claves
	}
	ctx := context.Background()
	nombre, deLaAgenda = nombreEnLaAgenda(ctx, quien)
	if deLaAgenda {
		return nombre, true, telefono, claves
	}

	// La agenda se indexa por teléfono: un `@lid` se traduce antes de buscar.
	// Si gana el perfil, un contacto guardado parecería desconocido.
	if quien.Server == types.HiddenUserServer {
		if tel, hay := elTelefonoDe(sinAparato); hay {
			telefono = tel.ToNonAD().String()
			// El teléfono se añade: la marca se busca con las dos grafías, por si falla la
			// traducción.
			if digitos := soloDigitos(tel.User); digitos != "" {
				claves = append(claves, digitos)
			}
			// El nombre guardado gana al de perfil; entre dos de perfil, se queda el que ya estaba.
			if porTelefono, guardado := nombreEnLaAgenda(ctx, tel); porTelefono != "" {
				if guardado || nombre == "" {
					return porTelefono, guardado, telefono, claves
				}
			}
			if nombre != "" {
				return nombre, false, telefono, claves
			}
			// Sin nombre pero con número, devuelve el teléfono como nombre para devolver la
			// llamada; `deLaAgenda` queda en false.
			return tel.User, false, telefono, claves
		}
	}
	return nombre, false, telefono, claves
}

// Devuelve el nombre de un JID, o vacío. `guardado` es true solo si sale de la libreta, no del
// perfil: ante la duda, desconocido.
func nombreEnLaAgenda(ctx context.Context, quien types.JID) (nombre string, guardado bool) {
	if elWhatsApp.Store.Contacts == nil {
		return "", false
	}
	info, err := elWhatsApp.Store.Contacts.GetContact(ctx, quien.ToNonAD())
	if err != nil || !info.Found {
		return "", false
	}
	guardado = info.FullName != "" || info.FirstName != ""
	return primeroQueNoEsteVacio(info.FullName, info.FirstName,
		info.PushName, info.BusinessName), guardado
}

func cablear(c *meowcaller.Call, cabeza Cabeza, entrante bool) {
	l := &Llamada{c: c, boca: NuevaBoca(), de: c.Peer().String(),
		saliente: !entrante, desde: time.Now()}

	// Pedir la voz va antes que nada. Solo la voz es exclusiva (`enCurso`): sonar no ocupa voz.
	if entrante {
		if !pedirSitioSonando(l) {
			aviso("(ya hay %d llamadas sonando; se ignora %s)", loQueCabeSonando, c.ID())
			return
		}
	} else if !pedirLaVoz(l) {
		// Si la voz se ocupa tras marcar, la saliente se cuelga: ya suena en el otro teléfono.
		// El fin va sin `callId`: Python aún no conoce la llamada.
		aviso("(ya hay una llamada en curso; se cuelga la saliente %s)", c.ID())
		_ = c.Hangup()
		cabeza.Enviar(finDeLaQueNoSalio(noSalioVozOcupada, porQueVozOcupada))
		return
	}

	quien := "SALIENTE"
	if entrante {
		quien = "ENTRANTE"
	}
	aviso(">>> LLAMADA %s con %s (id %s)", quien, c.Peer(), c.ID())

	// Desconocido: al primer tono. De la agenda: suena y decide Python.
	// `c.Answer()` va al final, tras los callbacks: el orden importa.
	var elNombre, elTelefono string
	var lasClaves []string
	var personal, conocido, descuelga, insiste bool
	if entrante {
		personal = esModoPersonal()
		elNombre, conocido, elTelefono, lasClaves = quienLlama(c.Peer())
		switch {
		case personal:
			// En modo personal no se mira la marca: Atlas no atiende a nadie, así que
			// nadie queda debiendo una llamada.
		case !conocido:
			descuelga = true
		default:
			insiste = esLaSegundaLlamada(lasClaves, c.ID())
			descuelga = insiste
		}
		// Si Atlas ya habla con otra persona, la llamada se deja sonar para el usuario.
		// La marca vuelve a su sitio: por eso `insiste` se descarta.
		if descuelga && !pasarALaVoz(l) {
			aviso("ATLAS YA ESTA EN OTRA LLAMADA: %s se queda sonando para que la coja el usuario", l.de)
			if insiste {
				dejarLaMarcaOtraVez(lasClaves, c.ID())
			}
			descuelga, insiste = false, false
		}
		// Guarda la decisión antes de anunciarla. Si el canal local se reengancha y repite
		// el aviso, tiene que decir lo mismo. Ver `avisoDeEntrante`.
		l.mu.Lock()
		l.nombre, l.conocido, l.contesta, l.insiste = elNombre, conocido, descuelga, insiste
		l.telefono = elTelefono
		l.claves = lasClaves
		l.mu.Unlock()
	}

	if entrante {
		cabeza.Enviar(l.avisoDeEntrante())
	} else {
		// `aparatos` cuenta los dispositivos a los que se cifró de verdad la oferta.
		// Ver `conLaOtraGrafia` para el JID del destino en su otra forma.
		cabeza.Enviar(conLaOtraGrafia(map[string]any{
			"t": "llamando", "callId": c.ID(), "a": l.de, "aparatos": c.AparatosDeLaOferta(),
		}, c.Peer()))
	}

	// OnReady salta con el primer paquete de voz del otro, no al montar el medio.
	// No cuelgues de él la salida: sin audio de entrada, Atlas quedaría muda.
	c.OnReady(func() {
		l.abrirLinea(cabeza, "entró la voz del otro", true)
	})
	c.OnPeerAccept(func() {
		aviso("DESCOLGARON")
		l.mu.Lock()
		l.aceptada = true
		l.mu.Unlock()
		cabeza.Enviar(map[string]any{"t": "contestada", "callId": c.ID()})
		l.puertaSiToca(cabeza, "descolgaron")
		l.lineaPorRespaldo(cabeza)
	})
	// `mute` viene de la señalización de WhatsApp (`mute_v2`): true significa que el
	// otro cerró el micrófono, no el silencio de un nivel de audio.
	c.OnMuteState(func(mudo bool) {
		aviso("EL OTRO %s el microfono", map[bool]string{
			true: "CERRO", false: "abrio"}[mudo])
		cabeza.Enviar(map[string]any{
			"t": "mute", "callId": c.ID(), "mudo": mudo,
		})
	})
	c.OnStateChange(func(f meowcaller.CallPhase) {
		cabeza.Enviar(avisoDeFase(c.ID(), f))
	})
	// Si la saliente ya suena al engancharse, se avisa. `<preaccept>` puede llegar
	// antes que `llamando`. Solo aplica a salientes.
	if f := c.State(); !entrante && f == meowcaller.CallPhaseRinging {
		cabeza.Enviar(avisoDeFase(c.ID(), f))
	}
	c.OnEnd(func(motivo string) {
		aviso("<<< se acabó: %q · duró %.1f s · atrasos de reloj %d",
			motivo, time.Since(l.desde).Seconds(), l.boca.Atrasos())
		// Si el usuario cogió la llamada en su teléfono (`accepted_elsewhere`), se quita la
		// marca de llamada pendiente. `rejected` no la quita.
		if entrante && motivo == loCogioElDueno {
			quitarLaMarca(lasClaves, c.ID())
		}
		l.darLaPorTerminada(cabeza, motivo)
	})

	// Si la llamada terminó mientras se cableaba, `OnEnd` no salta: el sitio se libera
	// aquí.
	if c.State() == meowcaller.CallPhaseEnded {
		aviso("se acabó mientras la cableaba")
		l.darLaPorTerminada(cabeza, "terminada_al_cablear")
		return
	}

	// Lo que dice el otro va a la cabeza en caliente, sin tocar disco.
	// Va en tandas de 100 ms, no muestra a muestra, para no retrasar el reloj de la voz.
	c.Receive(meowcaller.SinkFunc(func(trozo []float32) {
		crudo := make([]byte, 0, len(trozo)*2)
		var suma float64
		for _, m := range trozo {
			v := int16(math.Max(-1, math.Min(1, float64(m))) * 32767)
			crudo = append(crudo, byte(v), byte(v>>8))
			suma += float64(v) * float64(v)
		}
		nivel := 0
		if len(trozo) > 0 {
			nivel = int(math.Sqrt(suma / float64(len(trozo))))
		}

		l.mu.Lock()
		l.pendiente = append(l.pendiente, crudo...)
		var sale []byte
		if len(l.pendiente) >= bytesPorTanda {
			sale = l.pendiente
			l.pendiente = nil
		}
		abierta := l.puerta
		l.mu.Unlock()

		if sale != nil {
			// Cada audio lleva su `callId`: así Python descarta el de las llamadas que solo
			// suenan, sin mezclarlo con la que atiende Atlas.
			cabeza.Enviar(map[string]any{
				"t": "oigo", "pcm": base64.StdEncoding.EncodeToString(sale),
				"callId": c.ID(),
			})
		}
		if !empotrado && !abierta {
			l.miraSiHabla(cabeza, nivel)
		}
	}))

	if entrante && personal {
		// En modo personal la entrante solo se ignora: `Reject()` la cortaría en todos
		// los dispositivos, y el teléfono ni llegaría a sonar.
		aviso("MODO PERSONAL: llamada de %s ignorada -- que suene en los demás dispositivos", l.de)
		return
	}

	if entrante && !descuelga {
		// Primera llamada de un contacto: suena y decide el usuario. No se usa `Reject()`: la corta
		// en todos los dispositivos. `OnEnd` libera el sitio.
		aviso("SUENA Y NO CONTESTO: %s (%s) está en la agenda -- decide el usuario; la próxima la cojo yo",
			elNombre, l.de)
		return
	}

	if entrante {
		if err := c.Answer(); err != nil {
			aviso("NO SE PUDO CONTESTAR: %v", err)
			if insiste {
				// Nadie habló con ella, así que su próxima llamada sigue siendo la segunda:
				// se devuelve la marca.
				dejarLaMarcaOtraVez(lasClaves, c.ID())
			}
			// Si falla el accept, el sitio de voz se suelta aquí, sin esperar a `OnEnd`.
			// `darLaPorTerminada` actúa una vez: no suelta el sitio de otra llamada.
			l.darLaPorTerminada(cabeza, "accept_fallido")
			return
		}
		aviso("contestada%s", map[bool]string{
			true: " -- vuelve a llamar y esta vez le toca", false: ""}[insiste])
		l.mu.Lock()
		l.aceptada = true
		l.mu.Unlock()
		cabeza.Enviar(map[string]any{"t": "contestada", "callId": c.ID()})
		l.puertaSiToca(cabeza, "accept")
		l.lineaPorRespaldo(cabeza)
	}

	// La boca se engancha desde el principio: el flujo de audio no admite huecos.
	// Mientras Atlas no hable, entrega silencio.
	c.Play(meowcaller.PCMStream(l.boca))
}

// `estado` es la fase numérica y `nombre` la legible.
// `CallPhase` no tiene `String()`, así que `fmt.Sprint` daría un número.
func avisoDeFase(callId string, f meowcaller.CallPhase) map[string]any {
	return map[string]any{
		"t": "estado", "estado": int(f), "nombre": nombreDeLaFase(f), "callId": callId,
	}
}

// Devuelve el nombre de la fase, con los mismos nombres que `phaseName` en
// `meowcaller/session.go`. Una fase desconocida sale como su número.
func nombreDeLaFase(f meowcaller.CallPhase) string {
	switch f {
	case meowcaller.CallPhaseIdle:
		return "idle"
	case meowcaller.CallPhaseCalling:
		return "calling"
	case meowcaller.CallPhaseRinging:
		return "ringing"
	case meowcaller.CallPhaseConnecting:
		return "connecting"
	case meowcaller.CallPhaseActive:
		return "active"
	case meowcaller.CallPhaseEnded:
		return "ended"
	case meowcaller.CallPhaseWaitingRoom:
		return "waiting_room"
	}
	return fmt.Sprint(int(f))
}

// Descuelga una llamada que se dejó sonar, a petición del usuario.
// Nunca rechaza ni cuelga: terminaría la llamada en todos los dispositivos.
func contestarLaQueSuena(callId string, cabeza Cabeza) {
	l := laLlamadaDe(callId)
	if l == nil {
		avisarNoContestada(cabeza, callId, "ya_no_suena")
		return
	}
	l.mu.Lock()
	muerta, yaAceptada := l.terminada, l.aceptada
	l.mu.Unlock()
	if muerta {
		avisarNoContestada(cabeza, callId, "ya_no_suena")
		return
	}
	if yaAceptada {
		cabeza.Enviar(map[string]any{"t": "contestada", "callId": callId, "tarde": true})
		return
	}
	if motivo := subirALaVozSiSuena(l); motivo != "" {
		avisarNoContestada(cabeza, callId, motivo)
		return
	}
	// `Answer()` manda aquí el `<accept>` en el acto (el `<mute_v2>` ya pasó) y
	// devuelve error si no salió. Un envío fallido no cuenta como `contestada`.
	if err := l.c.Answer(); err != nil {
		aviso("NO SE PUDO COGER LA QUE SONABA (%s): %v -- sigue sonando", callId, err)
		volverASonar(l)
		avisarNoContestada(cabeza, callId, "accept_fallido")
		return
	}
	// Si la llamada terminó entre la búsqueda y el `<accept>`, no se puede decir
	// `contestada`: su `fin` y su `OnEnd` ya salieron.
	l.mu.Lock()
	if l.terminada {
		l.mu.Unlock()
		avisarNoContestada(cabeza, callId, "ya_no_suena")
		return
	}
	// Marca la llamada como atendida. Si el canal se reengancha, `avisoDeEntrante`
	// lo repite diciendo que sí la atiende Atlas.
	l.aceptada, l.contesta = true, true
	lineaYa, porVoz, saliente, claves := l.linea, l.lineaPorVoz, l.saliente, l.claves
	l.mu.Unlock()
	// Al contestar, se quita la marca de llamada sin coger: solo con el `<accept>` ya
	// salido. Si no salió, la marca se queda.
	quitarLaMarca(claves, callId)
	aviso("contestada tarde (lo pidió el dueño): %s", l.de)
	cabeza.Enviar(map[string]any{"t": "contestada", "callId": callId, "tarde": true})
	l.puertaSiToca(cabeza, "accept")
	if lineaYa {
		// Si la línea ya abrió mientras sonaba, `OnReady` no volverá a saltar: se repiten
		// los mensajes de `abrirLinea`, que la Atendedora exige para saludar.
		aviso("[línea] ya estaba abierta mientras sonaba: se le repite a la cabeza")
		for _, m := range mensajesDeLinea(saliente, porVoz) {
			cabeza.Enviar(m)
		}
	} else {
		l.lineaPorRespaldo(cabeza)
	}
	l.c.Play(meowcaller.PCMStream(l.boca))
}

// Avisa a la cabeza de que no se cogió la llamada pedida, con el motivo:
// `ya_no_suena`, `otra_llamada` o `accept_fallido`.
func avisarNoContestada(cabeza Cabeza, callId, motivo string) {
	aviso("no cojo la llamada %s: %s", callId, motivo)
	cabeza.Enviar(map[string]any{"t": "no_contestada", "callId": callId, "motivo": motivo})
}

func nombreSegunModo(enAtlas, suelto string) string {
	if empotrado {
		return enAtlas
	}
	return suelto
}

// Arma el aviso de entrante con la decisión tomada en `cablear`.
// No recalcula: repetirlo tiene que decir lo mismo. Campos en `cabeza.go`.
func (l *Llamada) avisoDeEntrante() map[string]any {
	l.mu.Lock()
	defer l.mu.Unlock()
	return map[string]any{
		"t":      nombreSegunModo("entra", "llamada"),
		"callId": l.c.ID(), "de": l.de, "numero": soloDigitos(l.de),
		"nombre": l.nombre, "hora": l.desde.UnixMilli(),
		"conocido": l.conocido, "contesta": l.contesta, "insiste": l.insiste,
		"telefono": l.telefono,
	}
}

func (l *Llamada) miraSiHabla(cabeza Cabeza, nivel int) {
	l.mu.Lock()
	if nivel >= nivelDeVoz {
		l.conVoz++
	} else {
		l.conVoz = 0  // se pide voz seguida: un golpe suelto no cuenta
	}
	basta := l.conVoz >= tandasDeVoz
	l.mu.Unlock()
	if basta {
		l.abrirPuerta(cabeza, fmt.Sprintf("el que llama dijo algo (nivel %d)", nivel))
	}
}

// Plazo para el primer paquete de voz del otro extremo (2 s).
// Pasado el plazo la línea se abre igual: la salida de Atlas ya fluye.
const esperaDeLinea = 2 * time.Second

// Marca la línea abierta una sola vez: repetir `linea_abierta` dispararía otra vez
// en Python. `porVoz` es false si la abrió el respaldo a los 2 s.
func (l *Llamada) abrirLinea(cabeza Cabeza, motivo string, porVoz bool) {
	l.mu.Lock()
	if l.linea {
		confirma := porVoz && !l.lineaPorVoz
		if confirma {
			l.lineaPorVoz = true
		}
		l.mu.Unlock()
		if confirma {
			aviso("[línea] entró la voz del otro después del respaldo: el audio sí conecta")
			cabeza.Enviar(map[string]any{"t": "voz_confirmada", "callId": l.c.ID(), "saliente": l.saliente})
		}
		return
	}
	l.linea, l.lineaPorVoz = true, porVoz
	l.mu.Unlock()

	aviso("[línea] abierta: %s", motivo)
	for _, m := range mensajesDeLinea(l.saliente, porVoz) {
		cabeza.Enviar(m)
	}
	l.puertaSiToca(cabeza, "línea")
}

// Salen siempre los dos mensajes: la Atendedora exige contesto + linea + medio antes
// de saludar. `medido` es true solo si entró la voz del otro.
func mensajesDeLinea(saliente, porVoz bool) []map[string]any {
	por := "respaldo"
	if porVoz {
		por = "voz"
	}
	return []map[string]any{
		{"t": "linea_abierta", "saliente": saliente, "por": por},
		{"t": "medio_listo", "medido": porVoz},
	}
}

// Abre la línea si el otro no se oye a tiempo. Es media llamada: Atlas habla,
// pero no la oye; si quien llama oye a Atlas, el fallo está en la vuelta.
func (l *Llamada) lineaPorRespaldo(cabeza Cabeza) {
	go func() {
		time.Sleep(esperaDeLinea)
		l.mu.Lock()
		yaEsta, muerta := l.linea, l.terminada
		l.mu.Unlock()
		if yaEsta {
			return
		}
		// El reloj arranca al aceptar y puede dispararse después de que la llamada se acabe.
		if muerta {
			aviso("no abro la línea: la llamada ya se había acabado")
			return
		}
		// A los 2 s, el medio de una saliente puede seguir montándose: no garantiza audio.
		// El motor lo confirma con «first RTP sent to relay».
		aviso("SIN VOZ DEL OTRO en %.0f s: abro la línea igual para que Atlas hable "+
			"(no consta que el audio conecte en ningún sentido)",
			esperaDeLinea.Seconds())
		l.abrirLinea(cabeza, "respaldo: el otro no se hizo oír", false)
	}()
}

// Arranca el reloj con la llamada aceptada y el medio listo: uno solo no basta,
// un accept sin línea es una llamada muda. En modo empotrado no hace nada.
func (l *Llamada) puertaSiToca(cabeza Cabeza, quien string) {
	if empotrado {
		return
	}
	l.mu.Lock()
	listo := l.aceptada && l.linea && !l.puerta
	l.mu.Unlock()
	if !listo {
		return
	}
	aviso("llamada aceptada (%s); la puerta se abre al hablar el otro o a los %.1f s",
		quien, esperaAntesDeHablar.Seconds())
	go func() {
		time.Sleep(esperaAntesDeHablar)
		l.abrirPuerta(cabeza, "se cumplieron los segundos de espera")
	}()
}

func (l *Llamada) abrirPuerta(cabeza Cabeza, motivo string) {
	l.mu.Lock()
	if l.puerta {
		l.mu.Unlock()
		return
	}
	l.puerta = true
	hablo := strings.HasPrefix(motivo, "el que llama")
	l.mu.Unlock()

	aviso("PUERTA DEL AUDIO ABIERTA: %s", motivo)
	cabeza.Enviar(map[string]any{
		"t": "abrir_audio", "motivo": motivo, "hablo_el_otro": hablo, "callId": l.c.ID(),
	})
}

// Aplica las órdenes de la cabeza: decir, callar, colgar y llamar.
// Los chats: `lasOrdenesDeChats` en modo servidor; en los demás, `bridge.js`.
var lasOrdenesDeChats *Ordenes

// Cola de órdenes de chats: una subida lenta no bloquea la llamada en curso.
// Un único consumidor mantiene el orden entre órdenes.
var lasDeChats = make(chan map[string]any, 64)

func atenderLasDeChats() {
	for m := range lasDeChats {
		lasOrdenesDeChats.Atender(m)
	}
}

func atenderALaCabeza(cabeza Cabeza) {
	for m := range cabeza.Canal() {
		// El canal lleva dos vocabularios: las llamadas usan la clave `t` y los chats `type`.
		// Ver la cabecera de `wa_sesion.go`.
		if lasOrdenesDeChats != nil {
			if _, esDeChats := m["type"]; esDeChats {
				// Las órdenes de chat se encolan en `lasDeChats` y se ejecutan allí, no en este
				// bucle.
				select {
				case lasDeChats <- m:
				default:
					// No espera: bloquear congelaría la llamada. Con la cola llena se acusa
					// `ok:false` para reintentar; sin `cmd_result`, Python la da por enviada.
					go lasOrdenesDeChats.acusar(m, fmt.Errorf(
						"el motor va lleno de órdenes de chats; esta no se ejecutó"))
				}
				continue
			}
		}
		tipo, _ := m["t"].(string)
		switch tipo {
		case "decir":
			// Cada motivo de descarte deja aviso; el `ERROR` lo recoge `_leer_quejas` sin la traza.
			l := laDeAhora()
			if l == nil {
				aviso("AVISO: orden 'decir' recibida pero laDeAhora() es nil (no hay llamada activa)")
				continue
			}
			s, ok := m["pcm"].(string)
			if !ok || s == "" {
				aviso("AVISO: orden 'decir' recibida sin campo 'pcm' válido")
				continue
			}
			pcm, err := base64.StdEncoding.DecodeString(s)
			if err != nil {
				aviso("ERROR: fallo al decodificar base64 en orden 'decir': %v", err)
				continue
			}
			l.boca.Decir(pcm)
			aviso("🔊 Decir: encolados %d bytes de PCM en boca (quedan %v por decir)", len(pcm), l.boca.PorDecir())
		case "callar":
			if l := laDeAhora(); l != nil {
				l.boca.Callar()
			}
		case "colgar":
			// Cuelga solo la llamada con ese `callId`, nunca otra. Ver `laQueSeCuelga`.
			callId, _ := m["callId"].(string)
			aviso("la cabeza pide colgar: %v", m["motivo"])
			if l := laQueSeCuelga(callId); l != nil {
				_ = l.c.Hangup()
			} else if callId != "" {
				aviso("(la llamada %s ya no esta: no se cuelga ninguna otra)", callId)
			}
		case "contestar":
			// Coge la llamada con ese `callId`, aunque haya otras sonando. Va en su goroutine:
			// `sendAccept` no tiene plazo y bloquearía este bucle.
			callId, _ := m["callId"].(string)
			go contestarLaQueSuena(callId, cabeza)
		case "llamar":
			numero, _ := m["numero"].(string)
			if numero == "" {
				continue
			}
			if elCliente == nil {
				aviso("NO MARCO a %s: WhatsApp todavia no esta conectado", numero)
				cabeza.Enviar(finDeLaQueNoSalio(noSalioOtro,
					"el motor de WhatsApp todavia no esta conectado"))
				continue
			}
			marcarA = aQuienSeMarca(numero)  // Un `@lid` no se convierte en teléfono.
			go marcarAhora()

		// Solo llega en modo suelto, desde `cerebro/servicio.py`.
		case "listo":
			aviso("la cabeza está caliente (voz %v · modelo %v)", m["voz"], m["modelo"])
			if marcarA != "" && !yaMarco && elCliente != nil {
				yaMarco = true
				go marcarAhora()
			}
		case "dije":
			aviso("ATLAS: %v", m["texto"])
		case "oyo":
			aviso("EL OTRO: %v", m["texto"])
		case "aviso":
			aviso("[cabeza] %v", m["msg"])
		case "error":
			aviso("[ERROR cabeza] %v", m["msg"])
		}
	}
	aviso("LA CABEZA SE FUE (sin ella la llamada es un contestador mudo)")
}

func soloDigitos(s string) string {
	var b strings.Builder
	for _, r := range s {
		if r == '@' || r == ':' || r == '.' {
			break
		}
		if r >= '0' && r <= '9' {
			b.WriteRune(r)
		}
	}
	return b.String()
}
