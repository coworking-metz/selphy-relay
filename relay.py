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
import subprocess
import re
import socket
import ssl
import tempfile
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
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
        if urlparse(self.path).path != "/status":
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
