# Film World Sahne Planlama Düzeltmesi — Tasarım

**Tarih:** 2026-12-12<br>
**Durum:** Onaylandı (kullanıcı onayı: 2026-12-12 — “LLM + deterministik fallback”)<br>
**Kapsam:** Film World `describe`/`edit` akışında genel bir doğal dil sahne cümlesinin boş plan uygulanmasını ve statik kalan görünümü gidermek.

## 1. Hedef ve kabul ölçütleri

Kullanıcının yazdığı genel sahne cümlesi okunup bitirilmemeli; Film World içinde gerçekten oynatılabilir bir senaryoya dönüşmelidir.

Raporlanan girdi birebir korunur:

```text
bir bakkalcinin filmini yap seneryoyu sen oluştur
```

Düzeltme tamamlandığında bu istek `POST /api/film/shots/<shot_id>/describe/` üzerinden:

1. HTTP 200 döndürmeli ve shot prompt/summary alanlarına istek metnini yazmalı.
2. En az bir görsel canonical `WorldEntity` oluşturmalı veya mevcut bir canonical karakteri yeniden kullanmalı.
3. Entity’yi aynı `Scene` içinde `SceneNode` + `SceneBinding` ile görünür biçimde bağlamalı.
4. Sahnenin timeline’ına en az iki farklı zamanlı hareket anahtarı yazmalı.
5. Timeline durumu iki farklı zamanda örnekendiğinde node transform/pose değerleri değişmeli; yalnız bir statik `action` alanı bulunması “hareket” sayılmayacak.
6. `FilmShot.duration_sec` sıfır kalmamalı; uygulanan timeline süresiyle eşleşmeli.
7. LLM, ağ hatası, model boş yanıtı veya geçersiz JSON üretirse aynı istek deterministik fallback ile yine oynatılabilir bir sahneye dönüşmeli.

## 2. Doğrulanmış kök neden

Sorun Rust Storyboard render motorunda değildir. Eşleşen Film World kaydı `ba784b90-9f53-4330-9884-e47b341ad039` şu durumdadır:

- Prompt: `bir bakkalcinin filmini yap seneryoyu sen oluştur`
- 0 canonical entity
- 0 scene node/binding
- 0 timeline keyframe
- `duration_sec = 0.0`

`build_fallback_plan(...)` ve `build_plan_or_fallback(...)` bu cümle için geçerli fakat boş bir plan döndürüyor. Mevcut fallback yalnız `Karakter <ad>`, continuity içinde açıkça geçen isimler, renk ve telefon gibi dar kalıpları tanıyor. Genel Türkçe sahne cümlesi bu kalıplara girmediği için API “başarılı” görünen boş bir planı uyguluyor.

Ayrıca `run`/`walk` eylemleri fizik impulse ekliyor fakat timeline önizlemesi fizik simülasyonunu devre dışı bırakıyor. Bu nedenle fallback yalnız `run` action üretse bile karakterin pozisyonu zaman içinde değişmeyebilir.

## 3. Onaylı mimari

Akış source-aware olacaktır:

```text
describe/edit isteği
        |
        v
payload + ownership + continuity snapshot
        |
        v
source-aware planner seçimi
  1) açıkça yapılandırılmış FILM_PLANNER (deployment override)
  2) kapalı şemalı built-in LLM planner (uygun isteklerde)
  3) deterministik offline fallback
        |
        v
validate_plan(...)                       # değişmez, serbest metin yok
        |
        v
apply_plan(...)                           # atomik canonical state yazımı
        |
        v
entity + node/binding + timeline + shot duration
```

### 3.1 Built-in LLM planner

Yeni `agent_app/film_planner_llm.py` yalnız LLM çağrısı, kapalı şema promptu, JSON çıkarımı ve LLM planının oynatılabilirlik denetiminden sorumludur.

Davranış:

- Mevcut `agent_app.views.llm_create_resilient` yardımcısı çağrı anında, lazy import ile kullanılır.
- Model `settings.FILM_LLM_MODEL`, varsayılan `settings.OMNIROUTE_DEFAULT_MODEL`’dır.
- LLM yalnız JSON nesnesi döndürür; çıktı `PLAN_SCHEMA` ve `validate_plan` ile doğrulanır.
- Prompt, continuity snapshot’ı, kullanıcı mesajını ve `prompt`/`edit` source bilgisini içerir.
- LLM planı bir sahne kuruyorsa en az bir görsel entity ve en az iki farklı zamanlı timeline action içermelidir.
- Hareket action’larından en az biri `walk`, `run`, `turn_left` veya `turn_right` olmalıdır.
- Timeline target’ları LLM planında oluşturulan entity’lerin canonical adlarından biri olmalıdır; apply aşamasında “tam olarak bir binding” kuralı aynen korunur.
- Geçersiz, boş veya oynatılmayan LLM planı düşürülür; deterministic fallback kullanılır.

`edit` source için LLM güvenlik sınırı:

- Entity adları continuity snapshot’taki mevcut canonical adlardan veya mesajda açıkça `Karakter <ad>` bağlamıyla verilen adlardan biri olmalıdır.
- LLM’in uydurduğu herhangi bir entity adı tüm LLM planını geçersiz kılar; plan düşürülür ve güvenli fallback kullanılır.
- Bu kural keyfi isim uydurma açığını yeniden açmaz.

