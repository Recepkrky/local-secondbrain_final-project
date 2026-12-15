# Dosya indeksleme değişiklikleri

Bu belge, dosyaların SQLite ve FAISS'e kaydedildiği yeni akışı açıklar.
Oluşturma, değiştirme, silme ve geçici dosyayı yeniden adlandırarak kaydetme
olayları desteklenir. **Planın 1–10 ve 12. adımları uygulanmıştır.**
**11. adım olan klasör/link düzenleme ve LLM önerileri henüz uygulanmamıştır.**

Kod blokları mevcut uygulamadan alınmıştır. Metotlar gerektiğinde ait oldukları
sınıfın dışında gösterilir; değişken ve metot adları kodla aynı bırakılmıştır.

## 1. Değişen dosyalar

| Dosya | Görevi |
| --- | --- |
| [`backend/fileTrack/customHandler.py`](../backend/fileTrack/customHandler.py) | Olayları filtreler ve buffer'a alır; tekrarları ayıklar, akışı çağırır ve yeniden denemeleri sıraya koyar. |
| [`backend/fileTrack/main.py`](../backend/fileTrack/main.py) | `dump` klasörünü alt klasörleriyle izler; mevcut dosyaları ve yarım kalan işleri sıraya alır. |
| [`backend/fileTrack/pipeline.py`](../backend/fileTrack/pipeline.py) | Kararlılık, hash, kayıt, metin çıkarma, vektör üretimi, silme ve kurtarma işlemlerini yönetir. |
| [`backend/embedding/main.py`](../backend/embedding/main.py) | BGE modelini yükler; token tabanlı parçalama, embedding ve iki FAISS indeksinin kaydını yapar. |
| [`backend/database/main.py`](../backend/database/main.py) | ORM modellerini, indeksleme durumunu ve mevcut veritabanının başlangıç hazırlığını tanımlar. |
| [`backend/tests/test_indexing.py`](../backend/tests/test_indexing.py) | Yerel BGE, geçici SQLite, gerçek FAISS ve Watchdog olaylarıyla akışı test eder. |
| [`.gitignore`](../.gitignore) | Üretilen `backend/embedding/indexes/` kayıtlarını Git dışında tutar. |
| [`backend/embedding/README.md`](../backend/embedding/README.md) | Çalıştırma komutunu ve bu belgenin bağlantısını içerir. |

## 2. Genel akış ve verinin tutulduğu yer

```text
Watchdog olayı
    → desteklenen dosya kontrolü
    → 2 saniyelik sessizlik bekleme ve tekrarları ayıklama
    → dosyanın yazılmasının durduğunu kontrol etme
    → hash hesaplama ve files kaydını commit etme
    → metni RAM'e çıkarma ve BGE tokenlarıyla parçalama
    → parça vektörlerini ve dosya vektörünü üretme
    → kaynak dosyanın hash'ini tekrar kontrol etme
    → chunks kayıtlarını ve ID'lerini commit etme
    → iki FAISS indeksini güncelleme ve diske kaydetme
    → hash'i son kez kontrol edip indexed olarak işaretleme
    → sonuç bilgisini döndürme ve geçici metin değişkenlerini bırakma
```

| Veri | Tutulduğu yer |
| --- | --- |
| Orijinal belge | İzlenen klasördeki `.txt` veya `.pdf` dosyası. |
| Çıkarılan metin ve parça metinleri | İşlem süresince yerel RAM değişkenleri. |
| Dosya ID'si, tam yol, hash, durum ve hata | SQLite `files` tablosu. |
| Parça ID'si, dosya ID'si ve sırası | SQLite `chunks` tablosu. |
| Parça vektörleri | FAISS parça indeksi; anahtar `chunks.id`. |
| Dosyanın ortalama vektörü | FAISS dosya indeksi; anahtar `files.id`. |
| Etkin sürüm, ayarlar, hash ve parça ID listeleri | `backend/embedding/indexes/current.json`. |

Örneğin `files.id = 42` olan dosyanın parçaları `101`, `102` ve `103` ID'lerini
alabilir. Dosya vektörü `42`, parça vektörleri kendi ID'leriyle saklanır.
**Parça metni SQLite'a veya FAISS'e kaydedilmez.**

