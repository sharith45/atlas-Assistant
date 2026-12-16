# Esta carpeta NO se borra

Es una copia local de **meowcaller** (la pila de VoIP de WhatsApp en Go), y está
aquí porque **lleva arreglos que no existen en la versión publicada**. Sin los
tres primeros, Atlas descuelga una llamada entrante y no oye absolutamente nada;
el cuarto (02/12/2026) es la mitad de la SALIENTE que no hacía nadie.

Se usa por el `replace` que hay en `../go.mod`. Quitar ese `replace` o borrar
esta carpeta = volver a la versión de upstream = perder los arreglos.

## Los cambios, y cómo encontrarlos

Todos van marcados con el prefijo `ATLAS:` en los comentarios:

    grep -rn "ATLAS:" *.go

### 1. `engine.go` · `sendAccept()` — el `<transport>` que nunca se mandaba

`signaling.BuildTransport` estaba escrito en la librería, con su caso especial
del tipo 9 (que omite `net protocol`), y **no lo llamaba nadie** salvo su propio
test. Un cliente de WhatsApp al que no le contestan su `<transport>` manda el
suyo, lo repite cada 2 s y **corta el medio**.

Medido: los paquetes de voz entrantes pasaron de **2 a 6**, y el otro extremo
dejó de repetir su `transport-message-type="1"`.

### 2. `engine.go` · `onRelayLatency()` — votar por nuestro propio relay

Ésta es la mitad de la elección de relay que le toca a quien contesta, y
devolvía `p.latency`: **la latencia que midió el que llama**, no una nuestra.
Con eso la elección se hacía solo con sus números y ganaba un relay donde Atlas
no está escuchando.

    fctg2c01   él dice 12 ms   ->  declaramos 250
    bog2c02    él dice 31 ms   ->  declaramos   5   <- donde vive nuestro medio
    mia3c03    él dice 50 ms   ->  declaramos 250

Medido: de **6 paquetes a 172**. Éste fue el arreglo que destapó la llamada.

Necesita `engineCall.relayDelMedio`, que se apunta en `engine_media.go` justo
después de `connectAndAllocate`.

### 3. `engine_media.go` — el desglose de lo que devuelve el relay

Instrumentación, no arreglo, pero **vale más que tres noches de teoría**. Cada
3 s y 8 s saca:

    ATLAS: desglose de lo que devuelve el relay  {stun, rtcp, rtp, otro}

Separa tres averías que en el registro se parecían demasiado:

    todo a cero           -> el allocate no llegó o lo rechazaron
    solo stun             -> el relay vive y NO puentea al otro
    rtp>0 pero rtpIn==0   -> llega su voz y la tiramos (SSRC/claves)

### 4. `engine.go` / `engine_media.go` — la mitad del que LLAMA

Ninguna saliente había tenido audio nunca. En una saliente real el
`<ack>` de la oferta trajo mia3c02, atl3c02 y lga3c02, Atlas montó el medio en
atl3c02 **en el acto y a ciegas**, el teléfono mandó sus `<relaylatency>`
(mia3c02 34 ms, mia3c01 54, lga3c02 64; atl3c02 ni lo probó), nadie se las
contestó, aceptó y cortó a los 30 s con `timeout` en «Conectando». El relay
solo devolvió STUN.

Ahora, en una saliente 1 a 1 (y espejo de lo que hizo un teléfono real
como llamante en la única entrante con audio):

    medio        espera a las sondas del otro (ventana de 300 ms tras la
                 primera), a 3 s desde su <preaccept> o a su <accept>, y se
                 monta en el relay del <ack> que el otro declara más rápido
                 (`relayParaElMedio`; sin sondas, la regla de siempre)
    voto         sus sondas se contestan 5 ms el nuestro / 250 los demás, y se
                 manda una propia por cada relay del <ack> que no sondeó; un
                 relay no se vota dos veces (`votadosAlOtro`)
    destino      toda <relaylatency> de Atlas como llamante lleva <destination>
                 con los aparatos de la oferta (`RelayLatencyParams.Devices`:
                 solo la omite el que recibe); un ack de error de una de ellas
                 se registra y NO acaba la llamada
    tras accept  <transport type=1 p2p-cand-round=1><net medium=2 protocol=0/>,
                 <mute_v2 mute-state=0> y una segunda ronda de <relaylatency>
                 (una por relay del <ack>, 5/250), una vez cada uno y siempre
                 DESPUÉS del voto (`votoEnCurso`/`cerrarVoto`)
    su transport el tipo 1 del otro se contesta con el tipo 9, una vez
    xlatency     una sonda sin `latency` no se devuelve como 0 ms (sin relay
                 propio no se contesta; con él, 250)
    desglose     también a +3 y +8 s del <accept> (el del arranque cae sonando)

`relayDelMedio` lo apunta ahora `maybeStartMedia` con el MISMO endpoint que le
pasa a `runMedia`: una sola fuente para lo montado y lo votado. Todo lo nuevo
sale por `transmitCallNode` (los tests lo ven), y el gancho `lanzarMedio` deja
probar dónde se montaría el medio sin red. Las entrantes no cambian
(`TestEntranteSigueIgualQueLaReal`).

**Sin probar en una llamada real todavía.** Lo que hay que mirar en motor.log:
las líneas `ATLAS: (saliente) …`, que el otro deje de repetir su `<transport>`,
el desglose tras el accept con `rtp>0` y `first RTP decoded from relay`. Y dos
dudas que solo resuelve una real: el `<ack>` de cada `<relaylatency>` nuestra
(si el servidor acepta el `<destination>`: «rechazo una <relaylatency>» si no)
y los `relays_del_ack` / `auth_token_id` de «se decide el relay» y «starting
media» (la regla vieja buscaba `auth_token_id≠0`; el allocate solo usa
`token_id`).

## Un aviso sobre `OnReady`

`OnReady` **no** significa "el medio está listo". Mira `engine_media.go`:

    if rtpIn++; rtpIn == 1 {
        log.Info().Msg("first RTP decoded from relay, inbound audio flowing")
        if fn := call.onReadyFn(); fn != nil { fn() }
    }

Significa **"acabo de descodificar el primer paquete de voz del otro"**. Colgar
de ahí la voz de SALIDA de Atlas la deja muda en cuanto la vuelta falla, aunque
su salida funcione perfectamente. Ver `abrirLinea` en `../atlas/main.go`.

## Volver a la versión publicada

Si algún día upstream arregla esto:

1. Borrar el `replace` de `../go.mod` y esta carpeta.
2. Desde `..`: `go mod tidy && go build -o whatsapp.exe ./whatsapp` (en Linux,
   `-o servidor`). **Nunca `./atlas`**: es la copia vieja del motor, y deja a
   Sharith «en línea» en WhatsApp todo el día.
3. **Y probar una llamada ENTRANTE y una SALIENTE de verdad**, mirando el
   desglose del relay. Sin eso no se sabe si los arreglos siguen siendo
   necesarios.
