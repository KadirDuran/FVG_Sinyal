"""Binance USDT-M vadeli emir modulu (sinyal sistemi icin).

Anahtarlar YALNIZCA bu klasordeki binance_ayar.json dosyasina yazilir; dosyayi kimseyle paylasma.
Binance'te API anahtarina sadece "Vadeli islem" izni ver, CEKIM iznini ACMA, IP kisitlamasi koy.

Kontrol (emir acmaz):   python borsa.py kontrol
Calisma: sunucu (app.py) her 10 sn'de borsa.tur(...) cagirir; "aktif": true degilse hicbir sey yapmaz.

Akis (her taze sinyal icin):
  izole marj + kaldirac ayarla -> sinyal fiyatina LIMIT giris (yalnizca sonraki 5 dk mum boyunca gecerli)
  doldu -> SL: STOP_MARKET (Algo API, closePosition) + TP: reduceOnly LIMIT
  pozisyon kapandi -> kalan emirleri iptal et;  24 saat doldu -> piyasa emriyle kapat
"""
import hashlib, hmac, json, math, sys, time, urllib.error, urllib.parse, urllib.request
from pathlib import Path

AYAR = Path(__file__).with_name("binance_ayar.json")
DURUM = Path(__file__).with_name("borsa_durum.json")
LOG = Path(__file__).with_name("borsa.log")
BAZ = {"canli": "https://fapi.binance.com", "testnet": "https://testnet.binancefuture.com"}
VARSAYILAN = {"api_key": "", "api_secret": "", "aktif": False, "ortam": "testnet",
              "kaldirac": 2, "kaldirac_ozel": {"BTCUSDT": 5}, "coin_sayisi": 5, "max_toplam_zarar": 0.25}
BAR, SAAT = 300_000, 3_600_000
SURE = 24 * SAAT                  # strateji: 24 saatte kapanmazsa piyasa emriyle cik
MAX_ACIK = 3                         # ayni anda en fazla bekleyen emir + acik pozisyon (app.MAXOPEN ile ayni)
GEC_KALMA = 20_000                # giris penceresinin son 20 sn'sinde yeni emir acilmaz


class BorsaHatasi(Exception):
    def __init__(self, kod, msg): super().__init__(f"{kod}: {msg}"); self.kod = kod


def yaz(m):
    with LOG.open("a", encoding="utf-8") as f: f.write(time.strftime("%d/%m %H:%M:%S ") + m + "\n")


def ayar():
    try: a = json.loads(AYAR.read_text(encoding="utf-8"))
    except (OSError, ValueError): a = {}
    return {**VARSAYILAN, **a}


