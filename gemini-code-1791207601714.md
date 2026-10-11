# Yerel Kişisel Yapay Zeka İkinci Beyin - 4 Haftalık Hızlandırılmış MVP Yol Haritası

## AI Asistan (Claude Code) Kullanım Stratejisi
*   **Arayüz ve İskelet:** Tauri, React ve FastAPI kurulumları ile aralarındaki HTTP haberleşmesi tamamen AI'a yazdırılacaktır.
*   **Ayrıştırma (Parsing) ve Betikler (Scripts):** `.pdf`, `.md` okuma ve işletim sistemi API'lerini (aktif pencereyi bulma) çağıran Python kodları tek prompt ile ürettirilecektir.
*   **İnsan Odak Noktası:** Geliştiriciler kod yazmaktan ziyade; mimariyi birleştirmeye, AI'ın ürettiği SQLite/FAISS bağlantılarındaki hataları ayıklamaya ve Context Builder (Bağlam Oluşturucu) algoritmalarının mantığını denetlemeye odaklanacaktır.

---

## Adım Adım 4 Haftalık Görev Dağılımı

### Adım 1: Temel Mimari, Dosya Takibi ve Vektörleştirme (Tahmini: 1. Hafta)
*   **Hedef:** Sistemin ayağa kalkması ve dosyaların okunup FAISS'e vektör olarak atılması[cite: 1, 2].
*   **Kişi 1 (Backend & macOS):** Claude Code yardımıyla FastAPI iskeletini ve SQLite veritabanı şemasını saniyeler içinde oluşturmak. Ardından macOS için `watchdog` (`FSEvents`) dosya takip servisini ve `.txt`, `.md`, `.pdf`, kod dosyası ayrıştırıcılarını (parsers) entegre etmek[cite: 2].
*   **Kişi 2 (Frontend & Linux):** Tauri + React (TypeScript) projesini ayağa kaldırıp "Second Brain Workspace"[cite: 2] arayüzünü kodlatmak. Eş zamanlı olarak Linux `watchdog` (`inotify`) servisini yazıp, `all-MiniLM-L6-v2` embedding modelini FAISS indeksine bağlamak[cite: 1, 2].

### Adım 2: Aktivite Toplayıcı ve Tarayıcı Eklentisi (Tahmini: 2. Hafta)
*   **Hedef:** Episodik Hafıza altyapısını kurarak kullanıcı eylemlerini kaydetmek[cite: 1, 2].
*   **Kişi 1 (Tarayıcı Eklentisi):** Claude Code'a URL, başlık ve zaman bilgisini dinleyip FastAPI'ye POST atan bir Chrome/Firefox eklentisi (manifest v3) yazdırtmak[cite: 2].
*   **Kişi 2 (İşletim Sistemi Takibi):** Linux (X11/Wayland) ve macOS (Quartz) için aktif pencereyi algılayan scriptleri AI'a yazdırtmak[cite: 2]. Toplanan ham verileri `Focus Span` yapılarına dönüştürüp SQLite'a basan algoritmik mantığı kurmak[cite: 1, 2].

### Adım 3: Bilgi Grafı ve Hibrit Arama (Tahmini: 3. Hafta)
*   **Hedef:** Verileri birbirine bağlamak ve sorgu yönlendiriciyi ayağa kaldırmak. *(Not: AI asistanlarının en çok halüsinasyon görebileceği, mantık hatalarına açık haftadır, testlere ağırlık verilmelidir).*
*   **Kişi 1 (Bilgi Grafı - Knowledge Graph):** Metinlerden varlık (entity) çıkarmak için SpaCy/GLiNER kurmak. NetworkX kullanarak belgeler ve projeler arası ilişkileri (`part_of`, `used_in` vb.) haritalandıran yapıyı AI ile entegre etmek[cite: 1, 2].
*   **Kişi 2 (Sorgu Yönlendirici ve Bağlam):** Gelen soruya göre Vektör, Graf veya Aktivite DB'sini seçecek kural tabanlı (Rule-based) Query Router'ı yazmak[cite: 1, 2]. Verileri birleştirip küçük dil modeline yedirilecek hale getiren "Context Builder" (Bağlam Oluşturucu) sınıfını kodlamak[cite: 2].

### Adım 4: Yerel LLM Entegrasyonu, UI Birleştirme ve Test (Tahmini: 4. Hafta)
*   **Hedef:** Dil modelini bağlamak, arayüzü canlandırmak ve sistemi teslimata hazır hale getirmek.
*   **Kişi 1 (LLM ve Backend):** Ollama'yı kurup 4-bit `Qwen3-1.7B` modelini indirmek[cite: 2]. FastAPI üzerinden Ollama'nın API'sine (11434 portu) Context Builder'dan çıkan promptları gönderen HTTP isteklerini yazmak[cite: 1, 2].
*   **Kişi 2 (Frontend ve Entegrasyon):** Tauri'deki yapay zeka sohbet (AI Chat) arayüzünü ve "Son Aktivite" zaman çizelgesini Backend API'sine bağlamak[cite: 2]. Claude Code ile arayüzdeki tasarım (CSS/Tailwind) hatalarını hızlıca gidermek.
*   **Ortak Görev (Son 3 Gün):** Sistemi uçtan uca test etmek (örneğin bir klasöre PDF atıp, "Bu PDF ne hakkında?" diye sormak). Gecikme sürelerini (latency) ölçmek ve Recall@K başarımlarını raporlamak[cite: 1].