> HTTP teslimi eklendi: bu belgedeki konsol kontrollerine ek olarak kayıtlar kalıcı kuyruğa gönderilir. Sunucuyu başlatıp endpoint ayarlamak için [entegrasyon notlarına](../../../md_files/07_BROWSER_HTTP_DATABASE_AI.md) bakın. Eski “console-only / transport yok” ifadeleri önceki test aşamasına aittir.

# Medium adapter'ı

Görüntülenen, erişime açık yazının metni Medium sekmesinin konsoluna yazılır.
Üyelik/kayıt duvarıyla kesilmiş yazıların önizleme metni bile alınmaz. Backend
ve kuyruk kullanılmaz.

## Çalıştırma

1. `chrome://extensions` içinde uzantıyı yenileyin.
2. Seçeneklerde **Medium** açık olsun; Medium site erişimine izin verin.
3. Medium sekmelerini yenileyin. F12 → Console açın; `Info` açık,
   **Selected context only** kapalı olsun.
4. Normal yazı sekmesine geçin. Sayfa yapısı yaklaşık 2 saniye sabit kaldıktan
   sonra `[Second Brain][Medium] Article viewed` beklenir.
5. Kesilmiş yazı sekmesine geçin. Sadece
   `[Second Brain][Medium] Restricted article skipped.` beklenir.

Başlangıçta `Adapter loaded` ve `Adapter enabled` mesajları görünür.

Örnek çıktı:

```js
{
  schemaVersion: 1,
  id: "benzersiz-capture-uuid-v4",
  itemId: "a".repeat(64), // Örnek SHA-256; gerçek değer kaynaktan hesaplanır
  mainType: "item",
  adapter: "medium",
  type: "article_viewed",
  occurredAt: "2026-10-14T12:00:00.000Z",
  url: "olayın gerçekleştiği sayfanın URL'si",
  title: "Sayfa başlığı",
  data: {
    articleId: "524043a1eaf5",
    title: "Yazının başlığı",
    content: "İlk paragraf\n\nİkinci paragraf",
    url: "https://medium.com/@author/yazi-524043a1eaf5"
  }
}
```

Kaydırmak aynı yazıyı tekrar loglamaz. Başka bir yazıya gitmek yeni capture
başlatır. Arka plandaki sekmede capture yapılmaz; sekme görünür olunca kontrol
edilir. Ana sayfa, profil ve öneri kartları capture edilmez.

## Selector'lar ve kod

`selectors.js`, canlı iki sekmede incelenen işaretleri tutar:

- `article [data-testid="storyTitle"]`: ana yazının başlığı.
- Başlığın bulunduğu `section` içindeki `[data-selectable-paragraph]`: paragraf,
  ara başlık, liste maddesi, görsel açıklaması ve kod metni.
- `[data-dd-action-name*="post_regwall"]`: kesilmiş yazıdaki kayıt duvarı.
  Bu öğe ana `article` dışında olduğundan tüm dokümanda kontrol edilir.
- `post_paywall`, paywall/regwall test ID'leri ve belirli tam-yazı erişim
  başlıkları ek kontrol olarak kullanılır.

`content.js`, önce URL'deki 12 karakterli yazı kimliğini ve ana başlığı kontrol
eder. Kayıt/üyelik duvarını **gövde metnini okumadan önce** arar. Sadece
`Member-only story` etiketi veya yazarın `Subscribe` düğmesi yazıyı engellemez;
üyenin erişebildiği tam yazı alınabilir.

500 ms'lik kontrol, SPA navigasyonlarını da yakalar. Başlık ve paragraf sayısı
2 saniye sabit kaldıktan sonra ayarlar ve duvar yeniden kontrol edilir, metin
çıkarılır ve tek log yazılır. Bu bekleme, sayfa yüklenirken sonradan eklenen
duvarın yakalanmasına yardımcı olur. Yeni veya değişmiş Medium duvar yapıları
selector güncellemesi gerektirebilir; tüm olası site sürümleri garanti edilmez.

Metin yalnızca ana yazı bölümünden okunur; menüler, yazar abonelik formu,
yorumlar ve önerilen yazılar eklenmez. Başlık ayrı alana yazılır. Kod bloklarının
satır sonları korunur. İç içe paragraf işaretleri tekrar eklenmez; görünmeyen
öğeler atlanır. Kapalı adapter gövde metnini çıkarmaz.

`shared/adapters.js` ve `manifest.json` Medium kaydı/izinleriyle güncellendi.
Seçeneklerdeki Medium checkbox'ı mevcut kayıt listesinden otomatik oluşur ve
varsayılan açıktır. `medium.com` ve `www.medium.com` desteklenir; özel domain'ler
ve diğer Medium subdomain'leri bu aşamada eklenmemiştir.

## Testler

```bash
npm test --prefix browser_extension
```

42 test geçer. Medium testleri normal içerik/kod çıkarımını, tekrar önlemeyi,
kayıt duvarında sıfır gövde okumasını, sonradan gelen duvarı, sıradan abonelik
butonunu, kapalı adapter'ı, görünmeyen sekmeyi ve yazı navigasyonunu kapsar.

Açık gerçek sekmelerde aynı extraction helper'larıyla doğrulama:

- Normal JavaScript yazısı: engelli değil; 10.604 karakter içerik çıktı.
- Üyelik isteyen yazı: engelli; payload oluşmadı.

Geçici Chrome profilinde yapay normal/kesilmiş yazılarla gerçek content-script
yüklemesi ve konsol çıktısı da doğrulandı. Mevcut YouTube, Gmail ve Google Docs
Chrome kontrolleri aynı testte geçti.


Güncel ortak kayıt formatı ve stabil kimlik kuralları:
[03_ITEM_EVENT_SCHEMA.md](../../../md_files/03_ITEM_EVENT_SCHEMA.md).
Siteye özel alanlar artık ortak kaydın `data` alanındadır.
