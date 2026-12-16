package main

// Comprueba lo que el motor le cuenta a ATLAS cuando la sesión se pierde desde el
// teléfono, con el servidor real y sin WhatsApp.

import (
	"context"
	"encoding/json"
	"go/ast"
	"go/parser"
	"go/token"
	"io/fs"
	"net/http"
	"path/filepath"
	"strings"
	"testing"
	"time"

	"go.mau.fi/whatsmeow/store"
)

func arrancarServidorDePrueba(t *testing.T) (*Servidor, string) {
	t.Helper()
	t.Setenv("ATLAS_WHATSAPP_ESCUCHA", "127.0.0.1:0")
	ctx, cancelar := context.WithCancel(context.Background())
	t.Cleanup(cancelar)
	s := NuevoServidor(NuevaCabezaWS())
	url, err := s.Arrancar(ctx)
	if err != nil {
		t.Fatalf("no arranco el servidor: %v", err)
	}
	return s, url
}

func pedirJSON(t *testing.T, metodo, url string) (int, map[string]any) {
	t.Helper()
	req, _ := http.NewRequest(metodo, url, nil)
	r, err := http.DefaultClient.Do(req)
	if err != nil {
		t.Fatalf("%s %s: %v", metodo, url, err)
	}
	defer r.Body.Close()
	fuera := map[string]any{}
	_ = json.NewDecoder(r.Body).Decode(&fuera)
	return r.StatusCode, fuera
}

func TestLaSesionPerdidaNoSeAnunciaComoVinculada(t *testing.T) {
	s, url := arrancarServidorDePrueba(t)
	s.PonerVinculado("573000000000:86@s.whatsapp.net")

	_, antes := pedirJSON(t, http.MethodGet, url+"/estado")
	if antes["vinculado"] != true || antes["sesion_perdida"] != false {
		t.Fatalf("de partida deberia estar vinculado y sin perdida: %v", antes)
	}

	s.PerderLaSesion("device_removed")
	_, despues := pedirJSON(t, http.MethodGet, url+"/estado")
	if despues["vinculado"] != false {
		t.Errorf("tras perder la sesion /estado sigue diciendo vinculado: %v", despues)
	}
	if despues["numero"] != "" {
		t.Errorf("tras perder la sesion sigue anunciando el numero: %v", despues["numero"])
	}
	if despues["sesion_perdida"] != true || despues["motivo_sesion"] != "device_removed" {
		t.Errorf("no dice que se perdio ni por que: %v", despues)
	}

	// Un QR nuevo o una vinculación nueva dejan atrás la sesión perdida.
	s.PonerQR("2@codigo-de-prueba")
	_, conQR := pedirJSON(t, http.MethodGet, url+"/estado")
	if conQR["sesion_perdida"] != false || conQR["hay_qr"] != true {
		t.Errorf("con un QR nuevo deberia quedar atras la perdida: %v", conQR)
	}
}

func TestReconectarUnaSesionPerdidaLoDiceClaro(t *testing.T) {
	s, url := arrancarServidorDePrueba(t)
	s.Reconectar = func() error { return errSesionPerdida }

	_, fuera := pedirJSON(t, http.MethodPost, url+"/reconectar")
	if fuera["ok"] != false || fuera["sesion_perdida"] != true {
		t.Fatalf("/reconectar sobre una sesion perdida deberia decir sesion_perdida: %v", fuera)
	}

	// Otro tipo de fallo no se presenta como sesión perdida.
	s.Reconectar = func() error { return errYaVinculado }
	_, otro := pedirJSON(t, http.MethodPost, url+"/reconectar")
	if otro["sesion_perdida"] != false {
		t.Errorf("un fallo cualquiera no es una sesion perdida: %v", otro)
	}
}

