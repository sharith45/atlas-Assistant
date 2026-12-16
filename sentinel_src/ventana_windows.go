//go:build windows

package main

import (
	"encoding/json"
	"fmt"
	"math"
	"net/url"
	"os"
	"os/exec"
	"path/filepath"
	"runtime"
	"runtime/debug"
	"sort"
	"strconv"
	"strings"
	"syscall"
	"time"
	"unicode/utf16"
	"unsafe"

	"golang.org/x/sys/windows"
)

// Ventana del Sentinel (media luna en capas, Win32 sin cgo: CGO_ENABLED=0). Sin botón en la barra;
// su engranaje cierra el Sentinel.

var (
	dllUser32  = windows.NewLazySystemDLL("user32.dll")
	dllGdi32   = windows.NewLazySystemDLL("gdi32.dll")
	dllShell32 = windows.NewLazySystemDLL("shell32.dll")
	dllOle32   = windows.NewLazySystemDLL("ole32.dll")
	dllKernel  = windows.NewLazySystemDLL("kernel32.dll")

	wRegisterClassExW    = dllUser32.NewProc("RegisterClassExW")
	wCreateWindowExW     = dllUser32.NewProc("CreateWindowExW")
	wDefWindowProcW      = dllUser32.NewProc("DefWindowProcW")
	wDestroyWindow       = dllUser32.NewProc("DestroyWindow")
	wGetMessageW         = dllUser32.NewProc("GetMessageW")
	wTranslateMessage    = dllUser32.NewProc("TranslateMessage")
	wDispatchMessageW    = dllUser32.NewProc("DispatchMessageW")
	wPostQuitMessage     = dllUser32.NewProc("PostQuitMessage")
	wPostMessageW        = dllUser32.NewProc("PostMessageW")
	wShowWindow          = dllUser32.NewProc("ShowWindow")
	wBeginPaint          = dllUser32.NewProc("BeginPaint")
	wEndPaint            = dllUser32.NewProc("EndPaint")
	wGetWindowRect       = dllUser32.NewProc("GetWindowRect")
	wUpdateLayeredWindow = dllUser32.NewProc("UpdateLayeredWindow")
	wSetTimer            = dllUser32.NewProc("SetTimer")
	wKillTimer           = dllUser32.NewProc("KillTimer")
	wLoadCursorW         = dllUser32.NewProc("LoadCursorW")
	wSetCursor           = dllUser32.NewProc("SetCursor")
	wGetCursorPos        = dllUser32.NewProc("GetCursorPos")
	wScreenToClient      = dllUser32.NewProc("ScreenToClient")
	wClientToScreen      = dllUser32.NewProc("ClientToScreen")
	wTrackMouseEvent     = dllUser32.NewProc("TrackMouseEvent")
	wMessageBoxW         = dllUser32.NewProc("MessageBoxW")
	wFillRect            = dllUser32.NewProc("FillRect")
	wDrawTextW           = dllUser32.NewProc("DrawTextW")
	wDrawIconEx          = dllUser32.NewProc("DrawIconEx")
	wCreateIconIndirect  = dllUser32.NewProc("CreateIconIndirect")
	wGetDC               = dllUser32.NewProc("GetDC")
	wReleaseDC           = dllUser32.NewProc("ReleaseDC")
	wFindWindowW         = dllUser32.NewProc("FindWindowW")
	wSetForegroundWindow = dllUser32.NewProc("SetForegroundWindow")
	wGetForegroundWindow = dllUser32.NewProc("GetForegroundWindow")
	wIsWindow            = dllUser32.NewProc("IsWindow")
	wChangeMsgFilterEx   = dllUser32.NewProc("ChangeWindowMessageFilterEx")
	wGetProcessWinSta    = dllUser32.NewProc("GetProcessWindowStation")
	wGetUserObjectInfo   = dllUser32.NewProc("GetUserObjectInformationW")
	wMonitorFromPoint    = dllUser32.NewProc("MonitorFromPoint")
	wGetMonitorInfoW     = dllUser32.NewProc("GetMonitorInfoW")
	wCreatePopupMenu     = dllUser32.NewProc("CreatePopupMenu")
	wAppendMenuW         = dllUser32.NewProc("AppendMenuW")
	wTrackPopupMenu      = dllUser32.NewProc("TrackPopupMenu")
	wDestroyMenu         = dllUser32.NewProc("DestroyMenu")
	wSetDpiAwarenessCtx  = dllUser32.NewProc("SetProcessDpiAwarenessContext")
	wSetProcessDPIAware  = dllUser32.NewProc("SetProcessDPIAware")
	wGetDpiForWindow     = dllUser32.NewProc("GetDpiForWindow")
	wGetDpiForSystem     = dllUser32.NewProc("GetDpiForSystem")
	wGetSystemMetrics    = dllUser32.NewProc("GetSystemMetrics")

	wCreateCompatibleDC     = dllGdi32.NewProc("CreateCompatibleDC")
	wCreateCompatibleBitmap = dllGdi32.NewProc("CreateCompatibleBitmap")
	wCreateDIBSection       = dllGdi32.NewProc("CreateDIBSection")
	wCreateBitmap           = dllGdi32.NewProc("CreateBitmap")
	wSelectObject           = dllGdi32.NewProc("SelectObject")
	wDeleteObject           = dllGdi32.NewProc("DeleteObject")
	wDeleteDC               = dllGdi32.NewProc("DeleteDC")
	wGdiFlush               = dllGdi32.NewProc("GdiFlush")
	wGdiAlphaBlend          = dllGdi32.NewProc("GdiAlphaBlend")
	wCreateSolidBrush       = dllGdi32.NewProc("CreateSolidBrush")
	wCreateFontW            = dllGdi32.NewProc("CreateFontW")
	wSetBkMode              = dllGdi32.NewProc("SetBkMode")
	wSetTextColor           = dllGdi32.NewProc("SetTextColor")
	wGetTextExtentPoint32W  = dllGdi32.NewProc("GetTextExtentPoint32W")
	wGetTextExtentExPointW  = dllGdi32.NewProc("GetTextExtentExPointW")
	wGetTextFaceW           = dllGdi32.NewProc("GetTextFaceW")
	wGetDeviceCaps          = dllGdi32.NewProc("GetDeviceCaps")
	wGetStockObject         = dllGdi32.NewProc("GetStockObject")
	wSaveDC                 = dllGdi32.NewProc("SaveDC")
	wRestoreDC              = dllGdi32.NewProc("RestoreDC")
	wIntersectClipRect      = dllGdi32.NewProc("IntersectClipRect")

	wShellExecuteW    = dllShell32.NewProc("ShellExecuteW")
	wCoInitializeEx   = dllOle32.NewProc("CoInitializeEx")
	wGetModuleHandleW = dllKernel.NewProc("GetModuleHandleW")
)

const (
	wmDestroy        = 0x0002
	wmSize           = 0x0005
	wmPaint          = 0x000F
	wmClose          = 0x0010
	wmEraseBkgnd     = 0x0014
	wmSettingChange  = 0x001A
	wmSetCursor      = 0x0020
	wmMouseActivate  = 0x0021
	wmDisplayChange  = 0x007E
	wmNcHitTest      = 0x0084
	wmNcMouseMove    = 0x00A0
	wmNcLButtonDbl   = 0x00A3
	wmTimer          = 0x0113
	wmMouseMove      = 0x0200
	wmLButtonDown    = 0x0201
	wmMouseWheel     = 0x020A
	wmEnterSizeMove  = 0x0231
	wmExitSizeMove   = 0x0232
	wmNcMouseLeave   = 0x02A2
	wmMouseLeave     = 0x02A3
	wmDpiChanged     = 0x02E0
	wmAbrirPanel     = 0x8000 + 1  // Pedido de la otra copia para mostrar el panel.
	wmPresentar      = 0x8000 + 2  // Hay contenido nuevo que pintar.
	wsExLayered      = 0x00080000
	ulwAlpha         = 0x2
	wsPopup          = 0x80000000
	wsExTopmost      = 0x00000008
	wsExToolWindow   = 0x00000080
	wsExNoActivate   = 0x08000000
	swShowNoActivate = 4
	swShowNormal     = 1
	idcArrow         = 32512
	idcHand          = 32649
	idcSizeAll       = 32646
	htClient         = 1
	htCaption        = 2
	maNoActivate     = 3
	tmeLeave         = 0x2
	tmeNoCliente     = 0x10
	bkTransparente   = 1
	diNormal         = 0x3
	mezclaAlfa       = 0x01FF0000 // BLENDFUNCTION{AC_SRC_OVER, 0, 255, AC_SRC_ALPHA}

	dtCenter       = 0x1
	dtRight        = 0x2
	dtVCenter      = 0x4
	dtSingleLine   = 0x20
	dtNoPrefix     = 0x800
	dtPathEllipsis = 0x4000
	dtEndEllipsis  = 0x8000

	mbOK            = 0x0
	mbYesNo         = 0x4
	mbIconError     = 0x10
	mbIconWarning   = 0x30
	mbDefButton2    = 0x100
	mbSetForeground = 0x10000
	idYes           = 6

	mfString       = 0x0
	mfSeparator    = 0x800
	tpmRightAlign  = 0x8
	tpmBottomAlign = 0x20
	tpmReturnCmd   = 0x100

	monitorPrimario = 1
	monitorCercano  = 2
	logPixelsX      = 88
	defaultGuiFont  = 17

	relojTick      = 1
	relojAnimacion = 2
	relojGiro      = 3
	relojBarra     = 4   // cuándo empieza a apagarse la barra de desplazamiento
	relojOcultar   = 5   // cuándo se esconde la luna tras irse el ratón
	relojAsomar    = 6   // cuánto hay que dejar el ratón en el palito para que salga
	cadaTick       = 500 // ms: "hace N s" y el latido de los puntos
	cadaGiro       = 90  // ms: el asterisco de "en curso" gira si hay trabajo

	// Windows redondea los temporizadores a tics de 15,6 ms.
	// Con 15 ms el fotograma salta de dos en dos tics; con 10 ms se pinta en cada tic.
	cadaFotograma = 10

	// Muelle de animación como el de SwiftUI por defecto: llega en unos 0,4 s y frena casi sin
	// rebotar.
	respuestaMuelle = 0.42
	amortiguacion   = 0.82
	rigidezMuelle   = 4 * math.Pi * math.Pi / (respuestaMuelle * respuestaMuelle)
	friccionMuelle  = 4 * math.Pi * amortiguacion / respuestaMuelle

	fundidoVista = 280 * time.Millisecond // lo que tarda en aparecer una sección nueva
	tauRaton     = 0.07                   // s: el color al pasar el ratón
	tauRueda     = 0.075                  // s: el desplazamiento suave

	// Medidas a 96 ppp; se escalan con px().
	anchoLuna   = 58  // la media luna en su punto más ancho, contra el borde
	altoLuna    = 470 // de punta a punta
	huecoPanel  = 10  // entre la luna y el panel
	radioPanel  = 16
	anchoPanel  = 450
	altoVentana = 540
	celdaIcono  = 40
	radioCelda  = 16 // el círculo de un icono elegido o bajo el ratón
	tamGlifo    = 22
	anchoAsa    = 4 // el palito que queda con la luna escondida
	altoAsa     = 64
	anchoZona   = 8 // la franja sensible alrededor del palito, invisible
	altoZona    = 150

	esperaAsomar  = 150 * time.Millisecond // sin esto, rozar el borde la sacaría
	esperaOcultar = 700 * time.Millisecond
	esperaInicial = 2500 * time.Millisecond // al arrancar se deja ver un momento
	mfChecked     = 0x8
)

type puntoW struct{ x, y int32 }
type rectW struct{ left, top, right, bottom int32 }
type tamW struct{ cx, cy int32 }

type wndClassExW struct {
	cbSize        uint32
	style         uint32
	lpfnWndProc   uintptr
	cbClsExtra    int32
	cbWndExtra    int32
	hInstance     uintptr
	hIcon         uintptr
	hCursor       uintptr
	hbrBackground uintptr
	lpszMenuName  *uint16
	lpszClassName *uint16
	hIconSm       uintptr
}

type msgW struct {
	hwnd     uintptr
	message  uint32
	wParam   uintptr
	lParam   uintptr
	time     uint32
	pt       puntoW
	lPrivate uint32
}

type paintStructW struct {
	hdc         uintptr
	fErase      int32
	rcPaint     rectW
	fRestore    int32
	fIncUpdate  int32
	rgbReserved [32]byte
}

type trackMouseEventW struct {
	cbSize      uint32
	dwFlags     uint32
	hwndTrack   uintptr
	dwHoverTime uint32
}

type monitorInfoW struct {
	cbSize    uint32
	rcMonitor rectW
	rcWork    rectW
	dwFlags   uint32
}

type iconInfoW struct {
	fIcon    int32
	xHotspot uint32
	yHotspot uint32
	hbmMask  uintptr
	hbmColor uintptr
}

type bitmapInfoHeaderW struct {
	biSize          uint32
	biWidth         int32
	biHeight        int32
	biPlanes        uint16
	biBitCount      uint16
	biCompression   uint32
	biSizeImage     uint32
	biXPelsPerMeter int32
	biYPelsPerMeter int32
	biClrUsed       uint32
	biClrImportant  uint32
}

// Solo para llamadas sin punteros; si hacen falta, se convierten dentro de .Call para que sigan
// vivos mientras Windows los usa.
func llamar(p *windows.LazyProc, args ...uintptr) uintptr {
	r, _, _ := p.Call(args...)
	return r
}

// Convierte memoria de Windows (un lParam, los bits de un DIB)
// sin que `go vet` lo tome por un puntero de Go mal guardado.
func punteroDe(p uintptr) unsafe.Pointer { return *(*unsafe.Pointer)(unsafe.Pointer(&p)) }

func loword(x uintptr) uint16 { return uint16(x) }
func hiword(x uintptr) uint16 { return uint16(x >> 16) }

// Coordenadas de un lParam, con signo: a la izquierda o encima de la
// pantalla principal son negativas.
func coordenadas(lparam uintptr) (int32, int32) {
	return int32(int16(loword(lparam))), int32(int16(hiword(lparam)))
}

// punto empaqueta un POINT para pasarlo por valor (MonitorFromPoint).
func punto(x, y int32) uintptr { return uintptr(uint32(x)) | uintptr(uint32(y))<<32 }

func utf16Ptr(s string) *uint16 {
	p, err := windows.UTF16PtrFromString(strings.ReplaceAll(s, "\x00", ""))
	if err != nil {
		return nil
	}
	return p
}

func limitar(x, min, max float64) float64 { return math.Max(min, math.Min(max, x)) }

// Redondea un nivel de animación a dieciseisavos: cada color o giro
// intermedio se guarda ya dibujado, así no hay uno distinto por fotograma.
func cuantizar(x float64) float64 { return math.Round(limitar(x, 0, 1)*16) / 16 }

// suavizado: la curva de salida de las animaciones por tiempo (cúbica).
func suavizado(t float64) float64 { return 1 - math.Pow(1-limitar(t, 0, 1), 3) }

// Colores

func rgb(r, g, b uint8) uint32 { return uint32(r) | uint32(g)<<8 | uint32(b)<<16 }

// mezclar va de `a` (t=0) a `b` (t=1).
func mezclar(a, b uint32, t float64) uint32 {
	c := func(desp uint) uint8 {
		x := float64((a>>desp)&0xFF)*(1-t) + float64((b>>desp)&0xFF)*t
		return uint8(math.Round(x))
	}
	return rgb(c(0), c(8), c(16))
}

var (
	colBarraFondo = rgb(10, 10, 12)
	colFondo      = rgb(18, 18, 20)
	colTarjeta    = rgb(28, 28, 30)
	colFicha      = rgb(44, 44, 46)
	colCelda      = rgb(38, 38, 41)
	colTerminal   = rgb(8, 8, 10)
	colBorde      = rgb(56, 56, 58)
	colFiloLuna   = rgb(58, 58, 62)
	colBordeVivo  = rgb(99, 99, 102)
	colBarra      = rgb(44, 44, 46)
	colTexto      = rgb(242, 242, 247)
	colTextoLog   = rgb(220, 220, 226)
	colIcono      = rgb(152, 152, 158)
	colTenue      = rgb(142, 142, 147)
	colMuyTenue   = rgb(99, 99, 102)
	colTitulo     = rgb(232, 183, 72)
	colAcento     = rgb(100, 210, 255)
	colVerde      = rgb(48, 209, 88)
	colRojo       = rgb(255, 69, 58)
	colAmbar      = rgb(255, 159, 10)
	colAzul       = rgb(10, 132, 255)
)

func colorDeEnlace(e estadoEnlace) uint32 {
	switch e {
	case enlaceConectado:
		return colVerde
	case enlaceConectando:
		return colAmbar
	case enlaceCaido, enlaceRechazado:
		return colRojo
	}
	return colTenue
}

func colorDeNivel(n nivelLinea) uint32 {
	switch n {
	case lineaOrden:
		return colAcento
	case lineaBien:
		return colVerde
	case lineaAviso:
		return colAmbar
	case lineaError:
		return colRojo
	case lineaRed:
		return colAzul
	}
	return colTextoLog
}

// Secciones y botones de la barra.

type seccion struct{ id, titulo string }

var seccionesVentana = []seccion{
	{"conexion", "Conexión"},
	{"tarea", "Tarea en curso"},
	{"estadisticas", "Estadísticas"},
	{"ordenes", "Órdenes disponibles"},
	{"actividad", "Actividad"},
}

func tituloDeSeccion(id string) string {
	for _, s := range seccionesVentana {
		if s.id == id {
			return s.titulo
		}
	}
	return "Atlas Sentinel"
}

// Vista "todo": panel completo con todas las secciones plegables.
// La abre la flecha superior; cada icono abre solo su sección.
const vistaTodo = "todo"

