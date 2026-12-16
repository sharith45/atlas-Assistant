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
	aceptada bool
	// Lo consultan los relojes que arrancaron antes de colgar (`lineaPorRespaldo`).
	terminada bool
	linea     bool
	puerta    bool
	conVoz    int
	pendiente []byte
	mu        sync.Mutex
}

var (
	empotrado bool

	enCurso   *Llamada
	enCursoMu sync.Mutex

	// Solo se marca cuando la cabeza está lista: marcar antes deja a quien
	// contesta oyendo silencio mientras arrancan la voz y el modelo.
	elCliente *meowcaller.Client
	// Cliente de whatsmeow, guardado para consultar la agenda al sonar el
	// teléfono. Ver `comoSeLlama`.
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

func laDeAhora() *Llamada {
	enCursoMu.Lock()
	defer enCursoMu.Unlock()
	return enCurso
}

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

	// Modo servidor: el motor corre aparte y ATLAS se engancha por su URL.
	// Lo elige `-servidor` o `-empotrado`; sin bandera, el nombre del ejecutable.
	pideServidor, pideEmpotrado := false, false
	for _, a := range os.Args[1:] {
		switch a {
		case "-servidor", "--servidor":
			pideServidor = true
		case "-empotrado", "--empotrado":
			pideEmpotrado = true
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

	// Los WARN de whatsmeow son normales: van a motor.log, y la terminal solo recibe ERROR.
	// `ATLAS_WHATSAPP_DEBUG=1` devuelve todo a la terminal.
	fLog, err := os.Create(filepath.Join(carpeta, "motor.log"))
	if err != nil {
		aviso("no pude abrir motor.log (%v); los detalles iran a la terminal", err)
		fLog = os.Stdout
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
		cabeza.Enviar(map[string]any{
			"t":      "perdida",
			"de":     de.ToNonAD().String(),
			"callId": callID,
			"motivo": motivo,
			// WhatsApp repite las perdidas mientras Atlas no estaba; sin la edad, devolverlas sería
			// llamar a media agenda de golpe.
			"cuando":   cuando.Unix(),
			"hace_seg": int(edad.Seconds()),
		})
	})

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
				return desvincularDeVerdad(wa, carpeta, carpetaMedios)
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
			elServidor.Reconectar = func() error {
				wa.EnableAutoReconnect = true
				if wa.IsConnected() {
					return nil
				}
				return wa.Connect()
			}
		}
		sesion.Escuchar()
		NuevaMensajeria(wa, cabeza, carpetaMedios).Escuchar()

		NuevaLibreta(wa, cabeza).Escuchar()
		lasOrdenesDeChats = NuevasOrdenes(wa, cabeza)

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
			aviso("no se pudo conectar: %v", err)
			os.Exit(1)
		}
		// Un dispositivo que no se anuncia disponible no recibe la cola de pendientes.
		MantenerseEnLinea(ctx, wa)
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
	if l := laDeAhora(); l != nil {
		_ = l.c.Hangup()
	}
	wa.Disconnect()
	aviso("cerrado")
}