func TestVincularPideElQRSoloPorPOST(t *testing.T) {
	s, url := arrancarServidorDePrueba(t)
	pedidos := 0
	s.PedirQR = func() (bool, error) { pedidos++; return true, nil }

	codigo, _ := pedirJSON(t, http.MethodGet, url+"/vincular")
	if codigo != http.StatusMethodNotAllowed || pedidos != 0 {
		t.Fatalf("un GET no puede reiniciar el motor (codigo %d, pedidos %d)", codigo, pedidos)
	}

	_, fuera := pedirJSON(t, http.MethodPost, url+"/vincular")
	if fuera["ok"] != true || fuera["reinicia"] != true || pedidos != 1 {
		t.Fatalf("POST /vincular deberia pedir el QR y decir que reinicia: %v (pedidos %d)", fuera, pedidos)
	}

	// Con una sesion viva, se niega y lo dice.
	s.PedirQR = func() (bool, error) { return false, errYaVinculado }
	_, viva := pedirJSON(t, http.MethodPost, url+"/vincular")
	if viva["ok"] != false || viva["error"] == nil {
		t.Errorf("con una sesion viva /vincular deberia negarse: %v", viva)
	}
}

// Comprueba que la versión de WhatsApp solo avanza: una web más vieja no puede bajarla.
func TestLaVersionSoloAvanza(t *testing.T) {
	julio := store.WAVersionContainer{2, 3000, 1043636855}
	hoy := store.WAVersionContainer{2, 3000, 1055985144}
	casos := []struct {
		a, b   store.WAVersionContainer
		quiero bool
	}{
		{hoy, julio, true},
		{julio, hoy, false},
		{hoy, hoy, false},
		{store.WAVersionContainer{2, 3001, 1}, hoy, true},
		{store.WAVersionContainer{3, 0, 0}, hoy, true},
		{store.WAVersionContainer{2, 2999, 2000000000}, hoy, false},
	}
	for _, c := range casos {
		if got := masNueva(c.a, c.b); got != c.quiero {
			t.Errorf("masNueva(%s, %s) = %v, quería %v", c.a, c.b, got, c.quiero)
		}
	}
}

// Comprueba que el motor nunca manda presencia disponible a WhatsApp: toda llamada a
// `SendPresence` usa `types.PresenceUnavailable`.
func TestAtlasNoPoneASharithEnLinea(t *testing.T) {
	fuentes, _ := filepath.Glob("*.go")
	err := filepath.WalkDir(filepath.Join("..", "meowcaller"), func(ruta string, d fs.DirEntry, err error) error {
		if err == nil && !d.IsDir() && strings.HasSuffix(ruta, ".go") {
			fuentes = append(fuentes, ruta)
		}
		return err
	})
	if err != nil {
		t.Fatalf("no pude recorrer meowcaller: %v", err)
	}
	fset := token.NewFileSet()
	llamaAlLazo, loMandaElLazo, deMeowcaller := false, false, 0
	for _, f := range fuentes {
		if strings.HasSuffix(f, "_test.go") {
			continue
		}
		if strings.Contains(filepath.ToSlash(f), "meowcaller/") {
			deMeowcaller++
		}
		arbol, err := parser.ParseFile(fset, f, nil, 0)
		if err != nil {
			t.Fatalf("no pude leer %s: %v", f, err)
		}
		// Los usos de == y != solo comparan: no cuentan como envío.
		comparado := map[token.Pos]bool{}
		ast.Inspect(arbol, func(n ast.Node) bool {
			switch x := n.(type) {
			case *ast.BinaryExpr:
				if x.Op == token.EQL || x.Op == token.NEQ {
					comparado[x.X.Pos()], comparado[x.Y.Pos()] = true, true
				}
			case *ast.CaseClause:
				for _, e := range x.List {
					comparado[e.Pos()] = true
				}
			}
			return true
		})
		ast.Inspect(arbol, func(n ast.Node) bool {
			switch x := n.(type) {
			case *ast.FuncDecl:
				if x.Name.Name == "MantenerLaConexion" && x.Body != nil {
					ast.Inspect(x.Body, func(m ast.Node) bool {
						if c, ok := m.(*ast.CallExpr); ok && esLlamadaA(c, "SendPresence") && esNoDisponible(c) {
							loMandaElLazo = true
						}
						return true
					})
				}
			case *ast.CallExpr:
				if id, ok := x.Fun.(*ast.Ident); ok && id.Name == "MantenerLaConexion" && filepath.Base(f) == "main.go" {
					llamaAlLazo = true
				}
				if esLlamadaA(x, "SendPresence") && !esNoDisponible(x) {
					t.Errorf("%s: manda una presencia que no es «no disponible»", fset.Position(x.Pos()))
				}
			case *ast.SelectorExpr:
				if x.Sel.Name == "PresenceAvailable" && !comparado[x.Pos()] {
					t.Errorf("%s: Atlas se anuncia «disponible» y deja a Sharith en línea", fset.Position(x.Pos()))
				}
			case *ast.BasicLit:
				if x.Kind == token.STRING && x.Value == `"available"` && !comparado[x.Pos()] {
					t.Errorf("%s: un \"available\" escrito a mano", fset.Position(x.Pos()))
				}
			}
			return true
		})
	}
	if deMeowcaller == 0 {
		t.Fatalf("no encontré el código de meowcaller")
	}
	if !llamaAlLazo {
		t.Errorf("main.go ya no llama a MantenerLaConexion: ni se repone la conexión ni sale el «no disponible»")
	}
	if !loMandaElLazo {
		t.Errorf("MantenerLaConexion ya no manda el «no disponible»: sin presencia el servidor no tiene el nombre")
	}
}