// Las órdenes van plegadas en el panel completo: su total ya se ve en la cabecera.
var seccionesPlegadasDeSalida = []string{"ordenes"}

// botonesBarra, de arriba abajo. Un id vacío es un hueco.
var botonesBarra = []string{"abrir", "", "conexion", "tarea", "estadisticas", "ordenes", "actividad", "", "ajustes"}

const (
	menuPanelCompleto = 1 + iota
	menuAbrirLog
	menuCambiarLado
	menuOcultable
	menuCerrar
)

type zona struct {
	id string
	r  rectW
}

type fuentesVentana struct {
	titulo, cabecera, seccion, texto, negrita, peq, etiqueta, grande, mono, monoNegrita, monoPeq uintptr
}

type preferenciasVentana struct {
	Lado     string   `json:"lado"`     // "derecha" | "izquierda"
	X        int32    `json:"x"`        // centro de la barra, en coordenadas de pantalla
	Y        int32    `json:"y"`
	Vista    string   `json:"vista"`    // la última sección abierta
	Plegadas []string `json:"plegadas"` // en el panel completo
	// SiempreVisible: no esconde la luna en el borde. Sin el campo en el fichero, sigue escondible.
	SiempreVisible bool `json:"siempre_visible"`
}

// sprite: imagen ya dibujada con suavizado (icono, esquina, punto),
// lista para mezclarla con alfa.
type sprite struct{ dc, bmp, viejo uintptr }

type muelle struct{ x, vel, objetivo float64 }

// paso avanza `dt` segundos y devuelve si sigue moviéndose.
// `tol` es lo que cuenta como llegar, en sus mismas unidades.
func (m *muelle) paso(dt, tol float64) bool {
	for dt > 0 {
		h := math.Min(dt, 0.004)
		a := -rigidezMuelle*(m.x-m.objetivo) - friccionMuelle*m.vel
		m.vel += a * h
		m.x += m.vel * h
		dt -= h
	}
	if math.Abs(m.x-m.objetivo) < tol && math.Abs(m.vel) < tol*10 {
		m.x, m.vel = m.objetivo, 0
		return false
	}
	return true
}

// Sin muelle a propósito: para colores y desplazamiento, un rebote no pinta nada.
func acercar(x *float64, objetivo, dt, tau, tol float64) bool {
	*x += (objetivo - *x) * (1 - math.Exp(-dt/tau))
	if math.Abs(objetivo-*x) < tol {
		*x = objetivo
		return false
	}
	return true
}

type ventana struct {
	hwnd uintptr
	dpi  int32
	fuentesVentana

	foto     fotoMarcador
	plegadas map[string]bool
	prefs    preferenciasVentana

	// Dónde vive: borde, altura y la pantalla en la que está.
	lado     int32 // +1 derecha, -1 izquierda
	centroY  int32
	trabajo  rectW // área de trabajo de su pantalla (sin la barra de tareas)
	pantalla rectW
	geo      geometria // la última forma que se presentó

	// Animaciones.
	vista            string
	panel            muelle // 0 = plegado, 1 = fuera del todo
	asomo            muelle // la luna: 0 = escondida tras el borde, 1 = fuera
	ocultable        bool   // se esconde sola (opción del engranaje)
	esperandoAsomo   bool
	menuAbierto      bool
	opacidadAsa      float64
	desfX, desfY     muelle // al soltarla tras arrastrarla, vuelve al borde
	indicador        muelle // la píldora de la sección elegida, en y
	indicadorA       float64
	raton            map[string]float64 // cuánto está encendida cada zona por el ratón
	fracciones       map[string]*muelle // cuánto está abierta cada sección del panel completo
	cambioVista      time.Time
	despF, despObj   float64
	ultimaRueda      time.Time
	animando         bool
	arrastrando      bool
	anchoArrastre    int32 // el ancho de la ventana al empezar a arrastrarla
	guardarAlParar   bool
	ultimoFotograma  time.Time
	girando          bool
	desplazamiento   int32
	altoContenido    int32
	altoVista        int32
	desdeFinal       int // líneas del log por encima de la última; 0 = siguiendo
	visiblesLog      int
	ruedaLog         int32
	zonas            []zona
	recortes         []rectW
	encima           string
	siguiendoRaton   bool
	siguiendoCuerpo  bool // lo mismo para el cuerpo de la luna (no cliente)
	pulso            int
	fallo            string
	cerrarPedido     bool
	brochas          map[uint32]uintptr
	iconos           map[string]uintptr
	sprites          map[string]sprite
	ajustes          map[claveAjuste]string
	lienzoDC         uintptr
	lienzoBMP        uintptr
	lienzoViejo      uintptr
	lienzoW, lienzoH int32
	pixeles          []uint32 // los del lienzo, para ponerles el alfa
	alfa             []uint8
	mascaras         map[string][]uint8
	panelRect        rectW // dónde está el panel en este fotograma
	panelVisible     rectW // lo que se ve de él: el resto sigue detrás de la luna
	pendiente        bool  // ya hay un presentar() pedido
	cursorMano       uintptr
	cursorFlecha     uintptr
	cursorMover      uintptr
}

// Una sola ventana por proceso; el procedimiento de ventana la encuentra aquí.
var laVentana *ventana

func claseVentana() string { return "AtlasSentinelVentana-" + limpiarNombreMutex(MotherID) }

// abrirVentana no bloquea: la ventana corre en su propio hilo.
func abrirVentana() { go correrVentana() }

func correrVentana() {
	// Una ventana de Windows recibe sus mensajes en el hilo que la creó.
	runtime.LockOSThread()
	defer func() {
		if r := recover(); r != nil {
			logger.Printf("[Sentinel] ⚠️ La ventana del Sentinel no pudo abrirse (%v); sigue conectado sin ella.", r)
		}
	}()

	// ShellExecute (abrir el log) pide COM iniciado en este hilo.
	llamar(wCoInitializeEx, 0, 0x2|0x4) // APARTMENTTHREADED | DISABLE_OLE1DDE
	activarDPI()
	menusOscuros()

	v := &ventana{
		plegadas:   map[string]bool{},
		brochas:    map[uint32]uintptr{},
		iconos:     map[string]uintptr{},
		sprites:    map[string]sprite{},
		ajustes:    map[claveAjuste]string{},
		mascaras:   map[string][]uint8{},
		raton:      map[string]float64{},
		fracciones: map[string]*muelle{},
		lado:       1,
		vista:      vistaTodo,
		asomo:      muelle{x: 1, objetivo: 1},
	}
	laVentana = v
	if err := v.crear(); err != nil {
		logger.Printf("[Sentinel] ⚠️ No se pudo abrir la ventana del Sentinel (%v); sigue conectado sin ella.", err)
		return
	}

	var m msgW
	for {
		r, _, _ := wGetMessageW.Call(uintptr(unsafe.Pointer(&m)), 0, 0, 0)
		if int32(r) <= 0 {
			break
		}
		wTranslateMessage.Call(uintptr(unsafe.Pointer(&m)))
		wDispatchMessageW.Call(uintptr(unsafe.Pointer(&m)))
	}
	if v.cerrarPedido {
		apagar("se cerró la ventana del Sentinel", false)
	}
}

func activarDPI() {
	// PER_MONITOR_AWARE_V2 (-4): nítida en cada pantalla, sin que Windows la
	// estire como un mapa de bits.
	if wSetDpiAwarenessCtx.Find() == nil && llamar(wSetDpiAwarenessCtx, ^uintptr(3)) != 0 {
		return
	}
	if wSetProcessDPIAware.Find() == nil {
		llamar(wSetProcessDPIAware)
	}
}

// Menús oscuros desde Windows 1809. Función no documentada de uxtheme: si falta, el menú sale
// claro.
func menusOscuros() {
	if v := windows.RtlGetVersion(); v == nil || v.MajorVersion < 10 || v.BuildNumber < 17763 {
		return
	}
	h, err := windows.LoadLibrary("uxtheme.dll")
	if err != nil {
		return
	}
	if p, err := windows.GetProcAddressByOrdinal(h, 135); err == nil {
		syscall.SyscallN(p, 2) // SetPreferredAppMode(ForceDark)
	}
	if p, err := windows.GetProcAddressByOrdinal(h, 136); err == nil {
		syscall.SyscallN(p) // FlushMenuThemes
	}
}

func dpiDelSistema() int32 {
	if wGetDpiForSystem.Find() == nil {
		if d := int32(llamar(wGetDpiForSystem)); d > 0 {
			return d
		}
	}
	dc := llamar(wGetDC, 0)
	defer llamar(wReleaseDC, 0, dc)
	if d := int32(llamar(wGetDeviceCaps, dc, logPixelsX)); d > 0 {
		return d
	}
	return 96
}

func (v *ventana) px(n int32) int32 {
	d := v.dpi
	if d <= 0 {
		d = 96
	}
	return n * d / 96
}

func (v *ventana) fila() int32 { return v.px(22) }

func (v *ventana) crear() error {
	inst := llamar(wGetModuleHandleW, 0)
	v.dpi = dpiDelSistema()
	v.cursorFlecha = llamar(wLoadCursorW, 0, idcArrow)
	v.cursorMano = llamar(wLoadCursorW, 0, idcHand)
	v.cursorMover = llamar(wLoadCursorW, 0, idcSizeAll)
	v.cargarPreferencias()

	clase := utf16Ptr(claseVentana())
	wc := wndClassExW{
		lpfnWndProc:   windows.NewCallback(procVentana),
		hInstance:     inst,
		hIcon:         v.icono(enlaceArrancando, v.px(32)),
		hIconSm:       v.icono(enlaceArrancando, v.px(16)),
		hCursor:       v.cursorFlecha,
		lpszClassName: clase,
	}
	wc.cbSize = uint32(unsafe.Sizeof(wc))
	if r, _, err := wRegisterClassExW.Call(uintptr(unsafe.Pointer(&wc))); r == 0 {
		return fmt.Errorf("RegisterClassExW: %v", err)
	}

	g := v.geometria()
	titulo := utf16Ptr("Atlas Sentinel")
	hwnd, _, err := wCreateWindowExW.Call(wsExLayered|wsExTopmost|wsExToolWindow|wsExNoActivate,
		uintptr(unsafe.Pointer(clase)), uintptr(unsafe.Pointer(titulo)), wsPopup,
		uintptr(g.x), uintptr(g.y), uintptr(g.ancho), uintptr(g.alto), 0, 0, inst, 0)
	if hwnd == 0 {
		return fmt.Errorf("CreateWindowExW: %v", err)
	}
	v.hwnd = hwnd

	// Tarea de inicio elevada (/RL HIGHEST) cuando se puede. Un proceso normal no envía mensajes a
	// una ventana elevada sin el filtro.
	if wChangeMsgFilterEx.Find() == nil {
		wChangeMsgFilterEx.Call(hwnd, wmAbrirPanel, 1, 0) // MSGFLT_ALLOW
	}

	// Si la pantalla de la luna tiene otra escala que la principal, Windows
	// no avisa al crearla: se corrige aquí.
	if wGetDpiForWindow.Find() == nil {
		if d := int32(llamar(wGetDpiForWindow, hwnd)); d > 0 && d != v.dpi {
			v.dpi = d
		}
	}
	v.crearFuentes()
	v.foto = fotoDelSentinel()
	// Una ventana en capas no se ve hasta que recibe su primera imagen.
	v.presentar()
	llamar(wSetTimer, hwnd, relojTick, cadaTick, 0)
	llamar(wShowWindow, hwnd, swShowNoActivate)
	v.programarOcultar(esperaInicial)
	return nil
}

func rutaPreferenciasVentana() string {
	if d := carpetaSentinel(); d != "" {
		return filepath.Join(d, "ventana.json")
	}
	return ""
}

func (v *ventana) cargarPreferencias() {
	v.prefs = preferenciasVentana{Plegadas: seccionesPlegadasDeSalida}
	if ruta := rutaPreferenciasVentana(); ruta != "" {
		if datos, err := os.ReadFile(ruta); err == nil {
			var p preferenciasVentana
			if json.Unmarshal(datos, &p) == nil {
				v.prefs = p
			}
		}
	}
	for _, id := range v.prefs.Plegadas {
		v.plegadas[id] = true
	}
	if v.prefs.Lado == "izquierda" {
		v.lado = -1
	}
	v.ocultable = !v.prefs.SiempreVisible
	if v.prefs.Vista != "" {
		v.vista = v.prefs.Vista
	}
	mon := llamar(wMonitorFromPoint, 0, monitorPrimario)
	if v.prefs.X != 0 || v.prefs.Y != 0 {
		mon = llamar(wMonitorFromPoint, punto(v.prefs.X, v.prefs.Y), monitorCercano)
	}
	v.usarPantalla(mon)
	v.centroY = (v.trabajo.top + v.trabajo.bottom) / 2
	if v.prefs.Y != 0 {
		v.centroY = v.prefs.Y
	}
}

func (v *ventana) usarPantalla(mon uintptr) {
	mi := monitorInfoW{}
	mi.cbSize = uint32(unsafe.Sizeof(mi))
	if ok, _, _ := wGetMonitorInfoW.Call(mon, uintptr(unsafe.Pointer(&mi))); ok != 0 {
		v.trabajo, v.pantalla = mi.rcWork, mi.rcMonitor
	}
}

// Centro de la luna, contado como si estuviera asomada.
// Escondida, su sitio real cae fuera de la pantalla: usarlo saltaría al monitor vecino.
func (v *ventana) centroDeLaLuna() (x, y int32, ok bool) {
	var r rectW
	if ok, _, _ := wGetWindowRect.Call(v.hwnd, uintptr(unsafe.Pointer(&r))); ok == 0 {
		return 0, 0, false
	}
	l := v.geo.luna
	x, y = r.left+(l.left+l.right)/2, r.top+(l.top+l.bottom)/2
	if v.lado >= 0 {
		x -= v.geo.desliz
	} else {
		x += v.geo.desliz
	}
	return x, y, true
}

func (v *ventana) guardarPreferencias() {
	if x, _, ok := v.centroDeLaLuna(); ok {
		v.prefs.X, v.prefs.Y = x, v.centroY
	}
	v.prefs.Lado = "derecha"
	if v.lado < 0 {
		v.prefs.Lado = "izquierda"
	}
	v.prefs.Vista = v.vista
	v.prefs.SiempreVisible = !v.ocultable
	v.prefs.Plegadas = v.prefs.Plegadas[:0]
	for id, plegada := range v.plegadas {
		if plegada {
			v.prefs.Plegadas = append(v.prefs.Plegadas, id)
		}
	}
	sort.Strings(v.prefs.Plegadas)
	ruta := rutaPreferenciasVentana()
	if ruta == "" {
		return
	}
	if datos, err := json.MarshalIndent(v.prefs, "", "  "); err == nil {
		os.WriteFile(ruta, datos, 0644)
	}
}

// Sitio y animación.

func (v *ventana) altoPanel() int32 {
	alto := v.px(altoVentana)
	if max := v.trabajo.bottom - v.trabajo.top - v.px(48); max > 0 && alto > max {
		alto = max
	}
	return alto
}

// La luna va pegada al borde y el panel a su lado.
// Plegado, la ventana mide solo la luna; lo transparente deja pasar los clics.
type geometria struct {
	ancho, alto int32  // De la ventana.
	x, y        int32  // Sitio en la pantalla, ya pegada al borde.
	luna        rectW  // Se mete tras el borde al esconderse.
	asa         rectW
	zonaAsa     rectW
	panel       rectW // el panel en su sitio final
	ranura      int32  // el panel solo se ve de aquí hacia fuera
	desliz      int32 // cuánto se ha metido la luna tras el borde
}

func (v *ventana) geometria() geometria {
	lw, pw, hueco := v.px(anchoLuna), v.px(anchoPanel), v.px(huecoPanel)
	lh, ph := v.px(altoLuna), v.altoPanel()
	if max := v.trabajo.bottom - v.trabajo.top - v.px(40); max > 0 && lh > max {
		lh = max
	}
	var g geometria
	g.ancho, g.alto = lw, max32(lh, ph)
	asomo := limitar(v.asomo.x, 0, 1)
	if v.fallo != "" {
		asomo = 1
	}
	if asomo <= 0.001 && v.asomo.objetivo == 0 && v.panel.x <= 0.001 && v.panel.objetivo == 0 && v.fallo == "" {
		g.ancho = v.px(anchoZona)
	}
	if v.panel.x > 0.001 || v.panel.objetivo > 0 || v.fallo != "" {
		// Con margen para lo que el muelle se pasa antes de asentarse.
		g.ancho = lw + hueco + pw + pw/16
	}
	if v.arrastrando && v.anchoArrastre > 0 {
		// Mientras se arrastra, la ventana conserva el ancho inicial: si encogiera al
		// plegarse el panel, la luna saltaría lejos del puntero.
		g.ancho = v.anchoArrastre
	}
	yl, yp := (g.alto-lh)/2, (g.alto-ph)/2
	t := v.trabajo
	// Cuánto se ha metido la luna tras el borde.
	desliz := int32(math.Round(float64(lw) * (1 - asomo)))
	g.desliz = desliz
	cy := yl + lh/2
	aw, ah, zw, zh := v.px(anchoAsa), v.px(altoAsa), v.px(anchoZona), v.px(altoZona)
	if v.lado >= 0 {
		g.x = t.right - g.ancho
		g.luna = rectW{g.ancho - lw + desliz, yl, g.ancho + desliz, yl + lh}
		g.ranura = g.ancho - lw - hueco
		g.panel = rectW{g.ranura - pw, yp, g.ranura, yp + ph}
		g.asa = rectW{g.ancho - v.px(2) - aw, cy - ah/2, g.ancho - v.px(2), cy + ah/2}
		g.zonaAsa = rectW{g.ancho - zw, cy - zh/2, g.ancho, cy + zh/2}
	} else {
		g.x = t.left
		g.luna = rectW{-desliz, yl, lw - desliz, yl + lh}
		g.ranura = lw + hueco
		g.panel = rectW{g.ranura, yp, g.ranura + pw, yp + ph}
		g.asa = rectW{v.px(2), cy - ah/2, v.px(2) + aw, cy + ah/2}
		g.zonaAsa = rectW{0, cy - zh/2, zw, cy + zh/2}
	}
	g.y = v.centroY - g.alto/2
	if min := t.top + v.px(8); g.y < min {
		g.y = min
	}
	if max := t.bottom - g.alto - v.px(8); g.y > max {
		g.y = max
	}
	return g
}

