const list = document.getElementById('trips-list');
const status = document.getElementById('trips-status');
const more = document.getElementById('trips-more');
const pageSize = 10;
const trips = new Map();
const states = { unknown: 'Sin señal OBD', active: 'En curso', paused: 'Motor parado', finished: 'Finalizado', recovered: 'Recuperado' };
const dates = new Intl.DateTimeFormat('es-ES', {
  dateStyle: 'medium', timeStyle: 'short', timeZone: 'Europe/Madrid',
});
let loading = false;

function duration(value) {
  const s = Math.floor(value);
  return [Math.floor(s / 3600), Math.floor(s / 60) % 60, s % 60]
    .map(n => String(n).padStart(2, '0')).join(':');
}

function measure(value, unit, decimals = 0) {
  if (value == null) return '—';
  return value.toLocaleString('es-ES', { maximumFractionDigits: decimals }) + ' ' + unit;
}

function element(tag, text) {
  const el = document.createElement(tag);
  el.textContent = text;
  return el;
}

function card(trip) {
  const panel = document.createElement('article');
  panel.className = 'panel trip';
  panel.append(element('h2', dates.format(trip.started * 1000)), element('strong', states[trip.status]));
  const grid = document.createElement('dl');
  for (const [label, value] of [
    ['Distancia estimada', measure(trip.distance, 'km', 2)],
    ['Duración', duration(trip.duration)],
    ['Velocidad media', measure(trip.avg_speed, 'km/h', 1)],
    ['Velocidad máxima', measure(trip.max_speed, 'km/h')],
    ['RPM máximas', measure(trip.max_rpm, 'rpm')],
    ['Refrigerante máx.', measure(trip.max_coolant, '°C')],
    ['Ralentí', duration(trip.idle)],
    ['Tiempo con velocidad válida', duration(trip.measured)],
  ]) {
    const cell = document.createElement('div');
    cell.append(element('dt', label), element('dd', value));
    grid.append(cell);
  }
  panel.append(grid);
  if (trip.status === 'recovered') panel.append(element('small', 'Hasta el último guardado antes del corte.'));
  return panel;
}

export async function refreshTrips(older = false) {
  if (loading) return;
  loading = more.disabled = true;
  if (!trips.size) status.textContent = 'Cargando trayectos…';
  try {
    const params = new URLSearchParams({ limit: pageSize + 1 });
    if (older && trips.size) params.set('before', Math.min(...trips.keys()));
    const response = await fetch('/api/obd/trips?' + params, { signal: AbortSignal.timeout(6000) });
    if (!response.ok) throw new Error();
    const rows = await response.json();
    if (older || trips.size <= pageSize) more.hidden = rows.length <= pageSize;
    for (const row of rows.slice(0, pageSize)) trips.set(row.id, row);
    const ordered = [...trips.values()].sort((a, b) => b.id - a.id);
    list.replaceChildren(...ordered.map(card));
    status.textContent = trips.size ? '' : 'El primer trayecto aparecerá al arrancar el motor.';
  } catch {
    status.textContent = 'No se pudo actualizar el historial. Reintentando…';
  } finally {
    loading = more.disabled = false;
  }
}

more.onclick = () => refreshTrips(true);
setInterval(() => {
  if (!document.hidden && document.getElementById('tab-trips').classList.contains('active')) refreshTrips();
}, 10000);
