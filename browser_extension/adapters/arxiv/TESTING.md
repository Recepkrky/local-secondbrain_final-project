> HTTP teslimi eklendi: bu belgedeki konsol kontrollerine ek olarak kayıtlar kalıcı kuyruğa gönderilir. Sunucuyu başlatıp endpoint ayarlamak için [entegrasyon notlarına](../../../md_files/07_BROWSER_HTTP_DATABASE_AI.md) bakın. Eski “console-only / transport yok” ifadeleri önceki test aşamasına aittir.

# arXiv adapter'ı

`https://arxiv.org/abs/<paper-id>` sayfası görüntülenirken makalenin başlığı ve
abstract metni sekmenin konsoluna yazılır. Yeni bir özet üretilmez; sayfadaki
abstract alınır. PDF ve HTML tam-metin sayfaları bu aşamada izlenmez.

## Çalıştırma

1. `chrome://extensions` içinde uzantıyı yenileyin.
2. Seçeneklerde **arXiv** açık olsun; arXiv site erişimine izin verin.
3. Abstract sayfasını yenileyin ve F12 → Console açın. `Info` açık,
   **Selected context only** kapalı olsun.

Beklenen mesajlar:

```text
[Second Brain][arXiv] Adapter loaded.
[Second Brain][arXiv] Adapter enabled.
[Second Brain][arXiv] Paper viewed
```

Örnek payload:

```js
{
  schemaVersion: 1,
  id: "benzersiz-capture-uuid-v4",
  itemId: "a".repeat(64), // Örnek SHA-256; gerçek değer kaynaktan hesaplanır
  mainType: "item",
  adapter: "arxiv",
  type: "paper_viewed",
  occurredAt: "2026-10-14T12:00:00.000Z",
  url: "olayın gerçekleştiği sayfanın URL'si",
  title: "Sayfa başlığı",
  data: {
    paperId: "1706.03762v7",
    url: "https://arxiv.org/abs/1706.03762v7",
    title: "Attention Is All You Need",
    abstract: "Sayfanın abstract metni"
  }
}
```

Aynı sayfada kaydırma ve sekmeye geri dönme tekrar log üretmez. Başka bir paper
veya sürüme geçmek yeni capture başlatır. Arka plandaki sekmede capture yapılmaz;
sekme görünür olduğunda kontrol edilir. Adapter kapalıyken log oluşmaz.

## Dosyalar ve kod

`selectors.js` canlı abstract sayfasında doğrulanan alanları tutar:

- `h1.title`: makale başlığı.
- `blockquote.abstract`: makale özeti.
- `.descriptor`: `Title:` ve `Abstract:` etiketleri.
- `meta[name="citation_title"]` ve `meta[name="citation_abstract"]`: kaynak metin.

`content.js`, yalnızca geçerli `/abs/` sayfalarını kabul eder. Modern numaralar,
sürüm son ekleri (`v7`) ve eski kategori tabanlı ID'ler (`hep-th/9901001`)
desteklenir. `/pdf/`, `/html/`, `/list/` ve farklı siteler atlanır.

Başlık ve abstract DOM alanlarının ikisi de hazır olmalıdır. Metin için önce
citation metadata kullanılır; böylece MathJax'ın dönüştürdüğü formüller yerine
kaynak TeX metni korunabilir. Metadata yoksa DOM öğesi kopyalanır, yalnızca
`.descriptor` etiketleri kopyadan çıkarılır. Gerçek sayfa değiştirilmez.
Boş başlık veya abstract loglanmaz; yükleme tamamlanana kadar beklenir.

Bir saniyelik kontrol ve görünürlük/navigasyon listener'ları yeni görüntülemeyi
yakalar. Ayarlar okunduktan sonra sayfa bağlamı yeniden kontrol edilir; eski
sayfanın sonucu yeni paper için yazılmaz. Başarılı capture bir ziyaret sırasında
bir kez yapılır. Transport ve kuyruk kullanılmaz; ek HTTP isteği yapılmaz.

`shared/adapters.js` içine varsayılan açık `arxiv` kaydı, `manifest.json` içine
arXiv `/abs/*` izinleri eklendi. Seçenekler sayfası checkbox'ı otomatik oluşturur.
`arxiv.org` ve `www.arxiv.org` HTTPS origin'leri desteklenir.

## Doğrulama

```bash
npm test --prefix browser_extension
```

47 test geçer. arXiv testleri kaynak metadata, DOM fallback, etiket temizleme,
ID/sürüm doğrulaması, boş/yüklenmemiş abstract, kapalı adapter, görünmeyen sekme,
navigasyon ve tekrar önlemeyi kontrol eder.

Açık gerçek `/abs/2610.13949` sayfasında aynı extraction helper'ıyla başlık ve
1.259 karakter abstract alındı. Geçici Chrome profilindeki yapay sayfada gerçek
script yüklemesi, fallback metin çıkarımı, tekrar önleme ve PDF sayfasına geçince
capture yapılmaması kontrol edildi.

Sayfa örneği: [arXiv abstract sayfası](https://arxiv.org/abs/1706.03762).


Güncel ortak kayıt formatı ve stabil kimlik kuralları:
[03_ITEM_EVENT_SCHEMA.md](../../../md_files/03_ITEM_EVENT_SCHEMA.md).
Siteye özel alanlar artık ortak kaydın `data` alanındadır.
