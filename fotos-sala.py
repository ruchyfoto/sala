#!/usr/bin/env python3
"""Servidor de la Sala: fotos per a la pantalla + pàgines de pujada.

Tres feines, en dos ports:
  - Port de fotos (8099, xarxa local): /list?dir=CARPETA torna la llista
    d'imatges en JSON i la resta de camins serveixen els fitxers. És el que
    llegeix la pantalla de la sala. No s'exposa mai a internet.
  - Port de pujada (8098, només 127.0.0.1, publicat amb Tailscale Funnel):
      /puja/<token>        pàgina per enviar FOTOS (van a fotos-familia)
      /puja-video/<token>  pàgina per enviar VÍDEOS (van a per-editar)
      /baixa/<token>       llista en JSON del que hi ha a per-editar
      /baixa/<token>/<nom> baixa un fitxer (per-editar per defecte; ?dir= per triar)
      DELETE /baixa/<token>/<nom>  esborra un fitxer (només de per-editar)

El token es llegeix de /usr/local/etc/fotos-sala.token (variable
FOTOS_TOKEN_FILE). Si el fitxer no existeix, les pàgines no responen: si algú
esborra el token, no queda res obert.
"""
import http.server
import json
import os
import secrets
import shutil
import subprocess
import threading
import time
import urllib.parse

ROOT = os.path.abspath(os.environ.get("FOTOS_ROOT", "/srv/nuvell"))
PORT_PHOTOS = int(os.environ.get("FOTOS_PORT", "8099"))
PORT_UPLOAD = int(os.environ.get("FOTOS_UPLOAD_PORT", "8098"))
TOKEN_FILE = os.environ.get("FOTOS_TOKEN_FILE", "/usr/local/etc/fotos-sala.token")
REVIEW_FLAG = os.environ.get("FOTOS_REVIEW_FLAG", "/usr/local/etc/fotos-sala.review")
DEST_PHOTOS = os.environ.get("FOTOS_DEST", "fotos-familia")
DEST_REVIEW = os.environ.get("FOTOS_DEST_REVIEW", "fotos-per-revisar")
DEST_VIDEO = os.environ.get("FOTOS_DEST_VIDEO", "per-editar")

DL_DIRS = {"per-editar": DEST_VIDEO, "videos": DEST_VIDEO, "video": DEST_VIDEO,
           "fotos-familia": DEST_PHOTOS, "fotos": DEST_PHOTOS,
           "fotos-per-revisar": DEST_REVIEW, "revisar": DEST_REVIEW}

IMG_EXT = (".jpg", ".jpeg", ".png", ".webp", ".gif", ".avif", ".bmp", ".heic")
MAX_PHOTO = 25 * 1024 * 1024          # 25 MB per foto
MAX_VIDEO = 2048 * 1024 * 1024        # 2 GB per vídeo
CHUNK = 1024 * 1024


def log(msg):
    print(time.strftime("%Y-%m-%d %H:%M:%S"), msg, flush=True)


def safe_path(rel):
    p = os.path.abspath(os.path.join(ROOT, str(rel).lstrip("/")))
    if p != ROOT and not p.startswith(ROOT + os.sep):
        return None
    return p


# ---------------------------------------------------------------- fotos (8099)