### 3.2 Deterministik fallback

`build_fallback_plan` mevcut dar edit davranışını korur ve ek olarak genel sahne cümlelerini tanır.

Genel sahne fallback’i:

- Continuity’de mesajla eşleşen bir karakter varsa onu canonical adıyla kullanır.
- Açık `Karakter <ad>` varsa o adı kullanır.
- Hiçbir güvenli ad yoksa keyfi kişi adı uydurmak yerine nötr `Ana Karakter` adını kullanır.
- Bir `character` entity, boş olmayan environment/camera scene update’i ve aynı entity’ye yönelik iki `run` timeline action’ı üretir.
- İkinci action zamanı mevcut timeline süresinin %60’ıdır; kısa timeline’larda iki anahtar da süre içinde kalır.
- `edit` source’ta nötr entity otomatik oluşturmaz.

Mevcut güvenlik davranışı korunur:

- Keyfi büyük harfli token canonical entity adı olmaz.
- `Karakter` gibi bağlam kelimeleri kullanıcıya isim önerisi olarak sunulmaz.
- Edit yalnız continuity’de bulunan veya açıkça adlandırılan entity’ye değişiklik yapar.

### 3.3 Görünür timeline hareketi

`walk` ve `run` action template’lerine deterministik transform delta eklenir:

- `walk`: x ekseni `+0.5`
- `run`: x ekseni `+1.0`

Aynı action iki farklı timeline zamanında uygulandığında iki keyframe farklı node position değerleri taşır. `timeline_state_at(...)` bu değerler arasında lineer interpolasyon yapar; Studio timeline preview’ı node transform’unu viewer’a uyguladığı için karakter kareler arasında hareket eder.

Bu değişiklik canonical entity state’i değiştirmez; yalnız mevcut node/timeline projeksiyonundaki hareket semantiğini genişletir.

### 3.4 Shot süresi

`apply_plan` uygulanan normalize timeline’ın `duration` değerini `FilmShot.duration_sec` alanına yazar. Böylece API cevabındaki timeline ile shot metadata’sı tutarlıdır.

## 4. API sözleşmesi değişiklikleri

`build_plan_or_fallback` yeni, geriye uyumlu keyword alan alır:

```python
build_plan_or_fallback(
    *,
    message,
    snapshot,
    shot,
    user,
    attachment_asset_ids=None,
    source="prompt",
)
```

- `source` değerleri `prompt` ve `edit` olur.
- Özel `FILM_PLANNER` varsa değişiklik yoktur; yalnız imzası `source` kabul eden planner’a `source` iletilir.
- `film_views._describe_edit_shot_api` endpoint’e gelen `source` değerini planner’a geçirir.
- Hata durumunda API hâlâ `invalid_plan` döner; built-in LLM hatası kullanıcıya 400 olarak gösterilmez, fallback devreye girer.

## 5. Güvenlik ve değişmezlikler

Aşağıdaki koruma sınırları değişmeyecek:

- `PLAN_SCHEMA` kapalı kalacak.
- `validate_plan` hem LLM/fallback çıktısında hem `apply_plan` başında çalışacak.
- `apply_plan` tek atomik transaction içinde kalacak.
- Project/user/shot ownership kontrolleri ve canonical entity kilitleri korunacak.
- Asset ownership ve cross-project binding kontrolleri gevşetilmeyecek.
- LLM serbest metin veya HTML depolayamayacak.
- Yeni DB modeli/migration eklenmeyecek.

## 6. Test ve canlı doğrulama matrisi

### Planner regresyonları

- Raporlanan cümle deterministik fallback’te entity + environment + iki `run` action üretir.
- Aynı cümle `edit` source’ta nötr entity oluşturmaz.
- Continuity’deki eşleşen karakter deterministic fallback’te yeniden kullanılır.
- Uygulanan timeline’da iki farklı zaman vardır ve interpolasyonda x pozisyonu değişir.
- Geçerli mocked LLM planı seçilir.
- Bozuk JSON, şema dışı plan ve LLM exception fallback’e düşer.
- Edit modunda LLM’in uydurduğu entity reddedilir.
- Özel `FILM_PLANNER` önceliğini ve legacy imza uyumluluğunu korur.

### API regresyonları

- Raporlanan cümle API’den 200 döner.
- Response en az bir `updated_entity_id`, görsel node/binding ve iki timeline keyframe içerir.
- `shot.duration_sec == timeline.duration > 0`.
- Prompt/summary/status doğru güncellenir.
- Ownership ve canonical state kontrolleri önceki testlerle aynen geçer.

### Canlı doğrulama

- Django servisleri yeniden yüklenir.
- Studio Film World’de ilgili shot seçilir.
- Raporlanan cümle gönderilir.
- Film transportü etkinleşir.
- Oynatma sırasında karakterin viewport konumu/kareleri değişir.
- Backend kaydında entity, binding, keyframe ve pozitif shot süresi doğrulanır.

## 7. Kapsam dışı

- Film World’ü ayrı bir video render/render-farm hattına dönüştürmek.
- Yeni bir NLE timeline editörü.
- LLM’e canonical entity kilitlerini veya owner kimliklerini değiştirme yetkisi vermek.
- Tüm Türkçe doğal dil komutlarını kapsayan genel bir film dili yorumlayıcısı.
- Storyboard Rust motorunun değiştirilmesi.
