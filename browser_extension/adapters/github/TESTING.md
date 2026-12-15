> HTTP teslimi eklendi: bu belgedeki konsol kontrollerine ek olarak kayıtlar kalıcı kuyruğa gönderilir. Sunucuyu başlatıp endpoint ayarlamak için [entegrasyon notlarına](../../../md_files/07_BROWSER_HTTP_DATABASE_AI.md) bakın. Eski “console-only / transport yok” ifadeleri önceki test aşamasına aittir.

# GitHub README adapter'ı

Repository ana sayfasındaki GitHub tarafından render edilen README, tek
`mainType: "item"` kaydı olarak konsola yazılır. Raw Markdown indirilmez;
README panelindeki görünen düz metin, başlıklar ve kod blokları alınır.

## Çalıştırma

1. `chrome://extensions` içinde uzantıyı yenileyin.
2. Seçeneklerde **GitHub** açık olsun; GitHub site erişimine izin verin.
3. `https://github.com/<owner>/<repo>` sayfasını yenileyin.
4. F12 → Console açın; `Info` açık, **Selected context only** kapalı olsun.

```text
[Second Brain][GitHub] Adapter loaded.
[Second Brain][GitHub] Adapter enabled.
[Second Brain][GitHub] README viewed
```

Örnek çıktı:

```js
{
  schemaVersion: 1,
  id: "bu-capture-icin-yeni-uuid-v4",
  itemId: "a".repeat(64), // SHA256("github:" + repositoryId)
  mainType: "item",
  adapter: "github",
  type: "repository_readme_viewed",
  occurredAt: "2026-10-14T12:00:00.000Z",
  url: "https://github.com/Owner/Repo",
  title: "Owner/Repo · GitHub",
  data: {
    repositoryId: "1234",
    owner: "Owner",
    repository: "Repo",
    repositoryUrl: "https://github.com/Owner/Repo",
    content: "README başlığı\n\nAçıklama ve kod metni"
  }
}
```

## Kontroller

- README sekmesi seçiliyken yazı gelmelidir. License veya Contributing seçiliyken
  bu içerikler README diye alınmamalıdır.
- Aynı ziyarette kaydırma tekrar log üretmez. Başka repository'ye geçmek yeni
  capture başlatır. Güncel README'yi yeniden almak için sayfayı yenileyin.
- Repository'nin adı/owner'ı değişse de numeric repository ID aynıysa itemId
  aynı kalır. Başka repository farklı hash alır.
- README'si olmayan, boş README'li veya henüz yüklenmemiş sayfa kayıt üretmez.
- Profil, issues, pull request, `/blob/` dosya ve `/tree/` dizin sayfaları alınmaz.
  Bu aşama yalnızca repository'nin ana URL'sidir.
- Sekme arka plandaysa veya adapter kapalıysa capture yapılmaz.

## Kod ve selector'lar

`selectors.js`, canlı repository sayfasında doğrulanan işaretleri tutar:

- `nav[aria-label="Repository files"]`: README/License/Contributing menüsü.
- `a[aria-current="page"]`: seçili dosya sekmesi; metni README olmalıdır.
- `article.markdown-body`: bu menüyle aynı bölümdeki render edilmiş metin.
- `meta[name="octolytics-dimension-repository_id"]`: stabil numeric repo ID.
- `meta[name="octolytics-dimension-repository_nwo"]`: mevcut owner/repo.

`content.js`, URL'nin tam iki path bileşeninden oluştuğunu ve GitHub origin'ini
kontrol eder. Metadata owner/repo ile URL eşleşmelidir; GitHub navigasyonunda
eski sayfanın README'si yeni repo için yazılmaz. Numeric ID olmadan item üretilmez.

Menünün bulunduğu bölümden yalnızca seçili README makalesi alınır; sidebar,
file tree, repo açıklaması, issues ve yorumlar eklenmez. Yeni arayüzde menü
kontrolü, eski düzen için `#readme article.markdown-body` fallback'i vardır.
Fallback canlı açık sayfada bulunmadığından unit test ile doğrulanmıştır.

`innerText`, render edilen metni ve satır sonlarını alır; Markdown kaynak
biçimlendirmesi, resim dosyaları ve gizli/kapalı içerikler ayrıca çıkarılmaz.
`createItem()` source ID olarak numeric repository ID'yi kullanır; metin veya
URL hash'e katılmaz. GitHub'ın Turbo navigasyon event'leri ve bir saniyelik
kontrol yeni repository ziyaretlerini yakalar. Hash beklenirken sayfa veya
seçili sekme değişirse eski sonuç atlanır.

`shared/adapters.js` ve `manifest.json` GitHub kaydı/izniyle güncellendi.
Checkbox seçeneklerde otomatik oluşur ve varsayılan açıktır. Ek HTTP isteği,
API token, backend ve transport kullanılmaz.

## Doğrulama

```bash
npm test --prefix browser_extension
```

67 test geçer. GitHub testleri ortak şemayı, README metnini, sekme ayrımını,
root URL sınırını, stale metadata'yı, rename/different-repo kimliklerini,
eksik README/ID'yi, kapalı/gizli sekmeyi ve tekrar önlemeyi kapsar.

Açık `Alishahryar1/free-claude-code` sayfasında aynı helper ile repository ID
`1144520675` ve 8.241 karakter README metni doğrulandı. Bu doğrulama sayfaya
veya repository'ye yazma işlemi yapmaz.

Ortak kimlik kuralları: [03_ITEM_EVENT_SCHEMA.md](../../../md_files/03_ITEM_EVENT_SCHEMA.md).
