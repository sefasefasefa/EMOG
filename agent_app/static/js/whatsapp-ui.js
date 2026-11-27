/**
 * Mobil sohbet/konuşma görünümü yardımcıları.
 * Tarayıcıda window.whatsappUI, Node testlerinde module.exports olarak açılır.
 */
(function (root, factory) {
  const api = factory();
  if (typeof module === 'object' && module.exports) module.exports = api;
  else root.whatsappUI = api;
})(typeof self !== 'undefined' ? self : this, function () {
  function mobileViewClass(view) {
    return view === 'chat' ? 'mobile-chat-open' : '';
  }
  return { mobileViewClass };
});
