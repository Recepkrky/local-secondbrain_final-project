# Hakan dalına Tauri–Python stdin/stdout köprüsü

Recep'in `49b0178` sürümündeki Rust köprüsü ve Tauri iskeleti `hakan` dalına
uyarlandı. Amaç bir React düğmesinin Python'a istek gönderip sonucu almasıdır.

```text
React → Tauri invoke → Rust → Python stdin
React ← Promise sonucu ← Rust ← Python stdout
```

## Dosyalar

- `desktop/src-tauri/src/backend.rs`: Python process'i, pipe'lar, request ID,
  eşzamanlı cevap eşleştirme, timeout, process kapanışı. Recep'ten alındı;
  Python yolu `backend/venv`, giriş modülü `backend.server.desktop` oldu.
- `desktop/src-tauri/src/lib.rs`: Tauri komutu, blocking işin UI thread'inden
  ayrılması, process'in uygulamayla birlikte başlayıp durması.
- `desktop/src/backend.ts`: Hakan veri modellerine uygun typed çağrılar.
- `desktop/src/App.tsx`: **Get backend status** düğmesi; gerçek Python cevabını
  veya hata kodunu ekranda gösterir.
- `backend/server/desktop.py`: ayrı JSON-lines sunucusu. Her satır tek
  mesajdır; iki worker ve en fazla 16 kabul edilmiş istek vardır.
- Rust/Python testleri: cevap sırası, timeout, process kapanışı, parametre
  doğrulama, log/protokol ayrımı ve gerçek indeks araması.

## İstekler

```json
{"id":1,"method":"status","params":{}}
{"id":1,"result":{"files":{},"chunks":0,"browserResources":0,"activities":0}}
```

`status`, `files.list`, `search`, `activity.recent`, `browser.recent`, `shutdown`
desteklenir. Veriler Hakan'ın mevcut SQLite tablolarından gelir. `search`, mevcut
BGE/FAISS `SearchEngine` kodunu çağırır; model sadece ilk aramada yüklenir ve
aramalar aynı instance üzerinde sıraya alınır. İndeks yoksa boş sonuç/uyarı döner.

JSON dışındaki Python ve native loglar stderr'e yönlendirilir. Rust yanıtları ID
ile eşleştirir; sıralı gelmeleri gerekmez. Varsayılan timeout 120 saniyedir;
timeout Python işini iptal etmez, geç gelen cevap kullanılmaz. Uygulama kapanınca
stdin kapanır; Python kabul edilmiş işleri bitirip çıkar. Rust 10 saniye sonra
hâlâ çalışan process'i sonlandırır.

## Çalıştırma

```bash
cd desktop
npm ci
npm run tauri dev
```

Rust ve Tauri'nin platform bağımlılıkları gerekir. `SECOND_BRAIN_PYTHON` farklı
Python interpreter'ı, `SECOND_BRAIN_ROOT` farklı proje kökü seçebilir.

Browser'ın HTTP servisi hâlâ `python -m backend.server.http` ile; dosya izleme hâlâ
`python -m backend.fileTrack.main` ile ayrı başlatılır. Desktop IPC bunları
otomatik başlatmaz. Recep'in macOS activity/media tracker'ları, history tabloları
ve ONNX değişiklikleri bu porta dahil edilmedi. `activity.recent` yalnızca mevcut
Activity kayıtlarını okur; yeni OS gözlemi üretmez.

Paketlenmiş uygulamaya Python/model ekleme stratejisi henüz uygulanmadı; bu
entegrasyon geliştirme ortamını kullanır. Ayrıntılı protokol:
[server README](../backend/server/README.md).

Server kodu `backend/server/` altında toplandı: browser HTTP için `http.py`,
desktop stdin/stdout için `desktop.py`. `python -m backend.server` eski HTTP
başlatma komutunu destekleyen bir alias olarak korunur.

## Doğrulama

47 Python testi ve 3 Rust entegrasyon testi geçti. TypeScript/Vite production
build'i başarılı. Rust testi gerçek Hakan Python process'ine bağlanıp status ve
dosya listesini aldı; Python testi gerçek BGE/FAISS indeksi üzerinde pipe üzerinden
arama yaptı. Timeout sonrası yeni istek, ters sırada cevaplar, EOF kapanışı ve
native logların JSON stdout'u bozmaması da kontrol edildi. GUI düğmesi bu
çalışmada etkileşimli olarak tıklanmadı.