// despertar arranca el reloj de las animaciones si estaba parado. Se para
// solo cuando ya no queda nada moviéndose.
func (v *ventana) despertar() {
	if v.animando {
		return
	}
	v.animando = true
	v.ultimoFotograma = time.Now()
	llamar(wSetTimer, v.hwnd, relojAnimacion, cadaFotograma, 0)
}

func (v *ventana) seccionElegida() string {
	if v.vista == vistaTodo {
		return "abrir"
	}
	return v.vista
}

func (v *ventana) abrirPanel(vista string) {
	cerrado := !v.panelAbierto()
	if vista != v.vista || cerrado {
		v.cambioVista = time.Now()
	}
	if vista != v.vista {
		v.vista = vista
		v.despF, v.despObj, v.desplazamiento = 0, 0, 0
	}
	if cerrado {
		// Al abrir desde plegado, la píldora aparece en su sitio (fundiéndose),
		// sin viajar desde el botón anterior.
		y := float64(v.celdaDe(v.seccionElegida()).top)
		v.indicador = muelle{x: y, objetivo: y}
	}
	v.panel.objetivo = 1
	v.asomar()  // también asoma si la luna está escondida
	v.guardarAlParar = true
	v.despertar()
}

// Camino del borde, pero aún se ve un trozo.
func (v *ventana) escondiendose() bool { return v.asomo.objetivo == 0 && v.asomo.x > 0.001 }

func (v *ventana) asomar() {
	llamar(wKillTimer, v.hwnd, relojOcultar)
	llamar(wKillTimer, v.hwnd, relojAsomar)
	v.esperandoAsomo = false
	if v.asomo.objetivo != 1 {
		v.asomo.objetivo = 1
		v.despertar()
	}
}

// Programa ocultar la luna dentro de `espera`, si nada lo impide.
// Al llegar el momento, no la oculta si el ratón está encima.
func (v *ventana) programarOcultar(espera time.Duration) {
	if !v.ocultable || v.panel.objetivo > 0 || v.arrastrando || v.menuAbierto || v.fallo != "" || v.asomo.objetivo == 0 {
		return
	}
	llamar(wSetTimer, v.hwnd, relojOcultar, uintptr(espera/time.Millisecond), 0)
}

// Si el ratón sigue sobre la luna, reprograma la comprobación.
// La salida desde el cuerpo no siempre llega como mensaje.
func (v *ventana) alOcultar() {
	llamar(wKillTimer, v.hwnd, relojOcultar)
	if !v.ocultable || v.panel.objetivo > 0 || v.arrastrando || v.menuAbierto || v.fallo != "" {
		return
	}
	var p puntoW
	wGetCursorPos.Call(uintptr(unsafe.Pointer(&p)))
	wScreenToClient.Call(v.hwnd, uintptr(unsafe.Pointer(&p)))
	if v.dentroDeLaLuna(p.x, p.y) {
		v.programarOcultar(esperaOcultar)
		return
	}
	v.asomo.objetivo = 0
	v.encima = ""
	v.despertar()
}

// Se llama cuando el ratón lleva un rato sobre el palito; si sigue ahí, muestra la luna.
func (v *ventana) alAsomar() {
	llamar(wKillTimer, v.hwnd, relojAsomar)
	v.esperandoAsomo = false
	var p puntoW
	wGetCursorPos.Call(uintptr(unsafe.Pointer(&p)))
	wScreenToClient.Call(v.hwnd, uintptr(unsafe.Pointer(&p)))
	z := v.geo.zonaAsa
	if p.x >= z.left && p.x < z.right && p.y >= z.top && p.y < z.bottom {
		v.asomar()
	}
}

func (v *ventana) cerrarPanel() {
	v.panel.objetivo = 0
	v.programarOcultar(esperaOcultar)
	v.guardarAlParar = true
	v.despertar()
}

func (v *ventana) panelAbierto() bool { return v.panel.objetivo == 1 }

func (v *ventana) fotograma() {
	ahora := time.Now()
	dt := ahora.Sub(v.ultimoFotograma).Seconds()
	if dt <= 0 || dt > 0.05 {
		dt = 0.016
	}
	v.ultimoFotograma = ahora

	vivo := false
	if v.panel.paso(dt, 0.0006) {
		vivo = true
	}
	if v.asomo.paso(dt, 0.0006) {
		vivo = true
	}
	if v.desfX.paso(dt, 0.4) {
		vivo = true
	}
	if v.desfY.paso(dt, 0.4) {
		vivo = true
	}
	if v.indicador.paso(dt, 0.4) {
		vivo = true
	}
	objetivoA := 0.0
	if v.panelAbierto() {
		objetivoA = 1
	}
	if acercar(&v.indicadorA, objetivoA, dt, 0.09, 0.01) {
		vivo = true
	}
	if v.encima != "" {
		if _, ok := v.raton[v.encima]; !ok {
			v.raton[v.encima] = 0
		}
	}
	for id, nivel := range v.raton {
		obj := 0.0
		if id == v.encima {
			obj = 1
		}
		if acercar(&nivel, obj, dt, tauRaton, 0.02) {
			vivo = true
		}
		if nivel == 0 && obj == 0 {
			delete(v.raton, id)
		} else {
			v.raton[id] = nivel
		}
	}
	for _, m := range v.fracciones {
		if m.paso(dt, 0.001) {
			vivo = true
		}
	}
	if acercar(&v.despF, v.despObj, dt, tauRueda, 0.5) {
		vivo = true
	}
	v.desplazamiento = int32(math.Round(v.despF))
	// La barra sigue encendida hasta 0,9 s tras la última muesca; su apagado (0,9-1,5 s) necesita
	// fotogramas. `relojBarra` la despierta.
	if d := ahora.Sub(v.ultimaRueda); ahora.Sub(v.cambioVista) < fundidoVista || (d > 900*time.Millisecond && d < 1500*time.Millisecond) {
		vivo = true
	}

	v.presentar()
	if !vivo {
		v.animando = false
		llamar(wKillTimer, v.hwnd, relojAnimacion)
		if v.guardarAlParar {
			v.guardarAlParar = false
			v.guardarPreferencias()
		}
	}
}

// Tras arrastrarla, la luna se pega al borde más cercano, a la altura donde se soltó.
func (v *ventana) alSoltar() {
	cx, cy, _ := v.centroDeLaLuna()
	v.usarPantalla(llamar(wMonitorFromPoint, punto(cx, cy), monitorCercano))
	lado := int32(1)
	if cx < (v.pantalla.left+v.pantalla.right)/2 {
		lado = -1
	}
	v.moverA(lado, cy)
}

// Mueve la luna a otro borde y altura, deslizándola desde su posición actual en vez de saltar.
func (v *ventana) moverA(lado, centroY int32) {
	var r rectW
	wGetWindowRect.Call(v.hwnd, uintptr(unsafe.Pointer(&r)))
	antesX, antesY := r.left+v.geo.luna.left, r.top+v.geo.luna.top
	if lado != v.lado {
		v.lado = lado
		v.olvidarSprites() // la luna y las flechas miran al otro lado
	}
	v.centroY = centroY
	g := v.geometria()
	v.desfX = muelle{x: float64(antesX - (g.x + g.luna.left))}
	v.desfY = muelle{x: float64(antesY - (g.y + g.luna.top))}
	v.guardarAlParar = true
	v.despertar()
}

// fraccion: cuánto está abierta una sección del panel completo (0 a 1).
func (v *ventana) fraccion(id string) float64 {
	m := v.fracciones[id]
	if m == nil {
		x := 1.0
		if v.plegadas[id] {
			x = 0
		}
		m = &muelle{x: x, objetivo: x}
		v.fracciones[id] = m
	}
	return limitar(m.x, 0, 1)
}

// encendido: cuánto está iluminada una zona por el ratón (0 a 1).
func (v *ventana) encendido(id string) float64 { return cuantizar(v.raton[id]) }

// Recursos de GDI

func (v *ventana) crearFuentes() {
	if v.lienzoDC != 0 {
		// Una fuente seleccionada en un DC no se puede borrar.
		llamar(wSelectObject, v.lienzoDC, llamar(wGetStockObject, defaultGuiFont))
	}
	for _, f := range []uintptr{v.titulo, v.cabecera, v.seccion, v.texto, v.negrita, v.peq, v.etiqueta, v.grande, v.mono, v.monoNegrita, v.monoPeq} {
		if f != 0 {
			llamar(wDeleteObject, f)
		}
	}
	texto := fuenteDisponible("Segoe UI Variable Text", "Segoe UI")
	display := fuenteDisponible("Segoe UI Variable Display", "Segoe UI")
	mono := fuenteDisponible("Cascadia Mono", "Consolas")
	v.titulo = v.fuente(display, 17, 700)
	v.cabecera = v.fuente(display, 17, 600)
	v.seccion = v.fuente(texto, 14, 600)
	v.texto = v.fuente(texto, 13, 400)
	v.negrita = v.fuente(texto, 13, 600)
	v.peq = v.fuente(texto, 12, 400)
	v.etiqueta = v.fuente(texto, 11, 600)
	v.grande = v.fuente(display, 26, 600)
	v.mono = v.fuente(mono, 13, 400)
	v.monoNegrita = v.fuente(mono, 13, 700)
	v.monoPeq = v.fuente(mono, 12, 400)
}

func (v *ventana) fuente(cara string, alto, peso int32) uintptr {
	return crearFuente(cara, -v.px(alto), peso)
}

func crearFuente(cara string, alto, peso int32) uintptr {
	p := utf16Ptr(cara)
	r, _, _ := wCreateFontW.Call(uintptr(alto), 0, 0, 0, uintptr(peso), 0, 0, 0,
		1, 0, 0, 5, 0, uintptr(unsafe.Pointer(p))) // DEFAULT_CHARSET, CLEARTYPE_QUALITY
	return r
}

// Devuelve la primera fuente instalada de la lista.
// Windows no avisa si una fuente no existe y pone otra: hay que comprobar cuál queda.
func fuenteDisponible(caras ...string) string {
	dc := llamar(wGetDC, 0)
	defer llamar(wReleaseDC, 0, dc)
	for _, cara := range caras {
		f := crearFuente(cara, -13, 400)
		viejo := llamar(wSelectObject, dc, f)
		var buf [64]uint16
		wGetTextFaceW.Call(dc, uintptr(len(buf)), uintptr(unsafe.Pointer(&buf[0])))
		llamar(wSelectObject, dc, viejo)
		llamar(wDeleteObject, f)
		if strings.EqualFold(windows.UTF16ToString(buf[:]), cara) {
			return cara
		}
	}
	return caras[len(caras)-1]
}

func (v *ventana) brocha(c uint32) uintptr {
	b := v.brochas[c]
	if b == 0 {
		b = llamar(wCreateSolidBrush, uintptr(c))
		v.brochas[c] = b
	}
	return b
}

// DIB de 32 bits donde se pinta todo, con alfa.
// Nace con el ancho máximo: la ventana cambia de ancho en cada fotograma al salir el panel.
func (v *ventana) lienzo(ancho, alto int32) uintptr {
	if v.lienzoDC != 0 && v.lienzoW >= ancho && v.lienzoH >= alto {
		return v.lienzoDC
	}
	if max := v.px(anchoLuna+huecoPanel+anchoPanel) + v.px(anchoPanel)/16 + 1; ancho < max {
		ancho = max
	}
	if v.lienzoDC != 0 {
		llamar(wSelectObject, v.lienzoDC, v.lienzoViejo)
		llamar(wDeleteObject, v.lienzoBMP)
		llamar(wDeleteDC, v.lienzoDC)
		v.lienzoDC, v.pixeles = 0, nil
	}
	bi := bitmapInfoHeaderW{biWidth: ancho, biHeight: -alto, biPlanes: 1, biBitCount: 32}
	bi.biSize = uint32(unsafe.Sizeof(bi))
	var bits uintptr
	bmp, _, _ := wCreateDIBSection.Call(0, uintptr(unsafe.Pointer(&bi)), 0, uintptr(unsafe.Pointer(&bits)), 0, 0)
	if bmp == 0 || bits == 0 {
		return 0
	}
	v.lienzoDC = llamar(wCreateCompatibleDC, 0)
	v.lienzoBMP = bmp
	v.lienzoViejo = llamar(wSelectObject, v.lienzoDC, bmp)
	v.lienzoW, v.lienzoH = ancho, alto
	v.pixeles = unsafe.Slice((*uint32)(punteroDe(bits)), int(ancho*alto))
	return v.lienzoDC
}

// Las formas son distancias con signo al borde, negativas dentro.
// Así el suavizado no depende del tamaño ni de la escala.

type distancia func(x, y float64) float64

type capa struct {
	d     distancia
	color uint32
}

func circulo(cx, cy, r float64) distancia {
	return func(x, y float64) float64 { return math.Hypot(x-cx, y-cy) - r }
}

// Distancia aproximada a una elipse; es exacta en el borde, que es lo que importa para el
// suavizado.
func elipse(cx, cy, a, b float64) distancia {
	return func(x, y float64) float64 {
		px, py := x-cx, y-cy
		k0 := math.Hypot(px/a, py/b)
		k1 := math.Hypot(px/(a*a), py/(b*b))
		if k1 == 0 {
			return -math.Min(a, b)
		}
		return k0 * (k0 - 1) / k1
	}
}

func segmento(ax, ay, bx, by, r float64) distancia {
	return func(x, y float64) float64 {
		px, py, dx, dy := x-ax, y-ay, bx-ax, by-ay
		h := math.Max(0, math.Min(1, (px*dx+py*dy)/(dx*dx+dy*dy)))
		return math.Hypot(px-dx*h, py-dy*h) - r
	}
}

func caja(cx, cy, hx, hy, r float64) distancia {
	return func(x, y float64) float64 {
		qx, qy := math.Abs(x-cx)-hx+r, math.Abs(y-cy)-hy+r
		return math.Hypot(math.Max(qx, 0), math.Max(qy, 0)) + math.Min(math.Max(qx, qy), 0) - r
	}
}

func contorno(d distancia, grosor float64) distancia {
	return func(x, y float64) float64 { return math.Abs(d(x, y)) - grosor }
}

func unir(ds ...distancia) distancia {
	return func(x, y float64) float64 {
		m := math.Inf(1)
		for _, d := range ds {
			m = math.Min(m, d(x, y))
		}
		return m
	}
}

func quitar(a, b distancia) distancia {
	return func(x, y float64) float64 { return math.Max(a(x, y), -b(x, y)) }
}

func girar(d distancia, ang float64) distancia {
	c, s := math.Cos(ang), math.Sin(ang)
	return func(x, y float64) float64 { return d(x*c+y*s, -x*s+y*c) }
}

// Con `unidad` > 0, las formas van de -1 a 1 (medio lado `unidad` px); con 0, en píxeles.
// Devuelve BGRA, recto o premultiplicado.
func rasterizar(ancho, alto int32, unidad float64, capas []capa, premultiplicado bool) []uint32 {
	pix := make([]uint32, int(ancho*alto))
	escala := 1.0
	if unidad > 0 {
		escala = unidad
	}
	for py := int32(0); py < alto; py++ {
		for px := int32(0); px < ancho; px++ {
			x, y := float64(px)+0.5, float64(py)+0.5
			if unidad > 0 {
				x, y = (x-unidad)/unidad, (y-unidad)/unidad
			}
			var r, g, b, a float64
			for _, c := range capas {
				al := limitar(0.5-c.d(x, y)*escala, 0, 1)
				if al <= 0 {
					continue
				}
				cr, cg, cb := float64(c.color&0xFF), float64(c.color>>8&0xFF), float64(c.color>>16&0xFF)
				na := al + a*(1-al)
				r = (cr*al + r*a*(1-al)) / na
				g = (cg*al + g*a*(1-al)) / na
				b = (cb*al + b*a*(1-al)) / na
				a = na
			}
			if premultiplicado {
				r, g, b = r*a, g*a, b*a
			}
			pix[py*ancho+px] = uint32(math.Round(a*255))<<24 | uint32(math.Round(r))<<16 | uint32(math.Round(g))<<8 | uint32(math.Round(b))
		}
	}
	return pix
}

func dibCon(ancho, alto int32, pix []uint32) uintptr {
	bi := bitmapInfoHeaderW{biWidth: ancho, biHeight: -alto, biPlanes: 1, biBitCount: 32}
	bi.biSize = uint32(unsafe.Sizeof(bi))
	var bits uintptr
	bmp, _, _ := wCreateDIBSection.Call(0, uintptr(unsafe.Pointer(&bi)), 0, uintptr(unsafe.Pointer(&bits)), 0, 0)
	if bmp == 0 || bits == 0 {
		return 0
	}
	copy(unsafe.Slice((*uint32)(punteroDe(bits)), len(pix)), pix)
	return bmp
}