## 3. Watcher'ın başlatılması ve kapatılması

`main.py`, `backend/fileTrack/dump` klasörünü oluşturur ve özel handler ile izler:

```python
observer: BaseObserver = Observer()
handler: customHandler = customHandler(buffer_seconds=2)
observer.schedule(handler, str(dump_directory), recursive=True)
observer.start()
```

Başlangıçta `recover()` yarım kalan kayıtları, `rglob()` önceden var olan dosyaları
bulur. İkisi de canlı olaylarla aynı işleme yolunu kullanır. Ctrl+C geldiğinde
`observer.stop()`, `observer.join()` ve `handler.close()` sırasıyla çağrılır.

## 4. Custom handler: debounce, buffer ve kilitler

### `dispatch()` — Olayları toplama

Watchdog her kabul edilen olay için bu metodu çağırır. Klasör olayları atlanır;
oluşturma, değiştirme, silme ve taşıma olayları değerlendirilir. Taşımada hedef
kontrolü de yapılır: `save.tmp` dosyasının `report.txt` olarak yeniden adlandırılması
bu yüzden yakalanır.

```python
def dispatch(self, event: FileSystemEvent) -> None:
    if event.is_directory or event.event_type not in {"created", "modified", "deleted", "moved"}:
        return

    source_supported: bool = is_supported_file(Path(event.src_path), self.pipeline.excluded_folders)
    destination_supported: bool = event.event_type == "moved" and is_supported_file(
        Path(event.dest_path), self.pipeline.excluded_folders
    )
    if not source_supported and not destination_supported:
        return

    with self._lock:
        if self._closed:
            return
        self.buffer.append(event)

        # Her olayda bekleme süresini yeniden başlat.
        if self._timer is not None:
            self._timer.cancel()
        self._generation += 1
        self._timer = Timer(self.buffer_seconds, self.flush, args=(self._generation,))
        self._timer.daemon = True
        self._timer.start()
```

Her olay zamanlayıcıyı yeniden başlatır. Örneğin `0,0`, `0,8` ve `1,5`. saniyelerde
olay gelirse `flush()` yaklaşık `3,5`. saniyede çalışmaya uygun hale gelir.
Bu süre, **son kabul edilen olaydan itibaren iki saniyedir**. Zamanlayıcı tüm
buffer için ortaktır; başka bir dosyanın olayı da bekleme süresini uzatır.

`_generation`, güncel zamanlayıcıyı tanımlar. `cancel()` çağrıldığında eski
zamanlayıcının metodu zaten başlamış olabilir. `flush()` içindeki sürüm kontrolü,
bu eski çağrının yeni buffer'ı işlemesini önler.

### `flush()` — Tekrarları ayıklama ve işleme

Önce buffer'daki olaylar yerel bir listeye alınır ve ortak buffer boşaltılır.
Ardından tam dosya yolu sözlüğün anahtarı olarak kullanılır. Aynı dosya için
bir oluşturma ve üç değiştirme olayı varsa, dosya bu grupta bir kez işlenir.

```python
def flush(self, generation: int | None = None) -> list[dict[str, Any]]:
    with self._processing_lock:
        with self._lock:
            # İptal edilen zamanlayıcıların çağrılarını atla.
            if generation is not None and generation != self._generation:
                return []

            if self._timer is not None:
                self._timer.cancel()
                self._timer = None

            self._generation += 1
            events: list[FileSystemEvent] = self.buffer
            self.buffer = []


        # Her dosya yolunu bir kez işle.
        paths: dict[str, FileSystemEvent] = {}
        for event in events:
            paths[str(Path(event.src_path).resolve())] = event
            if event.event_type == "moved":
                destination: str = str(Path(event.dest_path).resolve())
                paths[destination] = FileCreatedEvent(destination)


        data: list[dict[str, Any]] = []
        for path_string, event in paths.items():
            path: Path = Path(path_string)
            if not is_supported_file(path, self.pipeline.excluded_folders):
                continue

            if not path.exists():
                info: dict[str, Any] | None = self.on_deleted(event)
            elif event.event_type == "modified":
                info = self.on_modified(event)
            else:
                info = self.on_created(FileCreatedEvent(path_string))
            if info is not None:
                data.append(info)

        return data
```