class PhotoHandler(http.server.SimpleHTTPRequestHandler):
    def __init__(self, *args, **kwargs):
        super().__init__(*args, directory=ROOT, **kwargs)

    def end_headers(self):
        self.send_header("Access-Control-Allow-Origin", "*")
        self.send_header("Access-Control-Allow-Methods", "GET, HEAD, OPTIONS")
        self.send_header("Access-Control-Allow-Headers", "*")
        self.send_header("Access-Control-Allow-Private-Network", "true")
        self.send_header("Cache-Control", "no-store")
        super().end_headers()

    def do_OPTIONS(self):
        self.send_response(204)
        self.send_header("Content-Length", "0")
        self.end_headers()

    def do_GET(self):
        u = urllib.parse.urlparse(self.path)
        if u.path.rstrip("/") == "/list":
            self.listing(urllib.parse.parse_qs(u.query))
            return
        super().do_GET()

    def listing(self, q):
        rel = (q.get("dir") or [""])[0]
        d = safe_path(rel)
        if d is None:
            self.send_error(403)
            return
        if not os.path.isdir(d):
            self.send_error(404, "no such folder")
            return
        files, dirs = [], []
        for n in sorted(os.listdir(d), key=str.lower):
            p = os.path.join(d, n)
            if os.path.isdir(p):
                dirs.append(n)
            elif n.lower().endswith(IMG_EXT):
                r = os.path.relpath(p, ROOT).replace(os.sep, "/")
                files.append({"name": n, "url": "/" + urllib.parse.quote(r),
                              "size": os.path.getsize(p), "mtime": int(os.path.getmtime(p))})
        b = json.dumps({"dir": rel, "count": len(files), "files": files, "dirs": dirs},
                       ensure_ascii=False).encode()
        self.send_response(200)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(b)))
        self.end_headers()
        self.wfile.write(b)

    def log_message(self, *a):
        pass


# ------------------------------------------------------------------- pàgines

CSS = """
  *{box-sizing:border-box}
  html,body{margin:0;padding:0;background:#0b0d10;color:#fff;
    font-family:-apple-system,BlinkMacSystemFont,"Segoe UI",Roboto,Helvetica,Arial,sans-serif}
  main{max-width:560px;margin:0 auto;padding:28px 20px calc(40px + env(safe-area-inset-bottom))}
  h1{font-size:28px;font-weight:600;letter-spacing:-.02em;margin:6px 0 10px}
  .lead{color:rgba(255,255,255,.66);font-size:16px;line-height:1.5;margin:0 0 24px}
  .pick{display:block;text-align:center;background:#fff;color:#0a0a0a;font-weight:600;
    font-size:18px;padding:18px;border-radius:16px;cursor:pointer;user-select:none}
  .pick:active{transform:scale(.99)}
  .drop{margin-top:14px;border:1.5px dashed rgba(255,255,255,.22);border-radius:16px;
    padding:18px;text-align:center;color:rgba(255,255,255,.5);font-size:15px}
  .drop.over{border-color:#4ade80;color:#4ade80}
  ul{list-style:none;padding:0;margin:22px 0 0}
  li{background:rgba(255,255,255,.06);border-radius:14px;padding:12px 14px;margin-bottom:10px}
  .row{display:flex;align-items:center;gap:10px}
  .nm{flex:1 1 auto;font-size:14px;overflow:hidden;text-overflow:ellipsis;white-space:nowrap}
  .st{font-size:13px;color:rgba(255,255,255,.55);white-space:nowrap}
  .bar{height:4px;background:rgba(255,255,255,.12);border-radius:99px;margin-top:9px;overflow:hidden}
  .bar i{display:block;height:100%;width:0;background:#4ade80;transition:width .2s ease}
  li.err .bar i{background:#f87171}
  li.err .st{color:#fca5a5}
  .done{margin-top:22px;background:rgba(74,222,128,.12);border:1px solid rgba(74,222,128,.3);
    color:#bbf7d0;border-radius:16px;padding:16px;text-align:center;font-size:17px}
  .done small{display:block;color:rgba(255,255,255,.6);font-size:14px;margin-top:6px}
  .note{margin-top:26px;color:rgba(255,255,255,.38);font-size:13px;line-height:1.6}
"""

