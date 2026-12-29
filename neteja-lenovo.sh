#!/usr/bin/env bash
# Retira el Lenovo com a servidor de la sala: tanca el Funnel i li canvia el nom
# perquè el Mac pugui agafar "servidor" i els enllaços de sempre tornin a valer.
#
#   curl -fsSL https://raw.githubusercontent.com/ruchyfoto/sala/main/neteja-lenovo.sh | sudo bash
#
# Es pot passar més d'un cop: si ja està fet, no fa res dolent.
# NO atura el servidor de fotos local: això es fa després, quan la pàgina de la
# sala ja apunti al Mac (si no, la pantalla es quedaria sense fotos entremig).
set -euo pipefail

say() { printf '%s\n' "$*"; }

[ "$(id -u)" = 0 ] || { echo "Cal sudo: torna-ho a passar amb sudo davant."; exit 1; }

say ""
say "  Retirant el Lenovo com a servidor"
say "  --------------------------------"

# --- 1. tancar el Funnel ----------------------------------------------------
say ""
say "1/3  Tancant el Funnel (el port 8098 deixa de ser públic)..."
if command -v tailscale >/dev/null 2>&1; then
  if tailscale funnel reset </dev/null >/tmp/neteja-funnel.txt 2>&1; then
    say "     tancat"
  else
    say "     (el Funnel ja estava tancat o no n'hi havia)"
  fi
else
  say "     no trobo el tailscale; em salto aquest pas"
fi

# --- 2. canviar el nom ------------------------------------------------------
say ""
say "2/3  Canviant el nom de la màquina a lenovo-sala..."
if command -v tailscale >/dev/null 2>&1; then
  TSLOG=/tmp/neteja-nom.txt
  OK=0
  # Es proven les tres formes conegudes; la primera que funcioni, llestos.
  for forma in "up --hostname=lenovo-sala" "up --hostname lenovo-sala" "set --hostname=lenovo-sala"; do
    if tailscale $forma </dev/null >"$TSLOG" 2>&1; then OK=1; break; fi
  done
  if [ "$OK" = 1 ]; then
    sleep 2
    NOM=$(tailscale status --json </dev/null 2>/dev/null | python3 -c 'import json,sys;d=json.load(sys.stdin);print(((d.get("Self") or {}).get("DNSName") or "").rstrip("."))' 2>/dev/null || true)
    say "     fet: aquesta màquina ara es diu ${NOM:-lenovo-sala}"
  else
    say "     no s'ha pogut canviar el nom automàticament. El Tailscale diu:"
    sed 's/^/       /' "$TSLOG" || true
    say ""
    say "     Es pot fer a mà des del navegador, sense escriure comandes:"
    say "     https://login.tailscale.com/admin/machines  →  aquest ordinador"
    say "     →  menú de tres punts  →  Edit machine name  →  lenovo-sala"
  fi
else
  say "     no trobo el tailscale; em salto aquest pas"
fi

# --- 3. estat i recordatori -------------------------------------------------
say ""
say "3/3  Estat:"
if command -v tailscale >/dev/null 2>&1; then
  tailscale funnel status </dev/null 2>&1 | sed 's/^/  /' || true
  say ""
  tailscale status </dev/null 2>&1 | head -3 | sed 's/^/  /' || true
fi

say ""
say "------------------------------------------------------------------"
say " El servidor de fotos d'aquest ordinador SEGUEIX funcionant."
say " S'aturarà quan la pàgina de la sala ja apunti al Mac, per no"
say " deixar la pantalla sense fotos entremig. Llavors n'hi haurà prou"
say " amb:  sudo systemctl disable --now fotos-sala"
say "------------------------------------------------------------------"
say ""
