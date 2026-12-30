#!/usr/bin/env bash
# Actualitza el servidor de la sala al Mac, sense sudo i sense tallar les
# pujades que estiguin en curs.
#
#   curl -fsSL https://raw.githubusercontent.com/ruchyfoto/sala/main/actualitza-sala.sh | bash
#
# Fa quatre coses, totes repetibles:
#   1. Baixa la versió nova del servidor i comprova que sigui Python vàlid.
#   2. Desa la que hi ha com a fotos-sala.py.prev.
#   3. La canvia i demana al servei que pleghi suaument (acaba les pujades en
#      curs i llavors surt; el launchd el torna a engegar amb el codi nou).
#   4. Espera que torni a respondre i ensenya la versió que hi ha posada.
set -euo pipefail

OS=${FOTOS_FORCE_OS:-$(uname -s)}
RAW=${FOTOS_RAW:-https://raw.githubusercontent.com/ruchyfoto/sala/main}
HOMEDIR=${FOTOS_MAC_HOME:-$HOME}
APP_DIR="$HOMEDIR/Library/Application Support/Sala"
BIN="$APP_DIR/fotos-sala.py"
TOKEN_FILE="$APP_DIR/token"
LABEL=net.ruchyfoto.sala
LOGFILE="$HOMEDIR/Library/Logs/sala.log"
LOCAL=${FOTOS_LOCAL_URL:-http://127.0.0.1:8098}

say() { printf '%s\n' "$*"; }
die() { printf '\nERROR: %s\n' "$*" >&2; exit 1; }

say ""
say "  Servidor de la sala: actualització"
say "  ----------------------------------"

[ "$OS" = Darwin ] || die "aquest actualitzador és per al Mac."

[ -f "$BIN" ] || die "no trobo el servidor a $BIN. Passa primer l'instal·lador (setup-mac.sh)."
command -v python3 >/dev/null 2>&1 || die "falta python3 (xcode-select --install)"
PY=$(command -v python3)

say ""
say "1/4  Baixant la versió nova..."
TMP="$BIN.nou"
trap 'rm -f "$TMP"' EXIT

version_of() {
  "$PY" - "$1" <<'PYV'
import sys
try:
    src = open(sys.argv[1], encoding="utf-8").read()
except OSError:
    print("0.0.0"); raise SystemExit
for l in src.splitlines():
    if l.startswith("SALA_SERVER_VERSION"):
        print(l.split('"')[1]); raise SystemExit
print("0.0.0")
PYV
}

newer() {   # newer A B -> cert si A > B
  "$PY" - "$1" "$2" <<'PYN'
import sys
def t(v):
    return tuple(int(x) for x in v.split(".") if x.isdigit())
print("yes" if t(sys.argv[1]) > t(sys.argv[2]) else "no")
PYN
}

HIHA=$(version_of "$BIN")
baixa() { curl -fsSL --max-time 120 "$1" -o "$TMP" 2>/dev/null; }

baixa "$RAW/fotos-sala.py?ts=$(date +%s%N)" || true
NOVA_V=$(version_of "$TMP")
if [ "$(newer "$NOVA_V" "$HIHA")" != yes ]; then
  # El CDN del GitHub de vegades triga a servir el fitxer nou. Es pot demanar
  # el mateix contingut fixat al darrer commit, que no passa per la memòria cau.
  say "     el que ha arribat encara és la $NOVA_V; ho provo pel commit més nou..."
  SHA=$(curl -fsSL --max-time 30 \
        "https://api.github.com/repos/ruchyfoto/sala/commits?path=fotos-sala.py&per_page=1" 2>/dev/null \
        | sed -n 's/.*"sha": "\([0-9a-f]\{40\}\)".*/\1/p' | head -1)
  if [ -n "${SHA:-}" ]; then
    baixa "https://raw.githubusercontent.com/ruchyfoto/sala/$SHA/fotos-sala.py" || true
    NOVA_V=$(version_of "$TMP")
  fi
fi

"$PY" - "$TMP" <<'PYCHK' || die "el fitxer baixat no és el servidor de la sala o no és Python vàlid. No he tocat res."
import ast, sys
src = open(sys.argv[1], encoding="utf-8").read()
ast.parse(src)
vers = [l.split('"')[1] for l in src.splitlines() if l.startswith("SALA_SERVER_VERSION")]
assert vers, "no hi ha SALA_SERVER_VERSION"
assert "def do_POST" in src and "UPLOAD_CHOICES" in src, "no sembla el servidor de la sala"
assert "existeix" in src and "asklist" in src, "no és la versió amb la pregunta de carpeta i el control de duplicats"
print("     versió nova: " + vers[0])
PYCHK

if [ "$(newer "$NOVA_V" "$HIHA")" != yes ]; then
  say ""
  say "GitHub encara serveix la versió $NOVA_V i tu ja tens la $HIHA, o la mateixa."
  say "No toco res. Torna-ho a passar d'aquí a un minut."
  exit 0
fi

if [ "${FOTOS_SKIP_RESTART:-0}" = 1 ]; then
  say "     (només baixar i comprovar: FOTOS_SKIP_RESTART=1)"
  say "     versió que hi ha: $HIHA"
  exit 0
fi

say "2/4  Desant la còpia de la que hi ha ara..."
cp -p "$BIN" "$BIN.prev" 2>/dev/null || true
mv "$TMP" "$BIN"
chmod +x "$BIN" 2>/dev/null || true
say "     còpia a: $BIN.prev"

say "3/4  Reiniciant suaument (les pujades en curs s'acaben)..."
OLD=$(pgrep -f "$BIN" | head -1 || true)
if [ -n "${OLD:-}" ]; then
  kill -TERM "$OLD" 2>/dev/null || true
else
  say "     (no hi havia cap procés corrent)"
fi

kick() {
  if [ -n "${FOTOS_RESTART_CMD:-}" ]; then
    sh -c "$FOTOS_RESTART_CMD" >/dev/null 2>&1 || true
  else
    launchctl kickstart -k "gui/$(id -u)/$LABEL" >/dev/null 2>&1 || true
  fi
}

TOK=$(cat "$TOKEN_FILE" 2>/dev/null || true)
NOVA=""
for i in $(seq 1 60); do
  sleep 1
  if [ -n "$TOK" ]; then
    J=$(curl -fsS --max-time 3 "$LOCAL/info/$TOK" 2>/dev/null || true)
    case "$J" in
      *'"version"'*) NOVA="$J"; break ;;
    esac
  fi
  if [ "$i" = 15 ]; then
    say "     sembla que no torna sol; l'empenyo"
    kick
  fi
done

if [ -z "$NOVA" ]; then
  say ""
  say "El servidor no ha tornat a respondre en un minut."
  say "Torna a la versió d'abans amb això i avisa'm:"
  say "    cp \"$BIN.prev\" \"$BIN\" && launchctl kickstart -k gui/\$(id -u)/$LABEL"
  say "I mira què diu el registre:"
  tail -20 "$LOGFILE" 2>/dev/null | sed 's/^/    /' || true
  exit 1
fi

say "4/4  Ja torna a respondre:"
printf '     %s\n' "$NOVA"
say ""
say " Comprovació des de fora (ha de dir la mateixa versió):"
say "   curl -s https://servidor.tailf5b9ef.ts.net/info/\$(cat \"$TOKEN_FILE\")"
say ""
say " Pàgines de pujar (les de sempre):"
say "   https://servidor.tailf5b9ef.ts.net/puja/\$(cat \"$TOKEN_FILE\")"
say "   https://servidor.tailf5b9ef.ts.net/puja-video/\$(cat \"$TOKEN_FILE\")"
say ""
