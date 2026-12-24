import { requestNotificationPermission } from './pwa.js';

const banner = document.getElementById('space-alert');
const text = document.getElementById('space-text');
const meter = document.getElementById('space-meter');
const enable = document.getElementById('space-enable');
const note = document.getElementById('space-note');
const supported = window.isSecureContext && 'Notification' in window && 'serviceWorker' in navigator;
const gb = bytes => (bytes / 1e9).toLocaleString('es-ES', { maximumFractionDigits: 2 }) + ' GB';
let notified;
let latest;

async function notify(level, body) {
  if (!supported || Notification.permission !== 'granted' || notified === level) return;
  notified = level;
  try {
    const registration = await navigator.serviceWorker.getRegistration();
    if (!registration) throw new Error();
    await registration.showNotification('JARVIS · Almacenamiento', {
      body, tag: 'jarvis-storage', icon: '/static/icons/icon-192.png',
    });
  } catch {
    note.textContent = 'No se pudo enviar la notificación del sistema. El aviso sigue visible en JARVIS.';
  }
}

export function renderSpace(data) {
  latest = data;
  if (data.level === 'unknown') {
    text.textContent = 'No se pudo medir el espacio disponible.';
    meter.hidden = true;
    return;
  }
  const percent = 100 * data.free / data.total;
  const summary = gb(data.free) + ' libres de ' + gb(data.total) +
    ' (' + percent.toLocaleString('es-ES', { maximumFractionDigits: 1 }) + ' % libre)';
  text.textContent = summary;
  meter.hidden = false;
  meter.value = percent;
  banner.hidden = data.level === 'ok';
  if (banner.hidden) {
    notified = null;
    return;
  }
  const body = (data.level === 'critical' ? 'Espacio crítico' : 'Poco espacio') + ' en la Raspberry · ' + summary;
  if (banner.textContent !== body) banner.textContent = body;
  banner.dataset.level = data.level;
  notify(data.level, body);
}

export function initSpace() {
  const permissions = () => {
    enable.hidden = !supported || Notification.permission !== 'default';
    note.textContent = supported && Notification.permission === 'granted'
      ? 'Notificaciones habilitadas mientras la app recibe datos.'
      : 'Avisos dentro de JARVIS. Las notificaciones del móvil requieren HTTPS y permiso.';
  };
  permissions();
  enable.onclick = async () => {
    await requestNotificationPermission();
    permissions();
    if (latest) renderSpace(latest);
  };
  async function check() {
    try {
      const res = await fetch('/api/storage', { cache: 'no-store' });
      if (!res.ok) throw new Error();
      renderSpace(await res.json());
    } catch {
      text.textContent = 'Sin conexión con la Raspberry. No se pudo actualizar el espacio.';
      meter.hidden = true;
    }
  }
  check();
  setInterval(check, 60000);
  document.addEventListener('visibilitychange', () => { if (!document.hidden) check(); });
}
