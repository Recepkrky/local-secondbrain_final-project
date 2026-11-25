# Projenin mevcut durumu: yapılanlar ve yapılmayanlar

**Tarih:** 28 Ekim 2026  
**İncelenen dal:** `hakan` — `e4bd33d`  
Bu rapor mevcut kaynak kodu, önceki çalışma notları ve geliştirme kararlarına
dayanır. Diğer dallardaki özelliklerin bu dala entegre edildiği varsayılmaz.

## 1. Genel tablo

**Basit anlatım:** Projenin iki ana parçası var. Python tarafı yerel dosyaları
okuyup anlamlarına göre aranabilir hale getiriyor. Chrome eklentisi ise belirli
sitelerde baktığın içerikleri veya yaptığın eylemleri yakalıyor. Bu iki parça
henüz birbirine bağlı değil: tarayıcı verileri şu anda yalnızca konsola yazılıyor.

| Alan | Durum |
| --- | --- |
| Yerel dosya izleme, metin çıkarma ve indeksleme | Uygulandı |
| Dosya/parça bazında anlamsal arama | Uygulandı |
| Yedi site için tarayıcıdan veri yakalama | Uygulandı; konsol aşamasında |
| Ortak item/event şeması ve kalıcı teslim kuyruğu altyapısı | Uygulandı; adapter'lar henüz kuyruğa göndermiyor |
| Eklentiden Python'a gönderim ve backend kayıt işlemleri | Uygulanmadı |
| LLM ile cevap üretme, otomatik klasörleme ve bağlantı önerileri | Uygulanmadı |
| Masaüstü uygulaması ve sohbet arayüzü | Bu dalda uygulanmadı |

## 2. Dosya izleme ve indeksleme

**Basit anlatım:** İzlenen klasöre dosya koyduğunda sistem dosyanın yazılmasının
bitmesini bekliyor, içeriğini okuyor ve arama için hazırlıyor. Dosya değişince
güncelliyor, silinince kayıtlarını kaldırıyor. Tek bir kaydetme işleminin ürettiği
birden fazla dosya olayını birleştiriyor.

**Teknik açıklama:**

- `backend/fileTrack/main.py`, `backend/fileTrack/core/` klasörünü alt klasörleriyle
  Watchdog üzerinden izler. Açılışta mevcut dosyalar ve kurtarma adayları taranır.
  Eski konuşmalarda geçen `dump` yerine mevcut giriş klasörü **`core`**'dur.
- `customHandler.py` içindeki `dispatch()` ilgili olayları tamponlar. Her yeni
  olayda iki saniyelik timer yeniden başlar: bu, ilk olaydan itibaren sabit bir
  pencere değil, son olaydan sonra sessizlik bekleyen **debounce** yaklaşımıdır.
- `flush()` aynı son yol için tekrarları azaltır, taşıma zincirlerini işler ve
  pipeline'ı çağırır. Lock'lar tampon erişimini ve işlem sırasını korur.
  `close()` yeni olay kabulünü kapatır ve bekleyen tamponu işler.
- `pipeline.py` içindeki `is_supported_file()` geçici/desteklenmeyen dosyaları ve
  belirtilmiş hariç klasörleri filtreler. Ayrıca dosyanın boyut/zaman gibi
  özelliklerinin sabit kalması beklenir; bu kontrol debounce'dan ayrıdır.
- SHA-256 içerik hash'i gereksiz yeniden indekslemeyi önler. Dosya önce kısa bir
  SQLite transaction'ıyla kaydedilir, sonra pahalı parse/model işlemleri yapılır.
- İşlem sırasında dosya değişirse veya silinirse eski sonuçlar geçerli sayılmaz;
  uygun durumda yeniden deneme yapılır. Durum ve hata bilgisi kaydedilir.
- Metin ve chunk içerikleri işlem sırasında RAM'dedir; SQLite'a yazılmaz.
  İşlem bittikten sonra kalıcı metin kopyası tutulmaz.

**Taşıma/yeniden adlandırma:** İçeriği ve parser formatı değişmeyen dosyada
`files.path` güncellenir; dosya/chunk ID'leri, vektörler, sanal klasör üyelikleri
ve bağlantılar korunur. Kaçırılmış taşıma olaylarında hash'i aynı olan tek bir
kayıp kaynak bulunursa eşleştirme yapılabilir. Kopyalar ve belirsiz eşleşmeler
otomatik olarak aynı dosya kabul edilmez.

