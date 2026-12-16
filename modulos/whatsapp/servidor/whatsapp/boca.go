package main

import (
	"sync"
	"time"
)

// Cola de PCM de Python, leída contra `siguiente` (instante absoluto).
// Dormir por duración estira la voz. Sin nada que decir, silencio.
type Boca struct {
	mu        sync.Mutex
	cola      [][]byte
	cerrada   bool
	siguiente time.Time
	atrasos   int
}

// Cuánto retraso se intenta recuperar antes de rendirse y resincronizar.
const topeDeRecuperacion = 400 * time.Millisecond

func NuevaBoca() *Boca {
	return &Boca{siguiente: time.Now()}
}

// Decir encola PCM de 16 bits a 16 kHz. Lo que manda Python.
func (b *Boca) Decir(pcm []byte) {
	if len(pcm) == 0 {
		return
	}
	b.mu.Lock()
	defer b.mu.Unlock()
	if !b.cerrada {
		b.cola = append(b.cola, pcm)
	}
}

// Descarta lo que quede por decir, para poder interrumpir a media frase.
func (b *Boca) Callar() {
	b.mu.Lock()
	b.cola = nil
	b.mu.Unlock()
}

// Devuelve los milisegundos de voz pendientes en la cola.
// Mientras Atlas habla, lo que entra por el oído es su propia voz.
func (b *Boca) PorDecir() time.Duration {
	b.mu.Lock()
	defer b.mu.Unlock()
	var n int
	for _, t := range b.cola {
		n += len(t)
	}
	return time.Duration(n) * time.Second / time.Duration(frecuencia*2)
}

func (b *Boca) Read(p []byte) (int, error) {
	ahora := time.Now()
	if espera := b.siguiente.Sub(ahora); espera > 0 {
		time.Sleep(espera)
	} else if -espera > topeDeRecuperacion {
		b.mu.Lock()
		b.atrasos++
		b.mu.Unlock()
		b.siguiente = ahora
	}
	b.siguiente = b.siguiente.Add(
		time.Duration(len(p)) * time.Second / time.Duration(frecuencia*2))

	b.mu.Lock()
	defer b.mu.Unlock()
	if b.cerrada {
		return 0, errCerrada
	}

	llenos := 0
	for llenos < len(p) && len(b.cola) > 0 {
		trozo := b.cola[0]
		n := copy(p[llenos:], trozo)
		llenos += n
		if n >= len(trozo) {
			b.cola = b.cola[1:]
		} else {
			b.cola[0] = trozo[n:]
		}
	}
	for i := llenos; i < len(p); i++ {
		p[i] = 0
	}
	return len(p), nil
}

func (b *Boca) Close() error {
	b.mu.Lock()
	b.cerrada = true
	b.cola = nil
	b.mu.Unlock()
	return nil
}

// Cuenta las resincronizaciones del reloj.
// Si sube, la voz se oye mal por este equipo, no por la red.
func (b *Boca) Atrasos() int {
	b.mu.Lock()
	defer b.mu.Unlock()
	return b.atrasos
}
