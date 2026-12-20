# Notas para agentes — Jarvis On Road

## Comandos útiles

- Ejecutar tests: `python -m pytest -v`
- Ejecutar localmente en modo mock: `python src/main.py` (por defecto `OBD_MOCK=true`)
- Ejecutar con Docker: `docker compose up --build`
- Descubrir PIDs en modo mock: `python -m src.obd2.discovery --mock`

## Despliegue autónomo en Raspberry Pi (Docker + PWA)

1. Emparejar el vLinker MC+ **una sola vez**:
   ```bash
   bluetoothctl
   agent NoInputNoOutput
   default-agent
   pair 04:25:E8:5B:01:EB   # PIN 1234 si lo pide
   trust 04:25:E8:5B:01:EB
   quit
   ```

2. Instalar servicios systemd:
   ```bash
   sudo cp scripts/obd_rfcomm_keepalive.service /etc/systemd/system/
   sudo cp scripts/jarvis.service /etc/systemd/system/
   sudo systemctl daemon-reload
   sudo systemctl enable obd_rfcomm_keepalive.service jarvis.service
   sudo systemctl start obd_rfcomm_keepalive.service jarvis.service
   ```

A partir de aquí, la Raspberry arranca sola, se conecta por Bluetooth al vLinker,
lee PIDs reales, guarda CSV en `data/obd/` y sirve la PWA en el puerto 8000.

## Fase actual: OBD-II real a CSV

El despliegue es con Docker: FastAPI sirve la PWA y la API; `src/main.py` lee
PIDs reales y escribe `data/obd/YYYY-MM-DD.csv` además del histórico SQLite.

- `src/obd2/connector.py` define `OBDConnection`/`BluetoothOBDConnection`/`MockOBDConnection`.
- `src/obd2/csv_logger.py` escribe `data/obd/YYYY-MM-DD.csv`.
- `src/obd2/discovery.py` prueba PIDs y muestra estado.
- `scripts/obd_rfcomm_keepalive.*` mantienen `/dev/rfcomm0` reconectado.

Restricciones de seguridad: todas las comunicaciones con la ECU son **solo lectura**. No se implementa escritura, borrado de DTC, codificación, calibración ni activación de actuadores.

No continuar con SQLite, FastAPI, WebSocket, PWA ni análisis predictivo hasta que se
valide establemente:

Raspberry Pi Zero 2 W -> Bluetooth -> Vgate vLinker MC+ -> Kia Ceed -> ECM -> CSV.

## Estructura de la PWA

La interfaz es una PWA vanilla (HTML/CSS/JS) servida por FastAPI:

- `src/web/static/index.html` — punto de entrada.
- `src/web/static/manifest.json` — manifest de instalación.
- `src/web/static/sw.js` — Service Worker para caché offline.
- `src/web/static/css/main.css` — estilos.
- `src/web/static/js/*.js` — módulos JavaScript.

Endpoints estáticos clave para la PWA:

- `/manifest.json`
- `/sw.js`
- `/static/index.html`

## PIDs del Kia Ceed 2025 1.0 T-GDi

### PIDs estándar (Mode 01) — implementados

RPM, SPEED, ENGINE_LOAD, COOLANT_TEMP, INTAKE_TEMP, MAF, INTAKE_PRESSURE,
SHORT_FUEL_TRIM_1, LONG_FUEL_TRIM_1, CONTROL_MODULE_VOLTAGE, THROTTLE_POS,
RELATIVE_THROTTLE_POS, ACCELERATOR_POS_D, ACCELERATOR_POS_E,
THROTTLE_ACTUATOR, TIMING_ADVANCE, EGR_ERROR, RUN_TIME, O2_B1S2,
O2_S1_WR_CURRENT, COMMANDED_EQUIV_RATIO, CATALYST_TEMP_B1S1,
ABSOLUTE_LOAD, BAROMETRIC_PRESSURE, FUEL_RAIL_PRESSURE_DIRECT,
EVAPORATIVE_PURGE, AMBIANT_AIR_TEMP, STATUS.

### PIDs no soportados por la ECU (Mode 01)

COOLANT_TEMP (05h), FUEL_PRESSURE (0Ah), FUEL_LEVEL (2Fh),
O2_B1S1 (14h), CATALYST_TEMP_B1S2 (3Eh) — la ECU devuelve null.
COOLANT_TEMP se mantiene en la lista porque podría responder en
condiciones diferentes; los demás se han eliminado.

### PIDs del fabricante (Mode 22) — NO implementados

Estos PIDs aparecen en Car Scanner pero requieren comandos Mode 22
(Hyundai/Kia específicos) que `python-obd` 0.7.3 no soporta sin
extensiones personalizadas:

- Coolant Temperature A / B (sensores ECT del fabricante)
- GPF upstream exhaust temperature sensor 1 / 2
- Injection time cilindros 1, 2, 3
- Desired boost pressure upstream throttle valve
- Boost pressure upstream throttle valve
- A/C pressure
- Battery voltage after ignition key on

Para implementarlos en el futuro se necesitaría:
1. Capturar los PIDs exactos desde Car Scanner (Modo + PID + fórmula).
2. Registrar comandos OBD personalizados con `obd.OBDCommand`.
3. Escribir decodificadores específicos.

## Registro según el motor

El lector selecciona una sola vez las lecturas para CSV y SQLite. Solo graba la
telemetría ordinaria con RPM válidas positivas. Con RPM cero guarda como máximo
un voltaje por minuto. Una lectura ausente no equivale a motor parado.
La PWA conserva los datos en vivo. Ver README para los eventos y Start-Stop.

## Restricciones del frontend

- El frontend no accede al hardware.
- BLE y OBD se controlan exclusivamente desde el backend.
- Las comunicaciones con LEDs y OBD pasan por las APIs REST/WebSocket de FastAPI.