// Dibuja el sprite una vez y lo guarda. Si se acumulan demasiados (cada color intermedio de una
// animación cuenta), se descartan y se recrean.
func (v *ventana) sprite(dc uintptr, clave string, ancho, alto int32, unidad float64, capas func() []capa) (sprite, bool) {
	if s, ok := v.sprites[clave]; ok {
		return s, true
	}
	if len(v.sprites) > 800 {
		v.olvidarSprites()
	}
	bmp := dibCon(ancho, alto, rasterizar(ancho, alto, unidad, capas(), true))
	if bmp == 0 {
		return sprite{}, false
	}
	s := sprite{dc: llamar(wCreateCompatibleDC, dc), bmp: bmp}
	s.viejo = llamar(wSelectObject, s.dc, bmp)
	v.sprites[clave] = s
	return s, true
}

func (v *ventana) olvidarSprites() {
	for _, s := range v.sprites {
		llamar(wSelectObject, s.dc, s.viejo)
		llamar(wDeleteObject, s.bmp)
		llamar(wDeleteDC, s.dc)
	}
	v.sprites = map[string]sprite{}
	v.mascaras = map[string][]uint8{}
}

func mezclarSprite(dc uintptr, x, y, ancho, alto int32, s sprite, sx, sy int32) {
	llamar(wGdiAlphaBlend, dc, uintptr(x), uintptr(y), uintptr(ancho), uintptr(alto),
		s.dc, uintptr(sx), uintptr(sy), uintptr(ancho), uintptr(alto), mezclaAlfa)
}

func (v *ventana) icono(e estadoEnlace, tam int32) uintptr {
	clave := fmt.Sprintf("%d/%d", e, tam)
	if ico := v.iconos[clave]; ico != 0 {
		return ico
	}
	ico := crearIcono(tam, colorDeEnlace(e))
	v.iconos[clave] = ico
	return ico
}

func capasDelLogo(centro uint32) []capa {
	return []capa{
		{circulo(0, 0, 0.97), colTarjeta},
		{contorno(circulo(0, 0, 0.97), 0.035), colBorde},
		{contorno(circulo(0, 0, 0.66), 0.1), colAcento},
		{circulo(0, 0, 0.3), centro},
	}
}

func crearIcono(tam int32, centro uint32) uintptr {
	if tam <= 0 {
		return 0
	}
	color := dibCon(tam, tam, rasterizar(tam, tam, float64(tam)/2, capasDelLogo(centro), false))
	if color == 0 {
		return 0
	}
	// La máscara no se usa con un color de 32 bits con alfa, pero tiene que
	// existir y estar a cero.
	mascara := make([]byte, int((tam+15)/16*2*tam))
	mask, _, _ := wCreateBitmap.Call(uintptr(tam), uintptr(tam), 1, 1, uintptr(unsafe.Pointer(&mascara[0])))
	ii := iconInfoW{fIcon: 1, hbmMask: mask, hbmColor: color}
	ico, _, _ := wCreateIconIndirect.Call(uintptr(unsafe.Pointer(&ii)))
	llamar(wDeleteObject, mask)
	llamar(wDeleteObject, color)
	return ico
}

func capasDeGlifo(id string, color, extra uint32, giro float64, lado int32) []capa {
	switch id {
	case "flecha":
		// Apunta hacia donde sale el panel; al abrirse gira media vuelta y
		// apunta de vuelta al borde.
		s := float64(lado)
		return []capa{{girar(unir(
			segmento(0.22*s, -0.48, -0.2*s, 0, 0.11),
			segmento(-0.2*s, 0, 0.22*s, 0.48, 0.11),
		), giro), color}}
	case "desplegar":
		// El chevron de las secciones: › plegada, gira hacia abajo al abrirse.
		return []capa{{girar(unir(
			segmento(-0.22, -0.5, 0.26, 0, 0.13),
			segmento(0.26, 0, -0.22, 0.5, 0.13),
		), giro), color}}
	case "conexion":
		return []capa{
			{contorno(circulo(0, 0, 0.7), 0.1), color},
			{circulo(0, 0, 0.33), extra},
		}
	case "tarea":
		var brazos []distancia
		for k := 0; k < 4; k++ {
			brazos = append(brazos, girar(segmento(-0.74, 0, 0.74, 0, 0.1), float64(k)*math.Pi/4))
		}
		return []capa{{girar(unir(brazos...), giro), color}}
	case "estadisticas":
		c := []capa{{unir(
			caja(-0.56, 0.35, 0.15, 0.4, 0.07),
			caja(0, 0.05, 0.15, 0.7, 0.07),
			caja(0.56, 0.2, 0.15, 0.55, 0.07),
		), color}}
		if extra != 0 {
			c = append(c, capa{circulo(0.68, -0.68, 0.27), colBarraFondo}, capa{circulo(0.68, -0.68, 0.19), extra})
		}
		return c
	case "ordenes":
		return []capa{{girar(caja(0, 0, 0.52, 0.52, 0.1), math.Pi/4), color}}
	case "actividad":
		return []capa{{unir(
			contorno(caja(0, 0, 0.84, 0.7, 0.2), 0.08),
			segmento(-0.46, -0.24, -0.16, 0, 0.085),
			segmento(-0.16, 0, -0.46, 0.24, 0.085),
			segmento(0.04, 0.27, 0.42, 0.27, 0.085),
		), color}}
	case "ajustes":
		dientes := []distancia{circulo(0, 0, 0.58)}
		for k := 0; k < 8; k++ {
			dientes = append(dientes, girar(caja(0.68, 0, 0.2, 0.15, 0.05), float64(k)*math.Pi/4))
		}
		return []capa{{quitar(unir(dientes...), circulo(0, 0, 0.25)), color}}
	case "agarre":
		return []capa{{unir(circulo(-0.55, 0, 0.16), circulo(0, 0, 0.16), circulo(0.55, 0, 0.16)), color}}
	}
	return nil
}

func (v *ventana) glifo(dc uintptr, id string, cx, cy, tam int32, color, extra uint32, giro float64) {
	clave := fmt.Sprintf("g/%s/%d/%x/%x/%.3f/%d", id, tam, color, extra, giro, v.lado)
	s, ok := v.sprite(dc, clave, tam, tam, float64(tam)/2, func() []capa {
		return capasDeGlifo(id, color, extra, giro, v.lado)
	})
	if ok {
		mezclarSprite(dc, cx-tam/2, cy-tam/2, tam, tam, s, 0, 0)
	}
}

// Primitivas

func (v *ventana) rect(dc uintptr, x, y, ancho, alto int32, c uint32) {
	if ancho <= 0 || alto <= 0 {
		return
	}
	r := rectW{x, y, x + ancho, y + alto}
	wFillRect.Call(dc, uintptr(unsafe.Pointer(&r)), v.brocha(c))
}

// Rectángulo de esquinas redondeadas de radio `radio`.
// Las esquinas vienen de un sprite suavizado; lados e interior, rectos.
func (v *ventana) marco(dc uintptr, x, y, ancho, alto, radio int32, relleno, borde uint32) {
	if ancho <= 0 || alto <= 0 {
		return
	}
	r := min32(radio, min32(ancho/2, alto/2))
	if r < 2 {
		v.rect(dc, x, y, ancho, alto, borde)
		v.rect(dc, x+1, y+1, ancho-2, alto-2, relleno)
		return
	}
	fr := float64(r)
	s, ok := v.sprite(dc, fmt.Sprintf("e/%d/%x/%x", r, relleno, borde), 2*r, 2*r, 0, func() []capa {
		return []capa{
			{caja(fr, fr, fr, fr, fr), relleno},
			{contorno(caja(fr, fr, fr-0.5, fr-0.5, fr-0.5), 0.5), borde},
		}
	})
	if !ok {
		v.rect(dc, x, y, ancho, alto, relleno)
		return
	}
	mezclarSprite(dc, x, y, r, r, s, 0, 0)
	mezclarSprite(dc, x+ancho-r, y, r, r, s, r, 0)
	mezclarSprite(dc, x, y+alto-r, r, r, s, 0, r)
	mezclarSprite(dc, x+ancho-r, y+alto-r, r, r, s, r, r)
	v.rect(dc, x+r, y+1, ancho-2*r, alto-2, relleno)
	v.rect(dc, x+1, y+r, r-1, alto-2*r, relleno)
	v.rect(dc, x+ancho-r, y+r, r-1, alto-2*r, relleno)
	v.rect(dc, x+r, y, ancho-2*r, 1, borde)
	v.rect(dc, x+r, y+alto-1, ancho-2*r, 1, borde)
	v.rect(dc, x, y+r, 1, alto-2*r, borde)
	v.rect(dc, x+ancho-1, y+r, 1, alto-2*r, borde)
}

func (v *ventana) circulo(dc uintptr, cx, cy, radio int32, c uint32) {
	tam := 2*radio + 2
	fr := float64(radio)
	s, ok := v.sprite(dc, fmt.Sprintf("p/%d/%x", radio, c), tam, tam, 0, func() []capa {
		return []capa{{circulo(fr+1, fr+1, fr+0.5), c}}
	})
	if ok {
		mezclarSprite(dc, cx-radio-1, cy-radio-1, tam, tam, s, 0, 0)
	}
}

// Se usa para fundir el contenido del panel al aparecer.
func (v *ventana) velo(dc uintptr, x, y, ancho, alto int32, c uint32, alfa float64) {
	a := uint32(math.Round(limitar(alfa, 0, 1) * 255))
	if a == 0 || ancho <= 0 || alto <= 0 {
		return
	}
	s, ok := v.sprite(dc, fmt.Sprintf("v/%x", c), 1, 1, 0, func() []capa {
		return []capa{{func(x, y float64) float64 { return -1 }, c}}
	})
	if ok {
		llamar(wGdiAlphaBlend, dc, uintptr(x), uintptr(y), uintptr(ancho), uintptr(alto), s.dc, 0, 0, 1, 1, uintptr(a<<16))
	}
}

func (v *ventana) escribir(dc uintptr, s string, x, y, ancho, alto int32, fuente uintptr, c uint32, formato uintptr) {
	if s == "" || ancho <= 0 || alto <= 0 {
		return
	}
	if formato&(dtEndEllipsis|dtPathEllipsis) != 0 {
		s = v.ajustar(dc, s, ancho, fuente, formato&dtPathEllipsis != 0)
		formato &^= dtEndEllipsis | dtPathEllipsis
	}
	u := utf16.Encode([]rune(s))
	r := rectW{x, y, x + ancho, y + alto}
	llamar(wSelectObject, dc, fuente)
	llamar(wSetTextColor, dc, uintptr(c))
	wDrawTextW.Call(dc, uintptr(unsafe.Pointer(&u[0])), uintptr(len(u)), uintptr(unsafe.Pointer(&r)),
		formato|dtSingleLine|dtVCenter|dtNoPrefix)
}

func (v *ventana) medir(dc uintptr, s string, fuente uintptr) int32 {
	if s == "" {
		return 0
	}
	u := utf16.Encode([]rune(s))
	var t tamW
	llamar(wSelectObject, dc, fuente)
	wGetTextExtentPoint32W.Call(dc, uintptr(unsafe.Pointer(&u[0])), uintptr(len(u)), uintptr(unsafe.Pointer(&t)))
	return t.cx
}

type claveAjuste struct {
	s      string
	ancho  int32
	fuente uintptr
	ruta   bool
}

// Recorta `s` con «…» para que quepa en `ancho`; con `ruta`, corta en medio y conserva la última
// carpeta. Cacheado por texto, ancho y fuente.
func (v *ventana) ajustar(dc uintptr, s string, ancho int32, fuente uintptr, ruta bool) string {
	k := claveAjuste{s, ancho, fuente, ruta}
	if r, ok := v.ajustes[k]; ok {
		return r
	}
	r := s
	if v.medir(dc, s, fuente) > ancho {
		const puntos = "…"
		disponible := ancho - v.medir(dc, puntos, fuente)
		r = ""
		if ruta {
			if i := strings.LastIndexAny(s, `\/`); i > 0 {
				final := s[i:]
				if cabe := disponible - v.medir(dc, final, fuente); cabe > 0 {
					r = v.cabeEn(dc, s[:i], cabe, fuente) + puntos + final
				}
			}
		}
		if r == "" {
			r = v.cabeEn(dc, s, disponible, fuente) + puntos
		}
	}
	if len(v.ajustes) > 4000 {
		v.ajustes = map[claveAjuste]string{} // los que llevan la hora cambian cada segundo
	}
	v.ajustes[k] = r
	return r
}

// cabeEn: el trozo inicial de `s` que cabe en `ancho` píxeles, en una llamada.
func (v *ventana) cabeEn(dc uintptr, s string, ancho int32, fuente uintptr) string {
	if ancho <= 0 || s == "" {
		return ""
	}
	u := utf16.Encode([]rune(s))
	var cabe int32
	var t tamW
	llamar(wSelectObject, dc, fuente)
	wGetTextExtentExPointW.Call(dc, uintptr(unsafe.Pointer(&u[0])), uintptr(len(u)), uintptr(ancho),
		uintptr(unsafe.Pointer(&cabe)), 0, uintptr(unsafe.Pointer(&t)))
	n := int(cabe)
	if n > len(u) {
		n = len(u)
	}
	if n > 0 && n < len(u) && u[n-1] >= 0xD800 && u[n-1] < 0xDC00 {
		n--  // Partir un par dejaría un carácter roto.
	}
	if n <= 0 {
		return ""
	}
	return strings.TrimRight(string(utf16.Decode(u[:n])), " ")
}

func max32(a, b int32) int32 {
	if a > b {
		return a
	}
	return b
}

func min32(a, b int32) int32 {
	if a < b {
		return a
	}
	return b
}

func interseccion(a, b rectW) rectW {
	return rectW{max32(a.left, b.left), max32(a.top, b.top), min32(a.right, b.right), min32(a.bottom, b.bottom)}
}

// Limita lo que se pinta y dónde se hace clic a un rectángulo;
// el cuerpo del panel se desplaza por debajo de su cabecera.
func (v *ventana) recortar(dc uintptr, r rectW) {
	llamar(wSaveDC, dc)
	llamar(wIntersectClipRect, dc, uintptr(r.left), uintptr(r.top), uintptr(r.right), uintptr(r.bottom))
	if n := len(v.recortes); n > 0 {
		r = interseccion(r, v.recortes[n-1])
	}
	v.recortes = append(v.recortes, r)
}

func (v *ventana) soltarRecorte(dc uintptr) {
	llamar(wRestoreDC, dc, ^uintptr(0)) // -1: el último guardado
	v.recortes = v.recortes[:len(v.recortes)-1]
}

// Indica si la franja [y0, y1) queda fuera del recorte actual.
// Pintarla sería gastar DrawText en algo que no se ve.
func (v *ventana) fueraDeVista(y0, y1 int32) bool {
	n := len(v.recortes)
	if n == 0 {
		return false
	}
	r := v.recortes[n-1]
	return y1 <= r.top || y0 >= r.bottom
}

func (v *ventana) zona(id string, x, y, ancho, alto int32) {
	r := rectW{x, y, x + ancho, y + alto}
	if n := len(v.recortes); n > 0 {
		r = interseccion(r, v.recortes[n-1])
		if r.left >= r.right || r.top >= r.bottom {
			return
		}
	}
	v.zonas = append(v.zonas, zona{id, r})
}

// Devuelve el id de la zona bajo el punto. Gana la última añadida, así un enlace dentro
// de una cabecera recibe el clic en vez de la cabecera.
func (v *ventana) zonaEn(x, y int32) string {
	for i := len(v.zonas) - 1; i >= 0; i-- {
		r := v.zonas[i].r
		if x >= r.left && x < r.right && y >= r.top && y < r.bottom {
			return v.zonas[i].id
		}
	}
	return ""
}

func zonaClicable(id string) bool {
	return strings.HasPrefix(id, "sec:") || strings.HasPrefix(id, "bar:") || id == "log:abrir" || id == "log:final" || id == "asa"
}

func (v *ventana) latiendo(c uint32) uint32 {
	if v.pulso%2 == 0 {
		return c
	}
	return mezclar(c, colTarjeta, 0.55)
}

// Procedimiento de ventana

