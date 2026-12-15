# Browser HTTP, yeni veri modeli ve yerel AI

Tarih: **2 Kasım 2026**. Bu çalışma HTTP capture teslimi, istenen storage modelleri
ve tekrar kullanılabilen CPU LLM modülüyle sınırlıdır. `06_SEGMENTS_AND_CONTEXTS.md`
yalnızca context/segment anlamları için okunmuştur; oradaki karar pipeline'ı uygulanmaz.

## Browser → Python

Yedi adapter ortak kaydı konsola yazdıktan sonra `SecondBrainEvents.sendEvent()`
çağırır. Service worker göndereni/şemayı doğrular ve kaydı kalıcı kuyruğa ekler.
`transport.js` aynı kaydı değiştirmeden ayarlardaki endpoint'e JSON POST eder.
Backend `{ok: true, id: ...}` ile aynı capture ID'sini onaylamadan kayıt silinmez.

`python -m backend.server.http`, varsayılan `127.0.0.1:8000` üzerinde FastAPI/Uvicorn
başlatır. Port `SECOND_BRAIN_PORT` ile değiştirilebilir. Eklenti seçeneklerinde
`http://127.0.0.1:8000/events` kaydedilir. Endpoint boşsa kayıtlar kuyrukta bekler.
Yeni kayıt, worker başlangıcı veya ayar değişikliği teslimi tetikler. Bir dakikalık
Chrome alarmı offline retry'ları tekrar kontrol eder. Kuyruğun mevcut 30 saniye–15
dakika backoff'u korunur; dolduğunda eski kayıtlar tutulur ve yeniler reddedilir.
Teslim onayı SQLite commit'inden sonra verilir.

Server adapter-domain uyumunu ve ortak şemayı doğrular. İstekler JSON ve
`X-Second-Brain: browser-extension` başlığı kullanır. Normal site origin'leri
reddedilir; servis loopback üzerinde dinler. Bu başlık kimlik doğrulama token'ı
değildir; servis yerel tek kullanıcı prototipidir. Browser payload'ları metadata-only
dosya chunk'larından farklıdır: asıl `data` JSON'u SQLite'a kaydedilir.

## BrowserResource ve teslim tekrarları

- `mainType=item`: `item:<itemId>` anahtarıyla mevcut kaynak güncellenir.
- `mainType=event`: `event:<id>` anahtarıyla ayrı olay eklenir. Aynı video/itemId
  için farklı event ID'leri ayrı satırlardır.
- `BrowserReceipt`, işlenmiş capture ID'sini, payload hash'ini ve resource ID'sini
  saklayan küçük yardımcı tablodur. Item güncellense bile önceki teslim ID'si
  unutulmaz. Aynı ID/içerik tekrarında mevcut onay döner; aynı ID/farklı içerik 409 olur.
- Yeni bir ID ile gelen eski item snapshot'ı daha yeni `occurredAt` değerini geri
  almaz. Zamanlar eşitse son alınan snapshot kullanılır. Sıralama istemci zamanına
  dayanır; farklı cihaz saatlerini uzlaştıran bir protokol eklenmedi.
- SQLite `BEGIN IMMEDIATE`, eşzamanlı item güncellemelerini/teslim tekrarlarını
  kısa transaction içinde sıraya koyar. Bu kayıtlar için LLM çağrısı yapılmaz.

## Diğer tablolar

| Model / tablo | Görev |
| --- | --- |
| `Project` / `projects` | Gerçek proje dizininin adı ve benzersiz tam kök yolu |
| `VirtualFolder` / `virtualfolders` | Dosyaları fiziksel olarak taşımadan gruplama |
| `VirtualFolderFile` / `virtualfolderfiles` | Sanal klasör–dosya çoktan çoğa üyelik |
| `Context` / `contexts` | Uzun süreli iş: ad, açıklama, durum, çalışma özeti; isteğe bağlı proje ilişkisi |
| `Segment` / `segments` | Bir context içindeki tek çalışma bölümü: başlangıç/bitiş, özet, kararlar, kaynaklar, yarım işler |
| `Activity` / `activities` | AT-SPI gözlemi: zaman, tür, uygulama, rol, ad, `data`; nullable segment/dosya/browser kaynağı ilişkisi |

Bir context'in birden fazla segment'i; bir segment'in birden fazla activity'si
olabilir. Henüz atanamayan activity'nin `segment_id` alanı boş bırakılabilir.
Context aynı fiziksel projeyle ilişkili olabilir, ama her context bir yazılım
projesi değildir; `project_id` zorunlu değildir. Kaynak ilişkileri/segment içeriği
için alanlar bulunması bunları otomatik dolduran kodun yazıldığı anlamına gelmez.

Eski `folders` ve `folder_files` SQLite tabloları ALTER TABLE ile yeniden
adlandırılır; üyelikler ve ID'ler korunur. `files.project_id` eksikse eklenir.
Eski ve yeni tablo adlarının ikisi de varsa belirsiz migration durdurulur.
Bağımsız `database/test/main.py` diyagram modelleri de güncellenmiştir.

