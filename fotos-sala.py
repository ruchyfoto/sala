#!/usr/bin/env python3
"""Servidor de fotos de la Sala.

Fa dues feines, en dos ports diferents:
  - Port de fotos (8099, xarxa local): /list?dir=CARPETA torna la llista
    d'imatges en JSON i la resta de camins serveixen els fitxers. És el que
    llegeix la pantalla de la sala.
  - Port de pujada (8098, només localhost): la pàgina /puja/<token> perquè la
    família pugui enviar fotos des del mòbil. Aquest és el que s'exposa a
    internet amb Tailscale Funnel; la llista de fotos no s'hi exposa mai.

El token es llegeix de /usr/local/etc/fotos-sala.token (es pot canviar amb la
variable FOTOS_TOKEN_FILE). Si el fitxer no existeix, la pàgina de pujada no
respon: així, si algú esborra el token, no queda res obert.
"""
import html
import http.server
import json
import os
import re
import secrets
import threading
import time
import urllib.parse

ROOT = os.path.abspath(os.environ.get("FOTOS_ROOT", "/srv/nuvell"))
PORT_PHOTOS = int(os.environ.get("FOTOS_PORT", "8099"))
PORT_UPLOAD = int(os.environ.get("FOTOS_UPLOAD_PORT", "8098"))
TOKEN_FILE = os.environ.get("FOTOS_TOKEN_FILE", "/usr/local/etc/fotos-sala.token")
REVIEW_FLAG = os.environ.get("FOTOS_REVIEW_FLAG", "/usr/local/etc/fotos-sala.review")
DEST_MAIN = os.environ.get("FOTOS_DEST", "fotos-familia")
DEST_REVIEW = os.environ.get("FOTOS_DEST_REVIEW", "fotos-per-revisar")

IMG_EXT = (".jpg", ".jpeg", ".png", ".webp", ".gif", ".avif", ".bmp", ".heic")
MAX_FILE = 25 * 1024 * 1024
MAX_MINUTE = 40
MAX_HOUR = 400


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


# --------------------------------------------------------------- pujada (8098)