func procVentana(hwnd, msg, wparam, lparam uintptr) (res uintptr) {
	v := laVentana
	if v == nil {
		return llamar(wDefWindowProcW, hwnd, msg, wparam, lparam)
	}
	if v.hwnd == 0 {
		v.hwnd = hwnd // mensajes que llegan durante CreateWindowExW
	}
	// Un fallo al pintar no debe tumbar el Sentinel: se registra, la ventana muestra un aviso
	// y el enlace sigue funcionando.
	defer func() {
		if r := recover(); r != nil {
			if v.fallo == "" {
				logger.Printf("[Sentinel] ⚠️ La ventana falló (%v); el Sentinel sigue conectado. %s", r, recortar(string(debug.Stack()), 900))
			}
			v.fallo = fmt.Sprint(r)
			v.recortes = nil
			// RestoreDC(1) descarta los SaveDC que deja un pánico a mitad de pintado.
			// El DC del lienzo se reutiliza; sin eso el aviso de fallo sale recortado.
			if v.lienzoDC != 0 {
				llamar(wRestoreDC, v.lienzoDC, 1)
			}
			res = llamar(wDefWindowProcW, hwnd, msg, wparam, lparam)
		}
	}()

	switch msg {
	case wmPaint:
		// La ventana en capas se pinta con presentar(); un WM_PAINT que llegue igualmente se valida
		// sin pintar.
		var ps paintStructW
		wBeginPaint.Call(hwnd, uintptr(unsafe.Pointer(&ps)))
		wEndPaint.Call(hwnd, uintptr(unsafe.Pointer(&ps)))
		return 0
	case wmPresentar:
		v.presentar()
		return 0
	case wmEraseBkgnd:
		return 1  // Borrar el fondo haría parpadear.
	case wmTimer:
		switch wparam {
		case relojTick:
			v.alTick()
		case relojAnimacion:
			v.fotograma()
		case relojGiro:
			v.repintar()
		case relojBarra:
			llamar(wKillTimer, v.hwnd, relojBarra)
			v.despertar()
		case relojOcultar:
			v.alOcultar()
		case relojAsomar:
			v.alAsomar()
		}
		return 0
	case wmSize:
		return 0  // El tamaño lo establece presentar().
	case wmMouseActivate:
		return maNoActivate  // Pulsarla no quita el foco a otra ventana.
	case wmNcHitTest:
		// La luna (menos sus iconos) sirve para arrastrarla.
		x, y := coordenadas(lparam)
		p := puntoW{x, y}
		wScreenToClient.Call(hwnd, uintptr(unsafe.Pointer(&p)))
		if v.dentroDeLaLuna(p.x, p.y) && !strings.HasPrefix(v.zonaEn(p.x, p.y), "bar:") {
			return htCaption
		}
		return htClient
	case wmNcLButtonDbl:
		return 0  // Doble clic en la zona de arrastre no maximiza.
	case wmEnterSizeMove:
		// Si se agarra mientras se oculta, vuelve a aparecer, para no quedar escondida en la mano
		// del usuario.
		v.asomar()
		v.arrastrando, v.anchoArrastre = true, v.geo.ancho
		return 0
	case wmExitSizeMove:
		v.arrastrando = false
		v.alSoltar()
		v.programarOcultar(2 * esperaOcultar)  // Tras arrastrar no llega salida del ratón: espera el doble.
		return 0
	case wmMouseWheel:
		v.alRueda(wparam, lparam)
		return 0
	case wmMouseMove:
		v.alMoverRaton(lparam)
		return 0
	case wmNcMouseMove:
		// Ratón sobre el cuerpo de la luna (la zona de arrastre).
		if !v.siguiendoCuerpo {
			t := trackMouseEventW{dwFlags: tmeLeave | tmeNoCliente, hwndTrack: v.hwnd}
			t.cbSize = uint32(unsafe.Sizeof(t))
			wTrackMouseEvent.Call(uintptr(unsafe.Pointer(&t)))
			v.siguiendoCuerpo = true
		}
		llamar(wKillTimer, v.hwnd, relojOcultar)
		if v.escondiendose() {
			v.asomar()
		}
	case wmNcMouseLeave:
		v.siguiendoCuerpo = false
		v.programarOcultar(esperaOcultar)
		return 0
	case wmMouseLeave:
		v.siguiendoRaton = false
		if v.encima != "" {
			v.encima = ""
			v.despertar()
		}
		llamar(wKillTimer, v.hwnd, relojAsomar)
		v.esperandoAsomo = false
		v.programarOcultar(esperaOcultar)
		return 0
	case wmLButtonDown:
		v.alClic(lparam)
		return 0
	case wmSetCursor:
		switch loword(lparam) {
		case htCaption:
			llamar(wSetCursor, v.cursorMover)
			return 1
		case htClient:
			var p puntoW
			wGetCursorPos.Call(uintptr(unsafe.Pointer(&p)))
			wScreenToClient.Call(hwnd, uintptr(unsafe.Pointer(&p)))
			if v.fallo == "" && zonaClicable(v.zonaEn(p.x, p.y)) {
				llamar(wSetCursor, v.cursorMano)
			} else {
				llamar(wSetCursor, v.cursorFlecha)
			}
			return 1
		}
	case wmDpiChanged:
		v.dpi = int32(loword(wparam))
		v.crearFuentes()
		v.olvidarSprites()
		v.presentar()
		return 0
	case wmDisplayChange, wmSettingChange:
		// Ante un cambio de resolución o de barra de tareas, la luna se vuelve a pegar al borde.
		if cx, cy, ok := v.centroDeLaLuna(); ok {
			v.usarPantalla(llamar(wMonitorFromPoint, punto(cx, cy), monitorCercano))
		}
		v.presentar()
		return 0
	case wmAbrirPanel:
		v.abrirPanel(vistaTodo)
		return 0
	case wmClose:
		v.pedirCierre()
		return 0
	case wmDestroy:
		llamar(wPostQuitMessage, 0)
		return 0
	}
	return llamar(wDefWindowProcW, hwnd, msg, wparam, lparam)
}

// Pide un presentar() para cuando el hilo esté libre; varias peticiones seguidas se agrupan en una.
func (v *ventana) repintar() {
	if v.pendiente || v.hwnd == 0 {
		return
	}
	v.pendiente = true
	llamar(wPostMessageW, v.hwnd, wmPresentar, 0, 0)
}

func (v *ventana) alTick() {
	v.pulso++
	antes := v.foto.lineasTotal
	v.foto = fotoDelSentinel()
	// Al leer hacia atrás, las líneas nuevas no deben mover lo que se muestra: se compensa
	// desdeFinal.
	if nuevas := v.foto.lineasTotal - antes; nuevas > 0 && v.desdeFinal > 0 {
		v.desdeFinal += nuevas
	}
	// El asterisco solo gira con el panel plegado: abierto, la tarea ya se ve dentro.
	// Repintar el panel en cada paso del giro costaría CPU.
	if trabajando := len(v.foto.enCurso) > 0 && v.panel.x <= 0.001 && v.asomo.x > 0.001; trabajando != v.girando {
		v.girando = trabajando
		if trabajando {
			llamar(wSetTimer, v.hwnd, relojGiro, cadaGiro, 0)
		} else {
			llamar(wKillTimer, v.hwnd, relojGiro)
		}
	}
	v.repintar()
}

func (v *ventana) alMoverRaton(lparam uintptr) {
	x, y := coordenadas(lparam)
	if !v.siguiendoRaton {
		t := trackMouseEventW{dwFlags: tmeLeave, hwndTrack: v.hwnd}
		t.cbSize = uint32(unsafe.Sizeof(t))
		wTrackMouseEvent.Call(uintptr(unsafe.Pointer(&t)))
		v.siguiendoRaton = true
	}
	id := v.zonaEn(x, y)
	if id != v.encima {
		v.encima = id
		v.despertar()
	}
	llamar(wKillTimer, v.hwnd, relojOcultar) // el ratón está encima: no se esconde
	if id != "asa" && id != "" && v.escondiendose() {
		v.asomar() // volvió a un icono mientras se iba
	}
	if id == "asa" && !v.esperandoAsomo {
		v.esperandoAsomo = true
		llamar(wSetTimer, v.hwnd, relojAsomar, uintptr(esperaAsomar/time.Millisecond), 0)
	}
}

func (v *ventana) alClic(lparam uintptr) {
	x, y := coordenadas(lparam)
	id := v.zonaEn(x, y)
	switch {
	case id == "asa":
		v.asomar() // pulsar el palito la saca sin esperar
	case id == "bar:abrir":
		if v.panelAbierto() {
			v.cerrarPanel()
		} else {
			v.abrirPanel(vistaTodo)
		}
	case id == "bar:ajustes":
		v.menuAjustes()
	case strings.HasPrefix(id, "bar:"):
		vista := strings.TrimPrefix(id, "bar:")
		if v.panelAbierto() && v.vista == vista {
			v.cerrarPanel()
		} else {
			v.abrirPanel(vista)
		}
	case strings.HasPrefix(id, "sec:"):
		s := strings.TrimPrefix(id, "sec:")
		v.fraccion(s) // que exista antes de cambiarle el objetivo
		v.plegadas[s] = !v.plegadas[s]
		v.fracciones[s].objetivo = 1
		if v.plegadas[s] {
			v.fracciones[s].objetivo = 0
		}
		v.guardarAlParar = true
		v.despertar()
	case id == "log:abrir":
		v.abrirLog()
	case id == "log:final":
		v.desdeFinal = 0
		v.repintar()
	}
}

func (v *ventana) menuAjustes() {
	menu := llamar(wCreatePopupMenu)
	if menu == 0 {
		return
	}
	defer llamar(wDestroyMenu, menu)
	otroLado := "Pasar al borde izquierdo"
	if v.lado < 0 {
		otroLado = "Pasar al borde derecho"
	}
	for _, e := range []struct {
		id    uintptr
		texto string
	}{
		{menuPanelCompleto, "Ver el panel completo"},
		{menuAbrirLog, "Abrir el log completo"},
		{menuCambiarLado, otroLado},
		{menuOcultable, "Esconderse sola en el borde"},
		{0, ""},
		{menuCerrar, "Cerrar el Sentinel…"},
	} {
		if e.id == 0 {
			llamar(wAppendMenuW, menu, mfSeparator, 0, 0)
			continue
		}
		banderas := uintptr(mfString)
		if e.id == menuOcultable && v.ocultable {
			banderas |= mfChecked
		}
		t := utf16Ptr(e.texto)
		wAppendMenuW.Call(menu, banderas, e.id, uintptr(unsafe.Pointer(t)))
	}
	c := v.celdaDe("ajustes")
	p := puntoW{c.left, c.bottom}
	formato := uintptr(tpmReturnCmd | tpmBottomAlign | tpmRightAlign)
	if v.lado < 0 {
		p.x = c.right
		formato = tpmReturnCmd | tpmBottomAlign
	}
	wClientToScreen.Call(v.hwnd, uintptr(unsafe.Pointer(&p)))
	// Activar la luna antes del menú: sin eso no se cierra al pulsar fuera.
	// Devolver después el primer plano; si no, el teclado queda en la luna.
	antes := llamar(wGetForegroundWindow)
	llamar(wSetForegroundWindow, v.hwnd)
	v.menuAbierto = true
	elegido := llamar(wTrackPopupMenu, menu, formato, uintptr(p.x), uintptr(p.y), 0, v.hwnd, 0)
	v.menuAbierto = false
	llamar(wPostMessageW, v.hwnd, 0, 0, 0)
	// Ratón en el menú, fuera de la luna, sin panel: la luna se programa para esconderse.
	defer v.programarOcultar(esperaOcultar)
	devolver := func() {
		if antes != 0 && antes != v.hwnd && llamar(wIsWindow, antes) != 0 {
			llamar(wSetForegroundWindow, antes)
		}
	}
	switch elegido {
	case menuPanelCompleto:
		devolver()
		v.abrirPanel(vistaTodo)
	case menuAbrirLog:
		v.abrirLog() // el editor del log se queda con el primer plano
	case menuCambiarLado:
		devolver()
		v.moverA(-v.lado, v.centroY)
	case menuOcultable:
		devolver()
		v.ocultable = !v.ocultable
		if !v.ocultable {
			v.asomar()
		}
		v.guardarPreferencias()
	case menuCerrar:
		if v.pedirCierre(); !v.cerrarPedido {
			devolver()
		}
	default:
		devolver()
	}
}

func (v *ventana) alRueda(wparam, lparam uintptr) {
	delta := int32(int16(hiword(wparam)))
	x, y := coordenadas(lparam)
	p := puntoW{x, y}
	wScreenToClient.Call(v.hwnd, uintptr(unsafe.Pointer(&p)))
	if id := v.zonaEn(p.x, p.y); id == "log:cuerpo" || id == "log:final" {
		// Tres líneas por muesca. Los paneles táctiles mandan trozos de muesca: lo que
		// sobra se acumula en ruedaLog.
		v.ruedaLog += delta
		lineas := v.ruedaLog / 40
		v.ruedaLog -= lineas * 40
		v.moverLog(int(lineas))
		return
	}
	v.despObj -= float64(delta) * float64(v.px(72)) / 120
	v.ultimaRueda = time.Now()
	llamar(wSetTimer, v.hwnd, relojBarra, 900, 0)
	v.limitarDesplazamiento()
	v.despertar()
}

func (v *ventana) moverLog(lineas int) {
	v.desdeFinal += lineas
	if max := len(v.foto.lineas) - v.visiblesLog; v.desdeFinal > max {
		v.desdeFinal = max
	}
	if v.desdeFinal < 0 {
		v.desdeFinal = 0
	}
	v.repintar()
}

func (v *ventana) limitarDesplazamiento() {
	max := float64(v.altoContenido - v.altoVista)
	if max < 0 {
		max = 0
	}
	v.despObj = limitar(v.despObj, 0, max)
	if v.despF > max {
		v.despF = max
		v.desplazamiento = int32(math.Round(max))
	}
}

func (v *ventana) abrirLog() {
	ruta := v.foto.rutaLog
	if ruta == "" {
		return
	}
	verbo, fichero := utf16Ptr("open"), utf16Ptr(ruta)
	if r, _, _ := wShellExecuteW.Call(v.hwnd, uintptr(unsafe.Pointer(verbo)), uintptr(unsafe.Pointer(fichero)), 0, 0, swShowNormal); r <= 32 {
		logger.Printf("[Sentinel] ⚠️ No se pudo abrir el log (%s): código %d.", ruta, r)
	}
}

func (v *ventana) pedirCierre() {
	texto := "Si cierras el Sentinel, Atlas deja de poder trabajar en esta PC hasta que vuelva a abrirse."
	if AutoStart == "true" {
		texto += " Con el arranque automático volverá a abrirse solo más tarde."
	}
	texto += "\n\nPara quitarlo de en medio sin cortar la conexión, pliega el panel: la barra se queda en el borde.\n\n¿Cerrar el Sentinel de todos modos?"
	t, c := utf16Ptr(texto), utf16Ptr("Cerrar Atlas Sentinel")
	r, _, _ := wMessageBoxW.Call(v.hwnd, uintptr(unsafe.Pointer(t)), uintptr(unsafe.Pointer(c)), mbYesNo|mbIconWarning|mbDefButton2)
	if r != idYes {
		return
	}
	v.cerrarPedido = true
	v.guardarPreferencias()
	llamar(wDestroyWindow, v.hwnd)
}

// Cuenta los monitores del escritorio (SM_CMONITORS); 0 si GetSystemMetrics falla, como en un nodo
// sin pantallas.
const smCMonitors = 80

func numeroDePantallas() int {
	n, _, _ := wGetSystemMetrics.Call(uintptr(smCMonitors))
	if int32(n) < 0 {
		return 0
	}
	return int(int32(n))
}

// Solo con escritorio visible: en un servicio o por SSH el cuadro no se podría pulsar y el proceso
// no terminaría. Se da por leído a los dos minutos.
func avisarAlUsuario(titulo, texto string) {
	if !escritorioVisible() {
		return
	}
	listo := make(chan struct{})
	go func() {
		runtime.LockOSThread() // el cuadro vive en el hilo que lo abre
		t, c := utf16Ptr(texto), utf16Ptr(titulo)
		wMessageBoxW.Call(0, uintptr(unsafe.Pointer(t)), uintptr(unsafe.Pointer(c)), mbOK|mbIconError|mbSetForeground)
		close(listo)
	}()
	select {
	case <-listo:
	case <-time.After(2 * time.Minute):
	}
}

// Indica si hay un escritorio que alguien puede ver: falso en la sesión 0 (servicios) y sin
// WSF_VISIBLE (SSH, tareas sin sesión).
func escritorioVisible() bool {
	var sesion uint32
	if windows.ProcessIdToSessionId(windows.GetCurrentProcessId(), &sesion) == nil && sesion == 0 {
		return false
	}
	ws := llamar(wGetProcessWinSta)
	if ws == 0 {
		return false
	}
	var banderas struct {
		heredar, reservado int32
		banderas           uint32
	}
	var n uint32
	if r, _, _ := wGetUserObjectInfo.Call(ws, 1, uintptr(unsafe.Pointer(&banderas)), unsafe.Sizeof(banderas), uintptr(unsafe.Pointer(&n))); r == 0 {
		return false  // El 1 de la llamada es UOI_FLAGS.
	}
	return banderas.banderas&1 != 0 // WSF_VISIBLE
}

// Abre una página en el navegador del usuario, con sus sesiones.
// Nunca por cmd.exe ('&' parte la URL); si va elevado, primero explorer.exe.

var (
	wShellExecuteExW    = dllShell32.NewProc("ShellExecuteExW")
	wAllowSetForeground = dllUser32.NewProc("AllowSetForegroundWindow")
)

// shellExecuteInfo es SHELLEXECUTEINFOW (112 bytes en amd64).
type shellExecuteInfo struct {
	cbSize       uint32
	fMask        uint32
	hwnd         uintptr
	lpVerb       *uint16
	lpFile       *uint16
	lpParameters *uint16
	lpDirectory  *uint16
	nShow        int32
	hInstApp     uintptr
	lpIDList     uintptr
	lpClass      *uint16
	hkeyClass    uintptr
	dwHotKey     uint32
	hIcon        uintptr
	hProcess     uintptr
}

const (
	seeMaskNoAsync    = 0x00000100
	seeMaskFlagNoUI   = 0x00000400
	asfwAny           = 0xFFFFFFFF // ASFW_ANY
	plazoShellExecute = 10 * time.Second
)

func abrirEnNavegadorDelUsuario(direccion string) error {
	if !escritorioVisible() {
		return errSinEscritorio
	}
	// Sin AllowSetForegroundWindow la pestaña puede abrirse detrás: el proceso no
	// tiene el foco.
	llamar(wAllowSetForeground, asfwAny)
	maneras := []func(string) error{abrirConShellExecute, abrirConExplorer}
	if windows.GetCurrentProcessToken().IsElevated() {
		maneras = []func(string) error{abrirConExplorer, abrirConShellExecute}
	}
	var fallos []string
	for _, abrir := range maneras {
		err := abrir(direccion)
		if err == nil {
			return nil
		}
		fallos = append(fallos, err.Error())
	}
	return fmt.Errorf("%s", strings.Join(fallos, "; "))
}

// Una llamada a la vez: si una se cuelga, no ata otro hilo en cada vinculación.
// Mientras siga colgada, se usa explorer.exe directamente.
var shellExecuteSinAcumular llamadaSinAcumular

