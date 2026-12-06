# Studio Görsel Temsil — Tasarım (düz renk / görünmeyen sahne düzeltmesi)

**Tarih:** 2026-12-06
**Durum:** Onaylandı (kullanıcı onayı: 2026-12-06)
**Kapsam:** Film (Dilim 1) akışında oluşturulan varlıkların Studio 3D viewport'unda görünür olması; prosedürel glTF'lerin gerçek renk taşıması; LLM/planner olmayan ortamda düz Türkçe metinden tanınan kişi adı için tek tıkla onaylı entity oluşturma.
**Bağlı üst spec:** `docs/superpowers/specs/2026-12-03-studio-film-world-design.md` (bu doküman onun eki/amendedir; çeliştiği yerde üst spec geçerlidir.)

---

## 1. Problem (kullanıcı raporu ve kanıtlanmış kök nedenler)

Kullanıcı raporu:

> "sahne ve oluşturulan şeyler oluşuyor düz renk geliyor ekrana sadece"

Yani: sahne ve varlıklar **oluşuyor** (DB'de var), ama ekranda **yalnızca düz bir renk** var. Üç ayrı kusur bunu üretiyor:

### 1.1 Film akışı hiçbir görsel temsil üretmiyor

- `agent_app/film_planner.py` ve `agent_app/film_views.py` içinde `generate_gltf_for_entity` / `write_gltf_asset` çağrısı **yok**. Tek `SceneAsset` üretimi kullanıcı yükleme yolunda (`film_views.py:1133`).
- `film_planner._upsert_entity_node` (`:1135-1183`) entity'yi bir `SceneNode`'a bağlıyor; `node.asset` yalnızca `model.primary_asset_id` bir `WorldAsset`'e çözülürse doluyor (`:1169`). Film'in ürettiği entity'lerde bu alan boştur → **node asset'siz** kalır.
- `film_world.project_entity_to_node_components` (`film_world.py:372-378`) `components.mesh.asset_id`'yi yalnızca `model.primary_asset_id` varsa doldurur; yine boş.

### 1.2 Studio 3D viewer yalnızca glTF çizebiliyor

- `studio.html:886` — `loadAssetsForScene` yalnızca `file_type === 'gltf' && a.url` olan varlıkları yükler.
- `studio.html` içinde **hiç** prosedürel mesh/material üretimi yok (`THREE.Mesh`, `BoxGeometry`, `MeshStandardMaterial` çağrısı yok).
- Sonuç: asset'siz bir Film node'u viewport'ta **hiç çizilmez**; ekranda kalan tek şey arka plan rengi + grid + eksen çizgileri → kullanıcının "düz renk" dediği şey tam olarak budur.
- Aydınlatma mevcut (`studio.html:733-735` hemisphere + directional), yani ışık kaynaklı değil, **asset yok** problemi.

### 1.3 Prosedürel glTF materyal taşımıyor (ayrı, pre-existing kusur)

- `entity_system._make_gltf` (`:256-395`) primitive'lara yalnız `POSITION` + `NORMAL` veriyor; **`materials` dizisi üretmiyor** ve `primitive.material` indeksi atanmıyor.
- `humanoid_boxes_from_skeleton` (`:398-443`) ve `_boxes_from_parts_or_hierarchy` (`:446-507`) hesapladığı parça renklerini (`color`) kutulara yazıyor, ama bu renkler glTF'e hiç taşınmıyor.
- `GLTFLoader` materyalsiz primitive'ı tek bir varsayılan düz malzemeyle boyar → "Sınıf seç → 3D render" yolunda **her şey tek düz renk**. Bu, kullanıcının "düz renk" kelimesinin en doğrudan karşılığıdır.
- `media_validation._validate_gltf_json_obj` (`media_validation.py:248-251`) `materials` dizisini zaten geçerli bir top-level anahtar kabul ediyor → materyal eklemek güvenlik/validasyon tarafında yeni kural gerektirmiyor.

### 1.4 Offline fallback düz metinden entity kurmuyor

- `film_planner.build_fallback_plan` (`:923-959`) entity'yi yalnızca açık **"Karakter <ad>"** bağlamından kuruyor (`_fallback_name`, `:898-920`).
- Doğrulama (probe, `.superpowers/sdd/studio-film-world/viewport_probe.py`): `"Arda kirmizi tişört giyiyor, telefonu açık, bahçede duruyor"` mesajı describe endpoint'ine gönderildiğinde **200** döndü ama `scene node count: 0` — hiçbir varlık, hiçbir node, dolayısıyla ekranda hiçbir şey yok.
- Bu, 2. inceleme turunun "uydurma entity" kararının bir sonucu (kelime büyük harfle başlıyorsa entity sayma). Karar **korunacak**; ancak kullanıcıya "tek tıkla ekle" yolu verilecek (Kısım 4).

---

## 2. Hedefler, kapsam dışı, anti-hedefler

### Hedefler

1. Film akışında oluşturulan **her görsel varlık** (character/prop/vehicle/set/other) Studio 3D viewport'unda **bir şey olarak görünmeli**.
2. Betimlemede yazılan renkler (**"kırmızı tişört"** gibi) ekranda **gerçekten o rengi** taşımalı.
3. Temsilin **asset lineage'ı dürüst** olmalı: üretilen temsil `WorldAsset` + `SceneAsset` olarak kaydedilmeli, entity'ye bağlanmalı, kullanıcının kendi asset'i geldiğinde **yerini bırakmalı**.
4. Asset'i olmayan **her node** (elle oluşturulmuş olanlar dahil) viewport'ta görünür bir yer tutucu ile gösterilmeli.
5. LLM/planner yokken düz Türkçe metinde geçen kişi adı **otomatik entity'ye dönüşmemeli**, ama kullanıcıya **tek tıkla onaylı** bir öneri olarak sunulmalı.

### Kapsam dışı

- Gerçekçi/dokulu karakter, AI ile görsel üretimi, texture/baking.
- Video render/export, NLE Faz 2 katmanı.
- Mevcut `EntityClass` → prosedürel render yolunun mimarisini değiştirmek.
- Film akışının LLM planner'ı (bu doküman planner'ın kendisini değiştirmez; yalnızca offline fallback'in **öneri** kanalını ekler).

### Anti-hedefler (bunları yapmak başarısızlık sayılır)

- Düz Türkçe metinden **otomatik** entity üretmek (2. inceleme kararı bozulmayacak).
- Canonical `entity.state["model"]["primary_asset_id"]` alanını bir **yer tutucu** asset ile doldurmak (canonical state, kullanıcı/AI kaynaklı birincil temsili anlatır).
- Continuity yazımının atomikliğini görsel üretim hatalarıyla bozmak (temsil üretilemezse plan **başarısız olmayacak**).
- Görsel üretim için yeni üçüncü taraf bağımlılığı, framework, font veya stok görsel eklemek.
- Mevcut 3D sekmesinin kullanıcıya görünen davranışını (timeline yükleme, varlık seçimi, inspector) değiştirmek.

---

## 3. Kısıtlar

- **Auth + ownership:** Yeni endpoint'ler auth zorunlu; başkasının shot'ına erişim **404**.
- **Sahiplik zinciri:** Üretilen `SceneAsset` ve `WorldAsset` kayıtları proje kullanıcısına ait olmalı; `film_planner._validate_scene_bindings` bunları zaten doğruluyor ve yeni temsil bu kurallara uymak zorunda.
- **Plan şeması kapalı:** `PLAN_SCHEMA.additionalProperties = False`. Yeni anahtar eklenirse **bilinen** ve kapalı olmalı; bilinmeyen anahtar hâlâ reddedilmeli ve mutasyon olmamalı.
- **Güvenli DOM:** `innerHTML` / `insertAdjacentHTML` ile sunucu/kullanıcı metni yazılmaz (mevcut `escapeHtml` kuralı).
- **Mevcut davranış bozulmaz:** `/api/scenes/*`, `/api/3d-jobs/*`, Studio 3D/Media akışları aynı kalır.
- **Test tabanı:** Tam suite'teki mevcut 6 alakasız baseline hatası değişmez.
- Mevcut Film spec'inin tüm kısıtları (attachment sınırları, revision/state kuralları, shot'lar arası aynı instance kimliği) geçerlidir.

