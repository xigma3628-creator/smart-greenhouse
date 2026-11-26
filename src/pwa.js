const badge = () => document.getElementById('pwa-offline-badge');
const toast = () => document.getElementById('pwa-update-toast');
let refreshing = false;

function syncOnline() {
  const el = badge();
  if (el) el.classList.toggle('hidden', navigator.onLine !== false);
}

function showUpdate(registration) {
  const el = toast();
  if (el) el.classList.remove('hidden');
  if (window.__pwa) window.__pwa.registration = registration;
}

export function initPwa() {
  syncOnline();
  window.addEventListener('online', syncOnline);
  window.addEventListener('offline', syncOnline);

  const button = document.getElementById('pwa-update-btn');
  button?.addEventListener('click', () => {
    const registration = window.__pwa?.registration;
    refreshing = true;
    if (registration?.waiting) registration.waiting.postMessage({ type: 'SKIP_WAITING' });
    else location.reload();
  });

  if (!('serviceWorker' in navigator) || !/^https?:$/.test(location.protocol)) return;
  navigator.serviceWorker.addEventListener('controllerchange', () => {
    if (refreshing) location.reload();
  });
  navigator.serviceWorker.register('./sw.js', { scope: './', updateViaCache: 'none' }).then((registration) => {
    window.__pwa = {
      registration,
      get updateReady() { return Boolean(registration.waiting); },
      get refreshing() { return refreshing; },
    };
    const watch = () => {
      if (registration.waiting && navigator.serviceWorker.controller) showUpdate(registration);
    };
    watch();
    registration.addEventListener('updatefound', () => {
      const installing = registration.installing;
      installing?.addEventListener('statechange', () => {
        if (installing.state === 'installed' && navigator.serviceWorker.controller) showUpdate(registration);
      });
    });
  }).catch((error) => {
    console.warn('Service worker registration failed:', error);
  });
}