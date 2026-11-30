#!/usr/bin/env python3
"""Relais d'impression Canon SELPHY : reçoit un PDF depuis la page Polaroids du site et l'envoie à CUPS.

Un navigateur ne sait pas parler IPP à l'imprimante, et le site n'est pas sur le réseau local : cette page appelle donc
ce petit service HTTP, qui tourne sur un poste du réseau du coworking où la file CUPS existe (voir README.md).

  POST /print?name=<nom>   corps = PDF (Content-Type: application/pdf)  ->  {"ok": true, "job": "..."}
  GET  /status                                                       ->  {"ok": true, "printer": "...", "state": "..."}

Sécurité : n'accepte que les requêtes dont l'en-tête Origin est dans ALLOWED_ORIGINS (un site tiers ouvert dans le
navigateur ne peut pas imprimer), PDF uniquement (en-tête %PDF), 15 Mo max, un travail à la fois.
"""
import json
import os
import time
import subprocess
import re
import socket
import ssl
import tempfile
import threading
from http.server import BaseHTTPRequestHandler, HTTPServer
from socketserver import ThreadingMixIn
from urllib.parse import parse_qs, urlparse

PRINTER = os.environ.get("SELPHY_PRINTER", "Canon_SELPHY_CP1300")
HOST = os.environ.get("SELPHY_RELAY_HOST", "127.0.0.1")
PORT = int(os.environ.get("SELPHY_RELAY_PORT", "8631"))
ALLOWED_ORIGINS = set(filter(None, os.environ.get("SELPHY_ALLOWED_ORIGINS", "https://www.coworking-metz.fr,https://dev.coworking-metz.fr").split(",")))
TLS_CERT = os.environ.get("SELPHY_TLS_CERT")  # optionnel : sert le relais en HTTPS (requis pour être appelé depuis une page https hors localhost)
TLS_KEY = os.environ.get("SELPHY_TLS_KEY")
PRINT_CMD = os.environ.get("SELPHY_PRINT_CMD", "lp")  # remplaçable pour les tests
MAX_BYTES = 15 * 1024 * 1024
lock = threading.Lock()


def printer_reachable():
    """Vrai si l'imprimante répond sur le réseau (elle ne répond plus quand elle est éteinte ou en veille profonde)."""
    if os.environ.get("SELPHY_SKIP_CHECK"):
        return True
    out = subprocess.run(["lpstat", "-v", PRINTER], stdout=subprocess.PIPE, stderr=subprocess.PIPE, universal_newlines=True).stdout
    m = re.search(r"://([^/:\s]+)", out)
    if not m:
        return True  # file locale ou inconnue : on laisse CUPS décider
    try:
        socket.create_connection((m.group(1), 631), timeout=3).close()
        return True
    except OSError:
        return False


HISTORY_FILE = os.environ.get("SELPHY_HISTORY", os.path.join(os.path.dirname(os.path.abspath(__file__)), "jobs.json"))
history_lock = threading.Lock()


def history_load():
    try:
        with open(HISTORY_FILE) as f:
            return json.load(f)
    except (OSError, ValueError):
        return []


def history_add(job_id, name):
    with history_lock:
        items = history_load()
        items.append({"id": job_id, "name": name, "at": int(time.time())})
        try:
            with open(HISTORY_FILE, "w") as f:
                json.dump(items[-300:], f)
        except OSError:
            pass


def lp_env():
    env = dict(os.environ)
    env["LC_ALL"] = "C"
    return env


def cups(*args):
    return subprocess.run(list(args), stdout=subprocess.PIPE, stderr=subprocess.PIPE, universal_newlines=True, env=lp_env(), timeout=15).stdout


def queue_snapshot():
    """Travaux envoyés par ce relais (nom + heure), avec leur état d'après CUPS : en cours, en attente, terminé."""
    pending = set(re.findall(r"^(\S+-\d+)\s", cups("lpstat", "-o", PRINTER), re.M))
    printing = re.search(r"now printing (\S+-\d+)", cups("lpstat", "-p", PRINTER))
    printing = printing.group(1) if printing else None
    state = cups("lpstat", "-p", PRINTER).strip().splitlines()
    jobs = []
    for h in reversed(history_load()):
        if h["id"] == printing:
            st = "printing"
        elif h["id"] in pending:
            st = "waiting"
        else:
            st = "done"
        jobs.append({"id": h["id"], "name": h["name"], "at": h["at"], "state": st})
    return {"printer": PRINTER, "reachable": printer_reachable(), "state": state[0] if state else "", "pending": len(pending), "jobs": jobs[:60]}