Taşıma olayında hedef yol da eklenir. İşlem anında dosya yoksa eski kayıtlar
silinir; varsa güncel içerik indekslenir. Böylece karar yalnızca geçmiş olay
türüne değil, dosyanın son durumuna göre verilir.

| Kilit | Koruduğu işlem |
| --- | --- |
| Handler `_lock` | Buffer, zamanlayıcı, `_generation` ve kapanış durumu. |
| Handler `_processing_lock` | Aynı anda iki `flush()` grubunun işlenmesini önler. |
| Pipeline `_lock` | Paylaşılan model ve indekslerle yapılan işleme, silme ve kurtarma işlemleri. |

Ağır işlem başlamadan buffer kilidi bırakılır. Bir dosya vektörleştirilirken
Watchdog yeni olayları toplamaya devam edebilir.

### Olay metotları ve yeniden deneme

`on_created()` akışı çağırır, sonucu terminale yazdırır ve döndürür. Sonuç `retry`
ise olay tekrar `dispatch()` üzerinden bekleme süresine alınır:

```python
def on_created(self, event: FileSystemEvent) -> dict[str, Any] | None:
    if self.info_creation(event) is None:
        return None

    info: dict[str, Any] = self.pipeline.process(Path(event.src_path))
    if info["status"] == "retry":
        self.dispatch(FileCreatedEvent(event.src_path))

    print(info, flush=True)
    return info
```

`on_modified()` aynı işlemi kullanır; kayıtlı hash değişmemişse embedding atlanır.
`on_deleted()` metadata ve vektör temizliğini çağırır. `info_creation()` yalnızca
ad ve tam yol üretir.

### `close()` — Son buffer'ı işleme

```python
def close(self) -> list[dict[str, Any]]:
    with self._lock:
        self._closed = True

    return self.flush()
```

Yeni olay kabulü durdurulur ve bekleyen buffer işlenir. Devam eden bir işlem
varsa kilit üzerinden bitmesi beklenir. Kapanış sırasında üretilen `retry`
yeniden sıraya alınmaz; kayıtlı yarım işler sonraki açılışta kurtarılır.

## 5. Desteklenen dosyalar ve yazma kontrolü

`is_supported_file()` yalnızca `.txt` ve `.pdf` kabul eder; uzantıda büyük/küçük
harf farkı yoktur. Gizli yollar, `.git`, `.venv`, `__pycache__`, `node_modules`,
geçici/yedek dosya adları ve `excluded_folders` içindeki klasörler atlanır.
Kontrol dosyanın mevcut olmasını gerektirmez; silinen dosyaların temizliği de
aynı filtreden geçer.

Ek klasörleri dışlamak için:

```python
pipeline = FilePipeline(excluded_folders=(Path('/tam/yol/ozel-klasor'),))
```

### `wait_for_stable_file()` — Yazmanın durmasını bekleme

Debounce tekrarları azaltır; büyük bir dosyanın kopyalanması hâlâ sürüyor olabilir.
Bu fonksiyon inode, boyut, değiştirilme ve değişiklik zamanlarını karşılaştırır.
Varsayılan olarak iki saniye değişiklik gözlenmemesini ister; en fazla 30 saniye
bekler, ardından `FileChanged` ile yeni deneme talep eder.

```python
def wait_for_stable_file(path: Path, quiet_seconds: float = 2, timeout: float = 30) -> None:
    deadline: float = monotonic() + timeout
    previous: tuple[int, int, int, int] = file_signature(path)
    stable_since: float = monotonic()

    while monotonic() < deadline:
        if monotonic() - stable_since >= quiet_seconds:
            return
        sleep(min(0.2, quiet_seconds))
        current: tuple[int, int, int, int] = file_signature(path)
        if current != previous:
            previous = current
            stable_since = monotonic()

    raise FileChanged("File is still being written")
```