func abrirConShellExecute(direccion string) error {
	return shellExecuteSinAcumular.hacer("ShellExecuteEx", plazoShellExecute, func() error {
		// Sin Unlock: el hilo con COM muere con la goroutine.
		runtime.LockOSThread()
		llamar(wCoInitializeEx, 0, 0x2|0x4) // APARTMENTTHREADED | DISABLE_OLE1DDE
		info := shellExecuteInfo{
			fMask:  seeMaskNoAsync | seeMaskFlagNoUI,
			lpVerb: utf16Ptr("open"),
			lpFile: utf16Ptr(direccion),
			nShow:  swShowNormal,
		}
		info.cbSize = uint32(unsafe.Sizeof(info))
		if r, _, e := wShellExecuteExW.Call(uintptr(unsafe.Pointer(&info))); r == 0 {
			return fmt.Errorf("ShellExecuteEx no abrió la página (%v)", e)
		}
		return nil
	})
}

func abrirConExplorer(direccion string) error {
	explorer := "explorer.exe"
	if raiz := os.Getenv("SystemRoot"); raiz != "" {
		explorer = filepath.Join(raiz, "explorer.exe")
	}
	cmd := exec.Command(explorer)
	// La dirección va entre comillas y sin escapar: validarOrdenVinculacion ya
	// comprobó que no trae comillas ni espacios.
	cmd.SysProcAttr = &syscall.SysProcAttr{CmdLine: syscall.EscapeArg(explorer) + ` "` + direccion + `"`}
	if err := cmd.Start(); err != nil {
		return fmt.Errorf("explorer.exe no arrancó (%v)", err)
	}
	// explorer.exe sale enseguida y devuelve código 1 aunque abra la página; solo
	// se espera para no dejar el proceso a medias.
	go cmd.Wait()
	return nil
}

// Trae la ventana de la luna al frente y saca el panel completo. Devuelve false
// si no encuentra la ventana.
func traerVentanaAlFrente() bool {
	clase := utf16Ptr(claseVentana())
	h, _, _ := wFindWindowW.Call(uintptr(unsafe.Pointer(clase)), 0)
	if h == 0 {
		return false
	}
	if r, _, _ := wPostMessageW.Call(h, wmAbrirPanel, 0, 0); r == 0 {
		return false // no llegó: que el log no diga lo contrario
	}
	return true
}

func hayOtraVentana() bool {
	clase := utf16Ptr(claseVentana())
	h, _, _ := wFindWindowW.Call(uintptr(unsafe.Pointer(clase)), 0)
	return h != 0
}

// Pintado

// dentroDeLaLuna: el punto cae sobre la forma, no en su rectángulo.
func (v *ventana) dentroDeLaLuna(x, y int32) bool {
	l := v.geo.luna
	if x < l.left || x >= l.right || y < l.top || y >= l.bottom {
		return false
	}
	lw := l.right - l.left
	m := v.mascaraLuna(lw, l.bottom-l.top)
	return m[(y-l.top)*lw+(x-l.left)] > 0
}

// Hueco de un botón en la luna. Columna centrada en vertical; espacio alrededor de las secciones.
func (v *ventana) celdaDe(id string) rectW {
	l := v.geo.luna
	celda, hueco := v.px(celdaIcono), v.px(14)
	total := int32(0)
	for _, bid := range botonesBarra {
		if bid == "" {
			total += hueco
		} else {
			total += celda
		}
	}
	cx := (l.left + l.right) / 2
	y := l.top + (l.bottom-l.top-total)/2
	for _, bid := range botonesBarra {
		if bid == "" {
			y += hueco
			continue
		}
		if bid == id {
			return rectW{cx - celda/2, y, cx + celda/2, y + celda}
		}
		y += celda
	}
	return rectW{}
}

// Entrega la ventana entera a Windows en una llamada.
// Alfa 0 no hay ventana: se ve lo de debajo y los clics pasan allí.
func (v *ventana) presentar() {
	v.pendiente = false
	if v.hwnd == 0 {
		return
	}
	g := v.geometria()
	v.geo = g
	mem := v.lienzo(g.ancho, g.alto)
	if mem == 0 {
		return
	}
	llamar(wGdiFlush)
	clear(v.pixeles) // negro y transparente: solo existe lo que se pinte
	llamar(wSetBkMode, mem, bkTransparente)
	v.zonas, v.recortes = v.zonas[:0], v.recortes[:0]
	v.panelRect, v.panelVisible = rectW{}, rectW{}
	v.opacidadAsa = 0
	var opacidad float64
	if v.fallo != "" {
		opacidad = v.pintarFallo(mem, g)
	} else {
		opacidad = v.pintarPanel(mem, g)
		v.pintarAsa(mem, g)
		v.pintarLuna(mem, g)
	}
	llamar(wGdiFlush) // GDI puede ir con retraso: los píxeles tienen que estar ya
	v.aplicarAlfa(g, opacidad)

	tam := tamW{g.ancho, g.alto}
	origen := puntoW{0, 0}
	mezcla := [4]byte{0, 0, 255, 1} // AC_SRC_OVER, 0, opaca, AC_SRC_ALPHA
	if v.arrastrando {
		// Mientras la arrastra el usuario, el sitio lo pone él.
		wUpdateLayeredWindow.Call(v.hwnd, 0, 0, uintptr(unsafe.Pointer(&tam)), mem,
			uintptr(unsafe.Pointer(&origen)), 0, uintptr(unsafe.Pointer(&mezcla)), ulwAlpha)
		return
	}
	pos := puntoW{g.x + int32(math.Round(v.desfX.x)), g.y + int32(math.Round(v.desfY.x))}
	wUpdateLayeredWindow.Call(v.hwnd, 0, uintptr(unsafe.Pointer(&pos)), uintptr(unsafe.Pointer(&tam)), mem,
		uintptr(unsafe.Pointer(&origen)), 0, uintptr(unsafe.Pointer(&mezcla)), ulwAlpha)
}

// Escribe el alfa de cada píxel: máscara de la luna o rectángulo del panel.
// Lo pintado va premultiplicado sobre negro: basta escribir el alfa.
func (v *ventana) aplicarAlfa(g geometria, opacidad float64) {
	ancho, alto, paso := int(g.ancho), int(g.alto), int(v.lienzoW)
	if cap(v.alfa) < ancho*alto {
		v.alfa = make([]uint8, ancho*alto)
	}
	alfa := v.alfa[:ancho*alto]
	clear(alfa)
	pix := v.pixeles

	// Dibuja la luna solo en la parte que cae dentro de la ventana: al esconderse
	// se mete tras el borde de la pantalla.
	l := g.luna
	lw, lh := int(l.right-l.left), int(l.bottom-l.top)
	if x0, x1 := max(int(l.left), 0), min(int(l.right), ancho); x0 < x1 {
		m := v.mascaraLuna(int32(lw), int32(lh))
		for y := 0; y < lh; y++ {
			fila, origen := alfa[(int(l.top)+y)*ancho:], m[y*lw:]
			for x := x0; x < x1; x++ {
				if a := origen[x-int(l.left)]; a > fila[x] {
					fila[x] = a
				}
			}
		}
	}

	if op := v.opacidadAsa; op > 0 {
		a := g.asa
		aw, ah := int(a.right-a.left), int(a.bottom-a.top)
		m := v.mascaraAsa(int32(aw), int32(ah))
		for y := 0; y < ah; y++ {
			for x := 0; x < aw; x++ {
				i := (int(a.top)+y)*ancho + int(a.left) + x
				if c := uint8(float64(m[y*aw+x]) * op); c > alfa[i] {
					alfa[i] = c
				}
			}
		}
	}
	// La franja sensible se pinta con alfa 1 (invisible) para que el ratón la
	// detecte. Donde el alfa es 0, Windows pasa el ratón a lo que haya debajo.
	if v.asomo.objetivo == 0 && v.fallo == "" {
		z := interseccion(g.zonaAsa, rectW{0, 0, g.ancho, g.alto})
		for y := int(z.top); y < int(z.bottom); y++ {
			for x := int(z.left); x < int(z.right); x++ {
				if alfa[y*ancho+x] == 0 {
					alfa[y*ancho+x] = 1
				}
			}
		}
	}

	if pv := v.panelVisible; pv.right > pv.left && opacidad > 0 {
		op := uint32(math.Round(limitar(opacidad, 0, 1) * 255))
		pr := v.panelRect
		r := int(v.px(radioPanel))
		esq := v.esquinaPanel(int32(r))
		for y := int(pv.top); y < int(pv.bottom); y++ {
			dy := -1
			if y < int(pr.top)+r {
				dy = y - int(pr.top)
			} else if y >= int(pr.bottom)-r {
				dy = int(pr.bottom) - 1 - y
			}
			fila := pix[y*paso:]
			for x := int(pv.left); x < int(pv.right); x++ {
				c := uint32(255)
				if dy >= 0 {
					dx := -1
					if x < int(pr.left)+r {
						dx = x - int(pr.left)
					} else if x >= int(pr.right)-r {
						dx = int(pr.right) - 1 - x
					}
					if dx >= 0 {
						c = uint32(esq[dy*r+dx])
					}
				}
				alfa[y*ancho+x] = uint8(c * op / 255)
				if op < 255 {
					q := fila[x]
					fila[x] = ((q>>16&0xFF)*op/255)<<16 | ((q>>8&0xFF)*op/255)<<8 | (q&0xFF)*op/255
				}
			}
		}
	}

	for y := 0; y < alto; y++ {
		fila := pix[y*paso : y*paso+ancho]
		for x, a8 := range alfa[y*ancho : (y+1)*ancho] {
			a := uint32(a8)
			switch a {
			case 0:
				fila[x] = 0
			case 255:
				fila[x] |= 0xFF000000
			default:
				// Borde suavizado: el color nunca puede pasar del alfa.
				q := fila[x]
				fila[x] = a<<24 | min(q>>16&0xFF, a)<<16 | min(q>>8&0xFF, a)<<8 | min(q&0xFF, a)
			}
		}
	}
}

// mascaraLuna: cuánto tapa la luna cada píxel (0-255): es su alfa.
func (v *ventana) mascaraLuna(lw, lh int32) []uint8 {
	clave := fmt.Sprintf("luna/%d/%d/%d", lw, lh, v.lado)
	if m, ok := v.mascaras[clave]; ok {
		return m
	}
	d := capasDeLuna(lw, lh, v.lado)[0].d
	m := make([]uint8, int(lw*lh))
	for y := int32(0); y < lh; y++ {
		for x := int32(0); x < lw; x++ {
			m[y*lw+x] = uint8(math.Round(limitar(0.5-d(float64(x)+0.5, float64(y)+0.5), 0, 1) * 255))
		}
	}
	v.mascaras[clave] = m
	return m
}

// Pinta el palito con la luna escondida; se funde mientras la luna sale. Su color indica el estado.
func (v *ventana) pintarAsa(dc uintptr, g geometria) {
	if v.asomo.objetivo == 0 {
		// La franja sensible solo existe con la luna escondida o escondiéndose.
		v.zona("asa", g.zonaAsa.left, g.zonaAsa.top, g.zonaAsa.right-g.zonaAsa.left, g.zonaAsa.bottom-g.zonaAsa.top)
	}
	op := 1 - limitar(v.asomo.x, 0, 1)
	if op <= 0.01 {
		return
	}
	a := g.asa
	aw, ah := a.right-a.left, a.bottom-a.top
	color := v.colorAsa()
	s, ok := v.sprite(dc, fmt.Sprintf("asa/%d/%d/%x", aw, ah, color), aw, ah, 0, func() []capa {
		return []capa{{caja(float64(aw)/2, float64(ah)/2, float64(aw)/2, float64(ah)/2, float64(aw)/2), color}}
	})
	if !ok {
		return
	}
	cuanto := uint32(math.Round(op * 255))
	llamar(wGdiAlphaBlend, dc, uintptr(a.left), uintptr(a.top), uintptr(aw), uintptr(ah),
		s.dc, 0, 0, uintptr(aw), uintptr(ah), uintptr(0x01000000|cuanto<<16)) // AC_SRC_ALPHA, opacidad
	v.opacidadAsa = op
}

// Color del palito: gris en reposo, cian mientras Atlas trabaja en este equipo,
// ámbar si está conectando y rojo si no hay enlace.
func (v *ventana) colorAsa() uint32 {
	f := &v.foto
	switch {
	case f.enlace == enlaceCaido || f.enlace == enlaceRechazado:
		return colRojo
	case f.enlace == enlaceConectando || f.enlace == enlaceArrancando:
		return colAmbar
	case len(f.enCurso) > 0:
		return colAcento
	}
	return rgb(150, 150, 156)
}

// mascaraAsa: el alfa del palito (una píldora).
func (v *ventana) mascaraAsa(aw, ah int32) []uint8 {
	clave := fmt.Sprintf("asa/%d/%d", aw, ah)
	if m, ok := v.mascaras[clave]; ok {
		return m
	}
	d := caja(float64(aw)/2, float64(ah)/2, float64(aw)/2, float64(ah)/2, float64(aw)/2)
	m := make([]uint8, int(aw*ah))
	for y := int32(0); y < ah; y++ {
		for x := int32(0); x < aw; x++ {
			m[y*aw+x] = uint8(math.Round(limitar(0.5-d(float64(x)+0.5, float64(y)+0.5), 0, 1) * 255))
		}
	}
	v.mascaras[clave] = m
	return m
}

// esquinaPanel: el alfa de una esquina redondeada de radio r (la de arriba a
// la izquierda; las otras tres son la misma, reflejada).
func (v *ventana) esquinaPanel(r int32) []uint8 {
	clave := fmt.Sprintf("esquina/%d", r)
	if m, ok := v.mascaras[clave]; ok {
		return m
	}
	fr := float64(r)
	m := make([]uint8, int(r*r))
	for y := int32(0); y < r; y++ {
		for x := int32(0); x < r; x++ {
			dist := math.Hypot(fr-(float64(x)+0.5), fr-(float64(y)+0.5))
			m[y*r+x] = uint8(math.Round(limitar(fr+0.5-dist, 0, 1) * 255))
		}
	}
	v.mascaras[clave] = m
	return m
}

// Capas de la luna: media elipse con el lado plano contra el borde de la pantalla.
// El filo más claro la distingue sobre fondos oscuros.
func capasDeLuna(lw, lh int32, lado int32) []capa {
	a, b := float64(lw), float64(lh)/2
	cx := 0.0
	if lado >= 0 {
		cx = float64(lw)
	}
	return []capa{
		{elipse(cx, b, a, b), colBarraFondo},
		{contorno(elipse(cx, b, a-0.7, b-0.7), 0.7), colFiloLuna},
	}
}

// Si la ventana falló, pinta un panel fijo con el aviso junto a la luna. Solo
// dibuja su forma: si lo que falló fue la luna, no se reintenta.
func (v *ventana) pintarFallo(dc uintptr, g geometria) float64 {
	p := g.panel
	v.panelRect, v.panelVisible = p, p
	v.marco(dc, p.left, p.top, p.right-p.left, p.bottom-p.top, v.px(radioPanel), colFondo, colBorde)
	m := v.px(20)
	ancho := p.right - p.left - 2*m
	v.escribir(dc, "La ventana falló; el Sentinel sigue conectado.", p.left+m, p.top+m, ancho, v.px(24), v.negrita, colAmbar, dtEndEllipsis)
	v.escribir(dc, v.fallo, p.left+m, p.top+m+v.px(28), ancho, v.px(20), v.monoPeq, colTenue, dtEndEllipsis)
	v.escribir(dc, "Log completo: "+v.foto.rutaLog, p.left+m, p.top+m+v.px(52), ancho, v.px(20), v.peq, colTenue, dtPathEllipsis)
	l := g.luna
	lw, lh := l.right-l.left, l.bottom-l.top
	if s, ok := v.sprite(dc, fmt.Sprintf("luna/%d/%d/%d", lw, lh, v.lado), lw, lh, 0, func() []capa {
		return capasDeLuna(lw, lh, v.lado)
	}); ok {
		mezclarSprite(dc, l.left, l.top, lw, lh, s, 0, 0)
	}
	return 1
}

// Pinta la media luna y sus iconos. La sección elegida lleva un círculo que viaja entre iconos con
// un muelle y un punto de acento en el borde.
func (v *ventana) pintarLuna(dc uintptr, g geometria) {
	l := g.luna
	lw, lh := l.right-l.left, l.bottom-l.top
	f := &v.foto
	if s, ok := v.sprite(dc, fmt.Sprintf("luna/%d/%d/%d", lw, lh, v.lado), lw, lh, 0, func() []capa {
		return capasDeLuna(lw, lh, v.lado)
	}); ok {
		mezclarSprite(dc, l.left, l.top, lw, lh, s, 0, 0)
	}
	cx := (l.left + l.right) / 2
	tg, rc := v.px(tamGlifo), v.px(radioCelda)

	elegida := v.seccionElegida()
	if c := v.celdaDe(elegida); c.bottom > 0 {
		if obj := float64(c.top); v.indicador.objetivo != obj {
			v.indicador.objetivo = obj
			v.despertar()
		}
		if a := cuantizar(v.indicadorA); a > 0 {
			cy := int32(math.Round(v.indicador.x)) + (c.bottom-c.top)/2
			v.circulo(dc, cx, cy, rc, mezclar(colBarraFondo, colFicha, a))
			v.circulo(dc, cx+v.lado*(rc+v.px(6)), cy, v.px(2), mezclar(colBarraFondo, colAcento, a))
		}
	}

	for _, id := range botonesBarra {
		if id == "" {
			continue
		}
		c := v.celdaDe(id)
		cy := (c.top + c.bottom) / 2
		luz := v.encendido("bar:" + id)
		elegido := 0.0
		if id == elegida {
			elegido = cuantizar(v.indicadorA)
		}
		if luz > 0 && elegido < 1 {
			v.circulo(dc, cx, cy, rc, mezclar(colBarraFondo, colCelda, luz*(1-elegido)))
		}
		color := mezclar(colIcono, colTexto, math.Max(luz, elegido))
		var extra uint32
		giro := 0.0
		glifo := id
		switch id {
		case "abrir":
			glifo = "flecha"
			giro = cuantizar(v.panel.x) * math.Pi
		case "conexion":
			extra = colorDeEnlace(f.enlace)
			if f.enlace == enlaceConectando {
				extra = v.latiendo(extra)
			}
		case "tarea":
			if len(f.enCurso) > 0 {
				color = colAcento
			}
			if v.girando {
				// Diez pasos por cada octavo de vuelta: el asterisco tiene
				// ocho brazos, así que el giro no se nota a saltos.
				paso := time.Now().UnixMilli() / cadaGiro % 10
				giro = float64(paso) * (math.Pi / 4) / 10
			}
		case "estadisticas":
			if f.errores > 0 {
				extra = colRojo
			}
		}
		v.glifo(dc, glifo, cx, cy, tg, color, extra, giro)
		v.zona("bar:"+id, cx-rc, cy-rc, 2*rc, 2*rc)
	}
}