---

## 4. Yaklaşımlar (seçilen ve reddedilenler)

### Seçilen: **İkisi birden** (sunucu temsili + istemci yer tutucusu)

Kullanıcı bu yaklaşımı seçti. Gerekçe: sunucu tarafı **kalıcı** ve **asset lineage'ı dürüst** bir temsil üretir (asıl çözüm); istemci tarafı yer tutucu ise **her node için** çalışan, dosya/asset gerektirmeyen bir güvenlik ağıdır (elle oluşturulan node'lar ve temsil üretilemeyen durumlar).

### Reddedilen

| Yaklaşım | Neden reddedildi |
|---|---|
| Yalnızca istemci placeholder mesh | Asset lineage yok; canonical DB temsilden habersiz kalır; kullanıcı asset'i başka bir yerde arar. Kullanıcı "ikisi birden" dedi. |
| Yalnızca sunucu prosedürel temsil | Asset'i hiç olmayan elle oluşturulmuş node'lar görünmez kalır (viewer yalnızca glTF çiziyor). |
| Film entity'leri için `EntityClass` üretip `instantiate_entity_class` çağırmak | Ek bir EntityClass + EntityInstance katmanı; Film'in canonical `WorldEntity` modelini ikinci bir instance modeliyle paralel yürütür. Film entity'sinin **tek** canonical kimliği `WorldEntity` olmalı. |
| Gerçekçi/AI ile görsel üretimi | Dilim 1 kapsamı dışı; provider bağımlılığı ve sahte başarı riski. |
| LLM planner'ı değiştirip entity üretimini serbest bırakmak | 2. inceleme kararını (uydurma entity) geri getirir; LLM sağlanmadığı ortamda da çalışmaz. |

