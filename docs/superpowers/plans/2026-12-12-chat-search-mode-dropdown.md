# Chat Search Mode Dropdown Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Chat input'unun solundaki filtre tuşu, üstünde açılan bir dropdown menüyle arama modlarını (şimdilik Deep Search) seçmeye yarayıp seçilen mod komutunu input'a yazsın; yeni modlar tek bir veri satırıyla eklenebilsin.

**Architecture:** Tek şablonda (`agent_app/templates/agent_app/chat.html`) tuş relative bir sarmalayıcıya alınır; içine theme ile uyumlu, tuşun üstüne konumlanan bir `role="menu"` dropdown konur. Dropdown maddeleri JS'teki `SEARCH_MODES` dizisinden üretilir; madde seçimi mevcut `#deepsearch` davranışını (`chatInput.value = command`, focus, gönderme yok) korur. Backend değişmez.

**Tech Stack:** Django template (inline CSS + vanilla JS), mevcut CSS değişkenleri, `django.test.SimpleTestCase`.

**Spec:** `docs/superpowers/specs/2026-12-12-chat-search-mode-dropdown-design.md`

## Global Constraints

- Backend'e dokunma: yeni view, endpoint veya komut işleme eklenmez.
- Üretim kodu yalnızca `agent_app/templates/agent_app/chat.html` dosyasında değişir; yeni test dosyası: `agent_app/tests_chat_search_dropdown.py`.
- Görünüm için mevcut `.model-dropdown` stili ve CSS değişkenleri (`--bg-elev`, `--border`, `--shadow-lg`, `--card-hover`, `--accent-bg`, `--accent`) kullanılır; yeni renk sabiti eklenmez.
- Komut yazma davranışı korunur: mesaj otomatik gönderilmez, textarea'a odaklanılır.
- Yeni mod eklemek yalnızca `SEARCH_MODES` dizisine bir satır eklemeyi gerektirir; HTML düzenlenmez.
- Test komutu: `python manage.py test agent_app.tests_chat_search_dropdown -v 2` (çalışma dizini repo kökü).

## Review Focus

- **Tuşa tekrar basmak:** menü açıkken tuş kapanmalı, `aria-expanded` `false` olmalı — test: `test_toggle_button_closes_open_menu` (string assertions: `.classList.toggle('open')` ve `setAttribute('aria-expanded', ...)`).
- **Dışarı tıklamak:** menü dışındaki bir tıklama menüyü kapatmalı, gizli menüye tıklamak hata vermemeli — test: `test_outside_click_closes_menu`.
- **Escape tuşu:** menü açıkken Escape kapatmalı ve odak tuşa dönmeli — test: `test_escape_closes_menu_and_restores_focus`.
- **Madde seçimi:** `#deepsearch` input'a yazılmalı, `form.submit()` / `requestSubmit()` çağrılmamalı, odak input'da olmalı — test: `test_mode_selection_writes_command_without_sending`.
- **Dar ekran:** menü ekran dışına taşmamalı; `@media (max-width: 767px)` bloğunda genişlik/konum kuralı olmalı — test: `test_mobile_dropdown_bounds`.

---

### Task 1: Dropdown altyapısı + Deep Search maddesi

**Files:**
- Modify: `agent_app/templates/agent_app/chat.html:609-614` (CSS), `:785-801` (mobil CSS), `:964-978` (HTML), `:4070-4081` (JS)
- Create: `agent_app/tests_chat_search_dropdown.py`

**Interfaces:**
- Consumes: `chatInput` (mevcut textarea reference, aynı dosyada tanımlı), `$()` yardımcı fonksiyonu, mevcut `chat-search-btn` SVG'si.
- Produces: `SEARCH_MODES` dizisi (her eleman: `{ id, label, description, icon, command }`), `renderSearchModes()`, `openSearchMenu()`, `closeSearchMenu()`, `setActiveMode(modeId)`; `[data-mode]` özniteliğiyle işaretlenmiş menü maddeleri.

- [ ] **Step 1: Write the failing test**

`agent_app/tests_chat_search_dropdown.py` dosyasını oluştur; `django.test.SimpleTestCase` kullanarak `chat.html` içeriğini oku ve şunları doğrula:

```python
from pathlib import Path
from django.test import SimpleTestCase

HTML = (Path(__file__).resolve().parent / 'templates' / 'agent_app' / 'chat.html').read_text(encoding='utf-8')


class ChatSearchDropdownTests(SimpleTestCase):
    def test_button_is_menu_trigger(self):
        self.assertIn('id="chat-search-selector"', HTML)
        self.assertIn('id="chat-search-btn"', HTML)
        self.assertIn('aria-haspopup="menu"', HTML)
        self.assertIn('id="chat-search-dropdown"', HTML)
        self.assertIn('id="chat-search-menu"', HTML)
        self.assertIn('role="menu"', HTML)

    def test_modes_are_data_driven(self):
        self.assertIn('const SEARCH_MODES', HTML)
        self.assertIn("label: 'Deep Search'", HTML)
        self.assertIn("command: '#deepsearch'", HTML)
        self.assertIn('data-mode=', HTML)
        self.assertNotIn('tek buton, tiklandiginda #deepsearch yazar', HTML)

    def test_dropdown_styles_anchor_above_button(self):
        self.assertIn('.chat-search-selector.open .chat-search-dropdown', HTML)
        self.assertIn('bottom: calc(100% + 8px)', HTML)
        self.assertIn('visibility: hidden', HTML)

    def test_toggle_button_closes_open_menu(self):
        self.assertIn("classList.toggle('open')", HTML)
        self.assertIn("setAttribute('aria-expanded'", HTML)

    def test_outside_click_closes_menu(self):
        self.assertIn("closest('#chat-search-selector')", HTML)

    def test_escape_closes_menu_and_restores_focus(self):
        self.assertIn("e.key === 'Escape'", HTML)
        self.assertIn('chatSearchBtn.focus()', HTML)

    def test_mode_selection_writes_command_without_sending(self):
        self.assertIn('chatInput.value = mode.command', HTML)
        self.assertNotIn('chatForm.requestSubmit()', HTML)

    def test_mobile_dropdown_bounds(self):
        mobile_block = HTML.split('@media (max-width: 767px)')[1].split('@media (max-width: 480px)')[0]
        self.assertIn('.chat-search-selector', mobile_block)
        self.assertIn('max-width: calc(100vw', mobile_block)
```