class Binance:
    def __init__(self, a):
        self.key, self.sec = a["api_key"].strip(), a["api_secret"].strip().encode()
        self.baz = BAZ[a["ortam"]]
        self.fark = 0
        self._filtre = None

    def _istek(self, yontem, yol, p=None, imzali=True, baz=None):
        p = {k: v for k, v in (p or {}).items() if v is not None}
        if imzali:
            p["timestamp"] = int(time.time() * 1000) + self.fark
            p["recvWindow"] = 10000
            q = urllib.parse.urlencode(p)
            q += "&signature=" + hmac.new(self.sec, q.encode(), hashlib.sha256).hexdigest()
        else:
            q = urllib.parse.urlencode(p)
        url = f"{baz or self.baz}{yol}" + (f"?{q}" if q else "")
        req = urllib.request.Request(url, method=yontem, headers={"X-MBX-APIKEY": self.key})
        try:
            with urllib.request.urlopen(req, timeout=20) as r: return json.load(r)
        except urllib.error.HTTPError as e:
            try: j = json.load(e)
            except ValueError: j = {"code": e.code, "msg": e.reason}
            raise BorsaHatasi(j.get("code"), j.get("msg")) from None   # adres/imza hataya yazilmaz
        except urllib.error.URLError as e:
            raise BorsaHatasi("ag", str(e.reason)) from None

    def futures_izni(self):
        """API anahtarinda vadeli islem (emir acma) izni var mi? Salt okunur sorgu. Testnet'te sorgulanamaz -> None."""
        if self.baz != BAZ["canli"]: return None
        return bool(self._istek("GET", "/sapi/v1/account/apiRestrictions", baz="https://api.binance.com").get("enableFutures"))

    def saat_esitle(self):
        self.fark = self._istek("GET", "/fapi/v1/time", imzali=False)["serverTime"] - int(time.time() * 1000)

    def filtreler(self, sembol):
        if self._filtre is None:
            info = self._istek("GET", "/fapi/v1/exchangeInfo", imzali=False)
            self._filtre = {}
            for s in info["symbols"]:
                f = {x["filterType"]: x for x in s["filters"]}
                self._filtre[s["symbol"]] = dict(
                    tick=float(f["PRICE_FILTER"]["tickSize"]), adim=float(f["LOT_SIZE"]["stepSize"]),
                    min_adet=float(f["LOT_SIZE"]["minQty"]),
                    min_tutar=float(f.get("MIN_NOTIONAL", {}).get("notional", 0)))
        return self._filtre[sembol]

    def bakiye(self):
        for b in self._istek("GET", "/fapi/v2/balance"):
            if b["asset"] == "USDT": return float(b["balance"])
        return 0.0

    def hedge_modu(self): return self._istek("GET", "/fapi/v1/positionSide/dual")["dualSidePosition"]

    def pozisyon(self, sembol):
        r = self._istek("GET", "/fapi/v2/positionRisk", {"symbol": sembol})
        return sum(float(x["positionAmt"]) for x in r)

    def izole_kaldirac(self, sembol, kaldirac):
        try: self._istek("POST", "/fapi/v1/marginType", {"symbol": sembol, "marginType": "ISOLATED"})
        except BorsaHatasi as e:
            if e.kod != -4046: raise                       # -4046: zaten izole
        self._istek("POST", "/fapi/v1/leverage", {"symbol": sembol, "leverage": kaldirac})

    def emir(self, **p): return self._istek("POST", "/fapi/v1/order", p)
    def emir_sorgu(self, sembol, oid): return self._istek("GET", "/fapi/v1/order", {"symbol": sembol, "orderId": oid})
    def emir_iptal(self, sembol, oid):
        try: return self._istek("DELETE", "/fapi/v1/order", {"symbol": sembol, "orderId": oid})
        except BorsaHatasi as e:
            if e.kod != -2011: raise                       # -2011: zaten yok / dolmus
    def stop_emri(self, **p): return self._istek("POST", "/fapi/v1/algoOrder", {"algoType": "CONDITIONAL", **p})
    def hepsini_iptal(self, sembol):
        for yol in ("/fapi/v1/allOpenOrders", "/fapi/v1/algoOpenOrders"):
            try: self._istek("DELETE", yol, {"symbol": sembol})
            except BorsaHatasi as e: yaz(f"{sembol} iptal uyarisi ({yol}): {e}")
    def gerceklesen_kar(self, sembol, bas):
        r = self._istek("GET", "/fapi/v1/income", {"symbol": sembol, "startTime": int(bas), "limit": 1000})
        return sum(float(x["income"]) for x in r if x["incomeType"] in ("REALIZED_PNL", "COMMISSION", "FUNDING_FEE"))


def kaldirac(a, sym): return int(a.get("kaldirac_ozel", {}).get(sym, a["kaldirac"]))


def asagi(x, adim): return math.floor(x / adim + 1e-9) * adim
def yuvarla(x, adim): return round(round(x / adim) * adim, 10)
def bicim(x, adim):
    d = max(0, -int(math.floor(math.log10(adim)))) if adim < 1 else 0
    return f"{x:.{d}f}"


def oku_durum():
    try: return json.loads(DURUM.read_text(encoding="utf-8"))
    except (OSError, ValueError): return {"islemler": {}}


def kaydet_durum(d): DURUM.write_text(json.dumps(d, indent=1), encoding="utf-8")