JS_COMMON = """
  var list = document.getElementById('list');
  var done = document.getElementById('done');
  var input = document.getElementById('file');
  var drop = document.getElementById('drop');
  var pending = 0, total = 0, okCount = 0;

  function row(name) {
    var li = document.createElement('li');
    li.innerHTML = '<div class="row"><span class="nm"></span><span class="st">esperant</span></div>' +
                   '<div class="bar"><i></i></div>';
    li.querySelector('.nm').textContent = name;
    list.appendChild(li);
    return li;
  }

  function human(b) {
    if (b >= 1073741824) return (b / 1073741824).toFixed(1) + ' GB';
    return Math.max(1, Math.round(b / 1048576)) + ' MB';
  }

  function send(file) {
    var li = row(file.name);
    var bar = li.querySelector('.bar i');
    var st = li.querySelector('.st');
    var xhr = new XMLHttpRequest();
    xhr.open('POST', location.pathname, true);
    xhr.setRequestHeader('Content-Type', file.type || 'application/octet-stream');
    xhr.upload.onprogress = function (e) {
      if (!e.lengthComputable) return;
      var p = Math.round(100 * e.loaded / e.total);
      bar.style.width = p + '%';
      st.textContent = human(e.loaded) + ' / ' + human(e.total);
    };
    xhr.onload = function () {
      pending--;
      if (xhr.status >= 200 && xhr.status < 300) {
        bar.style.width = '100%';
        st.textContent = 'feta';
        okCount++;
      } else {
        li.classList.add('err');
        var m = '';
        try { m = (JSON.parse(xhr.responseText) || {}).error || ''; } catch (e) {}
        st.textContent = m || ('error ' + xhr.status);
      }
      finish();
    };
    xhr.onerror = function () {
      pending--;
      li.classList.add('err');
      st.textContent = 'sense connexió';
      finish();
    };
    xhr.send(file);
  }

  function finish() {
    if (pending > 0) return;
    if (okCount > 0) done.hidden = false;
    if (okCount === total && total > 0) input.value = '';
  }

  function handle(files) {
    var arr = Array.prototype.slice.call(files || []).filter(function (f) { return ACCEPT; });
    if (!arr.length) return;
    done.hidden = true;
    total += arr.length;
    pending += arr.length;
    if (navigator.wakeLock && navigator.wakeLock.request) {
      navigator.wakeLock.request('screen').catch(function () {});
    }
    arr.forEach(send);
  }

  input.addEventListener('change', function () { handle(input.files); });
  ['dragenter', 'dragover'].forEach(function (ev) {
    drop.addEventListener(ev, function (e) { e.preventDefault(); drop.classList.add('over'); });
  });
  ['dragleave', 'drop'].forEach(function (ev) {
    drop.addEventListener(ev, function (e) { e.preventDefault(); drop.classList.remove('over'); });
  });
  drop.addEventListener('drop', function (e) {
    if (e.dataTransfer && e.dataTransfer.files) handle(e.dataTransfer.files);
  });
"""


def page(title, lead, pick_label, accept_attr, accept_js, done_line, done_small, note):
    return ("<!doctype html>\n<html lang=\"ca\">\n<head>\n<meta charset=\"utf-8\">\n"
            "<meta name=\"viewport\" content=\"width=device-width,initial-scale=1,viewport-fit=cover\">\n"
            "<meta name=\"theme-color\" content=\"#0b0d10\">\n"
            "<title>" + title + "</title>\n<style>" + CSS + "</style>\n</head>\n<body>\n<main>\n"
            "  <h1>" + title + "</h1>\n"
            "  <p class=\"lead\">" + lead + "</p>\n\n"
            "  <label class=\"pick\">" + pick_label + "\n"
            "    <input id=\"file\" type=\"file\" accept=\"" + accept_attr + "\" multiple hidden>\n"
            "  </label>\n"
            "  <div class=\"drop\" id=\"drop\">O arrossega'ls aquí</div>\n\n"
            "  <ul id=\"list\"></ul>\n"
            "  <div class=\"done\" id=\"done\" hidden>" + done_line + "<small>" + done_small + "</small></div>\n"
            "  <p class=\"note\">" + note + "</p>\n"
            "</main>\n<script>\n(function () {\n" + JS_COMMON.replace("ACCEPT", accept_js) +
            "})();\n</script>\n</body>\n</html>\n")


PAGE_PHOTOS = page(
    "Fotos per a la sala",
    "Tria les fotos que vols que surtin a la pantalla de casa. Pots triar-ne diverses alhora, també les HEIC de l'iPhone.",
    "Tria fotos",
    "image/jpeg,image/png,image/webp,image/heic,image/heif",
    "/^image\\//.test(f.type) || /\\.(jpe?g|png|webp|heic|heif)$/i.test(f.name)",
    "Fet, gràcies!",
    "Les fotos sortiran a la pantalla en uns minuts.",
    "Màxim 25 MB per foto. Les fotos HEIC de l'iPhone les convertim nosaltres.",
)