func esLlamadaA(c *ast.CallExpr, nombre string) bool {
	switch f := c.Fun.(type) {
	case *ast.SelectorExpr:
		return f.Sel.Name == nombre
	case *ast.Ident:
		return f.Name == nombre
	}
	return false
}

func esNoDisponible(c *ast.CallExpr) bool {
	if len(c.Args) == 0 {
		return false
	}
	s, ok := c.Args[len(c.Args)-1].(*ast.SelectorExpr)
	return ok && s.Sel.Name == "PresenceUnavailable"
}

// El «no disponible» espera a que WhatsApp termine de entregar lo atrasado, y
// sale una sola vez por conexión. Ver `tocaDecirNoDisponible`.
func TestElNoDisponibleEsperaALoAtrasado(t *testing.T) {
	t0 := time.Date(2026, 12, 2, 23, 0, 0, 0, time.UTC)
	seg := func(s float64) time.Time { return t0.Add(time.Duration(s * float64(time.Second))) }
	casos := []struct {
		nombre                  string
		n, dicha                int64
		abierta, alDia, ahora   time.Time
		listo, logueado, quiero bool
	}{
		{"recién conectado, lo atrasado todavía entrando", 3, 2, t0, time.Time{}, seg(1), true, true, false},
		{"lo atrasado de la conexión anterior no cuenta", 3, 2, t0, seg(-3600), seg(5), true, true, false},
		{"terminó lo atrasado: se dice", 3, 2, t0, seg(2), seg(2), true, true, true},
		{"terminó justo ANTES del Connected (cola vacía)", 3, 2, t0, seg(-0.2), seg(0), true, true, true},
		{"fuera del margen de orden: es de otra conexión", 3, 2, t0, seg(-11), seg(30), true, true, false},
		{"cuatro minutos sin el fin de lo atrasado: todavía se espera", 3, 2, t0, time.Time{}, seg(240), true, true, false},
		{"no llegó el fin de lo atrasado: se dice al cumplir el plazo", 3, 2, t0, time.Time{}, seg(300), true, true, true},
		{"ni una vez de más en la misma conexión", 3, 3, t0, seg(2), seg(200), true, true, false},
		{"tras perder el cable, otra vez", 3, -1, t0, seg(2), seg(3), true, true, true},
		{"sin el nombre todavía (recién escaneado el QR)", 1, -1, t0, seg(1), seg(2), false, true, false},
		{"sin sesión iniciada", 1, -1, t0, seg(1), seg(2), true, false, false},
	}
	for _, c := range casos {
		if got := tocaDecirNoDisponible(c.n, c.dicha, c.abierta, c.alDia, c.ahora, c.listo, c.logueado); got != c.quiero {
			t.Errorf("%s: tocaDecirNoDisponible = %v, quería %v", c.nombre, got, c.quiero)
		}
	}
}
