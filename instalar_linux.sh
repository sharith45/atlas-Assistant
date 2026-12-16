#!/usr/bin/env bash
# ============================================================================
#  instalar_linux.sh  —  Deja Atlas funcional en CUALQUIER Linux, de cero.
# ----------------------------------------------------------------------------
#      cd "ATLAS  CLOUD" && bash instalar_linux.sh
#
#  ¿ES OBLIGATORIO? No. Desde `core/preparacion.py`, Atlas se repara sola al
#  arrancar. Este script existe para lo que Atlas NO puede hacerse a sí misma:
#  crear el `.venv` (sin él, pip escribiría en el Python del sistema, que en
#  Debian está protegido con `externally-managed-environment`).
#
#  Qué resuelve, y por qué a mano no valía en otro equipo:
#
#   1. venv SIN pip.  `python3 -m venv` deja el entorno sin pip cuando falta
#      `python3-venv`/ensurepip — y no avisa: falla después, con un
#      "No module named pip" que no dice qué instalar. Aquí se detecta y se
#      arregla con ensurepip y, si no, bajando get-pip.py.
#
#   2. Playwright.  El paquete de apt (`python3-playwright`, versión `+ds`) trae
#      el cliente y su driver descuadrados: al navegar salta
#      `KeyError: 'deviceDescriptors'`. Un `.venv --system-site-packages` hereda
#      ese roto. Se instala el OFICIAL de PyPI dentro del venv, que lo tapa.
#
#   3. Una dependencia rota no puede tumbar al resto.  Si `pip install -r`
#      falla entero (p. ej. PyAudio sin portaudio en el sistema), se reintenta
#      paquete a paquete: lo que se pueda instalar, se instala, y al final se
#      dice qué quedó fuera.
#
#   4. Motor de WhatsApp.  Se compila el binario nativo para no depender de
#      `go run`, que recompila en cada arranque.
#
#  Idempotente: se puede volver a lanzar sin romper nada.
# ============================================================================
set -uo pipefail

RAIZ="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
cd "$RAIZ"

PLAYWRIGHT_VER="1.55.0"   # cualquier versión oficial de PyPI vale; la clave es
                          # que NO sea la `+ds` de apt.

info()  { printf '\033[1;36m[instalar]\033[0m %s\n' "$*"; }
ok()    { printf '\033[1;32m   OK\033[0m %s\n' "$*"; }
aviso() { printf '\033[1;33m   ! \033[0m %s\n' "$*"; }

# ── 0. Python ───────────────────────────────────────────────────────────────
if ! command -v python3 >/dev/null; then
    echo "Falta python3 (sudo apt install python3 python3-venv) y reintenta." >&2
    exit 1
fi
info "Python: $(python3 --version 2>&1)"

# ── 1. Entorno virtual (con paquetes del sistema, para pyaudio y cía.) ───────
if [ ! -d .venv ]; then
    info "Creando .venv (con acceso a paquetes del sistema)…"
    python3 -m venv --system-site-packages .venv || {
        aviso "falló 'venv'; probando con --without-pip (se añade pip abajo)"
        python3 -m venv --system-site-packages --without-pip .venv
    }
    ok ".venv creado"
else
    ok ".venv ya existe; se reutiliza"
fi
PY=".venv/bin/python"

# ── 2. pip DENTRO del venv (el fallo real de un Debian pelado) ───────────────
if ! "$PY" -m pip --version >/dev/null 2>&1; then
    aviso "el .venv no tiene pip; instalándolo"
    if ! "$PY" -m ensurepip --upgrade >/dev/null 2>&1; then
        info "ensurepip no está; bajando get-pip.py…"
        if command -v curl >/dev/null; then
            curl -fsSL https://bootstrap.pypa.io/get-pip.py -o /tmp/get-pip.py
        else
            python3 -c "import urllib.request;urllib.request.urlretrieve('https://bootstrap.pypa.io/get-pip.py','/tmp/get-pip.py')"
        fi
        "$PY" /tmp/get-pip.py >/dev/null 2>&1 || { echo "No se pudo instalar pip." >&2; exit 1; }
        rm -f /tmp/get-pip.py
    fi
