# macOS düzeltmeleri

`main`'in 17 Ekim hâli (`80b6d51`) 20 Ekim'de bir MacBook (M2, macOS 14) üzerinde
test edildi. Watcher ve testler Mac'te beş sorun çıkardı. Bu not her sorunu, nedenini,
düzeltmesini ve kanıtını anlatır. Düzeltmelerin hiçbiri Linux'taki davranışı bozmaz:
Linux'ta ya aynı kalır ya da orada da işe yarar.

| # | Sorun | Belirti | Düzeltme | Linux'a etkisi |
| --- | --- | --- | --- | --- |
| 1 | Testlerde `/var` symlink'i | 31 testten 6'sı kalıyor | Geçici klasör `resolve()` ediliyor | Yok |
| 2 | Klasör izlenen yerin dışına taşınınca (Çöp) | Dosyaların kayıtları kalıyor | Klasör silme olayında altındaki kayıtlar siliniyor | Aynı sorun Linux'ta da vardı, orada da düzelir |
| 3 | Sadece harf büyüklüğü değişen yeniden adlandırma | Aynı dosya için iki kayıt, aramada iki sonuç | Diskteki gerçek yazım `F_GETPATH` ile alınıyor | Yok (`F_GETPATH` sadece macOS'ta var) |
| 4 | Açılışta dosya başına 2 sn bekleme | 12 dosya 43.7 sn | Bekleme dosyanın son değişikliğinden itibaren sayılıyor | Linux'ta da hızlanır |
| 5 | PyTorch + faiss-cpu aynı süreçte | Segfault (çıkış kodu 139) | Embedding ONNX Runtime ile, PyTorch yok | Kurulum küçülür; hız ölçülmeli |

Testler 31'den 38'e çıktı. Hepsi Mac'te `OMP_NUM_THREADS` olmadan geçiyor, sıfırdan
kurulan bir ortamda da. Harf büyüklüğüyle ilgili 4 test, harf ayırt eden disklerde
(Linux) kendiliğinden atlanır.

## 1. Testlerde `/var` → `/private/var`

macOS'ta `tempfile` geçici klasörü `/var/folders/...` olarak verir; `/var` ise
`/private/var`'a giden bir symlink'tir. Pipeline yolları `resolve()` ederek kaydettiği
için veritabanında `/private/var/...` duruyordu, testler ise `/var/...` ile karşılaştırıyordu.
Linux'ta `/tmp` symlink olmadığı için fark görünmüyordu.

```python
self.root: Path = Path(self.temporary.name).resolve()
```

## 2. Klasör izlenen yerin dışına taşınınca

watchdog 6.0.0'ın kaynağına göre (FSEvents ve inotify aynı): bir klasör izlenen ağacın
**içine** ya da **içinde** taşınınca içindeki her dosya için olay üretilir, ama **dışına**
taşınınca sadece klasör için tek bir `DirDeletedEvent` gelir. Finder'da Çöp'e atmak
(Cmd+Delete) tam olarak budur. Handler klasör olaylarını attığı için o dosyalar watcher
yeniden başlatılana kadar SQLite'ta ve iki FAISS indeksinde kalıyordu.

Düzeltme `customHandler.dispatch()` içinde: klasör silme olayında, veritabanında o klasörün
altındaki her yol için bir `FileDeletedEvent` sıraya alınır. Silme işini mevcut
`flush()` → `on_deleted()` yolu yapar.

`FilePipeline.paths_under()` önek karşılaştırmasını `LIKE` ile değil `substr()` ile yapar:
SQLite'ta `LIKE` büyük/küçük harf ayırt etmez ve `_` karakterini joker sayar. Böylece
`notes/` silinince `notes2/` içindeki dosyalar etkilenmez.

İzlenen kök klasörün kendisi silinirse altındaki bütün kayıtlar silinir; bu, açılıştaki
`recover()` davranışıyla aynıdır.

## 3. Sadece harf büyüklüğü değişen yeniden adlandırma

Mac diskleri varsayılan olarak büyük/küçük harf ayırt etmez. `notes.md` → `Notes.md`
yapıldıktan sonra `Path("notes.md").exists()` hâlâ `True` döner. `move()`, `_relocate()`,
`_adopt_missing()` ve handler'daki taşıma zinciri bunu "eski dosya hâlâ duruyor" diye
yorumluyordu: yeni bir kayıt açılıyor, dosya yeniden embed ediliyor ve aramada iki kez
çıkıyordu. Canlı testte `python_environments.md` → `Python_environments.md` sonrası
veritabanında iki satır kaldı, arama aynı metni aynı skorla (0.738) iki kez döndürdü.

`pipeline.py`'ye iki yardımcı eklendi:

- `disk_path(path)`: yolun diskte saklanan yazımı. macOS'ta `fcntl(F_GETPATH)` ile alınır;
  üst klasörlerin yazımını ve Unicode normalizasyonunu (`ö` için NFC/NFD) da düzeltir.
  Linux'ta `F_GETPATH` yoktur, `resolve()` ile aynıdır.
- `exists_as_spelled(path)`: `exists()`, ama sadece tam bu yazım diskte varsa `True`.
  Linux'ta `exists()` ile aynıdır.

`process()` ve `move()` dosyanın diskteki yazımıyla çalışır; "eski yol hâlâ var mı"
soruları `exists_as_spelled()` ile sorulur. Dosya id'si korunur, yeniden embed yapılmaz.
Watcher kapalıyken yapılan yeniden adlandırma da açılışta aynı şekilde sahiplenilir.

Not: bu düzeltmeden önce Mac'te oluşmuş çift kayıtlar kendiliğinden temizlenmez;
`my_database.db` ve `backend/embedding/indexes/` silinip yeniden indekslenmelidir.

## 4. Açılıştaki 2 saniyelik bekleme

`wait_for_stable_file()` her dosya için sessiz sürenin tamamını bekliyordu, dosyalar da
sırayla işlendiği için açılış dosya başına en az 2 sn sürüyordu. Artık sessiz süre dosyanın
son değişikliğinden itibaren sayılıyor:

```python
stable_since: float = monotonic() - max(0.0, time() - previous[3] / 1e9)
```

`previous[3]`, `st_ctime_ns`'dir. `mtime` değil `ctime` kullanılır: Finder kopyalarken
dosyanın eski `mtime` değerini korur, ama her yazma `ctime`'ı günceller. Yani hâlâ
yazılmakta olan bir dosya yine beklenir.

## 5. PyTorch yerine ONNX Runtime

PyTorch ve faiss-cpu ayrı ayrı OpenMP kütüphanesi (`libomp.dylib`) getirir. Mac'te ikisini
aynı süreçte kullanmak çöküyor: önce faiss yüklenirse ilk `encode`'da, önce torch
yüklenirse ilk FAISS aramasında segfault. Watcher, arama komutu ve testler ikisini birlikte
yükler. `OMP_NUM_THREADS=1` çökmeyi önler ama PyTorch'u yarı hıza düşürür ve iki OpenMP
yine aynı süreçte kalır.

`embedding/main.py`'deki `OnnxModel`, bge-small-en-v1.5'in resmî ONNX dosyasını
(sabit revizyon `5c38ec7c`) ONNX Runtime ve `tokenizers` ile çalıştırır: [CLS] pooling,
L2 normalizasyonu ve 512 token'da kesme, modelin sentence-transformers ayarlarıyla aynı.
Kodun geri kalanının kullandığı arayüz korunur: `load_model()`, `model.tokenizer`,
`max_seq_length`, `get_embedding_dimension()`, `encode()`. `chunk_spans()` karakter
konumlarını `transformers` yerine `tokenizers`'tan alır. Eksik model dosyaları
(`onnx/model.onnx`, `tokenizer.json`) ilk yüklemede `backend/models/bge-small-en-v1.5/`
içine bir kez indirilir.

Eşitlik, değiştirilmemiş `main` kodu ve sentence-transformers ile ayrı bir süreçte
karşılaştırıldı:

| Karşılaştırılan | Sonuç |
| --- | --- |
| 9 metin (Türkçe, emoji, kod, 1.382 token'lık uzun metin) ve 2 sorgu | cosine 1.0000000, en büyük fark 2.2e-07 |
| Tokenizer karakter konumları ve token sayıları | Aynı |
| `chunk_spans()`, 4 metin, 38 chunk | Aynı |
| sentence-transformers'ın kaydettiği ve Hugging Face'teki `tokenizer.json` | İkisiyle de aynı |

Bu yüzden mevcut veritabanları ve indeksler geçerli kalır, yeniden indeksleme gerekmez.
Bu ayrıca denendi: değiştirilmemiş `main` koduyla (PyTorch) oluşturulan bir indekste yeni
kodla yapılan aramalar doğru dosyaları döndürdü; `Python_environments.md` PyTorch'la yapılan
aramadaki skorla (0.738) geldi.

`requirements.txt`'te `sentence-transformers` (onunla gelen torch ve transformers) çıktı;
artık doğrudan kullanılan `tokenizers` ve `huggingface-hub` eklendi. `backend/script.py`
demosu `load_model()` kullanıyor (`python -m backend.script`). README'de model indirme
komutu değişti ve Mac için Python 3.12 notu eklendi (watchdog 6.0.0'ın 3.14 için hazır
paketi yok).

## Ölçümler (MacBook M2)

| Ne | Önce | Sonra |
| --- | --- | --- |
| Testler | 31, 6'sı kalıyor (PyTorch yüzünden `OMP_NUM_THREADS=1` ile) | 38, hepsi geçiyor (`OMP_NUM_THREADS` olmadan) |
| Watcher açılışı, 12 dosya | 43.7 sn (`OMP_NUM_THREADS=1` ile) | 3.6 sn |
| Sıfırdan kurulan ortam | 1.2 GB | 405 MB |
| Embedding, 387 token'lık chunk (`main`'in chunk boyutu) | PyTorch, 4 thread: 26.2 chunk/sn (FAISS ile aynı süreçte çöküyor) | ONNX: 15.2 chunk/sn |
| Embedding, 483 token'lık chunk | PyTorch, 4 thread: 18.5 chunk/sn; 1 thread (`OMP_NUM_THREADS=1`): 9.6 chunk/sn | ONNX: 11.4 chunk/sn |

ONNX, çalışabilen PyTorch'tan (4 thread) yaklaşık %40 yavaş. ONNX Runtime'ın BERT graf
optimizasyonu denendi, hız değişmedi (14.7 chunk/sn); bu birleştirmeleri model yüklenirken
zaten kendisi yapıyor. Fark sadece büyük klasörlerin ilk indekslemesinde hissedilir.

## Linux'ta yapılması gerekenler

Değişiklikler `recep` branch'inde (main'e alınınca `git pull` yeterli olur):

```bash
git fetch origin
git checkout recep
source backend/.venv/bin/activate
python -m pip install -r backend/requirements.txt
python -c "from backend.embedding.main import load_model; load_model()"   # ~133 MB, bir kez
python -m unittest discover -s backend/tests -v                           # 38 test, 4'ü skipped
```

Eski ortamda torch kurulu kalır ama artık yüklenmez; istenirse ortam sıfırdan kurulabilir.
Mevcut `backend/models/bge-small-en-v1.5/` klasörü kullanılmaya devam eder, içine sadece
`onnx/model.onnx` eklenir. ONNX'in Linux'taki hızını PyTorch ile karşılaştırmak iyi olur.

## Açık kalanlar

- İzlenen klasör hâlâ sabit `backend/fileTrack/core/`; birden fazla klasör seçme ve macOS
  arka plan servisi (launchd, Desktop/Documents erişim izni) henüz yok.
- `INDEXING_CHANGES.md` ve `PARSER_RETRIEVAL_MOVES.md` hâlâ PyTorch kurulumunu anlatıyor;
  bu notlar o günkü hâli gösterdiği için değiştirilmedi.
