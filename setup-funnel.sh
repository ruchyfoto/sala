#!/usr/bin/env bash
# Instal·lació en una sola passada del servidor de la sala.
#
#   curl -fsSL https://raw.githubusercontent.com/ruchyfoto/sala/main/setup-funnel.sh | sudo bash
#
# Fa cinc coses, i totes es poden repetir sense por:
#   1. Baixa el fotos-sala.py del repo i el deixa a /usr/local/bin.
#   2. Crea el codi secret NOMÉS si no existeix (si ja hi és, el deixa igual:
#      canviar-lo invalidaria els enllaços que ja tens).
#   3. Prepara les carpetes de fotos i de vídeos.
#   4. Instal·la el servei (si cal) i el reinicia.
#   5. Obre el port 8098 amb Tailscale Funnel i ensenya els enllaços.
set -euo pipefail

RAW=${FOTOS_RAW:-https://raw.githubusercontent.com/ruchyfoto/sala/main}
BIN_DIR=${FOTOS_BIN_DIR:-/usr/local/bin}
ETC_DIR=${FOTOS_ETC_DIR:-/usr/local/etc}
UNIT_DIR=${FOTOS_UNIT_DIR:-/etc/systemd/system}
ROOT=${FOTOS_ROOT:-/srv/nuvell}
TOKEN_FILE="$ETC_DIR/fotos-sala.token"
SERVICE=fotos-sala

say() { printf '%s\n' "$*"; }
die() { printf '\nERROR: %s\n' "$*" >&2; exit 1; }

say ""
say "  Servidor de la sala"
say "  -------------------"

[ "$(id -u)" = 0 ] || die "calen permisos de root. Torna-ho a passar amb sudo davant."
command -v curl >/dev/null 2>&1 || die "no trobo curl en aquest ordinador."
command -v python3 >/dev/null 2>&1 || die "no trobo python3. Instal·la'l amb: sudo apt install -y python3"

# Les fotos de l'iPhone arriben en HEIC i el servidor les converteix a JPEG.
# Ens assegurem que hi hagi almenys un conversor (es pot repetir sense por).
if command -v heif-convert >/dev/null 2>&1 || command -v magick >/dev/null 2>&1 \
   || command -v convert >/dev/null 2>&1; then
  :
elif command -v apt-get >/dev/null 2>&1; then
  say "     instal·lant el convertidor de fotos HEIC..."
  if ! DEBIAN_FRONTEND=noninteractive apt-get install -y libheif-examples </dev/null >/tmp/sala-apt.log 2>&1; then
    DEBIAN_FRONTEND=noninteractive apt-get update -qq </dev/null >>/tmp/sala-apt.log 2>&1 || true
    DEBIAN_FRONTEND=noninteractive apt-get install -y libheif-examples </dev/null >>/tmp/sala-apt.log 2>&1 || true
  fi
  if command -v heif-convert >/dev/null 2>&1; then
    say "     convertidor HEIC instal·lat (heif-convert)"
  else
    say "     avís: no s'ha pogut instal·lar el convertidor HEIC."
    say "     Les fotos de l'iPhone no es podran convertir. Es pot provar a mà:"
    say "       sudo apt install libheif-examples"
  fi
fi

# --- 1. el programa ---------------------------------------------------------
say ""
say "1/5  Baixant el servidor..."
tmp=$(mktemp)
trap 'rm -f "$tmp"' EXIT
if ! curl -fsSL "$RAW/fotos-sala.py?ts=$(date +%s)" -o "$tmp" </dev/null; then
  die "no s'ha pogut baixar el servidor. Comprova que hi hagi internet i torna-ho a provar."
fi
head -c 40 "$tmp" | grep -q 'python3' || die "el fitxer baixat no sembla el servidor (potser la pàgina del repo ha canviat)."
install -d -m 755 "$BIN_DIR"
install -m 755 "$tmp" "$BIN_DIR/fotos-sala.py"
say "     $BIN_DIR/fotos-sala.py  ($(wc -c < "$tmp" | tr -d ' ') bytes)"

# --- 2. el codi secret ------------------------------------------------------
say ""
say "2/5  Codi secret..."
install -d -m 755 "$ETC_DIR"
if [ -s "$TOKEN_FILE" ]; then
  say "     ja existia: el deixo tal com estava"
else
  head -c 18 /dev/urandom | base64 | tr -d '=+/' > "$TOKEN_FILE"
  chmod 644 "$TOKEN_FILE"
  say "     creat de nou"
fi
TOKEN=$(tr -d '[:space:]' < "$TOKEN_FILE")
[ -n "$TOKEN" ] || die "el codi secret ha quedat buit ($TOKEN_FILE). Esborra'l i torna a passar aquest guió."

# --- 3. carpetes i usuari ---------------------------------------------------
say ""
say "3/5  Carpetes..."
if id ruchy >/dev/null 2>&1; then
  RUN_USER=ruchy
elif [ -n "${SUDO_USER:-}" ] && id "$SUDO_USER" >/dev/null 2>&1; then
  RUN_USER=$SUDO_USER
else
  RUN_USER=root
fi
for d in fotos-familia fotos-per-revisar per-editar; do
  install -d -m 755 "$ROOT/$d"
  chown "$RUN_USER":"$RUN_USER" "$ROOT/$d" 2>/dev/null || true
done
chown "$RUN_USER":"$RUN_USER" "$ROOT" 2>/dev/null || true
say "     $ROOT/{fotos-familia,per-editar}  (usuari $RUN_USER)"

# --- 4. el servei -----------------------------------------------------------
say ""
say "4/5  Servei..."
install -d -m 755 "$UNIT_DIR"
if [ ! -f "$UNIT_DIR/$SERVICE.service" ]; then
  if curl -fsSL "$RAW/fotos-sala.service?ts=$(date +%s)" -o "$tmp.unit" </dev/null 2>/dev/null && grep -q 'fotos-sala.py' "$tmp.unit"; then
    sed "s/^User=.*/User=$RUN_USER/" "$tmp.unit" > "$UNIT_DIR/$SERVICE.service"
    rm -f "$tmp.unit"
  else
    cat > "$UNIT_DIR/$SERVICE.service" <<UNIT
[Unit]
Description=Fotos de la sala
After=network-online.target

[Service]
ExecStart=/usr/bin/python3 $BIN_DIR/fotos-sala.py
User=$RUN_USER
Restart=always

[Install]
WantedBy=multi-user.target
UNIT
  fi
  chmod 644 "$UNIT_DIR/$SERVICE.service"
  say "     servei instal·lat"
else
  say "     servei ja instal·lat"
fi

if [ "${FOTOS_SKIP_SYSTEMD:-0}" = 1 ]; then
  say "     (saltat: FOTOS_SKIP_SYSTEMD=1)"
else
  systemctl daemon-reload </dev/null
  systemctl enable "$SERVICE" </dev/null >/dev/null 2>&1 || true
  systemctl restart "$SERVICE" </dev/null || die "no s'ha pogut engegar el servei. Mira què diu: journalctl -u $SERVICE -n 30 --no-pager"
  sleep 2
  systemctl is-active --quiet "$SERVICE" </dev/null \
    || die "el servei no s'ha quedat engegat. Mira què diu: journalctl -u $SERVICE -n 30 --no-pager"
  say "     engegat i actiu"
fi

# --- 5. la porta a internet -------------------------------------------------
say ""
say "5/5  Obrint la porta a internet (Tailscale Funnel)..."
FUNNEL_OK=0
if [ "${FOTOS_SKIP_FUNNEL:-0}" = 1 ]; then
  say "     (saltat: FOTOS_SKIP_FUNNEL=1)"
elif ! command -v tailscale >/dev/null 2>&1; then
  say "     no trobo el Tailscale en aquest ordinador."
  say "     Instal·la'l des de https://tailscale.com/download/linux i torna a passar aquest guió."
else
  # El primer cop, el Tailscale obre una pàgina on has d'aprovar el Funnel i
  # es queda esperant. Per això: --yes (sense preguntes), la sortida es veu en
  # pantalla i hi ha un límit de temps, perquè mai no sembli que s'ha penjat.
  FLOG=/tmp/fotos-sala-funnel.txt
  FTIME=${FOTOS_FUNNEL_TIMEOUT:-60}
  funnel_try() {
    set +e
    timeout "$FTIME" tailscale funnel --bg "$@" 8098 </dev/null 2>&1 | tee "$FLOG"
    local rc=${PIPESTATUS[0]}
    set -e
    return $rc
  }
  if funnel_try --yes; then
    FUNNEL_OK=1
    say "     obert"
  elif grep -qi 'unknown flag\|not defined\|invalid flag' "$FLOG"; then
    say "     (aquesta versió del Tailscale no coneix --yes; ho provo sense)"
    if funnel_try; then
      FUNNEL_OK=1
      say "     obert"
    fi
  fi
  if [ "$FUNNEL_OK" != 1 ]; then
    URL=$(grep -o 'https://[^ )"]*' "$FLOG" | grep -i 'login.tailscale.com\|f/funnel' | head -1)
    say ""
    if [ -n "$URL" ]; then
      say "     El Tailscale demana que aprovis el Funnel. Obre aquest enllaç"
      say "     (al mòbil mateix ja va bé) i clica Enable:"
      say ""
      say "       $URL"
      say ""
    else
      say "     El Tailscale diu:"
      sed 's/^/       /' "$FLOG" || true
      say ""
    fi
    say "     Després torna a passar aquest guió: no es perd res, el codi secret"
    say "     i el servei ja estan fets."
    say ""
    say "     Si vols comprovar-ho a mà:  sudo tailscale funnel status"
  fi
fi

# --- resum ------------------------------------------------------------------
DNS=""
if command -v tailscale >/dev/null 2>&1; then
  DNS=$(tailscale status --json </dev/null 2>/dev/null | python3 -c 'import json,sys;d=json.load(sys.stdin);print(((d.get("Self") or {}).get("DNSName") or "").rstrip("."))' 2>/dev/null || true)
fi

say ""
say "=================================================================="
say " CODI SECRET (token)"
say " $TOKEN"
say "=================================================================="
if [ -n "$DNS" ]; then
  say ""
  say " ENLLAÇOS (ja amb el codi posat)"
  say ""
  say "   Fotos de la família:"
  say "   https://$DNS/puja/$TOKEN"
  say ""
  say "   Vídeos (per a l'amiga):"
  say "   https://$DNS/puja-video/$TOKEN"
  say ""
  say "   Baixada (per a l'Instinct):"
  say "   https://$DNS/baixa/$TOKEN"
fi

if command -v tailscale >/dev/null 2>&1; then
  say ""
  say "------------------------------------------------------------------"
  say " tailscale funnel status"
  say "------------------------------------------------------------------"
  tailscale funnel status </dev/null 2>&1 | sed 's/^/  /' || true
fi

say ""
if [ "$FUNNEL_OK" = 1 ] && [ -n "$DNS" ]; then
  say " Fet. Fes una foto d'aquesta pantalla i envia-la."
else
  say " Quasi. Fes una foto d'aquesta pantalla i envia-la, i ho acabem."
fi
say ""
