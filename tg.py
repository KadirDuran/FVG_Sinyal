"""Telegram bildirimi.  Kurulum (bir kez):  python tg.py
Token yalnizca bu klasordeki telegram_ayar.json dosyasinda tutulur; dosyayi kimseyle paylasma."""
import csv, json, threading, time, urllib.request, urllib.parse, urllib.error
from pathlib import Path

AYAR = Path(__file__).with_name("telegram_ayar.json")
DURUM = Path(__file__).with_name("telegram_durum.json")
KAYIT = Path(__file__).with_name("islemler.csv")        # acilan / kapanan islem defteri (Excel acar)
BASLA = Path(__file__).with_name("kayit_baslangic.txt")
NABIZ = Path(__file__).with_name("nabiz.txt")             # son basarili analiz zamani (bekci icin)
SUTUN = ["zaman_ms", "sinyal_saati", "coin", "yon", "tip", "giris", "hedef", "stop", "durum", "net_yuzde"]
RISK = 0.005 / (0.01 + 0.0009)      # stop basina sermayenin %0,5i (SL %1)
BITTI = ("dolmadi", "hedef", "stop", "süre")
TAZE = 6 * 60_000        # limit emir yalnizca sonraki 5dk mumda gecerli; daha eski sinyal gonderilmez

def oku(p, yoksa):
    try: return json.loads(p.read_text(encoding="utf-8"))
    except (OSError, ValueError): return yoksa

def api(token, metot, veri=None):
    url = f"https://api.telegram.org/bot{token}/{metot}"
    try:
        with urllib.request.urlopen(url, urllib.parse.urlencode(veri or {}).encode(), timeout=40) as r:
            return json.load(r)["result"]
    except urllib.error.HTTPError as e:              # hata metnine adres (ve token) yazilmaz
        raise RuntimeError(f"Telegram {metot}: HTTP {e.code}") from None
    except urllib.error.URLError as e:
        raise RuntimeError(f"Telegram {metot}: baglanti hatasi ({e.reason})") from None

def gonder(metin):
    a = oku(AYAR, None)
    api(a["token"], "sendMessage", dict(chat_id=a["chat_id"], text=metin))

def fiyat(v):
    return f"{v:.2f}" if v >= 100 else f"{v:.4f}"

def saat(ms):
    return time.strftime("%d/%m %H:%M", time.localtime(ms / 1000))

def mesaj_giris(x):
    s = x["yon"] == -1
    hy, sy = abs(x["hedef"] / x["giris"] - 1) * 100, abs(x["stop"] / x["giris"] - 1) * 100
    return (f"{'🔴 SHORT (açığa satış)' if s else '🟢 LONG (alış)'}  {x['coin']}  [{x['tip']}]\n"
            f"Giriş (limit): {fiyat(x['giris'])}\n"
            f"Hedef (TP): {fiyat(x['hedef'])}  (%{hy:.2f})\n"
            f"Stop (SL): {fiyat(x['stop'])}  (%{sy:.2f})\n"
            f"Sinyal: {saat(x['zaman'])} · emir bitişi {saat(x['zaman'] + 300_000)[-5:]}\n"
            f"Sanal sinyaldir, emir gönderilmedi.")

def mesaj_girdi(x):
    return (f"▶️ Pozisyona girildi: {x['coin']} {'SHORT' if x['yon'] == -1 else 'LONG'} (sinyal {saat(x['zaman'])})\n"
            f"Giriş {fiyat(x['giris'])} · TP {fiyat(x['hedef'])} · SL {fiyat(x['stop'])}")

def mesaj_sonuc(x):
    ad = f"{x['coin']} {'SHORT' if x['yon'] == -1 else 'LONG'} (sinyal {saat(x['zaman'])})"
    if x["durum"] == "dolmadi": return f"⚪ {ad}: limit emir dolmadı, işlem iptal."
    bas = {"hedef": "✅ Kâr alındı (TP)", "stop": "❌ Stop oldu (SL)", "süre": "⏱ Süre doldu"}[x["durum"]]
    return f"{bas}: {ad}\nSanal net: {x['net'] * 100:+.2f}%"

