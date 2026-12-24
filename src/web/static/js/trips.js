import { PID_LABELS, PID_UNITS } from './config.js';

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
let generation = 0;

export function resetTrips() {
  generation++;
  if (trendPanel.open) loadTrends();
  trips.clear();
  list.replaceChildren();
  more.hidden = true;
  status.textContent = '';
  if (!loading) refreshTrips();
}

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
    ...(trip.fuel_l == null ? [] : [
      ['Distancia ECU¹', measure(trip.ecu_km, 'km', 1)],
      ['Combustible ECU¹', measure(trip.fuel_l, 'L', 2)],
      ['Consumo medio ECU¹', measure(trip.ecu_km >= 1 && trip.fuel_l > 0
        ? 100 * trip.fuel_l / trip.ecu_km : null, 'L/100 km', 2)],
    ]),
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
  if (trip.fuel_l != null) panel.append(element('small',
    '¹ Diferencia entre lecturas 09 17. Experimental, puede faltar el tramo final.'));
  if (trip.status === 'recovered') panel.append(element('small', 'Hasta el último guardado antes del corte.'));
  return panel;
}

export async function refreshTrips(older = false) {
  if (loading) return;
  const request = generation;
  loading = more.disabled = true;
  if (!trips.size) status.textContent = 'Cargando trayectos…';
  try {
    const params = new URLSearchParams({ limit: pageSize + 1 });
    if (older && trips.size) params.set('before', Math.min(...trips.keys()));
    const response = await fetch('/api/obd/trips?' + params, { signal: AbortSignal.timeout(6000) });
    if (!response.ok) throw new Error();
    const rows = await response.json();
    if (request !== generation) return;
    if (!older && (!rows.length || (trips.size && trips.get(rows[0].id)?.started !== rows[0].started))) trips.clear();
    if (older || trips.size <= pageSize) more.hidden = rows.length <= pageSize;
    for (const row of rows.slice(0, pageSize)) trips.set(row.id, row);
    const ordered = [...trips.values()].sort((a, b) => b.id - a.id);
    list.replaceChildren(...ordered.map(card));
    status.textContent = trips.size ? '' : 'El primer trayecto aparecerá al arrancar el motor.';
  } catch {
    status.textContent = 'No se pudo actualizar el historial. Reintentando…';
  } finally {
    loading = more.disabled = false;
    if (request !== generation) refreshTrips();
  }
}

more.onclick = () => refreshTrips(true);
setInterval(() => {
  if (!document.hidden && document.getElementById('tab-trips').classList.contains('active')) refreshTrips();
}, 10000);

function scannerTable(rows, headings) {
  const table = document.createElement('table');
  for (const [index, values] of [headings, ...rows].entries()) {
    const row = table.insertRow();
    for (const value of values) row.append(element(index ? 'td' : 'th', value));
  }
  return table;
}

const scanner = document.getElementById('scanner-panel');
scanner.ontoggle = async () => {
  const report = document.getElementById('scanner-report');
  if (!scanner.open || report.dataset.ready) return;
  report.textContent = 'Cargando informe…';
  try {
    const response = await fetch('/static/scanner.json');
    if (!response.ok) throw new Error();
    const data = await response.json();
    const fields = [
      ['Distancia', d => measure(d.km, 'km', 1)],
      ['Combustible', d => measure(d.litres, 'L', 2)],
      ['Consumo medio', d => measure(d.km ? d.litres * 100 / d.km : null, 'L/100 km', 2)],
      ['Motor activo', d => d.engine_s == null ? '—' : duration(d.engine_s)],
      ['Ralentí', d => d.idle_s == null ? '—' : duration(d.idle_s)],
      ['Ralentí sobre motor activo', d => measure(d.engine_s && d.idle_s != null
        ? 100 * d.idle_s / d.engine_s : null, '%', 1)],
      ['Encendidos', d => measure(d.ignitions, '')],
      ['Ciclos con combustible', d => measure(d.fuel_cycles, '')],
      ['Energía del motor', d => measure(d.energy_kwh, 'kWh', 1)],
      ['Energía cinética positiva', d => measure(d.pke, 'km/h²')],
      ...[['Propulsión activa', 'propulsion_s'], ['Propulsión al ralentí', 'propulsion_idle_s'],
        ['Propulsión urbana', 'city_s']].map(([label, key]) =>
        [label, d => d[key] == null ? '—' : duration(d[key])]),
    ];
    report.replaceChildren(element('p', 'Captura importada. El periodo reciente lo define la centralita y puede incluir varios viajes. Tiempos en h:mm:ss.'),
      scannerTable(fields.map(([name, format]) => [name, format(data.recent), format(data.lifetime)]),
        ['Indicador', 'Reciente', 'Acumulado']));
    for (const [title, records, headers] of [
      ['Monitores OBD · contadores de uso', data.monitors, ['Código', 'Recuento']],
      ['Módulos del vehículo', data.modules, ['Módulo', 'Referencia']],
    ]) {
      const details = document.createElement('details');
      details.append(element('summary', title), scannerTable(Object.entries(records), headers));
      report.append(details);
    }
    report.dataset.ready = 'true';
  } catch {
    report.textContent = 'Informe no disponible. Cierra y vuelve a abrir para reintentar.';
  }
};

