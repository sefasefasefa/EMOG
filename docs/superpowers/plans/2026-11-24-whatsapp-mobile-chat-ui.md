# WhatsApp mobil sohbet arayüzü Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Bağlanıldığında `/whatsapp/` sayfası telefonda listeyi varsayılan gösteren, üstte ayarlar/profil kontrolleri olan ve sohbete dokununca tam ekran konuşma açan bir WhatsApp benzeri arayüze kavuşsun.

**Architecture:** Django tarafı bağlanana kadar kurulum şablonunu, bağlanınca sohbet şablonunu render eder (mevcut davranış korunur). Sohbet şablonuna mobil üst çubuk + geri düğmesi eklenir. CSS mobilde sidebar'ı görünür yapar ve `.mobile-chat-open` sınıfıyla liste/konuşma görünümlerini değiştirir; `whatsapp.js` bu sınıfı `openChat`/back olaylarında yönetir. Masaüstü iki panelli düzen korunur.

**Tech Stack:** Django templates, vanilla JS, CSS media queries, Node `node:test` (JS syntax), Django `TestCase`.

**Spec:** `docs/superpowers/specs/2026-11-24-whatsapp-mobile-chat-ui-design.md`

## Global Constraints

- Ek JS kütüphanesi yok; mevcut `whatsapp.js`, `whatsapp.css`, `whatsapp.html` kullanılacak.
- API uçları ve veri modeli değişmeyecek.
- Masaüstü (>768px) iki panelli düzen aynı kalacak.
- Bağlantı kurulana kadar kurulum ekranı görünür; bağlanınca otomatik olarak sohbet ekranına yönlendirilir.

## Review Focus

- Bağlanana kadar kurulum ekranı kalmalı, bağlanınca sohbete geçilmeli; Test Task 1 Step 1.
- Mobilde sohbet listesi ekran dışında kalmamalı; Test Task 2 Step 1.
- Konuşma açıkken geri dönüş listeyi geri getirmeli; Test Task 3 Step 1.
- Ayarlar menüsü bağlantı kesme / EMOG'a dön / uzaktan komut bilgisi içermeli; Test Task 2 Step 1.
- Masaüstü düzeni bozulmamalı; Test Task 2 Step 5.

---

### Task 1: Kurulum ekranı davranışının korunması (regresyon testi)

**Files:**
- Test: `agent_app/tests_whatsapp_page.py` (create)

**Interfaces:**
- Consumes: `whatsapp_page` mevcut davranışı — bağlı değilken `agent_app/whatsapp_connect.html`, bağlıyken `agent_app/whatsapp.html`.
- Produces: yok (yalnızca test).

- [ ] **Step 1: Write the passing regression test**

Create `agent_app/tests_whatsapp_page.py` with a Django `TestCase` that creates a user + `WhatsAppSession(status='pairing_code', is_connected=False)`, logs the client in using the project's existing auth test helper, GETs `/whatsapp/`, and asserts `response.templates` contains `agent_app/whatsapp_connect.html`. Add a second test reading `whatsapp_connect.html` from disk and asserting it contains `window.location.replace('/whatsapp/')` so a successful connection moves the user to the chat screen.

- [ ] **Step 2: Run test**

Run: `python manage.py test agent_app.tests_whatsapp_page -v 2`
Expected: PASS (mevcut davranış doğrulanır; kod değişikliği yok).

- [ ] **Step 3: Commit**

`git add agent_app/tests_whatsapp_page.py && git commit -m "test(whatsapp): lock connect-screen-until-connected behavior"`

### Task 2: Mobil üst çubuk ve düzen

**Files:**
- Modify: `agent_app/templates/agent_app/whatsapp.html`
- Modify: `agent_app/static/css/whatsapp.css`

**Interfaces:**
- Consumes: existing context keys `whatsapp_connected`, `whatsapp_status`, `user_id`, `remote_enabled`.
- Produces: DOM ids `wa-mobile-topbar`, `wa-settings-btn`, `wa-settings-menu`, `wa-back-btn`, `wa-chat-list-view`, `wa-conversation-view`; CSS class `.mobile-chat-open` on `#whatsapp-page`.

