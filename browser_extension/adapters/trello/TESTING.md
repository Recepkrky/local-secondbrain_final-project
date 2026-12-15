> HTTP teslimi eklendi: bu belgedeki konsol kontrollerine ek olarak kayıtlar kalıcı kuyruğa gönderilir. Sunucuyu başlatıp endpoint ayarlamak için [entegrasyon notlarına](../../../md_files/07_BROWSER_HTTP_DATABASE_AI.md) bakın. Eski “console-only / transport yok” ifadeleri önceki test aşamasına aittir.

# Trello board adapter'ı

Görüntülenen board, JSON export üzerinden **tek item** olarak alınır ve Trello
sekmesinin konsoluna yazılır. Listeler ve kartlar bu item'ın `data` alanında
bulunur. Kart başına ayrı item/event oluşturulmaz.

## Çalıştırma

1. `chrome://extensions` içinde uzantıyı yenileyin.
2. Seçeneklerde **Trello** açık olsun; Trello site erişimini etkinleştirin.
3. Kart penceresini kapatıp `/b/<shortLink>/<board-name>` board sayfasına dönün
   ve sekmeyi yenileyin. Başlangıç URL'si `/c/...` ise board adapter'ı yüklenmez.
4. F12 → Console açın; `Info` açık, **Selected context only** kapalı olsun.

```text
[Second Brain][Trello] Adapter loaded (board JSON export).
[Second Brain][Trello] Adapter enabled.
[Second Brain][Trello] Board viewed
```

Örnek yapı:

```js
{
  schemaVersion: 1,
  id: "bu-capture-icin-yeni-uuid-v4",
  itemId: "a".repeat(64), // Gerçekte SHA256("trello:" + boardId)
  mainType: "item",
  adapter: "trello",
  type: "board_viewed",
  occurredAt: "2026-10-14T12:00:00.000Z",
  url: "https://trello.com/b/AbCd1234/board-name",
  title: "Board name | Trello",
  data: {
    boardId: "board-native-id",
    shortLink: "AbCd1234",
    name: "Board name",
    boardUrl: "https://trello.com/b/AbCd1234",
    lists: [{
      listId: "list-id",
      name: "Todo",
      closed: false,
      cards: [{
        cardId: "card-id",
        title: "Task",
        description: "Kart açıklaması",
        closed: false,
        labels: [{ labelId: "label-id", name: "Urgent", color: "red" }],
        dueAt: null,
        dueComplete: false,
        assignees: [{ memberId: "member-id", name: "Alice" }]
      }]
    }]
  }
}
```

## Davranış

- Board'a girildiğinde bir snapshot alınır. Kaydırma ve aynı ziyaret sırasında
  board adını değiştirme tekrar export başlatmaz.
- Güncel düzenlemeleri almak için sekmeyi yenileyin veya board'dan ayrılıp
  geri dönün. Bu aşama canlı kart hareketi/düzenleme event'lerini izlemez.
- Board yeniden alınırsa `id` değişir ama native `boardId` sabit kaldığı sürece
  `itemId` aynı kalır. Başka board farklı itemId alır.
- Arkadaki sekmede veya kapalı adapter'da export başlamaz. Export sürerken
  başka board'a veya kart `/c/` URL'sine geçilirse eski sonuç loglanmaz.
- Arşivli liste/kartlar export'ta varsa korunur; `closed` alanıyla belirtilir.
- Üye ID'si export'un member listesinde çözülemezse `name: null` olarak kalır.
- Açıklama Trello'nun `desc` metnidir; Markdown içerebilir.
- Action geçmişi, yorumlar, eklerin içerikleri, checklist'ler ve diğer export
  metadatası payload'a eklenmez. Board sayfasındaki ayrı Inbox alanı alınmaz.

## Kod ve selector'lar

`selectors.js` canlı board'da incelenen `data-testid` selector'larını tutar.
`board-view`, `board-name-display` ve `board-canvas` hazır board kontrolünde
kullanılır. List/card selector'ları da aynı dosyadadır; alan verileri ise onaylanan
JSON export'tan gelir, görünür DOM kartlarıyla sınırlanmaz.

`content.js` yalnızca `https://trello.com/b/...` bağlamlarını kabul eder. Board
URL'sinin path'ine `.json` ekleyerek export okur; query/hash parametrelerini
aktarmaz. İstek `credentials: "same-origin"` kullanır; mevcut Trello oturumundan
yararlanır, API key/token istemez. 20 saniye zaman sınırı vardır.

JSON yanıt türü, native board ID, shortLink eşleşmesi ve list/card/member array'leri
doğrulanır. Eksik export, HTML giriş sayfası veya başka board'un verisi sessizce
boş board olarak yazılmaz; uyarı verilir. Hata sonrası aynı bağlamda sürekli
istek yapılmaz; yenileyerek tekrar denenebilir.

Listeler ve her listedeki kartlar native `pos` değerine göre sıralanır.
`idList` ile gruplama yapılır; assignee ID'leri member adıyla eşleştirilir.
`SecondBrainEvents.createItem()` ortak kaydı ve board ID'den hash'i oluşturur.
İşlem sonunda navigasyon, görünürlük ve adapter ayarı tekrar kontrol edilir.

`shared/adapters.js` içine `trello` kaydı, `manifest.json` içine Trello board izni
eklendi. Mevcut seçenekler sayfası Trello checkbox'ını otomatik ekler; varsayılan
açıktır. Python replace/add ve transport bu aşamada uygulanmadı.

## Doğrulama

```bash
npm test --prefix browser_extension
```

60 test geçer. Trello testleri istek URL'sini, ortak item şemasını, stabil hash'i,
kart alanlarını, sıralamayı, assignee eşleştirmeyi, arşiv durumunu, boş board'u,
eksik/yanlış export'u, kapalı/gizli sekmeyi ve navigasyonda iptali kontrol eder.

Açık gerçek board'un export'u HTTP 200 döndürdü; aynı normalizer ile dört liste
ve dokuz kart doğrulandı. Gerçek board'a hiçbir yazma işlemi yapılmadı.

Kaynak: [Trello JSON export](https://support.atlassian.com/trello/docs/exporting-data-from-trello).
Ortak kimlik kuralları: [03_ITEM_EVENT_SCHEMA.md](../../../md_files/03_ITEM_EVENT_SCHEMA.md).
