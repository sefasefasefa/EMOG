# Chat Search Mode Dropdown — Kısa Tasarım

Tarih: 2026-12-12

## Niyet / neden

Chat input'unun solundaki filtre ikonlu tuş şu an tek iş yapıyor: tıklanınca input'a `#deepsearch` yazıyor. Kullanıcı bunun yerine tuşun **üstünde** açılan küçük bir dropdown menü istiyor; "Deep Search" maddesine basınca aynı komut input'a gelsin. İleride başka modlar da ekleneceği için menü sabit tek madde değil, genişletilebilir olmalı.

## Hedefler

- Filtre tuşına basınca tuşun üstüne çakılan, mevcut tema ile uyumlu bir dropdown açmak.
- Dropdown'da `Deep Search` maddesi olmak; tıklanınca `#deepsearch` input'a yazılmak, mesaj gönderilmemek, input'a odaklanmak.
- Yeni mod eklemeyi tek bir veri satırına indirmek.

## Yapılmayacaklar (non-goals)

- Mesajı otomatik göndermek veya backend'e yeni komut/endpoint eklemek.
- Diğer modları şimdi uygulamak (sadece menü altyapısı + Deep Search maddesi).
- Model seçiciyi (`#model-selector`) veya dosya ekleme tuşunu değiştirmek.

## Kısıtlar

- Tek dosya değişikliği: `agent_app/templates/agent_app/chat.html`.
- Mevcut CSS değişkenleri ve `.model-dropdown` görsel dili kullanılacak.
- Mobilde `.input-actions` genişliyor; menü konumu tuşa göre hesaplanmalı, ekrandan taşmamalı.

## Yaklaşımlar

1. **JS veri listesi (seçildi):** Modlar dizide tanımlanır (`id`, `label`, `description`, `icon`, `command`); dropdown maddeleri diziden üretilir. Yeni mod = diziye bir satır. HTML sabit kalır.
2. HTML'e gömülü tek madde: daha az kod ama her yeni modda HTML düzenleme gerekir; kullanıcı "ileride eklenecek" dediği için uygun değil.
3. Native `<select>`: tema ile uyum ve ikon/açıklama esnekliği zayıf.

## Tasarım (uygulama detayları)

### HTML

- `#chat-search-btn` bir `relative` sarmalayıcıya (`.chat-search-selector`) alınır; `aria-haspopup="menu"`, `aria-expanded` eklenir, `aria-label`/`title` güncellenir ("Arama modları").
- Sarmalayıcı içine, tuşun üstünde konumlanacak `.chat-search-dropdown` (role=`menu`) ve içi boş `.chat-search-menu` konur.

### CSS

- `.model-dropdown` ile aynı görsel özellikler (bg-elev, border, radius, shadow, z-index, geçiş) kullanılır.
-Dropdown sarmalayıcıya göre `position:absolute; bottom:calc(100% + 8px); left:0;` ile tuşun üstüne yerleşir; açık durumda `opacity/visibility/transform` değişir.
- Madde stilleri `.model-item` benzeri;aktif mod varsa `active` sınıfı.
- Mobil kırılımda genişlik sınırı ve taşma kontrolü.

### JavaScript

- `SEARCH_MODES` dizisi: şimdilik
  `{ id: 'deep-search', label: 'Deep Search', description: 'Konuyu derinlemesine araştır', icon: <mevcut filtre svg>, command: '#deepsearch' }`.
- `renderSearchModes()` menü içini diziden oluşturur; her madde `<button type="button" role="menuitem" data-mode="...">`.
- Tuş tıklaması: menüyü aç/kapat, `aria-expanded` güncelle.
- Madde tıklaması: ilgili `command`'ı input'a yazar (mevcut davranışta olduğu gibi `chatInput.value = command`, yükseklik ayarı, `focus()`), menüyü kapatır. Gönderme yok.
- Menü dışına tıklama ve `Escape` ile kapanır; açıkken diğer menülerle çakışmaz.
- Mevcut `chatSearchBtn` dinleyicisi kaldırılır / yeni mantıkla değiştirilir.

## Uygulayıcıya bırakılanlar

- İkon SVG'sinin mevcut tuştan aynen kopyalanması.
- Metinlerin kısa ve Türkçe/İngiliz karışımı arayüz alışkanlığına uygun seçilmesi.
- Test: tarayıcıda aç/kapat, madde seçimi, dışarı tıklama ve Escape davranışının kontrolü.
