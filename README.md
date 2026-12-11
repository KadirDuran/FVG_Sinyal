# FVG / OB sinyal ekranı ve Binance vadeli botu

> **Uyarı:** Bu yazılım gerçek parayla emir gönderebilir. Stratejinin kanıtlanmış bir avantajı yoktur; uzun dönem testinde zarar etmiştir.
> Yatırım tavsiyesi değildir, kullanımın sorumluluğu sana aittir.

## Kurulum
1. Python 3.11+ ve `pip install websocket-client`
2. `binance_ayar.ornek.json` dosyasını `binance_ayar.json` adıyla kopyala, `***` yerlerini kendi anahtarlarınla doldur.
   API anahtarında yalnızca vadeli işlem izni aç, **çekim iznini açma**, IP kısıtlaması koy.
3. İsteğe bağlı: `telegram_ayar.ornek.json` -> `telegram_ayar.json` (veya `python tg.py kur`)
4. `python app.py` -> http://127.0.0.1:8765

Örnek dosyada bot kapalıdır (`"aktif": false`, `testnet`). Bağlantıyı `python borsa.py kontrol` ile dene.

## Dosyalar
- `app.py` — sinyal hesabı ve web ekranı
- `borsa.py`, `borsa_akis.py` — Binance emirleri ve hesap akışı
- `tg.py` — Telegram bildirimleri
- `bekci.py` — sunucuyu ve tüneli ayakta tutan bekçi
- `tunel.py` — parolalı tünel kapısı
- `*.ps1` — Windows kurulum betikleri (yollar kendi bilgisayarına göre düzenlenmeli)

Anahtarlar, parolalar, loglar ve işlem kayıtları depoya eklenmez (`.gitignore`).
