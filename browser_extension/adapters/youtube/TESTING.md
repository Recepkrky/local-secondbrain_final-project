> HTTP teslimi eklendi: bu belgedeki konsol kontrollerine ek olarak kayıtlar kalıcı kuyruğa gönderilir. Sunucuyu başlatıp endpoint ayarlamak için [entegrasyon notlarına](../../../md_files/07_BROWSER_HTTP_DATABASE_AI.md) bakın. Eski “console-only / transport yok” ifadeleri önceki test aşamasına aittir.

# YouTube ana sayfa adapter'ı

> Watched videos are now recorded too (`watch.js`); see [Watched videos](#watched-videos-watchjs) below.
>
> YouTube's current "Save to..." sheet saves with one click, closes at once and does not
> update its row, so a save is confirmed by its notification ("Saved to My list"); other
> playlists' notifications are ignored. Clicking a playlist the video is already in removes
> it: that is recorded as `playlist_removed` / `watch_later_removed` once "Removed from ..."
> appears, as is "Remove from Watch later" in the card menu. "New playlist" in the sheet waits
> up to 60 seconds for the name to be typed; YouTube confirms with "Playlist created" (no
> name), so the name is read from the title field when "Create" is clicked. Videos by
> several channels ("Anna Cramling and 2 more") take the first channel's name.

Bu aşama yalnızca `https://www.youtube.com/` ana sayfasındaki video kartları
üzerinden yapılan kaydetmeleri izler. Video izleme sayfası sonraki aşamadır.

## Çalıştırma

1. `chrome://extensions` içinde Second Brain uzantısının **Yenile** düğmesine basın.
2. Seçeneklerde YouTube adapter'ının açık olduğunu kontrol edin.
3. YouTube ana sayfasını yenileyin. Uzantıyı yenilemek mevcut sekmedeki eski
   content scriptlerini değiştirmez; sekmeyi de yenilemek gerekir.
4. YouTube sekmesinde F12 → **Console** açın. `Info` log seviyesi açık olsun;
   konsol filtresine `[Second Brain][YouTube]` yazabilirsiniz.

Loglar YouTube sekmesinin konsolundadır. Service worker konsoluna yazılmaz.
Debug ayarını açmak gerekmez. Sayfa açıldığında şunlar görünmelidir:

```text
[Second Brain][YouTube] Adapter loaded (homepage saves).
[Second Brain][YouTube] Adapter enabled.
```

İlk satır yoksa Chrome bu sekmeye adapter'ı yüklememiştir. Uzantının doğru
`browser_extension` klasöründen yüklendiğini, etkin olduğunu ve YouTube için
site erişimi verildiğini kontrol edin. Console'da `Info` seviyesi açık olmalı;
**Selected context only** seçeneği content-script loglarını gizleyebilir.
İlk satır var ama ikinci satır yoksa ayar/bağlantı uyarısını kontrol edin.
Kaydetmeye tıklandıktan sonra 10 saniye içinde doğrulama yakalanmazsa adapter
başlık ve playlist adıyla uyarı yazar.

YouTube'un kullanılmayan preload kaynağı ve scroll listener uyarıları adapter'ın
başarı mesajları değildir. Adapter yalnızca pasif bir click listener bağlar.

## Kaydetme testleri

- Bir video kartındaki üç nokta menüsünden **Save to Watch later** seçin.
  YouTube'un yeni kaydetme bildirimi geldikten sonra bir log beklenir.
- Başka bir karttan **Save to playlist** seçin. Sadece menüyü açmak log üretmez.
  Seçili olmayan bir listeye tıklayın; seçili duruma geçince bir log beklenir.
- Aynı pencereden ikinci bir listeye ekleyin. Bu ayrı işlem ikinci log üretmelidir.
- Playlist penceresindeki **Watch later** satırı da desteklenir.
- Önceden seçili bir listeyi kaldırın: kaydetme logu beklenmez.
- Menü açıp kapatma, sol menüdeki Watch later bağlantısı ve başka menü eylemleri
  kaydetme logu üretmemelidir.
- Ana sayfada aşağı kaydırıp sonradan yüklenen başka bir video kartında deneyin.
  Başlık ve kanal, son tıkladığınız karta ait olmalıdır.
- Adapter'ı seçeneklerden kapatın; açık sekmede sonraki kaydetme logu çıkmamalıdır.
  Yeniden açtıktan sonra sekmeyi yenileyin.

Örnek çıktı:

```js
{
  schemaVersion: 1,
  id: "benzersiz-capture-uuid-v4",
  itemId: "a".repeat(64), // Örnek SHA-256; gerçek değer kaynaktan hesaplanır
  mainType: "event",
  adapter: "youtube",
  type: "watch_later_saved",
  occurredAt: "2026-10-14T12:00:00.000Z",
  url: "olayın gerçekleştiği sayfanın URL'si",
  title: "Sayfa başlığı",
  data: {
    videoId: "8Sc-TqBpgxg",
    videoTitle: "The Cartoon Lantern Corps",
    channelName: "B-WHERE",
    videoUrl: "https://www.youtube.com/watch?v=8Sc-TqBpgxg",
    playlistName: "Watch later"
  }
}
```

## Kodun işleyişi

`selectors.js` kart, başlık, kanal, menü, liste satırı ve bildirim selector'larını
tutar. Selector'lar Chrome DevTools MCP ile açık ana sayfada incelenmiştir;
güncel `yt-lockup-view-model` ve `toggleable-list-item-view-model` yapıları
kullanılır. Bazı eski renderer'lar için alternatif selector'lar da vardır,
ancak bunlar açık sayfada doğrulanmamıştır.

`content.js` dokümanda tek bir capture click listener kullanır. Böylece sonsuz
kaydırmayla eklenen kartlara ayrı listener bağlamak gerekmez. Üç nokta düğmesine
basıldığında videonun kimliği, başlığı ve kanalı RAM'e alınır. Menü kartın dışında
ortak popup alanında açıldığı için bu bağlam saklanır.

Normal listede tıklamadan önceki seçili durum okunur; `MutationObserver` seçili
olmayan satırın seçili duruma geçmesini bekler. Doğrudan Watch later seçeneğinde
güncel `snackbar-container` ve eski bildirim renderer'ları başlangıçta alınır; yalnızca yeni veya tekrar görünür olan,
Watch later ekleme metni içeren bildirim işlemle eşleştirilir. Doğrulanan bekleyen
işlem hemen temizlenir; aynı DOM güncellemesi tekrar log üretmez.

Bekleme en fazla 10 saniyedir. Başka bir karta geçme, menü dışında tıklama veya
YouTube SPA navigasyonu önceki işlem bağlamını temizler. Tekrarlanan script
yüklemesi ikinci listener oluşturmaz. Logdan önce ayarlar runtime mesajıyla
okunur; kapalı adapter veri yazmaz.

Bu doğrulama YouTube arayüzündeki duruma dayanır; sunucuda kalıcı kaydı ayrıca
kontrol etmez. Ağ hatası sonrası YouTube seçimi geri alırsa önceki konsol logu
geri alınmaz. Bildirim veya seçili durum görülmezse log yazılmaz. Yeni playlist
oluşturma akışı, Shorts ve video izleme sayfası bu aşamada uygulanmamıştır.
Menü metinleri mevcut İngilizce arayüze göre kontrol edilir; Türkçe Watch later
metinleri için de eşleşmeler vardır. Diğer diller ayrıca uyarlanmalıdır.

`SecondBrainEvents.sendEvent()` çağrılmaz. Kuyruk ve transport kullanılmaz;
veri yalnızca konsola yazılır.

## Doğrulama

```bash
npm test --prefix browser_extension
```

Adapter testleri başlık/kanal çıkarımı, seçime geçiş, kaldırma, eski bildirim,
10 saniye sonrasındaki bildirim, tekrar log engeli, kapalı adapter, navigasyon ve
tekrarlanan script yüklemesini kontrol eder. DOM ve Chrome API'leri bu Node
testlerinde taklit edilir. Gerçek ana sayfada başlık/kanal çıkarımı ayrıca
kontrol edilmiştir; gerçek hesaba kaydetme yapan testler elle yapılmalıdır.


Güncel ortak kayıt formatı ve stabil kimlik kuralları:
[03_ITEM_EVENT_SCHEMA.md](../../../md_files/03_ITEM_EVENT_SCHEMA.md).
Siteye özel alanlar artık ortak kaydın `data` alanındadır.

## Watched videos (watch.js)

`watch.js` records videos watched on `https://www.youtube.com/watch?v=...` pages, one
`video_watched` item per viewing: `videoId`, `sessionId`, `videoTitle`, `channelName`,
`videoUrl`, `durationSeconds`, `watchedSeconds`, `completed`, `startedAt`.

- Watched time comes from the player: seeking, skipped stretches and ads are not counted.
- A viewing is sent when you leave the video (another video, another page, closing the tab)
  or it ends, if at least 30 seconds were watched. Hiding the tab sends what was watched so
  far; watching on updates the same item.
- Watching the same video again, later or by replaying it after it ended, is a new viewing
  and adds a new item. Items of the same video share its `videoId`, so repeated viewings
  can be counted.
- The title and channel are read from the page once playback is under way; if YouTube
  changes its markup, the title falls back to the tab title and the channel may be empty.

Manual test:

1. Reload the extension in `chrome://extensions`, then reload a YouTube tab.
2. Open a video. The console shows
   `[Second Brain][YouTube] Watch tracking loaded (videos watched for 30 s or more).`
3. Watch for more than 30 seconds (an ad or a seek does not count), then open another video.
   The console shows `[Second Brain][YouTube] Video watched` with the record.
4. With the receiver running, `browser.recent {"limit": 5}` in the backend client lists it
   (`type: "video_watched"`).
5. Watch the same video again for more than 30 seconds and leave it: a second record with
   the same `videoId` and a new `sessionId` appears; the first one is unchanged.
6. Watching less than 30 seconds, home page previews, and a disabled YouTube adapter
   send nothing.