PAGE = """<!doctype html>
<html lang="ca">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1,viewport-fit=cover">
<meta name="theme-color" content="#0b0d10">
<title>Fotos per a la sala</title>
<style>
  *{{box-sizing:border-box}}
  html,body{{margin:0;padding:0;background:#0b0d10;color:#fff;
    font-family:-apple-system,BlinkMacSystemFont,"Segoe UI",Roboto,Helvetica,Arial,sans-serif}}
  main{{max-width:560px;margin:0 auto;padding:28px 20px calc(40px + env(safe-area-inset-bottom))}}
  h1{{font-size:28px;font-weight:600;letter-spacing:-.02em;margin:6px 0 10px}}
  .lead{{color:rgba(255,255,255,.66);font-size:16px;line-height:1.5;margin:0 0 24px}}
  .pick{{display:block;text-align:center;background:#fff;color:#0a0a0a;font-weight:600;
    font-size:18px;padding:18px;border-radius:16px;cursor:pointer;user-select:none}}
  .pick:active{{transform:scale(.99)}}
  .drop{{margin-top:14px;border:1.5px dashed rgba(255,255,255,.22);border-radius:16px;
    padding:18px;text-align:center;color:rgba(255,255,255,.5);font-size:15px}}
  .drop.over{{border-color:#4ade80;color:#4ade80}}
  ul{{list-style:none;padding:0;margin:22px 0 0}}
  li{{background:rgba(255,255,255,.06);border-radius:14px;padding:12px 14px;margin-bottom:10px}}
  .row{{display:flex;align-items:center;gap:10px}}
  .nm{{flex:1 1 auto;font-size:14px;overflow:hidden;text-overflow:ellipsis;white-space:nowrap}}
  .st{{font-size:13px;color:rgba(255,255,255,.55);white-space:nowrap}}
  .bar{{height:4px;background:rgba(255,255,255,.12);border-radius:99px;margin-top:9px;overflow:hidden}}
  .bar i{{display:block;height:100%;width:0;background:#4ade80;transition:width .2s ease}}
  li.err .bar i{{background:#f87171}}
  li.err .st{{color:#fca5a5}}
  .done{{margin-top:22px;background:rgba(74,222,128,.12);border:1px solid rgba(74,222,128,.3);
    color:#bbf7d0;border-radius:16px;padding:16px;text-align:center;font-size:17px}}
  .done small{{display:block;color:rgba(255,255,255,.6);font-size:14px;margin-top:6px}}
  .note{{margin-top:26px;color:rgba(255,255,255,.38);font-size:13px;line-height:1.6}}
  .again{{margin-top:18px;display:none;text-align:center;color:rgba(255,255,255,.7);font-size:15px}}
</style>
</head>
<body>
<main>
  <h1>Fotos per a la sala</h1>
  <p class="lead">Tria les fotos que vols que surtin a la pantalla de casa. Pots triar-ne diverses alhora.</p>

  <label class="pick">Tria fotos
    <input id="file" type="file" accept="image/jpeg,image/png,image/webp" multiple hidden>
  </label>
  <div class="drop" id="drop">O arrossega-les aquí</div>

  <ul id="list"></ul>
  <div class="done" id="done" hidden>Fet, gràcies!<small>Les fotos sortiran a la pantalla en uns minuts.</small></div>
  <p class="note">Màxim 25 MB per foto. Si alguna no puja, torna-ho a provar.</p>
</main>
<script>
(function () {{
  var list = document.getElementById('list');
  var done = document.getElementById('done');
  var input = document.getElementById('file');
  var drop = document.getElementById('drop');
  var pending = 0, total = 0, okCount = 0;

  function row(name) {{
    var li = document.createElement('li');
    li.innerHTML = '<div class="row"><span class="nm"></span><span class="st">esperant</span></div>' +
                   '<div class="bar"><i></i></div>';
    li.querySelector('.nm').textContent = name;
    list.appendChild(li);
    return li;
  }}

  function send(file) {{
    var li = row(file.name);
    var bar = li.querySelector('.bar i');
    var st = li.querySelector('.st');
    var xhr = new XMLHttpRequest();
    xhr.open('POST', location.pathname, true);
    xhr.setRequestHeader('Content-Type', file.type || 'application/octet-stream');
    xhr.upload.onprogress = function (e) {{
      if (e.lengthComputable) {{
        var p = Math.round(100 * e.loaded / e.total);
        bar.style.width = p + '%';
        st.textContent = p < 100 ? p + '%' : 'desant';
      }}
    }};
    xhr.onload = function () {{
      pending--; 
      if (xhr.status >= 200 && xhr.status < 300) {{
        bar.style.width = '100%'; st.textContent = 'feta'; okCount++;
      }} else {{
        li.classList.add('err');
        var m = '';
        try {{ m = (JSON.parse(xhr.responseText) || {{}}).error || ''; }} catch (e) {{}}
        st.textContent = m || ('error ' + xhr.status);
      }}
      finish();
    }};
    xhr.onerror = function () {{
      pending--; li.classList.add('err'); st.textContent = 'sense connexió'; finish();
    }};
    xhr.send(file);
  }}

  function finish() {{
    if (pending > 0) return;
    if (okCount > 0) done.hidden = false;
    if (okCount === total && total > 0) input.value = '';
  }}

  function handle(files) {{
    var arr = Array.prototype.slice.call(files || []).filter(function (f) {{
      return /^image\\//.test(f.type) || /\\.(jpe?g|png|webp)$/i.test(f.name);
    }});
    if (!arr.length) return;
    done.hidden = true;
    total += arr.length;
    pending += arr.length;
    arr.forEach(send);
  }}

  input.addEventListener('change', function () {{ handle(input.files); }});
  ['dragenter', 'dragover'].forEach(function (ev) {{
    drop.addEventListener(ev, function (e) {{ e.preventDefault(); drop.classList.add('over'); }});
  }});
  ['dragleave', 'drop'].forEach(function (ev) {{
    drop.addEventListener(ev, function (e) {{ e.preventDefault(); drop.classList.remove('over'); }});
  }});
  drop.addEventListener('drop', function (e) {{
    if (e.dataTransfer && e.dataTransfer.files) handle(e.dataTransfer.files);
  }});
}})();
</script>
</body>
</html>
"""