Bu bekleme debounce'dan ayrıdır. Tek bir dosyada iki saniye debounce ve iki saniye
kararlılık kontrolü toplam yaklaşık dört saniye sürebilir; model ve kayıt süresi
buna eklenir. Sessiz bir aralık yazmanın kesin olarak bittiğini kanıtlamaz;
işlem sırasındaki değişiklikler hash kontrolleriyle yakalanır.

`hash_file()` orijinal baytları 1 MiB bloklarla okuyup SHA-256 hesaplar. Okuma
öncesi ve sonrası metadata kontrolü, hash hesaplanırken yapılan yazmaları yakalar.

## 6. SQLite kayıtları ve kısa transaction'lar

### `files` tablosu

```python
class File(Base):
    __tablename__: str = "files"
    __table_args__ = {"sqlite_autoincrement": True}

    id: Mapped[int] = mapped_column(primary_key=True)
    path: Mapped[str] = mapped_column(alchemy.String, unique=True)
    hash: Mapped[str] = mapped_column(alchemy.String)

    index_status: Mapped[str] = mapped_column(alchemy.String, default="pending")
    last_error: Mapped[str | None] = mapped_column(alchemy.String, nullable=True)
```

`path` benzersiz tam yoldur. `hash` işleme alınan içerik sürümünü belirtir;
`index_status` o sürümün kaydedilme durumudur. Hata veya geçersizleşme nedeni
`last_error` alanına yazılır.

| `index_status` | Anlamı |
| --- | --- |
| `pending` | Yeniden işleme veya temizleme bekliyor. |
| `processing` | Dosya kaydı commit edildi, işlem sürüyor. |
| `indexed` | İki indeks kaydedildi ve son hash kontrolü eşleşti. |
| `failed` | Kaynak değişikliği saptanmadan işlem başarısız oldu. |

İlk yazma transaction'ı dosyanın yolunu ve hash'ini kaydeder, ID'sini alır:

```python
with self.sessions.begin() as database:
    file: File | None = database.scalar(select(File).where(File.path == str(path)))
    if file is None:
        file = File(path=str(path), hash=digest)
        database.add(file)
    file.hash = digest
    file.index_status = "processing"
    file.last_error = None
    database.flush()
    file_id = file.id
```

`database.flush()` INSERT'i çalıştırıp ID'yi oluşturur; **commit ile aynı şey
değildir**. `self.sessions.begin()` bloğundan başarıyla çıkılması commit yapar.
Böylece uzun süren metin çıkarma ve BGE işlemleri boyunca SQLite yazma kilidi
tutulmaz.

### `chunks` tablosu

```python
class Chunk(Base):
    __tablename__: str = "chunks"
    __table_args__ = (
        alchemy.UniqueConstraint("file_id", "chunk_index"),
        {"sqlite_autoincrement": True},
    )

    id: Mapped[int] = mapped_column(primary_key=True)
    file_id: Mapped[int] = mapped_column(alchemy.ForeignKey("files.id"))
    chunk_index: Mapped[int] = mapped_column(alchemy.Integer)
```

`chunk_index` sıfırdan başlar. `(file_id, chunk_index)` benzersizliği aynı sırada
iki parça olmasını önler. Yeni oluşturulan tablolarda autoincrement, silinen
ID'lerin tekrar kullanılmasını engeller.

Embedding ve hash kontrolünden sonra eski parça metadata'sı yenisiyle değiştirilir:

```python
with self.sessions.begin() as database:
    database.execute(delete(Chunk).where(Chunk.file_id == file_id))
    rows: list[Chunk] = [Chunk(file_id=file_id, chunk_index=i) for i in range(len(chunks))]
    database.add_all(rows)
    database.flush()
    chunk_ids: list[int] = [row.id for row in rows]
```

Alınan `chunk_ids`, FAISS'e eklenecek vektörlerin ID'leridir. Parça metni bu
transaction'a girmez.

### Mevcut veritabanının hazırlanması

`initialize_database()`, eksik tabloları oluşturur ve mevcut `files` tablosuna
eksik `index_status` / `last_error` sütunlarını ekler. Eski satırların durumu
`pending` olur. Mevcut tablolar autoincrement veya yeni benzersizlik kısıtı için
yeniden oluşturulmaz; bu işlem yalnızca durum sütunlarına yönelik bir geçiştir.