func marcarAhora() {
	aviso("marcando a %s", marcarA)
	c, err := elCliente.Call(context.Background(), marcarA)
	if err != nil {
		aviso("NO SE PUDO MARCAR: %v", err)
		laCabeza.Enviar(map[string]any{"t": "fin", "motivo": "llamada_fallida"})
		return
	}
	cablear(c, laCabeza, false)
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

// Nombre de quien llama, en orden: agenda, pila, pushname y negocio.
// Si no hay ninguno, vacío: Python decide con los pares @lid <-> teléfono.
func comoSeLlama(quien types.JID) string {
	if elWhatsApp == nil || elWhatsApp.Store == nil {
		return ""
	}
	ctx := context.Background()
	nombre := nombreEnLaAgenda(ctx, quien)
	if nombre != "" {
		return nombre
	}

	// Un @lid no está en la agenda: hay que traducirlo a teléfono.
	// La traducción la guarda whatsmeow en `whatsmeow_lid_map`; se lee con GetPNForLID.
	if quien.Server == types.HiddenUserServer && elWhatsApp.Store.LIDs != nil {
		if tel, err := elWhatsApp.Store.LIDs.GetPNForLID(ctx, quien.ToNonAD()); err == nil && !tel.IsEmpty() {
			if nombre = nombreEnLaAgenda(ctx, tel); nombre != "" {
				return nombre
			}
			// Sin nombre, el número sigue siendo útil: un recado con número se puede devolver.
			return tel.User
		}
	}
	return ""
}

// Nombre guardado de un JID, en el mismo orden que `wa_agenda.go`; vacío si no hay ninguno.
func nombreEnLaAgenda(ctx context.Context, quien types.JID) string {
	if elWhatsApp.Store.Contacts == nil {
		return ""
	}
	info, err := elWhatsApp.Store.Contacts.GetContact(ctx, quien.ToNonAD())
	if err != nil || !info.Found {
		return ""
	}
	return primeroQueNoEsteVacio(info.FullName, info.FirstName,
		info.PushName, info.BusinessName)
}

func cablear(c *meowcaller.Call, cabeza Cabeza, entrante bool) {
	l := &Llamada{c: c, boca: NuevaBoca(), de: c.Peer().String(),
		saliente: !entrante, desde: time.Now()}

	enCursoMu.Lock()
	if enCurso != nil {
		// Si ya hay una llamada en curso, las ofertas repetidas de WhatsApp se ignoran.
		// Cada una crearía otra llamada, aceptación y saludo.
		enCursoMu.Unlock()
		aviso("(ya hay una llamada en curso; se ignora %s)", c.ID())
		return
	}
	enCurso = l
	enCursoMu.Unlock()

	quien := "SALIENTE"
	if entrante {
		quien = "ENTRANTE"
	}
	aviso(">>> LLAMADA %s con %s (id %s)", quien, c.Peer(), c.ID())

	if entrante {
		// «entra» es lo que espera la Atendedora; «llamada», `cerebro/servicio.py`.
		// Solo cambia el nombre, no el contenido.
		cabeza.Enviar(map[string]any{
			"t":      nombreSegunModo("entra", "llamada"),
			"callId": c.ID(), "de": l.de, "numero": soloDigitos(l.de),
			"nombre": comoSeLlama(c.Peer()), "hora": time.Now().UnixMilli(),
		})
	} else {
		cabeza.Enviar(map[string]any{
			"t": "llamando", "callId": c.ID(), "a": l.de, "aparatos": 1,
		})
	}

	// OnReady salta con el primer paquete de voz del otro, no al montar el medio.
	// No cuelgues de él la salida: sin audio de entrada, Atlas quedaría muda.
	c.OnReady(func() {
		l.abrirLinea(cabeza, "entró la voz del otro")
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
		cabeza.Enviar(map[string]any{"t": "estado", "estado": int(f), "nombre": fmt.Sprint(f)})
	})
	c.OnEnd(func(motivo string) {
		aviso("<<< se acabó: %q · duró %.1f s · atrasos de reloj %d",
			motivo, time.Since(l.desde).Seconds(), l.boca.Atrasos())
		l.mu.Lock()
		l.terminada = true
		l.mu.Unlock()
		l.boca.Close()
		enCursoMu.Lock()
		if enCurso == l {
			enCurso = nil
		}
		enCursoMu.Unlock()
		cabeza.Enviar(map[string]any{"t": "fin", "motivo": motivo})
	})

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
			cabeza.Enviar(map[string]any{
				"t": "oigo", "pcm": base64.StdEncoding.EncodeToString(sale),
			})
		}
		if !empotrado && !abierta {
			l.miraSiHabla(cabeza, nivel)
		}
	}))

	if entrante && esModoPersonal() {
		// En modo personal la entrante solo se ignora: `Reject()` la cortaría en todos
		// los dispositivos, y el teléfono ni llegaría a sonar.
		aviso("MODO PERSONAL: llamada de %s ignorada -- que suene en los demás dispositivos", l.de)
		return
	}

	if entrante {
		if err := c.Answer(); err != nil {
			aviso("NO SE PUDO CONTESTAR: %v", err)
			cabeza.Enviar(map[string]any{"t": "fin", "motivo": "accept_fallido"})
			return
		}
		aviso("contestada")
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

func nombreSegunModo(enAtlas, suelto string) string {
	if empotrado {
		return enAtlas
	}
	return suelto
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

// abrirLinea da la línea por abierta UNA sola vez, venga de donde venga.
func (l *Llamada) abrirLinea(cabeza Cabeza, motivo string) {
	l.mu.Lock()
	if l.linea {
		l.mu.Unlock()
		return
	}
	l.linea = true
	l.mu.Unlock()

	aviso("[línea] abierta: %s", motivo)
	cabeza.Enviar(map[string]any{"t": "linea_abierta", "saliente": l.saliente})
	// La Atendedora exige `contesto + linea + medio` antes de saludar.
	cabeza.Enviar(map[string]any{"t": "medio_listo"})
	l.puertaSiToca(cabeza, "línea")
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
		aviso("SIN VOZ DEL OTRO en %.0f s: abro la línea igual para que Atlas hable "+
			"(su salida ya fluye; lo que no llega es el audio de vuelta)",
			esperaDeLinea.Seconds())
		l.abrirLinea(cabeza, "respaldo: el otro no se hizo oír")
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

func atenderALaCabeza(cabeza Cabeza) {
	for m := range cabeza.Canal() {
		// El canal lleva dos vocabularios: las llamadas usan la clave `t` y los chats `type`.
		// Ver la cabecera de `wa_sesion.go`.
		if lasOrdenesDeChats != nil {
			if _, esDeChats := m["type"]; esDeChats {
				lasOrdenesDeChats.Atender(m)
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
			aviso("la cabeza pide colgar: %v", m["motivo"])
			if l := laDeAhora(); l != nil {
				_ = l.c.Hangup()
			}
		case "llamar":
			numero, _ := m["numero"].(string)
			if numero == "" {
				continue
			}
			if !strings.HasPrefix(numero, "+") {
				numero = "+" + soloDigitos(numero)
			}
			marcarA = numero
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
