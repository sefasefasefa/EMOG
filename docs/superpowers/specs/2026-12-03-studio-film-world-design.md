# Studio Film World — Design (C / Dilim 1)

**Tarih:** 2026-12-03  
**Durum:** Onaylandı (kullanıcı onayı: 2026-12-03)  
**Kapsam:** C vizyonunun 1. dilimi — betimleme-first, canonical dünya durumu, canlı 3D sahne oynatma, sahne altı chat ile düzenleme, kullanıcı 2D/3D model ekleme/dönüştürme. Premiere/Resolve benzeri tam NLE katmanı Faz 2.

## 1. Hedef

Kullanıcı sahneyi betimler; sistem onay beklemeden sahneyi kurar ve Studio viewport'ında oynatır. Kullanıcı oynatma altındaki chat benzeri kutudan doğal dille düzeltme verir; sistem aynı canonical dünya durumunu günceller ve sahneyi yeniden oynatır.

**Kritik hedefler:**
- Betimleme-first akış: "anlattıkça gözünün üzerinde".
- Canonical süreklilik: karakter/ev/araba/telefon/görsel/ses her şey class/instance; kemik pozu, telefon ekranı içeriği, açık/kapalı durumu gibi iç durumlar instance state'inde tutulur.
- 1-2 saate kadar filmlerde bağlam kopmaması: süreklilik LLM hafızasına değil, veri modeline dayanır.
- Kullanıcı 2D/3D model ekleyebilir; sistem asset tipini/amacını anlayıp world entity/scene node olarak yerleştirir. Gerekirse "2D -> 3D çevir", "arka plan çıkar", "rig/iskelet ekle" gibi spesifik dönüşüm işleri yapılabilir.
- Manuel düzenleme: node/timeline/property inspector ile ince ayar.
- Uzun vadeli uyum: aynı world/scene/shot modeli ileride NLE katmanı (Faz 2) ve render/export pipeline'ına bağlanabilir.

**Kapsam dışı (bu dilim):** tam sinematik fotogerçekçi render, tam NLE (çoklu video track kes/birleştir/transition/effect), lip-sync/otomatik ses prodüksiyonu, render farm. Bu dilim canlı 3D önizleme, canonical state ve asset-ingest/dönüşüm akışını kanıtlar.

## 2. Mevcut temel ve boşluk

**Mevcut:**
- `EntityClass`, `EntityInstance` — sınıf şablonu, instance, bileşenler.
- `Scene`, `SceneNode`, `SceneAsset` — sahne grafı, node, asset.
- `agent_app/entity_system.py` — humanoid iskelet, pose/physics normalize, default components.
- Studio 3D: node CRUD, timeline JSON, keyframe preview, async 3D job/provider.
- Chat medya altyapısı: attachment, job sözleşmesi, `studio_url`.
- 3D job/provider altyapısı: `SceneGenerationJob`, image_to_3d/text_to_3d hook'ları.

**Boşluklar:**
- Film/Proje omurgası yok: sahneler arası süreklilik için `FilmProject/World` modeli yok.
- Canonical state yok: "telefon ekranında ne var", "kapı açık mı", "Arda'nın tişörtü ne renk" gibi durumlar scene-local JSON'da kaybolur.
- Betimleme->sahne planlayıcısı yok: doğal dil doğrudan world state + scene graph + timeline mutasyonuna çevrilmiyor.
- Asset-ingest/understanding yok: kullanıcı yüklediği 2D/3D dosyayı sistemin "bu Arda karakteri", "bu telefon prop'u", "bu arka plan" diye anlaması ve uygun dönüşümü önermesi/uygulaması yok.
- Sahne altı edit chat yok: Studio'da oynatma altında edit komutu alan döngü yok.
- Shot/sequence/continuity modeli yok.

## 3. Önerilen mimari (A)

```text
Kullanıcı betimlemesi / edit mesajı / asset yükleme
            |
            v
   Director/Planner (LLM + kurallar + asset analizi)
            |
            +--> World Bible güncelle
            |      - EntityClass (gerektiğinde)
            |      - WorldEntityInstance (canonical kimlik/durum)
            |      - Asset/Model kaydı ve dönüşüm durumu
            |      - StateSnapshot/Continuity
            |
            +--> Scene/Shot güncelle
                   - Scene graph nodes (instance_id referanslı)
                   - Timeline/keyframes/actions/layers
                   - Camera/audio cues
            |
            v
   Studio 3D Viewport (canlı oynatma)
            ^
            |
   Alttaki chat edit kutusu -> aynı planner -> aynı state
```