SQLite adresi `sqlite:///my_database.db` olarak kalır. Dosyanın yeri programın
başlatıldığı dizine bağlıdır; `echo=True` SQL işlemlerini de terminale yazdırır.

## 7. Metin çıkarma ve BGE ile parçalama

`extract_text()` `.txt` içeriğini UTF-8 olarak okur; hatalı baytları değiştirerek
çözer. PDF'lerde `pypdf` sayfalardan metin çıkarır ve satır sonlarıyla birleştirir.
Çıkarılan metin RAM'de parçalama ve embedding işlemine aktarılır:

```python
text: str = extract_text(path)
chunks: list[str] = chunk_text(text, self.embeddings.model)
vectors, file_vector = self.embeddings.embed(chunks)

if hash_file(path) != digest:
    raise FileChanged("File changed during embedding")
```

### `chunk_text()` — Token tabanlı parçalar

```python
def chunk_text(
    text: str, model: SentenceTransformer,
    max_tokens: int = CHUNK_TOKENS, overlap: int = CHUNK_OVERLAP,
) -> list[str]:
    # BGE özel tokenları için yer ayır.
    tokenizer: Any = model.tokenizer
    budget: int = min(max_tokens, model.max_seq_length - tokenizer.num_special_tokens_to_add())
    if not 0 <= overlap < budget:
        raise ValueError("Overlap must be smaller than the token budget")
    if not text.strip():
        return []


    offsets: list[tuple[int, int]] = tokenizer(
        text, add_special_tokens=False, return_offsets_mapping=True,
        truncation=False, verbose=False,
    )["offset_mapping"]
    chunks: list[str] = []
    start: int = 0

    while start < len(offsets):
        end: int = min(start + budget, len(offsets))
        # Kelime sınırlarındaki token sayısını tekrar kontrol et.
        while True:
            chunk: str = text[offsets[start][0]:offsets[end - 1][1]]
            if len(tokenizer.encode(chunk, add_special_tokens=False)) <= budget:
                break
            end -= 1
            if end <= start:
                raise ValueError("A token cannot fit into the chunk budget")

        chunks.append(chunk)
        if end == len(offsets):
            break

        start = max(start + 1, end - overlap)
    return chunks
```

Varsayılan parça boyutu **384 içerik tokenı**, örtüşme **64 token**dır. Boyut,
modelin maksimum uzunluğundan özel tokenların sayısı çıkarılarak sınırlandırılır.
Geçersiz örtüşme `ValueError`, boş metin ise boş parça listesi üretir.

Tokenizer'ın verdiği karakter konumları (`offset_mapping`) orijinal metni
dilimlemek için kullanılır. Token ID'lerini tekrar metne çevirmenin boşluk ve
noktalama üzerindeki etkisi böylece önlenir. Kelimenin ortasında başlayan veya
biten bir parça tek başına farklı tokenize edilebildiğinden uzunluğu yeniden
kontrol edilir; gerekirse parça kısaltılır.

Sonraki parça öncekinin son 64 tokenına geri döner; bu, sınırdaki bağlamı korur.
`max(start + 1, end - overlap)` her döngüde en az bir token ilerlemeyi sağlar.

`load_model()`, varsa `backend/models/bge-small-en-v1.5` modelini CPU'da yerel
olarak yükler; yoksa `BAAI/bge-small-en-v1.5` adıyla ister. Model bellekte tekrar
kullanılır. Başlangıçtaki `recover()` indeksleri yüklerken modeli de yükleyebilir.

## 8. Parça vektörleri ve dosya vektörü

```python
def embed(self, chunks: list[str]) -> tuple[VectorArray, VectorArray | None]:
    self.load_indexes()
    if not chunks:
        return np.empty((0, self.chunk_index.d), dtype=np.float32), None

    vectors: VectorArray = np.ascontiguousarray(self.model.encode(
        chunks, batch_size=32, normalize_embeddings=True, convert_to_numpy=True,
    ), dtype=np.float32)


    # Parça vektörlerinin ortalamasını normalize et.
    file_vector: VectorArray = np.ascontiguousarray(vectors.mean(axis=0, keepdims=True))
    norm: float = float(np.linalg.norm(file_vector))
    if not np.isfinite(vectors).all() or not np.isfinite(norm) or norm == 0:
        raise ValueError("BGE produced invalid or zero embeddings")

    file_vector /= norm
    return vectors, file_vector
```

