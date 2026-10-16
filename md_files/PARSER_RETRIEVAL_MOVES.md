# Parser, kaynak konumu, retrieval ve taşıma entegrasyonu

Bu çalışma `hakan` dalında yapıldı. Recep'in `parsers/base.py`, PDF/DOCX/image/OCR
parser'ları, Markdown/text okuma yaklaşımı, arama CLI akışı ve hash tabanlı taşıma
fikri incelenerek mevcut tasarıma uyarlandı. Tam indeksleyici veya SQLite Store
kopyalanmadı. BGE, SQLAlchemy, Watchdog debounce, işlem-içi hash kontrolleri ve
iki FAISS indeksi korunur. Chunk metni ve vektörler SQLite'a eklenmez.

## Parser

Yeni paket `backend/parser/`:

- `base.py`: ortak `Document`, `Section`, `ParseError` ve heading builder.
- `text.py`: TXT decoding ve Markdown section'ları. Pipeline bu hafif okuyucuları
  doğrudan çağırır; diğer formatları `parse_document()` üzerinden işler.
- `pdf.py`: PyMuPDF ile sayfa numarasını koruyan çıkarım ve taranmış sayfaya OCR.
- `docx.py`: heading/paragraf/tablo sırasını koruyan Word okuyucu.
- `image.py`, `ocr.py`: EXIF düzeltme, boyut sınırı, lazy RapidOCR/ONNX ve release.

Recep'ten farklı olarak kısa ama geçerli PDF metni atılmaz. OCR sonucu boşsa
mevcut kısa metin korunur. Heading-only section'lar kaybolmaz, Markdown fence'in
karakteri/uzunluğu kontrol edilir, eşit metinli ayrı DOCX hücreleri silinmez.
Import yolları `backend.parser` olur; PDF/DOCX/OCR bağımlılıkları ihtiyaç anında
yüklenir. Genel model/parser ayar sürümleme veya rebuild sistemi eklenmedi.

## Metadata ve chunking

`Chunk` tablosuna nullable `page`, `heading`, `section_index`, `start_char`,
`end_char` eklendi. Karakter aralığı parser'ın ürettiği ilgili section metnine
aittir; orijinal PDF/ZIP dosyasındaki byte konumu değildir. `page` 1'den başlar.

```python
Section(text="Install\nRun the command", heading="Install")
# Chunk: section_index=0, start_char=0, end_char=23, heading="Install"
```

`chunk_text()` public API'si korunur. Yeni `chunk_spans()` BGE token sınırlarına
uyan karakter aralıkları üretir; `chunk_document()` her section'ı ayrı parçalar.
PDF sayfaları veya heading section'ları arasında chunk örtüşmesi yapılmaz.
Dosya vektörü bütün chunk vektörlerinin normalize ortalaması olarak kalır.

`initialize_database()` eski SQLite dosyalarına sadece eksik kolonları ekler.
Kaynak offset'i bulunmayan eski indexed kayıtlar `pending` yapılır; watcher'ın
mevcut recover/requeue akışı bunları günceller. Bu, sadece yeni metadata için
bir geçiştir; genel settings/rebuild özelliği değildir. Kayıtlar drop edilmez.
Kullanıcının elle tuttuğu `database/test/main.py` diagram modelleri de güncellendi.
Varsayılan DB yolu çalışma dizininden bağımsız proje kökündeki `my_database.db`dir.

## Retrieval

Recep'teki CLI ve source location gösterimi uyarlanarak `backend/embedding/search.py`
eklendi. SQLite'taki text/vector BLOB'larına dayanan Recep Store kullanılmaz.

1. Yayınlanmış FAISS snapshot'ı yüklenir; BGE query instruction ile sorgu vektörü
   üretilir. İndekslemeye ait passage'lara bu instruction eklenmez.
2. `chunks` modu chunk indeksini; `files` modu dosya indeksini sorgular.
3. SQLite'ta `indexed` durumu, hash ve manifest chunk ID'leri doğrulanır.
4. Kaynak dosya RAM'e parse edilir. Hash önce/sonra kontrol edilir.
5. `section_index` + karakter aralığıyla tam passage alınır; page/heading eşleşmesi
   kontrol edilir. Kaynak değişmiş/silinmişse sonuç atlanır ve uyarı gösterilir.