def bildirimler(islemler, durum, simdi):
    """Gonderilecek (anahtar, yeni_durum, metin) listesi."""
    out = []
    for x in islemler:
        k = f"{x['coin']}|{x['zaman']}|{x['yon']}"
        if k not in durum:
            if simdi - x["zaman"] <= TAZE and x["durum"] in ("bekliyor", "açık"):
                out.append((k, "acik", mesaj_giris(x)))
            elif simdi - x["zaman"] <= TAZE and x["durum"] in ("hedef", "stop"):
                out.append((k, "acik", mesaj_giris(x)))
        elif durum[k] == "acik" and x["durum"] == "açık":          # "acik": sinyal yollandi, "girdi": dolus yollandi
            out.append((k, "girdi", mesaj_girdi(x)))
        elif durum[k] in ("acik", "girdi") and x["durum"] in BITTI:
            out.append((k, "bitti", mesaj_sonuc(x)))
    return out

def tur(islemler, simdi, yolla=gonder):
    durum = oku(DURUM, {})
    for k, yeni, metin in bildirimler(islemler, durum, simdi):
        yolla(metin)                      # gonderilemezse durum yazilmaz, sonraki turda tekrar denenir
        durum[k] = yeni
        DURUM.write_text(json.dumps(durum), encoding="utf-8")

# ---- islem defteri ----
def gun_basi(ms):
    t = time.localtime(ms / 1000)
    return int(time.mktime((t.tm_year, t.tm_mon, t.tm_mday, 0, 0, 0, 0, 0, -1)) * 1000)

def defter():
    try:
        with KAYIT.open(encoding="utf-8-sig", newline="") as f: return list(csv.DictReader(f, delimiter=";"))
    except OSError: return []

kilit = threading.RLock()          # defter iki is parcacigindan yaziliyor

def kaydet(islemler, simdi):
    with kilit: _kaydet(islemler, simdi)

def _kaydet(islemler, simdi):
    """Defter kayit baslangicindan itibaren tutulur; kapanmis satir bir daha degistirilmez."""
    if not BASLA.exists(): BASLA.write_text(str(gun_basi(simdi)))
    basla = int(BASLA.read_text())
    eski = {(r["coin"], int(r["zaman_ms"]), r["yon"]): r for r in defter()}
    degisti = not KAYIT.exists()
    for x in islemler:
        if x["zaman"] < basla: continue
        yon = "SHORT" if x["yon"] == -1 else "LONG"
        k = (x["coin"], x["zaman"], yon)
        if k in eski and eski[k]["durum"] in BITTI: continue
        net = f"{x['net'] * 100:.3f}" if x["durum"] in ("hedef", "stop", "süre") else ""
        r = dict(zip(SUTUN, [str(x["zaman"]), saat(x["zaman"]), x["coin"], yon, x["tip"], fiyat(x["giris"]),
                             fiyat(x["hedef"]), fiyat(x["stop"]), x["durum"], net]))
        if eski.get(k) != r: eski[k] = r; degisti = True
    if degisti:
        with KAYIT.open("w", encoding="utf-8-sig", newline="") as f:       # Excel dosyayi acik tutarsa hata verir, sonra tekrar denenir
            w = csv.DictWriter(f, SUTUN, delimiter=";"); w.writeheader()
            w.writerows(sorted(eski.values(), key=lambda r: int(r["zaman_ms"])))

# ---- Telegram sorgulari ----
def anlik(x):
    """Acik islemin son kapanan mum fiyati ve komisyon sonrasi anlik neti."""
    p = x["giris"] * (1 + x["yon"] * x["net"])
    return p, x["net"] - 0.0002 - 0.0005 * p / x["giris"]

def ozet(netler):
    eq = 1.0
    for n in netler: eq *= 1 + RISK * n
    return eq - 1

def yuzde(v):
    return f"{v * 100:+.2f}%"

