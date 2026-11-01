# Ortak item/event formatı

`mainType`, kaydın bir nesnenin durumunu mu yoksa gerçekleşen bir eylemi mi
temsil ettiğini belirtir. `itemId`, **hangi nesne** olduğunu belirler.
Aynı Medium yazısı yeniden alındığında kimliği değişmez; farklı yazılar farklı
kimlikler alır. Replace, bütün Medium kayıtlarını tek satıra indirgemek anlamına
gelmez. Backend daha sonra sadece **aynı itemId** ile eşleşen item'ı güncelleyecek.

## Alanlar

| Alan | Anlamı |
| --- | --- |
| `schemaVersion` | Ortak format sürümü; mevcut geliştirme şeması `1`. |
| `id` | Her capture için yeni UUID v4. Aynı kaydı yeniden gönderirken korunur. |
| `itemId` | Kaynak kimliğinin SHA-256 özeti. Item'larda zorunlu; kaynağı belli olmayan event'lerde `null`. |
| `mainType` | Yalnızca `item` veya `event`. |
| `adapter` | `youtube`, `gmail`, `google_docs`, `medium`, `arxiv`, `trello`, `github`. |
| `type` | Capture/eylem türü: örneğin `article_viewed`, `watch_later_saved`. |
| `occurredAt` | Capture/eylem kaydının UTC ISO zamanı. |
| `url` | Capture'ın gerçekleştiği sayfa URL'si. |
| `title` | Sayfa başlığı. Kaynağın özel başlığı ayrıca payload'da bulunabilir. |
| `data` | Video, e-posta, doküman, yazı veya paper'a özel alanlar. |

`id` ile `itemId` farklıdır. Aynı yazının iki capture'ı yeni `id` alır ama aynı
`itemId` taşır. Bu ayrım, ileride gönderim tekrarlarını ve item güncellemelerini
ayrı ele almayı sağlar. `itemId`, içerik hash'i değildir: başlık/metin değişince
item kimliği değişmez.

## Hash hesabı

```js
itemId = SHA256(adapter + ":" + sourceId);
```

Tam SHA-256 sonucu, 64 karakterli küçük harf hex olarak tutulur. Adapter öneki
farklı sitelerde aynı source ID'nin çakışmasını önler. Birden fazla bileşenden
oluşan source ID, ayraç belirsizliği olmaması için `JSON.stringify([...])` ile
kurulur. URL'deki takip/query parametreleri hash'e katılmaz.

| Capture | mainType | Hash'te kullanılan kaynak |
| --- | --- | --- |
| YouTube playlist/Watch later ekleme | event | Video ID; event video item'ına referans verir. |
| Gmail Send tıklaması | event | Henüz kalıcı message ID yok; `itemId: null`. |
| Görüntülenen Gmail mesajı | item | Küçük harf hesap e-postası + mesaj ID. |
| Google Docs snapshot | item | Document ID + tab ID; URL'de tab yoksa `null` tab bağlamı. |
| Medium yazısı | item | Küçük harf article ID. Slug veya başlık değişikliği kimliği değiştirmez. |
| GitHub README | item | Numeric repository ID; owner/name değişince de aynı. |
| Trello board | item | Native board ID; listeler ve kartlar aynı payload'da. |
| arXiv abstract sayfası | item | Küçük harf paper ID, `v1`/`v2` sürüm son eki çıkarılmış olarak. |

Google Docs ayrı tab'larda ayrı metin snapshot'ları aldığı için bunlar ayrı
item kimliği taşır. URL'de tab bulunmayan bağlam ile açıkça tab belirtilen bağlam
ayrıdır. arXiv yeni sürümü aynı paper item'ını güncellemeye adaydır; payload'ın
`paperId` alanında görüntülenen sürüm korunur.

Gmail mesaj kimlikleri hesapla birlikte hash'lenir. Aktif hesap veya message ID
bulunamazsa item capture uyarıyla atlanır; kararsız bir kimlik üretilmez.

## Ortak API

```js
const item = await SecondBrainEvents.createItem({
  adapter: "medium",
  sourceId: "524043a1eaf5",
  type: "article_viewed",
  data: { articleId: "524043a1eaf5", title: "Yazı", content: "Metin" },
});

const videoId = "abcdefghijk";
const event = SecondBrainEvents.createEvent({
  mainType: "event",
  adapter: "youtube",
  type: "watch_later_saved",
  itemId: await SecondBrainEvents.createItemId("youtube", videoId),
  data: { videoId, playlistName: "Watch later" },
});
```

`createItem()` kaynak hash'ini hesaplar ve ortak kaydı doğrular. `createEvent()`
senkron kalır; event'lere isteğe bağlı item referansı verilebilir. Item'larda
boş itemId kabul edilmez. Payload hash beklenmeden önce kopyalanır; çağıran kodun
bu sırada veriyi değiştirmesi snapshot'ı değiştirmez.

## Değişen dosyalar

- `browser_extension/shared/events.js`: `mainType`, `itemId`, strict doğrulama,
  `createItemId()` ve `createItem()`.
- Yedi adapter'ın `content.js` dosyaları: ortak wrapper ve kaynak kimliği seçimi.
- `browser_extension/tests/`: gerçek ortak API ile adapter testleri, hash hesabı,
  aynı/farklı kaynak ayrımı, yeni occurrence ID ve arXiv sürüm kimliği kontrolleri.
- README ve adapter TESTING dosyaları: yeni wrapper/payload örnekleri.

Kod yalnızca ortak kayıt oluşturup konsola yazdırır. Python'da replace/add,
kalıcı item depolaması ve transport uygulanmamıştır. Gelecekte event'leri sadece
itemId aynı diye silmek yanlış olur; aynı video için iki ayrı kaydetme eylemi
iki ayrı event olabilir. Aynı event yeniden gönderilirse mevcut `id` korunmalıdır.

Test: `npm test --prefix browser_extension` — 67 test geçer.