PAGE_VIDEO = page(
    "Vídeos per editar",
    "Tria els vídeos que vols que editem. Poden ser grans: fins a 2 GB per vídeo. "
    "Deixa el mòbil amb la pantalla encesa i, si pots, amb Wi-Fi.",
    "Tria vídeos",
    "video/mp4,video/quicktime,video/webm",
    "/^video\\//.test(f.type) || /\\.(mp4|mov|m4v|webm)$/i.test(f.name)",
    "Fet, gràcies!",
    "Ja els tinc. Els revisaré i els editaré.",
    "Màxim 2 GB per vídeo. Si un vídeo molt gran falla a mitges, torna-ho a provar amb Wi-Fi i la pantalla encesa.",
)


# --------------------------------------------------------------- límits i fitxers

class Limiter:
    def __init__(self, per_minute, per_hour):
        self.lock = threading.Lock()
        self.stamps = []
        self.per_minute = per_minute
        self.per_hour = per_hour

    def allow(self):
        now = time.time()
        with self.lock:
            self.stamps = [t for t in self.stamps if now - t < 3600]
            if len([t for t in self.stamps if now - t < 60]) >= self.per_minute:
                return False
            if len(self.stamps) >= self.per_hour:
                return False
            self.stamps.append(now)
            return True


def read_token():
    try:
        with open(TOKEN_FILE, "r", encoding="utf-8") as f:
            return f.read().strip()
    except OSError:
        return ""


def photos_dest():
    name = DEST_REVIEW if os.path.exists(REVIEW_FLAG) else DEST_PHOTOS
    return ensure_dir(name)


def ensure_dir(name):
    d = os.path.join(ROOT, name)
    try:
        os.makedirs(d, exist_ok=True)
    except OSError:
        pass
    return d


HEIC_BRANDS = (b"heic", b"heix", b"heim", b"heis", b"hevc", b"hevx",
               b"hevm", b"hevs", b"mif1", b"msf1")


def sniff_image(b):
    if b[:3] == b"\xff\xd8\xff":
        return "jpg"
    if b[:8] == b"\x89PNG\r\n\x1a\n":
        return "png"
    if b[:4] == b"RIFF" and b[8:12] == b"WEBP":
        return "webp"
    if len(b) >= 12 and b[4:8] == b"ftyp" and b[8:12] in HEIC_BRANDS:
        return "heic"
    return None


def sniff_video(head):
    if len(head) >= 12 and head[4:8] == b"ftyp":
        brand = head[8:12]
        if brand in HEIC_BRANDS:          # una foto HEIC no és cap vídeo
            return None
        if brand in (b"qt  ", b"mqt "):
            return "mov"
        return "mp4"
    if head[:4] == b"\x1a\x45\xdf\xa3":          # EBML (WebM / Matroska)
        if b"webm" in head[:64]:
            return "webm"
        return None
    return None


def heic_chain():
    """Conversors HEIC -> JPEG disponibles, en ordre de preferència."""
    chain = []
    for c in ("magick", "sips", "heif-convert", "convert"):
        if shutil.which(c):
            chain.append(c)
    try:                                  # últim recurs: Pillow amb pillow-heif
        import PIL  # noqa: F401
        import pillow_heif  # noqa: F401
        chain.append("python3-pillow")
    except Exception:
        pass
    return chain


HEIC_CHAIN = heic_chain()