# ---------------- ana tur ----------------
def tur(islemler, simdi, bildir, b=None):
    """Sunucu her 10 sn'de cagirir. islemler: app.analyse(...)['tum'] listesi."""
    a = ayar()
    if not a["aktif"] or not a["api_key"] or not a["api_secret"]: return
    b = b or Binance(a)
    d = oku_durum()
    I = d["islemler"]
    if "ilk_tur" not in d:                                     # ilk calisma: eski sinyalleri yok say, bakiye kaydet
        b.saat_esitle()
        if b.hedge_modu():
            if not d.get("hedge_uyarisi"):
                d["hedge_uyarisi"] = True; kaydet_durum(d)
                bildir("⛔ Binance hesabın Hedge modunda. Bot yalnızca Tek Yönlü (One-way) modda çalışır; Binance ayarlarından değiştir.")
            return
        d.update(ilk_tur=simdi, baslangic_bakiye=b.bakiye())
        for x in islemler: I.setdefault(anahtar(x), {"durum": "eski"})
        kaydet_durum(d)
        bildir(f"🔌 Binance bağlandı ({a['ortam']}). Bakiye: {d['baslangic_bakiye']:.2f} USDT · kaldıraç {a['kaldirac']}x izole (özel: {', '.join(f'{k} {v}x' for k, v in a.get('kaldirac_ozel', {}).items()) or 'yok'}) · "
               f"coin başına bakiyenin 1/{a['coin_sayisi']}'i. Bundan sonraki taze sinyallerde emir açılacak.")
        return
    if simdi - d.get("saat_esitleme", 0) > SAAT: b.saat_esitle(); d["saat_esitleme"] = simdi
    izin_kontrol(b, d, simdi, bildir, zorla=False)

    # 1) yeni taze sinyal -> giris emri
    for x in islemler:
        k = anahtar(x)
        if k in I: continue
        if x["durum"] not in ("bekliyor", "açık") or simdi > x["zaman"] + BAR - GEC_KALMA:
            I[k] = {"durum": "eski"}; continue
        if d.get("futures_izni") is False and izin_kontrol(b, d, simdi, bildir, zorla=True) is False:
            ad = f"{x['coin']} {'SHORT' if x['yon'] == -1 else 'LONG'}"
            I[k] = {"durum": "atlandi", "neden": "futures izni yok"}; kaydet_durum(d); yaz(f"ATLANDI {ad}: API anahtarinda Futures izni yok")
            bildir(f"⛔ {ad} sinyali geldi ama emir AÇILAMADI: Binance API anahtarında \"Enable Futures\" (vadeli işlem) izni kapalı. "
                   "Binance → API Yönetimi'nden bu izni aç; bot sonraki sinyalde otomatik emir açar.")
            continue
        if sum(s["durum"] in ("emir", "pozisyon") for s in I.values()) >= MAX_ACIK:   # sinyal listesinden bagimsiz ikinci koruma
            I[k] = {"durum": "atlandi", "neden": "en fazla acik islem"}; kaydet_durum(d); yaz(f"ATLANDI {k}: {MAX_ACIK} acik islem var"); continue
        I[k] = giris(b, a, d, x, simdi, bildir)
        kaydet_durum(d)

    # 2) acik emir / pozisyon takibi
    for k, s in I.items():
        if s["durum"] == "emir": takip_emir(b, s, simdi, bildir)
        elif s["durum"] == "pozisyon": takip_pozisyon(b, s, simdi, bildir)
        kaydet_durum(d)


def izin_kontrol(b, d, simdi, bildir, zorla):
    """Futures iznini saatte bir (izin yokken 2 dk'da bir) sorgular; durum degisince Telegram'a yazar.
    Sorgu hata verirse (ag vb.) son bilinen deger korunur ve emir akisi engellenmez."""
    bekle = 120_000 if d.get("futures_izni") is False else SAAT
    if not zorla and simdi - d.get("izin_zaman", 0) < bekle: return d.get("futures_izni")
    try: v = b.futures_izni()
    except Exception as e:
        yaz(f"izin sorgusu basarisiz: {e}"); d["izin_zaman"] = simdi; return d.get("futures_izni")
    once = d.get("futures_izni"); d.update(futures_izni=v, izin_zaman=simdi); kaydet_durum(d)
    if v is False and once is not False:
        yaz("API anahtarinda Futures izni YOK")
        bildir("⛔ Binance API anahtarında \"Enable Futures\" (vadeli işlem) izni KAPALI. Bot bakiyeyi okuyabiliyor ama emir AÇAMAZ. "
               "Binance → API Yönetimi → anahtarı düzenle → \"Enable Futures\" kutusunu işaretle (çekim iznini açma).")
    elif v is True and once is False:
        yaz("API anahtarinda Futures izni acildi"); bildir("✅ Binance API anahtarında Futures izni açık. Bot sonraki sinyalde emir açacak.")
    return v


def anahtar(x): return f"{x['coin']}|{x['zaman']}|{x['yon']}"