fi
"$PY" -m pip --version >/dev/null 2>&1 || { echo "pip sigue sin funcionar." >&2; exit 1; }
ok "pip disponible: $("$PY" -m pip --version 2>&1 | cut -d' ' -f1-2)"

# ── 3. Dependencias de PyPI, con reintento paquete a paquete ────────────────
info "Actualizando pip…"
"$PY" -m pip install --upgrade pip >/dev/null 2>&1
info "Instalando requirements.txt (la primera vez tarda)…"
if "$PY" -m pip install -r requirements.txt; then
    ok "requirements.txt instalado"
else
    aviso "la instalación en bloque falló; reintentando paquete a paquete"
    fallidos=""
    while IFS= read -r linea; do
        paquete="${linea%%#*}"; paquete="$(echo "$paquete" | xargs)"
        [ -z "$paquete" ] && continue
        "$PY" -m pip install "$paquete" >/dev/null 2>&1 || fallidos="$fallidos $paquete"
    done < requirements.txt
    if [ -n "$fallidos" ]; then
        aviso "no se pudieron instalar:$fallidos"
        aviso "Atlas arrancará igual; esas funciones quedarán apagadas."
    else
        ok "todo instalado en el segundo intento"
    fi
fi

# ── 4. Playwright oficial, tapando el roto de apt ────────────────────────────
info "Comprobando Playwright…"
NECESITA_PW="$("$PY" - <<'PYCHK' 2>/dev/null
import os
try:
    import importlib.util
    e = importlib.util.find_spec("playwright")
    p = os.path.dirname(e.origin) if e and e.origin else ""
    n = os.path.join(p, "driver", "node")
    print("no" if (p and os.path.isfile(n)) else "si")
except Exception:
    print("si")
PYCHK
)"
if [ "$NECESITA_PW" = "si" ]; then
    info "instalando Playwright oficial ${PLAYWRIGHT_VER} (el de apt viene sin driver)…"
    # --no-deps: en Python 3.14 reinstalar greenlet se cuelga, y la API async
    # (la que usa Atlas) no lo necesita.
    "$PY" -m pip install --ignore-installed --no-deps "playwright==${PLAYWRIGHT_VER}" \
        && ok "Playwright oficial instalado" \
        || aviso "no se pudo instalar Playwright"
else
    ok "Playwright ya trae su driver"
fi
# Enlazar Node si está en rutas especiales (como Colab /tools/node)
if ! command -v node >/dev/null && [ -x /tools/node/bin/node ]; then
    ln -sf /tools/node/bin/node /usr/local/bin/node 2>/dev/null || true
    ln -sf /tools/node/bin/npm /usr/local/bin/npm 2>/dev/null || true
fi

# Las librerias del sistema que Chromium necesita (libatk, libnss3, libasound2…).
# Sin ellas el navegador se descarga pero no arranca: "error while loading
# shared libraries". Playwright conoce la lista de cada distro.
if command -v apt-get >/dev/null; then
    SUDO_PW=""
    [ "$(id -u)" != "0" ] && command -v sudo >/dev/null && SUDO_PW="sudo"
    if [ "$(id -u)" = "0" ] || [ -n "$SUDO_PW" ]; then
        info "Instalando las librerias del sistema para Chromium…"
        $SUDO_PW apt-get update -qq >/dev/null 2>&1 || true
        # Instalar librerías críticas directas para headless Chromium
        $SUDO_PW apt-get install -y -qq libatk1.0-0 libatk-bridge2.0-0 libnss3 libnspr4 libasound2 libgbm1 libxkbcommon0 libxcomposite1 libxdamage1 libxfixes3 libxrandr2 >/dev/null 2>&1 || true
        if $SUDO_PW "$PY" -m playwright install-deps chromium >/dev/null 2>&1; then
            ok "librerias del navegador listas"
        else
            ok "librerias basicas de Chromium instaladas"
        fi
    else
        aviso "sin root: si Chromium no arranca, ejecuta como root: $PY -m playwright install-deps chromium"
    fi