const trendPanel = document.getElementById('trends');
const sensor = document.getElementById('trend-pid');
const speed = document.getElementById('trend-speed');
const output = document.getElementById('trend-data');
const extra = {
  O2_S1_WR_CURRENT: ['Corriente lambda', 'mA'],
  COMMANDED_EQUIV_RATIO: ['Mezcla solicitada', ''],
  FUEL_RAIL_PRESSURE_DIRECT: ['Presión de inyección', 'kPa'],
  RELATIVE_THROTTLE_POS: ['Mariposa relativa', '%'],
  ACCELERATOR_POS_D: ['Acelerador D', '%'],
  ACCELERATOR_POS_E: ['Acelerador E', '%'],
  THROTTLE_ACTUATOR: ['Actuador de mariposa', '%'],
  ABSOLUTE_LOAD: ['Carga absoluta', '%'],
  EVAPORATIVE_PURGE: ['Purga de vapores', '%'],
  BAROMETRIC_PRESSURE: ['Presión atmosférica', 'kPa'],
  AMBIANT_AIR_TEMP: ['Temperatura exterior', '°C'],
};
for (const pid of new Set(['COOLANT_TEMP', ...Object.keys(PID_LABELS), ...Object.keys(extra)])) {
  if (['STATUS', 'FUEL_PRESSURE', 'FUEL_LEVEL', 'O2_B1S1', 'CATALYST_TEMP_B1S2'].includes(pid)) continue;
  sensor.add(new Option(PID_LABELS[pid] || extra[pid][0], pid));
}
let trendRequest = 0;
async function loadTrends() {
  const id = ++trendRequest;
  const pid = sensor.value;
  const fmt = n => measure(n, PID_UNITS[pid] || extra[pid]?.[1] || '', 2);
  output.textContent = 'Consultando…';
  try {
    const response = await fetch('/api/obd/trends?pid=' + encodeURIComponent(pid));
    if (!response.ok) throw new Error();
    const data = await response.json();
    if (id !== trendRequest) return;
    output.replaceChildren();
    if (speed.options.length === 2) {
      const limits = data.speed_limits;
      for (let i = 0; i <= limits.length; i++) {
        const label = i === 0 ? 'Menos de ' + limits[0] :
          i === limits.length ? 'Desde ' + limits[i - 1] :
          limits[i - 1] + ' a menos de ' + limits[i];
        speed.add(new Option(label + ' km/h', 'speed_' + i));
      }
    }
    const modes = speed.value === 'all' ? [['moving', 'En marcha'], ['idle', 'Al ralentí']]
      : [[speed.value, speed.selectedOptions[0].textContent]];
    for (const [mode, title] of modes) {
      const total = data.totals[mode];
      if (!total) continue;
      const weight = n => mode === 'idle' ? duration(n) : measure(n, 'km', 2);
      output.append(element('h3', title + ' · ' + fmt(total.avg)),
        element('p', 'Media sobre ' + weight(total.weight) + ' con datos válidos.'));
      const rows = data.blocks.filter(b => b[mode]).map(b => [
        measure(b.start, '', 0) + '–' + measure(b.end, '', 2),
        weight(b[mode].weight), fmt(b[mode].avg), fmt(b[mode].min), fmt(b[mode].max),
      ]);
      output.append(scannerTable(rows, ['Tramo (km)', 'Medido', 'Media', 'Mín.', 'Máx.']));
    }
    if (!output.childElementCount) output.append(element('p', 'Aún no hay intervalos válidos para este sensor.'));
    if (speed.value.startsWith('speed_')) {
      output.append(element('p', 'Solo se incluyen recorridos registrados desde la activación de las franjas.'));
    }
    if (speed.value === 'all' && data.monthly.length) {
      output.append(element('h3', 'Archivo mensual · media por muestras'),
        scannerTable(data.monthly.map(m => [m.month, m.count, fmt(m.avg), fmt(m.min), fmt(m.max)]),
          ['Mes', 'Muestras', 'Media', 'Mín.', 'Máx.']));
    }
  } catch {
    if (id === trendRequest) output.textContent = 'No se pudo consultar el historial.';
  }
}
trendPanel.ontoggle = () => { if (trendPanel.open) loadTrends(); };
speed.onchange = sensor.onchange = loadTrends;
