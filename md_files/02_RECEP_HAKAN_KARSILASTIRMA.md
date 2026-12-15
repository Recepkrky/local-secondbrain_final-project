# Recep ve Hakan dallarının kod karşılaştırması

İnceleme tarihi: **12 Ekim 2026**. Rapor `hakan` dalının proje kökünde oluşturuldu.
`recep` kaynakları `git show` ile okundu; dal değiştirilmedi ve uygulama koduna müdahale edilmedi.

| Karşılaştırılan sürüm | Commit |
| --- | --- |
| `hakan` | `aedd549a653f040f03d9deaa1e5a9a2cc9b8bd16` |
| `recep` | `89005d53c3354f58fe48f69c3585c78339052fb5` |
| Ortak ata | `002a652fe188a212571ff28e55a807015f556211` |

Ortak atadan sonra `hakan` tarafında 3, `recep` tarafında 7 ayrı commit var.
Yerel `recep` ile `origin/recep` bu incelemede aynı commit'i gösteriyordu.
`hakan`, yerel son commit üzerinden karşılaştırıldı; `origin/hakan` daha eskiydi.
Uzak sunucudan yeni commit çekilmedi.

## 1. Temel fark

**Hakan, dosya değiştikçe çalışan canlı bir indeksleme akışı kuruyor. Recep,
klasörleri komutla tarayan, belge okuma ve anlamsal arama özellikleri daha geniş
bir prototip kuruyor.** Aynı dosyaların farklı düzenlenmiş hâlleri değiller;
saklama politikaları ve çalışma biçimleri de farklı.

| Konu | `hakan` | `recep` |
| --- | --- | --- |
| Tetikleme | Watchdog ile sürekli izleme | CLI komutu çalıştığında klasör tarama |
| İzlenen yer | `backend/fileTrack/dump` ve alt klasörler | SQLite'a eklenen birden fazla fiziksel klasör |
| Debounce | Her olaydan sonra yeniden başlayan 2 saniye | Yok |
| Dosyanın yazılmasını bekleme | Ayrı metadata kararlılık kontrolü | Yok |
| Formatlar | `.txt`, `.pdf` | Ayrıca `.md`, `.docx`, `.png`, `.jpg`, `.jpeg`, `.webp` |
| PDF okuma | `pypdf`, bütün sayfalar tek metne birleşir | PyMuPDF, sayfa bilgisi korunur; gerektiğinde OCR |
| Embedding modeli | `BAAI/bge-small-en-v1.5` | `sentence-transformers/all-MiniLM-L6-v2` |
| Model çalıştırma | Sentence Transformers / PyTorch | ONNX Runtime ve `tokenizers` |
| Vektör boyutu | 384 | 384 |
| Parçalama | Token konumlarıyla 384 token, 64 token örtüşme | Cümle sınırlarıyla 200 token, 1 cümle örtüşme |
| Veritabanı erişimi | SQLAlchemy ORM | Python `sqlite3`, doğrudan SQL |
| Parça metni | Kalıcı olarak saklanmaz | SQLite `chunks.text` içinde saklanır |
| Parça vektörü | FAISS'te | Hem SQLite BLOB hem FAISS'te |
| FAISS indeksleri | Parça ve dosya için iki indeks | Yalnızca parça indeksi |
| Taşınan dosya | Eski yol temizlenir, yeni yol işlenir | Aynı hash ve kaybolmuş eski yol bulunursa ID/vektörler korunur |
| Arama | Canlı pipeline için ayrı arama CLI'ı yok; `script.py` küçük bir demo | Kalıcı indekste sorgu CLI'ı ve etkileşimli arama var |
| Ayarlar değişince | Manifest uyumsuzluğunda hata; otomatik tam dönüşüm yok | Model/parçalama/parser ayarları değişince tam yeniden indeksleme |
| LLM klasör/link önerileri | Henüz yok; ilgili ORM tabloları var | Henüz yok; sanal klasör/link tabloları da yok |

**Senin “parça metnini saklama” ve “dosya + parça için iki indeks” kararların,
Recep'in mevcut tasarımıyla doğrudan uyuşmuyor.**

## 2. Recep'in dosya yapısı ve karşılıkları

Recep kodunda sorumluluklar ayrı paketlere taşınmış:

```text
backend/
    parsers/       → Dosya türünü okuma; OCR; ortak Document/Section çıktısı
    chunking/      → Cümleleri token sınırına göre gruplama
    embedding/     → ONNX modeli ve embedding kontrol komutu
    database/      → SQLite kayıtları ve FAISS yardımcıları
    indexing/      → Artımlı klasör tarama ve CLI
    search/        → Sorgu ve sonuç gösterme
    evaluation/    → Örnek sorgularla kalite ölçümü
    utils/         → Dosya konumu gösterme ve RAM ölçümü
    tests/         → Parser, chunking ve indeksleme testleri
    sample_data/   → Metin, PDF, Word ve OCR örnekleri
```

| Recep dosyası | Yaptığı iş | Hakan'daki karşılığı |
| --- | --- | --- |
| `parsers/base.py`, `parsers/__init__.py`, tür parser'ları | Ortak belge modeli ve dosya okuma | `fileTrack/pipeline.py` içindeki `extract_text()` |
| `chunking/chunker.py` | Cümle tabanlı parçalama | `embedding/main.py` içindeki `chunk_text()` |
| `embedding/model.py` | Model yükleme, token sayımı, embedding | `embedding/main.py` içindeki model/embedding kodu |
| `database/store.py` | SQL şeması ve kayıt işlemleri | `database/main.py` ve pipeline transaction'ları |
| `database/faiss_index.py` | Tek FAISS indeksini yükleme/kaydetme/arama | `embedding/main.py` içindeki `EmbeddingStore` |
| `indexing/indexer.py` | Tarama, artımlı güncelleme, kurtarma, sorgu | `fileTrack/pipeline.py`; tetikleme biçimi farklı |
| `indexing/main.py` | İndeksleme ve durum CLI'ı | `fileTrack/main.py`; sürekli izleme yapmaz |
| `search/main.py` | Kalıcı indekste anlamsal arama | Pipeline'da doğrudan karşılığı yok |
| `evaluation/main.py` | Örnek sorgularda sıralama ölçümü | Doğrudan karşılığı yok |

`recep:backend/embedding/main.py` gerçek model sınıfı değildir; modelin çalışmasını,
normalizasyonu, anlamsal benzerliği ve süre/RAM değerlerini kontrol eden komuttur.
Modelin asıl kodu `embedding/model.py` içindedir. Hakan'da `embedding/main.py`
hem chunking hem model hem FAISS sorumluluğunu taşır.

Bu rapordaki `recep:...` yolları Git kaynağını belirtir; o dosyalar mevcut Hakan
çalışma klasöründe bulunmayabilir. Örneğin dal değiştirmeden okumak için:

```bash
git show recep:backend/indexing/indexer.py
```

## 3. Recep'te indeksleme baştan sona nasıl çalışıyor?

Kaynak: `recep:backend/indexing/indexer.py` ve `indexing/main.py`.

```text
Indexer(index_dir)
    → SQLite Store açılır
    → FAISS yüklenir; gerekirse SQLite vektörlerinden oluşturulur

sync(folders)
    → Verilen fiziksel klasörler roots tablosuna eklenir
    → Model/parçalama/parser ayarları karşılaştırılır
    → Her erişilebilir klasör taranır
    → Dosya: değişmemiş / yeni / değişmiş / taşınmış olarak ayrılır
    → Gerekliyse parser → chunking → embedding çalışır
    → Dosya + parçalar + vektörler tek SQLite transaction'ında kaydedilir
    → FAISS'teki eski parça ID'leri kaldırılır, yenileri eklenir
    → Kaybolan dosyalar temizlenir
    → sync sonunda vectors.faiss kaydedilir ve OCR modeli bırakılır
```

`SyncReport`; yeni/değişen/taşınan/silinen dosya sayılarını, atlanan dosyaları,
uyarıları, eklenen/kaldırılan parça sayılarını ve işlem sürelerini toplar.

Hakan'da bunun karşılığı `customHandler → FilePipeline.process()` akışıdır.
İlk dosya kaydı embedding'den önce commit edilir, işlem sırasında hash yeniden
kontrol edilir ve iki FAISS indeksi kaydedildikten sonra `indexed` durumu yazılır.

### 3.1. Değişmeyen dosyayı ucuz biçimde atlama

Recep önce boyut ve değiştirilme zamanına bakar:

```python
if record and (record.size, record.mtime_ns) == (stat.st_size, stat.st_mtime_ns):
    report.unchanged += 1
    continue
```

