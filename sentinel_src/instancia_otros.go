//go:build !windows

package main

// Fuera de Windows no hay instancia única: no hay bloqueo ni copia a la que avisar.
func asegurarInstanciaUnica() bool { return true }

func avisarALaOtraCopia() bool { return false }
