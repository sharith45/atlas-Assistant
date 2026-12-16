//go:build !windows

package main

import "os/exec"

// No hace nada fuera de Windows: el modo QuickEdit de la consola de Windows
// es lo que congela el proceso al seleccionar texto. Ver `consola_windows.go`.
func desactivarSeleccionDeConsola() {}

// sinConsola solo hace falta en Windows, donde un proceso sin consola que
// lanza otro de consola le abre una ventana nueva. Ver consola_windows.go.
func sinConsola(cmd *exec.Cmd) *exec.Cmd { return cmd }