**Temel ilke:** Viewport bir "render hedefi"dir; gerçek kaynak world state + scene modelidir. Yüklenen asset'ler önce anlaşılır, sonra canonical world entity/scene binding'e bağlanır.

## 4. Veri modeli (ilk dilim)

Mevcut `EntityClass/EntityInstance/Scene/SceneNode/SceneAsset` korunur; film katmanı bunlara referans verir.

| Model | Amaç | Kritik alanlar |
|---|---|---|
| `FilmProject` | Film/proje kabı | user, title, description, status, settings, active_sequence_id |
| `WorldBible` | Projenin canonical dünyası | project, summary, style_bible, continuity_rules, metadata |
| `WorldEntity` | Kalıcı varlık örneği | project, entity_class?, canonical_name, slug, kind(character/prop/vehicle/set/sound/image), components, state, identity_lock, created_from |
| `WorldAsset` | Kullanıcı/AI asset kaydı | project, world_entity?, scene_asset?, kind(2d_image/3d_model/audio/video/texture), source(upload/generated/imported), analysis, status, derived_from, transform_job_id |
| `WorldEntityStateRevision` | Durum geçmişi | world_entity, scene?, shot?, source(prompt/manual/system/asset), patch, snapshot, created_at |
| `FilmSequence` | Bölüm/sıra | project, name, order, synopsis |
| `FilmShot` | Sahne/shot | sequence, scene(FK Scene), order, title, prompt, status, duration_sec, continuity_snapshot, render_job? |
| `SceneBinding` | SceneNode <-> WorldEntity | scene, node, world_entity, world_asset?, binding_type(instance/prop/audio/camera), locked_fields |

**`WorldEntity.components/state` şeması (JSON, genişletilebilir):**
```json
{
  "identity": {"name":"Arda", "class":"Human", "locked_fields":["face","body_proportions"]},
  "appearance": {"outfit":{"tshirt":"red"}, "colors":{}},
  "transform": {"position":[0,0,0],"rotation":[0,0,0],"scale":[1,1,1]},
  "skeleton": {"rig":"humanoid_v2", "pose":{}, "bones":{}},
  "model": {
    "primary_asset_id":"wa_123",
    "representation":"3d", 
    "source_assets":["wa_2d_img","wa_3d_glb"],
    "conversion_status":"ready"
  },
  "props": {
    "phone_01": {
      "class":"Phone", "state":"on", "screen":{"app":"messages","from":"Anne","text":"Neredesin?"},
      "transform":{"attach_to":"hand_r"}
    }
  },
  "audio": {"voice_id":null, "active_cues":[]},
  "continuity": {"last_seen_shot":"shot_12", "facts":["Kırmızı tişört giyiyor","Telefonu açık"]}
}
```

**Süreklilik kuralı:** Aynı `WorldEntity` farklı shot'larda yeniden oluşturulmaz; referans verilir. Değişen sadece state revision ile yazılır. Asset dönüşse bile (`2D image -> 3D model`) aynı entity'ye bağlı yeni `WorldAsset`/revision olarak kaydedilir.

## 5. Asset ingest / 2D-3D dönüşüm

Kullanıcı film yapımı için 2D veya 3D model yükleyebilir.

**Ingest akışı:**
1. **Upload:** Dosya `SceneAsset`/`WorldAsset` olarak kaydedilir.
2. **Analyze:** Sistem türünü anlar: 2D görsel, 3D model (GLB/GLTF), ses, video, texture/background. Mümkünse "karakter mi, prop mu, ortam mı, telefon ekranı mı" analizi yapılır.
3. **Bind suggestion/auto-bind:** Mevcut bir `WorldEntity` ile eşleşirse ona bağlar; yoksa yeni entity/class önerir veya bağlam yeterliyse oluşturur.
4. **Transform (isteğe bağlı):** Kullanıcı veya betimleme "bunu 3D yap", "arka planı çıkar", "iskelet ekle", "bu karaktere rig uygula" derse async job açılır.