def satirlar(baslik, kapali):
    """kapali: (durum, net) listesi."""
    if not kapali: return f"{baslik}\nKapanan işlem yok."
    say = lambda d: sum(a == d for a, _ in kapali)
    kazanan = sum(n > 0 for _, n in kapali); t = ozet([n for _, n in kapali])
    return (f"{baslik}\nKapanan: {len(kapali)}  (TP {say('hedef')} / SL {say('stop')} / süre {say('süre')})\n"
            f"Kazanma: %{kazanan / len(kapali) * 100:.0f}\n"
            f"Sanal kâr/zarar: {yuzde(t)}  (1000 $ örnek: {t * 1000:+.2f} $)")

def acik_metni(islemler):
    A = [x for x in islemler if x["durum"] in ("açık", "bekliyor")]
    if not A: return "📭 Açık pozisyon veya bekleyen emir yok."
    out = [f"📌 Açık / bekleyen: {len(A)}"]
    for x in A:
        s = f"{x['coin']} {'SHORT' if x['yon'] == -1 else 'LONG'}  (sinyal {saat(x['zaman'])})\nGiriş {fiyat(x['giris'])} · TP {fiyat(x['hedef'])} · SL {fiyat(x['stop'])}\n"
        if x["durum"] == "açık":
            p, n = anlik(x); s += f"Fiyat {fiyat(p)} (son 5dk kapanışı) · anlık {yuzde(n)}"
        else: s += "Limit emir bekliyor"
        out.append(s)
    return "\n\n".join(out)