6. File modunda aynı dosyanın query'ye en benzer destekleyici chunk'ı gösterilir.

```bash
python -m backend.embedding.search "Docker containers" -k 5
python -m backend.embedding.search "Docker containers" --mode files
```

Sonuç API'si `SearchResult` verir: score, file_id, chunk_id, chunk_index, path,
text, page, heading. `location` özelliği `report.pdf › p.2` gibi bir kaynak konumu
üretir. İki modun skorları kendi indekslerindeki cosine benzerlikleridir; file
modundaki score destekleyici chunk'ın değil dosya vektörünün skorudur.

Sonuç adayı sayısı sınırlıdır; çok sayıda eski/geçersiz üst sonuç varsa k'dan az
sonuç dönebilir. Text metadata-only tasarım nedeniyle arama sırasında kaynak
okuması gerektirir; taranmış PDF/görsel için OCR tekrar çalışabilir. LLM yanıtı,
kalite değerlendirme paketi ve kalıcı text cache eklenmedi.

## Taşıma

`FilePipeline.move()` açık Watchdog move olayını kullanır. Destination hash'i,
eski kayıt ve aynı parser formatı eşleşiyorsa yalnızca `File.path` güncellenir:
file/chunk ID'leri, iki indeksteki vektörler, sanal klasör üyelikleri ve linkler
korunur. İndeksin manifestinde path tutulmadığından sırf taşıma için FAISS yeniden
kaydedilmez. İçerik veya uzantı değişirse dosya aynı ID ile yeniden işlenir.

Açık move olayı kaçırılmışsa `_adopt_missing()` hash'i aynı, eski yolu kaybolmuş,
indexed ve aynı uzantılı **tek** aday arar. Eski dosya hâlâ varsa kopya kabul edilir.
Birden fazla eşleşen kayıp kayıt varsa kimlik tahmini yapılmaz.

Handler, buffered move zincirlerini son path'e indirger. Delete/create çiftiyle
gelen taşımalarda önce mevcut destination'lar işlenir; eski kayıt hash ile
bulunmadan silinmez. Başlangıç recover akışı kayıp path'leri de kuyruğa verir.

Bu aşama tek mevcut `core` kökünü izlemeye devam eder. Çoklu fiziksel klasör
kaydı/roots tablosu ve ek kök politikaları eklenmedi.

## Kurulum ve Git

Kök README: venv kurulumu, model indirme, watcher, retrieval ve extension yükleme.
`backend/requirements.txt`: PyMuPDF, Pillow, python-docx, RapidOCR ve ONNX Runtime.
Embedding runtime hâlâ Sentence Transformers/PyTorch'tur; ONNX yalnızca OCR içindir.

`.gitignore` modelleri, SQLite/FAISS verisini, user input klasörlerini, cache,
sanal ortam ve yerel secrets dosyalarını dışlar. Önceden takip edilen model,
database ve watched örnek dosyaları Git index'inden çıkarılır; diskte bırakılır.
Geçmiş commit'lerdeki büyük dosyalar silinmez; Git geçmişi yeniden yazılmaz.

## Doğrulama

31 backend testi geçti. Geçici SQLite/FAISS dizinleri ve gerçek yerel BGE ile
indeksleme, iki modda retrieval, PDF sayfa/Markdown heading konumları, değişmiş
ve silinmiş kaynağı atlama, SQLite migration, kopya/taşıma ayrımı, overwrite,
move zinciri, yeniden oluşturulan ara path ve taşıma sırasında değişim test edildi.

Parser testleri TXT encoding/binary, Markdown fence, DOCX heading/tablo, kısa PDF
sayfası, boş/şifreli/bozuk PDF, OCR yönlendirmesi ve görsel boyut kontrolünü kapsar.
Ek olarak RapidOCR gerçekten çalıştırılıp üretilen bir görselden "Docker containers
package applications." metni alındı. CLI ayrı Python process'inde geçici indeks
üzerinde çalıştırılıp heading ve passage çıktısı doğrulandı.