İkisi aynıysa hash bile hesaplanmaz. Metadata değişmişse SHA-256 hesaplanır;
hash eskiyle aynıysa yalnızca metadata güncellenir, embedding yapılmaz.

Hakan her işleme girişinde kararlılık bekleyip hash hesaplar; SQLite durumunun ve
manifest hash'inin eşleşmesiyle embedding'i atlar. Recep'in yaklaşımı değişmeyen
çok sayıda dosyanın tekrar taranmasını ucuzlatır. Buna karşılık içerik aynı boyut
ve aynı `mtime_ns` ile değiştirildiyse hızlı kontrol bunu fark etmeyebilir.

### 3.2. Taşınmış dosyayı yeniden embedding yapmadan bulma

Kaynak: `Indexer._moved_from()`.

```python
def _moved_from(self, digest: str) -> FileRecord | None:
    return next((r for r in self.store.files_with_hash(digest)
                 if not Path(r.path).exists()), None)
```

Yeni yoldaki hash, kayıtlı ama eski yolu artık bulunmayan bir dosyayla eşleşirse
`update_location()` yalnızca yolu ve metadata'yı değiştirir. Dosya ID'si,
parça ID'leri ve vektörler korunur. Eski dosya hâlâ duruyorsa bu bir taşıma olarak
kabul edilmez; yeni kopya ayrı dosya olarak işlenir.

Hakan taşımayı Watchdog olayıyla yakalar, eski yoldaki kayıtları temizleyip yeni
hedefi indeksler. Mevcut kodda hash üzerinden eski ID'yi taşıma optimizasyonu yoktur.

### 3.3. Silinen veya erişilemeyen klasör

Taramadan önceki kayıtlı yollar ile diskteki desteklenen yollar karşılaştırılır.
Artık bulunmayan dosyaların SQLite satırları ve FAISS vektörleri kaldırılır.

Kayıtlı kök klasör tamamen bulunamıyorsa Recep o klasörü atlar ve dosyalarını
korur. Harici disk çıkarıldığında indeksin topluca silinmesini önleyen bir davranış.
Hakan'ın sabit `dump` klasörü için buna eşdeğer bir kök-klasör politikası yoktur.

## 4. Parser'lar ve OCR

Kaynaklar: `recep:backend/parsers/base.py`, `parsers/__init__.py` ve tür parser'ları.

Bütün parser'lar aynı modele döner:

```python
@dataclass
class Section:
    text: str
    page: int | None = None
    heading: str | None = None

@dataclass
class Document:
    path: Path
    file_type: str
    sections: list[Section]
    title: str | None = None
    warnings: list[str] = field(default_factory=list)
```

`Document` belgenin tamamını, `Section` ise bir PDF sayfasını veya başlık altındaki
metni temsil eder. İndeksleyici her section'ı ayrı parçalar; sayfa/başlık bilgisi
parçayla birlikte korunur.

| Tür | Recep'in davranışı |
| --- | --- |
| TXT | UTF-8; BOM varsa UTF-16/32; diğer durumlarda Windows-1252. NUL içeren ikili veriyi reddeder. |
| Markdown | Başlıklara göre section üretir; kod bloklarındaki `#` satırlarını başlık saymaz. |
| DOCX | Başlık, paragraf ve tabloları belge sırasıyla okur; eski `.doc` desteklenmez. |
| PDF | PyMuPDF ile sayfa metni ve numarası korunur; kısa metin + görsel olan sayfada OCR çalışır. |
| Görsel | Pillow ile EXIF dönüşü düzeltilir, büyük görsel küçültülür, OCR metni çıkarılır. |

Hakan'ın `extract_text()` fonksiyonu TXT ve PDF'den tek bir string üretir.
Sayfa/başlık konumu tutulmaz. Bu nedenle Recep sonuçlarda `guide.pdf p.3` veya
`notes.md › Setup` gösterebilirken Hakan'ın chunk metadata'sı bu konumu içermez.

### PDF'de OCR kararı

Kaynak: `recep:backend/parsers/pdf_parser.py`.

```python
text = page.get_text(sort=True).strip()
if len(text) < MIN_CHARS_PER_PAGE and page.get_images():
    text = _ocr_page(page)
if len(text) < MIN_CHARS_PER_PAGE:
    empty_pages.append(page.number + 1)
else:
    sections.append(Section(text, page=page.number + 1))
```