## 3. Parser: dosyalardan metin çıkarma

**Basit anlatım:** Her dosya türünü uygun okuyucuyla açıyoruz. PDF sayfası veya
belge başlığı gibi bilgileri de koruyoruz; böylece aramada metnin nereden
geldiğini gösterebiliyoruz. Görüntü içindeki yazılar OCR ile okunabiliyor.

**Teknik açıklama:** Recep dalındaki yaklaşım mevcut pipeline'a uyarlanarak
`backend/parser/` modülüne entegre edildi; ayrı bir indeksleme sistemi kopyalanmadı.

| Format | İşleme yöntemi |
| --- | --- |
| TXT / Markdown | Hafif metin okuyucu; Markdown başlıklarına göre section oluşturma |
| PDF | PyMuPDF ile sayfa metni; gerektiğinde taranmış sayfaya OCR |
| DOCX | Paragraf, başlık ve tabloları belge sırasıyla okuma |
| PNG / JPG / JPEG / WEBP | Görüntü düzeltme/boyut kontrolü, ardından OCR |

Ortak çıktı `Document` ve sıralı `Section` nesneleridir. Section metni yanında
isteğe bağlı `page` ve `heading` bulunur. OCR, RapidOCR/ONNX ile ihtiyaç halinde
yüklenir; embedding modeli ayrı olarak Sentence Transformers/PyTorch kullanır.
Bozuk, şifreli veya okunamayan belgeler hata olarak raporlanır. OCR doğruluğu ve
başlık çıkarımı her belge için kusursuz kabul edilmez.

## 4. SQLite ve veri modeli

**Basit anlatım:** Veritabanı dosyaların kimliğini, konumunu ve arama parçalarının
nereden geldiğini tutuyor. Sanal klasörler gerçek dosyaları taşımadan gruplama
yapmak için var. Bir dosya birden fazla sanal klasörde bulunabiliyor.

| Tablo | Mevcut sorumluluk |
| --- | --- |
| `files` | `id`, benzersiz `path`, içerik `hash`'i, `index_status`, `last_error` |
| `chunks` | `id`, `file_id`, `chunk_index`, `page`, `heading`, `section_index`, `start_char`, `end_char` |
| `folders` | Sanal klasörün `id` ve `name` bilgisi |
| `folder_files` | Dosyalar ve sanal klasörler arasında çoktan çoğa üyelik |
| `links` | Dosyalar arasında `source_id` → `target_id` bağlantısı |

**Teknik açıklama:** Modeller `backend/database/main.py` içinde SQLAlchemy ORM
ile ortak `Base` üzerinden tanımlanır. Veritabanının yolu proje kökündeki
`my_database.db` dosyasıdır. Chunk tablosunda **metin veya embedding vektörü yoktur**.
Karakter konumları, parser'ın ürettiği section metnini gösterir; dosyanın ham byte
konumları değildir. PDF sayfa numarası 1'den başlar.

`initialize_database()` eksik durum/konum kolonlarını eski veritabanlarına ekler.
Kaynak konumları eksik eski indeks kayıtları yeniden işlenmeye aday yapılır.
Bu işlem genel amaçlı bir migration veya model ayarı değişince tüm indeksleri
yenileme sistemi değildir.

`backend/database/test/main.py`, şemayı görselleştirmek için modellerin elle
tutulan ayrı kopyasını kullanır. Ana veritabanını başlatmadan diyagram üretmek
için hazırlanmıştır; asıl şema değiştiğinde bu kopyayı da güncellemek gerekir.
Klasör/link tablolarının bulunması otomatik düzenlemenin hazır olduğu anlamına gelmez.

## 5. Embedding, FAISS ve arama

**Basit anlatım:** Metin küçük parçalara bölünüyor ve her parça anlamını temsil
eden sayılara dönüştürülüyor. Arama cümlesi de aynı şekilde dönüştürülerek en
yakın parçalar bulunuyor. Sonuçlarda kaynak dosya ve ilgili pasaj gösteriliyor.
Henüz bu pasajlardan yapay zekâ ile cevap yazdırmıyoruz.

**Teknik açıklama:**

- `backend/embedding/main.py`: `BAAI/bge-small-en-v1.5`, tokenizer tabanlı chunking,
  embedding üretimi ve FAISS depolaması. Varsayılan chunk sınırı 384 token,
  örtüşme 64 token; modelin gerçek token bütçesi de kontrol edilir.
