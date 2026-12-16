#!/usr/bin/env bash
DIR="/home/admin/atlas"
cd "$DIR"

mkdir -p logs

# 1. Verificar si el túnel Cloudflare ya está activo bajo systemd
if ! sudo systemctl is-active --quiet atlas-tunnel; then
    echo "🌐 [TUNNEL] Iniciando Cloudflare Tunnel como servicio de fondo permanente..."
    > logs/cloudflared.log
    sudo systemctl enable --now atlas-tunnel
    echo "⏳ Esperando 5 segundos a que el túnel genere la URL..."
    sleep 5
else
    echo "🌐 [TUNNEL] El túnel permanente ya está activo. Conservando URL actual."
fi

# 2. Reiniciar Atlas en tmux
echo "🛑 [ATLAS] Reiniciando servidor de Atlas..."
# UNA SOLA FORMA DE MATAR, Y ESPERAR A QUE MUERA (18/09/2026).
#
# Antes aquí salían DOS señales distintas sin esperar ninguna:
# `tmux kill-session` manda SIGHUP, que atlas.py NO maneja, así que Python
# moría en seco -- sin `sigint_handler` y sin `atexit` -- y el motor de
# WhatsApp, que vive en su propia sesión, sobrevivía huérfano. Medio segundo
# después, `pkill` mandaba SIGTERM, que sí se maneja y que SÍ apaga el motor.
# Cuál de las dos ganaba dependía de cómo se entregaran las señales: por eso
# tras `./iniciar.sh` WhatsApp volvía al instante unas veces y otras se quedaba
# muerto medio minuto o más. Y el `sleep 1` no daba tiempo a nada: el apagado
# limpio se para hasta 10 s en `cleanup_thread.join(timeout=10.0)` (atlas.py)
# ANTES de tocar el motor, así que la Atlas nueva ya había arrancado y la vieja
# le mataba el motor por detrás.
#
# El patrón lleva `^[^ ]*python3` para NO matar el envoltorio `sh -c` del panel
# de tmux: su línea de orden ("cd ... && .venv/bin/python3 atlas.py | tee ...")
# también contiene "python3 atlas.py", y como es el padre, pkill lo firmaría
# PRIMERO; al morir él se cierra el pty y a Python le llega otra vez el SIGHUP
# que se está intentando evitar. Con el ancla solo casa `.venv/bin/python3
# atlas.py`, que es lo que se quiere matar.
#
# 25 vueltas porque el peor caso son esos 10 s del join más el apagado del
# motor. El `pkill -KILL` del final es el TOPE: esto no se cuelga nunca. Y el
# `tmux kill-session` va al final, por si quedó el panel vacío.
pkill -TERM -f "^[^ ]*python3 atlas\.py" 2>/dev/null || true
for _ in $(seq 1 25); do
    pgrep -f "^[^ ]*python3 atlas\.py" >/dev/null 2>&1 || break
    sleep 1
done
pkill -KILL -f "^[^ ]*python3 atlas\.py" 2>/dev/null || true
tmux kill-session -t atlas 2>/dev/null || true

echo "🚀 [ATLAS] Iniciando servidor principal en sesión tmux 'atlas'..."
tmux new-session -d -s atlas "cd $DIR && .venv/bin/python3 atlas.py 2>&1 | tee -a logs/atlas.log"
sleep 4

echo "=========================================================="
echo "✅ ATLAS ESTA CORRIENDO 24/7 EN SEGUNDO PLANO"
echo "=========================================================="
echo "1. Panel Directo (con Security Group puerto 8000):"
echo "   http://${ATLAS_IP_PUBLICA:-IP_DEL_SERVIDOR}:8000"
echo "2. URL Publica Segura Cloudflare (HTTPS):"
grep -o "https://[-a-z0-9]*\.trycloudflare\.com" logs/cloudflared.log | tail -n 1 || echo "   (Obteniendo URL, consulta en unos segundos con: ./estado.sh)"
echo "3. Comandos utiles:"
echo "   - Ver consola en vivo: tmux attach -t atlas (Salir: Ctrl+B luego D)"
echo "   - Ver estado y enlaces: ./estado.sh"
echo "   - Detener Atlas:        ./detener.sh"
echo "=========================================================="