def cevap(komut, islemler, simdi):
    k = (komut.split() or [""])[0].lower().lstrip("/").split("@")[0].replace("ü", "u").replace("ı", "i").replace("ç", "c")
    if k == "acik": return acik_metni(islemler)
    try: kaydet(islemler, simdi)
    except OSError: pass                  # defter Excel'de acik olabilir; eldeki kayit okunur
    D = defter()
    kapali = lambda R: [(r["durum"], float(r["net_yuzde"]) / 100) for r in R if r["net_yuzde"]]
    if k == "bugun":
        b = gun_basi(simdi)
        m = satirlar(f"📅 Bugün ({saat(simdi)[:5]})", kapali([r for r in D if int(r["zaman_ms"]) >= b]))
        A = [x for x in islemler if x["durum"] == "açık"]
        if A: m += f"\nAçık işlemler anlık: {yuzde(ozet([anlik(x)[1] for x in A]))}  ({len(A)} adet, detay /acik)"
        return m
    if k == "toplam":
        basla = int(BASLA.read_text()); gecen = int((simdi - basla) // 86_400_000) + 1; n = len(kapali(D))
        m = satirlar(f"📒 Defter toplamı ({saat(basla)[:5]} tarihinden beri)", kapali(D))
        m += f"\nÖlçüm: {min(gecen, 28)}/28 gün · {n} kapanan işlem" + (" · ✅ 4 hafta doldu, değerlendirme zamanı" if gecen >= 28 else "")
        G = sorted((x for x in islemler if x["durum"] in ("hedef", "stop", "süre")), key=lambda x: x["zaman"])
        return m + "\n\n" + satirlar("🕰 Son 20 gün (geriye dönük hesap; ayarlar bu döneme göre seçildi, iyimserdir)", [(x["durum"], x["net"]) for x in G])
    if k == "son":
        if not D: return "Defterde henüz işlem yok."
        return "🧾 Son işlemler\n" + "\n".join(f"{r['sinyal_saati']} {r['coin']} {r['yon']} · {r['durum']}" + (f" {float(r['net_yuzde']):+.2f}%" if r["net_yuzde"] else "") for r in D[-10:])
    return "Komutlar:\n/acik - açık pozisyonlar\n/bugun - bugünün kâr/zararı\n/toplam - toplam kâr/zarar\n/son - son 10 işlem"

def komut_turu(analiz, ofset, simdi):
    """Yalnizca kurulumda onaylanan sohbete cevap verir."""
    a = oku(AYAR, None)
    for u in api(a["token"], "getUpdates", dict(offset=ofset, timeout=25)):
        ofset = u["update_id"] + 1
        m = u.get("message", {})
        if m.get("chat", {}).get("id") != a["chat_id"] or "text" not in m: continue
        if simdi() / 1000 - m.get("date", 0) > 600: continue          # sunucu kapaliyken biriken eski sorular
        gonder(cevap(m["text"], analiz(), simdi()))
    return ofset

def dinle(analiz):
    ofset, son_hata = 0, None
    while True:
        if not AYAR.exists(): time.sleep(5); continue
        try: ofset = komut_turu(analiz, ofset, lambda: time.time() * 1000); son_hata = None
        except Exception as e:
            if str(e) != son_hata: son_hata = str(e); print("komut hatasi:", son_hata, flush=True)
            time.sleep(5)

def guvenli_gonder(metin):          # borsa modulu icin: Telegram hatasi emir akisini asla bozmaz
    try:
        if AYAR.exists(): gonder(metin)
    except Exception as e: print("telegram hatasi:", e, flush=True)

def izle(analiz, aralik=10):
    import borsa                    # Binance emir modulu; binance_ayar.json'da "aktif": true degilse bir sey yapmaz
    import borsa_akis               # Binance hesap akisi (WebSocket): emir dolunca / bakiye degisince donguyu aninda uyandirir
    borsa_akis.baslat()
    threading.Thread(target=dinle, args=(analiz,), daemon=True).start()
    son_hata, T, son_analiz = {}, None, 0.0

    def calistir(adimlar):
        for ad, is_ in adimlar:
            try: is_(); son_hata.pop(ad, None)
            except Exception as e:
                if str(e) != son_hata.get(ad):
                    son_hata[ad] = str(e); print(ad, "hatasi:", e, flush=True)
                    if ad == "borsa": guvenli_gonder(f"⚠️ Binance hatası: {e}")

    while True:
        if time.time() - son_analiz >= aralik:                 # tam tur: veri + sinyal + defter + bildirim + borsa
            son_analiz = time.time()
            try: T = analiz()
            except Exception as e: T = None; print("veri hatasi:", e, flush=True)
            if T is not None:
                calistir((("defter", lambda: kaydet(T, time.time() * 1000)), ("bildirim", lambda: AYAR.exists() and tur(T, time.time() * 1000)),
                          ("borsa", lambda: borsa.tur(T, time.time() * 1000, guvenli_gonder))))
                try: NABIZ.write_text(str(int(time.time())))   # bekci.py bu dosyanin tazeligine bakar
                except OSError: pass
        elif T is not None:                                     # hesap akisi uyandirdi: yalnizca emir/pozisyon takibi
            calistir((("borsa", lambda: borsa.tur(T, time.time() * 1000, guvenli_gonder)),))
        borsa_akis.uyandir.wait(max(0.2, aralik - (time.time() - son_analiz)))
        borsa_akis.uyandir.clear()

def kur():
    print("Telegram kurulumu. Token'i BotFather'dan al (tercihen /revoke ile yeni uret).")
    token = input("Bot token'i yapistir ve Enter'a bas: ").strip()
    bot = api(token, "getMe")
    print(f"Bot bulundu: @{bot['username']}")
    while True:
        input("Telegram'da bu bota /start yaz, sonra burada Enter'a bas: ")
        sohbet = [u["message"]["chat"] for u in api(token, "getUpdates") if "message" in u and u["message"]["chat"]["type"] == "private"]
        if sohbet: break
        print("Henuz mesaj gorunmuyor, tekrar dene.")
    c = sohbet[-1]
    if input(f"Bildirimler '{c.get('first_name', '')} {c.get('username', '')}' sohbetine gitsin mi? (e/h): ").strip().lower() != "e":
        return print("Iptal edildi.")
    AYAR.write_text(json.dumps(dict(token=token, chat_id=c["id"])), encoding="utf-8")
    gonder("✅ FVG/OB sinyal ekranı bağlandı. Yeni sinyaller bu sohbete gelecek.\nSorgular: /acik /bugun /toplam /son")
    print("Tamam. Telefonuna test mesaji gitti. Sinyal sunucusu (app.py) acik oldugu surece bildirim gelir.")

if __name__ == "__main__":
    try: kur()
    except RuntimeError as e: print(e)
