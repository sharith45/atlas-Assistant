//go:build windows

package main

import (
	"fmt"
	"os"
	"strings"
	"unsafe"

	"golang.org/x/sys/windows"
)

// Mutex con nombre por MotherID: impide dos copias a la vez.
// Windows lo libera al morir el proceso; false si otra copia lo tiene.
func asegurarInstanciaUnica() bool {
	nombre := "Local\\AtlasSentinel-" + limpiarNombreMutex(MotherID)
	ptr, err := windows.UTF16PtrFromString(nombre)
	if err != nil {
		return true
	}
	_, err = windows.CreateMutex(nil, false, ptr)
	if err != nil {
		if err == windows.ERROR_ALREADY_EXISTS {
			return false
		}
		if err == windows.ERROR_ACCESS_DENIED && hayOtraVentana() {
			// Si el mutex no se abre por permisos y hay otra ventana, es otra copia: la tarea de
			// inicio corre elevada y su mutex no se puede abrir.
			return false
		}
		// Si no se puede crear el mutex por permisos, no se bloquea el arranque.
		return true
	}
	if windows.GetLastError() == windows.ERROR_ALREADY_EXISTS {
		return false
	}
	return true
}

// Trae al frente la ventana de la copia que sigue viva, si la lanzó el usuario.
// Si la lanzó la vigía, no hace nada para no robarle el foco.
func avisarALaOtraCopia() bool {
	if lanzadaPorElProgramador() {
		return false
	}
	return traerVentanaAlFrente()
}

// Indica si el padre del proceso es el Programador de tareas. Si no se puede comprobar, responde
// que sí.
func lanzadaPorElProgramador() bool {
	foto, err := windows.CreateToolhelp32Snapshot(windows.TH32CS_SNAPPROCESS, 0)
	if err != nil {
		return true
	}
	defer windows.CloseHandle(foto)
	var p windows.ProcessEntry32
	p.Size = uint32(unsafe.Sizeof(p))
	yo, padre := uint32(os.Getpid()), uint32(0)
	nombres := map[uint32]string{}
	for err = windows.Process32First(foto, &p); err == nil; err = windows.Process32Next(foto, &p) {
		nombres[p.ProcessID] = strings.ToLower(windows.UTF16ToString(p.ExeFile[:]))
		if p.ProcessID == yo {
			padre = p.ParentProcessID
		}
	}
	if padre == 0 {
		return true
	}
	switch nombres[padre] {
	case "svchost.exe", "taskhostw.exe", "taskeng.exe":
		return true
	}
	return false
}

func limpiarNombreMutex(s string) string {
	var b strings.Builder
	for _, r := range s {
		if (r >= 'a' && r <= 'z') || (r >= 'A' && r <= 'Z') || (r >= '0' && r <= '9') || r == '_' || r == '-' {
			b.WriteRune(r)
		}
	}
	if b.Len() == 0 {
		return fmt.Sprintf("%d", len(s))
	}
	return b.String()
}
