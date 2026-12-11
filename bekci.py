# Bekci: sinyal sunucusunu (app.py) her dakika kontrol eder, kapali veya takili ise yeniden baslatir.
# Zamanlanmis Gorev her 5 dakikada bir bunu calistirir; zaten calisiyorsa ikinci kopya hemen cikar.
import re, socket, subprocess, sys, time, urllib.request
from pathlib import Path

KOK = Path(__file__).resolve().parent
PORT, KILIT_PORT = 8765, 8766
NABIZ = KOK / "nabiz.txt"
LOG = KOK / "bekci.log"
PYW = Path(sys.executable).with_name("pythonw.exe")
BASLANGIC_PAYI = 300          # yeni baslayan sunucuya ilk veriyi cekmesi icin verilen sure (sn)
NABIZ_SINIRI = 180            # Telegram/analiz dongusu bu kadar sn sessizse takili sayilir

def yaz(m):
    with LOG.open("a", encoding="utf-8") as f: f.write(time.strftime("%d/%m %H:%M:%S ") + m + "\n")
    try:                                   # 1 MB'i gecerse sondan yarisini tut
        if LOG.stat().st_size > 1_000_000: LOG.write_text(LOG.read_text(encoding="utf-8")[-500_000:], encoding="utf-8")
    except OSError: pass

def http_ok():
    try:
        with urllib.request.urlopen(f"http://127.0.0.1:{PORT}/", timeout=20) as r: return r.status == 200
    except Exception: return False

def nabiz_yasi():
    try: return time.time() - int(NABIZ.read_text())
    except (OSError, ValueError): return 1e9

def port_pid():
    try: out = subprocess.run(["netstat", "-ano", "-p", "TCP"], capture_output=True, text=True, creationflags=0x08000000).stdout
    except OSError: return None
    for s in out.splitlines():
        p = s.split()
        if len(p) >= 5 and p[1].endswith(f":{PORT}") and p[3] == "LISTENING": return int(p[4])
    return None

def durdur():
    pid = port_pid()
    if pid: subprocess.run(["taskkill", "/PID", str(pid), "/T", "/F"], capture_output=True, creationflags=0x08000000)
    time.sleep(3)

def baslat():
    out = open(KOK / "sunucu.log", "a", encoding="utf-8")
    subprocess.Popen([str(PYW), "app.py"], cwd=KOK, stdout=out, stderr=out,
                     creationflags=0x00000008 | 0x00000200)   # DETACHED_PROCESS | NEW_PROCESS_GROUP
    return time.time()

def bildir(m):
    try:
        sys.path.insert(0, str(KOK)); import tg; tg.gonder(m)
    except Exception as e: yaz(f"telegram uyarisi gonderilemedi: {e}")

# ---------------- Cloudflare tuneli (parolali kapi: 127.0.0.1:8767) ----------------
# "tunel_acik.txt" varsa tunel acik tutulur; dosyayi silersen en gec 1 dk icinde kapanir.
CF = KOK / "cloudflared" / "cloudflared.exe"
CF_LOG = KOK / "cloudflared" / "tunel.log"
TUNEL_ACIK, TUNEL_ADRES = KOK / "tunel_acik.txt", KOK / "tunel_adresi.txt"

def cf_calisiyor():
    r = subprocess.run(["tasklist", "/FI", "IMAGENAME eq cloudflared.exe", "/NH"], capture_output=True, text=True, creationflags=0x08000000)
    return "cloudflared.exe" in r.stdout

def tunel():
    if not TUNEL_ACIK.exists():
        if cf_calisiyor():
            subprocess.run(["taskkill", "/IM", "cloudflared.exe", "/F"], capture_output=True, creationflags=0x08000000)
            TUNEL_ADRES.unlink(missing_ok=True); yaz("tunel kapatildi")
        return
    if not CF.exists(): return
    if not cf_calisiyor():
        CF_LOG.unlink(missing_ok=True); TUNEL_ADRES.unlink(missing_ok=True)
        subprocess.Popen([str(CF), "tunnel", "--no-autoupdate", "--url", "http://127.0.0.1:8767", "--logfile", str(CF_LOG)],
                         cwd=CF.parent, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, creationflags=0x08000000 | 0x00000200)
        yaz("tunel baslatildi"); time.sleep(15)
    if not TUNEL_ADRES.exists() and CF_LOG.exists():
        m = re.search(r"https://(?!api\.)[a-z0-9-]+\.trycloudflare\.com", CF_LOG.read_text(encoding="utf-8", errors="ignore"))
        if m: TUNEL_ADRES.write_text(m.group(0), encoding="utf-8"); yaz(f"tunel adresi: {m.group(0)}")


def main():
    kilit = socket.socket()
    try: kilit.bind(("127.0.0.1", KILIT_PORT))      # tek kopya
    except OSError: return
    yaz("bekci basladi")
    son_baslatma, son_tur = 0.0, time.time()
    while True:
        uyandi = time.time() - son_tur > 180          # bilgisayar uykudan yeni uyandiysa sunucuya toparlanma payi ver
        son_tur = time.time()
        if uyandi: yaz("uykudan uyanma algilandi, bir tur bekleniyor")
        elif time.time() - son_baslatma > 60:              # sunucu portu saniyeler icinde acar; analiz icin daha uzun pay
            ok, yas = http_ok(), nabiz_yasi()
            if not ok or (yas > NABIZ_SINIRI and time.time() - son_baslatma > BASLANGIC_PAYI):
                neden = "sunucu cevap vermiyor" if not ok else f"analiz dongusu {int(yas)} sn sessiz"
                yaz(f"YENIDEN BASLATILIYOR: {neden}")
                durdur(); son_baslatma = baslat()
                bildir(f"⚠️ Sinyal sunucusu yeniden başlatıldı ({neden}). Kapalıyken oluşan sinyaller deftere yazılır ama bildirim gitmez.")
        try: tunel()
        except Exception as e: yaz(f"tunel hatasi: {e}")
        time.sleep(60)

if __name__ == "__main__":
    main()
