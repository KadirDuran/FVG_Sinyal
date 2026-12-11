"""Binance vadeli HESAP akisi (user data stream, WebSocket).

Bakiye / emir / pozisyon degisince Binance aninda haber verir. Olayin icerigine guvenmeyiz:
her olayda (1) arayuzun bakiye onbellegi bosaltilir, (2) bot dongusu hemen uyandirilir ve
gercek durumu REST ile okur. Akis koparsa sistem eskisi gibi 10 sn'lik REST kontroluyle devam eder.
"""
import json, threading, time
import websocket                     # websocket-client
import borsa

WS = {"canli": "wss://fstream.binance.com/private/ws/", "testnet": "wss://stream.binancefuture.com/ws/"}
YENILE = 30 * 60                     # listenKey 60 dk gecerli; 30 dk'da bir uzatilir
YENI_BAGLANTI = 23 * 3600            # Binance baglantiyi 24 saatte keser; once biz yenileriz
PING = 60                            # her 60 sn'de biz ping atariz
SESSIZ = 150                         # 150 sn hic cerceve (pong dahil) gelmezse baglanti olu sayilir
OKU = 10                             # recv bekleme suresi (ping zamanlamasi bundan hassas olamaz)
UYARI = 90                           # akis bu kadar sn kopuk kalirsa Telegram uyarisi
uyandir = threading.Event()
DURUM = {"bagli": False, "son_olay": 0, "olay": 0, "hata": "", "koptu": 0, "uyarildi": False, "baglanti": 0}


def bildir(m):
    try:
        import tg; tg.guvenli_gonder(m)
    except Exception: pass


def _anahtar(b, yontem):
    return b._istek(yontem, "/fapi/v1/listenKey", imzali=False).get("listenKey")


def _oturum(a):
    b = borsa.Binance(a)
    key = _anahtar(b, "POST")
    ws = websocket.create_connection(WS[a["ortam"]] + key, timeout=OKU)
    DURUM.update(bagli=True, hata="", baglanti=DURUM["baglanti"] + 1); borsa.yaz("HESAP AKISI baglandi")
    if DURUM["uyarildi"]:
        bildir(f"✅ Binance hesap akışı yeniden bağlandı ({int(time.time() - DURUM['koptu'])} sn kopuk kaldı)."); DURUM["uyarildi"] = False
    DURUM["koptu"] = 0
    borsa._ozet["t"] = 0; uyandir.set()                        # kopukken kacan degisiklikleri hemen yakala
    acildi = son_yenileme = son_ping = son_cerceve = time.time()
    try:
        while True:
            if not borsa.ayar()["aktif"]: return
            if time.time() - son_yenileme > YENILE:
                try: _anahtar(b, "PUT")
                except borsa.BorsaHatasi as e:
                    if e.kod == -1125: return                       # anahtar yok olmus: yeniden baglan
                    raise
                son_yenileme = time.time()
            if time.time() - acildi > YENI_BAGLANTI: return
            if time.time() - son_ping > PING: ws.ping(); son_ping = time.time()
            if time.time() - son_cerceve > SESSIZ: raise ConnectionError(f"{SESSIZ} sn hic veri/pong gelmedi")
            try: kod, m = ws.recv_data(control_frame=True)
            except websocket.WebSocketTimeoutException: continue
            son_cerceve = time.time()
            if kod == websocket.ABNF.OPCODE_CLOSE: return
            if kod != websocket.ABNF.OPCODE_TEXT or not m: continue
            try: e = json.loads(m).get("e", "")
            except ValueError: continue
            if e == "listenKeyExpired": return
            DURUM.update(son_olay=time.time(), olay=DURUM["olay"] + 1)
            borsa._ozet["t"] = 0                                   # arayuz bir sonraki istekte taze veri ceker
            uyandir.set()                                          # bot dongusu hemen calisir
    finally:
        DURUM["bagli"] = False; DURUM["koptu"] = DURUM["koptu"] or time.time()
        try: ws.close()
        except Exception: pass


def calis():
    bekle = 5
    while True:
        a = borsa.ayar()
        if not a["aktif"] or not a["api_key"] or not a["api_secret"]:
            DURUM.update(bagli=False, koptu=0); time.sleep(15); continue
        try:
            _oturum(a); bekle = 1                                   # normal yenileme: hemen yeniden baglan
        except Exception as e:
            DURUM.update(bagli=False, hata=str(e)); borsa.yaz(f"HESAP AKISI koptu: {e}")
            bekle = min(max(bekle, 5) * 2, 120)
        if DURUM["koptu"] and not DURUM["uyarildi"] and time.time() - DURUM["koptu"] > UYARI:
            DURUM["uyarildi"] = True
            bildir(f"⚠️ Binance hesap akışı {UYARI} sn'dir kopuk ({DURUM['hata'] or 'bağlantı kapandı'}). Yeniden bağlanmaya çalışılıyor; "
                   "bu sırada bot 10 sn'lik kontrolle çalışmaya devam ediyor.")
        time.sleep(bekle)


def baslat():
    threading.Thread(target=calis, daemon=True, name="hesap-akisi").start()