PAGE = """<!doctype html>
<html lang="fr"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1">
<title>Impressions Selphy</title>
<style>
:root{--ink:#2a2c2b;--muted:#6b6f6d;--line:#e6e2d8;--accent:#eab234;--bg:#faf8f2;--card:#fff;--ok:#3f7d3a;--bad:#b3261e}
@media(prefers-color-scheme:dark){:root{--ink:#f1efe8;--muted:#a3a7a5;--line:#3a3d3c;--bg:#1d1f1e;--card:#262928}}
*{box-sizing:border-box}body{margin:0;background:var(--bg);color:var(--ink);font:16px/1.4 system-ui,sans-serif}
main{max-width:760px;margin:0 auto;padding:1.2rem 16px 3rem}
h1{font-size:1.4rem;margin:.2rem 0 1rem}
.top{display:flex;flex-wrap:wrap;gap:.6rem;align-items:center;margin-bottom:1rem}
.pill{display:inline-flex;align-items:center;gap:.4rem;padding:.3rem .8rem;border-radius:999px;background:var(--card);border:1px solid var(--line);font-size:.9rem;font-weight:600}
.dot{width:.65rem;height:.65rem;border-radius:50%;background:var(--muted)}.ok .dot{background:var(--ok)}.bad .dot{background:var(--bad)}
ul{list-style:none;margin:0;padding:0;display:grid;gap:.5rem}
li{display:flex;align-items:center;gap:.8rem;padding:.7rem .9rem;background:var(--card);border:1px solid var(--line);border-radius:10px}
li .name{flex:1;min-width:0;font-weight:600;overflow:hidden;text-overflow:ellipsis;white-space:nowrap}
li small{color:var(--muted);display:block;font-weight:400}
.tag{flex:none;padding:.2rem .7rem;border-radius:999px;font-size:.82rem;font-weight:700}
.printing{background:var(--accent);color:#2a2c2b}.waiting{border:1px solid var(--accent)}.done{color:var(--ok);border:1px solid var(--line)}
.empty{color:var(--muted);padding:1rem 0}
</style></head><body><main>
<h1>Impressions Selphy</h1>
<div class="top"><span class="pill" id="reach"><span class="dot"></span><span id="reachtxt">…</span></span><span class="pill" id="pending"></span><span class="pill" id="updated"></span></div>
<ul id="jobs"></ul><p class="empty" id="empty" hidden>Aucune impression envoyée depuis le relais pour l’instant.</p>
</main>
<script>
const L={printing:"En cours",waiting:"En attente",done:"Terminé"};
const fmt=t=>new Date(t*1000).toLocaleString("fr-FR",{weekday:"short",day:"numeric",month:"short",hour:"2-digit",minute:"2-digit"});
async function load(){
  try{
    const r=await fetch("api/queue",{cache:"no-store"});const q=await r.json();
    const reach=document.getElementById("reach");reach.className="pill "+(q.reachable?"ok":"bad");
    document.getElementById("reachtxt").textContent=q.reachable?"Imprimante joignable":"Imprimante injoignable (éteinte ou en veille ?)";
    document.getElementById("pending").textContent=q.pending+" en file";
    document.getElementById("updated").textContent="mis à jour "+new Date().toLocaleTimeString("fr-FR");
    const ul=document.getElementById("jobs");ul.innerHTML="";
    q.jobs.forEach(j=>{const li=document.createElement("li");
      const n=document.createElement("div");n.className="name";n.textContent=j.name;const s=document.createElement("small");s.textContent=fmt(j.at)+" · "+j.id;n.appendChild(s);
      const t=document.createElement("span");t.className="tag "+j.state;t.textContent=L[j.state];li.append(n,t);ul.appendChild(li)});
    document.getElementById("empty").hidden=q.jobs.length>0;
  }catch(e){document.getElementById("reachtxt").textContent="Relais injoignable"}
}
load();setInterval(load,4000);
</script></body></html>
"""


class ThreadingHTTPServer(ThreadingMixIn, HTTPServer):  # (absent de Python 3.6)
    daemon_threads = True


