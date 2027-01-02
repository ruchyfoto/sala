#!/usr/bin/env python3
"""Servidor de la Sala: fotos per a la pantalla + pàgines de pujada.

Tres feines, en dos ports:
  - Port de fotos (8099, xarxa local): /list?dir=CARPETA torna la llista
    d'imatges en JSON i la resta de camins serveixen els fitxers. És el que
    llegeix la pantalla de la sala. No s'exposa mai a internet.
  - Port de pujada (8098, només 127.0.0.1, publicat amb Tailscale Funnel):
      /puja/<token>        pàgina per enviar FOTOS (per defecte a fotos-familia)
      /puja-video/<token>  pàgina per enviar VÍDEOS (per defecte a per-editar)
      /baixa/<token>       llista en JSON del que hi ha a per-editar
      /baixa/<token>/<nom> baixa un fitxer (per-editar per defecte; ?dir= per triar)
      DELETE /baixa/<token>/<nom>  esborra un fitxer (els que han pujat les pàgines)
      /info/<token>        versió del servidor i carpetes de destí (per comprovar-ho)

Des del 30/12/2026 (2.0.0) les pàgines de pujada:
  - accepten RAW de càmera (ARW, CR2, CR3, NEF, DNG, RAF, ORF, RW2...),
  - pugen en trossos (fins a 8 GB per fitxer, es pot reprendre si es talla),
  - deixen triar la carpeta de destí entre les de UPLOAD_CHOICES.

El token es llegeix de /usr/local/etc/fotos-sala.token (variable
FOTOS_TOKEN_FILE). Si el fitxer no existeix, les pàgines no responen: si algú
esborra el token, no queda res obert.
"""
import hashlib
import hmac
import html
import http.server
import json
import mimetypes
import os
import re
import secrets
import shutil
import socket
import signal
import ast
import urllib.error
import urllib.request
import subprocess
import sys
import tempfile
import threading
import time
import urllib.parse
import zipfile
import smtplib
from email.message import EmailMessage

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
VID_EXT = (".mov", ".mp4", ".m4v", ".avi", ".mkv", ".webm", ".mts", ".m2ts",
           ".3gp", ".mpg", ".mpeg", ".insv", ".lrv")
RAW_EXT = (".arw", ".cr2", ".cr3", ".nef", ".dng", ".raf", ".orf", ".rw2")

# ---- aparellament per QR (connectar Spotify des del mòbil) ----
# El mòbil fa el PKCE i envia els tokens aquí; la tauleta els recull una sola
# vegada. El codi viu cinc minuts i no es desa mai en disc.
PAIR_TTL = 300
PAIR_BASE = os.environ.get("FOTOS_PAIR_BASE", "https://ruchyfoto.github.io/sala")
PAIRS = {}
PAIRS_LOCK = threading.Lock()
PAIR_LIMIT = None            # s'inicialitza a l'engegada

# ---- enllaços temporals per compartir una carpeta (estil WeTransfer) ----
# Cada enllaç té el seu propi token aleatori (mai el token principal), és de
# només lectura, apunta a UNA carpeta i caduca. Es desa en un fitxer perquè
# sobrevisqui a un reinici del servidor.
SHARES_FILE = os.environ.get("FOTOS_SHARES", os.path.join(os.path.dirname(TOKEN_FILE), "fotos-sala-comparteix.json"))
SHARES = {}
SHARES_LOCK = threading.Lock()
SHARE_MAX_HOURS = 24 * 30

# ---- galeries privades amb contrasenya ----
GAL_FILE = os.environ.get("FOTOS_GALERIES", os.path.join(os.path.dirname(TOKEN_FILE), "fotos-sala-galeries.json"))
GAL_KEY_FILE = os.environ.get("FOTOS_GALERIES_KEY", os.path.join(os.path.dirname(TOKEN_FILE), "fotos-sala-galeries.key"))
GALS = {}
GALS_LOCK = threading.Lock()
GAL_COOKIE = "sala_gal"
GAL_HOURS = 12
GAL_PREVIEW_DIR = os.path.join(tempfile.gettempdir(), "sala-galeries-vista")
GAL_LIMIT = None

# ---- botiga: catàleg de peces a la venda ----
SHOP_FILE = os.environ.get("FOTOS_BOTIGA", os.path.join(os.path.dirname(TOKEN_FILE), "fotos-sala-botiga.json"))
SHOP = {}
SHOP_LOCK = threading.Lock()
SHOP_PREVIEW_DIR = os.path.join(tempfile.gettempdir(), "sala-botiga-vista")
# lots: un conjunt de peces (una carpeta, un event) amb el seu propi preu
LOTS = {}

CLAU_HTML = """<!doctype html><html lang="ca"><meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1"><title>Clau de Stripe</title><style>
body{margin:0;background:#0b0c10;color:#f2f3f5;font:16px/1.5 -apple-system,BlinkMacSystemFont,"Segoe UI",Roboto,sans-serif}
main{max-width:560px;margin:0 auto;padding:40px 20px}h1{font-size:22px;margin:0 0 8px}
p{color:#9aa0a6;font-size:14px}label{display:block;font-size:13px;color:#9aa0a6;margin:18px 0 6px}
input{width:100%;box-sizing:border-box;padding:12px;border-radius:12px;border:1px solid #2a2e37;background:#14161b;color:#fff;font:inherit}
button{margin-top:16px;padding:12px 20px;border-radius:12px;border:0;background:#fff;color:#0a0a0a;font-weight:600;font:inherit;cursor:pointer}
#st{font-size:14px;margin-top:16px;color:#9aa0a6}.ok{color:#7ee787}
</style><main><h1>Clau secreta de Stripe</h1>
<p>Aquesta pàgina desa la clau al servidor de casa (fitxer privat, només el pot llegir el servidor) i crea el webhook de pagaments.</p>
<p>Pagament activat: <b>__PAGAMENT__</b> · Webhook: <b>__WH__</b></p>
<label>Clau secreta (sk_live_… o sk_test_…)</label>
<input id="clau" type="password" autocomplete="off" spellcheck="false" placeholder="sk_live_…">
<button id="desa">Desa la clau</button><div id="st"></div></main><script>
const T=__TOK__, ST=document.getElementById("st");
document.getElementById("desa").onclick=async()=>{ST.textContent="Desant…";ST.className="";
const r=await fetch("/clau/"+T,{method:"POST",headers:{"Content-Type":"application/json"},
body:JSON.stringify({clau:document.getElementById("clau").value})});
const j=await r.json().catch(()=>({}));
if(!r.ok){ST.textContent=j.error||"No s'ha pogut desar";return}
ST.className="ok";ST.textContent="Fet. Pagament: "+(j.pagament?"activat":"encara no")+" · webhook: "+(j.webhook||"?")+(j.detall?" ("+j.detall+")":"");
document.getElementById("clau").value=""};
</script></html>"""

GMAIL_HTML = """<!doctype html><html lang="ca"><meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1"><title>Correu de la botiga</title><style>
body{margin:0;background:#0b0c10;color:#f2f3f5;font:16px/1.5 -apple-system,BlinkMacSystemFont,"Segoe UI",Roboto,sans-serif}
main{max-width:560px;margin:0 auto;padding:40px 20px}h1{font-size:22px;margin:0 0 8px}
p{color:#9aa0a6;font-size:14px}label{display:block;font-size:13px;color:#9aa0a6;margin:18px 0 6px}
input{width:100%;box-sizing:border-box;padding:12px;border-radius:12px;border:1px solid #2a2e37;background:#14161b;color:#fff;font:inherit;letter-spacing:.12em}
button{margin-top:16px;padding:12px 20px;border-radius:12px;border:0;background:#fff;color:#0a0a0a;font-weight:600;font:inherit;cursor:pointer}
#st{font-size:14px;margin-top:16px;color:#9aa0a6}.ok{color:#7ee787}
</style><main><h1>Correu de la botiga</h1>
<p>Els correus de compra surten des de <b>__ADRECA__</b>. Per enviar-los cal una <b>contrasenya d'aplicació</b> de Google (no la del compte): a myaccount.google.com/apppasswords en crees una que es digui "botiga" i copies les 16 lletres que surten.</p>
<p>Via de correu ara mateix: <b>__VIA__</b></p>
<label>Contrasenya d'aplicació (16 lletres)</label>
<input id="clau" autocomplete="off" spellcheck="false" placeholder="abcd efgh ijkl mnop">
<button id="desa">Desa</button><div id="st"></div></main><script>
const T=__TOK__, ST=document.getElementById("st");
document.getElementById("desa").onclick=async()=>{ST.textContent="Desant…";ST.className="";
const r=await fetch("/gmail/"+T,{method:"POST",headers:{"Content-Type":"application/json"},
body:JSON.stringify({clau:document.getElementById("clau").value})});
const j=await r.json().catch(()=>({}));
if(!r.ok){ST.textContent=j.error||"No s'ha pogut desar";return}
ST.className="ok";ST.textContent="Desada. Via de correu: "+(j.correu_via||"?");
document.getElementById("clau").value=""};
</script></html>"""


ADMIN_BOTIGA = '<!doctype html><html lang="ca"><meta charset="utf-8">\n<meta name="viewport" content="width=device-width,initial-scale=1">\n<title>Botiga</title><style>\nbody{margin:0;background:#0b0c10;color:#f2f3f5;font:16px/1.5 -apple-system,BlinkMacSystemFont,"Segoe UI",Roboto,sans-serif}\nmain{max-width:860px;margin:0 auto;padding:32px 20px 60px}\nh1{font-size:24px;margin:0 0 6px}h2{font-size:15px;letter-spacing:.12em;text-transform:uppercase;color:#9aa0a6;margin:34px 0 10px}\np.intro{color:#9aa0a6;font-size:14px;margin:0 0 8px}\nlabel{display:block;font-size:13px;color:#9aa0a6;margin:10px 0 4px}\ninput,select{width:100%;box-sizing:border-box;padding:11px 12px;border-radius:12px;border:1px solid #2a2e37;background:#14161b;color:#fff;font:inherit}\n.row{display:flex;gap:12px;flex-wrap:wrap}.row>div{flex:1 1 180px}\nbutton{margin-top:14px;padding:11px 18px;border-radius:12px;border:0;background:#fff;color:#0a0a0a;font-weight:600;font:inherit;cursor:pointer}\nbutton.g{background:transparent;color:#fff;border:1px solid #2a2e37;font-weight:500;margin:0}\nbutton.s{background:#1f6feb;color:#fff;border:0}\nbutton.perill{color:#ff8a8a;border-color:#5a2323;margin-left:10px;font-size:12px;padding:5px 10px}\nul{list-style:none;padding:0;margin:0}li{border-top:1px solid #1d2027;padding:12px 0;display:flex;gap:10px;align-items:center;flex-wrap:wrap}\n.u{flex:1 1 200px;color:#8ab4f8;text-decoration:none;word-break:break-all;font-size:14px}\n.m{color:#9aa0a6;font-size:13px}\nli input.et{flex:1 1 200px;width:auto;padding:7px 10px;font-size:14px}\nli input.ep{flex:0 0 90px;width:90px;padding:7px 10px;font-size:14px}\nli button{padding:7px 12px;font-size:14px;margin:0}\n#msg{color:#9aa0a6;font-size:14px;min-height:20px;margin-top:10px}\n.box{border:1px solid #1d2027;border-radius:16px;padding:18px;margin-top:14px;background:#0e1015}\n</style><main>\n<h1>Botiga</h1>\n<p class="intro">Importa una carpeta sencera de cop, o afegeix peces d\'una en una.</p>\n\n<h2>Importa una carpeta</h2>\n<div class="box">\n<label>Carpeta</label><select id="idir">__OPTS__</select>\n<div class="row">\n<div><label>Preu per foto (EUR)</label><input id="ipreu" type="number" min="1" step="1" placeholder="15"></div>\n<div><label>Preu del lot sencer (EUR, opcional)</label><input id="ilot" type="number" min="1" step="1" placeholder="90"></div>\n</div>\n<div class="row">\n<div><label>Títol del lot (opcional)</label><input id="ititol" placeholder="Futsal, final de copa"></div>\n<div><label>Nota (opcional)</label><input id="inota" placeholder="Lliurament en 24 h"></div>\n</div>\n<button id="importa">Importa totes les fotos de la carpeta</button>\n<div id="imsg" class="m"></div>\n</div>\n\n<h2>Afegeix una peça</h2>\n<label>Títol de la peça</label><input id="titol" placeholder="Futsal, final de copa">\n<label>Carpeta</label><select id="dir">__OPTS__</select>\n<label>Fitxer</label><select id="fitxer"><option value="">(tria una carpeta)</option></select>\n<label>Preu (euros)</label><input id="preu" type="number" min="1" step="1" placeholder="25">\n<label>Nota (opcional)</label><input id="nota" placeholder="Original 6000x4000, lliurament en 24 h">\n<button id="fer">Afegeix a la botiga</button><div id="msg"></div>\n\n<h2>Lots</h2><ul id="llista-lots">__LOTS__</ul>\n\n<h2>Peces <button class="g perill" id="buida" type="button">Buida la botiga</button></h2><ul id="llista">__PECES__</ul>\n</main><script>\nconst T=__TOK__;\nconst M=document.getElementById("msg"), IM=document.getElementById("imsg");\nconst dirs=document.getElementById("dir"),fit=document.getElementById("fitxer");\nconst idir=document.getElementById("idir");\nasync function carrega(){fit.innerHTML="<option>Cargant…</option>";\nconst r=await fetch("/baixa/"+T+"?dir="+encodeURIComponent(dirs.value));\nif(!r.ok){fit.innerHTML="<option>No puc llegir la carpeta</option>";return}\nconst j=await r.json();fit.innerHTML="";\n(j.files||[]).forEach(f=>{const o=document.createElement("option");o.value=f.name;o.textContent=f.name;fit.appendChild(o)})}\ndirs.onchange=carrega;if(dirs.value)carrega();\nif(idir&&dirs.value)idir.value=dirs.value;\n\ndocument.getElementById("fer").onclick=async()=>{M.textContent="Desant…";\nconst b={titol:document.getElementById("titol").value,dir:dirs.value,fitxer:fit.value,\npreu:Number(document.getElementById("preu").value),nota:document.getElementById("nota").value};\nconst r=await fetch("/botiga/"+T,{method:"POST",headers:{"Content-Type":"application/json"},body:JSON.stringify(b)});\nconst j=await r.json();if(!r.ok){M.textContent=j.error||"No s\'ha pogut desar";return}\nM.textContent="Afegida.";setTimeout(()=>location.reload(),900)};\n\ndocument.getElementById("importa").onclick=async()=>{\nconst b={dir:idir.value,preu:Number(document.getElementById("ipreu").value),\npreu_lot:Number(document.getElementById("ilot").value||0),\ntitol_lot:document.getElementById("ititol").value,\nnota:document.getElementById("inota").value};\nif(!(b.preu>0)){IM.textContent="Posa-hi un preu per foto.";return}\nIM.textContent="Important… pot trigar una mica.";\nconst r=await fetch("/botiga/"+T+"/importa",{method:"POST",headers:{"Content-Type":"application/json"},body:JSON.stringify(b)});\nconst j=await r.json();if(!r.ok){IM.textContent=j.error||"No s\'ha pogut importar";return}\nIM.textContent="Fet: "+j.creades+" fotos afegides"+(j.repetides?" ("+j.repetides+" ja hi eren)":"")+(j.lot?" · lot "+j.lot:"");\nsetTimeout(()=>location.reload(),1200)};\n\ndocument.getElementById("buida").onclick=async()=>{\nif(!confirm("Segur que vols buidar la botiga?\\n\\nS\'esborraran TOTES les peces i els lots. Les fotos originals no es toquen: només desapareixen de la venda."))return;\nconst bb=document.getElementById("buida"); bb.textContent="Buidant…"; bb.disabled=true;\nconst r=await fetch("/botiga/"+T+"/buida",{method:"POST",headers:{"Content-Type":"application/json"},body:JSON.stringify({confirma:true})});\nconst j=await r.json().catch(()=>({}));\nif(!r.ok){bb.textContent="Buida la botiga";bb.disabled=false;alert(j.error||"No s\'ha pogut buidar");return}\nlocation.reload()};\ndocument.querySelectorAll("button[data-del]").forEach(b=>{b.onclick=async()=>{\nawait fetch("/botiga/"+T+"/"+encodeURIComponent(b.dataset.del),{method:"DELETE"});location.reload()}});\ndocument.querySelectorAll("button[data-dellot]").forEach(b=>{b.onclick=async()=>{\nawait fetch("/botiga/"+T+"/lot/"+encodeURIComponent(b.dataset.dellot),{method:"DELETE"});location.reload()}});\ndocument.querySelectorAll("button[data-retitula]").forEach(b=>{b.onclick=async()=>{\nb.textContent="Fent…";\nconst r=await fetch("/botiga/"+T+"/lot/"+encodeURIComponent(b.dataset.retitula)+"/retitula",{method:"POST",headers:{"Content-Type":"application/json"},body:"{}"});\nb.textContent=r.ok?"Fet":"No";if(r.ok)setTimeout(()=>location.reload(),800)}});\ndocument.querySelectorAll("button.s").forEach(b=>{b.onclick=async()=>{\nconst sku=b.dataset.sku;\nconst t=document.querySelector(\'input.et[data-sku="\'+CSS.escape(sku)+\'"]\').value;\nconst p=document.querySelector(\'input.ep[data-sku="\'+CSS.escape(sku)+\'"]\').value;\nconst r=await fetch("/botiga/"+T+"/"+encodeURIComponent(sku),{method:"POST",headers:{"Content-Type":"application/json"},body:JSON.stringify({titol:t,preu:Number(p)})});\nif(r.ok){b.textContent="Fet";setTimeout(()=>{b.textContent="Desa"},1200)}else{b.textContent="No"}}});\n</script></html>\n'

# ---- cobrament amb Stripe i entrega de l'original ----
STRIPE_KEY_FILE = os.environ.get("FOTOS_STRIPE_KEY", os.path.join(os.path.dirname(TOKEN_FILE), "fotos-sala-stripe.key"))
STRIPE_WH_FILE = os.environ.get("FOTOS_STRIPE_WEBHOOK", os.path.join(os.path.dirname(TOKEN_FILE), "fotos-sala-stripe-webhook.key"))
SHOP_SITE = os.environ.get("FOTOS_BOTIGA_WEB", "https://ruchyfoto.github.io")
PURCHASES_FILE = os.environ.get("FOTOS_COMPRES", os.path.join(os.path.dirname(TOKEN_FILE), "fotos-sala-compres.json"))
PURCHASES = {}
PURCHASES_LOCK = threading.Lock()
# ---- correu d'entrega (Resend) ----
MAIL_KEY_FILE = os.environ.get("FOTOS_RESEND_KEY", os.path.join(os.path.dirname(TOKEN_FILE), "fotos-sala-resend.key"))
MAIL_FROM = os.environ.get("FOTOS_MAIL_FROM", "Ruchy Foto <onboarding@resend.dev>")
# ---- correu pel Gmail de Roger (contrasenya d'aplicació) ----
GMAIL_KEY_FILE = os.environ.get("FOTOS_GMAIL_KEY", os.path.join(os.path.dirname(TOKEN_FILE), "fotos-sala-gmail.key"))
GMAIL_ADDR = os.environ.get("FOTOS_GMAIL_ADDR", "garciaroger.ro@gmail.com")
GMAIL_NAME = os.environ.get("FOTOS_GMAIL_NAME", "Ruchy Foto")
ENTREGA_DAYS = 7
ENTREGA_MAX = 5


def read_secret_file(path):
    try:
        with open(path, encoding="utf-8") as f:
            v = f.read().strip()
        return v or ""
    except Exception:
        return ""


def purchases_load():
    try:
        with open(PURCHASES_FILE, encoding="utf-8") as f:
            d = json.load(f)
        return d if isinstance(d, dict) else {}
    except Exception:
        return {}