**İlk dilim dönüşüm kapsamı:**
- 2D görsel -> 3D job: mevcut `SceneGenerationJob image_to_3d` provider hook'u üzerinden; provider yoksa açıklayıcı failed/not-configured.
- 3D GLB/GLTF -> doğrudan sahneye entity/asset olarak bağlama.
- 2D görsel -> sahne plane/background/reference prop olarak yerleştirme (dönüşüm olmasa bile kullanılabilir).
- "2D'yi 3D'ye çevir" chat/edit komutu: ilgili `WorldAsset` için dönüşüm job'u başlatır, tamamlanınca aynı entity'nin `primary_asset_id`'sini günceller.

**Guardrail:** Dönüşüm, kimlik kilitli alanları (`face`, `body_proportions` vb.) değiştirmeden yapılmaya çalışılır; büyük görsel sapmada yeni revision ve kullanıcıya görünür not üretilir.

## 6. Betimleme -> sahne akışı

1. **Intent/plan:** Kullanıcı mesajı/asset aksiyonu Director planner'a gider. Çıktı yapılandırılmış plan: `entities_to_ensure`, `assets_to_bind`, `asset_transforms`, `scene_updates`, `timeline_actions`, `camera`, `notes`.
2. **Entity resolve:** İsim/rol/bağlama göre mevcut `WorldEntity` bulunur; yoksa yeni class/instance oluşturulur. Kilitli kimlik alanları korunur.
3. **Asset resolve:** Yüklenen 2D/3D model uygun entity'ye bağlanır; gerekiyorsa dönüşüm job'u planlanır.
4. **State patch:** "tişört mavi", "telefonu aç, ekranda anne mesajı", "bu 2D görseli 3D yap" gibi değişiklikler revision/job olarak yazılır.
5. **Scene bind:** SceneNode'lar ilgili `WorldEntity/WorldAsset`'e bağlanır; node components state'ten türetilir.
6. **Timeline/camera:** Aksiyonlar keyframe/action track'e yazılır.
7. **Canlı oynatma:** Studio viewport scene JSON + timeline state'i alır, oynatır.
8. **Edit chat:** Alt kutudan gelen düzeltme aynı akışa girer.

**Guardrail:** Planner LLM serbest metin döndürmez; JSON schema validate edilir. Geçersiz plan uygulanmaz.

## 7. Studio UX (ilk dilim)

Studio'ya yeni **Film** modu/sekmesi:
- **Üst:** Film projesi seçimi, sekans/shot listesi.
- **Orta:** Mevcut 3D viewport + timeline scrub/play.
- **Sol/Library:** World entities, yüklenen 2D/3D asset'ler, dönüşüm durumu.
- **Sağ:** Seçili varlık inspector (identity, appearance, model/assets, skeleton/pose, props, audio, continuity facts). Manuel düzenleme burada.
- **Alt:** Chat benzeri "Sahneyi betimle / düzelt / bu modeli 3D yap" kutusu.
- **Durum görünürlüğü:** "Arda (canonical) / Model: 3D GLB / Telefon: açık / Ekran: Anne mesajı" gibi continuity chip'leri.

Manuel düzenleme, chat düzenleme ve asset dönüşümü aynı `WorldEntity` state/revision yolunu kullanır.

## 8. API yüzeyi (taslak)

```text
GET/POST  /api/film/projects/
GET/PATCH /api/film/projects/<id>/
GET/POST  /api/film/projects/<id>/entities/
PATCH     /api/film/entities/<id>/            # manuel state patch
GET       /api/film/entities/<id>/revisions/
POST      /api/film/projects/<id>/assets/     # 2D/3D upload
POST      /api/film/assets/<id>/analyze/
POST      /api/film/assets/<id>/convert/      # 2d->3d, rig, etc.
GET/POST  /api/film/projects/<id>/sequences/
GET/POST  /api/film/sequences/<id>/shots/
POST      /api/film/shots/<id>/describe/      # betimle -> plan -> uygula -> oynat
POST      /api/film/shots/<id>/edit/          # alttaki chat edit
POST      /api/film/shots/<id>/render/        # Faz 2’ye köprü; bu dilimde stub/limited
```

`describe/edit/convert` yanıtı: güncellenen entity/asset id'leri, job id varsa durumu, scene diff özeti, oynatma için `scene`, `timeline`, `camera`, `continuity`.

## 9. Süreklilik / 1-2 saat film stratejisi

