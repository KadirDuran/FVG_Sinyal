"""Tunel kapisi: 127.0.0.1:8767. Cloudflare tuneli YALNIZCA buraya baglanir; her istek parola ister.
Yerel ekran (127.0.0.1:8765) parolasiz kalir. Kullanici adi: fvg, parola: tunel_sifre.txt."""
import base64, hmac, secrets, threading, time
from http.server import ThreadingHTTPServer
from pathlib import Path

PORT = 8767
SIFRE = Path(__file__).with_name("tunel_sifre.txt")

def baslat(Handler):
    if not SIFRE.exists(): SIFRE.write_text(secrets.token_urlsafe(18), encoding="utf-8")
    beklenen = b"Basic " + base64.b64encode(b"fvg:" + SIFRE.read_text(encoding="utf-8").strip().encode())

    class Korumali(Handler):
        def do_GET(self):
            gelen = (self.headers.get("Authorization") or "").encode("latin-1", "replace")
            if not hmac.compare_digest(gelen, beklenen):
                if gelen: time.sleep(1)                      # parola deneme hizini dusur
                self.send_response(401)
                self.send_header("WWW-Authenticate", 'Basic realm="FVG Sinyal"')
                self.send_header("Content-Length", "0"); self.end_headers(); return
            super().do_GET()

    s = ThreadingHTTPServer(("127.0.0.1", PORT), Korumali)
    threading.Thread(target=s.serve_forever, daemon=True, name="tunel-kapisi").start()
