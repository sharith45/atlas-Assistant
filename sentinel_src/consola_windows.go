//go:build windows

package main

import (
	"os/exec"
	"syscall"

	"golang.org/x/sys/windows"
)

// Apaga QuickEdit de la consola: con él encendido, un clic
// bloquea el proceso en su siguiente escritura a stdout hasta Intro o Esc.
func desactivarSeleccionDeConsola() {
	h, err := windows.GetStdHandle(windows.STD_INPUT_HANDLE)
	if err != nil || h == 0 {
		return  // sin consola (tarea programada, servicio): nada que apagar
	}
	var modo uint32
	if err := windows.GetConsoleMode(h, &modo); err != nil {
		return
	}
	// Al cambiar QuickEdit hay que activar ENABLE_EXTENDED_FLAGS; sin él, Windows ignora el cambio.
	const enableQuickEdit = 0x0040
	const enableExtendedFlags = 0x0080
	nuevo := (modo &^ enableQuickEdit) | enableExtendedFlags
	if nuevo != modo {
		_ = windows.SetConsoleMode(h, nuevo)
	}
}

// Los programas de consola (powershell, taskkill, schtasks) no abren ventana nueva.
// Los programas gráficos no cambian.
func sinConsola(cmd *exec.Cmd) *exec.Cmd {
	if cmd.SysProcAttr == nil {
		cmd.SysProcAttr = &syscall.SysProcAttr{}
	}
	cmd.SysProcAttr.CreationFlags |= windows.CREATE_NO_WINDOW
	return cmd
}