- **Canonical entity ID:** Aynı karakter/nesne her shot'ta aynı `WorldEntity` id'siyle bağlanır.
- **State revision log:** Her değişiklik patch olarak saklanır; "n. dakikada neydi" izlenebilir.
- **Continuity snapshot:** Her shot kaydı, kullanılan entity'lerin özet durumunu saklar. LLM prompt'u tüm filmi değil, ilgili entity snapshot + son N shot özeti alır.
- **Asset lineage:** 2D kaynak, türetilmiş 3D model, rig’li varyant aynı entity/asset lineage'a bağlanır.
- **Chunked production:** 1-2 saat film tek render değil; sequence -> shot -> render job.
- **Identity lock:** Yüz/vücut oranı/ses kimliği gibi alanlar `locked_fields` ile korunur.

## 10. Fazlar

| Faz | Çıktı | Kabul |
|---|---|---|
| **Faz 1 (bu dilim)** | World model + betimle->sahne kur->oynat + alttan chat edit + manuel inspector + 2D/3D asset ingest/dönüşüm job akışı | Kullanıcı betimleyince sahne oynar; düzeltme yazınca aynı entity state güncellenir; 2D/3D asset yüklenir, anlaşılır, entity’ye bağlanır; 2D->3D dönüşüm isteği job olarak işlenir. |
| Faz 2 | NLE katmanı: çoklu track, clip kes/birleştir, ses/müzik, transition, render/export | Shot'lar birleştirilip video export alınır. |
| Faz 3 | Gelişmiş prodüksiyon: lip-sync, gelişmiş rig/animasyon, sinematik render, job queue scaling | 1-2 saat film pipeline'ı operasyonel. |

## 11. Test ve doğrulama

- Model/API: world entity resolve, state revision, continuity snapshot, scene binding, asset lineage.
- Asset ingest: 2D image, 3D GLB/GLTF upload; yanlış tür reddi; metadata/analysis kaydı.
- Convert: "2D -> 3D" isteği job oluşturur; provider yoksa açıklayıcı durum; tamamlanınca aynı entity `primary_asset_id` güncellenir.
- Planner: şema validasyonu, invalid JSON reject, identity lock korunumu.
- UI: betimle->oynat, alttan edit->state update->yeniden oynat, asset yükle->bağla->dönüştür.
- Süreklilik senaryosu: "Arda kırmızı tişört + telefonu açık" shot 1; shot 2'de sadece mekan değişir; Arda/telefon durumu korunur; 2D telefondan üretilen 3D model aynı entity lineage'ına bağlanır.
- Güvenlik: auth/scope, input validation, upload sniffing, prompt injection'a karşı planner çıktısı schema-only uygulanır.

## 12. Riskler

- **LLM plan kalitesi:** Serbest betimlemeyi doğru state patch'e çevirmek zor. Mitigasyon: strict JSON schema, küçük tool/action seti, başarısız planda no-op + açıklama.
- **2D->3D kalite/provider bağımlılığı:** Harici provider yoksa gerçek 3D dönüşüm sınırlı. Mitigasyon: job/provider capability; yoksa 2D plane/reference fallback + net durum.
- **3D kalite sınırı:** Viewport sinematik değil. Kullanıcı beklentisi "film gibi izle" olursa render katmanı gerekecek.
- **Model karmaşıklığı:** Mevcut Scene/Entity + World modelleri çift gerçeklik yaratabilir. Mitigasyon: WorldEntity canonical, SceneNode binding projection.
- **Uzun film maliyeti:** 1-2 saat render/export ağır. Mitigasyon: shot chunk, async job, düşük çözünürlük önizleme.

## 13. Onay soruları

Onaylarsan sıradaki adım `writing-plans` ile uygulanabilir implementation planını yazmak olacak. Bu varsayımlar doğru mu?

1. İlk oynatma hedefi **canlı 3D Studio viewport**; gerçek video render/export ayrı "Render Et" aksiyonu (Faz 1'de sınırlı/stub olabilir).
2. 2D->3D gibi dönüşümler **async job** olarak işlenir: provider/config varsa gerçek dönüşüm, yoksa net "yapılandırılmadı/fallback" durumu; aynı entity lineage korunur.
3. Betimleme/edit çıktısı **LLM serbest metin değil, validate edilen JSON plan** ile uygulanacak.