// Pinta la tarjeta abierta junto a la luna. Devuelve su opacidad, 0 si está cerrada.
// aplicarAlfa la usa para el alfa de la ventana.
func (v *ventana) pintarPanel(dc uintptr, g geometria) float64 {
	if v.panel.x <= 0.001 {
		return 0
	}
	pw, ph := g.panel.right-g.panel.left, g.panel.bottom-g.panel.top
	dx := int32(math.Round(float64(pw) * (1 - v.panel.x)))
	x0 := g.panel.left + dx
	visible := rectW{x0, g.panel.top, min32(x0+pw, g.ranura), g.panel.bottom}
	if v.lado < 0 {
		x0 = g.panel.left - dx
		visible = rectW{max32(x0, g.ranura), g.panel.top, x0 + pw, g.panel.bottom}
	}
	visible = interseccion(visible, rectW{0, 0, g.ancho, g.alto})
	if visible.right <= visible.left || visible.bottom <= visible.top {
		return 0
	}
	v.panelRect = rectW{x0, g.panel.top, x0 + pw, g.panel.bottom}
	v.panelVisible = visible
	v.recortar(dc, visible)
	defer v.soltarRecorte(dc)

	top := g.panel.top
	v.marco(dc, x0, top, pw, ph, v.px(radioPanel), colFondo, colBorde)

	f := &v.foto
	ahora := time.Now()
	m := v.px(16)
	cab, pie := v.px(60), v.px(30)

	entrada := suavizado(float64(ahora.Sub(v.cambioVista)) / float64(fundidoVista))
	subida := int32(math.Round((1 - entrada) * float64(v.px(14))))

	if v.vista == vistaTodo {
		v.pintarCabecera(dc, f, ahora, x0+m, top+v.px(6), pw-2*m)
	} else {
		insignia, colInsignia := insigniaDe(v.vista, f, ahora)
		reserva := int32(0)
		if v.vista == "actividad" {
			reserva = v.enlaceLog(dc, x0+pw-m, top, cab)
		}
		titulo := tituloDeSeccion(v.vista)
		tw := v.medir(dc, titulo, v.cabecera)
		v.escribir(dc, titulo, x0+m, top, pw-2*m, cab, v.cabecera, colTitulo, dtEndEllipsis)
		ix := x0 + m + tw + v.px(14)
		v.escribir(dc, insignia, ix, top, x0+pw-m-reserva-ix, cab, v.monoPeq, colInsignia, dtRight|dtEndEllipsis)
	}
	v.rect(dc, x0+m, top+cab-1, pw-2*m, 1, colBarra)

	yb, ye := top+cab, top+ph-pie
	v.altoVista = ye - yb
	v.recortar(dc, rectW{x0, yb, x0 + pw, ye})
	v.altoContenido = v.pintarVista(dc, f, ahora, x0, yb+subida, pw, ye)
	v.velo(dc, x0, yb, pw, ye-yb, colFondo, 1-entrada)
	v.soltarRecorte(dc)
	v.limitarDesplazamiento()

	// Barra fina: se enciende al usar la rueda.
	if v.altoContenido > v.altoVista {
		barra := v.altoVista * v.altoVista / v.altoContenido
		if barra < v.px(28) {
			barra = v.px(28)
		}
		pos := v.desplazamiento * (v.altoVista - barra) / (v.altoContenido - v.altoVista)
		luz := 0.35
		if d := ahora.Sub(v.ultimaRueda); d < 1500*time.Millisecond {
			luz = 0.35 + 0.65*(1-suavizado(float64(d-900*time.Millisecond)/float64(600*time.Millisecond)))
		}
		color := mezclar(colFondo, colBordeVivo, cuantizar(luz))
		v.marco(dc, x0+pw-v.px(7), yb+pos+v.px(2), v.px(4), barra-v.px(4), v.px(2), color, color)
	}

	v.rect(dc, x0+m, ye, pw-2*m, 1, colBarra)
	muestra := fmt.Sprintf("muestra %s · refresco %s s", ahora.Format("15:04:05"), decimal(float64(cadaTick)/1000, 1))
	v.escribir(dc, muestra, x0+m, ye, pw-2*m, pie, v.monoPeq, colMuyTenue, dtEndEllipsis)
	v.escribir(dc, "activo "+duracionEntera(ahora.Sub(f.arranque)), x0+m, ye, pw-2*m, pie, v.monoPeq, colMuyTenue, dtRight)

	// Mientras sale o entra, la tarjeta entera se funde.
	return suavizado((v.panel.x - 0.15) / 0.6)
}

// Pinta el cuerpo de la vista abierta y devuelve su altura, sin desplazarla.
// Así se sabe cuánto se puede desplazar.
func (v *ventana) pintarVista(dc uintptr, f *fotoMarcador, ahora time.Time, x0, yb, pw, ye int32) int32 {
	m := v.px(16)
	switch v.vista {
	case vistaTodo:
		mc, hueco := v.px(12), v.px(10)
		y := yb + v.px(10) - v.desplazamiento
		for _, s := range seccionesVentana {
			if s.id == "actividad" {
				y = v.pintarActividad(dc, f, x0+mc, y, pw-2*mc, ye-v.px(10))
			} else {
				y = v.pintarSeccion(dc, f, ahora, s, x0+mc, y, pw-2*mc) + hueco
			}
		}
		return y + v.px(10) + v.desplazamiento - yb
	case "actividad":
		v.despF, v.despObj, v.desplazamiento = 0, 0, 0
		v.pintarTerminal(dc, f, x0+v.px(12), yb+v.px(10), pw-v.px(24), ye-yb-v.px(20))
		return ye - yb
	}
	y := yb + v.px(14) - v.desplazamiento
	ancho := pw - 2*m
	var alto int32
	switch v.vista {
	case "conexion":
		alto = v.cuerpoConexion(dc, f, ahora, x0+m, y, ancho, true)
	case "tarea":
		alto = v.cuerpoTarea(dc, f, ahora, x0+m, y, ancho, true)
	case "estadisticas":
		alto = v.cuerpoEstadisticas(dc, f, ahora, x0+m, y, ancho, true)
	case "ordenes":
		alto = v.cuerpoOrdenes(dc, f, x0+m, y, ancho, true)
	}
	return alto + v.px(28)
}

func (v *ventana) pintarCabecera(dc uintptr, f *fotoMarcador, ahora time.Time, x, y, ancho int32) int32 {
	alto, tam := v.px(48), v.px(36)
	llamar(wDrawIconEx, dc, uintptr(x), uintptr(y+(alto-tam)/2), v.icono(f.enlace, tam), uintptr(tam), uintptr(tam), 0, 0, diNormal)

	// Píldora de estado, a la derecha.
	texto, color := "ARRANCANDO", colorDeEnlace(f.enlace)
	switch f.enlace {
	case enlaceConectando:
		texto = "CONECTANDO"
	case enlaceConectado:
		texto = "CONECTADO"
	case enlaceCaido:
		texto = "SIN CONEXIÓN"
	case enlaceRechazado:
		texto = "RECHAZADO"
	}
	ph := v.px(26)
	pw := v.medir(dc, texto, v.etiqueta) + v.px(34)
	px, py := x+ancho-pw, y+(alto-ph)/2
	v.marco(dc, px, py, pw, ph, ph/2, mezclar(color, colFondo, 0.84), mezclar(color, colFondo, 0.62))
	puntoEstado := color
	if f.enlace == enlaceConectando {
		puntoEstado = v.latiendo(color)
	}
	v.circulo(dc, px+v.px(13), py+ph/2, v.px(4), puntoEstado)
	v.escribir(dc, texto, px+v.px(23), py, pw-v.px(26), ph, v.etiqueta, color, 0)

	tx := x + tam + v.px(12)
	resto := px - tx - v.px(10)
	v.escribir(dc, "Atlas Sentinel", tx, y+v.px(3), resto, v.px(24), v.titulo, colTexto, dtEndEllipsis)
	detalle := etiquetaNodo(NodeType, f.apodo, f.equipo)
	v.escribir(dc, detalle, tx, y+v.px(26), resto, v.px(18), v.peq, colTenue, dtEndEllipsis)
	return y + alto
}

// Pinta "abrir log" pegado a `derecha` y devuelve el ancho que ocupa,
// para que nada lo pise.
func (v *ventana) enlaceLog(dc uintptr, derecha, y, alto int32) int32 {
	texto := "abrir log"
	ew := v.medir(dc, texto, v.peq)
	ex := derecha - ew
	color := mezclar(colAcento, colTexto, v.encendido("log:abrir"))
	v.escribir(dc, texto, ex, y, ew, alto, v.peq, color, 0)
	v.zona("log:abrir", ex-v.px(4), y, ew+v.px(8), alto)
	return ew + v.px(16)
}

func insigniaDe(id string, f *fotoMarcador, ahora time.Time) (string, uint32) {
	switch id {
	case "conexion":
		switch f.enlace {
		case enlaceConectado:
			return "conectado hace " + duracionEntera(ahora.Sub(f.desde)), colVerde
		case enlaceConectando:
			return "conectando…", colAmbar
		case enlaceCaido, enlaceRechazado:
			if espera := f.proximo.Sub(ahora); espera > 0 {
				return "reintento en " + duracionEntera(espera), colRojo
			}
			return "reintentando…", colRojo
		}
		return "arrancando…", colTenue
	case "tarea":
		if n := len(f.enCurso); n > 0 {
			return fmt.Sprintf("%d en curso", n), colAcento
		}
		return "en espera", colTenue
	case "estadisticas":
		if f.total == 0 {
			return "sin órdenes todavía", colTenue
		}
		c := colTenue
		if f.errores > 0 {
			c = colRojo
		}
		return fmt.Sprintf("%d bien · %d con error", f.exitos, f.errores), c
	case "ordenes":
		return fmt.Sprintf("%d en total", len(ordenesConocidas)), colTenue
	case "actividad":
		if laVentana != nil && laVentana.desdeFinal > 0 {
			return "en pausa · leyendo hacia atrás", colAmbar
		}
		return "en vivo", colVerde
	}
	return "", colTenue
}

// `altoCuerpo` es el alto visible del cuerpo, que se anima al plegar.
// `reserva` deja libre ese ancho a la derecha de la cabecera.
func (v *ventana) tarjeta(dc uintptr, s seccion, x, y, ancho, altoCuerpo, reserva int32, f *fotoMarcador, ahora time.Time) int32 {
	cab := v.px(38)
	fr := v.fraccion(s.id)
	luz := v.encendido("sec:" + s.id)
	v.marco(dc, x, y, ancho, cab+altoCuerpo, v.px(12), colTarjeta, mezclar(colBorde, colBordeVivo, luz))
	v.glifo(dc, "desplegar", x+v.px(17), y+cab/2, v.px(12), mezclar(colMuyTenue, colTexto, luz), 0, math.Round(fr*16)/16*math.Pi/2)
	tx := x + v.px(30)
	anchoTitulo := v.medir(dc, s.titulo, v.seccion)
	v.escribir(dc, s.titulo, tx, y, ancho-v.px(44), cab, v.seccion, colTitulo, dtEndEllipsis)
	insignia, colInsignia := insigniaDe(s.id, f, ahora)
	ix := tx + anchoTitulo + v.px(12)
	v.escribir(dc, insignia, ix, y, x+ancho-v.px(14)-reserva-ix, cab, v.monoPeq, colInsignia, dtRight|dtEndEllipsis)
	v.zona("sec:"+s.id, x, y, ancho, cab)
	if altoCuerpo > 0 {
		v.rect(dc, x+v.px(12), y+cab, ancho-v.px(24), 1, mezclar(colTarjeta, colBarra, cuantizar(fr)))
	}
	return y + cab + v.px(8)
}

func (v *ventana) pintarSeccion(dc uintptr, f *fotoMarcador, ahora time.Time, s seccion, x, y, ancho int32) int32 {
	interior := ancho - v.px(28)
	var cuerpo func(pintar bool, y int32) int32
	switch s.id {
	case "conexion":
		cuerpo = func(pintar bool, cy int32) int32 {
			return v.cuerpoConexion(dc, f, ahora, x+v.px(14), cy, interior, pintar)
		}
	case "tarea":
		cuerpo = func(pintar bool, cy int32) int32 {
			return v.cuerpoTarea(dc, f, ahora, x+v.px(14), cy, interior, pintar)
		}
	case "estadisticas":
		cuerpo = func(pintar bool, cy int32) int32 {
			return v.cuerpoEstadisticas(dc, f, ahora, x+v.px(14), cy, interior, pintar)
		}
	case "ordenes":
		cuerpo = func(pintar bool, cy int32) int32 { return v.cuerpoOrdenes(dc, f, x+v.px(14), cy, interior, pintar) }
	default:
		return y
	}
	cab := v.px(38)
	fr := v.fraccion(s.id)
	alto := int32(0)
	if fr > 0 {
		alto = int32(math.Round(float64(v.px(8)+cuerpo(false, 0)+v.px(12)) * fr))
	}
	if v.fueraDeVista(y, y+cab+alto) {
		return y + cab + alto
	}
	yc := v.tarjeta(dc, s, x, y, ancho, alto, 0, f, ahora)
	if alto > 0 {
		v.recortar(dc, rectW{x + 1, y + cab + 1, x + ancho - 1, y + cab + alto - 1})
		cuerpo(true, yc)
		v.velo(dc, x+1, y+cab+1, ancho-2, alto-2, colTarjeta, 1-suavizado(fr))
		v.soltarRecorte(dc)
	}
	return y + cab + alto
}

type dato struct {
	etiqueta, valor string
	color, punto    uint32
	mono, ruta      bool
}

func (v *ventana) datosConexion(f *fotoMarcador, ahora time.Time) []dato {
	var d []dato
	estado, color := "Arrancando…", colTenue
	switch f.enlace {
	case enlaceConectando:
		estado, color = "Conectando…", colAmbar
	case enlaceConectado:
		estado, color = "Conectado y cifrado (TLS)", colTexto
		if !f.cifrado {
			estado, color = "Conectado SIN cifrar (ws://): solo en red de confianza", colAmbar
		}
	case enlaceCaido:
		estado, color = "Sin conexión con Atlas Madre", colRojo
	case enlaceRechazado:
		estado, color = "Atlas Madre no reconoce este nodo", colRojo
	}
	puntoEstado := colorDeEnlace(f.enlace)
	if f.enlace == enlaceConectando {
		puntoEstado = v.latiendo(puntoEstado)
	}
	d = append(d, dato{etiqueta: "Estado", valor: estado, color: color, punto: puntoEstado})
	if f.motivo != "" && (f.enlace == enlaceCaido || f.enlace == enlaceRechazado) {
		d = append(d, dato{etiqueta: "Motivo", valor: f.motivo, color: mezclar(colRojo, colTexto, 0.35)})
	}
	servidor := "—"
	if f.direccion != "" {
		servidor = servidorVisible(f.direccion)
	}
	d = append(d, dato{etiqueta: "Servidor", valor: servidor, color: colTexto, mono: true})
	if f.enlace == enlaceConectado {
		d = append(d, dato{etiqueta: "Conectado", valor: "desde las " + f.desde.Format("15:04:05") + " · " + duracionEntera(ahora.Sub(f.desde)), color: colTexto})
	} else {
		desde := f.desde
		if desde.IsZero() {
			desde = f.arranque
		}
		d = append(d, dato{etiqueta: "Sin enlace", valor: "desde las " + desde.Format("15:04:05") + " · " + duracionEntera(ahora.Sub(desde)), color: colTexto})
	}
	senal := "—"
	if !f.ultimaSenal.IsZero() {
		senal = haceCuanto(f.ultimaSenal, ahora)
		if f.latido > 0 {
			senal += " · latido " + duracionCorta(f.latido)
		}
	}
	d = append(d, dato{etiqueta: "Última señal", valor: senal, color: colTexto})
	d = append(d, dato{etiqueta: "Tráfico", valor: "↓ " + tamano(f.entrada) + "   ↑ " + tamano(f.salida), color: colTexto, mono: true})
	reconexiones := f.sesiones - 1
	if reconexiones < 0 {
		reconexiones = 0
	}
	d = append(d, dato{etiqueta: "Reconexiones", valor: strconv.Itoa(reconexiones), color: colTexto, mono: true})
	nav, colNav := "cerrado", colTenue
	switch f.navegador {
	case "":
	case "?":
		nav, colNav = "arrancando…", colAmbar
	default:
		nav, colNav = f.navegador+" abierto", colTexto
		if f.sesionesCDP > 0 {
			nav += fmt.Sprintf(" · %d sesión(es) de control", f.sesionesCDP)
		}
	}
	d = append(d, dato{etiqueta: "Navegador", valor: nav, color: colNav})
	if NodeType == "temporal" && !f.expira.IsZero() {
		d = append(d, dato{etiqueta: "Expira", valor: "en " + duracionEntera(f.expira.Sub(ahora)) + " (" + f.expira.Format("02/01 15:04") + ")", color: colAmbar})
	}
	d = append(d, dato{etiqueta: "Carpeta", valor: DefaultWorkspaceDir, color: colTexto, mono: true, ruta: true})
	if f.aviso != "" {
		d = append(d, dato{etiqueta: "Aviso", valor: haceCuanto(f.avisoHora, ahora) + " · " + f.aviso, color: colAcento})
	}
	return d
}