Eşik `20` karakterdir. Metin katmanı yetersiz ve görsel içeren sayfa `200 DPI`
olarak çizilip OCR'a verilir. OCR sonrasında da kısa kalan sayfa section olmaz,
uyarıya eklenir. Dolayısıyla çok kısa ama geçerli PDF sayfaları da atlanabilir.

`ocr.py`, RapidOCR'u ilk ihtiyaçta yükler. Güven eşiği `0.5`, algılayıcı üst boyut
sınırı `960` pikseldir. `sync()` sonunda `ocr.release()` model referansını bırakır;
arama işlemi OCR yüklemez. Metinsiz fotoğrafa açıklama üretme modeli yoktur.

Gizli dosyalar/klasörler taranmaz; `100 MiB` üzerindeki dosyalar `skipped` olur.
Hakan'da daha ayrıntılı geçici dosya adı filtresi ve ek `excluded_folders` vardır;
Recep'in taramasında `node_modules` gibi gizli olmayan klasörler için aynı dışlama
listesi veya geçici ad politikası bulunmaz.

## 5. Embedding: MiniLM/ONNX ile BGE arasındaki fark

Kaynak: `recep:backend/embedding/model.py` ve Hakan `backend/embedding/main.py`.

Recep modeli sabit bir Hugging Face revision'ından yükler:

```python
MODEL_NAME = "sentence-transformers/all-MiniLM-L6-v2"
MODEL_REVISION = "1110a243fdf4706b3f48f1d95db1a4f5529b4d41"
MODEL_FILE = "onnx/model.onnx"
DIM = 384
MAX_TOKENS = 256
```

`hf_hub_download(..., local_files_only=True)` kullanıldığı için kod kendiliğinden
model indirmez. Önceden indirilmiş cache dosyaları gerekir. ONNX oturumu
`CPUExecutionProvider` ile açılır; tokenizer'ın truncation sınırı `256` olur.
Token sayacı için ikinci tokenizer truncation ve padding olmadan kullanılır.

`embed()` benzer uzunluktaki metinleri aynı gruba alır, ONNX'e token ID'leri ve
attention mask verir. Çıktıdaki gerçek tokenlar ortalanıp normalize edilir:

```python
hidden = model.session.run(None, feeds)[0]
weights = mask[..., None].astype(np.float32)
pooled = (hidden * weights).sum(axis=1) / np.clip(weights.sum(axis=1), 1e-9, None)
pooled /= np.clip(np.linalg.norm(pooled, axis=1, keepdims=True), 1e-12, None)
vectors[batch] = pooled
```

Bu ortalama, **bir parça içindeki tokenların** ortalamasıdır. Hakan'ın dosya
vektörü üretirken aldığı **bir dosyanın parça vektörleri ortalamasıyla** aynı şey
değildir. Hakan'daki yerel BGE pooling ayarı `cls`'dir; bunu Sentence Transformers
uygular. Ardından Hakan ayrıca bütün chunk vektörlerinden dosya vektörü üretir.

İki model de 384 boyutlu olsa da vektör uzayları farklıdır. **MiniLM vektörleri,
BGE indeksine boyutları tuttuğu için eklenemez.** Model değişiminde ilgili bütün
vektörlerin yeni modelle üretilmesi gerekir.

Recep README'si ONNX seçimini macOS'taki PyTorch/FAISS OpenMP çakışmasıyla açıklar.
`faiss_index.py` içinde `torch` yüklenmişse hata veren bir kontrol de vardır.
Bu platform davranışını bu incelemede yeniden ölçmedim. ONNX çalıştırma tercihi
ile MiniLM model tercihi ayrı kararlardır; ONNX kullanmak tek başına BGE'den
MiniLM'e geçmeyi gerektirmez, fakat mevcut model adaptörü MiniLM'e göre yazılmıştır.

## 6. Parçalama: cümle sınırı mı, token konumu mu?

Kaynak: `recep:backend/chunking/chunker.py`.

Recep cümle sonlarını `.`, `!`, `?` sonrası boşluk veya boş satırla bulur.
Uzun cümleleri kelime sınırlarında böler; sonra cümleleri `200` token altında
gruplar. Bir önceki grubun son cümlesi sonraki gruba taşınır:

```python
if current and current_tokens + n > max_tokens:
    chunks.append(" ".join(current))
    current = current[-overlap:] if overlap else []
    current_tokens = sum(count_tokens(s) for s in current)
    if current_tokens + n > max_tokens:
        current, current_tokens = [], 0
```