class Limiter:
    def __init__(self):
        self.lock = threading.Lock()
        self.stamps = []

    def allow(self):
        now = time.time()
        with self.lock:
            self.stamps = [t for t in self.stamps if now - t < 3600]
            if len([t for t in self.stamps if now - t < 60]) >= MAX_MINUTE:
                return False
            if len(self.stamps) >= MAX_HOUR:
                return False
            self.stamps.append(now)
            return True


def read_token():
    try:
        with open(TOKEN_FILE, "r", encoding="utf-8") as f:
            return f.read().strip()
    except OSError:
        return ""


def review_on():
    return os.path.exists(REVIEW_FLAG)


def dest_dir():
    name = DEST_REVIEW if review_on() else DEST_MAIN
    d = os.path.join(ROOT, name)
    try:
        os.makedirs(d, exist_ok=True)
    except OSError:
        pass
    return d


def sniff_image(b):
    if b[:3] == b"\xff\xd8\xff":
        return "jpg"
    if b[:8] == b"\x89PNG\r\n\x1a\n":
        return "png"
    if b[:4] == b"RIFF" and b[8:12] == b"WEBP":
        return "webp"
    return None


class UploadHandler(http.server.BaseHTTPRequestHandler):
    server_version = "SalaFotos"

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

    def _token_ok(self):
        tok = read_token()
        if not tok:
            return False
        parts = urllib.parse.urlparse(self.path).path.split("/")
        return len(parts) >= 3 and parts[1] == "puja" and secrets.compare_digest(parts[2], tok)

    def do_GET(self):
        if not self._token_ok():
            self.send_error(404)
            return
        body = PAGE.format(review="").encode("utf-8")
        self.send_response(200)
        self.send_header("Content-Type", "text/html; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.send_header("X-Robots-Tag", "noindex, nofollow")
        self.end_headers()
        self.wfile.write(body)

    def do_POST(self):
        if not self._token_ok():
            self.send_error(404)
            return
        if not self.server.limiter.allow():
            self._json(429, {"error": "massa fotos de cop, espera una estona"})
            return
        try:
            n = int(self.headers.get("Content-Length") or 0)
        except ValueError:
            n = 0
        if n <= 0:
            self._json(400, {"error": "no ha arribat cap fitxer"})
            return
        if n > MAX_FILE:
            self._json(413, {"error": "la foto és massa gran (màxim 25 MB)"})
            return
        data = self.rfile.read(n)
        ext = sniff_image(data)
        if not ext:
            self._json(415, {"error": "això no és una foto JPG, PNG o WebP"})
            return
        d = dest_dir()
        name = "puja-%s-%s.%s" % (time.strftime("%Y%m%d-%H%M%S"), secrets.token_hex(3), ext)
        path = os.path.join(d, name)
        tmp = path + ".part"
        try:
            with open(tmp, "wb") as f:
                f.write(data)
            os.replace(tmp, path)
        except OSError as e:
            self._json(500, {"error": "no s'ha pogut desar (%s)" % e})
            return
        log("pujada %s (%d bytes)" % (name, len(data)))
        self._json(200, {"ok": True, "name": name})


# --------------------------------------------------------------------- engegada

class PhotosServer(http.server.ThreadingHTTPServer):
    daemon_threads = True


class UploadServer(http.server.ThreadingHTTPServer):
    daemon_threads = True

    def __init__(self, addr, handler):
        super().__init__(addr, handler)
        self.limiter = Limiter()


def main():
    tok = read_token()
    if tok:
        log("pàgina de pujada: /puja/%s" % tok)
    else:
        log("ATENCIÓ: no hi ha token a %s; la pàgina de pujada no respondrà" % TOKEN_FILE)
    log("fotos a http://0.0.0.0:%d (arrel %s)" % (PORT_PHOTOS, ROOT))
    log("pujada a http://127.0.0.1:%d" % PORT_UPLOAD)
    photos = PhotosServer(("0.0.0.0", PORT_PHOTOS), PhotoHandler)
    upload = UploadServer(("127.0.0.1", PORT_UPLOAD), UploadHandler)
    threading.Thread(target=upload.serve_forever, daemon=True).start()
    photos.serve_forever()


if __name__ == "__main__":
    main()
