"""FVG + Order Block sinyal ekrani. Calistir:  python app.py   ->  http://127.0.0.1:8765
Ek paket gerekmez. Yalnizca Binance herkese acik fiyat verisini okur, emir GONDERMEZ."""
import json, time, threading, urllib.request
from concurrent.futures import ThreadPoolExecutor
from http.server import ThreadingHTTPServer, BaseHTTPRequestHandler
from urllib.parse import urlparse, parse_qs

PORT = 8765
COINS = ["BTCUSDT", "ETHUSDT", "BNBUSDT", "SOLUSDT", "XRPUSDT"]
BASE = "https://fapi.binance.com/fapi/v1/klines"          # 06/12: USDT-M vadeli (emirler de vadeliye gidiyor)
BAR, HOUR, DAY = 300_000, 3_600_000, 86_400_000
HISTORY = 40 * DAY          # 20 gun gosterim + gosterge isinmasi
AGE = 48
MAKER, TAKER, SLIP = 0.0002, 0.0005, 0.0002
cache, locks = {}, {c: threading.Lock() for c in COINS}

def get(symbol, start):
    url = f"{BASE}?symbol={symbol}&interval=5m&startTime={start}&limit=1000"
    for n in range(3):
        try:
            with urllib.request.urlopen(url, timeout=30) as r:
                return json.load(r)
        except Exception:
            if n == 2: raise
            time.sleep(1 + n)

def candles(symbol):
    with locks[symbol]:
        now = int(time.time() * 1000)
        old = cache.get(symbol, {})
        first = max(old) if old else (now - HISTORY) // BAR * BAR
        with ThreadPoolExecutor(8) as ex:
            for chunk in ex.map(lambda t: get(symbol, t), range(first, now, 1000 * BAR)):
                for k in chunk:
                    if k[6] < now:      # yalnizca kapanmis mumlar
                        old[k[0]] = (k[0], float(k[1]), float(k[2]), float(k[3]), float(k[4]))
        for t in [t for t in old if t < now - HISTORY]: del old[t]
        cache[symbol] = old
        return [old[t] for t in sorted(old)]

def ema(x, n, alpha=None):
    a = alpha or 2 / (n + 1); out = []; v = None
    for i, p in enumerate(x):
        v = p if v is None else v + a * (p - v)
        out.append(v if i >= n - 1 else None)
    return out

