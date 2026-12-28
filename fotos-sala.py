#!/usr/bin/env python3
"""Servidor de fotos de la Sala: publica una carpeta per HTTP.
/list?dir=CARPETA torna la llista d'imatges en JSON; la resta son fitxers."""
import http.server, json, os, urllib.parse
ROOT = os.path.abspath(os.environ.get("FOTOS_ROOT", "/srv/nuvell"))
PORT = int(os.environ.get("FOTOS_PORT", "8099"))
EXT = (".jpg", ".jpeg", ".png", ".webp", ".gif", ".avif", ".bmp", ".heic")
class H(http.server.SimpleHTTPRequestHandler):
    def __init__(self, *a, **k):
        super().__init__(*a, directory=ROOT, **k)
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
            return self.listing((urllib.parse.parse_qs(u.query).get("dir") or [""])[0])
        super().do_GET()
    def listing(self, rel):
        d = os.path.abspath(os.path.join(ROOT, rel.lstrip("/")))
        if d != ROOT and not d.startswith(ROOT + os.sep):
            return self.send_error(403)
        if not os.path.isdir(d):
            return self.send_error(404, "no such folder")
        files, dirs = [], []
        for n in sorted(os.listdir(d), key=str.lower):
            p = os.path.join(d, n)
            if os.path.isdir(p):
                dirs.append(n)
            elif n.lower().endswith(EXT):
                r = os.path.relpath(p, ROOT).replace(os.sep, "/")
                files.append({"name": n, "url": "/" + urllib.parse.quote(r),
                              "size": os.path.getsize(p), "mtime": int(os.path.getmtime(p))})
        b = json.dumps({"dir": rel, "count": len(files), "files": files, "dirs": dirs}, ensure_ascii=False).encode()
        self.send_response(200)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(b)))
        self.end_headers()
        self.wfile.write(b)
    def log_message(self, *a):
        pass
http.server.ThreadingHTTPServer(("0.0.0.0", PORT), H).serve_forever()
