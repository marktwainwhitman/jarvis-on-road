import { loadHealth } from './health.js';
import { initSpace, renderSpace } from './space.js';
import { JarvisSocket } from './ws.js';
import { api } from './api.js';
import { loadRecommendations, render, setConnectionStatus } from './dashboard.js';
import { initLeds } from './leds.js';
import { registerServiceWorker, initInstallPrompt } from './pwa.js';

import { refreshTrips, resetTrips } from './trips.js';

function initTabs() {
  const buttons = document.querySelectorAll('nav button[data-tab]');
  const tabs = document.querySelectorAll('.tab');

  function showTab(targetId) {
    if (targetId === 'tab-health') loadHealth();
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

  const clearButton = document.getElementById('clear-history');
  const clearDialog = document.getElementById('clear-dialog');
  const clearWord = document.getElementById('clear-word');
  const clearResult = document.getElementById('clear-result');
  let clearing = false;
  socket.onopen = () => {
    setConnectionStatus('connected');
    clearButton.disabled = false;
  };
  clearButton.onclick = () => clearDialog.showModal();
  clearDialog.onclose = () => { clearWord.value = ''; };
  document.getElementById('clear-cancel').onclick = () => clearDialog.close();
  document.getElementById('clear-form').onsubmit = event => {
    event.preventDefault();
    if (clearButton.disabled || clearWord.value !== 'BORRAR') return;
    clearing = clearButton.disabled = true;
    clearResult.textContent = 'Borrando historial…';
    socket.send(JSON.stringify({ action: 'clear_history', confirm: true, confirmation: clearWord.value }));
    clearDialog.close();
  };
  const button = document.getElementById('power-off');
  const dialog = document.getElementById('power-dialog');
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
  document.getElementById('power-form').onsubmit = (event) => {
    event.preventDefault();
    if (button.disabled) return;
    waiting = button.disabled = true;
    result.textContent = 'Solicitando apagado…';
    socket.send(JSON.stringify({ action: 'shutdown', confirm: true }));
    dialog.close();
  };
  socket.onclose = () => {
    setConnectionStatus('disconnected');
    clearButton.disabled = true;
    clearDialog.close();
    if (clearing) clearResult.textContent = 'Conexión perdida. Comprueba el historial al volver.';
    clearing = false;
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
      if (data.type === 'clear_history') {
        clearing = clearButton.disabled = false;
        clearResult.textContent = data.result === 'cleared' ? 'Historial borrado.'
          : 'No se pudo completar el borrado. Comprueba el historial.';
        if (data.result !== 'denied') { resetTrips(); loadHealth(); }
        return;
      }
      if (data.type === 'shutdown') {
        waiting = false;
        result.textContent = data.result === 'accepted' ? 'Solicitud aceptada.'
          : data.result === 'offline' ? 'Servicio de apagado no disponible.' : 'Solicitud rechazada. Comprueba el servicio de apagado.';
        return;
      }
      if (data._storage) renderSpace(data._storage);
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

  initSpace();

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