def trend(rows):
    """Her 5dk mum icin yalnizca TAMAMLANMIS saatlik mumlardan yon (+1 / -1 / 0)."""
    hours = {}
    for r in rows: hours[r[0] // HOUR] = r[4]
    keys = sorted(hours); cl = [hours[k] for k in keys]
    e50, e200 = ema(cl, 50), ema(cl, 200)
    out, j = [], -1
    for r in rows:
        end = r[0] + BAR
        while j + 1 < len(keys) and (keys[j + 1] + 1) * HOUR <= end: j += 1
        d = 0
        if j >= 1 and e200[j] is not None:
            if cl[j] > e200[j] and e50[j] > e50[j - 1]: d = 1
            elif cl[j] < e200[j] and e50[j] < e50[j - 1]: d = -1
        out.append(d)
    return out

def ema_cizgi(rows):
    """Trend ile ayni hesap: her 5dk mum icin TAMAMLANMIS saatlik kapanislardan EMA50 ve EMA200 (grafik icin)."""
    hours = {}
    for r in rows: hours[r[0] // HOUR] = r[4]
    keys = sorted(hours); cl = [hours[k] for k in keys]
    e50, e200 = ema(cl, 50), ema(cl, 200)
    o50, o200, j = [], [], -1
    for r in rows:
        end = r[0] + BAR
        while j + 1 < len(keys) and (keys[j + 1] + 1) * HOUR <= end: j += 1
        o50.append(None if j < 0 or e50[j] is None else float(f"{e50[j]:.6g}"))
        o200.append(None if j < 0 or e200[j] is None else float(f"{e200[j]:.6g}"))
    return o50, o200

def onay_degerleri(rows):
    """MACD(12,26,9) histogrami ve CCI(20)."""
    c = [r[4] for r in rows]; n = len(c)
    e12, e26 = ema(c, 12), ema(c, 26)
    m = [e12[i] - e26[i] for i in range(25, n)]
    sig = ema(m, 9)
    hist = [None] * 25 + [None if s is None else v - s for v, s in zip(m, sig)]
    tp = [(r[2] + r[3] + r[4]) / 3 for r in rows]; cci = [None] * n
    for i in range(19, n):
        w = tp[i-19:i+1]; ort = sum(w) / 20; sapma = sum(abs(x - ort) for x in w) / 20
        cci[i] = (tp[i] - ort) / (0.015 * sapma) if sapma else 0.0
    return hist, cci

def onayli_mi(hist, cci, i, s):
    """SHORT: histogram dusuyor ve CCI < 0.  LONG: tersi."""
    if hist[i] is None or hist[i-1] is None or cci[i] is None: return False
    return s * (hist[i] - hist[i-1]) > 0 and s * cci[i] > 0

def zones(o, h, l, c, atr):
    """Alim tarafi; aciga satis icin fiyatlar eksi isaretle verilir."""
    F, O, sig, drawn = [], [], {}, []
    for i in range(30, len(c)):
        for name, L in (("FVG", F), ("OB", O)):
            keep = []
            for z in L:
                lo, up, born = z[:3]
                if i - born > AGE or c[i] < lo: z[3]["end"] = i; continue
                if l[i] <= up:
                    z[3]["end"] = i
                    if c[i] > up: sig.setdefault(i, set()).add(name)          # mum rengi aranmaz (06/12: renk sarti kaldirildi)
                    continue
                keep.append(z)
            L[:] = keep
        def add(L, name, lo, up, left):
            info = dict(tip=name, lo=lo, up=up, start=left, end=None)
            L.append([lo, up, i, info]); drawn.append(info)
        if l[i] > h[i-2] and l[i] - h[i-2] >= 0.25 * atr[i] and c[i-1] > o[i-1]:
            add(F, "FVG", h[i-2], l[i], i - 2)
        if c[i] > max(h[i-20:i]) and c[i] - o[i] > atr[i]:
            for j in range(i - 1, i - 11, -1):
                if c[j] < o[j]:
                    if not any(z[2] >= j for z in O): add(O, "OB", l[j], h[j], j)
                    break
    return sig, drawn

def signals(rows):
    t, o, h, l, c = map(list, zip(*rows))
    tr = [h[0] - l[0]] + [max(h[i] - l[i], abs(h[i] - c[i-1]), abs(l[i] - c[i-1])) for i in range(1, len(c))]
    atr = [v if v is not None else float("nan") for v in ema(tr, 14, 1 / 14)]
    neg = lambda x: [-v for v in x]
    long_, zl = zones(o, h, l, c, atr)
    short, zs = zones(neg(o), neg(l), neg(h), neg(c), atr)
    for z in zl: z["yon"] = 1
    for z in zs: z["yon"] = -1; z["lo"], z["up"] = -z["up"], -z["lo"]
    return long_, short, zl + zs

def trade(rows, i, side, tp, sl, hold):
    """Sinyal mumu kapanisinda limit emir; sonraki mumda fiyat limitin otesine gecerse dolar."""
    n = len(rows); j = i + 1
    px = rows[i][4]
    base = dict(i=i, yon=side, giris=px, hedef=px * (1 + side * tp), stop=px * (1 - side * sl))
    if j >= n: return dict(base, durum="bekliyor", cikis=None, net=None)
    if not (rows[j][3] < px if side == 1 else rows[j][2] > px): return dict(base, durum="dolmadi", cikis=None, net=None)
    for k in range(j, min(j + hold, n)):
        _, o, h, l, c = rows[k]
        if (l <= base["stop"] if side == 1 else h >= base["stop"]):
            f = (min(o, base["stop"]) if side == 1 else max(o, base["stop"])) if k > j else base["stop"]
            f *= 1 - side * SLIP
            return dict(base, durum="stop", cikis=k, net=side * (f / px - 1) - MAKER - TAKER * f / px)
        if k > j and (h > base["hedef"] if side == 1 else l < base["hedef"]):
            return dict(base, durum="hedef", cikis=k, net=tp - MAKER - MAKER * base["hedef"] / px)
    if j + hold <= n:
        k = j + hold - 1; f = rows[k][4] * (1 - side * SLIP)
        return dict(base, durum="süre", cikis=k, net=side * (f / px - 1) - MAKER - TAKER * f / px)
    return dict(base, durum="açık", cikis=None, net=side * (rows[-1][4] / px - 1))

MAXOPEN = 3
# KILITLI AYARLAR (06/12/2026, donus mumunda renk sarti yok, veri: vadeli): ekran ve Telegram ayni ayari kullanir. Gercek zamanli olcum bitene kadar degistirme.
SABIT = dict(side=-1, setup="herhangi", use_trend=True, tp=.005, sl=.01, hours=24, onay=True, bekle=4)
OFS = time.localtime().tm_gmtoff * 1000          # gunluk stop siniri yerel gune gore (Turkiye 00:00)
def gun(ms): return (ms + OFS) // DAY
memo, memo_lock = {}, threading.Lock()

def hazirla(symbol, rows):
    key = (symbol, rows[-1][0], len(rows))
    if key not in memo:
        for k in [k for k in memo if k[0] == symbol]: del memo[k]
        long_, short, zz = signals(rows)
        memo[key] = (long_, short, zz, trend(rows), *onay_degerleri(rows))
    return memo[key]

def analyse(symbol, side, setup, use_trend, tp, sl, hours, onay=True, bekle=4):
    """Testteki gibi 5 coin BIRLIKTE islenir: en fazla 3 acik islem, gunde 3 stop siniri
    ve stop sonrasi bekleme tum coinlerde ortaktir."""
    with ThreadPoolExecutor(5) as ex:
        data = dict(zip(COINS, ex.map(candles, COINS)))
    with memo_lock:
        info = {c: hazirla(c, data[c]) for c in COINS}
    start = min(data[c][-1][0] for c in COINS) + BAR - 20 * DAY
    want = {"fvg": {"FVG"}, "ob": {"OB"}, "herhangi": {"FVG", "OB"}}[setup]
    cands = []
    for ci, coin in enumerate(COINS):
        rows = data[coin]; long_, short, _, tr, hist, cci = info[coin]
        for s, sig in ((-1, short), (1, long_)):
            if side not in (0, s): continue
            for i, names in sig.items():
                if names & want and rows[i][0] >= start and (not use_trend or tr[i] == s) and (not onay or onayli_mi(hist, cci, i, s)):
                    cands.append((rows[i][0] + BAR, ci, i, s, "+".join(sorted(names & want))))
    trades, busy, stops = [], {}, []
    for now, ci, i, s, name in sorted(cands):
        busy = {k: v for k, v in busy.items() if v > now}
        if ci in busy or len(busy) >= MAXOPEN: continue
        if sum(e <= now and gun(e) == gun(now) for e in stops) >= 3: continue
        if bekle and any(e <= now < e + bekle * HOUR for e in stops): continue
        rows = data[COINS[ci]]
        r = trade(rows, i, s, tp, sl, hours * 12); r.update(tip=name, coin=COINS[ci])
        if r["durum"] in ("açık", "bekliyor"): busy[ci] = float("inf")   # dolmayi bekleyen emir de hak kullanir
        elif r["cikis"] is not None:
            end = rows[r["cikis"]][0] + BAR; busy[ci] = end
            if r["durum"] == "stop": stops.append(end)
        trades.append(r)
    def ozetle(liste):
        done = sorted((x for x in liste if x["durum"] in ("hedef", "stop", "süre")), key=lambda x: data[x["coin"]][x["cikis"]][0])
        eq = 1.0
        for x in done: eq *= 1 + 0.005 / (sl + MAKER + TAKER + SLIP) * x["net"]
        return dict(islem=len(done), kazanma=sum(x["net"] > 0 for x in done) / len(done) if done else None,
                    net=sum(x["net"] for x in done) / len(done) if done else None, sermaye=eq - 1)
    rows = data[symbol]; _, _, zz, tr, hist, cci = info[symbol]
    mine = [x for x in trades if x["coin"] == symbol]
    first = next(k for k, r in enumerate(rows) if r[0] >= start)
    return dict(mumlar=rows, bolgeler=[z for z in zz if (z["end"] is None or z["end"] >= first) and z["tip"] in want],
                islemler=mine, ozet=ozetle(mine), toplam=ozetle(trades), hist=hist, cci=cci, ilk=first, trend=tr[-1], trendler=tr, ema=ema_cizgi(rows), coin=symbol,
                sinyal={str(s): {i: sorted(n & want) for i, n in sig.items() if n & want and i >= first} for s, sig in ((-1, info[symbol][1]), (1, info[symbol][0]))},
                stoplar=stops, tum=[dict(x, zaman=data[x["coin"]][x["i"]][0] + BAR) for x in trades],
                aciklar=[[data[x["coin"]][x["i"]][0] + BAR, None if x["cikis"] is None else data[x["coin"]][x["cikis"]][0] + BAR, x["coin"]]
                         for x in trades if x["durum"] not in ("dolmadi", "bekliyor")])

PAGE = r"""<!doctype html><html lang="tr"><meta charset="utf-8"><title>FVG / OB sinyal ekranı</title>
<style>
body{margin:0;background:#10141b;color:#d7dde6;font:13px system-ui,sans-serif}
header,#stats,#warn{padding:8px 14px;display:flex;gap:12px;flex-wrap:wrap;align-items:center}
select,input,button{background:#1b222d;color:inherit;border:1px solid #323c4b;border-radius:6px;padding:4px 8px}
input[type=number]{width:62px}#warn{background:#3a2a10;color:#ffd58a}
.k{background:#1b222d;border-radius:8px;padding:6px 12px}.k b{display:block;font-size:17px}
canvas{display:block;width:100%}#cv{height:64vh;cursor:grab;touch-action:none}#cv:active{cursor:grabbing}
table{border-collapse:collapse;width:100%}td,th{padding:4px 10px;border-bottom:1px solid #232b37;text-align:right}
tbody tr{cursor:pointer}tbody tr:hover{background:#1b222d}.g{color:#35c98e}.r{color:#ff6b6b}
#toasts{position:fixed;right:14px;top:14px;display:flex;flex-direction:column;gap:8px;z-index:9;max-width:330px}
.toast{padding:12px 16px;border-radius:10px;color:#fff;box-shadow:0 6px 24px #0009;cursor:pointer;white-space:pre-line}
.toast b{display:block;font-size:18px}.toast.long{background:#127a4c}.toast.short{background:#b32b43}.toast.bilgi{background:#34425a}
#sartlar{display:flex;gap:10px;flex-wrap:wrap;padding:4px 14px 8px}
.kart{background:#1b222d;border:2px solid #323c4b;border-radius:10px;padding:8px 12px;flex:1;min-width:300px}
.kart.acilir{border-color:#35ff9e}.kart h4{margin:0 0 4px;font-size:14px}.kart div{padding:1px 0}
.kart .karar{font-size:15px;font-weight:700;margin-top:5px}
#mini{display:grid;grid-template-columns:repeat(auto-fit,minmax(240px,1fr));gap:8px;padding:4px 14px 8px}
.mk{background:#161c26;border:2px solid #323c4b;border-radius:10px;padding:6px;cursor:pointer;min-width:0}
.mk.secili{border-color:#6ea8ff}.mk .ust{display:flex;justify-content:space-between;gap:6px;font-weight:700}
.mk .alt{color:#8893a5;font-size:12px}
.mk .bugun{display:flex;flex-wrap:wrap;align-items:center;gap:4px;font-size:12px;margin:4px 0 3px;padding:3px 6px;border-radius:6px;background:#1d2430;border-left:4px solid #55617a}
.mk .bugun.arti{background:#12301f;border-left-color:#35c98e}.mk .bugun.eksi{background:#36161c;border-left-color:#ff6b6b}
.mk .bugun .et{font-weight:700;color:#d7dde6}.mk .bugun .ch{border-radius:4px;padding:0 5px;background:#2a3342}
.mk .bugun .ch.l{background:#138a55;color:#fff}.mk .bugun .ch.s{background:#c4324a;color:#fff}.mk .bugun .ch.tp{color:#35c98e}.mk .bugun .ch.sl{color:#ff6b6b}
.mk .bugun .net{margin-left:auto;font-weight:700}
.mk .bak{display:flex;align-items:baseline;gap:6px;margin:3px 0 1px;padding:1px 0 1px 7px;border-left:2px solid #55617a;font-size:12px;color:#8893a5;white-space:nowrap;overflow:hidden}
.mk .bak .em{font-size:12px}.mk .bak .tut{font-weight:700;font-size:13px;color:#d7dde6}.mk .bak .fk{font-weight:600}
.mk .bak.kar{border-left-color:#35c98e}.mk .bak.kar .fk{color:#35c98e}.mk .bak.zarar{border-left-color:#ff6b6b}.mk .bak.zarar .fk{color:#ff6b6b}
.mk .bak.notr{border-left-color:#ffc857}.mk .bak.notr .fk{color:#ffc857}
.rozet{border-radius:5px;padding:0 6px;background:#323c4b;font-size:12px}.rozet.ac{background:#138a55;color:#fff}.rozet.acik{background:#2f66c4;color:#fff}
#gun{margin:4px 14px 8px;background:#161c26;border:2px solid #323c4b;border-radius:10px;padding:8px 12px}
#gun.arti{border-color:#35c98e}#gun.eksi{border-color:#ff6b6b}
#gun .bas{display:flex;justify-content:space-between;flex-wrap:wrap;gap:8px;font-weight:700}
#gun .sayi{display:flex;gap:16px;flex-wrap:wrap;margin:6px 0}#gun .sayi div{color:#8893a5;font-size:12px}#gun .sayi b{display:block;font-size:19px;color:#d7dde6}
#gun .sayi b.g{color:#35c98e}#gun .sayi b.r{color:#ff6b6b}
#gun .islem{display:flex;gap:6px;flex-wrap:wrap}#gun .islem span{background:#1b222d;border-radius:6px;padding:2px 8px;font-size:12px;cursor:pointer}
#gun .dun{color:#8893a5;font-size:12px;margin-top:6px}#gun input{width:90px}
#gun{display:flex;gap:14px;align-items:stretch}#gun .sol{flex:1;min-width:0}
.cuz{width:250px;flex:none;background:#10151d;border:1px solid #2a3342;border-radius:8px;padding:7px 10px;font-size:12px;color:#8893a5}
.cuz .ba{display:flex;justify-content:space-between;font-size:11px;letter-spacing:.04em;font-weight:700;color:#aab4c4}
.cuz .ba i{font-style:normal;color:#35c98e}.cuz .ba i.k{color:#ff6b6b}
.cuz .tp{font-size:20px;font-weight:800;color:#e6ebf2;margin:3px 0 0}.cuz .tp small{font-size:12px;font-weight:600;margin-left:6px}
.cuz .bar{display:flex;height:4px;border-radius:2px;overflow:hidden;background:#2a3342;margin:6px 0}
.cuz .bar b{display:block}.cuz .sat{display:flex;justify-content:space-between;line-height:1.55}.cuz .sat b{color:#d7dde6;font-weight:600}
.cuz .alt{font-size:10.5px;margin-top:3px;color:#667085}
@media(max-width:760px){#gun{flex-direction:column}.cuz{width:auto}}
</style>
<div id="warn">Sanal izleme içindir, yatırım tavsiyesi değildir. Ayarlar yalnızca son 20 güne göre seçildi; ileride aynı sonucu vermeyebilir. Emir gönderilmez.</div>
<header>
<select id="coin"><option>BTCUSDT<option>ETHUSDT<option>BNBUSDT<option>SOLUSDT<option>XRPUSDT</select>
<select id="side"><option value="-1">Açığa satış<option value="1">Alım<option value="0">İki yön</select>
<select id="setup"><option value="herhangi">FVG veya OB<option value="fvg">FVG<option value="ob">OB</select>
<label><input type="checkbox" id="trend" checked> 1s trend filtresi</label>
<label>Hedef % <input type="number" id="tp" value="0.5" step="0.1" min="0.1"></label>
<label>Stop % <input type="number" id="sl" value="1.0" step="0.1" min="0.1"></label>
<label>Süre (saat) <input type="number" id="hours" value="24" min="1"></label>
<label>Onay <select id="onay"><option value="1">MACD histogram + CCI<option value="0">Yok</select></label>
<label>Stop sonrası bekle (saat) <input type="number" id="bekle" value="4" min="0"></label>
<span title="Gerçek zamanlı ölçüm bitene kadar ayarlar değiştirilemez; Telegram da aynı ayarı kullanır.">🔒 Ayarlar kilitli · vadeli veri · ölçüm 06/12/2026 19:00'dan beri</span>
<span style="color:#ffd54a">İpucu: grafikte bir mumun üstüne gelip <b>A</b>'ya bas → şart simülasyonu (tekrar A veya Esc kapatır)</span>
<button id="go">Yenile</button><button id="bell">🔔 Bildirimleri aç</button><button id="test">Test</button><span id="watch"></span><span id="msg"></span><span id="canli" style="font-weight:700">○ canlı akış bağlanıyor…</span></header>
<div id="toasts"></div><div id="gun"></div><div id="mini"></div><div id="stats"></div><div id="sartlar"></div><canvas id="cv"></canvas>
<div id="baslik" style="padding:8px 14px;font-weight:600">Tüm coinler yükleniyor…</div><div style="overflow-x:auto"><table><thead><tr><th>Zaman<th>Coin<th>Yön<th>Tip<th>Giriş<th>TP<th>SL<th>Durum<th>Net %</tr></thead><tbody id="tb"></tbody></table></div>
<script>
const $=id=>document.getElementById(id);let D=null,view={end:0,n:160},drag=null,sel=null,busy=false,again=false,key="";
const f=p=>p>=100?p.toFixed(2):p.toFixed(4);
const when=t=>new Date(t).toLocaleString("tr-TR",{day:"2-digit",month:"2-digit",hour:"2-digit",minute:"2-digit"});
const ALL={};
const ayar=()=>["side","setup","tp","sl","hours","onay","bekle"].map(i=>$(i).value).join("|")+"|"+$("trend").checked;
function liste(){const k=ayar(),rows=[];
 for(const [c,v] of Object.entries(ALL))if(v.ayar===k)for(const x of v.j.islemler)rows.push({c,x,t:v.j.mumlar[x.i][0]});
 rows.sort((p,q)=>q.t-p.t||p.c.localeCompare(q.c));
 $("tb").innerHTML=rows.map(({c,x,t})=>`<tr data-c="${c}" data-t="${t}"><td>${when(t+300000)}<td>${c.replace("USDT","")}<td class="${x.yon>0?'g':'r'}">${x.yon>0?'LONG':'SHORT'}<td>${x.tip}<td>${f(x.giris)}<td>${f(x.hedef)}<td>${f(x.stop)}<td>${x.durum}<td class="${x.net>0?'g':'r'}">${x.net==null?'–':(x.net*100).toFixed(3)}`).join("");
 const n=Object.values(ALL).filter(v=>v.ayar===k).length;$("baslik").textContent=`Tüm coinler (${n}/5 yüklendi) · ${rows.length} sinyal · satıra tıklayınca grafikte açılır`;mini()}
async function load(){
 if(busy){again=true;return}busy=true;const c=$("coin").value,k=ayar();$("msg").textContent="Veri alınıyor… (ilk açılış biraz sürebilir)";
 const q=new URLSearchParams({coin:c,side:$("side").value,setup:$("setup").value,trend:$("trend").checked?1:0,tp:$("tp").value,sl:$("sl").value,hours:$("hours").value,onay:$("onay").value,bekle:$("bekle").value});
 try{const r=await fetch("/api?"+q),j=await r.json();if(j.hata)throw Error(j.hata);
  ALL[c]={ayar:k,j};if(c!==$("coin").value){again=true;throw Error("coin değişti")}
  const ayniCoin=D&&key===c,atEnd=!ayniCoin||view.end>=D.mumlar.length,bosluk=ayniCoin?Math.max(0,view.end-D.mumlar.length):0,capa=ayniCoin&&!atEnd?D.mumlar[Math.round(view.end)-1][0]:null;D=j;key=c;
  if(atEnd){view.end=D.mumlar.length+(ayniCoin?bosluk:PAY);if(!ayniCoin)sel=null}else{const i=D.mumlar.findIndex(m=>m[0]===capa);if(i>=0)view.end=i+1}
  $("msg").textContent="Son mum: "+when(D.mumlar.at(-1)[0]+300000);panel();draw()}
 catch(e){$("msg").textContent="Hata: "+e.message}
 busy=false;if(again){again=false;load()}
}
function panel(){const s=D.ozet,p=(v,d=1)=>v==null?"–":(v*100).toFixed(d)+"%";
 const t={1:"Yukarı",[-1]:"Aşağı",0:"Belirsiz"}[D.trend];
 $("stats").innerHTML=[["1s trend",t],["Kapanan işlem (20 gün)",s.islem],["Kazanma",p(s.kazanma)],["İşlem başı net",p(s.net,3)],["Sermaye (%0,5 risk)",p(s.sermaye)],["5 coin toplam",`${D.toplam.islem} işlem · ${p(D.toplam.kazanma)} · ${p(D.toplam.sermaye)}`]].map(a=>`<div class=k>${a[0]}<b>${a[1]}</b></div>`).join("");
 liste();
}

// ---- islem sartlari: secili (fare ile uzerine gelinen) ya da son kapanan mum ----
let hover=null,mumI=null;   // hover: sart analizi icin kapanmis mum · mumI: bilgi seridi icin (canli mum dahil)
function sartDurumu(i,s){const t=D.mumlar[i][0]+300000,H=3600000,gun=x=>Math.floor((x-new Date(x).getTimezoneOffset()*60000)/86400000),bekle=+$("bekle").value,onay=$("onay").value=="1",trendAc=$("trend").checked;
 const tip=(D.sinyal[s]||{})[i],ci=COINS.indexOf(D.coin);
 const stopSon=D.stoplar.filter(e=>e<=t&&t<e+bekle*H).sort().at(-1),gunStop=D.stoplar.filter(e=>e<=t&&gun(e)==gun(t)).length;
 const acik=D.aciklar.filter(([b,e,c])=>(b<t||(b==t&&COINS.indexOf(c)<ci))&&(e==null||e>t));
 const ayni=acik.some(a=>a[2]==D.coin),h=D.hist[i],hp=D.hist[i-1],c=D.cci[i],tr=D.trendler[i];
 const L=[[!!tip,`${s<0?'Direnç':'Destek'} bölgesinden dönüş mumu (FVG / OB)`,tip?tip.join("+"):"yok"],
  [!trendAc||tr==s,`1 saatlik trend ${s<0?'aşağı':'yukarı'}`,!trendAc?"filtre kapalı":({1:"yukarı",[-1]:"aşağı",0:"belirsiz"})[tr]],
  [!onay||(h!=null&&s*(h-hp)>0),`MACD histogram ${s<0?'düşüyor':'yükseliyor'}`,!onay?"onay kapalı":h>hp?"yükseliyor":"düşüyor"],
  [!onay||s*c>0,`CCI(20) sıfırın ${s<0?'altında':'üstünde'}`,!onay?"onay kapalı":c==null?"–":c.toFixed(0)],
  [stopSon==null,`Stop sonrası ${bekle} saat bekleme bitti`,stopSon==null?"serbest":"bekle: "+when(stopSon+bekle*H)+"'e kadar"],
  [gunStop<3,"Günlük 3 stop sınırı dolmadı",gunStop+"/3 stop"],
  [!ayni&&acik.length<3,"Boş pozisyon hakkı var (en fazla 3, coin başına 1)",ayni?"bu coinde açık işlem":acik.length+"/3 açık"]];
 return {L,ok:L.every(x=>x[0]),t}}
function tetik(s){const son=D.mumlar.at(-1)[4];const z=D.bolgeler.filter(z=>z.end==null&&z.yon==s&&(s<0?z.lo>son:z.up<son));
 z.sort((p,q)=>s<0?p.lo-q.lo:q.up-p.up);return z[0]}
const yonler=()=>$("side").value=="0"?[-1,1]:[+$("side").value];
function sartlar(){if(!D||!D.sinyal)return;const i=analiz??hover??D.mumlar.length-1;
 $("sartlar").innerHTML=yonler().map(s=>{const r=sartDurumu(i,s),z=tetik(s),ad=s>0?"LONG":"SHORT",px=D.mumlar[i][4],eksik=r.L.filter(x=>!x[0]).length;
  const plan=r.ok?`Giriş ${f(px)} (limit) · TP ${f(px*(1+s*$("tp").value/100))} · SL ${f(px*(1-s*$("sl").value/100))}`:
   (analiz??hover)!=null?"":z?`Beklenen bölge: ${f(z.lo)} – ${f(z.up)} (${z.tip}). Fiyat bölgeye dokunup ${s<0?f(z.lo)+' altında düşüş':f(z.up)+' üstünde yükseliş'} mumuyla kapanmalı.`:"Şu an fiyatın "+(s<0?"üstünde":"altında")+" aktif bölge yok.";
  return `<div class="kart ${r.ok?'acilir':''}"><h4>${D.coin} · ${ad} şartları · ${(analiz??hover)==null?'son kapanan mum':'seçili mum'} ${when(r.t)}</h4>${r.L.map(x=>`<div class="${x[0]?'g':'r'}">${x[0]?'✔':'✘'} ${x[1]} <span style="color:#8893a5">(${x[2]})</span></div>`).join("")}<div class="karar ${r.ok?'g':''}">${r.ok?'✅ İŞLEM AÇILIR: '+ad:'⏳ BEKLE: '+eksik+' şart eksik'}</div><div>${plan}</div></div>`}).join("")}


for(const id of ["side","setup","trend","tp","sl","hours","onay","bekle"])$(id).disabled=true;
// ---- A tusu: secili mumda sart simulasyonu (yalnizca gosterim) ----
let analiz=null;
document.addEventListener("keydown",e=>{if(!D||/INPUT|SELECT|TEXTAREA/.test(e.target.tagName))return;
 if(e.key=="a"||e.key=="A"){const i=hover??analiz;if(i==null)return;analiz=analiz===i?null:i;draw()}else if(e.key=="Escape"&&analiz!=null){analiz=null;draw()}});
function sanalIslem(i,s){const R=D.mumlar,n=R.length,px=R[i][4],tp=$("tp").value/100,sl=$("sl").value/100,hold=+$("hours").value*12,j=i+1;
 const x={giris:px,hedef:px*(1+s*tp),stop:px*(1-s*sl)};if(j>=n)return {...x,durum:"bekliyor"};
 if(!(s>0?R[j][3]<px:R[j][2]>px))return {...x,durum:"dolmadı",cikis:j};
 for(let k=j;k<Math.min(j+hold,n);k++){const [,o,h,l,c]=R[k];
  if(s>0?l<=x.stop:h>=x.stop)return {...x,durum:"stop",cikis:k};
  if(k>j&&(s>0?h>x.hedef:l<x.hedef))return {...x,durum:"hedef",cikis:k}}
 return j+hold<=n?{...x,durum:"süre",cikis:j+hold-1}:{...x,durum:"açık",cikis:n-1}}
function analizCiz(g,M,a,end,X,Y,w,W,H,HP,R){const i=analiz;if(i==null||i>=D.mumlar.length)return;const sari="#ffd54a";
 for(const s of yonler()){const r=sartDurumu(i,s),[,o,h,l,c]=D.mumlar[i],ic=i>=a&&i<end,x=X(i);
  // bolge: bu mumda dokunulan, yoksa fiyatin ustundeki (altindaki) en yakin aktif bolge
  let z=D.bolgeler.find(z=>z.yon==s&&z.end===i&&(s<0?h>=z.lo:l<=z.up)),dokundu=!!z;
  if(!z)z=D.bolgeler.filter(z=>z.yon==s&&z.start<i&&(z.end==null||z.end>i)&&(s<0?z.lo>c:z.up<c)).sort((p,q)=>s<0?p.lo-q.lo:q.up-p.up)[0];
  g.font="11px system-ui";
  if(z){const sev=s<0?z.lo:z.up,x0=Math.max(0,X(z.start));g.strokeStyle=sari;g.lineWidth=1.5;g.setLineDash([4,3]);g.strokeRect(x0,Y(z.up),Math.max(4,X(i)-x0+w/2),Math.max(2,Y(z.lo)-Y(z.up)));
   g.beginPath();g.moveTo(x0,Y(sev));g.lineTo(Math.min(W-R,x+w*4),Y(sev));g.stroke();g.setLineDash([]);g.lineWidth=1;g.fillStyle=sari;
   const yz=`${z.tip} ${dokundu?'bölgesine dokundu':'bölgesi bekleniyor'} · kapanış ${s<0?'<':'>'} ${f(sev)} olmalı`;g.fillText(yz,Math.max(2,Math.min(x0+2,W-R-g.measureText(yz).width-4)),s<0?Y(z.up)-4:Y(z.lo)+12)}
  if(ic){g.strokeStyle=sari;g.lineWidth=2;g.beginPath();g.moveTo(x,0);g.lineTo(x,H-18);g.stroke();g.lineWidth=1;
   g.strokeRect(x-w*.6,Y(h)-3,w*1.2,Y(l)-Y(h)+6);
   const h1=HP+4,h2=HP+(H-18-HP)/2,alt=H-18,yari=(h2-h1)/2,mh=Math.max(...D.hist.slice(a,end).map(v=>Math.abs(v||0)))||1,orta=h1+yari;
   for(const k of [i-1,i]){const v=D.hist[k];if(v==null)continue;const y=orta-v/mh*(yari-2);g.strokeStyle=sari;g.strokeRect(X(k)-w*.45,Math.min(y,orta)-1,w*.9,Math.abs(y-orta)+2)}
   const cc=Math.max(150,...D.cci.slice(a,end).map(v=>Math.abs(v||0))),cy=(h2+alt)/2-(D.cci[i]||0)/cc*((alt-h2)/2-2);g.fillStyle=sari;g.beginPath();g.arc(x,cy,4,0,7);g.fill()}
  // sanal islem: bu mumda girilseydi
  const t=sanalIslem(i,s),son=t.cikis??i+1;
  if(t.durum!="dolmadı"&&t.durum!="bekliyor"){const x2=Math.max(X(son),x+60);
   for(const [p,col,ad] of [[t.giris,"#cfd6e1","Giriş"],[t.hedef,"#35ff9e","TP"],[t.stop,"#ff4d4d","SL"]]){g.strokeStyle=g.fillStyle=col;g.setLineDash([2,3]);g.beginPath();g.moveTo(x,Y(p));g.lineTo(x2,Y(p));g.stroke();g.setLineDash([]);g.fillText(ad+" "+f(p),x2+3,Y(p)+4)}}
  // sart listesi
  const sonuc={hedef:"TP'ye ulaşırdı ✔",stop:"stop olurdu ✘","süre":"süre dolardı",açık:"hâlâ açık olurdu",dolmadı:"limit emir dolmazdı",bekliyor:"henüz belli değil"}[t.durum];
  const satir=[[null,`${s<0?'SHORT':'LONG'} şart simülasyonu · ${when(r.t)}  (A: kapat)`],...r.L.map(q=>[q[0],`${q[0]?'✔':'✘'} ${q[1]} (${q[2]})`]),
   [null,`Mum: ${c<o?'kırmızı':'yeşil'} · açılış ${f(o)} · kapanış ${f(c)}`],
   ...(z?[[null,dokundu?`Dönüş mumu kontrolü: bölgeye dokundu ✔ · kapanış ${s<0?'<':'>'} ${f(s<0?z.lo:z.up)} ${(s<0?c<z.lo:c>z.up)?'✔':'✘'} · mum rengi önemsiz`:`Dönüş mumu kontrolü: fiyat henüz ${f(s<0?z.lo:z.up)} bölgesine dokunmadı`]]:[[null,'Dönüş mumu kontrolü: yakında aktif bölge yok']]),
   [r.ok,r.ok?`✅ İŞLEM AÇILIRDI → ${sonuc}`:`⏳ AÇILMAZDI (${r.L.filter(q=>!q[0]).length} şart eksik) · girilseydi: ${sonuc}`]];
  g.font="12px system-ui";const gen=Math.max(...satir.map(q=>g.measureText(q[1]).width))+16,yuk=satir.length*17+10;
  let px=ic?x+12:8;if(px+gen>W-R-4)px=Math.max(4,x-gen-12);const py=s<0?8:8+yuk+6;
  g.fillStyle="#0e131bee";g.fillRect(px,py,gen,yuk);g.strokeStyle=sari;g.strokeRect(px,py,gen,yuk);
  satir.forEach((q,k)=>{g.fillStyle=q[0]==null?(k?"#aab4c4":sari):q[0]?"#35c98e":"#ff6b6b";if(k==0)g.font="bold 12px system-ui";g.fillText(q[1],px+8,py+18+k*17);g.font="12px system-ui"})}
 g.font="11px system-ui"}
// ---- delen mum isareti (yalnizca bilgi; strateji kararini etkilemez) ----
function delenMi(M,i){if(i<1)return false;const [,o,h,l,c]=M[i],[,o1,h1,l1,c1]=M[i-1];
 return c1<o1&&(o1-c1)>=.5*Math.max(h1-l1,1e-12)&&c>c1+.5*(o1-c1)&&c<o1&&c>o&&o<c1}
function delenIsaretleri(g,M,a,end,X,Y,w){const son=LIVE[D.coin]?M.length-1:M.length;g.font="10px system-ui";g.fillStyle="#3ddc84";
 for(let i=a;i<Math.min(end,son);i++){if(!delenMi(M,i))continue;const x=X(i),y=Y(M[i][3])+6;
  g.beginPath();g.moveTo(x,y);g.lineTo(x-4,y+7);g.lineTo(x+4,y+7);g.fill();if(w>=8)g.fillText("Delen",x-12,y+17)}
 g.font="11px system-ui"}
// ---- gunluk kar / zarar paneli (5 coin, sanal) ----
function gunVerisi(geri){const d=new Date();d.setHours(0,0,0,0);d.setDate(d.getDate()-geri);const b=d.getTime();d.setDate(d.getDate()+1);const e=d.getTime(),k=ayar(),sl=$("sl").value/100;
 const L=[];let yuklu=0;for(const [c,v] of Object.entries(ALL)){if(v.ayar!==k)continue;yuklu++;const M=v.j.mumlar;
  for(const x of v.j.islemler){const t=M[x.i][0]+300000;if(t<b||t>=e||x.durum=="dolmadi")continue;let net=x.net,durum=x.durum;
   if(durum=="açık"){const p=(LIVE[c]||M.at(-1))[4];net=x.yon*(p/x.giris-1)-0.0002-0.0005*p/x.giris}
   L.push({c,t,x,net,durum,ts:M[x.i][0]})}}
 L.sort((p,q)=>p.t-q.t);const kapali=L.filter(q=>["hedef","stop","süre"].includes(q.durum)),acik=L.filter(q=>q.durum=="açık");
 const etki=A=>A.reduce((s,q)=>s*(1+0.005/(sl+0.0009)*q.net),1)-1;
 return {b,yuklu,L,kapali,acik,bekleyen:L.filter(q=>q.durum=="bekliyor").length,tp:kapali.filter(q=>q.durum=="hedef").length,sl:kapali.filter(q=>q.durum=="stop").length,
  sure:kapali.filter(q=>q.durum=="süre").length,kazanan:kapali.filter(q=>q.net>0).length,gercek:etki(kapali),acikEtki:etki(acik)}}
function gunPaneli(){const kutu=$("gun");if(!kutu.children.length){kutu.innerHTML='<div class="sol"><div class="bas"><span id="gunBas"></span><label style="font-weight:400">Örnek sermaye ($) <input type="number" id="sermaye" min="0" step="100"></label></div><div class="sayi" id="gunSayi"></div><div class="islem" id="gunIslem"></div><div class="dun" id="gunDun"></div></div><div class="cuz" id="cuzdan">Cüzdan alınıyor…</div>';
   $("sermaye").value=localStorage.getItem("sermaye")||1000;$("sermaye").oninput=()=>{localStorage.setItem("sermaye",$("sermaye").value);gunPaneli()};
   $("gunIslem").onclick=e=>{const s=e.target.closest("span[data-c]");if(!s)return;const c=s.dataset.c,v=ALL[c];$("coin").value=c;D=v.j;key=c;const i=D.mumlar.findIndex(m=>m[0]===+s.dataset.t);sel=i;view.end=i+view.n/2;clamp();panel();draw();$("cv").scrollIntoView({behavior:"smooth"})}}
 const G=gunVerisi(0),Y=gunVerisi(1),ser=+$("sermaye").value||0;
 const yz=v=>(v>0?"+":"")+(v*100).toFixed(2)+"%",usd=v=>(v>0?"+":"")+(v*ser).toFixed(2)+" $",renk=v=>v>0?"g":v<0?"r":"";
 const toplam=(1+G.gercek)*(1+G.acikEtki)-1;kutu.className=toplam>0?"arti":toplam<0?"eksi":"";
 $("gunBas").textContent=`BUGÜN (${new Date(G.b).toLocaleDateString("tr-TR")}) · sanal kâr / zarar · 5 coin${G.yuklu<5?" · yükleniyor "+G.yuklu+"/5":""}`;
 const kart=(ad,deger,sinif="")=>`<div>${ad}<b class="${sinif}">${deger}</b></div>`;
 $("gunSayi").innerHTML=kart("Kapanan kâr/zarar",`${yz(G.gercek)} · ${usd(G.gercek)}`,renk(G.gercek))+kart("Açık işlem (anlık)",G.acik.length?`${yz(G.acikEtki)} · ${usd(G.acikEtki)}`:"yok",renk(G.acikEtki))+
  kart("İşlem (açılan)",G.L.length-G.bekleyen)+kart("TP / SL / süre",`${G.tp} / ${G.sl} / ${G.sure}`)+kart("Kazanma",G.kapali.length?Math.round(G.kazanan/G.kapali.length*100)+"%":"–")+(G.bekleyen?kart("Bekleyen emir",G.bekleyen):"");
 $("gunIslem").innerHTML=G.L.length?G.L.map(q=>`<span data-c="${q.c}" data-t="${q.ts}">${new Date(q.t).toLocaleTimeString("tr-TR",{hour:"2-digit",minute:"2-digit"})} ${q.c.replace("USDT","")} ${q.x.yon>0?"LONG":"SHORT"} <b class="${renk(q.net||0)}">${q.durum=="bekliyor"?"emir bekliyor":(q.durum=="hedef"?"TP ":q.durum=="stop"?"SL ":q.durum=="açık"?"açık ":"süre ")+yz(q.net)}</b></span>`).join(""):'<span>Bugün henüz işlem açılmadı.</span>';
 $("gunDun").textContent=`Dün: ${Y.kapali.length} kapanan işlem (TP ${Y.tp}, SL ${Y.sl}) · ${yz(Y.gercek)} · ${usd(Y.gercek)}   |   Hesap: stop başına sermayenin %0,5'i risk, komisyon dahil, fonlama hariç.`}

// ---- coin bazli gercek Binance bakiyesi (sunucu /bakiye, 20 sn'de bir) ----
let BAKIYE=null;
let bakiyeIz="";
async function bakiyeAl(){let y;try{y=await (await fetch("/bakiye")).json()}catch(e){y={bagli:false,neden:"sunucuya ulaşılamadı"}}
 const iz=JSON.stringify({...y,cuzdan:y.cuzdan?{...y.cuzdan,zaman:0}:null});BAKIYE=y;if(iz!==bakiyeIz){bakiyeIz=iz;mini()}cuzdanCiz()}
// ust paneldeki kucuk Binance cuzdan karti (canli)
function cuzdanCiz(){const el=$("cuzdan");if(!el)return;const B=BAKIYE;
 if(!B||!B.bagli||!B.cuzdan){el.innerHTML=`<div class="ba"><span>BINANCE CÜZDAN</span></div><div style="margin-top:6px">${B?"Bağlı değil: "+(B.neden||""):"Alınıyor…"}</div>`;return}
 const c=B.cuzdan,u=v=>v.toFixed(2)+" $",isr=v=>(v>0?"+":"")+v.toFixed(2)+" $",renk=v=>v>0.005?"#35c98e":v<-0.005?"#ff6b6b":"#ffc857";
 const gun=c.bugun+c.acik_kar,yz=c.gun_basi?gun/c.gun_basi*100:0,top=Math.max(c.marjin_bakiye,0.01),p=v=>Math.max(0,v/top*100)+"%";
 const once=Math.max(0,Math.round((Date.now()-c.zaman)/1000));
 el.innerHTML=`<div class="ba"><span>BINANCE CÜZDAN · ${B.ortam=="canli"?"CANLI":"TESTNET"}</span><i class="${B.aktif?"":"k"}" title="${B.akis?"Binance hesap akışı (WebSocket) bağlı: değişiklikler anında gelir":"Hesap akışı bağlı değil: 20 sn'de bir yenilenir"}">● ${B.aktif?"bot açık":"bot kapalı"} · ${B.akis?"anlık":"<span style='color:#ff6b6b'>akış kopuk, yeniden bağlanıyor</span>"}</i></div>`+
  (B.futures_izni===false?`<div style="margin:5px 0;padding:4px 6px;border-radius:5px;background:#4b1b23;color:#ffb3b3;font-weight:600">⛔ API anahtarında Futures izni yok — emir açılamaz</div>`:"")+
  `<div class="tp">${u(c.marjin_bakiye)}<small style="color:${renk(gun)}">${isr(gun)} · ${(yz>=0?"+":"")+yz.toFixed(2)}% bugün</small></div>`+
  `<div class="bar" title="mavi: işlemde · mor: emirde · gri: boşta"><b style="width:${p(c.pozisyonda)};background:#3d7bff"></b><b style="width:${p(c.emirde)};background:#a46bff"></b></div>`+
  `<div class="sat"><span><span style="color:#8893a5">●</span> Boşta</span><b>${u(c.bosta)}</b></div>`+
  `<div class="sat"><span><span style="color:#3d7bff">●</span> İşlemde (marjin)</span><b>${u(c.pozisyonda)}</b></div>`+
  `<div class="sat"><span><span style="color:#a46bff">●</span> Emirde</span><b>${u(c.emirde)}</b></div>`+
  `<div class="sat"><span>Açık kâr/zarar</span><b style="color:${renk(c.acik_kar)}">${isr(c.acik_kar)}</b></div>`+
  `<div class="sat"><span>Pozisyon · bekleyen emir</span><b>${c.poz_sayisi} · ${c.bekleyen_emir}</b></div>`+
  `<div class="alt">Cüzdan ${u(c.toplam)} · gün başı ${u(c.gun_basi)} · ${once} sn önce</div>`}
setInterval(bakiyeAl,3000);setTimeout(bakiyeAl,500);   // sunucu onbellekli; hesap akisi olay gonderince taze veri gelir
function bakiyeKutusu(el,c){const B=BAKIYE;
 if(!B||!B.bagli){el.className="bak yok";el.textContent=B?"Binance bağlı değil ("+(B.neden||"")+")":"Bakiye alınıyor…";return}
 const v=B.coin[c],fark=v.bugun+v.acik,yuz=B.pay?fark/B.pay*100:0,tip=fark>0.005?"kar":fark<-0.005?"zarar":"notr";
 el.className="bak "+tip;
 el.innerHTML=`<span class="em">${tip=="kar"?"🚀":tip=="zarar"?"💣":"•"}</span><span class="tut">${v.bakiye.toFixed(2)} $</span>`+
  `<span class="fk">${fark>=0?"+":""}${fark.toFixed(2)} $ · ${yuz>=0?"+":""}${yuz.toFixed(2)}%</span>${v.acik?`<span>açık ${v.acik>=0?"+":""}${v.acik.toFixed(2)}</span>`:""}${B.aktif?"":"<span>· bot kapalı</span>"}`}

// ---- 5 kucuk grafik ----
const miniOfs={};
function mini(){gunPaneli();const k=ayar(),kutu=$("mini"),BG=gunVerisi(0);
 if(!kutu.children.length)for(const c of COINS){const d=document.createElement("div");d.className="mk";d.dataset.c=c;d.innerHTML='<div class="ust"></div><div class="bak yok"></div><canvas></canvas><div class="bugun"></div><div class="alt"></div>';kutu.append(d);const t=d.children[2];let s=null,kaydi=false;
  t.onpointerdown=e=>{e.preventDefault();t.setPointerCapture(e.pointerId);s={x:e.clientX,o:miniOfs[c]||0};kaydi=false};
  t.onpointermove=e=>{if(!s||!ALL[c])return;const dx=e.clientX-s.x;if(Math.abs(dx)>4)kaydi=true;if(!kaydi)return;
   miniOfs[c]=Math.max(-76,Math.min(ALL[c].j.mumlar.length-96,Math.round(s.o+dx/((t.clientWidth-6)/96))));mini()};
  t.onpointerup=t.onpointercancel=()=>s=null;
  t.ondblclick=()=>{miniOfs[c]=0;mini()};
  d.onclick=()=>{if(kaydi){kaydi=false;return}sec(c)}}
 for(const d of kutu.children){const c=d.dataset.c,v=ALL[c];d.classList.toggle("secili",c===$("coin").value);const ust=d.children[0],bk=d.children[1],cv=d.children[2],bg=d.children[3],alt=d.children[4];bakiyeKutusu(bk,c);
  if(!v||v.ayar!==k){ust.textContent=c.replace("USDT","")+" · yükleniyor…";alt.textContent="";bg.innerHTML="";bg.className="bugun";cv.getContext("2d").clearRect(0,0,cv.width,cv.height);continue}
  const J=v.j,M=canliMumlar(c,J.mumlar),son=J.mumlar.length-1,eski=D,eh=hover;D=J;
  const durum=yonler().map(s=>{const r=sartDurumu(son,s),ad=s>0?"LONG":"SHORT",acik=J.islemler.some(x=>x.yon==s&&x.durum=="açık");
   return {ad,s,acik,ok:r.ok,eksik:r.L.filter(x=>!x[0]).length,z:tetik(s)}});D=eski;hover=eh;
  ust.innerHTML=`<span>${c.replace("USDT","")} <span style="font-weight:400">${f(M.at(-1)[4])}</span></span><span>${durum.map(q=>`<span class="rozet ${q.acik?'acik':q.ok?'ac':''}">${q.acik?q.ad+' AÇIK':q.ok?'AÇ: '+q.ad:q.ad+' BEKLE '+q.eksik}</span>`).join(" ")}</span>`;
  {const B=BG.L.filter(q=>q.c===c),A=B.filter(q=>q.durum!="bekliyor"),bek=B.length-A.length,lg=A.filter(q=>q.x.yon>0).length,
    tp=A.filter(q=>q.durum=="hedef").length,sl=A.filter(q=>q.durum=="stop").length,su=A.filter(q=>q.durum=="süre").length,ac=A.filter(q=>q.durum=="açık").length,
    net=A.reduce((t,q)=>t+(q.net||0),0);
   bg.className="bugun"+(A.length?(net>0?" arti":net<0?" eksi":""):"");
   bg.innerHTML=A.length||bek?`<span class="et">BUGÜN</span><span class="ch">${A.length} işlem</span>`+(lg?`<span class="ch l">▲ ${lg} LONG</span>`:"")+(A.length-lg?`<span class="ch s">▼ ${A.length-lg} SHORT</span>`:"")+
     (tp?`<span class="ch tp">TP ${tp}</span>`:"")+(sl?`<span class="ch sl">SL ${sl}</span>`:"")+(su?`<span class="ch">süre ${su}</span>`:"")+(ac?`<span class="ch" style="background:#2f66c4;color:#fff">${ac} açık</span>`:"")+(bek?`<span class="ch">${bek} emir bekliyor</span>`:"")+
     (A.length?`<span class="net ${net>0?'g':net<0?'r':''}">${net>0?"+":""}${(net*100).toFixed(2)}%</span>`:"")
    :'<span class="et">BUGÜN</span><span style="color:#8893a5">işlem yok</span>'}
  const o=J.ozet;alt.textContent=`1s trend: ${({1:"yukarı",[-1]:"aşağı",0:"belirsiz"})[J.trend]} · 20 gün: ${o.islem} işlem · ${o.kazanma==null?"–":(o.kazanma*100).toFixed(0)+"%"} kazanma`;
  const W=cv.clientWidth,H=150,r=devicePixelRatio||1;cv.width=W*r;cv.height=H*r;const g=cv.getContext("2d");g.scale(r,r);
  const n=96,sag=M.length-(miniOfs[c]||0),a=Math.max(0,sag-n),bit=Math.min(sag,M.length),V=M.slice(a,bit),R=6,w=(W-R)/n,gor=J.islemler.filter(x=>x.durum!="dolmadi"&&x.i<bit&&(x.cikis??son)>=a);
  let lo=Math.min(...V.map(m=>m[3])),hi=Math.max(...V.map(m=>m[2]));for(const x of gor){lo=Math.min(lo,x.hedef,x.stop);hi=Math.max(hi,x.hedef,x.stop)}
  const pad=(hi-lo)*.08;lo-=pad;hi+=pad;const X=i=>(i-a+.5)*w,Y=p=>(hi-p)/(hi-lo)*H;
  trendZemin(g,J,a,bit,X,w,0,H);
  for(const q of durum){const z=q.z;if(z){g.fillStyle="#ffc85730";g.fillRect(Math.max(0,X(z.start)),Y(z.up),W,Math.max(2,Y(z.lo)-Y(z.up)))}}
  for(let i=a;i<bit;i++){const [t,op,h,l,cl]=M[i];g.fillStyle=cl>=op?"#35c98e":"#ff6b6b";g.fillRect(X(i),Y(h),1,Y(l)-Y(h));g.fillRect(X(i)-w*.35,Y(Math.max(op,cl)),Math.max(1,w*.7),Math.max(1,Math.abs(Y(op)-Y(cl))))}
  g.font="bold 10px system-ui";
  for(const x of gor){const e=x.cikis??son,x1=Math.max(0,X(x.i)),x2=Math.max(X(e),x1+18);
   for(const [p,col] of [[x.giris,"#cfd6e1"],[x.hedef,"#35ff9e"],[x.stop,"#ff4d4d"]]){g.fillStyle=col;g.fillRect(x1,Y(p),x2-x1,1.5)}
   if(x.i+1>=a&&x.durum!="bekliyor"){g.strokeStyle="#2fe57a";g.setLineDash([4,3]);g.beginPath();g.moveTo(X(x.i+1),0);g.lineTo(X(x.i+1),H);g.stroke();g.setLineDash([])}
   if(x.durum=="stop"){g.fillStyle="#ff2d2d";g.fillRect(X(x.cikis)-1,0,2,H)}
   if(x.i>=a){const ad=x.yon>0?"LONG":"SHORT",gen=g.measureText(ad).width+6,tx=Math.min(X(x.i),W-gen);g.fillStyle=x.yon>0?"#138a55":"#c4324a";g.fillRect(tx,H-14,gen,14);g.fillStyle="#fff";g.fillText(ad,tx+3,H-4)}}}}
// arka plan = o mumdaki 1 saatlik trend (yesil yukari / sari belirsiz / kirmizi asagi); canli mum son trendi kullanir
const TRZ={1:"#15432d",0:"#45390c",[-1]:"#4b1b23"},TRY={1:"#35c98e",0:"#ffc857",[-1]:"#ff6b6b"};
function trendZemin(g,J,a,end,X,w,y,h){const T=J.trendler||[],t=i=>i<T.length?T[i]:J.trend;
 for(let i=a;i<end;){const v=t(i);let k=i+1;while(k<end&&t(k)===v)k++;g.fillStyle=TRZ[v]||TRZ[0];g.fillRect(X(i)-w/2,y,(k-i)*w+.5,h);i=k}}
// saatlik EMA50 / EMA200 (trend hesabindakiyle ayni) ve kesisimleri; yalnizca fiyat alanina cizilir
const E50="#4fc3ff",E200="#e08cff";
function emaCiz(g,a,end,X,Y,W,R,HP,lo,hi){const E=D.ema;if(!E)return;const [e50,e200]=E,n=e50.length,v=(A,i)=>A[Math.min(i,n-1)];
 g.save();g.beginPath();g.rect(0,0,W-R,HP);g.clip();
 for(const [A,col] of [[e200,E200],[e50,E50]]){g.strokeStyle=col;g.lineWidth=1.8;g.beginPath();let ilk=true;
  for(let i=a;i<end;i++){const p=v(A,i);if(p==null){ilk=true;continue}g[ilk?"moveTo":"lineTo"](X(i),Y(p));ilk=false}g.stroke()}
 g.font="bold 11px system-ui";
 for(let i=Math.max(a,1);i<end;i++){const x1=v(e50,i),y1=v(e200,i),x0=v(e50,i-1),y0=v(e200,i-1);if(x1==null||y1==null||x0==null||y0==null||(x1>y1)===(x0>y0))continue;
  const up=x1>y1,col=up?"#35ff9e":"#ff4d6d",x=X(i);g.strokeStyle=col;g.lineWidth=1.5;g.setLineDash([2,4]);g.beginPath();g.moveTo(x,0);g.lineTo(x,HP);g.stroke();g.setLineDash([]);
  const py=Y((x1+y1)/2);if(py>0&&py<HP){g.fillStyle=col;g.beginPath();g.arc(x,py,5,0,7);g.fill()}
  const yazi=up?"EMA50 ↑ EMA200 (yukarı kesişim)":"EMA50 ↓ EMA200 (aşağı kesişim)";g.fillStyle="#0e131bdd";g.fillRect(x+3,30,g.measureText(yazi).width+8,16);g.fillStyle=col;g.fillText(yazi,x+7,42)}
 g.restore();g.lineWidth=1;
 const son=Math.min(end,n)-1,P=[];for(const [ad,A,col] of [["EMA50",e50,E50],["EMA200",e200,E200]]){const p=v(A,son);if(p==null)continue;
  P.push([`— ${ad} (1s) ${f(p)}${p>hi?" ▲ grafiğin üstünde":p<lo?" ▼ grafiğin altında":""}`,col])}
 if(P.length){g.font="bold 11px system-ui";const gen=P.reduce((s,[m])=>s+g.measureText(m).width+12,0)+4;let x=W-R-gen-4;g.fillStyle="#0e131bcc";g.fillRect(x,HP-40,gen,16);x+=6;
  for(const [m,c] of P){g.fillStyle=c;g.fillText(m,x,HP-28);x+=g.measureText(m).width+12}g.font="11px system-ui"}}
function sec(c){const v=ALL[c];$("coin").value=c;if(!v||v.ayar!==ayar()){load();mini();return}D=v.j;key=c;sel=null;hover=null;view.end=D.mumlar.length+PAY;panel();draw();if(busy)again=true;$("sartlar").scrollIntoView({behavior:"smooth"})}
addEventListener("resize",mini);
function draw(){if(!D)return;sartlar();const cv=$("cv"),W=cv.clientWidth,H=cv.clientHeight,r=devicePixelRatio||1;cv.width=W*r;cv.height=H*r;
 const g=cv.getContext("2d");g.scale(r,r);const M=canliMumlar(D.coin,D.mumlar),n=view.n,sag=Math.round(view.end),a=Math.max(0,sag-n),end=Math.min(sag,M.length),V=M.slice(a,end),R=70,w=(W-R)/n;
 let lo=Math.min(...V.map(m=>m[3])),hi=Math.max(...V.map(m=>m[2]));
 for(const x of D.islemler){const e=x.cikis??x.i+1;if(x.durum=="dolmadi"||e<a||x.i>=end)continue;lo=Math.min(lo,x.hedef,x.stop);hi=Math.max(hi,x.hedef,x.stop)}const pad=(hi-lo)*.12;lo-=pad;hi+=pad;
 const HP=Math.round(H*.72),X=i=>(i-a+.5)*w,Y=p=>(hi-p)/(hi-lo)*(HP-8);g.font="11px system-ui";
 trendZemin(g,D,a,end,X,w,0,HP);
 for(let k=0;k<=5;k++){const p=lo+(hi-lo)*k/5;g.fillStyle="#232b37";g.fillRect(0,Y(p),W-R,1);g.fillStyle="#8893a5";g.fillText(f(p),W-R+6,Y(p)+4)}
 for(let k=Math.floor(n/12);k<n&&a+k<end;k+=Math.ceil(n/6)){g.fillStyle="#8893a5";g.fillText(when(M[a+k][0]),X(a+k)-30,H-5)}
 g.save();g.beginPath();g.rect(0,0,W-R,H-18);g.clip();
 for(const z of D.bolgeler){const e=z.end==null?M.length:z.end;if(e<a||z.start>end)continue;
  g.fillStyle=z.tip=="FVG"?(z.yon>0?"#1fae8a33":"#e0525233"):(z.yon>0?"#3d7bff38":"#ff9a2e38");
  g.fillRect(X(z.start),Y(z.up),X(e)-X(z.start),Math.max(1,Y(z.lo)-Y(z.up)));g.fillStyle="#aab4c4";if(w>3)g.fillText(z.tip,X(z.start)+2,Y(z.up)+10)}
 for(let i=a;i<end;i++){const [t,o,h,l,c]=M[i];g.fillStyle=c>=o?"#35c98e":"#ff6b6b";g.fillRect(X(i),Y(h),1,Y(l)-Y(h));g.fillRect(X(i)-w*.35,Y(Math.max(o,c)),Math.max(1,w*.7),Math.max(1,Math.abs(Y(o)-Y(c))))}
 emaCiz(g,a,end,X,Y,W,R,HP,lo,hi);
 delenIsaretleri(g,M,a,end,X,Y,w);
 for(const x of D.islemler){const gi=x.i+1;if(x.durum=="dolmadi"||x.durum=="bekliyor"||gi<a||gi>=end)continue;
  g.strokeStyle="#2fe57a";g.lineWidth=1;g.setLineDash([6,4]);g.beginPath();g.moveTo(X(gi),0);g.lineTo(X(gi),H-18);g.stroke();g.setLineDash([]);
  const ad=x.yon>0?"LONG":"SHORT";g.font="bold 11px system-ui";const gen=g.measureText(ad).width+8;
  g.fillStyle=x.yon>0?"#138a55":"#c4324a";g.fillRect(X(gi)+2,HP-22,gen,16);g.fillStyle="#fff";g.fillText(ad,X(gi)+6,HP-10);g.font="11px system-ui"}
 for(const x of D.islemler){if(x.durum!="stop"||x.cikis<a||x.cikis>=end)continue;
  const sx=X(x.cikis);g.fillStyle="#ff2d2d";g.fillRect(sx-1,0,2,H-18);g.fillText("STOP",sx+4,12)}
 for(const x of D.islemler){const e=x.cikis??(x.durum=="açık"?M.length-1:x.i+1);if(e<a||x.i>end)continue;
  const on=sel===x.i||x.durum!="dolmadi";
  if(on)for(const [p,col,nm,kesik] of [[x.giris,"#cfd6e1","Giriş",[5,4]],[x.hedef,"#35ff9e","TP",[]],[x.stop,"#ff4d4d","SL",[]]]){const x2=Math.max(X(e),X(x.i)+70);g.strokeStyle=g.fillStyle=col;g.lineWidth=sel===x.i?2:1.3;g.setLineDash(kesik);g.beginPath();g.moveTo(X(x.i),Y(p));g.lineTo(x2,Y(p));g.stroke();g.setLineDash([]);g.lineWidth=1;g.fillText(nm+" "+f(p),Math.min(X(x.i)+4,W-R-g.measureText(nm+" "+f(p)).width-2),Y(p)-3)}
  const up=x.yon>0,y=up?Y(M[x.i][3])+8:Y(M[x.i][2])-8,d=up?1:-1;g.fillStyle=x.durum=="dolmadi"?"#6b7585":up?"#35ff9e":"#ff4d6d";
  g.beginPath();g.moveTo(X(x.i),y);g.lineTo(X(x.i)-6,y+10*d);g.lineTo(X(x.i)+6,y+10*d);g.fill();
  if(x.cikis!=null){g.fillStyle=x.net>0?"#35c98e":"#ff6b6b";g.beginPath();g.arc(X(x.cikis),Y(x.durum=="hedef"?x.hedef:x.durum=="stop"?x.stop:M[x.cikis][4]),4,0,7);g.fill()}}
 {const h1=HP+4,h2=HP+(H-18-HP)/2,alt=H-18,yari=(h2-h1)/2;g.fillStyle="#323c4b";g.fillRect(0,HP,W,1);g.fillRect(0,h2,W,1);
  const mh=Math.max(...D.hist.slice(a,end).map(v=>Math.abs(v||0)))||1,orta=h1+yari;
  for(let i=a;i<end;i++){const v=D.hist[i];if(v==null)continue;g.fillStyle=v>D.hist[i-1]?"#35c98e":"#ff6b6b";const y=orta-v/mh*(yari-2);g.fillRect(X(i)-w*.35,Math.min(y,orta),Math.max(1,w*.7),Math.max(1,Math.abs(y-orta)))}
  const cc=Math.max(150,...D.cci.slice(a,end).map(v=>Math.abs(v||0))),CY=v=>(h2+alt)/2-v/cc*((alt-h2)/2-2);
  g.strokeStyle="#55617a";g.setLineDash([3,3]);g.beginPath();g.moveTo(0,CY(0));g.lineTo(W-R,CY(0));g.stroke();g.setLineDash([]);
  g.strokeStyle="#ffc857";g.beginPath();for(let i=a;i<end;i++)if(D.cci[i]!=null)g[i==a?"moveTo":"lineTo"](X(i),CY(D.cci[i]));g.stroke();
  g.fillStyle="#d7dde6";g.fillText("MACD histogram",4,h1+10);g.fillText("CCI 20",4,h2+12)}
 for(const s of yonler()){for(const k in D.sinyal[s]){const i=+k;if(i<a||i>=end||D.islemler.some(x=>x.i==i&&x.yon==s))continue;
   const y=s<0?Y(M[i][2])-7:Y(M[i][3])+7;g.fillStyle="#ffc857";g.beginPath();g.arc(X(i),y,3,0,7);g.fill()}
  const z=tetik(s);if(z&&end>=M.length){const y=Y(z.up),yk=Math.max(2,Y(z.lo)-Y(z.up)),x0=Math.max(0,X(z.start));g.strokeStyle="#ffc857";g.lineWidth=1.5;g.setLineDash([4,3]);g.strokeRect(x0,y,W-R-x0-1,yk);g.setLineDash([]);g.lineWidth=1;
   const yazi=(s<0?"SHORT":"LONG")+" tetik bölgesi "+f(s<0?z.lo:z.up);g.fillStyle="#ffc857";g.fillText(yazi,W-R-g.measureText(yazi).width-4,s<0?y-3:y+yk+11)}}
 analizCiz(g,M,a,end,X,Y,w,W,H,HP,R);
 {g.font="bold 11px system-ui";const P=[["1s trend:","#d7dde6"],["■ yukarı",TRY[1]],["■ belirsiz",TRY[0]],["■ aşağı",TRY[-1]]],gen=P.reduce((s,[m])=>s+g.measureText(m).width+8,0)+6;
  let x=W-R-gen-4;g.fillStyle="#0e131bcc";g.fillRect(x,HP-20,gen,16);x+=5;for(const [m,c] of P){g.fillStyle=c;g.fillText(m,x,HP-8);x+=g.measureText(m).width+8}g.font="11px system-ui"}
 if(mumI!=null&&mumI>=a&&mumI<end){g.fillStyle="#ffffff30";g.fillRect(X(mumI)-Math.max(1,w/2),0,Math.max(2,w),H-18)}
 g.restore();
 if(mumI!=null&&mumI>=a&&mumI<end&&M[mumI])mumBilgisi(g,M[mumI],W,R,mumI>=D.mumlar.length);
 {const v=LIVE[D.coin];if(v){const y=Y(v[4]);if(y>0&&y<HP){const col=v[4]>=v[1]?"#35c98e":"#ff6b6b";g.strokeStyle=col;g.setLineDash([2,3]);g.beginPath();g.moveTo(0,y);g.lineTo(W-R,y);g.stroke();g.setLineDash([]);
   g.fillStyle=col;g.fillRect(W-R,y-9,R,30);g.fillStyle="#fff";g.font="bold 11px system-ui";g.fillText(f(v[4]),W-R+4,y+3);g.fillText(geriSayim(),W-R+4,y+16)}}}}
// fare ile uzerine gelinen mumun acilis / en yuksek / en dusuk / kapanis bilgisi (grafigin ust seridi)
function mumBilgisi(g,m,W,R,canli){const [t,o,h,l,c]=m,yz=(c/o-1)*100,col=c>=o?"#35c98e":"#ff6b6b",bit=new Date(t+300000).toLocaleTimeString("tr-TR",{hour:"2-digit",minute:"2-digit"});
 const P=[...(canli?[["● CANLI · kapanışa "+geriSayim(),"#ffc857",1]]:[]),[when(t)+"–"+bit,"#d7dde6",1],["Açılış","#8893a5"],[f(o),"#d7dde6",1],["Yüksek","#8893a5"],[f(h),"#35c98e",1],["Düşük","#8893a5"],[f(l),"#ff6b6b",1],["Kapanış","#8893a5"],[f(c),col,1],
  [(yz>=0?"+":"")+yz.toFixed(2)+"%",col,1],["Yükseklik (Y–D)","#8893a5"],["%"+((h/l-1)*100).toFixed(2),"#d7dde6",1]];
 g.font="bold 12px system-ui";const bos=5,ara=12,gen=P.reduce((s,[m,,kl])=>s+g.measureText(m).width+(kl?ara:bos),0)+12;
 const x0=4,y0=4;g.fillStyle="#0e131bee";g.strokeStyle=col;g.lineWidth=1;g.beginPath();g.roundRect?g.roundRect(x0,y0,Math.min(gen,W-R-8),22,5):g.rect(x0,y0,Math.min(gen,W-R-8),22);g.fill();g.stroke();
 let x=x0+6;P.forEach(([m,cl,kalin],k)=>{g.font=(kalin?"bold ":"")+"12px system-ui";g.fillStyle=cl;g.fillText(m,x,y0+15);x+=g.measureText(m).width+(kalin?ara:bos)});g.font="11px system-ui"}
const cv=$("cv"),clamp=()=>{view.n=Math.min(Math.max(view.n,40),1500);view.end=Math.min(Math.max(view.end,view.n),D.mumlar.length+Math.round(view.n*.8))};
cv.onwheel=e=>{e.preventDefault();if(!D)return;view.n=Math.round(view.n*(e.deltaY>0?1.15:.87));clamp();draw()};
cv.onpointerdown=e=>{e.preventDefault();cv.setPointerCapture(e.pointerId);drag={x:e.clientX,end:view.end}};cv.onpointerup=cv.onpointercancel=()=>drag=null;
cv.ondblclick=()=>{if(D){view.end=D.mumlar.length+PAY;sel=null;draw()}};
cv.onpointerleave=()=>{hover=null;mumI=null;draw()};
cv.onpointermove=e=>{if(D&&!drag){const R=70,w=(cv.clientWidth-R)/view.n,a=Math.max(0,Math.round(view.end)-view.n),i=a+Math.floor((e.clientX-cv.getBoundingClientRect().left)/w),yeni=i>0&&i<D.mumlar.length?i:null,yeniM=i>0&&i<canliMumlar(D.coin,D.mumlar).length?i:null;if(yeni!==hover||yeniM!==mumI){hover=yeni;mumI=yeniM;draw()}return}if(!drag||!D)return;view.end=drag.end-(e.clientX-drag.x)/(cv.clientWidth/view.n);clamp();draw()};
for(const id of ["coin","side","setup","trend","tp","sl","hours","onay","bekle"])$(id).onchange=load;
$("go").onclick=load;onresize=draw;setInterval(load,30000);load();

// ---- bildirimler: 5 coinin tamami izlenir ----
const COINS=["BTCUSDT","ETHUSDT","BNBUSDT","SOLUSDT","XRPUSDT"],TAZE=15*60000;
let audio=null,seen=new Set(JSON.parse(localStorage.getItem("gorulen")||"[]")),watching=false;
function toast(sinif,baslik,metin){const d=document.createElement("div");d.className="toast "+sinif;const b=document.createElement("b");b.textContent=baslik;d.append(b,metin);d.onclick=()=>d.remove();$("toasts").prepend(d);if(sinif=="bilgi")setTimeout(()=>d.remove(),8000)}
function beep(yon){if(!audio)return;audio.resume();const notes=yon>0?[660,880,1175]:[880,660,440];
 for(let k=0;k<6;k++){const o=audio.createOscillator(),v=audio.createGain(),t=audio.currentTime+k*.18+(k>2?.25:0);o.frequency.value=notes[k%3];v.gain.setValueAtTime(.25,t);v.gain.exponentialRampToValueAtTime(.001,t+.16);o.connect(v).connect(audio.destination);o.start(t);o.stop(t+.17)}}
function alarm(coin,x,zaman){const ad=x.yon>0?"LONG":"SHORT",baslik=ad+" sinyali: "+coin,metin=`${when(zaman)} · ${x.tip}\nGiriş ${f(x.giris)}\nHedef ${f(x.hedef)}\nStop ${f(x.stop)}`;
 toast(ad.toLowerCase(),baslik,metin);beep(x.yon);
 if(window.Notification&&Notification.permission=="granted")new Notification(baslik,{body:metin,tag:coin+zaman+ad})}
function isle(coin,j,now){for(const x of j.islemler){const zaman=j.mumlar[x.i][0]+300000,k=[coin,zaman,x.yon].join("|");
  if(seen.has(k)||now-zaman>TAZE)continue;seen.add(k);alarm(coin,x,zaman)}
 localStorage.setItem("gorulen",JSON.stringify([...seen].slice(-300)))}
let tekrar=false;
async function watch(){if(watching){tekrar=true;return}watching=true;let hata=0;const k=ayar();
 for(const c of COINS){const q=new URLSearchParams({coin:c,side:$("side").value,setup:$("setup").value,trend:$("trend").checked?1:0,tp:$("tp").value,sl:$("sl").value,hours:$("hours").value,onay:$("onay").value,bekle:$("bekle").value});
  try{const j=await(await fetch("/api?"+q)).json();if(j.hata)throw Error(j.hata);ALL[c]={ayar:k,j};liste();isle(c,j,Date.now())}catch(e){hata++}}
 $("watch").textContent=hata?`⚠ ${hata} coin izlenemiyor`:"5 coin izleniyor · son kontrol "+new Date().toLocaleTimeString("tr-TR");watching=false;if(tekrar){tekrar=false;watch()}}
async function ac(){audio=audio||new AudioContext();await audio.resume();let izin=window.Notification?Notification.permission:"yok";
 if(izin=="default")izin=await Notification.requestPermission();$("bell").textContent="🔔 Ses açık";
 toast("bilgi","Bildirimler",izin=="granted"?"Ses ve ekran bildirimi açık.":"Ses açık. Tarayıcı ekran bildirimine izin vermiyor; sayfa içi uyarı gösterilecek.")}
$("bell").onclick=ac;
$("test").onclick=async()=>{await ac();alarm("TEST",{yon:Math.random()<.5?1:-1,tip:"deneme",giris:100,hedef:100.5,stop:98.5},Date.now())};
$("tb").onclick=e=>{const tr=e.target.closest("tr");if(!tr)return;const c=tr.dataset.c,t=+tr.dataset.t,v=ALL[c];if(!v)return;
 $("coin").value=c;D=v.j;key=c;const i=D.mumlar.findIndex(m=>m[0]===t);sel=i;view.end=i+view.n/2;clamp();panel();draw();scrollTo(0,0);if(busy)again=true};
for(const id of ["side","setup","trend","tp","sl","hours","onay","bekle"])$(id).addEventListener("change",()=>{liste();watch()});
setInterval(watch,20000);watch();
// ---- canli akis: Binance herkese acik WebSocket (API anahtari gerekmez) ----
const LIVE={},PAY=8;let ws=null,sonTik=0,kirli=false,kapanisZ=null,wsAcilis=0,wsDeneme=0;
function canliMumlar(c,M){const v=LIVE[c];return v&&v[0]>M.at(-1)[0]?M.concat([v]):M}
function baglan(){const ak=COINS.map(c=>c.toLowerCase()+"@kline_5m").join("/");
 ws=new WebSocket("wss://fstream.binance.com/market/stream?streams="+ak);wsAcilis=Date.now();wsDeneme++;
 ws.onmessage=e=>{const d=JSON.parse(e.data).data,k=d.k;LIVE[d.s]=[k.t,+k.o,+k.h,+k.l,+k.c];sonTik=Date.now();kirli=true;
  if(k.x&&!kapanisZ)kapanisZ=setTimeout(()=>{kapanisZ=null;load();watch()},1500)}; // mum kapandi: sinyalleri hemen yenile
 ws.onclose=()=>setTimeout(baglan,Math.min(30000,3000*wsDeneme));ws.onerror=()=>ws.close();ws.onopen=()=>{}}
function geriSayim(){const s=Math.max(0,Math.ceil((300000-Date.now()%300000)/1000));return Math.floor(s/60)+":"+String(s%60).padStart(2,"0")}
let sonCizim=0;
setInterval(()=>{const son=Math.max(sonTik,wsAcilis);if(ws&&ws.readyState<2&&Date.now()-son>15000){wsAcilis=Date.now();ws.close()}   // 15 sn veri yoksa (baglanirken takilma dahil) yeniden baglan
 if(sonTik&&Date.now()-sonTik<3000)wsDeneme=0;if(!sonTik)return;const taze=Date.now()-sonTik<10000,el=$("canli");el.textContent=taze?"● CANLI · mum kapanışına "+geriSayim():"○ canlı veri gelmiyor, yeniden bağlanılıyor";el.style.color=taze?"#35c98e":"#ff6b6b";
 if(D&&!drag&&(kirli||Date.now()-sonCizim>1000)){kirli=false;sonCizim=Date.now();draw();mini()}},500);
baglan();

</script></html>"""

class Handler(BaseHTTPRequestHandler):
    def send(self, code, kind, body):
        self.send_response(code); self.send_header("Content-Type", kind + "; charset=utf-8")
        self.send_header("Content-Length", str(len(body))); self.end_headers(); self.wfile.write(body)
    def do_GET(self):
        u = urlparse(self.path)
        if u.path == "/": return self.send(200, "text/html", PAGE.encode())
        if u.path == "/bakiye":
            import borsa
            return self.send(200, "application/json", json.dumps(borsa.ozet()).encode())
        if u.path != "/api": return self.send(404, "text/plain", b"yok")
        try:
            q = {k: v[0] for k, v in parse_qs(u.query).items()}
            coin = q.get("coin", "BTCUSDT"); assert coin in COINS, "bilinmeyen coin"
            out = analyse(coin, **SABIT)                    # ayarlar kilitli; adresteki ayar parametreleri yok sayilir
            self.send(200, "application/json", json.dumps(out).encode())
        except Exception as e:
            self.send(500, "application/json", json.dumps({"hata": str(e)}).encode())
    def log_message(self, *a): pass

if __name__ == "__main__":
    print(f"Ac: http://127.0.0.1:{PORT}", flush=True)
    server = ThreadingHTTPServer(("127.0.0.1", PORT), Handler)
    import tunel; tunel.baslat(Handler)             # parolali tunel kapisi (127.0.0.1:8767)
    import tg       # Telegram bildirimi: arayuzdeki varsayilan ayarlarla; kurulum yoksa bos bekler
    threading.Thread(target=tg.izle, args=(lambda: analyse("BTCUSDT", **SABIT)["tum"],), daemon=True).start()
    server.serve_forever()
