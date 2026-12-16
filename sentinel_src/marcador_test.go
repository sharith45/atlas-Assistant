package main

import (
	"encoding/json"
	"errors"
	"go/ast"
	"go/parser"
	"go/token"
	"sort"
	"strconv"
	"strings"
	"testing"
	"time"
)

// Comprueba que `ordenesConocidas` coincide con los `case` de main.go, leído tal cual: una orden
// sin registrar falla.
func TestOrdenesConocidasSonLasDelBucleDeEscucha(t *testing.T) {
	fs := token.NewFileSet()
	fichero, err := parser.ParseFile(fs, "main.go", nil, 0)
	if err != nil {
		t.Fatal(err)
	}
	var enBucle []string
	ast.Inspect(fichero, func(n ast.Node) bool {
		fn, ok := n.(*ast.FuncDecl)
		if !ok || fn.Name.Name != "conectarConMadre" {
			return true
		}
		ast.Inspect(fn.Body, func(n ast.Node) bool {
			sw, ok := n.(*ast.SwitchStmt)
			if !ok {
				return true
			}
			sel, ok := sw.Tag.(*ast.SelectorExpr)
			if !ok || sel.Sel.Name != "Type" {
				return true
			}
			if id, ok := sel.X.(*ast.Ident); !ok || id.Name != "inMsg" {
				return true
			}
			for _, st := range sw.Body.List {
				for _, e := range st.(*ast.CaseClause).List {
					if lit, ok := e.(*ast.BasicLit); ok {
						v, _ := strconv.Unquote(lit.Value)
						enBucle = append(enBucle, v)
					}
				}
			}
			return false
		})
		return false
	})
	if len(enBucle) == 0 {
		t.Fatal("no se encontró el switch de inMsg.Type en conectarConMadre")
	}
	var enVentana []string
	for _, o := range ordenesConocidas {
		enVentana = append(enVentana, o.tipo)
	}
	sort.Strings(enBucle)
	sort.Strings(enVentana)
	if strings.Join(enBucle, ",") != strings.Join(enVentana, ",") {
		t.Fatalf("órdenes del bucle %v != órdenes de la ventana %v", enBucle, enVentana)
	}
}

func nuevoMarcador() *marcadorSentinel {
	return &marcadorSentinel{arranque: time.Now(), enCurso: map[string]*tareaMarcador{}, cuentas: map[string]*cuentaOrden{}}
}

func TestMarcadorCuentaTareasConElOkQueRecibeAtlas(t *testing.T) {
	m := nuevoMarcador()
	m.llega(InboundMessage{Type: "cmd_exec", CallID: "a", Payload: json.RawMessage(`{"command":"Get-ChildItem\n  -Force"}`)}, 50)
	m.llega(InboundMessage{Type: "file_op", CallID: "b", Payload: json.RawMessage(`{"action":"write","path":"x.txt","content":"no se enseña"}`)}, 60)
	m.llega(InboundMessage{Type: "cdp_frame", CallID: "s1", Message: "{}"}, 10)

	f := m.foto()
	if len(f.enCurso) != 2 || f.enCurso[0].resumen != "Get-ChildItem -Force" || f.enCurso[1].resumen != "write x.txt" {
		t.Fatalf("en curso: %+v", f.enCurso)
	}

	m.sale(OutboundMessage{Type: "call_response", CallID: "a", Payload: map[string]interface{}{"ok": true, "exit_code": 0}}, 30, nil)
	m.sale(OutboundMessage{Type: "call_response", CallID: "b", Payload: map[string]interface{}{"ok": false, "error": "acceso\ndenegado"}}, 30, nil)
	m.sale(OutboundMessage{Type: "call_response", CallID: "desconocida", Payload: map[string]interface{}{"ok": false}}, 5, nil)

	f = m.foto()
	if len(f.enCurso) != 0 || f.total != 2 || f.exitos != 1 || f.errores != 1 {
		t.Fatalf("totales: en curso %d, total %d, bien %d, error %d", len(f.enCurso), f.total, f.exitos, f.errores)
	}
	if f.ultimoError.tipo != "file_op" || f.ultimoError.detalle != "acceso denegado" {
		t.Fatalf("último error: %+v", f.ultimoError)
	}
	if f.recientes[0].id != "b" || f.recientes[1].id != "a" {
		t.Fatalf("recientes, la última primero: %+v", f.recientes)
	}
	if f.cuentas["cdp_frame"].recibidas != 1 || f.entrada != 120 || f.salida != 65 {
		t.Fatalf("cuentas %+v, entrada %d, salida %d", f.cuentas, f.entrada, f.salida)
	}
}