Cümle örtüşmesi sabit bir token sayısı değildir: kısa bir cümle az, uzun bir
cümle çok token taşır. Parser section'ları ayrı işlendiğinden PDF sayfaları veya
Markdown başlıkları arasında örtüşme oluşturulmaz.

Hakan orijinal metindeki token karakter konumlarını kullanır. `384` içerik tokenı
ve `64` token örtüşmesi vardır; bağımsız parçanın token sayısı yeniden kontrol
edilip gerekirse sınır kısaltılır. Orijinal karakterler dilimlenerek korunur.
Recep cümleleri `strip()` ve boşlukla birleştirdiği için biçimlendirme değişebilir.

### Sınır durumu: tek uzun birim

Recep `_split_long()` içinde bir kelimenin kendisi sınırı aşıyorsa onu daha küçük
parçalara ayırmıyor. Bu nedenle üst token sınırı her girdi için kesin garanti değil.
Bu incelemede yalnızca saf chunking koduyla şu kontrol yapıldı:

```python
chunks = chunk_text("." * 300, len, max_tokens=200, overlap=0)
# Yapay sayaç her karakteri bir token sayıyor; sonuç uzunluğu [300].
```

Bu, gerçek MiniLM ile yapılan bir kalite testi değildir; uzun tek birim sınırının
korunmadığını gösteren mantık kontrolüdür. Gerçek girdinin token sayısı `256`yı
geçerse model tokenizer'ı truncation uyguladığından metnin sonu embedding'e
girmeyebilir. Yeni testte son parçaların gerçek tokenizer ile kontrol edilmesi gerekir.

## 7. SQLite: metadata deposu mu, asıl veri kaynağı mı?

Kaynak: `recep:backend/database/store.py`.

Recep SQLAlchemy kullanmaz. `sqlite3.connect()` açılır; `foreign_keys=ON`,
`journal_mode=WAL` ayarlanır. Şema dört tablodan oluşur:

| Tablo | İçerik |
| --- | --- |
| `meta` | Model, revision, chunking ve parser ayarları. |
| `roots` | Kullanıcının taramaya eklediği gerçek klasör yolları. |
| `files` | Yol, boyut, mtime, hash, tür, başlık, durum, mesaj, indeksleme zamanı. |
| `chunks` | Dosya ID'si, sıra, sayfa, başlık, **metin ve vektör**. |

Parça tablosunun belirleyici bölümü:

```sql
CREATE TABLE IF NOT EXISTS chunks (
    id       INTEGER PRIMARY KEY AUTOINCREMENT,
    file_id  INTEGER NOT NULL REFERENCES files(id) ON DELETE CASCADE,
    chunk_no INTEGER NOT NULL,
    page     INTEGER,
    heading  TEXT,
    text     TEXT NOT NULL,
    vector   BLOB NOT NULL
);
```

`Store.save_file()` dosya ve bütün parçalarını tek transaction'da değiştirir.
Vektör `float32` baytlarına dönüştürülerek `vector` sütununa yazılır; kaldırılan
ve eklenen parça ID'leri FAISS güncellemesi için döndürülür.

Recep'te SQLite, metin ve vektörlerin asıl kaynağıdır; FAISS arama kopyasıdır.
Bu sayede aramada metin hemen gösterilir ve FAISS kaybolursa model çalıştırmadan
kurulur. Karşılığı, senin istediğin metadata-only tasarımından farklı bir kalıcı
saklama politikası ve veritabanında daha fazla veri tutulmasıdır.

Hakan'ın `chunks` tablosunda yalnızca `id`, `file_id`, `chunk_index` vardır.
Vektörler FAISS'te, metin kaynak dosyadadır. Aynı klasörle arama veya kurtarma
sağlamak için Recep'in `Store` sınıfını aynen almak bu kararı değiştirir.

Ayrıca `roots` ile Hakan'ın `folders` tablosu aynı kavram değildir:
`roots` diskte taranacak dizinleri, `folders` gelecekteki sanal sınıflandırmayı
belirtir. Recep'te `folder_files` ve `links` şeması yoktur.

## 8. FAISS kaydı ve hata sonrası kurtarma

Kaynak: `recep:backend/database/faiss_index.py`, `indexing/indexer.py`.

İki dal da normalize vektörlerle `IndexIDMap2(IndexFlatIP(...))` kullanır ve
parça ID'lerini SQLite'tan alır. Ancak Recep'te tek dosya vardır:

```text
backend/index/
    index.sqlite
    vectors.faiss
```

Hakan'da:

```text
my_database.db
backend/embedding/indexes/
    current.json
    <surum>/
        chunks.faiss
        files.faiss
```

### 8.1. Kaydetme sırası

Recep her dosyayı SQLite'a commit edip bellekteki FAISS'i günceller. FAISS dosyası
`sync()` sonunda geçici dosya üzerinden kaydedilir:

```python
tmp = path.with_name(path.name + ".tmp")
faiss.write_index(index, str(tmp))
os.replace(tmp, path)
```

SQLite'taki `indexed`, FAISS disk kaydından önce yazılmış olabilir; çünkü SQLite
asıl kaynak olarak kabul edilir. `finally` içinde FAISS kaydı denenir.

Hakan her işlenen dosya için iki indeksin yeni sürümünü kaydeder, `current.json`
işaretçisini değiştirir, kaynağı tekrar kontrol eder, **sonra** SQLite'ta `indexed`
yazar. Disk içerikleri ve dizin kayıtları için `fsync` de kullanır.

### 8.2. Recep'in FAISS'i yeniden kurması

```python
def _load_faiss(self) -> faiss_index.faiss.IndexIDMap2:
    index = faiss_index.load(self.faiss_path)
    if index is not None and np.array_equal(
        np.sort(faiss_index.ids(index)), self.store.chunk_ids()
    ):
        return index
    self.faiss_rebuilt = index is not None or self.store.chunk_ids().size > 0
    index = faiss_index.new_index()
    ids, vectors = self.store.all_vectors()
    if len(ids):
        faiss_index.add(index, ids, vectors)
    faiss_index.save(index, self.faiss_path)
    return index
```

Eksik, okunamayan veya ID listesi uyuşmayan indeks SQLite'taki vektörlerden
oluşturulur. Yeniden embedding veya orijinal belgeyi okuma gerekmez. Kontrol ID
listesini karşılaştırır; aynı ID'lerin altındaki vektör içeriğini ayrıca doğrulamaz.

Hakan `recover()` ile durum/hash/parça ID'lerini manifestle karşılaştırır ve
uyumsuz işleri yeniden işlemeye alır. SQLite'ta vektör kopyası olmadığı için
Recep'in kaynaksız ve embeddingsiz kurtarma yöntemine sahip değildir. Ayrıca
Hakan'da bozuk/eksik FAISS snapshot yüklemesi doğrudan hata verebilir; bunun için
Recep'teki `load() → yeniden kur` yolu aynen bulunmaz.

### 8.3. Model veya parser ayarı değiştiğinde

Recep `SETTINGS` içinde model adı, revision, ONNX dosyası, boyut, token bütçesi,
örtüşme ve `PARSER_VERSION` tutar. `sync()` mevcut ayarlarla eşleşme yoksa dosya ve
parça kayıtlarını temizleyip yeniden indeksler; `--rebuild` de bunu açıkça ister.
Arama, uyumsuz ayarlı eski indeksi kullanmayı reddeder.

Hakan manifestinde model adı ve chunk ayarları kontrol edilir; uyumsuzluk hata
verir. Otomatik tam rebuild komutu ve parser sürüm alanı mevcut değildir.

## 9. İşlem sırasında değişen dosya: Hakan'ın ek kontrolü

Kaynak: Hakan `backend/fileTrack/pipeline.py`, Recep `indexing/indexer.py`.

Hakan metadata kararlılığını bekler, hash'i işlemden önce ve embedding'den sonra
kontrol eder; FAISS kaydından sonra bir kez daha karşılaştırır. Dosya değişirse
bu sürüm geçersizleşir ve handler yeni denemeyi buffer'a alır:

```python
vectors, file_vector = self.embeddings.embed(chunks)
if hash_file(path) != digest:
    raise FileChanged("File changed during embedding")
```

Recep bir `stat` ve hash alıp parse/embedding/kayıt işlemine geçer. Bu işlem boyunca
kaynak değişti mi diye ikinci bir hash kontrolü yoktur. Örneğin:

1. Hash içerik A üzerinden hesaplanır.
2. Dosya B'ye dönüşür; parser B'yi okur.
3. B'nin vektörleri A'nın hash/metadata kaydıyla ilişkilendirilebilir.