def _heic_args(conv, src, dst):
    if conv == "magick":
        return ["magick", src, "-auto-orient", "-quality", "92", dst]
    if conv == "convert":
        return ["convert", src, "-auto-orient", "-quality", "92", dst]
    if conv == "sips":
        return ["sips", "-s", "format", "jpeg", "-s", "formatOptions", "92", src, "--out", dst]
    if conv == "heif-convert":
        return ["heif-convert", "-q", "92", src, dst]
    code = ("import sys\n"
            "import pillow_heif\n"
            "from PIL import Image, ImageOps\n"
            "pillow_heif.register_heif_opener()\n"
            "im = Image.open(sys.argv[1])\n"
            "im = ImageOps.exif_transpose(im).convert('RGB')\n"
            "im.save(sys.argv[2], 'JPEG', quality=92, optimize=True)\n")
    return ["python3", "-c", code, src, dst]


def convert_heic(src, dst):
    """Converteix src (HEIC) a dst (JPEG) provant els conversors disponibles.

    No n'hi ha prou que un conversor existeixi: l'ImageMagick, per exemple, hi
    és però pot no saber llegir HEIC si li falta la peça de libheif. Per això es
    proven un darrere l'altre i es queda el primer que funcioni.
    """
    global HEIC_CHAIN
    for conv in list(HEIC_CHAIN):
        try:
            os.unlink(dst)
        except OSError:
            pass
        try:
            subprocess.run(_heic_args(conv, src, dst), check=True, timeout=120,
                           stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        except Exception as e:
            log("conversor %s no ha pogut amb el HEIC: %s" % (conv, e))
            continue
        try:
            with open(dst, "rb") as f:
                head = f.read(3)
            if head == b"\xff\xd8\xff" and os.path.getsize(dst) > 1024:
                if HEIC_CHAIN[0] != conv:      # la propera vegada, directe al bo
                    HEIC_CHAIN = [conv] + [c for c in HEIC_CHAIN if c != conv]
                return True
        except OSError:
            pass
        log("conversor %s ha donat un fitxer que no és JPEG" % conv)
    return False


class UploadHandler(http.server.BaseHTTPRequestHandler):
    server_version = "SalaFotos"
    timeout = 120          # si una pujada s'encalla 2 minuts, es talla i s'esborra el temporal

    def log_message(self, *a):
        pass

    def _json(self, code, obj):
        b = json.dumps(obj, ensure_ascii=False).encode()
        self.send_response(code)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(b)))
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        self.wfile.write(b)

    def _kind(self):
        """Retorna 'fotos', 'video' o None segons la ruta i el token."""
        tok = read_token()
        if not tok:
            return None
        parts = urllib.parse.urlparse(self.path).path.strip("/").split("/")
        if len(parts) < 2:
            return None
        if not secrets.compare_digest(parts[1], tok):
            return None
        if parts[0] == "puja":
            return "fotos"
        if parts[0] == "puja-video":
            return "video"
        return None

    def _html(self, body):
        b = body.encode("utf-8")
        self.send_response(200)
        self.send_header("Content-Type", "text/html; charset=utf-8")
        self.send_header("Content-Length", str(len(b)))
        self.send_header("Cache-Control", "no-store")
        self.send_header("X-Robots-Tag", "noindex, nofollow")
        self.end_headers()
        self.wfile.write(b)

    def _download_parts(self):
        """Si la ruta és /baixa/<token>[/<nom>] amb token bo, torna (carpeta, nom o None)."""
        tok = read_token()
        if not tok:
            return None
        u = urllib.parse.urlparse(self.path)
        parts = [p for p in u.path.strip("/").split("/") if p]
        if len(parts) < 2 or parts[0] != "baixa":
            return None
        if not secrets.compare_digest(parts[1], tok):
            return None
        name = None
        if len(parts) > 2:
            name = urllib.parse.unquote("/".join(parts[2:]))
        q = urllib.parse.parse_qs(u.query)
        if q.get("dirs"):
            return ("*dirs*", None)
        dkey = (q.get("dir") or ["per-editar"])[0]
        folder = DL_DIRS.get(dkey)
        if not folder:
            # Qualsevol carpeta dins de l'arrel també val, amb el mateix token i
            # sense poder-ne sortir: fins a 4 nivells, cap segment amb punts al
            # davant, sense enllaços simbòlics i amb la ruta real dins de ROOT.
            segs = [x for x in dkey.split("/") if x]
            if not segs or len(segs) > 4:
                return None
            for x in segs:
                if x in (".", "..") or x.startswith(".") or "\\" in x or "\x00" in x:
                    return None
            cand = os.path.join(ROOT, *segs)
            if os.path.islink(cand) or not os.path.isdir(cand):
                return None
            real = os.path.realpath(cand)
            if real != os.path.realpath(ROOT) and not real.startswith(os.path.realpath(ROOT) + os.sep):
                return None
            folder = "/".join(segs)
        return (folder, name)

    def _safe_file(self, folder, name):
        """Fitxer de dins la carpeta, o None si el nom intenta sortir-ne."""
        if not name or name in (".", "..") or name.startswith("."):
            return None
        if "/" in name or "\\" in name or "\x00" in name:
            return None
        d = ensure_dir(folder)
        p = os.path.join(d, name)
        if os.path.islink(p):
            return None
        if os.path.dirname(os.path.realpath(p)) != os.path.realpath(d):
            return None
        if not os.path.isfile(p):
            return None
        return p

    def _download(self, folder, name):
        # Una descàrrega gran pot trigar molt: si la connexió és lenta i es talla
        # a mig camí, el client es queda amb un fitxer a mitges. Amb més marge
        # de temps això no passa (el timeout per defecte és per a les pujades).
        try:
            self.connection.settimeout(1800)
        except OSError:
            pass
        if not self.server.download_limiter.allow():
            self._json(429, {"error": "massa baixades de cop, espera una estona"})
            return
        if folder == "*dirs*":
            # ?dirs=1: quines carpetes hi ha a l'arrel (per saber què es pot demanar)
            try:
                noms = sorted(n for n in os.listdir(ROOT)
                              if not n.startswith(".") and os.path.isdir(os.path.join(ROOT, n))
                              and not os.path.islink(os.path.join(ROOT, n)))
            except OSError as e:
                self._json(500, {"error": "no s'ha pogut llegir l'arrel (%s)" % e})
                return
            self._json(200, {"root": ROOT, "folders": noms})
            return
        d = ensure_dir(folder)
        if name is None:
            files = []
            try:
                for n in sorted(os.listdir(d)):
                    p = self._safe_file(folder, n)
                    if not p:
                        continue
                    st = os.stat(p)
                    files.append({"name": n, "bytes": st.st_size,
                                  "date": time.strftime("%Y-%m-%d %H:%M:%S",
                                                        time.localtime(st.st_mtime))})
            except OSError as e:
                self._json(500, {"error": "no s'ha pogut llegir la carpeta (%s)" % e})
                return
            subs = []
            try:
                for n in sorted(os.listdir(d)):
                    p2 = os.path.join(d, n)
                    if n.startswith(".") or os.path.islink(p2) or not os.path.isdir(p2):
                        continue
                    subs.append(n)
            except OSError:
                pass
            self._json(200, {"dir": folder, "count": len(files),
                             "total_bytes": sum(f["bytes"] for f in files),
                             "files": files, "folders": subs})
            return

        p = self._safe_file(folder, name)
        if not p:
            self.send_error(404)
            return
        try:
            f = open(p, "rb")
        except OSError:
            self.send_error(404)
            return
        with f:
            size = os.fstat(f.fileno()).st_size
            start, end, code = 0, size - 1, 200
            rng = (self.headers.get("Range") or "").strip()
            if rng.startswith("bytes=") and size > 0:
                a, _, b = rng[6:].split(",")[0].partition("-")
                try:
                    if a == "":
                        start = max(0, size - int(b))
                    else:
                        start = int(a)
                        if b.strip():
                            end = min(int(b), size - 1)
                except ValueError:
                    start, end, code = 0, size - 1, 200
                else:
                    if start >= size or start > end:
                        self.send_response(416)
                        self.send_header("Content-Range", "bytes */%d" % size)
                        self.end_headers()
                        return
                    code = 206
            length = end - start + 1
            self.send_response(code)
            self.send_header("Content-Type", "application/octet-stream")
            self.send_header("Content-Length", str(length))
            self.send_header("Accept-Ranges", "bytes")
            if code == 206:
                self.send_header("Content-Range", "bytes %d-%d/%d" % (start, end, size))
            self.send_header("Content-Disposition",
                             'attachment; filename="%s"' % name.replace('"', ""))
            self.send_header("Cache-Control", "no-store")
            self.end_headers()
            if self.command == "HEAD":
                return
            f.seek(start)
            left = length
            try:
                while left > 0:
                    chunk = f.read(min(CHUNK, left))
                    if not chunk:
                        break
                    self.wfile.write(chunk)
                    left -= len(chunk)
            except (BrokenPipeError, ConnectionResetError, TimeoutError):
                return
            log("baixada %s/%s (%d bytes)" % (folder, name, length))

    def do_DELETE(self):
        dl = self._download_parts()
        if dl is None:
            self.send_error(404)
            return
        folder, name = dl
        # Es pot esborrar sempre de per-editar (els videos que ja he editat) i,
        # de les carpetes de fotos, nomes el que ha pujat la mateixa pagina de
        # pujada (noms que comencen per "puja-"): aixi mai no s'esborra una foto
        # original de la familia.
        if folder == DEST_VIDEO:
            pass
        elif folder in (DEST_PHOTOS, DEST_REVIEW) and name and name.startswith("puja-"):
            pass
        else:
            self._json(403, {"error": "aquesta foto no es pot esborrar des d'aqui"})
            return
        if not self.server.download_limiter.allow():
            self._json(429, {"error": "massa operacions de cop, espera una estona"})
            return
        if not name:
            self._json(400, {"error": "digues quin fitxer vols esborrar"})
            return
        p = self._safe_file(folder, name)
        if not p:
            self.send_error(404)
            return
        try:
            os.unlink(p)
        except OSError as e:
            self._json(500, {"error": "no s'ha pogut esborrar (%s)" % e})
            return
        log("esborrat %s/%s" % (folder, name))
        self._json(200, {"ok": True, "deleted": name})

    def do_HEAD(self):
        dl = self._download_parts()
        if dl is not None:
            self._download(*dl)
            return
        self.send_error(404)

    def do_GET(self):
        dl = self._download_parts()
        if dl is not None:
            self._download(*dl)
            return
        kind = self._kind()
        if kind == "fotos":
            self._html(PAGE_PHOTOS)
        elif kind == "video":
            self._html(PAGE_VIDEO)
        else:
            self.send_error(404)

    def do_POST(self):
        kind = self._kind()
        if not kind:
            self.send_error(404)
            return
        video = kind == "video"
        limit = MAX_VIDEO if video else MAX_PHOTO
        limiter = self.server.video_limiter if video else self.server.photo_limiter
        if not limiter.allow():
            self._json(429, {"error": "massa pujades de cop, espera una estona"})
            return
        try:
            n = int(self.headers.get("Content-Length") or 0)
        except ValueError:
            n = 0
        if n <= 0:
            self._json(400, {"error": "no ha arribat cap fitxer"})
            return
        if n > limit:
            self._json(413, {"error": "el fitxer és massa gran (màxim %s)" % ("2 GB" if video else "25 MB")})
            return

        dest = ensure_dir(DEST_VIDEO) if video else photos_dest()
        tmp = os.path.join(dest, ".tmp-" + secrets.token_hex(6))
        head = b""
        got = 0
        try:
            with open(tmp, "wb") as f:
                while got < n:
                    chunk = self.rfile.read(min(CHUNK, n - got))
                    if not chunk:
                        break
                    if len(head) < 64:
                        head += chunk[:64 - len(head)]
                    f.write(chunk)
                    got += len(chunk)
        except OSError as e:
            try:
                os.unlink(tmp)
            except OSError:
                pass
            self._json(500, {"error": "no s'ha pogut desar (%s)" % e})
            return
        if got != n:
            try:
                os.unlink(tmp)
            except OSError:
                pass
            self._json(400, {"error": "la pujada s'ha tallat a mitges, torna-ho a provar"})
            return
        ext = sniff_video(head) if video else sniff_image(head)
        if not ext:
            try:
                os.unlink(tmp)
            except OSError:
                pass
            self._json(415, {"error": "això no és un vídeo MP4/MOV/WebM" if video
                             else "això no és una foto JPG, PNG o WebP (ni un HEIC)"})
            return
        if ext == "heic":
            # Les fotos de l'iPhone arriben en HEIC i el navegador de la sala no
            # les sap ensenyar: es converteixen a JPEG abans de desar-les.
            jpg = tmp + ".jpg"
            if not convert_heic(tmp, jpg):
                for f in (tmp, jpg):
                    try:
                        os.unlink(f)
                    except OSError:
                        pass
                self._json(415, {"error": "no s'ha pogut convertir aquesta foto HEIC"})
                return
            try:
                os.unlink(tmp)
            except OSError:
                pass
            tmp = jpg
            ext = "jpg"
            log("HEIC convertit a JPEG (%d bytes)" % os.path.getsize(tmp))
        name = "%s-%s-%s.%s" % ("video" if video else "puja",
                                time.strftime("%Y%m%d-%H%M%S"), secrets.token_hex(3), ext)
        path = os.path.join(dest, name)
        try:
            os.replace(tmp, path)
        except OSError as e:
            self._json(500, {"error": "no s'ha pogut desar (%s)" % e})
            return
        log("%s %s (%d bytes)" % ("vídeo" if video else "foto", name, got))
        self._json(200, {"ok": True, "name": name})


