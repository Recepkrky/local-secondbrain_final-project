> HTTP teslimi eklendi: bu belgedeki konsol kontrollerine ek olarak kayıtlar kalıcı kuyruğa gönderilir. Sunucuyu başlatıp endpoint ayarlamak için [entegrasyon notlarına](../../../md_files/07_BROWSER_HTTP_DATABASE_AI.md) bakın. Eski “console-only / transport yok” ifadeleri önceki test aşamasına aittir.

# Google Docs adapter'ı

Doküman görüntülenirken başlık ve **kaydedilmiş düz metin** Google Docs sekmesinin
konsoluna yazılır. Canvas içeriği kazınmaz; onaylanan plain-text export kullanılır.
Backend, transport ve kuyruk bu aşamada kullanılmaz.

## Çalıştırma

1. `chrome://extensions` içinde Second Brain uzantısını yenileyin.
2. Seçeneklerde yeni **Google Docs** anahtarının açık olduğunu kontrol edin.
3. Uzantının `docs.google.com` site erişimine izin verin ve doküman sekmesini yenileyin.
4. F12 → **Console** açın. `Info` açık, **Selected context only** kapalı olsun.

Başlangıç ve çıktı mesajları:

```text
[Second Brain][Google Docs] Adapter loaded (saved-text export).
[Second Brain][Google Docs] Adapter enabled.
[Second Brain][Google Docs] Document viewed
```

Çıktı nesnesi:

```js
{
  schemaVersion: 1,
  id: "benzersiz-capture-uuid-v4",
  itemId: "a".repeat(64), // Örnek SHA-256; gerçek değer kaynaktan hesaplanır
  mainType: "item",
  adapter: "google_docs",
  type: "document_viewed",
  occurredAt: "2026-10-14T12:00:00.000Z",
  url: "olayın gerçekleştiği sayfanın URL'si",
  title: "Sayfa başlığı",
  data: {
    documentId: "dokuman-id",
    tabId: "t.0", // URL'de tab yoksa null
    title: "Doküman başlığı",
    content: "İlk satır\nİkinci satır",
    source: "saved_text_export",
    documentUrl: "https://docs.google.com/document/d/dokuman-id/edit"
  }
}
```

## Manuel kontroller

- Uzun bir doküman açın. Çıktı yalnızca ekrandaki sayfanın değil, export'un
  döndürdüğü metnin tamamını içermelidir.
- Aynı dokümanda kaydırın: tekrar export/log oluşmamalıdır.
- URL'deki doküman tab'ı değişirse yeni tab için yeni snapshot alınmalıdır.
  Yalnızca heading/hash değişikliği tekrar export başlatmaz.
- Başka bir dokümana geçin. Eski isteğin sonucu yeni doküman için yazılmamalıdır.
- Arka plandaki sekmede yeni export başlatılmaz; sekmeye döndüğünüzde kontrol edilir.
- Adapter kapalıyken yeni snapshot alınmamalıdır. Açtıktan sonra sekmeyi yenileyin.
- Başlangıç mesajı yoksa uzantı ve sekme yenilemeyi, site erişimini ve Console
  filtresini kontrol edin.

Başarılı capture, doküman/tab ziyareti başına bir kez yapılır. Canlı düzenleme
izleyicisi değildir; yeni düzenlemeleri almak için kaydedildikten sonra sekmeyi
yenileyin. Henüz Google'a kaydedilmemiş değişiklikler export'ta bulunmayabilir.
`title` dosya adıdır; içerikteki heading'leri ayrıca yapılandırılmış alanlara ayırmaz.
Resimler, biçimlendirme ve yorumlar ayrıca çıkarılmaz. Çok tab'lı belgelerde
URL'deki `tab` parametresi export'a aktarılır; bu aşamada tüm tab'lar birleştirilmez.

## Dosyalar ve önemli noktalar

- `selectors.js`: başlık için `.docs-title-input`, hazır editör için
  `.kix-appview-editor` selector'larını tutar.
- `content.js`: doküman kimliği, tab ve hesap bağlamını URL'den çıkarır;
  `.../document/d/<id>/export?format=txt` adresini kurar. `tab` ve `authuser`
  parametreleri korunur; `/document/u/<hesap>/d/<id>/edit` de desteklenir.
- `shared/adapters.js`: `google_docs` kaydı ve script yükleme sırası eklendi.
  Mevcut seçenekler sayfası kayıt listesinden otomatik olarak checkbox oluşturur.
  Yeni adapter mevcut ayarlara varsayılan açık olarak eklenir.
- `manifest.json`: `https://docs.google.com/document/*` host izni eklendi.
- `tests/google-docs.test.js`: yeni adapter testleri. Test runner ve worker'ın
  adapter listesi kontrolü de güncellendi.

İstek `credentials: "same-origin"` kullanır. İlk Docs isteğine oturum bilgileri
eklenir; imzalı `googleusercontent.com` yönlendirmesinde cookie gönderilmez.
Gerçek sayfadaki export, `credentials: "include"` ile CORS hatası verirken
`same-origin` ile başarılı dönmüştür. Ek download-host izinleri gerekmez.

Yanıt HTTP başarısı ve `text/plain` içerik türü açısından kontrol edilir. Login
ve HTML hata sayfaları doküman içeriği diye loglanmaz. İsteğin 20 saniyelik zaman
sınırı vardır; erişim/export hatası konsola yazılır ve aynı bağlamda sürekli
tekrarlanmaz. Tekrar denemek için sekmeyi yenileyin. Kaynak veya tab değişirse
bekleyen istek iptal edilir; sonuç yazılmadan önce güncel bağlam, görünürlük ve
adapter ayarı yeniden kontrol edilir.

Bir saniyelik kontrol, `history.pushState` ile yapılan tab geçişlerini de yakalar.
Kontrol aynı doküman için her saniye export yapmaz. Metin kalıcı depolamaya
kaydedilmez; console çıktısı dışında uzun süreli bir içerik önbelleği tutulmaz.

## Doğrulama

```bash
npm test --prefix browser_extension
```

36 test geçer. Yeni testler export URL'sini, hesap/tab seçimini, cookie modunu,
satır sonlarını, tekrar önlemeyi, kapalı/gizli sekmeyi, navigasyonda eski sonucu
atmayı ve HTML yanıtının reddedilmesini kapsar.

Açık gerçek dokümanda export HTTP 200 ile 8.728 karakter döndürmüştür. Ayrıca
geçici Chrome profilinde yapay doküman ve download yönlendirmesi kullanılarak
content-script yüklemesi, başlık/metin çıkarımı ve tekrar önleme doğrulanmıştır.
Gmail ve YouTube Chrome kontrolleri de aynı testte geçmiştir.


Güncel ortak kayıt formatı ve stabil kimlik kuralları:
[03_ITEM_EVENT_SCHEMA.md](../../../md_files/03_ITEM_EVENT_SCHEMA.md).
Siteye özel alanlar artık ortak kaydın `data` alanındadır.