- [ ] **Step 1: Write the failing static test**

Add to `agent_app/tests_whatsapp_page.py` a test reading the template and CSS files from disk and asserting all ids above exist in the template, and that the CSS contains `.mobile-chat-open` plus a `@media (max-width: 768px)` block where `.whatsapp-sidebar` is not translated off-screen.

- [ ] **Step 2: Run test to verify it fails**

Run: `python manage.py test agent_app.tests_whatsapp_page -v 2`
Expected: FAIL — ids/classes missing.

- [ ] **Step 3: Add template markup**

In `whatsapp.html`, add a mobile top bar (`wa-mobile-topbar`) with title "Sohbetler", a small profile avatar and `wa-settings-btn`; a hidden `wa-settings-menu` with links "Bağlantıyı Kes" (calls existing disconnect flow), "EMOG'a dön" (`/chat/`) and the remote-command hint. Wrap the sidebar in `wa-chat-list-view` and the `<main>` in `wa-conversation-view`, and add `wa-back-btn` in the chat header.

- [ ] **Step 4: Add CSS rules**

In `whatsapp.css` inside `@media (max-width: 768px)`: make `.whatsapp-sidebar` visible by default (`position: static; transform: none; width: 100%`), hide `.wa-conversation-view` unless `#whatsapp-page.mobile-chat-open`, hide `.wa-chat-list-view` when `.mobile-chat-open`, and show `.wa-mobile-topbar`. Leave all rules outside the media query untouched.

- [ ] **Step 5: Run tests and JS syntax check**

Run: `python manage.py test agent_app.tests_whatsapp_page -v 2 && node --check agent_app/static/js/whatsapp.js`
Expected: PASS; no CSS changes outside the media query.

- [ ] **Step 6: Commit**

`git add agent_app/templates/agent_app/whatsapp.html agent_app/static/css/whatsapp.css agent_app/tests_whatsapp_page.py && git commit -m "feat(whatsapp): mobile chat-first layout with settings bar"`

### Task 3: JS görünüm geçişi

**Files:**
- Modify: `agent_app/static/js/whatsapp.js`

**Interfaces:**
- Consumes: DOM ids from Task 2.
- Produces: `WhatsAppManager.setMobileView(view)` where `view` is `'list'` or `'chat'`; toggles `#whatsapp-page.mobile-chat-open`.

- [ ] **Step 1: Write the failing test**

Add a Node test file `agent_app/static/js/test/whatsapp-ui.test.js` that extracts/evaluates only the pure helper `mobileViewClass(view)` (exported from a tiny new module `agent_app/static/js/whatsapp-ui.js`) and asserts `mobileViewClass('chat') === 'mobile-chat-open'` and `mobileViewClass('list') === ''`.

- [ ] **Step 2: Run test to verify it fails**

Run: `node --test agent_app/static/js/test/whatsapp-ui.test.js`
Expected: FAIL — module missing.

- [ ] **Step 3: Implement helper and wire events**

Create `whatsapp-ui.js` exporting `mobileViewClass(view)`. In `whatsapp.js`, import it via global (`window.whatsappUI`), add `setMobileView(view)` that toggles the class on `#whatsapp-page`, call `setMobileView('chat')` at the end of `openChat()` and `setMobileView('list')` on `wa-back-btn` click.

- [ ] **Step 4: Run tests and syntax check**

Run: `node --test agent_app/static/js/test/whatsapp-ui.test.js && node --check agent_app/static/js/whatsapp.js`
Expected: PASS.

- [ ] **Step 5: Commit**

`git add agent_app/static/js/whatsapp.js agent_app/static/js/whatsapp-ui.js agent_app/static/js/test/whatsapp-ui.test.js && git commit -m "feat(whatsapp): switch between mobile chat list and conversation"`

## Self-review

Spec sections covered: intent (all tasks), mobile top bar + settings (Task 2), default chat list (Task 2), conversation + back (Task 3), disconnected banner (Tasks 1+2), desktop unchanged (Task 2 Step 4 constraint). No spec requirement lacks a task.
