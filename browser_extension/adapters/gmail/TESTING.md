> HTTP teslimi eklendi: bu belgedeki konsol kontrollerine ek olarak kayıtlar kalıcı kuyruğa gönderilir. Sunucuyu başlatıp endpoint ayarlamak için [entegrasyon notlarına](../../../md_files/07_BROWSER_HTTP_DATABASE_AI.md) bakın. Eski “console-only / transport yok” ifadeleri önceki test aşamasına aittir.

# Gmail adapter'ı

Bu aşamada veriler yalnızca Gmail sekmesinin konsoluna yazılır. Transport,
kuyruk ve backend kullanılmaz; eklerin içeriği okunmaz.

## Çalıştırma

1. `chrome://extensions` içinde Second Brain uzantısını yenileyin.
2. Seçeneklerde Gmail adapter'ının açık olduğunu kontrol edin.
3. Gmail sekmesini yenileyin. F12 → **Console** açın; `Info` seviyesi açık,
   **Selected context only** kapalı olsun.
4. Başlangıçta aşağıdaki mesajlar görünmelidir:

```text
[Second Brain][Gmail] Adapter loaded.
[Second Brain][Gmail] Adapter enabled.
```

Başlangıç mesajı yoksa doğru `browser_extension` klasörünün yüklendiğini ve
uzantının Gmail için site erişimi olduğunu kontrol edin. Uzantı güncellendikten
sonra Gmail sekmesini de yenilemek gerekir.

## Gönder düğmesi

Kendi test adresinize bir taslak hazırlayın. Konu, birkaç satır metin ve To/Cc/Bcc
alıcıları ekleyip **Send** düğmesine tıklayın. Beklenen örnek:

```js
{
  schemaVersion: 1,
  id: "benzersiz-capture-uuid-v4",
  itemId: null,
  mainType: "event",
  adapter: "gmail",
  type: "email_send_clicked",
  occurredAt: "2026-10-14T12:00:00.000Z",
  url: "olayın gerçekleştiği sayfanın URL'si",
  title: "Sayfa başlığı",
  data: {
    subject: "Test konusu",
    body: "Merhaba\nİkinci satır",
    to: [{ email: "to@example.com", name: "Alıcı" }],
    cc: [{ email: "cc@example.com", name: "" }],
    bcc: [{ email: "bcc@example.com", name: "" }]
  }
}
```

Konsol mesajı `[Second Brain][Gmail] Send clicked` ile başlar. Bu veri tıklama
anındaki taslaktır; Gmail'in gönderimi başarıyla tamamladığını ifade etmez.
Gmail doğrulama hatası verirse bile tıklama logu bulunabilir. Bu aşama doğrudan
Send düğmesini izler; Ctrl+Enter, zamanlanmış gönderim ve gönderim onay pencereleri
ayrı akış olarak uygulanmamıştır.

İki taslak açıp ikinci taslaktan gönderin. Çıktı sadece tıkladığınız taslağın
konusunu, gövdesini ve alıcılarını içermelidir. Alıcı girişindeki henüz chip'e
dönüşmemiş e-posta adresleri de alınır. Geçersiz veya yalnızca ad içeren girişler
e-posta adresi olarak çıkarılamaz.

## Gelen mesajı görüntüleme

Gelen kutusunda bir mesaj açın. Mesaj gövdesi ekran alanında görünür olduğunda
`[Second Brain][Gmail] Email viewed` beklenir:

```js
{
  schemaVersion: 1,
  id: "benzersiz-capture-uuid-v4",
  itemId: "a".repeat(64), // Örnek SHA-256; gerçek değer kaynaktan hesaplanır
  mainType: "item",
  adapter: "gmail",
  type: "email_viewed",
  occurredAt: "2026-10-14T12:00:00.000Z",
  url: "olayın gerçekleştiği sayfanın URL'si",
  title: "Sayfa başlığı",
  data: {
    messageId: "gmail-mesaj-kimliği",
    subject: "Mesaj konusu",
    sender: { email: "sender@example.com", name: "Gönderen" },
    recipients: [{ email: "me@example.com", name: "Ben" }],
    body: "Gelen mesajın düz metni"
  }
}
```