def purchases_save():
    try:
        tmp = PURCHASES_FILE + ".tmp"
        with open(tmp, "w", encoding="utf-8") as f:
            json.dump(PURCHASES, f, ensure_ascii=False, indent=1)
        os.replace(tmp, PURCHASES_FILE)
    except Exception as e:
        log("compres: no he pogut desar (%s)" % e)


def stripe_api(path, params=None, method="POST"):
    """Crida a l'API de Stripe amb la clau secreta del servidor."""
    key = read_secret_file(STRIPE_KEY_FILE)
    if not key:
        return None, "falta la clau de Stripe al servidor"
    data = None
    url = "https://api.stripe.com/v1" + path
    headers = {"Authorization": "Bearer " + key}
    if params is not None:
        data = urllib.parse.urlencode(params, doseq=True).encode()
        headers["Content-Type"] = "application/x-www-form-urlencoded"
    elif method == "GET":
        pass
    req = urllib.request.Request(url, data=data, headers=headers, method=method)
    try:
        with urllib.request.urlopen(req, timeout=25) as r:
            return json.loads(r.read().decode()), ""
    except urllib.error.HTTPError as e:
        try:
            body = json.loads(e.read().decode())
            msg = (body.get("error") or {}).get("message") or str(body)
        except Exception:
            msg = "HTTP %s" % e.code
        return None, msg
    except Exception as e:
        return None, str(e)


def stripe_sig_ok(payload, header):
    secret = read_secret_file(STRIPE_WH_FILE)
    if not secret or not header:
        return False
    parts = dict()
    for kv in str(header).split(","):
        k, _, v = kv.partition("=")
        if k == "t":
            parts["t"] = v
        elif k == "v1":
            parts.setdefault("v1", []).append(v)
    try:
        t = int(parts.get("t", "0"))
    except Exception:
        return False
    if abs(time.time() - t) > 300:
        return False
    signed = ("%d." % t).encode() + payload
    want = hmac.new(secret.encode(), signed, hashlib.sha256).hexdigest()
    return any(hmac.compare_digest(want, v) for v in (parts.get("v1") or []))


def resend_enviar(to, subject, html, text=""):
    """Envia un correu amb Resend. Torna (ok, error)."""
    key = read_secret_file(MAIL_KEY_FILE)
    if not key:
        return False, "falta la clau de Resend al servidor"
    if not to:
        return False, "sense destinatari"
    cos = {"from": MAIL_FROM, "to": [to], "subject": subject, "html": html}
    if text:
        cos["text"] = text
    body = json.dumps(cos).encode()
    req = urllib.request.Request("https://api.resend.com/emails", data=body,
                                 headers={"Authorization": "Bearer " + key,
                                          "Content-Type": "application/json"}, method="POST")
    try:
        with urllib.request.urlopen(req, timeout=25) as r:
            return True, ""
    except urllib.error.HTTPError as e:
        try:
            msg = json.loads(e.read().decode()).get("message") or ("HTTP %s" % e.code)
        except Exception:
            msg = "HTTP %s" % e.code
        return False, msg
    except Exception as e:
        return False, str(e)


def gmail_enviar(to, subject, html, text=""):
    """Envia el correu pel Gmail de Roger amb la contrasenya d'aplicació."""
    pw = read_secret_file(GMAIL_KEY_FILE).replace(" ", "").strip()
    if not pw:
        return False, "falta la contrasenya d'aplicació del Gmail"
    if not to:
        return False, "sense destinatari"
    try:
        msg = EmailMessage()
        msg["From"] = "%s <%s>" % (GMAIL_NAME, GMAIL_ADDR)
        msg["To"] = to
        msg["Subject"] = subject
        msg.set_content(text or re.sub(r"<[^>]+>", " ", html))
        msg.add_alternative(html, subtype="html")
        with smtplib.SMTP_SSL("smtp.gmail.com", 465, timeout=25) as sm:
            sm.login(GMAIL_ADDR, pw)
            sm.send_message(msg)
        return True, ""
    except Exception as e:
        return False, str(e)


def correu_via():
    if read_secret_file(GMAIL_KEY_FILE):
        return "gmail"
    if read_secret_file(MAIL_KEY_FILE):
        return "resend"
    return ""


def enviar_correu(to, subject, html, text=""):
    """Envia per Gmail si hi ha contrasenya d'aplicació; si no, per Resend."""
    via = correu_via()
    if via == "gmail":
        ok, err = gmail_enviar(to, subject, html, text)
        if ok:
            return True, "", "gmail"
        ok2, err2 = resend_enviar(to, subject, html, text)
        if ok2:
            return True, "", "resend"
        return False, "gmail: %s · resend: %s" % (err, err2), via
    if via == "resend":
        ok, err = resend_enviar(to, subject, html, text)
        return ok, err, "resend"
    return False, "no hi ha cap via de correu configurada", ""


def shop_load():
    """Torna les peces i deixa els lots a LOTS (accepta el format vell, pla)."""
    global LOTS
    d = {}
    try:
        with open(SHOP_FILE, encoding="utf-8") as f:
            d = json.load(f)
    except Exception:
        d = {}
    if not isinstance(d, dict):
        d = {}
    peces = d.get("peces") if isinstance(d.get("peces"), dict) else d
    lots = d.get("lots") if isinstance(d.get("lots"), dict) else {}
    LOTS = dict(lots)
    return dict(peces)


def shop_save():
    try:
        tmp = SHOP_FILE + ".tmp"
        with open(tmp, "w", encoding="utf-8") as f:
            json.dump({"peces": SHOP, "lots": LOTS}, f, ensure_ascii=False, indent=1)
        os.replace(tmp, SHOP_FILE)
    except Exception as e:
        log("botiga: no he pogut desar (%s)" % e)


def shop_preview(src, max_px=1000, quality=60):
    try:
        os.makedirs(SHOP_PREVIEW_DIR, exist_ok=True)
        st = os.stat(src)
        key = "%s-%d-%d-%d.jpg" % (hashlib.sha1(src.encode()).hexdigest()[:16], st.st_size, int(st.st_mtime), max_px)
        out = os.path.join(SHOP_PREVIEW_DIR, key)
        if os.path.exists(out) and os.path.getsize(out) > 0:
            return out
        intents = [
            ["sips", "-Z", str(max_px), "-s", "format", "jpeg", "-s", "formatOptions", str(quality), src, "--out", out],
            ["magick", src, "-auto-orient", "-resize", "%dx%d>" % (max_px, max_px), "-quality", str(quality), out],
            ["convert", src, "-auto-orient", "-resize", "%dx%d>" % (max_px, max_px), "-quality", str(quality), out],
        ]
        for cmd in intents:
            try:
                subprocess.run(cmd, capture_output=True, timeout=60)
            except Exception:
                continue
            if os.path.exists(out) and os.path.getsize(out) > 0:
                return out
    except Exception as e:
        log("botiga: vista fallida %s" % e)
    return None
GAL_SECRET = b""


def gal_secret():
    global GAL_SECRET
    if GAL_SECRET:
        return GAL_SECRET
    try:
        with open(GAL_KEY_FILE, "rb") as f:
            k = f.read()
        if len(k) >= 16:
            GAL_SECRET = k
            return k
    except Exception:
        pass
    k = secrets.token_bytes(32)
    try:
        with open(GAL_KEY_FILE, "wb") as f:
            f.write(k)
        os.chmod(GAL_KEY_FILE, 0o600)
    except Exception:
        pass
    GAL_SECRET = k
    return k


def gal_load():
    try:
        with open(GAL_FILE, encoding="utf-8") as f:
            d = json.load(f)
        return d if isinstance(d, dict) else {}
    except Exception:
        return {}


def gal_save():
    try:
        tmp = GAL_FILE + ".tmp"
        with open(tmp, "w", encoding="utf-8") as f:
            json.dump(GALS, f, ensure_ascii=False, indent=1)
        os.replace(tmp, GAL_FILE)
    except Exception as e:
        log("galeries: no he pogut desar (%s)" % e)


GAL_PBKDF2_ITER = 200000


def gal_hash(pw, salt_hex=None, alg=None):
    """Hash de contrasenya. scrypt si el Python del sistema el té; si no,
    PBKDF2-SHA256, que hi és sempre (el Python de macOS sovint no porta scrypt)."""
    salt = bytes.fromhex(salt_hex) if salt_hex else secrets.token_bytes(16)
    pw = str(pw).encode()
    if alg != "pbkdf2":
        try:
            dk = hashlib.scrypt(pw, salt=salt, n=16384, r=8, p=1, dklen=32)
            return salt.hex(), dk.hex(), "scrypt"
        except Exception:
            pass
    dk = hashlib.pbkdf2_hmac("sha256", pw, salt, GAL_PBKDF2_ITER, dklen=32)
    return salt.hex(), dk.hex(), "pbkdf2"


def gal_check(rec, pw):
    try:
        salt = bytes.fromhex(rec.get("salt", ""))
        want = bytes.fromhex(rec.get("hash", ""))
        pw = str(pw).encode()
        if rec.get("alg") == "pbkdf2":
            dk = hashlib.pbkdf2_hmac("sha256", pw, salt, GAL_PBKDF2_ITER, dklen=32)
        else:
            dk = hashlib.scrypt(pw, salt=salt, n=16384, r=8, p=1, dklen=32)
        return hmac.compare_digest(dk, want)
    except Exception:
        return False


def gal_sign(slug, exp):
    msg = "%s|%d" % (slug, exp)
    mac = hmac.new(gal_secret(), msg.encode(), hashlib.sha256).hexdigest()[:32]
    return msg + "|" + mac


def gal_verify(val):
    parts = str(val or "").split("|")
    if len(parts) != 3:
        return None
    slug, exp, mac = parts
    want = hmac.new(gal_secret(), ("%s|%s" % (slug, exp)).encode(), hashlib.sha256).hexdigest()[:32]
    if not hmac.compare_digest(mac, want):
        return None
    try:
        if int(exp) < time.time():
            return None
    except Exception:
        return None
    return slug


def gal_preview(src):
    """Vista reduïda d'una imatge, amb memòria cau. None si no se'n pot fer."""
    try:
        os.makedirs(GAL_PREVIEW_DIR, exist_ok=True)
        st = os.stat(src)
        key = "%s-%d-%d.jpg" % (hashlib.sha1(src.encode()).hexdigest()[:16], st.st_size, int(st.st_mtime))
        out = os.path.join(GAL_PREVIEW_DIR, key)
        if os.path.exists(out) and os.path.getsize(out) > 0:
            return out
        intents = [
            ["sips", "-Z", "1600", "-s", "format", "jpeg", "-s", "formatOptions", "72", src, "--out", out],
            ["magick", src, "-auto-orient", "-resize", "1600x1600>", "-quality", "72", out],
            ["convert", src, "-auto-orient", "-resize", "1600x1600>", "-quality", "72", out],
        ]
        for cmd in intents:
            try:
                subprocess.run(cmd, capture_output=True, timeout=60)
            except Exception:
                continue
            if os.path.exists(out) and os.path.getsize(out) > 0:
                return out
        log("galeries: no he pogut fer la vista de %s" % src)
    except Exception as e:
        log("galeries: vista fallida %s" % e)
    return None


def shares_load():
    try:
        with open(SHARES_FILE, encoding="utf-8") as f:
            d = json.load(f)
        return d if isinstance(d, dict) else {}
    except Exception:
        return {}


def shares_save():
    try:
        tmp = SHARES_FILE + ".tmp"
        with open(tmp, "w", encoding="utf-8") as f:
            json.dump(SHARES, f, ensure_ascii=False, indent=1)
        os.replace(tmp, SHARES_FILE)
    except Exception as e:
        log("comparteix: no he pogut desar %s (%s)" % (SHARES_FILE, e))


def human_size(n):
    try:
        n = float(n)
    except Exception:
        return ""
    for u in ("B", "KB", "MB", "GB", "TB"):
        if n < 1024 or u == "TB":
            return ("%.0f %s" % (n, u)) if u == "B" else ("%.1f %s" % (n, u))
        n /= 1024.0
    return ""
MAX_PHOTO = 25 * 1024 * 1024          # 25 MB per foto (pujada d'un sol cop)
MAX_VIDEO = 2048 * 1024 * 1024        # 2 GB per vídeo (pujada d'un sol cop)
MAX_FILE = 8 * 1024 * 1024 * 1024     # 8 GB per fitxer en pujada a trossos
CHUNK = 1024 * 1024
CHUNK_UP = 4 * 1024 * 1024            # mida de tros que fa servir la pàgina
PART_DIR_NAME = ".pujades"            # temporals de les pujades a trossos

SALA_SERVER_VERSION = "2.11.12"

# Carpetes on es pot pujar, amb el nom que surt al desplegable de la pàgina.
# Es llisten totes i cada pujada comprova que la triada hi és: així cap camí
# no pot sortir de ROOT encara que algú escrigui ?dir=../../etc.
UPLOAD_CHOICES = [
    (DEST_PHOTOS, "Fotos de la família (pantalla de la sala)"),
    (DEST_REVIEW, "Fotos per revisar"),
    (DEST_VIDEO, "Vídeos per editar"),
    ("Divermax", "Divermax"),
    ("Divermax/CAMARA", "Divermax · càmera"),
    ("Divermax/DRON", "Divermax · dron"),
]
UPLOAD_DIRS = set(k for k, _ in UPLOAD_CHOICES)

# RAW de càmera: es desen tal com arriben, sense convertir.
RAW_EXT = ("arw", "cr2", "cr3", "nef", "dng", "raf", "orf", "rw2", "srw", "pef")

# D'on es baixa la versió nova quan algú prem "actualitza" a la pàgina.
# És una adreça fixa: res del que arribi per la xarxa no pot triar-ne una altra.
RAW_BASE = os.environ.get("FOTOS_RAW", "https://raw.githubusercontent.com/ruchyfoto/sala/main")
COMMITS_API = "https://api.github.com/repos/ruchyfoto/sala/commits?path=fotos-sala.py&per_page=1"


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