- Her parser section'ı ayrı parçalanır; sayfa/section sınırları arasında örtüşme
  yapılmaz. Chunk'ın kaynak konumları SQLite'a taşınır.
- Normalize edilmiş her chunk vektörü `chunks.id` ile chunk indeksine eklenir.
  Vektörlerin ortalaması tekrar normalize edilerek `files.id` ile dosya indeksine
  eklenir. İki FAISS indeksi farklı arama seviyeleri sağlar.
- İki indeks yeni snapshot dizinine yazılır; `current.json` manifesti değiştirilerek
  yayınlanır. Dosya ancak indeksler kaydedildikten ve hash tekrar kontrol
  edildikten sonra `indexed` işaretlenir. Başlangıç kurtarma akışı SQLite ile
  indekslerin durumunu karşılaştırır; tek bir ortak SQLite/FAISS transaction'ı yoktur.
- `backend/embedding/search.py`, chunk veya dosya modunda anlamsal arama yapar.
  BGE query instruction yalnızca sorguya eklenir. Dosya modunda destekleyici
  bir chunk da seçilir.
- Pasaj metni kaynak dosya tekrar parse edilerek konum bilgilerinden alınır.
  Hash ve indeks eşleşmeleri kontrol edilir; değişmiş/silinmiş kaynak atlanır.

Bu bölüm gelecekteki RAG sisteminin **retrieval** kısmıdır. LLM üretimi, prompt
oluşturma ve uçtan uca RAG henüz yoktur. Kaynak dosyalar erişilebilir kalmalıdır;
arama sırasında taranmış belgeler için OCR tekrar çalışabilir. Çok sayıda geçersiz
üst aday varsa istenenden az sonuç dönebilir.

## 6. Chrome eklentisi ve site adapter'ları

**Basit anlatım:** Her site için ayrı bir okuyucu yazdık. Okuyucu ilgili sayfayı
veya eylemi algılıyor, veriyi ortak biçime koyuyor ve o sekmenin konsoluna yazıyor.
Şu anda bu kayıtlar Python'a gitmiyor ve yerel dosya indeksine eklenmiyor.

| Adapter | Yakalanan veri | Tür / sınır |
| --- | --- | --- |
| YouTube | Ana sayfada Watch later/playlist kaydı: video ve kanal adı, video ID, playlist bilgisi | `event`; video izleme sayfası sonraya bırakıldı |
| Gmail | Send tıklamasında konu, düz metin, To/Cc/Bcc; görüntülenen her açık mesajın içeriği ve tarafları | Send `event`, görüntülenen mesaj `item`; ekler alınmıyor |
| Google Docs | Doküman başlığı ve kaydedilmiş metnin authenticated export'u | `item`; kaydedilmemiş editör içeriğinin anlık kopyası değil |
| Medium | Erişime açık yazının başlığı/metni | `item`; üyelik duvarında kesilen yazı atlanır |
| arXiv | `/abs/` sayfasındaki makale başlığı ve abstract | `item`; tam PDF içeriği değil |
| Trello | Board adı, listeler, kart başlık/açıklama/etiket/bitiş tarihi/üyeleri | Board JSON export'undan tek `item` |
| GitHub | Repository ana sayfasında gösterilen render edilmiş README | Repository kimliğiyle `item`; tüm repo dosyaları alınmaz |

Gmail Send kaydı **tıklamayı** ifade eder; sunucunun e-postayı başarıyla gönderdiği
teyidi değildir. Adapter'lar site yapısına bağlıdır; geçmişte çalışmış olmaları
bugünün canlı sitelerinde selector'ların değişmediğini garanti etmez.

**Teknik altyapı:**

- `manifest.json`: Manifest V3 izinleri ve modül service worker.
- `shared/`: adapter kayıtları, ayarlar, loglama, ortak veri oluşturma/doğrulama API'si.
- `adapters/<site>/selectors.js`: siteye özel selector'lar;
  `content.js`: çıkarım; `TESTING.md`: manuel deneme adımları.
- `background/service-worker.js`: adapter mesajı/gönderen kontrolü ve kuyruk kabulü.
- `background/queue.js`: `chrome.storage.local` üzerinde kalıcı FIFO, aynı event ID'sini
  tekrar eklememe, kapasite kontrolü ve teslim/yeniden deneme API'leri.