---

## 5. Tasarım

Dört bağımsız ama sıralı parça.

### Kısım 1 — glTF materyal onarımı (`entity_system._make_gltf`)

**Sorun:** `_make_gltf` primitive'lara materyal vermiyor → hesaplanan tüm parça renkleri düşüyor, loader her şeyi tek düz renge boyuyor.

**Yapılacak:**

1. `_make_gltf` bir `materials` listesi üretir. Her kutu için `baseColorFactor = box["color"]` olan bir materyal oluşturulur.
2. **Renk normalizasyonu:** glTF `baseColorFactor` 0..1 aralığındadır. Gelen değerler 0..1 ise aynen kullanılır; herhangi bir bileşeni >1 ise tümü 255'e bölünür (0-255 kaynaklı renkler de desteklenir). Sonuç `[0,1]` aralığına clamp edilir, alfa `min(1, a)` olur.
3. **Tekilleştirme:** aynı renge sahip kutular aynı materyali paylaşır (dosya boyutu ve draw-call sayısı düşer).
4. `primitive["material"] = <materyal indeksi>` atanır.
5. Malzeme parametreleri: `metallicFactor: 0.0`, `roughnessFactor: 0.85` (mat, stüdyo hissi).
6. Üretilen glTF `media_validation._validate_gltf_json_obj` ile **geçerli** kalmalı (bu dosya `materials` dizisini kabul ediyor).
7. `_make_gltf`'in kutuyu doğrudan alan bir genel yardımcı sarmalayıcısı eklenecek (Kısım 2'nin kutuları bu yoldan geçecek):
   `build_boxes_gltf(boxes, name="Model") -> dict`.

**Etkilenen yollar:** `EntityClass` → 3D render ("Sınıf seç → 3D render"), `scene_generation` procedural fallback, `chat_media` üretim yolu. Hepsi daha önce **düz** görünüyordu; hepsi bundan sonra renkli.

**Uyumluluk:** glTF şeması değişmiyor (yalnız `materials` + `primitive.material` doluyor). Mevcut yükleyiciler ve `media_validation` etkilenmez.

### Kısım 2 — Film entity için sunucu tarafı görsel temsil (`agent_app/film_visual.py`)

**Yeni modül:** `agent_app/film_visual.py` — saf, veritabanından bağımsız kutu/glTF üretimi + `film_planner` içinden çağrılan bir kayıt yardımcısı.

**Tetikleyici:** `film_planner._upsert_entity_node` içinde. Bu, **hem** describe **hem** edit yolunu kapsar (ikisi de `apply_plan` → `_upsert_entity_node` üzerinden geçer).

**Akış (`ensure_entity_representation(entity, scene, project, user)`):**