Sonraki tarama metadata farkını görebilir, fakat mevcut işlem tutarlı tek bir
kaynak sürümünü garanti etmez. `path.stat()` veya `file_hash()` sırasında dosya
kaybolursa bunlar parser'ın `ParseError` koruması dışında kalır; tarama hata ile
kesilebilir. Parser aşamasındaki hatalar ise `skipped` olarak kaydedilir.

Bu yüzden Recep'teki `skipped`, Hakan'ın `pending/processing/indexed/failed` ve
`retry` akışının doğrudan eşdeğeri değildir. Değişmeyen skipped dosya tekrar
okunmaz; sonraki değişiklikte veya rebuild'de yeniden denenir.

## 10. Arama ve değerlendirme

Kaynak: `recep:backend/indexing/indexer.py`, `search/main.py`, `evaluation/main.py`.

Arama sorgusu da MiniLM ile vektöre çevrilir. FAISS en benzer parça ID'lerini
bulur; SQLite'tan metin ve kaynak konumu alınır:

```python
hits = faiss_index.search(self.index, embed([query])[0], k)
chunks = self.store.get_chunks([i for _, i in hits])
return [(score, chunks[i]) for score, i in hits if i in chunks]
```

CLI sonuçlarında skor, dosya/sayfa/başlık konumu ve ilk 160 karakterlik metin
özeti gösterilir. Tek sorgu veya etkileşimli kullanım vardır. Arama kaynak belgeyi
tekrar okumaz; SQLite'taki son indekslenmiş metni gösterir.

Hakan'daki `backend/script.py` altı sabit metinle BGE sorgu örneğidir; Watchdog'un
ürettiği kalıcı indekslerde çalışan bir arama servisi değildir. Hakan'da dosya
vektörü indeksi hazırdır; Recep'in sorgusu yalnızca parça indeksinden gelir.

Recep'in değerlendirmesinde 14 örnek sorgu vardır. Parça sonuçları dosya adına göre
tekilleştirilir; `top-1` ve `recall@3` beklenen **dosyanın** sırası üzerinden sayılır.
Ayrı bir file-vector araması yapılmaz. README'deki hız/RAM ve `14/14` kalite
sayıları dalın kendi raporudur; bu incelemede tekrar ölçülmedi. Bu verilerden BGE
ile MiniLM arasında genel kalite veya Türkçe başarımı sonucu çıkarmıyorum.

## 11. Kurulum, kaynak dosyaları ve test farkları

Recep'te `pyproject.toml`, `uv.lock`, `.python-version` vardır. Python gereksinimi
`>=3.12`, seçilen sürüm `3.12`dir. Runtime bağımlılıklarında ONNX Runtime,
`tokenizers`, FAISS, NumPy, PyMuPDF, Pillow, python-docx ve RapidOCR bulunur.
PyTorch, SQLAlchemy ve Watchdog bu runtime listesinde yoktur.

Hakan `requirements.txt` ve mevcut sanal ortamı kullanır; dosyada ROS paketleriyle
birlikte en altta indeksleme bağımlılıkları vardır. Hakan'ın model dosyaları,
`model.safetensors` dahil Git içinde bulunur. Recep modeli revision ile cache'den
okur; model dosyalarını repoya eklemez. Diff'in çok büyük görünmesinin bir nedeni
model/tokenizer verileridir; bütün satırlar uygulama mantığı değişikliği değildir.

### İlgili dalda çalıştırılacak komutlar

Recep'in ayrı checkout'ında, `backend/` dizininden:

```bash
uv sync
uvx --from huggingface_hub hf download sentence-transformers/all-MiniLM-L6-v2 \
    onnx/model.onnx tokenizer.json --revision 1110a243fdf4706b3f48f1d95db1a4f5529b4d41
uv run python -m indexing.main sample_data
uv run python -m indexing.main --status
uv run python -m search.main "how do plants make food" -k 3
uv run python -m evaluation.main
uv run pytest
```

Hakan'da proje kökünden:

```bash
backend/.venv/bin/python -m backend.fileTrack.main
backend/.venv/bin/python -m unittest discover -s backend/tests -v
```

Recep paketleri `from database.store import Store` gibi `backend/` kökünden import
edilir. Hakan `from backend.database.main import File` biçimini kullanır.
Modüller taşınırken çalıştırma dizini ve import yolları da uyarlanmalıdır.

