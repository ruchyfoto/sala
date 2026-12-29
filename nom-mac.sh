#!/usr/bin/env bash
# Posa el nom "servidor" a aquest Mac i torna a obrir els ports.
#
#   curl -fsSL https://raw.githubusercontent.com/ruchyfoto/sala/main/nom-mac.sh | bash
#
# Es pot passar més d'un cop. No necessita sudo (el Tailscale del Mac va per
# l'usuari) i no toca cap fitxer: només el nom de la màquina i el Funnel.
set -euo pipefail

say() { printf '%s\n' "$*"; }

# --- trobar el Tailscale ----------------------------------------------------
TS=""
if command -v tailscale >/dev/null 2>&1; then
  TS=tailscale
elif [ -x /Applications/Tailscale.app/Contents/MacOS/Tailscale ]; then
  TS=/Applications/Tailscale.app/Contents/MacOS/Tailscale
  export TAILSCALE_BE_CLI=1        # perquè no obri la finestra de l'aplicació
fi
if [ -z "$TS" ]; then
  say "No trobo el Tailscale en aquest Mac."
  say "Instal·la'l des de https://tailscale.com/download/mac i torna-ho a provar."
  exit 1
fi

dnsname() {
  "$TS" status --json </dev/null 2>/dev/null \
    | python3 -c 'import json,sys;d=json.load(sys.stdin);print(((d.get("Self") or {}).get("DNSName") or "").rstrip("."))' 2>/dev/null || true
}

say ""
say "  Nom del Mac al Tailscale"
say "  ------------------------"

if ! "$TS" status </dev/null >/dev/null 2>&1; then
  say ""
  say "El Tailscale no respon. Obre l'aplicació Tailscale (Aplicacions > Tailscale)"
  say "i mira que digui Connectat; després torna a passar aquesta línia."
  exit 1
fi

ABANS=$(dnsname)
say ""
say "Ara mateix aquest Mac es diu: ${ABANS:-?}"

# --- canviar el nom ---------------------------------------------------------
if [ "${ABANS%%.*}" = "servidor" ]; then
  say "Ja té el nom bo, no cal canviar res."
else
  say ""
  say "Demanant el nom 'servidor'..."
  LOG=/tmp/sala-nom.txt
  : > "$LOG"
  OK=0
  for forma in "up --hostname=servidor" "up --hostname servidor" "set --hostname=servidor"; do
    say "   provant: tailscale $forma"
    if "$TS" $forma </dev/null >>"$LOG" 2>&1; then OK=1; break; fi
    sed 's/^/      /' "$LOG" | tail -3
  done
  if [ "$OK" != 1 ]; then
    say ""
    say "El Tailscale no ha acceptat el canvi. El que diu és:"
    sed 's/^/   /' "$LOG" || true
    say ""
    say "Es pot fer amb el ratolí, sense escriure res:"
    say "  https://login.tailscale.com/admin/machines  →  aquest Mac  →  tres punts"
    say "  →  Edit machine name  →  servidor"
    say "Després torna a passar aquesta mateixa línia."
  fi

  # El nom pot trigar uns segons a canviar de debò.
  if [ "$OK" = 1 ]; then
    say ""
    say "Esperant que el nom canviï..."
    i=0
    while [ "$i" -lt 30 ]; do
      ARA=$(dnsname)
      if [ "${ARA%%.*}" = "servidor" ]; then break; fi
      sleep 2
      i=$((i + 1))
    done
  fi
  ARA=$(dnsname)
  say "Ara es diu: ${ARA:-?}"
  if [ "${ARA%%.*}" != "servidor" ]; then
    say ""
    say "Encara no és 'servidor'. Si el Lenovo ja s'ha renombrat, el nom pot trigar"
    say "un minut a quedar lliure: torna a passar aquesta línia d'aquí a una estona."
    say "Si el Lenovo encara no s'ha renombrat, fes-ho primer (neteja-lenovo.sh)."
  fi
fi

# --- tornar a obrir els ports ----------------------------------------------
say ""
say "Obrint els ports (Funnel 8098 i 8443 per a la xarxa de casa)..."
if "$TS" funnel --bg --yes 8098 </dev/null >/tmp/sala-funnel2.txt 2>&1; then
  say "   Funnel obert"
else
  say "   El Funnel no s'ha pogut obrir; el que diu el Tailscale:"
  sed 's/^/      /' /tmp/sala-funnel2.txt | head -5 || true
fi
if "$TS" serve --bg --yes --https=8443 http://127.0.0.1:8099 </dev/null >/tmp/sala-serve2.txt 2>&1; then
  say "   8443 obert (només dins la teva xarxa)"
else
  say "   El 8443 no s'ha pogut obrir; el que diu el Tailscale:"
  sed 's/^/      /' /tmp/sala-serve2.txt | head -5 || true
fi

# --- resum ------------------------------------------------------------------
NOM=$(dnsname)
say ""
say "=================================================================="
say " Aquest Mac es diu: ${NOM:-?}"
say "=================================================================="
if [ -n "$NOM" ]; then
  say ""
  say "   Fotos de la família:"
  say "   https://$NOM/puja/$(cat "$HOME/Library/Application Support/Sala/token" 2>/dev/null || echo '<token>')"
  say ""
  say "   Vídeos:"
  say "   https://$NOM/puja-video/$(cat "$HOME/Library/Application Support/Sala/token" 2>/dev/null || echo '<token>')"
  say ""
  say "   Baixada:"
  say "   https://$NOM/baixa/$(cat "$HOME/Library/Application Support/Sala/token" 2>/dev/null || echo '<token>')"
  say ""
  say "   Fotos per a la pantalla (només dins la teva xarxa):"
  say "   https://$NOM:8443"
fi
say ""
say "------------------------------------------------------------------"
say " tailscale funnel status"
say "------------------------------------------------------------------"
"$TS" funnel status </dev/null 2>&1 | sed 's/^/  /' || true
say ""