ACTIVE = 0
ACTIVE_LOCK = threading.Lock()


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
  .lbl{display:block;color:rgba(255,255,255,.5);font-size:13px;margin:0 0 8px}
  select{width:100%;background:rgba(255,255,255,.08);color:#fff;border:1px solid rgba(255,255,255,.16);
    border-radius:14px;padding:14px 16px;font-size:16px;margin:0 0 18px;
    -webkit-appearance:none;appearance:none}
  .to{font-size:12px;color:rgba(255,255,255,.38);margin-top:7px}
  .ask{margin-top:18px;background:rgba(255,255,255,.06);border:1px solid rgba(255,255,255,.14);
    border-radius:16px;padding:16px}
  .askq{margin:0 0 12px;font-size:17px;font-weight:600}
  .asklist{display:grid;gap:8px}
  .fbtn{width:100%;text-align:left;background:rgba(255,255,255,.1);color:#fff;border:0;
    border-radius:12px;padding:14px 16px;font-size:16px;font-family:inherit;cursor:pointer}
  .fbtn:active{transform:scale(.99)}
  .askno{width:100%;margin-top:10px;background:none;border:0;color:rgba(255,255,255,.45);
    font-size:14px;font-family:inherit;padding:8px;cursor:pointer}
  .upd{margin-top:26px;display:flex;align-items:center;gap:10px;flex-wrap:wrap}
  .upd button{background:none;border:1px solid rgba(255,255,255,.18);color:rgba(255,255,255,.55);
    border-radius:10px;padding:8px 12px;font-size:13px;font-family:inherit;cursor:pointer}
  .upd button:disabled{opacity:.5}
  .upd span{font-size:12px;color:rgba(255,255,255,.45)}
  .cx{background:none;border:0;color:rgba(255,255,255,.4);font-size:15px;line-height:1;
    padding:6px 8px;cursor:pointer;font-family:inherit}
  .cx:active{color:#fff}
  .stopall{width:100%;margin-top:12px;background:rgba(248,113,113,.12);border:1px solid rgba(248,113,113,.35);
    color:#fca5a5;border-radius:12px;padding:12px;font-size:15px;font-family:inherit;cursor:pointer}
  li.skip .st{color:#fbbf24}
  li.skip .bar i{background:#fbbf24;width:100%}
"""

JS_COMMON = """
  var sel = document.getElementById('dir');
  var list = document.getElementById('list');
  var done = document.getElementById('done');
  var input = document.getElementById('file');
  var drop = document.getElementById('drop');
  var ask = document.getElementById('ask');
  var askList = document.getElementById('asklist');
  var askNo = document.getElementById('askno');
  var total = 0, finished = 0, okCount = 0, skipCount = 0;
  var CHUNK = 2 * 1024 * 1024;
  var MAXPAR = 2;
  var queue = [], running = 0, batch = [], jobSeq = 0, runningJobs = {};
  var stopall = document.getElementById('stopall');

  function human(b) {
    if (b >= 1073741824) return (b / 1073741824).toFixed(1) + ' GB';
    return Math.max(1, Math.round(b / 1048576)) + ' MB';
  }

  function row(name, dest, job) {
    var li = document.createElement('li');
    li.innerHTML = '<div class="row"><span class="nm"></span><span class="st">esperant</span>' +
                   '<button class="cx" type="button" title="Cancel·la">✕</button></div>' +
                   '<div class="bar"><i></i></div><div class="to"></div>';
    li.querySelector('.nm').textContent = name;
    li.querySelector('.to').textContent = dest;
    li.querySelector('.cx').addEventListener('click', function () { cancelJob(job); });
    list.appendChild(li);
    return li;
  }

  function updateStopall() {
    if (stopall) stopall.hidden = !(running > 0 || queue.length);
  }

  function dropPart(job) {
    try {
      var x = new XMLHttpRequest();
      x.open('DELETE', '/puja/' + encodeURIComponent(token()) +
             '?upload=' + encodeURIComponent(uploadId(job.f)), true);
      x.timeout = 15000;
      x.send();
    } catch (e) {}
  }

  function cancelJob(job) {
    if (!job || job.done) return;
    job.done = true;
    job.cancelled = true;
    if (job.xhr) { try { job.xhr.abort(); } catch (e) {} job.xhr = null; }
    if (job.running) {
      job.running = false;
      running--;
    } else {
      var i = queue.indexOf(job);
      if (i >= 0) queue.splice(i, 1);
    }
    dropPart(job);
    if (job.li) {
      job.li.classList.add('err');
      job.li.querySelector('.st').textContent = 'cancel·lat';
    }
    bump();
    updateStopall();
    pump();
  }

  function cancelAll() {
    queue.slice().forEach(cancelJob);
    Object.keys(runningJobs).forEach(function (k) { cancelJob(runningJobs[k]); });
    queue = [];
    updateStopall();
  }

  function token() {
    var p = location.pathname.split('/').filter(Boolean);
    return p[1] || '';
  }

  // El nom de la pujada surt del propi fitxer: aixi, si el tornes a triar,
  // el servidor reconeix el tros que ja tenia i continua on era.
  function uploadId(f) {
    var s = f.name + '|' + f.size + '|' + (f.lastModified || 0);
    var h = 0;
    for (var i = 0; i < s.length; i++) { h = ((h << 5) - h + s.charCodeAt(i)) | 0; }
    return 'f' + Math.abs(h).toString(36) + '-' + f.size.toString(36);
  }

  function bump() {
    finished++;
    if (finished >= total && !queue.length && !running) {
      if (okCount > 0 || skipCount > 0) done.hidden = false;
      input.value = '';
    }
  }

  function pump() {
    while (running < MAXPAR && queue.length) {
      running++;
      check(queue.shift());
    }
  }

  // Abans de pujar res, mirem si aquell fitxer ja hi es a la carpeta triada.
  function check(job) {
    if (job.done) return;
    job.running = true;
    runningJobs[job.id] = job;
    var url = '/existeix/' + encodeURIComponent(token()) +
              '?dir=' + encodeURIComponent(job.dir) +
              '&name=' + encodeURIComponent(job.f.name) +
              '&size=' + job.f.size;
    var xhr = new XMLHttpRequest();
    xhr.open('GET', url, true);
    xhr.timeout = 20000;
    xhr.onload = function () {
      var j = {};
      try { j = JSON.parse(xhr.responseText) || {}; } catch (e) {}
      if (job.done) return;
      if (xhr.status === 200 && j.exists) {
        job.done = true;
        job.running = false;
        delete runningJobs[job.id];
        job.li.classList.add('skip');
        job.li.querySelector('.st').textContent = 'ja hi és';
        job.li.querySelector('.to').textContent = job.label + ' · ja hi havia un fitxer amb aquest nom';
        skipCount++;
        running--;
        bump();
        updateStopall();
        pump();
        return;
      }
      send(job);
    };
    xhr.onerror = xhr.ontimeout = function () { if (!job.done) send(job); };
    xhr.send();
  }

  function send(job) {
    var f = job.f, li = job.li;
    var bar = li.querySelector('.bar i');
    var st = li.querySelector('.st');
    var id = uploadId(f);
    var offset = 0, tries = 0;

    function end(good, msg) {
      if (job.done) return;
      job.done = true;
      job.running = false;
      delete runningJobs[job.id];
      running--;
      if (good) {
        okCount++;
        bar.style.width = '100%';
        st.textContent = 'feta';
      } else {
        li.classList.add('err');
        st.textContent = msg || 'error';
      }
      bump();
      updateStopall();
      pump();
    }

    function retry(msg) {
      if (job.done) return;
      tries++;
      if (tries > 6) { end(false, msg || 'sense connexió'); return; }
      var wait = Math.min(30000, 1500 * Math.pow(2, tries - 1));
      st.textContent = 'reintentant (' + tries + '/6)...';
      setTimeout(step, wait);
    }

    function step() {
      if (job.done) return;
      var slice = f.slice(offset, Math.min(offset + CHUNK, f.size));
      var q = '?upload=' + encodeURIComponent(id) +
              '&offset=' + offset +
              '&size=' + f.size +
              '&dir=' + encodeURIComponent(job.dir) +
              '&name=' + encodeURIComponent(f.name);
      var xhr = new XMLHttpRequest();
      job.xhr = xhr;
      xhr.open('POST', location.pathname + q, true);
      xhr.setRequestHeader('Content-Type', 'application/octet-stream');
      xhr.timeout = 240000;
      xhr.upload.onprogress = function (e) {
        if (!e.lengthComputable) return;
        bar.style.width = Math.round(100 * (offset + e.loaded) / f.size) + '%';
        st.textContent = human(offset + e.loaded) + ' / ' + human(f.size);
      };
      xhr.onload = function () {
        if (xhr.status === 409) {
          // el servidor te mes trossos dels que pensavem: continuem des d'on es
          var r = {};
          try { r = JSON.parse(xhr.responseText) || {}; } catch (e) {}
          offset = r.offset || 0;
          return step();
        }
        if (xhr.status >= 200 && xhr.status < 300) {
          offset += slice.size;
          tries = 0;
          bar.style.width = Math.round(100 * offset / f.size) + '%';
          st.textContent = human(offset) + ' / ' + human(f.size);
          if (offset >= f.size) { end(true); return; }
          return step();
        }
        var m = '';
        try { m = (JSON.parse(xhr.responseText) || {}).error || ''; } catch (e) {}
        if (xhr.status === 413 || xhr.status === 415 || xhr.status === 400) {
          end(false, m || ('error ' + xhr.status));
          return;
        }
        retry(m);
      };
      xhr.onerror = xhr.ontimeout = function () { retry(''); };
      xhr.send(slice);
    }

    if (!f.size) { end(false, 'el fitxer és buit'); return; }
    step();
  }

  function etiqueta(path) {
    return path.split('/').join(' · ');
  }

  function showAsk() {
    askList.innerHTML = '';
    FOLDERS.forEach(function (path) {
      var b = document.createElement('button');
      b.type = 'button';
      b.className = 'fbtn';
      b.textContent = etiqueta(path);
      b.onclick = function () { startBatch(path, etiqueta(path)); };
      askList.appendChild(b);
    });
    ask.hidden = false;
  }

  // Les carpetes surten de les que hi ha de debò al disc, no d'una llista fixa.
  function loadFolders() {
    var xhr = new XMLHttpRequest();
    xhr.open('GET', '/carpetes/' + encodeURIComponent(token()) + '?ts=' + Date.now(), true);
    xhr.timeout = 20000;
    xhr.onload = function () {
      var j = {};
      try { j = JSON.parse(xhr.responseText) || {}; } catch (e) {}
      if (xhr.status !== 200 || !j.dirs || !j.dirs.length) return;
      FOLDERS = j.dirs;
      var triat = sel.value;
      sel.innerHTML = '';
      FOLDERS.forEach(function (path) {
        var o = document.createElement('option');
        o.value = path;
        o.textContent = etiqueta(path);
        if (path === triat) o.selected = true;
        sel.appendChild(o);
      });
      if (!sel.value && FOLDERS.length) sel.value = FOLDERS[0];
    };
    xhr.send();
  }

  var wake = null;
  function keepAwake() {
    if (navigator.wakeLock && navigator.wakeLock.request) {
      navigator.wakeLock.request('screen').then(function (w) {
        wake = w;
        w.addEventListener('release', function () { wake = null; });
      }).catch(function () {});
    }
  }
  document.addEventListener('visibilitychange', function () {
    if (document.visibilityState === 'visible' && (running > 0 || queue.length)) keepAwake();
  });

  function startBatch(dir, label) {
    ask.hidden = true;
    sel.value = dir;
    done.hidden = true;
    var arr = batch;
    batch = [];
    total += arr.length;
    arr.forEach(function (f) {
      var job = {id: uploadId(f) + '-' + (jobSeq++), f: f, dir: dir, label: label,
                 done: false, running: false, cancelled: false, xhr: null, li: null};
      job.li = row(f.name, label, job);
      queue.push(job);
    });
    keepAwake();
    updateStopall();
    pump();
  }

  function handle(files) {
    var arr = Array.prototype.slice.call(files || []).filter(function (f) { return ACCEPT; });
    if (!arr.length) return;
    batch = arr;
    showAsk();
  }

  askNo.addEventListener('click', function () { ask.hidden = true; batch = []; input.value = ''; });
  loadFolders();
  if (stopall) stopall.addEventListener('click', cancelAll);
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

  var upd = document.getElementById('upd');
  var updMsg = document.getElementById('updmsg');
  if (upd) upd.addEventListener('click', function () {
    if (running > 0 || queue.length) {
      updMsg.textContent = "espera que s'acabin les pujades";
      return;
    }
    upd.disabled = true;
    updMsg.textContent = 'mirant si hi ha versió nova...';
    var xhr = new XMLHttpRequest();
    xhr.open('POST', '/actualitza/' + encodeURIComponent(token()), true);
    xhr.timeout = 60000;
    xhr.onload = function () {
      var j = {};
      try { j = JSON.parse(xhr.responseText) || {}; } catch (e) {}
      if (xhr.status === 200 && j.ja_hi_es) {
        updMsg.textContent = 'ja tens la última (' + j.version + ')';
        upd.disabled = false;
        return;
      }
      if (xhr.status === 200 && j.reiniciant) {
        updMsg.textContent = 'actualitzant a la ' + j.a + '...';
        var voltes = 0;
        var t = setInterval(function () {
          voltes++;
          var q = new XMLHttpRequest();
          q.open('GET', '/info/' + encodeURIComponent(token()) + '?ts=' + Date.now(), true);
          q.onload = function () {
            var k = {};
            try { k = JSON.parse(q.responseText) || {}; } catch (e) {}
            if (k.version === j.a) {
              clearInterval(t);
              updMsg.textContent = 'fet: versió ' + k.version;
              setTimeout(function () { location.reload(); }, 900);
            }
          };
          if (voltes > 30) {
            clearInterval(t);
            updMsg.textContent = 'no ha tornat a respondre; recarrega la pàgina';
            upd.disabled = false;
          }
        }, 2000);
        return;
      }
      updMsg.textContent = (j.error || ('error ' + xhr.status));
      upd.disabled = false;
    };
    xhr.onerror = xhr.ontimeout = function () {
      updMsg.textContent = "no s'ha pogut demanar la actualització";
      upd.disabled = false;
    };
    xhr.send();
  });
"""


def page(kind):
    if kind == "video":
        title = "Vídeos i material"
        lead = ("Tria els vídeos o les fotos que vols enviar. Poden ser molt grans: "
                "fins a 8 GB per fitxer. Deixa el mòbil amb la pantalla encesa i, si pots, amb Wi-Fi.")
        pick_label = "Tria vídeos o fotos"
        done_small = "Ja els tinc. Els revisaré i els editaré."
        default_dir = DEST_VIDEO
    else:
        title = "Fotos per a la sala"
        lead = ("Tria les fotos que vols que surtin a la pantalla de casa. Pots triar-ne "
                "diverses alhora, també les HEIC de l'iPhone i els RAW de la càmera.")
        pick_label = "Tria fotos"
        done_small = "Les fotos sortiran a la pantalla en uns minuts."
        default_dir = DEST_REVIEW if os.path.exists(REVIEW_FLAG) else DEST_PHOTOS

    opts = []
    for key, label in UPLOAD_CHOICES:
        sel = " selected" if key == default_dir else ""
        opts.append('<option value="' + key + '"' + sel + '>' + label + '</option>')
    folders_js = json.dumps([[k, l] for k, l in UPLOAD_CHOICES], ensure_ascii=False)

    accept_attr = "image/*,video/*,.arw,.cr2,.cr3,.nef,.dng,.raf,.orf,.rw2"
    accept_js = ("/^(image|video)\\//.test(f.type) || "
                 "/\\.(jpe?g|png|webp|heic|heif|arw|cr2|cr3|nef|dng|raf|orf|rw2|"
                 "mp4|mov|m4v|webm)$/i.test(f.name)")
    note = ("Màxim 8 GB per fitxer. Acceptem JPG, PNG, WebP, HEIC i RAW de càmera "
            "(ARW, CR2, CR3, NEF, DNG). Les fotos HEIC les convertim nosaltres a JPEG. "
            "Si una pujada es talla, torna a triar el mateix fitxer i continua on era. "
            "Si un fitxer ja hi és a la carpeta, t'ho diu i no el duplica. "
            "Pots triar tots els fitxers que vulguis de cop: es pugen de dos en dos "
            "i no cal que estiguis pendent, però deixa la pestanya oberta fins que acabin. "
            "Cada fitxer té una ✕ per cancel·lar-lo, i hi ha un boto per cancel·lar-ho tot.")

    return ("<!doctype html>\n<html lang=\"ca\">\n<head>\n<meta charset=\"utf-8\">\n"
            "<meta name=\"viewport\" content=\"width=device-width,initial-scale=1,viewport-fit=cover\">\n"
            "<meta name=\"theme-color\" content=\"#0b0d10\">\n"
            "<title>" + title + "</title>\n<style>" + CSS + "</style>\n</head>\n<body>\n<main>\n"
            "  <h1>" + title + "</h1>\n"
            "  <p class=\"lead\">" + lead + "</p>\n\n"
            "  <label class=\"lbl\" for=\"dir\">On els vull desar</label>\n"
            "  <select id=\"dir\">" + "".join(opts) + "</select>\n\n"
            "  <label class=\"pick\">" + pick_label + "\n"
            "    <input id=\"file\" type=\"file\" accept=\"" + accept_attr + "\" multiple hidden>\n"
            "  </label>\n"
            "  <div class=\"drop\" id=\"drop\">O arrossega'ls aquí</div>\n\n"
            "  <div class=\"ask\" id=\"ask\" hidden>\n"
            "    <p class=\"askq\">On vols desar aquests fitxers?</p>\n"
            "    <div class=\"asklist\" id=\"asklist\"></div>\n"
            "    <button class=\"askno\" id=\"askno\" type=\"button\">Deixa-ho estar</button>\n"
            "  </div>\n\n"
            "  <ul id=\"list\"></ul>\n"
            "  <button class=\"stopall\" id=\"stopall\" type=\"button\" hidden>Cancel·la-ho tot</button>\n"
            "  <div class=\"done\" id=\"done\" hidden>Fet, gràcies!<small>" + done_small + "</small></div>\n"
            "  <p class=\"note\">" + note + "</p>\n"
            "  <p class=\"upd\"><button id=\"upd\" type=\"button\">Actualitza el servidor</button>"
            "<span id=\"updmsg\"></span></p>\n"
            "</main>\n<script>\nvar FOLDERS = " + folders_js + ";\n(function () {\n"
            + JS_COMMON.replace("ACCEPT", accept_js) +
            "})();\n</script>\n</body>\n</html>\n")


PAGE_PHOTOS = page("fotos")
PAGE_VIDEO = page("video")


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


def photos_dest_name():
    return DEST_REVIEW if os.path.exists(REVIEW_FLAG) else DEST_PHOTOS


def photos_dest():
    return ensure_dir(photos_dest_name())


def upload_dir(key):
    """Carpeta de destí a partir del nom que envia la pàgina, o None.

    Val qualsevol carpeta que ja existeixi dins de ROOT, fins a tres nivells
    (per exemple Divermax/CAMARA o CANOVELLES/DRON). Les de sempre es poden
    crear si no hi son. No hi ha manera d'escriure fora de ROOT encara que
    arribi un ?dir= amb intenció de sortir-ne: cada segment es mira, els
    enllaços simbòlics es refusen i la ruta real ha de quedar a dins.
    """
    key = str(key or "").strip().strip("/")
    segs = [x for x in key.split("/") if x]
    if not segs or len(segs) > 3:
        return None
    for x in segs:
        if x in (".", "..") or x.startswith(".") or "\\" in x or "\x00" in x:
            return None
    p = safe_path(key)
    if p is None or os.path.abspath(p) == ROOT or os.path.islink(p):
        return None
    real_root = os.path.realpath(ROOT)
    if key in UPLOAD_DIRS:
        try:
            os.makedirs(p, exist_ok=True)
        except OSError:
            return None
    elif not os.path.isdir(p):
        return None
    rp = os.path.realpath(p)
    if rp != real_root and not rp.startswith(real_root + os.sep):
        return None
    return p


def list_dest_dirs(max_depth=2):
    """Carpetes on es pot pujar: les de primer nivell de nuvell i les seves subcarpetes."""
    out = []
    real_root = os.path.realpath(ROOT)
    try:
        tops = sorted(n for n in os.listdir(ROOT)
                      if not n.startswith(".") and os.path.isdir(os.path.join(ROOT, n))
                      and not os.path.islink(os.path.join(ROOT, n)))
    except OSError:
        return out
    for top in tops:
        p = os.path.join(ROOT, top)
        if os.path.realpath(p) != os.path.join(real_root, top):
            continue
        out.append(top)
        if max_depth < 2:
            continue
        try:
            subs = sorted(n for n in os.listdir(p)
                          if not n.startswith(".") and os.path.isdir(os.path.join(p, n))
                          and not os.path.islink(os.path.join(p, n)))
        except OSError:
            subs = []
        for sub in subs:
            out.append(top + "/" + sub)
    return out


def part_dir():
    d = os.path.join(ROOT, PART_DIR_NAME)
    try:
        os.makedirs(d, exist_ok=True)
    except OSError:
        pass
    return d


def valid_upload_id(uid):
    uid = str(uid or "")
    if uid.startswith(".") or not re.fullmatch(r"[A-Za-z0-9._-]{1,64}", uid):
        return False
    return True


def final_name(hint, ext, unique=False):
    """Nom final del fitxer: puja-<nom original>.<ext>, sense res perillós."""
    stem = ""
    if hint:
        base = os.path.basename(str(hint).replace("\\", "/"))
        stem = os.path.splitext(base)[0]
        stem = re.sub(r"[^A-Za-z0-9._-]+", "-", stem).strip(".-_ ")[:60]
    if not stem:
        stem = time.strftime("%Y%m%d-%H%M%S")
    if unique:
        stem = stem + "-" + secrets.token_hex(3)
    return "puja-" + stem + "." + ext


def _unlink(p):
    try:
        os.unlink(p)
    except OSError:
        pass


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


def sniff_raw(head, name):
    """Reconeix un RAW de càmera per l'extensió i la capçalera.

    Els RAW no tenen una firma pròpia fàcil: gairebé tots són TIFF
    (ARW, CR2, NEF, DNG, RW2...), el CR3 de Canon és un contenidor ISO BMFF
    i el RAF de Fuji comença per "FUJIFILM". Per això primer mirem que
    l'extensió ho digui i després que la capçalera hi quadri.
    """
    ext = os.path.splitext(str(name or ""))[1].lower().lstrip(".")
    if ext not in RAW_EXT:
        return None
    if head[:4] in (b"II*\x00", b"MM\x00*"):        # TIFF: ARW, CR2, NEF, DNG, RW2
        return ext
    if len(head) >= 12 and head[4:8] == b"ftyp" and head[8:12] == b"crx ":
        return "cr3"
    if head[:8] == b"FUJIFILM":                        # RAF
        return "raf"
    return None


def sniff_any(head, name):
    """Quin tipus de fitxer és, o None si no el sabem llegir."""
    return sniff_image(head) or sniff_raw(head, name) or sniff_video(head)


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


def version_in(text):
    for line in text.splitlines():
        if line.startswith("SALA_SERVER_VERSION"):
            parts = line.split('"')
            if len(parts) >= 3:
                return parts[1]
    return ""


def is_newer(a, b):
    def tup(v):
        return tuple(int(x) for x in str(v).split(".") if x.isdigit())
    try:
        return tup(a) > tup(b)
    except Exception:
        return False


def validate_server_text(text):
    """Comprova que el que ens ha arribat és el servidor i que no és escombraria."""
    ast.parse(text)
    for marker in ("SALA_SERVER_VERSION", "def do_POST", "UPLOAD_CHOICES", "existeix"):
        if marker not in text:
            raise ValueError("hi falta %s" % marker)
    return version_in(text)


def fetch_published_server():
    """Baixa el servidor publicat. Retorna (text, versió). Pot llençar."""
    text = ""
    url = RAW_BASE.rstrip("/") + "/fotos-sala.py"
    if url.startswith("http"):
        url += "?ts=%d" % int(time.time())
    try:
        with urllib.request.urlopen(url, timeout=30) as r:
            text = r.read().decode("utf-8", "replace")
    except Exception as e:
        log("no s'ha pogut baixar de %s: %s" % (RAW_BASE, e))
    vers = ""
    try:
        vers = validate_server_text(text) if text else ""
    except Exception as e:
        log("el que ha arribat no val: %s" % e)
        vers = ""
    if vers and is_newer(vers, SALA_SERVER_VERSION):
        return text, vers
    if RAW_BASE.startswith("file://"):
        return text, vers
    # El CDN del GitHub de vegades triga: es pot demanar el fitxer fixat al
    # darrer commit, que no passa per la memòria cau.
    try:
        with urllib.request.urlopen(COMMITS_API, timeout=20) as r:
            sha = json.loads(r.read().decode())[0]["sha"]
        url = "https://raw.githubusercontent.com/ruchyfoto/sala/%s/fotos-sala.py" % sha
        with urllib.request.urlopen(url, timeout=30) as r:
            text2 = r.read().decode("utf-8", "replace")
        vers2 = validate_server_text(text2)
        return text2, vers2
    except Exception as e:
        log("tampoc pel commit: %s" % e)
    return text, vers


def net_info():
    """Adreça del Mac a la xarxa de casa i si el SMB hi escolta.

    Serveix per diagnosticar des de fora problemes de xarxa local (per exemple
    quan un altre Mac no pot muntar smb://<ip>/nuvell).
    """
    ip = ""
    try:
        s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        s.settimeout(0.5)
        try:
            s.connect(("1.1.1.1", 53))
            ip = s.getsockname()[0]
        finally:
            s.close()
    except OSError:
        pass
    smb = False
    for port in (445, 139):
        try:
            c = socket.create_connection(("127.0.0.1", port), timeout=1)
            c.close()
            smb = True
            break
        except OSError:
            pass
    try:
        host = socket.gethostname()
    except OSError:
        host = ""
    return {"lan_ip": ip, "hostname": host, "smb": smb}


def promote_self():
    """Si estem corrent des del fitxer .nou, el fem bo per a la propera vegada."""
    me = os.path.abspath(__file__)
    if not me.endswith(".nou"):
        return
    canonic = me[:-4]
    try:
        shutil.copy2(canonic, canonic + ".prev")
    except OSError:
        pass
    try:
        os.replace(me, canonic)
        log("versió %s instal·lada a %s" % (SALA_SERVER_VERSION, canonic))
    except OSError as e:
        log("no s'ha pogut fer bo el fitxer nou: %s" % e)


class UploadHandler(http.server.BaseHTTPRequestHandler):
    server_version = "SalaFotos"
    timeout = 600         # un tros de 4 MB per una connexió lenta pot trigar; si s'encalla del tot, es talla

    def end_headers(self):
        # la pàgina de la sala viu a GitHub Pages: ens demana la llista des d'un altre origen
        self.send_header("Access-Control-Allow-Origin", "*")
        self.send_header("Access-Control-Allow-Methods", "GET, HEAD, POST, DELETE, OPTIONS")
        self.send_header("Access-Control-Allow-Headers", "*")
        self.send_header("Access-Control-Allow-Private-Network", "true")
        super().end_headers()

    def do_OPTIONS(self):
        self.send_response(204)
        self.send_header("Content-Length", "0")
        self.end_headers()

    # --- fotos pel mateix port (el 8443 de Tailscale va deixar de respondre el 30/12) ---
    def _fotos_list(self):
        q = urllib.parse.parse_qs(urllib.parse.urlparse(self.path).query)
        rel = (q.get("dir") or [""])[0]
        d = safe_path(rel)
        if d is None:
            self.send_error(403)
            return
        if not os.path.isdir(d):
            self.send_error(404, "no such folder")
            return
        try:
            noms = sorted(os.listdir(d), key=str.lower)
        except OSError:
            self.send_error(500, "no puc llegir la carpeta")
            return
        files, dirs = [], []
        for n in noms:
            fp = os.path.join(d, n)
            if os.path.isdir(fp):
                dirs.append(n)
            elif n.lower().endswith(IMG_EXT):
                try:
                    r = os.path.relpath(fp, ROOT).replace(os.sep, "/")
                    files.append({"name": n, "url": "/f/" + urllib.parse.quote(r),
                                  "size": os.path.getsize(fp), "mtime": int(os.path.getmtime(fp))})
                except OSError:
                    pass
        self._json(200, {"dir": rel, "count": len(files), "files": files, "dirs": dirs})

    def _fitxers_tot(self):
        """Llista TOTS els fitxers d'una carpeta, no només les fotos.

        /fitxers?dir=CARPETA               un sol nivell
        /fitxers?dir=CARPETA&recursiu=1    tota la branca (fins a 6 nivells)

        Serveix per trobar els vídeos i la resta de material: /list només
        ensenya imatges, i els .MOV del dron no hi surten mai.
        """
        q = urllib.parse.parse_qs(urllib.parse.urlparse(self.path).query)
        rel = (q.get("dir") or [""])[0]
        recursiu = (q.get("recursiu") or ["0"])[0].lower() in ("1", "si", "sí", "true")
        d = safe_path(rel)
        if d is None:
            self.send_error(403)
            return
        if not os.path.isdir(d):
            self.send_error(404, "no such folder")
            return
        files, dirs = [], []
        MAX = 5000

        def tipus_de(n):
            low = n.lower()
            if low.endswith(VID_EXT):
                return "video"
            if low.endswith(IMG_EXT):
                return "foto"
            if low.endswith(RAW_EXT):
                return "raw"
            return "altre"

        def afegeix(fp):
            if len(files) >= MAX:
                return
            n = os.path.basename(fp)
            try:
                r = os.path.relpath(fp, ROOT).replace(os.sep, "/")
                files.append({"name": n, "path": r, "tipus": tipus_de(n),
                              "url": "/f/" + urllib.parse.quote(r),
                              "size": os.path.getsize(fp),
                              "mtime": int(os.path.getmtime(fp))})
            except OSError:
                pass

        def camina(carpeta, nivell):
            try:
                noms = sorted(os.listdir(carpeta), key=str.lower)
            except OSError:
                return
            for n in noms:
                if n.startswith("."):
                    continue
                fp = os.path.join(carpeta, n)
                if os.path.isdir(fp):
                    dirs.append(os.path.relpath(fp, ROOT).replace(os.sep, "/"))
                    if nivell < 6:
                        camina(fp, nivell + 1)
                else:
                    afegeix(fp)

        if recursiu:
            camina(d, 1)
        else:
            try:
                noms = sorted(os.listdir(d), key=str.lower)
            except OSError:
                self.send_error(500, "no puc llegir la carpeta")
                return
            for n in noms:
                if n.startswith("."):
                    continue
                fp = os.path.join(d, n)
                if os.path.isdir(fp):
                    dirs.append(os.path.relpath(fp, ROOT).replace(os.sep, "/"))
                else:
                    afegeix(fp)
        files.sort(key=lambda f: (f["tipus"] != "video", -f["mtime"]))
        self._json(200, {"dir": rel, "recursiu": recursiu, "count": len(files),
                         "videos": sum(1 for f in files if f["tipus"] == "video"),
                         "files": files, "dirs": dirs})

    def _fotos_file(self, rel):
        fp = safe_path(urllib.parse.unquote(rel))
        if fp is None or not os.path.isfile(fp) or not fp.lower().endswith(IMG_EXT):
            self.send_error(404)
            return
        try:
            size = os.path.getsize(fp)
            with open(fp, "rb") as f:
                self.send_response(200)
                self.send_header("Content-Type", mimetypes.guess_type(fp)[0] or "application/octet-stream")
                self.send_header("Content-Length", str(size))
                self.send_header("Cache-Control", "no-store")
                self.end_headers()
                shutil.copyfileobj(f, self.wfile)
        except OSError:
            return

    def handle_one_request(self):
        """Compta les peticions en curs, per poder plegar sense tallar cap pujada."""
        global ACTIVE
        with ACTIVE_LOCK:
            ACTIVE += 1
        try:
            super().handle_one_request()
        finally:
            with ACTIVE_LOCK:
                ACTIVE -= 1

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
        _dp = urllib.parse.urlparse(self.path).path
        if _dp.startswith("/botiga/"):
            parts = _dp.split("/", 4)
            tok = parts[2] if len(parts) > 2 else ""
            sku = "/".join(parts[3:]) if len(parts) > 3 else ""
            if not self._main_token_ok(tok):
                self._json(403, {"error": "cal el token principal"})
                return
            sku = sku.strip("/")
            if sku.startswith("lot/"):
                self._lot_delete(urllib.parse.unquote(sku[4:]))
                return
            self._shop_delete(urllib.parse.unquote(sku))
            return
        if _dp.startswith("/galeries/"):
            parts = _dp.split("/", 4)
            tok = parts[2] if len(parts) > 2 else ""
            slug = parts[3] if len(parts) > 3 else ""
            if not self._main_token_ok(tok):
                self._json(403, {"error": "cal el token principal"})
                return
            self._gal_delete(slug.strip("/"))
            return
        if _dp.startswith("/comparteix/"):
            parts = _dp.split("/", 4)
            tok = parts[2] if len(parts) > 2 else ""
            sid = parts[3] if len(parts) > 3 else ""
            if not self._main_token_ok(tok):
                self._json(403, {"error": "cal el token principal"})
                return
            self._share_revoke(sid)
            return
        if self._delete_part():
            return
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
        elif name and name.startswith("puja-"):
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

    def _delete_part(self):
        """DELETE /puja/<token>?upload=<id>: abandona una pujada a mitges.

        La pàgina ho crida quan cancel·les un fitxer o tanques la pestanya, per
        no deixar trossos a mitges al disc. Retorna True si ha atès la petició.
        """
        u = urllib.parse.urlparse(self.path)
        parts = [p for p in u.path.strip("/").split("/") if p]
        if len(parts) != 2 or parts[0] != "puja":
            return False
        tok = read_token()
        if not tok or not secrets.compare_digest(parts[1], tok):
            self.send_error(404)
            return True
        q = urllib.parse.parse_qs(u.query)
        uid = (q.get("upload") or [""])[0]
        if not valid_upload_id(uid):
            self._json(400, {"error": "identificador de pujada no vàlid"})
            return True
        fora = 0
        for suf in (".part", ".done"):
            p = os.path.join(part_dir(), uid + suf)
            if os.path.exists(p):
                _unlink(p)
                fora += 1
        log("pujada abandonada: %s (%d fitxers temporals esborrats)" % (uid, fora))
        self._json(200, {"ok": True, "esborrats": fora})
        return True

    def _carpetes(self):
        """GET /carpetes/<token>: les carpetes on es pot pujar, tal com son ara."""
        u = urllib.parse.urlparse(self.path)
        parts = [p for p in u.path.strip("/").split("/") if p]
        if len(parts) != 2 or parts[0] != "carpetes":
            return None
        tok = read_token()
        if not tok or not secrets.compare_digest(parts[1], tok):
            return None
        return {"dirs": list_dest_dirs(), "defaults": [k for k, _ in UPLOAD_CHOICES]}

    def _update_token_ok(self):
        """True si la petició és /actualitza/<token> amb el token bo."""
        u = urllib.parse.urlparse(self.path)
        parts = [p for p in u.path.strip("/").split("/") if p]
        if len(parts) != 2 or parts[0] != "actualitza":
            return False
        tok = read_token()
        return bool(tok) and secrets.compare_digest(parts[1], tok)

    def do_update(self):
        """Actualitza el servidor des de la pàgina: baixa, comprova i reinicia."""
        if not self.server.update_limiter.allow():
            self._json(429, {"error": "massa actualitzacions seguides, espera una estona"})
            return
        if self.server.is_updating:
            self._json(409, {"error": "ja s'està actualitzant"})
            return
        try:
            text, vers = fetch_published_server()
        except Exception as e:
            self._json(500, {"error": "no s'ha pogut baixar la versió nova (%s)" % e})
            return
        if not text or not vers:
            self._json(502, {"error": "el que hi ha publicat no sembla el servidor"})
            return
        if not is_newer(vers, SALA_SERVER_VERSION):
            self._json(200, {"ok": True, "ja_hi_es": True,
                             "version": SALA_SERVER_VERSION, "publicada": vers})
            return
        me = os.path.abspath(__file__)
        nou = me if me.endswith(".nou") else me + ".nou"
        try:
            with open(nou, "w", encoding="utf-8") as f:
                f.write(text)
            os.chmod(nou, 0o755)
        except OSError as e:
            self._json(500, {"error": "no s'ha pogut desar la versió nova (%s)" % e})
            return
        log("actualitzant de la %s a la %s" % (SALA_SERVER_VERSION, vers))
        self.server.is_updating = True
        self._json(200, {"ok": True, "de": SALA_SERVER_VERSION, "a": vers,
                         "reiniciant": True})
        threading.Thread(target=_restart_into, args=(nou,), daemon=True).start()

    def _existeix(self):
        """GET /existeix/<token>?dir=&name=&size=: ja hi ha aquest fitxer a la carpeta?

        La pàgina ho pregunta abans de pujar res, per no duplicar material.
        """
        u = urllib.parse.urlparse(self.path)
        parts = [p for p in u.path.strip("/").split("/") if p]
        if len(parts) != 2 or parts[0] != "existeix":
            return None
        tok = read_token()
        if not tok or not secrets.compare_digest(parts[1], tok):
            return None
        q = urllib.parse.parse_qs(u.query)

        def one(key, default=""):
            return (q.get(key) or [default])[0]

        dest = upload_dir(one("dir"))
        if dest is None:
            return {"exists": False, "error": "aquesta carpeta no es pot fer servir"}
        name = one("name")
        try:
            size = int(one("size") or 0)
        except ValueError:
            size = 0
        ext = os.path.splitext(name)[1].lower().lstrip(".")
        if not ext:
            return {"exists": False, "name": ""}
        candidate = final_name(name, ext)
        p = os.path.join(dest, candidate)
        mateix = False
        if os.path.isfile(p):
            mateix = size <= 0 or os.path.getsize(p) == size
        return {"exists": bool(mateix), "name": candidate,
                "bytes": os.path.getsize(p) if os.path.isfile(p) else 0}

    def _info(self):
        """GET /info/<token>: versió i carpetes, per comprovar què hi ha posat."""
        u = urllib.parse.urlparse(self.path)
        parts = [p for p in u.path.strip("/").split("/") if p]
        if len(parts) != 2 or parts[0] != "info":
            return None
        tok = read_token()
        if not tok or not secrets.compare_digest(parts[1], tok):
            return None
        return {"version": SALA_SERVER_VERSION,
                "net": net_info(),
                "root": ROOT,
                "dirs": [k for k, _ in UPLOAD_CHOICES],
                "max_file": MAX_FILE,
                "chunk": CHUNK_UP,
                "raw": list(RAW_EXT),
                "heic": HEIC_CHAIN}

    # --- aparellament per QR ---
    def _pair_clean(self, now):
        for k in [k for k, v in PAIRS.items() if v["exp"] < now]:
            PAIRS.pop(k, None)

    def _pair_new(self):
        if PAIR_LIMIT is not None and not PAIR_LIMIT.allow():
            self._json(429, {"error": "massa intents, espera una estona"})
            return
        pid = secrets.token_urlsafe(18)
        now = time.time()
        with PAIRS_LOCK:
            self._pair_clean(now)
            PAIRS[pid] = {"exp": now + PAIR_TTL, "tokens": None}
        self._json(200, {"id": pid, "expira": PAIR_TTL, "url": PAIR_BASE + "/?parella=" + pid})

    def _pair_get(self, pid):
        now = time.time()
        with PAIRS_LOCK:
            p = PAIRS.get(pid)
            if not p or p["exp"] < now:
                PAIRS.pop(pid, None)
                self._json(200, {"estat": "caducat"})
                return
            tok = p["tokens"]
            if tok:
                PAIRS.pop(pid, None)          # d'un sol ús: el primer que el recull se'l queda
                self._json(200, {"estat": "fet", "tokens": tok})
                return
        self._json(200, {"estat": "pendent"})

    def _pair_put(self, pid, data):
        now = time.time()
        tok = {
            "access": str((data or {}).get("access") or "")[:4000],
            "refresh": str((data or {}).get("refresh") or "")[:4000],
            "exp": int((data or {}).get("exp") or 0),
        }
        if not tok["access"] or not tok["refresh"]:
            self._json(400, {"error": "falten els tokens"})
            return
        with PAIRS_LOCK:
            p = PAIRS.get(pid)
            if not p or p["exp"] < now:
                PAIRS.pop(pid, None)
                self._json(410, {"error": "el codi ha caducat, torna a generar el QR"})
                return
            if p["tokens"]:
                self._json(409, {"error": "aquest codi ja s'havia fet servir"})
                return
            p["tokens"] = tok
        self._json(200, {"ok": True})

    def _main_token_ok(self, tok):
        real = read_token()
        if not real or not tok:
            return False
        try:
            return secrets.compare_digest(str(tok), real)
        except Exception:
            return False

    # --- compartir carpetes ---
    def _share_dir_ok(self, rel):
        """La carpeta ha d'existir, ser dins de ROOT i no ser l'arrel mateixa."""
        rel = str(rel or "").strip().strip("/")
        if not rel or ".." in rel.split("/") or rel.startswith("."):
            return None
        p = safe_path(rel)
        if p is None or p == ROOT or not os.path.isdir(p):
            return None
        return (rel, p)

    def _share_new(self, data):
        got = self._share_dir_ok((data or {}).get("dir"))
        if not got:
            self._json(400, {"error": "aquesta carpeta no es pot compartir"})
            return
        rel, _p = got
        try:
            hours = float((data or {}).get("hours") or 24)
        except Exception:
            hours = 24
        hours = max(0.25, min(hours, SHARE_MAX_HOURS))
        sid = secrets.token_urlsafe(24)
        now = time.time()
        with SHARES_LOCK:
            SHARES[sid] = {"dir": rel, "created": int(now), "expires": int(now + hours * 3600),
                           "note": str((data or {}).get("note") or "")[:120]}
            shares_save()
        self._json(200, {"id": sid, "dir": rel, "expires": SHARES[sid]["expires"],
                         "url": self._base_url() + "/s/" + sid})

    def _share_list(self):
        now = time.time()
        out = []
        with SHARES_LOCK:
            for sid, v in sorted(SHARES.items(), key=lambda kv: kv[1].get("created", 0), reverse=True):
                out.append({"id": sid, "dir": v.get("dir"), "created": v.get("created"),
                            "expires": v.get("expires"), "caducat": v.get("expires", 0) < now,
                            "url": self._base_url() + "/s/" + sid, "note": v.get("note", "")})
        self._json(200, {"shares": out})

    def _share_revoke(self, sid):
        with SHARES_LOCK:
            had = SHARES.pop(sid, None)
            if had:
                shares_save()
        self._json(200, {"ok": bool(had)})

    def _base_url(self):
        host = self.headers.get("Host") or "servidor"
        return "https://" + host

    def _share_admin(self, tok):
        esc = html.escape
        dirs = []
        try:
            dirs = [d for d in list_dest_dirs() if d]
        except Exception:
            dirs = []
        opts = "".join('<option value="%s">%s</option>' % (esc(d), esc(d)) for d in dirs)
        doc = ('<!doctype html><html lang="ca"><meta charset="utf-8">'
               '<meta name="viewport" content="width=device-width,initial-scale=1">'
               '<title>Compartir carpetes</title><style>'
               'body{margin:0;background:#0b0c10;color:#f2f3f5;font:16px/1.5 -apple-system,BlinkMacSystemFont,"Segoe UI",Roboto,sans-serif}'
               'main{max-width:760px;margin:0 auto;padding:32px 20px 60px}'
               'h1{font-size:24px;margin:0 0 18px}h2{font-size:15px;letter-spacing:.12em;text-transform:uppercase;color:#9aa0a6;margin:28px 0 10px}'
               'label{display:block;font-size:13px;color:#9aa0a6;margin:10px 0 4px}'
               'select,input{width:100%;box-sizing:border-box;padding:11px 12px;border-radius:12px;border:1px solid #2a2e37;'
               'background:#14161b;color:#fff;font:inherit}'
               'button{margin-top:14px;padding:11px 18px;border-radius:12px;border:0;background:#fff;color:#0a0a0a;font-weight:600;font:inherit;cursor:pointer}'
               'button.g{background:transparent;color:#fff;border:1px solid #2a2e37;font-weight:500}'
               'ul{list-style:none;padding:0;margin:0}li{border-top:1px solid #1d2027;padding:12px 0;display:flex;gap:12px;align-items:center;flex-wrap:wrap}'
               '.u{flex:1 1 260px;word-break:break-all;color:#8ab4f8;text-decoration:none;font-size:14px}'
               '.m{color:#9aa0a6;font-size:13px}.cad{color:#f28b82}'
               '#msg{color:#9aa0a6;font-size:14px;min-height:20px;margin-top:10px}'
               '</style><main><h1>Compartir una carpeta</h1>'
               '<label>Carpeta</label><select id="dir">' + opts + '</select>'
               '<label>Quant de temps</label><select id="hours">'
               '<option value="1">1 hora</option><option value="6">6 hores</option>'
               '<option value="24" selected>1 dia</option><option value="72">3 dies</option>'
               '<option value="168">7 dies</option>'
               '<option value="360">15 dies</option><option value="720">30 dies</option></select>'
               '<button id="fer">Crea l\'enllaç</button><div id="msg"></div>'
               '<h2>Enllaços actius</h2><ul id="llista"></ul></main><script>'
               'const T=' + json.dumps(tok) + ';'
               'const L=document.getElementById("llista"),M=document.getElementById("msg");'
               'function esc(s){const d=document.createElement("div");d.textContent=s;return d.innerHTML}'
               'async function pinta(){const r=await fetch("/comparteix/"+T+"/json",{cache:"no-store"});'
               'if(!r.ok){M.textContent="No puc llegir la llista.";return}const j=await r.json();L.textContent="";'
               'if(!j.shares.length){L.innerHTML="<li class=m>Encara no n\'hi ha cap.</li>";return}'
               'for(const s of j.shares){const li=document.createElement("li");'
               'const a=document.createElement("a");a.className="u";a.href=s.url;a.target="_blank";a.textContent=s.url;'
               'const m=document.createElement("span");m.className="m"+(s.caducat?" cad":"");'
               'm.textContent=s.dir+" · "+(s.caducat?"caducat":("fins "+new Date(s.expires*1000).toLocaleString()));'
               'const b=document.createElement("button");b.className="g";b.textContent="Retira";'
               'b.onclick=async()=>{await fetch("/comparteix/"+T+"/"+s.id,{method:"DELETE"});pinta()};'
               'li.appendChild(a);li.appendChild(m);li.appendChild(b);L.appendChild(li)}}'
               'document.getElementById("fer").onclick=async()=>{M.textContent="Creant…";'
               'const dir=document.getElementById("dir").value,h=Number(document.getElementById("hours").value);'
               'const r=await fetch("/comparteix/"+T,{method:"POST",headers:{"Content-Type":"application/json"},'
               'body:JSON.stringify({dir:dir,hours:h})});const j=await r.json();'
               'if(!r.ok){M.textContent=j.error||"No s\'ha pogut crear";return}'
               'M.textContent="Fet: "+j.url;pinta()};pinta();</script></html>')
        b = doc.encode()
        self.send_response(200)
        self.send_header("Content-Type", "text/html; charset=utf-8")
        self.send_header("Content-Length", str(len(b)))
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        self.wfile.write(b)

    def _share_get(self, sid):
        now = time.time()
        with SHARES_LOCK:
            v = SHARES.get(sid)
        if not v:
            self._share_page(None, sid)
            return
        if v.get("expires", 0) < now:
            self._share_page(v, sid, expired=True)
            return
        p = safe_path(v["dir"])
        if p is None or not os.path.isdir(p):
            self._share_page(None, sid)
            return
        try:
            noms = sorted(os.listdir(p), key=str.lower)
        except OSError:
            noms = []
        files = []
        for n in noms:
            fp = os.path.join(p, n)
            if os.path.isfile(fp):
                try:
                    files.append((n, os.path.getsize(fp)))
                except OSError:
                    pass
        self._share_page(v, sid, files=files)

    def _share_file(self, sid, name):
        now = time.time()
        with SHARES_LOCK:
            v = SHARES.get(sid)
        if not v or v.get("expires", 0) < now:
            self.send_error(404)
            return
        name = urllib.parse.unquote(name)
        if not name or name != os.path.basename(name) or name.startswith("."):
            self.send_error(404)
            return
        p = safe_path(os.path.join(v["dir"], name))
        base = safe_path(v["dir"])
        if p is None or base is None or os.path.dirname(p) != base or not os.path.isfile(p):
            self.send_error(404)
            return
        try:
            size = os.path.getsize(p)
            with open(p, "rb") as f:
                self.send_response(200)
                self.send_header("Content-Type", "application/octet-stream")
                self.send_header("Content-Length", str(size))
                self.send_header("Content-Disposition",
                                 'attachment; filename="%s"' % name.replace('"', ""))
                self.send_header("Cache-Control", "no-store")
                self.end_headers()
                shutil.copyfileobj(f, self.wfile)
        except OSError:
            pass

    def _share_page(self, v, sid, files=None, expired=False):
        esc = html.escape
        if expired:
            title, body = "Enllaç caducat", "<p>Aquest enllaç ja no serveix. Demana'n un de nou.</p>"
        elif v is None:
            title, body = "Enllaç no vàlid", "<p>Aquest enllaç no existeix o s'ha retirat.</p>"
        else:
            title = v.get("dir", "Carpeta")
            files = files or []
            when = time.strftime("%d/%m/%Y %H:%M", time.localtime(v.get("expires", 0)))
            rows = []
            for n, sz in files:
                u = "/s/" + urllib.parse.quote(sid) + "/" + urllib.parse.quote(n)
                rows.append('<li><a href="%s" download>%s</a><span>%s</span></li>' % (u, esc(n), esc(human_size(sz))))
            total = human_size(sum(sz for _n, sz in files)) if files else ""
            body = ('<p class="sub">%d fitxers%s · disponible fins al %s</p>'
                    % (len(files), (" · " + total) if total else "", esc(when)))
            body += "<ul>" + ("".join(rows) if rows else '<li class="buit">Aquesta carpeta és buida.</li>') + "</ul>"
        doc = ('<!doctype html><html lang="ca"><meta charset="utf-8">'
               '<meta name="viewport" content="width=device-width,initial-scale=1">'
               '<title>%s</title><style>'
               'body{margin:0;background:#0b0c10;color:#f2f3f5;font:16px/1.5 -apple-system,BlinkMacSystemFont,"Segoe UI",Roboto,sans-serif}'
               'main{max-width:760px;margin:0 auto;padding:32px 20px 60px}'
               'h1{font-size:24px;margin:0 0 4px}.sub{color:#9aa0a6;font-size:14px;margin:0 0 20px}'
               'ul{list-style:none;padding:0;margin:0}li{display:flex;align-items:center;gap:14px;'
               'border-top:1px solid #1d2027;padding:12px 0}'
               'li a{color:#8ab4f8;text-decoration:none;flex:1 1 auto;word-break:break-all}'
               'li span{color:#9aa0a6;font-size:13px;flex:0 0 auto}'
               '.buit{color:#9aa0a6}'
               '</style><main><h1>%s</h1>%s</main></html>') % (esc(title), esc(title), body)
        b = doc.encode()
        self.send_response(200 if not (expired or v is None) else 410)
        self.send_header("Content-Type", "text/html; charset=utf-8")
        self.send_header("Content-Length", str(len(b)))
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        self.wfile.write(b)

    # --- galeries privades ---
    def _gal_cookie_slug(self):
        raw = self.headers.get("Cookie") or ""
        for part in raw.split(";"):
            k, _, v = part.strip().partition("=")
            if k == GAL_COOKIE:
                return gal_verify(urllib.parse.unquote(v))
        return None

    def _gal_rec(self, slug):
        with GALS_LOCK:
            rec = GALS.get(slug)
        return dict(rec) if rec else None

    def _gal_files(self, rec):
        base = safe_path(rec.get("dir", ""))
        if base is None or not os.path.isdir(base):
            return None, []
        out = []
        try:
            for n in sorted(os.listdir(base), key=str.lower):
                fp = os.path.join(base, n)
                if os.path.isfile(fp) and n.lower().endswith(IMG_EXT):
                    out.append(n)
        except OSError:
            pass
        return base, out

    def _gal_head(self, title, extra=""):
        return ('<!doctype html><html lang="ca"><meta charset="utf-8">'
                '<meta name="viewport" content="width=device-width,initial-scale=1">'
                '<title>%s</title><style>'
                'body{margin:0;background:#0b0c10;color:#f2f3f5;font:16px/1.5 -apple-system,BlinkMacSystemFont,"Segoe UI",Roboto,sans-serif}'
                'main{max-width:1100px;margin:0 auto;padding:28px 18px 70px}'
                'h1{font-size:24px;margin:0 0 4px}.sub{color:#9aa0a6;font-size:14px;margin:0 0 20px}'
                'a{color:#8ab4f8;text-decoration:none}'
                '.grid{display:grid;grid-template-columns:repeat(auto-fill,minmax(240px,1fr));gap:10px}'
                '.grid a{display:block;border-radius:12px;overflow:hidden;background:#14161b;line-height:0}'
                '.grid img{width:100%%;height:auto;display:block}'
                '.dl{display:block;text-align:center;padding:8px;font-size:13px;background:#14161b}'
                'form{max-width:420px;margin:8vh auto;background:#101216;border:1px solid #1d2027;border-radius:18px;padding:26px}'
                'label{display:block;font-size:13px;color:#9aa0a6;margin:12px 0 4px}'
                'input,select{width:100%%;box-sizing:border-box;padding:11px 12px;border-radius:12px;border:1px solid #2a2e37;background:#14161b;color:#fff;font:inherit}'
                'button{margin-top:16px;padding:11px 18px;border-radius:12px;border:0;background:#fff;color:#0a0a0a;font-weight:600;font:inherit;cursor:pointer}'
                '.err{color:#f28b82;font-size:14px;margin-top:10px}%s'
                '</style><main>') % (html.escape(title), extra)

    def _gal_send(self, doc, code=200):
        b = doc.encode()
        self.send_response(code)
        self.send_header("Content-Type", "text/html; charset=utf-8")
        self.send_header("Content-Length", str(len(b)))
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        self.wfile.write(b)

    def _gal_msg(self, title, text, code=200):
        self._gal_send(self._gal_head(title) + "<h1>%s</h1><p class=\"sub\">%s</p></main></html>"
                       % (html.escape(title), html.escape(text)), code)

    def _gal_login_page(self, slug, rec, err=""):
        e = '<div class="err">%s</div>' % html.escape(err) if err else ""
        doc = (self._gal_head(rec.get("name") or slug)
               + '<form method="post" action="/g/%s/entra">' % urllib.parse.quote(slug)
               + '<h1>%s</h1><p class="sub">Aquesta galeria és privada. Escriu la contrasenya que t\'han donat.</p>' % html.escape(rec.get("name") or slug)
               + '<label>Contrasenya</label><input type="password" name="pw" autocomplete="current-password" autofocus>'
               + '<button type="submit">Entra</button>' + e + '</form></main></html>')
        self._gal_send(doc, 401 if err else 200)

    def _gal_page(self, slug, rec):
        base, files = self._gal_files(rec)
        if base is None:
            self._gal_msg("Galeria no disponible", "La carpeta d'aquesta galeria no hi és al servidor.", 404)
            return
        q = urllib.parse.quote
        items = []
        for n in files:
            vu = "/g/%s/v/%s" % (q(slug), q(n))
            cell = '<a href="%s" target="_blank" rel="noopener"><img src="%s" alt="%s" loading="lazy"></a>' % (vu, vu, html.escape(n))
            if rec.get("allow_download"):
                cell += '<a class="dl" href="/g/%s/d/%s" download>Descarrega</a>' % (q(slug), q(n))
            items.append(cell)
        doc = (self._gal_head(rec.get("name") or slug)
               + '<h1>%s</h1><p class="sub">%d fotos · <a href="/g/%s/surt">Surt</a></p>'
                 % (html.escape(rec.get("name") or slug), len(files), q(slug))
               + '<div class="grid">' + "".join(items) + '</div></main></html>')
        self._gal_send(doc)

    def _gal_login_post(self, slug, body):
        if GAL_LIMIT is not None and not GAL_LIMIT.allow():
            self._gal_login_page(slug, self._gal_rec(slug) or {}, "Massa intents. Espera un moment.")
            return
        rec = self._gal_rec(slug)
        if not rec:
            self._gal_msg("Galeria no vàlida", "Aquest enllaç no existeix.", 404)
            return
        exp = rec.get("expires") or 0
        if exp and exp < time.time():
            self._gal_msg("Galeria caducada", "Aquesta galeria ja no és disponible.", 410)
            return
        try:
            data = urllib.parse.parse_qs(body.decode("utf-8", "replace"))
        except Exception:
            data = {}
        pw = (data.get("pw") or [""])[0]
        if not gal_check(rec, pw):
            self._gal_login_page(slug, rec, "Contrasenya incorrecta.")
            return
        exp2 = int(time.time()) + GAL_HOURS * 3600
        cookie = "%s=%s; Path=/g/%s; Max-Age=%d; HttpOnly; Secure; SameSite=Lax" % (
            GAL_COOKIE, urllib.parse.quote(gal_sign(slug, exp2)), urllib.parse.quote(slug), GAL_HOURS * 3600)
        self.send_response(303)
        self.send_header("Set-Cookie", cookie)
        self.send_header("Location", "/g/" + urllib.parse.quote(slug))
        self.send_header("Content-Length", "0")
        self.end_headers()

    def _gal_file(self, slug, rec, rest):
        if self._gal_cookie_slug() != slug:
            self.send_error(403)
            return
        kind, _, name = rest.partition("/")
        name = urllib.parse.unquote(name)
        if not name or name != os.path.basename(name) or name.startswith("."):
            self.send_error(404)
            return
        base = safe_path(rec.get("dir", ""))
        if base is None:
            self.send_error(404)
            return
        src = os.path.join(base, name)
        if os.path.dirname(src) != base or not os.path.isfile(src):
            self.send_error(404)
            return
        if kind == "v":
            out = gal_preview(src)
            if not out:
                self.send_error(415, "no he pogut preparar la vista")
                return
            try:
                size = os.path.getsize(out)
                with open(out, "rb") as f:
                    self.send_response(200)
                    self.send_header("Content-Type", "image/jpeg")
                    self.send_header("Content-Length", str(size))
                    self.send_header("Cache-Control", "private, max-age=3600")
                    self.end_headers()
                    shutil.copyfileobj(f, self.wfile)
            except OSError:
                pass
            return
        if not rec.get("allow_download"):
            self.send_error(403)
            return
        try:
            size = os.path.getsize(src)
            with open(src, "rb") as f:
                self.send_response(200)
                self.send_header("Content-Type", "application/octet-stream")
                self.send_header("Content-Length", str(size))
                self.send_header("Content-Disposition", 'attachment; filename="%s"' % name.replace('"', ""))
                self.send_header("Cache-Control", "no-store")
                self.end_headers()
                shutil.copyfileobj(f, self.wfile)
        except OSError:
            pass

    def _gal_public(self):
        now = time.time()
        out = []
        with GALS_LOCK:
            items = list(GALS.items())
        for slug, rec in sorted(items, key=lambda kv: kv[1].get("created", 0), reverse=True):
            exp = rec.get("expires") or 0
            if exp and exp < now:
                continue
            base, files = self._gal_files(rec)
            cover = ""
            if files:
                cover = self._base_url() + "/g/%s/portada" % urllib.parse.quote(slug)
            out.append({"slug": slug, "name": rec.get("name") or slug, "cover": cover,
                        "count": len(files), "descarrega": bool(rec.get("allow_download"))})
        self._json(200, {"galeries": out})

    def _gal_admin(self, tok):
        dirs = []
        try:
            dirs = [d for d in list_dest_dirs() if d]
        except Exception:
            pass
        opts = "".join('<option value="%s">%s</option>' % (html.escape(d), html.escape(d)) for d in dirs)
        now = time.time()
        with GALS_LOCK:
            items = sorted(GALS.items(), key=lambda kv: kv[1].get("created", 0), reverse=True)
        rows = []
        for slug, rec in items:
            exp = rec.get("expires") or 0
            when = "sense caducitat" if not exp else ("caducada" if exp < now else time.strftime("%d/%m/%Y", time.localtime(exp)))
            rows.append('<li><a class="u" href="/g/%s" target="_blank">/g/%s</a>'
                        '<span class="m">%s · %s · %s</span>'
                        '<button class="g" data-del="%s">Esborra</button></li>'
                        % (html.escape(slug), html.escape(slug), html.escape(rec.get("name") or slug),
                           html.escape(rec.get("dir") or ""), html.escape(when), html.escape(slug)))
        doc = ('<!doctype html><html lang="ca"><meta charset="utf-8">'
               '<meta name="viewport" content="width=device-width,initial-scale=1">'
               '<title>Galeries privades</title><style>'
               'body{margin:0;background:#0b0c10;color:#f2f3f5;font:16px/1.5 -apple-system,BlinkMacSystemFont,"Segoe UI",Roboto,sans-serif}'
               'main{max-width:820px;margin:0 auto;padding:32px 20px 60px}'
               'h1{font-size:24px;margin:0 0 18px}h2{font-size:15px;letter-spacing:.12em;text-transform:uppercase;color:#9aa0a6;margin:28px 0 10px}'
               'label{display:block;font-size:13px;color:#9aa0a6;margin:10px 0 4px}'
               'input,select{width:100%;box-sizing:border-box;padding:11px 12px;border-radius:12px;border:1px solid #2a2e37;background:#14161b;color:#fff;font:inherit}'
               'button{margin-top:14px;padding:11px 18px;border-radius:12px;border:0;background:#fff;color:#0a0a0a;font-weight:600;font:inherit;cursor:pointer}'
               'button.g{background:transparent;color:#fff;border:1px solid #2a2e37;font-weight:500;margin:0}'
               'ul{list-style:none;padding:0;margin:0}li{border-top:1px solid #1d2027;padding:12px 0;display:flex;gap:12px;align-items:center;flex-wrap:wrap}'
               '.u{flex:1 1 240px;color:#8ab4f8;text-decoration:none;word-break:break-all;font-size:14px}'
               '.m{color:#9aa0a6;font-size:13px}#msg{color:#9aa0a6;font-size:14px;min-height:20px;margin-top:10px}'
               '.row{display:flex;gap:12px;flex-wrap:wrap}.row>div{flex:1 1 200px}'
               '</style><main><h1>Galeries privades</h1>'
               '<label>Nom de la galeria</label><input id="nom" placeholder="Casament Anna i Pau">'
               '<label>Carpeta al servidor</label><select id="dir">' + opts + '</select>'
               '<label>Contrasenya per al client</label><input id="pw" placeholder="una contrasenya fàcil de dir per telèfon">'
               '<div class="row"><div><label>Caduca</label><select id="dies">'
               '<option value="0">No caduca</option><option value="7">7 dies</option>'
               '<option value="30" selected>30 dies</option><option value="90">90 dies</option></select></div>'
               '<div><label>Descàrregues</label><select id="dl"><option value="1" selected>Permet descarregar</option>'
               '<option value="0">Només veure</option></select></div></div>'
               '<button id="fer">Crea la galeria</button><div id="msg"></div>'
               '<h2>Galeries</h2><ul id="llista">' + ("".join(rows) or '<li class="m">Encara no n\'hi ha cap.</li>') + '</ul></main><script>'
               'const T=' + json.dumps(tok) + ';const M=document.getElementById("msg");'
               'document.getElementById("fer").onclick=async()=>{M.textContent="Creant…";'
               'const b={name:document.getElementById("nom").value,dir:document.getElementById("dir").value,'
               'password:document.getElementById("pw").value,days:Number(document.getElementById("dies").value),'
               'allow_download:document.getElementById("dl").value==="1"};'
               'const r=await fetch("/galeries/"+T,{method:"POST",headers:{"Content-Type":"application/json"},body:JSON.stringify(b)});'
               'const j=await r.json();if(!r.ok){M.textContent=j.error||"No s\'ha pogut crear";return}'
               'M.textContent="Feta: "+j.url+"  (contrasenya: la que has escrit)";setTimeout(()=>location.reload(),1200)};'
               'document.querySelectorAll("button[data-del]").forEach(b=>{b.onclick=async()=>{'
               'await fetch("/galeries/"+T+"/"+encodeURIComponent(b.dataset.del),{method:"DELETE"});location.reload()}});'
               '</script></html>')
        self._gal_send(doc)

    def _gal_create(self, data):
        got = self._share_dir_ok((data or {}).get("dir"))
        if not got:
            self._json(400, {"error": "aquesta carpeta no es pot fer servir"})
            return
        rel, _p = got
        pw = str((data or {}).get("password") or "")
        if len(pw) < 4:
            self._json(400, {"error": "la contrasenya ha de tenir com a mínim 4 caràcters"})
            return
        name = str((data or {}).get("name") or rel)[:80]
        slug = re.sub(r"[^a-z0-9]+", "-", name.lower().strip())[:40].strip("-") or "galeria"
        try:
            days = float((data or {}).get("days") or 0)
        except Exception:
            days = 0
        salt, h, alg = gal_hash(pw)
        now = time.time()
        with GALS_LOCK:
            base = slug
            i = 2
            while slug in GALS:
                slug = "%s-%d" % (base, i)
                i += 1
            GALS[slug] = {"name": name, "dir": rel, "salt": salt, "hash": h, "alg": alg, "created": int(now),
                          "expires": int(now + days * 86400) if days > 0 else 0,
                          "allow_download": bool((data or {}).get("allow_download", True))}
            gal_save()
        self._json(200, {"slug": slug, "url": self._base_url() + "/g/" + slug})

    def _gal_delete(self, slug):
        with GALS_LOCK:
            had = GALS.pop(slug, None)
            if had:
                gal_save()
        self._json(200, {"ok": bool(had)})

    # --- botiga ---
    def _clau_form(self, tok):
        doc = (CLAU_HTML.replace("__TOK__", json.dumps(tok))
               .replace("__PAGAMENT__", "si" if read_secret_file(STRIPE_KEY_FILE) else "no")
               .replace("__WH__", "si" if read_secret_file(STRIPE_WH_FILE) else "no"))
        self._gal_send(doc)

    def _clau_set(self, data):
        d = data or {}
        clau = str(d.get("clau") or "").strip()
        if not (clau.startswith("sk_") or clau.startswith("rk_")):
            self._json(400, {"error": "això no sembla una clau de Stripe (ha de començar per sk_ o rk_)"})
            return
        try:
            os.makedirs(os.path.dirname(STRIPE_KEY_FILE) or ".", exist_ok=True)
            fd = os.open(STRIPE_KEY_FILE, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
            with os.fdopen(fd, "w", encoding="utf-8") as f:
                f.write(clau + "\n")
        except OSError as e:
            self._json(500, {"error": "no he pogut desar la clau", "detall": str(e)})
            return
        out = {"ok": True, "pagament": bool(read_secret_file(STRIPE_KEY_FILE))}
        out.update(self._stripe_setup_webhook())
        log("stripe: clau desada · webhook %s" % out.get("webhook", "?"))
        self._json(200, out)

    def _wh_save(self, sec):
        try:
            fd = os.open(STRIPE_WH_FILE, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
            with os.fdopen(fd, "w", encoding="utf-8") as f:
                f.write(str(sec).strip() + "\n")
            return True
        except OSError as e:
            log("stripe: no he pogut desar el secret del webhook (%s)" % e)
            return False

    def _stripe_setup_webhook(self):
        """Crea (o recupera) el webhook de Stripe i en desa el secret."""
        url = self._base_url().rstrip("/") + "/compra/webhook"
        data, err = stripe_api("/webhook_endpoints", method="GET")
        if isinstance(data, dict):
            for ep in (data.get("data") or []):
                if (ep.get("url") or "").rstrip("/") == url:
                    if ep.get("secret"):
                        self._wh_save(ep["secret"])
                        return {"webhook": "ja hi era", "url": url}
                    try:
                        stripe_api("/webhook_endpoints/" + urllib.parse.quote(ep.get("id") or ""), method="DELETE")
                    except Exception:
                        pass
        params = [("url", url), ("description", "Botiga de la sala")]
        for i, ev in enumerate(("checkout.session.completed", "checkout.session.async_payment_succeeded")):
            params.append(("enabled_events[%d]" % i, ev))
        data, err = stripe_api("/webhook_endpoints", params)
        if isinstance(data, dict) and data.get("secret"):
            self._wh_save(data["secret"])
            return {"webhook": "creat", "url": url}
        return {"webhook": "pendent", "url": url, "detall": err or "Stripe no ha tornat el secret"}

    def _shop_public(self):
        with SHOP_LOCK:
            items = list(SHOP.items())
            lots = dict(LOTS)
        out = []
        for sku, it in sorted(items, key=lambda kv: kv[1].get("created", 0)):
            if it.get("amagat"):
                continue
            out.append({
                "sku": sku, "titol": it.get("titol", ""), "preu": it.get("preu", 0),
                "moneda": it.get("moneda", "EUR"), "nota": it.get("nota", ""),
                "lot": it.get("lot", ""),
                "vista": self._base_url() + "/botiga/" + urllib.parse.quote(sku) + "/vista",
            })
        lots_out = []
        for lid, lt in sorted(lots.items(), key=lambda kv: kv[1].get("created", 0)):
            peces = [p for p in out if p.get("lot") == lid]
            if not peces or int(lt.get("preu") or 0) <= 0:
                continue
            lots_out.append({"id": lid, "titol": lt.get("titol") or lid,
                             "preu": int(lt.get("preu") or 0), "moneda": lt.get("moneda", "EUR"),
                             "carpeta": lt.get("carpeta", ""), "nota": lt.get("nota", ""),
                             "compt": len(peces), "mostra": [p["vista"] for p in peces[:4]]})
        self._json(200, {"peces": out, "lots": lots_out,
                         "pagament": bool(read_secret_file(STRIPE_KEY_FILE)),
                         "correu": bool(correu_via()), "correu_via": correu_via()})

    def _shop_item_file(self, it):
        base = safe_path(it.get("dir", ""))
        name = str(it.get("fitxer", ""))
        if base is None or not name or name != os.path.basename(name):
            return None
        p = os.path.join(base, name)
        if os.path.dirname(p) != base or not os.path.isfile(p):
            return None
        return p

    def _shop_preview_get(self, sku):
        with SHOP_LOCK:
            it = dict(SHOP.get(sku) or {})
        if not it or it.get("amagat"):
            self.send_error(404)
            return
        src = self._shop_item_file(it)
        if not src:
            self.send_error(404)
            return
        out = shop_preview(src)
        if not out:
            self.send_error(415)
            return
        try:
            with open(out, "rb") as f:
                b = f.read()
            self.send_response(200)
            self.send_header("Content-Type", "image/jpeg")
            self.send_header("Content-Length", str(len(b)))
            self.send_header("Cache-Control", "public, max-age=600")
            self.end_headers()
            self.wfile.write(b)
        except OSError:
            pass

    def _shop_admin(self, tok):
        dirs = []
        try:
            dirs = [d for d in list_dest_dirs() if d]
        except Exception:
            pass
        opts = "".join('<option value="%s">%s</option>' % (html.escape(d), html.escape(d)) for d in dirs)
        with SHOP_LOCK:
            items = sorted(SHOP.items(), key=lambda kv: kv[1].get("created", 0), reverse=True)
            lots = sorted(LOTS.items(), key=lambda kv: kv[1].get("created", 0), reverse=True)
        rows = []
        for sku, it in items:
            preu = "%.2f" % ((it.get("preu") or 0) / 100.0)
            compta = sum(1 for v in SHOP.values() if v.get("lot") and v.get("lot") == it.get("lot"))
            extra = ""
            if it.get("lot"):
                lt = LOTS.get(it.get("lot")) or {}
                extra = " · lot: %s (%d)" % (lt.get("titol") or it.get("lot"), compta)
            rows.append('<li data-sku="' + html.escape(sku) + '">'
                        '<a class="u" href="/botiga/' + html.escape(sku) + '/vista" target="_blank">'
                        + html.escape(it.get("titol") or sku) + '</a>'
                        '<span class="m">' + html.escape(preu + " EUR") + ' \u00b7 '
                        + html.escape(it.get("dir") or "") + ' \u00b7 ' + html.escape(it.get("fitxer") or "")
                        + html.escape(extra) + '</span>'
                        '<input class="et" data-sku="' + html.escape(sku) + '" value="'
                        + html.escape(it.get("titol") or "") + '" title="T\u00edtol">'
                        '<input class="ep" data-sku="' + html.escape(sku) + '" type="number" min="1" step="1" value="'
                        + html.escape(preu) + '" title="Preu (EUR)">'
                        '<button class="g s" data-sku="' + html.escape(sku) + '">Desa</button>'
                        '<button class="g" data-del="' + html.escape(sku) + '">Treu</button></li>')
        lrows = []
        for lid, lt in lots:
            n = sum(1 for v in SHOP.values() if v.get("lot") == lid)
            lrows.append('<li><span class="u">%s</span><span class="m">%s · %d fotos · lot %.2f EUR</span>'
                         '<button class="g" data-retitula="%s">Posa títols numerats</button>'
                         '<button class="g" data-dellot="%s">Treu el lot</button></li>'
                         % (html.escape(lt.get("titol") or lid), html.escape(lt.get("carpeta") or ""),
                            n, (lt.get("preu") or 0) / 100.0, html.escape(lid), html.escape(lid)))
        doc = (ADMIN_BOTIGA
               .replace("__TOK__", json.dumps(tok))
               .replace("__OPTS__", opts)
               .replace("__PECES__", "".join(rows) or '<li class="m">Encara no hi ha cap peça.</li>')
               .replace("__LOTS__", "".join(lrows) or '<li class="m">Encara no hi ha cap lot.</li>'))
        self._gal_send(doc)

    def _shop_create(self, data):
        d = (data or {})
        got = self._share_dir_ok(d.get("dir"))
        if not got:
            self._json(400, {"error": "aquesta carpeta no es pot fer servir"})
            return
        rel, base = got
        name = str(d.get("fitxer") or "")
        if not name or name != os.path.basename(name):
            self._json(400, {"error": "tria un fitxer"})
            return
        full = os.path.join(base, name)
        if os.path.dirname(full) != base or not os.path.isfile(full):
            self._json(400, {"error": "aquest fitxer no hi és"})
            return
        titol = str(d.get("titol") or "").strip()[:120]
        if not titol:
            self._json(400, {"error": "posa-hi un títol"})
            return
        try:
            preu = int(round(float(d.get("preu") or 0) * 100))
        except Exception:
            preu = 0
        if preu <= 0:
            self._json(400, {"error": "posa-hi un preu"})
            return
        sku = re.sub(r"[^a-z0-9]+", "-", titol.lower())[:40].strip("-") or "peca"
        now = time.time()
        with SHOP_LOCK:
            base_sku = sku
            i = 2
            while sku in SHOP:
                sku = "%s-%d" % (base_sku, i)
                i += 1
            SHOP[sku] = {"titol": titol, "dir": rel, "fitxer": name, "preu": preu,
                         "moneda": "EUR", "nota": str(d.get("nota") or "")[:200],
                         "created": int(now), "amagat": False,
                         "lot": str(d.get("lot") or "")[:60]}
            shop_save()
        self._json(200, {"sku": sku, "vista": self._base_url() + "/botiga/" + sku + "/vista"})

    def _shop_delete(self, sku):
        with SHOP_LOCK:
            had = SHOP.pop(sku, None)
            if had:
                shop_save()
        self._json(200, {"ok": bool(had)})

    def _shop_edit(self, sku, data):
        d = data or {}
        with SHOP_LOCK:
            it = SHOP.get(sku)
            if not it:
                self._json(404, {"error": "aquesta peça no existeix"})
                return
            t = str(d.get("titol") or "").strip()[:120]
            if t:
                it["titol"] = t
            if "preu" in d:
                try:
                    p = int(round(float(d.get("preu") or 0) * 100))
                except Exception:
                    p = 0
                if p > 0:
                    it["preu"] = p
            if "nota" in d:
                it["nota"] = str(d.get("nota") or "")[:200]
            if "amagat" in d:
                it["amagat"] = bool(d.get("amagat"))
            shop_save()
            out = dict(it)
        self._json(200, {"ok": True, "peca": out})

    def _titol_de_fitxer(self, nom, prefix="", index=0):
        """Títol llegible a partir del nom; si el nom és un UUID o un hash, numera."""
        base = os.path.splitext(str(nom))[0]
        opac = bool(re.fullmatch(r"[0-9a-fA-F]{8}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{12}", base)
                    or re.fullmatch(r"[0-9a-fA-F]{16,}", base)
                    or re.fullmatch(r"[0-9a-fA-F-]{24,}", base))
        if opac:
            et = (prefix or "Foto").strip()
            return ("%s %d" % (et, index))[:120] if index else et[:120]
        base = re.sub(r"[_\-]+", " ", base).strip()
        base = re.sub(r"\s+", " ", base)
        if not base:
            base = "Foto"
        elif re.fullmatch(r"\d+", base):
            base = "Foto " + base
        base = base[:1].upper() + base[1:]
        return base[:120]

    def _lot_retitula(self, lid, data):
        """Posa títols numerats a totes les peces del lot (prefix + 1, 2, 3…)."""
        d = data or {}
        with SHOP_LOCK:
            lt = dict(LOTS.get(lid) or {})
            if not lt:
                self._json(404, {"error": "aquest lot no existeix"})
                return
            prefix = str(d.get("prefix") or lt.get("titol") or lid).strip()[:100]
            peces = sorted(((k, v) for k, v in SHOP.items() if v.get("lot") == lid),
                           key=lambda kv: kv[1].get("created", 0))
            for i, (k, v) in enumerate(peces, 1):
                v["titol"] = ("%s %d" % (prefix, i))[:120]
            shop_save()
        self._json(200, {"ok": True, "canviades": len(peces), "prefix": prefix})

    def _lot_delete(self, lid):
        with SHOP_LOCK:
            had = LOTS.pop(lid, None)
            for it in SHOP.values():
                if it.get("lot") == lid:
                    it["lot"] = ""
            if had:
                shop_save()
        self._json(200, {"ok": bool(had)})

    def _shop_buida(self, data):
        """Buida la botiga de cop: totes les peces i tots els lots."""
        d = data or {}
        if not d.get("confirma"):
            self._json(400, {"error": "cal confirmar-ho"})
            return
        with SHOP_LOCK:
            n = len(SHOP)
            m = len(LOTS)
            SHOP.clear()
            LOTS.clear()
            shop_save()
        log("botiga: buidada (%d peces, %d lots)" % (n, m))
        self._json(200, {"ok": True, "peces": n, "lots": m})

    def _shop_importa(self, data):
        """Importa de cop totes les fotos d'una carpeta com a peces de la botiga."""
        d = data or {}
        got = self._share_dir_ok(d.get("dir"))
        if not got:
            self._json(400, {"error": "aquesta carpeta no es pot fer servir"})
            return
        rel, base = got
        try:
            preu = int(round(float(d.get("preu") or 0) * 100))
        except Exception:
            preu = 0
        if preu <= 0:
            self._json(400, {"error": "posa-hi un preu per foto"})
            return
        try:
            preu_lot = int(round(float(d.get("preu_lot") or 0) * 100))
        except Exception:
            preu_lot = 0
        if preu_lot < 0:
            preu_lot = 0
        titol_lot = str(d.get("titol_lot") or "").strip()[:120] or rel.split("/")[-1]
        nota = str(d.get("nota") or "")[:200]
        try:
            noms = sorted(n for n in os.listdir(base)
                          if not n.startswith(".") and n.lower().endswith(IMG_EXT)
                          and os.path.isfile(os.path.join(base, n)))
        except OSError:
            self._json(400, {"error": "no puc llegir aquesta carpeta"})
            return
        if not noms:
            self._json(400, {"error": "aquesta carpeta no té cap foto"})
            return
        if len(noms) > 300:
            self._json(400, {"error": "hi ha massa fotos de cop (màxim 300); tria una subcarpeta"})
            return
        now = time.time()
        creades = []
        repetides = 0
        with SHOP_LOCK:
            ja = set(str(v.get("fitxer") or "") for v in SHOP.values() if v.get("dir") == rel)
            lotid = ""
            if preu_lot > 0:
                lotid = re.sub(r"[^a-z0-9]+", "-", titol_lot.lower())[:40].strip("-") or "lot"
                b = lotid
                i = 2
                while lotid in LOTS and LOTS[lotid].get("carpeta") != rel:
                    lotid = "%s-%d" % (b, i)
                    i += 1
                LOTS[lotid] = {"titol": titol_lot, "carpeta": rel, "preu": preu_lot,
                               "moneda": "EUR", "nota": nota, "created": int(now)}
            _idx = sum(1 for v in SHOP.values() if v.get("lot") == lotid) if lotid else 0
            for n in noms:
                if n in ja:
                    repetides += 1
                    continue
                _idx += 1
                titol = self._titol_de_fitxer(n, titol_lot, _idx)
                sku = re.sub(r"[^a-z0-9]+", "-", (titol_lot + "-" + titol).lower())[:48].strip("-") or "peca"
                b = sku
                i = 2
                while sku in SHOP:
                    sku = "%s-%d" % (b, i)
                    i += 1
                now += 0.001
                SHOP[sku] = {"titol": titol, "dir": rel, "fitxer": n, "preu": preu,
                             "moneda": "EUR", "nota": nota, "created": int(now),
                             "amagat": False, "lot": lotid}
                creades.append(sku)
            shop_save()
        log("botiga: importades %d fotos de %s (lot %s)" % (len(creades), rel, lotid or "-"))
        self._json(200, {"ok": True, "creades": len(creades), "repetides": repetides,
                         "lot": lotid, "carpeta": rel})

    # --- cobrament i entrega ---
    def _entrega_new(self, sku, email="", sessio="", lot=""):
        tok = secrets.token_urlsafe(24)
        now = time.time()
        with PURCHASES_LOCK:
            PURCHASES[tok] = {"sku": sku, "lot": lot, "email": email[:200], "sessio": sessio,
                              "created": int(now), "expires": int(now + ENTREGA_DAYS * 86400), "baixades": 0}
            purchases_save()
        return tok

    def _entrega_url(self, tok):
        return self._base_url() + "/c/" + tok

    def _entrega_peces(self, e):
        with SHOP_LOCK:
            if e.get("lot"):
                return [(k, dict(v)) for k, v in sorted(SHOP.items(), key=lambda kv: kv[1].get("created", 0))
                        if v.get("lot") == e.get("lot") and not v.get("amagat")]
            it = SHOP.get(e.get("sku"))
            return [(e.get("sku"), dict(it))] if it else []

    def _entrega_limit(self, e):
        if e.get("lot"):
            return max(ENTREGA_MAX, 5 * max(1, len(self._entrega_peces(e))))
        return ENTREGA_MAX

    def _entrega_path(self, it):
        base = safe_path(it.get("dir", ""))
        name = str(it.get("fitxer", ""))
        if base is None or not name or name != os.path.basename(name):
            return None
        p = os.path.join(base, name)
        if os.path.dirname(p) != base or not os.path.isfile(p):
            return None
        return p

    def _entrega_get(self, tok):
        now = time.time()
        with PURCHASES_LOCK:
            e = dict(PURCHASES.get(tok) or {})
        if not e:
            self._gal_msg("Enllaç no vàlid", "Aquest enllaç de descàrrega no existeix.", 404)
            return
        if e.get("expires", 0) < now:
            self._gal_msg("Enllaç caducat", "Aquest enllaç de descàrrega ja ha caducat.", 410)
            return
        limit = self._entrega_limit(e)
        if e.get("baixades", 0) >= limit:
            self._gal_msg("Enllaç esgotat", "Aquest enllaç ja ha fet servir el nombre màxim de descàrregues.", 410)
            return
        peces = self._entrega_peces(e)
        if not peces:
            self._gal_msg("Res a descarregar", "Aquest enllaç no té cap fitxer associat.", 404)
            return
        data_txt = html.escape(time.strftime("%d/%m/%Y", time.localtime(e.get("expires", 0))))
        cap = '<p class="sub">Gràcies per la compra. L\'enllaç és personal, funciona fins al %s i admet fins a %d descàrregues.</p>' % (data_txt, limit)
        if e.get("lot"):
            with SHOP_LOCK:
                lt = dict(LOTS.get(e.get("lot")) or {})
            titol = lt.get("titol") or "el teu lot"
            files = []
            for sku, it in peces:
                files.append('<li style="border-top:1px solid #1d2027;padding:10px 0">'
                             '<a style="color:#8ab4f8;text-decoration:none" href="/c/%s/baixa?sku=%s">%s</a></li>'
                             % (urllib.parse.quote(tok), urllib.parse.quote(sku),
                                html.escape(it.get("titol") or it.get("fitxer") or sku)))
            cos = ('<h1>%s</h1>%s'
                   '<p><a class="dl" style="display:inline-block;padding:14px 22px;border-radius:12px;background:#fff;color:#0a0a0a;font-weight:600" '
                   'href="/c/%s/zip">Descarrega-ho tot (ZIP)</a></p>'
                   '<p class="sub" style="margin-top:18px">O una per una:</p><ul style="list-style:none;padding:0;margin:0">%s</ul>'
                   % (html.escape(titol), cap, urllib.parse.quote(tok), "".join(files)))
        else:
            titol = peces[0][1].get("titol") or e.get("sku") or "la teva foto"
            cos = ('<h1>%s</h1>%s'
                   '<p><a class="dl" style="display:inline-block;padding:14px 22px;border-radius:12px;background:#fff;color:#0a0a0a;font-weight:600" '
                   'href="/c/%s/baixa">Descarrega l\'original</a></p>'
                   % (html.escape(titol), cap, urllib.parse.quote(tok)))
        self._gal_send(self._gal_head("La teva foto") + cos + "</main></html>")

    def _entrega_file(self, tok, sku=""):
        now = time.time()
        with PURCHASES_LOCK:
            e = dict(PURCHASES.get(tok) or {})
        if not e or e.get("expires", 0) < now or e.get("baixades", 0) >= self._entrega_limit(e):
            self.send_error(410)
            return
        peces = self._entrega_peces(e)
        tria = None
        if e.get("lot"):
            for k, it in peces:
                if k == sku:
                    tria = it
                    break
        elif peces:
            tria = peces[0][1]
        src = self._entrega_path(tria) if tria else None
        if not src:
            self.send_error(404)
            return
        with PURCHASES_LOCK:
            if tok in PURCHASES:
                PURCHASES[tok]["baixades"] = int(PURCHASES[tok].get("baixades", 0)) + 1
                purchases_save()
        name = os.path.basename(src)
        try:
            size = os.path.getsize(src)
            with open(src, "rb") as f:
                self.send_response(200)
                self.send_header("Content-Type", "application/octet-stream")
                self.send_header("Content-Length", str(size))
                self.send_header("Content-Disposition", 'attachment; filename="%s"' % name.replace('"', ""))
                self.send_header("Cache-Control", "no-store")
                self.end_headers()
                shutil.copyfileobj(f, self.wfile)
        except OSError:
            pass

    def _entrega_zip(self, tok):
        now = time.time()
        with PURCHASES_LOCK:
            e = dict(PURCHASES.get(tok) or {})
        if not e or e.get("expires", 0) < now or e.get("baixades", 0) >= self._entrega_limit(e):
            self.send_error(410)
            return
        files = []
        for k, it in self._entrega_peces(e):
            p = self._entrega_path(it)
            if p:
                files.append(p)
        if not files:
            self.send_error(404)
            return
        tmp = None
        try:
            fd, tmp = tempfile.mkstemp(prefix="sala-entrega-", suffix=".zip")
            os.close(fd)
            with zipfile.ZipFile(tmp, "w", zipfile.ZIP_STORED, allowZip64=True) as z:
                for p in files:
                    z.write(p, arcname=os.path.basename(p))
            with PURCHASES_LOCK:
                if tok in PURCHASES:
                    PURCHASES[tok]["baixades"] = int(PURCHASES[tok].get("baixades", 0)) + 1
                    purchases_save()
            size = os.path.getsize(tmp)
            nom = "fotos-sala.zip"
            with SHOP_LOCK:
                lt = dict(LOTS.get(e.get("lot")) or {})
            if lt.get("titol"):
                nom = re.sub(r"[^A-Za-z0-9._-]+", "-", lt["titol"]).strip("-")[:60] + ".zip"
            with open(tmp, "rb") as f:
                self.send_response(200)
                self.send_header("Content-Type", "application/zip")
                self.send_header("Content-Length", str(size))
                self.send_header("Content-Disposition", 'attachment; filename="%s"' % nom)
                self.send_header("Cache-Control", "no-store")
                self.end_headers()
                shutil.copyfileobj(f, self.wfile)
        except OSError:
            pass
        finally:
            if tmp:
                try:
                    os.unlink(tmp)
                except OSError:
                    pass

    def _diag(self):
        """Diagnòstic de lectura per a problemes de xarxa/SMB (només lectura)."""
        cmds = [
            ("sw_vers", ["sw_vers"]),
            ("procs", ["ps", "-axo", "user,pid,comm"]),
            ("sock445", ["netstat", "-an"]),
            ("smbd_bin", ["ls", "-l", "/usr/sbin/smbd"]),
            ("smbdlog", ["log", "show", "--predicate", 'process == "smbd"', "--last", "15m", "--style", "compact"]),
            ("nsmbconf", ["cat", "/etc/nsmb.conf"]),
            ("smbguest", ["smbutil", "view", "-N", "//127.0.0.1"]),
            ("brew_smbd", ["ls", "-l", "/opt/homebrew/sbin/smbd"]),
            ("rootls", ["ls", "-la", ROOT]),
            ("symlinks", ["find", ROOT, "-maxdepth", "2", "-type", "l"]),
            ("dotted", ["find", ROOT, "-maxdepth", "2", "-name", "._*"]),
            ("dscl_user", ["dscl", ".", "-read", "/Users/" + os.path.basename(os.path.expanduser("~"))]),
            ("shares", ["sharing", "-l"]),
            ("sharepoints", ["dscl", ".", "-list", "/SharePoints"]),
            ("smbprefs", ["defaults", "read", "/Library/Preferences/SystemConfiguration/com.apple.smb.server"]),
            ("smbstat", ["smbutil", "statshares", "-a"]),
            ("launchd_smb", ["launchctl", "list"]),
        ]
        out = {}
        for nom, cmd in cmds:
            try:
                r = subprocess.run(cmd, capture_output=True, timeout=12, text=True)
                txt = (r.stdout or "") + ((" [err] " + r.stderr) if r.stderr else "")
                if nom == "launchd_smb":
                    txt = "\n".join(l for l in txt.splitlines() if "smb" in l.lower() or "afp" in l.lower())
                if nom == "procs":
                    txt = "\n".join(l for l in txt.splitlines()
                                    if any(k in l.lower() for k in ("smbd", "netbiosd", "samba")))
                if nom == "smbdlog":
                    txt = txt[-4500:]
                if nom == "sock445":
                    txt = "\n".join(l for l in txt.splitlines() if ".445" in l)
                out[nom] = {"codi": r.returncode, "sortida": txt.strip()[:4000]}
            except Exception as e:
                out[nom] = {"codi": -1, "sortida": str(e)[:200]}
        out["escolta"] = net_info()
        self._json(200, out)

    def _prova_correu(self, data):
        """Envia un correu de prova amb la clau de Resend desada."""
        d = data or {}
        a = str(d.get("a") or "").strip()
        if "@" not in a:
            self._json(400, {"error": "posa-hi una adreça"})
            return
        ok, err, via = enviar_correu(
            a, "[prova] Correu d'entrega · Ruchy Foto",
            "<div style=\"font-family:-apple-system,Segoe UI,Roboto,sans-serif;font-size:16px\">"
            "<p>Prova del correu d'entrega de la botiga de Ruchy Foto.</p>"
            "<p style=\"color:#666;font-size:14px\">Si veus això, el correu funciona. Remitent: %s</p></div>" % html.escape(MAIL_FROM),
            "Prova del correu d'entrega de la botiga de Ruchy Foto.")
        log("correu: prova a %s %s (%s)%s" % (a, "enviada" if ok else "FALLIDA", via, (" (" + err + ")") if err else ""))
        self._json(200, {"enviat": ok, "error": err, "via": via,
                         "remitent": ("%s <%s>" % (GMAIL_NAME, GMAIL_ADDR)) if via == "gmail" else MAIL_FROM})

    def _gmail_set(self, raw, data):
        clau = ""
        if isinstance(data, dict) and data.get("clau"):
            clau = str(data["clau"])
        elif raw:
            clau = raw.decode("utf-8", "ignore")
        clau = clau.replace(" ", "").replace("-", "").strip().strip('"').strip()
        if not re.fullmatch(r"[a-zA-Z]{16}", clau):
            self._json(400, {"error": "una contrasenya d'aplicació de Google són 16 lletres (es poden escriure amb espais)"})
            return
        try:
            os.makedirs(os.path.dirname(GMAIL_KEY_FILE) or ".", exist_ok=True)
            fd = os.open(GMAIL_KEY_FILE, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
            with os.fdopen(fd, "w", encoding="utf-8") as f:
                f.write(clau.lower() + "\n")
        except OSError as e:
            self._json(500, {"error": "no he pogut desar la contrasenya", "detall": str(e)})
            return
        log("correu: contrasenya d'aplicació del Gmail desada")
        self._json(200, {"ok": True, "correu": True, "correu_via": correu_via(),
                         "adreca": GMAIL_ADDR})

    def _gmail_form(self, tok):
        doc = (GMAIL_HTML.replace("__TOK__", json.dumps(tok))
               .replace("__ADRECA__", html.escape(GMAIL_ADDR))
               .replace("__VIA__", correu_via() or "cap"))
        self._gal_send(doc)

    def _resend_set(self, raw, data):
        clau = ""
        if isinstance(data, dict) and data.get("clau"):
            clau = str(data["clau"]).strip()
        elif raw:
            clau = raw.decode("utf-8", "ignore").strip().strip('"').strip()
        if not clau.startswith("re_"):
            self._json(400, {"error": "això no sembla una clau de Resend (ha de començar per re_)"})
            return
        try:
            os.makedirs(os.path.dirname(MAIL_KEY_FILE) or ".", exist_ok=True)
            fd = os.open(MAIL_KEY_FILE, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
            with os.fdopen(fd, "w", encoding="utf-8") as f:
                f.write(clau + "\n")
        except OSError as e:
            self._json(500, {"error": "no he pogut desar la clau", "detall": str(e)})
            return
        log("correu: clau de Resend desada")
        self._json(200, {"ok": True, "correu": True, "remitent": MAIL_FROM})

    def _enviar_entrega(self, email, tok, sku="", lot=""):
        """Envia al comprador el correu amb l'enllaç de descàrrega."""
        if not email:
            return
        with SHOP_LOCK:
            lt = dict(LOTS.get(lot) or {}) if lot else {}
            it = dict(SHOP.get(sku) or {}) if sku else {}
        titol = (lt.get("titol") if lot else it.get("titol")) or "les teves fotos"
        url = self._entrega_url(tok)
        fins = time.strftime("%d/%m/%Y", time.localtime(time.time() + ENTREGA_DAYS * 86400))
        cos_html = ("<div style=\"font-family:-apple-system,BlinkMacSystemFont,'Segoe UI',Roboto,sans-serif;font-size:16px;line-height:1.6;color:#111\">"
                "<p style=\"font-size:12px;letter-spacing:.16em;text-transform:uppercase;color:#888;margin:0 0 10px\">Ruchy Foto</p>"
                "<h1 style=\"font-size:22px;margin:0 0 14px\">Gràcies per la compra</h1>"
                "<p>Ja tens <b>%s</b>. El teu enllaç de descàrrega és aquí:</p>"
                "<p style=\"margin:22px 0\"><a href=\"%s\" style=\"background:#111;color:#fff;padding:14px 22px;border-radius:10px;text-decoration:none;font-weight:600\">Descarrega les fotos</a></p>"
                "<p style=\"color:#666;font-size:14px\">L'enllaç és personal, funciona fins al %s i admet fins a %d descàrregues. Si el perds, respon a aquest correu i te'n faig un altre.</p>"
                "<p style=\"color:#666;font-size:14px\">Roger · Ruchy Foto · ruchyfoto@gmail.com</p></div>"
                % (html.escape(titol), url, fins, ENTREGA_MAX))
        ok, err, _via = enviar_correu(email, "Les teves fotos · Ruchy Foto", cos_html,
                                "Gràcies per la compra. Descarrega les fotos aquí: %s (enllaç personal, fins al %s, màxim %d descàrregues)." % (url, fins, ENTREGA_MAX))
        log("correu: entrega a %s %s (%s)%s" % (email, "enviada" if ok else "FALLIDA", _via,
                                                (" (" + err + ")") if err else ""))

    def _compra_paga(self, sku):
        with SHOP_LOCK:
            it = dict(SHOP.get(sku) or {})
        if not it or it.get("amagat"):
            self._json(404, {"error": "aquesta peça no existeix"})
            return
        params = [
            ("mode", "payment"),
            ("success_url", SHOP_SITE + "/compra.html?session_id={CHECKOUT_SESSION_ID}"),
            ("cancel_url", SHOP_SITE + "/#botiga"),
            ("line_items[0][quantity]", "1"),
            ("line_items[0][price_data][currency]", (it.get("moneda") or "EUR").lower()),
            ("line_items[0][price_data][unit_amount]", str(int(it.get("preu") or 0))),
            ("line_items[0][price_data][product_data][name]", it.get("titol") or sku),
            ("metadata[sku]", sku),
            ("payment_intent_data[metadata][sku]", sku),
        ]
        if it.get("nota"):
            params.append(("line_items[0][price_data][product_data][description]", it.get("nota")))
        data, err = stripe_api("/checkout/sessions", params)
        if not data:
            log("compra: Stripe ha fallat (%s)" % err)
            self._json(502, {"error": "no he pogut obrir el pagament", "detall": err})
            return
        self._json(200, {"url": data.get("url"), "sessio": data.get("id")})

    def _lot_paga(self, lid):
        with SHOP_LOCK:
            lt = dict(LOTS.get(lid) or {})
            peces = [dict(v) for v in SHOP.values() if v.get("lot") == lid and not v.get("amagat")]
        if not lt or not peces or int(lt.get("preu") or 0) <= 0:
            self._json(404, {"error": "aquest lot no es pot comprar"})
            return
        params = [
            ("mode", "payment"),
            ("success_url", SHOP_SITE + "/compra.html?session_id={CHECKOUT_SESSION_ID}"),
            ("cancel_url", SHOP_SITE + "/#botiga"),
            ("line_items[0][quantity]", "1"),
            ("line_items[0][price_data][currency]", (lt.get("moneda") or "EUR").lower()),
            ("line_items[0][price_data][unit_amount]", str(int(lt.get("preu") or 0))),
            ("line_items[0][price_data][product_data][name]",
             "%s (%d fotos)" % (lt.get("titol") or lid, len(peces))),
            ("metadata[lot]", lid),
            ("payment_intent_data[metadata][lot]", lid),
        ]
        if lt.get("nota"):
            params.append(("line_items[0][price_data][product_data][description]", lt["nota"]))
        data, err = stripe_api("/checkout/sessions", params)
        if not data:
            log("compra: Stripe ha fallat al lot %s (%s)" % (lid, err))
            self._json(502, {"error": "no he pogut obrir el pagament", "detall": err})
            return
        self._json(200, {"url": data.get("url"), "sessio": data.get("id")})

    def _compra_webhook(self, raw, sig):
        if not stripe_sig_ok(raw, sig):
            self._json(400, {"error": "signatura no vàlida"})
            return
        try:
            ev = json.loads(raw.decode() or "{}")
        except Exception:
            self._json(400, {"error": "json no vàlid"})
            return
        tipus = ev.get("type") or ""
        obj = ((ev.get("data") or {}).get("object") or {})
        if tipus in ("checkout.session.completed", "checkout.session.async_payment_succeeded"):
            if (obj.get("payment_status") or "") in ("paid", "no_payment_required"):
                meta = (obj.get("metadata") or {})
                sku = meta.get("sku") or ""
                lot = meta.get("lot") or ""
                email = ((obj.get("customer_details") or {}).get("email") or obj.get("customer_email") or "")
                sid = obj.get("id") or ""
                with PURCHASES_LOCK:
                    ja = any(v.get("sessio") == sid for v in PURCHASES.values())
                if (sku or lot) and not ja:
                    _tok = self._entrega_new(sku, email, sid, lot=lot)
                    log("compra: pagada %s (%s)" % (sku or ("lot " + lot), email))
                    self._enviar_entrega(email, _tok, sku=sku, lot=lot)
        self._json(200, {"ok": True})

    def _compra_entrega(self, sid):
        with PURCHASES_LOCK:
            for tok, v in PURCHASES.items():
                if v.get("sessio") == sid:
                    self._json(200, {"url": self._entrega_url(tok), "sku": v.get("sku") or v.get("lot")})
                    return
        data, err = stripe_api("/checkout/sessions/" + urllib.parse.quote(sid), method="GET")
        if not data:
            self._json(404, {"error": err or "no he trobat el pagament"})
            return
        if (data.get("payment_status") or "") != "paid":
            self._json(409, {"error": "el pagament encara no consta com a fet"})
            return
        meta = (data.get("metadata") or {})
        sku = meta.get("sku") or ""
        lot = meta.get("lot") or ""
        email = ((data.get("customer_details") or {}).get("email") or "")
        tok = self._entrega_new(sku, email, sid, lot=lot)
        self._enviar_entrega(email, tok, sku=sku, lot=lot)
        self._json(200, {"url": self._entrega_url(tok), "sku": sku or lot})

    def do_GET(self):
        _p = urllib.parse.urlparse(self.path).path
        if _p.startswith("/parella/"):
            self._pair_get(_p.split("/", 2)[2].strip("/"))
            return
        if _p.startswith("/s/"):
            parts = _p.split("/", 3)
            sid = parts[2] if len(parts) > 2 else ""
            if len(parts) > 3 and parts[3]:
                self._share_file(sid, parts[3])
            else:
                self._share_get(sid)
            return
        if _p.startswith("/comparteix/"):
            parts = _p.split("/", 3)
            tok = parts[2].strip("/") if len(parts) > 2 else ""
            rest = parts[3].strip("/") if len(parts) > 3 else ""
            if not self._main_token_ok(tok):
                self._json(403, {"error": "cal el token principal"})
                return
            if rest == "json":
                self._share_list()
                return
            self._share_admin(tok)
            return
        if _p.startswith("/c/"):
            parts = _p.split("/", 4)
            tok = parts[2].strip("/") if len(parts) > 2 else ""
            rest = parts[3].strip("/") if len(parts) > 3 else ""
            q = urllib.parse.parse_qs(urllib.parse.urlparse(self.path).query)
            if rest == "baixa":
                self._entrega_file(tok, (q.get("sku") or [""])[0])
            elif rest == "zip":
                self._entrega_zip(tok)
            else:
                self._entrega_get(tok)
            return
        if _p.startswith("/diag/"):
            tok = _p.split("/", 3)[2].strip("/")
            if not self._main_token_ok(tok):
                self._json(403, {"error": "cal el token principal"})
                return
            self._diag()
            return
        if _p.startswith("/gmail/"):
            tok = _p.split("/", 3)[2].strip("/")
            if not self._main_token_ok(tok):
                self._json(403, {"error": "cal el token principal"})
                return
            self._gmail_form(tok)
            return
        if _p.startswith("/clau/"):
            tok = _p.split("/", 3)[2].strip("/")
            if not self._main_token_ok(tok):
                self._json(403, {"error": "cal el token principal"})
                return
            self._clau_form(tok)
            return
        if _p.startswith("/compra/") and _p.rstrip("/").endswith("/entrega"):
            sid = _p.split("/")[2].strip("/")
            self._compra_entrega(sid)
            return
        if _p == "/botiga/public":
            self._shop_public()
            return
        if _p.startswith("/botiga/"):
            parts = _p.split("/", 4)
            a = parts[2].strip("/") if len(parts) > 2 else ""
            rest = parts[3].strip("/") if len(parts) > 3 else ""
            if rest == "vista" and not self._main_token_ok(a):
                self._shop_preview_get(a)
                return
            if not self._main_token_ok(a):
                self._json(403, {"error": "cal el token principal"})
                return
            self._shop_admin(a)
            return
        if _p == "/galeries/public":
            self._gal_public()
            return
        if _p.startswith("/galeries/"):
            tok = _p.split("/", 3)[2].strip("/")
            if not self._main_token_ok(tok):
                self._json(403, {"error": "cal el token principal"})
                return
            self._gal_admin(tok)
            return
        if _p.startswith("/g/"):
            parts = _p.split("/", 4)
            slug = parts[2].strip("/") if len(parts) > 2 else ""
            rest = "/".join(parts[3:]).strip("/") if len(parts) > 3 else ""
            rec = self._gal_rec(slug)
            if not rec:
                self._gal_msg("Galeria no vàlida", "Aquest enllaç no existeix.", 404)
                return
            exp = rec.get("expires") or 0
            if exp and exp < time.time():
                self._gal_msg("Galeria caducada", "Aquesta galeria ja no és disponible.", 410)
                return
            if rest == "surt":
                self.send_response(303)
                self.send_header("Set-Cookie", "%s=; Path=/g/%s; Max-Age=0; HttpOnly; Secure; SameSite=Lax" % (GAL_COOKIE, urllib.parse.quote(slug)))
                self.send_header("Location", "/g/" + urllib.parse.quote(slug))
                self.send_header("Content-Length", "0")
                self.end_headers()
                return
            if rest == "portada":
                _base, _files = self._gal_files(rec)
                if not _files:
                    self.send_error(404)
                    return
                out = gal_preview(os.path.join(_base, _files[0]))
                if not out:
                    self.send_error(404)
                    return
                try:
                    with open(out, "rb") as f:
                        b = f.read()
                    self.send_response(200)
                    self.send_header("Content-Type", "image/jpeg")
                    self.send_header("Content-Length", str(len(b)))
                    self.send_header("Cache-Control", "public, max-age=600")
                    self.end_headers()
                    self.wfile.write(b)
                except OSError:
                    pass
                return
            if rest.startswith("v/") or rest.startswith("d/"):
                self._gal_file(slug, rec, rest)
                return
            if self._gal_cookie_slug() != slug:
                self._gal_login_page(slug, rec)
                return
            self._gal_page(slug, rec)
            return
        if _p.rstrip("/") == "/list":
            self._fotos_list()
            return
        if _p.rstrip("/") == "/fitxers":
            self._fitxers_tot()
            return
        if _p.startswith("/f/"):
            self._fotos_file(_p[3:])
            return
        dl = self._download_parts()
        if dl is not None:
            self._download(*dl)
            return
        info = self._info()
        if info is not None:
            self._json(200, info)
            return
        existeix = self._existeix()
        if existeix is not None:
            self._json(200, existeix)
            return
        carpetes = self._carpetes()
        if carpetes is not None:
            self._json(200, carpetes)
            return
        kind = self._kind()
        if kind == "fotos":
            self._html(PAGE_PHOTOS)
        elif kind == "video":
            self._html(PAGE_VIDEO)
        else:
            self.send_error(404)

    def _drain_body(self, n, cap=32 * 1024 * 1024):
        """Buidar el cos que encara arriba abans de respondre un error.

        Si responem i tanquem sense llegir el tros, el navegador es troba un
        trencament de canonada i ho ensenya com un error de xarxa en lloc del
        missatge de debò.
        """
        left = min(n, cap)
        try:
            while left > 0:
                chunk = self.rfile.read(min(CHUNK, left))
                if not chunk:
                    break
                left -= len(chunk)
        except OSError:
            pass

    def _write_part(self, part, n):
        """Afegeix n bytes del cos de la petició al temporal. True si hi són tots."""
        got = 0
        try:
            with open(part, "ab") as f:
                while got < n:
                    chunk = self.rfile.read(min(CHUNK, n - got))
                    if not chunk:
                        break
                    f.write(chunk)
                    got += len(chunk)
        except OSError as e:
            log("no s'ha pogut escriure el temporal: %s" % e)
            return False
        return got == n

    def _finish_upload(self, part, dest, dest_key, name_hint, kind, uid=None):
        """El fitxer ja hi és sencer al temporal: el comprova, el converteix i el desa."""
        try:
            with open(part, "rb") as f:
                head = f.read(96)
        except OSError:
            head = b""
        ext = sniff_any(head, name_hint)
        if not ext:
            _unlink(part)
            self._json(415, {"error": "aquest fitxer no sembla una foto, un RAW ni un vídeo "
                                      "que sapiguem llegir"})
            return
        if ext == "heic":
            # Les fotos de l'iPhone arriben en HEIC i el navegador de la sala no
            # les sap ensenyar: es converteixen a JPEG abans de desar-les.
            jpg = part + ".jpg"
            if not convert_heic(part, jpg):
                _unlink(part)
                _unlink(jpg)
                self._json(415, {"error": "no s'ha pogut convertir aquesta foto HEIC"})
                return
            _unlink(part)
            part = jpg
            ext = "jpg"
            log("HEIC convertit a JPEG (%d bytes)" % os.path.getsize(part))
        limiter = self.server.video_limiter if kind == "video" else self.server.photo_limiter
        if not limiter.allow():
            _unlink(part)
            self._json(429, {"error": "massa pujades de cop, espera una estona"})
            return
        name = final_name(name_hint, ext)
        path = os.path.join(dest, name)
        if os.path.exists(path):
            name = final_name(name_hint, ext, unique=True)
            path = os.path.join(dest, name)
        try:
            size = os.path.getsize(part)
            os.replace(part, path)
        except OSError as e:
            _unlink(part)
            self._json(500, {"error": "no s'ha pogut desar (%s)" % e})
            return
        log("%s -> %s/%s (%d bytes)" % (kind, dest_key, name, size))
        if uid:
            # Deixem una nota que aquesta pujada ja està feta: si la resposta es
            # perd pel camí i el mòbil repeteix l'últim tros, no volem un duplicat.
            try:
                with open(os.path.join(part_dir(), uid + ".done"), "w", encoding="utf-8") as f:
                    json.dump({"name": name, "dir": dest_key, "bytes": size}, f)
            except OSError:
                pass
        self._json(200, {"ok": True, "name": name, "dir": dest_key, "bytes": size})

    def do_POST(self):
        _pp = urllib.parse.urlparse(self.path).path
        if _pp.startswith("/g/") and _pp.rstrip("/").endswith("/entra"):
            try:
                n = int(self.headers.get("Content-Length") or 0)
            except ValueError:
                n = 0
            raw = self.rfile.read(min(n, 8 * 1024)) if n > 0 else b""
            slug = _pp.split("/")[2].strip("/")
            self._gal_login_post(slug, raw)
            return
        if _pp.startswith("/clau/"):
            tok = _pp.split("/", 3)[2].strip("/")
            if not self._main_token_ok(tok):
                self._json(403, {"error": "cal el token principal"})
                return
            try:
                n = int(self.headers.get("Content-Length") or 0)
            except ValueError:
                n = 0
            raw = self.rfile.read(min(n, 16 * 1024)) if n > 0 else b"{}"
            try:
                data = json.loads(raw.decode() or "{}")
            except Exception:
                self._json(400, {"error": "json no vàlid"})
                return
            self._clau_set(data)
            return
        if _pp.startswith("/prova-correu/"):
            tok = _pp.split("/", 3)[2].strip("/")
            if not self._main_token_ok(tok):
                self._json(403, {"error": "cal el token principal"})
                return
            try:
                n = int(self.headers.get("Content-Length") or 0)
            except ValueError:
                n = 0
            raw = self.rfile.read(min(n, 8 * 1024)) if n > 0 else b"{}"
            try:
                data = json.loads(raw.decode() or "{}")
            except Exception:
                data = {}
            self._prova_correu(data)
            return
        if _pp.startswith("/gmail/"):
            tok = _pp.split("/", 3)[2].strip("/")
            if not self._main_token_ok(tok):
                self._json(403, {"error": "cal el token principal"})
                return
            try:
                n = int(self.headers.get("Content-Length") or 0)
            except ValueError:
                n = 0
            raw = self.rfile.read(min(n, 8 * 1024)) if n > 0 else b""
            try:
                data = json.loads(raw.decode() or "{}")
            except Exception:
                data = {}
            self._gmail_set(raw, data)
            return
        if _pp.startswith("/resend/"):
            tok = _pp.split("/", 3)[2].strip("/")
            if not self._main_token_ok(tok):
                self._json(403, {"error": "cal el token principal"})
                return
            try:
                n = int(self.headers.get("Content-Length") or 0)
            except ValueError:
                n = 0
            raw = self.rfile.read(min(n, 16 * 1024)) if n > 0 else b""
            try:
                data = json.loads(raw.decode() or "{}")
            except Exception:
                data = {}
            self._resend_set(raw, data)
            return
        if _pp.startswith("/compra/"):
            rest = _pp[len("/compra/"):].strip("/")
            if rest == "webhook":
                try:
                    n = int(self.headers.get("Content-Length") or 0)
                except ValueError:
                    n = 0
                raw = self.rfile.read(min(n, 512 * 1024)) if n > 0 else b""
                self._compra_webhook(raw, self.headers.get("Stripe-Signature"))
                return
            if rest.endswith("/paga"):
                qui = rest[:-5].strip("/")
                if qui.startswith("lot/"):
                    self._lot_paga(qui[4:].strip("/"))
                else:
                    self._compra_paga(qui)
                return
            self._json(404, {"error": "no hi és"})
            return
        if _pp.startswith("/botiga/"):
            _parts = _pp.split("/", 4)
            tok = _parts[2].strip("/") if len(_parts) > 2 else ""
            _rest = "/".join(_parts[3:]).strip("/") if len(_parts) > 3 else ""
            if not self._main_token_ok(tok):
                self._json(403, {"error": "cal el token principal"})
                return
            try:
                n = int(self.headers.get("Content-Length") or 0)
            except ValueError:
                n = 0
            raw = self.rfile.read(min(n, 16 * 1024)) if n > 0 else b"{}"
            try:
                data = json.loads(raw.decode() or "{}")
            except Exception:
                self._json(400, {"error": "json no vàlid"})
                return
            if _rest == "buida":
                self._shop_buida(data)
                return
            if _rest == "importa":
                self._shop_importa(data)
                return
            if _rest.startswith("lot/") and _rest.endswith("/retitula"):
                self._lot_retitula(urllib.parse.unquote(_rest[4:-9].strip("/")), data)
                return
            if _rest:
                self._shop_edit(urllib.parse.unquote(_rest), data)
                return
            self._shop_create(data)
            return
        if _pp.startswith("/galeries/"):
            tok = _pp.split("/", 3)[2].strip("/")
            if not self._main_token_ok(tok):
                self._json(403, {"error": "cal el token principal"})
                return
            try:
                n = int(self.headers.get("Content-Length") or 0)
            except ValueError:
                n = 0
            raw = self.rfile.read(min(n, 16 * 1024)) if n > 0 else b"{}"
            try:
                data = json.loads(raw.decode() or "{}")
            except Exception:
                self._json(400, {"error": "json no vàlid"})
                return
            self._gal_create(data)
            return
        if _pp.startswith("/comparteix/"):
            tok = _pp.split("/", 3)[2].strip("/")
            if not self._main_token_ok(tok):
                self._json(403, {"error": "cal el token principal"})
                return
            try:
                n = int(self.headers.get("Content-Length") or 0)
            except ValueError:
                n = 0
            raw = self.rfile.read(min(n, 16 * 1024)) if n > 0 else b"{}"
            try:
                data = json.loads(raw.decode() or "{}")
            except Exception:
                self._json(400, {"error": "json no vàlid"})
                return
            self._share_new(data)
            return
        if _pp.rstrip("/") == "/parella/nova":
            self._pair_new()
            return
        if _pp.startswith("/parella/"):
            try:
                n = int(self.headers.get("Content-Length") or 0)
            except ValueError:
                n = 0
            raw = self.rfile.read(min(n, 64 * 1024)) if n > 0 else b"{}"
            try:
                data = json.loads(raw.decode() or "{}")
            except Exception:
                self._json(400, {"error": "json no vàlid"})
                return
            self._pair_put(_pp.split("/", 2)[2].strip("/"), data)
            return
        if self._update_token_ok():
            self.do_update()
            return
        kind = self._kind()
        if not kind:
            self.send_error(404)
            return
        u = urllib.parse.urlparse(self.path)
        q = urllib.parse.parse_qs(u.query)

        def one(key, default=""):
            return (q.get(key) or [default])[0]

        want = one("dir") or (DEST_VIDEO if kind == "video" else photos_dest_name())
        dest = upload_dir(want)
        if dest is None:
            self._json(400, {"error": "aquesta carpeta no es pot fer servir"})
            return

        try:
            total = int(one("size") or 0)
        except ValueError:
            total = 0
        uid = one("upload")
        chunked = bool(uid) and total > 0

        try:
            n = int(self.headers.get("Content-Length") or 0)
        except ValueError:
            n = 0
        if n <= 0:
            self._json(400, {"error": "no ha arribat cap fitxer"})
            return

        if chunked:
            if not valid_upload_id(uid):
                self._drain_body(n)
                self._json(400, {"error": "identificador de pujada no vàlid"})
                return
            if total > MAX_FILE:
                self._drain_body(n)
                self._json(413, {"error": "el fitxer és massa gran (màxim 8 GB)"})
                return
            try:
                offset = int(one("offset") or 0)
            except ValueError:
                offset = 0
            if offset < 0 or offset > total:
                self._drain_body(n)
                self._json(400, {"error": "posició de pujada no vàlida"})
                return
            part = os.path.join(part_dir(), uid + ".part")
            fet = os.path.getsize(part) if os.path.exists(part) else 0
            if fet == 0:
                # Si aquesta pujada ja va acabar i el client repeteix l'últim tros
                # (perquè s'ha perdut la resposta), li tornem el mateix resultat.
                marker = os.path.join(part_dir(), uid + ".done")
                if os.path.exists(marker):
                    try:
                        with open(marker, "r", encoding="utf-8") as f:
                            previ = json.load(f)
                    except (OSError, ValueError):
                        previ = {}
                    if previ.get("name"):
                        self._json(200, {"ok": True, "name": previ["name"],
                                         "dir": previ.get("dir", want),
                                         "bytes": previ.get("bytes", total),
                                         "repetit": True})
                        return
            if offset != fet:
                # el navegador i el servidor no van pel mateix compte: que reprengui
                self._drain_body(n)
                self._json(409, {"error": "desfasat", "offset": fet, "size": total})
                return
            if n > total - offset:
                self._drain_body(n)
                self._json(400, {"error": "el tros és més gran del que queda"})
                return
            if not self._write_part(part, n):
                self._json(400, {"error": "la pujada s'ha tallat a mitges, torna-ho a provar"})
                return
            fet = os.path.getsize(part)
            if fet < total:
                self._json(200, {"ok": True, "received": fet, "size": total})
                return
            self._finish_upload(part, dest, want, one("name"), kind, uid)
            return

        # Pujada d'un sol cop (la d'abans, per si algun navegador té la pàgina
        # vella a la memòria cau): un POST amb el fitxer sencer.
        limit = MAX_VIDEO if kind == "video" else MAX_PHOTO
        if n > limit:
            self.close_connection = True
            self._json(413, {"error": "el fitxer és massa gran (màxim %s); "
                                      "recarrega la pàgina per pujar-lo a trossos"
                                      % ("2 GB" if kind == "video" else "25 MB")})
            return
        part = os.path.join(part_dir(), secrets.token_hex(8) + ".part")
        if not self._write_part(part, n):
            _unlink(part)
            self._json(400, {"error": "la pujada s'ha tallat a mitges, torna-ho a provar"})
            return
        self._finish_upload(part, dest, want, one("name"), kind)


# --------------------------------------------------------------------- engegada

class PhotosServer(http.server.ThreadingHTTPServer):
    daemon_threads = True


class UploadServer(http.server.ThreadingHTTPServer):
    daemon_threads = True

    def __init__(self, addr, handler):
        super().__init__(addr, handler)
        self.is_updating = False
        self.update_limiter = Limiter(3, 10)
        self.photo_limiter = Limiter(40, 400)
        self.video_limiter = Limiter(10, 60)
        self.download_limiter = Limiter(300, 9000)

    def handle_error(self, request, client_address):
        import sys
        if sys.exc_info()[0] in (BrokenPipeError, ConnectionResetError, TimeoutError):
            return                      # el mòbil s'ha desconnectat: no cal escriure cap error
        super().handle_error(request, client_address)


def sweep_tmp():
    """Esborra temporals de pujades que es van quedar a mitges fa més d'un dia."""
    cutoff = time.time() - 86400
    for name in sorted(UPLOAD_DIRS | {PART_DIR_NAME}):
        d = os.path.join(ROOT, name)
        try:
            for n in os.listdir(d):
                if n.startswith(".tmp-") or n.endswith(".part"):
                    p = os.path.join(d, n)
                    if os.path.getmtime(p) < cutoff:
                        os.unlink(p)
        except OSError:
            pass


def _restart_into(path):
    """Espera que s'acabin les peticions en curs i rellança el procés amb el fitxer nou.

    Es fa amb execv, o sigui el mateix procés i el mateix PID: si el fitxer nou
    tingués un error d'arrencada, el launchd tornaria a engegar el de sempre
    (fotos-sala.py), que segueix sencer.
    """
    time.sleep(1.0)
    t0 = time.time()
    n = 0
    while time.time() - t0 < 25:
        with ACTIVE_LOCK:
            n = ACTIVE
        if n == 0:
            break
        time.sleep(0.3)
    log("reiniciant amb %s (quedaven %d peticions)" % (path, n))
    try:
        sys.stdout.flush()
        os.execv(sys.executable, [sys.executable, path])
    except Exception as e:
        log("no s'ha pogut reiniciar: %s" % e)


def sweep_loop():
    """Passa l'escombra cada mitja hora, sense haver de reiniciar el servidor."""
    while True:
        time.sleep(1800)
        try:
            sweep_tmp()
        except Exception as e:
            log("escombrat fallit: %s" % e)


def install_signals(upload, photos):
    """SIGTERM: acaba les peticions en curs i plega (per actualitzar sense tallar res)."""
    def bye(signum, frame):
        log("arriba el senyal %d: acabo les peticions en curs i plego" % signum)
        threading.Thread(target=_drain, args=(upload, photos), daemon=True).start()

    for sig in (signal.SIGTERM, signal.SIGINT):
        try:
            signal.signal(sig, bye)
        except (ValueError, OSError):
            pass


def _drain(upload, photos):
    for srv in (upload, photos):
        threading.Thread(target=srv.shutdown, daemon=True).start()
    t0 = time.time()
    n = 0
    while time.time() - t0 < 25:
        with ACTIVE_LOCK:
            n = ACTIVE
        if n == 0:
            break
        time.sleep(0.3)
    log("plego (quedaven %d peticions)" % n)
    os._exit(0)


def main():
    sweep_tmp()
    tok = read_token()
    if tok:
        log("versió %s" % SALA_SERVER_VERSION)
        log("fotos:  /puja/%s" % tok)
        log("vídeos: /puja-video/%s" % tok)
        log("baixa:  /baixa/%s  (llista) i /baixa/%s/<nom>  (?dir=fotos-familia)" % (tok, tok))
        log("esborrar: DELETE /baixa/%s/<nom>  (els que han pujat les pàgines)" % tok)
        log("info:   /info/%s" % tok)
        log("existeix: /existeix/%s?dir=&name=&size=" % tok)
        log("actualitza: POST /actualitza/%s" % tok)
        log("cancel·lar: DELETE /puja/%s?upload=<id>" % tok)
        log("carpetes: GET /carpetes/%s" % tok)
        log("destins: %s" % ", ".join(k for k, _ in UPLOAD_CHOICES))
        log("HEIC: conversors %s" % (", ".join(HEIC_CHAIN) or "CAP (les fotos HEIC no es podran pujar)"))
    else:
        log("ATENCIÓ: no hi ha token a %s; les pàgines de pujada no respondran" % TOKEN_FILE)
    log("fotos a http://0.0.0.0:%d (arrel %s)" % (PORT_PHOTOS, ROOT))
    log("pujada a http://127.0.0.1:%d (fotos -> %s, vídeos -> %s)" % (PORT_UPLOAD, DEST_PHOTOS, DEST_VIDEO))
    global PAIR_LIMIT, SHARES, GALS, GAL_LIMIT
    PAIR_LIMIT = Limiter(10, 120)
    SHARES = shares_load()
    GALS = gal_load()
    globals()["SHOP"] = shop_load()
    globals()["PURCHASES"] = purchases_load()
    GAL_LIMIT = Limiter(20, 300)
    photos = PhotosServer(("0.0.0.0", PORT_PHOTOS), PhotoHandler)
    upload = UploadServer(("127.0.0.1", PORT_UPLOAD), UploadHandler)
    # Els ports ja estan lligats: si hem arrencat bé, ara sí que fem bo el
    # fitxer nou. Si el procés hagués petat abans, el launchd tornaria a
    # engegar el fotos-sala.py de sempre, que segueix sencer.
    promote_self()
    install_signals(upload, photos)
    threading.Thread(target=sweep_loop, daemon=True).start()
    threading.Thread(target=upload.serve_forever, daemon=True).start()
    photos.serve_forever()


if __name__ == "__main__":
    main()