def giris(b, a, d, x, simdi, bildir):
    sym, yon = x["coin"], x["yon"]
    ad = f"{sym} {'SHORT' if yon == -1 else 'LONG'}"
    bak = b.bakiye()
    if bak < d["baslangic_bakiye"] * (1 - a["max_toplam_zarar"]):
        if not d.get("zarar_uyarisi"):
            d["zarar_uyarisi"] = True
            bildir(f"⛔ Toplam zarar sınırı aşıldı (bakiye {bak:.2f} / başlangıç {d['baslangic_bakiye']:.2f}). Yeni emir açılmıyor.")
        return {"durum": "atlandi", "neden": "zarar siniri"}
    if abs(b.pozisyon(sym)) > 0:
        bildir(f"⚠️ {ad}: hesapta zaten {sym} pozisyonu var, emir açılmadı.")
        return {"durum": "atlandi", "neden": "acik pozisyon var"}
    f = b.filtreler(sym)
    fiyat = yuvarla(x["giris"], f["tick"])
    kal = kaldirac(a, sym)
    adet = asagi(bak / a["coin_sayisi"] * kal / fiyat, f["adim"])
    if adet < f["min_adet"] or adet * fiyat < f["min_tutar"]:
        bildir(f"⚠️ {ad}: pozisyon çok küçük ({adet * fiyat:.2f} USDT < Binance asgarisi {f['min_tutar']:.0f} USDT). Emir açılmadı.")
        return {"durum": "atlandi", "neden": "asgari tutar"}
    b.izole_kaldirac(sym, kal)
    r = b.emir(symbol=sym, side="SELL" if yon == -1 else "BUY", type="LIMIT", timeInForce="GTC",
               quantity=bicim(adet, f["adim"]), price=bicim(fiyat, f["tick"]))
    yaz(f"GIRIS {ad} adet={adet} fiyat={fiyat} orderId={r['orderId']}")
    bildir(f"📨 GERÇEK EMİR: {ad} limit {bicim(fiyat, f['tick'])} · {bicim(adet, f['adim'])} adet (~{adet * fiyat:.2f} USDT, {kal}x izole). "
           f"Sonraki 5 dk içinde dolmazsa iptal edilir.")
    return {"durum": "emir", "sembol": sym, "yon": yon, "giris_id": r["orderId"], "istenen": adet, "hedef": x["hedef"], "stop": x["stop"],
            "son_giris": x["zaman"] + BAR, "bitis": x["zaman"] + SURE, "acilis": simdi, "ad": ad}


def takip_emir(b, s, simdi, bildir):
    o = b.emir_sorgu(s["sembol"], s["giris_id"])
    dolan = float(o["executedQty"])
    if dolan > 0 and not s.get("sl_id"):                      # ilk parca dolar dolmaz stop: pozisyon hic stopsuz kalmaz
        if not sl_kur(b, s, bildir): return
        if o["status"] != "FILLED":
            bildir(f"🟡 {s['ad']}: emir kısmen doldu ({fmt(dolan)} / {fmt(s['istenen'])}). SL hemen kondu; kalan kısım beklemede.")
    if o["status"] == "FILLED":
        tp_kur(b, s, dolan, float(o["avgPrice"]), bildir)
    elif simdi > s["son_giris"] or o["status"] in ("CANCELED", "EXPIRED", "REJECTED"):
        b.emir_iptal(s["sembol"], s["giris_id"])
        o = b.emir_sorgu(s["sembol"], s["giris_id"])           # iptalden sonra kesin dolan miktar
        dolan = float(o["executedQty"])
        if dolan > 0:
            if not s.get("sl_id") and not sl_kur(b, s, bildir): return
            tp_kur(b, s, dolan, float(o["avgPrice"]), bildir)
        else:
            s["durum"] = "dolmadi"
            bildir(f"⚪ {s['ad']}: giriş emri dolmadı, iptal edildi.")


def fmt(x): return f"{x:g}"