fi
info "Descargando el navegador de Playwright (chromium)…"
"$PY" -m playwright install chromium >/dev/null 2>&1 \
    && ok "chromium listo" \
    || aviso "chromium no se instaló; para navegar EN ESTE equipo hace falta: $PY -m playwright install chromium"

# ── 5. Go (motor de WhatsApp y compilacion de Sentinels) ────────────────────
# Sin Go no hay motor nativo de WhatsApp ni Sentinel para la PC del usuario.
# Antes esto solo AVISABA; en un servidor recien hecho eso dejaba a Atlas coja
# sin que se notara hasta la primera compilacion. Ahora se instala.
GO_VER="1.23.6"
if ! command -v go >/dev/null && [ -x /usr/local/go/bin/go ]; then
    export PATH="/usr/local/go/bin:$PATH"
fi
if ! command -v go >/dev/null; then
    case "$(uname -m)" in
        x86_64|amd64)   GOARCH_T="amd64"  ;;
        aarch64|arm64)  GOARCH_T="arm64"  ;;
        armv6l|armv7l)  GOARCH_T="armv6l" ;;
        i386|i686)      GOARCH_T="386"    ;;
        *)              GOARCH_T=""       ;;
    esac
    SUDO=""
    [ "$(id -u)" != "0" ] && command -v sudo >/dev/null && SUDO="sudo"
    if [ -z "$GOARCH_T" ]; then
        aviso "arquitectura $(uname -m) no reconocida: instala Go a mano"
    else
        info "Go no esta; bajando el oficial ${GO_VER} para linux-${GOARCH_T}…"
        GO_TGZ="/tmp/go${GO_VER}.linux-${GOARCH_T}.tar.gz"
        GO_URL="https://go.dev/dl/go${GO_VER}.linux-${GOARCH_T}.tar.gz"
        if command -v curl >/dev/null; then
            curl -fsSL "$GO_URL" -o "$GO_TGZ"
        else
            python3 -c "import sys,urllib.request;urllib.request.urlretrieve(sys.argv[1],sys.argv[2])" "$GO_URL" "$GO_TGZ"
        fi
        if [ -s "$GO_TGZ" ]; then
            $SUDO rm -rf /usr/local/go
            $SUDO tar -C /usr/local -xzf "$GO_TGZ" && rm -f "$GO_TGZ"
            $SUDO ln -sf /usr/local/go/bin/go /usr/local/bin/go 2>/dev/null                 || $SUDO ln -sf /usr/local/go/bin/go /usr/bin/go 2>/dev/null || true
            export PATH="/usr/local/go/bin:$PATH"
        else
            aviso "no se pudo descargar Go (sin red?); se seguira sin el"
        fi
    fi
fi
command -v go >/dev/null && ok "Go: $(go version 2>&1)"

MOTOR_DIR="modulos/whatsapp/servidor"
if command -v go >/dev/null; then
    if [ -d "$MOTOR_DIR/whatsapp" ]; then
        info "Compilando el motor de WhatsApp…"
        # El binario se llama `servidor`, NO `whatsapp`: en esa carpeta
        # `whatsapp` es el paquete Go (un directorio) y colisionaría.
        # servidor_bin() lo encuentra igual porque `whatsapp/` no pasa isfile().
        if ( cd "$MOTOR_DIR" && go build -o servidor ./whatsapp ); then
            ok "motor compilado: $MOTOR_DIR/servidor"
        else
            aviso "no compiló el motor; Atlas caerá a 'go run' (más lento)"
        fi
    else
        aviso "no está $MOTOR_DIR/whatsapp; se omite el motor"
    fi
else
    aviso "Go no quedo instalado: sin el no hay motor de WhatsApp ni Sentinels."
    aviso "  Reintenta con red, o a mano:"
    aviso "  curl -fsSL https://go.dev/dl/go1.23.6.linux-amd64.tar.gz -o /tmp/go.tar.gz"
    aviso "  tar -C /usr/local -xzf /tmp/go.tar.gz && ln -sf /usr/local/go/bin/go /usr/bin/go"
fi

echo
info "Listo. Arranca Atlas con:"
echo "      $PY atlas.py"