// Un call_response no escrito cuenta como fallo aunque su `ok` sea true.
func TestRespuestaQueNoLlegaNoEsExito(t *testing.T) {
	m := nuevoMarcador()
	m.llega(InboundMessage{Type: "cmd_exec", CallID: "x", Payload: json.RawMessage(`{"command":"npm run build"}`)}, 40)
	m.sale(OutboundMessage{Type: "call_response", CallID: "x", Payload: map[string]interface{}{"ok": true}}, 300, errors.New("context canceled"))
	f := m.foto()
	if f.exitos != 0 || f.errores != 1 || f.salida != 0 || !strings.HasPrefix(f.ultimoError.detalle, "la respuesta no llegó a Atlas") {
		t.Fatalf("bien %d, error %d, salida %d, detalle %q", f.exitos, f.errores, f.salida, f.ultimoError.detalle)
	}
}

func TestResultadoDeRespuesta(t *testing.T) {
	casos := []struct {
		payload interface{}
		ok      bool
		detalle string
	}{
		{map[string]interface{}{"ok": true}, true, ""},
		{map[string]interface{}{"session": "x"}, true, ""},
		{nil, true, ""},
		{map[string]interface{}{"ok": false, "timed_out": true, "exit_code": 124}, false, "tiempo agotado"},
		{map[string]interface{}{"ok": false, "stderr": "  boom  "}, false, "boom"},
		{map[string]interface{}{"ok": false, "exit_code": 3}, false, "terminó con código 3"},
	}
	for _, c := range casos {
		ok, detalle := resultadoDeRespuesta(c.payload)
		if ok != c.ok || detalle != c.detalle {
			t.Errorf("%v: (%v, %q), se esperaba (%v, %q)", c.payload, ok, detalle, c.ok, c.detalle)
		}
	}
}

func TestLatidoYEstadosDelEnlace(t *testing.T) {
	m := nuevoMarcador()
	m.conectando("wss://ejemplo/api/node/tunnel")
	if f := m.foto(); f.enlace != enlaceConectando || !f.desde.IsZero() {
		t.Fatalf("conectando: %+v", f.enlace)
	}
	m.conectado("wss://ejemplo/api/node/tunnel", true)
	m.sale(OutboundMessage{Type: "ping"}, 15, nil)
	time.Sleep(5 * time.Millisecond)
	m.llega(InboundMessage{Type: "pong"}, 15)
	f := m.foto()
	if f.enlace != enlaceConectado || f.sesiones != 1 || f.latido < 5*time.Millisecond {
		t.Fatalf("conectado: enlace %v, sesiones %d, latido %v", f.enlace, f.sesiones, f.latido)
	}
	m.caido(errors.New("se cortó"), time.Minute, false)
	f = m.foto()
	if f.enlace != enlaceCaido || f.motivo != "se cortó" || f.desde.IsZero() || f.proximo.Before(time.Now()) {
		t.Fatalf("caído: %+v", f)
	}
}