BGE'ye belge parçaları sorgu talimatı eklenmeden verilir. Parçalar 32'lik gruplarla
kodlanır, normalize edilir ve FAISS için kesintisiz `float32` dizilere çevrilir.

Dosya vektörü şu şekilde elde edilir:

```text
ortalama = (v1 + v2 + ... + vn) / n
dosya_vektoru = ortalama / ||ortalama||
```

Normalize parça vektörlerinin ortalaması birim uzunlukta olmak zorunda değildir;
ortalama yeniden normalize edilir. Sayısal olarak geçersiz vektörler ve sıfır
ortalama reddedilir. Kullanılan BGE-small modeli 384 boyutludur; boyut kodda sabit
varsayılmak yerine modelden alınır.

Boş metin için parça vektörü yoktur ve dosya vektörü `None` olur. Metin
çıkarılamayan PDF'ler de sıfır parçayla `indexed` olarak işaretlenebilir.

## 9. SQLite ID'leriyle FAISS'e ekleme

İki indeks de `IndexIDMap2(IndexFlatIP(dimension))` kullanır. `IDMap2`, SQLite
ID'lerini vektörlerin anahtarı yapar; normalize vektörlerde iç çarpım kosinüs
benzerliğine karşılık gelir. İlgili dosyaları arayıp düzenleme akışı henüz yoktur.

```python
def replace(
    self, file_id: int, digest: str, chunk_ids: list[int],
    vectors: VectorArray, file_vector: VectorArray | None,
) -> None:
    self.remove(file_id)

    if chunk_ids:
        self.chunk_index.add_with_ids(vectors, np.asarray(chunk_ids, dtype=np.int64))
    if file_vector is not None:
        self.file_index.add_with_ids(file_vector, np.asarray([file_id], dtype=np.int64))
    self.records[str(file_id)] = {"hash": digest, "chunk_ids": chunk_ids}
```

`replace()` önce eski sürümün vektörlerini kaldırır. Parçaları `chunks.id`,
dosya ortalamasını `files.id` ile ekler. `records` içinde yalnızca hash ve parça
ID listesi tutulur. `contains()` ID/hash eşleşmesini kontrol eder;
`remove()` dosyanın bütün vektörlerini bu listeden bulup kaldırır.

## 10. İki indeksi diske kaydetme ve başarı durumu

```python
def persist(self) -> None:
    # İki indeksi aynı sürümde kaydet.
    self.load_indexes()
    self.index_dir.mkdir(parents=True, exist_ok=True)
    generation: str = uuid4().hex
    snapshot: Path = self.index_dir / generation
    snapshot.mkdir()
    temporary: Path = self.index_dir / f"{generation}.json.tmp"


    try:
        for name, index in (("chunks", self.chunk_index), ("files", self.file_index)):
            path: Path = snapshot / f"{name}.faiss"
            faiss.write_index(index, str(path))
            with path.open("rb") as stream:
                os.fsync(stream.fileno())

        self._sync_directory(snapshot)

        manifest: dict[str, Any] = {
            "generation": generation, "model": MODEL_NAME,
            "chunking": [CHUNK_TOKENS, CHUNK_OVERLAP], "records": self.records,
        }
        with temporary.open("w", encoding="utf-8") as stream:
            json.dump(manifest, stream)
            stream.flush()
            os.fsync(stream.fileno())
        os.replace(temporary, self.index_dir / "current.json")

    except Exception:
        temporary.unlink(missing_ok=True)
        shutil.rmtree(snapshot, ignore_errors=True)
        self.reload()
        raise


    self._sync_directory(self.index_dir)
    for old in self.index_dir.iterdir():
        if old.is_dir() and old.name != generation and len(old.name) == 32:
            shutil.rmtree(old, ignore_errors=True)
```