| Test alanı | Hakan | Recep |
| --- | --- | --- |
| Test fonksiyonu sayısı | 13 | Parser 20, chunking 5, indexer 14; toplam 39 fonksiyon |
| İşlem sırasında yazma/silme | Embedding ve persistence sırasında değişme/silinme testleri | Aynı tür işlem-içi yarış testleri yok |
| Watchdog | Canlı olay ve debounce testi | Watchdog yok |
| Parser/OCR | TXT ve metin tabanlı PDF | Encoding, Markdown, DOCX, şifreli/bozuk PDF, OCR, EXIF vb. |
| Taşıma optimizasyonu | Yeniden indeksleme | Aynı dosyanın embedding yapılmadan taşınması test ediliyor |
| Kurtarma | İşlem durumu ve disk kayıt hatası | Eksik/uyumsuz FAISS'i SQLite'tan embeddingsiz kurma |
| Ayarlar | Manifest kontrolü | Ayar değişince rebuild ve eski ayarla aramayı reddetme testi |

Fonksiyon sayısı çalıştırılmış test sonucu değildir. Pytest parametrizasyonu
bazı fonksiyonları birden fazla test vakasına genişletir.

## 12. Senin akışına aktarılabilecek parçalar

Mevcut Hakan kararlarını korumak istiyorsan, doğrudan bütün Recep storage/indexing
katmanını almak yerine şu bileşenler ayrı değerlendirilebilir:

1. **Parser ve OCR katmanı:** `Document/Section` çıkışını Hakan'ın metin çıkarma
   akışına bağla. Sayfa/başlık bilgisini korumak istersen chunk metadata modeline
   de alan eklemek gerekir. SQLite'a metin yazılması bu parser'ları kullanmanın
   zorunlu sonucu değildir.
2. **Taşıma optimizasyonu:** Hash aynı, eski yol yoksa `files.path` güncellenebilir;
   dosya/parça ID'leri ve iki indeksteki vektörler korunabilir.
3. **Ayar sürümleme ve rebuild:** Model revision ve parser sürümünü kaydetmek,
   model değişiminde iki indeksi de yeniden üretmek için yararlı bir tasarım.
4. **Arama CLI'ı:** Çıktı ve sorgu akışı alınabilir; chunk metninin SQLite yerine
   kaynak dosyadan elde edilmesi ve uygun indeks/model kullanımı uyarlanmalıdır.
5. **ONNX adaptörü:** Runtime değişimi isteniyorsa modele özel pooling/tokenizer
   davranışı korunmalıdır. MiniLM adaptörünü BGE'ye yalnızca model adını değiştirerek
   bağlamak aynı embedding'i üretme garantisi vermez.

Hakan'ın işlem-içi hash kontrolleri, debounce ve iki indeks yaklaşımı bu aktarımda
korunması gereken ayrı davranışlardır. Recep'in tam indeksleyicisini kullanmak
ise chunk metni/vektörünün SQLite'ta tutulması ve tek FAISS indeksi gibi tasarım
kararlarını da kabul etmek anlamına gelir.

## 13. Bu incelemede ne doğrulandı?

- İki yerel dalın commit'leri, ortak atası, commit ayrışması ve dosya farkları okundu.
- Parser, chunking, model, SQLite, FAISS, indeksleme, arama, değerlendirme ve test
  kaynakları incelendi; ilgili Python kaynakları AST ile ayrıştırıldı.
- Recep chunker'ının uzun tek birim sınırı, model yüklemeden yapay sayaçla çalıştırıldı.
- Tam Recep test paketi çalıştırılmadı: mevcut Hakan ortamında `pytest`,
  `onnxruntime`, `pymupdf` ve `rapidocr` bulunmuyor; Python sürümü de 3.10.
  Kurulum veya model indirmesi bu karşılaştırma için yapılmadı.
- Model kalitesi, OCR doğruluğu, throughput ve platforma özgü OpenMP davranışı
  bu incelemede yeniden ölçülmedi.

Kaynak konumları: `recep:backend/indexing/indexer.py` içinde `_sync_folder()`
127, `_index_file()` 163, `_load_faiss()` 225, `search()` 240. satırda;
`database/store.py` içinde `save_file()` 105, `all_vectors()` 174. satırda.
Hakan `fileTrack/pipeline.py` içinde `_process()` 113, `recover()` 243. satırda;
`embedding/main.py` içinde `chunk_text()` 29, `embed()` 121, `persist()` 169. satırda.
Satır numaraları başta belirtilen commit'lere aittir.
