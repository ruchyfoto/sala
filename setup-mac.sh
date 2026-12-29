#!/usr/bin/env bash
# Instal·lador del servidor de la sala per al Mac. NO necessita sudo.
#
#   curl -fsSL https://raw.githubusercontent.com/ruchyfoto/sala/main/setup-mac.sh | FOTOS_TOKEN=<token> bash
#
# Què fa, tot repetible sense por:
#   1. Comprova que és un Mac i que hi ha python3.
#   2. Instal·la el servidor a ~/Library/Application Support/Sala/
#      i el codi secret amb ell (mai al repositori públic).
#   3. Crea la carpeta de dades ~/nuvell (fotos-familia, fotos-per-revisar, per-editar).
#   4. Copia les fotos de la família que ja hi ha al servidor antic.
#   5. El deixa engegant-se sol amb launchd (LaunchAgent, sense sudo).
#   6. Posa el nom "servidor" a aquest Mac i obre els ports amb Tailscale.
#   7. Comprova que tot respon i ensenya el codi i els enllaços.
set -euo pipefail

OS=${FOTOS_FORCE_OS:-$(uname -s)}
BASE=${FOTOS_SOURCE_BASE:-https://servidor.tailf5b9ef.ts.net}
RAW=${FOTOS_RAW:-https://raw.githubusercontent.com/ruchyfoto/sala/main}
HOMEDIR=${FOTOS_MAC_HOME:-$HOME}
APP_DIR="$HOMEDIR/Library/Application Support/Sala"
BIN="$APP_DIR/fotos-sala.py"
TOKEN_FILE="$APP_DIR/token"
ROOT="$HOMEDIR/nuvell"
AGENT_DIR="$HOMEDIR/Library/LaunchAgents"
LABEL=net.ruchyfoto.sala
PLIST="$AGENT_DIR/$LABEL.plist"
LOGFILE="$HOMEDIR/Library/Logs/sala.log"

say() { printf '%s\n' "$*"; }
die() { printf '\nERROR: %s\n' "$*" >&2; exit 1; }

say ""
say "  Servidor de la sala (Mac)"
say "  -------------------------"

[ "$OS" = Darwin ] || die "aquest instal·lador és per al Mac. Al Linux es fa servir setup-funnel.sh."

VER=$(sw_vers -productVersion 2>/dev/null || echo "0")
MAJOR=${VER%%.*}
case "$MAJOR" in ''|*[!0-9]*) MAJOR=0 ;; esac
say "     macOS $VER"
if [ "$MAJOR" -lt 13 ]; then
  say ""
  say "     Avís: el Tailscale actual demana macOS 13 (Ventura) o més nou."
  say "     Amb una versió més antiga pot ser que el Funnel no funcioni."
fi

if ! command -v python3 >/dev/null 2>&1; then
  say ""
  say "Falta python3, que al Mac ve amb les eines de desenvolupament d'Apple."
  say "Obre el Terminal i escriu:"
  say ""
  say "    xcode-select --install"
  say ""
  say "S'obrirà una finestra; clica Instal·la i espera que acabi (uns minuts)."
  say "Després torna a passar exactament la mateixa línia d'abans."
  exit 0
fi
PY=$(command -v python3)

# Les fotos de l'iPhone arriben en HEIC i el servidor les converteix a JPEG.
# Al macOS el convertidor ja ve instal·lat (sips): no cal instal·lar res.
if command -v sips >/dev/null 2>&1; then
  say "     convertidor HEIC: sips (ja ve amb el macOS)"
else
  say "     avís: no trobo sips; les fotos HEIC de l'iPhone no es podran convertir"
fi

command -v curl >/dev/null 2>&1 || die "no trobo curl en aquest Mac."

# --- 1. el programa ---------------------------------------------------------
say ""
say "1/7  Baixant el servidor..."
mkdir -p "$APP_DIR"
tmp=$(mktemp)
trap 'rm -f "$tmp"' EXIT
curl -fsSL "$RAW/fotos-sala.py?ts=$(date +%s)" -o "$tmp" </dev/null \
  || die "no s'ha pogut baixar el servidor. Comprova que hi hagi internet i torna-ho a provar."
head -c 40 "$tmp" | grep -q 'python3' || die "el fitxer baixat no sembla el servidor."
install -m 755 "$tmp" "$BIN"
say "     $BIN  ($(wc -c < "$tmp" | tr -d ' ') bytes)"

# --- 2. el codi secret ------------------------------------------------------
say ""
say "2/7  Codi secret..."
if [ -s "$TOKEN_FILE" ]; then
  say "     ja existia: el deixo tal com estava"
elif [ -n "${FOTOS_TOKEN:-}" ]; then
  printf '%s' "$FOTOS_TOKEN" | tr -d '[:space:]' > "$TOKEN_FILE"
  chmod 600 "$TOKEN_FILE"
  say "     agafat del que m'has passat (els enllaços segueixen sent els mateixos)"
else
  # No creem un token nou sense voler: si en generéssim un, tots els enllaços
  # que la família i l'amiga ja tenen deixarien de funcionar de cop.
  say ""
  say "Falta el codi secret (el token) a la línia que has passat."
  say "No en genero cap de nou, perquè els enllaços que ja tens deixarien de funcionar."
  say ""
  say "Torna a passar la línia amb el codi, així:"
  say ""
  say "  curl -fsSL $RAW/setup-mac.sh | FOTOS_TOKEN=EL_TEU_CODI bash"
  say ""
  say "(el codi és el que surt als enllaços que ja tens, després de /puja/)"
  exit 1
fi
TOKEN=$(tr -d '[:space:]' < "$TOKEN_FILE")
[ -n "$TOKEN" ] || die "el codi secret ha quedat buit ($TOKEN_FILE). Esborra'l i torna-ho a passar."

# --- 3. carpetes ------------------------------------------------------------
say ""
say "3/7  Carpetes..."
for d in fotos-familia fotos-per-revisar per-editar; do
  mkdir -p "$ROOT/$d"
done
say "     $ROOT/{fotos-familia,per-editar}"

# --- 4. copiar les fotos de la família --------------------------------------
say ""
say "4/7  Copiant del servidor antic (fotos de la família i la carpeta Divermax)..."
say "     (si hi ha vídeos grans, això pot trigar una hora: no premis Ctrl+C," 
say "      es pot aturar i tornar a començar quan vulguis, no duplica res)"
if [ "${FOTOS_SKIP_COPY:-0}" = 1 ]; then
  say "     (saltat: FOTOS_SKIP_COPY=1)"
else
  "$PY" - "$BASE" "$TOKEN" "$ROOT" "fotos-familia" "Divermax" <<'PYCOPY' || say "     (alguna cosa no s'ha pogut copiar; es pot tornar a provar quan vulguis)"
import json, os, sys, urllib.parse, urllib.request


def llistat(base, tok, folder):
    url = base + "/baixa/" + tok + "?dir=" + urllib.parse.quote(folder)
    with urllib.request.urlopen(url, timeout=30) as r:
        return json.load(r)


def copiar(base, tok, folder, dest, files):
    nous = ja = 0
    for f in files:
        name = f.get("name") or ""
        if not name or "/" in name or name.startswith("."):
            continue
        out = os.path.join(dest, name)
        if os.path.exists(out) and os.path.getsize(out) == f.get("bytes"):
            ja += 1
            continue
        url = (base + "/baixa/" + tok + "/" + urllib.parse.quote(name)
               + "?dir=" + urllib.parse.quote(folder))
        esperat = f.get("bytes") or 0
        fet = False
        for intent in (1, 2):          # si arriba a mitges, es torna a provar un cop
            try:
                with urllib.request.urlopen(url, timeout=1800) as r:
                    with open(out + ".part", "wb") as fh:
                        while True:
                            b = r.read(1024 * 256)
                            if not b:
                                break
                            fh.write(b)
                rebut = os.path.getsize(out + ".part")
                if esperat and rebut != esperat:
                    raise IOError("han arribat %d de %d bytes" % (rebut, esperat))
                os.replace(out + ".part", out)
                nous += 1
                print("       baixat %s/%s (%d bytes)" % (folder, name, os.path.getsize(out)))
                fet = True
                break
            except Exception as e:
                print("       intent %d: no s'ha pogut baixar %s/%s (%s)" % (intent, folder, name, e))
                try:
                    os.unlink(out + ".part")
                except OSError:
                    pass
        if not fet:
            print("       ATENCIÓ: %s/%s ha quedat pendent" % (folder, name))
    if nous or ja:
        print("       %s: %d nous, %d ja hi eren" % (folder, nous, ja))
    return nous


def arbre(base, tok, folder, dest, nivell=0):
    """Baixa els fitxers de la carpeta i, si en té, també les seves subcarpetes."""
    total = 0
    try:
        data = llistat(base, tok, folder)
    except Exception as e:
        print("     %s: no hi és al servidor antic o encara no s'hi pot entrar (%s)" % (folder, e))
        return 0
    files = data.get("files") or []
    subs = data.get("folders") or []
    print("     %s: %d fitxers, %d subcarpetes" % (folder, len(files), len(subs)))
    total += copiar(base, tok, folder, dest, files)
    if nivell < 3:
        for sub in subs:
            nou_dest = os.path.join(dest, sub)
            os.makedirs(nou_dest, exist_ok=True)
            total += arbre(base, tok, folder + "/" + sub, nou_dest, nivell + 1)
    return total


base, tok, root = sys.argv[1], sys.argv[2], sys.argv[3]
total = 0
for folder in sys.argv[4:]:
    dest = os.path.join(root, folder)
    os.makedirs(dest, exist_ok=True)
    total += arbre(base, tok, folder, dest)
print("     total: %d fitxers nous" % total)
PYCOPY
fi

# --- 5. el servei (launchd, sense sudo) -------------------------------------
say ""
say "5/7  Servei (s'engegarà sol quan iniciïs el Mac)..."
mkdir -p "$AGENT_DIR" "$(dirname "$LOGFILE")"
cat > "$PLIST" <<PLIST
<?xml version="1.0" encoding="UTF-8"?>
<!DOCTYPE plist PUBLIC "-//Apple//DTD PLIST 1.0//EN" "http://www.apple.com/DTDs/PropertyList-1.0.dtd">
<plist version="1.0">
<dict>
  <key>Label</key><string>$LABEL</string>
  <key>ProgramArguments</key>
  <array>
    <string>$PY</string>
    <string>$BIN</string>
  </array>
  <key>EnvironmentVariables</key>
  <dict>
    <key>FOTOS_ROOT</key><string>$ROOT</string>
    <key>FOTOS_TOKEN_FILE</key><string>$TOKEN_FILE</string>
  </dict>
  <key>RunAtLoad</key><true/>
  <key>KeepAlive</key><true/>
  <key>StandardOutPath</key><string>$LOGFILE</string>
  <key>StandardErrorPath</key><string>$LOGFILE</string>
</dict>
</plist>
PLIST
chmod 644 "$PLIST"

if [ "${FOTOS_SKIP_LAUNCHD:-0}" = 1 ]; then
  say "     (saltat: FOTOS_SKIP_LAUNCHD=1)"
else
  launchctl bootout "gui/$(id -u)/$LABEL" </dev/null >/dev/null 2>&1 || true
  launchctl bootstrap "gui/$(id -u)" "$PLIST" </dev/null \
    || launchctl load -w "$PLIST" </dev/null \
    || die "no s'ha pogut carregar el servei. Mira què diu:  launchctl print gui/$(id -u)/$LABEL"
  launchctl kickstart -k "gui/$(id -u)/$LABEL" </dev/null >/dev/null 2>&1 || true
  sleep 3
  if launchctl print "gui/$(id -u)/$LABEL" </dev/null >/dev/null 2>&1; then
    say "     engegat"
  else
    say "     el servei no ha arrencat. Mira el log:  tail -30 \"$LOGFILE\""
  fi
fi

# --- 6. Tailscale -----------------------------------------------------------
say ""
say "6/7  Tailscale..."
TS=""
if command -v tailscale >/dev/null 2>&1; then
  TS=tailscale
elif [ -x /Applications/Tailscale.app/Contents/MacOS/Tailscale ]; then
  TS=/Applications/Tailscale.app/Contents/MacOS/Tailscale
  export TAILSCALE_BE_CLI=1
fi
if [ -z "$TS" ]; then
  say "     no trobo el Tailscale en aquest Mac."
  say "     Instal·la'l des de https://tailscale.com/download/mac i torna a passar la mateixa línia."
  say "     (mentrestant el servidor ja funciona dins del Mac)"
  exit 0
fi

if ! "$TS" status </dev/null >/dev/null 2>&1; then
  say ""
  say "     El Tailscale no respon en aquest Mac."
  say "     Si el vas instal·lar des de l'App Store, obre l'aplicació Tailscale"
  say "     (Aplicacions > Tailscale) i mira que digui Connectat; després torna"
  say "     a passar aquesta mateixa línia. Sense el Tailscale obert, el Mac"
  say "     desapareix d'internet encara que el servidor de fotos funcioni."
  say ""
fi

say "     posant el nom 'servidor' a aquest Mac..."
if ! "$TS" up --hostname=servidor </dev/null >/tmp/sala-ts.txt 2>&1; then
  if ! "$TS" set --hostname=servidor </dev/null >>/tmp/sala-ts.txt 2>&1; then
    say "     no s'ha pogut canviar el nom. El Tailscale diu:"
    sed 's/^/       /' /tmp/sala-ts.txt || true
  fi
fi
sleep 2
DNS=$("$TS" status --json </dev/null 2>/dev/null | "$PY" -c 'import json,sys;d=json.load(sys.stdin);print(((d.get("Self") or {}).get("DNSName") or "").rstrip("."))' 2>/dev/null || true)
SHORT=${DNS%%.*}
if [ -n "$DNS" ] && [ "$SHORT" != "servidor" ]; then
  say ""
  say "     El nom encara no és 'servidor' (ara és '$SHORT')."
  say "     Passa això al Lenovo i després torna a passar aquesta mateixa línia:"
  say ""
  say "       sudo tailscale funnel reset && sudo tailscale set --hostname=lenovo-sala && sudo systemctl disable --now fotos-sala"
  say ""
fi

# --- 7. obrir els ports -----------------------------------------------------
say ""
say "7/7  Obrint els ports amb Tailscale..."
say "     (si el macOS et pregunta si python3 pot acceptar connexions, digues Sí:" 
say "      és el que permet que la tauleta de la sala llegeixi les fotos)"
FUNNEL_OK=0
FLOG=/tmp/sala-funnel.txt
FTIME=${FOTOS_FUNNEL_TIMEOUT:-60}

ts_bounded() {   # ts_bounded <log> <args...>  → executa amb topall de temps
  local log=$1; shift
  set +e
  : > "$log"
  "$TS" "$@" </dev/null >"$log" 2>&1 &
  local pid=$!
  local i=0
  while [ "$i" -lt "$FTIME" ]; do
    kill -0 "$pid" 2>/dev/null || break
    sleep 1
    i=$((i + 1))
  done
  local rc=0
  if kill -0 "$pid" 2>/dev/null; then
    kill -TERM "$pid" 2>/dev/null
    sleep 1
    kill -KILL "$pid" 2>/dev/null
    rc=124
  else
    wait "$pid"
    rc=$?
  fi
  set -e
  sed 's/^/       /' "$log" 2>/dev/null || true
  return $rc
}

if [ "${FOTOS_SKIP_FUNNEL:-0}" = 1 ]; then
  say "     (saltat: FOTOS_SKIP_FUNNEL=1)"
else
  say "     pujada pública (port 8098)..."
  if ts_bounded "$FLOG" funnel --bg --yes 8098; then
    FUNNEL_OK=1
    say "     obert"
  elif grep -qi 'unknown flag\|not defined\|invalid flag' "$FLOG"; then
    if ts_bounded "$FLOG" funnel --bg 8098; then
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
      say "     El Tailscale diu el que hi ha a dalt."
      say ""
    fi
    say "     Després torna a passar aquesta mateixa línia: no es perd res."
  fi

  say "     fotos per a la tauleta (port 8443, només dins la teva xarxa Tailscale)..."
  if ts_bounded "$FLOG" serve --bg --yes --https=8443 http://127.0.0.1:8099; then
    say "     obert"
  else
    say "     no s'ha pogut obrir el 8443; el que diu el Tailscale és a dalt."
  fi
fi

# --- comprovació i resum ----------------------------------------------------
say ""
say "Comprovació..."
code8098=$(curl -s -o /dev/null -w '%{http_code}' "http://127.0.0.1:8098/puja/$TOKEN" </dev/null || true)
code8099=$(curl -s -o /dev/null -w '%{http_code}' "http://127.0.0.1:8099/list?dir=fotos-familia" </dev/null || true)
say "     pàgina de pujada (8098): $code8098"
say "     llista de fotos (8099):  $code8099"

say ""
say "=================================================================="
say " CODI SECRET (token)"
say " $TOKEN"
say "=================================================================="
if [ -n "$DNS" ]; then
  say ""
  say " ENLLAÇOS"
  say ""
  say "   Fotos de la família:"
  say "   https://$DNS/puja/$TOKEN"
  say ""
  say "   Vídeos (per a l'amiga):"
  say "   https://$DNS/puja-video/$TOKEN"
  say ""
  say "   Baixada (per a l'Instinct):"
  say "   https://$DNS/baixa/$TOKEN"
  say ""
  say "   Fotos per a la pantalla de la sala (només dins la teva xarxa):"
  say "   https://$DNS:8443"
fi

say ""
say "------------------------------------------------------------------"
say " tailscale funnel status"
say "------------------------------------------------------------------"
"$TS" funnel status </dev/null 2>&1 | sed 's/^/  /' || true

say ""
if [ "$FUNNEL_OK" = 1 ] && [ -n "$DNS" ]; then
  say " Fet. Fes una foto d'aquesta pantalla i envia-la."
else
  say " Quasi. Fes una foto d'aquesta pantalla i envia-la, i ho acabem."
fi
say ""