# --------------------------------------------------------------------- engegada

class PhotosServer(http.server.ThreadingHTTPServer):
    daemon_threads = True


class UploadServer(http.server.ThreadingHTTPServer):
    daemon_threads = True

    def __init__(self, addr, handler):
        super().__init__(addr, handler)
        self.photo_limiter = Limiter(40, 400)
        self.video_limiter = Limiter(10, 60)
        self.download_limiter = Limiter(120, 2400)

    def handle_error(self, request, client_address):
        import sys
        if sys.exc_info()[0] in (BrokenPipeError, ConnectionResetError, TimeoutError):
            return                      # el mòbil s'ha desconnectat: no cal escriure cap error
        super().handle_error(request, client_address)


def sweep_tmp():
    """Esborra temporals de pujades que es van quedar a mitges fa més d'un dia."""
    cutoff = time.time() - 86400
    for name in (DEST_PHOTOS, DEST_REVIEW, DEST_VIDEO):
        d = os.path.join(ROOT, name)
        try:
            for n in os.listdir(d):
                if n.startswith(".tmp-"):
                    p = os.path.join(d, n)
                    if os.path.getmtime(p) < cutoff:
                        os.unlink(p)
        except OSError:
            pass


def main():
    sweep_tmp()
    tok = read_token()
    if tok:
        log("fotos:  /puja/%s" % tok)
        log("vídeos: /puja-video/%s" % tok)
        log("baixa:  /baixa/%s  (llista) i /baixa/%s/<nom>  (?dir=fotos-familia)" % (tok, tok))
        log("esborrar: DELETE /baixa/%s/<nom>  (només per-editar)" % tok)
        log("HEIC: conversors %s" % (", ".join(HEIC_CHAIN) or "CAP (les fotos HEIC no es podran pujar)"))
    else:
        log("ATENCIÓ: no hi ha token a %s; les pàgines de pujada no respondran" % TOKEN_FILE)
    log("fotos a http://0.0.0.0:%d (arrel %s)" % (PORT_PHOTOS, ROOT))
    log("pujada a http://127.0.0.1:%d (fotos -> %s, vídeos -> %s)" % (PORT_UPLOAD, DEST_PHOTOS, DEST_VIDEO))
    photos = PhotosServer(("0.0.0.0", PORT_PHOTOS), PhotoHandler)
    upload = UploadServer(("127.0.0.1", PORT_UPLOAD), UploadHandler)
    threading.Thread(target=upload.serve_forever, daemon=True).start()
    photos.serve_forever()


if __name__ == "__main__":
    main()
