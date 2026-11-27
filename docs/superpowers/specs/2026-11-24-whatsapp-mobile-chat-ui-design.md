# WhatsApp mobil sohbet arayüzü — kısa tasarım

## Niyet / neden
`/whatsapp/` sayfası telefonda gerçek WhatsApp gibi davranmalı: kullanıcı sayfayı açtığında sohbet listesini doğrudan görmeli, üstte profil/ayarlar kontrolleri olmalı ve bir sohbete dokununca konuşma ekranına geçebilmeli. Mevcut düzen mobilde sohbet listesini ekran dışında tutuyor ve açacak bir kontrol sunmuyor; ayrıca bağlantı yoksa kurulum ekranı gösteriliyor.

## Hedefler
- Mobil (≤768px): üstte WhatsApp başlığı/profil + ayarlar düğmesi; altında tam ekran sohbet listesi.
- Sohbet seçilince tam ekran konuşma görünümü; geri düğmesi listeye döner.
- Bağlantı kurulana kadar kurulum ekranı (`whatsapp_connect.html`) görünür; bağlantı kurulduğunda mevcut otomatik yönlendirme ile sohbet ekranına geçilir.
- Masaüstündeki iki panelli düzen korunur.

## Hedef dışı
- Mesaj geçmişi / Baileys senkron sorunları (ayrı konu).
- Yeni API endpoint'leri veya veri modeli değişiklikleri.

## Kısıtlar
- Mevcut Django şablonları, `whatsapp.css`, `whatsapp.js` ve `/api/whatsapp/*` uçları kullanılacak.
- Ek JS kütüphanesi eklenmeyecek.

## Yaklaşımlar
1. **Mobil WhatsApp düzeni (seçildi):** liste varsayılan, konuşma ayrı tam ekran görünüm, üstte ayarlar. Masaüstü değişmez.
2. Minimal düzeltme: sidebar'ı mobilde görünür yapıp ayarlar düğmesi eklemek; geçiş deneyimi zayıf kalırdı.
3. Tüm ekranlarda tek liste: masaüstü kullanımını gereksiz değiştirirdi.

## Uygulama ayrıntıları
- `whatsapp_page_view.py`: mevcut davranış korunur — bağlı değilken kurulum şablonu, bağlıyken sohbet şablonu.
- `whatsapp.html`: mobil üst çubuk (başlık, profil, ayarlar menüsü), sohbet listesi ve konuşma alanı için geri düğmesi ekle.
- `whatsapp.css`: mobilde sidebar'ı varsayılan görünür yap; `.mobile-chat-open` durumunda liste gizlenip konuşma tam ekran olsun; masaüstü kuralları korunsun.
- `whatsapp.js`: `openChat()` mobil görünümü konuşmaya geçirsin; yeni geri düğmesi listeye döndürsün; ayarlar menüsü bağlantıyı kes / EMOG'a dön / uzaktan komut bilgisi içersin.

## Onay
Kullanıcı "1'i yap" diyerek yaklaşım 1'i onayladı; ardından "bağlanana kadar beklesin" diyerek kurulum ekranının bağlantı kurulana kadar korunmasını istedi.