// Comprueba que las líneas del log se procesan bien aunque lleguen troceadas.
// Un trozo sin salto de línea espera al siguiente Write.
func TestLineasDelLog(t *testing.T) {
	m := nuevoMarcador()
	m.Write([]byte("2026/09/28 09:06:01 [Sentinel] ⛔ cmd_exec rechazado\n2026/09/28 09:06:02 ==========\n2026/09/28 09:06:03 [Sentinel] 🟢 Enlace "))
	m.Write([]byte("autenticado\n"))
	m.Write([]byte("2026/09/28 09:06:04 [Sentinel] ▶ cmd_exec (a, exit 0, 12ms): dir\n2026/09/28 09:06:05    🛡️ ATLAS SENTINEL - NODO\n"))
	f := m.foto()
	esperadas := []lineaMarcador{
		{"09:06:01", "cmd_exec rechazado", lineaError},
		{"09:06:03", "Enlace autenticado", lineaBien},
		{"09:06:04", "cmd_exec (a, exit 0, 12ms): dir", lineaOrden},
		{"09:06:05", "ATLAS SENTINEL - NODO", lineaNormal},
	}
	if len(f.lineas) != len(esperadas) {
		t.Fatalf("líneas: %+v", f.lineas)
	}
	for i, e := range esperadas {
		if f.lineas[i] != e {
			t.Errorf("línea %d: %+v, se esperaba %+v", i, f.lineas[i], e)
		}
	}
	for i := 0; i < 3*maxLineasMarcador; i++ {
		m.Write([]byte("2026/09/28 09:06:05 [Sentinel] relleno\n"))
	}
	if f = m.foto(); len(f.lineas) > maxLineasMarcador+maxLineasMarcador/4 || f.lineasTotal != 4+3*maxLineasMarcador {
		t.Fatalf("tope de líneas: %d guardadas, %d en total", len(f.lineas), f.lineasTotal)
	}
}

func TestRecortarNoLeeMasDeLaCuenta(t *testing.T) {
	largo := strings.Repeat("x", 1<<20)
	if r := recortar("  a\n\tb  "+largo, 5); r != "a b xxx…" {
		t.Fatalf("recortar: %q", r)
	}
}

// Comprueba que estaConfinado usa el sello cuando existe; sin sello, encierra solo a los nodos
// temporales.
func TestEstaConfinado(t *testing.T) {
	orig, origSello := NodeType, Confinado
	defer func() { NodeType, Confinado = orig, origSello }()
	casos := []struct {
		tipo, sello string
		quiere      bool
	}{
		{"temporal", "", true},  // Sin sello: temporal = encerrado.
		{"permanente", "", false},  // Sin sello: permanente = libre.
		{"temporal", "1", true},
		{"temporal", "0", false},  // Temporal con sello 0: caduca, sin encierro.
		{"permanente", "1", true},  // Permanente con sello 1: encerrado.
		{"permanente", "0", false}, // sello explícito = libre
	}
	for _, c := range casos {
		NodeType, Confinado = c.tipo, c.sello
		if got := estaConfinado(); got != c.quiere {
			t.Errorf("tipo=%q sello=%q: estaConfinado()=%v, se esperaba %v", c.tipo, c.sello, got, c.quiere)
		}
	}
}

// Comprueba las etiquetas de etiquetaNodo con y sin apodo.
func TestEtiquetaNodo(t *testing.T) {
	casos := []struct {
		tipo, apodo, equipo, quiere string
	}{
		{"temporal", "Proyector", "PC-AULA", "Nodo temporal · Proyector (PC-AULA)"},
		{"permanente", "mi PC", "SHARITH-PC", "Nodo permanente · mi PC (SHARITH-PC)"},
		{"temporal", "", "PC-AULA", "Nodo temporal · PC-AULA"},  // Sin apodo: hostname.
		{"permanente", "", "", "Nodo permanente"},  // Sin apodo ni hostname aún.
		{"temporal", "  Proyector  ", "PC-AULA", "Nodo temporal · Proyector (PC-AULA)"}, // se recorta
	}
	for _, c := range casos {
		if got := etiquetaNodo(c.tipo, c.apodo, c.equipo); got != c.quiere {
			t.Errorf("etiquetaNodo(%q,%q,%q)=%q, se esperaba %q", c.tipo, c.apodo, c.equipo, got, c.quiere)
		}
	}
}