- `options/`: adapter açma/kapama, izinler, debug, ileride kullanılacak backend URL'si
  ve kuyruk durumu. Adapter'lar varsayılan açık.
- `background/transport.js`: **boş**. HTTP teslimi ve retry zamanlayıcısı bağlanmadı.

Kuyruk sınırı **10.000 kayıt veya yaklaşık 8 MiB**; önce dolan sınır geçerlidir.
Dolunca eskiler korunur, yeni kayıt reddedilir. Retry API'sinde süre 30 saniyeden
15 dakikaya kadar artar. Bu altyapının hazır olması adapter'ların bugün kuyruk
doldurduğu anlamına gelmez: mevcut adapter'lar ortak kaydı konsola yazdırır.

## 7. Ortak item/event mantığı

**Basit anlatım:** Bir yazıyı iki kez görüntülemek iki farklı yazı oluşturmasın
istiyoruz. Ama aynı videoyu iki ayrı zamanda kaydetmek iki ayrı eylem olabilir.
Bu nedenle nesnenin kimliği ile yakalama/eylem kaydının kimliğini ayırdık.

```js
{
  schemaVersion: 1,
  id: "her-yakalama-icin-yeni-UUID-v4",
  itemId: "kaynak-kimliginin-64-karakterlik-SHA256-ozeti",
  mainType: "item", // veya "event"
  adapter: "medium",
  type: "article_viewed",
  occurredAt: "2026-10-28T09:00:00.000Z",
  url: "https://medium.com/...",
  title: "Sayfa başlığı",
  data: { /* siteye özgü payload */ }
}
```

Bu blok biçimi göstermek içindir; örnek kimlik metinleri doğrulamadan geçecek
gerçek UUID/hash değerleri değildir.

**Teknik açıklama:** `itemId = SHA256(adapter + ":" + sourceId)`.
Bu bir **kaynak kimliği hash'i**dir; içerik değişince kimlik değişmez. Farklı
yazılar/board'lar/dokümanlar farklı ID alır. Her capture ise yeni UUID `id` alır.
Kaynağı henüz belli olmayan event'te `itemId` null olabilir; item'da zorunludur.
Aynı kaydın teslimini tekrar denerken `id` korunmalıdır.

Planlanan backend davranışı, item'ı aynı `itemId` üzerinden güncellemek ve ayrı
event'leri ayrı saklamaktır. **Bu replace/add davranışı henüz Python'da yazılmadı.**
Mevcut SQLite dosya tabloları tarayıcı item/event deposu olarak kullanılmıyor.

## 8. Git, kurulum ve doğrulama

**Basit anlatım:** Kod depoda tutuluyor; bilgisayara özel büyük model, veritabanı,
indeks ve kullanıcı dosyaları tutulmuyor. Önceki büyük push sorunu da temizlendi.

**Teknik açıklama:** `.gitignore` sanal ortamları, modelleri, SQLite/FAISS dosyalarını,
cache'leri, yerel secret dosyalarını ve izlenen kullanıcı klasörlerini dışlar.
Önceden commit edilmiş model yüzünden push hâlâ büyük kaldığı için o sıradaki
dört gönderilmemiş commit'in geçmişi de temizlendi. Yerel dosyalar korundu;
oluşturulan yedek dal daha sonra isteğinle silindi. Bu, `.gitignore` eklemekten
ayrı bir geçmiş temizleme işlemiydi.

Kurulum, model indirme ve eklentiyi Chrome'a yükleme adımları
[kök README](../README.md) içindedir. Temel komutlar:

```bash
# Kurulum/model indirme tamamlandıktan sonra, proje kökünde:
source backend/venv/bin/activate
python -m backend.fileTrack.main

# Ayrı terminalde aynı ortamla:
python -m backend.embedding.search "Docker dependencies" -k 5
python -m backend.embedding.search "Docker dependencies" --mode files

# Testler:
python -m unittest discover -s backend/tests -v
npm test --prefix browser_extension
```

Önceki doğrulama kayıtlarında **31 backend testi** ve **67 extension testi**
başarılıydı; ayrıca gerçek OCR ve ayrı process'te arama CLI kontrolü yapılmıştı.
Bu rapor hazırlanırken testler veya canlı site denemeleri yeniden çalıştırılmadı.
Extension otomatik testleri gerçek Chrome yerine taklit Chrome API/DOM ortamları
kullanır; manuel adımlar ilgili adapter'ın `TESTING.md` dosyasındadır.