1. `entity.state["model"]["primary_asset_id"]` **varsa** → hiçbir şey yapma. Kullanıcının/AI'ın asset'i önceliklidir; yer tutucu üretilmez.
2. `entity.kind` ∈ {`sound`, `image`} → temsil üretilmez (görsel değiller).
3. Sahnedeki mevcut binding bu entity'ye daha önce bir temsil bağlamışsa → **idempotent**: yeni asset üretilmez, mevcut korunur.
4. Aksi halde kutu listesi üretilir (aşağıya bak), glTF oluşturulur, `entity_system.write_gltf_asset` ile `SceneAsset` (file_type=`gltf`, `scene=scene`, `user=user`) yazılır.
5. `WorldAsset` oluşturulur: `kind="3d_model"`, `source="generated"`, `status="ready"`, `world_entity=entity`, `scene_asset=asset`, `analysis={"placeholder": True, "generator": "film_visual"}`. (`WorldAsset` modelinde `metadata` alanı **yoktur**; işaret `analysis` JSON'unda tutulur. `SceneAsset.metadata` alanı **vardır** ve oraya da aynı işaret yazılır.)
6. `node.asset = scene_asset` ve `binding.world_asset = world_asset` atanır; `node.components` yeniden projelendirilir.
7. **Canonical state değişmez:** `entity.state["model"]["primary_asset_id"]` **dokunulmaz**. Gerekçe: canonical state, kullanıcı/AI kaynaklı *birincil* temsili anlatır; yer tutucu bir **görsel stand-in**'dir ve binding + asset lineage ile kaydedilir. Gerçek bir asset geldiğinde (upload/2D→3D dönüşüm) `primary_asset_id` o asset'e döner ve `_upsert_entity_node` node'u gerçek asset'e yeniden bağlar — yer tutucu köşede kalır, kullanıcı istediğinde geri alabilir.

**Kutu üretimi (entity canonical state'inden):**

| Entity kind | Temsil |
|---|---|
| `character` | **Kutu mankeni (7 kutu):** kafa, gövde, üst kol ×2, alt kol ×2, bacak ×2. Kafa ve eller ten rengi; gövde/kollar/bacaklar kıyafet rengi. |
| `prop`, `vehicle`, `other` | Tek kutu `0.6 × 0.6 × 0.6`. |
| `set` | Düz kutu `4 × 0.2 × 4` (zemin lekesi). |
| `sound`, `image` | Temsil yok. |

**Renk çözümlemesi (sırayla):**

1. `state.render.material.color` bir dizi ise → doğrudan kullanılır.
2. `state.appearance.outfit.*` alanlarından bir **renk adı** ise (`"red"`, `"kırmızı"` → `red` vb.) → ad→RGB tablosundan çözülür. (`film_planner._COLORS` sözlüğü zaten kanonik adları üretiyor: `kırmızı → red`.)
3. `state.appearance.color` bir dizi ise → kullanılır.
4. Varsayılan: karakter → ten `0.86/0.76/0.68`, kıyafet `0.35/0.42/0.62`; prop → `0.70/0.70/0.75`; set → `0.30/0.33/0.36`.

**Renk adı → RGB tablosu** (`film_visual.py` içinde, tek kaynak): `red, blue, green, yellow, black, white, purple, orange, pink, gray` → 0..1 RGBA. `film_planner._COLORS` ile aynı kanonik ad kümesini kapsar.

**Yerleşim (üst üste binmeyi önleme):** Bir entity'nin canonical `transform.position` değeri `DEFAULT_TRANSFORM` (yani `[0,0,0]`) ise ve node daha önce konumlandırılmadıysa, node deterministik bir ızgara yuvasına yerleştirilir:

```
i  = sahnedeki mevcut binding sayısı (yeni binding eklenmeden önce)
x  = (i % 4) * 1.6 - 2.4
z  = (i // 4) * 1.6 - 1.2
y  = 0
```

- Slot **node `components.transform.position`** olarak yazılır, canonical state'e dokunulmaz.
- Yalnızca **yeni** binding'ler yuvaya oturur; var olan binding'in konumu (kullanıcı inspector'dan taşımış olabilir) **korunur**.
- Aynı entity her çağrıda aynı yuvada kalır → kararlı ve tekrarlanabilir.

**Hata davranışı:** Temsil üretimi başarısız olursa (dosya yazma hatası vb.) plan **başarısız olmaz**: hata loglanır, node asset'siz kalır, istemci yer tutucusu (Kısım 3) devreye girer. Continuity yazımının atomikliği bozulmaz. (Dosya yazma DB transaction'ına katılmaz; rollback'te orphan dosya kalabilir — kabul edilen küçük bir yan etki, `metadata` ile izlenebilir.)

### Kısım 3 — İstemci tarafı yer tutucu mesh (Studio 3D viewer)

**Sorun:** `loadAssetsForScene` yalnızca glTF yükler; asset'i olmayan node'lar (elle oluşturulmuşlar, temsil üretilemeyenler) hiç çizilmez.

**Yapılacak (`studio.html`):**

1. `loadAssetsForScene` içinde glTF'ler yüklendikten sonra `sceneData.nodes` taranır. Bir node'un `node.asset_id`si (veya `components.mesh.asset_id`si) yüklenmiş bir glTF ile eşleşmiyorsa **yer tutucu** üretilir.
2. Geometri: `THREE.BoxGeometry(1, 1, 1)`; malzeme `THREE.MeshStandardMaterial` (`roughness 0.85`, `metalness 0`).
3. Renk: `node.components.render.material.color` bir dizi ise o renk, değilse nötr gri (`0x8a8f98`). Renk **adı** ("red") istemcide çözülmez — ad→RGB çözümlemesi sunucudadır (Kısım 2).
4. Ölçek: node'un `components.transform.scale` `1,1,1` ise varsayılan `0.6`; başka bir değer varsa o kullanılır.
5. Dönüşüm: `components.transform.position` / `rotation` placeholder'a uygulanır. **Asset'siz node'lar için `applyNodeTransformToViewer` bugün `aid` yok diye erken çıkıyor** — bu fonksiyon placeholder'ı node id ile bulacak şekilde genişletilir.
6. Kayıt: `state.placeholderObjectMap[node.id] = mesh`. `clearCurrentRoot()` bu haritayı da temizler. `syncPhysicsBodiesFromScene` placeholder'ları da (node id eşleşmesiyle) fizik gövdesi olarak kullanabilir.
7. **Üretilmez:** `node.visible === false` olan node'lar; `node_type` ∈ {`camera`, `light`} olan node'lar; `state.assetObjectMap` içinde zaten karşılığı olan node'lar.
8. **Güvenlik:** `innerHTML`/`insertAdjacentHTML` kullanılmaz; placeholder'lar üç.js nesneleridir, DOM'a yazılmaz.

### Kısım 4 — Offline entity önerisi + tek tık onay

**Sorun:** Planner yokken "Arda bahçede duruyor" yazmak hiçbir şey üretmiyor (probe: 0 node). Kullanıcı, uydurma entity kuralı bozulmadan bu metinden yararlanabilsin istiyor.

**Kanal: plan şemasına kapalı bir `suggestions` alanı.**

- `PLAN_SCHEMA.properties["suggestions"]`: `{"type": "array", "items": {"type": "object", "additionalProperties": False, "required": ["name", "kind"], "properties": {"name": {"type": "string", "minLength": 1, "maxLength": 200}, "kind": {"type": "string", "enum": [...]}, "label": {"type": "string", "maxLength": 200}}}}`.
- **Gerekli (`required`) listede değil** → mevcut planlar ve mevcut testler geçerli kalır.
- `additionalProperties: False` korunur → **bilinmeyen anahtar hâlâ reddedilir ve mutasyon olmaz**.
- **`apply_plan` önerileri uygulamaz.** Öneriler danışma niteliğindedir; mutasyon yalnızca kullanıcı onayından sonra yapılır. Yanıt gövdesinde `suggestions` olarak döner.

**Üretim (yalnızca offline fallback):** `build_fallback_plan`, canonical world'da **olmayan** büyük harfli aday adları önerir:

- Aday: yalnız harflerden oluşan, uzunluğu ≥ 3, büyük harfle başlayan (Türkçe `İ/I` dahil) token.
- Elenir: canonical world'daki mevcut entity adları; kısa bir **stoplist** (`The, A, An, In, On, At, I, I'm, My, And, But, Then, When, While, After, Before, Bright, Light, Dark, Camera, Scene, Shot, Film, Studio, Render, Model, Asset, OK, Hayır, Evet` vb.); tamamen büyük harfli akronimler; cümle sonundaki noktalama.
- En fazla **3** öneri. Sıra: mesajda ilk görülme sırası.
- **Öneri hiçbir zaman entity oluşturmaz.** Mevcut "Karakter <ad>" açık bağlamı kuralı aynen korunur.

**Uygulama endpoint'i (tek tık):**

```
POST /api/film/shots/<shot_id>/suggestions/apply/
Body: {"name": "Arda", "kind": "character"}
```

- Auth zorunlu (`require_auth`), shot sahipliği zorunlu; **yabancı shot → 404** (mevcut `_shot_for_user` davranışı).
- Sunucu `{name, kind}` → kapalı bir plan üretir (`entities: [{name, kind, state_patch: {}}]`) → `apply_plan(..., source="edit")` ile uygular. Böylece entity **aynı** doğrulanmış yazma yolundan geçer (revision, binding, continuity, temsil üretimi dahil).
- Yanıt, describe/edit ile **aynı zarfı** taşır (`scene`, `timeline`, `camera`, `continuity`, `updated_entity_ids`, `notes`) → istemci `applyFilmPlayableResponse`'ı doğrudan yeniden kullanabilir.

**Composer UI:**

- Describe/edit yanıtı `suggestions` içerirse composer altında onay düğmeleri: `Arda'yı sahneye ekle`.
- Tıklama → `suggestions/apply` çağrılır → başarılıysa `applyFilmPlayableResponse(data, guard)` ile sahne canlı olarak yenilenir; düğme listeden düşer.
- Mevcut composer sözleşmesi **korunur**: `#film-edit-input` / `#film-chat-input` / `#film-send`, Enter/Ctrl+Enter gönderir, Shift+Enter satır atlı, `aria-live`/`busy` durumları, roving tabindex, disabled durumları.
- Düğmeler `filmState.suggestionPending` ile kilitlenir (çift gönderim engeli); geç gelen yanıt `guard` ile elenir.

---

## 6. Uygulama sırası

| Task | İçerik | Bağımlılık |
|---|---|---|
| **10** | glTF materyal onarımı + `build_boxes_gltf` yardımcısı | — |
| **11** | `film_visual.py`: sunucu tarafı Film entity temsili + `film_planner` entegrasyonu + ızgara yerleşimi | 10 |
| **12** | İstemci yer tutucu mesh'leri (`studio.html`) | — (11 ile paralel olabilir) |
| **13** | `suggestions` plan alanı + offline öneri üretimi + apply endpoint'i + composer onay düğmeleri | — |

11 ve 12 birlikte "her node görünür" garantisini verir; 13 ise "metinden entity kurma" işini güvenli biçimde açar.

---

## 7. Test stratejisi

**Task 10**
- `_make_gltf` çıktısında `materials` dizisi var, her primitive'te `material` indeksi var, `baseColorFactor` beklenen renkle eşleşiyor.
- Renk normalizasyonu: 0-255 kaynaklı renk 0-1'e bölünüyor; >1 bileşen clamp ediliyor.
- Aynı renkli kutular tek materyal paylaşıyor.
- Üretilen glTF `media_validation._validate_gltf_json_obj` ile geçerli.
- İnsan humanoid'i **en az 1 materyal** üretiyor ve o materyalin `baseColorFactor`'ı ten rengiyle eşleşiyor (loader'ın varsayılan düz rengi değil) → "renkler düşüyor" regresyonu yakalanır. (Mevcut `humanoid_boxes_from_skeleton` tüm parçalara aynı ten rengini verir; ten/kıyafet ayrımı yalnızca Kısım 2'nin Film mankeninde vardır.)

**Task 11**
- Describe sonrası: entity için **bir** `SceneAsset` (gltf) + **bir** `WorldAsset` (`source=generated`, `status=ready`, `world_entity=entity`) + node'un `asset_id`'si SceneAsset id'si.
- Karakter entity → ≥ 7 primitive; gövde materyalinin `baseColorFactor`'ı state'teki kıyafet rengiyle eşleşiyor.
- Canonical dürüstlük: `entity.state["model"]["primary_asset_id"]` **değişmemiş** (yer tutucu yazılmamış).
- **İdempotans:** aynı plan ikinci kez uygulandığında ikinci bir asset üretilmiyor.
- `primary_asset_id` **gerçek** bir asset'e bağlıysa yer tutucu üretilmiyor.
- `sound`/`image` kind için temsil üretilmiyor.
- Yeni entity'ler ızgara yuvasında, üst üste binmiyor; var olan node'nun manuel konumu korunuyor.
- Sahiplik: `WorldAsset`/`SceneAsset` proje kullanıcısına ait; `_validate_scene_bindings` geçiyor.
- Hata toleransı: temsil üretimi başarısız olursa plan yine de 200 dönüyor ve continuity yazılmış oluyor.

**Task 12**
- Mevcut Node harness'i ile: asset'i olmayan node → placeholder üretiliyor (renk + transform doğru); asset'i olan node → placeholder **üretilmiyor**; `applyNodeTransformToViewer` placeholder'ı taşıyor; `clearCurrentRoot` placeholder'ları siliyor; `visible=false` ve kamera/ışık node'ları için placeholder yok.
- Mevcut 3D sekmesi davranışları (timeline, varlık seçimi, inspector) değişmiyor.

**Task 13**
- Offline fallback "Arda ..." için **entity üretmiyor** ama `suggestions` döndürüyor; `apply_plan` önerileri **uygulamıyor** (mutasyon yok).
- Plan şeması: bilinmeyen anahtar hâlâ reddediliyor; `suggestions` kapanış şeması dışındaki bir alanı reddediyor.
- Apply endpoint: auth'suz → 401; yabancı shot → 404; kendi shot'ı → entity + node + temsil oluşuyor ve yanıt zarfı describe/edit ile aynı.
- Composer: öneri düğmesi görünüyor, tıklayınca entity oluşuyor ve viewport güncelleniyor; düğme ikinci kez tıklanamıyor; mevcut Enter/Shift+Enter sözleşmesi bozulmuyor.

---

## 8. Riskler ve kabul edilen yan etkiler

| Risk | Azaltma / kabul |
|---|---|
| Yer tutucu asset'ler asset kütüphanesini kirletir | `metadata.placeholder = True`; etiketlenebilir; kullanıcı silebilir. |
| Dosya yazma DB transaction'ına katılmaz → rollback'te orphan dosya | Kabul edildi; `metadata` ile izlenebilir. |
| `PLAN_SCHEMA`'ya yeni anahtar eklemek kapanış şemasını genişletir | Anahtar **kapalı** (`additionalProperties: False`), opsiyonel (required'da değil), ve mutasyon yapmıyor. |
| Kısım 3 ortak 3D viewer'a kod ekler (paylaşılan yüzey) | Yalnızca asset'i olmayan node'lar için; asset'li node'ların davranışı **bit-bit aynı**. |
| Renk adları Türkçe/İngilizce karışık | `film_planner._COLORS` ile aynı kanonik ad kümesi; eşleşmeyen ad → varsayılan renk. |
| WebGL yok → görsel doğrulama yapılamıyor | Kanıt: glTF içeriği (primitive/materyal sayısı, renk) + DOM durumu; headless Chrome'da WebGL yok. |
| LLM provider yok → gerçek planner round-trip'i doğrulanamıyor | `not_configured` yolu test ediliyor; offline fallback ve şema testleri kapsıyor. |

---

## 9. Builder için bırakılan işler

- Her task için tam dosya listesi ve test komutları **uygulama planında** (`writing-plans` çıktısı) belirlenecek.
- Renk adı → RGB tablosunun kesin değerleri implementer seçebilir (okunabilirlik ve ayrışma şartıyla); tasarım yalnızca *hangi kaynaktan renk gelir* sırasını ve *ad→RGB eşlemesinin var olması* gerekliliğini bağlar.
- Izgara yuvası formülü tasarımda sabit verildi; implementer bunu `film_visual.py` içinde tek bir yardımcı fonksiyonda tutar.
- Task 13'ün composer düğmesi metni/yerleşimi mevcut Film konsol tasarım diline (`dark director's console`) uyar; yeni framework/font/stok görsel yok.

---

## 10. Builder check düzeltmeleri (2026-12-06)

Tasarım dokümanı yazıldıktan sonra bağımsız bir "builder check" incelemesi yapıldı. Yedi soru soruldu; altısı tasarımın içinde zaten cevaplıydı veya proje tarafından belirlendi, biri (asset teslimi) gerçek bir kusur ortaya çıkardı. Bu bölüm cevapları bağlayıcı kılar.

### 10.1 Asset teslimi — GERÇEK KUSUR, plan dâhil edildi

**Bulgu:** `node.asset_id` bir `SceneAsset` UUID'sidir; `components.mesh.asset_id` ise bir `WorldAsset` UUID'sidir. `state.assetObjectMap` `SceneAsset` UUID'siyle eşlenir. Film yükleme yolu (`film_views.py:1132-1146`) ve 2D→3D dönüşüm yolu (`film_views.py:1349-1363`) asset'i **Film kütüphane sahnesine** (`_film_library_scene`) yazar; shot sahnesine değil. `_serialize_scene(scene, include_children=True)` ise yalnızca `scene.assets` (kendi sahnesine bağlı asset'ler) kümesini döndürür.

**Kanıt** (`.superpowers/sdd/2026-12-06-studio-visual-representation-plan/asset_delivery_probe_report.txt`): shot sahnesinin payload'ındaki `assets` listesi **boş**, `node.asset_id` ise kütüphane sahnesindeki asset'i gösteriyor.

**Sonuç:** Kullanıcının yüklediği/çevirdiği gerçek model viewport'a **hiç ulaşmıyor**. Task 12'nin yer tutucusu bu durumda kullanıcının gerçek modelini gri bir kutuyla maskeleyecek.

**Düzeltme (Kısım 2'ye eklenir):** `_serialize_scene(scene, include_children=True)` sahnenin **kendi asset'leriyle** birlikte **node'ların referans verdiği asset'leri** de (id ile tekilleştirilmiş olarak) döndürmelidir. Bu, hem Film payload'ını hem de 3D sekmesinin `/api/scenes/<id>/` yanıtını düzeltir; referans verilen asset zaten sahne sahibinin node'una bağlı olduğu için sahiplik ihlali oluşturmaz.

### 10.2 Dönüşüm (transform) önceliği

Canonical state'te **açık** bir `transform` varsa canonical değer kazanır (entity'nin dünya içi konumu canonical'dır). Canonical state'te açık transform yoksa **node'un kendi transform'u korunur** — kullanıcının taşıdığı konum bir sonraki plan uygulamasında kaybolmaz. Yerleşim (ızgara yuvası) yalnızca **yeni** binding'lere uygulanır. Node büyütmesi (`node.components`'in tamamen değiştirilmesi) bu kuralı bozmamalıdır: canonical'da açık transform yoksa node'un mevcut `components.transform` değeri yeni projeksiyona taşınır.

### 10.3 Renk çözümlemesi — şemanın izin verdiği her biçim

Canonical state şeması renk için üç biçime izin verir: **renk adı metni**, **RGB(A) dizisi** ve **`color` anahtarı taşıyan nesne**. `resolve_entity_colors` bunların üçünü de karşılamak zorundadır. Kaynak sırası:

1. `state.render.material.color`
2. `state.appearance.outfit.<anahtar>` — anahtar önceliği: `tshirt, shirt, coat, jacket, dress, skirt, pants, shoes, hat, accessories`; her değer ad / dizi / `color` nesnesi olabilir.
3. `state.appearance.colors.<anahtar>` — anahtarlar alfabetik sırayla.
4. `state.appearance.material.color`
5. Kind varsayılanı.

Ten rengi: `state.appearance.skin` (ad veya `color` nesnesi) → yoksa `DEFAULT_SKIN`.

**Renk adları Türkçe olabilir.** `film_planner._COLORS` zaten Türkçe → İngilizce renk sözlüğünü sahiplenir (`"kırmızı" -> "red"`); bu tablo ikinci bir yere kopyalanmaz, ortak bir `canonical_color_name(name)` yardımcısı üzerinden okunur. Bilinmeyen bir kelime ("turkuaz") çözülemez ve bir sonraki renk kaynağına düşer.

### 10.4 Görsel olmayan entity'ler istemcide kutu çizmemeli

`sound` ve `image` entity'ler için sunucu temsil üretmez. İstemci de bu node'lar için kutu çizmemelidir; bunun için entity **kind'i** node bileşenlerine projekte edilmelidir: `project_entity_to_node_components` çıktısındaki `components.identity.kind = entity.kind`. İstemci, `kind` bilindiğinde `sound`/`image` node'ları için yer tutucu üretmez.

### 10.5 Yer tutucu işareti

`WorldAsset` modelinde `metadata` alanı **yoktur**; işaret `WorldAsset.analysis` JSON'unda, `SceneAsset.metadata`'sında tutulur. Model değişikliği/migration gerekmez.

### 10.6 Öneri adı çakışma semantiği

- Öneri üretimi **bounded continuity snapshot'ına** göre filtrelenir (planner'ın dürüstçe görebildiği bağlam).
- Apply endpoint'i canonical çözümleme kurallarını kullanır: aynı kind ve aynı ad/slug → **entity yeniden kullanılır** (kopya oluşmaz, node güncellenir); farklı kind → **400** (`invalid_plan`).
- Ad eşleşmesi büyük/küçük harf ve slug bakımından büyük/küçük harf duyarsızdır (mevcut `ensure_world_entity` davranışı).

### 10.7 Karakter mankeni bileşimi

Manken **tam 7 kutudur**: `head`, `torso`, `hips`, `arm_l`, `arm_r`, `leg_l`, `leg_r`. `head` ten rengini, diğer altı kıyafet rengini kullanır. Eller ayrı kutu değildir (kollar kıyafet rengindedir).