func (v *ventana) cuerpoConexion(dc uintptr, f *fotoMarcador, ahora time.Time, x, y, ancho int32, pintar bool) int32 {
	datos := v.datosConexion(f, ahora)
	if pintar {
		col := v.px(104)
		for i, d := range datos {
			fy := y + int32(i)*v.fila()
			v.escribir(dc, d.etiqueta, x, fy, col, v.fila(), v.texto, colTenue, dtEndEllipsis)
			vx := x + col
			if d.punto != 0 {
				v.circulo(dc, vx+v.px(4), fy+v.fila()/2, v.px(4), d.punto)
				vx += v.px(16)
			}
			fuente, formato := v.texto, uintptr(dtEndEllipsis)
			if d.mono {
				fuente = v.mono
			}
			if d.ruta {
				formato = dtPathEllipsis
			}
			v.escribir(dc, d.valor, vx, fy, x+ancho-vx, v.fila(), fuente, d.color, formato)
		}
	}
	return int32(len(datos)) * v.fila()
}

func (v *ventana) cuerpoTarea(dc uintptr, f *fotoMarcador, ahora time.Time, x, y, ancho int32, pintar bool) int32 {
	fila := v.fila()
	yy := y
	if len(f.enCurso) == 0 {
		if pintar {
			v.circulo(dc, x+v.px(4), yy+fila/2, v.px(4), mezclar(colTenue, colTarjeta, 0.4))
			v.escribir(dc, "Esperando órdenes de Atlas", x+v.px(16), yy, ancho-v.px(16), fila, v.texto, colTenue, dtEndEllipsis)
		}
		yy += fila
	}
	const maxEnCurso = 4
	for i, t := range f.enCurso {
		if i == maxEnCurso {
			if pintar {
				v.escribir(dc, fmt.Sprintf("y %d más…", len(f.enCurso)-maxEnCurso), x+v.px(16), yy, ancho, fila, v.peq, colTenue, 0)
			}
			yy += fila
			break
		}
		if pintar {
			v.circulo(dc, x+v.px(4), yy+fila/2, v.px(4), v.latiendo(colAcento))
			dur := duracionCorta(ahora.Sub(t.inicio))
			dw := v.medir(dc, dur, v.mono) + v.px(4)
			v.escribir(dc, t.tipo, x+v.px(16), yy, ancho-v.px(16)-dw, fila, v.monoNegrita, colAcento, dtEndEllipsis)
			v.escribir(dc, dur, x+ancho-dw, yy, dw, fila, v.mono, colTexto, dtRight)
			resumen := t.resumen
			if resumen == "" {
				resumen = "—"
			}
			v.escribir(dc, resumen, x+v.px(16), yy+fila, ancho-v.px(16), fila, v.mono, colTextoLog, dtEndEllipsis)
		}
		yy += 2*fila + v.px(4)
	}
	if len(f.recientes) > 0 {
		yy += v.px(6)
		if pintar {
			v.escribir(dc, "RECIENTES", x, yy, ancho, v.px(18), v.etiqueta, colMuyTenue, 0)
		}
		yy += v.px(20)
		for _, t := range f.recientes {
			if pintar {
				c := colVerde
				if !t.ok {
					c = colRojo
				}
				v.circulo(dc, x+v.px(4), yy+fila/2, v.px(3), c)
				cuando := haceCuanto(t.fin, ahora)
				dur := duracionCorta(t.fin.Sub(t.inicio))
				cw := v.medir(dc, cuando, v.peq) + v.px(6)
				dw := v.medir(dc, dur, v.monoPeq) + v.px(12)
				tw := v.px(100)
				v.escribir(dc, t.tipo, x+v.px(16), yy, tw, fila, v.monoPeq, colTexto, dtEndEllipsis)
				texto, colResumen := t.resumen, colTenue
				if !t.ok && t.detalle != "" {
					texto, colResumen = t.detalle, mezclar(colRojo, colTexto, 0.35)
				}
				v.escribir(dc, texto, x+v.px(16)+tw, yy, ancho-v.px(16)-tw-dw-cw, fila, v.monoPeq, colResumen, dtEndEllipsis)
				v.escribir(dc, dur, x+ancho-cw-dw, yy, dw, fila, v.monoPeq, colTexto, dtRight)
				v.escribir(dc, cuando, x+ancho-cw, yy, cw, fila, v.peq, colMuyTenue, dtRight)
			}
			yy += fila
		}
	}
	return yy - y
}

func (v *ventana) cuerpoEstadisticas(dc uintptr, f *fotoMarcador, ahora time.Time, x, y, ancho int32, pintar bool) int32 {
	yy := y
	hueco := v.px(8)
	fh := v.px(66)
	if pintar {
		fw := (ancho - 2*hueco) / 3
		colErr := colTexto
		if f.errores > 0 {
			colErr = colRojo
		}
		fichas := []struct {
			etiqueta string
			valor    int
			color    uint32
		}{
			{"Ejecutadas", f.total, colTexto},
			{"Éxitos", f.exitos, colVerde},
			{"Errores", f.errores, colErr},
		}
		for i, fi := range fichas {
			fx := x + int32(i)*(fw+hueco)
			v.marco(dc, fx, yy, fw, fh, v.px(12), colFicha, colFicha)
			v.escribir(dc, fi.etiqueta, fx+v.px(12), yy+v.px(7), fw-v.px(20), v.px(18), v.peq, colTenue, dtEndEllipsis)
			v.escribir(dc, miles(fi.valor), fx+v.px(12), yy+v.px(26), fw-v.px(20), v.px(34), v.grande, fi.color, dtEndEllipsis)
		}
	}
	yy += fh + v.px(12)

	// Barra de aciertos y la media.
	if pintar {
		v.marco(dc, x, yy, ancho, v.px(6), v.px(3), colBarra, colBarra)
		if f.total > 0 {
			bien := ancho * int32(f.exitos) / int32(f.total)
			if bien > 0 {
				v.marco(dc, x, yy, bien, v.px(6), v.px(3), colVerde, colVerde)
			}
			if bien < ancho {
				v.marco(dc, x+bien, yy, ancho-bien, v.px(6), v.px(3), colRojo, colRojo)
			}
		}
	}
	yy += v.px(10)
	if pintar {
		texto := "Todavía no ha llegado ninguna orden de Atlas"
		if f.total > 0 {
			var tiempo time.Duration
			for _, c := range f.cuentas {
				tiempo += c.tiempo
			}
			texto = fmt.Sprintf("%d %% sin error · %s de media por orden", f.exitos*100/f.total, duracionCorta(tiempo/time.Duration(f.total)))
		}
		v.escribir(dc, texto, x, yy, ancho, v.fila(), v.peq, colTenue, dtEndEllipsis)
	}
	yy += v.fila()

	// Tabla por tipo de orden: solo las que se han usado.
	var usadas []ordenConocida
	for _, o := range ordenesConocidas {
		if c, ok := f.cuentas[o.tipo]; ok && o.responde && c.exitos+c.errores > 0 {
			usadas = append(usadas, o)
		}
	}
	if len(usadas) > 0 {
		yy += v.px(6)
		cols := []int32{0, ancho * 40 / 100, ancho * 55 / 100, ancho * 70 / 100, ancho * 85 / 100, ancho}
		if pintar {
			for i, t := range []string{"ORDEN", "TOTAL", "BIEN", "ERROR", "MEDIA"} {
				formato := uintptr(dtRight)
				if i == 0 {
					formato = 0
				}
				v.escribir(dc, t, x+cols[i], yy, cols[i+1]-cols[i], v.px(18), v.etiqueta, colMuyTenue, formato)
			}
		}
		yy += v.px(20)
		for _, o := range usadas {
			if pintar {
				c := f.cuentas[o.tipo]
				hechas := c.exitos + c.errores
				colErr := colTexto
				if c.errores > 0 {
					colErr = colRojo
				}
				celdas := []struct {
					texto string
					color uint32
				}{
					{o.tipo, colAcento},
					{miles(hechas), colTexto},
					{miles(c.exitos), colVerde},
					{miles(c.errores), colErr},
					{duracionCorta(c.tiempo / time.Duration(hechas)), colTexto},
				}
				for i, celda := range celdas {
					formato := uintptr(dtRight | dtEndEllipsis)
					if i == 0 {
						formato = dtEndEllipsis
					}
					v.escribir(dc, celda.texto, x+cols[i], yy, cols[i+1]-cols[i], v.fila(), v.mono, celda.color, formato)
				}
			}
			yy += v.fila()
		}
	}

	if f.errores > 0 {
		yy += v.px(6)
		if pintar {
			e := f.ultimoError
			v.escribir(dc, "Último error · "+e.tipo+" · "+haceCuanto(e.fin, ahora), x, yy, ancho, v.fila(), v.negrita, colRojo, dtEndEllipsis)
			detalle := e.detalle
			if e.resumen != "" {
				detalle = e.resumen + "  →  " + detalle
			}
			v.escribir(dc, detalle, x, yy+v.fila(), ancho, v.fila(), v.monoPeq, colTextoLog, dtEndEllipsis)
		}
		yy += 2 * v.fila()
	}
	return yy - y
}

func (v *ventana) cuerpoOrdenes(dc uintptr, f *fotoMarcador, x, y, ancho int32, pintar bool) int32 {
	yy := y
	for _, control := range []bool{false, true} {
		var grupo []ordenConocida
		for _, o := range ordenesConocidas {
			if o.control == control {
				grupo = append(grupo, o)
			}
		}
		titulo := "TRABAJO EN LA PC"
		if control {
			titulo = "CONTROL DEL ENLACE"
			yy += v.px(6)
		}
		if pintar {
			v.escribir(dc, fmt.Sprintf("%s · %d", titulo, len(grupo)), x, yy, ancho, v.px(18), v.etiqueta, colMuyTenue, 0)
		}
		yy += v.px(20)
		for _, o := range grupo {
			if pintar {
				nw, cw := v.px(112), v.px(64)
				v.escribir(dc, o.tipo, x, yy, nw, v.fila(), v.mono, colAcento, dtEndEllipsis)
				v.escribir(dc, o.descripcion, x+nw, yy, ancho-nw-cw, v.fila(), v.peq, colTenue, dtEndEllipsis)
				cuenta, color := "—", colMuyTenue
				if n := f.cuentas[o.tipo].recibidas; n > 0 {
					cuenta, color = "×"+miles(n), colTexto
				}
				v.escribir(dc, cuenta, x+ancho-cw, yy, cw, v.fila(), v.monoPeq, color, dtRight)
			}
			yy += v.fila()
		}
	}
	return yy - y
}

// pintarActividad pinta la tarjeta del log en el panel completo.
// Ocupa lo que queda hasta `fondo`, con un mínimo; si no cabe, el panel se desplaza.
func (v *ventana) pintarActividad(dc uintptr, f *fotoMarcador, x, y, ancho, fondo int32) int32 {
	s := seccion{"actividad", "Actividad"}
	cab := v.px(38)
	// Usa `y` sin desplazar: si no, el visor y el desplazamiento se alargarían mutuamente.
	completo := fondo - (y + v.desplazamiento + cab)
	if min := v.px(200); completo < min {
		completo = min
	}
	alto := int32(math.Round(float64(completo) * v.fraccion(s.id)))
	if v.fueraDeVista(y, y+cab+alto) {
		return y + cab + alto
	}
	reserva := v.medir(dc, "abrir log", v.peq) + v.px(16)
	v.tarjeta(dc, s, x, y, ancho, alto, reserva, f, time.Now())
	v.enlaceLog(dc, x+ancho-v.px(14), y, cab)
	if alto > v.px(4) {
		v.recortar(dc, rectW{x + 1, y + cab + 1, x + ancho - 1, y + cab + alto - 1})
		v.pintarTerminal(dc, f, x+v.px(10), y+cab+v.px(4), ancho-v.px(20), completo-v.px(14))
		v.velo(dc, x+1, y+cab+1, ancho-2, alto-2, colTarjeta, 1-suavizado(v.fraccion(s.id)))
		v.soltarRecorte(dc)
	}
	return y + cab + alto
}

// Fondo negro, hora tenue, líneas por nivel. La rueda lee hacia atrás.
func (v *ventana) pintarTerminal(dc uintptr, f *fotoMarcador, tx, ty, tw, th int32) {
	v.marco(dc, tx, ty, tw, th, v.px(10), colTerminal, colTerminal)
	v.zona("log:cuerpo", tx, ty, tw, th)
	lh, pad := v.px(18), v.px(8)
	visibles := int((th - 2*pad) / lh)
	if visibles < 1 {
		visibles = 1
	}
	v.visiblesLog = visibles
	lineas := f.lineas
	if max := len(lineas) - visibles; v.desdeFinal > max {
		v.desdeFinal = max
	}
	if v.desdeFinal < 0 {
		v.desdeFinal = 0
	}
	fin := len(lineas) - v.desdeFinal
	ini := fin - visibles
	if ini < 0 {
		ini = 0
	}
	hw := v.medir(dc, "00:00:00", v.monoPeq) + v.px(12)
	ly := ty + pad
	if len(lineas) == 0 {
		v.escribir(dc, "Todavía no hay actividad.", tx+pad, ly, tw-2*pad, lh, v.monoPeq, colMuyTenue, 0)
	}
	for i := ini; i < fin; i++ {
		l := lineas[i]
		v.escribir(dc, l.hora, tx+pad, ly, hw, lh, v.monoPeq, colMuyTenue, 0)
		v.escribir(dc, l.texto, tx+pad+hw, ly, tw-2*pad-hw-v.px(6), lh, v.monoPeq, colorDeNivel(l.nivel), dtEndEllipsis)
		ly += lh
	}

	// Barra fina del visor, si hay más líneas de las que caben.
	if len(lineas) > visibles {
		alto := th - 2*pad
		barra := alto * int32(visibles) / int32(len(lineas))
		if barra < v.px(20) {
			barra = v.px(20)
		}
		pos := alto - barra - (alto-barra)*int32(v.desdeFinal)/int32(len(lineas)-visibles)
		v.marco(dc, tx+tw-v.px(6), ty+pad+pos, v.px(3), barra, v.px(2), colBarra, colBarra)
	}

	// Leyendo hacia atrás: un botón para volver a seguir el final.
	if v.desdeFinal > 0 {
		texto := "↓ volver al final"
		bw, bh := v.medir(dc, texto, v.peq)+v.px(24), v.px(26)
		bx, by := tx+tw-bw-v.px(14), ty+th-bh-v.px(10)
		fondo := mezclar(colAcento, colTerminal, 0.78-0.18*v.encendido("log:final"))
		v.marco(dc, bx, by, bw, bh, bh/2, fondo, mezclar(colAcento, colTerminal, 0.45))
		v.escribir(dc, texto, bx, by, bw, bh, v.peq, colTexto, dtCenter)
		v.zona("log:final", bx, by, bw, bh)
	}
}

// Formatos

func decimal(x float64, decimales int) string {
	return strings.Replace(strconv.FormatFloat(x, 'f', decimales, 64), ".", ",", 1)
}

// miles: 11748 → "11.748", como se escribe en español.
func miles(n int) string {
	s := strconv.Itoa(n)
	if n < 0 || len(s) <= 3 {
		return s
	}
	var b strings.Builder
	for i, r := range s {
		if i > 0 && (len(s)-i)%3 == 0 {
			b.WriteByte('.')
		}
		b.WriteRune(r)
	}
	return b.String()
}

// Duraciones cortas, con detalle: una orden.
func duracionCorta(d time.Duration) string {
	if d < 0 {
		d = 0
	}
	switch {
	case d < time.Millisecond:
		return "<1 ms"
	case d < time.Second:
		return fmt.Sprintf("%d ms", d.Milliseconds())
	case d < time.Minute:
		return decimal(d.Seconds(), 1) + " s"
	}
	return duracionEntera(d)
}

// Duraciones largas: conectado, activo, expira.
func duracionEntera(d time.Duration) string {
	if d < 0 {
		d = 0
	}
	switch {
	case d < time.Minute:
		return fmt.Sprintf("%d s", int(d.Seconds()))
	case d < time.Hour:
		return fmt.Sprintf("%d min %02d s", int(d.Minutes()), int(d.Seconds())%60)
	case d < 24*time.Hour:
		return fmt.Sprintf("%d h %02d min", int(d.Hours()), int(d.Minutes())%60)
	}
	return fmt.Sprintf("%d d %d h", int(d.Hours())/24, int(d.Hours())%24)
}

func haceCuanto(t, ahora time.Time) string {
	if t.IsZero() {
		return "—"
	}
	d := ahora.Sub(t)
	if d < 2*time.Second {
		return "ahora"
	}
	return "hace " + duracionEntera(d)
}

func tamano(n int64) string {
	switch {
	case n < 1<<10:
		return fmt.Sprintf("%d B", n)
	case n < 1<<20:
		return decimal(float64(n)/(1<<10), 1) + " KB"
	case n < 1<<30:
		return decimal(float64(n)/(1<<20), 1) + " MB"
	}
	return decimal(float64(n)/(1<<30), 2) + " GB"
}

// servidorVisible: esquema y máquina, sin la ruta del túnel.
func servidorVisible(direccion string) string {
	u, err := url.Parse(direccion)
	if err != nil || u.Host == "" {
		return direccion
	}
	return u.Scheme + "://" + u.Host
}
