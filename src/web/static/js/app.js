import { JarvisSocket } from './ws.js';
import { api } from './api.js';
import { loadRecommendations, render, setConnectionStatus } from './dashboard.js';
import { initLeds } from './leds.js';
import { registerServiceWorker, initInstallPrompt } from './pwa.js';

import { refreshTrips } from './trips.js';

function initTabs() {
  const buttons = document.querySelectorAll('nav button[data-tab]');
  const tabs = document.querySelectorAll('.tab');

  function showTab(targetId) {
    if (targetId === 'tab-trips') refreshTrips();
    tabs.forEach((tab) => tab.classList.toggle('active', tab.id === targetId));
    buttons.forEach((btn) => btn.classList.toggle('active', btn.dataset.tab === targetId));
  }

  buttons.forEach((btn) => {
    btn.addEventListener('click', () => showTab(btn.dataset.tab));
  });
}

function startWebSocket() {
  const socket = new JarvisSocket();

  socket.onopen = () => setConnectionStatus('connected');
  const button = document.getElementById('power-off');
  const dialog = document.getElementById('power-dialog');
  const key = document.getElementById('power-key');
  const status = document.getElementById('power-state');
  const result = document.getElementById('power-result');
  const states = {
    manual: 'Apagado manual disponible · SAI sin activar',
    usb: 'Alimentación USB',
    backup: 'Sin USB · funcionando con la reserva',
    low: 'Reserva baja',
    pending: 'Apagado solicitado',
  };
  let waiting = false;
  button.onclick = () => dialog.showModal();
  document.getElementById('power-cancel').onclick = () => dialog.close();
  dialog.onclose = () => { key.value = ''; };
  document.getElementById('power-form').onsubmit = (event) => {
    event.preventDefault();
    if (button.disabled) return;
    waiting = button.disabled = true;
    result.textContent = 'Solicitando apagado…';
    socket.send(JSON.stringify({ action: 'shutdown', confirm: true, key: key.value }));
    dialog.close();
  };
  socket.onclose = () => {
    setConnectionStatus('disconnected');
    button.disabled = true;
    dialog.close();
    status.textContent = 'Sin conexión';
    if (waiting) result.textContent = 'No se pudo confirmar la solicitud.';
    waiting = false;
  };
  socket.onerror = () => setConnectionStatus('disconnected');
  socket.onmessage = (raw) => {
    try {
      const data = JSON.parse(raw);
      if (data.type === 'shutdown') {
        waiting = false;
        result.textContent = data.result === 'accepted' ? 'Solicitud aceptada.'
          : data.result === 'offline' ? 'Servicio de apagado no disponible.' : 'Solicitud rechazada. Revisa la clave.';
        return;
      }
      status.textContent = states[data.power] || 'Servicio de apagado no disponible';
      button.disabled = waiting || !['usb', 'manual', 'backup'].includes(data.power);
      render(data);
    } catch (err) {
      console.error('Error parseando datos del WebSocket:', err);
    }
  };

  socket.connect();
  return socket;
}

async function fallbackPolling() {
  try {
    const data = await api.obdData();
    render(data);
    setConnectionStatus('connected');
  } catch (err) {
    console.error('Error en polling REST:', err);
    setConnectionStatus('disconnected');
  }
}

async function init() {
  initTabs();

  await registerServiceWorker();
  initInstallPrompt();

  // La arquitectura para notificaciones del sistema está lista en pwa.js.
  // Se solicitará permiso en respuesta a una interacción del usuario en fases futuras.

  await loadRecommendations();
  await initLeds();

  if (window.WebSocket) {
    const socket = startWebSocket();

    // Cuando el documento se vuelve visible, forzar una actualización inmediata.
    document.addEventListener('visibilitychange', () => {
      if (document.visibilityState === 'visible') {
        fallbackPolling();
      }
    });

    window.addEventListener('beforeunload', () => socket.close());
  } else {
    await fallbackPolling();
    setInterval(fallbackPolling, 1000);
  }
}

init().catch((err) => console.error('Error iniciando la app:', err));
