const definitions = {
  voltage: ['Voltaje al arrancar', 'V', 'Mínimo observado en la ECU al inicio y hasta los 15 s. Puede faltar la caída del motor de arranque.'],
  warmup: ['Tiempo hasta 80 °C', 's', 'Desde un arranque observado por debajo de 60 °C. Se excluyen huecos de más de 30 s.'],
  idle: ['Estabilidad al ralentí', 'rpm', 'Desviación típica de las RPM en caliente tras 5 s parado. Un valor mayor indica más variación.'],
  fuel: ['Consumo del viaje', 'L/100 km', 'Contadores ECU 09 17 experimentales. Mínimo 5 km y distancia coherente con la velocidad.'],
  short: ['Corrección a corto plazo', '%', 'Ajuste medio de combustible · STFT'],
  long: ['Corrección a largo plazo', '%', 'Ajuste medio de combustible · LTFT'],
  catalyst: ['Catalizador', '°C', 'Temperatura media del banco 1, sensor 1. También depende de la carga.'],
  front: ['Sonda lambda anterior', 'mA', 'Corriente media de la sonda de banda ancha.'],
  rear: ['Sonda lambda posterior', 'V', 'Tensión media de la sonda posterior. No mide directamente la eficiencia del catalizador.'],
};
const band = document.getElementById('engine-band');
const summary = document.getElementById('engine-summary');
const notices = document.getElementById('engine-notices');
const general = document.getElementById('engine-general');
const exhaust = document.getElementById('engine-exhaust');
const date = new Intl.DateTimeFormat('es-ES', { dateStyle: 'short', timeStyle: 'short', timeZone: 'Europe/Madrid' });
const number = n => n.toLocaleString('es-ES', { maximumFractionDigits: 2 });
const node = (tag, text, cls = '') => {
  const item = document.createElement(tag);
  item.textContent = text;
  item.className = cls;
  return item;
};

function chart(points) {
  const values = points.map(p => p.value).reverse();
  const min = Math.min(...values), span = Math.max(...values) - min;
  const svg = document.createElementNS('http://www.w3.org/2000/svg', 'svg');
  svg.setAttribute('viewBox', '0 0 300 48');
  svg.setAttribute('aria-hidden', 'true');
  const line = document.createElementNS(svg.namespaceURI, 'polyline');
  line.setAttribute('points', values.map((v, i) =>
    [4 + 292 * i / (values.length - 1), span ? 43 - 38 * (v - min) / span : 24].join(',')).join(' '));
  svg.append(line);
  return svg;
}

function card(key, data) {
  const metric = data.metrics[key];
  const [title, unit, hint] = definitions[key];
  const fmt = n => key === 'warmup' ? Math.floor(n / 60) + ' min ' + Math.floor(n % 60) + ' s'
    : number(n) + ' ' + unit;
  const article = node('article', '', 'panel engine-card' + (metric.flag ? ' changed' : ''));
  article.append(node('h2', title));
  const latest = metric.points[0];
  if (latest) {
    article.append(node('strong', fmt(latest.value)), node('small',
      'Último dato · ' + date.format(latest.ts * 1000) +
      (['active', 'paused', 'unknown'].includes(latest.status) ? ' · provisional' : '')));
    if (latest.spread != null) article.append(node('small', 'Desviación típica · ' + fmt(latest.spread)));
    if (metric.points.length >= 2) article.append(chart(metric.points));
    if (metric.reference != null) {
      article.append(node('p', (metric.flag ? 'Cambio sostenido' : 'Sin cambio destacado') +
        ' · Reciente ' + fmt(metric.recent) + ' · Referencia ' + fmt(metric.reference) +
        ' (' + metric.baseline_count + ' viajes)'));
    } else {
      article.append(node('p', 'Aprendiendo · ' + metric.count + ' de 11 viajes comparables'));
    }
    const group = data.contexts[key];
    if (key === 'voltage' && group != null) article.append(node('small',
      group ? 'Incluye la lectura previa al arranque.' : 'Solo lecturas posteriores al arranque.'));
    else if (group != null) article.append(node('small', key === 'fuel'
      ? 'Velocidad media de ' + group + ' a menos de ' + (group + 20) + ' km/h'
      : 'Temperatura inicial de ' + group + ' a menos de ' + (group + 10) + ' °C'));
  } else article.append(node('p', 'Sin mediciones suficientes'));
  article.append(node('p', hint, 'trip-note'));
  const archive = data.archive[key] || [];
  if (archive.length || latest) {
    const details = node('details', '');
    details.append(node('summary', 'Ver evolución'));
    for (const p of metric.points) {
      const current = ['active', 'paused', 'unknown'].includes(p.status);
      details.append(node('p', date.format(p.ts * 1000) + ' · ' + fmt(p.value)
        + (p.spread != null ? ' · σ ' + fmt(p.spread) : '')
        + (p.samples ? ' · ' + p.samples + ' lecturas' : '') + (current ? ' · provisional' : '')));
    }
    if (archive.length) details.append(node('h3', 'Por kilometraje · incluye motor frío'));
    for (const b of archive) details.append(node('p',
      number(b.start) + '–' + number(b.end) + ' km · ' + fmt(b.avg)));
    article.append(details);
  }
  return article;
}

const tab = document.querySelector('[data-tab="tab-health"]');
let generation = 0;
export async function loadHealth() {
  const request = ++generation;
  try {
    const response = await fetch('/api/obd/engine-health?band=' + band.value,
      { cache: 'no-store', signal: AbortSignal.timeout(8000) });
    if (!response.ok) throw new Error();
    const data = await response.json();
    if (request !== generation) return;
    const opened = new Set([...document.querySelectorAll('.engine-card details[open]')]
      .map(d => d.parentNode.querySelector('h2').textContent));
    notices.replaceChildren();
    general.replaceChildren();
    exhaust.replaceChildren();
    for (const key of Object.keys(definitions)) {
      const panel = card(key, data);
      const isExhaust = key in data.archive;
      (isExhaust ? exhaust : general).append(panel);
      if (opened.has(definitions[key][0]) && panel.querySelector('details')) panel.querySelector('details').open = true;
      if (!isExhaust && data.metrics[key].flag) notices.append(node('li', definitions[key][0]));
    }
    for (const option of band.options) {
      for (const key of data.alerts[option.value]) {
        notices.append(node('li', definitions[key][0] + ' · ' + option.textContent));
      }
    }
    const count = notices.childElementCount;
    tab.classList.toggle('has-changes', count > 0);
    tab.setAttribute('aria-label', count ? 'Salud del motor, cambios para revisar' : 'Salud del motor');
    const learned = Object.values(data.metrics).filter(m => m.reference != null).length;
    summary.textContent = (data.mock ? 'Simulación · ' : '') + (count
      ? 'Cambios para revisar: ' + count
      : learned ? 'Sin desviaciones destacadas en los indicadores comparables.'
        : 'Recopilando viajes para conocer tu motor.');
  } catch {
    if (request !== generation) return;
    tab.classList.remove('has-changes');
    tab.setAttribute('aria-label', 'Salud del motor');
    summary.textContent = 'No se pudo consultar la salud del motor. Reintentando…';
    general.replaceChildren();
    exhaust.replaceChildren();
    notices.replaceChildren();
  }
}
band.onchange = loadHealth;
loadHealth();
setInterval(() => {
  if (!document.hidden && !document.getElementById('tab-health').classList.contains('active')) loadHealth();
}, 300000);
setInterval(() => {
  if (!document.hidden && document.getElementById('tab-health').classList.contains('active')) loadHealth();
}, 30000);