## 9. Henüz yapmadıklarımız

| İş | Basit açıklama | Teknik eksik |
| --- | --- | --- |
| Tarayıcı → backend aktarımı | Konsol verisini uygulamaya göndermek | Transport, HTTP endpoint, onay ve retry zamanlaması |
| Kalıcı browser item/event kayıtları | Nesneleri güncellemek, eylemleri biriktirmek | Python şeması/işleme, `itemId` upsert ve event `id` idempotency |
| Browser içeriğini aramaya katma | Yazı/e-postayı dosyalarla birlikte bulmak | Browser kaynağı → parser/chunk/embedding entegrasyonu |
| Otomatik sanal klasör ve link üretimi | İlgili dosyaları gruplamak/bağlamak | İndeksleme planının 11. adımı ve LLM öneri doğrulama/kaydetme |
| Tam RAG ve yerel LLM | Bulunan kaynaklardan cevap yazdırmak | Context builder, LLM/Ollama bağlantısı ve cevap akışı |
| Bilgi grafı ve hibrit sorgu | Varlık/ilişki/aktiviteyle birlikte aramak | Entity extraction, graph, query router; `links` tablosu tek başına bu sistem değil |
| İşletim sistemi aktivitesi | Aktif pencere ve çalışma sürelerini izlemek | `backend/activity/desktop/main.py` boş; Focus Span ve aktivite kaydı yok |
| Masaüstü/UI entegrasyonu | Terminal yerine uygulama kullanmak | Bu dalda Tauri/React arayüzü ve FastAPI uygulaması yok |
| YouTube video sayfası | Video açıkken de kaydetme izlemek | Ana sayfa dışındaki ikinci aşama ertelendi |
| Çoklu izleme kökü | Birden fazla kullanıcı klasörü seçmek | Mevcut tek `core` kökü dışında roots kayıt/ayar sistemi yok |
| Ayar sürümleme / rebuild | Model veya chunk ayarı değişince güvenli yenilemek | Genel sürümleme/rebuild komutu yok; mevcut metadata geçişi sınırlı |
| Retrieval kalite ölçümü | Aramanın ne kadar iyi olduğunu sayıyla ölçmek | Recall@K, benchmark ve düzenli performans değerlendirme paketi yok |

Son üç altyapı maddesi önceki seçimlerde kapsam dışında bırakılmıştı; mevcut
çalışmanın tamamlanmış özellikleri olarak değerlendirilmemelidir. `main_plan.md`
başlangıç yol haritasıdır; orada yazan her şey uygulanmış değildir.
`backend/script.py` ayrı embedding demosudur, ana watcher/arama giriş noktası değildir.

## 10. Belgeleri hangi sırayla okumalıyım?

Numaralar belgenin **oluşturulma sırasını** gösterir; her düzenlemede değişmez.
En yüksek numara en yeni eklenen rapordur. İlk iki raporun geliştirme dönemi
aynıdır; karşılaştırma ve item/event belgesi aynı toplu commit'te yer aldığı için
sıra yalnızca commit saatinden değil içerik ve geliştirme sırasından da belirlenmiştir.

| Sıra | Belge | Ne için okunur? |
| --- | --- | --- |
| 01 | [INDEXING_CHANGES](01_INDEXING_CHANGES.md) | İlk dosya indeksleme akışının ayrıntıları |
| 02 | [RECEP_HAKAN_KARSILASTIRMA](02_RECEP_HAKAN_KARSILASTIRMA.md) | Entegrasyon öncesi iki dalın tarihsel karşılaştırması |
| 03 | [ITEM_EVENT_SCHEMA](03_ITEM_EVENT_SCHEMA.md) | Browser kayıtlarının ortak şeması ve kimlik kuralları |
| 04 | [PARSER_RETRIEVAL_MOVES](04_PARSER_RETRIEVAL_MOVES.md) | Parser, kaynak metadata'sı, arama ve taşıma entegrasyonu |
| 05 | Bu rapor | Güncel bütüncül durum ve eksikler |

Eski belgeler yazıldıkları dönemi anlatır. Örneğin 04 numaralı rapordaki
“Git geçmişi yeniden yazılmaz” ifadesi ilk entegrasyon aşamasına aittir;
sonraki push düzeltmesinde gönderilmemiş geçmiş ayrıca temizlendi. Güncel kapsam
için bu raporu, çalıştırma adımları için kök README'yi esas alabilirsin.
