//go:build !windows

package main

// Fuera de Windows no hay ventana: el Sentinel escribe en su log y en su
// salida estándar. Ver ventana_windows.go.
func abrirVentana() {}

func avisarAlUsuario(titulo, texto string) {}

// Fuera de Windows no se cuentan monitores: un nodo Linux es un servidor sin escritorio.
func numeroDePantallas() int { return 0 }

// Fuera de Windows no se abre el navegador del usuario: el saludo no declara "oauth_google" y, si
// llega la orden, responde sin_escritorio.
func escritorioVisible() bool { return false }

func abrirEnNavegadorDelUsuario(direccion string) error { return errSinEscritorio }
