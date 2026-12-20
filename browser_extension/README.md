# Second Brain tarayıcı eklentisi

Manifest V3 altyapısı hazırdır. Gmail, Outlook, Google Calendar, YouTube, Google Docs, Medium, arXiv, Trello ve GitHub varsayılan olarak açıktır;
YouTube ana sayfasındaki playlist/Watch later eklemeleri sekme konsoluna yazılır.
On YouTube watch pages, every viewing with measured playback becomes a `video_watched` item
(title, channel, length, seconds actually watched; seeks and ads are not counted). Watching a
video again adds a new item; items of the same video share its `videoId`.
Gmail gönder düğmesi tıklamaları ve görüntülenen gelen mesajlar da konsola yazılır.
Outlook Web (`outlook.cloud.microsoft`, `outlook.office.com`, `outlook.office365.com`, `outlook.live.com` `/mail/*`) captures `email_viewed` items and `email_send_clicked` events using the same schema as Gmail (no attachments, collapsed messages, or own sent copies).
Google Calendar (`calendar.google.com/calendar/*`) captures visible non-declined range events (`events_viewed`) and open event details (`event_viewed`, with video-call presence boolean only, never the link).
**Not registered at present:** Course site / Moodle (`MOODLE_ORIGIN` in `shared/adapters.js`, configured for `https://obs.yildiz.edu.tr`) captures Upcoming events and Dashboard Timeline deadlines (`deadlines_viewed`) plus assignment/quiz dates and submission/grading status (`activity_viewed`, supporting English and Turkish interfaces without reading submission contents or other students' grades). The configured host is YTU's student information system, not Moodle, so the adapter is left out of `ADAPTERS` and `manifest.json` until it is pointed at a Moodle site or adapted to the real course pages.
Google Docs görüntülemelerinde başlık ve kaydedilmiş metin export ile alınır.
Medium üzerinde erişime açık yazılar alınır; kesilmiş yazılar atlanır.
arXiv abstract sayfalarından makale başlığı ve özeti alınır.
Trello board JSON export'u tek item olarak alınır.
GitHub repository ana sayfasındaki render edilmiş README tek item olarak alınır.
Kayıtlar konsola yazılır ve service worker kuyruğuna gönderilir. Alıcı, masaüstü
uygulamasının backend'iyle (`python -m backend.server.main`) birlikte açılır; tek başına
`python -m backend.server.http` ile de başlatılabilir. Varsayılan endpoint
`http://127.0.0.1:8000/events`'tir; yeni kurulumda JSON POST teslimi hemen başlar.
Detaylar: [HTTP ve storage entegrasyonu](../md_files/07_BROWSER_HTTP_DATABASE_AI.md).

## Kurulum

1. Chrome'da `chrome://extensions` sayfasını açın.
2. Geliştirici modunu etkinleştirin ve **Paketlenmemiş öğe yükle** seçeneğine basın.
3. Bu `browser_extension` klasörünü seçin. Chrome 114 veya üzeri gerekir.
4. Eklenti simgesine basarak ya da uzantı ayrıntılarından seçenekleri açın.

Seçeneklerde adapter'ları açıp kapatabilir, debug loglarını etkinleştirebilir ve
yerel backend event endpoint adresini değiştirebilirsiniz. Backend alanı
boş kaydedilirse teslim durur; kayıtlar kuyrukta kalır. Eklentiyi kaldırıp
yeniden yüklemek ayarları ve kuyruğu siler; ayarlar varsayılana döner. Açık site sekmelerindeki scriptleri
güncellemek için sekmeyi yenileyin. Kapatılan adapter'ın yeni mesajları arka
planda hemen reddedilir.

## Dosyaların görevleri

| Dosya | Görev |
| --- | --- |
| `manifest.json` | İzinler, modül service worker, seçenekler sayfası. |
| `shared/adapters.js` | Adapter kimlikleri, izin verilen origin'ler ve script sırası. |
| `shared/settings.js` | Varsayılan ayarlar ve yerel backend URL doğrulaması. |
| `shared/events.js` | Olay oluşturma, şema kontrolü ve runtime mesajları. |
| `shared/logger.js` | Debug anahtarıyla kontrol edilen loglar. |
| `background/service-worker.js` | Göndereni doğrulama, ayarlar, script kaydı ve kuyruğa kabul. |
| `background/queue.js` | Kalıcı FIFO kayıtları, kapasite kontrolü ve gelecekteki teslim/retry API'si. |
| `background/transport.js` | HTTP POST, onay kontrolü ve kalıcı kuyruk üzerinden teslim. Backend bir kaydı kalıcı olarak reddederse (HTTP 400, 409, 413, 422) kayıt kuyruktan çıkarılır, özeti `collector.queue.rejected` listesine (son 50) yazılır ve sıradaki kayda geçilir; diğer hatalarda (backend kapalı, zaman aşımı, 5xx, 403/404) kayıt kuyrukta kalır ve beklemeyle yeniden denenir. |
| `options/` | Adapter, bağlantı, debug ayarları ve kuyruk kullanımını gösteren arayüz. |
| `adapters/gmail/` | Gönderim tıklamasında taslak ve görünür gelen mesaj çıkarımı. |
| `adapters/outlook/` | Outlook Web (`/mail/*`) received message (`email_viewed`) and send click (`email_send_clicked`) capture. |
| `adapters/google_calendar/` | Google Calendar visible range (`events_viewed`) and open event details (`event_viewed`) capture. |
| `adapters/moodle/` | University Moodle course site (`MOODLE_ORIGIN`) deadlines (`deadlines_viewed`) and assignment/quiz status (`activity_viewed`) capture (EN/TR). |
| `adapters/youtube/` | Ana sayfadaki playlist/Watch later eklemelerini izleme; `watch.js`: watched videos on watch pages. |
| `adapters/google_docs/` | Görüntülenen dokümanın başlığı ve kaydedilmiş düz metni. |
| `adapters/medium/` | Erişime açık yazı metni; kayıt/üyelik duvarında capture atlama. |
| `adapters/arxiv/` | `/abs/` sayfasından makale başlığı ve abstract çıkarımı. |
| `adapters/trello/` | Board JSON export: listeler ve kart detayları tek item. |
| `adapters/github/` | Repository ana sayfasından render edilmiş README. |
| `tests/` | Node'un kendi test araçlarıyla çalışan testler; ek paket kurulumu gerekmez. |

## Item ve event kimlikleri

Tüm adapter'lar ortak formatı konsola yazdırır. `mainType` item/event türünü,
`itemId` stabil kaynak kimliğini, `id` tek capture/gönderim kaydını belirtir.
Detaylar: [03_ITEM_EVENT_SCHEMA.md](../md_files/03_ITEM_EVENT_SCHEMA.md).
Python item güncelleme/event ekleme mantığı ve HTTP transport uygulanmıştır.

## Olay sözleşmesi

```js
{
  schemaVersion: 1,
  id: "benzersiz-uuid-v4",
  itemId: null,
  mainType: "event",
  adapter: "youtube",
  type: "video_opened",
  occurredAt: "2026-10-14T12:00:00.000Z",
  url: "https://www.youtube.com/watch?v=...",
  title: "Sayfa başlığı",
  data: { videoId: "..." }
}
```

`type` eylemin türü, `id` tek bir olayın kimliğidir. Aynı türde yeni bir eylem yeni
UUID alır. Gönderim yeniden denenirken **aynı olay ve ID** kullanılmalıdır.
`url`, olayın gerçekleştiği site sayfasıdır; örneğin tıklanan dış bağlantı gibi
hedef veriler `data` içine konur. `data` JSON nesnesi olmalıdır; fonksiyon,
`undefined`, sonsuz sayı veya döngüsel referans kabul edilmez.

Metot/adapter adları küçük harf, rakam ve alt çizgi kullanır. Tarih UTC ISO
biçimindedir. Service worker adapter'ın kayıtlı origin'ini, gönderen uzantı
kimliğini ve ana frame'i kontrol eder. Siteler ayar değiştiremez veya kuyruk
içeriğini okuyamaz. `chrome.storage.local`, yalnızca güvenilir uzantı
bağlamlarına açılmıştır; adapter ayarları runtime mesajıyla okunur.

## Adapter'lar için ortak API

`events.js` ve `logger.js`, adapter scriptlerinden önce Chrome'un izole
content-script ortamına yüklenir. Adapter dosyaları klasik JavaScript
scriptleridir; bunların içinde modül `import`/`export` kullanılmaz.

Bir adapter yazılırken kullanılacak örnek:

```js
const settings = await SecondBrainEvents.getSettings();
SecondBrainLogger.setDebug(settings.debug);

if (settings.adapters.youtube) {
  const event = SecondBrainEvents.createEvent({
    mainType: "event",
    adapter: "youtube",
    type: "video_opened",
    url: location.href,
    title: document.title,
    data: { videoId: "örnek" },
  });

  const result = await SecondBrainEvents.sendEvent(event);
  // result: { ok: true, id, duplicate, queued }
}
```

`sendEvent()` yalnızca kaydın tamamlanması sonrasında başarı döndürür. Hatalarda
`error.code` bulunur: örneğin `QUEUE_FULL` veya `ADAPTER_DISABLED`. Başarısız
mesajı tekrar yollamak için yeni event oluşturmayın; mevcut event'i saklayın.

## Kuyruk ve kapasite

- En fazla **10.000 olay** veya toplam yaklaşık **8 MiB** kuyruk kaydı tutulur.
  Önce ulaşılan sınır geçerlidir; büyük payload'lar daha az olayla sınırı doldurur.
- Kapasite dolunca yeni olay reddedilir. Eski olaylar düşürülmez veya değiştirilmez.
- Payload'lar ayrı `collector.queue.event.<id>` anahtarlarında saklanır. Sıra,
  sonraki sequence ve byte hesabı `collector.queue.meta` içinde tutulur.
- Yazmalar service worker'da sıralanır; aynı anda gelen mesajlar birbirini ezmez.
  Aynı ID ve aynı içerik tekrar kabul edildiğinde ikinci kayıt oluşturulmaz;
  aynı ID ile farklı içerik hata üretir.
- Worker yeniden başlatılınca sıra, kayıtların sequence değerlerinden kurulur.
  Bozuk kayıtlar sessizce silinmez; hata gösterilir ve mevcut kayıtlar korunur.
- Veriler browser yeniden açıldığında kalır. Uzantıyı kaldırmak veya uzantı
  depolamasını elle temizlemek bunları siler.

Transport bu kuyruk API'lerini kullanır:

```js
const queue = createQueue(chrome.storage.local);
const entry = await queue.peek();

// Backend başarılı teslimi doğruladıktan sonra:
await queue.acknowledge(entry.event.id);

// Başarısız teslimde, acknowledge yerine:
await queue.markFailure(entry.event.id, "Backend unavailable");
```

`peek()` FIFO başını döndürür; retry zamanı gelmediyse `null` olur. Retry aralığı
30 saniyeden başlayarak ikiye katlanır ve 15 dakikada sınırlandırılır. Durum
kalıcıdır; ID değişmez. Service worker bir dakikalık Chrome alarmıyla zamanı gelen retry'ları kontrol eder.
Yeni capture, worker başlangıcı ve ayar değişikliği de teslimi tetikler.

Backend teslimi alıp uzantı onayı alamadan kapanabilir. BrowserReceipt tablosu
aynı olay ID'sinin tekrar kaydedilmesini önler; uzantı yalnızca eşleşen onaydan
sonra kuyruktan kaldırır. Item'lar stabil itemId ile güncellenir.

## Yeni adapter ekleme

1. `adapters/<site>/` içinde `selectors.js`, `content.js`, `TESTING.md` oluşturun.
2. `shared/adapters.js` içine ID, origin, match pattern ve script yollarını ekleyin.
3. Yeni domain'i `manifest.json` içindeki `host_permissions` listesine ekleyin.
4. Uzantıyı ve ilgili site sekmelerini yenileyin. Yeni adapter varsayılan açıktır.

YouTube ana sayfa selector ve eylem kodu hazırdır. Ayrıntılar ve manuel testler:
[YouTube TESTING.md](adapters/youtube/TESTING.md). Video izleme sayfası sonraki aşamadır.

## Test

Proje kökünden, Node 20 veya üzeriyle:

```bash
npm test --prefix browser_extension
```

Testler olay doğrulama, ID tekrarları, eşzamanlı FIFO yazmaları, byte/adet sınırı,
storage hatası, worker yeniden başlangıcı, retry zamanı, gönderen doğrulaması,
adapter kapatma, ayar rollback'i ve manifest/script tutarlılığını kontrol eder.
Chrome API'leri bu testlerde taklit edilir.

Manuel kontrol: uzantıyı yükleyin, seçenekleri açın, adapter/debug/yerel URL
ayarlarını kaydedip sayfayı yeniden açın. Ayarlar korunmalı, kuyruk sayacı görünmeli
ve service worker konsolunda başlangıç hatası olmamalıdır. YouTube kaydetme
verileri YouTube sekmesinin konsoluna yazılır ve kuyruğa gönderilir.
Gmail test adımları: [Gmail TESTING.md](adapters/gmail/TESTING.md).
Outlook manual test steps: [Outlook TESTING.md](adapters/outlook/TESTING.md).
Google Calendar manual test steps: [Google Calendar TESTING.md](adapters/google_calendar/TESTING.md).
Course site (Moodle) manual test steps: [Moodle TESTING.md](adapters/moodle/TESTING.md).
Google Docs açıklaması: [Google Docs TESTING.md](adapters/google_docs/TESTING.md).
Medium açıklaması: [Medium TESTING.md](adapters/medium/TESTING.md).
arXiv açıklaması: [arXiv TESTING.md](adapters/arxiv/TESTING.md).
Trello açıklaması: [Trello TESTING.md](adapters/trello/TESTING.md).
GitHub açıklaması: [GitHub TESTING.md](adapters/github/TESTING.md).

Kaynaklar: [Chrome storage](https://developer.chrome.com/docs/extensions/reference/api/storage),
[mesajlaşma](https://developer.chrome.com/docs/extensions/develop/concepts/messaging),
[dinamik script kaydı](https://developer.chrome.com/docs/extensions/reference/api/scripting).