def sl_kur(b, s, bildir):
    """Tum pozisyonu kapatan STOP_MARKET. Kurulamazsa giris iptal + pozisyon piyasadan kapatilir; False doner."""
    f = b.filtreler(s["sembol"]); kapat = "BUY" if s["yon"] == -1 else "SELL"
    try:
        r = b.stop_emri(symbol=s["sembol"], side=kapat, type="STOP_MARKET", closePosition="true",
                        triggerPrice=bicim(yuvarla(s["stop"], f["tick"]), f["tick"]), workingType="MARK_PRICE")
        s["sl_id"] = r.get("algoId") or True
        yaz(f"SL KURULDU {s['ad']} tetik={s['stop']}")
        return True
    except BorsaHatasi as e:                                   # stopsuz pozisyon birakilmaz
        yaz(f"SL KURULAMADI {s['ad']}: {e} -> pozisyon kapatiliyor")
        b.emir_iptal(s["sembol"], s["giris_id"])
        poz = b.pozisyon(s["sembol"])
        if poz: b.emir(symbol=s["sembol"], side=kapat, type="MARKET", quantity=bicim(abs(poz), f["adim"]), reduceOnly="true")
        b.hepsini_iptal(s["sembol"]); s["durum"] = "bitti"
        bildir(f"⛔ {s['ad']}: stop emri kurulamadı ({e}). Güvenlik için giriş iptal edildi, pozisyon piyasadan kapatıldı.")
        return False


def tp_kur(b, s, adet, ort, bildir):
    f = b.filtreler(s["sembol"]); kapat = "BUY" if s["yon"] == -1 else "SELL"
    s.update(durum="pozisyon", adet=adet, ort=ort)
    try:
        r = b.emir(symbol=s["sembol"], side=kapat, type="LIMIT", timeInForce="GTC", reduceOnly="true",
                   quantity=bicim(adet, f["adim"]), price=bicim(yuvarla(s["hedef"], f["tick"]), f["tick"]))
        s["tp_id"] = r["orderId"]
    except BorsaHatasi as e:
        yaz(f"TP KURULAMADI {s['ad']}: {e}")
        bildir(f"⚠️ {s['ad']}: TP emri kurulamadı ({e}). Stop kurulu; TP'yi elle koyabilirsin.")
    kismi = adet < s["istenen"] - 1e-12
    yaz(f"DOLDU {s['ad']} adet={adet}/{s['istenen']} ort={ort} sl={s['stop']} tp={s['hedef']}")
    bildir(f"▶️ GERÇEK POZİSYON: {s['ad']} {fmt(adet)} adet @ {ort}"
           + (f" (kısmi dolum: {fmt(adet)} / {fmt(s['istenen'])}, kalan iptal edildi)" if kismi else " (tamamı doldu)")
           + f" · TP {bicim(s['hedef'], f['tick'])} · SL {bicim(s['stop'], f['tick'])}")


def takip_pozisyon(b, s, simdi, bildir):
    poz = b.pozisyon(s["sembol"])
    if poz == 0:
        b.hepsini_iptal(s["sembol"])
        s["durum"] = "bitti"
        kar = b.gerceklesen_kar(s["sembol"], s["acilis"] - 60_000)
        yaz(f"KAPANDI {s['ad']} net={kar:.4f}")
        bildir(f"{'✅' if kar > 0 else '❌'} GERÇEK POZİSYON KAPANDI: {s['ad']} · net {kar:+.2f} USDT (komisyon dahil)")
    elif simdi > s["bitis"]:
        f = b.filtreler(s["sembol"])
        b.hepsini_iptal(s["sembol"])
        b.emir(symbol=s["sembol"], side="BUY" if poz < 0 else "SELL", type="MARKET",
               quantity=bicim(abs(poz), f["adim"]), reduceOnly="true")
        yaz(f"SURE DOLDU {s['ad']} piyasadan kapatildi")
        bildir(f"⏱ {s['ad']}: 24 saat doldu, piyasa emriyle kapatıldı.")