`backend/database/projects.py` içindeki `register_project()` fiziksel kökü kaydeder
ve mevcut dosyaları eşleştirir. Yeni indeksleme veya taşıma, kayıtlı köklerden
en yakın üst dizini seçer. Proje dışına taşınan dosyanın `project_id` alanı boşalır.
Bu işlem yeni watcher kökü açmaz; mevcut desteklenen format listesi değişmez.

## AI

`backend/AI/llm.py` içindeki `generate_response(messages, ...)`, ilk çağrıda
`llama-cpp-python` ile modeli yükler; aynı process içinde tekrar kullanır.
CPU için `n_gpu_layers=0`, başlangıçta `n_ctx=4096`, `n_threads=4` kullanılır.
Inference lock aynı instance'ın eşzamanlı kullanımını önler.

```python
from backend.AI import generate_response

answer = generate_response([
    {"role": "user", "content": "Explain cosine similarity."}
], max_tokens=256)
```

Varsayılan GGUF yolu:
`backend/models/qwen3.5-2b/Qwen3.5-2B-Q5_K_M.gguf`.
İlk çağrıdan önce `SECOND_BRAIN_MODEL_PATH`, `SECOND_BRAIN_N_CTX` veya
`SECOND_BRAIN_N_THREADS` ayarlanabilir. Dosya yoksa hata verilir; her çağrıda
indirme yapılmaz. Modelin embedded chat template'i kullanılır. 4096 token bütçesi
prompt, template ve yanıtın tamamını kapsar.

Qwen ve `convaiinnovations/laya`, HF CLI ile ignored `backend/models/` altına
indirilir. Laya'nın varsayılan checkpoint'i, tokenizer ve config dosyaları alınır;
alternatif multilingual/typed-decisions checkpoint'leri gerekmez.
Laya için inference/router kodu yazılmaz ve indirilen repository'nin
Python dosyaları çalıştırılmaz. RAG denemesi geçici `/tmp` kaynaklarıyla yapılır;
kalıcı RAG pipeline'ı veya workspace'e RAG script'i eklenmez.

## Kapsam dışında kalanlar

AT-SPI snapshot sınıflandırma, otomatik Activity kaydı, retention, batch, context
seçimi, segment açıp kapama, Laya routing, LLM fallback/özet, NetworkX bağlantıları
ve browser metinlerinin FAISS'e indekslenmesi bu çalışmada uygulanmamıştır.
Yeni tablolar bunlar için storage zeminini sağlar.

## Doğrulama

41 backend testi ve 71 extension testi geçti. Geçici SQLite üzerinde eşzamanlı
POST tekrarları, item güncelleme/eski snapshot, event ekleme, şema doğrulama,
eski sanal klasör migration'ı, eşzamanlı server/watcher başlangıcı, fiziksel proje eşleştirmesi ve mevcut indeksleme
akışı test edildi. Gerçek Node fetch → Python HTTP → SQLite → onay → kuyruktan
silme akışı ayrı geçici sunucuyla doğrulandı. Bağımsız diyagram şeması production
tabloları/kolonlarıyla karşılaştırıldı.

Mevcut venv'in user-wide paketlerden gelen uyumsuz `torchvision` yüklemesini
görmesi BGE import'unu bozuyordu. Bu ortamda user-site erişimi `.pth` ayarıyla
kapatıldı; distro paketlerine erişim korundu. BGE ve `pyatspi` aynı interpreter'da
birlikte import edilebiliyor. Bu ortam düzeltmesi Git'e eklenmez.

Qwen GGUF (1.435.238.656 byte) ve varsayılan Laya checkpoint'i
(842.609.210 byte) indirildi ve HF dosya hash'lerine karşı SHA-256 doğrulandı.
Transferler kesilince ilerleme kaybolmasın diye `/tmp` altında HF CLI'nin HTTP
indirmesine resumable partial desteği veren geçici bir yardımcı kullanıldı;
bu indirme aracı proje koduna eklenmedi. Laya'nın alternatif checkpoint'leri ve
yarım kalmış eski transfer dosyaları temizlendi.

Gerçek RAG smoke test'i yalnızca `/tmp` altında oluşturulan üç belge, geçici
SQLite ve FAISS indeksleriyle yapıldı. BGE, Orion release belgesini `0.9093`
skoruyla buldu. Qwen, kaynakta verilen Friday 18:30 UTC, Mira ve ORION-7319
bilgilerini doğru biçimde `[1]` kaynak referansıyla döndürdü. İlk LLM çağrısı,
model yükleme dahil yaklaşık 3,93 saniye sürdü; ikinci çağrı aynı model instance'ını
kullandı. Bu tek soruluk işlev testi bir kalite benchmark'ı değildir. Workspace'e
RAG script'i veya kalıcı RAG akışı eklenmedi.

Kaynaklar: [llama-cpp-python](https://llama-cpp-python.readthedocs.io/en/latest/),
[Qwen GGUF](https://huggingface.co/unsloth/Qwen3.5-2B-GGUF),
[Laya](https://huggingface.co/convaiinnovations/laya),
[HF CLI](https://huggingface.co/docs/huggingface_hub/guides/cli).
