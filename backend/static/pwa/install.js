(() => {
  if (!window.isSecureContext || !navigator.serviceWorker) return;
  navigator.serviceWorker.register('/sw.js', { scope: '/', updateViaCache: 'none' })
    .catch(() => { /* The live dashboard also works without offline support. */ });

  const standalone = window.matchMedia('(display-mode: standalone)');
  const actions = document.querySelector('.header-actions');
  let button;
  let pending;
  function clearOffer() {
    pending = null;
    button?.remove();
    button = null;
  }

  window.addEventListener('appinstalled', clearOffer);
  standalone.addEventListener?.('change', clearOffer);
  window.addEventListener('beforeinstallprompt', event => {
    if (!actions || standalone.matches || navigator.standalone || typeof event.prompt !== 'function') return;
    event.preventDefault();
    pending = event;
    if (button) return;
    button = document.createElement('button');
    button.type = 'button';
    button.id = 'pwa-install';
    button.className = 'theme-toggle';
    button.textContent = 'Install app';
    button.addEventListener('click', async () => {
      const offer = pending;
      clearOffer();
      if (!offer || standalone.matches || navigator.standalone) return;
      try {
        await offer.prompt();
      } catch {
        // A prompt can expire; wait for another browser offer.
      }
    });
    actions.append(button);
  });
})();