Her kayıt yeni bir sürüm klasörüne yazılır. İki FAISS dosyası tamamlandıktan sonra
manifest geçici dosyaya yazılır ve `os.replace()` ile `current.json` değiştirilir.
Böylece etkin işaretçi, tamamlanmış bir indeks çiftine yönelir. `fsync` çağrıları
dosya içeriklerini ve dizin kayıtlarını diske aktarır; eski sürümler sonra silinir.

```text
backend/embedding/indexes/
    current.json
    <surum>/
        chunks.faiss
        files.faiss
```

`42` ID'li dosya için örnek manifest:

```json
{
  "generation": "<surum>",
  "model": "BAAI/bge-small-en-v1.5",
  "chunking": [384, 64],
  "records": {
    "42": {"hash": "<sha256>", "chunk_ids": [101, 102, 103]}
  }
}
```

İşaretçi değiştirilmeden yazma başarısız olursa eksik sürüm silinir ve önceki
kayıt yeniden yüklenir. Yüklemede model, parçalama ayarları ve indeks boyutlarının
uyumluluğu kontrol edilir.

Akış başarı durumunu ancak kayıt ve son hash kontrolünden sonra yazar:

```python
self.embeddings.replace(file_id, digest, chunk_ids, vectors, file_vector)
self.embeddings.persist()
if hash_file(path) != digest:
    raise FileChanged("File changed while saving indexes")

# İki indeks kaydedilince indexed olarak işaretle.
with self.sessions.begin() as database:
    database.get(File, file_id).index_status = "indexed"
return {**info, "file_id": file_id, "chunks": len(chunks), "status": "indexed"}
```

Bu son kontrol, indeksler diske yazılırken kaynak dosyaya yapılan değişikliği
saptar. İçerik sürümü hâlâ aynıysa SQLite kaydı `indexed` olur.

## 11. Değişiklik, silme, hata ve yeniden açılış

### İşlem sırasında değişen dosya

`FileChanged` yakalanınca `_invalidate()` dosyayı `pending` yapar, nedeni kaydeder,
parça satırlarını siler ve bu sürümün vektörlerini kaldırıp kaydetmeyi dener.
Handler'a dönen `retry`, olayı yeniden debounce'a sokar. PDF okuyucusu hata
verdiğinde de kaynak hash'i değişmişse sonuç yeniden deneme olur.

Temizlik kaydı da başarısızsa hata bastırılır; SQLite'taki `pending`/`failed`
durumu korunur. Eski disk indeksinde vektör kalabilir. Gelecekteki arama kodu
bu yüzden yalnızca FAISS sonucuna değil, veritabanı durumuna da bakmalıdır.

### Silinen dosya

Kaynak kaybolmuşsa `_delete()` önce dosyayı `pending` yapar, vektörleri kaldırıp
kaydeder, sonra parça ve dosya satırlarını siler. Varsa klasör üyelikleri ve
bağlantı referansları da temizlenir; yeni öneri üretilmez. Temizlik başarısızsa
`retry` döner. Dosya bu sırada yeniden oluşmuşsa yeni sürüm işlenmek üzere bekler.

### Diğer hatalar

Kaynak değişikliğiyle açıklanamayan okuma, model, veritabanı ve kayıt hataları
`failed` olarak döner ve nedenleri yazdırılır. Kayıtlı başarısız işler sonraki
açılışta veya yeni dosya olayında tekrar denenir; her hata hemen zamanlayıcıya
alınmaz. Otomatik yeniden kuyruğa giren sonuç `retry`dır.

### `recover()` — Yarım kalan işleri kurtarma