- Bir thread'deki her açılmış mesaj, görünür alana geldiğinde ayrı log üretir.
- Kapalı mesajlar ve ekran dışında kalan mesajlar henüz log üretmez.
- Aynı thread ziyareti sırasında DOM güncellemeleri veya kapatıp tekrar açma
  aynı mesajı yeniden yazdırmaz. Thread'den ayrılıp tekrar dönmek yeni ziyarettir.
- Arka plandaki Gmail sekmesinde mesaj gövdeleri loglanmaz. Sekmeye döndüğünüzde
  görünür mesajlar kontrol edilir.
- Gmail adapter'ını kapatınca yeni gönder/görüntüleme logları durmalıdır.
- Aktif Google hesabıyla aynı gönderici adresindeki mesajlar atlanır.

`recipients`, Gmail'in mesaj başlığında DOM'a koyduğu adreslerden alınır.
Arayüz ayrıntıları kapalıyken tüm To/Cc bilgileri DOM'da bulunmayabilir; alıcılar
bu yüzden gönderim çıktısındaki gibi To/Cc/Bcc olarak sınıflandırılmaz. Gelen
mesajlarda gizli Bcc adresleri çıkarılamaz. Gövde düz metindir; görünür imza ve
alıntı metinleri dahil olabilir. HTML, resimler ve dosya ekleri aktarılmaz.
Aktif hesap adresi bulunamazsa gelen mesaj item capture atlanır; kimlik hesap
ve mesaj ID'sinden oluşur. Farklı alias ile gönderilmiş kendi mesajını ayırt etme
filtresi eksik kalabilir.

## Dosyalar ve işleyiş

`selectors.js`, mevcut İngilizce Gmail arayüzünde Chrome DevTools MCP ile
incelenen selector'ları tutar. Modern alıcı chip'leri `[data-hovercard-id]`,
alıcı alanları `[name="to"]`, `[name="cc"]`, `[name="bcc"]` ile okunur.
Compose gövdesi `[contenteditable="true"][role="textbox"]` alanıdır.
Mesajlar `.adn`, mesaj gövdeleri `.a3s`, gönderici `.gD[email]`, başlıktaki
alıcılar `.g2[email]` üzerinden alınır.

`content.js` dokümana tek bir pasif capture click listener ekler. Send olayında
veriler Gmail'in kendi handler'ı taslağı temizlemeden önce kopyalanır. Gönderim
engellenmez veya değiştirilmez. `.M9` açık compose penceresini sınırlar;
`.ip` inline reply için alternatiftir. Inline reply selector'ı mevcut açık
compose penceresinde ayrıca doğrulanmamıştır.

`MutationObserver`, yeni mesajları ve açılma durumunu; `IntersectionObserver`,
mesajın görünür alana girmesini takip eder. Kontroller 150 ms aralıkla birleştirilir.
Gmail hash navigasyonunda thread bağlamı değişince tekrar önleme seti temizlenir
ve eski gövde observer'ları bırakılır. Compose query değişikliği thread'i yeni
ziyaret saymaz. Tekrarlanan script yüklemesi ikinci listener oluşturmaz.

Her log öncesinde adapter ayarı ortak runtime API'sinden kontrol edilir.
`SecondBrainEvents.sendEvent()` çağrılmaz.

## Doğrulama

```bash
npm test --prefix browser_extension
```

Node testleri gönderim snapshot'ını, To/Cc/Bcc çıkarımını, satır sonlarını,
görünürlük kontrollerini, kendi mesajını atlamayı, tekrar önlemeyi, navigasyonu,
kapalı adapter'ı ve ikinci script yüklemesini kontrol eder.

Ayrıca geçici Chrome profilinde yapay bir Gmail sayfasıyla gerçek content-script
yüklemesi, iki taslak arasında doğru pencere seçimi, Gmail gövdeyi temizlemeden
snapshot alınması, gelen mesaj çıkarımı ve tekrar önleme doğrulanmıştır.
Açık gerçek Gmail sayfasında taslak ve gelen mesaj çıkarımı da kontrol edilmiştir;
bu kontroller gerçek e-posta göndermez.


Güncel ortak kayıt formatı ve stabil kimlik kuralları:
[03_ITEM_EVENT_SCHEMA.md](../../../md_files/03_ITEM_EVENT_SCHEMA.md).
Siteye özel alanlar artık ortak kaydın `data` alanındadır.