class Handler(BaseHTTPRequestHandler):
    server_version = "selphy-relay"

    def _cors(self):
        origin = self.headers.get("Origin", "")
        if origin in ALLOWED_ORIGINS:
            self.send_header("Access-Control-Allow-Origin", origin)
            self.send_header("Vary", "Origin")
            self.send_header("Access-Control-Allow-Methods", "GET, POST, OPTIONS")
            self.send_header("Access-Control-Allow-Headers", "Content-Type")
            self.send_header("Access-Control-Allow-Private-Network", "true")
            self.send_header("Access-Control-Max-Age", "600")
            return True
        return False

    def _json(self, code, data):
        body = json.dumps(data).encode()
        self.send_response(code)
        self._cors()
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def _origin_ok(self):
        return self.headers.get("Origin", "") in ALLOWED_ORIGINS

    def do_OPTIONS(self):
        self.send_response(204 if self._origin_ok() else 403)
        self._cors()
        self.send_header("Content-Length", "0")
        self.end_headers()

    def do_GET(self):
        path = urlparse(self.path).path
        if path in ("/", "/index.html"):
            body = PAGE.encode()
            self.send_response(200)
            self.send_header("Content-Type", "text/html; charset=utf-8")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            return self.wfile.write(body)
        if path == "/api/queue":  # lu par la page ci-dessus (même origine : pas d'en-tête Origin) ; refus pour les autres sites
            if self.headers.get("Origin") and not self._origin_ok():
                return self._json(403, {"ok": False, "error": "origine refusée"})
            return self._json(200, queue_snapshot())
        if path != "/status":
            return self._json(404, {"ok": False, "error": "inconnu"})
        if not self._origin_ok():
            return self._json(403, {"ok": False, "error": "origine refusée"})
        r = subprocess.run(["lpstat", "-p", PRINTER], stdout=subprocess.PIPE, stderr=subprocess.PIPE, universal_newlines=True)
        self._json(200 if r.returncode == 0 else 503, {"ok": r.returncode == 0, "printer": PRINTER, "state": (r.stdout or r.stderr).strip()})

    def do_POST(self):
        url = urlparse(self.path)
        if url.path != "/print":
            return self._json(404, {"ok": False, "error": "inconnu"})
        if not self._origin_ok():
            return self._json(403, {"ok": False, "error": "origine refusée"})
        try:
            size = int(self.headers.get("Content-Length", "0"))
        except ValueError:
            size = 0
        if size <= 0 or size > MAX_BYTES:
            return self._json(413, {"ok": False, "error": "PDF vide ou trop gros"})
        data = self.rfile.read(size)
        if not data.startswith(b"%PDF"):
            return self._json(415, {"ok": False, "error": "ce n'est pas un PDF"})
        if not printer_reachable():
            return self._json(503, {"ok": False, "error": "La Selphy ne répond pas sur le réseau : elle est éteinte ou en veille. Allumez-la ou réveillez-la (touche), puis réessayez."})
        name = (parse_qs(url.query).get("name", ["polaroid"])[0] or "polaroid")[:60]
        if not lock.acquire(blocking=False):
            return self._json(429, {"ok": False, "error": "une impression est déjà en cours d'envoi, réessayez dans un instant"})
        try:
            with tempfile.NamedTemporaryFile(suffix=".pdf", delete=False) as f:
                f.write(data)
            try:
                r = subprocess.run([PRINT_CMD, "-d", PRINTER, "-t", "Polaroid " + name, f.name], stdout=subprocess.PIPE, stderr=subprocess.PIPE, universal_newlines=True, timeout=60)
            finally:
                os.unlink(f.name)
            if r.returncode != 0:
                return self._json(502, {"ok": False, "error": "CUPS a refusé le travail : " + (r.stderr or r.stdout).strip()[:200]})
            m = re.search(r"request id is (\S+)", r.stdout)
            if m:
                history_add(m.group(1), name)
            self._json(200, {"ok": True, "job": r.stdout.strip()})
        except subprocess.TimeoutExpired:
            self._json(504, {"ok": False, "error": "CUPS ne répond pas"})
        finally:
            lock.release()

    def log_message(self, fmt, *args):
        print("%s %s" % (self.address_string(), fmt % args), flush=True)


if __name__ == "__main__":
    httpd = ThreadingHTTPServer((HOST, PORT), Handler)
    scheme = "http"
    if TLS_CERT and TLS_KEY:
        ctx = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
        ctx.load_cert_chain(TLS_CERT, TLS_KEY)
        httpd.socket = ctx.wrap_socket(httpd.socket, server_side=True)
        scheme = "https"
    print("selphy-relay sur %s://%s:%d -> file CUPS %s, origines %s" % (scheme, HOST, PORT, PRINTER, sorted(ALLOWED_ORIGINS)), flush=True)
    httpd.serve_forever()