```python
def recover(self) -> list[Path]:
    # Eksik veya uyumsuz kayıtları tekrar sıraya al.
    paths: list[Path] = []
    with self._lock:
        with self.sessions() as database:
            files: list[File] = list(database.scalars(select(File)))
            chunk_ids: dict[int, list[int]] = {
                file.id: list(database.scalars(select(Chunk.id).where(Chunk.file_id == file.id)
                                               .order_by(Chunk.chunk_index))) for file in files
            }

        self.embeddings.load_indexes()
        valid_ids: set[int] = {file.id for file in files}
        removed: bool = False

        for saved_id in list(self.embeddings.records):
            if int(saved_id) not in valid_ids:
                self.embeddings.remove(int(saved_id))
                removed = True

        for file in files:
            record: dict[str, Any] = self.embeddings.records.get(str(file.id), {})
            if (file.index_status != "indexed" or record.get("hash") != file.hash
                    or record.get("chunk_ids") != chunk_ids[file.id]):
                with self.sessions.begin() as database:
                    database.get(File, file.id).index_status = "pending"
                self.embeddings.remove(file.id)
                removed = True
                paths.append(Path(file.path))

        if removed:
            self.embeddings.persist()

    return paths
```

SQLite hash'i, durumu ve sıralı parça ID'leri etkin manifest ile karşılaştırılır.
Uyumsuz veya yarım dosyalar `pending` olur, eski vektörleri kaldırılır ve kaynak
dosya yeniden işlenmek üzere döndürülür. Dosya satırı kalmamış vektörler de silinir.

SQLite ve FAISS ortak bir transaction içinde değildir. Örneğin parça satırları
commit edildikten sonra FAISS kaydından önce program kapanabilir. Durum alanları
ve bu karşılaştırma, sonraki açılışta dosyanın yeniden oluşturulmasını sağlar.

## 12. RAM ve döndürülen sonuçlar

`text`, `chunks` ve geçici vektör dizileri `_process()` içindeki yerel değişkenlerdir.
İşlem bitince metne referans tutulmaz. Python ayrılan belleği yeniden kullanmak
üzere elinde tutabilir; bu nedenle işletim sisteminin gösterdiği RAM kullanımı
hemen düşmeyebilir. Model ve FAISS indeksleri çalışırken bellekte kalır.

Örnek terminal çıktısı:

```python
{
    'name': 'report.txt',
    'path': '/tam/yol/report.txt',
    'file_id': 42,
    'chunks': 3,
    'status': 'indexed'
}
```

| Dönen durum | Anlamı |
| --- | --- |
| `indexed` | Metadata ve vektörler bu işlemde kaydedildi. |
| `unchanged` | Aynı hash zaten SQLite ve manifestte var. |
| `retry` | Değişen kaynak veya temizlik için yeni deneme gerekiyor. |
| `deleted` | Eski kayıt temizlendi veya zaten yoktu. |
| `failed` | İşlem başarısız; varsa hata nedeni eklenir. |
| `ignored` | Doğrudan pipeline çağrısında desteklenmeyen yol verildi. |

Dönen sözlükte `content` yoktur. `dispatch()` tarafından elenen olaylar ise
pipeline'a ulaşmaz ve sonuç yazdırmaz.

## 13. Çalıştırma ve test

Göreli veritabanı yolunun aynı kalması için komutları proje kökünden çalıştırın.
Gerekli paketler kurulu değilse:

```bash
backend/.venv/bin/pip install SQLAlchemy watchdog numpy faiss-cpu 'sentence-transformers>=6,<7' pypdf
```

Watcher'ı başlatın:

```bash
backend/.venv/bin/python -m backend.fileTrack.main
```

`backend/fileTrack/dump` içine metin veya metin içeren PDF koyup sonucu terminalden
izleyin. Testler için:

```bash
backend/.venv/bin/python -m unittest discover -s backend/tests -v
```

13 test; metin/PDF işleme, ID/hash eşleşmesi, normalizasyon, indeksleri yeniden
yükleme, token sınırları, Unicode, filtreleme, debounce, yeniden adlandırma,
yazma sırasında değişme/silinme, disk kayıt hatası, sütun ekleme ve kurtarmayı
kapsar. Testler geçici veritabanı ve indeks klasörleri kullanır; klasör/link
kayıtlarının üretilmediğini de doğrular.

**Kalan kapsam:** LLM ile klasör/link önerileri ve ilgili dosya araması sonraki
adımdır. OCR yoktur; yalnızca görsel içeren PDF'den metin çıkarılmaz. İndeks
kaydı tek watcher süreci varsayar; thread kilitleri ayrı süreçleri koordine etmez.