# ---------------- kontrol komutu (emir acmaz) ----------------
def kontrol():
    if not AYAR.exists():
        AYAR.write_text(json.dumps(VARSAYILAN, indent=1), encoding="utf-8")
        print(f"{AYAR.name} olusturuldu. api_key ve api_secret'i icine yaz, sonra tekrar calistir."); return
    a = ayar()
    if not a["api_key"] or not a["api_secret"]: print(f"{AYAR.name} icinde api_key / api_secret bos."); return
    b = Binance(a)
    try:
        b.saat_esitle()
        bak = b.bakiye()
        print(f"Ortam: {a['ortam']} | USDT vadeli bakiye: {bak:.2f}")
        print("Pozisyon modu:", "HEDGE (degistir: One-way olmali!)" if b.hedge_modu() else "Tek yonlu (dogru)")
        iz = b.futures_izni()
        print("API Futures (emir acma) izni:", {True: "VAR (dogru)", False: "YOK -> bot emir ACAMAZ! Binance API Yonetimi'nden 'Enable Futures' ac", None: "testnet: sorgulanamadi"}[iz])
        for c in ("BTCUSDT", "ETHUSDT", "BNBUSDT", "SOLUSDT", "XRPUSDT"):
            f = b.filtreler(c); pay = bak / a["coin_sayisi"] * kaldirac(a, c)
            print(f"  {c}: {kaldirac(a, c)}x -> pozisyon {pay:.2f} USDT, asgari {f['min_tutar']:.0f} USDT -> {'TAMAM' if pay >= f['min_tutar'] else 'YETERSIZ, bu coinde emir acilamaz'}")
        print("Bot durumu:", "AKTIF" if a["aktif"] else "kapali (acmak icin \"aktif\": true yap)")
    except BorsaHatasi as e:
        print("Baglanti hatasi:", e)


# ---------------- arayuz icin coin bazli bakiye ozeti ----------------
import threading as _th
_ozet = {"t": 0, "v": None}; _ozet_kilit = _th.Lock()
COINLER = ("BTCUSDT", "ETHUSDT", "BNBUSDT", "SOLUSDT", "XRPUSDT")

def ozet():
    """Gercek Binance verisi: gun basi bakiyenin 1/coin_sayisi'i + bugun gerceklesen (komisyon/fonlama dahil) + acik pozisyon kari."""
    a = ayar()
    if not a["api_key"] or not a["api_secret"]: return {"bagli": False, "neden": "API anahtari yok"}
    import borsa_akis
    with _ozet_kilit:
        if time.time() - _ozet["t"] < 20 and _ozet["v"]: return {**_ozet["v"], "akis": borsa_akis.DURUM["bagli"]}
        try:
            b = Binance(a); b.saat_esitle()
            t = time.localtime(); gb = int(time.mktime((t.tm_year, t.tm_mon, t.tm_mday, 0, 0, 0, 0, 0, -1)) * 1000)
            gelir = b._istek("GET", "/fapi/v1/income", {"startTime": gb, "limit": 1000})
            hes = b._istek("GET", "/fapi/v3/account")
            poz = [x for x in hes.get("positions", []) if float(x["positionAmt"])]
            bak = float(hes["totalWalletBalance"]); F = lambda k: float(hes.get(k, 0))
            gun = {c: 0.0 for c in COINLER}; toplam_gun = 0.0
            for x in gelir:
                if x["incomeType"] in ("TRANSFER",): continue          # para yatirma/cekme kar sayilmaz
                v = float(x["income"]); toplam_gun += v
                if x.get("symbol") in gun: gun[x["symbol"]] += v
            acik = {c: 0.0 for c in COINLER}
            for x in poz:
                if x["symbol"] in acik: acik[x["symbol"]] += float(x["unrealizedProfit"])
            pay = (bak - toplam_gun) / a["coin_sayisi"]
            bot = oku_durum()["islemler"].values()
            cuzdan = {"toplam": bak, "marjin_bakiye": F("totalMarginBalance"), "bosta": F("availableBalance"),
                      "pozisyonda": F("totalPositionInitialMargin"), "emirde": F("totalOpenOrderInitialMargin"),
                      "acik_kar": F("totalUnrealizedProfit"), "poz_sayisi": len(poz), "bekleyen_emir": sum(x["durum"] == "emir" for x in bot),
                      "bugun": toplam_gun, "gun_basi": bak - toplam_gun, "zaman": int(time.time() * 1000)}
            v = {"bagli": True, "aktif": bool(a["aktif"]), "ortam": a["ortam"], "futures_izni": oku_durum().get("futures_izni"), "bakiye": bak, "pay": pay, "cuzdan": cuzdan,
                 "coin": {c: {"bugun": gun[c], "acik": acik[c], "bakiye": pay + gun[c] + acik[c]} for c in COINLER}}
        except Exception as e:
            v = {"bagli": False, "neden": str(e)}
        _ozet.update(t=time.time(), v=v)
        return {**v, "akis": borsa_akis.DURUM["bagli"]}


if __name__ == "__main__":
    kontrol() if sys.argv[1:] == ["kontrol"] else print(__doc__)