- [ ] **Step 2: Run test to verify it fails**

Run: `python manage.py test agent_app.tests_chat_search_dropdown -v 2`
Expected: FAIL (aradığı string'ler şablonda yok).

- [ ] **Step 3: Implement HTML wrapper and dropdown markup**

`agent_app/templates/agent_app/chat.html` dosyasında `#chat-search-btn` satırını bir `<div class="chat-search-selector" id="chat-search-selector">` içine al. Tuşa `aria-haspopup="menu"`, `aria-expanded="false"`, `aria-label="Arama modları"`, `title="Arama modları"` ekle; mevcut SVG'yi değiştirme. Sarmalayıcıya tuşun hemen ardından boş bir `<div class="chat-search-dropdown" id="chat-search-dropdown" role="menu" aria-label="Arama modları"><div class="chat-search-menu" id="chat-search-menu"></div></div>` koy. Diğer tuşların (`#chat-attach-btn`, `#chat-send`) işaretlemesini değiştirme.

- [ ] **Step 4: Implement dropdown CSS**

`.input-actions` CSS'inin hemen altına `.chat-search-selector { position: relative; z-index: 30; }`, `.chat-search-dropdown { position: absolute; bottom: calc(100% + 8px); left: 0; min-width: 220px; max-width: min(300px, calc(100vw - 32px)); background: var(--bg-elev); border: 1px solid var(--border); border-radius: 10px; box-shadow: var(--shadow-lg); padding: 8px; z-index: 1000; opacity: 0; visibility: hidden; transform: translateY(8px); transition: all 150ms; }`, `.chat-search-selector.open .chat-search-dropdown { opacity: 1; visibility: visible; transform: translateY(0); }` ekle. Menü içi için `.chat-search-menu` (flex column), `.chat-search-item` (tam genişlik, min-height 40px, hover/focus'ta `--card-hover`, `.active` için `--accent-bg`/`--accent`), `.chat-search-item-icon`, `.chat-search-item-text`, `.chat-search-item-label`, `.chat-search-item-desc` stillerini `.model-item` görsel diliyle tanımla.

- [ ] **Step 5: Implement mobile CSS**

`@media (max-width: 767px)` bloğuna `.chat-search-selector { flex: 1; }`, `.chat-search-selector .chat-search-btn { width: 100%; justify-content: center; }`, `.chat-search-dropdown { left: 0; right: 0; max-width: calc(100vw - 24px); }` ekle.

- [ ] **Step 6: Implement JS data list and rendering**

Mevcut "Deep search button - tek buton..." yorumunu ve dinleyicisini kaldır. Yerine, aynı konuma `SEARCH_MODES` dizisini koy: tek eleman `{ id: 'deep-search', label: 'Deep Search', description: 'Konuyu derinlemesine araştır', icon: <mevcut filtre SVG'si>, command: '#deepsearch' }`. `renderSearchModes()` fonksiyonunu yaz: `#chat-search-menu` içini `SEARCH_MODES` dizisinden `<button type="button" role="menuitem" class="chat-search-item" data-mode="<id>">` maddeleriyle doldur (ikon, label, description); `setActiveMode(modeId)` aktif sınıfı yönetsin. Başlangıçta `renderSearchModes()` çağrılsın.

- [ ] **Step 7: Implement open/close and selection behavior**

`openSearchMenu()` / `closeSearchMenu()` fonksiyonları `.open` sınıfını ve `aria-expanded` value'sunu yönetsin. `#chat-search-btn` tıklamasında `classList.toggle('open')` ile aç/kapat. `#chat-search-menu` üzerinde delegation ile `[data-mode]` tıklamasını yakala: ilgili modu bul, `chatInput.value = mode.command`, textarea yüksekliğini mevcut koddaki gibi (`style.height = 'auto'` sonra `scrollHeight`) ayarla, `chatInput.focus()`, `setActiveMode(mode.id)`, `closeSearchMenu()`. Form gönderimi çağrılmasın. `document` tıklamasında `e.target.closest('#chat-search-selector')` yoksa kapat; `keydown`da `e.key === 'Escape'` ise kapat ve `chatSearchBtn.focus()` çağır.

- [ ] **Step 8: Run test to verify it passes**

Run: `python manage.py test agent_app.tests_chat_search_dropdown -v 2`
Expected: PASS (9 test).

- [ ] **Step 9: Commit**

```bash
git add agent_app/templates/agent_app/chat.html agent_app/tests_chat_search_dropdown.py docs/superpowers/specs/2026-12-12-chat-search-mode-dropdown-design.md docs/superpowers/plans/2026-12-12-chat-search-mode-dropdown.md
git commit -m "feat: add extensible chat search mode dropdown"
```
