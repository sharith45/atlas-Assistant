#!/usr/bin/env bash
echo "🛑 [ATLAS] Deteniendo servidor de Atlas..."
# El mismo apagado ordenado que hace `iniciar.sh`, y aquí hace más falta
# todavía porque antes no había ni un `sleep`: SIGTERM primero (que atlas.py sí
# maneja: apaga el motor de WhatsApp y guarda), esperar a que termine de verdad,
# y solo entonces cerrar la sesión de tmux. El porqué del patrón `^[^ ]*python3`
# y de las 25 vueltas está explicado en `iniciar.sh`.
pkill -TERM -f "^[^ ]*python3 atlas\.py" 2>/dev/null || true
for _ in $(seq 1 25); do
    pgrep -f "^[^ ]*python3 atlas\.py" >/dev/null 2>&1 || break
    sleep 1
done
pkill -KILL -f "^[^ ]*python3 atlas\.py" 2>/dev/null || true
tmux kill-session -t atlas 2>/dev/null || true

if [ "$1" == "--todo" ] || [ "$1" == "--tunnel" ]; then
    echo "🛑 [TUNNEL] Deteniendo también el servicio Cloudflare Tunnel..."
    sudo systemctl stop atlas-tunnel 2>/dev/null || true
    echo "✅ [OK] Atlas y Cloudflare Tunnel detenidos."
else
    echo "✅ [OK] Atlas detenido. El túnel Cloudflare sigue activo en segundo plano para conservar la URL fija."
    echo "   (Usa './detener.sh --todo' si deseas apagar también el túnel)."
fi
